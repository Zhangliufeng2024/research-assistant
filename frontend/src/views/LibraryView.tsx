import { useCallback, useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import {
  IconArchive,
  IconBolt,
  IconCoins,
  IconCpu,
  IconFileText,
  IconFolder,
  IconTasks,
} from "@/components/icons";
import { api } from "@/lib/api";
import { toast } from "@/stores/toastStore";
import { ArtifactReviewView } from "./ArtifactReviewView";
import { ChangesView } from "./ChangesView";
import { PapersView } from "./PapersView";
import { ResearchView } from "./ResearchView";
import { SourcesView } from "./SourcesView";

export type LibraryTabKey =
  | "overview"
  | "sources"
  | "papers"
  | "reviews"
  | "changes"
  | "evidence";

type TaskItem = { id: string; query: string; status: string; updated_at: number };
type ApprovalItem = {
  id: string;
  agent_id: string;
  role: string;
  tool_name: string;
  summary: string;
  created_at: number;
};
type ProjectHomeData = {
  project: { id: string; name: string; root: string; instructions: string };
  overview: { counts: Record<string, number>; uncovered_claims: number };
  quality: {
    ready_for_synthesis: boolean;
    failed_runs: number;
    orphan_evidence: number;
    stale_evidence?: number;
    claims: { total: number; supported: number; uncovered: number; conflicted?: number };
  };
  tasks: TaskItem[];
  usage: {
    summary: { cost_usd: number; total_tokens: number; turns: number; runs: number; seconds: number };
  };
};

const TABS: ReadonlyArray<{ key: LibraryTabKey; label: string }> = [
  { key: "overview", label: "项目总览" },
  { key: "sources", label: "参考资料" },
  { key: "papers", label: "成果文库" },
  { key: "reviews", label: "产物审阅" },
  { key: "changes", label: "文件变更" },
  { key: "evidence", label: "证据与主张" },
];


function tabFromPath(
  pathname: string,
  fallbackTab: LibraryTabKey,
): LibraryTabKey {
  if (pathname === "/papers") return "papers";
  if (pathname === "/artifacts") return "reviews";
  if (pathname === "/changes") return "changes";
  if (pathname === "/sources") return "sources";
  if (pathname === "/research") return "evidence";
  if (pathname === "/overview") return "overview";
  return fallbackTab;
}

function LibraryOverviewPanel({
  home,
  error,
  exporting,
  onExport,
  onGoSources,
  onGoEvidence,
}: {
  home: ProjectHomeData | null;
  error: string;
  exporting: boolean;
  onExport: () => void;
  onGoSources: () => void;
  onGoEvidence: () => void;
}) {
  const [approvals, setApprovals] = useState<ApprovalItem[]>([]);
  const [recentProjects, setRecentProjects] = useState<
    Array<{ name: string; root: string; pinned?: boolean }>
  >([]);

  const refreshApprovals = useCallback(
    () =>
      api
        .get<ApprovalItem[]>("/api/approvals")
        .then(setApprovals)
        .catch(() => setApprovals([])),
    [],
  );

  useEffect(() => {
    void refreshApprovals();
  }, [refreshApprovals]);

  const projectRoot = home?.project?.root;
  const projectName = home?.project?.name;
  useEffect(() => {
    try {
      const stored = JSON.parse(localStorage.getItem("ra.recentProjects") || "[]") as Array<{
        name: string;
        root: string;
        pinned?: boolean;
      }>;
      setRecentProjects(stored);
      if (projectRoot && !stored.some((item) => item.root === projectRoot)) {
        const next = [{ name: projectName ?? projectRoot, root: projectRoot }, ...stored].slice(0, 12);
        localStorage.setItem("ra.recentProjects", JSON.stringify(next));
        setRecentProjects(next);
      }
    } catch {
      setRecentProjects([]);
    }
  }, [projectRoot, projectName]);

  async function resolveApproval(id: string, approved: boolean) {
    try {
      await api.post(`/api/approvals/${encodeURIComponent(id)}/resolve`, { approved });
      setApprovals((items) => items.filter((item) => item.id !== id));
    } catch (e) {
      toast.error(`审批处理失败：${e instanceof Error ? e.message : "未知错误"}`);
    }
  }

  async function switchWorkspace(root: string) {
    if (!root) return;
    try {
      await api.post("/api/workspace/root", { path: root });
      window.location.reload();
    } catch (e) {
      toast.error(`切换工作区失败：${e instanceof Error ? e.message : "路径不可用"}`);
    }
  }

  if (!home || !home.project) {
    return (
      <div className="flex h-64 items-center justify-center text-sm text-ink-3">
        {error || "正在加载项目概览…"}
      </div>
    );
  }

  const runningCount = home.tasks.filter((t) =>
    ["queued", "running", "stopping"].includes(t.status),
  ).length;

  return (
    <div className="mx-auto max-w-6xl space-y-6 px-6 py-7">
      {/* 项目头与工作区切换 */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-0">
          <div className="text-[11px] font-semibold uppercase tracking-[0.14em] text-accent">
            Research Workspace
          </div>
          <h2 className="mt-1 text-2xl font-bold tracking-[-0.025em] text-ink">
            {home.project.name}
          </h2>
          <div className="mt-2 inline-flex max-w-full items-center gap-2 rounded-lg border border-edge bg-surface px-2.5 py-1 shadow-2xs">
            <IconFolder className="h-3.5 w-3.5 shrink-0 text-ink-3" />
            <p className="max-w-2xl truncate font-mono text-[12px] text-ink-2" title={home.project.root}>
              {home.project.root}
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <select
            aria-label="最近项目"
            value=""
            onChange={(e) => void switchWorkspace(e.target.value)}
            className="max-w-52 rounded-full border border-edge bg-surface px-3.5 py-1.5 text-xs font-medium text-ink shadow-2xs outline-none transition-colors hover:border-accent/40 focus:border-accent/60"
          >
            <option value="">切换最近项目…</option>
            {recentProjects.map((item) => (
              <option key={item.root} value={item.root}>
                {item.pinned ? "★ " : ""}
                {item.name}
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* 至多 3 个顶部行动卡 */}
      <section className="grid grid-cols-1 gap-4 md:grid-cols-3" data-testid="library-action-cards">
        <Link
          to="/runs"
          className="group rounded-2xl border border-edge bg-surface p-5 shadow-card transition-all duration-150 hover:-translate-y-0.5 hover:border-accent/45"
        >
          <div className="flex items-center justify-between gap-2">
            <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-accent-tint text-accent">
              <IconTasks className="h-[18px] w-[18px]" />
            </span>
            <span className="inline-flex items-center gap-1.5 rounded-full bg-accent-tint px-2.5 py-0.5 text-[11px] font-semibold text-accent">
              {runningCount > 0 && <span className="h-1.5 w-1.5 rounded-full bg-accent" aria-hidden />}
              {runningCount > 0 ? `${runningCount} 运行中` : "任务工作台"}
            </span>
          </div>
          <div className="mt-4 text-[15px] font-semibold tracking-[-0.01em] text-ink transition-colors group-hover:text-accent">
            发起或管理任务
          </div>
          <p className="mt-1.5 text-[12.5px] leading-5 text-ink-2">
            查看流水线阶段进度、预览交付成果或从任意阶段重跑。
          </p>
        </Link>

        <button
          type="button"
          onClick={onGoSources}
          className="group rounded-2xl border border-edge bg-surface p-5 text-left shadow-card transition-all duration-150 hover:-translate-y-0.5 hover:border-accent/45"
        >
          <div className="flex items-center justify-between gap-2">
            <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-surface-2 text-ink-2 transition-colors group-hover:bg-accent-tint group-hover:text-accent">
              <IconFileText className="h-[18px] w-[18px]" />
            </span>
            <span className="rounded-full border border-edge bg-surface-2 px-2.5 py-0.5 font-mono text-[11px] text-ink-2">
              PDF / BibTeX
            </span>
          </div>
          <div className="mt-4 text-[15px] font-semibold tracking-[-0.01em] text-ink transition-colors group-hover:text-accent">
            导入与检索资料
          </div>
          <p className="mt-1.5 text-[12.5px] leading-5 text-ink-2">
            上传文献与数据附件，为研究和引用核验提供可追溯锚点。
          </p>
        </button>

        <button
          type="button"
          disabled={exporting}
          onClick={onExport}
          className="group rounded-2xl border border-edge bg-surface p-5 text-left shadow-card transition-all duration-150 hover:-translate-y-0.5 hover:border-accent/45 disabled:opacity-50"
        >
          <div className="flex items-center justify-between gap-2">
            <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-surface-2 text-ink-2 transition-colors group-hover:bg-accent-tint group-hover:text-accent">
              <IconArchive className="h-[18px] w-[18px]" />
            </span>
            <span className="rounded-full border border-edge bg-surface-2 px-2.5 py-0.5 font-mono text-[11px] text-ink-2">
              .research.zip
            </span>
          </div>
          <div className="mt-4 text-[15px] font-semibold tracking-[-0.01em] text-ink transition-colors group-hover:text-accent">
            导出研究归档包
          </div>
          <p className="mt-1.5 text-[12.5px] leading-5 text-ink-2">
            打包项目清单、资料索引与成果文件用于备份或迁移。
          </p>
        </button>
      </section>

      {/* 综合写作门禁（Readiness Gate） */}
      <section
        data-testid="readiness-gate"
        className={`rounded-2xl border bg-surface p-5 shadow-card ${
          home.quality.ready_for_synthesis
            ? "border-ok/35"
            : "border-warn/35"
        }`}
      >
        <div className="flex flex-wrap items-center gap-4">
          <div
            className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-sm font-bold ${
              home.quality.ready_for_synthesis
                ? "bg-ok/12 text-ok ring-1 ring-ok/25"
                : "bg-warn/12 text-warn ring-1 ring-warn/25"
            }`}
          >
            {home.quality.ready_for_synthesis ? "✓" : "!"}
          </div>
          <div className="min-w-0 flex-1">
            <div className="text-[15px] font-semibold tracking-[-0.01em] text-ink">
              {home.quality.ready_for_synthesis
                ? "证据条件已就绪，可进入综合写作"
                : "当前尚未满足综合写作就绪门禁"}
            </div>
            <p className="mt-1 text-[12.5px] text-ink-2">
              已覆盖主张{" "}
              <span className="font-mono font-semibold text-ink">
                {home.quality.claims.supported}/{home.quality.claims.total}
              </span>{" "}
              · 未覆盖 <span className="font-mono font-medium text-ink">{home.quality.claims.uncovered}</span> · 冲突{" "}
              <span className="font-mono font-medium text-ink">{home.quality.claims.conflicted ?? 0}</span> · 过期证据{" "}
              <span className="font-mono font-medium text-ink">{home.quality.stale_evidence ?? 0}</span> · 失败运行{" "}
              <span className="font-mono font-medium text-ink">{home.quality.failed_runs}</span>
            </p>
          </div>
          <button
            type="button"
            onClick={onGoEvidence}
            className="rounded-xl bg-accent-solid px-4 py-2 text-xs font-semibold text-on-accent shadow-xs transition-all hover:bg-accent-solid-hover active:scale-[0.98]"
          >
            查看证据矩阵 →
          </button>
        </div>
      </section>

      {/* 精简指标与近期活动 */}
      <section className="grid grid-cols-1 gap-4 sm:grid-cols-3">
        <div className="rounded-2xl border border-edge bg-surface p-5 shadow-card">
          <div className="flex items-center justify-between text-[12px] font-medium text-ink-3">
            <span>运行中任务</span>
            <IconBolt className="h-4 w-4 text-ink-3" />
          </div>
          <div className="mt-2 font-mono text-2xl font-semibold tabular-nums text-ink">
            {runningCount}
          </div>
        </div>
        <div className="rounded-2xl border border-edge bg-surface p-5 shadow-card">
          <div className="flex items-center justify-between text-[12px] font-medium text-ink-3">
            <span>累计花费</span>
            <IconCoins className="h-4 w-4 text-ink-3" />
          </div>
          <div className="mt-2 font-mono text-2xl font-semibold tabular-nums text-ink">
            ${home.usage.summary.cost_usd.toFixed(3)}
          </div>
        </div>
        <div className="rounded-2xl border border-edge bg-surface p-5 shadow-card">
          <div className="flex items-center justify-between text-[12px] font-medium text-ink-3">
            <span>总 Tokens</span>
            <IconCpu className="h-4 w-4 text-ink-3" />
          </div>
          <div className="mt-2 font-mono text-2xl font-semibold tabular-nums text-ink">
            {home.usage.summary.total_tokens.toLocaleString()}
          </div>
        </div>
      </section>

      {approvals.length > 0 && (
        <section className="rounded-2xl border border-warn/35 bg-warn/5 p-4">
          <h3 className="text-sm font-semibold text-ink">待人工审批（{approvals.length}）</h3>
          <div className="mt-2.5 grid gap-2 md:grid-cols-2">
            {approvals.map((item) => (
              <div key={item.id} className="rounded-xl border border-edge bg-surface p-3">
                <div className="flex items-center justify-between text-xs font-medium">
                  <span>{item.tool_name}</span>
                  <span className="text-[11px] text-ink-3">{item.role || item.agent_id}</span>
                </div>
                <p className="mt-1 line-clamp-2 text-[12px] text-ink-2">{item.summary}</p>
                <div className="mt-2 flex gap-2">
                  <button
                    type="button"
                    onClick={() => void resolveApproval(item.id, true)}
                    className="rounded-lg bg-accent-solid px-3 py-1 text-[11px] font-medium text-on-accent"
                  >
                    批准
                  </button>
                  <button
                    type="button"
                    onClick={() => void resolveApproval(item.id, false)}
                    className="rounded-lg border border-edge px-3 py-1 text-[11px] text-ink-2"
                  >
                    拒绝
                  </button>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}

/** 统一资料工作面（Phase 5）：4 个清晰标签页统一总览、参考资料、成果与变更、证据与主张。 */
export function LibraryView({
  defaultTab = "overview",
}: {
  defaultTab?: LibraryTabKey;
}) {
  const { pathname } = useLocation();
  const initial = tabFromPath(pathname, defaultTab);
  const [tab, setTab] = useState<LibraryTabKey>(initial);
  const [home, setHome] = useState<ProjectHomeData | null>(null);
  const [homeError, setHomeError] = useState("");
  const [exporting, setExporting] = useState(false);

  useEffect(() => {
    const resolved = tabFromPath(pathname, defaultTab);
    setTab(resolved);
  }, [pathname, defaultTab]);

  useEffect(() => {
    document.title = "研究助手 · 资料";
  }, []);

  useEffect(() => {
    api
      .get<ProjectHomeData>("/api/project/home")
      .then(setHome)
      .catch((e: Error) => setHomeError(e.message));
  }, []);

  const exportProjectPackage = useCallback(async () => {
    if (exporting) return;
    setExporting(true);
    try {
      const baseName = (home?.project?.name || "project").replace(/[\\/]/g, "_");
      await api.download("/api/project/export", `${baseName}.research.zip`);
    } catch (e) {
      toast.error(`导出研究包失败：${e instanceof Error ? e.message : "未知错误"}`);
    } finally {
      setExporting(false);
    }
  }, [exporting, home?.project?.name]);

  return (
    <div className="flex h-full min-h-0 flex-col">
      <header className="sticky top-0 z-10 flex min-h-[52px] shrink-0 flex-wrap items-center justify-between gap-3 border-b border-edge/80 bg-canvas/85 px-6 py-2 backdrop-blur-md group-data-[sidebar-expand=1]/main:pl-14">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-[14px] font-semibold tracking-[-0.015em] text-ink">资料中心</h1>
          <div
            className="flex flex-wrap gap-1"
            role="tablist"
            aria-label="资料中心视图"
          >
            {TABS.map((item) => (
              <button
                key={item.key}
                type="button"
                role="tab"
                aria-selected={tab === item.key}
                onClick={() => setTab(item.key)}
                className={`rounded-lg px-3 py-1.5 text-[13px] font-medium transition-all duration-150 ${
                  tab === item.key
                    ? "bg-accent-tint font-semibold text-accent ring-1 ring-accent/15"
                    : "text-ink-2 hover:bg-surface-2 hover:text-ink"
                }`}
              >
                {item.label}
              </button>
            ))}
          </div>
        </div>

        <div className="flex min-w-0 items-center gap-2" data-testid="library-header-workspace">
          {home?.project?.name && (
            <div className="flex min-w-0 items-center gap-2 rounded-full border border-edge bg-surface px-3 py-1 text-[12px] shadow-2xs">
              <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-accent" aria-hidden />
              <span className="max-w-32 truncate font-medium text-ink" title={home.project.name}>
                {home.project.name}
              </span>
              {home.project.root && (
                <span
                  className="hidden max-w-44 truncate font-mono text-[11px] text-ink-3 md:inline"
                  title={home.project.root}
                >
                  {home.project.root}
                </span>
              )}
            </div>
          )}
          <button
            type="button"
            data-testid="library-header-export"
            disabled={exporting}
            onClick={() => void exportProjectPackage()}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-xl border border-edge bg-surface px-3 py-1.5 text-[12px] font-medium text-ink transition-colors hover:border-accent/50 hover:text-accent disabled:opacity-50"
          >
            <span>{exporting ? "导出中…" : "导出 .research.zip"}</span>
          </button>
        </div>
      </header>

      <div className="min-h-0 flex-1 overflow-y-auto">
        {tab === "overview" && (
          <LibraryOverviewPanel
            home={home}
            error={homeError}
            exporting={exporting}
            onExport={() => void exportProjectPackage()}
            onGoSources={() => setTab("sources")}
            onGoEvidence={() => setTab("evidence")}
          />
        )}
        {tab === "sources" && <SourcesView />}
        {tab === "papers" && <PapersView />}
        {tab === "reviews" && <ArtifactReviewView />}
        {tab === "changes" && <ChangesView />}
        {tab === "evidence" && <ResearchView />}
      </div>
    </div>
  );
}
