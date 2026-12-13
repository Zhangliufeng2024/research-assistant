import { useCallback, useEffect, useRef, useState } from "react";
import { useAuthedBlobUrl } from "@/hooks/useAuthedBlobUrl";
import { useEscapeStack } from "@/hooks/useEscapeStack";
import { api, createResearchEvidence } from "@/lib/api";
import { useChatStore } from "@/stores/chatStore";
import { toast } from "@/stores/toastStore";

export interface SourcePageResponse {
  source_id: string;
  page: number;
  total_pages: number;
  text: string;
  file_url?: string;
}

export interface PdfReaderDrawerProps {
  open: boolean;
  sourceId: string | null;
  sourceName?: string;
  initialPage?: number;
  onClose: () => void;
  onQuoteToChat?: (quote: {
    sourceId: string;
    sourceName: string;
    page: number;
    text: string;
  }) => void;
  onEvidenceSaved?: () => void;
}

export function PdfReaderDrawer({
  open,
  sourceId,
  sourceName,
  initialPage = 1,
  onClose,
  onQuoteToChat,
  onEvidenceSaved,
}: PdfReaderDrawerProps) {
  const [page, setPage] = useState(Math.max(1, initialPage));
  const [jumpInput, setJumpInput] = useState(String(Math.max(1, initialPage)));
  const [totalPages, setTotalPages] = useState(1);
  const [text, setText] = useState("");
  const [fileUrl, setFileUrl] = useState<string>("");
  const [viewMode, setViewMode] = useState<"text" | "pdf">("text");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [savingEvidence, setSavingEvidence] = useState(false);
  const [downloadingFile, setDownloadingFile] = useState(false);
  const reqGenRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortRef.current?.abort();
    };
  }, []);

  useEscapeStack(open, onClose);

  useEffect(() => {
    if (open) {
      const target = Math.max(1, initialPage || 1);
      setPage(target);
      setJumpInput(String(target));
    }
  }, [open, sourceId, initialPage]);

  const loadPage = useCallback(async (sid: string, targetPage: number) => {
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    const gen = ++reqGenRef.current;
    setLoading(true);
    setError("");
    try {
      const data = await api.get<SourcePageResponse>(
        `/api/sources/${encodeURIComponent(sid)}/pages/${targetPage}`,
        { signal: ctrl.signal },
      );
      if (!mountedRef.current || gen !== reqGenRef.current || ctrl.signal.aborted) return;
      setPage(data.page || targetPage);
      setJumpInput(String(data.page || targetPage));
      setTotalPages(Math.max(1, data.total_pages || 1));
      setText(data.text || "");
      setFileUrl(data.file_url || `/api/sources/${encodeURIComponent(sid)}/file`);
    } catch (e) {
      if (!mountedRef.current || gen !== reqGenRef.current || ctrl.signal.aborted) return;
      setError(e instanceof Error ? e.message : "加载页面失败");
      setText("");
      setFileUrl(`/api/sources/${encodeURIComponent(sid)}/file`);
    } finally {
      if (mountedRef.current && gen === reqGenRef.current) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (!open || !sourceId) {
      reqGenRef.current += 1;
      abortRef.current?.abort();
      abortRef.current = null;
      setLoading(false);
      return;
    }
    void loadPage(sourceId, page);
    return () => {
      reqGenRef.current += 1;
      abortRef.current?.abort();
    };
  }, [open, sourceId, page, loadPage]);

  const rawFileUrl = sourceId
    ? fileUrl || `/api/sources/${encodeURIComponent(sourceId)}/file`
    : null;
  const pdfBlob = useAuthedBlobUrl(open && viewMode === "pdf" ? rawFileUrl : null);

  if (!open || !sourceId || !rawFileUrl) return null;

  const displayName = sourceName?.trim() || sourceId;

  async function openOriginalFile() {
    if (!rawFileUrl || downloadingFile) return;
    setDownloadingFile(true);
    try {
      await api.download(rawFileUrl, displayName);
    } catch (e) {
      toast.error(`下载原文件失败：${e instanceof Error ? e.message : "未知错误"}`);
    } finally {
      setDownloadingFile(false);
    }
  }

  function goToPage(nextPage: number) {
    const clamped = Math.max(1, Math.min(totalPages, nextPage));
    setPage(clamped);
    setJumpInput(String(clamped));
  }

  function handleJumpSubmit(e: React.FormEvent) {
    e.preventDefault();
    const parsed = Number.parseInt(jumpInput.trim(), 10);
    if (!Number.isFinite(parsed) || parsed < 1) return;
    goToPage(parsed);
  }

  function selectedOrExcerpt(): string {
    const sel = typeof window !== "undefined" ? window.getSelection()?.toString().trim() : "";
    const raw = sel || text.trim();
    return raw.length > 800 ? `${raw.slice(0, 800)}…` : raw;
  }

  async function saveAsEvidence() {
    if (!sourceId || savingEvidence) return;
    setSavingEvidence(true);
    try {
      const excerpt = selectedOrExcerpt() || `第 ${page} 页内容摘录`;
      await createResearchEvidence({
        source_id: sourceId,
        source_anchor: `${displayName}#p${page}`,
        excerpt,
        kind: "source",
      });
      toast.success(`已将 ${displayName} 第 ${page} 页保存为研究证据`);
      onEvidenceSaved?.();
    } catch (e) {
      toast.error(`保存证据失败：${e instanceof Error ? e.message : "未知错误"}`);
    } finally {
      setSavingEvidence(false);
    }
  }

  function quoteToChat() {
    if (!sourceId) return;
    const excerpt = selectedOrExcerpt();
    if (onQuoteToChat) {
      onQuoteToChat({
        sourceId,
        sourceName: displayName,
        page,
        text: excerpt,
      });
      return;
    }
    const refTag = `@[source:${displayName}#p${page}]`;
    const quoteLine = excerpt ? `${refTag}\n> ${excerpt.replace(/\n+/g, " ")}\n` : `${refTag} `;
    useChatStore.getState().appendQuoteToDraft(quoteLine);
    toast.success("已引用到对话草稿");
  }

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-black/40 backdrop-blur-[1px]"
      role="presentation"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <aside
        role="dialog"
        aria-modal="true"
        aria-label={`文档阅读器：${displayName}`}
        className="flex h-full w-full max-w-2xl flex-col border-l border-edge bg-surface shadow-2xl"
      >
        <header className="flex items-center justify-between gap-3 border-b border-edge px-5 py-3.5">
          <div className="min-w-0 flex-1">
            <div className="text-[11px] font-medium uppercase tracking-wider text-accent">
              PDF & 文档阅读器
            </div>
            <h2 className="truncate text-[14px] font-semibold text-ink" title={displayName}>
              {displayName}
            </h2>
          </div>
          <div className="flex shrink-0 items-center gap-1.5">
            <button
              type="button"
              onClick={() => setViewMode(viewMode === "text" ? "pdf" : "text")}
              className="rounded-lg border border-edge bg-canvas px-2.5 py-1 text-[12px] text-ink-2 hover:border-accent/50 hover:text-accent"
            >
              {viewMode === "text" ? "PDF 原文视图" : "文本页视图"}
            </button>
            <button
              type="button"
              disabled={downloadingFile}
              onClick={() => void openOriginalFile()}
              className="rounded-lg border border-edge bg-canvas px-2.5 py-1 text-[12px] text-ink-2 hover:border-accent/50 hover:text-accent disabled:opacity-50"
            >
              {downloadingFile ? "下载中…" : "打开原文件"}
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="关闭阅读器"
              className="rounded-lg px-2 py-1 text-[13px] text-ink-3 hover:bg-surface-2 hover:text-ink"
            >
              ✕
            </button>
          </div>
        </header>

        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-edge/70 bg-canvas px-5 py-2.5">
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              disabled={loading || page <= 1}
              onClick={() => goToPage(page - 1)}
              className="rounded-lg border border-edge bg-surface px-2.5 py-1 text-[12px] disabled:opacity-45"
            >
              上一页
            </button>
            <span className="px-2 font-mono text-[12px] text-ink-2">
              {page} / {totalPages}
            </span>
            <button
              type="button"
              disabled={loading || page >= totalPages}
              onClick={() => goToPage(page + 1)}
              className="rounded-lg border border-edge bg-surface px-2.5 py-1 text-[12px] disabled:opacity-45"
            >
              下一页
            </button>
            <form onSubmit={handleJumpSubmit} className="ml-2 flex items-center gap-1">
              <input
                type="number"
                min={1}
                max={totalPages}
                aria-label="跳转页码"
                value={jumpInput}
                onChange={(e) => setJumpInput(e.target.value)}
                className="w-16 rounded-lg border border-edge bg-surface px-2 py-1 text-center font-mono text-[12px] outline-none focus:border-accent"
              />
              <button
                type="submit"
                disabled={loading}
                className="rounded-lg border border-edge bg-surface px-2 py-1 text-[12px] hover:border-accent/50 disabled:opacity-45"
              >
                跳转
              </button>
            </form>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={savingEvidence || loading}
              onClick={() => void saveAsEvidence()}
              className="rounded-lg bg-accent-solid px-3 py-1 text-[12px] font-medium text-on-accent hover:opacity-90 disabled:opacity-50"
            >
              {savingEvidence ? "保存中…" : "保存为证据"}
            </button>
            <button
              type="button"
              onClick={quoteToChat}
              className="rounded-lg border border-edge bg-surface px-3 py-1 text-[12px] font-medium text-ink hover:border-accent/50 hover:text-accent"
            >
              引用到对话
            </button>
          </div>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto p-5">
          {error && (
            <div className="mb-3 rounded-xl border border-danger/30 bg-danger/5 px-3.5 py-2.5 text-[12px] text-danger">
              {error}
            </div>
          )}
          {viewMode === "pdf" ? (
            pdfBlob.loading ? (
              <div className="py-12 text-center text-[13px] text-ink-3">正在加载 PDF 原文…</div>
            ) : pdfBlob.error || !pdfBlob.resolvedUrl ? (
              <div className="rounded-xl border border-danger/30 bg-danger/5 px-3.5 py-3 text-[12px] text-danger">
                PDF 原文加载失败：{pdfBlob.error || "无法读取文件"}
              </div>
            ) : (
              <iframe
                title={`${displayName} PDF 预览`}
                src={`${pdfBlob.resolvedUrl}#page=${page}`}
                className="h-full min-h-[480px] w-full rounded-xl border border-edge bg-canvas"
              />
            )
          ) : loading ? (
            <div className="py-12 text-center text-[13px] text-ink-3">正在加载第 {page} 页…</div>
          ) : text ? (
            <article className="whitespace-pre-wrap rounded-xl border border-edge/70 bg-canvas p-4 font-sans text-[13px] leading-6 text-ink">
              {text}
            </article>
          ) : (
            <div className="py-12 text-center text-[13px] text-ink-3">
              该页暂无可提取文本，可切换至「PDF 原文视图」查看。
            </div>
          )}
        </div>
      </aside>
    </div>
  );
}
