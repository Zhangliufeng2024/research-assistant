import { memo, useRef, useState, type ComponentPropsWithoutRef } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import rehypeHighlight from "rehype-highlight";
import rehypeKatex from "rehype-katex";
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

const MARKDOWN_COMPONENTS: Components = {
  pre: CodePre,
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
