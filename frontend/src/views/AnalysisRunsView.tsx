import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { useAuthedBlobUrl } from "@/hooks/useAuthedBlobUrl";
import { api, authedFetch } from "@/lib/api";
import { isCompleteStatus } from "@/lib/protocolTask";
import { toast } from "@/stores/toastStore";

type AnalysisRun = {
  id: string;
  status: string;
  script_path?: string | null;
  script_sha256?: string | null;
  inputs: Record<string, unknown>;
  parameters: Record<string, unknown>;
  environment: Record<string, unknown>;
  outputs: Record<string, unknown>;
  stdout_preview?: string | null;
  stderr_preview?: string | null;
  stdout?: string | null;
  stderr?: string | null;
  exit_code?: number | null;
  started_at: number;
  finished_at?: number | null;
};

type ResearchClaim = {
  id: string;
  text: string;
  status?: string;
};

type AnalysisMatrixRun = {
  id: string;
  status?: string;
  script_path?: string | null;
  parameters?: Record<string, unknown>;
  metrics?: Record<string, unknown>;
  outputs?: Record<string, unknown>;
};

type AnalysisMatrixResponse = {
  runs: AnalysisMatrixRun[];
  parameter_keys: string[];
  metric_keys: string[];
};

type DatasetPreviewResponse = {
  columns: string[];
  rows: Array<Record<string, unknown> | unknown[]>;
  total_rows: number;
  stats?: Record<string, unknown>;
};

const FIGURE_EXT_RE = /\.(png|jpe?g|svg|webp)$/i;
const TABULAR_EXT_RE = /\.(csv|tsv|xlsx|xls|parquet)$/i;

function extractFigurePaths(outputs: Record<string, unknown> | undefined): string[] {
  if (!outputs) return [];
  const paths: string[] = [];
  const pushIfFigure = (val: unknown) => {
    if (typeof val === "string" && FIGURE_EXT_RE.test(val.trim())) {
      const clean = val.trim();
      if (!paths.includes(clean)) paths.push(clean);
    }
  };
  for (const key of ["figures", "images", "charts", "plots"]) {
    const v = outputs[key];
    if (Array.isArray(v)) v.forEach(pushIfFigure);
  }
  for (const v of Object.values(outputs)) {
    if (typeof v === "string") pushIfFigure(v);
    else if (Array.isArray(v)) v.forEach(pushIfFigure);
  }
  return paths;
}

function extractTabularInputs(inputs: Record<string, unknown> | undefined): string[] {
  if (!inputs) return [];
  const out: string[] = [];
  const visit = (v: unknown) => {
    if (typeof v === "string" && TABULAR_EXT_RE.test(v.trim())) {
      const clean = v.trim();
      if (!out.includes(clean)) out.push(clean);
    } else if (Array.isArray(v)) {
      v.forEach(visit);
    }
  };
  Object.values(inputs).forEach(visit);
  return out;
}

function formatCell(val: unknown): string {
  if (val === null || val === undefined) return "—";
  if (typeof val === "number") return Number.isInteger(val) ? String(val) : Number(val.toFixed(4)).toString();
  if (typeof val === "object") return JSON.stringify(val);
  return String(val);
}

async function postConfirmed<T>(url: string, body: Record<string, unknown> = {}): Promise<T> {
  const res = await authedFetch(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-RA-Confirmed": "1",
    },
    body: JSON.stringify({ ...body, confirm: true }),
  });
  const ct = res.headers.get("content-type") || "";
  return (ct.includes("application/json") ? await res.json() : await res.text()) as T;
}

function AuthedGalleryImage({ path }: { path: string }) {
  const url = `/api/workspace/file?path=${encodeURIComponent(path)}`;
  const { resolvedUrl, loading, error } = useAuthedBlobUrl(url);

  if (loading) {
    return (
      <div className="flex h-44 w-full items-center justify-center rounded-lg bg-surface text-[11px] text-ink-3">
        加载图表中…
      </div>
    );
  }
  if (error || !resolvedUrl) {
    return (
      <div className="flex h-44 w-full items-center justify-center rounded-lg bg-surface px-2 text-center text-[11px] text-danger">
        图表加载失败{error ? `：${error}` : ""}
      </div>
    );
  }
  return (
    <img
      src={resolvedUrl}
      alt={path}
      className="h-44 w-full rounded-lg bg-surface object-contain"
    />
  );
}

type PendingExecConfirm =
  | { kind: "rerun"; run: AnalysisRun }
  | { kind: "start"; scriptPath: string; parameters: Record<string, unknown> };

export function AnalysisRunsView() {
  const [searchParams] = useSearchParams();
  const deepId = searchParams.get("id");
  const [runs, setRuns] = useState<AnalysisRun[]>([]);
  const [claims, setClaims] = useState<ResearchClaim[]>([]);
  const [selected, setSelected] = useState<AnalysisRun | null>(null);
  const [compareWith, setCompareWith] = useState("");
  const [comparison, setComparison] = useState<Record<string, unknown> | null>(null);
  const [claimId, setClaimId] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  const [matrix, setMatrix] = useState<AnalysisMatrixResponse | null>(null);
  const [selectedMatrixIds, setSelectedMatrixIds] = useState<string[]>([]);

  const [previewPath, setPreviewPath] = useState("");
  const [previewLimit, setPreviewLimit] = useState(20);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [datasetPreview, setDatasetPreview] = useState<DatasetPreviewResponse | null>(null);

  const [startModalOpen, setStartModalOpen] = useState(false);
  const [startScriptPath, setStartScriptPath] = useState("");
  const [startParamsText, setStartParamsText] = useState("{}");
  const [startingRun, setStartingRun] = useState(false);
  const [pendingConfirm, setPendingConfirm] = useState<PendingExecConfirm | null>(null);

  const refresh = useCallback(async () => {
    const [items, claimItems, matrixData] = await Promise.all([
      api.get<AnalysisRun[]>("/api/analysis/runs"),
      api.get<ResearchClaim[]>("/api/research/claims").catch(() => [] as ResearchClaim[]),
      api.get<AnalysisMatrixResponse>("/api/analysis/runs/matrix").catch(() => null),
    ]);
    setRuns(items);
    setClaims(Array.isArray(claimItems) ? claimItems : []);
    if (matrixData && Array.isArray(matrixData.runs)) {
      setMatrix(matrixData);
      setSelectedMatrixIds((prev) => {
        if (prev.length > 0) {
          const valid = new Set(matrixData.runs.map((r) => r.id));
          const kept = prev.filter((id) => valid.has(id));
          if (kept.length > 0) return kept;
        }
        return matrixData.runs.map((r) => r.id);
      });
    } else {
      setMatrix(null);
    }
    setSelected((current) => {
      if (deepId) {
        const matched = items.find((item) => item.id === deepId);
        if (matched) return matched;
      }
      return items.find((item) => item.id === current?.id) || items[0] || null;
    });
  }, [deepId]);

  const selectedId = selected?.id ?? null;
  useEffect(() => {
    setCompareWith("");
    setComparison(null);
  }, [selectedId]);

  useEffect(() => {
    let active = true;
    document.title = "研究助手 · 分析运行";
    refresh().catch((e: unknown) => {
      if (active) {
        toast.error(`加载分析运行失败：${e instanceof Error ? e.message : "未知错误"}`);
      }
    });
    return () => {
      active = false;
    };
  }, [refresh]);

  useEffect(() => {
    const hasActive = runs.some(
      (r) => r.status === "running" || r.status === "queued" || r.status === "stopping",
    );
    if (!hasActive) return;
    const timer = window.setInterval(() => {
      void refresh().catch(() => {});
    }, 2000);
    return () => window.clearInterval(timer);
  }, [runs, refresh]);

  const panels: Array<[string, Record<string, unknown>]> = selected
    ? [
        ["输入", selected.inputs],
        ["参数", selected.parameters],
        ["环境", selected.environment],
        ["输出", selected.outputs],
      ]
    : [];

  async function compare() {
    if (!selected || !compareWith || compareWith === selected.id) return;
    setBusy(true);
    try {
      const diff = await api.get<Record<string, unknown>>(
        `/api/analysis/runs/compare?left_id=${encodeURIComponent(selected.id)}&right_id=${encodeURIComponent(compareWith)}`,
      );
      setComparison(diff);
    } catch (e) {
      toast.error(`比较运行失败：${e instanceof Error ? e.message : "未知错误"}`);
    } finally {
      setBusy(false);
    }
  }

  async function stopRun(target: AnalysisRun) {
    if (busy) return;
    setBusy(true);
    try {
      await api.post(`/api/analysis/runs/${encodeURIComponent(target.id)}/stop`, {});
      const text = `已停止分析运行 ${target.id.slice(0, 8)}`;
      setMessage(text);
      toast.success(text);
      await refresh();
    } catch (e) {
      toast.error(`停止分析失败：${e instanceof Error ? e.message : "未知错误"}`);
    } finally {
      setBusy(false);
    }
  }

  function requestRerun() {
    if (!selected || busy) return;
    setPendingConfirm({ kind: "rerun", run: selected });
  }

  async function executeRerun(target: AnalysisRun) {
    setBusy(true);
    try {
      const result = await postConfirmed<{ run: AnalysisRun }>(
        `/api/analysis/runs/${encodeURIComponent(target.id)}/rerun`,
      );
      const text = `已创建复现运行 ${result.run.id.slice(0, 8)}`;
      setMessage(text);
      toast.success(text);
      setPendingConfirm(null);
      await refresh();
    } catch (e) {
      toast.error(`复现运行失败：${e instanceof Error ? e.message : "未知错误"}`);
      setPendingConfirm(null);
    } finally {
      setBusy(false);
    }
  }

  async function attachEvidence() {
    if (!selected || !claimId.trim()) return;
    setBusy(true);
    try {
      await api.post(`/api/analysis/runs/${selected.id}/evidence`, { claim_id: claimId.trim() });
      const text = "分析结果已挂接到主张证据";
      setMessage(text);
      setClaimId("");
      toast.success(text);
    } catch (e) {
      toast.error(`挂接证据失败：${e instanceof Error ? e.message : "未知错误"}`);
    } finally {
      setBusy(false);
    }
  }

  async function loadDatasetPreview(targetPath?: string) {
    const path = (targetPath ?? previewPath).trim();
    if (!path || previewLoading) return;
    setPreviewLoading(true);
    try {
      const data = await api.post<DatasetPreviewResponse>("/api/analysis/datasets/preview", {
        path,
        limit: previewLimit,
      });
      setDatasetPreview(data);
    } catch (e) {
      toast.error(`预览数据集失败：${e instanceof Error ? e.message : "未知错误"}`);
    } finally {
      setPreviewLoading(false);
    }
  }

  function startNewAnalysis(e: React.FormEvent) {
    e.preventDefault();
    if (startingRun) return;
    const scriptPath = startScriptPath.trim();
    if (!scriptPath) return;
    let parsedParams: Record<string, unknown> = {};
    const rawParams = startParamsText.trim();
    if (rawParams) {
      try {
        const val = JSON.parse(rawParams) as unknown;
        if (!val || typeof val !== "object" || Array.isArray(val)) {
          toast.error("参数必须是 JSON 对象，例如 {\"lr\": 0.01}");
          return;
        }
        parsedParams = val as Record<string, unknown>;
      } catch {
        toast.error("参数 JSON 格式无效");
        return;
      }
    }
    setPendingConfirm({ kind: "start", scriptPath, parameters: parsedParams });
  }

  async function executeStartNewAnalysis(
    scriptPath: string,
    parsedParams: Record<string, unknown>,
  ) {
    setStartingRun(true);
    try {
      const res = await postConfirmed<{ run: AnalysisRun }>("/api/analysis/runs/start", {
        script_path: scriptPath,
        parameters: parsedParams,
      });
      toast.success(`已启动分析运行 ${res.run?.id?.slice(0, 8) || ""}`);
      setPendingConfirm(null);
      setStartModalOpen(false);
      setStartScriptPath("");
      setStartParamsText("{}");
      await refresh();
      if (res.run) setSelected(res.run);
    } catch (e) {
      toast.error(`启动分析失败：${e instanceof Error ? e.message : "未知错误"}`);
      setPendingConfirm(null);
    } finally {
      setStartingRun(false);
    }
  }

  async function confirmExecution() {
    if (!pendingConfirm) return;
    if (pendingConfirm.kind === "rerun") {
      await executeRerun(pendingConfirm.run);
    } else {
      await executeStartNewAnalysis(pendingConfirm.scriptPath, pendingConfirm.parameters);
    }
  }

  function toggleMatrixRun(runId: string) {
    setSelectedMatrixIds((prev) =>
      prev.includes(runId) ? prev.filter((id) => id !== runId) : [...prev, runId],
    );
  }

  const matrixRuns = (matrix?.runs ?? []).filter((r) => selectedMatrixIds.includes(r.id));
  const galleryFigures = (() => {
    const items: Array<{ runId: string; path: string }> = [];
    const sourceRuns =
      matrixRuns.length > 0
        ? matrixRuns
        : selected
          ? [{ id: selected.id, outputs: selected.outputs }]
          : [];
    for (const r of sourceRuns) {
      const figs = extractFigurePaths(r.outputs);
      for (const p of figs) {
        items.push({ runId: r.id, path: p });
      }
    }
    return items;
  })();
  const quickTabularPaths = extractTabularInputs(selected?.inputs);
  const selectedIsRunning =
    selected?.status === "running" ||
    selected?.status === "queued" ||
    selected?.status === "stopping";
  const runStdout = selected ? (selected.stdout_preview ?? selected.stdout ?? "") : "";
  const runStderr = selected ? (selected.stderr_preview ?? selected.stderr ?? "") : "";

  return (
    <div className="flex h-full min-h-0">
      <aside className="w-80 shrink-0 overflow-y-auto border-r border-edge bg-canvas p-3">
        <div className="mb-3 flex items-start justify-between gap-2 px-1">
          <div>
            <h1 className="text-sm font-semibold">分析运行</h1>
            <p className="text-[11px] text-ink-3">脚本、输入、参数和输出的复现记录</p>
          </div>
          <button
            type="button"
            onClick={() => setStartModalOpen(true)}
            className="shrink-0 rounded-lg bg-accent-solid px-2.5 py-1 text-[11px] font-medium text-on-accent hover:opacity-90"
          >
            启动新分析
          </button>
        </div>
        <div className="space-y-2">
          {runs.map((run) => (
            <button
              key={run.id}
              type="button"
              onClick={() => {
                setSelected(run);
                setCompareWith("");
                setComparison(null);
              }}
              className={`w-full rounded-xl border p-3 text-left ${
                selected?.id === run.id ? "border-accent/50 bg-accent-tint/35" : "border-edge bg-surface"
              }`}
            >
              <div className="flex items-center gap-2">
                <span
                  className={`h-2 w-2 rounded-full ${
                    isCompleteStatus(run.status) ? "bg-ok" : run.status === "failed" ? "bg-danger" : "bg-warn"
                  }`}
                />
                <span className="text-xs font-medium">{run.status}</span>
                <span className="ml-auto font-mono text-[11px] text-ink-3">{run.id.slice(0, 8)}</span>
              </div>
              <div className="mt-1.5 truncate text-[11px] text-ink-2">{run.script_path || "未指定脚本"}</div>
            </button>
          ))}
          {runs.length === 0 && (
            <div className="rounded-xl border border-dashed border-edge p-6 text-center text-xs text-ink-3">
              尚无分析运行记录
            </div>
          )}
        </div>
      </aside>

      <section aria-label="分析运行详情" className="min-w-0 flex-1 overflow-y-auto p-6">
        {selected ? (
          <div className="mx-auto max-w-4xl">
            <div className="mb-5">
              <div className="text-[11px] uppercase tracking-widest text-accent">Reproducible Analysis Run</div>
              <h2 className="mt-1 text-lg font-semibold">{selected.script_path || "未命名分析"}</h2>
              <p className="mt-1 break-all font-mono text-[11px] text-ink-3">
                script sha256: {selected.script_sha256 || "未计算"}
              </p>
              <div className="mt-3 flex flex-wrap gap-2">
                <button
                  type="button"
                  disabled={busy}
                  onClick={requestRerun}
                  className="rounded-lg bg-accent-solid px-3 py-2 text-xs font-medium text-on-accent disabled:opacity-50"
                >
                  复现运行
                </button>
                {selectedIsRunning && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void stopRun(selected)}
                    className="rounded-lg border border-danger/50 bg-danger/10 px-3 py-2 text-xs font-medium text-danger hover:bg-danger/20 disabled:opacity-50"
                  >
                    停止运行
                  </button>
                )}
                <select
                  aria-label="选择比较运行"
                  value={compareWith}
                  onChange={(e) => setCompareWith(e.target.value)}
                  className="rounded-lg border border-edge bg-surface px-2 py-2 text-xs"
                >
                  <option value="">选择另一运行比较…</option>
                  {runs
                    .filter((run) => run.id !== selected.id)
                    .map((run) => (
                      <option key={run.id} value={run.id}>
                        {run.id.slice(0, 8)} · {run.status}
                      </option>
                    ))}
                </select>
                <button
                  type="button"
                  disabled={busy || !compareWith || compareWith === selected.id}
                  onClick={() => void compare()}
                  className="rounded-lg border border-edge px-3 py-2 text-xs disabled:opacity-50"
                >
                  比较
                </button>
              </div>
              {message && <p className="mt-2 text-xs text-ok">{message}</p>}
            </div>

            <div className="grid gap-4 md:grid-cols-2">
              {panels.map(([label, value]) => (
                <section key={label} className="rounded-xl border border-edge bg-surface p-4">
                  <h3 className="text-xs font-semibold">{label}</h3>
                  <pre className="mt-2 max-h-52 overflow-auto whitespace-pre-wrap rounded-lg bg-surface-2 p-2.5 font-mono text-[11px] text-ink-2">
                    {JSON.stringify(value, null, 2)}
                  </pre>
                </section>
              ))}
            </div>

            <div className="mt-4 rounded-xl border border-edge bg-surface p-4 text-xs text-ink-2">
              退出码：{selected.exit_code ?? "未结束"} · 状态：{selected.status}
            </div>

            <section className="mt-4 grid gap-4 md:grid-cols-2" aria-label="运行日志">
              <div className="rounded-xl border border-edge bg-surface p-4">
                <h3 className="text-xs font-semibold">标准输出 (stdout)</h3>
                <pre className="mt-2 max-h-56 overflow-auto whitespace-pre-wrap rounded-lg bg-surface-2 p-2.5 font-mono text-[11px] text-ink-2">
                  {runStdout || "（无标准输出）"}
                </pre>
              </div>
              <div className="rounded-xl border border-edge bg-surface p-4">
                <h3 className="text-xs font-semibold">错误输出 (stderr)</h3>
                <pre
                  className={`mt-2 max-h-56 overflow-auto whitespace-pre-wrap rounded-lg bg-surface-2 p-2.5 font-mono text-[11px] ${
                    runStderr ? "text-danger" : "text-ink-3"
                  }`}
                >
                  {runStderr || "（无错误输出）"}
                </pre>
              </div>
            </section>

            {comparison && (
              <section className="mt-4 rounded-xl border border-edge bg-surface p-4">
                <h3 className="text-sm font-semibold">运行差异</h3>
                <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap rounded-lg bg-canvas p-3 font-mono text-xs">
                  {JSON.stringify(comparison.changes || {}, null, 2)}
                </pre>
              </section>
            )}

            <section className="mt-4 rounded-xl border border-edge bg-surface p-4">
              <h3 className="text-sm font-semibold">挂接主张证据</h3>
              <div className="mt-2 flex gap-2">
                <select
                  aria-label="选择要挂接的主张"
                  value={claimId}
                  onChange={(e) => setClaimId(e.target.value)}
                  className="min-w-0 flex-1 rounded-lg border border-edge bg-canvas px-3 py-2 text-xs"
                >
                  <option value="">
                    {claims.length === 0 ? "暂无可选主张（请先在研究工作台创建主张）" : "选择主张…"}
                  </option>
                  {claims.map((claim) => (
                    <option key={claim.id} value={claim.id}>
                      {claim.text || claim.id.slice(0, 8)}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  disabled={busy || !claimId.trim()}
                  onClick={() => void attachEvidence()}
                  className="rounded-lg bg-accent-solid px-3 py-2 text-xs text-on-accent disabled:opacity-50"
                >
                  挂接
                </button>
              </div>
            </section>

            {/* 多运行参数与指标对比矩阵 */}
            {matrix && matrix.runs.length > 0 && (
              <section className="mt-4 rounded-xl border border-edge bg-surface p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h3 className="text-sm font-semibold">多运行参数与指标对比矩阵</h3>
                    <p className="mt-0.5 text-[11px] text-ink-3">勾选需要横向对比的运行记录</p>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {matrix.runs.map((r) => {
                      const checked = selectedMatrixIds.includes(r.id);
                      return (
                        <label
                          key={r.id}
                          className={`flex cursor-pointer items-center gap-1 rounded-md border px-2 py-0.5 font-mono text-[11px] ${
                            checked
                              ? "border-accent/40 bg-accent-tint/40 text-accent-hover dark:text-accent"
                              : "border-edge bg-canvas text-ink-3"
                          }`}
                        >
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => toggleMatrixRun(r.id)}
                            className="accent-[var(--ra-accent)]"
                          />
                          {r.id.slice(0, 8)}
                        </label>
                      );
                    })}
                  </div>
                </div>
                {matrixRuns.length > 0 && (
                  <div className="mt-3 overflow-x-auto">
                    <table className="w-full border-collapse text-left text-[12px]">
                      <thead>
                        <tr className="border-b border-edge text-ink-3">
                          <th className="py-1.5 pr-3 font-medium">运行</th>
                          <th className="py-1.5 pr-3 font-medium">状态</th>
                          {matrix.parameter_keys.map((pk) => (
                            <th key={`p-${pk}`} className="py-1.5 pr-3 font-mono font-medium">
                              param:{pk}
                            </th>
                          ))}
                          {matrix.metric_keys.map((mk) => (
                            <th key={`m-${mk}`} className="py-1.5 pr-3 font-mono font-medium text-accent">
                              {mk}
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {matrixRuns.map((r) => (
                          <tr key={r.id} className="border-b border-edge/50 last:border-0">
                            <td className="py-1.5 pr-3 font-mono text-ink">{r.id.slice(0, 8)}</td>
                            <td className="py-1.5 pr-3 text-ink-2">{r.status || "—"}</td>
                            {matrix.parameter_keys.map((pk) => (
                              <td key={`p-${r.id}-${pk}`} className="py-1.5 pr-3 font-mono text-ink-2">
                                {formatCell(r.parameters?.[pk])}
                              </td>
                            ))}
                            {matrix.metric_keys.map((mk) => (
                              <td key={`m-${r.id}-${mk}`} className="py-1.5 pr-3 font-mono font-medium text-ink">
                                {formatCell(r.metrics?.[mk] ?? r.outputs?.[mk])}
                              </td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
            )}

            {/* 并排生成图表画廊 */}
            {galleryFigures.length > 0 && (
              <section className="mt-4 rounded-xl border border-edge bg-surface p-4">
                <h3 className="text-sm font-semibold">生成图表画廊 ({galleryFigures.length})</h3>
                <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                  {galleryFigures.map((fig) => (
                    <figure
                      key={`${fig.runId}-${fig.path}`}
                      className="overflow-hidden rounded-xl border border-edge bg-canvas p-2"
                    >
                      <AuthedGalleryImage path={fig.path} />
                      <figcaption className="mt-1.5 flex items-center justify-between gap-2 px-1 text-[11px] text-ink-2">
                        <span className="truncate font-mono" title={fig.path}>
                          {fig.path.split("/").pop() || fig.path}
                        </span>
                        <span className="shrink-0 font-mono text-ink-3">{fig.runId.slice(0, 8)}</span>
                      </figcaption>
                    </figure>
                  ))}
                </div>
              </section>
            )}

            {/* CSV / Excel / Parquet 数据集预览 */}
            <section className="mt-4 rounded-xl border border-edge bg-surface p-4">
              <h3 className="text-sm font-semibold">数据集预览（CSV / Excel / Parquet）</h3>
              {quickTabularPaths.length > 0 && (
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {quickTabularPaths.map((p) => (
                    <button
                      key={p}
                      type="button"
                      onClick={() => {
                        setPreviewPath(p);
                        void loadDatasetPreview(p);
                      }}
                      className="rounded-md border border-edge bg-canvas px-2 py-0.5 font-mono text-[11px] text-ink-2 hover:border-accent/50 hover:text-accent"
                    >
                      {p}
                    </button>
                  ))}
                </div>
              )}
              <form
                className="mt-2 flex flex-wrap gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  void loadDatasetPreview();
                }}
              >
                <input
                  value={previewPath}
                  onChange={(e) => setPreviewPath(e.target.value)}
                  placeholder="输入工作区数据集路径，如 data/results.csv"
                  aria-label="数据集路径"
                  className="min-w-[200px] flex-1 rounded-lg border border-edge bg-canvas px-3 py-1.5 font-mono text-xs outline-none focus:border-accent"
                />
                <select
                  aria-label="预览行数"
                  value={previewLimit}
                  onChange={(e) => setPreviewLimit(Number(e.target.value))}
                  className="rounded-lg border border-edge bg-canvas px-2.5 py-1.5 text-xs"
                >
                  <option value={20}>前 20 行</option>
                  <option value={50}>前 50 行</option>
                  <option value={100}>前 100 行</option>
                </select>
                <button
                  type="submit"
                  disabled={previewLoading || !previewPath.trim()}
                  className="rounded-lg border border-edge bg-canvas px-3 py-1.5 text-xs font-medium hover:border-accent/50 disabled:opacity-50"
                >
                  {previewLoading ? "加载中…" : "预览数据集"}
                </button>
              </form>
              {datasetPreview && (
                <div className="mt-3">
                  <div className="mb-2 flex items-center justify-between text-[11px] text-ink-3">
                    <span>共 {datasetPreview.total_rows} 行 · {datasetPreview.columns.length} 列</span>
                  </div>
                  <div className="max-h-72 overflow-auto rounded-lg border border-edge">
                    <table className="w-full border-collapse text-left text-[11px]">
                      <thead className="sticky top-0 bg-surface-2">
                        <tr className="border-b border-edge text-ink-2">
                          {datasetPreview.columns.map((col) => (
                            <th key={col} className="px-2.5 py-1.5 font-mono font-medium">
                              {col}
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {datasetPreview.rows.map((row, idx) => (
                          <tr key={idx} className="border-b border-edge/50 last:border-0">
                            {datasetPreview.columns.map((col, colIdx) => {
                              const cellVal = Array.isArray(row)
                                ? row[colIdx]
                                : (row as Record<string, unknown>)[col];
                              return (
                                <td key={`${idx}-${col}`} className="px-2.5 py-1 font-mono text-ink-2">
                                  {formatCell(cellVal)}
                                </td>
                              );
                            })}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </section>
          </div>
        ) : (
          <div className="flex h-full items-center justify-center text-sm text-ink-3">选择一条分析运行记录</div>
        )}
      </section>

      {startModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
          role="presentation"
          onClick={(e) => {
            if (e.target === e.currentTarget && !startingRun) setStartModalOpen(false);
          }}
        >
          <form
            role="dialog"
            aria-modal="true"
            aria-label="启动新分析"
            onSubmit={startNewAnalysis}
            className="w-full max-w-md rounded-2xl border border-edge bg-surface p-5 shadow-2xl"
          >
            <h2 className="text-base font-semibold">启动新分析</h2>
            <p className="mt-1 text-xs text-ink-3">指定分析脚本与运行参数，生成可复现的分析记录。</p>
            <div className="mt-4 space-y-3">
              <label className="block">
                <span className="mb-1 block text-xs text-ink-2">脚本路径</span>
                <input
                  value={startScriptPath}
                  onChange={(e) => setStartScriptPath(e.target.value)}
                  placeholder="例如：scripts/train_eval.py"
                  className="w-full rounded-lg border border-edge bg-canvas px-3 py-2 font-mono text-xs outline-none focus:border-accent"
                />
              </label>
              <label className="block">
                <span className="mb-1 block text-xs text-ink-2">运行参数（JSON）</span>
                <textarea
                  rows={4}
                  value={startParamsText}
                  onChange={(e) => setStartParamsText(e.target.value)}
                  className="w-full rounded-lg border border-edge bg-canvas px-3 py-2 font-mono text-xs outline-none focus:border-accent"
                />
              </label>
            </div>
            <div className="mt-4 flex justify-end gap-2">
              <button
                type="button"
                disabled={startingRun}
                onClick={() => setStartModalOpen(false)}
                className="rounded-lg border border-edge px-3 py-1.5 text-xs"
              >
                取消
              </button>
              <button
                type="submit"
                disabled={startingRun || !startScriptPath.trim()}
                className="rounded-lg bg-accent-solid px-3 py-1.5 text-xs font-medium text-on-accent disabled:opacity-50"
              >
                {startingRun ? "启动中…" : "确认启动"}
              </button>
            </div>
          </form>
        </div>
      )}

      <ConfirmDialog
        open={pendingConfirm !== null}
        title={pendingConfirm?.kind === "rerun" ? "确认复现执行分析脚本？" : "确认执行分析脚本？"}
        description={
          pendingConfirm?.kind === "rerun"
            ? `将在本机 Python 环境中复现运行脚本「${pendingConfirm.run.script_path || pendingConfirm.run.id}」。确认继续？`
            : pendingConfirm?.kind === "start"
              ? `将在本机 Python 环境中执行工作区脚本「${pendingConfirm.scriptPath}」。确认继续？`
              : ""
        }
        confirmLabel="确认执行"
        busy={busy || startingRun}
        onCancel={() => {
          if (!busy && !startingRun) setPendingConfirm(null);
        }}
        onConfirm={() => void confirmExecution()}
      />
    </div>
  );
}
