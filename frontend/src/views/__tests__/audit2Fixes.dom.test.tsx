// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FilePreview } from "@/components/chat/FilePreview";
import { IdeaExecuteModal } from "@/components/chat/IdeaExecuteModal";
import { emptyChat, reduceChat } from "@/lib/protocolChat";
import { emptyTask } from "@/lib/protocolTask";
import type { ApprovalInfo, ChatState, ServerFrame, TaskState } from "@/lib/types";
import { wsClose, wsConnect, wsConnected } from "@/lib/ws";
import {
  getLastApprovalSignal,
  getPendingApprovalCount,
  useApprovalSignalStore,
} from "@/stores/approvalSignal";
import { useChatStore } from "@/stores/chatStore";
import { useTaskStore } from "@/stores/taskStore";
import { useToastStore } from "@/stores/toastStore";
import { useUiStore } from "@/stores/uiStore";
import { renderWithRouter } from "@/test/domTestUtils";
import { ChatView } from "@/views/ChatView";
import { SourcesView } from "@/views/SourcesView";
import { extractCitationBlameTargets, TasksView } from "@/views/TasksView";

const origFetch = globalThis.fetch;
const origCreateObjectURL = URL.createObjectURL;
const origRevokeObjectURL = URL.revokeObjectURL;

function jsonResp(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers({ "content-type": "application/json" }),
    json: async () => body,
    text: async () => JSON.stringify(body),
  } as unknown as Response;
}

function resetToasts() {
  for (const t of useToastStore.getState().toasts) {
    useToastStore.getState().dismiss(t.id);
  }
}

describe("Audit2 前端缺陷修复回归锁", () => {
  beforeEach(() => {
    localStorage.clear();
    resetToasts();
    useUiStore.setState({
      paletteOpen: false,
      sessionDrawerOpen: false,
      inspectorDrawerOpen: false,
      inspectorOpen: false,
      wideLayout: true,
      composerFocusTick: 0,
    });
    useChatStore.setState({
      conn: "idle",
      reconnectGaveUp: false,
      historyGap: false,
      chat: emptyChat(),
      sessions: [],
      sessionsLoading: false,
      pendingAttachments: [],
      attaching: false,
    });
    useTaskStore.setState({
      conn: "idle",
      reconnectGaveUp: false,
      task: emptyTask(),
      lastSeq: 0,
      runs: [],
      runsLoading: false,
      durableTasks: [],
      durableLoading: false,
      workflows: [],
      workflowsLoading: false,
      refreshRuns: vi.fn(async () => {}),
      refreshDurableTasks: vi.fn(async () => {}),
      refreshWorkflows: vi.fn(async () => {}),
    });
    useApprovalSignalStore.setState({ count: 0, last: null });
  });

  afterEach(() => {
    cleanup();
    wsClose();
    globalThis.fetch = origFetch;
    URL.createObjectURL = origCreateObjectURL;
    URL.revokeObjectURL = origRevokeObjectURL;
    localStorage.clear();
    resetToasts();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  /* ---- 1. ws.ts ---- */
  describe("ws.ts 心跳过滤与 CONNECTING 状态关闭", () => {
    class AsyncCloseFakeWebSocket {
      static CONNECTING = 0;
      static OPEN = 1;
      static CLOSING = 2;
      static CLOSED = 3;
      static instances: AsyncCloseFakeWebSocket[] = [];

      url: string;
      readyState = AsyncCloseFakeWebSocket.CONNECTING;
      onopen: (() => void) | null = null;
      onmessage: ((ev: { data: string }) => void) | null = null;
      onerror: (() => void) | null = null;
      onclose: (() => void) | null = null;
      closedCount = 0;

      constructor(url: string) {
        this.url = url;
        AsyncCloseFakeWebSocket.instances.push(this);
      }

      send(): void {}

      close(): void {
        this.closedCount += 1;
        this.readyState = AsyncCloseFakeWebSocket.CLOSED;
        // 模拟真实浏览器：close() 异步派发 onclose，不在调用栈内同步触发
      }

      simulateOpen(): void {
        this.readyState = AsyncCloseFakeWebSocket.OPEN;
        this.onopen?.();
      }

      simulateMessage(frame: unknown): void {
        this.onmessage?.({ data: JSON.stringify(frame) });
      }
    }

    it("heartbeat 与 ping 帧续期看门狗但不转发给 onMessage", () => {
      vi.useFakeTimers();
      AsyncCloseFakeWebSocket.instances = [];
      vi.stubGlobal("WebSocket", AsyncCloseFakeWebSocket);
      vi.stubGlobal("location", { protocol: "http:", host: "127.0.0.1:50000" });

      const seen: ServerFrame[] = [];
      wsConnect({
        channel: "chat",
        heartbeatTimeoutMs: 1000,
        onMessage: (m) => seen.push(m),
      });
      const sock = AsyncCloseFakeWebSocket.instances[0]!;
      sock.simulateOpen();

      vi.advanceTimersByTime(700);
      sock.simulateMessage({ type: "heartbeat" });
      vi.advanceTimersByTime(700);
      sock.simulateMessage({ type: "ping", ts: 123 });
      vi.advanceTimersByTime(700);
      expect(wsConnected("chat")).toBe(true);
      expect(sock.closedCount).toBe(0);
      expect(seen).toEqual([]);

      sock.simulateMessage({ type: "text", delta: "hi" });
      expect(seen).toEqual([{ type: "text", delta: "hi" }]);
    });

    it("CONNECTING 阶段调用 wsClose 会安全上报 closed 而不使上层挂起", () => {
      AsyncCloseFakeWebSocket.instances = [];
      vi.stubGlobal("WebSocket", AsyncCloseFakeWebSocket);
      vi.stubGlobal("location", { protocol: "http:", host: "127.0.0.1:50000" });

      const statuses: string[] = [];
      wsConnect({
        channel: "task",
        onStatus: (s) => statuses.push(s),
      });
      wsClose("task");

      expect(statuses).toEqual(["connecting", "closed"]);
      expect(wsConnected("task")).toBe(false);
    });
  });

  /* ---- 2. protocolChat.ts ---- */
  describe("protocolChat.ts error 帧对审批与计划卡的保护", () => {
    it("非致命 error（无 reset_phase）不清空激活中的 approval 与 plan", () => {
      let c = reduceChat(emptyChat(), {
        type: "plan_proposal",
        id: "plan-1",
        plan: "step 1",
      });
      c = reduceChat(c, {
        type: "approval_request",
        id: "appr-1",
        tool: "bash",
        summary: "pytest",
      });
      c = { ...c, phase: "running" };

      const afterSteerErr = reduceChat(c, {
        type: "error",
        message: "steer 参数过长",
      });
      expect(afterSteerErr.error).toBe("steer 参数过长");
      expect(afterSteerErr.phase).toBe("running");
      expect(afterSteerErr.approval?.id).toBe("appr-1");
      expect(afterSteerErr.approvals?.map((a) => a.id)).toEqual(["appr-1"]);
      expect(afterSteerErr.plan?.id).toBe("plan-1");

      const afterResetErr = reduceChat(afterSteerErr, {
        type: "error",
        message: "致命校验失败",
        reset_phase: true,
      });
      expect(afterResetErr.phase).toBe("error");
      expect(afterResetErr.approval).toBeNull();
      expect(afterResetErr.approvals).toEqual([]);
      expect(afterResetErr.plan).toBeNull();
    });
  });

  /* ---- 3. taskStore.ts & TasksView.tsx ---- */
  describe("taskStore & TasksView 重连横幅、报告清理与定向重跑", () => {
    it("reconnectGaveUp 为 true 时 TasksView 仍显示「立即重连」且禁用阶段重跑", async () => {
      const reconnectNow = vi.fn();
      useTaskStore.setState({
        conn: "closed",
        reconnectGaveUp: true,
        task: {
          ...emptyTask(),
          phase: "error",
          taskId: "t-lost",
          query: "失联后台任务",
        },
        runs: [
          {
            name: "run-lost",
            query: "失联后台任务",
            mode: "pipeline",
            status: "running",
            stage: "research",
            created_at: 100,
            updated_at: 200,
            paper: null,
          },
        ],
        durableTasks: [
          {
            id: "t-lost",
            query: "失联后台任务",
            mode: "pipeline",
            workflow_id: "paper",
            status: "failed",
            created_at: 100,
            updated_at: 200,
            output_dir: "writing_outputs/run-lost",
          },
        ],
        reconnectNow,
      });

      globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/scheduler/jobs") return jsonResp([]);
        if (url.includes("/events")) return jsonResp({ total: 0, events: [] });
        if (url.startsWith("/api/papers/")) {
          return jsonResp({
            name: "run-lost",
            topic: "失联后台任务",
            date: "2026-12-05",
            status: "partial",
            title: "失联后台任务",
            word_count: 100,
            figures_count: 0,
            citations_count: 0,
            files: { figures: [] },
            summary_content: "",
            progress_content: "",
          });
        }
        return jsonResp({ detail: "not found" }, 404);
      }) as typeof globalThis.fetch;

      renderWithRouter(<TasksView />);

      const reconnectBtn = await screen.findByRole("button", { name: "立即重连" });
      expect(screen.getByText(/自动重连已暂停/)).toBeTruthy();

      const rerunBtns = screen.getAllByRole("button", { name: "从此阶段重跑" });
      expect(rerunBtns.every((b) => (b as HTMLButtonElement).disabled)).toBe(true);

      fireEvent.click(reconnectBtn);
      expect(reconnectNow).toHaveBeenCalledOnce();
    });

    it("超长任务错误默认折叠为两行，点击「展开详情」可展开与收起", async () => {
      const longErr = "门控失败详情：".repeat(60) + "TAIL_MARKER";
      useTaskStore.setState({
        task: {
          ...useTaskStore.getState().task,
          taskId: "t-long-err",
          phase: "error",
          error: longErr,
        },
        durableTasks: [
          {
            id: "t-long-err",
            query: "长错误测试",
            mode: "pipeline",
            status: "failed",
            created_at: 100,
            updated_at: 200,
            output_dir: null,
          },
        ],
      });
      globalThis.fetch = vi.fn(async () => jsonResp({})) as typeof globalThis.fetch;

      renderWithRouter(<TasksView />);

      const expandBtn = await screen.findByRole("button", { name: "展开详情" });
      expect(expandBtn.getAttribute("aria-expanded")).toBe("false");

      fireEvent.click(expandBtn);
      expect(screen.getByRole("button", { name: "收起" }).getAttribute("aria-expanded")).toBe("true");
      expect(screen.getByText(/TAIL_MARKER/)).toBeTruthy();

      fireEvent.click(screen.getByRole("button", { name: "收起" }));
      expect(screen.getByRole("button", { name: "展开详情" }).getAttribute("aria-expanded")).toBe("false");
    });

    it("切换运行改变 dockRoot 时立即清空旧的 gatesReport 与 citationReport", async () => {
      let resolveRunB!: (v: Response) => void;
      useTaskStore.setState({
        runs: [
          {
            name: "run-a",
            query: "任务 A",
            mode: "pipeline",
            status: "failed",
            stage: "gates",
            created_at: 100,
            updated_at: 200,
            paper: null,
          },
          {
            name: "run-b",
            query: "任务 B",
            mode: "pipeline",
            status: "failed",
            stage: "gates",
            created_at: 90,
            updated_at: 150,
            paper: null,
          },
        ],
        durableTasks: [
          {
            id: "task-a",
            query: "任务 A",
            mode: "pipeline",
            workflow_id: "paper",
            status: "failed",
            created_at: 100,
            updated_at: 200,
            output_dir: "writing_outputs/run-a",
          },
          {
            id: "task-b",
            query: "任务 B",
            mode: "pipeline",
            workflow_id: "paper",
            status: "failed",
            created_at: 90,
            updated_at: 150,
            output_dir: "writing_outputs/run-b",
          },
        ],
      });

      globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/scheduler/jobs") return jsonResp([]);
        if (url.includes("/events")) return jsonResp({ total: 0, events: [] });
        if (url.startsWith("/api/papers/")) {
          return jsonResp({
            name: url.includes("run-a") ? "run-a" : "run-b",
            topic: "主题",
            date: "2026-12-05",
            status: "partial",
            title: url.includes("run-a") ? "任务 A" : "任务 B",
            word_count: 500,
            figures_count: 0,
            citations_count: 1,
            files: { figures: [] },
            summary_content: "",
            progress_content: "",
          });
        }
        if (url.includes("run-a") && url.includes("gates_report.json")) {
          return jsonResp({
            kind: "text",
            content: JSON.stringify({
              passed: false,
              results: [{ name: "citations", passed: false, severity: "blocking", failures: ["run-a 引用错误"] }],
            }),
          });
        }
        if (url.includes("run-a") && url.includes("CITATION_VERIFICATION.md")) {
          return jsonResp({ kind: "text", content: "run-a citation report details" });
        }
        if (url.includes("run-b") && url.includes("gates_report.json")) {
          return new Promise<Response>((res) => {
            resolveRunB = res;
          });
        }
        return jsonResp({ detail: "not found" }, 404);
      }) as typeof globalThis.fetch;

      renderWithRouter(<TasksView />);

      await screen.findByText(/run-a 引用错误/);
      expect(screen.getByText(/CITATION_VERIFICATION\.md/)).toBeTruthy();

      // 切换到任务 B，此时 run-b 的 gates_report.json 仍在挂起，run-a 的旧报告必须立即清掉
      fireEvent.click(screen.getByRole("button", { name: "任务 B" }));

      await waitFor(() => {
        expect(screen.queryByText(/run-a 引用错误/)).toBeNull();
        expect(screen.queryByText(/CITATION_VERIFICATION\.md/)).toBeNull();
      });

      resolveRunB(jsonResp({ detail: "not found" }, 404));
    });

    it("extractCitationBlameTargets 保留并匹配含空格与标点的章节名", () => {
      const report = {
        passed: false,
        revisionRound: 0,
        results: [
          {
            key: "citation",
            label: "citation",
            passed: false,
            severity: "blocking",
            failures: ["UNVERIFIED [k1]"],
            details: {
              blame_routing: {
                k1: ["sources/bib_Related_Work.bib"],
                k2: ["sources/bib_Method___Setup.bib"],
              },
            },
          },
        ],
      };

      const matched = extractCitationBlameTargets(report, [
        { target: "research_Related Work", kind: "section" },
        { target: "research_Method & Setup", kind: "section" },
      ]);
      expect(matched).toEqual(["research_Related Work", "research_Method & Setup"]);

      // 无 subTargets 时保留空格与标点
      const rawReport = {
        ...report,
        results: [
          {
            ...report.results[0]!,
            details: {
              blame_routing: {
                k1: ["sources/bib_3. Related Work & Background.bib"],
              },
            },
          },
        ],
      };
      expect(extractCitationBlameTargets(rawReport, [])).toEqual([
        "research_3. Related Work & Background",
      ]);
    });

    it("仅 figure 门控失败时「定向重跑修复」路由到 gates 阶段", async () => {
      useTaskStore.setState({
        runs: [
          {
            name: "run-fig",
            query: "图表失败测试",
            mode: "pipeline",
            status: "failed",
            stage: "gates",
            created_at: 100,
            updated_at: 200,
            paper: null,
          },
        ],
        durableTasks: [
          {
            id: "task-fig",
            query: "图表失败测试",
            mode: "pipeline",
            workflow_id: "paper",
            status: "failed",
            created_at: 100,
            updated_at: 200,
            output_dir: "writing_outputs/run-fig",
          },
        ],
      });

      globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/scheduler/jobs") return jsonResp([]);
        if (url.includes("/events")) return jsonResp({ total: 0, events: [] });
        if (url.startsWith("/api/papers/")) {
          return jsonResp({
            name: "run-fig",
            topic: "图表失败测试",
            date: "2026-12-05",
            status: "partial",
            title: "图表失败测试",
            word_count: 1000,
            figures_count: 1,
            citations_count: 5,
            files: { figures: [] },
            summary_content: "",
            progress_content: "",
          });
        }
        if (url.includes("gates_report.json")) {
          return jsonResp({
            kind: "text",
            content: JSON.stringify({
              passed: false,
              results: [
                { name: "citations", passed: true, severity: "blocking", failures: [] },
                { name: "figures", passed: false, severity: "blocking", failures: ["fig1 分辨率不足"] },
              ],
            }),
          });
        }
        return jsonResp({ detail: "not found" }, 404);
      }) as typeof globalThis.fetch;

      renderWithRouter(<TasksView />);

      await screen.findByTestId("gate-pill-figure");
      fireEvent.click(screen.getByRole("button", { name: "定向重跑修复" }));
      expect(await screen.findByRole("dialog", { name: "确认重跑：门控" })).toBeTruthy();
    });
  });

  /* ---- 4. approvalSignal.ts ---- */
  describe("approvalSignal.ts 队列计数与新增审批通知", () => {
    it("统计双通道 approvals 队列总长度并在追加新 id（非队首）时通知", () => {
      const a1: ApprovalInfo = { id: "c1", tool: "bash", summary: "s1", deadline: Date.now() + 60_000 };
      const a2: ApprovalInfo = { id: "c2", tool: "write_file", summary: "s2", deadline: Date.now() + 60_000 };
      const t1: ApprovalInfo = { id: "t1", tool: "python_exec", summary: "s3", deadline: Date.now() + 60_000 };

      useChatStore.setState((s) => ({
        chat: { ...s.chat, approval: a1, approvals: [a1] } as ChatState,
      }));
      expect(getPendingApprovalCount()).toBe(1);
      expect(getLastApprovalSignal()?.id).toBe("c1");

      // 同通道队尾追加 c2（approvals[0] 仍为 c1）：count 变为 2 且 last 更新为 c2
      useChatStore.setState((s) => ({
        chat: { ...s.chat, approval: a1, approvals: [a1, a2] } as ChatState,
      }));
      expect(getPendingApprovalCount()).toBe(2);
      expect(getLastApprovalSignal()?.id).toBe("c2");

      // task 通道再进 t1：总数为 3
      useTaskStore.setState((s) => ({
        task: { ...s.task, approval: t1, approvals: [t1] } as TaskState,
      }));
      expect(getPendingApprovalCount()).toBe(3);
      expect(getLastApprovalSignal()?.id).toBe("t1");

      // 解决队首 c1（c2 晋升为队首）：不应重复触发 c2 通知，count 降为 2
      useChatStore.setState((s) => ({
        chat: { ...s.chat, approval: a2, approvals: [a2] } as ChatState,
      }));
      expect(getPendingApprovalCount()).toBe(2);
      expect(getLastApprovalSignal()?.id).toBe("t1");
    });
  });

  /* ---- 5. SourcesView.tsx ---- */
  describe("SourcesView.tsx 上传直出 profile 与 path 回退", () => {
    it("upload 直接返回 profile 时立即渲染画像卡片，不重复请求 /api/analysis/profile", async () => {
      let profileCalls = 0;
      globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/sources") return jsonResp([]);
        if (url === "/api/sources/upload") {
          return jsonResp({
            ok: true,
            path: "uploads/direct.csv",
            profile: {
              name: "direct.csv",
              row_count: 42,
              column_count: 2,
              columns: [
                { name: "temp", dtype: "float64", missing_count: 0, min: 1, mean: 5, max: 10 },
                { name: "label", dtype: "object", missing_count: 0 },
              ],
            },
            sources: [{ id: "s1", name: "direct.csv", kind: "csv", chunks: 1, path: "uploads/direct.csv" }],
          });
        }
        if (url === "/api/analysis/profile") {
          profileCalls += 1;
          return jsonResp({});
        }
        return jsonResp({});
      }) as typeof globalThis.fetch;

      const { container } = renderWithRouter(<SourcesView />);
      const input = container.querySelector('input[type="file"]') as HTMLInputElement;
      const file = new File(["temp,label\n1,a\n"], "direct.csv", { type: "text/csv" });
      fireEvent.change(input, { target: { files: [file] } });

      const card = await screen.findByTestId("dataset-profile-card");
      expect(within(card).getByText("42 × 2")).toBeTruthy();
      expect(within(card).getByText("temp")).toBeTruthy();
      expect(profileCalls).toBe(0);
    });

    it("upload 未带 profile 但带 res.path 时用 res.path 调用 /api/analysis/profile", async () => {
      const profilePayloads: Array<Record<string, unknown>> = [];
      globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url === "/api/sources") return jsonResp([]);
        if (url === "/api/sources/upload") {
          return jsonResp({
            ok: true,
            path: "data/subdir/fallback.parquet",
            sources: [{ id: "s2", name: "fallback.parquet", kind: "parquet", chunks: 1 }],
          });
        }
        if (url === "/api/analysis/profile") {
          profilePayloads.push(JSON.parse(String(init?.body)));
          return jsonResp({
            name: "fallback.parquet",
            row_count: 10,
            column_count: 1,
            columns: [{ name: "x", dtype: "int64", missing_count: 0 }],
          });
        }
        return jsonResp({});
      }) as typeof globalThis.fetch;

      const { container } = renderWithRouter(<SourcesView />);
      const input = container.querySelector('input[type="file"]') as HTMLInputElement;
      const file = new File(["parquet"], "fallback.parquet");
      fireEvent.change(input, { target: { files: [file] } });

      await screen.findByTestId("dataset-profile-card");
      expect(profilePayloads[0]?.path).toBe("data/subdir/fallback.parquet");
    });
  });

  /* ---- 6. IdeaExecuteModal.tsx & ChatView.tsx ---- */
  describe("IdeaExecuteModal.tsx 与 ChatView.tsx 防覆盖与失败保框", () => {
    it("用户编辑后晚到的 /brief 响应不会覆盖已修改的 title/goal/workflowId", async () => {
      let resolveBrief!: (r: Response) => void;
      globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).endsWith("/brief")) {
          return new Promise<Response>((res) => {
            resolveBrief = res;
          });
        }
        return jsonResp({});
      }) as typeof globalThis.fetch;

      const onLaunch = vi.fn(async () => true);
      render(
        <IdeaExecuteModal
          open
          sessionId="s-edit"
          draftMessages={[{ role: "user", content: "原始问题" }]}
          pendingAttachments={[]}
          taskBusy={false}
          onClose={() => {}}
          onLaunch={onLaunch}
        />,
      );

      const titleInput = screen.getByPlaceholderText("简短概括这次要落地的目标…") as HTMLInputElement;
      const goalBox = screen.getByPlaceholderText(/描述要完成的具体目标/) as HTMLTextAreaElement;
      fireEvent.change(titleInput, { target: { value: "用户手写标题" } });
      fireEvent.change(goalBox, { target: { value: "用户手写方案" } });
      fireEvent.change(screen.getByRole("combobox", { name: "任务模板" }), {
        target: { value: "research_sprint" },
      });

      resolveBrief(
        jsonResp({
          ok: true,
          title: "迟到的AI标题",
          goal: "迟到的AI方案",
          workflow_id: "paper",
          reason: "AI 理由",
          used_llm: true,
        }),
      );

      await screen.findByTestId("brief-source-badge");
      expect(titleInput.value).toBe("用户手写标题");
      expect(goalBox.value).toBe("用户手写方案");
      expect((screen.getByRole("combobox", { name: "任务模板" }) as HTMLSelectElement).value).toBe(
        "research_sprint",
      );
    });

    it("onLaunch 返回 false 时不关闭弹窗且保留用户已编辑内容", async () => {
      globalThis.fetch = vi.fn(async () => jsonResp({})) as typeof globalThis.fetch;
      const onClose = vi.fn();
      const onLaunch = vi.fn(async () => false);

      render(
        <IdeaExecuteModal
          open
          sessionId={null}
          draftMessages={[{ role: "user", content: "草稿问题" }]}
          pendingAttachments={[]}
          taskBusy={false}
          onClose={onClose}
          onLaunch={onLaunch}
        />,
      );

      const goalBox = screen.getByPlaceholderText(/描述要完成的具体目标/) as HTMLTextAreaElement;
      fireEvent.change(goalBox, { target: { value: "千万别丢的方案" } });
      fireEvent.click(screen.getByRole("button", { name: "转为任务" }));

      await waitFor(() => expect(onLaunch).toHaveBeenCalledOnce());
      expect(onClose).not.toHaveBeenCalled();
      expect(goalBox.value).toBe("千万别丢的方案");
    });

    it("ChatView 启动失败（offline 且无 sessionId）时返回 false，弹窗保持开启", async () => {
      vi.spyOn(useTaskStore.getState(), "start").mockResolvedValue("offline");
      useChatStore.setState({
        chat: {
          ...emptyChat(),
          sessionId: null,
          items: [
            { kind: "user", text: "想验证新思路", t: 1 },
            { kind: "text", text: "收到，可以执行", t: 2 },
          ],
        },
      });
      globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/settings") return jsonResp({ configured: true });
        if (url === "/api/workspace") return jsonResp({ root: "D:/ws", name: "ws", output_folder: null, has_git: false });
        return jsonResp([]);
      }) as typeof globalThis.fetch;

      renderWithRouter(<ChatView />, "/");
      fireEvent.click(await screen.findByRole("button", { name: /转为任务/ }));

      const dialog = await screen.findByRole("dialog", { name: "转为任务" });
      const goalBox = within(dialog).getByPlaceholderText(/描述要完成的具体目标/) as HTMLTextAreaElement;
      fireEvent.change(goalBox, { target: { value: "保留我的方案" } });
      fireEvent.click(within(dialog).getByRole("button", { name: "转为任务" }));

      await waitFor(() => {
        expect(
          useToastStore.getState().toasts.some((t) => t.kind === "error" && t.message.includes("无法建立")),
        ).toBe(true);
      });
      expect(screen.getByRole("dialog", { name: "转为任务" })).toBeTruthy();
      expect(goalBox.value).toBe("保留我的方案");
    });
  });

  /* ---- 7. FilePreview.tsx ---- */
  describe("FilePreview.tsx .docx 二进制降级兜底", () => {
    it("后端 _docx_preview 降级返回二进制 FileResponse 时显示降级提示与下载按钮", async () => {
      URL.createObjectURL = vi.fn(() => "blob:docx-dl");
      URL.revokeObjectURL = vi.fn();
      const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

      globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("download=1")) {
          return {
            ok: true,
            status: 200,
            headers: new Headers({
              "content-type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
              "content-disposition": 'attachment; filename="broken.docx"',
            }),
            blob: async () => new Blob(["PK-binary"]),
          } as unknown as Response;
        }
        if (url.startsWith("/api/workspace/file")) {
          return {
            ok: true,
            status: 200,
            headers: new Headers({
              "content-type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            }),
            text: async () => "PK\x03\x04binary-content",
          } as unknown as Response;
        }
        return jsonResp({});
      }) as typeof globalThis.fetch;

      const { container } = render(<FilePreview paths={["writing_outputs/run-1/broken.docx"]} />);

      expect(await screen.findByText(/不支持文本预览/)).toBeTruthy();
      expect(screen.getByText("broken.docx")).toBeTruthy();
      expect(container.querySelector("pre")).toBeNull();
      expect(screen.queryByText("加载中…")).toBeNull();

      const dlBtn = screen.getByRole("button", { name: "下载文件" });
      fireEvent.click(dlBtn);
      await waitFor(() => expect(clickSpy).toHaveBeenCalled());
    });
  });
});
