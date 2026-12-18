import { useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import type { RunEventRecord } from "@/lib/types";

interface AnalysisInput {
  path?: string;
  sha256?: string;
  size?: number;
}

interface AnalysisScript {
  path?: string;
  sha256?: string;
  size?: number;
  content?: string;
  truncated?: boolean;
}

interface AnalysisSnapshot {
  status?: string;
  inputs?: AnalysisInput[];
  inputs_hash?: string;
  scripts?: AnalysisScript[];
  metrics?: Record<string, unknown>;
  summary_excerpt?: string;
}

function isAnalysisSnapshot(value: unknown): value is AnalysisSnapshot {
  if (!value || typeof value !== "object") return false;
  const rec = value as Record<string, unknown>;
  return (
    Array.isArray(rec.inputs) ||
    Array.isArray(rec.scripts) ||
    (rec.metrics !== null && typeof rec.metrics === "object")
  );
}

function shortHash(value: string | undefined): string {
  if (!value) return "—";
  return value.length > 12 ? `${value.slice(0, 12)}…` : value;
}

function formatMetricValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "number") {
    return Number.isInteger(value) ? String(value) : value.toPrecision(6);
  }
  if (typeof value === "string" || typeof value === "boolean") return String(value);
  try {
    const raw = JSON.stringify(value);
    return raw.length > 160 ? `${raw.slice(0, 160)}…` : raw;
  } catch {
    return String(value);
  }
}

/** 实证分析快照面板：展示 analysis 阶段脚本快照、输入数据哈希与核心统计指标。 */
export function TaskAnalysisPanel({
  dockRoot,
  dockRefreshKey,
  runEvents,
}: {
  dockRoot: string | null;
  dockRefreshKey: number;
  runEvents: RunEventRecord[];
}) {
  const [snapshot, setSnapshot] = useState<AnalysisSnapshot | null>(null);

  useEffect(() => {
    let alive = true;
    if (!dockRoot) {
      setSnapshot(null);
      return;
    }
    const root = dockRoot.replace(/\/+$/, "");
    const snapshotPath = `${root}/sources/analysis_snapshot.json`;
    api
      .get<{ kind?: string; content?: string } | AnalysisSnapshot>(
        `/api/workspace/file?path=${encodeURIComponent(snapshotPath)}`,
      )
      .then((res) => {
        if (!alive) return;
        let parsed: unknown = null;
        if (
          res &&
          typeof res === "object" &&
          "content" in res &&
          typeof (res as { content?: unknown }).content === "string"
        ) {
          try {
            parsed = JSON.parse((res as { content: string }).content);
          } catch {
            parsed = null;
          }
        } else {
          parsed = res;
        }
        setSnapshot(isAnalysisSnapshot(parsed) ? parsed : null);
      })
      .catch(() => {
        if (alive) setSnapshot(null);
      });
    return () => {
      alive = false;
    };
  }, [dockRoot, dockRefreshKey]);

  const metricRows = useMemo<Array<[string, string]>>(() => {
    const metrics = snapshot?.metrics;
    if (!metrics || typeof metrics !== "object") return [];
    const nested = (metrics as Record<string, unknown>).metrics;
    const source =
      nested && typeof nested === "object" && !Array.isArray(nested)
        ? (nested as Record<string, unknown>)
        : metrics;
    const rows: Array<[string, string]> = [];
    for (const [key, value] of Object.entries(source)) {
      if (key === "datasets" || key === "tables") continue;
      rows.push([key, formatMetricValue(value)]);
      if (rows.length >= 20) break;
    }
    return rows;
  }, [snapshot]);

  const analysisEvent = useMemo(() => {
    let last: RunEventRecord | null = null;
    for (const ev of runEvents) {
      if (ev.kind === "stage_analysis") last = ev;
    }
    return last;
  }, [runEvents]);

  if (!snapshot) return null;

  const inputs = snapshot.inputs ?? [];
  const scripts = snapshot.scripts ?? [];
  const datasetCount = Array.isArray(snapshot.metrics?.datasets)
    ? snapshot.metrics!.datasets.length
    : null;
  const eventData = (analysisEvent?.data ?? {}) as Record<string, unknown>;
  const eventElapsed =
    typeof eventData.duration_seconds === "number"
      ? `${eventData.duration_seconds.toFixed(1)}s`
      : null;
  const eventTokens =
    typeof eventData.tokens === "number" ? `${eventData.tokens} tok` : null;

  return (
    <section
      data-testid="analysis-snapshot-panel"
      className="rounded-2xl border border-edge bg-surface p-5 shadow-card"
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <h2 className="text-[14px] font-semibold text-ink">实证分析快照</h2>
          {snapshot.status && (
            <span className="rounded-md bg-accent-tint px-2 py-0.5 text-[11px] font-medium text-accent-hover dark:text-accent">
              {snapshot.status === "resumed" ? "复用已有分析产物" : "已完成"}
            </span>
          )}
          {datasetCount !== null && (
            <span className="text-[11px] text-ink-3">{datasetCount} 个数据集</span>
          )}
        </div>
        {(eventElapsed || eventTokens) && (
          <span className="font-mono text-[11px] text-ink-3">
            {[eventElapsed, eventTokens].filter(Boolean).join(" · ")}
          </span>
        )}
      </div>

      <div className="grid gap-3 lg:grid-cols-2">
        <div className="rounded-xl border border-edge/70 bg-canvas px-3 py-2.5">
          <div className="mb-1.5 flex items-center justify-between text-[12px] font-semibold text-ink-2">
            <span>输入数据哈希</span>
            {snapshot.inputs_hash && (
              <span
                className="font-mono text-[11px] font-normal text-ink-3"
                title={snapshot.inputs_hash}
              >
                {shortHash(snapshot.inputs_hash)}
              </span>
            )}
          </div>
          {inputs.length === 0 ? (
            <p className="text-[12px] text-ink-3">未记录输入数据文件。</p>
          ) : (
            <ul className="space-y-1.5">
              {inputs.map((item, idx) => (
                <li
                  key={`${item.path ?? "input"}-${idx}`}
                  className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[12px]"
                >
                  <span className="max-w-full truncate font-medium text-ink" title={item.path}>
                    {item.path || "(unknown)"}
                  </span>
                  <code
                    className="rounded bg-surface-2 px-1.5 py-0.5 font-mono text-[11px] text-ink-2"
                    title={item.sha256}
                  >
                    sha256:{shortHash(item.sha256)}
                  </code>
                  {typeof item.size === "number" && (
                    <span className="font-mono text-[11px] text-ink-3">{item.size} B</span>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="rounded-xl border border-edge/70 bg-canvas px-3 py-2.5">
          <div className="mb-1.5 text-[12px] font-semibold text-ink-2">核心统计指标</div>
          {metricRows.length === 0 ? (
            <p className="text-[12px] text-ink-3">metrics.json 中暂无核心指标。</p>
          ) : (
            <div className="max-h-56 overflow-y-auto">
              <table className="w-full text-left text-[12px]">
                <tbody>
                  {metricRows.map(([key, value]) => (
                    <tr key={key} className="border-b border-edge/40 last:border-b-0">
                      <td className="py-1 pr-3 font-medium text-ink-2">{key}</td>
                      <td className="py-1 text-right font-mono text-ink">{value}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>

      <div className="mt-3 rounded-xl border border-edge/70 bg-canvas px-3 py-2.5">
        <div className="mb-1.5 text-[12px] font-semibold text-ink-2">
          Python 脚本快照 ({scripts.length})
        </div>
        {scripts.length === 0 ? (
          <p className="text-[12px] text-ink-3">本次分析未捕获到脚本快照。</p>
        ) : (
          <div className="space-y-2">
            {scripts.map((script, idx) => (
              <details
                key={`${script.path ?? "script"}-${idx}`}
                className="rounded-lg border border-edge/60 bg-surface px-3 py-2"
              >
                <summary className="cursor-pointer select-none text-[12px] font-medium text-ink-2 hover:text-ink">
                  <span className="font-mono">{script.path || `script_${idx + 1}.py`}</span>
                  <span className="ml-2 font-mono text-[11px] font-normal text-ink-3">
                    sha256:{shortHash(script.sha256)}
                  </span>
                  {script.truncated && (
                    <span className="ml-2 text-[11px] font-normal text-warn">已截断</span>
                  )}
                </summary>
                <pre className="mt-2 max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-md bg-surface-2 p-2 font-mono text-[11px] leading-relaxed text-ink">
                  {script.content || "(脚本内容为空)"}
                </pre>
              </details>
            ))}
          </div>
        )}
      </div>
    </section>
  );
}
