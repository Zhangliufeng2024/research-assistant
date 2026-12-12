import { useEffect, useRef, useState } from "react";
import { IconFileText } from "@/components/icons";
import type { CommandDef } from "@/lib/commands";
import type { ModelOption } from "@/lib/modelHistory";
import type { AttachmentRef } from "@/lib/types";
import { useEscapeStack } from "@/hooks/useEscapeStack";
import type { MentionCandidate } from "@/components/chat/useComposerMentions";

export function ComposerMentionsPopover({
  loading,
  candidates,
  activeIdx,
  onHover,
  onSelect,
}: {
  loading: boolean;
  candidates: MentionCandidate[];
  activeIdx: number;
  onHover: (idx: number) => void;
  onSelect: (candidate: MentionCandidate) => void;
}) {
  return (
    <div
      role="listbox"
      aria-label="引用资料与研究主张"
      className="absolute bottom-full left-0 right-0 z-30 mb-2 max-h-64 overflow-y-auto rounded-xl border border-edge bg-surface shadow-card"
    >
      <div className="border-b border-edge/60 px-3.5 py-1.5 text-[11px] font-medium text-ink-3">
        引用项目资料或研究主张
      </div>
      {loading && candidates.length === 0 ? (
        <div className="px-3.5 py-2.5 text-[12px] text-ink-3">正在加载资料与主张…</div>
      ) : candidates.length === 0 ? (
        <div className="px-3.5 py-2.5 text-[12px] text-ink-3">未找到匹配的资料或主张</div>
      ) : (
        candidates.map((item, i) => (
          <button
            key={item.key}
            type="button"
            role="option"
            aria-selected={i === activeIdx}
            onMouseDown={(e) => {
              e.preventDefault();
              onSelect(item);
            }}
            onMouseEnter={() => onHover(i)}
            className={`flex w-full items-center gap-2.5 px-3.5 py-2 text-left transition-colors ${
              i === activeIdx ? "bg-surface-2" : ""
            }`}
          >
            <span
              className={`shrink-0 rounded px-1.5 py-0.5 font-mono text-[10px] font-medium ${
                item.kind === "source"
                  ? "bg-accent-tint text-accent-hover dark:text-accent"
                  : "bg-ok/15 text-ok"
              }`}
            >
              {item.kind === "source" ? "资料" : "主张"}
            </span>
            <span className="min-w-0 flex-1 truncate text-[13px] text-ink">{item.label}</span>
            <span className="shrink-0 text-[11px] text-ink-3">{item.sublabel}</span>
          </button>
        ))
      )}
    </div>
  );
}

export function ComposerCommandMenu({
  suggestions,
  activeIdx,
  onHover,
  onSelect,
}: {
  suggestions: CommandDef[];
  activeIdx: number;
  onHover: (idx: number) => void;
  onSelect: (cmd: CommandDef) => void;
}) {
  return (
    <div
      role="listbox"
      aria-label="可用命令"
      className="absolute bottom-full left-0 right-0 z-30 mb-2 overflow-hidden rounded-xl border border-edge bg-surface shadow-card"
    >
      {suggestions.map((c, i) => (
        <button
          key={c.name}
          type="button"
          role="option"
          aria-selected={i === activeIdx}
          onMouseDown={(e) => {
            e.preventDefault();
            onSelect(c);
          }}
          onMouseEnter={() => onHover(i)}
          className={`flex w-full items-baseline gap-2.5 px-3.5 py-2 text-left transition-colors ${
            i === activeIdx ? "bg-surface-2" : ""
          }`}
        >
          <span className="shrink-0 font-mono text-[13px] font-medium text-accent-hover dark:text-accent">
            /{c.name}
          </span>
          <span className="min-w-0 flex-1 truncate text-[12px] text-ink-2">{c.description}</span>
          <span className="shrink-0 font-mono text-[11px] text-ink-3">{c.usage}</span>
        </button>
      ))}
    </div>
  );
}

export function ComposerAttachmentChips({
  pendingAttachments,
  attaching,
  onRemoveAttachment,
}: {
  pendingAttachments: AttachmentRef[];
  attaching: boolean;
  onRemoveAttachment: (path: string) => void;
}) {
  if (pendingAttachments.length === 0 && !attaching) return null;
  return (
    <div className="mb-1.5 flex w-full flex-wrap gap-1.5 border-b border-edge/60 px-1 pb-2">
      {attaching && (
        <span className="flex items-center gap-1 rounded-lg border border-edge bg-surface-2 px-2 py-0.5 text-[11px] text-ink-3">
          <span className="h-3 w-3 animate-spin rounded-full border-2 border-ink-3 border-t-transparent" />
          上传中…
        </span>
      )}
      {pendingAttachments.map((a) => (
        <span
          key={a.path}
          className="flex items-center gap-1.5 rounded-lg border border-accent/25 bg-accent-tint/70 px-2.5 py-1 font-mono text-[11px] font-medium text-accent"
        >
          <IconFileText className="h-3.5 w-3.5 shrink-0" />
          <span className="max-w-[12rem] truncate">{a.name}</span>
          <button
            type="button"
            aria-label={`移除附件 ${a.name}`}
            onClick={() => onRemoveAttachment(a.path)}
            className="ml-0.5 text-accent/70 transition-colors hover:text-danger"
          >
            ✕
          </button>
        </span>
      ))}
    </div>
  );
}

export function ComposerModelPicker({
  currentModel,
  modelOptions,
  modelSwitching,
  configured,
  running,
  onSelectModel,
  onOpenModelSettings,
}: {
  currentModel?: string;
  modelOptions: ModelOption[];
  modelSwitching: boolean;
  configured?: boolean | null;
  running: boolean;
  onSelectModel?: (model: string) => void | Promise<void>;
  onOpenModelSettings?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [filter, setFilter] = useState("");
  const menuRef = useRef<HTMLDivElement>(null);

  useEscapeStack(open, () => setOpen(false));

  useEffect(() => {
    if (!open) {
      setFilter("");
      return;
    }
    const onDown = (ev: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(ev.target as Node)) {
        setOpen(false);
      }
    };
    window.addEventListener("mousedown", onDown);
    return () => {
      window.removeEventListener("mousedown", onDown);
    };
  }, [open]);

  const modelLabel = currentModel?.trim()
    ? currentModel.trim()
    : configured === false
      ? "配置模型"
      : "未选模型";

  return (
    <div ref={menuRef} className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        disabled={modelSwitching}
        aria-label="切换模型"
        aria-expanded={open}
        aria-haspopup="menu"
        title={currentModel ? `当前模型：${currentModel}` : "选择或配置模型"}
        className="inline-flex max-w-[9rem] items-center gap-1 rounded-lg px-2 py-1 text-[12px] text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink disabled:opacity-50"
      >
        <span className="truncate font-medium">{modelLabel}</span>
        <svg
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
          className="h-3 w-3 shrink-0 text-ink-3"
          aria-hidden
        >
          <path d="m6 9 6 6 6-6" />
        </svg>
      </button>

      {open && (
        <div
          role="menu"
          data-testid="model-switcher-menu"
          className="absolute bottom-full right-0 z-30 mb-2 w-64 overflow-hidden rounded-2xl border border-edge bg-surface p-1.5 shadow-2xl"
        >
          <div className="px-2.5 py-1 text-[11px] font-medium text-ink-3">已配置的模型</div>
          {modelOptions.length > 8 && (
            <div className="px-1.5 pb-1.5">
              <input
                type="search"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
                placeholder="筛选模型…"
                aria-label="筛选模型"
                className="w-full rounded-lg border border-edge bg-canvas px-2.5 py-1 text-[12px] outline-none placeholder:text-ink-3 focus:border-accent/60"
              />
            </div>
          )}
          {modelOptions.length === 0 ? (
            <div className="px-2.5 py-2 text-[12px] text-ink-3">
              尚未配置模型，请前往设置页添加
            </div>
          ) : (
            <div className="max-h-56 space-y-0.5 overflow-y-auto">
              {modelOptions
                .filter((opt) => {
                  const q = filter.trim().toLowerCase();
                  return !q || opt.id.toLowerCase().includes(q);
                })
                .map((opt) => {
                  const activeModel = opt.id === currentModel;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      role="menuitem"
                      disabled={running || modelSwitching}
                      onClick={() => {
                        setOpen(false);
                        if (!activeModel) void onSelectModel?.(opt.id);
                      }}
                      className={`flex w-full items-center justify-between gap-2 rounded-xl px-2.5 py-1.5 text-left text-[12.5px] transition-colors disabled:opacity-50 ${
                        activeModel
                          ? "bg-accent-tint text-accent font-medium"
                          : "text-ink hover:bg-surface-2"
                      }`}
                    >
                      <span className="min-w-0 truncate">{opt.id}</span>
                      <span className="flex shrink-0 items-center gap-1.5">
                        {opt.badge && (
                          <span className="rounded-md bg-surface-2 px-1.5 py-px text-[10.5px] text-ink-3">
                            {opt.badge}
                          </span>
                        )}
                        {activeModel && <span aria-hidden>✓</span>}
                      </span>
                    </button>
                  );
                })}
            </div>
          )}
          {onOpenModelSettings && (
            <>
              <div className="my-1 border-t border-edge/60" />
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setOpen(false);
                  onOpenModelSettings();
                }}
                className="flex w-full items-center justify-between rounded-xl px-2.5 py-1.5 text-left text-[12px] text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
              >
                <span>管理模型与接口…</span>
                <span aria-hidden>→</span>
              </button>
            </>
          )}
        </div>
      )}
    </div>
  );
}
