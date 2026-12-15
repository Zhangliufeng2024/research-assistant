import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { isIgnoredTreeName, isNoiseArtifactName } from "@/lib/artifacts";
import { FilePreview } from "@/components/chat/FilePreview";
import { WorkspaceChangesPane, type ChangeRecord } from "@/components/chat/WorkspaceChangesPane";
import { useUiStore } from "@/stores/uiStore";
import { toast } from "@/stores/toastStore";

const DELIVERABLE_DIRS = new Set(["final", "drafts", "figures", "sources", "references"]);

interface TreeNode {
  name: string;
  path: string;
  type: "dir" | "file";
  size: number | null;
  mtime: number;
}

type LayerState = "loading" | "error" | TreeNode[];

/** 右侧产出文件 dock（R12 P3/C4）：懒加载目录树 + 行内预览 + 打开所在文件夹。
 *
 * *rootRelPath* 是相对工作区根的产物目录（权威源为 connected 帧）；
 * *refreshKey* 由宿主在回合结束时自增，驱动树免刷新重载。
 */
export function ArtifactsPanel({
  rootRelPath,
  refreshKey,
  emptyRootHint,
  onCollapse,
}: {
  rootRelPath: string | null;
  refreshKey: number;
  /** 根目录缺失时的引导文案（会话页/任务页语境不同）。 */
  emptyRootHint?: React.ReactNode;
  /** 展开态头部渲染收起把手（宿主记忆折叠状态）。 */
  onCollapse?: () => void;
}) {
  const [layers, setLayers] = useState<Record<string, LayerState>>({});
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [previewFile, setPreviewFile] = useState<string | null>(null);
  const [reloadTick, setReloadTick] = useState(0);
  const [deliverablesOnly, setDeliverablesOnly] = useState(true);
  const [autoExpandedRoot, setAutoExpandedRoot] = useState<string | null>(null);
  const [toastMsg, setToastMsg] = useState("");
  const [docxRedlineChangeId, setDocxRedlineChangeId] = useState<string | null>(null);
  const [redlineBusy, setRedlineBusy] = useState(false);
  const inspectorTab = useUiStore((s) => s.inspectorTab);
  const setInspectorTab = useUiStore((s) => s.setInspectorTab);
  const inspectorChangeId = useUiStore((s) => s.inspectorChangeId);
  const setInspectorChangeId = useUiStore((s) => s.setInspectorChangeId);
  const genRef = useRef(0);

  // 本地提示条自动消失（UI-16）：4s 后清空，卸载/重置时清理定时器。
  useEffect(() => {
    if (!toastMsg) return;
    const timer = setTimeout(() => setToastMsg(""), 4000);
    return () => clearTimeout(timer);
  }, [toastMsg]);

  useEffect(() => {
    if (!previewFile || !/\.docx$/i.test(previewFile)) {
      setDocxRedlineChangeId(null);
      return;
    }
    let active = true;
    api
      .get<ChangeRecord[]>(`/api/workspace/changes?path=${encodeURIComponent(previewFile)}`)
      .then((items) => {
        if (!active || !Array.isArray(items)) return;
        const hit = items.find(
          (c) => c.path === previewFile && !c.before_evicted && c.size_before > 0,
        );
        setDocxRedlineChangeId(hit?.id ?? null);
      })
      .catch(() => {
        if (active) setDocxRedlineChangeId(null);
      });
    return () => {
      active = false;
    };
  }, [previewFile, refreshKey]);

  const fetchLayer = useCallback(
    (dirRel: string) => {
      const gen = genRef.current;
      setLayers((m) => ({ ...m, [dirRel]: "loading" }));
      api
        .get<{ items: TreeNode[] }>(
          `/api/workspace/tree?path=${encodeURIComponent(dirRel)}`,
        )
        .then((d) => {
          if (gen !== genRef.current) return;
          setLayers((m) => ({
            ...m,
            [dirRel]: d.items.filter((it) => !isIgnoredTreeName(it.name)),
          }));
        })
        .catch(() => {
          if (gen !== genRef.current) return;
          setLayers((m) => ({ ...m, [dirRel]: "error" }));
        });
    },
    [],
  );

  // 根/刷新信号变化：整棵树复位重载（合入同一 effect 避免切根时重复拉取根目录）
  useEffect(() => {
    genRef.current += 1;
    setLayers({});
    setExpanded(new Set());
    setPreviewFile(null);
    setAutoExpandedRoot(null);
    if (rootRelPath) {
      fetchLayer(rootRelPath);
    }
  }, [rootRelPath, refreshKey, reloadTick, fetchLayer]);

  useEffect(() => {
    if (!rootRelPath || autoExpandedRoot === rootRelPath) return;
    const rootLayer = layers[rootRelPath];
    if (!Array.isArray(rootLayer)) return;
    setAutoExpandedRoot(rootRelPath);
    const toOpen = rootLayer.filter(
      (n) => n.type === "dir" && DELIVERABLE_DIRS.has(n.name),
    );
    if (toOpen.length > 0) {
      setExpanded((prev) => {
        const next = new Set(prev);
        for (const n of toOpen) next.add(n.path);
        return next;
      });
      for (const n of toOpen) {
        if (!(n.path in layers)) fetchLayer(n.path);
      }
    }
  }, [rootRelPath, layers, autoExpandedRoot, fetchLayer]);

  const toggleDir = (node: TreeNode) => {
    const next = new Set(expanded);
    if (next.has(node.path)) {
      next.delete(node.path);
    } else {
      next.add(node.path);
      if (!(node.path in layers)) fetchLayer(node.path);
    }
    setExpanded(next);
  };

  const openFolder = async () => {
    try {
      await api.post(
        `/api/workspace/open?path=${encodeURIComponent(rootRelPath || "")}`,
      );
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : "";
      setToastMsg(
        msg.includes("403") || msg.includes("未启用")
          ? "当前运行模式未启用系统打开"
          : "无法打开目录",
      );
    }
  };

  const renderRows = (dirRel: string, depth: number): React.ReactNode => {
    const layer = layers[dirRel];
    if (layer === "loading" || layer === undefined) {
      return (
        <div className="px-3 py-1.5 text-[12px] text-ink-3" style={{ paddingLeft: depth * 12 + 12 }}>
          加载中…
        </div>
      );
    }
    if (layer === "error") {
      return (
        <div className="px-3 py-1.5 text-[12px] text-danger" style={{ paddingLeft: depth * 12 + 12 }}>
          目录不可读
        </div>
      );
    }
    const filtered = deliverablesOnly
      ? layer.filter((node) => !isNoiseArtifactName(node.name))
      : layer;
    if (filtered.length === 0 && depth === 0) {
      return (
        <div className="px-4 py-6 text-center text-[12px] leading-5 text-ink-3">
          {layer.length > 0 && deliverablesOnly
            ? "暂无交付物（临时文件已过滤，可点上方「全部」查看）。"
            : "还没有产出文件。"}
        </div>
      );
    }
    return filtered.map((node) =>
      node.type === "dir" ? (
        <div key={node.path}>
          <button
            type="button"
            onClick={() => toggleDir(node)}
            className="flex w-full items-center gap-1.5 py-1 pr-2 text-left text-[12px] text-ink transition-colors hover:bg-surface-2"
            style={{ paddingLeft: depth * 12 + 8 }}
            aria-expanded={expanded.has(node.path)}
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75"
              strokeLinecap="round" strokeLinejoin="round"
              className={`h-3 w-3 shrink-0 text-ink-3 transition-transform ${expanded.has(node.path) ? "rotate-90" : ""}`}
              aria-hidden>
              <path d="m9 18 6-6-6-6" />
            </svg>
            <span className="truncate">{node.name}</span>
          </button>
          {expanded.has(node.path) && renderRows(node.path, depth + 1)}
        </div>
      ) : (
        <button
          key={node.path}
          type="button"
          onClick={() => setPreviewFile(node.path)}
          className={`flex w-full items-center gap-1.5 py-1 pr-2 text-left text-[12px] transition-colors hover:bg-surface-2 ${
            previewFile === node.path ? "bg-accent-tint text-accent-hover dark:text-accent" : "text-ink-2"
          }`}
          style={{ paddingLeft: depth * 12 + 8 + 14 }}
          title={node.path}
        >
          <span className="truncate font-mono text-[12px]">{node.name}</span>
        </button>
      ),
    );
  };

  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* 头部 */}
      <div className="flex h-[52px] shrink-0 items-center gap-1 border-b border-edge px-3">
        {previewFile ? (
          <button
            type="button"
            onClick={() => setPreviewFile(null)}
            className="flex min-w-0 flex-1 items-center gap-1.5 text-left"
            aria-label="返回文件列表"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75"
              strokeLinecap="round" strokeLinejoin="round" className="h-3.5 w-3.5 shrink-0 text-ink-2" aria-hidden>
              <path d="m15 18-6-6 6-6" />
            </svg>
            <span className="truncate font-mono text-[12px] text-ink-2">
              {previewFile.split("/").pop()}
            </span>
          </button>
        ) : (
          <div className="flex min-w-0 flex-1 items-center gap-1.5">
            <div className="inline-flex rounded-lg border border-edge bg-surface p-0.5 text-[11.5px]">
              <button
                type="button"
                onClick={() => setInspectorTab("files")}
                className={`rounded-md px-2 py-0.5 font-medium transition-colors ${
                  inspectorTab === "files"
                    ? "bg-accent-tint font-semibold text-accent"
                    : "text-ink-2 hover:text-ink"
                }`}
              >
                产出文件
              </button>
              <button
                type="button"
                onClick={() => setInspectorTab("changes")}
                className={`rounded-md px-2 py-0.5 font-medium transition-colors ${
                  inspectorTab === "changes"
                    ? "bg-accent-tint font-semibold text-accent"
                    : "text-ink-2 hover:text-ink"
                }`}
              >
                变更与修订
              </button>
            </div>
          </div>
        )}
        {!previewFile && inspectorTab === "files" && (
          <>
            <button
              type="button"
              onClick={() => setDeliverablesOnly((v) => !v)}
              title={deliverablesOnly ? "当前只看交付物，点击显示全部（含缓存与临时脚本）" : "当前显示全部文件，点击只看交付物"}
              className={`rounded-md border px-2 py-1 text-[12px] font-medium transition-colors ${
                deliverablesOnly
                  ? "border-accent/40 bg-accent-tint text-accent-hover dark:text-accent"
                  : "border-edge bg-surface text-ink-3 hover:text-ink"
              }`}
            >
              {deliverablesOnly ? "交付物" : "全部"}
            </button>
            <button
              type="button"
              onClick={() => setReloadTick((t) => t + 1)}
              className="flex h-7 w-7 items-center justify-center rounded-lg text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
              title="刷新"
              aria-label="刷新产物树"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75"
                strokeLinecap="round" strokeLinejoin="round" className="h-3.5 w-3.5" aria-hidden>
                <path d="M21 12a9 9 0 1 1-2.64-6.36M21 3v6h-6" />
              </svg>
            </button>
            <button
              type="button"
              onClick={() => void openFolder()}
              className="flex h-7 w-7 items-center justify-center rounded-lg text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
              title="打开所在文件夹"
              aria-label="在系统中打开产物文件夹"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75"
                strokeLinecap="round" strokeLinejoin="round" className="h-3.5 w-3.5" aria-hidden>
                <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
              </svg>
            </button>
            {onCollapse && (
              <button
                type="button"
                onClick={onCollapse}
                className="rounded-lg p-1.5 text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
                title="收起面板"
                aria-label="收起产出文件面板"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75"
                  strokeLinecap="round" strokeLinejoin="round" className="h-3.5 w-3.5" aria-hidden>
                  <path d="m9 18 6-6-6-6" />
                </svg>
              </button>
            )}
          </>
        )}
      </div>

      {/* 内容：行内预览 / 目录树 / 变更与 Word 修订 */}
      {previewFile ? (
        <div className="flex min-h-0 flex-1 flex-col">
          {docxRedlineChangeId && (
            <div className="flex shrink-0 items-center justify-between gap-2 border-b border-edge/70 bg-accent-tint/35 px-3 py-1.5">
              <span className="text-[11px] text-ink-2">检测到修订前快照</span>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={redlineBusy}
                  onClick={() => {
                    setRedlineBusy(true);
                    const base = previewFile.split(/[\\/]/).pop() || "document.docx";
                    const stem = base.replace(/\.docx$/i, "");
                    void api
                      .download(
                        `/api/workspace/changes/${encodeURIComponent(docxRedlineChangeId)}/redline`,
                        `${stem}_修订版.docx`,
                      )
                      .then(() => toast.success("已导出 Word 修订版 (.docx)"))
                      .catch((e: unknown) =>
                        toast.error(e instanceof Error ? e.message : "导出 Word 修订版失败"),
                      )
                      .finally(() => setRedlineBusy(false));
                  }}
                  className="rounded-md bg-accent-solid px-2 py-1 text-[11px] font-semibold text-on-accent hover:bg-accent-solid-hover disabled:opacity-50"
                >
                  {redlineBusy ? "导出中…" : "导出 Word 修订版"}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setInspectorChangeId(docxRedlineChangeId);
                    setInspectorTab("changes");
                    setPreviewFile(null);
                  }}
                  className="rounded-md border border-edge bg-surface px-2 py-1 text-[11px] font-medium text-ink-2 hover:text-ink"
                >
                  查看差异
                </button>
              </div>
            </div>
          )}
          <FilePreview paths={[previewFile]} />
        </div>
      ) : inspectorTab === "changes" ? (
        <WorkspaceChangesPane
          rootRelPath={rootRelPath}
          refreshKey={refreshKey}
          initialChangeId={inspectorChangeId}
          onClearInitialChangeId={() => setInspectorChangeId(null)}
        />
      ) : (
        <div className="min-h-0 flex-1 overflow-auto py-1">
          {!rootRelPath ? (
            <div className="px-4 py-6 text-center text-[12px] leading-5 text-ink-3">
              {emptyRootHint ?? (
                <>
                  本会话还没有产物目录。
                  <br />
                  发送第一条消息后自动创建。
                </>
              )}
            </div>
          ) : (
            renderRows(rootRelPath, 0)
          )}
        </div>
      )}
      {toastMsg && (
        <div className="shrink-0 border-t border-edge bg-surface px-3 py-1.5 text-[11px] text-danger">
          {toastMsg}
        </div>
      )}
    </div>
  );
}
