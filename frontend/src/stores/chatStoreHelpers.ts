/* chatStore 纯状态迁移、流式合帧与历史同步辅助模块。 */
import * as apiMod from "@/lib/api";
import { api } from "@/lib/api";
import {
  applyApprovalResponse,
  applySendFailure,
  historyToItems,
  reduceChat,
} from "@/lib/protocolChat";
import type {
  AttachmentRef,
  ChatItem,
  ChatState,
  HistoryMessage,
  ServerFrame,
  SessionSummary,
} from "@/lib/types";
import type { MessageOpResult } from "@/lib/messageOps";
import { wsConnected } from "@/lib/ws";
import { NEW_DRAFT_KEY, useSessionStore } from "@/stores/sessionStore";

export const MAX_USER_LENGTH = 8_000;
export const MAX_STEER_LENGTH = 2_000;
/** 单条消息附件上限（与服务端 ATTACHMENTS_MAX 对齐） */
export const MAX_ATTACHMENTS = 8;
/** 断线自动重连上限：约 0.8+1.6+3.2+6.4+8+8 ≈ 28s 后放弃转手动 */
export const MAX_RECONNECT_ATTEMPTS = 6;
/** 流式增量合帧窗口（ms） */
export const COALESCE_MS = 50;

export const OFFLINE_CONNECT_ERROR =
  "无法建立与服务端的连接——请重启应用；若反复出现请把日志发给开发者";

export interface PromoteOptions {
  prompt?: string;
  workflowId?: string;
  title?: string;
  includeContext?: boolean;
  handoffMode?: "plan" | "summary";
  dataFiles?: string[];
}

export function buildPromotePayload(
  opts?: string | PromoteOptions,
): Record<string, unknown> {
  if (typeof opts === "string") return { prompt: opts };
  if (!opts) return {};
  return {
    ...(opts.prompt ? { prompt: opts.prompt } : {}),
    ...(opts.workflowId ? { workflow_id: opts.workflowId } : {}),
    ...(opts.title ? { title: opts.title } : {}),
    ...(opts.includeContext !== undefined ? { include_context: opts.includeContext } : {}),
    ...(opts.handoffMode ? { handoff_mode: opts.handoffMode } : {}),
    ...(opts.dataFiles?.length ? { data_files: opts.dataFiles } : {}),
  };
}

export function computeReconnectDelay(attempts: number): number {
  return Math.min(800 * 2 ** attempts, 8_000);
}

export function applyResyncItems(
  chat: ChatState,
  sid: string,
  syncedItems: ChatItem[],
): ChatState | null {
  if (chat.sessionId !== sid) return null;
  // 空闲/终态直接以服务端历史为准；运行中仅在服务端历史不少于本地条数时覆盖，避免抹掉尚未落盘的当轮提问
  if (chat.phase !== "running" || syncedItems.length >= chat.items.length) {
    return { ...chat, items: syncedItems };
  }
  return null;
}

export function applyCommandError(
  chat: ChatState,
  commandText: string,
  errorText: string,
): ChatState {
  const now = Date.now();
  return {
    ...chat,
    items: [
      ...chat.items,
      { kind: "user" as const, text: commandText, t: now, command: true },
      { kind: "text" as const, text: errorText, t: now },
    ],
  };
}

export function applyOfflineError(chat: ChatState, commandSend: boolean): ChatState {
  return commandSend
    ? { ...chat, error: OFFLINE_CONNECT_ERROR }
    : applySendFailure(chat, OFFLINE_CONNECT_ERROR);
}

export function rollbackOptimisticItem(
  chat: ChatState,
  target: ChatItem,
): ChatState | null {
  const idx = chat.items.lastIndexOf(target);
  if (idx === -1) return null;
  const items = chat.items.slice();
  items.splice(idx, 1);
  return { ...chat, items };
}

export function buildSendFrame(
  text: string,
  commandSend: boolean,
  atts: AttachmentRef[],
): Record<string, unknown> {
  const frame: Record<string, unknown> = commandSend
    ? { action: "command", text }
    : { action: "user", text: text.slice(0, MAX_USER_LENGTH) };
  if (!commandSend && atts.length) frame.attachments = atts;
  return frame;
}

export function applyLocalTruncate(chat: ChatState, keepLocalIdx: number): ChatState {
  return {
    ...chat,
    items: chat.items.slice(0, keepLocalIdx),
    phase: "idle",
    error: null,
    stopReason: null,
    finishedAt: null,
  };
}

export function applyApprovalQueueResponse(chat: ChatState, apprId: string): ChatState {
  const nextBase = applyApprovalResponse(chat);
  if (!Array.isArray(chat.approvals)) return nextBase;
  const idx = chat.approvals.findIndex((item) => item.id === apprId);
  const next =
    idx >= 0
      ? [...chat.approvals.slice(0, idx), ...chat.approvals.slice(idx + 1)]
      : chat.approvals.slice(1);
  return {
    ...nextBase,
    approvals: next,
    approval: next[0] ?? null,
  };
}

/* ---- 流式增量合帧（R14-S）：至多每 ~50ms 批量写入一次 store ---- */
export interface DeltaCoalescer {
  push(delta: string, channel: "thought" | "plan" | undefined): void;
  flush(): void;
  discard(): void;
}

export function createDeltaCoalescer(
  applyFrame: (frame: {
    type: "text";
    delta: string;
    channel?: "thought" | "plan";
  }) => void,
  windowMs: number = COALESCE_MS,
): DeltaCoalescer {
  let pendingDeltas: string[] = [];
  let pendingChannel: "thought" | "plan" | undefined = undefined;
  let flushTimer: ReturnType<typeof setTimeout> | null = null;

  function flush(): void {
    if (flushTimer !== null) {
      clearTimeout(flushTimer);
      flushTimer = null;
    }
    if (pendingDeltas.length === 0) return;
    const merged = pendingDeltas.join("");
    const channel = pendingChannel;
    pendingDeltas = [];
    pendingChannel = undefined;
    applyFrame({
      type: "text",
      delta: merged,
      ...(channel ? { channel } : {}),
    });
  }

  function discard(): void {
    if (flushTimer !== null) {
      clearTimeout(flushTimer);
      flushTimer = null;
    }
    pendingDeltas = [];
    pendingChannel = undefined;
  }

  function push(delta: string, channel: "thought" | "plan" | undefined): void {
    if (pendingDeltas.length > 0 && channel !== pendingChannel) {
      flush();
    }
    pendingChannel = channel;
    pendingDeltas.push(delta);
    if (flushTimer === null) {
      flushTimer = setTimeout(flush, windowMs);
    }
  }

  return { push, flush, discard };
}

export function applyCoalescedTextFrame(
  chat: ChatState,
  frame: { type: "text"; delta: string; channel?: "thought" | "plan" },
): ChatState {
  return reduceChat(chat, frame);
}

export function isHttp4xx(err: unknown): boolean {
  if (Object.prototype.hasOwnProperty.call(apiMod, "ApiError")) {
    const ApiErrorCtor = (
      apiMod as { ApiError?: new (...args: never[]) => Error & { status: number } }
    ).ApiError;
    if (typeof ApiErrorCtor === "function" && err instanceof ApiErrorCtor) {
      return err.status >= 400 && err.status < 500;
    }
  }
  if (
    typeof err === "object" &&
    err !== null &&
    "status" in err &&
    typeof (err as { status: unknown }).status === "number"
  ) {
    const status = (err as { status: number }).status;
    return status >= 400 && status < 500;
  }
  const msgText = err instanceof Error ? err.message : String(err);
  return /^HTTP 4/.test(msgText);
}

/** R16 真替换：把某条本地用户气泡映射到 history.json 的物理下标。 */
export async function locateUserHistoryIndex(
  sid: string,
  items: ChatItem[],
  idx: number,
): Promise<number | null | "error"> {
  let k = 0; // 目标气泡之前的真实用户气泡数 = 它自己的 0 基序号
  for (let i = 0; i < idx; i++) {
    const it = items[i];
    if (it?.kind === "user" && !it.steer && !it.command) k += 1;
  }
  try {
    const hist = await api.get<{ messages: HistoryMessage[] }>(
      `/api/chat/sessions/${encodeURIComponent(sid)}`,
    );
    const msgs = hist.messages || [];
    const userIdxs: number[] = [];
    msgs.forEach((m, i) => {
      if (m.role === "user") userIdxs.push(i);
    });
    const histIdx = userIdxs[k];
    return histIdx === undefined ? null : histIdx;
  } catch (err) {
    if (isHttp4xx(err)) return null; // 404 已删等
    return "error";
  }
}

/** 服务端截断到前 keep 条；HTTP 4xx 归 null（运行中冲突/已删等）。 */
export async function truncateHistory(
  sid: string,
  keep: number,
): Promise<"ok" | null | "error"> {
  try {
    await api.post(`/api/chat/sessions/${encodeURIComponent(sid)}/truncate`, {
      keep,
    });
    return "ok";
  } catch (err) {
    if (isHttp4xx(err)) return null;
    return "error";
  }
}

/** 编辑重发前先 PATCH 原用户消息文本，保持服务端审计轨迹与文档契约一致。 */
export async function patchHistoryUserMessage(
  sid: string,
  histIdx: number,
  text: string,
): Promise<"ok" | null | "error"> {
  try {
    await api.patch(
      `/api/chat/sessions/${encodeURIComponent(sid)}/messages/${histIdx}`,
      { text },
    );
    return "ok";
  } catch (err) {
    if (isHttp4xx(err)) return null;
    return "error";
  }
}

/** 清理 attachFiles 懒建目录失败/被取代时的残留草稿与服务端空目录。 */
export function migrateDraftToNewSession(newSid: string): void {
  const sessionStore = useSessionStore.getState();
  const draft = sessionStore.getDraft(NEW_DRAFT_KEY);
  if (draft) {
    sessionStore.setDraft(newSid, draft);
  }
  sessionStore.clearDraft(NEW_DRAFT_KEY);
}

export function cleanupAttachmentSessionDraft(
  createdSid: string,
  restoreDraft: boolean,
): void {
  const sessionStore = useSessionStore.getState();
  if (restoreDraft) {
    const savedDraft = sessionStore.getDraft(createdSid);
    if (savedDraft && !sessionStore.getDraft(NEW_DRAFT_KEY)) {
      sessionStore.setDraft(NEW_DRAFT_KEY, savedDraft);
    }
  }
  sessionStore.clearSession(createdSid);
}

export function isReplayHistoryGap(
  msg: ServerFrame,
  attachAfter: number | undefined,
): boolean {
  return (
    msg.type === "replay_begin" &&
    attachAfter !== undefined &&
    typeof msg.first_seq === "number" &&
    msg.first_seq > attachAfter + 1
  );
}

export function extractCoalescableText(
  msg: ServerFrame,
  phase: ChatState["phase"],
): { delta: string; channel: "thought" | "plan" | undefined } | null {
  if (
    msg.type === "text" &&
    typeof msg.delta === "string" &&
    msg.delta &&
    phase === "running"
  ) {
    const channel =
      msg.channel === "thought" || msg.channel === "plan"
        ? msg.channel
        : undefined;
    return { delta: msg.delta, channel };
  }
  return null;
}

export async function fetchResyncItems(sid: string): Promise<ChatItem[] | null> {
  try {
    const hist = await api.get<{ messages?: HistoryMessage[] }>(
      `/api/chat/sessions/${encodeURIComponent(sid)}`,
    );
    return historyToItems(hist?.messages || []);
  } catch {
    return null;
  }
}

export interface HistoryReplaceContext {
  sid: string | null;
  items: ChatItem[];
  localIdx: number;
  prompt: string;
  attachments: AttachmentRef[];
  patchText?: string;
  isStale: () => boolean;
  isRunning: () => boolean;
  discardDeltas: () => void;
  applyTruncate: (localIdx: number) => void;
  sendResend: (
    text: string,
    opts: { attachments: AttachmentRef[] },
  ) => Promise<"ok" | "empty" | "offline">;
}

/** 复用于 regenerateMessage / editAndResend 的真替换执行体（定位→可选 PATCH→截断→本地裁剪→重发）。 */
export async function runHistoryReplace(
  ctx: HistoryReplaceContext,
): Promise<MessageOpResult> {
  const { sid, items, localIdx, prompt, attachments, patchText } = ctx;
  if (!sid || !wsConnected("chat")) {
    return await ctx.sendResend(prompt, { attachments });
  }
  const histIdx = await locateUserHistoryIndex(sid, items, localIdx);
  if (ctx.isStale()) return "empty";
  if (ctx.isRunning()) return "busy";
  if (histIdx === null) return "empty";
  if (histIdx === "error") return "offline";

  if (patchText !== undefined) {
    const patched = await patchHistoryUserMessage(sid, histIdx, patchText);
    if (ctx.isStale()) return "empty";
    if (ctx.isRunning()) return "busy";
    if (patched === null) return "empty";
    if (patched === "error") return "offline";
  }

  const cut = await truncateHistory(sid, histIdx);
  if (ctx.isStale()) return "empty";
  if (ctx.isRunning()) return "busy";
  if (cut === null) return "empty";
  if (cut === "error") return "offline";

  ctx.discardDeltas();
  ctx.applyTruncate(localIdx);
  return await ctx.sendResend(prompt, { attachments });
}

export async function uploadAttachmentBatch(
  sid: string,
  batch: File[],
): Promise<AttachmentRef[]> {
  const form = new FormData();
  for (const f of batch) form.append("files", f, f.name);
  const res = await api.upload<{ files: AttachmentRef[] }>(
    `/api/chat/sessions/${encodeURIComponent(sid)}/attachments`,
    form,
  );
  return res.files || [];
}

export function resolveResyncGapSeq(msg: ServerFrame, currentLastSeq: number): number {
  const lastDropped =
    "last_dropped_seq" in msg && typeof msg.last_dropped_seq === "number"
      ? msg.last_dropped_seq
      : 0;
  return lastDropped > currentLastSeq ? lastDropped : currentLastSeq;
}

export async function createChatSessionApi(title: string): Promise<string> {
  const created = await api.post<{ id: string }>("/api/chat/sessions", { title });
  return created.id;
}

export async function fetchSessionHistoryItems(id: string): Promise<ChatItem[]> {
  const hist = await api.get<{ messages: HistoryMessage[] }>(
    `/api/chat/sessions/${encodeURIComponent(id)}`,
  );
  return historyToItems(hist.messages || []);
}

export async function fetchSessionListApi(): Promise<SessionSummary[]> {
  const res = await api.get<SessionSummary[] | { sessions: SessionSummary[] }>(
    "/api/chat/sessions",
  );
  return Array.isArray(res) ? res : res.sessions || [];
}

export async function promoteSessionApi(
  id: string,
  opts?: string | PromoteOptions,
): Promise<string | null> {
  const res = await api.post<{ job_id?: string }>(
    `/api/chat/sessions/${encodeURIComponent(id)}/promote`,
    buildPromotePayload(opts),
  );
  return res.job_id ?? null;
}


