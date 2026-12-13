import { useRef, useState, type Dispatch, type SetStateAction } from "react";
import { api } from "@/lib/api";
import { copyText } from "@/lib/clipboard";
import { toast } from "@/stores/toastStore";
import {
  buildRebuttalMarkdown,
  errText,
  normalizeRebuttalRow,
  type Claim,
  type RawRebuttalRow,
  type RebuttalComment,
} from "@/components/research/researchTypes";

export function RebuttalMatrixTab({
  rebuttals,
  setRebuttals,
  claims,
  busy,
  setBusy,
}: {
  rebuttals: RebuttalComment[];
  setRebuttals: Dispatch<SetStateAction<RebuttalComment[]>>;
  claims: Claim[];
  busy: string | null;
  setBusy: Dispatch<SetStateAction<string | null>>;
}) {
  const [rebReviewer, setRebReviewer] = useState("R1");
  const [rebSeverity, setRebSeverity] = useState<"Major" | "Minor">("Major");
  const [rebComment, setRebComment] = useState("");
  const [rebClaimId, setRebClaimId] = useState("");
  const [rebChange, setRebChange] = useState("");
  const [rebResponse, setRebResponse] = useState("");
  const fieldSeqRef = useRef<
    Record<string, Partial<Record<"status" | "response" | "changeSummary" | "linkedClaimId", number>>>
  >({});

  function bumpFieldSeq(
    id: string,
    field: "status" | "response" | "changeSummary" | "linkedClaimId",
  ): number {
    const rowSeq = (fieldSeqRef.current[id] ??= {});
    const next = (rowSeq[field] ?? 0) + 1;
    rowSeq[field] = next;
    return next;
  }

  async function addRebuttalComment() {
    if (!rebComment.trim()) return;
    setBusy("rebuttal:create");
    try {
      const created = await api.post<RawRebuttalRow>("/api/research/rebuttal", {
        reviewer: rebReviewer.trim() || "R1",
        severity: rebSeverity,
        status: "open",
        comment: rebComment.trim(),
        linked_claim_id: rebClaimId,
        change_summary: rebChange.trim(),
        response: rebResponse.trim(),
      });
      setRebuttals((prev) => [normalizeRebuttalRow(created), ...prev]);
      setRebComment("");
      setRebClaimId("");
      setRebChange("");
      setRebResponse("");
      toast.success("已添加审稿意见条目");
    } catch (e) {
      toast.error(`添加失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function updateRebuttalItem(
    id: string,
    patch: Partial<RebuttalComment>,
    rollback?: Partial<RebuttalComment>,
  ) {
    const rowSeq = (fieldSeqRef.current[id] ??= {});
    const sentSeqs: Partial<Record<"status" | "response" | "changeSummary" | "linkedClaimId", number>> =
      {};
    if (patch.status !== undefined) sentSeqs.status = bumpFieldSeq(id, "status");
    if (patch.response !== undefined) sentSeqs.response = bumpFieldSeq(id, "response");
    if (patch.changeSummary !== undefined) sentSeqs.changeSummary = bumpFieldSeq(id, "changeSummary");
    if (patch.linkedClaimId !== undefined) sentSeqs.linkedClaimId = bumpFieldSeq(id, "linkedClaimId");
    const snapshot = {
      status: rowSeq.status ?? 0,
      response: rowSeq.response ?? 0,
      changeSummary: rowSeq.changeSummary ?? 0,
      linkedClaimId: rowSeq.linkedClaimId ?? 0,
    };

    try {
      const updated = await api.put<RawRebuttalRow>(
        `/api/research/rebuttal/${encodeURIComponent(id)}`,
        {
          ...(patch.status !== undefined ? { status: patch.status } : {}),
          ...(patch.response !== undefined ? { response: patch.response } : {}),
          ...(patch.changeSummary !== undefined ? { change_summary: patch.changeSummary } : {}),
          ...(patch.linkedClaimId !== undefined ? { linked_claim_id: patch.linkedClaimId } : {}),
        },
      );
      const normalized = normalizeRebuttalRow(updated);
      setRebuttals((prev) =>
        prev.map((r) => {
          if (r.id !== id) return r;
          const cur = fieldSeqRef.current[id] ?? {};
          return {
            ...normalized,
            status: (cur.status ?? 0) === snapshot.status ? normalized.status : r.status,
            response: (cur.response ?? 0) === snapshot.response ? normalized.response : r.response,
            changeSummary:
              (cur.changeSummary ?? 0) === snapshot.changeSummary
                ? normalized.changeSummary
                : r.changeSummary,
            linkedClaimId:
              (cur.linkedClaimId ?? 0) === snapshot.linkedClaimId
                ? normalized.linkedClaimId
                : r.linkedClaimId,
          };
        }),
      );
    } catch (e) {
      if (rollback?.status !== undefined) {
        const curStatusSeq = fieldSeqRef.current[id]?.status ?? 0;
        if (curStatusSeq === snapshot.status) {
          setRebuttals((prev) =>
            prev.map((r) => (r.id === id ? { ...r, status: rollback.status! } : r)),
          );
        }
      }
      toast.error(`更新失败：${errText(e)}`);
    }
  }

  async function removeRebuttalItem(id: string) {
    setBusy(`rebuttal:delete:${id}`);
    try {
      await api.del(`/api/research/rebuttal/${encodeURIComponent(id)}`);
      setRebuttals((prev) => prev.filter((r) => r.id !== id));
    } catch (e) {
      toast.error(`删除失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function triggerRebuttalWorkflow() {
    if (rebuttals.length === 0) return;
    setBusy("rebuttal:workflow");
    try {
      const md = buildRebuttalMarkdown(rebuttals, claims);
      await api.post("/api/scheduler/jobs", {
        workflow_id: "rebuttal",
        payload: {
          query: `请根据以下审稿返修矩阵执行 rebuttal 工作流，完善修改并撰写点对点回复：\n\n${md}`,
        },
      });
      toast.success("已提交 Rebuttal 返修工作流到任务队列");
    } catch (e) {
      toast.error(`触发工作流失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function exportRebuttalMarkdown() {
    const md = buildRebuttalMarkdown(rebuttals, claims);
    await copyText(md);
    const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "rebuttal-response.md";
    document.body.appendChild(a);
    try {
      a.click();
    } finally {
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }
    toast.success("已导出回复信 Markdown 并复制到剪贴板");
  }

  return (
    <section className="space-y-4">
      <div className="rounded-xl border border-edge bg-surface p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold">审稿返修矩阵（Point-by-Point Rebuttal）</h2>
            <p className="mt-0.5 text-[11px] text-ink-3">
              逐条跟踪审稿人意见、严重程度、关联主张、修改位置与回复正文。
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={rebuttals.length === 0 || busy !== null}
              onClick={() => void triggerRebuttalWorkflow()}
              className="rounded-lg border border-accent/50 bg-accent-tint px-3 py-1.5 text-xs font-medium text-accent-hover dark:text-accent disabled:opacity-50"
            >
              一键触发 Rebuttal 工作流
            </button>
            <button
              type="button"
              disabled={rebuttals.length === 0}
              onClick={() => void exportRebuttalMarkdown()}
              className="rounded-lg bg-accent-solid px-3 py-1.5 text-xs font-medium text-on-accent disabled:opacity-50"
            >
              导出点对点回复信 (.md)
            </button>
          </div>
        </div>
        <div className="mt-3 grid gap-2 sm:grid-cols-4">
          <select
            aria-label="审稿人"
            value={rebReviewer}
            onChange={(e) => setRebReviewer(e.target.value)}
            className="rounded-lg border border-edge bg-canvas px-2.5 py-1.5 text-xs"
          >
            <option value="R1">R1</option>
            <option value="R2">R2</option>
            <option value="R3">R3</option>
            <option value="AE">AE / Editor</option>
          </select>
          <select
            aria-label="严重程度"
            value={rebSeverity}
            onChange={(e) => setRebSeverity(e.target.value === "Minor" ? "Minor" : "Major")}
            className="rounded-lg border border-edge bg-canvas px-2.5 py-1.5 text-xs"
          >
            <option value="Major">Major</option>
            <option value="Minor">Minor</option>
          </select>
          <select
            aria-label="关联研究主张"
            value={rebClaimId}
            onChange={(e) => setRebClaimId(e.target.value)}
            className="sm:col-span-2 rounded-lg border border-edge bg-canvas px-2.5 py-1.5 text-xs"
          >
            <option value="">关联主张（可选）…</option>
            {claims.map((c) => (
              <option key={c.id} value={c.id}>
                {c.text}
              </option>
            ))}
          </select>
          <textarea
            rows={2}
            value={rebComment}
            onChange={(e) => setRebComment(e.target.value)}
            placeholder="审稿人意见原文…"
            className="sm:col-span-2 rounded-lg border border-edge bg-canvas px-3 py-2 text-xs outline-none focus:border-accent"
          />
          <textarea
            rows={2}
            value={rebResponse}
            onChange={(e) => setRebResponse(e.target.value)}
            placeholder="作者回复草稿…"
            className="sm:col-span-2 rounded-lg border border-edge bg-canvas px-3 py-2 text-xs outline-none focus:border-accent"
          />
          <input
            value={rebChange}
            onChange={(e) => setRebChange(e.target.value)}
            placeholder="文稿修改说明（如 Section 4.2, Table 2）"
            className="sm:col-span-3 rounded-lg border border-edge bg-canvas px-3 py-1.5 text-xs outline-none focus:border-accent"
          />
          <button
            type="button"
            disabled={!rebComment.trim() || busy !== null}
            onClick={() => void addRebuttalComment()}
            className="rounded-lg bg-accent-solid px-3 py-1.5 text-xs font-medium text-on-accent disabled:opacity-50"
          >
            添加返修条目
          </button>
        </div>
      </div>

      <div className="space-y-2.5">
        {rebuttals.length === 0 ? (
          <div className="rounded-xl border border-dashed border-edge p-8 text-center text-xs text-ink-3">
            尚未添加审稿意见条目。
          </div>
        ) : (
          rebuttals.map((item) => {
            const linkedClaim = claims.find((c) => c.id === item.linkedClaimId);
            return (
              <div key={item.id} className="rounded-xl border border-edge bg-surface p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="rounded bg-accent-tint px-2 py-0.5 font-mono text-[11px] font-semibold text-accent-hover dark:text-accent">
                      {item.reviewer}
                    </span>
                    <span
                      className={`rounded px-2 py-0.5 text-[11px] font-medium ${
                        item.severity === "Major"
                          ? "bg-danger/10 text-danger"
                          : "bg-surface-2 text-ink-2"
                      }`}
                    >
                      {item.severity}
                    </span>
                    {linkedClaim && (
                      <span className="max-w-md truncate text-[11px] text-ink-3">
                        关联主张：{linkedClaim.text}
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    <select
                      aria-label={`返修状态 ${item.reviewer}`}
                      value={item.status}
                      onChange={(e) => {
                        const prevStatus = item.status;
                        const nextStatus = e.target.value as RebuttalComment["status"];
                        setRebuttals((prev) =>
                          prev.map((r) => (r.id === item.id ? { ...r, status: nextStatus } : r)),
                        );
                        void updateRebuttalItem(
                          item.id,
                          { status: nextStatus },
                          { status: prevStatus },
                        );
                      }}
                      className="rounded-lg border border-edge bg-canvas px-2 py-1 text-[11px]"
                    >
                      <option value="open">open（待处理）</option>
                      <option value="addressed">addressed（已修改）</option>
                      <option value="verified">verified（已核验）</option>
                    </select>
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={() => void removeRebuttalItem(item.id)}
                      className="rounded-lg px-2 py-1 text-[11px] text-ink-3 hover:text-danger disabled:opacity-50"
                    >
                      删除
                    </button>
                  </div>
                </div>
                <p className="mt-2 text-xs font-medium text-ink">{item.comment}</p>
                {item.changeSummary && (
                  <p className="mt-1 text-[11px] text-accent">修改位置：{item.changeSummary}</p>
                )}
                <textarea
                  rows={2}
                  value={item.response}
                  onChange={(e) => {
                    const val = e.target.value;
                    bumpFieldSeq(item.id, "response");
                    setRebuttals((prev) =>
                      prev.map((r) => (r.id === item.id ? { ...r, response: val } : r)),
                    );
                  }}
                  onBlur={(e) => {
                    void updateRebuttalItem(item.id, { response: e.target.value });
                  }}
                  placeholder="填写作者回复…"
                  className="mt-2 w-full rounded-lg border border-edge bg-canvas px-2.5 py-1.5 text-xs outline-none focus:border-accent"
                />
              </div>
            );
          })
        )}
      </div>
    </section>
  );
}
