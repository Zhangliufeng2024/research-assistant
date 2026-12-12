import { useState, type Dispatch, type SetStateAction } from "react";
import {
  deleteResearchClaim,
  linkEvidenceToClaim,
  unlinkEvidenceFromClaim,
  updateResearchClaim,
  type ResearchEvidence,
} from "@/lib/api";
import { toast } from "@/stores/toastStore";
import {
  CLAIM_STATUS_LABEL,
  errText,
  evidenceLabel,
  type EvidenceOption,
  type LinkDraft,
  type Matrix,
  type MatrixRowCell,
} from "@/components/research/researchTypes";

export function ClaimEvidenceMatrixSection({
  matrix,
  evidenceList,
  busy,
  setBusy,
  refresh,
  onOpenAnchorInReader,
}: {
  matrix: Matrix | null;
  evidenceList: ResearchEvidence[];
  busy: string | null;
  setBusy: Dispatch<SetStateAction<string | null>>;
  refresh: () => Promise<void>;
  onOpenAnchorInReader: (anchor: string, sourceId?: string | null) => void;
}) {
  const [linkDraft, setLinkDraft] = useState<LinkDraft | null>(null);
  const [editingClaimId, setEditingClaimId] = useState<string | null>(null);
  const [editingText, setEditingText] = useState("");

  async function submitLink() {
    if (!linkDraft || !linkDraft.evidenceId) return;
    setBusy(`link:${linkDraft.claimId}`);
    try {
      await linkEvidenceToClaim(linkDraft.claimId, {
        evidence_id: linkDraft.evidenceId,
        relation: linkDraft.relation,
      });
      setLinkDraft(null);
      await refresh();
      toast.success("已关联证据");
    } catch (e) {
      toast.error(`关联证据失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  function startEditClaim(claim: { id: string; text: string }) {
    setEditingClaimId(claim.id);
    setEditingText(claim.text);
  }

  async function saveClaimText() {
    if (!editingClaimId) return;
    const text = editingText.trim();
    if (!text) return;
    setBusy(`edit-claim:${editingClaimId}`);
    try {
      await updateResearchClaim(editingClaimId, { text });
      setEditingClaimId(null);
      setEditingText("");
      await refresh();
      toast.success("已更新主张");
    } catch (e) {
      toast.error(`更新主张失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function updateClaimStatus(claimId: string, status: string) {
    setBusy(`status-claim:${claimId}`);
    try {
      await updateResearchClaim(claimId, { status });
      await refresh();
      toast.success("已更新主张状态");
    } catch (e) {
      toast.error(`更新失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function removeClaim(claimId: string) {
    setBusy(`del-claim:${claimId}`);
    try {
      await deleteResearchClaim(claimId);
      await refresh();
      toast.success("已删除主张");
    } catch (e) {
      toast.error(`删除失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function unlinkEvidence(claimId: string, evidenceId: string) {
    setBusy(`unlink:${claimId}:${evidenceId}`);
    try {
      await unlinkEvidenceFromClaim(claimId, evidenceId);
      await refresh();
      toast.success("已取消关联证据");
    } catch (e) {
      toast.error(`取消关联失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  const allEvidenceOptions: EvidenceOption[] = (() => {
    const seen = new Set<string>();
    const opts: EvidenceOption[] = [];
    for (const item of evidenceList) {
      if (!item?.id || seen.has(item.id)) continue;
      seen.add(item.id);
      opts.push({ id: item.id, label: evidenceLabel(item) });
    }
    for (const item of matrix?.unlinked_evidence ?? []) {
      if (!item?.id || seen.has(item.id)) continue;
      seen.add(item.id);
      opts.push({ id: item.id, label: evidenceLabel(item) });
    }
    return opts;
  })();

  const optionsForRow = (cells: MatrixRowCell[]): EvidenceOption[] => {
    const seen = new Set<string>();
    const opts: EvidenceOption[] = [];
    for (const opt of allEvidenceOptions) {
      seen.add(opt.id);
      opts.push(opt);
    }
    for (const cell of cells) {
      if (!cell.evidence_id || seen.has(cell.evidence_id)) continue;
      seen.add(cell.evidence_id);
      opts.push({ id: cell.evidence_id, label: evidenceLabel(cell.evidence) });
    }
    return opts;
  };

  return (
    <section className="mb-4 rounded-xl border border-edge bg-surface p-4">
      <div className="mb-3 flex items-center justify-between">
        <div>
          <h2 className="text-sm font-semibold">主张—证据矩阵</h2>
          <p className="mt-1 text-[11px] text-ink-3">
            每条主张都应能追溯到来源片段或分析产物。
          </p>
        </div>
        <div className="text-right text-xs text-ink-3">
          <div>
            {matrix?.summary.claims.supported ?? 0}/{matrix?.summary.claims.total ?? 0} 已覆盖
          </div>
          <div className="mt-0.5 text-[11px]">
            冲突 {matrix?.summary.claims.conflicted ?? 0} · 过期证据{" "}
            {matrix?.summary.stale_evidence ?? 0}
          </div>
        </div>
      </div>
      {matrix?.rows.length ? (
        <div className="space-y-3">
          {matrix.rows.map((row) => {
            const options = optionsForRow(row.cells);
            const isEditing = editingClaimId === row.claim.id;
            const draft = linkDraft && linkDraft.claimId === row.claim.id ? linkDraft : null;
            return (
              <div key={row.claim.id} className="rounded-xl border border-edge/70 p-3">
                <div className="flex items-start gap-2">
                  {isEditing ? (
                    <div className="flex min-w-0 flex-1 gap-2">
                      <input
                        value={editingText}
                        onChange={(e) => setEditingText(e.target.value)}
                        aria-label="编辑主张文本"
                        className="min-w-0 flex-1 rounded-lg border border-edge bg-canvas px-2 py-1 text-xs outline-none focus:border-accent"
                      />
                      <button
                        type="button"
                        disabled={busy !== null || !editingText.trim()}
                        onClick={saveClaimText}
                        className="rounded-lg bg-accent-solid px-2 py-1 text-[11px] text-on-accent disabled:opacity-50"
                      >
                        保存
                      </button>
                      <button
                        type="button"
                        disabled={busy !== null}
                        onClick={() => {
                          setEditingClaimId(null);
                          setEditingText("");
                        }}
                        className="rounded-lg border border-edge px-2 py-1 text-[11px] disabled:opacity-50"
                      >
                        取消
                      </button>
                    </div>
                  ) : (
                    <span className="flex-1 text-xs font-medium">{row.claim.text}</span>
                  )}
                  <div className="flex shrink-0 items-center gap-2">
                    <span className={`text-[11px] ${row.cells.length ? "text-ok" : "text-warn"}`}>
                      {row.cells.length ? `${row.cells.length} 条证据` : "待补证据"}
                    </span>
                    <select
                      aria-label={`主张状态 ${row.claim.text}`}
                      value={row.claim.status || "proposed"}
                      disabled={busy !== null}
                      onChange={(e) => void updateClaimStatus(row.claim.id, e.target.value)}
                      className="rounded-lg border border-edge bg-canvas px-1.5 py-0.5 text-[11px]"
                    >
                      {Object.entries(CLAIM_STATUS_LABEL).map(([val, label]) => (
                        <option key={val} value={val}>
                          {label}
                        </option>
                      ))}
                    </select>
                    {!isEditing && (
                      <button
                        type="button"
                        disabled={busy !== null}
                        onClick={() => startEditClaim(row.claim)}
                        className="rounded-lg border border-edge px-2 py-1 text-[11px] hover:border-accent/50 disabled:opacity-50"
                      >
                        编辑
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={() => {
                        setLinkDraft({
                          claimId: row.claim.id,
                          evidenceId: options[0]?.id ?? "",
                          relation: "supports",
                        });
                        if (!options.length) toast.info("暂无可关联的证据，请先新增证据");
                      }}
                      className="rounded-lg border border-edge px-2 py-1 text-[11px] hover:border-accent/50 disabled:opacity-50"
                    >
                      关联证据
                    </button>
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={() => void removeClaim(row.claim.id)}
                      className="rounded-lg px-1.5 py-1 text-[11px] text-ink-3 hover:text-danger disabled:opacity-50"
                    >
                      删除
                    </button>
                  </div>
                </div>
                {draft && (
                  <div className="mt-2 flex flex-wrap items-center gap-2 rounded-lg border border-edge/70 bg-surface-2 p-2">
                    <select
                      aria-label="选择要关联的证据"
                      data-testid="link-evidence-select"
                      value={draft.evidenceId}
                      onChange={(e) => setLinkDraft({ ...draft, evidenceId: e.target.value })}
                      className="min-w-0 flex-1 rounded-lg border border-edge bg-canvas px-2 py-1 text-[11px] outline-none focus:border-accent"
                    >
                      {options.map((option) => (
                        <option key={option.id} value={option.id}>
                          {option.label}
                        </option>
                      ))}
                    </select>
                    <select
                      aria-label="选择关联关系"
                      value={draft.relation}
                      onChange={(e) =>
                        setLinkDraft({
                          ...draft,
                          relation:
                            e.target.value === "contradicts" ? "contradicts" : "supports",
                        })
                      }
                      className="rounded-lg border border-edge bg-canvas px-2 py-1 text-[11px] outline-none focus:border-accent"
                    >
                      <option value="supports">支持</option>
                      <option value="contradicts">反驳</option>
                    </select>
                    <button
                      type="button"
                      disabled={busy !== null || !draft.evidenceId}
                      onClick={submitLink}
                      className="rounded-lg bg-accent-solid px-2 py-1 text-[11px] text-on-accent disabled:opacity-50"
                    >
                      确认关联
                    </button>
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={() => setLinkDraft(null)}
                      className="rounded-lg border border-edge px-2 py-1 text-[11px] disabled:opacity-50"
                    >
                      取消
                    </button>
                  </div>
                )}
                {row.cells.length > 0 && (
                  <div className="mt-2 space-y-1.5">
                    {row.cells.map((cell) => (
                      <div
                        key={`${row.claim.id}-${cell.evidence_id}`}
                        className="rounded-lg bg-surface-2 p-2 text-[11px] text-ink-2"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <div className="min-w-0 truncate">
                            <span className="font-medium text-accent">{cell.relation}</span> ·{" "}
                            {cell.evidence.source_anchor ? (
                              <button
                                type="button"
                                onClick={() => onOpenAnchorInReader(cell.evidence.source_anchor)}
                                className="underline decoration-accent/50 underline-offset-2 hover:text-accent"
                              >
                                {cell.evidence.source_anchor}
                              </button>
                            ) : (
                              cell.evidence.artifact_path || "未命名来源"
                            )}
                          </div>
                          <button
                            type="button"
                            disabled={busy !== null}
                            onClick={() => void unlinkEvidence(row.claim.id, cell.evidence_id)}
                            className="shrink-0 text-[11px] text-ink-3 hover:text-danger disabled:opacity-50"
                          >
                            取消关联
                          </button>
                        </div>
                        <div className="mt-0.5 line-clamp-2 text-ink-3">
                          {cell.evidence.excerpt}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      ) : (
        <p className="py-8 text-center text-xs text-ink-3">尚无主张或证据链接。</p>
      )}
    </section>
  );
}
