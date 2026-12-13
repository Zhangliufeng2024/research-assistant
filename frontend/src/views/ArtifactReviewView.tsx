import { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "@/lib/api";
import { diffStats, parseUnifiedDiff } from "@/lib/diff";
import { useAuthedBlobUrl } from "@/hooks/useAuthedBlobUrl";
import { Markdown } from "@/components/Markdown";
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

interface ChangeRecord {
  id: string;
  path: string;
  tool: string;
  created_at: number;
  status: string;
  size_before: number;
  size_after: number;
  binary?: boolean;
  diff?: string;
  before_evicted?: boolean;
  before_available?: boolean;
}

function ColoredDiff({ diffText, maxHeightClass = "max-h-96" }: { diffText: string; maxHeightClass?: string }) {
  const rows = parseUnifiedDiff(diffText);
  const { added, removed } = diffStats(rows);
  return (
    <div>
      {(added > 0 || removed > 0) && (
        <div className="mb-1.5 flex items-center gap-2 font-mono text-[11px]">
          <span className="text-ok">+{added}</span>
          <span className="text-danger">-{removed}</span>
        </div>
      )}
      <pre className={`${maxHeightClass} overflow-auto rounded-xl border border-edge bg-canvas p-0 font-mono text-[11px] leading-5`}>
        {rows.map((r, i) => (
          <div
            key={i}
            className={`flex ${
              r.type === "add"
                ? "bg-ok/10 text-ok"
                : r.type === "del"
                  ? "bg-danger/10 text-danger"
                  : "text-ink-3"
            }`}
          >
            <span className="w-5 shrink-0 select-none text-center opacity-70">
              {r.type === "add" ? "+" : r.type === "del" ? "-" : " "}
            </span>
            <span className="whitespace-pre-wrap break-all pr-2">{r.text || " "}</span>
          </div>
        ))}
      </pre>
    </div>
  );
}

export function ArtifactReviewView() {
  const [searchParams] = useSearchParams();
  const deepId = searchParams.get("id");

  const [reviews, setReviews] = useState<Review[]>([]);
  const [changes, setChanges] = useState<ChangeRecord[]>([]);
  const [selectedReview, setSelectedReview] = useState<Review | null>(null);
  const [selectedChange, setSelectedChange] = useState<ChangeRecord | null>(null);
  const [comment, setComment] = useState("");
  const [inspector, setInspector] = useState<Inspector | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [diff, setDiff] = useState<DiffChange[]>([]);
  const [busy, setBusy] = useState(false);
  const [dispatchNotice, setDispatchNotice] = useState<{ kind: "warn" | "ok"; text: string } | null>(null);
  const openChangeTokenRef = useRef(0);

  const refresh = useCallback(async () => {
    const [reviewItems, changeItems] = await Promise.all([
      api.get<Review[]>("/api/artifacts/reviews"),
      api.get<ChangeRecord[]>("/api/workspace/changes").catch(() => [] as ChangeRecord[]),
    ]);
    setReviews(reviewItems);
    setChanges(Array.isArray(changeItems) ? changeItems : []);

    if (deepId) {
      const matchedReview = reviewItems.find((i) => i.id === deepId);
      if (matchedReview) {
        setSelectedReview(matchedReview);
        setSelectedChange(null);
        return;
      }
      const matchedChange = (Array.isArray(changeItems) ? changeItems : []).find((c) => c.id === deepId);
      if (matchedChange) {
        setSelectedReview(null);
        const detail = await api
          .get<ChangeRecord>(`/api/workspace/changes/${encodeURIComponent(matchedChange.id)}`)
          .catch(() => matchedChange);
        setSelectedChange(detail);
        return;
      }
    }

    setSelectedReview((current) => {
      if (current) return reviewItems.find((i) => i.id === current.id) || reviewItems[0] || null;
      return reviewItems[0] || null;
    });
  }, [deepId]);

  useEffect(() => {
    document.title = "研究助手 · 产物审阅";
    refresh().catch((err: unknown) => {
      toast.error(`加载产物审阅列表失败：${err instanceof Error ? err.message : "未知错误"}`);
    });
  }, [refresh]);

  useEffect(() => {
    setInspector(null);
    setPreview(null);
    setDiff([]);
    if (!selectedReview) return;
    openChangeTokenRef.current += 1;
    setComment(selectedReview.comment || "");
    setDispatchNotice(null);
    let active = true;
    Promise.all([
      api.get<Inspector>(`/api/artifacts/reviews/${selectedReview.id}`),
      api.get<Preview>(`/api/artifacts/reviews/${selectedReview.id}/preview`),
      api.get<{ changes: DiffChange[] }>(`/api/artifacts/reviews/${selectedReview.id}/diff`),
    ])
      .then(([detail, file, diffRes]) => {
        if (!active) return;
        setInspector(detail);
        setPreview(file);
        setDiff(diffRes.changes || []);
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
  }, [selectedReview]);

  const binaryUrl = preview?.kind === "binary" && preview?.url ? preview.url : null;
  const binaryBlob = useAuthedBlobUrl(binaryUrl);
  const isImageBinary = Boolean(preview?.mime?.startsWith("image/") && preview.mime !== "image/svg+xml");
  const isPdfBinary = preview?.mime === "application/pdf";

  async function openChange(change: ChangeRecord) {
    const token = ++openChangeTokenRef.current;
    try {
      const detail = await api.get<ChangeRecord>(
        `/api/workspace/changes/${encodeURIComponent(change.id)}`,
      );
      if (token !== openChangeTokenRef.current) return;
      setSelectedReview(null);
      setSelectedChange(detail);
    } catch (e) {
      if (token !== openChangeTokenRef.current) return;
      toast.error(e instanceof Error ? e.message : "加载变更详情失败");
    }
  }

  const restoreDisabled =
    busy ||
    Boolean(selectedChange?.before_evicted) ||
    selectedChange?.before_available === false;

  async function restoreChange() {
    if (!selectedChange || restoreDisabled) return;
    setBusy(true);
    try {
      await api.post(`/api/workspace/changes/${encodeURIComponent(selectedChange.id)}/restore`, {
        side: "before",
      });
      toast.success("已恢复到变更前版本");
      setSelectedChange(null);
      await refresh();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "恢复失败");
    } finally {
      setBusy(false);
    }
  }

  async function decide(status: string) {
    if (!selectedReview || busy) return;
    setBusy(true);
    try {
      await api.post("/api/artifacts/reviews", {
        artifact_path: selectedReview.artifact_path,
        version: selectedReview.version,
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
    if (!selectedReview || busy) return;
    setBusy(true);
    setDispatchNotice(null);
    try {
      const res = await api.post<{
        dispatched?: boolean;
        task_id?: string | null;
        reason?: string | null;
      }>(`/api/artifacts/reviews/${selectedReview.id}/request-changes`, { comment });
      if (res?.dispatched === false) {
        const msg = res.reason
          ? `审阅状态已记录，但修订任务未派发：${res.reason}`
          : "审阅状态已记录，但修订任务未派发";
        setDispatchNotice({ kind: "warn", text: msg });
        toast.error(msg);
      } else {
        const msg = res?.task_id
          ? `已提交修改要求并派发修订任务（${res.task_id.slice(0, 8)}）`
          : "已提交修改要求";
        setDispatchNotice({ kind: "ok", text: msg });
        toast.success(msg);
      }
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
          alt={selectedReview?.artifact_path || "artifact preview"}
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
            if (!preview.url || !selectedReview) return;
            const fallback = selectedReview.artifact_path.split("/").pop() || "artifact.bin";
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
      <aside className="w-80 shrink-0 space-y-5 overflow-y-auto border-r border-edge bg-canvas p-3">
        <div>
          <div className="mb-2 flex items-center justify-between px-1">
            <div>
              <h2 className="text-sm font-semibold">产物审阅</h2>
              <p className="text-[11px] text-ink-3">版本、质量状态与人工决策</p>
            </div>
            <button
              type="button"
              onClick={() => void refresh()}
              className="text-[12px] text-accent hover:underline"
            >
              刷新
            </button>
          </div>
          <div className="space-y-2">
            {reviews.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => {
                  setSelectedChange(null);
                  setSelectedReview(item);
                }}
                className={`w-full rounded-xl border p-3 text-left transition-colors ${
                  selectedReview?.id === item.id
                    ? "border-accent/50 bg-accent-tint/35"
                    : "border-edge bg-surface hover:border-accent/30"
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
              <div className="rounded-xl border border-dashed border-edge p-5 text-center text-xs text-ink-3">
                尚无进入审阅流程的产物
              </div>
            )}
          </div>
        </div>

        <div>
          <div className="mb-2 px-1">
            <h2 className="text-sm font-semibold">文件变更</h2>
            <p className="text-[11px] text-ink-3">Agent 文件工具的可恢复历史</p>
          </div>
          <div className="space-y-2">
            {changes.map((change) => (
              <button
                key={change.id}
                type="button"
                onClick={() => void openChange(change)}
                className={`w-full rounded-xl border p-3 text-left transition-colors ${
                  selectedChange?.id === change.id
                    ? "border-accent/60 bg-accent-tint"
                    : "border-edge bg-surface hover:border-accent/30"
                }`}
              >
                <div className="truncate text-[13px] font-medium">{change.path}</div>
                <div className="mt-1 flex gap-2 text-[11px] text-ink-3">
                  <span>{change.tool}</span>
                  <span>{new Date(change.created_at * 1000).toLocaleString()}</span>
                </div>
              </button>
            ))}
            {changes.length === 0 && (
              <div className="rounded-xl border border-dashed border-edge p-5 text-center text-[12px] text-ink-3">
                暂无由 Agent 文件工具产生的变更
              </div>
            )}
          </div>
        </div>
      </aside>

      <section aria-label="产物审阅详情" className="min-w-0 flex-1 overflow-y-auto p-6">
        {selectedChange ? (
          <div className="mx-auto max-w-5xl">
            <div className="mb-4 flex items-center gap-3">
              <div className="min-w-0 flex-1">
                <div className="text-[11px] uppercase tracking-widest text-accent">File Change</div>
                <h2 className="mt-1 truncate text-[16px] font-semibold">{selectedChange.path}</h2>
                <p className="text-[11px] text-ink-3">
                  {selectedChange.tool} · {selectedChange.id}
                </p>
              </div>
              <button
                type="button"
                disabled={restoreDisabled}
                title={
                  selectedChange.before_evicted || selectedChange.before_available === false
                    ? "该快照已被磁盘清理策略淘汰，无法恢复"
                    : undefined
                }
                onClick={() => void restoreChange()}
                className="rounded-lg border border-edge px-3 py-1.5 text-[12px] font-medium text-danger hover:bg-surface-2 disabled:opacity-50"
              >
                {busy
                  ? "恢复中…"
                  : selectedChange.before_evicted || selectedChange.before_available === false
                    ? "快照已清理"
                    : "撤销此变更"}
              </button>
            </div>
            {selectedChange.binary ? (
              <div className="rounded-xl border border-edge bg-surface p-6 text-sm text-ink-2">
                二进制文件无法显示文本差异，但仍可恢复到变更前版本。
              </div>
            ) : selectedChange.diff ? (
              <ColoredDiff diffText={selectedChange.diff} maxHeightClass="max-h-[36rem]" />
            ) : (
              <div className="rounded-xl border border-edge bg-surface p-6 text-sm text-ink-3">
                文件内容没有文本差异。
              </div>
            )}
          </div>
        ) : selectedReview ? (
          <div className="mx-auto max-w-5xl">
            <div className="mb-5">
              <div className="text-[11px] uppercase tracking-widest text-accent">
                Artifact Review
              </div>
              <h2 className="mt-1 break-all text-lg font-semibold">
                {selectedReview.artifact_path}
              </h2>
              <p className="mt-1 text-xs text-ink-3">
                版本 {selectedReview.version} · 当前状态 {selectedReview.status} · 质量门禁{" "}
                {selectedReview.metadata?.quality_gate_status || "未记录"}
              </p>
              <div className="mt-2 grid gap-1 text-[11px] text-ink-3 md:grid-cols-2">
                <span>
                  类型：{selectedReview.metadata?.artifact_type || "file"} · 大小：
                  {selectedReview.metadata?.size ?? "—"} bytes
                </span>
                <span className="break-all font-mono">
                  SHA-256：{selectedReview.metadata?.sha256 || "未记录"}
                </span>
              </div>
            </div>

            <div className="grid gap-4 lg:grid-cols-[1.35fr_1fr]">
              <section className="rounded-2xl border border-edge bg-surface p-5 shadow-card">
                <h3 className="text-sm font-semibold">文件预览</h3>
                {preview === null ? (
                  <div className="mt-3 rounded-xl bg-canvas p-8 text-center text-xs text-ink-3">
                    加载预览中…
                  </div>
                ) : preview.kind === "markdown" ? (
                  <div className="mt-3 max-h-[28rem] overflow-auto rounded-xl bg-canvas p-4 text-xs text-ink">
                    <Markdown>{preview.content || ""}</Markdown>
                    {preview.truncated && (
                      <div className="mt-2 text-center text-[11px] text-ink-3">
                        …（已截断）
                      </div>
                    )}
                  </div>
                ) : preview.kind === "text" ? (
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
                    {diff.map((change) =>
                      change.binary ? (
                        <div
                          key={change.id}
                          className="rounded-lg bg-canvas p-3 text-[11px] text-ink-3"
                        >
                          二进制变更
                        </div>
                      ) : change.diff ? (
                        <ColoredDiff key={change.id} diffText={change.diff} maxHeightClass="max-h-48" />
                      ) : (
                        <div
                          key={change.id}
                          className="rounded-lg bg-canvas p-3 text-[11px] text-ink-3"
                        >
                          无文本差异
                        </div>
                      ),
                    )}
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
                    {selectedReview.metadata?.quality_gates?.map((gate, i) => (
                      <div
                        key={`${gate.name ?? "gate"}-${i}`}
                        className={`rounded-lg p-2 ${gate.passed ? "bg-ok/10" : "bg-danger/10"}`}
                      >
                        {gate.name || "质量门禁"}：
                        {gate.passed ? "通过" : `失败 ${gate.failures?.join("；") || ""}`}
                      </div>
                    ))}
                    {!inspector?.provenance?.length &&
                      !selectedReview.metadata?.quality_gates?.length && (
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
                  {dispatchNotice && (
                    <div
                      role="status"
                      className={`mt-3 rounded-xl border px-3 py-2 text-xs ${
                        dispatchNotice.kind === "warn"
                          ? "border-warn/40 bg-warn/10 text-warn"
                          : "border-ok/40 bg-ok/10 text-ok"
                      }`}
                    >
                      {dispatchNotice.text}
                    </div>
                  )}
                </section>
              </aside>
            </div>
          </div>
        ) : (
          <div className="flex h-full items-center justify-center text-sm text-ink-3">
            选择一项产物或文件变更进行审阅
          </div>
        )}
      </section>
    </div>
  );
}
