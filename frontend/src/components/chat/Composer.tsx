import { useEffect, useMemo, useRef, useState } from "react";
import { IconBolt } from "@/components/icons";
import { PermissionModePicker } from "@/components/PermissionModePicker";
import type { PermissionMode } from "@/lib/permissionMode";
import {
  ComposerAttachmentChips,
  ComposerCommandMenu,
  ComposerMentionsPopover,
  ComposerModelPicker,
} from "@/components/chat/ComposerMentions";
import {
  DRAFT_DEBOUNCE_MS,
  useComposerMentions,
  writeDraftBounded,
} from "@/components/chat/useComposerMentions";
import { commandSuggestions, type CommandDef } from "@/lib/commands";
import type { ModelOption } from "@/lib/modelHistory";
import type { AttachmentRef } from "@/lib/types";
import { useEscapeStack } from "@/hooks/useEscapeStack";
import { EVENT_COMPOSER_SEND } from "@/hooks/useHotkeys";
import { NEW_DRAFT_KEY, useSessionStore } from "@/stores/sessionStore";

/** 发送结果串（与 chatStore.send 对齐）；undefined 视同成功。 */
type SendResult = "ok" | "empty" | "offline" | void;

/** 附加结果串（与 chatStore.attachFiles 对齐）。 */
type AttachResult = "ok" | "empty" | "offline" | "limit" | void;

/** 提示词增强结果：ok 带回扩写文本，否则带中文失败原因（原文一律不动）。 */
export type EnhanceOutcome =
  | { ok: true; text: string }
  | { ok: false; error: string };

/** 双行卡片式 Agent 命令栏（对齐 Claude Cowork / Codex / Antigravity）：
 * - 上层：待发附件 chips + 全宽自适应输入框（Enter 发送 / Shift+Enter 换行）；
 * - 下层左侧：工作目录选择器胶囊（紧邻输入语境）+ 附件 + 增强提示词；
 * - 下层右侧：已配置模型快速切换 + 发送 / 运行态引导 / 红色停止按钮。 */
export function Composer({
  active = true,
  running,
  disabled,
  focusSignal = 0,
  draftSyncTick = 0,
  pendingAttachments,
  attaching,
  draftKey,
  workspaceName,
  workspacePath,
  onPickWorkspace,
  currentModel,
  modelOptions = [],
  modelSwitching = false,
  configured,
  onSelectModel,
  onOpenModelSettings,
  permissionMode,
  onPermissionModeChange,
  centered = false,
  onSend,
  onAttach,
  onRemoveAttachment,
  onEnhance,
  onLaunchIdea,
  onStop,
}: {
  active?: boolean;
  running: boolean;
  disabled?: boolean;
  focusSignal?: number;
  draftSyncTick?: number;
  pendingAttachments: AttachmentRef[];
  /** 附件上传进行中：发送钮一并禁用（避免消息先于附件引用发出） */
  attaching: boolean;
  /** 会话键（阶段 4 / U-4）：提供时启用每会话草稿持久化 */
  draftKey?: string | null;
  /** 当前工作目录名与完整路径（迁入输入框左下角工具栏）。 */
  workspaceName?: string;
  workspacePath?: string;
  onPickWorkspace?: () => void;
  /** 当前生效模型及已配置模型列表（迁入输入框右下角工具栏）。 */
  currentModel?: string;
  modelOptions?: ModelOption[];
  modelSwitching?: boolean;
  configured?: boolean | null;
  onSelectModel?: (model: string) => void | Promise<void>;
  onOpenModelSettings?: () => void;
  permissionMode?: PermissionMode;
  onPermissionModeChange?: (mode: PermissionMode) => void;
  /** 空白新会话居中首屏模式：去掉底部固定外边距。 */
  centered?: boolean;
  onSend: (text: string) => SendResult | Promise<SendResult>;
  onAttach: (files: File[]) => AttachResult | Promise<AttachResult>;
  onRemoveAttachment: (path: string) => void;
  /** 提示词增强（可选）：未传则不渲染 ✨ 按钮，其它宿主零影响。 */
  onEnhance?: (text: string) => Promise<EnhanceOutcome>;
  /** 一键落地执行（可选）：传入当前草稿文本并打开执行配置弹窗。 */
  onLaunchIdea?: (draftText: string) => void;
  /** 运行中停止回调（P0）：传入时在底部输入区提供一键停止（■）按钮。 */
  onStop?: () => void;
}) {
  const [value, setValue] = useState("");
  const [dragOver, setDragOver] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [menuIdx, setMenuIdx] = useState(0);
  const ref = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const dragDepth = useRef(0);
  const draftEnabled = draftKey !== undefined;
  const [enhancing, setEnhancing] = useState(false);
  const [enhanceError, setEnhanceError] = useState("");

  // ---- 每会话草稿恢复（300ms 防抖写盘 + 切会话前刷盘） ----
  const prevDraftKeyRef = useRef<string | null | undefined>(draftKey);
  const valueRef = useRef(value);
  valueRef.current = value;
  const draftTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pendingDraftRef = useRef<{ key: string | null; value: string } | null>(null);

  const flushPendingDraft = () => {
    if (draftTimerRef.current !== null) {
      clearTimeout(draftTimerRef.current);
      draftTimerRef.current = null;
    }
    const pending = pendingDraftRef.current;
    if (pending) {
      pendingDraftRef.current = null;
      writeDraftBounded(pending.key, pending.value);
    }
  };

  const scheduleDraftSave = (key: string | null, nextVal: string) => {
    pendingDraftRef.current = { key, value: nextVal };
    if (draftTimerRef.current !== null) clearTimeout(draftTimerRef.current);
    draftTimerRef.current = setTimeout(() => {
      draftTimerRef.current = null;
      const pending = pendingDraftRef.current;
      if (pending) {
        pendingDraftRef.current = null;
        writeDraftBounded(pending.key, pending.value);
      }
    }, DRAFT_DEBOUNCE_MS);
  };

  useEffect(() => () => flushPendingDraft(), []);

  useEffect(() => {
    const prevKey = prevDraftKeyRef.current;
    prevDraftKeyRef.current = draftKey;
    if (!draftEnabled) return;
    const store = useSessionStore.getState();
    const promotedFromNew =
      prevKey === NEW_DRAFT_KEY &&
      typeof draftKey === "string" &&
      draftKey !== "" &&
      draftKey !== NEW_DRAFT_KEY;
    if (promotedFromNew) {
      if (draftTimerRef.current !== null) {
        clearTimeout(draftTimerRef.current);
        draftTimerRef.current = null;
      }
      pendingDraftRef.current = null;
      const draft = store.getDraft(draftKey ?? null);
      if (!draft && valueRef.current.trim().length > 0) {
        writeDraftBounded(draftKey, valueRef.current);
        store.clearDraft(NEW_DRAFT_KEY);
        return;
      }
    } else if (prevKey !== draftKey) {
      flushPendingDraft();
    }
    const draft = store.getDraft(draftKey ?? null);
    setValue(draft);
    requestAnimationFrame(() => {
      if (ref.current) {
        ref.current.style.height = "auto";
        if (draft) ref.current.style.height = `${Math.min(ref.current.scrollHeight, 176)}px`;
      }
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draftKey, draftEnabled, draftSyncTick]);

  // 全局发送事件（Ctrl/Cmd+Enter）
  const submitRef = useRef<() => void>(() => {});
  useEffect(() => {
    if (!active) return;
    const onSendEvent = () => submitRef.current();
    window.addEventListener(EVENT_COMPOSER_SEND, onSendEvent);
    return () => window.removeEventListener(EVENT_COMPOSER_SEND, onSendEvent);
  }, [active]);

  const suggestions = useMemo(
    () => (menuOpen ? commandSuggestions(value) : []),
    [menuOpen, value],
  );
  const menuActive = suggestions.length > 0;
  const activeIdx = menuIdx < suggestions.length ? menuIdx : 0;

  useEscapeStack(menuActive, () => setMenuOpen(false));

  const {
    mentionActive,
    mentionLoading,
    mentionCandidates,
    activeMentionIdx,
    setMentionIdx,
    setCursorPos,
    applyMention,
    handleMentionKeyDown,
    resetMentionOnInput,
  } = useComposerMentions({
    value,
    menuActive,
    onInsertMention: (nextValue, nextCursor) => {
      setValue(nextValue);
      if (draftEnabled) scheduleDraftSave(draftKey ?? null, nextValue);
      requestAnimationFrame(() => {
        if (ref.current) {
          ref.current.focus();
          ref.current.setSelectionRange(nextCursor, nextCursor);
        }
      });
    },
  });

  function applySuggestion(c: CommandDef) {
    setValue(`/${c.name} `);
    setMenuOpen(false);
    requestAnimationFrame(() => ref.current?.focus());
  }

  useEffect(() => {
    if (focusSignal > 0) ref.current?.focus();
  }, [focusSignal]);

  function submit() {
    const v = value.trim();
    if (!v || disabled || attaching) return;
    const startDraftKey = prevDraftKeyRef.current;
    if (draftTimerRef.current !== null) {
      clearTimeout(draftTimerRef.current);
      draftTimerRef.current = null;
    }
    pendingDraftRef.current = null;
    Promise.resolve(onSend(v)).then((r) => {
      if (r !== undefined && r !== "ok") {
        if (prevDraftKeyRef.current === startDraftKey && valueRef.current === "") {
          setValue(v);
          if (draftEnabled) writeDraftBounded(draftKey ?? null, v);
        }
      } else if (draftEnabled) {
        useSessionStore.getState().clearDraft(draftKey ?? null);
      }
    });
    setValue("");
    if (draftEnabled) writeDraftBounded(draftKey ?? null, "");
    setMenuOpen(false);
    requestAnimationFrame(() => {
      if (ref.current) ref.current.style.height = "auto";
    });
  }
  submitRef.current = submit;

  function addFiles(list: FileList | File[] | null) {
    if (!list) return;
    const files = Array.from(list);
    if (files.length === 0) return;
    void Promise.resolve(onAttach(files));
  }

  async function enhance() {
    const v = value.trim();
    if (!v || enhancing || disabled || !onEnhance) return;
    const startDraftKey = prevDraftKeyRef.current;
    const startValue = v;
    setEnhancing(true);
    setEnhanceError("");
    try {
      const out = await onEnhance(v);
      if (prevDraftKeyRef.current !== startDraftKey || valueRef.current.trim() !== startValue) {
        return;
      }
      if (!out.ok) {
        setEnhanceError(out.error);
        return;
      }
      setValue(out.text);
      if (draftEnabled) {
        if (draftTimerRef.current !== null) {
          clearTimeout(draftTimerRef.current);
          draftTimerRef.current = null;
        }
        pendingDraftRef.current = null;
        writeDraftBounded(draftKey ?? null, out.text);
      }
      requestAnimationFrame(() => {
        if (ref.current) {
          ref.current.style.height = "auto";
          ref.current.style.height = `${Math.min(ref.current.scrollHeight, 176)}px`;
        }
      });
      ref.current?.focus();
    } catch {
      if (prevDraftKeyRef.current !== startDraftKey || valueRef.current.trim() !== startValue) {
        return;
      }
      setEnhanceError("提示词增强失败，请重试（您的原文未改动）");
    } finally {
      setEnhancing(false);
    }
  }

  const showModelPicker = Boolean(onSelectModel || onOpenModelSettings || currentModel);

  return (
    <div className={centered ? "w-full" : "px-4 pb-4"}>
      <div className={centered ? "mx-auto w-full max-w-3xl" : "mx-auto max-w-3xl"}>
        <div
          className={`relative flex flex-col rounded-[20px] border bg-surface px-3 pb-2.5 pt-2.5 shadow-composer transition-all duration-150 focus-within:border-accent/55 focus-within:ring-2 focus-within:ring-accent/15 ${
            dragOver ? "border-accent bg-accent-tint/50" : "border-edge"
          }`}
          onDragEnter={(e) => {
            e.preventDefault();
            dragDepth.current += 1;
            setDragOver(true);
          }}
          onDragOver={(e) => e.preventDefault()}
          onDragLeave={(e) => {
            e.preventDefault();
            dragDepth.current -= 1;
            if (dragDepth.current <= 0) {
              dragDepth.current = 0;
              setDragOver(false);
            }
          }}
          onDrop={(e) => {
            e.preventDefault();
            dragDepth.current = 0;
            setDragOver(false);
            addFiles(e.dataTransfer?.files ?? null);
          }}
        >
          {mentionActive && (
            <ComposerMentionsPopover
              loading={mentionLoading}
              candidates={mentionCandidates}
              activeIdx={activeMentionIdx}
              onHover={setMentionIdx}
              onSelect={applyMention}
            />
          )}

          {menuActive && (
            <ComposerCommandMenu
              suggestions={suggestions}
              activeIdx={activeIdx}
              onHover={setMenuIdx}
              onSelect={applySuggestion}
            />
          )}

          <ComposerAttachmentChips
            pendingAttachments={pendingAttachments}
            attaching={attaching}
            onRemoveAttachment={onRemoveAttachment}
          />

          {/* 上行：全宽文本输入区 */}
          <textarea
            ref={ref}
            value={value}
            rows={centered ? 2 : 1}
            placeholder={
              running ? "agent 运行中——输入以引导下一步…" : "输入消息，与助手讨论…"
            }
            className="max-h-44 min-h-[38px] w-full resize-none bg-transparent px-1 py-1 text-[14px] leading-6 outline-none placeholder:text-ink-3"
            onChange={(e) => {
              setValue(e.target.value);
              resetMentionOnInput(e.target.selectionStart);
              if (draftEnabled) scheduleDraftSave(draftKey ?? null, e.target.value);
              if (enhanceError) setEnhanceError("");
              setMenuOpen(true);
              setMenuIdx(0);
              e.target.style.height = "auto";
              e.target.style.height = `${Math.min(e.target.scrollHeight, 176)}px`;
            }}
            onClick={(e) => {
              setCursorPos((e.target as HTMLTextAreaElement).selectionStart);
            }}
            onKeyDown={(e) => {
              if (handleMentionKeyDown(e)) return;
              if (menuActive) {
                if (e.key === "ArrowDown") {
                  e.preventDefault();
                  setMenuIdx((i) => (i + 1) % suggestions.length);
                  return;
                }
                if (e.key === "ArrowUp") {
                  e.preventDefault();
                  setMenuIdx((i) => (i - 1 + suggestions.length) % suggestions.length);
                  return;
                }
                if (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing)) {
                  e.preventDefault();
                  applySuggestion(suggestions[activeIdx]!);
                  return;
                }
                if (e.key === "Escape") {
                  e.preventDefault();
                  e.stopPropagation();
                  setMenuOpen(false);
                  return;
                }
              }
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                submit();
              }
            }}
            onPaste={(e) => {
              const files = Array.from(e.clipboardData?.files ?? []);
              if (files.length > 0) {
                e.preventDefault();
                addFiles(files);
              }
            }}
          />

          <input
            ref={fileRef}
            type="file"
            multiple
            className="hidden"
            tabIndex={-1}
            onChange={(e) => {
              addFiles(e.target.files);
              e.target.value = "";
            }}
          />

          {/* 下行工具栏：左（工作目录 / 附件 / 增强）｜ 右（已配置模型 / 发送 / 停止） */}
          <div className="mt-1.5 flex items-center justify-between gap-2 pt-0.5">
            <div className="flex min-w-0 items-center gap-1.5">
              {workspaceName && onPickWorkspace && (
                <button
                  type="button"
                  onClick={onPickWorkspace}
                  title={`工作目录：${workspacePath || workspaceName}（点击更换）`}
                  aria-label={`工作目录：${workspaceName}`}
                  className="inline-flex max-w-[9rem] shrink-0 items-center gap-1.5 rounded-lg border border-edge/80 bg-canvas/70 px-2.5 py-1 font-mono text-[11.5px] text-ink-2 transition-colors hover:border-accent/40 hover:text-accent sm:max-w-[11rem]"
                >
                  <svg
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.75"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    className="h-3.5 w-3.5 shrink-0 text-accent"
                    aria-hidden
                  >
                    <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z" />
                  </svg>
                  <span className="truncate">{workspaceName}</span>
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
              )}

              {permissionMode && onPermissionModeChange && (
                <PermissionModePicker
                  value={permissionMode}
                  onChange={onPermissionModeChange}
                  variant="pill"
                  disabled={disabled}
                />
              )}

              <button
                type="button"
                onClick={() => fileRef.current?.click()}
                disabled={disabled || attaching}
                aria-label="添加附件"
                title="添加附件（也可拖拽或粘贴）"
                className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-ink-3 transition-colors hover:bg-surface-2 hover:text-accent disabled:opacity-40"
              >
                <svg
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  className="h-4 w-4"
                  aria-hidden
                >
                  <path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48" />
                </svg>
              </button>

              {onEnhance && (
                <button
                  type="button"
                  onClick={() => void enhance()}
                  disabled={!value.trim() || disabled || enhancing}
                  aria-label="增强提示词"
                  title="增强提示词：把当前内容扩写成结构化研究指令（结果可再编辑）"
                  className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-ink-3 transition-colors hover:bg-surface-2 hover:text-accent disabled:opacity-40"
                >
                  {enhancing ? (
                    <span
                      className="h-4 w-4 animate-spin rounded-full border-2 border-ink-3 border-t-transparent"
                      aria-hidden
                    />
                  ) : (
                    <svg
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="2"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      className="h-4 w-4"
                      aria-hidden
                    >
                      <path d="M12 3l1.9 4.6L18.5 9.5l-4.6 1.9L12 16l-1.9-4.6L5.5 9.5l4.6-1.9z" />
                      <path d="M18.5 15.5l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8z" />
                    </svg>
                  )}
                </button>
              )}

              {onLaunchIdea && (
                <>
                  <span className="mx-0.5 h-4 w-px shrink-0 bg-edge/80" aria-hidden />
                  <button
                    type="button"
                    disabled={running || disabled}
                    onClick={() => onLaunchIdea(value.trim())}
                    aria-label="一键落地"
                    title={
                      running
                        ? "等待当前回复完成后可一键落地"
                        : "从当前对话或草稿提炼执行方案并一键启动落地"
                    }
                    className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-accent/30 bg-accent-tint/75 px-2 py-1 text-[12px] font-medium text-accent transition-all hover:border-accent/55 hover:bg-accent-tint active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-45 disabled:hover:border-accent/30 disabled:hover:bg-accent-tint/75 disabled:active:scale-100"
                  >
                    <IconBolt className="h-3.5 w-3.5 shrink-0" />
                    <span className="sm:hidden">落地</span>
                    <span className="hidden sm:inline">一键落地</span>
                  </button>
                </>
              )}
            </div>

            <div className="flex shrink-0 items-center gap-1.5">
              {showModelPicker && (
                <ComposerModelPicker
                  currentModel={currentModel}
                  modelOptions={modelOptions}
                  modelSwitching={modelSwitching}
                  configured={configured}
                  running={running}
                  onSelectModel={onSelectModel}
                  onOpenModelSettings={onOpenModelSettings}
                />
              )}

              {(!running || !onStop || value.trim().length > 0) && (
                <button
                  type="button"
                  onClick={submit}
                  disabled={!value.trim() || disabled || attaching}
                  aria-label={running ? "发送引导指令" : "发送消息"}
                  className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-xl transition-all duration-150 active:scale-95 ${
                    value.trim() && !disabled && !attaching
                      ? "bg-accent-solid text-on-accent shadow-xs hover:bg-accent-solid-hover"
                      : "bg-surface-2 text-ink-3"
                  }`}
                >
                  <svg
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    className="h-4 w-4"
                    aria-hidden
                  >
                    <path d="M12 19V5" />
                    <path d="m5 12 7-7 7 7" />
                  </svg>
                </button>
              )}

              {running && onStop && (
                <button
                  type="button"
                  onClick={onStop}
                  aria-label="停止生成"
                  title="停止当前回合（Ctrl+.）"
                  className="flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-danger-solid text-on-accent shadow-xs transition-all duration-150 hover:bg-danger-solid/90 active:scale-95"
                >
                  <svg viewBox="0 0 24 24" fill="currentColor" className="h-3.5 w-3.5" aria-hidden>
                    <rect x="5" y="5" width="14" height="14" rx="2.5" />
                  </svg>
                </button>
              )}
            </div>
          </div>
        </div>

        <div
          className={`mt-1 text-center text-[11px] ${
            enhanceError ? "text-danger" : "text-ink-3/80"
          }`}
        >
          {enhanceError ||
            (running
              ? "Enter 引导下一步 · Shift+Enter 换行 · Ctrl+. 停止"
              : "Enter 发送 · / 命令 · 拖拽或粘贴文件")}
        </div>
      </div>
    </div>
  );
}
