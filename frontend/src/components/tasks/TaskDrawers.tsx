import { useEffect, useMemo, useRef, useState } from "react";
import { ArtifactsPanel } from "@/components/chat/ArtifactsPanel";
import { useAuthedBlobUrl } from "@/hooks/useAuthedBlobUrl";
import { RUN_STATUS_LABEL, STAGE_LABEL } from "@/lib/protocolTask";
import type { ActivityEntry, PipelineStageKey } from "@/lib/types";
import {
  classifyActivityStage,
  KIND_COLOR,
  RUN_BADGE,
  type LogSeverityFilter,
  type LogStageFilter,
  type SchedulerJob,
} from "@/components/tasks/tasksViewModel";

/* ---------- 鉴权图表缩略卡 ---------- */

export function FigureCard({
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

export function SchedulerQueueDrawer({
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

export function LogDrawer({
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
  const [unpinned, setUnpinned] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const autoScrollRef = useRef(true);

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
    if (!open) {
      autoScrollRef.current = true;
      setUnpinned(false);
      return;
    }
    if (ref.current && autoScrollRef.current) {
      ref.current.scrollTop = ref.current.scrollHeight;
    }
  }, [open, filtered.length]);

  const handleLogScroll = () => {
    const el = ref.current;
    if (!el) return;
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight <= 40;
    autoScrollRef.current = atBottom;
    setUnpinned(!atBottom);
  };

  const jumpToLatest = () => {
    const el = ref.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
    autoScrollRef.current = true;
    setUnpinned(false);
  };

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
        <div className="relative">
          <div
            ref={ref}
            onScroll={handleLogScroll}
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
          {unpinned && (
            <button
              type="button"
              onClick={jumpToLatest}
              className="absolute bottom-2 right-4 rounded-full border border-edge bg-surface/95 px-2.5 py-1 text-[11px] font-medium text-accent shadow-sm hover:bg-surface-2"
            >
              跳至最新
            </button>
          )}
        </div>
      )}
    </section>
  );
}

/* ---------- 右侧产出文件树 Dock + 移动抽屉 ---------- */

export function TaskArtifactsDock({
  dockCollapsed,
  inspectorDrawerOpen,
  dockRoot,
  dockRefreshKey,
  onToggleDock,
  onCloseDrawer,
}: {
  dockCollapsed: boolean;
  inspectorDrawerOpen: boolean;
  dockRoot: string | null;
  dockRefreshKey: number;
  onToggleDock: () => void;
  onCloseDrawer: () => void;
}) {
  const emptyHint = (
    <>
      暂无选中的运行。
      <br />
      从左侧选择一次运行，或启动新任务。
    </>
  );
  return (
    <>
      {!dockCollapsed && (
        <div className="hidden shrink-0 border-l border-edge bg-canvas xl:flex">
          <div className="flex h-full w-72 flex-col">
            <ArtifactsPanel
              rootRelPath={dockRoot}
              refreshKey={dockRefreshKey}
              emptyRootHint={emptyHint}
              onCollapse={onToggleDock}
            />
          </div>
        </div>
      )}

      {inspectorDrawerOpen && (
        <div
          className="fixed inset-0 z-40 flex justify-end bg-black/35 xl:hidden"
          onMouseDown={onCloseDrawer}
        >
          <aside
            aria-label="产出文件树抽屉"
            className="flex h-full w-80 max-w-[85vw] flex-col border-l border-edge bg-canvas shadow-2xl"
            onMouseDown={(e) => e.stopPropagation()}
          >
            <ArtifactsPanel
              rootRelPath={dockRoot}
              refreshKey={dockRefreshKey}
              emptyRootHint={emptyHint}
              onCollapse={onCloseDrawer}
            />
          </aside>
        </div>
      )}
    </>
  );
}
