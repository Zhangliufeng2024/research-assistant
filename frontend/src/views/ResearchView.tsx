import { useCallback, useEffect, useState } from "react";
import {
  api,
  createResearchDecision,
  createResearchEvidence,
  linkEvidenceToClaim,
  updateResearchClaim,
  type ResearchEvidence,
} from "@/lib/api";
import { toast } from "@/stores/toastStore";

type Overview = { counts: Record<string, number>; uncovered_claims: number };
type Item = { id: string; kind: string; title: string; body: string; status: string; version: number };
type Claim = { id: string; text: string; status: string; confidence: number | null; evidence_links: { evidence_id: string; relation: string }[] };
type Decision = { id: string; title: string; rationale: string; status: string };
type MatrixRowCell = { evidence_id: string; relation: string; evidence: { source_anchor: string; excerpt: string; artifact_path?: string | null } };
type Matrix = { rows: { claim: { id: string; text: string; status: string; confidence: number | null }; cells: MatrixRowCell[] }[]; unlinked_evidence: { id: string; source_anchor: string; excerpt: string }[]; summary: { claims: { total: number; supported: number; uncovered: number; conflicted?: number }; stale_evidence?: number; ready_for_synthesis: boolean } };
type EvidenceOption = { id: string; label: string };
type LinkDraft = { claimId: string; evidenceId: string; relation: "supports" | "contradicts" };

const KIND_LABEL: Record<string, string> = { question: "研究问题", hypothesis: "假设", objective: "目标", note: "笔记" };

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
  const [tab, setTab] = useState<"overview" | "matrix">("overview");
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

  const refresh = useCallback(async () => {
    const [o, i, c, d, m, ev] = await Promise.all([
      api.get<Overview>("/api/research/overview"),
      api.get<Item[]>("/api/research/items"),
      api.get<Claim[]>("/api/research/claims"),
      api.get<Decision[]>("/api/research/decisions"),
      api.get<Matrix>("/api/research/evidence-matrix"),
      api.get<ResearchEvidence[]>("/api/research/evidence"),
    ]);
    setOverview(o);
    setItems(i);
    setClaims(c);
    setDecisions(d);
    setMatrix(m);
    setEvidenceList(Array.isArray(ev) ? ev : []);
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
    <div className="mb-6 flex items-start justify-between gap-4">
      <div><h1 className="text-xl font-semibold">研究工作台</h1><p className="mt-1 text-sm text-ink-2">把问题、证据、结论和决策串成可追溯的研究图谱。</p></div>
      <button type="button" onClick={() => refresh().catch((e: unknown) => { toast.error(`刷新失败：${errText(e)}`); })} className="rounded-lg border border-edge px-3 py-1.5 text-xs hover:border-accent/50">刷新</button>
    </div>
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

    <div className="mb-4 flex gap-1 rounded-xl bg-surface-2 p-1"><button onClick={() => setTab("overview")} className={`flex-1 rounded-lg px-3 py-1.5 text-xs font-medium ${tab === "overview" ? "bg-surface shadow-sm" : "text-ink-2"}`}>对象总览</button><button onClick={() => setTab("matrix")} className={`flex-1 rounded-lg px-3 py-1.5 text-xs font-medium ${tab === "matrix" ? "bg-surface shadow-sm" : "text-ink-2"}`}>证据矩阵</button></div>
    {tab === "matrix" ? <section className="rounded-xl border border-edge bg-surface p-4">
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
                {!isEditing && <button type="button" disabled={busy !== null} onClick={() => startEditClaim(row.claim)} className="rounded-lg border border-edge px-2 py-1 text-[11px] hover:border-accent/50 disabled:opacity-50">编辑</button>}
                <button type="button" disabled={busy !== null} onClick={() => { setLinkDraft({ claimId: row.claim.id, evidenceId: options[0]?.id ?? "", relation: "supports" }); if (!options.length) toast.info("暂无可关联的证据，请先新增证据"); }} className="rounded-lg border border-edge px-2 py-1 text-[11px] hover:border-accent/50 disabled:opacity-50">关联证据</button>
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
            {row.cells.length > 0 && <div className="mt-2 space-y-1.5">{row.cells.map(cell => <div key={`${row.claim.id}-${cell.evidence_id}`} className="rounded-lg bg-surface-2 p-2 text-[11px] text-ink-2"><span className="font-medium text-accent">{cell.relation}</span> · {cell.evidence.source_anchor || cell.evidence.artifact_path || "未命名来源"}<div className="mt-0.5 line-clamp-2 text-ink-3">{cell.evidence.excerpt}</div></div>)}</div>}
          </div>;
        })}
      </div> : <p className="py-8 text-center text-xs text-ink-3">尚无主张或证据链接。</p>}
    </section> : <div className="grid gap-4 lg:grid-cols-3">
      <section className="rounded-xl border border-edge bg-surface p-4"><h2 className="mb-3 text-sm font-semibold">研究问题与假设</h2>{items.length === 0 ? <p className="text-xs text-ink-3">尚未记录。</p> : <div className="space-y-2">{items.slice(0, 12).map(item => <div key={item.id} className="rounded-lg border border-edge/70 p-2.5"><div className="flex justify-between gap-2"><span className="text-xs font-medium">{item.title}</span><span className="text-[11px] text-accent">{KIND_LABEL[item.kind] || item.kind}</span></div><div className="mt-1 text-[11px] text-ink-3">v{item.version} · {item.status}</div></div>)}</div>}</section>
      <section className="rounded-xl border border-edge bg-surface p-4"><h2 className="mb-3 text-sm font-semibold">证据覆盖</h2>{claims.length === 0 ? <p className="text-xs text-ink-3">尚未记录主张。</p> : <div className="space-y-2">{claims.slice(0, 12).map(claim => <div key={claim.id} className="rounded-lg border border-edge/70 p-2.5"><div className="text-xs">{claim.text}</div><div className={`mt-1 text-[11px] ${claim.evidence_links.length ? "text-ok" : "text-warn"}`}>{claim.evidence_links.length ? `${claim.evidence_links.length} 条证据已关联` : "待补证据"}</div></div>)}</div>}</section>
      <section className="rounded-xl border border-edge bg-surface p-4"><h2 className="mb-3 text-sm font-semibold">决策日志</h2>{decisions.length === 0 ? <p className="text-xs text-ink-3">工作流完成后可在此沉淀决策。</p> : <div className="space-y-2">{decisions.slice(0, 12).map(decision => <div key={decision.id} className="rounded-lg border border-edge/70 p-2.5"><div className="text-xs font-medium">{decision.title}</div><div className="mt-1 line-clamp-2 text-[11px] text-ink-3">{decision.rationale || "无理由"}</div></div>)}</div>}</section>
    </div>}
  </div>;
}
