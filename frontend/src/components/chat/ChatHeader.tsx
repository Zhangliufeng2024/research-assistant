import { useEffect, useRef, useState } from "react";
import type { ChatState } from "@/lib/types";
import type { Verbosity } from "@/stores/prefsStore";
import { BudgetBar } from "@/components/chat/BudgetBar";

const PHASE_DOT: Record<string, string> = {
  running: "bg-warn animate-pulse",
  error: "bg-danger",
};

const VERBOSITY_NEXT: Record<Verbosity, Verbosity> = {
  minimal: "standard",
  standard: "debug",
  debug: "minimal",
};

const VERBOSITY_LABEL: Record<Verbosity, string> = {
  minimal: "简洁",
  standard: "标准",
  debug: "调试",
};

export function ChatHeader({
  showExpandButton,
  onExpandSidebar,
  onNewChat,
  phase,
  title,
  filesActive,
  derivedArtifactsCount,
  onToggleFilesPanel,
  budget,
  verbosity,
  onChangeVerbosity,
}: {
  showExpandButton: boolean;
  onExpandSidebar: () => void;
  onNewChat: () => void;
  phase: ChatState["phase"];
  title: string;
  filesActive: boolean;
  derivedArtifactsCount: number;
  onToggleFilesPanel: () => void;
  budget: ChatState["budget"];
  verbosity: Verbosity;
  onChangeVerbosity: (next: Verbosity) => void;
}) {
  const [moreOpen, setMoreOpen] = useState(false);
  const moreRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!moreOpen) return;
    const onDown = (ev: MouseEvent) => {
      if (moreRef.current && !moreRef.current.contains(ev.target as Node)) {
        setMoreOpen(false);
      }
    };
    window.addEventListener("mousedown", onDown);
    return () => window.removeEventListener("mousedown", onDown);
  }, [moreOpen]);

  return (
    <header className="flex h-[52px] shrink-0 items-center gap-2.5 border-b border-edge/80 bg-canvas/85 px-5 backdrop-blur-md">
      {showExpandButton && (
        <>
          <button
            type="button"
            onClick={onExpandSidebar}
            title="展开侧栏（Ctrl+B）"
            aria-label="展开侧栏"
            className="rounded-lg p-1.5 text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
          >
            <svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.75"
              strokeLinecap="round"
              strokeLinejoin="round"
              className="h-4 w-4"
              aria-hidden
            >
              <rect x="3" y="4" width="18" height="16" rx="2" />
              <path d="M9 4v16" />
            </svg>
          </button>

          <button
            type="button"
            onClick={onNewChat}
            title="新建对话（Ctrl+Shift+O）"
            className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-edge bg-surface px-2 py-1 text-[12px] font-medium text-ink transition-colors hover:border-accent/40 hover:text-accent"
          >
            <svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              className="h-3.5 w-3.5"
              aria-hidden
            >
              <path d="M12 5v14M5 12h14" />
            </svg>
            <span>新建对话</span>
          </button>
        </>
      )}

      {PHASE_DOT[phase] && (
        <span className={`h-2 w-2 shrink-0 rounded-full ${PHASE_DOT[phase]}`} />
      )}

      <span className="min-w-0 truncate text-[14px] font-semibold tracking-[-0.015em] text-ink">
        {title}
      </span>

      <div className="ml-auto flex shrink-0 items-center gap-2">
        <button
          type="button"
          onClick={onToggleFilesPanel}
          title="产出文件面板（Ctrl+I）"
          aria-label="产出文件"
          aria-pressed={filesActive}
          className={`relative flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-[12px] font-medium transition-all active:scale-[0.98] ${
            filesActive
              ? "border-accent/40 bg-accent-tint text-accent"
              : "border-edge bg-surface text-ink-2 hover:border-accent/40 hover:text-ink"
          }`}
        >
          <span>文件</span>
          {derivedArtifactsCount > 0 && (
            <span className="rounded-md bg-accent-tint px-1.5 py-px font-mono text-[11px] font-semibold tabular-nums text-accent">
              {derivedArtifactsCount}
            </span>
          )}
        </button>

        {/* 更多诊断/高级菜单（收纳 BudgetBar / 过程档位） */}
        <div ref={moreRef} className="relative">
          <button
            type="button"
            onClick={() => setMoreOpen((v) => !v)}
            aria-expanded={moreOpen}
            aria-label="更多选项"
            title="更多选项与用量"
            className="flex h-7 w-7 items-center justify-center rounded-lg border border-edge bg-surface text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
          >
            <svg viewBox="0 0 24 24" fill="currentColor" className="h-3.5 w-3.5" aria-hidden>
              <circle cx="5" cy="12" r="1.75" />
              <circle cx="12" cy="12" r="1.75" />
              <circle cx="19" cy="12" r="1.75" />
            </svg>
          </button>

          {moreOpen && (
            <div className="absolute right-0 top-full z-30 mt-1.5 w-64 overflow-hidden rounded-2xl border border-edge bg-surface p-2 shadow-2xl">
              {budget && (
                <div className="mb-2 rounded-xl bg-canvas p-2.5">
                  <div className="mb-1.5 text-[11px] font-medium text-ink-3">本会话消耗</div>
                  <BudgetBar budget={budget} />
                </div>
              )}

              <button
                type="button"
                onClick={() => onChangeVerbosity(VERBOSITY_NEXT[verbosity])}
                className="flex w-full items-center justify-between rounded-xl px-3 py-2 text-left text-[13px] text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
              >
                <span>过程细节档位</span>
                <span className="rounded-md bg-surface-2 px-1.5 py-0.5 text-[11px] font-medium text-ink">
                  {VERBOSITY_LABEL[verbosity]}
                </span>
              </button>
            </div>
          )}
        </div>
      </div>
    </header>
  );
}
