import { useCallback, useEffect, useState } from "react";
import { PdfReaderDrawer } from "@/components/sources/PdfReaderDrawer";
import {
  api,
  createResearchDecision,
  createResearchEvidence,
  deleteResearchClaim,
  deleteResearchDecision,
  deleteResearchEvidence,
  deleteResearchItem,
  linkEvidenceToClaim,
  unlinkEvidenceFromClaim,
  updateResearchClaim,
  updateResearchDecision,
  updateResearchEvidence,
  updateResearchItem,
  type ResearchEvidence,
} from "@/lib/api";
import { copyText } from "@/lib/clipboard";
import { toast } from "@/stores/toastStore";

type Overview = { counts: Record<string, number>; uncovered_claims: number };
type Item = { id: string; kind: string; title: string; body: string; status: string; version: number };
type Claim = { id: string; text: string; status: string; confidence: number | null; evidence_links: { evidence_id: string; relation: string }[] };
type Decision = { id: string; title: string; rationale: string; status: string };
type MatrixRowCell = { evidence_id: string; relation: string; evidence: { source_anchor: string; excerpt: string; artifact_path?: string | null } };
type Matrix = { rows: { claim: { id: string; text: string; status: string; confidence: number | null }; cells: MatrixRowCell[] }[]; unlinked_evidence: { id: string; source_anchor: string; excerpt: string }[]; summary: { claims: { total: number; supported: number; uncovered: number; conflicted?: number }; stale_evidence?: number; ready_for_synthesis: boolean } };
type EvidenceOption = { id: string; label: string };
type LinkDraft = { claimId: string; evidenceId: string; relation: "supports" | "contradicts" };

type SourceRef = { id: string; name: string };
type RebuttalComment = {
  id: string;
  reviewer: string;
  severity: "Major" | "Minor";
  status: "open" | "addressed" | "verified";
  comment: string;
  linkedClaimId: string;
  changeSummary: string;
  response: string;
};

const REBUTTAL_STORAGE_KEY = "ra.rebuttalComments";

type RawRebuttalRow = {
  id: string;
  reviewer?: string;
  severity?: string;
  status?: string;
  comment?: string;
  linked_claim_id?: string;
  linkedClaimId?: string;
  change_summary?: string;
  changeSummary?: string;
  response?: string;
};

function normalizeRebuttalRow(row: RawRebuttalRow): RebuttalComment {
  return {
    id: String(row.id),
    reviewer: String(row.reviewer || "R1"),
    severity: row.severity === "Minor" ? "Minor" : "Major",
    status:
      row.status === "addressed" || row.status === "verified" ? row.status : "open",
    comment: String(row.comment || ""),
    linkedClaimId: String(row.linked_claim_id ?? row.linkedClaimId ?? ""),
    changeSummary: String(row.change_summary ?? row.changeSummary ?? ""),
    response: String(row.response || ""),
  };
}

function loadLegacyRebuttalComments(): RebuttalComment[] {
  try {
    const raw = localStorage.getItem(REBUTTAL_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed)
      ? (parsed as RawRebuttalRow[]).filter((r) => r && typeof r.comment === "string" && r.comment.trim()).map(normalizeRebuttalRow)
      : [];
  } catch {
    return [];
  }
}

function parseSourceAnchor(anchor: string): { base: string; page: number } {
  const trimmed = anchor.trim();
  const hashMatch = trimmed.match(/^(.*?)#p(?:age=)?(\d+)$/i);
  if (hashMatch) {
    return { base: hashMatch[1]!.trim(), page: Math.max(1, Number(hashMatch[2]) || 1) };
  }
  const colonMatch = trimmed.match(/^(.*?):(\d+)$/);
  if (colonMatch) {
    return { base: colonMatch[1]!.trim(), page: Math.max(1, Number(colonMatch[2]) || 1) };
  }
  return { base: trimmed, page: 1 };
}

const KIND_LABEL: Record<string, string> = { question: "研究问题", hypothesis: "假设", objective: "目标", note: "笔记" };
const CLAIM_STATUS_LABEL: Record<string, string> = {
  proposed: "待验证",
  supported: "已支持",
  contested: "有冲突",
  refuted: "已证伪",
};
const ITEM_STATUS_LABEL: Record<string, string> = {
  active: "进行中",
  resolved: "已解决",
  archived: "已归档",
};
const DECISION_STATUS_LABEL: Record<string, string> = {
  active: "生效中",
  superseded: "已替代",
  archived: "已归档",
};

/** 证据下拉选项文案：来源锚点优先，其次摘录（截断），都没有时回退 id 前缀。 */
function evidenceLabel(item: { id?: string; source_anchor?: string; excerpt?: string }): string {
  const anchor = (item.source_anchor || "").trim();
  if (anchor) return anchor;
  const excerpt = (item.excerpt || "").trim();
  if (excerpt) return excerpt.length > 40 ? `${excerpt.slice(0, 40)}…` : excerpt;
  return `证据 ${(item.id ?? "").slice(0, 8) || "?"}`;
}

export function ResearchView() {
  const [overview, setOverview] = useState<Overview | null>(null);
  const [items, setItems] = useState<Item[]>([]);
  const [claims, setClaims] = useState<Claim[]>([]);
  const [decisions, setDecisions] = useState<Decision[]>([]);
  const [evidenceList, setEvidenceList] = useState<ResearchEvidence[]>([]);
  const [matrix, setMatrix] = useState<Matrix | null>(null);
  const [title, setTitle] = useState("");
  const [claimText, setClaimText] = useState("");
  /** 当前进行中的异步动作名（null 表示空闲）；同一时刻只允许一个写操作。 */
  const [busy, setBusy] = useState<string | null>(null);

  // 新增证据
  const [evidenceAnchor, setEvidenceAnchor] = useState("");
  const [evidenceExcerpt, setEvidenceExcerpt] = useState("");
  // 记录决策
  const [decisionTitle, setDecisionTitle] = useState("");
  const [decisionRationale, setDecisionRationale] = useState("");
  // 关联证据（矩阵行内联下拉，禁止手输 UUID）
  const [linkDraft, setLinkDraft] = useState<LinkDraft | null>(null);
  // 编辑主张
  const [editingClaimId, setEditingClaimId] = useState<string | null>(null);
  const [editingText, setEditingText] = useState("");
  // 编辑条目/证据/决策
  const [editingItemId, setEditingItemId] = useState<string | null>(null);
  const [editingItemTitle, setEditingItemTitle] = useState("");
  const [editingEvidenceId, setEditingEvidenceId] = useState<string | null>(null);
  const [editingEvidenceAnchor, setEditingEvidenceAnchor] = useState("");
  const [editingEvidenceExcerpt, setEditingEvidenceExcerpt] = useState("");
  const [editingDecisionId, setEditingDecisionId] = useState<string | null>(null);
  const [editingDecisionTitle, setEditingDecisionTitle] = useState("");
  const [editingDecisionRationale, setEditingDecisionRationale] = useState("");

  // 资料源与阅读器抽屉
  const [sources, setSources] = useState<SourceRef[]>([]);
  const [readerTarget, setReaderTarget] = useState<{
    sourceId: string;
    sourceName: string;
    page: number;
  } | null>(null);

  // 标签页与审稿返修矩阵（Rebuttal）
  const [activeTab, setActiveTab] = useState<"graph" | "rebuttal">("graph");
  const [rebuttals, setRebuttals] = useState<RebuttalComment[]>([]);
  const [rebReviewer, setRebReviewer] = useState("R1");
  const [rebSeverity, setRebSeverity] = useState<"Major" | "Minor">("Major");
  const [rebComment, setRebComment] = useState("");
  const [rebClaimId, setRebClaimId] = useState("");
  const [rebChange, setRebChange] = useState("");
  const [rebResponse, setRebResponse] = useState("");

  const refresh = useCallback(async () => {
    const [o, i, c, d, m, ev, srcs, reb] = await Promise.all([
      api.get<Overview>("/api/research/overview"),
      api.get<Item[]>("/api/research/items"),
      api.get<Claim[]>("/api/research/claims"),
      api.get<Decision[]>("/api/research/decisions"),
      api.get<Matrix>("/api/research/evidence-matrix"),
      api.get<ResearchEvidence[]>("/api/research/evidence"),
      api.get<SourceRef[]>("/api/sources").catch(() => [] as SourceRef[]),
      api.get<RawRebuttalRow[]>("/api/research/rebuttal").catch(() => [] as RawRebuttalRow[]),
    ]);
    let nextRebuttals = Array.isArray(reb) ? reb.map(normalizeRebuttalRow) : [];
    const legacy = loadLegacyRebuttalComments();
    if (legacy.length > 0) {
      const migrated: RebuttalComment[] = [];
      for (const item of legacy) {
        try {
          const created = await api.post<RawRebuttalRow>("/api/research/rebuttal", {
            reviewer: item.reviewer,
            severity: item.severity,
            status: item.status,
            comment: item.comment,
            linked_claim_id: item.linkedClaimId,
            change_summary: item.changeSummary,
            response: item.response,
          });
          if (created && created.id) {
            migrated.push(normalizeRebuttalRow(created));
          }
        } catch {
          /* ignore single item migration error */
        }
      }
      if (migrated.length > 0) {
        nextRebuttals = [...migrated, ...nextRebuttals];
      }
      try {
        localStorage.removeItem(REBUTTAL_STORAGE_KEY);
      } catch {
        /* ignore */
      }
    }
    setOverview(o);
    setItems(i);
    setClaims(c);
    setDecisions(d);
    setMatrix(m);
    setEvidenceList(Array.isArray(ev) ? ev : []);
    setSources(Array.isArray(srcs) ? srcs : []);
    setRebuttals(nextRebuttals);
  }, []);

  useEffect(() => {
    refresh().catch((e: unknown) => {
      toast.error(`加载研究工作台失败：${errText(e)}`);
    });
  }, [refresh]);

  function errText(e: unknown): string {
    return e instanceof Error ? e.message : "未知错误";
  }

  async function addItem(kind: "question" | "hypothesis") {
    if (!title.trim()) return;
    setBusy("add-item");
    try {
      await api.post("/api/research/items", { kind, title });
      setTitle("");
      await refresh();
      toast.success(kind === "question" ? "已添加研究问题" : "已添加研究假设");
    } catch (e) {
      toast.error(`添加失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function addClaim() {
    if (!claimText.trim()) return;
    setBusy("add-claim");
    try {
      await api.post("/api/research/claims", { text: claimText });
      setClaimText("");
      await refresh();
      toast.success("已记录可审计主张");
    } catch (e) {
      toast.error(`记录主张失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function addEvidence() {
    const anchor = evidenceAnchor.trim();
    const excerpt = evidenceExcerpt.trim();
    if (!anchor && !excerpt) return;
    setBusy("add-evidence");
    try {
      await createResearchEvidence({ source_anchor: anchor, excerpt });
      setEvidenceAnchor("");
      setEvidenceExcerpt("");
      await refresh();
      toast.success("已新增证据");
    } catch (e) {
      toast.error(`新增证据失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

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

  async function addDecision() {
    if (!decisionTitle.trim()) return;
    setBusy("add-decision");
    try {
      await createResearchDecision({
        title: decisionTitle.trim(),
        rationale: decisionRationale.trim(),
      });
      setDecisionTitle("");
      setDecisionRationale("");
      await refresh();
      toast.success("已记录决策");
    } catch (e) {
      toast.error(`记录决策失败：${errText(e)}`);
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

  function openAnchorInReader(anchor: string, sourceId?: string | null) {
    const { base, page } = parseSourceAnchor(anchor);
    const matched =
      (sourceId ? sources.find((s) => s.id === sourceId) : undefined) ??
      sources.find((s) => s.id === base || s.name === base || s.name.toLowerCase() === base.toLowerCase());
    const resolvedId = matched?.id || sourceId || base;
    if (!resolvedId) return;
    setReaderTarget({
      sourceId: resolvedId,
      sourceName: matched?.name || base || resolvedId,
      page,
    });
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

  async function updateRebuttalItem(id: string, patch: Partial<RebuttalComment>) {
    try {
      const updated = await api.put<RawRebuttalRow>(`/api/research/rebuttal/${encodeURIComponent(id)}`, {
        ...(patch.status !== undefined ? { status: patch.status } : {}),
        ...(patch.response !== undefined ? { response: patch.response } : {}),
        ...(patch.changeSummary !== undefined ? { change_summary: patch.changeSummary } : {}),
        ...(patch.linkedClaimId !== undefined ? { linked_claim_id: patch.linkedClaimId } : {}),
      });
      const normalized = normalizeRebuttalRow(updated);
      setRebuttals((prev) => prev.map((r) => (r.id === id ? normalized : r)));
    } catch (e) {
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
      const md = buildRebuttalMarkdown();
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

  function buildRebuttalMarkdown(): string {
    const lines: string[] = ["# Point-by-Point Response to Reviewers", ""];
    for (const item of rebuttals) {
      const claim = claims.find((c) => c.id === item.linkedClaimId);
      lines.push(`## [${item.reviewer}] (${item.severity}) · Status: ${item.status}`);
      lines.push(`**Reviewer Comment:** ${item.comment}`);
      if (claim) lines.push(`**Linked Claim:** ${claim.text}`);
      if (item.changeSummary) lines.push(`**Manuscript Change:** ${item.changeSummary}`);
      lines.push(`**Author Response:** ${item.response || "_Pending response_"}`);
      lines.push("");
    }
    return lines.join("\n");
  }

  async function exportRebuttalMarkdown() {
    const md = buildRebuttalMarkdown();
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

  /** 关联下拉选项：汇总全项目证据（含已关联到其他主张的证据）并兼容 matrix.unlinked_evidence 与当前行已关联证据。 */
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

  return <div className="mx-auto max-w-6xl p-6">
    <div className="mb-4 flex flex-wrap items-start justify-between gap-4">
      <div><h2 className="text-xl font-semibold">研究工作台</h2><p className="mt-1 text-sm text-ink-2">把问题、证据、结论和决策串成可追溯的研究图谱。</p></div>
      <div className="flex items-center gap-2">
        <div role="tablist" aria-label="研究工作台视图" className="flex rounded-lg border border-edge bg-canvas p-0.5">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "graph"}
            onClick={() => setActiveTab("graph")}
            className={`rounded-md px-3 py-1 text-xs font-medium transition-colors ${activeTab === "graph" ? "bg-surface text-ink shadow-sm" : "text-ink-3 hover:text-ink"}`}
          >
            研究图谱与证据矩阵
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "rebuttal"}
            onClick={() => setActiveTab("rebuttal")}
            className={`rounded-md px-3 py-1 text-xs font-medium transition-colors ${activeTab === "rebuttal" ? "bg-surface text-ink shadow-sm" : "text-ink-3 hover:text-ink"}`}
          >
            审稿返修矩阵（Rebuttal）
          </button>
        </div>
        <button type="button" onClick={() => refresh().catch((e: unknown) => { toast.error(`刷新失败：${errText(e)}`); })} className="rounded-lg border border-edge px-3 py-1.5 text-xs hover:border-accent/50">刷新</button>
      </div>
    </div>

    {activeTab === "rebuttal" ? (
      <section className="space-y-4">
        <div className="rounded-xl border border-edge bg-surface p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold">审稿返修矩阵（Point-by-Point Rebuttal）</h2>
              <p className="mt-0.5 text-[11px] text-ink-3">逐条跟踪审稿人意见、严重程度、关联主张、修改位置与回复正文。</p>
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
            <select aria-label="审稿人" value={rebReviewer} onChange={(e) => setRebReviewer(e.target.value)} className="rounded-lg border border-edge bg-canvas px-2.5 py-1.5 text-xs">
              <option value="R1">R1</option>
              <option value="R2">R2</option>
              <option value="R3">R3</option>
              <option value="AE">AE / Editor</option>
            </select>
            <select aria-label="严重程度" value={rebSeverity} onChange={(e) => setRebSeverity(e.target.value === "Minor" ? "Minor" : "Major")} className="rounded-lg border border-edge bg-canvas px-2.5 py-1.5 text-xs">
              <option value="Major">Major</option>
              <option value="Minor">Minor</option>
            </select>
            <select aria-label="关联研究主张" value={rebClaimId} onChange={(e) => setRebClaimId(e.target.value)} className="sm:col-span-2 rounded-lg border border-edge bg-canvas px-2.5 py-1.5 text-xs">
              <option value="">关联主张（可选）…</option>
              {claims.map((c) => <option key={c.id} value={c.id}>{c.text}</option>)}
            </select>
            <textarea rows={2} value={rebComment} onChange={(e) => setRebComment(e.target.value)} placeholder="审稿人意见原文…" className="sm:col-span-2 rounded-lg border border-edge bg-canvas px-3 py-2 text-xs outline-none focus:border-accent" />
            <textarea rows={2} value={rebResponse} onChange={(e) => setRebResponse(e.target.value)} placeholder="作者回复草稿…" className="sm:col-span-2 rounded-lg border border-edge bg-canvas px-3 py-2 text-xs outline-none focus:border-accent" />
            <input value={rebChange} onChange={(e) => setRebChange(e.target.value)} placeholder="文稿修改说明（如 Section 4.2, Table 2）" className="sm:col-span-3 rounded-lg border border-edge bg-canvas px-3 py-1.5 text-xs outline-none focus:border-accent" />
            <button type="button" disabled={!rebComment.trim() || busy !== null} onClick={() => void addRebuttalComment()} className="rounded-lg bg-accent-solid px-3 py-1.5 text-xs font-medium text-on-accent disabled:opacity-50">添加返修条目</button>
          </div>
        </div>

        <div className="space-y-2.5">
          {rebuttals.length === 0 ? (
            <div className="rounded-xl border border-dashed border-edge p-8 text-center text-xs text-ink-3">尚未添加审稿意见条目。</div>
          ) : (
            rebuttals.map((item) => {
              const linkedClaim = claims.find((c) => c.id === item.linkedClaimId);
              return (
                <div key={item.id} className="rounded-xl border border-edge bg-surface p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="rounded bg-accent-tint px-2 py-0.5 font-mono text-[11px] font-semibold text-accent-hover dark:text-accent">{item.reviewer}</span>
                      <span className={`rounded px-2 py-0.5 text-[11px] font-medium ${item.severity === "Major" ? "bg-danger/10 text-danger" : "bg-surface-2 text-ink-2"}`}>{item.severity}</span>
                      {linkedClaim && <span className="max-w-md truncate text-[11px] text-ink-3">关联主张：{linkedClaim.text}</span>}
                    </div>
                    <div className="flex items-center gap-2">
                      <select
                        aria-label={`返修状态 ${item.reviewer}`}
                        value={item.status}
                        onChange={(e) => {
                          const nextStatus = e.target.value as RebuttalComment["status"];
                          setRebuttals((prev) => prev.map((r) => (r.id === item.id ? { ...r, status: nextStatus } : r)));
                          void updateRebuttalItem(item.id, { status: nextStatus });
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
                  {item.changeSummary && <p className="mt-1 text-[11px] text-accent">修改位置：{item.changeSummary}</p>}
                  <textarea
                    rows={2}
                    value={item.response}
                    onChange={(e) => {
                      const val = e.target.value;
                      setRebuttals((prev) => prev.map((r) => (r.id === item.id ? { ...r, response: val } : r)));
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
    ) : (
      <>
    <div className="mb-6 grid grid-cols-2 gap-3 md:grid-cols-6">
      {[["问题/假设", (overview?.counts.research_items ?? 0)], ["主张", overview?.counts.claims ?? 0], ["证据", overview?.counts.evidence ?? 0], ["决策", overview?.counts.decisions ?? 0], ["运行", overview?.counts.research_runs ?? 0], ["待补证据", overview?.uncovered_claims ?? 0]].map(([label, value]) => <div key={String(label)} className={`rounded-xl border p-3 ${label === "待补证据" && Number(value) > 0 ? "border-warn/40 bg-warn/5" : "border-edge bg-surface"}`}><div className="text-[11px] text-ink-3">{label}</div><div className="mt-1 text-2xl font-semibold">{value}</div></div>)}
    </div>
    <div className="mb-6 grid gap-4 lg:grid-cols-2">
      <section className="rounded-xl border border-edge bg-surface p-4"><h2 className="mb-3 text-sm font-semibold">新增研究问题 / 假设</h2><div className="flex gap-2"><input value={title} onChange={e => setTitle(e.target.value)} placeholder="例如：数据稀疏时方法是否仍稳健？" className="min-w-0 flex-1 rounded-lg border border-edge bg-canvas px-3 py-2 text-sm outline-none focus:border-accent" /><button disabled={busy !== null} onClick={() => addItem("question")} className="rounded-lg bg-accent-solid px-3 py-2 text-xs text-on-accent disabled:opacity-50">问题</button><button disabled={busy !== null} onClick={() => addItem("hypothesis")} className="rounded-lg border border-edge px-3 py-2 text-xs disabled:opacity-50">假设</button></div></section>
      <section className="rounded-xl border border-edge bg-surface p-4"><h2 className="mb-3 text-sm font-semibold">记录一个可审计主张</h2><div className="flex gap-2"><input value={claimText} onChange={e => setClaimText(e.target.value)} placeholder="例如：方法 A 在三个数据集上优于基线" className="min-w-0 flex-1 rounded-lg border border-edge bg-canvas px-3 py-2 text-sm outline-none focus:border-accent" /><button disabled={busy !== null} onClick={addClaim} className="rounded-lg bg-accent-solid px-3 py-2 text-xs text-on-accent disabled:opacity-50">记录</button></div></section>
    </div>

    {/* 证据与决策：直接调用后端 CRUD，全程无需手输 UUID。 */}
    <div className="mb-6 grid gap-4 lg:grid-cols-2">
      <section data-testid="evidence-form" className="rounded-xl border border-edge bg-surface p-4">
        <h2 className="mb-1 text-sm font-semibold">新增证据</h2>
        <p className="mb-3 text-[11px] text-ink-3">登记来源锚点与摘录，之后可在证据矩阵中关联到具体主张。</p>
        <div className="space-y-2">
          <input value={evidenceAnchor} onChange={e => setEvidenceAnchor(e.target.value)} placeholder="来源锚点，例如 paper.pdf#p3" className="w-full rounded-lg border border-edge bg-canvas px-3 py-2 text-sm outline-none focus:border-accent" />
          <textarea value={evidenceExcerpt} onChange={e => setEvidenceExcerpt(e.target.value)} rows={2} placeholder="证据摘录（原文片段或分析产物说明）" className="w-full resize-none rounded-lg border border-edge bg-canvas px-3 py-2 text-sm outline-none focus:border-accent" />
          <div className="flex justify-end">
            <button type="button" disabled={busy !== null || (!evidenceAnchor.trim() && !evidenceExcerpt.trim())} onClick={addEvidence} className="rounded-lg bg-accent-solid px-3 py-2 text-xs text-on-accent disabled:opacity-50">保存证据</button>
          </div>
        </div>
      </section>
      <section data-testid="decision-form" className="rounded-xl border border-edge bg-surface p-4">
        <h2 className="mb-1 text-sm font-semibold">记录决策</h2>
        <p className="mb-3 text-[11px] text-ink-3">沉淀方法选择与取舍理由，形成可审计的决策日志。</p>
        <div className="space-y-2">
          <input value={decisionTitle} onChange={e => setDecisionTitle(e.target.value)} placeholder="决策标题，例如：采用方法 A 作为主实验" className="w-full rounded-lg border border-edge bg-canvas px-3 py-2 text-sm outline-none focus:border-accent" />
          <textarea value={decisionRationale} onChange={e => setDecisionRationale(e.target.value)} rows={2} placeholder="决策理由（可留空）" className="w-full resize-none rounded-lg border border-edge bg-canvas px-3 py-2 text-sm outline-none focus:border-accent" />
          <div className="flex justify-end">
            <button type="button" disabled={busy !== null || !decisionTitle.trim()} onClick={addDecision} className="rounded-lg bg-accent-solid px-3 py-2 text-xs text-on-accent disabled:opacity-50">记录决策</button>
          </div>
        </div>
      </section>
    </div>

    <section className="mb-4 rounded-xl border border-edge bg-surface p-4">
      <div className="mb-3 flex items-center justify-between">
        <div><h2 className="text-sm font-semibold">主张—证据矩阵</h2><p className="mt-1 text-[11px] text-ink-3">每条主张都应能追溯到来源片段或分析产物。</p></div>
        <div className="text-right text-xs text-ink-3"><div>{matrix?.summary.claims.supported ?? 0}/{matrix?.summary.claims.total ?? 0} 已覆盖</div><div className="mt-0.5 text-[11px]">冲突 {matrix?.summary.claims.conflicted ?? 0} · 过期证据 {matrix?.summary.stale_evidence ?? 0}</div></div>
      </div>
      {matrix?.rows.length ? <div className="space-y-3">
        {matrix.rows.map(row => {
          const options = optionsForRow(row.cells);
          const isEditing = editingClaimId === row.claim.id;
          const draft = linkDraft && linkDraft.claimId === row.claim.id ? linkDraft : null;
          return <div key={row.claim.id} className="rounded-xl border border-edge/70 p-3">
            <div className="flex items-start gap-2">
              {isEditing ? <div className="flex min-w-0 flex-1 gap-2">
                <input value={editingText} onChange={e => setEditingText(e.target.value)} aria-label="编辑主张文本" className="min-w-0 flex-1 rounded-lg border border-edge bg-canvas px-2 py-1 text-xs outline-none focus:border-accent" />
                <button type="button" disabled={busy !== null || !editingText.trim()} onClick={saveClaimText} className="rounded-lg bg-accent-solid px-2 py-1 text-[11px] text-on-accent disabled:opacity-50">保存</button>
                <button type="button" disabled={busy !== null} onClick={() => { setEditingClaimId(null); setEditingText(""); }} className="rounded-lg border border-edge px-2 py-1 text-[11px] disabled:opacity-50">取消</button>
              </div> : <span className="flex-1 text-xs font-medium">{row.claim.text}</span>}
              <div className="flex shrink-0 items-center gap-2">
                <span className={`text-[11px] ${row.cells.length ? "text-ok" : "text-warn"}`}>{row.cells.length ? `${row.cells.length} 条证据` : "待补证据"}</span>
                <select
                  aria-label={`主张状态 ${row.claim.text}`}
                  value={row.claim.status || "proposed"}
                  disabled={busy !== null}
                  onChange={(e) => void updateClaimStatus(row.claim.id, e.target.value)}
                  className="rounded-lg border border-edge bg-canvas px-1.5 py-0.5 text-[11px]"
                >
                  {Object.entries(CLAIM_STATUS_LABEL).map(([val, label]) => (
                    <option key={val} value={val}>{label}</option>
                  ))}
                </select>
                {!isEditing && <button type="button" disabled={busy !== null} onClick={() => startEditClaim(row.claim)} className="rounded-lg border border-edge px-2 py-1 text-[11px] hover:border-accent/50 disabled:opacity-50">编辑</button>}
                <button type="button" disabled={busy !== null} onClick={() => { setLinkDraft({ claimId: row.claim.id, evidenceId: options[0]?.id ?? "", relation: "supports" }); if (!options.length) toast.info("暂无可关联的证据，请先新增证据"); }} className="rounded-lg border border-edge px-2 py-1 text-[11px] hover:border-accent/50 disabled:opacity-50">关联证据</button>
                <button type="button" disabled={busy !== null} onClick={() => void removeClaim(row.claim.id)} className="rounded-lg px-1.5 py-1 text-[11px] text-ink-3 hover:text-danger disabled:opacity-50">删除</button>
              </div>
            </div>
            {draft && <div className="mt-2 flex flex-wrap items-center gap-2 rounded-lg border border-edge/70 bg-surface-2 p-2">
              <select
                aria-label="选择要关联的证据"
                data-testid="link-evidence-select"
                value={draft.evidenceId}
                onChange={e => setLinkDraft({ ...draft, evidenceId: e.target.value })}
                className="min-w-0 flex-1 rounded-lg border border-edge bg-canvas px-2 py-1 text-[11px] outline-none focus:border-accent"
              >
                {options.map(option => <option key={option.id} value={option.id}>{option.label}</option>)}
              </select>
              <select
                aria-label="选择关联关系"
                value={draft.relation}
                onChange={e => setLinkDraft({ ...draft, relation: e.target.value === "contradicts" ? "contradicts" : "supports" })}
                className="rounded-lg border border-edge bg-canvas px-2 py-1 text-[11px] outline-none focus:border-accent"
              >
                <option value="supports">支持</option>
                <option value="contradicts">反驳</option>
              </select>
              <button type="button" disabled={busy !== null || !draft.evidenceId} onClick={submitLink} className="rounded-lg bg-accent-solid px-2 py-1 text-[11px] text-on-accent disabled:opacity-50">确认关联</button>
              <button type="button" disabled={busy !== null} onClick={() => setLinkDraft(null)} className="rounded-lg border border-edge px-2 py-1 text-[11px] disabled:opacity-50">取消</button>
            </div>}
            {row.cells.length > 0 && <div className="mt-2 space-y-1.5">{row.cells.map(cell => (
              <div key={`${row.claim.id}-${cell.evidence_id}`} className="rounded-lg bg-surface-2 p-2 text-[11px] text-ink-2">
                <div className="flex items-center justify-between gap-2">
                  <div className="min-w-0 truncate">
                    <span className="font-medium text-accent">{cell.relation}</span> ·{" "}
                    {cell.evidence.source_anchor ? (
                      <button
                        type="button"
                        onClick={() => openAnchorInReader(cell.evidence.source_anchor)}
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
                <div className="mt-0.5 line-clamp-2 text-ink-3">{cell.evidence.excerpt}</div>
              </div>
            ))}</div>}
          </div>;
        })}
      </div> : <p className="py-8 text-center text-xs text-ink-3">尚无主张或证据链接。</p>}
    </section>
    <div className="grid gap-4 lg:grid-cols-3">
      <section className="rounded-xl border border-edge bg-surface p-4">
        <h2 className="mb-3 text-sm font-semibold">研究问题与假设</h2>
        {items.length === 0 ? <p className="text-xs text-ink-3">尚未记录。</p> : <div className="space-y-2">{items.slice(0, 12).map(item => (
          <div key={item.id} className="rounded-lg border border-edge/70 p-2.5">
            {editingItemId === item.id ? (
              <div className="flex gap-1.5">
                <input value={editingItemTitle} onChange={(e) => setEditingItemTitle(e.target.value)} className="min-w-0 flex-1 rounded border border-edge bg-canvas px-2 py-1 text-xs" />
                <button type="button" onClick={() => void saveItemEdit(item.id)} className="rounded bg-accent-solid px-2 py-1 text-[11px] text-on-accent">保存</button>
                <button type="button" onClick={() => setEditingItemId(null)} className="rounded border border-edge px-2 py-1 text-[11px]">取消</button>
              </div>
            ) : (
              <div className="flex justify-between gap-2">
                <span className="text-xs font-medium">{item.title}</span>
                <span className="shrink-0 text-[11px] text-accent">{KIND_LABEL[item.kind] || item.kind}</span>
              </div>
            )}
            <div className="mt-1.5 flex items-center justify-between gap-2 text-[11px] text-ink-3">
              <span>v{item.version}</span>
              <div className="flex items-center gap-1.5">
                <select aria-label={`条目状态 ${item.title}`} value={item.status} onChange={(e) => void updateItemStatus(item.id, e.target.value)} className="rounded border border-edge bg-canvas px-1 py-0.5 text-[10px]">
                  {Object.entries(ITEM_STATUS_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                </select>
                <button type="button" onClick={() => { setEditingItemId(item.id); setEditingItemTitle(item.title); }} className="hover:text-accent">编辑</button>
                <button type="button" onClick={() => void removeItem(item.id)} className="hover:text-danger">删除</button>
              </div>
            </div>
          </div>
        ))}</div>}
      </section>

      <section className="rounded-xl border border-edge bg-surface p-4">
        <h2 className="mb-3 text-sm font-semibold">证据库</h2>
        {evidenceList.length === 0 ? <p className="text-xs text-ink-3">尚未记录证据。</p> : <div className="space-y-2">{evidenceList.slice(0, 12).map(ev => (
          <div key={ev.id} className="rounded-lg border border-edge/70 p-2.5">
            {editingEvidenceId === ev.id ? (
              <div className="space-y-1.5">
                <input value={editingEvidenceAnchor} onChange={(e) => setEditingEvidenceAnchor(e.target.value)} className="w-full rounded border border-edge bg-canvas px-2 py-1 text-xs" />
                <textarea rows={2} value={editingEvidenceExcerpt} onChange={(e) => setEditingEvidenceExcerpt(e.target.value)} className="w-full rounded border border-edge bg-canvas px-2 py-1 text-xs" />
                <div className="flex justify-end gap-1.5">
                  <button type="button" onClick={() => void saveEvidenceEdit(ev.id)} className="rounded bg-accent-solid px-2 py-1 text-[11px] text-on-accent">保存</button>
                  <button type="button" onClick={() => setEditingEvidenceId(null)} className="rounded border border-edge px-2 py-1 text-[11px]">取消</button>
                </div>
              </div>
            ) : (
              <>
                <div className="flex items-center justify-between gap-2">
                  {ev.source_anchor ? (
                    <button
                      type="button"
                      onClick={() => openAnchorInReader(ev.source_anchor, ev.source_id)}
                      className="truncate text-left text-xs font-medium text-accent underline decoration-accent/50 underline-offset-2"
                    >
                      {ev.source_anchor}
                    </button>
                  ) : (
                    <span className="truncate text-xs font-medium">{ev.artifact_path || "未命名来源"}</span>
                  )}
                  <div className="flex shrink-0 items-center gap-1.5 text-[11px] text-ink-3">
                    <button type="button" onClick={() => { setEditingEvidenceId(ev.id); setEditingEvidenceAnchor(ev.source_anchor); setEditingEvidenceExcerpt(ev.excerpt); }} className="hover:text-accent">编辑</button>
                    <button type="button" onClick={() => void removeEvidence(ev.id)} className="hover:text-danger">删除</button>
                  </div>
                </div>
                <div className="mt-1 line-clamp-2 text-[11px] text-ink-3">{ev.excerpt}</div>
              </>
            )}
          </div>
        ))}</div>}
      </section>

      <section className="rounded-xl border border-edge bg-surface p-4">
        <h2 className="mb-3 text-sm font-semibold">决策日志</h2>
        {decisions.length === 0 ? <p className="text-xs text-ink-3">工作流完成后可在此沉淀决策。</p> : <div className="space-y-2">{decisions.slice(0, 12).map(decision => (
          <div key={decision.id} className="rounded-lg border border-edge/70 p-2.5">
            {editingDecisionId === decision.id ? (
              <div className="space-y-1.5">
                <input value={editingDecisionTitle} onChange={(e) => setEditingDecisionTitle(e.target.value)} className="w-full rounded border border-edge bg-canvas px-2 py-1 text-xs" />
                <textarea rows={2} value={editingDecisionRationale} onChange={(e) => setEditingDecisionRationale(e.target.value)} className="w-full rounded border border-edge bg-canvas px-2 py-1 text-xs" />
                <div className="flex justify-end gap-1.5">
                  <button type="button" onClick={() => void saveDecisionEdit(decision.id)} className="rounded bg-accent-solid px-2 py-1 text-[11px] text-on-accent">保存</button>
                  <button type="button" onClick={() => setEditingDecisionId(null)} className="rounded border border-edge px-2 py-1 text-[11px]">取消</button>
                </div>
              </div>
            ) : (
              <>
                <div className="text-xs font-medium">{decision.title}</div>
                <div className="mt-1 line-clamp-2 text-[11px] text-ink-3">{decision.rationale || "无理由"}</div>
                <div className="mt-1.5 flex items-center justify-end gap-1.5 text-[11px] text-ink-3">
                  <select aria-label={`决策状态 ${decision.title}`} value={decision.status} onChange={(e) => void updateDecisionStatus(decision.id, e.target.value)} className="rounded border border-edge bg-canvas px-1 py-0.5 text-[10px]">
                    {Object.entries(DECISION_STATUS_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                  </select>
                  <button type="button" onClick={() => { setEditingDecisionId(decision.id); setEditingDecisionTitle(decision.title); setEditingDecisionRationale(decision.rationale); }} className="hover:text-accent">编辑</button>
                  <button type="button" onClick={() => void removeDecision(decision.id)} className="hover:text-danger">删除</button>
                </div>
              </>
            )}
          </div>
        ))}</div>}
      </section>
    </div>
      </>
    )}

    <PdfReaderDrawer
      open={readerTarget !== null}
      sourceId={readerTarget?.sourceId ?? null}
      sourceName={readerTarget?.sourceName}
      initialPage={readerTarget?.page ?? 1}
      onClose={() => setReaderTarget(null)}
      onEvidenceSaved={() => void refresh()}
    />
  </div>;
}
