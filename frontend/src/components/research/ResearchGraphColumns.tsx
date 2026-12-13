import { useState, type Dispatch, type SetStateAction } from "react";
import {
  deleteResearchDecision,
  deleteResearchEvidence,
  deleteResearchItem,
  updateResearchDecision,
  updateResearchEvidence,
  updateResearchItem,
  type ResearchEvidence,
} from "@/lib/api";
import { toast } from "@/stores/toastStore";
import {
  DECISION_STATUS_LABEL,
  errText,
  ITEM_STATUS_LABEL,
  KIND_LABEL,
  type Decision,
  type Item,
} from "@/components/research/researchTypes";

export function ResearchGraphColumns({
  items,
  evidenceList,
  decisions,
  setBusy,
  refresh,
  onOpenAnchorInReader,
}: {
  items: Item[];
  evidenceList: ResearchEvidence[];
  decisions: Decision[];
  setBusy: Dispatch<SetStateAction<string | null>>;
  refresh: () => Promise<void>;
  onOpenAnchorInReader: (anchor: string, sourceId?: string | null) => void;
}) {
  const [editingItemId, setEditingItemId] = useState<string | null>(null);
  const [editingItemTitle, setEditingItemTitle] = useState("");
  const [editingEvidenceId, setEditingEvidenceId] = useState<string | null>(null);
  const [editingEvidenceAnchor, setEditingEvidenceAnchor] = useState("");
  const [editingEvidenceExcerpt, setEditingEvidenceExcerpt] = useState("");
  const [editingDecisionId, setEditingDecisionId] = useState<string | null>(null);
  const [editingDecisionTitle, setEditingDecisionTitle] = useState("");
  const [editingDecisionRationale, setEditingDecisionRationale] = useState("");
  const [showAllItems, setShowAllItems] = useState(false);
  const [showAllEvidence, setShowAllEvidence] = useState(false);
  const [showAllDecisions, setShowAllDecisions] = useState(false);

  async function saveItemEdit(itemId: string) {
    const nextTitle = editingItemTitle.trim();
    if (!nextTitle) return;
    setBusy(`edit-item:${itemId}`);
    try {
      await updateResearchItem(itemId, { title: nextTitle });
      setEditingItemId(null);
      await refresh();
      toast.success("已更新研究条目");
    } catch (e) {
      toast.error(`更新失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function updateItemStatus(itemId: string, status: string) {
    setBusy(`status-item:${itemId}`);
    try {
      await updateResearchItem(itemId, { status });
      await refresh();
      toast.success("已更新状态");
    } catch (e) {
      toast.error(`更新失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function removeItem(itemId: string) {
    setBusy(`del-item:${itemId}`);
    try {
      await deleteResearchItem(itemId);
      await refresh();
      toast.success("已删除研究条目");
    } catch (e) {
      toast.error(`删除失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function saveEvidenceEdit(evidenceId: string) {
    setBusy(`edit-ev:${evidenceId}`);
    try {
      await updateResearchEvidence(evidenceId, {
        source_anchor: editingEvidenceAnchor.trim(),
        excerpt: editingEvidenceExcerpt.trim(),
      });
      setEditingEvidenceId(null);
      await refresh();
      toast.success("已更新证据");
    } catch (e) {
      toast.error(`更新证据失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function removeEvidence(evidenceId: string) {
    setBusy(`del-ev:${evidenceId}`);
    try {
      await deleteResearchEvidence(evidenceId);
      await refresh();
      toast.success("已删除证据");
    } catch (e) {
      toast.error(`删除证据失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function saveDecisionEdit(decisionId: string) {
    const nextTitle = editingDecisionTitle.trim();
    if (!nextTitle) return;
    setBusy(`edit-dec:${decisionId}`);
    try {
      await updateResearchDecision(decisionId, {
        title: nextTitle,
        rationale: editingDecisionRationale.trim(),
      });
      setEditingDecisionId(null);
      await refresh();
      toast.success("已更新决策");
    } catch (e) {
      toast.error(`更新决策失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function updateDecisionStatus(decisionId: string, status: string) {
    setBusy(`status-dec:${decisionId}`);
    try {
      await updateResearchDecision(decisionId, { status });
      await refresh();
      toast.success("已更新决策状态");
    } catch (e) {
      toast.error(`更新失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function removeDecision(decisionId: string) {
    setBusy(`del-dec:${decisionId}`);
    try {
      await deleteResearchDecision(decisionId);
      await refresh();
      toast.success("已删除决策");
    } catch (e) {
      toast.error(`删除失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="grid gap-4 lg:grid-cols-3">
      <section className="rounded-xl border border-edge bg-surface p-4">
        <div className="mb-3 flex items-center justify-between gap-2">
          <h2 className="text-sm font-semibold">研究问题与假设</h2>
          {items.length > 12 && (
            <span className="text-[11px] text-ink-3">共 {items.length} 条</span>
          )}
        </div>
        {items.length === 0 ? (
          <p className="text-xs text-ink-3">尚未记录。</p>
        ) : (
          <div className="space-y-2">
            {(showAllItems ? items : items.slice(0, 12)).map((item) => (
              <div key={item.id} className="rounded-lg border border-edge/70 p-2.5">
                {editingItemId === item.id ? (
                  <div className="flex gap-1.5">
                    <input
                      value={editingItemTitle}
                      onChange={(e) => setEditingItemTitle(e.target.value)}
                      className="min-w-0 flex-1 rounded border border-edge bg-canvas px-2 py-1 text-xs"
                    />
                    <button
                      type="button"
                      onClick={() => void saveItemEdit(item.id)}
                      className="rounded bg-accent-solid px-2 py-1 text-[11px] text-on-accent"
                    >
                      保存
                    </button>
                    <button
                      type="button"
                      onClick={() => setEditingItemId(null)}
                      className="rounded border border-edge px-2 py-1 text-[11px]"
                    >
                      取消
                    </button>
                  </div>
                ) : (
                  <div className="flex justify-between gap-2">
                    <span className="text-xs font-medium">{item.title}</span>
                    <span className="shrink-0 text-[11px] text-accent">
                      {KIND_LABEL[item.kind] || item.kind}
                    </span>
                  </div>
                )}
                <div className="mt-1.5 flex items-center justify-between gap-2 text-[11px] text-ink-3">
                  <span>v{item.version}</span>
                  <div className="flex items-center gap-1.5">
                    <select
                      aria-label={`条目状态 ${item.title}`}
                      value={item.status}
                      onChange={(e) => void updateItemStatus(item.id, e.target.value)}
                      className="rounded border border-edge bg-canvas px-1 py-0.5 text-[10px]"
                    >
                      {Object.entries(ITEM_STATUS_LABEL).map(([v, l]) => (
                        <option key={v} value={v}>
                          {l}
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      onClick={() => {
                        setEditingItemId(item.id);
                        setEditingItemTitle(item.title);
                      }}
                      className="hover:text-accent"
                    >
                      编辑
                    </button>
                    <button
                      type="button"
                      onClick={() => void removeItem(item.id)}
                      className="hover:text-danger"
                    >
                      删除
                    </button>
                  </div>
                </div>
              </div>
            ))}
            {items.length > 12 && (
              <button
                type="button"
                onClick={() => setShowAllItems((v) => !v)}
                className="w-full rounded-lg border border-edge/70 py-1.5 text-[11px] text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
              >
                {showAllItems ? "收起" : `展开全部 (${items.length})`}
              </button>
            )}
          </div>
        )}
      </section>

      <section className="rounded-xl border border-edge bg-surface p-4">
        <div className="mb-3 flex items-center justify-between gap-2">
          <h2 className="text-sm font-semibold">证据库</h2>
          {evidenceList.length > 12 && (
            <span className="text-[11px] text-ink-3">共 {evidenceList.length} 条</span>
          )}
        </div>
        {evidenceList.length === 0 ? (
          <p className="text-xs text-ink-3">尚未记录证据。</p>
        ) : (
          <div className="space-y-2">
            {(showAllEvidence ? evidenceList : evidenceList.slice(0, 12)).map((ev) => (
              <div key={ev.id} className="rounded-lg border border-edge/70 p-2.5">
                {editingEvidenceId === ev.id ? (
                  <div className="space-y-1.5">
                    <input
                      value={editingEvidenceAnchor}
                      onChange={(e) => setEditingEvidenceAnchor(e.target.value)}
                      className="w-full rounded border border-edge bg-canvas px-2 py-1 text-xs"
                    />
                    <textarea
                      rows={2}
                      value={editingEvidenceExcerpt}
                      onChange={(e) => setEditingEvidenceExcerpt(e.target.value)}
                      className="w-full rounded border border-edge bg-canvas px-2 py-1 text-xs"
                    />
                    <div className="flex justify-end gap-1.5">
                      <button
                        type="button"
                        onClick={() => void saveEvidenceEdit(ev.id)}
                        className="rounded bg-accent-solid px-2 py-1 text-[11px] text-on-accent"
                      >
                        保存
                      </button>
                      <button
                        type="button"
                        onClick={() => setEditingEvidenceId(null)}
                        className="rounded border border-edge px-2 py-1 text-[11px]"
                      >
                        取消
                      </button>
                    </div>
                  </div>
                ) : (
                  <>
                    <div className="flex items-center justify-between gap-2">
                      {ev.source_anchor ? (
                        <button
                          type="button"
                          onClick={() => onOpenAnchorInReader(ev.source_anchor, ev.source_id)}
                          className="truncate text-left text-xs font-medium text-accent underline decoration-accent/50 underline-offset-2"
                        >
                          {ev.source_anchor}
                        </button>
                      ) : (
                        <span className="truncate text-xs font-medium">
                          {ev.artifact_path || "未命名来源"}
                        </span>
                      )}
                      <div className="flex shrink-0 items-center gap-1.5 text-[11px] text-ink-3">
                        <button
                          type="button"
                          onClick={() => {
                            setEditingEvidenceId(ev.id);
                            setEditingEvidenceAnchor(ev.source_anchor);
                            setEditingEvidenceExcerpt(ev.excerpt);
                          }}
                          className="hover:text-accent"
                        >
                          编辑
                        </button>
                        <button
                          type="button"
                          onClick={() => void removeEvidence(ev.id)}
                          className="hover:text-danger"
                        >
                          删除
                        </button>
                      </div>
                    </div>
                    <div className="mt-1 line-clamp-2 text-[11px] text-ink-3">{ev.excerpt}</div>
                  </>
                )}
              </div>
            ))}
            {evidenceList.length > 12 && (
              <button
                type="button"
                onClick={() => setShowAllEvidence((v) => !v)}
                className="w-full rounded-lg border border-edge/70 py-1.5 text-[11px] text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
              >
                {showAllEvidence ? "收起" : `展开全部 (${evidenceList.length})`}
              </button>
            )}
          </div>
        )}
      </section>

      <section className="rounded-xl border border-edge bg-surface p-4">
        <div className="mb-3 flex items-center justify-between gap-2">
          <h2 className="text-sm font-semibold">决策日志</h2>
          {decisions.length > 12 && (
            <span className="text-[11px] text-ink-3">共 {decisions.length} 条</span>
          )}
        </div>
        {decisions.length === 0 ? (
          <p className="text-xs text-ink-3">工作流完成后可在此沉淀决策。</p>
        ) : (
          <div className="space-y-2">
            {(showAllDecisions ? decisions : decisions.slice(0, 12)).map((decision) => (
              <div key={decision.id} className="rounded-lg border border-edge/70 p-2.5">
                {editingDecisionId === decision.id ? (
                  <div className="space-y-1.5">
                    <input
                      value={editingDecisionTitle}
                      onChange={(e) => setEditingDecisionTitle(e.target.value)}
                      className="w-full rounded border border-edge bg-canvas px-2 py-1 text-xs"
                    />
                    <textarea
                      rows={2}
                      value={editingDecisionRationale}
                      onChange={(e) => setEditingDecisionRationale(e.target.value)}
                      className="w-full rounded border border-edge bg-canvas px-2 py-1 text-xs"
                    />
                    <div className="flex justify-end gap-1.5">
                      <button
                        type="button"
                        onClick={() => void saveDecisionEdit(decision.id)}
                        className="rounded bg-accent-solid px-2 py-1 text-[11px] text-on-accent"
                      >
                        保存
                      </button>
                      <button
                        type="button"
                        onClick={() => setEditingDecisionId(null)}
                        className="rounded border border-edge px-2 py-1 text-[11px]"
                      >
                        取消
                      </button>
                    </div>
                  </div>
                ) : (
                  <>
                    <div className="text-xs font-medium">{decision.title}</div>
                    <div className="mt-1 line-clamp-2 text-[11px] text-ink-3">
                      {decision.rationale || "无理由"}
                    </div>
                    <div className="mt-1.5 flex items-center justify-end gap-1.5 text-[11px] text-ink-3">
                      <select
                        aria-label={`决策状态 ${decision.title}`}
                        value={decision.status}
                        onChange={(e) => void updateDecisionStatus(decision.id, e.target.value)}
                        className="rounded border border-edge bg-canvas px-1 py-0.5 text-[10px]"
                      >
                        {Object.entries(DECISION_STATUS_LABEL).map(([v, l]) => (
                          <option key={v} value={v}>
                            {l}
                          </option>
                        ))}
                      </select>
                      <button
                        type="button"
                        onClick={() => {
                          setEditingDecisionId(decision.id);
                          setEditingDecisionTitle(decision.title);
                          setEditingDecisionRationale(decision.rationale);
                        }}
                        className="hover:text-accent"
                      >
                        编辑
                      </button>
                      <button
                        type="button"
                        onClick={() => void removeDecision(decision.id)}
                        className="hover:text-danger"
                      >
                        删除
                      </button>
                    </div>
                  </>
                )}
              </div>
            ))}
            {decisions.length > 12 && (
              <button
                type="button"
                onClick={() => setShowAllDecisions((v) => !v)}
                className="w-full rounded-lg border border-edge/70 py-1.5 text-[11px] text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
              >
                {showAllDecisions ? "收起" : `展开全部 (${decisions.length})`}
              </button>
            )}
          </div>
        )}
      </section>
    </div>
  );
}
