import { useState } from "react";
import { PIPELINE_STAGES } from "@/lib/protocolTask";
import type { PipelineStageKey, StageNodeInfo, StageStatus, StageSubTarget } from "@/lib/types";

const STATUS_BADGE: Record<StageStatus, { label: string; nodeCls: string; pillCls: string }> = {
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
  partial: {
    label: "部分完成",
    nodeCls: "border-warn/50 bg-warn/5",
    pillCls: "bg-warn/15 text-warn",
  },
  skipped: {
    label: "已跳过",
    nodeCls: "border-edge bg-surface-2/50",
    pillCls: "bg-surface-2 text-ink-3",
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

function fmtTokens(tokens?: number): string | null {
  if (!tokens || tokens <= 0) return null;
  if (tokens >= 1000) return `${(tokens / 1000).toFixed(1)}k tok`;
  return `${tokens} tok`;
}

function fmtElapsed(sec?: number): string | null {
  if (sec === undefined || sec === null || sec <= 0) return null;
  if (sec < 60) return `${sec.toFixed(1)}s`;
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  return `${m}m${s}s`;
}

function StageStatusMark({ status, index }: { status: StageStatus; index: number }) {
  if (status === "done") {
    return (
      <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-ok/15 text-[11px] font-bold text-ok">
        ✓
      </span>
    );
  }
  if (status === "running") {
    return (
      <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-accent-solid text-[11px] font-semibold text-on-accent">
        <span className="h-2 w-2 animate-ping rounded-full bg-white" />
      </span>
    );
  }
  if (status === "failed") {
    return (
      <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-danger/15 text-[11px] font-bold text-danger">
        !
      </span>
    );
  }
  return (
    <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-edge bg-canvas text-[11px] font-semibold text-ink-3">
      {index + 1}
    </span>
  );
}

/** 交互式 5 阶段流水线步进器：展示状态、耗时/tokens、可展开章节/图表芯片及「从此阶段重跑」。 */
export function StageStepper({
  stages,
  canRerun,
  rerunDisabledReason,
  onRerunStage,
}: {
  stages: StageNodeInfo[];
  canRerun: boolean;
  rerunDisabledReason?: string | null;
  onRerunStage: (stage: PipelineStageKey, targets?: string[]) => void;
}) {
  const [expandedRf, setExpandedRf] = useState(false);

  const normalizedStages: StageNodeInfo[] = PIPELINE_STAGES.map((def) => {
    const found = stages.find((s) => s.key === def.key);
    return (
      found ?? {
        key: def.key,
        label: def.label,
        description: def.description,
        status: "pending",
      }
    );
  });

  const rfStage = normalizedStages.find((s) => s.key === "research_figures");
  const subTargets: StageSubTarget[] = rfStage?.subTargets ?? [];

  return (
    <div className="@container space-y-2" data-testid="stage-stepper">
      <div className="grid grid-cols-[repeat(auto-fit,minmax(165px,1fr))] gap-2">
        {normalizedStages.map((stage, idx) => {
          const badge = STATUS_BADGE[stage.status] || STATUS_BADGE.pending;
          const elapsedText = fmtElapsed(stage.elapsedSeconds);
          const tokenText = fmtTokens(stage.tokens);
          const hasSubTargets = stage.key === "research_figures" && subTargets.length > 0;

          return (
            <div
              key={stage.key}
              data-stage-key={stage.key}
              className={`flex flex-col justify-between rounded-xl border px-3 py-2.5 transition-colors ${badge.nodeCls}`}
            >
              <div>
                <div className="flex items-center gap-2">
                  <StageStatusMark status={stage.status} index={idx} />
                  <span className="min-w-0 flex-1 truncate text-[13px] font-semibold text-ink">
                    {stage.label}
                  </span>
                  <span className={`shrink-0 rounded-md px-1.5 py-0.5 text-[11px] font-medium ${badge.pillCls}`}>
                    {badge.label}
                  </span>
                </div>

                {(elapsedText || tokenText) && (
                  <div className="mt-1.5 flex items-center gap-2 font-mono text-[11px] text-ink-3">
                    {elapsedText && <span>{elapsedText}</span>}
                    {tokenText && <span>· {tokenText}</span>}
                  </div>
                )}
              </div>

              <div className="mt-2 flex flex-wrap items-center gap-1.5 pt-1">
                <button
                  type="button"
                  disabled={!canRerun}
                  title={rerunDisabledReason || `从「${stage.label}」阶段重跑`}
                  onClick={() => onRerunStage(stage.key)}
                  className="whitespace-nowrap rounded-lg border border-edge bg-surface px-2 py-0.5 text-[11px] font-medium text-ink-2 transition-colors hover:border-accent/50 hover:text-accent disabled:cursor-not-allowed disabled:opacity-45"
                >
                  从此阶段重跑
                </button>

                {hasSubTargets && (
                  <button
                    type="button"
                    aria-expanded={expandedRf}
                    onClick={() => setExpandedRf((v) => !v)}
                    className="ml-auto rounded-lg px-1.5 py-0.5 text-[11px] font-medium text-accent-hover transition-colors hover:bg-accent-tint/60 dark:text-accent"
                  >
                    {expandedRf ? "收起子项" : `子项 (${subTargets.length})`}
                  </button>
                )}
              </div>
            </div>
          );
        })}
      </div>

      {expandedRf && subTargets.length > 0 && (
        <div
          data-testid="research-figures-subtargets"
          className="rounded-xl border border-edge bg-canvas px-3.5 py-2.5"
        >
          <div className="mb-2 flex items-center justify-between text-[11px] text-ink-3">
            <span>调研章节与图表子任务（支持单目标定向重跑）</span>
            <span>{subTargets.filter((t) => t.status === "done").length}/{subTargets.length} 完成</span>
          </div>
          <div className="flex flex-wrap gap-2">
            {subTargets.map((sub) => {
              const subBadge = STATUS_BADGE[sub.status] || STATUS_BADGE.pending;
              const subElapsed = fmtElapsed(sub.elapsedSeconds);
              return (
                <div
                  key={sub.target}
                  className="flex items-center gap-1.5 rounded-lg border border-edge bg-surface px-2.5 py-1 text-[12px]"
                >
                  <span className="rounded bg-surface-2 px-1 py-px text-[11px] font-medium text-ink-3">
                    {sub.kind === "figure" ? "图" : "节"}
                  </span>
                  <span className="max-w-[12rem] truncate font-medium text-ink" title={sub.label}>
                    {sub.label}
                  </span>
                  <span className={`rounded px-1 py-px text-[11px] ${subBadge.pillCls}`}>
                    {subBadge.label}
                  </span>
                  {subElapsed && (
                    <span className="font-mono text-[11px] text-ink-3">{subElapsed}</span>
                  )}
                  <button
                    type="button"
                    disabled={!canRerun}
                    title={rerunDisabledReason || `定向重跑「${sub.label}」`}
                    onClick={() => onRerunStage("research_figures", [sub.target])}
                    className="ml-1 rounded border border-edge px-1.5 py-px text-[11px] text-ink-2 transition-colors hover:border-accent/50 hover:text-accent disabled:cursor-not-allowed disabled:opacity-45"
                  >
                    重跑此项
                  </button>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
