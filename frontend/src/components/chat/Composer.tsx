import { useEffect, useMemo, useRef, useState } from "react";
import { IconFileText } from "@/components/icons";
import { commandSuggestions, type CommandDef } from "@/lib/commands";
import type { AttachmentRef } from "@/lib/types";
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

/** 输入区：Enter 发送 / Shift+Enter 换行；运行中占位符切换为引导语义。
 * focusSignal 自增时把焦点拉回输入框（草稿入列点击聚焦，R12 P4）。
 * R13-B：onSend 返回非 ok 状态串时恢复草稿——发送失败还清空输入框，
 * 用户只能眼睁睁看着写好的话消失。
 * R16 附件：📎 选择 / 拖拽文件到输入区 / 粘贴截图均可加入待发附件，
 * 上传即时走 REST（chips 展示），随下一条消息一并发送。
 * R18 增强提示词：✨ 调模型把粗略指令扩写成结构化提示词，结果回填输入框
 * 由用户确认后再发送——失败保持原文不动。 */
export function Composer({
  active = true,
  running,
  disabled,
  focusSignal = 0,
  draftSyncTick = 0,
  pendingAttachments,
  attaching,
  draftKey,
  onSend,
  onAttach,
  onRemoveAttachment,
  onEnhance,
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
  /** 会话键（阶段 4 / U-4）：提供时启用每会话草稿持久化——切会话从
   * sessionStore 恢复草稿、输入即写回、发送成功清空。未传则维持原
   * 本地草稿行为（其它宿主不受影响）。 */
  draftKey?: string | null;
  onSend: (text: string) => SendResult | Promise<SendResult>;
  onAttach: (files: File[]) => AttachResult | Promise<AttachResult>;
  onRemoveAttachment: (path: string) => void;
  /** 提示词增强（可选）：未传则不渲染 ✨ 按钮，其它宿主零影响。 */
  onEnhance?: (text: string) => Promise<EnhanceOutcome>;
  /** 运行中停止回调（P0）：传入时在底部输入区提供一键停止（■）按钮。 */
  onStop?: () => void;
}) {
  const [value, setValue] = useState("");
  const [dragOver, setDragOver] = useState(false);
  // 方案 4：命令下拉。输入是「正在敲的命令 token」（/^\/\w*$/）时列出候选；
  // menuOpen=false 表示用户已 Esc 关闭或刚选中，继续打字才重新弹出。
  const [menuOpen, setMenuOpen] = useState(false);
  const [menuIdx, setMenuIdx] = useState(0);
  const ref = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  // 拖拽计数：子元素 dragenter/dragleave 成对触发，用计数抵消抖动
  const dragDepth = useRef(0);
  const draftEnabled = draftKey !== undefined;
  // R18 增强提示词：进行中（按钮转圈禁用）与失败原因（就地提示，原文不动）
  const [enhancing, setEnhancing] = useState(false);
  const [enhanceError, setEnhanceError] = useState("");

  // ---- 每会话草稿（阶段 4）：draftKey 变化 = 切换会话 → 恢复该会话草稿。
  // 会话区常驻后 Composer 不再重挂，恢复完全依赖这里。
  const prevDraftKeyRef = useRef<string | null | undefined>(draftKey);
  const valueRef = useRef(value);
  valueRef.current = value;

  useEffect(() => {
    const prevKey = prevDraftKeyRef.current;
    prevDraftKeyRef.current = draftKey;
    if (!draftEnabled) return;
    const store = useSessionStore.getState();
    const draft = store.getDraft(draftKey ?? null);
    const promotedFromNew =
      prevKey === NEW_DRAFT_KEY &&
      typeof draftKey === "string" &&
      draftKey !== "" &&
      draftKey !== NEW_DRAFT_KEY;
    if (promotedFromNew && !draft && valueRef.current.trim().length > 0) {
      store.setDraft(draftKey, valueRef.current);
      store.clearDraft(NEW_DRAFT_KEY);
      return;
    }
    setValue(draft);
    requestAnimationFrame(() => {
      if (ref.current) {
        ref.current.style.height = "auto";
        if (draft) ref.current.style.height = `${Math.min(ref.current.scrollHeight, 176)}px`;
      }
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draftKey, draftEnabled, draftSyncTick]);

  // 全局发送事件（Ctrl/Cmd+Enter，useHotkeys 分发）：等价点击发送钮；仅在视图可见时生效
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
    // 先乐观清空（打字流畅度优先），失败再原样恢复草稿
    // （光标位置不强求——失败是异常路径，话还在比什么都重要）
    Promise.resolve(onSend(v)).then((r) => {
      if (r !== undefined && r !== "ok") {
        setValue(v);
        if (draftEnabled) useSessionStore.getState().setDraft(draftKey ?? null, v);
      } else if (draftEnabled) {
        useSessionStore.getState().clearDraft(draftKey ?? null);
      }
    });
    setValue("");
    if (draftEnabled) useSessionStore.getState().setDraft(draftKey ?? null, "");
    setMenuOpen(false);
    // 清空后恢复高度
    requestAnimationFrame(() => {
      if (ref.current) ref.current.style.height = "auto";
    });
  }
  // 全局发送事件取最新闭包（ref 透传，监听只挂一次）
  submitRef.current = submit;

  function addFiles(list: FileList | File[] | null) {
    if (!list) return;
    const files = Array.from(list);
    if (files.length === 0) return;
    void Promise.resolve(onAttach(files));
  }

  /** 把当前输入扩写成结构化提示词并回填输入框。
   * 只在成功时改动内容——任何失败都保留原文，用户写好的话绝不能丢。 */
  async function enhance() {
    const v = value.trim();
    if (!v || enhancing || disabled || !onEnhance) return;
    setEnhancing(true);
    setEnhanceError("");
    try {
      const out = await onEnhance(v);
      if (!out.ok) {
        setEnhanceError(out.error);
        return;
      }
      setValue(out.text);
      if (draftEnabled) useSessionStore.getState().setDraft(draftKey ?? null, out.text);
      // 回填后文本变长，重算自适应高度并把光标交还给用户
      requestAnimationFrame(() => {
        if (ref.current) {
          ref.current.style.height = "auto";
          ref.current.style.height = `${Math.min(ref.current.scrollHeight, 176)}px`;
        }
      });
      ref.current?.focus();
    } catch {
      setEnhanceError("提示词增强失败，请重试（您的原文未改动）");
    } finally {
      setEnhancing(false);
    }
  }

  return (
    <div className="px-4 pb-4">
      <div className="mx-auto max-w-3xl">
        <div
          className={`relative flex flex-col rounded-[20px] border bg-surface p-2.5 shadow-composer transition-all duration-150 focus-within:border-accent/55 focus-within:ring-2 focus-within:ring-accent/15 ${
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
          {/* 命令下拉（方案 4）：悬浮于输入框上方；↑↓ 选择、Enter/Tab 补全、
              Esc 关闭、点击直接补全。onMouseDown 抢在 textarea 失焦前执行。 */}
          {menuActive && (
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
                    applySuggestion(c);
                  }}
                  onMouseEnter={() => setMenuIdx(i)}
                  className={`flex w-full items-baseline gap-2.5 px-3.5 py-2 text-left transition-colors ${
                    i === activeIdx ? "bg-surface-2" : ""
                  }`}
                >
                  <span className="shrink-0 font-mono text-[13px] font-medium text-accent-hover dark:text-accent">
                    /{c.name}
                  </span>
                  <span className="min-w-0 flex-1 truncate text-[12px] text-ink-2">
                    {c.description}
                  </span>
                  <span className="shrink-0 font-mono text-[11px] text-ink-3">
                    {c.usage}
                  </span>
                </button>
              ))}
            </div>
          )}
          {/* 待发附件 chips：上传完成即显示，✕ 移除 */}
          {(pendingAttachments.length > 0 || attaching) && (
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
          )}
          <div className="flex items-end gap-2">
            <input
              ref={fileRef}
              type="file"
              multiple
              className="hidden"
              tabIndex={-1}
              onChange={(e) => {
                addFiles(e.target.files);
                e.target.value = ""; // 允许重复选择同一文件
              }}
            />
            {/* R18 增强提示词：把粗略指令扩写成结构化研究提示词（回填后可改） */}
            {onEnhance && (
              <button
                type="button"
                onClick={() => void enhance()}
                disabled={!value.trim() || disabled || enhancing}
                aria-label="增强提示词"
                title="增强提示词：把当前内容扩写成结构化研究指令（结果可再编辑）"
                className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-surface-2 text-ink-3 transition-all hover:text-accent disabled:opacity-40"
              >
                {enhancing ? (
                  <span
                    className="h-4 w-4 animate-spin rounded-full border-2 border-ink-3 border-t-transparent"
                    aria-hidden
                  />
                ) : (
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
                    strokeLinecap="round" strokeLinejoin="round" className="h-4 w-4" aria-hidden>
                    <path d="M12 3l1.9 4.6L18.5 9.5l-4.6 1.9L12 16l-1.9-4.6L5.5 9.5l4.6-1.9z" />
                    <path d="M18.5 15.5l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8z" />
                  </svg>
                )}
              </button>
            )}
            <button
              type="button"
              onClick={() => fileRef.current?.click()}
              disabled={disabled || attaching}
              aria-label="添加附件"
              title="添加附件（也可拖拽或粘贴）"
              className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-surface-2 text-ink-3 transition-all hover:text-accent disabled:opacity-40"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
                strokeLinecap="round" strokeLinejoin="round" className="h-4 w-4" aria-hidden>
                <path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48" />
              </svg>
            </button>
            <textarea
              ref={ref}
              value={value}
              rows={1}
              placeholder={
                running ? "agent 运行中——输入以引导下一步…" : "输入消息，与助手讨论…"
              }
              className="max-h-44 min-h-[38px] min-w-0 flex-1 resize-none bg-transparent px-2.5 py-2 text-[14px] leading-6 outline-none placeholder:text-ink-3"
              onChange={(e) => {
                setValue(e.target.value);
                if (draftEnabled) useSessionStore.getState().setDraft(draftKey ?? null, e.target.value);
                if (enhanceError) setEnhanceError("");
                setMenuOpen(true);
                setMenuIdx(0);
                e.target.style.height = "auto";
                e.target.style.height = `${Math.min(e.target.scrollHeight, 176)}px`;
              }}
              onKeyDown={(e) => {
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
                // 剪贴板带文件（如截图）→ 转附件；纯文本走默认粘贴
                const files = Array.from(e.clipboardData?.files ?? []);
                if (files.length > 0) {
                  e.preventDefault();
                  addFiles(files);
                }
              }}
            />
            {(!running || !onStop || value.trim().length > 0) && (
              <button
                type="button"
                onClick={submit}
                disabled={!value.trim() || disabled || attaching}
                aria-label={running ? "发送引导指令" : "发送消息"}
                className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-xl transition-all duration-150 active:scale-95 ${
                  value.trim() && !disabled && !attaching
                    ? "bg-accent-solid text-on-accent shadow-xs hover:bg-accent-solid-hover"
                    : "bg-surface-2 text-ink-3"
                }`}
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
                  strokeLinecap="round" strokeLinejoin="round" className="h-4 w-4" aria-hidden>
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
                className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-danger-solid text-on-accent shadow-xs transition-all duration-150 hover:bg-danger-solid/90 active:scale-95"
              >
                <svg viewBox="0 0 24 24" fill="currentColor" className="h-3.5 w-3.5" aria-hidden>
                  <rect x="5" y="5" width="14" height="14" rx="2.5" />
                </svg>
              </button>
            )}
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
