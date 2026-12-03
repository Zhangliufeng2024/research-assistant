import { useState } from "react";
import type { DynamicWorkflowState } from "@/lib/types";

const WORKFLOW_STATUS_META: Record<
  DynamicWorkflowState["status"],
  { label: string; badgeClass: string; dotClass: string }
> = {
  running: {
    label: "运行中",
    badgeClass: "bg-accent/10 text-accent",
    dotClass: "bg-accent animate-pulse",
  },
  done: {
    label: "已完成",
    badgeClass: "bg-ok/15 text-ok",
    dotClass: "bg-ok",
  },
  failed: {
    label: "失败",
    badgeClass: "bg-danger/15 text-danger",
    dotClass: "bg-danger",
  },
  cancelled: {
    label: "已取消",
    badgeClass: "bg-surface-2 text-ink-3",
    dotClass: "bg-ink-3",
  },
};

const PHASE_PILL_STYLE: Record<string, string> = {
  running: "border-accent/40 bg-accent/10 text-accent font-medium",
  done: "border-ok/35 bg-ok/10 text-ok",
  failed: "border-danger/40 bg-danger/10 text-danger",
};

const WORKER_DOT_STYLE: Record<string, string> = {
  pending: "bg-ink-3",
  running: "bg-accent animate-pulse",
  done: "bg-ok",
  failed: "bg-danger",
  cancelled: "bg-ink-3",
};

/** Live progress panel for runtime dynamic workflows (`run_workflow` & `dynamic` preset). */
export function DynamicWorkflowPanel({
  workflow,
  compact = false,
}: {
  workflow: DynamicWorkflowState;
  compact?: boolean;
}) {
  const [logsOpen, setLogsOpen] = useState(false);
  const meta = WORKFLOW_STATUS_META[workflow.status] ?? WORKFLOW_STATUS_META.running;

  return (
    <div
      className={
        compact
          ? "border-t border-edge/80 bg-surface-2/40 px-3.5 py-2.5"
          : "rounded-2xl border border-edge bg-surface p-5 shadow-card"
      }
      data-testid="dynamic-workflow-panel"
    >
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <span className={`h-2 w-2 shrink-0 rounded-full ${meta.dotClass}`} />
          <span className="truncate text-[13px] font-semibold text-ink">
            {workflow.title || "动态工作流"}
          </span>
        </div>
        <div className="flex items-center gap-2">
          {typeof workflow.elapsed === "number" && (
            <span className="font-mono text-[11px] text-ink-3">
              {workflow.elapsed.toFixed(1)}s
            </span>
          )}
          <span
            className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${meta.badgeClass}`}
          >
            {meta.label}
          </span>
        </div>
      </div>

      {/* Phase pills */}
      {workflow.phases.length > 0 && (
        <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
          {workflow.phases.map((p, idx) => (
            <span
              key={`${p.name}-${idx}`}
              className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] ${
                PHASE_PILL_STYLE[p.status] ?? PHASE_PILL_STYLE.running
              }`}
            >
              <span>
                {p.status === "done" ? "✓" : p.status === "failed" ? "✕" : "●"}
              </span>
              <span>{p.name}</span>
            </span>
          ))}
        </div>
      )}

      {/* Worker cards */}
      {workflow.workers.length > 0 && (
        <div
          className={`mt-2.5 grid gap-2 ${
            compact ? "grid-cols-1 sm:grid-cols-2" : "grid-cols-1 sm:grid-cols-2 lg:grid-cols-3"
          }`}
        >
          {workflow.workers.map((w) => (
            <div
              key={w.id}
              className="rounded-xl border border-edge/80 bg-canvas px-2.5 py-2 text-[12px]"
            >
              <div className="flex items-center justify-between gap-1.5">
                <div className="flex min-w-0 items-center gap-1.5">
                  <span
                    className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                      WORKER_DOT_STYLE[w.status] ?? WORKER_DOT_STYLE.running
                    }`}
                  />
                  <span className="truncate font-medium text-ink">{w.role}</span>
                  <span className="truncate font-mono text-[11px] text-ink-3">
                    ({w.id})
                  </span>
                </div>
                {typeof w.elapsed === "number" && (
                  <span className="shrink-0 font-mono text-[11px] text-ink-3">
                    {w.elapsed.toFixed(1)}s
                  </span>
                )}
              </div>
              {w.error ? (
                <p className="mt-1 line-clamp-2 text-[11px] text-danger">{w.error}</p>
              ) : w.summary ? (
                <p className="mt-1 line-clamp-2 text-[11px] text-ink-2">{w.summary}</p>
              ) : null}
            </div>
          ))}
        </div>
      )}

      {/* Workflow error */}
      {workflow.error && (
        <div className="mt-2.5 rounded-lg border border-danger/30 bg-danger/5 px-2.5 py-1.5 text-[11px] text-danger">
          {workflow.error}
        </div>
      )}

      {/* Collapsible logs */}
      {workflow.logs.length > 0 && (
        <div className="mt-2.5">
          <button
            type="button"
            onClick={() => setLogsOpen((prev) => !prev)}
            className="text-[11px] font-medium text-ink-2 hover:text-ink"
          >
            {logsOpen ? "▾" : "▸"} 执行日志 ({workflow.logs.length})
          </button>
          {logsOpen && (
            <pre className="mt-1.5 max-h-40 overflow-auto whitespace-pre-wrap rounded-lg bg-surface-2 p-2 font-mono text-[11px] leading-4 text-ink-2">
              {workflow.logs.join("\n")}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}
