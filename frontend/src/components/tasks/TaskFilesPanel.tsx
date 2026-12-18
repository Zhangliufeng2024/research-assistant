import { useState } from "react";
import { Markdown } from "@/components/Markdown";
import { FigureCard } from "@/components/tasks/TaskDrawers";
import { TaskAnalysisPanel } from "@/components/tasks/TaskAnalysisPanel";
import { TaskQualityAuditPanel } from "@/components/tasks/TaskQualityAuditPanel";
import type {
  PrimaryFileItem,
  WorkflowStepNode,
  WorkflowStepStatus,
} from "@/components/tasks/useTaskWorkspace";
import { api } from "@/lib/api";
import type { PaperDetail, PipelineStageKey, RunEventRecord, StageSubTarget } from "@/lib/types";
import { toast } from "@/stores/toastStore";

const WF_STEP_STYLE: Record<
  WorkflowStepStatus,
  { label: string; nodeCls: string; pillCls: string }
> = {
  done: {
    label: "已完成",
    nodeCls: "border-ok/50 bg-ok/5",
    pillCls: "bg-ok/15 text-ok",
  },
  running: {
    label: "执行中",
    nodeCls: "border-accent bg-accent-tint/50 ring-1 ring-accent/25",
    pillCls: "bg-accent-tint text-accent-hover dark:text-accent",
  },
  failed: {
    label: "失败",
    nodeCls: "border-danger/50 bg-danger/5",
    pillCls: "bg-danger/15 text-danger",
  },
  cancelled: {
    label: "已取消",
    nodeCls: "border-edge bg-surface-2/50",
    pillCls: "bg-surface-2 text-ink-3",
  },
  pending: {
    label: "等待",
    nodeCls: "border-edge bg-surface",
    pillCls: "bg-surface-2 text-ink-3",
  },
};

export function WorkflowStepsStepper({ steps }: { steps: WorkflowStepNode[] }) {
  if (steps.length === 0) return null;
  return (
    <div
      data-testid="workflow-stepper"
      className="grid grid-cols-[repeat(auto-fit,minmax(165px,1fr))] gap-2"
    >
      {steps.map((step, idx) => {
        const badge = WF_STEP_STYLE[step.status];
        return (
          <div
            key={step.id}
            data-step-id={step.id}
            data-step-status={step.status}
            className={`flex flex-col justify-between rounded-xl border px-3 py-2 transition-colors ${badge.nodeCls}`}
          >
            <div className="flex items-center gap-2">
              {step.status === "done" ? (
                <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-ok/15 text-[11px] font-bold text-ok">
                  ✓
                </span>
              ) : step.status === "running" ? (
                <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-accent-solid text-[11px] font-semibold text-on-accent">
                  <span className="h-2 w-2 animate-ping rounded-full bg-white" />
                </span>
              ) : step.status === "failed" ? (
                <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-danger/15 text-[11px] font-bold text-danger">
                  !
                </span>
              ) : (
                <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-edge bg-canvas text-[11px] font-semibold text-ink-3">
                  {idx + 1}
                </span>
              )}
              <span className="min-w-0 flex-1 truncate text-[13px] font-semibold text-ink">
                {step.title}
              </span>
              <span
                className={`shrink-0 rounded-md px-1.5 py-0.5 text-[11px] font-medium ${badge.pillCls}`}
              >
                {badge.label}
              </span>
            </div>
            {(step.role || typeof step.elapsedSeconds === "number") && (
              <div className="mt-1 flex items-center gap-2 text-[11px] text-ink-3">
                {step.role && <span className="truncate">{step.role}</span>}
                {typeof step.elapsedSeconds === "number" && step.elapsedSeconds > 0 && (
                  <span className="font-mono">
                    ·{" "}
                    {step.elapsedSeconds < 60
                      ? `${step.elapsedSeconds.toFixed(1)}s`
                      : `${Math.floor(step.elapsedSeconds / 60)}m${Math.round(step.elapsedSeconds % 60)}s`}
                  </span>
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

export function TaskFilesPanel({
  effectiveRunName,
  effectiveTaskId,
  paperDetail,
  paperLoading,
  primaryFiles,
  isSelectedRunning,
  dockRoot,
  dockRefreshKey,
  canRerun,
  isPaperWorkflow,
  rfSubTargets,
  runEvents,
  onPreviewPath,
  onOpenRerun,
  onRefineInChat,
  onOpenNewTask,
}: {
  effectiveRunName: string | null;
  effectiveTaskId: string | null;
  paperDetail: PaperDetail | null;
  paperLoading: boolean;
  primaryFiles: PrimaryFileItem[];
  isSelectedRunning: boolean;
  dockRoot: string | null;
  dockRefreshKey: number;
  canRerun: boolean;
  isPaperWorkflow: boolean;
  rfSubTargets: StageSubTarget[];
  runEvents: RunEventRecord[];
  onPreviewPath: (path: string) => void;
  onOpenRerun: (stage: PipelineStageKey, targets: string[] | null) => void;
  onRefineInChat?: (docxRelPath: string) => void;
  onOpenNewTask?: () => void;
}) {
  const [redlineBusy, setRedlineBusy] = useState(false);

  if (!effectiveRunName && !effectiveTaskId) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 text-center text-sm text-ink-3">
        <p>从左侧选择一次运行，或点击下方按钮启动新研究任务。</p>
        {onOpenNewTask && (
          <button
            type="button"
            onClick={onOpenNewTask}
            className="rounded-xl bg-accent-solid px-4 py-2 text-[13px] font-semibold text-on-accent shadow-xs transition-all hover:bg-accent-solid-hover active:scale-[0.98]"
          >
            + 新建任务
          </button>
        )}
      </div>
    );
  }

  const drafts = paperDetail?.files?.docx_drafts ?? [];
  const finalDocx = paperDetail?.files?.docx_final ?? null;
  const primaryDocxRel = finalDocx || drafts[drafts.length - 1] || null;
  const docxVersionCount = new Set([...drafts, ...(finalDocx ? [finalDocx] : [])]).size;

  return (
    <div className="mx-auto max-w-5xl space-y-5">
      {/* 1. 核心交付文件 + 摘要预览 */}
      <section className="rounded-2xl border border-edge bg-surface p-5 shadow-card">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-[14px] font-semibold text-ink">论文成果与摘要</h2>
            {paperDetail && (
              <p className="mt-0.5 text-[12px] text-ink-3">
                {paperDetail.word_count != null
                  ? `${paperDetail.word_count.toLocaleString()} 字 · `
                  : ""}
                {paperDetail.figures_count} 图 · {paperDetail.citations_count} 引用
              </p>
            )}
          </div>
          {(effectiveRunName || (primaryDocxRel && onRefineInChat)) && (
            <div className="flex flex-wrap items-center gap-2">
              {primaryDocxRel && onRefineInChat && (
                <button
                  type="button"
                  onClick={() => onRefineInChat(primaryDocxRel)}
                  className="rounded-lg border border-edge bg-canvas px-3 py-1.5 text-[12px] font-medium text-ink transition-colors hover:border-accent/50 hover:text-accent"
                >
                  送入对话精修
                </button>
              )}
              {effectiveRunName && docxVersionCount >= 2 && (
                <button
                  type="button"
                  disabled={redlineBusy}
                  onClick={() => {
                    setRedlineBusy(true);
                    void api
                      .download(
                        `/api/papers/${encodeURIComponent(effectiveRunName)}/redline`,
                        `${effectiveRunName}_修订版.docx`,
                      )
                      .then(() => toast.success("已导出 Word 修订版 (.docx)"))
                      .catch((e) =>
                        toast.error(e instanceof Error ? e.message : "导出修订版失败"),
                      )
                      .finally(() => setRedlineBusy(false));
                  }}
                  className="rounded-lg border border-edge bg-canvas px-3 py-1.5 text-[12px] font-medium text-ink transition-colors hover:border-accent/50 hover:text-accent disabled:opacity-50"
                >
                  {redlineBusy ? "生成修订版…" : "导出修订版"}
                </button>
              )}
              {effectiveRunName && (
                <button
                  type="button"
                  onClick={() =>
                    void api
                      .download(
                        `/api/papers/${encodeURIComponent(effectiveRunName)}/export`,
                        `${effectiveRunName}.zip`,
                      )
                      .catch((e) => toast.error(e instanceof Error ? e.message : "导出失败"))
                  }
                  className="rounded-lg border border-edge bg-canvas px-3 py-1.5 text-[12px] font-medium text-ink transition-colors hover:border-accent/50 hover:text-accent"
                >
                  导出 ZIP
                </button>
              )}
            </div>
          )}
        </div>

        {primaryFiles.length > 0 && (
          <div className="mt-3 flex flex-wrap gap-2">
            {primaryFiles.map((f) => (
              <button
                key={f.full}
                type="button"
                onClick={() => onPreviewPath(f.full)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-edge bg-canvas px-2.5 py-1 text-[12px] font-medium text-ink-2 transition-colors hover:border-accent/50 hover:text-accent"
              >
                <span>📄</span>
                <span>{f.label}</span>
              </button>
            ))}
          </div>
        )}

        {paperLoading && !paperDetail ? (
          <div className="mt-4 py-6 text-center text-xs text-ink-3">正在加载交付物…</div>
        ) : paperDetail?.summary_content ? (
          <div className="mt-4 max-h-96 overflow-y-auto rounded-xl border border-edge/60 bg-canvas p-4">
            <Markdown>{paperDetail.summary_content}</Markdown>
          </div>
        ) : (
          <p className="mt-3 text-[12px] text-ink-3">
            {isSelectedRunning
              ? "任务正在执行中，产出文件与摘要生成后将自动出现在此处。"
              : "暂无摘要文本，可在右侧「产出树」浏览原始生成文件。"}
          </p>
        )}
      </section>

      {/* 2. 图表画廊 */}
      {dockRoot && (paperDetail?.files?.figures?.length ?? 0) > 0 && (
        <section className="rounded-2xl border border-edge bg-surface p-5 shadow-card">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-[14px] font-semibold text-ink">
              图表画廊 ({paperDetail!.files.figures!.length})
            </h2>
            <span className="text-[11px] text-ink-3">
              {isPaperWorkflow ? "点击放大预览，或定向重制单张图表" : "点击放大预览"}
            </span>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {paperDetail!.files.figures!.map((figRel) => (
              <FigureCard
                key={figRel}
                dockRoot={dockRoot}
                relPath={figRel}
                canRerun={canRerun}
                showRerun={isPaperWorkflow}
                onPreview={onPreviewPath}
                onRerunFigure={(fileName) =>
                  onOpenRerun("research_figures", [`figure_${fileName}`])
                }
              />
            ))}
          </div>
        </section>
      )}

      {/* 3. 实证分析快照（脚本 / 输入哈希 / 核心指标） */}
      {isPaperWorkflow && (
        <TaskAnalysisPanel
          dockRoot={dockRoot}
          dockRefreshKey={dockRefreshKey}
          runEvents={runEvents}
        />
      )}

      {/* 4. 质量门控与引文核验结果 */}
      <TaskQualityAuditPanel
        isPaperWorkflow={isPaperWorkflow}
        dockRoot={dockRoot}
        dockRefreshKey={dockRefreshKey}
        runName={effectiveRunName}
        canRerun={canRerun}
        rfSubTargets={rfSubTargets}
        runEvents={runEvents}
        paperDetail={paperDetail}
        onOpenRerun={onOpenRerun}
      />
    </div>
  );
}
