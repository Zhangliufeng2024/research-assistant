import { useEffect, useRef } from "react";
import { motion } from "framer-motion";
import { FilePreview } from "@/components/chat/FilePreview";
import { useEscapeStack } from "@/hooks/useEscapeStack";

const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/** 工作区文件预览弹窗（R12 P3/C2 退化为遮罩壳）：预览主体在 FilePreview，
 * 候选路径按序回退；与右侧产出 dock 共用。Esc 关闭走层级栈（UI-3），
 * 与 ConfirmDialog / StageRerunModal 同一模式。 */
export function FilePreviewModal({
  paths,
  onClose,
}: {
  paths: string[];
  onClose: () => void;
}) {
  const path = paths[0] ?? "";
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeBtnRef = useRef<HTMLButtonElement>(null);
  const prevFocusRef = useRef<HTMLElement | null>(null);

  useEscapeStack(true, onClose);

  useEffect(() => {
    prevFocusRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    closeBtnRef.current?.focus();
    return () => {
      prevFocusRef.current?.focus?.();
    };
  }, []);

  const handleKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "Tab") return;
    const root = dialogRef.current;
    if (!root) return;
    const focusables = Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR));
    if (focusables.length === 0) {
      e.preventDefault();
      return;
    }
    const first = focusables[0]!;
    const last = focusables[focusables.length - 1]!;
    const active = document.activeElement;
    if (e.shiftKey) {
      if (active === first || !root.contains(active)) {
        e.preventDefault();
        last.focus();
      }
    } else if (active === last || !root.contains(active)) {
      e.preventDefault();
      first.focus();
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-6"
      role="presentation"
      onMouseDown={(e) => {
        // 只有按下点落在遮罩本身才关闭：弹窗内拖选文本后松手落在遮罩上不误关
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <motion.div
        ref={dialogRef}
        initial={{ opacity: 0, scale: 0.97 }}
        animate={{ opacity: 1, scale: 1 }}
        transition={{ duration: 0.15 }}
        className="flex max-h-full w-full max-w-4xl flex-col overflow-hidden rounded-2xl border border-edge bg-surface shadow-card"
        role="dialog"
        aria-modal="true"
        aria-label={`预览 ${path}`}
        onKeyDown={handleKeyDown}
      >
        <div className="flex shrink-0 items-center gap-2 border-b border-edge px-4 py-2.5">
          <span className="min-w-0 flex-1 truncate font-mono text-[12px] text-ink-2">
            {path}
          </span>
          <button
            ref={closeBtnRef}
            type="button"
            onClick={onClose}
            className="rounded-lg p-1.5 text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
            aria-label="关闭预览"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75"
              strokeLinecap="round" className="h-4 w-4" aria-hidden>
              <path d="M18 6 6 18M6 6l12 12" />
            </svg>
          </button>
        </div>

        <FilePreview paths={paths} />
      </motion.div>
    </div>
  );
}
