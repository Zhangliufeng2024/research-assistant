import { useEffect, useMemo, useState } from "react";
import { Markdown } from "@/components/Markdown";
import { CitationWorkbench } from "@/components/tasks/CitationWorkbench";
import {
  PreSubmissionReportPanel,
  type PrecheckReportLike,
} from "@/components/tasks/PreSubmissionReportPanel";
import {
  extractCitationBlameTargets,
  normalizeGatesReport,
  summarizeCitationVerification,
  type NormalizedGatesReport,
} from "@/components/tasks/tasksViewModel";
import { api } from "@/lib/api";
import type { PaperDetail, PipelineStageKey, RunEventRecord, StageSubTarget } from "@/lib/types";

export interface TaskQualityAuditPanelProps {
  isPaperWorkflow: boolean;
  dockRoot: string | null;
  dockRefreshKey: number;
  runName?: string | null;
  canRerun: boolean;
  rfSubTargets: StageSubTarget[];
  runEvents: RunEventRecord[];
  paperDetail: PaperDetail | null;
  onOpenRerun: (stage: PipelineStageKey, targets: string[] | null) => void;
}

export function TaskQualityAuditPanel({
  isPaperWorkflow,
  dockRoot,
  dockRefreshKey,
  runName,
  canRerun,
  rfSubTargets,
  runEvents,
  paperDetail,
  onOpenRerun,
}: TaskQualityAuditPanelProps) {
  const [gatesReport, setGatesReport] = useState<NormalizedGatesReport | null>(null);
  const [citationReport, setCitationReport] = useState<string | null>(null);
  const [factoryCard, setFactoryCard] = useState<PrecheckReportLike | null>(null);
  const [factoryLoading, setFactoryLoading] = useState(false);
  const [factoryError, setFactoryError] = useState<string | null>(null);

  // 切换选中运行/dockRoot 时立即清空旧的门控与引文报告，防止跨运行残留
  useEffect(() => {
    setGatesReport(null);
    setCitationReport(null);
    setFactoryCard(null);
    setFactoryError(null);
  }, [dockRoot]);

  // 论文流水线完成后加载同口径「论文出厂体检卡」（来自 gates_report.json）
  useEffect(() => {
    let alive = true;
    if (!isPaperWorkflow || !runName) {
      setFactoryCard(null);
      setFactoryLoading(false);
      setFactoryError(null);
      return;
    }
    setFactoryLoading(true);
    setFactoryError(null);
    api
      .get<PrecheckReportLike>(`/api/precheck/factory-card/${encodeURIComponent(runName)}`)
      .then((res) => {
        if (!alive) return;
        if (res && typeof res === "object" && "categories" in res) {
          setFactoryCard(res);
        } else {
          setFactoryCard(null);
        }
        setFactoryLoading(false);
      })
      .catch((e) => {
        if (!alive) return;
        setFactoryCard(null);
        setFactoryLoading(false);
        const status =
          e && typeof e === "object" && "status" in e
            ? (e as { status?: number }).status
            : undefined;
        // 旧运行或尚未跑门禁时没有 gates_report.json：静默隐藏，不打扰用户
        setFactoryError(status === 404 ? null : e instanceof Error ? e.message : "加载失败");
      });
    return () => {
      alive = false;
    };
  }, [isPaperWorkflow, runName, dockRoot, dockRefreshKey]);

  // 论文运行选中时拉取 gates_report.json 与 sources/CITATION_VERIFICATION.md
  useEffect(() => {
    let alive = true;
    if (!isPaperWorkflow || !dockRoot) {
      setGatesReport(null);
      setCitationReport(null);
      return;
    }
    const gatesPath = `${dockRoot}/gates_report.json`;
    const citationPath = `${dockRoot}/sources/CITATION_VERIFICATION.md`;

    api
      .get<{ kind?: string; content?: string } | Record<string, unknown>>(
        `/api/workspace/file?path=${encodeURIComponent(gatesPath)}`,
      )
      .then((res) => {
        if (!alive) return;
        let parsed: unknown = null;
        if (res && typeof res === "object" && "content" in res && typeof res.content === "string") {
          try {
            parsed = JSON.parse(res.content);
          } catch {
            parsed = null;
          }
        } else {
          parsed = res;
        }
        setGatesReport(normalizeGatesReport(parsed));
      })
      .catch(() => {
        if (alive) setGatesReport(null);
      });

    api
      .get<{ kind?: string; content?: string } | string>(
        `/api/workspace/file?path=${encodeURIComponent(citationPath)}`,
      )
      .then((res) => {
        if (!alive) return;
        const text =
          typeof res === "string"
            ? res
            : res && typeof res === "object" && typeof res.content === "string"
              ? res.content
              : "";
        setCitationReport(text.trim() ? text : null);
      })
      .catch(() => {
        if (alive) setCitationReport(null);
      });

    return () => {
      alive = false;
    };
  }, [isPaperWorkflow, dockRoot, dockRefreshKey]);

  // 门控检查结果提取
  const gateHighlights = useMemo(() => {
    const items: Array<{ name: string; ok: boolean; detail: string }> = [];
    for (const ev of runEvents) {
      if (ev.kind === "stage_review" || ev.kind.startsWith("gate_")) {
        const data = ev.data || {};
        const passed = data.stop_reason !== "error" && data.passed !== false;
        items.push({
          name: ev.kind === "stage_review" ? "论文质量审稿" : ev.kind,
          ok: passed,
          detail: typeof data.stop_reason === "string" ? `结束原因：${data.stop_reason}` : "已记录检查",
        });
      }
    }
    if (items.length === 0 && paperDetail) {
      if (paperDetail.status === "success") {
        items.push({ name: "文档交付检查", ok: true, detail: "最终成稿与引用已通过检查" });
      } else if (paperDetail.status === "partial") {
        items.push({ name: "文档交付检查", ok: false, detail: "目前仅有草稿，尚未完成最终定稿" });
      }
    }
    return items;
  }, [runEvents, paperDetail]);

  return (
    <section
      data-testid="quality-gates-panel"
      className="rounded-2xl border border-edge bg-surface p-5 shadow-card"
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <h2 className="text-[14px] font-semibold text-ink">质量门控结果</h2>
          {isPaperWorkflow && gatesReport && (
            <span
              className={`rounded-md px-2 py-0.5 text-[11px] font-medium ${
                gatesReport.passed
                  ? "bg-ok/10 text-ok"
                  : "bg-danger/10 text-danger"
              }`}
            >
              {gatesReport.passed ? "全部通过" : "存在未通过项"}
            </span>
          )}
          {isPaperWorkflow && gatesReport && gatesReport.revisionRound > 0 && (
            <span className="text-[11px] text-ink-3">
              第 {gatesReport.revisionRound} 轮修订
            </span>
          )}
        </div>
        {isPaperWorkflow && canRerun && (
          <div className="flex items-center gap-2.5">
            {gatesReport && gatesReport.results.some((g) => !g.passed) && (
              <button
                type="button"
                onClick={() => {
                  const citationFailed = gatesReport.results.some(
                    (g) => g.key === "citation" && !g.passed,
                  );
                  const blameTargets = citationFailed
                    ? extractCitationBlameTargets(gatesReport, rfSubTargets)
                    : null;
                  onOpenRerun(
                    citationFailed ? "research_figures" : "gates",
                    blameTargets,
                  );
                }}
                className="rounded-lg border border-accent/40 bg-accent-tint/50 px-2.5 py-1 text-[12px] font-medium text-accent-hover transition-colors hover:bg-accent-tint dark:text-accent"
              >
                定向重跑修复
              </button>
            )}
            <button
              type="button"
              onClick={() => onOpenRerun("gates", null)}
              className="text-[12px] font-medium text-accent hover:underline"
            >
              重跑质量门控 →
            </button>
          </div>
        )}
      </div>

      {isPaperWorkflow && gatesReport ? (
        <div className="space-y-3">
          <div className="flex flex-wrap gap-2">
            {gatesReport.results.map((g) => (
              <span
                key={g.key}
                data-testid={`gate-pill-${g.key}`}
                className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] font-medium ${
                  g.passed
                    ? "border-ok/35 bg-ok/10 text-ok"
                    : "border-danger/35 bg-danger/10 text-danger"
                }`}
              >
                <span>{g.label}</span>
                <span>{g.passed ? "通过" : "未通过"}</span>
              </span>
            ))}
          </div>

          {(() => {
            const failedItems = gatesReport.results.filter((g) => !g.passed);
            if (failedItems.length === 0) return null;
            return (
              <div className="rounded-xl border border-danger/30 bg-danger/5 p-3">
                <div className="mb-1.5 text-[12px] font-semibold text-danger">
                  未通过原因
                </div>
                <ul className="list-disc space-y-1 pl-4 text-[12px] text-ink">
                  {failedItems.flatMap((g) =>
                    g.failures.length > 0
                      ? g.failures.map((reason, idx) => (
                          <li key={`${g.key}-${idx}`}>
                            <span className="font-medium text-danger">[{g.key}]</span>{" "}
                            {reason}
                          </li>
                        ))
                      : [
                          <li key={`${g.key}-fallback`}>
                            <span className="font-medium text-danger">[{g.key}]</span>{" "}
                            {g.label}未通过检查
                          </li>,
                        ],
                  )}
                </ul>
              </div>
            );
          })()}

          {citationReport && <CitationWorkbench citationReport={citationReport} />}

          {citationReport && (
            <details className="rounded-xl border border-edge bg-canvas px-3 py-2">
              <summary className="cursor-pointer select-none text-[12px] font-medium text-ink-2 hover:text-ink">
                引文核验明细（CITATION_VERIFICATION.md）
                {(() => {
                  const snippet = summarizeCitationVerification(citationReport);
                  return snippet ? (
                    <span className="ml-2 font-normal text-ink-3">{snippet}</span>
                  ) : null;
                })()}
              </summary>
              <div className="mt-2 max-h-60 overflow-y-auto border-t border-edge/60 pt-2 text-[12px]">
                <Markdown>{citationReport}</Markdown>
              </div>
            </details>
          )}
        </div>
      ) : gateHighlights.length === 0 ? (
        <p className="text-[12px] text-ink-3">尚未运行质量门控检查。</p>
      ) : (
        <div className="grid gap-2 sm:grid-cols-2">
          {gateHighlights.map((g, i) => (
            <div
              key={`${g.name}-${i}`}
              className={`rounded-xl border px-3 py-2.5 text-[12px] ${
                g.ok
                  ? "border-ok/30 bg-ok/5 text-ink"
                  : "border-danger/30 bg-danger/5 text-ink"
              }`}
            >
              <div className="flex items-center justify-between font-medium">
                <span>{g.name}</span>
                <span className={g.ok ? "text-ok" : "text-danger"}>
                  {g.ok ? "通过" : "未通过"}
                </span>
              </div>
              <div className="mt-1 text-[11px] text-ink-2">{g.detail}</div>
            </div>
          ))}
        </div>
      )}

      {isPaperWorkflow && runName && (factoryLoading || factoryCard || factoryError) && (
        <div className="mt-4">
          <PreSubmissionReportPanel
            report={factoryCard}
            title="论文出厂体检卡"
            loading={factoryLoading}
            error={factoryError}
          />
        </div>
      )}
    </section>
  );
}
