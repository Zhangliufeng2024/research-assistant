// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TasksView } from "@/views/TasksView";
import { TaskLaunchSection } from "@/components/tasks/TaskLaunchSection";
import { useTaskStore } from "@/stores/taskStore";
import { useUiStore } from "@/stores/uiStore";
import { api } from "@/lib/api";

vi.mock("@/components/Markdown", () => ({
  Markdown: ({ children }: { children: string }) => <div>{children}</div>,
}));

function makeTask(overrides: Partial<ReturnType<typeof useTaskStore.getState>["task"]> = {}) {
  return {
    phase: "idle" as const,
    taskId: null,
    query: "",
    mode: null,
    resumeRun: null,
    startedAt: null,
    finishedAt: null,
    timeline: ["pending", "pending", "pending", "pending", "pending"] as ("pending" | "active" | "done")[],
    tlNote: {},
    activity: [],
    budget: null,
    approval: null,
    approvals: [],
    result: null,
    error: null,
    lastStage: "",
    dynamicWorkflow: null,
    ...overrides,
  };
}

beforeEach(() => {
  vi.restoreAllMocks();
  useUiStore.setState({
    inspectorOpen: false,
    inspectorDrawerOpen: false,
    wideLayout: true,
  });
  useTaskStore.setState({
    conn: "open",
    reconnectGaveUp: false,
    task: makeTask(),
    runs: [],
    runsLoading: false,
    durableTasks: [],
    workflows: [
      {
        id: "paper",
        title: "论文流水线",
        description: "5 阶段论文流水线",
        steps: [],
      },
      {
        id: "research_sprint",
        title: "研究问题冲刺",
        description: "3 阶段冲刺",
        steps: [
          { id: "scope", title: "问题界定", role: "planner", role_title: "规划者", depends_on: [] },
          { id: "evidence", title: "证据汇总", role: "literature_researcher", role_title: "文献调研", depends_on: ["scope"] },
          { id: "action", title: "研究行动方案", role: "reviewer", role_title: "审阅者", depends_on: ["evidence"] },
        ],
      },
      {
        id: "data_analysis",
        title: "可复现数据分析",
        description: "数据分析",
        steps: [
          { id: "analysis_plan", title: "分析计划", role: "planner", role_title: "规划者", depends_on: [] },
          { id: "analysis_run", title: "执行分析", role: "data_analyst", role_title: "数据分析师", depends_on: ["analysis_plan"] },
          { id: "interpretation", title: "结果解释", role: "scientific_writer", role_title: "科研写作", depends_on: ["analysis_run"] },
        ],
      },
      {
        id: "rebuttal",
        title: "审稿意见返修",
        description: "返修回复",
        steps: [
          { id: "triage_comments", title: "拆解审稿意见", role: "planner", role_title: "规划者", depends_on: [] },
          { id: "revise_manuscript", title: "修订稿件内容", role: "scientific_writer", role_title: "科研写作", depends_on: ["triage_comments"] },
          { id: "draft_response", title: "撰写返修回复", role: "rebuttal_writer", role_title: "返修撰写", depends_on: ["revise_manuscript"] },
        ],
      },
    ],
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
});

afterEach(() => {
  cleanup();
});

describe("TasksView · plan.json 路径与非论文工作流步骤进度", () => {
  it("从 ${dockRoot}/.ra/artifacts/plan.json 拉取计划并在 404 时优雅降级", async () => {
    const requestedUrls: string[] = [];
    vi.spyOn(api, "get").mockImplementation(async (url: string) => {
      requestedUrls.push(url);
      if (url.includes("plan.json")) {
        throw new Error("404 Not Found");
      }
      if (url.includes("/api/scheduler/jobs")) return [];
      if (url.includes("/api/runs/")) return { total: 0, events: [] };
      if (url.includes("/api/papers/")) {
        return {
          name: "run-1",
          topic: "topic",
          date: "2026-01-01",
          status: "complete",
          title: "测试论文",
          word_count: 1000,
          figures_count: 0,
          citations_count: 0,
          files: {},
          summary_content: "",
          progress_content: "",
        };
      }
      return {};
    });

    useTaskStore.setState({
      durableTasks: [
        {
          id: "t-paper",
          query: "写一篇测试论文",
          mode: "pipeline",
          workflow_id: "paper",
          status: "complete",
          created_at: 100,
          updated_at: 100,
          output_dir: "outputs/run-1",
        },
      ],
    });

    render(
      <MemoryRouter>
        <TasksView />
      </MemoryRouter>,
    );

    await waitFor(() => {
      const planReq = requestedUrls.find((u) => u.includes("plan.json"));
      expect(planReq).toBeDefined();
      expect(decodeURIComponent(planReq!)).toContain("outputs/run-1/.ra/artifacts/plan.json");
    });
    expect(screen.getByTestId("stage-stepper")).toBeTruthy();
  });

  it("非论文工作流（research_sprint / data_analysis / rebuttal）展示真实步骤进度", async () => {
    vi.spyOn(api, "get").mockImplementation(async (url: string) => {
      if (url.includes("/api/tasks/t-rebuttal/events")) {
        return {
          events: [
            {
              kind: "workflow_event",
              data: { event: { type: "agent_status", agent_id: "triage_comments", status: "complete", seconds: 4.2 } },
            },
            {
              kind: "workflow_event",
              data: { event: { type: "agent_status", agent_id: "revise_manuscript", status: "running" } },
            },
          ],
        };
      }
      if (url.includes("/api/scheduler/jobs")) return [];
      if (url.includes("/api/runs/")) return { total: 0, events: [] };
      return {};
    });

    useTaskStore.setState({
      durableTasks: [
        {
          id: "t-rebuttal",
          query: "返修回复审稿意见",
          mode: "workflow:rebuttal",
          workflow_id: "rebuttal",
          status: "running",
          created_at: 100,
          updated_at: 100,
          output_dir: "outputs/reb-1",
        },
      ],
    });

    render(
      <MemoryRouter>
        <TasksView />
      </MemoryRouter>,
    );

    const stepper = await screen.findByTestId("workflow-stepper");
    await waitFor(() => {
      const step1 = stepper.querySelector('[data-step-id="triage_comments"]');
      const step2 = stepper.querySelector('[data-step-id="revise_manuscript"]');
      const step3 = stepper.querySelector('[data-step-id="draft_response"]');
      expect(step1?.getAttribute("data-step-status")).toBe("done");
      expect(step2?.getAttribute("data-step-status")).toBe("running");
      expect(step3?.getAttribute("data-step-status")).toBe("pending");
    });
    expect(within(stepper).getByText("拆解审稿意见")).toBeTruthy();
    expect(within(stepper).getByText("修订稿件内容")).toBeTruthy();
    expect(within(stepper).getByText("撰写返修回复")).toBeTruthy();
  });
});

describe("TaskLaunchSection · data_analysis 与 rebuttal 附件输入", () => {
  it("选择 data_analysis 或 rebuttal 时允许添加、上传与移除附件", () => {
    const onAddDataFile = vi.fn();
    const onRemoveDataFile = vi.fn();
    const onUploadDataFiles = vi.fn();

    render(
      <TaskLaunchSection
        composerOpen
        onToggleComposer={vi.fn()}
        listFilter=""
        onListFilterChange={vi.fn()}
        statusFilter="all"
        onStatusFilterChange={vi.fn()}
        query="分析实验数据"
        onQueryChange={vi.fn()}
        multiAgent
        onMultiAgentChange={vi.fn()}
        workflowId="data_analysis"
        onWorkflowIdChange={vi.fn()}
        workflows={[
          { id: "data_analysis", title: "数据分析", description: "", steps: [] },
          { id: "rebuttal", title: "审稿返修", description: "", steps: [] },
        ]}
        workflowsLoading={false}
        maxCost=""
        onMaxCostChange={vi.fn()}
        dataFiles={["data/exp1.csv"]}
        onAddDataFile={onAddDataFile}
        onRemoveDataFile={onRemoveDataFile}
        onUploadDataFiles={onUploadDataFiles}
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

    const pathInput = screen.getByLabelText("附件文件路径");
    fireEvent.change(pathInput, { target: { value: "data/exp2.csv" } });
    fireEvent.click(screen.getByRole("button", { name: "添加" }));
    expect(onAddDataFile).toHaveBeenCalledWith("data/exp2.csv");

    fireEvent.click(screen.getByRole("button", { name: "移除附件 data/exp1.csv" }));
    expect(onRemoveDataFile).toHaveBeenCalledWith("data/exp1.csv");
  });
});
