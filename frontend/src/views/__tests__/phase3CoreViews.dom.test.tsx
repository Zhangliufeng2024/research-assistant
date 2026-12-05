// @vitest-environment jsdom
/* Phase 3 核心视图与交互回归锁：
 * 1) SettingsView：GET /api/settings 失败展示错误横幅+重试且禁用保存；refreshStatusOnly 不覆盖未保存表单；
 * 2) TasksView：新 taskId 连接刷新 durableTasks 且不被 runs[0] 劫持；isPaperWorkflow 门禁重跑/续跑动作；
 * 3) StageRerunModal：taskId 路径下 POST 成功但 WS observe 返回 offline 时关闭弹窗并弹提示；
 * 4) ChatView / Composer / MessageList：reject 兜底不未捕获；__new__→sid 保留未发送文本；跨会话 key 隔离状态。 */
import { createRef } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { Composer } from "@/components/chat/Composer";
import { MessageList } from "@/components/chat/MessageList";
import { StageRerunModal } from "@/components/tasks/StageRerunModal";
import { emptyChat } from "@/lib/protocolChat";
import { emptyTask } from "@/lib/protocolTask";
import type { ChatState } from "@/lib/types";
import { useChatStore } from "@/stores/chatStore";
import { usePrefsStore } from "@/stores/prefsStore";
import { NEW_DRAFT_KEY, useSessionStore } from "@/stores/sessionStore";
import { useTaskStore } from "@/stores/taskStore";
import { useToastStore } from "@/stores/toastStore";
import { useUiStore } from "@/stores/uiStore";
import { renderWithRouter } from "@/test/domTestUtils";
import { ChatView } from "@/views/ChatView";
import { SettingsView } from "@/views/SettingsView";
import { TasksView } from "@/views/TasksView";

const origFetch = globalThis.fetch;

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

beforeEach(() => {
  localStorage.clear();
  resetToasts();
  useUiStore.setState({
    paletteOpen: false,
    sessionDrawerOpen: false,
    inspectorDrawerOpen: false,
    railCollapsed: false,
    inspectorOpen: false,
    wideLayout: true,
    composerFocusTick: 0,
  });
  usePrefsStore.setState({ verbosity: "standard", hydrated: true });
  useSessionStore.setState({ drafts: {}, anchors: {} });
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
    task: emptyTask(),
    lastSeq: 0,
    runs: [],
    runsLoading: false,
    durableTasks: [],
    durableLoading: false,
    workflows: [],
    workflowsLoading: false,
  });
});

afterEach(() => {
  cleanup();
  globalThis.fetch = origFetch;
  localStorage.clear();
  resetToasts();
  vi.restoreAllMocks();
});

describe("SettingsView 加载错误保护与仅刷新状态", () => {
  it("GET /api/settings 失败时展示错误横幅并禁用保存，点击重试后恢复", async () => {
    let failSettings = true;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/settings") {
        if (failSettings) return jsonResp({ detail: "读取配置文件权限不足" }, 500);
        return jsonResp({
          configured: true,
          llm_provider: "openai",
          llm_model: "gpt-4o",
          llm_base_url: "https://api.openai.com/v1",
          llm_api_key: "sk-1***9",
        });
      }
      if (url === "/api/status") {
        return jsonResp({ model: "gpt-4o", provider: "openai", active_tasks: 0 });
      }
      if (url === "/api/project/instructions") return jsonResp({ instructions: "" });
      return jsonResp({});
    }) as typeof globalThis.fetch;

    render(
      <MemoryRouter>
        <SettingsView />
      </MemoryRouter>,
    );

    const banner = await screen.findByTestId("settings-load-error");
    expect(banner.textContent).toContain("读取配置文件权限不足");
    const saveBtn = screen.getByRole("button", { name: "保存配置" }) as HTMLButtonElement;
    expect(saveBtn.disabled).toBe(true);

    failSettings = false;
    fireEvent.click(screen.getByRole("button", { name: "重试" }));

    await waitFor(() => expect(screen.queryByTestId("settings-load-error")).toBeNull());
    expect((screen.getByRole("button", { name: "保存配置" }) as HTMLButtonElement).disabled).toBe(false);
    expect(await screen.findByDisplayValue("gpt-4o")).toBeTruthy();
  });

  it("点击「刷新状态」仅刷新 /api/status，不覆盖其他标签页的未保存编辑", async () => {
    let settingsCalls = 0;
    let statusCalls = 0;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/settings") {
        settingsCalls += 1;
        return jsonResp({
          configured: true,
          llm_provider: "openai",
          llm_model: "gpt-4o",
          llm_base_url: "https://api.openai.com/v1",
          llm_api_key: "sk-1***9",
        });
      }
      if (url === "/api/status") {
        statusCalls += 1;
        return jsonResp({
          model: statusCalls > 1 ? "gpt-4o-updated" : "gpt-4o",
          provider: "openai",
          active_tasks: statusCalls,
        });
      }
      if (url === "/api/project/instructions") return jsonResp({ instructions: "" });
      return jsonResp({});
    }) as typeof globalThis.fetch;

    render(
      <MemoryRouter>
        <SettingsView />
      </MemoryRouter>,
    );

    const modelInput = (await screen.findByDisplayValue("gpt-4o")) as HTMLInputElement;
    fireEvent.change(modelInput, { target: { value: "my-unsaved-model" } });

    fireEvent.click(screen.getByRole("tab", { name: "运行状态" }));
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" }));

    await waitFor(() => expect(screen.getByText("gpt-4o-updated")).toBeTruthy());
    expect(settingsCalls).toBe(1);
    expect(statusCalls).toBe(2);

    fireEvent.click(screen.getByRole("tab", { name: "模型与分级" }));
    expect(screen.getByDisplayValue("my-unsaved-model")).toBeTruthy();
  });
});

describe("TasksView 选区防劫持与 isPaperWorkflow 门禁", () => {
  it("新 task.taskId 连接时主动刷新 durableTasks 且不回跳到 runs[0]，并按 workflow_id 门禁论文动作", async () => {
    const refreshRuns = vi.fn(async () => {});
    let durableList: Array<{
      id: string;
      query: string;
      mode: string;
      workflow_id: string;
      status: string;
      created_at: number;
      updated_at: number;
      output_dir: string | null;
    }> = [];

    const refreshDurableTasks = vi.fn(async () => {
      useTaskStore.setState({ durableTasks: durableList });
    });

    useTaskStore.setState({
      runs: [
        {
          name: "run-old",
          query: "旧论文任务",
          mode: "pipeline",
          status: "complete",
          stage: null,
          created_at: 100,
          updated_at: 200,
          paper: null,
        },
      ],
      durableTasks: [],
      refreshRuns,
      refreshDurableTasks,
      refreshWorkflows: vi.fn(async () => {}),
    });

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/papers/")) {
        return jsonResp({
          name: "run-da",
          topic: "数据分析",
          date: "2026-12-05",
          status: "success",
          title: "滞回曲线分析",
          word_count: 500,
          figures_count: 1,
          citations_count: 0,
          files: { figures: ["figures/fig1.png"] },
          summary_content: "摘要内容",
          progress_content: "",
        });
      }
      if (url.includes("/events")) return jsonResp({ total: 0, events: [] });
      if (url.startsWith("/api/workspace/file")) {
        if (url.includes("fig1.png")) {
          return {
            ok: true,
            status: 200,
            headers: new Headers({ "content-type": "image/png" }),
            blob: async () => new Blob(["png"]),
          } as unknown as Response;
        }
        return jsonResp({ kind: "text", content: "{}" });
      }
      return jsonResp([]);
    }) as typeof globalThis.fetch;

    URL.createObjectURL = vi.fn(() => "blob:fig");
    URL.revokeObjectURL = vi.fn();

    renderWithRouter(<TasksView />);
    expect(refreshDurableTasks).toHaveBeenCalledTimes(1);

    // 连接一个尚不在 durableTasks 中的新 taskId（data_analysis 非论文流）
    durableList = [
      {
        id: "t-da-1",
        query: "新数据分析任务",
        mode: "workflow:data_analysis",
        workflow_id: "data_analysis",
        status: "complete",
        created_at: 300,
        updated_at: 310,
        output_dir: "writing_outputs/run-da",
      },
    ];

    act(() => {
      useTaskStore.setState({
        task: { ...emptyTask(), phase: "done", taskId: "t-da-1", query: "新数据分析任务" },
      });
    });

    await waitFor(() => expect(refreshDurableTasks).toHaveBeenCalledTimes(2));
    // 选区停留在新任务及其产物上，而非被劫持回 runs[0]（旧论文任务）
    await waitFor(() => expect(screen.getByRole("heading", { name: "滞回曲线分析" })).toBeTruthy());

    // 非论文工作流：StageStepper、断点续跑、图表重制、重跑质量门控 均应被门禁隐藏
    expect(screen.queryByRole("button", { name: "断点续跑" })).toBeNull();
    expect(screen.queryByRole("button", { name: "重制" })).toBeNull();
    expect(screen.queryByRole("button", { name: /重跑质量门控/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "从此阶段重跑" })).toBeNull();

    // 切换为论文工作流记录，上述动作全部可见
    durableList = [
      {
        id: "t-paper-1",
        query: "新论文任务",
        mode: "pipeline",
        workflow_id: "paper",
        status: "complete",
        created_at: 400,
        updated_at: 410,
        output_dir: "writing_outputs/run-da",
      },
    ];
    act(() => {
      useTaskStore.setState({
        durableTasks: durableList,
        task: { ...emptyTask(), phase: "done", taskId: "t-paper-1", query: "新论文任务" },
      });
    });

    await waitFor(() => expect(screen.getByRole("button", { name: "断点续跑" })).toBeTruthy());
    expect(screen.getByRole("button", { name: "重制" })).toBeTruthy();
    expect(screen.getByRole("button", { name: /重跑质量门控/ })).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "从此阶段重跑" }).length).toBeGreaterThan(0);
  });
});

describe("StageRerunModal 后台启动但 WS offline 兜底", () => {
  it("有 taskId 时若 observe 返回 offline，关闭弹窗并提示后台已启动，避免重复重跑", async () => {
    const rerunFromStage = vi.fn(async () => "offline" as const);
    useTaskStore.setState({ rerunFromStage });
    const onClose = vi.fn();
    const onSubmitted = vi.fn();

    render(
      <StageRerunModal
        open={true}
        stage="gates"
        taskId="task-123"
        resumeRun="run-123"
        onClose={onClose}
        onSubmitted={onSubmitted}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "确认重跑" }));

    await waitFor(() => expect(rerunFromStage).toHaveBeenCalledOnce());
    await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
    expect(onSubmitted).toHaveBeenCalledOnce();
    expect(
      useToastStore
        .getState()
        .toasts.some((t) => t.kind === "info" && t.message.includes("后台启动")),
    ).toBe(true);
  });

  it("无 taskId 时返回 offline 仍保留弹窗并提示连接错误", async () => {
    const rerunFromStage = vi.fn(async () => "offline" as const);
    useTaskStore.setState({ rerunFromStage });
    const onClose = vi.fn();

    render(
      <StageRerunModal
        open={true}
        stage="gates"
        resumeRun="run-only"
        onClose={onClose}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "确认重跑" }));

    await waitFor(() => expect(screen.getByText("无法建立与服务端的连接")).toBeTruthy());
    expect(onClose).not.toHaveBeenCalled();
  });
});

describe("ChatView / Composer / MessageList 健壮性与状态隔离", () => {
  it("ChatView 中 promoteSession 与 refreshSessions reject 时捕获并弹 toast.error", async () => {
    const promoteSession = vi.fn(async () => {
      throw new Error("后台队列服务异常");
    });
    const refreshSessions = vi.fn(async () => {
      throw new Error("会话列表不可用");
    });
    const send = vi.fn(async () => "ok" as const);

    useChatStore.setState({
      chat: {
        ...emptyChat(),
        sessionId: "s-chat-1",
        items: [{ kind: "user", text: "想做一个对比实验", t: 1 }],
      },
      sessions: [
        {
          id: "s-chat-1",
          title: "实验讨论",
          last_message: "想做一个对比实验",
          turns: 1,
          created_at: 1,
          updated_at: 2,
        },
      ],
      promoteSession,
      refreshSessions,
      send,
    });
    useTaskStore.setState({
      task: { ...emptyTask(), phase: "running", taskId: "t-busy" },
    });

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/settings") return jsonResp({ configured: true });
      if (url === "/api/workspace") return jsonResp({ root: "D:/ws", name: "ws", output_folder: null, has_git: false });
      if (url.endsWith("/brief")) {
        return jsonResp({
          ok: true,
          title: "实验方案",
          goal: "运行对比实验脚本",
          workflow_id: "single",
          reason: "快速",
          attachments: [],
          used_llm: false,
        });
      }
      return jsonResp({ tasks: [], jobs: [] });
    }) as typeof globalThis.fetch;

    renderWithRouter(<ChatView />, "/chat/s-chat-1");

    // 1) 发送消息后 refreshSessions reject -> 应由 catch 转为 toast.error
    const box = await screen.findByRole("textbox");
    fireEvent.change(box, { target: { value: "补充一个指标" } });
    fireEvent.click(screen.getByRole("button", { name: "发送消息" }));

    await waitFor(() =>
      expect(
        useToastStore
          .getState()
          .toasts.some((t) => t.kind === "error" && t.message.includes("会话列表不可用")),
      ).toBe(true),
    );

    // 2) 一键落地中 promoteSession reject -> 应由 handleLaunchExecution try/catch 转为 toast.error
    fireEvent.click(screen.getByRole("button", { name: /一键落地/ }));
    const launchBtn = await screen.findByRole("button", { name: "加入后台队列" });
    fireEvent.click(launchBtn);

    await waitFor(() =>
      expect(
        useToastStore
          .getState()
          .toasts.some((t) => t.kind === "error" && t.message.includes("后台队列服务异常")),
      ).toBe(true),
    );
  });

  it("Composer 从 __new__ 过渡到真实 sid 且目标草稿为空时保留未发送文本", () => {
    const baseProps = {
      running: false,
      pendingAttachments: [],
      attaching: false,
      onSend: vi.fn(() => "ok" as const),
      onAttach: vi.fn(),
      onRemoveAttachment: vi.fn(),
    };

    const view = render(<Composer {...baseProps} draftKey={NEW_DRAFT_KEY} />);
    const box = screen.getByRole("textbox") as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "尚未发送的重要草稿" } });
    expect(box.value).toBe("尚未发送的重要草稿");

    view.rerender(<Composer {...baseProps} draftKey="sid-created-1" />);
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("尚未发送的重要草稿");
    expect(useSessionStore.getState().getDraft("sid-created-1")).toBe("尚未发送的重要草稿");

    // 切换到另一已有草稿的会话应正常恢复目标会话草稿
    useSessionStore.getState().setDraft("sid-other", "另一个会话的草稿");
    view.rerender(<Composer {...baseProps} draftKey="sid-other" />);
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("另一个会话的草稿");
  });

  it("MessageList 以 sessionKey 隔离 React key，切换会话不泄漏编辑态与折叠态", () => {
    const ref = createRef<HTMLDivElement>();
    const makeChat = (sid: string, label: string): ChatState => ({
      ...emptyChat(),
      sessionId: sid,
      items: [
        { kind: "user", text: `${label}-提问`, t: 100 },
        { kind: "text", text: `${label}-思考`, t: 101, channel: "thought" },
        { kind: "tool", ref: "card-1", t: 102 },
      ],
      cards: {
        "card-1": {
          id: "card-1",
          tool: "read_file",
          args: { file_path: `${label}.txt` },
          status: "ok",
          preview: `${label}-结果预览`,
          files: [],
          t: 102,
        },
      },
    });

    const commonProps = {
      containerRef: ref,
      opsEnabled: true,
      onOpenFile: vi.fn(),
      onPickSuggestion: vi.fn(),
      onCopyMessage: vi.fn(),
      onRegenerate: vi.fn(),
      onEditSubmit: vi.fn(async () => "ok" as const),
    };

    const view = render(<MessageList chat={makeChat("s-a", "A")} {...commonProps} />);

    // 在会话 A 中：进入 UserBubble 编辑态 + 展开 ThinkingBlock + 展开 ToolCardView
    fireEvent.click(screen.getByRole("button", { name: "编辑重发" }));
    expect(screen.getByDisplayValue("A-提问")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /思考/ }));
    expect(screen.getByText("A-思考")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /读取文件/ }));
    expect(screen.getByText("A-结果预览")).toBeTruthy();

    // 切换到会话 B（相同时间戳与下标）
    view.rerender(<MessageList chat={makeChat("s-b", "B")} {...commonProps} />);

    // 会话 B 不应处于编辑态，且 ThinkingBlock 与 ToolCardView 均应处于初始折叠态
    expect(screen.queryByDisplayValue("A-提问")).toBeNull();
    expect(screen.queryByDisplayValue("B-提问")).toBeNull();
    expect(screen.getByText("B-提问")).toBeTruthy();
    expect(screen.queryByText("B-结果预览")).toBeNull();
    expect(
      screen.getByRole("button", { name: /思考/ }).getAttribute("aria-expanded"),
    ).toBe("false");
  });
});
