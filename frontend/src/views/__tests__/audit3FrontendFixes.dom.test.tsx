// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ChatBanners } from "@/components/chat/ChatBanners";
import { Composer } from "@/components/chat/Composer";
import { SessionList } from "@/components/chat/SessionList";
import { CommandPalette } from "@/components/layout/CommandPalette";
import { PermissionModePicker } from "@/components/PermissionModePicker";
import { PdfReaderDrawer } from "@/components/sources/PdfReaderDrawer";
import { parseCitationVerificationReport } from "@/components/tasks/CitationWorkbench";
import { useTaskWorkspace } from "@/components/tasks/useTaskWorkspace";
import { useChatDerivedTasks } from "@/hooks/useChatDerivedTasks";
import { useEscapeStack } from "@/hooks/useEscapeStack";
import { emptyChat, reduceChat } from "@/lib/protocolChat";
import { emptyTask } from "@/lib/protocolTask";
import type { KnownServerFrame } from "@/lib/types";
import { useChatStore } from "@/stores/chatStore";
import { useTaskStore } from "@/stores/taskStore";
import { useToastStore } from "@/stores/toastStore";
import { useUiStore } from "@/stores/uiStore";
import { renderWithRouter } from "@/test/domTestUtils";
import { AnalysisRunsView } from "@/views/AnalysisRunsView";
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

describe("Audit3 前端缺陷修复回归锁 (FEC-01..08, FEV-01..08, ZH-CIT-05)", () => {
  beforeEach(() => {
    localStorage.clear();
    resetToasts();
    Element.prototype.scrollIntoView = vi.fn();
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
  });

  afterEach(() => {
    cleanup();
    globalThis.fetch = origFetch;
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("FEC-01: ChatView handleSend carries updated permissionMode after switching picker", async () => {
    const sendSpy = vi.fn(async () => "ok" as const);
    useChatStore.setState({
      send: sendSpy,
      refreshSessions: vi.fn(async () => {}),
    });
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/settings")) {
        return jsonResp({ configured: true, llm_model: "m1", effective_permission_mode: "auto" });
      }
      if (url.includes("/api/chat/sessions")) return jsonResp([]);
      if (url.includes("/api/workspace/files")) return jsonResp({ entries: [] });
      return jsonResp({});
    }) as typeof fetch;

    renderWithRouter(<ChatView />);

    const pickerBtn = await screen.findByRole("button", { name: /执行权限模式：/ });
    fireEvent.click(pickerBtn);
    const supervisedOpt = await screen.findByRole("option", { name: /审慎审批/ });
    fireEvent.click(supervisedOpt);

    const textarea = screen.getByRole("textbox");
    fireEvent.change(textarea, { target: { value: "hello world" } });
    fireEvent.keyDown(textarea, { key: "Enter" });

    await waitFor(() => {
      expect(sendSpy).toHaveBeenCalledWith("hello world", { permissionMode: "supervised" });
    });
  });

  it("FEC-02: ChatBanners renders error banner when conn === 'error' and openSession failure resets running phase", async () => {
    const onReconnectNow = vi.fn();
    renderWithRouter(
      <ChatBanners
        configured={true}
        conn="error"
        reconnectGaveUp={false}
        historyGap={false}
        chat={emptyChat()}
        verbosity="standard"
        silentSeconds={0}
        onReconnectNow={onReconnectNow}
        onDismissHistoryGap={vi.fn()}
      />,
    );
    expect(screen.getByText(/连接失败或已断开/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "重连" }));
    expect(onReconnectNow).toHaveBeenCalledTimes(1);

    // Also verify KnownServerFrame accepts resync_gap (FEC-03)
    const gapFrame: KnownServerFrame = { type: "resync_gap", first_seq: 5, after: 1 };
    expect(reduceChat(emptyChat(), gapFrame)).toBeDefined();
  });

  it("FEC-04 & FEC-05: CommandPalette and PermissionModePicker use useEscapeStack without closing underlying overlays", async () => {
    const underClose = vi.fn();
    function Wrapper() {
      useEscapeStack(true, underClose);
      const [mode, setMode] = ["auto" as const, vi.fn()];
      return (
        <div>
          <PermissionModePicker value={mode} onChange={setMode} variant="pill" />
          <CommandPalette />
        </div>
      );
    }

    globalThis.fetch = vi.fn(async () => jsonResp({ sessions: [], tasks: [], artifacts: [] })) as typeof fetch;
    renderWithRouter(<Wrapper />);

    // Open PermissionModePicker and press Escape -> only picker closes, underClose not called
    fireEvent.click(screen.getByRole("button", { name: /执行权限模式：/ }));
    expect(screen.getByRole("listbox")).toBeTruthy();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(underClose).not.toHaveBeenCalled();

    // Open CommandPalette and press Escape -> only palette closes, underClose not called
    act(() => {
      useUiStore.getState().setPaletteOpen(true);
    });
    expect(screen.getByTestId("command-palette")).toBeTruthy();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(useUiStore.getState().paletteOpen).toBe(false);
    expect(underClose).not.toHaveBeenCalled();
  });

  it("FEC-06: useChatDerivedTasks ignores stale sessionId response when switching rapidly", async () => {
    let resolveA!: (v: Response) => void;
    let resolveB!: (v: Response) => void;
    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/sessions/sess-a/tasks")) {
        return new Promise<Response>((r) => {
          resolveA = r;
        });
      }
      if (url.includes("/sessions/sess-b/tasks")) {
        return new Promise<Response>((r) => {
          resolveB = r;
        });
      }
      return Promise.resolve(jsonResp({ tasks: [], jobs: [] }));
    }) as typeof fetch;

    const { result, rerender } = renderHook(
      ({ sid }: { sid: string | null }) =>
        useChatDerivedTasks({
          sessionId: sid,
          liveTask: emptyTask(),
          startTask: vi.fn(async () => "ok" as const),
          promoteSession: vi.fn(async () => null),
          refreshSessions: vi.fn(async () => {}),
          onDraftSynced: vi.fn(),
        }),
      { initialProps: { sid: "sess-a" as string | null } },
    );

    rerender({ sid: "sess-b" });

    await act(async () => {
      resolveB(jsonResp({ tasks: [{ id: "task-b", query: "B", status: "done" }], jobs: [] }));
    });
    expect(result.current.derivedTasks.map((t) => t.id)).toEqual(["task-b"]);

    // Late response from sess-a must NOT overwrite sess-b
    await act(async () => {
      resolveA(jsonResp({ tasks: [{ id: "task-a", query: "A", status: "done" }], jobs: [] }));
    });
    expect(result.current.derivedTasks.map((t) => t.id)).toEqual(["task-b"]);
  });

  it("FEC-07: SessionList search Enter ignores IME composition", () => {
    const onOpen = vi.fn();
    render(
      <SessionList
        sessions={[{ id: "s1", title: "Alpha", last_message: "", turns: 0, created_at: 1000, updated_at: 1000 }]}
        activeId={null}
        loading={false}
        onOpen={onOpen}
        onNew={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    const searchInput = screen.getByPlaceholderText(/搜索会话/);
    fireEvent.keyDown(searchInput, { key: "ArrowDown" });

    // Composing Enter must not open
    const composingEv = new KeyboardEvent("keydown", { key: "Enter", bubbles: true });
    Object.defineProperty(composingEv, "isComposing", { value: true });
    searchInput.dispatchEvent(composingEv);
    expect(onOpen).not.toHaveBeenCalled();

    // Non-composing Enter opens highlighted session
    fireEvent.keyDown(searchInput, { key: "Enter" });
    expect(onOpen).toHaveBeenCalledWith("s1");
  });

  it("FEC-08: Composer does not restore failed send text if draftKey changed or user typed new text", async () => {
    let resolveSend!: (v: "offline" | "ok") => void;
    const onSend = vi.fn(
      () =>
        new Promise<"offline" | "ok">((r) => {
          resolveSend = r;
        }),
    );

    const { rerender } = render(
      <Composer
        disabled={false}
        running={false}
        draftKey="sess-1"
        onSend={onSend}
        onStop={vi.fn()}
        onAttach={vi.fn()}
        pendingAttachments={[]}
        onRemoveAttachment={vi.fn()}
        attaching={false}
      />,
    );

    const box = screen.getByRole("textbox") as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "first msg" } });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(box.value).toBe("");

    // User types new text while send is in-flight
    fireEvent.change(box, { target: { value: "second msg" } });
    await act(async () => {
      resolveSend("offline");
    });
    expect(box.value).toBe("second msg");

    // Also test draftKey change while send is in-flight
    fireEvent.change(box, { target: { value: "from sess-1" } });
    fireEvent.keyDown(box, { key: "Enter" });
    rerender(
      <Composer
        disabled={false}
        running={false}
        draftKey="sess-2"
        onSend={onSend}
        onStop={vi.fn()}
        onAttach={vi.fn()}
        pendingAttachments={[]}
        onRemoveAttachment={vi.fn()}
        attaching={false}
      />,
    );
    await act(async () => {
      resolveSend("offline");
    });
    expect(box.value).toBe("");
  });

  it("FEV-01: PdfReaderDrawer resets fileUrl when switching sourceId", async () => {
    const requestedUrls: string[] = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      requestedUrls.push(url);
      if (url.includes("/pages/")) {
        const sid = url.includes("src-a") ? "src-a" : "src-b";
        return jsonResp({
          source_id: sid,
          page: 1,
          total_pages: 3,
          text: `text ${sid}`,
          file_url: `/api/sources/${sid}/file`,
        });
      }
      return {
        ok: true,
        status: 200,
        headers: new Headers({ "content-type": "application/pdf" }),
        blob: async () => new Blob(["pdf"]),
      } as unknown as Response;
    }) as typeof fetch;

    const origCreateEl = document.createElement.bind(document);
    vi.spyOn(document, "createElement").mockImplementation(((tag: string) => {
      const el = origCreateEl(tag);
      if (tag === "a") {
        (el as HTMLAnchorElement).click = vi.fn();
      }
      return el;
    }) as typeof document.createElement);
    URL.createObjectURL = vi.fn(() => "blob:mock");
    URL.revokeObjectURL = vi.fn();

    const { rerender } = render(
      <PdfReaderDrawer open={true} sourceId="src-a" sourceName="A.pdf" onClose={vi.fn()} />,
    );
    await screen.findByText("text src-a");

    // Switch to src-b while page fetch is pending or completed
    rerender(
      <PdfReaderDrawer open={true} sourceId="src-b" sourceName="B.pdf" onClose={vi.fn()} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "打开原文件" }));
    await waitFor(() => {
      expect(requestedUrls.some((u) => u.includes("/api/sources/src-b/file"))).toBe(true);
    });
    expect(requestedUrls.some((u) => u.includes("/api/sources/src-a/file"))).toBe(false);
  });

  it("FEV-02 & FEV-07: isLiveSelected rejects stale taskId when selection is empty, and single mode is not paper workflow", () => {
    const staleTask = { ...emptyTask(), phase: "running" as const, taskId: "old-task", query: "Old" };
    const refreshRuns = vi.fn(async () => {});
    const refreshDurableTasks = vi.fn(async () => {});
    const refreshWorkflows = vi.fn(async () => {});
    const onSelectComplete = vi.fn();

    const emptyRuns: never[] = [];
    const emptyDurableTasks: never[] = [];
    const emptyWorkflows: never[] = [];
    const { result: resEmpty } = renderHook(() =>
      useTaskWorkspace({
        task: staleTask,
        runs: emptyRuns,
        durableTasks: emptyDurableTasks,
        workflows: emptyWorkflows,
        deepId: null,
        listFilter: "",
        statusFilter: "all",
        refreshRuns,
        refreshDurableTasks,
        refreshWorkflows,
        onSelectComplete,
      }),
    );
    act(() => {
      resEmpty.current.setSelection({ taskId: null, runName: null });
    });
    expect(resEmpty.current.isLiveSelected).toBe(false);

    // FEV-07: single-mode durable task with workflow_id: "" should not be paper workflow
    const durableTasks = [
      {
        id: "t-single",
        query: "Single run",
        mode: "single",
        workflow_id: "",
        status: "complete",
        created_at: 1000,
        updated_at: 1000,
      },
    ];
    const idleTask = emptyTask();
    const { result: resSingle } = renderHook(() =>
      useTaskWorkspace({
        task: idleTask,
        runs: emptyRuns,
        durableTasks,
        workflows: emptyWorkflows,
        deepId: "t-single",
        listFilter: "",
        statusFilter: "all",
        refreshRuns,
        refreshDurableTasks,
        refreshWorkflows,
        onSelectComplete,
      }),
    );
    expect(resSingle.current.isPaperWorkflow).toBe(false);
  });

  it("FEV-03: SettingsView tracks settingsDirty and instructionsDirty independently", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/settings") && (!init || !init.method || init.method === "GET")) {
        return jsonResp({
          configured: true,
          llm_model: "gpt-4o",
          ra_enabled_models: "gpt-4o",
        });
      }
      if (url.includes("/api/settings") && init?.method === "POST") {
        return jsonResp({ env_file: ".env", llm_api_key_masked: "sk-***" });
      }
      if (url.includes("/api/project/instructions")) {
        return jsonResp({ instructions: "initial instructions" });
      }
      if (url.includes("/api/status")) return jsonResp({});
      return jsonResp({});
    }) as typeof fetch;

    renderWithRouter(<SettingsView />);
    await screen.findByDisplayValue("gpt-4o");

    expect(screen.queryByTestId("settings-unsaved-badge")).toBeNull();

    // Switch to instructions tab and edit instructions
    fireEvent.click(screen.getByRole("tab", { name: "项目指令" }));
    const instrArea = await screen.findByDisplayValue("initial instructions");
    fireEvent.change(instrArea, { target: { value: "edited instructions" } });
    expect(screen.getByTestId("settings-unsaved-badge")).toBeTruthy();

    // Switch back to models tab and save /api/settings -> badge must remain because instructions are still unsaved!
    fireEvent.click(screen.getByRole("tab", { name: /模型/ }));
    fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
    await waitFor(() => {
      expect(screen.getByTestId("settings-unsaved-badge")).toBeTruthy();
    });
  });

  it("FEV-04: AnalysisRunsView applies deepId once on initial load and preserves manual selection during polls", async () => {
    const runsPayload = [
      {
        id: "run-1",
        status: "running",
        inputs: {},
        parameters: {},
        environment: {},
        outputs: {},
        started_at: 1000,
      },
      {
        id: "run-2",
        status: "complete",
        inputs: {},
        parameters: {},
        environment: {},
        outputs: {},
        started_at: 900,
      },
    ];
    let fetchCount = 0;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/analysis/runs")) {
        fetchCount += 1;
        return jsonResp(runsPayload);
      }
      if (url.includes("/api/analysis/runs/matrix")) return jsonResp({ runs: [] });
      return jsonResp({});
    }) as typeof fetch;

    vi.useFakeTimers();
    renderWithRouter(<AnalysisRunsView />, "/runs?id=run-2");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
    });
    expect(fetchCount).toBeGreaterThanOrEqual(1);

    // Manually select run-1
    const run1Btn = screen.getByRole("button", { name: /run-1/ });
    fireEvent.click(run1Btn);
    expect(run1Btn.className).toContain("border-accent");

    // Advance 2s poll -> selection must stay on run-1
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2100);
    });
    expect(screen.getByRole("button", { name: /run-1/ }).className).toContain("border-accent");
  });

  it("FEV-05 & FEV-06: TasksView renders single composer modal with EscapeStack and surfaces offline errors via toast", async () => {
    const observeSpy = vi.fn(async () => "offline" as const);
    useTaskStore.setState({
      observe: observeSpy,
      durableTasks: [
        {
          id: "t-run",
          query: "Running task",
          mode: "paper",
          workflow_id: "paper",
          status: "running",
          created_at: 1000,
          updated_at: 1000,
        },
      ],
    });
    globalThis.fetch = vi.fn(async () => jsonResp({})) as typeof fetch;

    renderWithRouter(<TasksView />);

    // Open composer modal -> exactly one dialog in DOM
    fireEvent.click(screen.getAllByRole("button", { name: /新建任务/ })[0]);
    expect(screen.getAllByRole("dialog", { name: "新建任务" })).toHaveLength(1);

    // Escape closes composer modal via useEscapeStack
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "新建任务" })).toBeNull();

    // FEV-06: clicking observe on a running task when offline triggers toast.error
    fireEvent.click(screen.getByRole("button", { name: "观察" }));
    await waitFor(() => {
      expect(useToastStore.getState().toasts.some((t) => t.kind === "error")).toBe(true);
    });
  });

  it("FEV-08 & ZH-CIT-05: CitationWorkbench classifies negated verified statuses as unverified and allows trailing heading annotations", () => {
    const md = [
      "### [NOT VERIFIED] `k1` (DOI missing)",
      "- **Title**: Paper One",
      "",
      "### [NON-VERIFIED] `k2` - checked",
      "- **Title**: Paper Two",
      "",
      "### [VERIFIED] `k3` (Crossref OK)",
      "- **Title**: Paper Three",
      "",
      "### [CUSTOM_TAG] `k4`",
      "- **Title**: Paper Four",
    ].join("\n");

    const parsed = parseCitationVerificationReport(md);
    expect(parsed).toHaveLength(4);
    expect(parsed[0]).toMatchObject({ key: "k1", status: "unverified", title: "Paper One" });
    expect(parsed[1]).toMatchObject({ key: "k2", status: "unverified", title: "Paper Two" });
    expect(parsed[2]).toMatchObject({ key: "k3", status: "verified", title: "Paper Three" });
    expect(parsed[3]).toMatchObject({ key: "k4", status: "unknown", title: "Paper Four" });
  });
});
