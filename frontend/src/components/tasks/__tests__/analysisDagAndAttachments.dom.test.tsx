// @vitest-environment jsdom
/* T2：paper 任务弹窗附件挂载 + 任务详情页实证分析快照（脚本/输入哈希/核心指标）。 */
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TaskFilesPanel } from "@/components/tasks/TaskFilesPanel";
import { TaskLaunchSection } from "@/components/tasks/TaskLaunchSection";
import { api } from "@/lib/api";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("TaskLaunchSection · paper 模板附件", () => {
  it("paper 模板在未设定画像时也展示附件区，并支持添加/移除/上传与类型约束", () => {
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
        query="基于实验数据撰写论文"
        onQueryChange={vi.fn()}
        multiAgent
        onMultiAgentChange={vi.fn()}
        workflowId="paper"
        onWorkflowIdChange={vi.fn()}
        workflows={[{ id: "paper", title: "论文流水线", description: "", steps: [] }]}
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
        workspaceProfile={null}
      />,
    );

    expect(screen.getByText("实验数据与研究资料（可选）")).toBeTruthy();
    const pathInput = screen.getByLabelText("附件文件路径") as HTMLInputElement;
    expect(pathInput.placeholder).toContain(".csv");
    expect(pathInput.placeholder).toContain(".xlsx");
    expect(pathInput.placeholder).toContain(".docx");
    expect(pathInput.placeholder).toContain(".pdf");

    const uploadInput = screen.getByLabelText("上传任务附件") as HTMLInputElement;
    expect(uploadInput.accept).toContain(".csv");
    expect(uploadInput.accept).toContain(".xlsx");
    expect(uploadInput.accept).toContain(".docx");
    expect(uploadInput.accept).toContain(".pdf");

    fireEvent.change(pathInput, { target: { value: "data/exp2.xlsx" } });
    fireEvent.click(screen.getByRole("button", { name: "添加" }));
    expect(onAddDataFile).toHaveBeenCalledWith("data/exp2.xlsx");

    fireEvent.click(screen.getByRole("button", { name: "移除附件 data/exp1.csv" }));
    expect(onRemoveDataFile).toHaveBeenCalledWith("data/exp1.csv");
  });
});

describe("TaskFilesPanel · 实证分析快照", () => {
  it("展示 analysis 阶段脚本快照、输入数据哈希与核心统计指标", async () => {
    const snapshot = {
      version: 1,
      status: "complete",
      inputs: [
        {
          path: "data/experiment.csv",
          sha256: "a".repeat(64),
          size: 128,
        },
      ],
      inputs_hash: "b".repeat(64),
      scripts: [
        {
          path: "scripts/analysis_1234abcd.py",
          sha256: "c".repeat(64),
          size: 64,
          content: "import pandas as pd\nprint('ok')\n",
          truncated: false,
        },
      ],
      metrics: {
        datasets: [{ path: "data/experiment.csv", rows: 20 }],
        metrics: { mean_diff: 10.5, p_value: 0.002 },
        tables: [],
      },
    };

    vi.spyOn(api, "get").mockImplementation(async (url: string) => {
      if (url.includes("analysis_snapshot.json")) {
        return { kind: "text", content: JSON.stringify(snapshot), truncated: false, size: 512 };
      }
      return {};
    });

    render(
      <TaskFilesPanel
        effectiveRunName="20261218_120000_empirical_abc123"
        effectiveTaskId="task-paper-analysis"
        paperDetail={null}
        paperLoading={false}
        primaryFiles={[]}
        isSelectedRunning={false}
        dockRoot="writing_outputs/20261218_120000_empirical_abc123"
        dockRefreshKey={0}
        canRerun={false}
        isPaperWorkflow
        rfSubTargets={[]}
        runEvents={[
          { kind: "stage_analysis", data: { duration_seconds: 12.3, tokens: 4567 } },
        ]}
        onPreviewPath={vi.fn()}
        onOpenRerun={vi.fn()}
      />,
    );

    const panel = await screen.findByTestId("analysis-snapshot-panel");
    expect(panel.textContent).toContain("实证分析快照");
    await waitFor(() => {
      expect(panel.textContent).toContain("data/experiment.csv");
    });
    expect(panel.textContent).toContain("sha256:aaaaaaaaaaaa…");
    expect(panel.textContent).toContain("mean_diff");
    expect(panel.textContent).toContain("10.5");
    expect(panel.textContent).toContain("p_value");
    expect(panel.textContent).toContain("scripts/analysis_1234abcd.py");
    expect(panel.textContent).toContain("12.3s");
    expect(panel.textContent).toContain("4567 tok");

    fireEvent.click(screen.getByText(/scripts\/analysis_1234abcd\.py/));
    expect(screen.getByText(/import pandas as pd/)).toBeTruthy();
  });

  it("analysis_snapshot.json 不存在时静默降级，不影响其余面板", async () => {
    vi.spyOn(api, "get").mockRejectedValue(new Error("404 Not Found"));

    render(
      <TaskFilesPanel
        effectiveRunName="20261218_120000_empirical_abc123"
        effectiveTaskId="task-paper-analysis"
        paperDetail={null}
        paperLoading={false}
        primaryFiles={[]}
        isSelectedRunning={false}
        dockRoot="writing_outputs/20261218_120000_empirical_abc123"
        dockRefreshKey={0}
        canRerun={false}
        isPaperWorkflow
        rfSubTargets={[]}
        runEvents={[]}
        onPreviewPath={vi.fn()}
        onOpenRerun={vi.fn()}
      />,
    );

    expect(screen.getByTestId("quality-gates-panel")).toBeTruthy();
    await waitFor(() => {
      expect(screen.queryByTestId("analysis-snapshot-panel")).toBeNull();
    });
  });
});
