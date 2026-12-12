import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "@/lib/api";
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
  exit_code?: number | null;
  started_at: number;
  finished_at?: number | null;
};

type ResearchClaim = {
  id: string;
  text: string;
  status?: string;
};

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

  const refresh = useCallback(async () => {
    const [items, claimItems] = await Promise.all([
      api.get<AnalysisRun[]>("/api/analysis/runs"),
      api.get<ResearchClaim[]>("/api/research/claims").catch(() => [] as ResearchClaim[]),
    ]);
    setRuns(items);
    setClaims(Array.isArray(claimItems) ? claimItems : []);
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

  async function rerun() {
    if (!selected) return;
    setBusy(true);
    try {
      const result = await api.post<{ run: AnalysisRun }>(`/api/analysis/runs/${selected.id}/rerun`);
      const text = `已创建复现运行 ${result.run.id.slice(0, 8)}`;
      setMessage(text);
      toast.success(text);
      await refresh();
    } catch (e) {
      toast.error(`复现运行失败：${e instanceof Error ? e.message : "未知错误"}`);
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

  return (
    <div className="flex h-full min-h-0">
      <aside className="w-80 shrink-0 overflow-y-auto border-r border-edge bg-canvas p-3">
        <div className="mb-3 px-1">
          <h1 className="text-sm font-semibold">分析运行</h1>
          <p className="text-[11px] text-ink-3">脚本、输入、参数和输出的复现记录</p>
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
                  onClick={() => void rerun()}
                  className="rounded-lg bg-accent-solid px-3 py-2 text-xs font-medium text-on-accent disabled:opacity-50"
                >
                  复现运行
                </button>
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
          </div>
        ) : (
          <div className="flex h-full items-center justify-center text-sm text-ink-3">选择一条分析运行记录</div>
        )}
      </section>
    </div>
  );
}
