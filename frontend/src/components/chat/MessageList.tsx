import { Fragment, useMemo, useState, type RefObject } from "react";
import { IconArrowRight, LogoMark } from "@/components/icons";
import { AssistantBubble, ToolCardRow, UserBubble } from "@/components/chat/MessageBubbles";
import { ThinkingBlock } from "@/components/chat/ThinkingBlock";
import { usePrefsStore } from "@/stores/prefsStore";
import { useWorkspaceStore } from "@/stores/workspaceStore";
import type { MessageOpResult } from "@/lib/messageOps";
import type { ChatItem, ChatState } from "@/lib/types";

export const SUGGESTIONS = [
  "我想探索一个新研究方向，先帮我头脑风暴问题与创新点",
  "看看工作区里的数据或资料，聊聊适合做什么分析与图表",
  "帮我梳理「研究主题」的文献脉络与可行的论文框架",
];

export function WorkspaceProfileEmptyHint({ className = "" }: { className?: string }) {
  const wsInfo = useWorkspaceStore((s) => s.info);
  const savingProfile = useWorkspaceStore((s) => s.savingProfile);

  if (!wsInfo) return null;

  if (wsInfo.profile === "sci_en") {
    return (
      <p
        data-testid="workspace-profile-subtitle"
        className={`max-w-lg text-[12px] text-ink-3 ${className}`}
      >
        当前工作区：国际学术系统（SCI 英文成稿 · 8 源引文核验 · Rebuttal 返修）
      </p>
    );
  }

  if (wsInfo.profile === "cn_eng") {
    return (
      <p
        data-testid="workspace-profile-subtitle"
        className={`max-w-lg text-[12px] text-ink-3 ${className}`}
      >
        当前工作区：中文工程与学术系统（本地资料/规范库 · GB/T 7714 Word 成稿）
      </p>
    );
  }

  return (
    <div
      data-testid="workspace-profile-quick-select"
      className={`flex flex-wrap items-center justify-center gap-2 rounded-2xl border border-edge bg-surface/80 px-3.5 py-2 text-[12px] text-ink-2 shadow-2xs ${className}`}
    >
      <span>选择当前工作区系统：</span>
      <button
        type="button"
        disabled={savingProfile}
        onClick={() => void useWorkspaceStore.getState().setProfile("sci_en").catch(() => {})}
        className="rounded-lg border border-edge bg-canvas px-2.5 py-1 font-medium text-ink transition-colors hover:border-accent/50 hover:text-accent disabled:opacity-50"
      >
        国际学术 · SCI
      </button>
      <button
        type="button"
        disabled={savingProfile}
        onClick={() => void useWorkspaceStore.getState().setProfile("cn_eng").catch(() => {})}
        className="rounded-lg border border-edge bg-canvas px-2.5 py-1 font-medium text-ink transition-colors hover:border-accent/50 hover:text-accent disabled:opacity-50"
      >
        中文工程 · CN
      </button>
    </div>
  );
}

function EmptyHero({ onPick }: { onPick: (text: string) => void }) {
  return (
    <div className="flex h-full flex-col items-center justify-center px-6 py-12 text-center">
      <div className="mb-5 rounded-[18px] bg-surface p-1.5 shadow-card ring-1 ring-edge">
        <LogoMark className="h-11 w-11 rounded-[13px]" />
      </div>
      <div className="text-[11px] font-semibold uppercase tracking-[0.14em] text-accent">
        Research Studio
      </div>
      <h2 className="mt-1.5 text-[24px] font-semibold tracking-[-0.025em] text-ink">
        今天想探索什么 Idea？
      </h2>
      <p className="mt-2 max-w-md text-[14px] leading-6 text-ink-2">
        先自由聊聊想法、拖入数据或文献；思路成熟后，点输入框下方「转为任务」生成任务草稿。
      </p>
      <WorkspaceProfileEmptyHint className="mt-3" />
      <div className="mt-8 flex w-full max-w-xl flex-col gap-2.5">
        {SUGGESTIONS.map((s) => (
          <button
            key={s}
            type="button"
            onClick={() => onPick(s)}
            className="group flex items-center justify-between gap-3 rounded-2xl border border-edge bg-surface px-4 py-3 text-left text-[13.5px] text-ink-2 shadow-card transition-all duration-150 hover:-translate-y-px hover:border-accent/40 hover:text-ink active:translate-y-0"
          >
            <span>{s}</span>
            <IconArrowRight className="h-4 w-4 shrink-0 text-ink-3 transition-transform duration-150 group-hover:translate-x-0.5 group-hover:text-accent" />
          </button>
        ))}
      </div>
    </div>
  );
}

/* ---------- 迭代2：过程聚合（查看过程 N 项） ---------- */

interface Segment {
  /** 用户消息条目（每段起点；首个回复前无用户消息时为 undefined）。 */
  user: { item: ChatItem & { kind: "user" }; idx: number } | null;
  /** 段内正文气泡（无 channel 的 text）。 */
  texts: Array<{ item: ChatItem & { kind: "text" }; idx: number }>;
  /** 段内过程证据（工具卡 + thought/plan channel 文本）。 */
  process: Array<{ item: ChatItem; idx: number }>;
}

/** 按「用户消息 →（过程+正文）」切段；items 保序，段边界即用户消息。 */
export function segmentItems(items: ChatItem[]): Segment[] {
  const segments: Segment[] = [];
  let current: Segment = { user: null, texts: [], process: [] };
  for (let i = 0; i < items.length; i++) {
    const item = items[i]!;
    if (item.kind === "user") {
      if (current.user || current.texts.length || current.process.length) {
        segments.push(current);
      }
      current = { user: { item, idx: i }, texts: [], process: [] };
      continue;
    }
    if (item.kind === "tool") {
      current.process.push({ item, idx: i });
    } else if (item.kind === "text" && (item.channel === "thought" || item.channel === "plan")) {
      current.process.push({ item, idx: i });
    } else if (item.kind === "text") {
      current.texts.push({ item, idx: i });
    }
  }
  if (current.user || current.texts.length || current.process.length) {
    segments.push(current);
  }
  return segments;
}

/** 合并同一段内的正文中转短句：tool 之间补空行、同轮 thought 穿插直接拼接。 */
export function mergeSegmentTexts(
  entries: Segment["texts"],
  items: ChatItem[],
): { text: string; idx: number; partial: boolean } | null {
  if (entries.length === 0) return null;
  let merged = entries[0]!.item.text;
  for (let i = 1; i < entries.length; i++) {
    const prev = entries[i - 1]!;
    const curr = entries[i]!;
    const hasToolBetween = items
      .slice(prev.idx + 1, curr.idx)
      .some((it) => it.kind === "tool");
    if (
      hasToolBetween &&
      merged.length > 0 &&
      curr.item.text.length > 0 &&
      !merged.endsWith("\n") &&
      !curr.item.text.startsWith("\n")
    ) {
      merged += "\n\n";
    }
    merged += curr.item.text;
  }
  const last = entries[entries.length - 1]!;
  return {
    text: merged,
    idx: last.idx,
    partial: entries.some((e) => Boolean(e.item.partial)),
  };
}

/** 段内过程渲染器：工具卡 + 思考/规划块（与内联渲染同一套组件）。 */
function ProcessItems({
  chat,
  entries,
  sessionKey,
  onOpenFile,
}: {
  chat: ChatState;
  entries: Segment["process"];
  sessionKey: string;
  onOpenFile: (path: string) => void;
}) {
  const lastIdx = chat.items.length - 1;
  return (
    <div className="space-y-2">
      {entries.map(({ item, idx }) => {
        if (item.kind === "tool") {
          const card = chat.cards[item.ref];
          if (!card) return null;
          return <ToolCardRow key={`${sessionKey}-p-${idx}`} card={card} onOpenFile={onOpenFile} />;
        }
        if (item.kind === "text" && (item.channel === "thought" || item.channel === "plan")) {
          return (
            <ThinkingBlock
              key={`${sessionKey}-p-${idx}`}
              text={item.text}
              running={chat.phase === "running" && idx === lastIdx}
              variant={item.channel}
            />
          );
        }
        return null;
      })}
    </div>
  );
}

/** 「查看过程 N 项」折叠入口：简洁档把过程证据收进段尾折叠区。 */
function ProcessGroup({
  count,
  children,
  running,
}: {
  count: number;
  children: React.ReactNode;
  running: boolean;
}) {
  const [open, setOpen] = useState(false);
  return (
    <div>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="flex items-center gap-2 rounded-full border border-edge bg-surface px-3 py-1 text-[12px] font-medium text-ink-2 shadow-2xs transition-all hover:border-accent/40 hover:text-ink"
      >
        <span
          className={`h-1.5 w-1.5 rounded-full ${running ? "animate-pulse bg-warn" : "bg-accent"}`}
          aria-hidden
        />
        {open ? "收起过程" : `查看过程 ${count} 项`}
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75"
          strokeLinecap="round" strokeLinejoin="round"
          className={`h-3 w-3 text-ink-3 transition-transform ${open ? "rotate-90" : ""}`} aria-hidden>
          <path d="m9 18 6-6-6-6" />
        </svg>
      </button>
      {open && <div className="mt-2">{children}</div>}
    </div>
  );
}

/** 聊天流：用户气泡 / 助手文本 / 工具卡，按 items 顺序渲染。
 *
 * R14-N：滚动容器 ref 由 usePinnedScroll 提供（贴底跟随 + 回底 pill），
 * 本组件只负责把 ref 挂到真实 overflow 元素上。
 * R14-R：每类气泡是 React.memo 组件（memo 边界见 MessageBubbles.tsx 头注），
 * map 回调里禁止给它们传内联闭包——回调一律来自 ChatView 的 useCallback。
 * 迭代2 过程聚合：简洁档（minimal）下每段（用户消息→下一用户消息）的过程
 * 证据（工具卡+思考块）收进段尾「查看过程 N 项」折叠区——正文干净、过程
 * 可溯；标准/调试档保持逐项内联（观察执行过程）。
 */
export function MessageList({
  chat,
  containerRef,
  opsEnabled,
  onOpenFile,
  onPickSuggestion,
  onCopyMessage,
  onRegenerate,
  onEditSubmit,
  onLaunchIdea,
}: {
  chat: ChatState;
  containerRef: RefObject<HTMLDivElement>;
  /** false=流式进行中，隐藏消息操作钮（regenerate/edit 此刻会被 busy 拒绝）。 */
  opsEnabled: boolean;
  onOpenFile: (path: string) => void;
  onPickSuggestion: (text: string) => void;
  onCopyMessage: (text: string) => void;
  onRegenerate: (idx: number) => void;
  onEditSubmit: (idx: number, newText: string) => Promise<MessageOpResult>;
  onLaunchIdea?: (text: string) => void;
}) {
  const verbosity = usePrefsStore((s) => s.verbosity);
  const streaming = chat.phase === "running" && !chat.approval;
  const lastIdx = chat.items.length - 1;
  const groupProcess = verbosity === "minimal";
  const sessionKey = chat.sessionId || "draft";

  // 简洁档切段（memo：items 未变不重算）
  const segments = useMemo(
    () => (groupProcess ? segmentItems(chat.items) : null),
    [groupProcess, chat.items],
  );

  if (groupProcess && segments) {
    return (
      <div ref={containerRef} className="h-full overflow-y-auto">
        {chat.items.length === 0 ? (
          <EmptyHero onPick={onPickSuggestion} />
        ) : (
          <div className="mx-auto flex max-w-3xl flex-col gap-5 px-5 py-6">
            {segments.map((seg, si) => (
              <div key={`${sessionKey}-seg-${si}`} className="flex flex-col gap-3">
                {seg.user && (
                  <UserBubble
                    key={`${sessionKey}-u-${seg.user.idx}`}
                    text={seg.user.item.text}
                    steer={seg.user.item.steer}
                    attachments={seg.user.item.attachments}
                    idx={seg.user.idx}
                    opsEnabled={opsEnabled}
                    onCopyMessage={onCopyMessage}
                    onOpenFile={onOpenFile}
                    onEditSubmit={onEditSubmit}
                  />
                )}
                {(() => {
                  const merged = mergeSegmentTexts(seg.texts, chat.items);
                  if (!merged) return null;
                  return (
                    <AssistantBubble
                      key={`${sessionKey}-t-${merged.idx}`}
                      text={merged.text}
                      showCursor={streaming && merged.idx === lastIdx}
                      partial={merged.partial}
                      idx={merged.idx}
                      opsEnabled={opsEnabled}
                      onCopyMessage={onCopyMessage}
                      onRegenerate={onRegenerate}
                      onLaunchIdea={onLaunchIdea}
                    />
                  );
                })()}
                {seg.process.length > 0 && (
                  <ProcessGroup
                    key={`${sessionKey}-pg-${si}`}
                    count={seg.process.length}
                    running={chat.phase === "running" && si === segments.length - 1}
                  >
                    <ProcessItems
                      chat={chat}
                      entries={seg.process}
                      sessionKey={sessionKey}
                      onOpenFile={onOpenFile}
                    />
                  </ProcessGroup>
                )}
              </div>
            ))}

            {streaming && chat.items[chat.items.length - 1]?.kind !== "text" && (
              <StreamingDots />
            )}
          </div>
        )}
      </div>
    );
  }

  return (
    <div ref={containerRef} className="h-full overflow-y-auto">
      {chat.items.length === 0 ? (
        <EmptyHero onPick={onPickSuggestion} />
      ) : (
        <div className="mx-auto flex max-w-3xl flex-col gap-5 px-5 py-6">
          {chat.items.map((item, i) => {
            if (item.kind === "user") {
              return (
                <UserBubble
                  key={`${sessionKey}-${item.t}-${i}`}
                  text={item.text}
                  steer={item.steer}
                  attachments={item.attachments}
                  idx={i}
                  opsEnabled={opsEnabled}
                  onCopyMessage={onCopyMessage}
                  onOpenFile={onOpenFile}
                  onEditSubmit={onEditSubmit}
                />
              );
            }
            if (item.kind === "tool") {
              const card = chat.cards[item.ref];
              if (!card) return null;
              return (
                <ToolCardRow
                  key={`${sessionKey}-${item.t}-${i}`}
                  card={card}
                  onOpenFile={onOpenFile}
                />
              );
            }
            // R17 思考链分级：thought/plan channel 走 L1 折叠容器，不进正文气泡
            if (item.kind === "text" && (item.channel === "thought" || item.channel === "plan")) {
              return (
                <ThinkingBlock
                  key={`${sessionKey}-${item.t}-${i}`}
                  text={item.text}
                  running={chat.phase === "running" && i === lastIdx}
                  variant={item.channel}
                />
              );
            }
            return (
              <AssistantBubble
                key={`${sessionKey}-${item.t}-${i}`}
                text={item.text}
                showCursor={streaming && i === lastIdx}
                partial={item.partial}
                idx={i}
                opsEnabled={opsEnabled}
                onCopyMessage={onCopyMessage}
                onRegenerate={onRegenerate}
                onLaunchIdea={onLaunchIdea}
              />
            );
          })}

          {streaming && chat.items[chat.items.length - 1]?.kind !== "text" && (
            <StreamingDots />
          )}
        </div>
      )}
    </div>
  );
}

function StreamingDots() {
  return (
    <div className="flex gap-3">
      <LogoMark className="mt-0.5 h-7 w-7 shrink-0 rounded-lg shadow-sm" />
      <div className="flex items-center gap-1.5 pt-2">
        {[0, 1, 2].map((d) => (
          <Fragment key={d}>
            <span
              className="h-1.5 w-1.5 animate-bounce rounded-full bg-ink-3"
              style={{ animationDelay: `${d * 0.15}s` }}
            />
          </Fragment>
        ))}
        <span className="ml-1 text-[12px] text-ink-3">思考中</span>
      </div>
    </div>
  );
}
