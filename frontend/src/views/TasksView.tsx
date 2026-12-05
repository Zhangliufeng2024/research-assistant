import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { useShallow } from "zustand/react/shallow";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { Markdown } from "@/components/Markdown";
import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { ArtifactsPanel } from "@/components/chat/ArtifactsPanel";
import { BudgetBar } from "@/components/chat/BudgetBar";
import { FilePreviewModal } from "@/components/chat/FilePreviewModal";
import { DynamicWorkflowPanel } from "@/components/tasks/DynamicWorkflowPanel";
import { reduceDynamicWorkflow } from "@/lib/dynamicWorkflow";
import { StageRerunModal } from "@/components/tasks/StageRerunModal";
import { StageStepper } from "@/components/tasks/StageStepper";
import { SourceSessionLink } from "@/components/tasks/taskPieces";
import { useAuthedBlobUrl } from "@/hooks/useAuthedBlobUrl";
import { useEscapeStack } from "@/hooks/useEscapeStack";
import { api } from "@/lib/api";
import { resolveTaskDockRoot } from "@/lib/artifacts";
import { formatRelative, sessionTitle } from "@/lib/format";
import {
  derivePipelineStages,
  isCompleteStatus,
  RUN_STATUS_LABEL,
  STAGE_LABEL,
} from "@/lib/protocolTask";
import { gateReason, type TaskGateCtx } from "@/lib/taskGate";
import type {
  ActivityEntry,
  PaperDetail,
  PipelineStageKey,
  RunEventRecord,
} from "@/lib/types";
import {
  useTaskStore,
  type DurableTask,
  type RunSummary,
} from "@/stores/taskStore";
import { toast } from "@/stores/toastStore";
import { useUiStore } from "@/stores/uiStore";

type StatusFilter = "all" | "active" | "done" | "failed";
type LogSeverityFilter = "all" | "stage" | "ok" | "warn_err";
type LogStageFilter = "all" | PipelineStageKey;

interface SelectionState {
  runName: string | null;
  taskId: string | null;
}

interface ParsedPlan {
  sections: string[];
  figures: Array<{ name: string; filename?: string }>;
}

interface SchedulerJob {
  id: string;
  workflow_id: string;
  status: string;
  attempts?: number;
  max_attempts?: number;
  last_error?: string | null;
  created_at?: number;
  task_id?: string | null;
  payload?: { query?: string } | null;
}

interface NormalizedGateItem {
  key: string;
  label: string;
  passed: boolean;
  severity: string;
  failures: string[];
  details?: Record<string, unknown>;
}

interface NormalizedGatesReport {
  passed: boolean;
  revisionRound: number;
  results: NormalizedGateItem[];
}

function canonicalGateKey(rawName: string): string {
  const s = rawName.trim().toLowerCase();
  if (s === "citation" || s === "citations") return "citation";
  if (s === "doc" || s === "document") return "doc";
  if (s === "figure" || s === "figures") return "figure";
  return s || rawName;
}

function gateDisplayLabel(key: string): string {
  if (key === "citation") return "citation · 引文核验";
  if (key === "doc") return "doc · 文档规范";
  if (key === "figure") return "figure · 图表质量";
  return key;
}

function normalizeGateEntry(rawName: string, entry: Record<string, unknown>): NormalizedGateItem {
  const key = canonicalGateKey(rawName);
  const failures = Array.isArray(entry.failures)
    ? entry.failures.filter((f): f is string => typeof f === "string" && f.trim().length > 0)
    : [];
  const details =
    entry.details && typeof entry.details === "object" && !Array.isArray(entry.details)
      ? (entry.details as Record<string, unknown>)
      : undefined;
  return {
    key,
    label: gateDisplayLabel(key),
    passed: Boolean(entry.passed),
    severity: typeof entry.severity === "string" ? entry.severity : "blocking",
    failures,
    details,
  };
}

function normalizeGatesReport(raw: unknown): NormalizedGatesReport | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const obj = raw as Record<string, unknown>;
  const results: NormalizedGateItem[] = [];

  if (Array.isArray(obj.results)) {
    for (const item of obj.results) {
      if (!item || typeof item !== "object" || Array.isArray(item)) continue;
      const rec = item as Record<string, unknown>;
      const rawName = typeof rec.name === "string" ? rec.name.trim() : "";
      if (!rawName) continue;
      results.push(normalizeGateEntry(rawName, rec));
    }
  } else {
    const gateMap =
      obj.gates && typeof obj.gates === "object" && !Array.isArray(obj.gates)
        ? (obj.gates as Record<string, unknown>)
        : obj;
    for (const [k, v] of Object.entries(gateMap)) {
      if (!/^(citations?|doc|document|figures?|latex)$/i.test(k)) continue;
      if (!v || typeof v !== "object" || Array.isArray(v)) continue;
      results.push(normalizeGateEntry(k, v as Record<string, unknown>));
    }
  }

  if (results.length === 0) return null;
  const passed =
    typeof obj.passed === "boolean"
      ? obj.passed
      : results.every((r) => r.passed || r.severity !== "blocking");
  const revisionRound = typeof obj.revision_round === "number" ? obj.revision_round : 0;
  return { passed, revisionRound, results };
}

function sanitizeSectionToken(raw: string): string {
  return raw.replace(/[^\p{L}\p{N}_.\-]/gu, "_");
}

function looseSectionToken(raw: string): string {
  return raw
    .trim()
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, "_")
    .replace(/^_+|_+$/g, "");
}

export function extractCitationBlameTargets(
  report: NormalizedGatesReport | null,
  availableSubTargets: Array<{ target: string; kind: string }>,
): string[] | null {
  if (!report) return null;
  const citationGate = report.results.find((g) => g.key === "citation" && !g.passed);
  if (!citationGate?.details) return null;
  const blameRouting = citationGate.details.blame_routing;
  if (!blameRouting || typeof blameRouting !== "object" || Array.isArray(blameRouting)) {
    return null;
  }
  const sectionTargets = availableSubTargets
    .filter((s) => s.kind === "section")
    .map((s) => s.target);
  const targets = new Set<string>();
  for (const files of Object.values(blameRouting as Record<string, unknown>)) {
    if (!Array.isArray(files)) continue;
    for (const f of files) {
      if (typeof f !== "string") continue;
      const base = f.trim().split(/[\\/]/).pop() ?? "";
      const m = /^bib_(.+)\.bib$/i.exec(base);
      if (!m?.[1]) continue;
      const rawSection = m[1].trim();
      if (!rawSection) continue;
      const candidate = `research_${rawSection}`;
      if (sectionTargets.length === 0) {
        targets.add(candidate);
        continue;
      }
      const rawSanitized = sanitizeSectionToken(rawSection);
      const rawLoose = looseSectionToken(rawSection);
      const matched =
        sectionTargets.find((t) => t === candidate) ??
        sectionTargets.find(
          (t) => sanitizeSectionToken(t.replace(/^research_/, "")) === rawSanitized,
        ) ??
        sectionTargets.find(
          (t) => looseSectionToken(t.replace(/^research_/, "")) === rawLoose,
        );
      if (matched) {
        targets.add(matched);
      }
    }
  }
  return targets.size > 0 ? Array.from(targets) : null;
}

function summarizeCitationVerification(md: string): string {
  const lines = md
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l && !l.startsWith("#") && !/^[-|:=]+$/.test(l));
  if (lines.length === 0) return "";
  const first = lines[0]!;
  return first.length > 100 ? `${first.slice(0, 100)}…` : first;
}

const RUN_BADGE: Record<string, string> = {
  queued: "bg-surface-2 text-ink-3",
  running: "bg-warn/10 text-warn",
  stopping: "bg-warn/10 text-warn",
  complete: "bg-ok/10 text-ok",
  failed: "bg-danger/10 text-danger",
  cancelled: "bg-surface-2 text-ink-3",
  interrupted: "bg-warn/10 text-warn",
  legacy: "bg-surface-2 text-ink-3",
};

const KIND_COLOR: Record<string, string> = {
  ok: "text-ok",
  err: "text-danger",
  warn: "text-warn",
  info: "text-ink-2",
  stage: "text-accent font-medium",
  log: "text-ink-2",
  text: "text-ink",
};

function runNameFromOutputDir(outputDir: string | null | undefined): string | null {
  if (!outputDir) return null;
  const norm = outputDir.trim().replace(/\\/g, "/").replace(/\/+$/, "");
  const last = norm.split("/").pop();
  return last || null;
}

function classifyEventStage(kind: string): PipelineStageKey | undefined {
  if (kind.includes("plan")) return "plan";
  if (kind.includes("research") || kind.includes("figure")) return "research_figures";
  if (kind.includes("assemble") || kind.includes("writing")) return "assemble";
  if (kind.includes("gate") || kind.includes("review") || kind.includes("revision")) return "gates";
  if (kind.includes("finalize") || kind.includes("compilation")) return "finalize";
  return undefined;
}

function classifyActivityStage(entry: ActivityEntry): PipelineStageKey | undefined {
  const txt = entry.text.toLowerCase();
  if (/规划|planning|\bplan\b/.test(txt)) return "plan";
  if (/研究|调研|图表|figure|research/.test(txt)) return "research_figures";
  if (/组装|写作|writing|assemble/.test(txt)) return "assemble";
  if (/门控|质量门|修订|gates|review|revision/.test(txt)) return "gates";
  if (/定稿|编译|finalize|compilation|完成/.test(txt)) return "finalize";
  return undefined;
}

function mapRunEventsToActivity(events: RunEventRecord[]): Array<ActivityEntry & { stage?: PipelineStageKey }> {
  return events.map((ev) => {
    const t = typeof ev.ts === "number" ? ev.ts * 1000 : Date.now();
    const kind = String(ev.kind || "event");
    const data = ev.data || {};
    const stage = classifyEventStage(kind);
    if (kind === "stage_invalidated") {
      return {
        t,
        kind: "warn",
        text: `↻ 从阶段「${String(data.start_from_stage || "")}」重跑（已清理 ${Array.isArray(data.removed_keys) ? data.removed_keys.length : 0} 项下游缓存）`,
        stage: classifyEventStage(String(data.start_from_stage || "")),
      };
    }
    if (kind.startsWith("stage_")) {
      const dur = typeof data.duration_seconds === "number" ? ` · ${data.duration_seconds.toFixed(1)}s` : "";
      const tok = typeof data.tokens === "number" ? ` · ${data.tokens} tok` : "";
      const stopReason = data.stop_reason ? ` (${String(data.stop_reason)})` : "";
      const isErr = data.stop_reason === "error";
      return {
        t,
        kind: isErr ? "err" : "stage",
        text: `${kind.replace(/^stage_/, "")}${stopReason}${dur}${tok}`,
        stage,
      };
    }
    const msg =
      typeof data.message === "string"
        ? data.message
        : typeof data.error === "string"
          ? data.error
          : JSON.stringify(data);
    return {
      t,
      kind: /error|fail/i.test(kind) ? "err" : /warn/i.test(kind) ? "warn" : "log",
      text: `${kind}: ${msg.slice(0, 220)}`,
      stage,
    };
  });
}

/* ---------- 鉴权图表缩略卡 ---------- */

function FigureCard({
  dockRoot,
  relPath,
  canRerun,
  showRerun = true,
  onPreview,
  onRerunFigure,
}: {
  dockRoot: string;
  relPath: string;
  canRerun: boolean;
  showRerun?: boolean;
  onPreview: (fullPath: string) => void;
  onRerunFigure: (fileName: string) => void;
}) {
  const fullPath = `${dockRoot.replace(/\/+$/, "")}/${relPath.replace(/^\/+/, "")}`;
  const fileName = relPath.split(/[\\/]/).pop() || relPath;
  const isImg = /\.(png|jpe?g|gif|webp)$/i.test(relPath);
  const url = isImg ? `/api/workspace/file?path=${encodeURIComponent(fullPath)}` : null;
  const blob = useAuthedBlobUrl(url);

  return (
    <div className="group flex flex-col overflow-hidden rounded-xl border border-edge bg-surface transition-shadow hover:shadow-card">
      <button
        type="button"
        onClick={() => onPreview(fullPath)}
        className="flex h-36 w-full items-center justify-center overflow-hidden bg-canvas p-2"
        title={`点击预览 ${fileName}`}
      >
        {isImg && blob.resolvedUrl ? (
          <img
            src={blob.resolvedUrl}
            alt={fileName}
            className="max-h-full max-w-full rounded object-contain transition-transform group-hover:scale-[1.02]"
          />
        ) : (
          <span className="font-mono text-[11px] text-ink-3">
            {blob.loading ? "加载图表…" : fileName}
          </span>
        )}
      </button>
      <div className="flex items-center gap-1.5 border-t border-edge/60 px-2.5 py-1.5">
        <span className="min-w-0 flex-1 truncate font-mono text-[11px] text-ink-2" title={fileName}>
          {fileName}
        </span>
        {showRerun && (
          <button
            type="button"
            disabled={!canRerun}
            onClick={() => onRerunFigure(fileName)}
            title={canRerun ? `仅重制图表「${fileName}」` : "运行中暂不可重跑"}
            className="shrink-0 rounded border border-edge px-1.5 py-0.5 text-[11px] text-ink-2 transition-colors hover:border-accent/50 hover:text-accent disabled:cursor-not-allowed disabled:opacity-45"
          >
            重制
          </button>
        )}
      </div>
    </div>
  );
}

/* ---------- 折叠后台任务队列抽屉 ---------- */

function SchedulerQueueDrawer({
  open,
  onToggle,
  jobs,
  retryingJobId,
  onRetry,
}: {
  open: boolean;
  onToggle: () => void;
  jobs: SchedulerJob[];
  retryingJobId: string | null;
  onRetry: (jobId: string) => void;
}) {
  const queuedCount = jobs.filter((j) => j.status === "queued").length;
  const runningCount = jobs.filter((j) => j.status === "running").length;
  const failedCount = jobs.filter((j) => j.status === "failed").length;

  return (
    <section
      data-testid="scheduler-queue-drawer"
      className="shrink-0 border-t border-edge bg-surface"
    >
      <div className="flex flex-wrap items-center gap-2 px-5 py-2">
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          className="flex items-center gap-1.5 text-[12px] font-semibold text-ink hover:text-accent"
        >
          <svg
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.75"
            strokeLinecap="round"
            strokeLinejoin="round"
            className={`h-3.5 w-3.5 transition-transform ${open ? "rotate-180" : ""}`}
            aria-hidden
          >
            <path d="m18 15-6-6-6 6" />
          </svg>
          <span>后台任务队列 ({jobs.length})</span>
        </button>

        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          <span className="rounded-md bg-surface-2 px-2 py-0.5 text-ink-2">
            排队 {queuedCount}
          </span>
          <span
            className={`rounded-md px-2 py-0.5 ${
              runningCount > 0 ? "bg-warn/10 font-medium text-warn" : "bg-surface-2 text-ink-2"
            }`}
          >
            运行 {runningCount}
          </span>
          <span
            className={`rounded-md px-2 py-0.5 ${
              failedCount > 0 ? "bg-danger/10 font-medium text-danger" : "bg-surface-2 text-ink-2"
            }`}
          >
            失败 {failedCount}
          </span>
        </div>
      </div>

      {open && (
        <div className="max-h-56 space-y-2 overflow-y-auto border-t border-edge/60 bg-canvas px-5 py-3">
          {jobs.length === 0 ? (
            <div className="py-3 text-center text-xs text-ink-3">暂无后台队列任务</div>
          ) : (
            jobs.map((job) => {
              const querySnippet = job.payload?.query?.trim();
              const isFailed = job.status === "failed";
              return (
                <div
                  key={job.id}
                  className="rounded-xl border border-edge bg-surface px-3 py-2 text-[12px]"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-[11px] font-semibold text-ink">
                      {job.workflow_id}
                    </span>
                    <span
                      className={`rounded-md px-1.5 py-0.5 text-[11px] font-medium ${
                        RUN_BADGE[job.status] || "bg-surface-2 text-ink-2"
                      }`}
                    >
                      {RUN_STATUS_LABEL[job.status] || job.status}
                    </span>
                    {querySnippet && (
                      <span className="min-w-0 flex-1 truncate text-[11px] text-ink-2" title={querySnippet}>
                        {querySnippet}
                      </span>
                    )}
                    {isFailed && (
                      <button
                        type="button"
                        disabled={retryingJobId === job.id}
                        onClick={() => onRetry(job.id)}
                        className="ml-auto shrink-0 rounded-lg border border-danger/40 bg-danger/10 px-2.5 py-0.5 text-[11px] font-medium text-danger transition-colors hover:bg-danger/20 disabled:opacity-50"
                      >
                        {retryingJobId === job.id ? "重试中…" : "重试"}
                      </button>
                    )}
                  </div>
                  {job.last_error && (
                    <div className="mt-1 break-words text-[11px] text-danger">
                      {job.last_error}
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>
      )}
    </section>
  );
}

/* ---------- 折叠日志抽屉 ---------- */

function LogDrawer({
  open,
  onToggle,
  entries,
}: {
  open: boolean;
  onToggle: () => void;
  entries: Array<ActivityEntry & { stage?: PipelineStageKey }>;
}) {
  const [severity, setSeverity] = useState<LogSeverityFilter>("all");
  const [stageFilter, setStageFilter] = useState<LogStageFilter>("all");
  const ref = useRef<HTMLDivElement>(null);

  const filtered = useMemo(() => {
    return entries.filter((item) => {
      if (severity === "stage" && item.kind !== "stage") return false;
      if (severity === "ok" && item.kind !== "ok") return false;
      if (severity === "warn_err" && item.kind !== "warn" && item.kind !== "err") return false;
      if (stageFilter !== "all") {
        const st = item.stage ?? classifyActivityStage(item);
        if (st !== stageFilter) return false;
      }
      return true;
    });
  }, [entries, severity, stageFilter]);

  useEffect(() => {
    if (open && ref.current) {
      ref.current.scrollTop = ref.current.scrollHeight;
    }
  }, [open, filtered.length]);

  const latest = entries[entries.length - 1];

  return (
    <section
      data-testid="log-drawer"
      className="shrink-0 border-t border-edge bg-surface"
    >
      <div className="flex flex-wrap items-center gap-2 px-5 py-2">
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          className="flex items-center gap-1.5 text-[12px] font-semibold text-ink hover:text-accent"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75"
            strokeLinecap="round" strokeLinejoin="round"
            className={`h-3.5 w-3.5 transition-transform ${open ? "rotate-180" : ""}`} aria-hidden>
            <path d="m18 15-6-6-6 6" />
          </svg>
          <span>执行日志 ({entries.length})</span>
        </button>

        {!open && latest && (
          <span className="min-w-0 flex-1 truncate font-mono text-[11px] text-ink-3">
            {latest.text}
          </span>
        )}

        {open && (
          <div className="ml-auto flex flex-wrap items-center gap-1.5">
            {(
              [
                ["all", "全部"],
                ["stage", "阶段"],
                ["ok", "成功"],
                ["warn_err", "警告/错误"],
              ] as const
            ).map(([k, label]) => (
              <button
                key={k}
                type="button"
                onClick={() => setSeverity(k)}
                className={`rounded-md px-2 py-0.5 text-[11px] transition-colors ${
                  severity === k
                    ? "bg-accent-tint font-medium text-accent-hover dark:text-accent"
                    : "text-ink-3 hover:bg-surface-2 hover:text-ink"
                }`}
              >
                {label}
              </button>
            ))}

            <select
              aria-label="按阶段筛选日志"
              value={stageFilter}
              onChange={(e) => setStageFilter(e.target.value as LogStageFilter)}
              className="rounded-lg border border-edge bg-canvas px-2 py-0.5 text-[11px] text-ink-2 outline-none focus:border-accent/60"
            >
              <option value="all">全部阶段</option>
              {(Object.keys(STAGE_LABEL) as PipelineStageKey[]).map((k) => (
                <option key={k} value={k}>
                  {STAGE_LABEL[k]}
                </option>
              ))}
            </select>
          </div>
        )}
      </div>

      {open && (
        <div
          ref={ref}
          className="max-h-56 space-y-1 overflow-y-auto border-t border-edge/60 bg-canvas px-5 py-3 font-mono text-[12px] leading-5"
        >
          {filtered.length === 0 ? (
            <div className="py-4 text-center font-sans text-xs text-ink-3">
              当前筛选条件下暂无日志记录
            </div>
          ) : (
            filtered.map((a, i) => (
              <div key={`${a.t}-${i}`}>
                {a.kind === "text" ? (
                  <details className="rounded-lg border border-edge/60 px-2 py-1">
                    <summary className="cursor-pointer select-none text-ink-2">
                      ▸ 模型输出片段
                    </summary>
                    <pre className="mt-1 max-h-36 overflow-auto whitespace-pre-wrap text-[11px] text-ink">
                      {a.content}
                    </pre>
                  </details>
                ) : (
                  <span className={KIND_COLOR[a.kind] || "text-ink-2"}>
                    {a.kind === "stage" ? "" : "· "}
                    {a.text}
                  </span>
                )}
              </div>
            ))
          )}
        </div>
      )}
    </section>
  );
}

/* ---------- 主视图（Master-Detail 交付物优先） ---------- */

export function TasksView() {
  const {
    conn,
    reconnectGaveUp,
    task,
    runs,
    runsLoading,
    start,
    resume,
    respondApproval,
    steer,
    stop,
    refreshRuns,
    durableTasks,
    refreshDurableTasks,
    workflows,
    workflowsLoading,
    refreshWorkflows,
    observe,
    restart,
    reconnectNow,
  } = useTaskStore(
    useShallow((s) => ({
      conn: s.conn,
      reconnectGaveUp: s.reconnectGaveUp,
      task: s.task,
      runs: s.runs,
      runsLoading: s.runsLoading,
      start: s.start,
      resume: s.resume,
      respondApproval: s.respondApproval,
      steer: s.steer,
      stop: s.stop,
      refreshRuns: s.refreshRuns,
      durableTasks: s.durableTasks,
      refreshDurableTasks: s.refreshDurableTasks,
      workflows: s.workflows,
      workflowsLoading: s.workflowsLoading,
      refreshWorkflows: s.refreshWorkflows,
      observe: s.observe,
      restart: s.restart,
      reconnectNow: s.reconnectNow,
    })),
  );

  const [query, setQuery] = useState("");
  const [multiAgent, setMultiAgent] = useState(true);
  const [workflowId, setWorkflowId] = useState("paper");
  const [maxCost, setMaxCost] = useState("");
  const [steerText, setSteerText] = useState("");
  const [notice, setNotice] = useState("");
  const [composerOpen, setComposerOpen] = useState(false);
  const [listFilter, setListFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [mobileListOpen, setMobileListOpen] = useState(false);
  const [logsOpen, setLogsOpen] = useState(false);
  const [queueOpen, setQueueOpen] = useState(false);
  const [previewPath, setPreviewPath] = useState<string | null>(null);

  const [confirmStop, setConfirmStop] = useState(false);
  const [stopBusy, setStopBusy] = useState(false);

  const [selection, setSelection] = useState<SelectionState>({
    runName: null,
    taskId: null,
  });

  const [paperDetail, setPaperDetail] = useState<PaperDetail | null>(null);
  const [paperLoading, setPaperLoading] = useState(false);
  const [runEvents, setRunEvents] = useState<RunEventRecord[]>([]);
  const [taskEvents, setTaskEvents] = useState<RunEventRecord[]>([]);
  const [planData, setPlanData] = useState<ParsedPlan | null>(null);
  const [gatesReport, setGatesReport] = useState<NormalizedGatesReport | null>(null);
  const [citationReport, setCitationReport] = useState<string | null>(null);
  const [schedulerJobs, setSchedulerJobs] = useState<SchedulerJob[]>([]);
  const [retryingJobId, setRetryingJobId] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const schedulerInFlightRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const [rerunModal, setRerunModal] = useState<{
    open: boolean;
    stage: PipelineStageKey | null;
    targets: string[] | null;
  }>({ open: false, stage: null, targets: null });

  const inspectorOpen = useUiStore((s) => s.inspectorOpen);
  const inspectorDrawerOpen = useUiStore((s) => s.inspectorDrawerOpen);
  const wideLayout = useUiStore((s) => s.wideLayout);
  const dockCollapsed = !inspectorOpen;
  const dockVisible = wideLayout ? inspectorOpen : inspectorDrawerOpen;
  const toggleDock = useCallback(() => {
    const ui = useUiStore.getState();
    if (ui.wideLayout) {
      ui.toggleInspector();
    } else {
      ui.setInspectorDrawerOpen(!ui.inspectorDrawerOpen);
    }
  }, []);

  useEscapeStack(mobileListOpen, () => setMobileListOpen(false));
  useEscapeStack(inspectorDrawerOpen, () => useUiStore.getState().setInspectorDrawerOpen(false));

  const running = task.phase === "running";

  const fetchSchedulerJobs = useCallback(async () => {
    if (schedulerInFlightRef.current) return;
    schedulerInFlightRef.current = true;
    try {
      const res = await api.get<SchedulerJob[]>("/api/scheduler/jobs");
      if (!mountedRef.current) return;
      setSchedulerJobs(Array.isArray(res) ? res : []);
    } catch {
      /* 后台队列查询失败或未在测试中 mock 时静默忽略 */
    } finally {
      schedulerInFlightRef.current = false;
    }
  }, []);

  // 初始加载
  useEffect(() => {
    document.title = "研究助手 · 任务";
    refreshRuns().catch(() => {});
    refreshDurableTasks().catch(() => {});
    refreshWorkflows().catch(() => {});
    void fetchSchedulerJobs();
  }, [refreshRuns, refreshDurableTasks, refreshWorkflows, fetchSchedulerJobs]);

  // 展开后台任务队列时，每 5s 轮询一次（带 hidden 与 in-flight 守卫）
  useEffect(() => {
    if (!queueOpen) return;
    void fetchSchedulerJobs();
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      void fetchSchedulerJobs();
    }, 5000);
    return () => window.clearInterval(timer);
  }, [queueOpen, fetchSchedulerJobs]);

  useEffect(() => {
    if (workflows.length > 0 && !workflows.some((item) => item.id === workflowId)) {
      setWorkflowId(workflows[0].id);
    }
  }, [workflows, workflowId]);

  const [dockRefreshKey, setDockRefreshKey] = useState(0);
  const prevPhaseRef = useRef(task.phase);
  useEffect(() => {
    if (prevPhaseRef.current === "running" && task.phase !== "running") {
      setDockRefreshKey((k) => k + 1);
      refreshRuns().catch(() => {});
      refreshDurableTasks().catch(() => {});
    }
    prevPhaseRef.current = task.phase;
  }, [task.phase, refreshRuns, refreshDurableTasks]);

  // 当前 liveTask 关联的持久化任务
  const liveDurableTask = useMemo(
    () =>
      durableTasks.find((t) => t.id === task.taskId) ??
      durableTasks.find((t) => t.status === "running" || t.status === "stopping" || t.status === "queued") ??
      null,
    [durableTasks, task.taskId],
  );

  // 初始化或跟踪默认选中项：若 liveTask 正在运行或刚切换到新 taskId，自动同步选区并刷新持久化列表
  const prevLiveTaskIdRef = useRef<string | null>(null);
  useEffect(() => {
    if (task.taskId && task.taskId !== prevLiveTaskIdRef.current) {
      prevLiveTaskIdRef.current = task.taskId;
      const matched = durableTasks.find((t) => t.id === task.taskId);
      const rn = runNameFromOutputDir(matched?.output_dir) ?? task.resumeRun ?? null;
      setSelection({ taskId: task.taskId, runName: rn });
      refreshDurableTasks().catch(() => {});
    } else if (!task.taskId) {
      prevLiveTaskIdRef.current = null;
    }
  }, [task.taskId, task.resumeRun, durableTasks, refreshDurableTasks]);

  useEffect(() => {
    setSelection((cur) => {
      if (cur.runName && runs.some((r) => r.name === cur.runName)) return cur;
      if (cur.taskId && durableTasks.some((t) => t.id === cur.taskId)) {
        const matched = durableTasks.find((t) => t.id === cur.taskId);
        const nextRun = runNameFromOutputDir(matched?.output_dir);
        if (!cur.runName && nextRun) {
          return { taskId: cur.taskId, runName: nextRun };
        }
        return cur;
      }
      if (cur.taskId && cur.taskId === task.taskId) {
        return cur;
      }
      if (liveDurableTask) {
        return {
          taskId: liveDurableTask.id,
          runName: runNameFromOutputDir(liveDurableTask.output_dir),
        };
      }
      if (runs[0]) {
        const matchedTask = durableTasks.find(
          (t) => runNameFromOutputDir(t.output_dir) === runs[0]!.name,
        );
        return { runName: runs[0]!.name, taskId: matchedTask?.id ?? null };
      }
      if (durableTasks[0]) {
        return {
          taskId: durableTasks[0].id,
          runName: runNameFromOutputDir(durableTasks[0].output_dir),
        };
      }
      return cur;
    });
  }, [runs, durableTasks, liveDurableTask, task.taskId]);

  const selectedRunSummary = useMemo(
    () => (selection.runName ? runs.find((r) => r.name === selection.runName) ?? null : null),
    [runs, selection.runName],
  );
  const selectedDurableTask = useMemo(() => {
    if (selection.taskId) {
      const byId = durableTasks.find((t) => t.id === selection.taskId);
      if (byId) return byId;
    }
    if (selection.runName) {
      return durableTasks.find((t) => runNameFromOutputDir(t.output_dir) === selection.runName) ?? null;
    }
    return null;
  }, [durableTasks, selection.taskId, selection.runName]);

  const effectiveRunName =
    selection.runName ?? runNameFromOutputDir(selectedDurableTask?.output_dir) ?? null;
  const effectiveTaskId = selection.taskId ?? selectedDurableTask?.id ?? null;

  const isLiveSelected = Boolean(
    task.phase !== "idle" &&
      ((task.taskId && effectiveTaskId && task.taskId === effectiveTaskId) ||
        (task.resumeRun && effectiveRunName && task.resumeRun === effectiveRunName) ||
        (!effectiveTaskId && !effectiveRunName)),
  );

  const dockRoot = resolveTaskDockRoot(selectedDurableTask?.output_dir, effectiveRunName);

  // 切换选中运行/任务时，完整拉取论文交付物、stage events 与 plan.json
  useEffect(() => {
    let alive = true;
    if (!effectiveRunName) {
      setPaperDetail(null);
      setRunEvents([]);
      setPlanData(null);
      return;
    }
    setPaperLoading(true);
    Promise.allSettled([
      api.get<PaperDetail>(`/api/papers/${encodeURIComponent(effectiveRunName)}`),
      api.get<{ total: number; events: RunEventRecord[] }>(
        `/api/runs/${encodeURIComponent(effectiveRunName)}/events?tail=500`,
      ),
    ])
      .then(([pRes, eRes]) => {
        if (!alive) return;
        setPaperDetail(pRes.status === "fulfilled" ? pRes.value : null);
        setRunEvents(eRes.status === "fulfilled" && Array.isArray(eRes.value.events) ? eRes.value.events : []);
      })
      .finally(() => {
        if (alive) setPaperLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [effectiveRunName, dockRefreshKey]);

  useEffect(() => {
    let alive = true;
    if (!dockRoot) {
      setPlanData(null);
      return;
    }
    api
      .get<{ kind?: string; content?: string }>(
        `/api/workspace/file?path=${encodeURIComponent(`${dockRoot}/plan.json`)}`,
      )
      .then((res) => {
        if (!alive || !res?.content) return;
        const parsed = JSON.parse(res.content) as {
          sections?: Array<{ name?: string } | string>;
          figures?: Array<{ name?: string; filename?: string }>;
        };
        const sections = (parsed.sections ?? [])
          .map((s) => (typeof s === "string" ? s : s.name || ""))
          .filter(Boolean);
        const figures = (parsed.figures ?? [])
          .map((f) => ({ name: f.name || f.filename || "", filename: f.filename }))
          .filter((f) => f.name);
        setPlanData({ sections, figures });
      })
      .catch(() => {
        if (alive) setPlanData(null);
      });
    return () => {
      alive = false;
    };
  }, [dockRoot, dockRefreshKey]);

  useEffect(() => {
    let alive = true;
    if (!effectiveTaskId || isLiveSelected) {
      setTaskEvents([]);
      return;
    }
    api
      .get<{ events?: RunEventRecord[] }>(
        `/api/tasks/${encodeURIComponent(effectiveTaskId)}/events?after=0&limit=300`,
      )
      .then((res) => {
        if (alive) setTaskEvents(Array.isArray(res.events) ? res.events : []);
      })
      .catch(() => {
        if (alive) setTaskEvents([]);
      });
    return () => {
      alive = false;
    };
  }, [effectiveTaskId, isLiveSelected]);

  // 选区辅助函数
  function selectRun(r: RunSummary) {
    const matchedTask = durableTasks.find(
      (t) => runNameFromOutputDir(t.output_dir) === r.name,
    );
    setSelection({ runName: r.name, taskId: matchedTask?.id ?? null });
    setMobileListOpen(false);
  }

  function selectDurableTask(t: DurableTask) {
    setSelection({
      taskId: t.id,
      runName: runNameFromOutputDir(t.output_dir),
    });
    setMobileListOpen(false);
  }

  // 左侧筛选
  const qLower = listFilter.trim().toLowerCase();
  const matchesFilter = (title: string, status: string) => {
    if (qLower && !title.toLowerCase().includes(qLower)) return false;
    if (statusFilter === "active") return ["queued", "running", "stopping"].includes(status);
    if (statusFilter === "done") return isCompleteStatus(status);
    if (statusFilter === "failed") return ["failed", "interrupted", "cancelled"].includes(status);
    return true;
  };

  const bgRunning = durableTasks.filter(
    (t) => ["queued", "running", "stopping"].includes(t.status) && matchesFilter(t.query, t.status),
  );
  const recoverable = durableTasks.filter(
    (t) => ["interrupted", "failed", "cancelled"].includes(t.status) && matchesFilter(t.query, t.status),
  );
  const filteredRuns = runs.filter((r) => {
    const title = r.paper?.title || r.query || r.name;
    return matchesFilter(title, r.status);
  });

  // 头部展示信息（跟随选中的任意运行/任务！）
  const selectedStatus = isLiveSelected
    ? task.phase === "running"
      ? "running"
      : task.phase === "done"
        ? "complete"
        : task.phase === "cancelled"
          ? "cancelled"
          : task.phase === "failed" || task.phase === "error"
            ? "failed"
            : selectedDurableTask?.status || selectedRunSummary?.status || "idle"
    : selectedDurableTask?.status || selectedRunSummary?.status || "idle";

  const selectedTitle =
    paperDetail?.title ||
    selectedRunSummary?.paper?.title ||
    (isLiveSelected && task.query) ||
    selectedDurableTask?.query ||
    sessionTitle(selectedRunSummary?.query || null, selectedRunSummary?.name || "") ||
    "选择或新建一次研究任务";

  const selectedBudget = isLiveSelected
    ? task.budget
    : selectedRunSummary?.budget ?? null;

  const isSelectedRunning =
    selectedStatus === "running" || selectedStatus === "queued" || selectedStatus === "stopping";
  const isStopping =
    (isLiveSelected && liveDurableTask?.status === "stopping") || stopBusy;

  // 只有论文流水线才有 5 阶段；其它工作流（research_sprint / data_analysis /
  // single / dynamic）不应渲染论文专用步进器（否则会显示 5 个永远 pending 的卡片）。
  const selectedWorkflowId = selectedDurableTask?.workflow_id ?? "";
  // 旧运行（无 workflow_id）按论文流水线处理，保持向后兼容。
  const isPaperWorkflow = selectedWorkflowId === "paper" || selectedWorkflowId === "";

  // 切换选中运行/dockRoot 时立即清空旧的门控与引文报告，防止跨运行残留
  useEffect(() => {
    setGatesReport(null);
    setCitationReport(null);
  }, [dockRoot]);

  // 论文运行选中时拉取 gates_report.json 与 sources/CITATION_VERIFICATION.md
  useEffect(() => {
    let alive = true;
    if (!isPaperWorkflow || !dockRoot) {
      setGatesReport(null);
      setCitationReport(null);
      return;
    }
    const gatesPath = `${dockRoot}/gates_report.json`;
    const citationPath = `${dockRoot}/sources/CITATION_VERIFICATION.md`;

    api
      .get<{ kind?: string; content?: string } | Record<string, unknown>>(
        `/api/workspace/file?path=${encodeURIComponent(gatesPath)}`,
      )
      .then((res) => {
        if (!alive) return;
        let parsed: unknown = null;
        if (res && typeof res === "object" && "content" in res && typeof res.content === "string") {
          try {
            parsed = JSON.parse(res.content);
          } catch {
            parsed = null;
          }
        } else {
          parsed = res;
        }
        setGatesReport(normalizeGatesReport(parsed));
      })
      .catch(() => {
        if (alive) setGatesReport(null);
      });

    api
      .get<{ kind?: string; content?: string } | string>(
        `/api/workspace/file?path=${encodeURIComponent(citationPath)}`,
      )
      .then((res) => {
        if (!alive) return;
        const text =
          typeof res === "string"
            ? res
            : res && typeof res === "object" && typeof res.content === "string"
              ? res.content
              : "";
        setCitationReport(text.trim() ? text : null);
      })
      .catch(() => {
        if (alive) setCitationReport(null);
      });

    return () => {
      alive = false;
    };
  }, [isPaperWorkflow, dockRoot, dockRefreshKey]);

  // 动态编排面板的历史回放：live 会话直接用实时状态；历史运行则从已回放的
  // taskEvents 重建（刷新/切换后仍能看到拓扑与各节点状态）。
  const dynamicWorkflowView = useMemo(() => {
    if (isLiveSelected && task.dynamicWorkflow) return task.dynamicWorkflow;
    let acc: ReturnType<typeof reduceDynamicWorkflow> | null = null;
    for (const ev of taskEvents) {
      if (ev.kind !== "workflow_event") continue;
      const payload = ev.data && typeof ev.data === "object"
        ? (ev.data as { event?: unknown }).event
        : undefined;
      if (payload && typeof payload === "object") {
        acc = reduceDynamicWorkflow(acc, payload as never);
      }
    }
    return acc;
  }, [isLiveSelected, task.dynamicWorkflow, taskEvents]);

  const stages = useMemo(
    () =>
      derivePipelineStages({
        liveTask: isLiveSelected ? task : null,
        runStages: selectedRunSummary?.stages ?? null,
        runStatus: selectedStatus,
        events: runEvents,
        paperDetail,
        planSections: planData?.sections ?? null,
        planFigures: planData?.figures ?? null,
      }),
    [isLiveSelected, task, selectedRunSummary, selectedStatus, runEvents, paperDetail, planData],
  );

  const rfSubTargets = stages.find((s) => s.key === "research_figures")?.subTargets ?? [];

  // 是否支持阶段重跑
  const canRerun = Boolean(
    (effectiveTaskId || effectiveRunName) && !isSelectedRunning && !running && !reconnectGaveUp,
  );
  const rerunDisabledReason = reconnectGaveUp
    ? "任务连接已断开，请先点击「立即重连」恢复观察"
    : isSelectedRunning || running
      ? "任务正在运行中，请先停止后再重跑阶段"
      : !effectiveTaskId && !effectiveRunName
        ? "请先选择一个已创建的运行记录"
        : null;

  // 门控检查结果提取
  const gateHighlights = useMemo(() => {
    const items: Array<{ name: string; ok: boolean; detail: string }> = [];
    for (const ev of runEvents) {
      if (ev.kind === "stage_review" || ev.kind.startsWith("gate_")) {
        const data = ev.data || {};
        const passed = data.stop_reason !== "error" && data.passed !== false;
        items.push({
          name: ev.kind === "stage_review" ? "论文质量审稿" : ev.kind,
          ok: passed,
          detail: typeof data.stop_reason === "string" ? `结束原因：${data.stop_reason}` : "已记录检查",
        });
      }
    }
    if (items.length === 0 && paperDetail) {
      if (paperDetail.status === "success") {
        items.push({ name: "文档交付检查", ok: true, detail: "最终成稿与引用已通过检查" });
      } else if (paperDetail.status === "partial") {
        items.push({ name: "文档交付检查", ok: false, detail: "目前仅有草稿，尚未完成最终定稿" });
      }
    }
    return items;
  }, [runEvents, paperDetail]);

  // 日志抽屉数据源：live 走 task.activity，历史走 runEvents / taskEvents
  const logEntries = useMemo(() => {
    if (isLiveSelected && task.activity.length > 0) {
      return task.activity;
    }
    if (runEvents.length > 0) {
      return mapRunEventsToActivity(runEvents);
    }
    if (taskEvents.length > 0) {
      return mapRunEventsToActivity(taskEvents);
    }
    return [];
  }, [isLiveSelected, task.activity, runEvents, taskEvents]);

  const gateCtx: TaskGateCtx = {
    boundTaskId: task.taskId,
    localRunning: running,
    channelBusy: conn === "connecting" || conn === "open",
  };

  function observeTask(taskId: string) {
    setSelection({
      taskId,
      runName: runNameFromOutputDir(durableTasks.find((t) => t.id === taskId)?.output_dir),
    });
    void observe(taskId).then((res) => {
      if (res === "offline") setNotice("无法建立与服务端的连接");
      else setNotice("");
    });
  }

  async function performStop() {
    setStopBusy(true);
    try {
      await stop();
      toast.success("已发送停止指令，任务将在安全点退出");
      setNotice("");
    } catch (e) {
      toast.error(`停止失败：${(e as Error).message}`);
    } finally {
      setStopBusy(false);
      setConfirmStop(false);
    }
  }

  async function retrySchedulerJob(jobId: string) {
    setRetryingJobId(jobId);
    try {
      await api.post(`/api/scheduler/jobs/${encodeURIComponent(jobId)}/retry`);
      toast.success("已重新加入后台任务队列");
      await fetchSchedulerJobs();
    } catch (e) {
      toast.error(`重试失败：${e instanceof Error ? e.message : "未知错误"}`);
    } finally {
      setRetryingJobId((cur) => (cur === jobId ? null : cur));
    }
  }

  async function launch() {
    const r = await start({
      query,
      multiAgent,
      workflowId,
      maxCostUsd: maxCost.trim() ? Number(maxCost) : null,
    });
    if (r === "empty") setNotice("请填写研究主题");
    else if (r === "offline") setNotice("无法建立与服务端的连接");
    else {
      setQuery("");
      setComposerOpen(false);
      setNotice("");
    }
  }

  const masterListContent = (
    <div className="flex h-full flex-col gap-3 p-3">
      <div className="flex items-center justify-between px-1">
        <h2 className="text-[13px] font-semibold text-ink">运行与队列</h2>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => setComposerOpen((v) => !v)}
            className="rounded-lg border border-edge bg-surface px-2 py-0.5 text-[11px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent"
          >
            {composerOpen ? "收起" : "+ 新建"}
          </button>
        </div>
      </div>

      {/* 过滤栏 */}
      <div className="space-y-1.5">
        <input
          value={listFilter}
          onChange={(e) => setListFilter(e.target.value)}
          placeholder="搜索任务标题或运行 ID…"
          aria-label="筛选运行列表"
          className="w-full rounded-lg border border-edge bg-canvas px-2.5 py-1.5 text-[12px] outline-none placeholder:text-ink-3 focus:border-accent/60"
        />
        <div className="flex flex-wrap gap-1">
          {(
            [
              ["all", "全部"],
              ["active", "进行中"],
              ["done", "已完成"],
              ["failed", "失败/中断"],
            ] as const
          ).map(([k, label]) => (
            <button
              key={k}
              type="button"
              onClick={() => setStatusFilter(k)}
              className={`rounded-md px-2 py-0.5 text-[11px] transition-colors ${
                statusFilter === k
                  ? "bg-accent-tint font-medium text-accent-hover dark:text-accent"
                  : "bg-surface-2/70 text-ink-3 hover:text-ink"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {(composerOpen || (runs.length === 0 && durableTasks.length === 0)) && (
        <div className="rounded-xl border border-edge bg-surface p-3 shadow-card">
          <textarea
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="研究主题 / 执行目标…"
            rows={3}
            disabled={running}
            className="w-full resize-none rounded-lg border border-edge bg-canvas px-2.5 py-2 text-[13px] outline-none transition-colors placeholder:text-ink-3 focus:border-accent/60 disabled:opacity-60"
          />
          <label className="mt-2 flex cursor-pointer items-center gap-2 text-[12px] text-ink-2 select-none">
            <input
              type="checkbox"
              checked={multiAgent}
              onChange={(e) => setMultiAgent(e.target.checked)}
              disabled={running}
              className="accent-[var(--ra-accent)]"
            />
            多代理工作流
          </label>
          {multiAgent && workflows.length > 0 && (
            <select
              value={workflowId}
              onChange={(e) => setWorkflowId(e.target.value)}
              disabled={running || workflowsLoading}
              aria-label="选择工作流"
              className="mt-2 w-full rounded-lg border border-edge bg-canvas px-2.5 py-1.5 text-[12px] outline-none focus:border-accent/60 disabled:opacity-60"
            >
              {workflows.map((workflow) => (
                <option key={workflow.id} value={workflow.id}>
                  {workflow.title}
                </option>
              ))}
            </select>
          )}
          <input
            value={maxCost}
            onChange={(e) => setMaxCost(e.target.value)}
            placeholder="费用上限 USD（可选）"
            inputMode="decimal"
            disabled={running}
            className="mt-2 w-full rounded-lg border border-edge bg-canvas px-2.5 py-1.5 font-mono text-[12px] outline-none placeholder:font-sans placeholder:text-ink-3 focus:border-accent/60"
          />
          <button
            type="button"
            onClick={() => void launch()}
            disabled={running || !query.trim()}
            className="mt-2.5 w-full rounded-lg bg-accent-solid px-3 py-1.5 text-[12px] font-semibold text-on-accent transition-colors hover:bg-accent-solid-hover disabled:opacity-50"
          >
            开始执行
          </button>
          {notice && <p className="mt-2 text-[12px] text-danger">{notice}</p>}
        </div>
      )}

      <div className="min-h-0 flex-1 overflow-y-auto pr-0.5">
        <div className="space-y-3">
            {bgRunning.length > 0 && (
              <div className="space-y-1.5">
                <div className="px-1 text-[11px] font-semibold text-warn">
                  进行中 / 排队 ({bgRunning.length})
                </div>
                {bgRunning.map((t) => {
                  const selected = effectiveTaskId === t.id;
                  const reason = gateReason(gateCtx, t.id);
                  return (
                    <div
                      key={t.id}
                      className={`rounded-xl border px-3 py-2 transition-colors ${
                        selected
                          ? "border-accent bg-accent-tint/40"
                          : "border-warn/40 bg-surface hover:border-accent/40"
                      }`}
                    >
                      {/* 选中任务用独立按钮承载（WAI-ARIA：button 角色不得嵌套可交互后代） */}
                      <button
                        type="button"
                        onClick={() => selectDurableTask(t)}
                        aria-pressed={selected}
                        className="block w-full truncate text-left text-[12px] font-medium text-ink"
                      >
                        {t.query}
                      </button>
                      <div className="mt-1 flex items-center gap-1.5 text-[11px] text-ink-3">
                        <span className="rounded bg-warn/10 px-1.5 py-0.5 font-medium text-warn">
                          {RUN_STATUS_LABEL[t.status] || t.status}
                        </span>
                        <span>{formatRelative(t.updated_at)}</span>
                        <SourceSessionLink sessionId={t.source_session_id} />
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            observeTask(t.id);
                          }}
                          disabled={!!reason}
                          className="ml-auto rounded border border-edge px-1.5 py-0.5 text-[11px] hover:border-accent/50 hover:text-accent disabled:opacity-50"
                        >
                          观察
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            {recoverable.length > 0 && (
              <div className="space-y-1.5">
                <div className="px-1 text-[11px] font-semibold text-ink-2">
                  可恢复任务 ({recoverable.length})
                </div>
                {recoverable.slice(0, 6).map((t) => {
                  const selected = effectiveTaskId === t.id;
                  const reason = gateReason(gateCtx, t.id);
                  return (
                    <div
                      key={t.id}
                      className={`rounded-xl border px-3 py-2 transition-colors ${
                        selected
                          ? "border-accent bg-accent-tint/40"
                          : "border-edge bg-surface hover:border-accent/35"
                      }`}
                    >
                      {/* 同上：外层不再承担 button 角色，选中有独立按钮 */}
                      <button
                        type="button"
                        onClick={() => selectDurableTask(t)}
                        aria-pressed={selected}
                        className="block w-full truncate text-left text-[12px] font-medium text-ink"
                      >
                        {t.query}
                      </button>
                      <div className="mt-1 flex items-center gap-1.5 text-[11px] text-ink-3">
                        <span className={`rounded px-1.5 py-0.5 ${RUN_BADGE[t.status] || "bg-surface-2"}`}>
                          {RUN_STATUS_LABEL[t.status] || t.status}
                        </span>
                        <span>{formatRelative(t.updated_at)}</span>
                        <button
                          type="button"
                          disabled={!!reason}
                          onClick={(e) => {
                            e.stopPropagation();
                            void restart(t).then((res) => {
                              if (res === "offline") setNotice("无法建立与服务端的连接");
                            });
                          }}
                          className="ml-auto rounded border border-edge px-1.5 py-0.5 text-[11px] hover:border-accent/50 hover:text-accent disabled:opacity-50"
                        >
                          重跑
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            <div className="space-y-1.5">
              <div className="px-1 text-[11px] font-semibold text-ink-2">
                运行记录 ({filteredRuns.length})
              </div>
              {runsLoading && runs.length === 0 && (
                <div aria-hidden className="space-y-2">
                  {[0, 1, 2].map((i) => (
                    <div
                      key={i}
                      className="h-14 animate-pulse rounded-xl border border-edge/60 bg-surface"
                    />
                  ))}
                </div>
              )}
              {!runsLoading && filteredRuns.length === 0 && (
                <div className="px-1 py-4 text-center text-[12px] text-ink-3">暂无匹配的运行记录</div>
              )}
              {filteredRuns.slice(0, 30).map((r) => {
                const selected = effectiveRunName === r.name;
                const title = r.paper?.title || sessionTitle(r.query || null, r.name);
                return (
                  <button
                    key={r.name}
                    type="button"
                    onClick={() => selectRun(r)}
                    aria-pressed={selected}
                    className={`w-full rounded-xl border px-3 py-2 text-left transition-colors ${
                      selected
                        ? "border-accent/60 bg-accent-tint/40"
                        : "border-edge bg-surface hover:border-accent/30"
                    }`}
                  >
                    <div className="flex items-center gap-2">
                      <span
                        className={`min-w-0 flex-1 truncate text-[13px] font-medium ${
                          selected ? "text-accent-hover dark:text-accent" : "text-ink"
                        }`}
                      >
                        {title}
                      </span>
                      <span
                        className={`shrink-0 rounded-md px-1.5 py-0.5 text-[11px] font-medium ${
                          RUN_BADGE[r.status] || RUN_BADGE.interrupted
                        }`}
                      >
                        {RUN_STATUS_LABEL[r.status] || r.status}
                      </span>
                    </div>
                    <div className="mt-1 flex items-center gap-2 text-[11px] text-ink-3">
                      <span>{formatRelative(r.updated_at)}</span>
                      {r.paper?.figures_count ? <span>· {r.paper.figures_count} 图</span> : null}
                      {r.paper?.word_count ? <span>· {r.paper.word_count.toLocaleString()} 字</span> : null}
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
      </div>
    </div>
  );

  const primaryFiles = useMemo(() => {
    if (!paperDetail?.files || !dockRoot) return [];
    const root = dockRoot.replace(/\/+$/, "");
    const list: Array<{ label: string; rel: string; full: string }> = [];
    if (paperDetail.files.pdf_final) {
      list.push({ label: "最终 PDF", rel: paperDetail.files.pdf_final, full: `${root}/${paperDetail.files.pdf_final}` });
    }
    if (paperDetail.files.docx_final) {
      list.push({ label: "最终 DOCX", rel: paperDetail.files.docx_final, full: `${root}/${paperDetail.files.docx_final}` });
    }
    if (paperDetail.files.tex_final) {
      list.push({ label: "LaTeX 源码", rel: paperDetail.files.tex_final, full: `${root}/${paperDetail.files.tex_final}` });
    }
    if (paperDetail.files.bibliography) {
      list.push({ label: "参考文献 .bib", rel: paperDetail.files.bibliography, full: `${root}/${paperDetail.files.bibliography}` });
    }
    for (const d of paperDetail.files.pdf_drafts ?? []) {
      list.push({ label: `草稿 ${d.split("/").pop()}`, rel: d, full: `${root}/${d}` });
    }
    for (const d of paperDetail.files.docx_drafts ?? []) {
      list.push({ label: `草稿 ${d.split("/").pop()}`, rel: d, full: `${root}/${d}` });
    }
    return list;
  }, [paperDetail, dockRoot]);

  return (
    <div className="flex h-full min-h-0">
      {/* 桌面端左栏（>=1024px） */}
      <aside className="hidden w-72 shrink-0 border-r border-edge bg-canvas lg:block">
        {masterListContent}
      </aside>

      {/* 移动端/窄屏响应式抽屉（<1024px） */}
      {mobileListOpen && (
        <div
          className="fixed inset-0 z-40 flex bg-black/35 lg:hidden"
          onMouseDown={() => setMobileListOpen(false)}
        >
          <aside
            aria-label="运行列表抽屉"
            className="h-full w-80 max-w-[85vw] border-r border-edge bg-canvas shadow-2xl"
            onMouseDown={(e) => e.stopPropagation()}
          >
            {masterListContent}
          </aside>
        </div>
      )}

      {/* 右侧详情检查器 */}
      <div className="flex min-w-0 flex-1 flex-col">
        {(reconnectGaveUp || ((conn === "reconnecting" || conn === "closed") && running)) && (
          <div
            className={`flex shrink-0 items-center justify-center gap-3 px-4 py-1.5 text-[12px] ${
              conn === "reconnecting" ? "bg-warn/10 text-warn" : "bg-danger/10 text-danger"
            }`}
          >
            <span>
              {conn === "reconnecting"
                ? "任务连接中断，正在自动重连并回放遗漏事件…"
                : "自动重连已暂停；后台任务仍可能继续运行。"}
            </span>
            {(conn === "closed" || reconnectGaveUp) && (
              <button
                type="button"
                onClick={reconnectNow}
                className="rounded-md border border-danger/40 bg-surface px-2 py-0.5"
              >
                立即重连
              </button>
            )}
          </div>
        )}

        {/* 单一紧凑顶栏：元信息 + BudgetBar + 控制钮 + 5 阶段 StageStepper */}
        <header className="shrink-0 space-y-3 border-b border-edge bg-canvas px-5 py-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <button
              type="button"
              onClick={() => setMobileListOpen(true)}
              aria-label="打开运行列表"
              className="rounded-lg border border-edge bg-surface px-2.5 py-1 text-[12px] font-medium text-ink-2 hover:text-ink lg:hidden"
            >
              运行列表
            </button>

            <h1 className="min-w-0 flex-1 truncate text-[15px] font-semibold text-ink" title={selectedTitle}>
              {selectedTitle}
            </h1>

            {selectedStatus !== "idle" && (
              <span
                className={`shrink-0 rounded-md px-2 py-0.5 text-[11px] font-medium ${
                  RUN_BADGE[selectedStatus] || RUN_BADGE.interrupted
                }`}
              >
                {RUN_STATUS_LABEL[selectedStatus] || selectedStatus}
              </span>
            )}

            <SourceSessionLink sessionId={selectedDurableTask?.source_session_id} />

            {selectedBudget && (
              <div className="hidden xl:block">
                <BudgetBar budget={selectedBudget} />
              </div>
            )}

            <div className="flex shrink-0 items-center gap-2">
              {!isLiveSelected && isSelectedRunning && effectiveTaskId && (
                <button
                  type="button"
                  onClick={() => observeTask(effectiveTaskId)}
                  className="rounded-lg bg-accent-tint px-2.5 py-1 text-[12px] font-medium text-accent-hover dark:text-accent"
                >
                  实时跟踪
                </button>
              )}

              {isPaperWorkflow && effectiveRunName && !isSelectedRunning && !running && (
                <button
                  type="button"
                  onClick={() =>
                    void resume(effectiveRunName).then((res) => {
                      if (res === "offline") toast.error("无法建立与服务端的连接");
                    })
                  }
                  className="rounded-lg border border-edge bg-surface px-2.5 py-1 text-[12px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent"
                >
                  断点续跑
                </button>
              )}

              {isLiveSelected && running && (
                <button
                  type="button"
                  onClick={() => setConfirmStop(true)}
                  disabled={isStopping}
                  className="rounded-lg border border-edge bg-surface px-2.5 py-1 text-[12px] font-medium text-danger transition-colors hover:bg-surface-2 disabled:opacity-60"
                >
                  {isStopping ? "正在停止…" : "停止"}
                </button>
              )}

              <button
                type="button"
                onClick={toggleDock}
                title={dockRoot ? `产出目录：${dockRoot}` : "产出文件树"}
                aria-pressed={dockVisible}
                className={`rounded-lg border px-2.5 py-1 text-[12px] font-medium transition-colors ${
                  dockVisible
                    ? "border-accent/50 bg-accent-tint text-accent-hover dark:text-accent"
                    : "border-edge bg-surface text-ink-2 hover:border-accent/40 hover:text-ink"
                }`}
              >
                产出树
              </button>
            </div>
          </div>

          {/* 仅论文流水线显示 5 阶段步进器 */}
          {isPaperWorkflow && (
            <StageStepper
              stages={stages}
              canRerun={canRerun}
              rerunDisabledReason={rerunDisabledReason}
              onRerunStage={(st, targets) =>
                setRerunModal({ open: true, stage: st, targets: targets ?? null })
              }
            />
          )}
        </header>

        {/* 实时审批与错误提示 */}
        <AnimatePresence>
          {isLiveSelected && task.approval && (
            <motion.div
              initial={{ opacity: 0, y: 10 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: 10 }}
              className="mx-auto w-full max-w-2xl px-5 pt-3"
            >
              <ApprovalCard approval={task.approval} onRespond={respondApproval} />
            </motion.div>
          )}
        </AnimatePresence>

        {isLiveSelected && task.error && (
          <div className="shrink-0 bg-danger/10 px-5 py-2 text-[13px] text-danger">
            {task.error}
          </div>
        )}

        {/* 交付物优先的中心画布 */}
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-5">
          {!effectiveRunName && !effectiveTaskId ? (
            <div className="flex h-full flex-col items-center justify-center gap-2 text-center text-sm text-ink-3">
              <p>从左侧选择一次运行，或点击「+ 新建」启动研究任务。</p>
            </div>
          ) : (
            <div className="mx-auto max-w-5xl space-y-5">
              {/* 动态编排：live 用实时状态，历史运行从已回放的 taskEvents 重建 */}
              {dynamicWorkflowView && (
                <DynamicWorkflowPanel workflow={dynamicWorkflowView} />
              )}

              {/* 1. 核心交付文件 + 摘要预览 */}
              <section className="rounded-2xl border border-edge bg-surface p-5 shadow-card">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <h2 className="text-[14px] font-semibold text-ink">论文成果与摘要</h2>
                    {paperDetail && (
                      <p className="mt-0.5 text-[12px] text-ink-3">
                        {paperDetail.word_count != null ? `${paperDetail.word_count.toLocaleString()} 字 · ` : ""}
                        {paperDetail.figures_count} 图 · {paperDetail.citations_count} 引用
                      </p>
                    )}
                  </div>
                  {effectiveRunName && (
                    <button
                      type="button"
                      onClick={() =>
                        void api
                          .download(
                            `/api/papers/${encodeURIComponent(effectiveRunName)}/export`,
                            `${effectiveRunName}.zip`,
                          )
                          .catch((e) => toast.error(e instanceof Error ? e.message : "导出失败"))
                      }
                      className="rounded-lg border border-edge bg-canvas px-3 py-1.5 text-[12px] font-medium text-ink transition-colors hover:border-accent/50 hover:text-accent"
                    >
                      导出 ZIP
                    </button>
                  )}
                </div>

                {primaryFiles.length > 0 && (
                  <div className="mt-3 flex flex-wrap gap-2">
                    {primaryFiles.map((f) => (
                      <button
                        key={f.full}
                        type="button"
                        onClick={() => setPreviewPath(f.full)}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-edge bg-canvas px-2.5 py-1 text-[12px] font-medium text-ink-2 transition-colors hover:border-accent/50 hover:text-accent"
                      >
                        <span>📄</span>
                        <span>{f.label}</span>
                      </button>
                    ))}
                  </div>
                )}

                {paperLoading && !paperDetail ? (
                  <div className="mt-4 py-6 text-center text-xs text-ink-3">正在加载交付物…</div>
                ) : paperDetail?.summary_content ? (
                  <div className="mt-4 max-h-96 overflow-y-auto rounded-xl border border-edge/60 bg-canvas p-4">
                    <Markdown>{paperDetail.summary_content}</Markdown>
                  </div>
                ) : (
                  <p className="mt-3 text-[12px] text-ink-3">
                    {isSelectedRunning
                      ? "任务正在执行中，产出文件与摘要生成后将自动出现在此处。"
                      : "暂无摘要文本，可在右侧「产出树」浏览原始生成文件。"}
                  </p>
                )}
              </section>

              {/* 2. 图表画廊 */}
              {dockRoot && (paperDetail?.files?.figures?.length ?? 0) > 0 && (
                <section className="rounded-2xl border border-edge bg-surface p-5 shadow-card">
                  <div className="mb-3 flex items-center justify-between">
                    <h2 className="text-[14px] font-semibold text-ink">
                      图表画廊 ({paperDetail!.files.figures!.length})
                    </h2>
                    <span className="text-[11px] text-ink-3">
                      {isPaperWorkflow ? "点击放大预览，或定向重制单张图表" : "点击放大预览"}
                    </span>
                  </div>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                    {paperDetail!.files.figures!.map((figRel) => (
                      <FigureCard
                        key={figRel}
                        dockRoot={dockRoot}
                        relPath={figRel}
                        canRerun={canRerun}
                        showRerun={isPaperWorkflow}
                        onPreview={setPreviewPath}
                        onRerunFigure={(fileName) =>
                          setRerunModal({
                            open: true,
                            stage: "research_figures",
                            targets: [`figure_${fileName}`],
                          })
                        }
                      />
                    ))}
                  </div>
                </section>
              )}

              {/* 3. 质量门控与引文核验结果 */}
              <section
                data-testid="quality-gates-panel"
                className="rounded-2xl border border-edge bg-surface p-5 shadow-card"
              >
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <h2 className="text-[14px] font-semibold text-ink">质量门控结果</h2>
                    {isPaperWorkflow && gatesReport && (
                      <span
                        className={`rounded-md px-2 py-0.5 text-[11px] font-medium ${
                          gatesReport.passed
                            ? "bg-ok/10 text-ok"
                            : "bg-danger/10 text-danger"
                        }`}
                      >
                        {gatesReport.passed ? "全部通过" : "存在未通过项"}
                      </span>
                    )}
                    {isPaperWorkflow && gatesReport && gatesReport.revisionRound > 0 && (
                      <span className="text-[11px] text-ink-3">
                        第 {gatesReport.revisionRound} 轮修订
                      </span>
                    )}
                  </div>
                  {isPaperWorkflow && canRerun && (
                    <div className="flex items-center gap-2.5">
                      {gatesReport && gatesReport.results.some((g) => !g.passed) && (
                        <button
                          type="button"
                          onClick={() => {
                            const citationFailed = gatesReport.results.some(
                              (g) => g.key === "citation" && !g.passed,
                            );
                            const blameTargets = citationFailed
                              ? extractCitationBlameTargets(gatesReport, rfSubTargets)
                              : null;
                            setRerunModal({
                              open: true,
                              stage: citationFailed ? "research_figures" : "gates",
                              targets: blameTargets,
                            });
                          }}
                          className="rounded-lg border border-accent/40 bg-accent-tint/50 px-2.5 py-1 text-[12px] font-medium text-accent-hover transition-colors hover:bg-accent-tint dark:text-accent"
                        >
                          定向重跑修复
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => setRerunModal({ open: true, stage: "gates", targets: null })}
                        className="text-[12px] font-medium text-accent hover:underline"
                      >
                        重跑质量门控 →
                      </button>
                    </div>
                  )}
                </div>

                {isPaperWorkflow && gatesReport ? (
                  <div className="space-y-3">
                    <div className="flex flex-wrap gap-2">
                      {gatesReport.results.map((g) => (
                        <span
                          key={g.key}
                          data-testid={`gate-pill-${g.key}`}
                          className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] font-medium ${
                            g.passed
                              ? "border-ok/35 bg-ok/10 text-ok"
                              : "border-danger/35 bg-danger/10 text-danger"
                          }`}
                        >
                          <span>{g.label}</span>
                          <span>{g.passed ? "通过" : "未通过"}</span>
                        </span>
                      ))}
                    </div>

                    {(() => {
                      const failedItems = gatesReport.results.filter((g) => !g.passed);
                      if (failedItems.length === 0) return null;
                      return (
                        <div className="rounded-xl border border-danger/30 bg-danger/5 p-3">
                          <div className="mb-1.5 text-[12px] font-semibold text-danger">
                            未通过原因
                          </div>
                          <ul className="list-disc space-y-1 pl-4 text-[12px] text-ink">
                            {failedItems.flatMap((g) =>
                              g.failures.length > 0
                                ? g.failures.map((reason, idx) => (
                                    <li key={`${g.key}-${idx}`}>
                                      <span className="font-medium text-danger">[{g.key}]</span>{" "}
                                      {reason}
                                    </li>
                                  ))
                                : [
                                    <li key={`${g.key}-fallback`}>
                                      <span className="font-medium text-danger">[{g.key}]</span>{" "}
                                      {g.label}未通过检查
                                    </li>,
                                  ],
                            )}
                          </ul>
                        </div>
                      );
                    })()}

                    {citationReport && (
                      <details className="rounded-xl border border-edge bg-canvas px-3 py-2">
                        <summary className="cursor-pointer select-none text-[12px] font-medium text-ink-2 hover:text-ink">
                          引文核验明细（CITATION_VERIFICATION.md）
                          {(() => {
                            const snippet = summarizeCitationVerification(citationReport);
                            return snippet ? (
                              <span className="ml-2 font-normal text-ink-3">{snippet}</span>
                            ) : null;
                          })()}
                        </summary>
                        <div className="mt-2 max-h-60 overflow-y-auto border-t border-edge/60 pt-2 text-[12px]">
                          <Markdown>{citationReport}</Markdown>
                        </div>
                      </details>
                    )}
                  </div>
                ) : gateHighlights.length === 0 ? (
                  <p className="text-[12px] text-ink-3">尚未运行质量门控检查。</p>
                ) : (
                  <div className="grid gap-2 sm:grid-cols-2">
                    {gateHighlights.map((g, i) => (
                      <div
                        key={`${g.name}-${i}`}
                        className={`rounded-xl border px-3 py-2.5 text-[12px] ${
                          g.ok
                            ? "border-ok/30 bg-ok/5 text-ink"
                            : "border-danger/30 bg-danger/5 text-ink"
                        }`}
                      >
                        <div className="flex items-center justify-between font-medium">
                          <span>{g.name}</span>
                          <span className={g.ok ? "text-ok" : "text-danger"}>
                            {g.ok ? "通过" : "未通过"}
                          </span>
                        </div>
                        <div className="mt-1 text-[11px] text-ink-2">{g.detail}</div>
                      </div>
                    ))}
                  </div>
                )}
              </section>
            </div>
          )}
        </div>

        {/* 实时引导输入（仅运行中显示） */}
        {isLiveSelected && running && (
          <div className="shrink-0 border-t border-edge bg-canvas px-5 py-2">
            <div className="mx-auto flex max-w-2xl items-center gap-2">
              <input
                value={steerText}
                onChange={(e) => setSteerText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && steerText.trim()) {
                    steer(steerText);
                    setSteerText("");
                  }
                }}
                placeholder="引导指令（Enter 注入下一步）…"
                className="flex-1 rounded-xl border border-edge bg-surface px-3.5 py-1.5 text-[13px] outline-none transition-colors placeholder:text-ink-3 focus:border-accent/60"
              />
              <button
                type="button"
                onClick={() => {
                  if (steerText.trim()) {
                    steer(steerText);
                    setSteerText("");
                  }
                }}
                disabled={!steerText.trim()}
                className="rounded-xl bg-surface-2 px-3 py-1.5 text-[13px] font-medium transition-colors hover:bg-edge disabled:opacity-50"
              >
                注入
              </button>
            </div>
          </div>
        )}

        {/* 可折叠的后台任务队列抽屉 */}
        <SchedulerQueueDrawer
          open={queueOpen}
          onToggle={() => setQueueOpen((v) => !v)}
          jobs={schedulerJobs}
          retryingJobId={retryingJobId}
          onRetry={(jobId) => void retrySchedulerJob(jobId)}
        />

        {/* 可折叠、可按级别与阶段筛选的日志抽屉 */}
        <LogDrawer
          open={logsOpen}
          onToggle={() => setLogsOpen((v) => !v)}
          entries={logEntries}
        />
      </div>

      {/* 右侧产出文件树（默认 deliverablesOnly）：>=1280px 固定并排，<1280px 抽屉弹出 */}
      {!dockCollapsed && (
        <div className="hidden shrink-0 border-l border-edge bg-canvas xl:flex">
          <div className="flex h-full w-72 flex-col">
            <ArtifactsPanel
              rootRelPath={dockRoot}
              refreshKey={dockRefreshKey}
              emptyRootHint={
                <>
                  暂无选中的运行。
                  <br />
                  从左侧选择一次运行，或启动新任务。
                </>
              }
              onCollapse={toggleDock}
            />
          </div>
        </div>
      )}

      {inspectorDrawerOpen && (
        <div
          className="fixed inset-0 z-40 flex justify-end bg-black/35 xl:hidden"
          onMouseDown={() => useUiStore.getState().setInspectorDrawerOpen(false)}
        >
          <aside
            aria-label="产出文件树抽屉"
            className="flex h-full w-80 max-w-[85vw] flex-col border-l border-edge bg-canvas shadow-2xl"
            onMouseDown={(e) => e.stopPropagation()}
          >
            <ArtifactsPanel
              rootRelPath={dockRoot}
              refreshKey={dockRefreshKey}
              emptyRootHint={
                <>
                  暂无选中的运行。
                  <br />
                  从左侧选择一次运行，或启动新任务。
                </>
              }
              onCollapse={() => useUiStore.getState().setInspectorDrawerOpen(false)}
            />
          </aside>
        </div>
      )}

      {previewPath && (
        <FilePreviewModal paths={[previewPath]} onClose={() => setPreviewPath(null)} />
      )}

      <StageRerunModal
        open={isPaperWorkflow && rerunModal.open}
        stage={rerunModal.stage}
        initialTargets={rerunModal.targets}
        availableSubTargets={rfSubTargets}
        taskId={effectiveTaskId}
        resumeRun={effectiveRunName}
        query={selectedDurableTask?.query || selectedRunSummary?.query || null}
        runTitle={selectedTitle}
        onClose={() => setRerunModal({ open: false, stage: null, targets: null })}
      />

      <ConfirmDialog
        open={confirmStop}
        title="停止当前任务？"
        description="任务会在下一个安全点中断，已完成的阶段性产物保留；之后可从任意阶段继续或重跑。"
        confirmLabel="停止任务"
        danger
        busy={stopBusy}
        onCancel={() => setConfirmStop(false)}
        onConfirm={() => void performStop()}
      />
    </div>
  );
}
