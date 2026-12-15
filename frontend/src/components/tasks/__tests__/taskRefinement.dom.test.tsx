// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TaskArtifactsDock } from "@/components/tasks/TaskDrawers";
import { TaskFilesPanel } from "@/components/tasks/TaskFilesPanel";
import { TaskLaunchSection } from "@/components/tasks/TaskLaunchSection";
import { api } from "@/lib/api";
import { RUN_STATUS_LABEL } from "@/lib/protocolTask";
import type { PaperDetail } from "@/lib/types";
import { DEFAULT_INSPECTOR_WIDTH, useUiStore } from "@/stores/uiStore";
import { renderWithRouter } from "@/test/domTestUtils";
import { TasksView } from "@/views/TasksView";

function makePaperDetail(drafts: string[], docxFinal: string | null): PaperDetail {
  return {
    name: "20261215_120000_test_run_abc123",
    topic: "test_run",
    date: "2026-12-15 12:00",
    status: docxFinal ? "success" : "partial",
    title: "测试论文",
    word_count: 3500,
    figures_count: 1,
    citations_count: 10,
    files: {
      pdf_final: null,
      docx_final: docxFinal,
      tex_final: null,
      pdf_drafts: [],
      docx_drafts: drafts,
      tex_drafts: [],
      figures: [],
      bibliography: "references/references.bib",
      data: [],
      sources: [],
    },
    summary_content: "测试摘要",
    progress_content: "",
  };
}

describe("TaskFilesPanel · 送入对话精修与导出修订版", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("存在两版及以上 docx 时显示送入对话精修与导出修订版并触发对应动作", () => {
    const onRefineInChat = vi.fn();
    const downloadSpy = vi.spyOn(api, "download").mockResolvedValue(undefined);

    render(
      <TaskFilesPanel
        effectiveRunName="20261215_120000_test_run_abc123"
        effectiveTaskId="t-1"
        paperDetail={makePaperDetail(["drafts/v1_draft.docx"], "final/manuscript.docx")}
        paperLoading={false}
        primaryFiles={[]}
        isSelectedRunning={false}
        dockRoot="writing_outputs/20261215_120000_test_run_abc123"
        dockRefreshKey={0}
        canRerun
        isPaperWorkflow
        rfSubTargets={[]}
        runEvents={[]}
        onPreviewPath={vi.fn()}
        onOpenRerun={vi.fn()}
        onRefineInChat={onRefineInChat}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "送入对话精修" }));
    expect(onRefineInChat).toHaveBeenCalledWith("final/manuscript.docx");

    fireEvent.click(screen.getByRole("button", { name: "导出修订版" }));
    expect(downloadSpy).toHaveBeenCalledWith(
      "/api/papers/20261215_120000_test_run_abc123/redline",
      "20261215_120000_test_run_abc123_修订版.docx",
    );
  });

  it("仅有一版 docx 时仍支持送入对话精修，但不显示导出修订版", () => {
    render(
      <TaskFilesPanel
        effectiveRunName="20261215_120000_test_run_abc123"
        effectiveTaskId="t-1"
        paperDetail={makePaperDetail([], "final/manuscript.docx")}
        paperLoading={false}
        primaryFiles={[]}
        isSelectedRunning={false}
        dockRoot="writing_outputs/20261215_120000_test_run_abc123"
        dockRefreshKey={0}
        canRerun
        isPaperWorkflow
        rfSubTargets={[]}
        runEvents={[]}
        onPreviewPath={vi.fn()}
        onOpenRerun={vi.fn()}
        onRefineInChat={vi.fn()}
      />,
    );

    expect(screen.getByRole("button", { name: "送入对话精修" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "导出修订版" })).toBeNull();
  });

  it("TaskArtifactsDock 支持拖拽分隔条、方向键调宽（最高 960px）与双击复位", async () => {
    useUiStore.setState({ inspectorWidth: 320 });
    vi.spyOn(api, "get").mockResolvedValue({ files: [] } as never);

    render(
      <TaskArtifactsDock
        dockCollapsed={false}
        inspectorDrawerOpen={false}
        dockRoot={null}
        dockRefreshKey={0}
        onToggleDock={vi.fn()}
        onCloseDrawer={vi.fn()}
      />,
    );

    const pane = await screen.findByTestId("task-inspector-inline-pane");
    const handle = screen.getByTestId("task-inspector-resize-handle");
    expect(pane.style.width).toBe("320px");

    handle.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true, clientX: 700 }));
    window.dispatchEvent(new MouseEvent("pointermove", { bubbles: true, clientX: 540 }));
    window.dispatchEvent(new MouseEvent("pointerup", { bubbles: true }));

    await waitFor(() => {
      expect(useUiStore.getState().inspectorWidth).toBe(480);
      expect(pane.style.width).toBe("480px");
    });

    fireEvent.keyDown(handle, { key: "ArrowLeft" });
    expect(useUiStore.getState().inspectorWidth).toBe(504);

    fireEvent.doubleClick(handle);
    expect(useUiStore.getState().inspectorWidth).toBe(DEFAULT_INSPECTOR_WIDTH);
    expect(pane.style.width).toBe("320px");
  });

  it("TaskLaunchSection 渲染通栏「+ 新建任务」主按钮并以居中弹窗呈现新建表单，legacy 状态中文化", () => {
    expect(RUN_STATUS_LABEL.legacy).toBe("早期存档");
    const onToggleComposer = vi.fn();

    render(
      <TaskLaunchSection
        composerOpen
        onToggleComposer={onToggleComposer}
        listFilter=""
        onListFilterChange={vi.fn()}
        statusFilter="all"
        onStatusFilterChange={vi.fn()}
        query=""
        onQueryChange={vi.fn()}
        multiAgent
        onMultiAgentChange={vi.fn()}
        workflowId="paper"
        onWorkflowIdChange={vi.fn()}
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

    expect(screen.getByRole("button", { name: "+ 新建任务" })).toBeTruthy();
    const dialog = screen.getByRole("dialog", { name: "新建任务" });
    expect(dialog).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "关闭新建任务弹窗" }));
    expect(onToggleComposer).toHaveBeenCalledTimes(1);
  });

  it("TasksView 支持收起与恢复左侧任务列表", async () => {
    vi.spyOn(api, "get").mockResolvedValue([] as never);
    renderWithRouter(<TasksView />);

    const collapseBtn = await screen.findByRole("button", { name: "收起任务列表" });
    fireEvent.click(collapseBtn);

    const expandBtn = await screen.findByRole("button", { name: "展开任务列表" });
    expect(screen.queryByRole("button", { name: "收起任务列表" })).toBeNull();

    fireEvent.click(expandBtn);
    expect(await screen.findByRole("button", { name: "收起任务列表" })).toBeTruthy();
  });
});
