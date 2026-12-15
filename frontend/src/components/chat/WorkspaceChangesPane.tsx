import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { diffStats, parseUnifiedDiff } from "@/lib/diff";
import { Markdown } from "@/components/Markdown";
import { toast } from "@/stores/toastStore";

export interface ChangeRecord {
  id: string;
  path: string;
  tool: string;
  created_at: number;
  status: string;
  size_before: number;
  size_after: number;
  binary?: boolean;
  diff?: string;
  before_evicted?: boolean;
  before_available?: boolean;
  docx_diff?: string;
  docx_has_changes?: boolean;
  docx_redline_available?: boolean;
}

function ColoredDiff({ diffText }: { diffText: string }) {
  const rows = parseUnifiedDiff(diffText);
  const { added, removed } = diffStats(rows);
  return (
    <div>
      {(added > 0 || removed > 0) && (
        <div className="mb-1.5 flex items-center gap-2 font-mono text-[11px]">
          <span className="text-ok">+{added}</span>
          <span className="text-danger">-{removed}</span>
        </div>
      )}
      <pre className="max-h-96 overflow-auto rounded-xl border border-edge bg-canvas p-0 font-mono text-[11px] leading-5">
        {rows.map((r, i) => (
          <div
            key={i}
            className={`flex ${
              r.type === "add"
                ? "bg-ok/10 text-ok"
                : r.type === "del"
                  ? "bg-danger/10 text-danger"
                  : "text-ink-3"
            }`}
          >
            <span className="w-5 shrink-0 select-none text-center opacity-70">
              {r.type === "add" ? "+" : r.type === "del" ? "-" : " "}
            </span>
            <span className="whitespace-pre-wrap break-all pr-2">{r.text || " "}</span>
          </div>
        ))}
      </pre>
    </div>
  );
}

/** 产出面板内的「变更与 Word 修订」视图：替代原独立 ArtifactReviewView，
 *  直接与会话产出文件树并列，支持按目录过滤、文本/Word 结构化 diff、
 *  快照恢复及原生 OOXML Track Changes (w:ins / w:del) .docx 导出。 */
export function WorkspaceChangesPane({
  rootRelPath,
  refreshKey,
  initialChangeId,
  onClearInitialChangeId,
}: {
  rootRelPath: string | null;
  refreshKey: number;
  initialChangeId?: string | null;
  onClearInitialChangeId?: () => void;
}) {
  const [scope, setScope] = useState<"dir" | "all">(rootRelPath ? "dir" : "all");
  const [changes, setChanges] = useState<ChangeRecord[]>([]);
  const [loading, setLoading] = useState(false);
  const [selected, setSelected] = useState<ChangeRecord | null>(null);
  const [busy, setBusy] = useState(false);
  const openTokenRef = useRef(0);

  useEffect(() => {
    setScope(rootRelPath ? "dir" : "all");
  }, [rootRelPath]);

  const loadList = useCallback(async () => {
    setLoading(true);
    try {
      const qs =
        scope === "dir" && rootRelPath
          ? `?path=${encodeURIComponent(rootRelPath)}`
          : "";
      const list = await api.get<ChangeRecord[]>(`/api/workspace/changes${qs}`);
      setChanges(Array.isArray(list) ? list : []);
    } catch {
      setChanges([]);
    } finally {
      setLoading(false);
    }
  }, [scope, rootRelPath]);

  useEffect(() => {
    void loadList();
  }, [loadList, refreshKey]);

  const openChange = useCallback(async (changeId: string, fallback?: ChangeRecord) => {
    const token = ++openTokenRef.current;
    try {
      const detail = await api.get<ChangeRecord>(
        `/api/workspace/changes/${encodeURIComponent(changeId)}`,
      );
      if (token !== openTokenRef.current) return;
      setSelected(detail);
    } catch (e) {
      if (token !== openTokenRef.current) return;
      if (fallback) setSelected(fallback);
      else toast.error(e instanceof Error ? e.message : "加载变更详情失败");
    }
  }, []);

  useEffect(() => {
    if (!initialChangeId) return;
    void openChange(initialChangeId);
    onClearInitialChangeId?.();
  }, [initialChangeId, openChange, onClearInitialChangeId]);

  const restoreDisabled =
    busy ||
    Boolean(selected?.before_evicted) ||
    selected?.before_available === false;

  async function handleRestore() {
    if (!selected || restoreDisabled) return;
    setBusy(true);
    try {
      await api.post(
        `/api/workspace/changes/${encodeURIComponent(selected.id)}/restore`,
        { side: "before" },
      );
      toast.success("已恢复到变更前版本");
      setSelected(null);
      await loadList();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "恢复失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleDownloadRedline() {
    if (!selected || busy) return;
    setBusy(true);
    try {
      const base = selected.path.split(/[\\/]/).pop() || "document.docx";
      const stem = base.replace(/\.docx$/i, "");
      await api.download(
        `/api/workspace/changes/${encodeURIComponent(selected.id)}/redline`,
        `${stem}_修订版.docx`,
      );
      toast.success("已导出 Word 修订版 (.docx)");
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "导出 Word 修订版失败");
    } finally {
      setBusy(false);
    }
  }

  if (selected) {
    const isDocx = /\.docx$/i.test(selected.path);
    return (
      <div className="flex min-h-0 flex-1 flex-col overflow-auto p-3">
        <div className="mb-3 flex items-center gap-2">
          <button
            type="button"
            onClick={() => {
              openTokenRef.current += 1;
              setSelected(null);
            }}
            className="inline-flex items-center gap-1 rounded-lg border border-edge bg-surface px-2 py-1 text-[11px] font-medium text-ink-2 hover:bg-surface-2 hover:text-ink"
          >
            ← 返回列表
          </button>
          <span className="min-w-0 flex-1 truncate font-mono text-[11px] text-ink-3" title={selected.path}>
            {selected.path}
          </span>
        </div>

        <div className="mb-3 flex flex-wrap items-center gap-2">
          {selected.docx_redline_available && (
            <button
              type="button"
              disabled={busy}
              onClick={() => void handleDownloadRedline()}
              className="rounded-lg bg-accent-solid px-2.5 py-1.5 text-[11px] font-semibold text-on-accent shadow-xs transition-colors hover:bg-accent-solid-hover disabled:opacity-50"
            >
              导出 Word 修订版 (.docx)
            </button>
          )}
          <button
            type="button"
            disabled={restoreDisabled}
            title={
              selected.before_evicted || selected.before_available === false
                ? "该快照已被磁盘清理或新建时无基线，无法恢复"
                : undefined
            }
            onClick={() => void handleRestore()}
            className="rounded-lg border border-edge px-2.5 py-1.5 text-[11px] font-medium text-danger hover:bg-surface-2 disabled:opacity-50"
          >
            {busy
              ? "处理中…"
              : selected.before_evicted || selected.before_available === false
                ? "无基线快照"
                : "撤销此变更"}
          </button>
        </div>

        <div className="mb-2 text-[11px] text-ink-3">
          {selected.tool} · {new Date(selected.created_at * 1000).toLocaleString()}
        </div>

        {selected.docx_diff ? (
          <div className="space-y-2">
            <div className="rounded-lg border border-accent/25 bg-accent-tint/40 px-2.5 py-1.5 text-[11px] text-ink-2">
              支持导出原生 Word Track Changes（<span className="font-mono">w:ins</span> /{" "}
              <span className="font-mono">w:del</span>），在 Word 中可直接逐条接受或拒绝修订。
            </div>
            <div className="max-h-[28rem] overflow-auto rounded-xl border border-edge bg-surface p-3 text-xs">
              <Markdown>{selected.docx_diff}</Markdown>
            </div>
          </div>
        ) : selected.binary ? (
          <div className="rounded-xl border border-edge bg-surface p-4 text-xs leading-5 text-ink-2">
            {isDocx
              ? "该 .docx 变更缺少前后两版基线快照（例如首次新建文件或旧快照已清理），暂无可对比的 Word 修订差异。"
              : "二进制文件无法显示文本差异，但可点击上方按钮恢复到变更前版本。"}
          </div>
        ) : selected.diff ? (
          <ColoredDiff diffText={selected.diff} />
        ) : (
          <div className="rounded-xl border border-edge bg-surface p-4 text-xs text-ink-3">
            文件内容没有文本差异。
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {rootRelPath && (
        <div className="flex items-center justify-between gap-2 border-b border-edge/60 px-3 py-1.5">
          <div className="inline-flex rounded-lg border border-edge bg-surface p-0.5 text-[11px]">
            <button
              type="button"
              onClick={() => setScope("dir")}
              className={`rounded-md px-2 py-0.5 font-medium transition-colors ${
                scope === "dir" ? "bg-accent-tint text-accent" : "text-ink-3 hover:text-ink"
              }`}
            >
              当前目录
            </button>
            <button
              type="button"
              onClick={() => setScope("all")}
              className={`rounded-md px-2 py-0.5 font-medium transition-colors ${
                scope === "all" ? "bg-accent-tint text-accent" : "text-ink-3 hover:text-ink"
              }`}
            >
              全部变更
            </button>
          </div>
          <button
            type="button"
            onClick={() => void loadList()}
            className="text-[11px] text-accent hover:underline"
          >
            刷新
          </button>
        </div>
      )}

      <div className="min-h-0 flex-1 overflow-auto p-2">
        {loading ? (
          <div className="py-6 text-center text-[12px] text-ink-3">加载变更记录…</div>
        ) : changes.length === 0 ? (
          <div className="px-3 py-6 text-center text-[12px] leading-5 text-ink-3">
            暂无文件变更记录。
            <br />
            Agent 写入或修改文件后会自动保留可恢复版本。
          </div>
        ) : (
          <div className="space-y-1.5">
            {changes.map((c) => {
              const isDocx = /\.docx$/i.test(c.path);
              return (
                <button
                  key={c.id}
                  type="button"
                  onClick={() => void openChange(c.id, c)}
                  className="w-full rounded-xl border border-edge bg-surface p-2.5 text-left transition-colors hover:border-accent/40 hover:bg-surface-2/60"
                >
                  <div className="flex items-center gap-1.5">
                    <span className="min-w-0 flex-1 truncate font-mono text-[11.5px] font-medium text-ink">
                      {c.path}
                    </span>
                    {isDocx && (
                      <span className="shrink-0 rounded bg-accent-tint px-1.5 py-0.5 text-[10px] font-semibold text-accent">
                        DOCX
                      </span>
                    )}
                  </div>
                  <div className="mt-1 flex items-center gap-2 text-[10.5px] text-ink-3">
                    <span>{c.tool}</span>
                    <span className="ml-auto">{new Date(c.created_at * 1000).toLocaleString()}</span>
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
