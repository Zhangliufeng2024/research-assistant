// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ChatExecutionPanel } from "@/components/chat/ChatExecutionPanel";
import { useChatDerivedTasks } from "@/hooks/useChatDerivedTasks";
import { api } from "@/lib/api";
import { emptyTask } from "@/lib/protocolTask";
import { useTaskStore } from "@/stores/taskStore";
import { useToastStore } from "@/stores/toastStore";
import { useUiStore } from "@/stores/uiStore";
import { renderWithRouter } from "@/test/domTestUtils";
import { TasksView } from "@/views/TasksView";

function resetToasts() {
  for (const t of useToastStore.getState().toasts) {
    useToastStore.getState().dismiss(t.id);
  }
}

beforeEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
  resetToasts();
  useUiStore.setState({
    inspectorOpen: false,
    inspectorDrawerOpen: false,
    wideLayout: true,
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
    workflows: [{ id: "paper", title: "论文流水线", description: "", steps: [] }],
    workflowsLoading: false,
    refreshRuns: vi.fn(async () => {}),
    refreshDurableTasks: vi.fn(async () => {}),
    refreshWorkflows: vi.fn(async () => {}),
  });
});

afterEach(() => {
  cleanup();
  resetToasts();
  vi.restoreAllMocks();
});

describe("TasksView · 删除历史任务", () => {
  it("运行中任务禁用删除按钮；已完成/失败任务弹出二次确认，默认不勾选删除输出目录", async () => {
    vi.spyOn(api, "get").mockImplementation(async (url: string) => {
      if (url.includes("/api/scheduler/jobs")) return [];
      if (url.includes("/api/runs/")) return { total: 0, events: [] };
      if (url.includes("/api/tasks/") && url.includes("/events")) return { events: [] };
      if (url.includes("plan.json")) throw new Error("404");
      return {};
    });
    const delSpy = vi.spyOn(api, "del").mockResolvedValue({
      ok: true,
      task_id: "t-failed",
      output_deleted: false,
    });

    useTaskStore.setState({
      durableTasks: [
        {
          id: "t-running",
          query: "正在运行的研究",
          mode: "pipeline",
          workflow_id: "paper",
          status: "running",
          created_at: 200,
          updated_at: 200,
          output_dir: "writing_outputs/run-live",
        },
        {
          id: "t-failed",
          query: "历史失败任务",
          mode: "pipeline",
          workflow_id: "paper",
          status: "failed",
          created_at: 100,
          updated_at: 100,
          output_dir: "writing_outputs/run-old",
        },
      ],
    });

    renderWithRouter(<TasksView />);

    const runningDelBtn = await screen.findByRole("button", { name: "删除任务 正在运行的研究" });
    expect((runningDelBtn as HTMLButtonElement).disabled).toBe(true);
    expect(runningDelBtn.getAttribute("title")).toContain("运行中");

    const failedDelBtn = screen.getByRole("button", { name: "删除任务 历史失败任务" });
    expect((failedDelBtn as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(failedDelBtn);

    const dialog = await screen.findByRole("alertdialog", { name: "删除历史任务？" });
    expect(dialog.textContent).toContain("历史失败任务");

    const checkbox = screen.getByRole("checkbox") as HTMLInputElement;
    expect(checkbox.checked).toBe(false);

    fireEvent.click(screen.getByRole("button", { name: "确认删除" }));

    await waitFor(() => {
      expect(delSpy).toHaveBeenCalledWith("/api/tasks/t-failed");
    });
    await waitFor(() => {
      expect(screen.queryByText("历史失败任务")).toBeNull();
    });
    expect(
      useToastStore.getState().toasts.some((t) => t.kind === "success" && t.message.includes("删除")),
    ).toBe(true);
  });

  it("勾选「同时删除该任务的输出目录文件」时携带 delete_output=true 并同步清理关联运行", async () => {
    vi.spyOn(api, "get").mockImplementation(async (url: string) => {
      if (url.includes("/api/scheduler/jobs")) return [];
      if (url.includes("/api/runs/")) return { total: 0, events: [] };
      if (url.includes("/api/tasks/") && url.includes("/events")) return { events: [] };
      if (url.includes("/api/papers/")) {
        return {
          name: "run-done",
          topic: "topic",
          date: "2026-12-12",
          status: "complete",
          title: "已完成论文",
          word_count: 800,
          figures_count: 1,
          citations_count: 5,
          files: {},
          summary_content: "",
          progress_content: "",
        };
      }
      return {};
    });
    const delSpy = vi.spyOn(api, "del").mockResolvedValue({
      ok: true,
      task_id: "t-done",
      output_deleted: true,
    });

    useTaskStore.setState({
      runs: [
        {
          name: "run-done",
          query: "已完成论文任务",
          mode: "pipeline",
          status: "complete",
          stage: "finalize",
          created_at: 100,
          updated_at: 100,
          paper: {
            name: "run-done",
            topic: "topic",
            date: "2026-12-12",
            status: "complete",
            title: "已完成论文",
            word_count: 800,
            figures_count: 1,
            citations_count: 5,
          },
        },
      ],
      durableTasks: [
        {
          id: "t-done",
          query: "已完成论文任务",
          mode: "pipeline",
          workflow_id: "paper",
          status: "complete",
          created_at: 100,
          updated_at: 100,
          output_dir: "writing_outputs/run-done",
        },
      ],
    });

    renderWithRouter(<TasksView />);

    const delBtn = await screen.findByRole("button", { name: "删除任务 已完成论文" });
    fireEvent.click(delBtn);

    const checkbox = (await screen.findByRole("checkbox")) as HTMLInputElement;
    expect(checkbox.checked).toBe(false);
    fireEvent.click(checkbox);
    expect(checkbox.checked).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "确认删除" }));

    await waitFor(() => {
      expect(delSpy).toHaveBeenCalledWith("/api/tasks/t-done?delete_output=true");
    });
    await waitFor(() => {
      expect(useTaskStore.getState().durableTasks).toHaveLength(0);
      expect(useTaskStore.getState().runs).toHaveLength(0);
    });
    expect(await screen.findByText("暂无历史任务")).toBeTruthy();
  });

  it("删除任务后 ChatExecutionPanel 同步移除已删任务而不残留报错", async () => {
    vi.spyOn(api, "get").mockImplementation(async (url: string) => {
      if (url.includes("/api/chat/sessions/sess-1/tasks")) {
        return {
          tasks: [
            {
              id: "t-chat-1",
              title: "会话派生任务",
              query: "会话派生任务",
              mode: "workflow:research_sprint",
              workflow_id: "research_sprint",
              status: "complete",
              error: "",
              created_at: 100,
              updated_at: 100,
              finished_at: 110,
              output_dir_rel: null,
              steps: [],
              artifacts: [],
            },
          ],
          jobs: [],
        };
      }
      return {};
    });
    vi.spyOn(api, "del").mockResolvedValue({
      ok: true,
      task_id: "t-chat-1",
      output_deleted: false,
    });

    function Harness() {
      const { derivedTasks, derivedJobs, handleBringTaskToChat } = useChatDerivedTasks({
        sessionId: "sess-1",
        liveTask: emptyTask(),
        startTask: vi.fn(async () => "ok" as const),
        promoteSession: vi.fn(async () => null),
        refreshSessions: vi.fn(async () => {}),
        onDraftSynced: vi.fn(),
      });
      return (
        <ChatExecutionPanel
          tasks={derivedTasks}
          jobs={derivedJobs}
          liveTask={emptyTask()}
          onObserve={vi.fn()}
          onStop={vi.fn()}
          onSteer={vi.fn()}
          onRespondApproval={vi.fn()}
          onOpenFile={vi.fn()}
          onBringToChat={handleBringTaskToChat}
        />
      );
    }

    renderWithRouter(<Harness />);
    expect(await screen.findByText("会话派生任务")).toBeTruthy();

    await useTaskStore.getState().deleteTask("t-chat-1");

    await waitFor(() => {
      expect(screen.queryByText("会话派生任务")).toBeNull();
    });
  });

  it("超长多行 query 删除弹窗截断首行且具备高度滚动约束", async () => {
    const longQuery = `${"第一行超长标题".repeat(25)}\n${"后续报告正文内容\n".repeat(120)}`;
    useTaskStore.setState({
      runs: [],
      durableTasks: [
        {
          id: "t-long",
          query: longQuery,
          mode: "pipeline",
          workflow_id: "paper",
          status: "failed",
          created_at: 100,
          updated_at: 100,
          output_dir: null,
        },
      ],
    });

    renderWithRouter(<TasksView />);
    const delBtn = await screen.findByRole("button", { name: "删除" });
    fireEvent.click(delBtn);

    const dialog = await screen.findByRole("alertdialog", { name: "删除历史任务？" });
    expect(dialog.className).toContain("max-h-[85vh]");
    expect(dialog.textContent || "").not.toContain("后续报告正文内容");
    expect(dialog.textContent || "").toContain("…");
  });

  it("纯磁盘旧运行记录也渲染删除按钮并调用 DELETE /api/papers/:name", async () => {
    vi.spyOn(api, "get").mockImplementation(async (url: string) => {
      if (url.includes("/api/scheduler/jobs")) return [];
      if (url.includes("/api/runs/")) return { total: 0, events: [] };
      return {};
    });
    const delSpy = vi.spyOn(api, "del").mockResolvedValue({ ok: true });

    useTaskStore.setState({
      runs: [
        {
          name: "20260823_100000_legacy_run",
          mode: "legacy",
          stage: "complete",
          status: "legacy",
          created_at: 1000,
          updated_at: 1000,
          query: "20260214_自动化科研方向",
          paper: {
            name: "20260823_100000_legacy_run",
            topic: "legacy_run",
            date: "2026-08-23 10:00",
            status: "success",
            title: "20260214_自动化科研方向",
            word_count: 1200,
            figures_count: 1,
            citations_count: 5,
          },
        },
      ],
      durableTasks: [],
    });

    renderWithRouter(<TasksView />);

    const delBtn = await screen.findByRole("button", { name: "删除旧记录 20260214_自动化科研方向" });
    fireEvent.click(delBtn);

    const dialog = await screen.findByRole("alertdialog", { name: "删除本地任务目录？" });
    fireEvent.click(within(dialog).getByRole("button", { name: "确认删除" }));

    await waitFor(() => {
      expect(delSpy).toHaveBeenCalledWith("/api/papers/20260823_100000_legacy_run");
    });
  });
});
