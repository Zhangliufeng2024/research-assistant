// @vitest-environment jsdom
/* 「Chat 聊 idea → 一键落地执行」闭环组件测试：
 * - IdeaExecuteModal：从 /brief 自动提炼标题/目标/推荐工作流、支持编辑与离线兜底；
 * - ChatExecutionPanel：进度卡、步骤胶囊、内联审批、产物预览与带回对话；
 * - ChatView 清爽度：默认隐藏调试仪表与冗余按钮、有内容才露「一键落地」。
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { IdeaExecuteModal } from "@/components/chat/IdeaExecuteModal";
import { ChatExecutionPanel } from "@/components/chat/ChatExecutionPanel";
import { ChatView } from "@/views/ChatView";
import { emptyChat } from "@/lib/protocolChat";
import { emptyTask } from "@/lib/protocolTask";
import { useChatStore } from "@/stores/chatStore";
import { useUiStore } from "@/stores/uiStore";
import type { DerivedTask } from "@/lib/types";
import { renderWithRouter } from "@/test/domTestUtils";

const origFetch = globalThis.fetch;

beforeEach(() => {
  localStorage.clear();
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
    chat: emptyChat(),
    sessions: [],
    sessionsLoading: false,
    pendingAttachments: [],
    attaching: false,
  });
});

afterEach(() => {
  cleanup();
  globalThis.fetch = origFetch;
  localStorage.clear();
  vi.restoreAllMocks();
});

describe("IdeaExecuteModal（Idea 提炼与一键落地弹窗）", () => {
  it("从 /api/chat/sessions/:id/brief 预填提炼方案并触发启动", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/brief")) {
        return {
          ok: true,
          status: 200,
          headers: new Headers({ "content-type": "application/json" }),
          json: async () => ({
            ok: true,
            title: "混凝土抗震性能回归分析",
            goal: "读取 data/exp.csv 并绘制滞回曲线与对比统计表。",
            workflow_id: "data_analysis",
            reason: "包含实验数据与绘图需求",
            attachments: [{ name: "exp.csv", path: "outputs/s1/uploads/exp.csv" }],
            used_llm: true,
          }),
        } as unknown as Response;
      }
      return {
        ok: true,
        status: 200,
        headers: new Headers({ "content-type": "application/json" }),
        json: async () => ({}),
      } as unknown as Response;
    }) as typeof globalThis.fetch;

    const onLaunch = vi.fn(async () => {});
    const onClose = vi.fn();
    render(
      <IdeaExecuteModal
        open
        sessionId="s1"
        draftMessages={[{ role: "user", content: "分析 exp.csv 数据" }]}
        pendingAttachments={[]}
        taskBusy={false}
        onClose={onClose}
        onLaunch={onLaunch}
      />,
    );

    const titleBox = await screen.findByDisplayValue("混凝土抗震性能回归分析");
    expect(titleBox).toBeTruthy();
    expect(screen.getByDisplayValue(/滞回曲线/)).toBeTruthy();
    expect(screen.getByText(/包含实验数据与绘图需求/)).toBeTruthy();
    expect(screen.getByTestId("brief-source-badge").textContent).toBe("AI 智能提炼");
    expect(screen.getByText("exp.csv")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /立即启动执行/ }));
    await waitFor(() => expect(onLaunch).toHaveBeenCalledOnce());
    expect(onLaunch).toHaveBeenCalledWith(
      expect.objectContaining({
        title: "混凝土抗震性能回归分析",
        workflowId: "data_analysis",
      }),
    );
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("/brief 接口失败时无缝降级本地兜底方案，不阻塞启动", async () => {
    globalThis.fetch = vi.fn(async () => {
      throw new Error("network down");
    }) as typeof globalThis.fetch;

    const onLaunch = vi.fn(async () => {});
    render(
      <IdeaExecuteModal
        open
        sessionId="s2"
        draftMessages={[
          { role: "user", content: "帮我研究 PINN 在桥梁监测中的应用并写综述论文" },
        ]}
        pendingAttachments={[]}
        taskBusy={true}
        onClose={() => {}}
        onLaunch={onLaunch}
      />,
    );

    expect(await screen.findByText(/排入后台队列/)).toBeTruthy();
    const btn = screen.getByRole("button", { name: "加入后台队列" });
    fireEvent.click(btn);
    await waitFor(() => expect(onLaunch).toHaveBeenCalledOnce());
    expect(onLaunch).toHaveBeenCalledWith(expect.objectContaining({ workflowId: "paper" }));
  });
});

describe("ChatExecutionPanel（对话内执行追踪与成果交付）", () => {
  it("展示完成任务、可预览产物及「带入对话继续优化」回调", () => {
    const task: DerivedTask = {
      id: "task-1",
      title: "实验数据统计绘图",
      query: "分析实验数据",
      mode: "workflow:data_analysis",
      workflow_id: "data_analysis",
      status: "complete",
      created_at: 1000,
      updated_at: 1010,
      output_dir_rel: "writing_outputs/run1",
      steps: [
        { id: "plan", title: "分析计划", role: "planner", status: "done" },
        { id: "run", title: "执行分析", role: "data_analyst", status: "done" },
      ],
      artifacts: [
        {
          name: "fig1.png",
          path: "writing_outputs/run1/fig1.png",
          rel_path: "fig1.png",
          size: 1024,
          mtime: 1010,
        },
      ],
    };
    const onOpenFile = vi.fn();
    const onBringToChat = vi.fn();

    render(
      <MemoryRouter>
        <ChatExecutionPanel
          tasks={[task]}
          jobs={[]}
          liveTask={emptyTask()}
          onObserve={() => {}}
          onStop={() => {}}
          onSteer={() => {}}
          onRespondApproval={() => {}}
          onOpenFile={onOpenFile}
          onBringToChat={onBringToChat}
        />
      </MemoryRouter>,
    );

    expect(screen.getByText("实验数据统计绘图")).toBeTruthy();
    expect(screen.getByText("数据分析")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /fig1\.png/ }));
    expect(onOpenFile).toHaveBeenCalledWith("writing_outputs/run1/fig1.png");

    fireEvent.click(screen.getByRole("button", { name: "把成果带入对话继续优化" }));
    expect(onBringToChat).toHaveBeenCalledWith(task);
  });
});

describe("ChatView 清爽度与按钮渐进披露", () => {
  it("顶栏不渲染「一键落地」，底部输入框常驻「一键落地」（空会话也可点击并预填草稿），··· 菜单不重复显示目录与资料链接", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/settings") return { ok: true, status: 200, headers: new Headers({ "content-type": "application/json" }), json: async () => ({ configured: true }) } as Response;
      if (url === "/api/workspace") return { ok: true, status: 200, headers: new Headers({ "content-type": "application/json" }), json: async () => ({ root: "D:/ws", name: "ws", output_folder: null, has_git: false }) } as Response;
      return { ok: true, status: 200, headers: new Headers({ "content-type": "application/json" }), json: async () => [] } as Response;
    }) as typeof globalThis.fetch;

    const view = renderWithRouter(<ChatView />, "/");
    await screen.findByText("今天想探索什么 Idea？");

    // 顶栏无「一键落地」按钮，入口已迁入底部输入区
    const header = document.querySelector("header")!;
    expect(within(header).queryByRole("button", { name: /一键落地/ })).toBeNull();
    const launchBtn = screen.getByRole("button", { name: /一键落地/ });
    expect(launchBtn).toBeTruthy();

    // 空会话草稿也能点击一键落地并带入草稿内容
    const box = screen.getByRole("textbox");
    fireEvent.change(box, { target: { value: "用有限元验证桥墩抗震滞回" } });
    fireEvent.click(launchBtn);
    const dialog = await screen.findByRole("dialog", { name: "一键落地执行" });
    expect((within(dialog).getByPlaceholderText(/描述要完成的具体目标/) as HTMLTextAreaElement).value).toContain(
      "用有限元验证桥墩抗震滞回",
    );
    fireEvent.click(within(dialog).getByRole("button", { name: "继续聊聊" }));

    // 顶部默认不露出「简洁/标准/调试」与「分屏」噪音钮（收纳进 ···）
    expect(screen.queryByText("分屏对照另一会话")).toBeNull();

    useChatStore.setState({
      chat: {
        ...emptyChat(),
        sessionId: "s-idea",
        items: [
          { kind: "user", text: "想做个新实验", t: 1 },
          { kind: "text", text: "这是可行的三步方案", t: 2 },
        ],
      },
    });
    view.rerender(
      <MemoryRouter initialEntries={["/chat/s-idea"]}>
        <ChatView />
      </MemoryRouter>,
    );
    expect(within(document.querySelector("header")!).queryByRole("button", { name: /一键落地/ })).toBeNull();
    expect(await screen.findByRole("button", { name: /一键落地/ })).toBeTruthy();

    // 点击「···」展开精简后的诊断项；已移除与底部/左侧重复的菜单项及冗余分屏对照
    fireEvent.click(screen.getByRole("button", { name: "更多选项" }));
    expect(screen.getByText("过程细节档位")).toBeTruthy();
    expect(screen.queryByText("分屏对照另一会话")).toBeNull();
    expect(screen.queryByText("切换工作目录")).toBeNull();
    expect(screen.queryByText("项目总览大盘")).toBeNull();
    expect(screen.queryByText("研究工作台与证据矩阵")).toBeNull();
  });

  it("运行态移除顶栏「停止」，保留底部「停止生成」且「一键落地」置灰禁用", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/settings") return { ok: true, status: 200, headers: new Headers({ "content-type": "application/json" }), json: async () => ({ configured: true }) } as Response;
      if (url === "/api/workspace") return { ok: true, status: 200, headers: new Headers({ "content-type": "application/json" }), json: async () => ({ root: "D:/ws", name: "ws", output_folder: null, has_git: false }) } as Response;
      return { ok: true, status: 200, headers: new Headers({ "content-type": "application/json" }), json: async () => [] } as Response;
    }) as typeof globalThis.fetch;

    useChatStore.setState({
      chat: {
        ...emptyChat(),
        sessionId: "s-running",
        phase: "running",
        items: [{ kind: "user", text: "帮我调研一下这个方向", t: 1 }],
      },
    });

    renderWithRouter(<ChatView />, "/chat/s-running");

    const launchBtn = (await screen.findByRole("button", {
      name: /一键落地/,
    })) as HTMLButtonElement;
    expect(launchBtn.disabled).toBe(true);
    expect(launchBtn.title).toContain("等待当前回复完成后可一键落地");

    expect(screen.queryByRole("button", { name: "停止" })).toBeNull();
    expect(screen.getByRole("button", { name: "停止生成" })).toBeTruthy();
  });

  it("IdeaExecuteModal 支持继承对话计划徽章、切换全量提炼与展示继承产物", async () => {
    const calls: Array<{ body: string }> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/brief")) {
        const bodyStr = String(init?.body || "{}");
        calls.push({ body: bodyStr });
        const parsed = JSON.parse(bodyStr) as { mode?: string };
        if (parsed.mode === "summary") {
          return {
            ok: true,
            status: 200,
            headers: new Headers({ "content-type": "application/json" }),
            json: async () => ({
              ok: true,
              title: "全量提炼方案",
              goal: "## 目标与交付物\n完整总结",
              workflow_id: "data_analysis",
              reason: "数据分析",
              attachments: [],
              session_artifacts: [{ name: "analysis.py", path: "outputs/s1/analysis.py", size: 1024 }],
              handoff_mode: "summary",
              plan_detected: true,
              message_count: 12,
              used_llm: true,
            }),
          } as unknown as Response;
        }
        return {
          ok: true,
          status: 200,
          headers: new Headers({ "content-type": "application/json" }),
          json: async () => ({
            ok: true,
            title: "继承计划任务",
            goal: "1. 第一步\n2. 第二步",
            workflow_id: "paper",
            reason: "已制定完整计划",
            attachments: [],
            session_artifacts: [{ name: "analysis.py", path: "outputs/s1/analysis.py", size: 1024 }],
            handoff_mode: "plan",
            plan_detected: true,
            message_count: 12,
            used_llm: true,
          }),
        } as unknown as Response;
      }
      return {
        ok: true,
        status: 200,
        headers: new Headers({ "content-type": "application/json" }),
        json: async () => ({}),
      } as unknown as Response;
    }) as typeof globalThis.fetch;

    const onLaunch = vi.fn(async () => {});
    render(
      <IdeaExecuteModal
        open
        sessionId="s1"
        draftMessages={[{ role: "user", content: "按计划执行" }]}
        pendingAttachments={[]}
        taskBusy={false}
        onClose={() => {}}
        onLaunch={onLaunch}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("brief-source-badge").textContent).toBe("已继承对话计划（锁定执行）");
    });
    expect(screen.getByText("共 12 条记录")).toBeTruthy();
    expect(screen.getByText("analysis.py")).toBeTruthy();

    fireEvent.click(screen.getByTestId("toggle-handoff-mode"));
    await waitFor(() => {
      expect(screen.getByTestId("brief-source-badge").textContent).toBe("AI 智能提炼");
    });
    expect(calls.some((c) => c.body.includes('"mode":"summary"'))).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: /立即启动执行/ }));
    await waitFor(() => expect(onLaunch).toHaveBeenCalledOnce());
    expect(onLaunch).toHaveBeenCalledWith(
      expect.objectContaining({
        goal: "## 目标与交付物\n完整总结",
        handoffMode: "summary",
        includeContext: true,
      }),
    );
  });
});
