import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { useAuthedBlobUrl } from "@/hooks/useAuthedBlobUrl";
import { Markdown } from "@/components/Markdown";

const IMAGE_EXT = /\.(png|jpe?g|gif|webp)$/i;
const TEXT_OR_DOCX_EXT =
  /\.(txt|md|markdown|rst|py|js|mjs|cjs|ts|tsx|jsx|json|csv|tsv|bib|log|yaml|yml|tex|html|htm|css|scss|xml|toml|ini|cfg|conf|sh|bat|ps1|sql|docx)$/i;

type TextPayload = { kind: "text" | "markdown"; content: string; truncated: boolean; size: number };

function isTextPayload(val: unknown): val is TextPayload {
  return (
    typeof val === "object" &&
    val !== null &&
    typeof (val as { content?: unknown }).content === "string"
  );
}

/** 判断路径是否走文本 JSON 预览通道（与后端 _TEXT_EXTENSIONS + .docx + 无扩展名一致）。 */
function isTextPreviewPath(p: string): boolean {
  const base = p.split(/[\\/]/).pop() ?? "";
  if (TEXT_OR_DOCX_EXT.test(base)) return true;
  return !base.includes(".");
}

/** 行内文件预览主体（R12 P3/C2 从 FilePreviewModal 抽出）：
 * 图片/PDF 内嵌，文本类走 /api/workspace/file JSON 通道。
 * *paths* 是候选路径序列（candidatePreviewPaths 的产物，anchor 优先）：
 * 文本加载失败或图片 404 时自动尝试下一条，全部失败才报错。
 * 弹窗（FilePreviewModal）与右侧产出 dock（ArtifactsPanel）共用。 */
export function FilePreview({ paths }: { paths: string[] }) {
  const key = paths.join("\n");
  const [idx, setIdx] = useState(0);
  const [payload, setPayload] = useState<TextPayload | null>(null);
  const [binaryFallback, setBinaryFallback] = useState(false);
  const [error, setError] = useState("");

  // 候选序列变化：从头尝试
  useEffect(() => {
    setIdx(0);
    setPayload(null);
    setBinaryFallback(false);
    setError("");
  }, [key]);

  const path = paths[Math.min(idx, Math.max(paths.length - 1, 0))] ?? "";
  const fileUrl = `/api/workspace/file?path=${encodeURIComponent(path)}`;
  const isImage = IMAGE_EXT.test(path);
  const isPdf = /\.pdf$/i.test(path);
  const isTextLike = !isImage && !isPdf && isTextPreviewPath(path);
  const isBinaryDownloadOnly = !isImage && !isPdf && !isTextLike;
  const hasMore = idx + 1 < paths.length;

  /** 当前候选不可用：前进到下一条；耗尽则落错误态。 */
  const advance = useCallback(
    (msg: string) => {
      if (idx + 1 < paths.length) {
        setIdx(idx + 1);
        setPayload(null);
        setBinaryFallback(false);
        setError("");
      } else {
        setError(msg || "加载失败");
      }
    },
    [idx, paths.length],
  );

  const blobState = useAuthedBlobUrl(path && (isImage || isPdf) ? fileUrl : null);

  useEffect(() => {
    if (!path || (!isImage && !isPdf) || !blobState.error) return;
    advance(isImage ? "图片加载失败" : blobState.error);
  }, [path, isImage, isPdf, blobState.error, advance]);

  useEffect(() => {
    if (!path || !isTextLike) return;
    let alive = true;
    setPayload(null);
    setBinaryFallback(false);
    setError("");
    api
      .get<unknown>(fileUrl)
      .then((d) => {
        if (!alive) return;
        if (isTextPayload(d)) {
          setPayload(d);
        } else {
          setBinaryFallback(true);
        }
      })
      .catch((e: Error) => {
        if (!alive) return;
        advance(e.message || "加载失败");
      });
    return () => {
      alive = false;
    };
  }, [path, fileUrl, isTextLike, advance]);

  if (!path) {
    return <div className="min-h-0 flex-1 overflow-auto p-4 text-sm text-danger">没有可预览的路径</div>;
  }

  return (
    <div className="min-h-0 flex-1 overflow-auto p-4">
      {error && <div className="text-sm text-danger">{error}</div>}
      {!error && isImage && (
        blobState.resolvedUrl ? (
          <img
            src={blobState.resolvedUrl}
            alt={path}
            className="mx-auto max-w-full rounded-xl"
            onError={() => advance("图片加载失败")}
          />
        ) : blobState.loading && !hasMore ? (
          <div className="py-10 text-center text-sm text-ink-3">加载中…</div>
        ) : null
      )}
      {!error && isPdf && (
        blobState.resolvedUrl ? (
          <iframe src={blobState.resolvedUrl} title={path} className="h-[70vh] w-full rounded-xl border border-edge" />
        ) : (
          <div className="py-10 text-center text-sm text-ink-3">加载中…</div>
        )
      )}
      {!error && isTextLike && !binaryFallback && payload && (
        <>
          {payload.kind === "markdown" || /\.(md|markdown)$/i.test(path) ? (
            <div className="max-w-none overflow-auto">
              <Markdown>{payload.content}</Markdown>
            </div>
          ) : (
            <pre className="whitespace-pre-wrap font-mono text-[13px] leading-6">
              {payload.content}
            </pre>
          )}
          {payload.truncated && (
            <div className="mt-3 text-center text-[11px] text-ink-3">
              —— 内容过长，仅显示头部 ——
            </div>
          )}
        </>
      )}
      {!error && isTextLike && !binaryFallback && !payload && (
        <div className="py-10 text-center text-sm text-ink-3">加载中…</div>
      )}
      {!error && (isBinaryDownloadOnly || binaryFallback) && (
        <div className="flex flex-col items-center justify-center gap-3 py-10 text-center">
          <div className="text-sm text-ink-2">
            该文件类型为二进制格式（<span className="font-mono">{path.split(/[\\/]/).pop()}</span>），不支持文本预览。
          </div>
          <button
            type="button"
            onClick={() =>
              void api
                .download(`${fileUrl}&download=1`, path.split(/[\\/]/).pop() || "download.bin")
                .catch((e) => setError(e instanceof Error ? e.message : "下载失败"))
            }
            className="rounded-xl border border-edge bg-surface px-3.5 py-2 text-[13px] font-medium hover:bg-surface-2"
          >
            下载文件
          </button>
        </div>
      )}
    </div>
  );
}
