import { useEffect, useRef, useState } from "react";
import {
  getPermissionModeMeta,
  PERMISSION_MODE_OPTIONS,
  type PermissionMode,
} from "@/lib/permissionMode";

interface PermissionModePickerProps {
  value: PermissionMode;
  onChange: (mode: PermissionMode) => void;
  variant?: "pill" | "cards";
  compact?: boolean;
  disabled?: boolean;
}

function ModeShieldIcon({ mode, className = "h-3.5 w-3.5" }: { mode: PermissionMode; className?: string }) {
  if (mode === "supervised") {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden>
        <path d="M12 3l7 3v6c0 5-3.5 8.5-7 9.5-3.5-1-7-4.5-7-9.5V6l7-3z" />
        <path d="M12 9v4" />
        <path d="M12 16h.01" />
      </svg>
    );
  }
  if (mode === "unattended") {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden>
        <path d="M13 2L4 14h7l-1 8 9-12h-7l1-8z" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden>
      <path d="M12 3l7 3v6c0 5-3.5 8.5-7 9.5-3.5-1-7-4.5-7-9.5V6l7-3z" />
      <path d="m9 12 2 2 4-4" />
    </svg>
  );
}

export function PermissionModePicker({
  value,
  onChange,
  variant = "cards",
  compact = false,
  disabled = false,
}: PermissionModePickerProps) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const current = getPermissionModeMeta(value);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    window.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  if (variant === "pill") {
    return (
      <div ref={rootRef} className="relative shrink-0">
        <button
          type="button"
          disabled={disabled}
          onClick={() => setOpen((v) => !v)}
          aria-haspopup="listbox"
          aria-expanded={open}
          aria-label={`执行权限模式：${current.shortLabel}`}
          title={`执行权限模式：${current.label} — ${current.description}`}
          className={`inline-flex h-8 shrink-0 items-center gap-1 rounded-lg border px-2 text-[12px] font-medium transition-colors disabled:opacity-50 ${
            value === "unattended"
              ? "border-warn/40 bg-warn/10 text-warn hover:bg-warn/15"
              : value === "supervised"
                ? "border-accent/35 bg-accent-tint/60 text-accent-hover dark:text-accent hover:bg-accent-tint"
                : "border-edge bg-surface-2/60 text-ink-2 hover:border-accent/40 hover:text-ink"
          }`}
        >
          <ModeShieldIcon mode={value} className="h-3.5 w-3.5 shrink-0" />
          <span className="max-w-[5.5rem] truncate">{current.shortLabel}</span>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className="h-3 w-3 shrink-0 opacity-70" aria-hidden>
            <path d="m6 9 6 6 6-6" />
          </svg>
        </button>

        {open && (
          <div
            role="listbox"
            aria-label="选择执行权限模式"
            className="absolute bottom-full left-0 z-50 mb-1.5 w-72 rounded-xl border border-edge bg-surface p-1.5 shadow-2xl"
          >
            <div className="px-2 py-1 text-[11px] font-medium text-ink-3">
              执行权限模式（始终保留密钥与系统红线）
            </div>
            <div className="space-y-0.5">
              {PERMISSION_MODE_OPTIONS.map((opt) => {
                const selected = opt.id === value;
                return (
                  <button
                    key={opt.id}
                    type="button"
                    role="option"
                    aria-selected={selected}
                    onClick={() => {
                      onChange(opt.id);
                      setOpen(false);
                    }}
                    className={`flex w-full items-start gap-2 rounded-lg px-2.5 py-2 text-left transition-colors ${
                      selected
                        ? "bg-accent-tint/70 text-accent-hover dark:text-accent"
                        : "text-ink-2 hover:bg-surface-2 hover:text-ink"
                    }`}
                  >
                    <ModeShieldIcon mode={opt.id} className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5">
                        <span className="text-[12px] font-semibold">{opt.shortLabel}</span>
                        <span className="rounded bg-surface-2 px-1.5 py-0.2 text-[10px] text-ink-3">
                          {opt.badge}
                        </span>
                        {selected && <span className="ml-auto text-[11px]">✓</span>}
                      </div>
                      <p className="mt-0.5 text-[11px] leading-snug text-ink-3">
                        {opt.description}
                      </p>
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        )}
      </div>
    );
  }

  return (
    <div
      role="radiogroup"
      aria-label="执行权限模式"
      className={`grid gap-2 ${compact ? "grid-cols-1 sm:grid-cols-3" : "grid-cols-1 sm:grid-cols-3"}`}
    >
      {PERMISSION_MODE_OPTIONS.map((opt) => {
        const selected = opt.id === value;
        return (
          <button
            key={opt.id}
            type="button"
            role="radio"
            aria-checked={selected}
            disabled={disabled}
            data-permission-mode={opt.id}
            onClick={() => onChange(opt.id)}
            className={`flex flex-col rounded-xl border text-left transition-colors disabled:opacity-55 ${
              compact ? "px-3 py-2" : "px-3.5 py-3"
            } ${
              selected
                ? "border-accent bg-accent-tint/60 text-accent-hover dark:text-accent"
                : "border-edge bg-canvas text-ink-2 hover:border-accent/40 hover:text-ink"
            }`}
          >
            <div className="flex items-center gap-1.5">
              <ModeShieldIcon mode={opt.id} className="h-3.5 w-3.5 shrink-0" />
              <span className="text-[12.5px] font-semibold">{opt.shortLabel}</span>
              <span className="ml-auto rounded bg-surface-2 px-1.5 py-0.5 text-[10px] font-medium text-ink-3">
                {opt.badge}
              </span>
            </div>
            <p className={`mt-1 text-ink-3 ${compact ? "text-[11px] leading-snug" : "text-[11.5px] leading-relaxed"}`}>
              {opt.description}
            </p>
          </button>
        );
      })}
    </div>
  );
}
