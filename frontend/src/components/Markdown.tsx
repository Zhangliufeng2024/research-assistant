import { memo, useRef, useState, type ComponentPropsWithoutRef } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import rehypeHighlight from "rehype-highlight";
import rehypeKatex from "rehype-katex";
import { useAuthedBlobUrl } from "@/hooks/useAuthedBlobUrl";
import { copyText } from "@/lib/clipboard";

const REMARK_PLUGINS = [remarkGfm, remarkMath];
const REHYPE_PLUGINS = [
  rehypeKatex,
  [rehypeHighlight, { detect: true, ignoreMissing: true }] as [
    typeof rehypeHighlight,
    { detect: boolean; ignoreMissing: boolean },
  ],
];

function CodePre({ children, ...rest }: ComponentPropsWithoutRef<"pre">) {
  const preRef = useRef<HTMLPreElement>(null);
  const [copied, setCopied] = useState(false);

  async function handleCopy() {
    const text = preRef.current?.textContent ?? "";
    if (!text) return;
    const ok = await copyText(text);
    if (ok) {
      setCopied(true);
      setTimeout(() => setCopied(false), 1600);
    }
  }

  return (
    <div className="group/code relative my-3">
      <button
        type="button"
        onClick={() => void handleCopy()}
        aria-label="复制代码"
        className="absolute right-2 top-2 z-10 rounded-md border border-edge bg-surface/90 px-2 py-0.5 text-[11px] font-medium text-ink-2 opacity-0 backdrop-blur-xs transition-opacity hover:border-accent/40 hover:text-ink focus:opacity-100 group-hover/code:opacity-100"
      >
        {copied ? "已复制" : "复制"}
      </button>
      <pre ref={preRef} {...rest}>
        {children}
      </pre>
    </div>
  );
}

const IMG_CLS =
  "my-3 mx-auto block max-h-[560px] max-w-full rounded-xl border border-edge bg-white object-contain shadow-xs";

function MarkdownImage({
  src,
  alt,
  className,
  ...rest
}: ComponentPropsWithoutRef<"img">) {
  const isAuthedApi = Boolean(src && src.startsWith("/api/"));
  const blobState = useAuthedBlobUrl(isAuthedApi ? src ?? null : null);

  if (!src) return null;
  if (!isAuthedApi) {
    return (
      <img
        src={src}
        alt={alt ?? ""}
        className={className ? `${IMG_CLS} ${className}` : IMG_CLS}
        {...rest}
      />
    );
  }
  if (blobState.error) {
    return (
      <span className="my-2 inline-block rounded-lg border border-edge bg-surface-2 px-2.5 py-1 text-[12px] text-ink-3">
        图片加载失败{alt ? `：${alt}` : ""}
      </span>
    );
  }
  if (!blobState.resolvedUrl) {
    return (
      <span className="my-2 inline-block rounded-lg bg-surface-2 px-2.5 py-1 text-[12px] text-ink-3">
        图片加载中…
      </span>
    );
  }
  return (
    <img
      src={blobState.resolvedUrl}
      alt={alt ?? ""}
      className={className ? `${IMG_CLS} ${className}` : IMG_CLS}
      {...rest}
    />
  );
}

const MARKDOWN_COMPONENTS: Components = {
  pre: CodePre,
  img: MarkdownImage,
  table: ({ children, ...rest }) => (
    <div className="my-3 overflow-x-auto">
      <table {...rest}>{children}</table>
    </div>
  ),
  a: ({ href, children, ...rest }) => {
    const isExternal = Boolean(href && /^https?:\/\//i.test(href));
    return (
      <a
        href={href}
        {...(isExternal ? { target: "_blank", rel: "noopener noreferrer" } : {})}
        {...rest}
      >
        {children}
      </a>
    );
  },
};

/** 学术 Markdown 渲染（D7）：GFM 表格 + KaTeX 公式 + 代码高亮。
 * memo 化：流式更新时仅文本变化的气泡重渲染。 */
export const Markdown = memo(function Markdown({ children }: { children: string }) {
  return (
    <div className="prose-ra">
      <ReactMarkdown
        remarkPlugins={REMARK_PLUGINS}
        rehypePlugins={REHYPE_PLUGINS}
        components={MARKDOWN_COMPONENTS}
      >
        {children}
      </ReactMarkdown>
    </div>
  );
});
