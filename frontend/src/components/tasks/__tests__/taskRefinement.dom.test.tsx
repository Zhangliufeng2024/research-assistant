// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TaskArtifactsDock } from "@/components/tasks/TaskDrawers";
import { TaskFilesPanel } from "@/components/tasks/TaskFilesPanel";
import { api } from "@/lib/api";
import type { PaperDetail } from "@/lib/types";
import { DEFAULT_INSPECTOR_WIDTH, useUiStore } from "@/stores/uiStore";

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
});
