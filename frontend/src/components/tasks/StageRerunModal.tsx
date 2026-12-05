import { useEffect, useState } from "react";
import { useEscapeStack } from "@/hooks/useEscapeStack";
import { getRerunStagePartition, STAGE_LABEL } from "@/lib/protocolTask";
import type { PipelineStageKey, StageSubTarget } from "@/lib/types";
import { useTaskStore } from "@/stores/taskStore";
import { toast } from "@/stores/toastStore";

export interface StageRerunSubmitPayload {
  startFromStage: PipelineStageKey;
  rerunTargets: string[];
  instructions: string;
}

/** 阶段重跑确认弹窗：明确展示保留的上游产物、将重跑的下游阶段、可选定向目标与补充指令。 */
export function StageRerunModal({
  open,
  stage,
  initialTargets,
  availableSubTargets = [],
  taskId,
  resumeRun,
  query,
  runTitle,
  onClose,
  onSubmitted,
  onSubmit,
}: {
  open: boolean;
  stage: PipelineStageKey | null;
  initialTargets?: string[] | null;
  availableSubTargets?: StageSubTarget[];
  taskId?: string | null;
  resumeRun?: string | null;
  query?: string | null;
  runTitle?: string;
  onClose: () => void;
  onSubmitted?: () => void;
  onSubmit?: (payload: StageRerunSubmitPayload) => Promise<void>;
}) {
  const rerunFromStage = useTaskStore((s) => s.rerunFromStage);
  const [selectedTargets, setSelectedTargets] = useState<string[]>([]);
  const [instructions, setInstructions] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEscapeStack(open, () => {
    if (!busy) onClose();
  });

  useEffect(() => {
    if (!open) return;
    setSelectedTargets(initialTargets ? [...initialTargets] : []);
    setInstructions("");
    setError("");
    setBusy(false);
  }, [open, stage, initialTargets]);

  if (!open || !stage) return null;

  const { preserved, rerun, targetedPartial } = getRerunStagePartition(stage, selectedTargets);

  const toggleTarget = (target: string) => {
    setSelectedTargets((cur) =>
      cur.includes(target) ? cur.filter((item) => item !== target) : [...cur, target],
    );
  };

  async function handleConfirm() {
    if (!stage || busy) return;
    setBusy(true);
    setError("");
    try {
      const payload: StageRerunSubmitPayload = {
        startFromStage: stage,
        rerunTargets: stage === "research_figures" ? selectedTargets : [],
        instructions: instructions.trim(),
      };
      if (onSubmit) {
        await onSubmit(payload);
      } else {
        const res = await rerunFromStage({
          taskId,
          resumeRun,
          query,
          startFromStage: payload.startFromStage,
          rerunTargets: payload.rerunTargets,
          instructions: payload.instructions,
        });
        if (res === "offline") {
          if (taskId) {
            toast.info(
              `已在后台启动从「${STAGE_LABEL[stage]}」的重跑，但实时连接暂不可用，请稍后在列表查看进展`,
            );
            onSubmitted?.();
            onClose();
            return;
          }
          throw new Error("无法建立与服务端的连接");
        }
      }
      toast.success(`已发起从「${STAGE_LABEL[stage]}」重跑`);
      onSubmitted?.();
      onClose();
    } catch (e) {
      const msg = e instanceof Error ? e.message : "重跑发起失败";
      setError(msg);
      toast.error(`重跑失败：${msg}`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-[1px]"
      onMouseDown={() => !busy && onClose()}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={`确认重跑：${STAGE_LABEL[stage]}`}
        className="w-full max-w-lg overflow-hidden rounded-2xl border border-edge bg-surface shadow-2xl"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3 border-b border-edge px-5 py-4">
          <div className="min-w-0">
            <h2 className="text-[15px] font-semibold text-ink">
              从「{STAGE_LABEL[stage]}」阶段重跑
            </h2>
            {runTitle && (
              <p className="mt-0.5 truncate text-[12px] text-ink-3" title={runTitle}>
                目标运行：{runTitle}
              </p>
            )}
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={busy}
            aria-label="关闭"
            className="rounded-lg p-1 text-ink-3 transition-colors hover:bg-surface-2 hover:text-ink disabled:opacity-40"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75"
              strokeLinecap="round" className="h-4 w-4" aria-hidden>
              <path d="M18 6 6 18M6 6l12 12" />
            </svg>
          </button>
        </div>

        <div className="space-y-4 px-5 py-4 text-[13px]">
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="rounded-xl border border-ok/30 bg-ok/5 p-3">
              <div className="text-[11px] font-semibold text-ok">将保留的上游产物</div>
              {preserved.length === 0 && !targetedPartial ? (
                <p className="mt-1.5 text-[12px] text-ink-3">无（将从头重新规划）</p>
              ) : (
                <div className="mt-1.5 flex flex-wrap gap-1.5">
                  {preserved.map((k) => (
                    <span
                      key={k}
                      className="rounded-md bg-ok/15 px-2 py-0.5 text-[11px] font-medium text-ok"
                    >
                      ✓ {STAGE_LABEL[k]}
                    </span>
                  ))}
                  {targetedPartial && (
                    <span className="rounded-md bg-ok/15 px-2 py-0.5 text-[11px] font-medium text-ok">
                      ✓ 其余章节与图表
                    </span>
                  )}
                </div>
              )}
            </div>

            <div className="rounded-xl border border-accent/35 bg-accent-tint/35 p-3">
              <div className="text-[11px] font-semibold text-accent-hover dark:text-accent">
                将重跑的下游阶段
              </div>
              <div className="mt-1.5 flex flex-wrap gap-1.5">
                {rerun.map((k) => (
                  <span
                    key={k}
                    className="rounded-md bg-accent-tint px-2 py-0.5 text-[11px] font-medium text-accent-hover dark:text-accent"
                  >
                    ↻ {STAGE_LABEL[k]}
                  </span>
                ))}
              </div>
            </div>
          </div>

          {stage === "research_figures" && availableSubTargets.length > 0 && (
            <div>
              <div className="mb-1.5 flex items-center justify-between">
                <span className="text-[12px] font-medium text-ink-2">
                  定向重跑子目标（不选则重跑全部调研与制图）
                </span>
                {selectedTargets.length > 0 && (
                  <button
                    type="button"
                    onClick={() => setSelectedTargets([])}
                    className="text-[11px] text-accent hover:underline"
                  >
                    清空选择（改为全量）
                  </button>
                )}
              </div>
              <div className="flex max-h-32 flex-wrap gap-1.5 overflow-y-auto rounded-xl border border-edge bg-canvas p-2.5">
                {availableSubTargets.map((sub) => {
                  const active = selectedTargets.includes(sub.target);
                  return (
                    <button
                      key={sub.target}
                      type="button"
                      aria-pressed={active}
                      onClick={() => toggleTarget(sub.target)}
                      className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] transition-colors ${
                        active
                          ? "border-accent bg-accent-tint font-medium text-accent-hover dark:text-accent"
                          : "border-edge bg-surface text-ink-2 hover:border-accent/40"
                      }`}
                    >
                      <span>{sub.kind === "figure" ? "图" : "节"}</span>
                      <span className="max-w-[11rem] truncate">{sub.label}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <label className="block">
            <span className="mb-1.5 block text-[12px] font-medium text-ink-2">
              补充修订指令（可选）
            </span>
            <textarea
              value={instructions}
              onChange={(e) => setInstructions(e.target.value)}
              rows={3}
              placeholder="可选：填写本次重跑补充要求，例如加强表3对比或调整图2排版"
              className="w-full resize-y rounded-xl border border-edge bg-canvas px-3 py-2 text-[13px] leading-5 outline-none transition-colors placeholder:text-ink-3 focus:border-accent/60"
            />
          </label>

          {error && (
            <div className="rounded-xl bg-danger/10 px-3 py-2 text-[12px] text-danger">
              {error}
            </div>
          )}
        </div>

        <div className="flex items-center justify-end gap-2.5 border-t border-edge bg-canvas/50 px-5 py-3">
          <button
            type="button"
            onClick={onClose}
            disabled={busy}
            className="rounded-xl border border-edge bg-surface px-4 py-1.5 text-[13px] font-medium text-ink-2 transition-colors hover:bg-surface-2 disabled:opacity-40"
          >
            取消
          </button>
          <button
            type="button"
            onClick={() => void handleConfirm()}
            disabled={busy}
            className="rounded-xl bg-accent-solid px-4 py-1.5 text-[13px] font-semibold text-on-accent transition-colors hover:bg-accent-solid-hover disabled:opacity-50"
          >
            {busy ? "正在发起…" : "确认重跑"}
          </button>
        </div>
      </div>
    </div>
  );
}
