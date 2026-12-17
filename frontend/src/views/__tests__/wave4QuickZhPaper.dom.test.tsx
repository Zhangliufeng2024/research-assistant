// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ChatExecutionPanel } from "@/components/chat/ChatExecutionPanel";
import { IdeaExecuteModal } from "@/components/chat/IdeaExecuteModal";
import { TaskLaunchSection } from "@/components/tasks/TaskLaunchSection";
import { api } from "@/lib/api";
import { emptyTask } from "@/lib/protocolTask";
import type { DerivedTask } from "@/lib/types";
import { useTaskStore } from "@/stores/taskStore";
import { renderWithRouter } from "@/test/domTestUtils";
import { TasksView } from "@/views/TasksView";

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("Wave 4.2 quick_zh_paper 前端工作流同步测试", () => {
  const realFetch = globalThis.fetch;

  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
  });

  afterEach(() => {
    cleanup();
    globalThis.fetch = realFetch;
    vi.restoreAllMocks();
  });

  it("IdeaExecuteModal 展示工程/职称论文一键快写选项并支持兜底推荐与启动", async () => {
    globalThis.fetch = vi.fn(async () => {
      throw new Error("offline");
    }) as typeof globalThis.fetch;

    const onLaunch = vi.fn(async () => {});
    const onClose = vi.fn();
    render(
      <IdeaExecuteModal
        open
        sessionId="s-zh-paper"
        draftMessages={[
          { role: "user", content: "基于某斜拉桥施工方案和检测数据，快写一篇中文工程职称论文" },
        ]}
        pendingAttachments={[]}
        taskBusy={false}
        onClose={onClose}
        onLaunch={onLaunch}
      />,
    );

    const templateSelect = (await screen.findByRole("combobox", { name: "任务模板" })) as HTMLSelectElement;
    expect(Array.from(templateSelect.options).some((o) => o.value === "quick_zh_paper")).toBe(true);
    await waitFor(() => expect(templateSelect.value).toBe("quick_zh_paper"));

    fireEvent.click(screen.getByRole("button", { name: "转为任务" }));
    await waitFor(() => expect(onLaunch).toHaveBeenCalledOnce());
    expect(onLaunch).toHaveBeenCalledWith(
      expect.objectContaining({ workflowId: "quick_zh_paper" }),
    );
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("ChatExecutionPanel 与 TaskLaunchSection 正确映射 quick_zh_paper 中文标签与工程资料附件", () => {
    const task: DerivedTask = {
      id: "t-zh-1",
      title: "某桥梁工程施工工艺总结",
      query: "工程职称论文快写",
      mode: "workflow:quick_zh_paper",
      workflow_id: "quick_zh_paper",
      status: "complete",
      created_at: 1000,
      updated_at: 1020,
      output_dir_rel: "writing_outputs/zh-1",
      steps: [],
      artifacts: [],
    };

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
          onOpenFile={() => {}}
          onBringToChat={() => {}}
        />
        <TaskLaunchSection
          composerOpen
          onToggleComposer={vi.fn()}
          listFilter=""
          onListFilterChange={vi.fn()}
          statusFilter="all"
          onStatusFilterChange={vi.fn()}
          query="桥梁施工监测职称论文"
          onQueryChange={vi.fn()}
          multiAgent
          onMultiAgentChange={vi.fn()}
          workflowId="quick_zh_paper"
          onWorkflowIdChange={vi.fn()}
          workflows={[{ id: "quick_zh_paper", title: "工程/职称论文一键快写", description: "", steps: [] }]}
          workflowsLoading={false}
          maxCost=""
          onMaxCostChange={vi.fn()}
          dataFiles={[]}
          onAddDataFile={vi.fn()}
          onRemoveDataFile={vi.fn()}
          onUploadDataFiles={vi.fn()}
          running={false}
          notice=""
          onLaunch={vi.fn()}
          runs={[]}
          runsLoading={false}
          durableTasks={[]}
          bgRunning={[]}
          recoverable={[]}
          filteredRuns={[]}
          effectiveTaskId={null}
          effectiveRunName={null}
          gateCtx={{ boundTaskId: null, localRunning: false, channelBusy: false }}
          onSelectDurableTask={vi.fn()}
          onSelectRun={vi.fn()}
          onObserveTask={vi.fn()}
          onRestartTask={vi.fn()}
        />
      </MemoryRouter>,
    );

    expect(screen.getByText("工程/职称论文")).toBeTruthy();
    expect(screen.getByText("工程资料与检测数据（可选）")).toBeTruthy();
    expect(screen.getByPlaceholderText("工作区路径，如 施工方案.pdf、检测数据.xlsx")).toBeTruthy();
  });

  it("TasksView 在缺失工作流步骤元数据时使用 quick_zh_paper 兜底 3 步", async () => {
    globalThis.fetch = vi.fn(async () => jsonResp({})) as typeof globalThis.fetch;
    vi.spyOn(api, "get").mockImplementation(async (url: string) => {
      if (url.includes("/api/scheduler/jobs")) return [];
      if (url.includes("/api/runs/")) return { total: 0, events: [] };
      return {};
    });

    useTaskStore.setState({
      conn: "open",
      reconnectGaveUp: false,
      task: emptyTask(),
      runs: [],
      runsLoading: false,
      durableTasks: [
        {
          id: "t-zh-fallback",
          query: "基坑支护工程职称论文",
          mode: "workflow:quick_zh_paper",
          workflow_id: "quick_zh_paper",
          status: "running",
          created_at: 1000,
          updated_at: 1010,
          output_dir: "writing_outputs/zh-fallback",
        },
      ],
      workflows: [],
      workflowsLoading: false,
      refreshRuns: vi.fn(async () => {}),
      refreshDurableTasks: vi.fn(async () => {}),
      refreshWorkflows: vi.fn(async () => {}),
      start: vi.fn(async () => "ok" as const),
      resume: vi.fn(async () => "ok" as const),
      respondApproval: vi.fn(),
      steer: vi.fn(),
      stop: vi.fn(async () => {}),
      observe: vi.fn(async () => "ok" as const),
      restart: vi.fn(async () => "ok" as const),
      reconnectNow: vi.fn(),
    });

    renderWithRouter(<TasksView />, "/runs/t-zh-fallback");

    expect(await screen.findByText("资料与规范快搜")).toBeTruthy();
    expect(screen.getByText("一键生成 Word 稿")).toBeTruthy();
    expect(screen.getByText("轻量质量核查")).toBeTruthy();
  });

  it("TaskLaunchSection 通过任务模板下拉框切换至工程/职称论文一键快写", () => {
    const onMultiAgentChange = vi.fn();
    const onWorkflowIdChange = vi.fn();

    render(
      <TaskLaunchSection
        composerOpen
        onToggleComposer={vi.fn()}
        listFilter=""
        onListFilterChange={vi.fn()}
        statusFilter="all"
        onStatusFilterChange={vi.fn()}
        query="基坑监测方案"
        onQueryChange={vi.fn()}
        multiAgent={false}
        onMultiAgentChange={onMultiAgentChange}
        workflowId="paper"
        onWorkflowIdChange={onWorkflowIdChange}
        workflows={[
          { id: "paper", title: "论文流水线", description: "", steps: [] },
          { id: "quick_zh_paper", title: "工程/职称论文一键快写", description: "", steps: [] },
        ]}
        workflowsLoading={false}
        maxCost=""
        onMaxCostChange={vi.fn()}
        running={false}
        notice=""
        onLaunch={vi.fn()}
        runs={[]}
        runsLoading={false}
        durableTasks={[]}
        bgRunning={[]}
        recoverable={[]}
        filteredRuns={[]}
        effectiveTaskId={null}
        effectiveRunName={null}
        gateCtx={{ boundTaskId: null, localRunning: false, channelBusy: false }}
        onSelectDurableTask={vi.fn()}
        onSelectRun={vi.fn()}
        onObserveTask={vi.fn()}
        onRestartTask={vi.fn()}
      />,
    );

    const templateSelect = screen.getByRole("combobox", { name: "任务模板" }) as HTMLSelectElement;
    expect(Array.from(templateSelect.options).map((o) => o.value)).toEqual(
      expect.arrayContaining([
        "paper",
        "quick_zh_paper",
        "research_sprint",
        "data_analysis",
        "rebuttal",
        "single",
      ]),
    );
    fireEvent.change(templateSelect, { target: { value: "quick_zh_paper" } });

    expect(onMultiAgentChange).toHaveBeenCalledWith(true);
    expect(onWorkflowIdChange).toHaveBeenCalledWith("quick_zh_paper");
  });
});
