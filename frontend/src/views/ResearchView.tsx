import { useCallback, useEffect, useRef, useState } from "react";
import { ClaimEvidenceMatrixSection } from "@/components/research/ClaimEvidenceMatrixSection";
import { RebuttalMatrixTab } from "@/components/research/RebuttalMatrixTab";
import { ResearchGraphColumns } from "@/components/research/ResearchGraphColumns";
import {
  errText,
  loadLegacyRebuttalComments,
  normalizeRebuttalRow,
  parseSourceAnchor,
  REBUTTAL_STORAGE_KEY,
  type Claim,
  type Decision,
  type Item,
  type Matrix,
  type Overview,
  type RawRebuttalRow,
  type RebuttalComment,
  type SourceRef,
} from "@/components/research/researchTypes";
import { PdfReaderDrawer } from "@/components/sources/PdfReaderDrawer";
import {
  api,
  createResearchDecision,
  createResearchEvidence,
  type ResearchEvidence,
} from "@/lib/api";
import { toast } from "@/stores/toastStore";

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

  const [evidenceAnchor, setEvidenceAnchor] = useState("");
  const [evidenceExcerpt, setEvidenceExcerpt] = useState("");
  const [decisionTitle, setDecisionTitle] = useState("");
  const [decisionRationale, setDecisionRationale] = useState("");

  const [sources, setSources] = useState<SourceRef[]>([]);
  const [readerTarget, setReaderTarget] = useState<{
    sourceId: string;
    sourceName: string;
    page: number;
  } | null>(null);

  const [activeTab, setActiveTab] = useState<"graph" | "rebuttal">("graph");
  const [rebuttals, setRebuttals] = useState<RebuttalComment[]>([]);
  const migratingLegacyRef = useRef(false);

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
    if (legacy.length > 0 && !migratingLegacyRef.current) {
      migratingLegacyRef.current = true;
      try {
        const migrated: RebuttalComment[] = [];
        const failed: RebuttalComment[] = [];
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
            } else {
              failed.push(item);
            }
          } catch {
            failed.push(item);
          }
        }
        if (migrated.length > 0) {
          nextRebuttals = [...migrated, ...nextRebuttals];
        }
        try {
          if (failed.length === 0) {
            localStorage.removeItem(REBUTTAL_STORAGE_KEY);
          } else {
            localStorage.setItem(REBUTTAL_STORAGE_KEY, JSON.stringify(failed));
          }
        } catch {
          /* ignore */
        }
      } finally {
        migratingLegacyRef.current = false;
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

  function openAnchorInReader(anchor: string, sourceId?: string | null) {
    const { base, page } = parseSourceAnchor(anchor);
    const matched =
      (sourceId ? sources.find((s) => s.id === sourceId) : undefined) ??
      sources.find(
        (s) =>
          s.id === base ||
          s.name === base ||
          s.name.toLowerCase() === base.toLowerCase(),
      );
    const resolvedId = matched?.id || sourceId || base;
    if (!resolvedId) return;
    setReaderTarget({
      sourceId: resolvedId,
      sourceName: matched?.name || base || resolvedId,
      page,
    });
  }

  return (
    <div className="mx-auto max-w-6xl p-6">
      <div className="mb-4 flex flex-wrap items-start justify-between gap-4">
        <div>
          <h2 className="text-xl font-semibold">研究工作台</h2>
          <p className="mt-1 text-sm text-ink-2">
            把问题、证据、结论和决策串成可追溯的研究图谱。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <div
            role="tablist"
            aria-label="研究工作台视图"
            className="flex rounded-lg border border-edge bg-canvas p-0.5"
          >
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "graph"}
              onClick={() => setActiveTab("graph")}
              className={`rounded-md px-3 py-1 text-xs font-medium transition-colors ${
                activeTab === "graph"
                  ? "bg-surface text-ink shadow-sm"
                  : "text-ink-3 hover:text-ink"
              }`}
            >
              研究图谱与证据矩阵
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "rebuttal"}
              onClick={() => setActiveTab("rebuttal")}
              className={`rounded-md px-3 py-1 text-xs font-medium transition-colors ${
                activeTab === "rebuttal"
                  ? "bg-surface text-ink shadow-sm"
                  : "text-ink-3 hover:text-ink"
              }`}
            >
              审稿返修矩阵（Rebuttal）
            </button>
          </div>
          <button
            type="button"
            onClick={() =>
              refresh().catch((e: unknown) => {
                toast.error(`刷新失败：${errText(e)}`);
              })
            }
            className="rounded-lg border border-edge px-3 py-1.5 text-xs hover:border-accent/50"
          >
            刷新
          </button>
        </div>
      </div>

      {activeTab === "rebuttal" ? (
        <RebuttalMatrixTab
          rebuttals={rebuttals}
          setRebuttals={setRebuttals}
          claims={claims}
          busy={busy}
          setBusy={setBusy}
        />
      ) : (
        <>
          <div className="mb-6 grid grid-cols-2 gap-3 md:grid-cols-6">
            {[
              ["问题/假设", overview?.counts.research_items ?? 0],
              ["主张", overview?.counts.claims ?? 0],
              ["证据", overview?.counts.evidence ?? 0],
              ["决策", overview?.counts.decisions ?? 0],
              ["运行", overview?.counts.research_runs ?? 0],
              ["待补证据", overview?.uncovered_claims ?? 0],
            ].map(([label, value]) => (
              <div
                key={String(label)}
                className={`rounded-xl border p-3 ${
                  label === "待补证据" && Number(value) > 0
                    ? "border-warn/40 bg-warn/5"
                    : "border-edge bg-surface"
                }`}
              >
                <div className="text-[11px] text-ink-3">{label}</div>
                <div className="mt-1 text-2xl font-semibold">{value}</div>
              </div>
            ))}
          </div>

          <div className="mb-6 grid gap-4 lg:grid-cols-2">
            <section className="rounded-xl border border-edge bg-surface p-4">
              <h2 className="mb-3 text-sm font-semibold">新增研究问题 / 假设</h2>
              <div className="flex gap-2">
                <input
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="例如：数据稀疏时方法是否仍稳健？"
                  className="min-w-0 flex-1 rounded-lg border border-edge bg-canvas px-3 py-2 text-sm outline-none focus:border-accent"
                />
                <button
                  disabled={busy !== null}
                  onClick={() => addItem("question")}
                  className="rounded-lg bg-accent-solid px-3 py-2 text-xs text-on-accent disabled:opacity-50"
                >
                  问题
                </button>
                <button
                  disabled={busy !== null}
                  onClick={() => addItem("hypothesis")}
                  className="rounded-lg border border-edge px-3 py-2 text-xs disabled:opacity-50"
                >
                  假设
                </button>
              </div>
            </section>
            <section className="rounded-xl border border-edge bg-surface p-4">
              <h2 className="mb-3 text-sm font-semibold">记录一个可审计主张</h2>
              <div className="flex gap-2">
                <input
                  value={claimText}
                  onChange={(e) => setClaimText(e.target.value)}
                  placeholder="例如：方法 A 在三个数据集上优于基线"
                  className="min-w-0 flex-1 rounded-lg border border-edge bg-canvas px-3 py-2 text-sm outline-none focus:border-accent"
                />
                <button
                  disabled={busy !== null}
                  onClick={addClaim}
                  className="rounded-lg bg-accent-solid px-3 py-2 text-xs text-on-accent disabled:opacity-50"
                >
                  记录
                </button>
              </div>
            </section>
          </div>

          <div className="mb-6 grid gap-4 lg:grid-cols-2">
            <section data-testid="evidence-form" className="rounded-xl border border-edge bg-surface p-4">
              <h2 className="mb-1 text-sm font-semibold">新增证据</h2>
              <p className="mb-3 text-[11px] text-ink-3">
                登记来源锚点与摘录，之后可在证据矩阵中关联到具体主张。
              </p>
              <div className="space-y-2">
                <input
                  value={evidenceAnchor}
                  onChange={(e) => setEvidenceAnchor(e.target.value)}
                  placeholder="来源锚点，例如 paper.pdf#p3"
                  className="w-full rounded-lg border border-edge bg-canvas px-3 py-2 text-sm outline-none focus:border-accent"
                />
                <textarea
                  value={evidenceExcerpt}
                  onChange={(e) => setEvidenceExcerpt(e.target.value)}
                  rows={2}
                  placeholder="证据摘录（原文片段或分析产物说明）"
                  className="w-full resize-none rounded-lg border border-edge bg-canvas px-3 py-2 text-sm outline-none focus:border-accent"
                />
                <div className="flex justify-end">
                  <button
                    type="button"
                    disabled={busy !== null || (!evidenceAnchor.trim() && !evidenceExcerpt.trim())}
                    onClick={addEvidence}
                    className="rounded-lg bg-accent-solid px-3 py-2 text-xs text-on-accent disabled:opacity-50"
                  >
                    保存证据
                  </button>
                </div>
              </div>
            </section>
            <section data-testid="decision-form" className="rounded-xl border border-edge bg-surface p-4">
              <h2 className="mb-1 text-sm font-semibold">记录决策</h2>
              <p className="mb-3 text-[11px] text-ink-3">
                沉淀方法选择与取舍理由，形成可审计的决策日志。
              </p>
              <div className="space-y-2">
                <input
                  value={decisionTitle}
                  onChange={(e) => setDecisionTitle(e.target.value)}
                  placeholder="决策标题，例如：采用方法 A 作为主实验"
                  className="w-full rounded-lg border border-edge bg-canvas px-3 py-2 text-sm outline-none focus:border-accent"
                />
                <textarea
                  value={decisionRationale}
                  onChange={(e) => setDecisionRationale(e.target.value)}
                  rows={2}
                  placeholder="决策理由（可留空）"
                  className="w-full resize-none rounded-lg border border-edge bg-canvas px-3 py-2 text-sm outline-none focus:border-accent"
                />
                <div className="flex justify-end">
                  <button
                    type="button"
                    disabled={busy !== null || !decisionTitle.trim()}
                    onClick={addDecision}
                    className="rounded-lg bg-accent-solid px-3 py-2 text-xs text-on-accent disabled:opacity-50"
                  >
                    记录决策
                  </button>
                </div>
              </div>
            </section>
          </div>

          <ClaimEvidenceMatrixSection
            matrix={matrix}
            evidenceList={evidenceList}
            busy={busy}
            setBusy={setBusy}
            refresh={refresh}
            onOpenAnchorInReader={openAnchorInReader}
          />

          <ResearchGraphColumns
            items={items}
            evidenceList={evidenceList}
            decisions={decisions}
            setBusy={setBusy}
            refresh={refresh}
            onOpenAnchorInReader={openAnchorInReader}
          />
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
    </div>
  );
}
