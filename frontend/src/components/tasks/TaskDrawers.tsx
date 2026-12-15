import { useCallback, useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { ArtifactsPanel } from "@/components/chat/ArtifactsPanel";
import { MAX_INSPECTOR_WIDTH, MIN_INSPECTOR_WIDTH, useUiStore } from "@/stores/uiStore";
import { useAuthedBlobUrl } from "@/hooks/useAuthedBlobUrl";
import { STAGE_LABEL } from "@/lib/protocolTask";
import type { ActivityEntry, PipelineStageKey } from "@/lib/types";
import {
  classifyActivityStage,
  KIND_COLOR,
  type LogSeverityFilter,
  type LogStageFilter,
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
  containerRef,
}: {
  dockCollapsed: boolean;
  inspectorDrawerOpen: boolean;
  dockRoot: string | null;
  dockRefreshKey: number;
  onToggleDock: () => void;
  onCloseDrawer: () => void;
  containerRef?: RefObject<HTMLDivElement | null>;
}) {
  const inspectorWidth = useUiStore((s) => s.inspectorWidth);
  const setInspectorWidth = useUiStore((s) => s.setInspectorWidth);
  const resetInspectorWidth = useUiStore((s) => s.resetInspectorWidth);
  const [resizing, setResizing] = useState(false);
  const dragCleanupRef = useRef<(() => void) | null>(null);

  useEffect(() => () => dragCleanupRef.current?.(), []);

  const startResize = useCallback(
    (mode: "inline" | "drawer") => (e: React.PointerEvent<HTMLDivElement>) => {
      e.preventDefault();
      e.stopPropagation();
      dragCleanupRef.current?.();

      const startX = e.clientX;
      const startW = inspectorWidth;
      setResizing(true);
      const prevUserSelect = document.body.style.userSelect;
      document.body.style.userSelect = "none";

      const onMove = (ev: PointerEvent) => {
        const delta = startX - ev.clientX;
        const measuredW = containerRef?.current?.clientWidth ?? 0;
        const containerW = measuredW > 0 ? measuredW : window.innerWidth;
        const maxW =
          mode === "inline"
            ? Math.min(
                MAX_INSPECTOR_WIDTH,
                Math.max(MIN_INSPECTOR_WIDTH, containerW - 360),
              )
            : Math.min(
                MAX_INSPECTOR_WIDTH,
                Math.max(MIN_INSPECTOR_WIDTH, Math.floor(window.innerWidth * 0.9)),
              );
        const next = Math.min(maxW, Math.max(MIN_INSPECTOR_WIDTH, Math.round(startW + delta)));
        setInspectorWidth(next);
      };

      const cleanup = () => {
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", cleanup);
        window.removeEventListener("pointercancel", cleanup);
        document.body.style.userSelect = prevUserSelect;
        setResizing(false);
        dragCleanupRef.current = null;
      };

      dragCleanupRef.current = cleanup;
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", cleanup);
      window.addEventListener("pointercancel", cleanup);
    },
    [containerRef, inspectorWidth, setInspectorWidth],
  );

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLDivElement>) => {
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        setInspectorWidth(inspectorWidth + 24);
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        setInspectorWidth(inspectorWidth - 24);
      } else if (e.key === "Home") {
        e.preventDefault();
        resetInspectorWidth();
      }
    },
    [inspectorWidth, setInspectorWidth, resetInspectorWidth],
  );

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
        <>
          <div
            role="separator"
            aria-orientation="vertical"
            aria-label="调整产出文件面板宽度"
            aria-valuemin={MIN_INSPECTOR_WIDTH}
            aria-valuemax={MAX_INSPECTOR_WIDTH}
            aria-valuenow={inspectorWidth}
            tabIndex={0}
            title="拖动调整宽度（双击恢复默认）"
            data-testid="task-inspector-resize-handle"
            onPointerDown={startResize("inline")}
            onDoubleClick={resetInspectorWidth}
            onKeyDown={handleKeyDown}
            className={`group relative hidden w-1 shrink-0 cursor-col-resize select-none border-l border-edge transition-colors hover:bg-accent/40 focus:bg-accent/50 focus:outline-none xl:block ${
              resizing ? "bg-accent/55" : "bg-transparent"
            }`}
          >
            <span aria-hidden className="absolute inset-y-0 -left-1 -right-1" />
          </div>
          <div
            data-testid="task-inspector-inline-pane"
            style={{
              width: `${inspectorWidth}px`,
              maxWidth: `min(${MAX_INSPECTOR_WIDTH}px, calc(100% - 360px))`,
            }}
            className="hidden h-full shrink-0 flex-col bg-canvas xl:flex"
          >
            <div className="flex h-full w-full flex-col">
              <ArtifactsPanel
                rootRelPath={dockRoot}
                refreshKey={dockRefreshKey}
                emptyRootHint={emptyHint}
                onCollapse={onToggleDock}
              />
            </div>
          </div>
        </>
      )}

      {inspectorDrawerOpen && (
        <div
          className="fixed inset-0 z-40 flex justify-end bg-black/35 xl:hidden"
          onMouseDown={onCloseDrawer}
        >
          <aside
            aria-label="产出文件树抽屉"
            style={{ width: `${inspectorWidth}px`, maxWidth: "90vw" }}
            className="relative flex h-full flex-col border-l border-edge bg-canvas shadow-2xl"
            onMouseDown={(e) => e.stopPropagation()}
          >
            <div
              role="separator"
              aria-orientation="vertical"
              aria-label="调整产出文件面板宽度"
              aria-valuemin={MIN_INSPECTOR_WIDTH}
              aria-valuemax={MAX_INSPECTOR_WIDTH}
              aria-valuenow={inspectorWidth}
              tabIndex={0}
              title="拖动调整宽度（双击恢复默认）"
              data-testid="task-inspector-drawer-resize-handle"
              onPointerDown={startResize("drawer")}
              onDoubleClick={resetInspectorWidth}
              onKeyDown={handleKeyDown}
              className={`absolute bottom-0 left-0 top-0 z-10 w-1.5 -translate-x-1/2 cursor-col-resize select-none transition-colors hover:bg-accent/40 focus:bg-accent/50 focus:outline-none ${
                resizing ? "bg-accent/55" : "bg-transparent"
              }`}
            />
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
