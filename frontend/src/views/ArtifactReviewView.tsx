import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { useAuthedBlobUrl } from "@/hooks/useAuthedBlobUrl";
import { toast } from "@/stores/toastStore";

type QualityGateItem = {
  name?: string;
  passed?: boolean;
  failures?: string[];
};

type Review = {
  id: string;
  artifact_path: string;
  status: string;
  version: number;
  comment: string;
  updated_at: number;
  task_id?: string | null;
  run_id?: string | null;
  thread_id?: string | null;
  metadata?: {
    sha256?: string;
    size?: number;
    artifact_type?: string;
    quality_gate_status?: string;
    quality_gates?: QualityGateItem[];
  };
};

type Inspector = {
  review: Review;
  provenance: Array<{
    from_type: string;
    from_id: string;
    to_type: string;
    to_id: string;
    relation: string;
  }>;
  quality_items: Array<{
    gate: string;
    severity: string;
    message: string;
    object_id: string;
  }>;
};

type Preview = {
  kind: string;
  content?: string;
  truncated?: boolean;
  size?: number;
  mime?: string;
  url?: string;
};

type DiffChange = {
  id: string;
  diff?: string;
  binary?: boolean;
};

export function ArtifactReviewView() {
  const [reviews, setReviews] = useState<Review[]>([]);
  const [selected, setSelected] = useState<Review | null>(null);
  const [comment, setComment] = useState("");
  const [inspector, setInspector] = useState<Inspector | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [diff, setDiff] = useState<DiffChange[]>([]);
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    const items = await api.get<Review[]>("/api/artifacts/reviews");
    setReviews(items);
    setSelected((current) => items.find((i) => i.id === current?.id) || items[0] || null);
  }, []);

  useEffect(() => {
    document.title = "研究助手 · 产物审阅";
    refresh().catch((err: unknown) => {
      toast.error(`加载产物审阅列表失败：${err instanceof Error ? err.message : "未知错误"}`);
    });
  }, [refresh]);

  useEffect(() => {
    if (!selected) return;
    setComment(selected.comment || "");
    let active = true;
    Promise.all([
      api.get<Inspector>(`/api/artifacts/reviews/${selected.id}`),
      api.get<Preview>(`/api/artifacts/reviews/${selected.id}/preview`),
      api.get<{ changes: DiffChange[] }>(`/api/artifacts/reviews/${selected.id}/diff`),
    ])
      .then(([detail, file, changes]) => {
        if (!active) return;
        setInspector(detail);
        setPreview(file);
        setDiff(changes.changes || []);
      })
      .catch(() => {
        if (!active) return;
        setInspector(null);
        setPreview(null);
        setDiff([]);
      });
    return () => {
      active = false;
    };
  }, [selected]);

  const binaryUrl = preview?.kind !== "text" && preview?.url ? preview.url : null;
  const binaryBlob = useAuthedBlobUrl(binaryUrl);
  const isImageBinary = Boolean(preview?.mime?.startsWith("image/") && preview.mime !== "image/svg+xml");
  const isPdfBinary = preview?.mime === "application/pdf";

  async function decide(status: string) {
    if (!selected || busy) return;
    setBusy(true);
    try {
      await api.post("/api/artifacts/reviews", {
        artifact_path: selected.artifact_path,
        version: selected.version,
        status,
        comment,
      });
      toast.success(status === "accepted" ? "已接受该版本" : "已拒绝该版本");
      await refresh();
    } catch (err) {
      toast.error(`提交审阅决策失败：${err instanceof Error ? err.message : "未知错误"}`);
    } finally {
      setBusy(false);
    }
  }

  async function requestChanges() {
    if (!selected || busy) return;
    setBusy(true);
    try {
      await api.post(`/api/artifacts/reviews/${selected.id}/request-changes`, { comment });
      toast.success("已提交修改要求");
      await refresh();
    } catch (err) {
      toast.error(`提交修改要求失败：${err instanceof Error ? err.message : "未知错误"}`);
    } finally {
      setBusy(false);
    }
  }

  function renderBinaryPreview() {
    if (!preview?.url) {
      return (
        <div className="mt-3 rounded-xl bg-canvas p-8 text-center text-xs text-ink-3">
          无法预览此文件类型
        </div>
      );
    }
    if (binaryBlob.error) {
      return (
        <div className="mt-3 rounded-xl bg-canvas p-6 text-center text-xs text-danger">
          预览加载失败：{binaryBlob.error}
        </div>
      );
    }
    if (!binaryBlob.resolvedUrl) {
      return (
        <div className="mt-3 rounded-xl bg-canvas p-8 text-center text-xs text-ink-3">
          加载预览中…
        </div>
      );
    }
    if (isImageBinary) {
      return (
        <img
          src={binaryBlob.resolvedUrl}
          alt={selected?.artifact_path || "artifact preview"}
          className="mt-3 max-h-[28rem] rounded-xl border border-edge object-contain"
        />
      );
    }
    if (isPdfBinary) {
      return (
        <iframe
          title="artifact preview"
          src={binaryBlob.resolvedUrl}
          className="mt-3 h-[28rem] w-full rounded-xl border border-edge"
        />
      );
    }
    return (
      <div className="mt-3 rounded-xl bg-canvas p-6 text-center text-xs text-ink-3">
        <p>二进制文件（{preview.mime || "application/octet-stream"}），请下载后查看。</p>
        <button
          type="button"
          onClick={() => {
            if (!preview.url || !selected) return;
            const fallback = selected.artifact_path.split("/").pop() || "artifact.bin";
            void api.download(preview.url, fallback).catch((err: unknown) => {
              toast.error(`下载失败：${err instanceof Error ? err.message : "未知错误"}`);
            });
          }}
          className="mt-3 rounded-lg border border-edge bg-surface px-3 py-1.5 text-xs font-medium text-ink hover:bg-surface-2"
        >
          下载文件
        </button>
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0">
      <aside className="w-80 shrink-0 overflow-y-auto border-r border-edge bg-canvas p-3">
        <div className="mb-3 px-1">
          <h1 className="text-sm font-semibold">产物审阅</h1>
          <p className="text-[11px] text-ink-3">版本、质量状态与人工决策</p>
        </div>
        <div className="space-y-2">
          {reviews.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => setSelected(item)}
              className={`w-full rounded-xl border p-3 text-left ${
                selected?.id === item.id
                  ? "border-accent/50 bg-accent-tint/35"
                  : "border-edge bg-surface"
              }`}
            >
              <div className="truncate text-xs font-medium">{item.artifact_path}</div>
              <div className="mt-1 flex text-[11px] text-ink-3">
                <span>v{item.version}</span>
                <span className="ml-auto">{item.status}</span>
              </div>
            </button>
          ))}
          {reviews.length === 0 && (
            <div className="rounded-xl border border-dashed border-edge p-6 text-center text-xs text-ink-3">
              尚无进入审阅流程的产物
            </div>
          )}
        </div>
      </aside>

      <section aria-label="产物审阅" className="min-w-0 flex-1 overflow-y-auto p-6">
        {selected ? (
          <div className="mx-auto max-w-5xl">
            <div className="mb-5">
              <div className="text-[11px] uppercase tracking-widest text-accent">
                Artifact Review
              </div>
              <h2 className="mt-1 break-all text-lg font-semibold">
                {selected.artifact_path}
              </h2>
              <p className="mt-1 text-xs text-ink-3">
                版本 {selected.version} · 当前状态 {selected.status} · 质量门禁{" "}
                {selected.metadata?.quality_gate_status || "未记录"}
              </p>
              <div className="mt-2 grid gap-1 text-[11px] text-ink-3 md:grid-cols-2">
                <span>
                  类型：{selected.metadata?.artifact_type || "file"} · 大小：
                  {selected.metadata?.size ?? "—"} bytes
                </span>
                <span className="break-all font-mono">
                  SHA-256：{selected.metadata?.sha256 || "未记录"}
                </span>
              </div>
            </div>

            <div className="grid gap-4 lg:grid-cols-[1.35fr_1fr]">
              <section className="rounded-2xl border border-edge bg-surface p-5 shadow-card">
                <h3 className="text-sm font-semibold">文件预览</h3>
                {preview?.kind === "text" ? (
                  <pre className="mt-3 max-h-[28rem] overflow-auto whitespace-pre-wrap rounded-xl bg-canvas p-3 font-mono text-xs text-ink-2">
                    {preview.content}
                    {preview.truncated ? "\n…（已截断）" : ""}
                  </pre>
                ) : (
                  renderBinaryPreview()
                )}

                <h3 className="mt-5 text-sm font-semibold">变更 Diff</h3>
                {diff.length ? (
                  <div className="mt-2 space-y-2">
                    {diff.map((change) => (
                      <pre
                        key={change.id}
                        className="max-h-48 overflow-auto whitespace-pre-wrap rounded-lg bg-canvas p-3 font-mono text-[11px] text-ink-2"
                      >
                        {change.binary ? "二进制变更" : change.diff || "无文本差异"}
                      </pre>
                    ))}
                  </div>
                ) : (
                  <p className="mt-2 text-xs text-ink-3">暂无文件级变更记录</p>
                )}
              </section>

              <aside className="space-y-4">
                <section className="rounded-2xl border border-edge bg-surface p-5 shadow-card">
                  <h3 className="text-sm font-semibold">证据链与质量门禁</h3>
                  <div className="mt-3 space-y-2 text-xs text-ink-2">
                    {inspector?.provenance?.map((edge) => (
                      <div
                        key={`${edge.from_id}-${edge.to_id}`}
                        className="rounded-lg bg-canvas p-2"
                      >
                        {edge.from_type}:{edge.from_id.slice(0, 8)} → {edge.relation}
                      </div>
                    ))}
                    {selected.metadata?.quality_gates?.map((gate, i) => (
                      <div
                        key={`${gate.name ?? "gate"}-${i}`}
                        className={`rounded-lg p-2 ${gate.passed ? "bg-ok/10" : "bg-danger/10"}`}
                      >
                        {gate.name || "质量门禁"}：
                        {gate.passed ? "通过" : `失败 ${gate.failures?.join("；") || ""}`}
                      </div>
                    ))}
                    {!inspector?.provenance?.length &&
                      !selected.metadata?.quality_gates?.length && (
                        <p className="text-ink-3">尚无 provenance 或门禁细节</p>
                      )}
                  </div>
                </section>

                <section className="rounded-2xl border border-edge bg-surface p-5 shadow-card">
                  <h3 className="text-sm font-semibold">审阅意见</h3>
                  <textarea
                    value={comment}
                    onChange={(e) => setComment(e.target.value)}
                    rows={6}
                    placeholder="记录接受理由、修改要求或拒绝原因…"
                    className="mt-3 w-full resize-y rounded-xl border border-edge bg-canvas p-3 text-sm outline-none focus:border-accent"
                  />
                  <div className="mt-3 flex flex-wrap gap-2">
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void decide("accepted")}
                      className="rounded-lg bg-ok-solid px-3 py-2 text-xs font-medium text-on-accent disabled:opacity-50"
                    >
                      接受此版本
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void requestChanges()}
                      className="rounded-lg bg-warn-solid px-3 py-2 text-xs font-medium text-on-accent disabled:opacity-50"
                    >
                      要求 Agent 修改
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void decide("rejected")}
                      className="rounded-lg border border-danger/40 px-3 py-2 text-xs font-medium text-danger disabled:opacity-50"
                    >
                      拒绝
                    </button>
                  </div>
                </section>
              </aside>
            </div>
          </div>
        ) : (
          <div className="flex h-full items-center justify-center text-sm text-ink-3">
            选择一项产物进行审阅
          </div>
        )}
      </section>
    </div>
  );
}
