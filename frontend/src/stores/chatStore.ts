/* 会话视图状态（zustand）：WS 生命周期 + 归约器接线。
 *
 * 语义对齐 docs/protocol.md「§ 会话协议 (/ws/chat)」（R16 耐久化后）：
 * - 空闲发送 {action:"user"}（≤8000 字），运行中发送 {action:"steer"}（≤2000 字）；
 * - 审批回执先发后清（applyApprovalResponse 仅在发送成功后应用）；
 * - 打开既有会话：先 GET history 恢复聊天流，再带 ?session= 重连；
 * - 连接为模块级单例：路由切换不断开（双通道设计，见 lib/ws.ts）。
 * - 断线自动重连（R16）：断开只减少服务端观察者，回合继续跑——前端按
 *   指数退避重连，成功后发 {"action":"attach","after":<lastSeq>} 从环形
 *   缓冲续播错过的帧。
 */
import { create } from "zustand";
import type { PermissionMode } from "@/lib/permissionMode";
import { api } from "@/lib/api";
import {
  applyUserMessage,
  emptyChat,
  historyToItems,
  isResyncGapFrame,
  reduceChat,
} from "@/lib/protocolChat";
import type {
  AttachmentRef,
  ChatItem,
  ChatState,
  ConnStatus,
  HistoryMessage,
  ServerFrame,
  SessionSummary,
} from "@/lib/types";
import {
  isValidUserIndex,
  resolveRegenerateTarget,
  type MessageOpResult,
} from "@/lib/messageOps";
import { isCommand, parseCommand } from "@/lib/commands";
import { wsClose, wsConnect, wsConnected, wsSend } from "@/lib/ws";
import { useSessionStore } from "@/stores/sessionStore";
import {
  applyApprovalQueueResponse,
  applyCoalescedTextFrame,
  applyCommandError,
  applyLocalTruncate,
  applyOfflineError,
  applyResyncItems,
  buildSendFrame,
  cleanupAttachmentSessionDraft,
  computeReconnectDelay,
  createChatSessionApi,
  createDeltaCoalescer,
  extractCoalescableText,
  fetchResyncItems,
  fetchSessionListApi,
  isReplayHistoryGap,
  MAX_ATTACHMENTS,
  MAX_RECONNECT_ATTEMPTS,
  MAX_STEER_LENGTH,
  migrateDraftToNewSession,
  promoteSessionApi,
  resolveResyncGapSeq,
  rollbackOptimisticItem,
  runHistoryReplace,
  uploadAttachmentBatch,
  type PromoteOptions,
} from "@/stores/chatStoreHelpers";

export type { PromoteOptions } from "@/stores/chatStoreHelpers";

/** 当前 socket 附着的会话查询串（模块级，与连接同生命周期）。 */
let activeQuery = "";

/* ---- R16 重连机制（模块级状态与连接同生命周期） ---- */
let wantConnected = false;
let reconnectAttempts = 0;
let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
/** 本会话已收到的最大帧 seq（attach 回放的续传游标）。切换会话即清零。 */
let lastSeq = 0;

/** 竞态守卫与互斥锁 */
let openToken = 0;
let openingSessionId: string | null = null;
let openingSessionPromise: Promise<void> | null = null;
let draftSendInFlight = false;
let draftSendToken = 0;
let messageOpInFlight = false;
let messageOpToken = 0;
let attachToken = 0;
let resyncToken = 0;

const deltaCoalescer = createDeltaCoalescer((frame) => {
  useChatStore.setState((s) => ({
    chat: applyCoalescedTextFrame(s.chat, frame),
  }));
});

async function resyncSessionAfterGap(sid: string, token: number): Promise<void> {
  const myResyncToken = ++resyncToken;
  const syncedItems = await fetchResyncItems(sid);
  if (
    !syncedItems ||
    token !== openToken ||
    myResyncToken !== resyncToken ||
    useChatStore.getState().chat.sessionId !== sid
  ) {
    return;
  }
  useChatStore.setState((s) => {
    const nextChat = applyResyncItems(s.chat, sid, syncedItems);
    return nextChat ? { chat: nextChat } : s;
  });
}

interface ChatStore {
  conn: ConnStatus;
  reconnectGaveUp: boolean;
  /** P1-13：重连回放时环形缓冲已淘汰中间一段历史（first_seq > after+1）。 */
  historyGap: boolean;
  chat: ChatState;
  sessions: SessionSummary[];
  sessionsLoading: boolean;
  /** 已上传待随下一条消息发送的附件引用（R16） */
  pendingAttachments: AttachmentRef[];
  /** 附件批量上传进行中（Composer 据此禁发送钮） */
  attaching: boolean;
  /** 引用等外部动作触发草稿同步递增游标（常驻 ChatView 据此刷新 Composer） */
  draftSyncTick: number;

  appendQuoteToDraft(quoteText: string): void;
  bumpDraftSync(): void;

  send(
    text: string,
    opts?: { attachments?: AttachmentRef[]; permissionMode?: PermissionMode },
  ): Promise<"ok" | "empty" | "offline">;
  attachFiles(files: File[]): Promise<"ok" | "empty" | "offline" | "limit">;
  removePendingAttachment(path: string): void;
  regenerateMessage(sessionId: string | null, messageId: number): Promise<MessageOpResult>;
  editAndResend(
    sessionId: string | null,
    messageId: number,
    newText: string,
  ): Promise<MessageOpResult>;
  respondApproval(ok: boolean, opts?: { remember?: boolean }): void;
  respondPlan(ok: boolean): void;
  respondMemoryCandidate(id: string, approved: boolean, scope?: "workspace" | "user"): void;
  stop(): void;
  newSession(): void;
  openSession(id: string): Promise<void>;
  refreshSessions(): Promise<void>;
  deleteSession(id: string): Promise<void>;
  promoteSession(id: string, opts?: string | PromoteOptions): Promise<string | null>;
  reconnectNow(): void;
  dismissHistoryGap(): void;
}

/* ---- R16 断线处理 ---- */
function giveUpReconnect(): void {
  useChatStore.setState((s) => ({
    conn: "closed",
    reconnectGaveUp: true,
    chat: s.chat.phase === "running" ? { ...s.chat, phase: "idle" } : s.chat,
  }));
}

function scheduleReconnect(): void {
  if (!wantConnected || reconnectTimer !== null) return;
  if (reconnectAttempts >= MAX_RECONNECT_ATTEMPTS) {
    giveUpReconnect();
    return;
  }
  const delay = computeReconnectDelay(reconnectAttempts);
  reconnectAttempts += 1;
  useChatStore.setState({ conn: "reconnecting" });
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    if (!wantConnected) return;
    const sid = useChatStore.getState().chat.sessionId;
    if (!sid) {
      giveUpReconnect();
      return;
    }
    connectSocket(`session=${encodeURIComponent(sid)}`, {
      attachAfter: lastSeq,
    }).catch(() => scheduleReconnect());
  }, delay);
}

function cancelReconnect(): void {
  if (reconnectTimer !== null) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  wantConnected = false;
}

function connectSocket(
  query: string,
  opts: { attachAfter?: number } = {},
): Promise<void> {
  activeQuery = query;
  let attachedThisConn = opts.attachAfter !== undefined;
  return new Promise((resolve, reject) => {
    let opened = false;
    wsConnect({
      channel: "chat",
      query,
      onMessage: (msg: ServerFrame) => {
        if (typeof msg.seq === "number" && msg.seq > lastSeq) {
          lastSeq = msg.seq;
        }
        if (msg.type === "connected") {
          const connStatus = (msg as { status?: unknown }).status;
          if (connStatus === "running") {
            useChatStore.setState((s) =>
              s.chat.phase === "running"
                ? s
                : {
                    chat: {
                      ...s.chat,
                      phase: "running",
                      startedAt: s.chat.startedAt || Date.now(),
                    },
                  },
            );
            if (!attachedThisConn) {
              attachedThisConn = true;
              wsSend({ action: "attach", after: lastSeq }, "chat");
            }
          }
        }
        if (isResyncGapFrame(msg)) {
          deltaCoalescer.flush();
          lastSeq = resolveResyncGapSeq(msg, lastSeq);
          useChatStore.setState((s) => ({
            historyGap: true,
            chat: reduceChat(s.chat, msg),
          }));
          const sid = useChatStore.getState().chat.sessionId;
          if (sid) void resyncSessionAfterGap(sid, openToken);
          return;
        }
        if (
          opts.attachAfter !== undefined &&
          opts.attachAfter > 0 &&
          isReplayHistoryGap(msg, opts.attachAfter)
        ) {
          useChatStore.setState({ historyGap: true });
        }
        const coalescable = extractCoalescableText(msg, useChatStore.getState().chat.phase);
        if (coalescable) {
          deltaCoalescer.push(coalescable.delta, coalescable.channel);
          return;
        }
        deltaCoalescer.flush();
        useChatStore.setState((s) => ({ chat: reduceChat(s.chat, msg) }));
      },
      onStatus: (st) => {
        if (st === "open") {
          useChatStore.setState({ conn: "open", reconnectGaveUp: false });
        } else if (st === "closed" && reconnectTimer !== null) {
          useChatStore.setState({ conn: "reconnecting" });
        } else {
          useChatStore.setState({ conn: st });
        }
        if (st === "open") {
          opened = true;
          wantConnected = true;
          reconnectAttempts = 0;
          if (opts.attachAfter !== undefined) {
            wsSend({ action: "attach", after: opts.attachAfter }, "chat");
          }
          resolve();
        } else if (st === "error") {
          if (opened) {
            deltaCoalescer.flush();
            scheduleReconnect();
          }
          reject(new Error("chat-ws-error"));
        } else if (st === "closed") {
          if (opened) {
            deltaCoalescer.flush();
            scheduleReconnect();
          } else {
            reject(new Error("chat-ws-closed"));
          }
        }
      },
    });
  });
}

function discardJustCreated(sid: string): void {
  void api
    .del(`/api/chat/sessions/${encodeURIComponent(sid)}`)
    .catch(() => {});
  useChatStore.setState((s) => ({
    chat:
      s.chat.sessionId === sid ? { ...s.chat, sessionId: null } : s.chat,
  }));
}

function discardCreatedAttachmentSession(
  createdSid: string,
  restoreDraft: boolean,
): void {
  cleanupAttachmentSessionDraft(createdSid, restoreDraft);
  discardJustCreated(createdSid);
}

async function executeHistoryReplace(params: {
  sid: string | null;
  items: ChatItem[];
  localIdx: number;
  prompt: string;
  attachments: AttachmentRef[];
  patchText?: string;
}): Promise<MessageOpResult> {
  const myOpToken = ++messageOpToken;
  const token = openToken;
  messageOpInFlight = true;
  try {
    return await runHistoryReplace({
      ...params,
      isStale: () =>
        token !== openToken ||
        myOpToken !== messageOpToken ||
        useChatStore.getState().chat.sessionId !== params.sid,
      isRunning: () => useChatStore.getState().chat.phase === "running",
      discardDeltas: () => deltaCoalescer.discard(),
      applyTruncate: (idx) =>
        useChatStore.setState((s) => ({ chat: applyLocalTruncate(s.chat, idx) })),
      sendResend: (text, opts) => useChatStore.getState().send(text, opts),
    });
  } finally {
    if (myOpToken === messageOpToken) messageOpInFlight = false;
  }
}

function resetInFlightTokens(): void {
  draftSendInFlight = false;
  draftSendToken += 1;
  messageOpInFlight = false;
  messageOpToken += 1;
  attachToken += 1;
  resyncToken += 1;
}

export const useChatStore = create<ChatStore>()((set, get) => ({
  conn: "idle",
  reconnectGaveUp: false,
  historyGap: false,
  chat: emptyChat(),
  sessions: [],
  sessionsLoading: false,
  pendingAttachments: [],
  attaching: false,
  draftSyncTick: 0,

  appendQuoteToDraft: (quoteText) => {
    const key = get().chat.sessionId ?? null;
    const sessionStore = useSessionStore.getState();
    const prev = sessionStore.getDraft(key);
    const next = prev.trim() ? `${prev.trimEnd()}\n\n${quoteText}` : quoteText;
    sessionStore.setDraft(key, next);
    set((s) => ({ draftSyncTick: s.draftSyncTick + 1 }));
  },

  bumpDraftSync: () => {
    set((s) => ({ draftSyncTick: s.draftSyncTick + 1 }));
  },

  send: async (text, opts) => {
    const v = text.trim();
    if (!v) return "empty";
    if (draftSendInFlight) return "offline";
    const running = get().chat.phase === "running";
    deltaCoalescer.flush();
    const parsed = parseCommand(v);
    const commandSend = !running && isCommand(v) && parsed.kind !== "plan";
    if (commandSend && parsed.error) {
      set((s) => ({ chat: applyCommandError(s.chat, v, parsed.error ?? "") }));
      return "ok";
    }
    const token = openToken;
    const initialSid = get().chat.sessionId;
    let ownsDraftLock = false;
    let myDraftToken = 0;

    try {
      const atts =
        running || commandSend
          ? []
          : (opts?.attachments ?? get().pendingAttachments);
      let optimisticItem: ChatItem | null = null;
      if (!commandSend) {
        set((s) => {
          const next = applyUserMessage(s.chat, v, atts);
          optimisticItem = next.items[next.items.length - 1] ?? null;
          return { chat: next };
        });
      }
      const failOffline = () =>
        set((s) => ({ chat: applyOfflineError(s.chat, commandSend) }));

      if (running) {
        if (!wsSend({ action: "steer", message: v.slice(0, MAX_STEER_LENGTH) }, "chat")) {
          if (optimisticItem) {
            const target = optimisticItem;
            set((s) => {
              const nextChat = rollbackOptimisticItem(s.chat, target);
              return nextChat ? { chat: nextChat } : s;
            });
          }
          nudgeReconnectAfterSteerFailure();
          return "offline";
        }
        return "ok";
      }

      let createdSid: string | null = null;
      if (!wsConnected("chat")) {
        if (!initialSid) {
          ownsDraftLock = true;
          myDraftToken = ++draftSendToken;
          draftSendInFlight = true;
        }
        try {
          let sid = initialSid;
          if (!sid) {
            const newId = await createChatSessionApi(v.slice(0, 40));
            if (token !== openToken || get().chat.sessionId !== initialSid) {
              discardJustCreated(newId);
              if (token === openToken) failOffline();
              return "offline";
            }
            sid = newId;
            createdSid = newId;
            set((s) => ({ chat: { ...s.chat, sessionId: sid } }));
          }
          await connectSocket(
            `session=${encodeURIComponent(sid)}`,
            lastSeq > 0 ? { attachAfter: lastSeq } : {},
          );
          if (token !== openToken || get().chat.sessionId !== sid) {
            if (createdSid) discardJustCreated(createdSid);
            if (token === openToken) failOffline();
            return "offline";
          }
        } catch {
          if (createdSid) discardJustCreated(createdSid);
          if (token !== openToken) return "offline";
          set({ conn: "error" });
          failOffline();
          return "offline";
        }
      }
      const baseFrame = buildSendFrame(v, commandSend, atts);
      const frame =
        !commandSend && opts?.permissionMode
          ? { ...baseFrame, permission_mode: opts.permissionMode }
          : baseFrame;
      if (!wsSend(frame, "chat")) {
        if (createdSid) discardJustCreated(createdSid);
        failOffline();
        return "offline";
      }
      if (atts.length && opts?.attachments === undefined && !commandSend) {
        set({ pendingAttachments: [] });
      }
      return "ok";
    } finally {
      if (ownsDraftLock && draftSendToken === myDraftToken) {
        draftSendInFlight = false;
      }
    }
  },

  attachFiles: async (files) => {
    if (!files.length) return "empty";
    const room = MAX_ATTACHMENTS - get().pendingAttachments.length;
    if (room <= 0) return "limit";
    const batch = files.slice(0, room);
    const token = openToken;
    const myAttachToken = ++attachToken;
    const initialSid = get().chat.sessionId;
    let createdSid: string | null = null;
    set({ attaching: true });
    try {
      let sid = initialSid;
      if (!sid) {
        const newId = await createChatSessionApi("附件");
        if (token !== openToken || get().chat.sessionId !== initialSid) {
          discardJustCreated(newId);
          return "offline";
        }
        sid = newId;
        createdSid = newId;
        migrateDraftToNewSession(sid);
        set((s) => ({ chat: { ...s.chat, sessionId: sid } }));
      }
      const uploaded = await uploadAttachmentBatch(sid, batch);
      if (token !== openToken || get().chat.sessionId !== sid) {
        if (createdSid) discardCreatedAttachmentSession(createdSid, false);
        return "offline";
      }
      set((s) => ({
        pendingAttachments: [...s.pendingAttachments, ...uploaded],
      }));
      return "ok";
    } catch {
      if (createdSid) {
        const restoreDraft =
          token === openToken && get().chat.sessionId === createdSid;
        discardCreatedAttachmentSession(createdSid, restoreDraft);
      }
      return "offline";
    } finally {
      if (token === openToken && myAttachToken === attachToken) {
        set({ attaching: false });
      }
    }
  },

  removePendingAttachment: (path) => {
    set((s) => ({
      pendingAttachments: s.pendingAttachments.filter((a) => a.path !== path),
    }));
  },

  regenerateMessage: async (sessionId, messageId) => {
    const st = get();
    if (st.chat.phase === "running" || messageOpInFlight) return "busy";
    if (sessionId && st.chat.sessionId !== sessionId) return "empty";
    const idx = resolveRegenerateTarget(st.chat.items, messageId);
    if (idx === null) return "empty";
    const target = st.chat.items[idx]!;
    if (target.kind !== "user") return "empty";
    const prompt = target.text.trim();
    if (!prompt) return "empty";
    return executeHistoryReplace({
      sid: st.chat.sessionId,
      items: st.chat.items,
      localIdx: idx,
      prompt,
      attachments: target.attachments ?? [],
    });
  },

  editAndResend: async (sessionId, messageId, newText) => {
    const st = get();
    if (st.chat.phase === "running" || messageOpInFlight) return "busy";
    if (sessionId && st.chat.sessionId !== sessionId) return "empty";
    if (!isValidUserIndex(st.chat.items, messageId)) return "empty";
    const text = newText.trim();
    if (!text) return "empty";
    const target = st.chat.items[messageId]!;
    return executeHistoryReplace({
      sid: st.chat.sessionId,
      items: st.chat.items,
      localIdx: messageId,
      prompt: text,
      attachments: target.kind === "user" ? (target.attachments ?? []) : [],
      patchText: text,
    });
  },

  respondApproval: (ok, opts) => {
    const currentChat = get().chat;
    const appr = currentChat.approval ?? currentChat.approvals?.[0] ?? null;
    if (!appr || Date.now() >= appr.deadline) return;
    if (
      !wsSend(
        {
          action: "approval",
          id: appr.id,
          approved: ok,
          ...(opts?.remember ? { remember: true } : {}),
        },
        "chat",
      )
    )
      return;
    set((s) => ({ chat: applyApprovalQueueResponse(s.chat, appr.id) }));
  },

  respondPlan: (ok) => {
    const plan = get().chat.plan;
    if (!plan || Date.now() >= plan.deadline) return;
    if (!wsSend({ action: "plan_decision", id: plan.id, approved: ok }, "chat")) return;
    set((s) => ({ chat: { ...s.chat, plan: null } }));
  },

  respondMemoryCandidate: (id, approved, scope = "workspace") => {
    if (!wsSend({ action: "memory_decision", id, approved, scope }, "chat")) return;
    set((s) => ({
      chat: {
        ...s.chat,
        memoryCandidates: s.chat.memoryCandidates.filter((item) => item.id !== id),
      },
    }));
  },

  stop: () => {
    wsSend({ action: "stop" }, "chat");
  },

  newSession: () => {
    openToken += 1;
    openingSessionId = null;
    openingSessionPromise = null;
    resetInFlightTokens();
    deltaCoalescer.discard();
    cancelReconnect();
    wsClose("chat");
    activeQuery = "";
    lastSeq = 0;
    set({
      conn: "idle",
      reconnectGaveUp: false,
      historyGap: false,
      chat: emptyChat(),
      pendingAttachments: [],
      attaching: false,
    });
  },

  openSession: async (id) => {
    if (get().chat.sessionId === id && wsConnected("chat")) return;
    if (openingSessionId === id && openingSessionPromise) {
      return openingSessionPromise;
    }
    const token = ++openToken;
    openingSessionId = id;
    const task = (async () => {
      resetInFlightTokens();
      const prevChat = get().chat;
      const wasSameRunning = prevChat.sessionId === id && prevChat.phase === "running";
      const summary = get().sessions.find((s) => s.id === id) as
        | (SessionSummary & { status?: string; running?: boolean })
        | undefined;
      const hist = await api.get<{
        messages?: HistoryMessage[];
        status?: string;
        running?: boolean;
        active?: boolean;
      }>(`/api/chat/sessions/${encodeURIComponent(id)}`);
      if (token !== openToken) return;
      const items = historyToItems(hist?.messages || []);
      const isRunning =
        wasSameRunning ||
        hist?.status === "running" ||
        hist?.running === true ||
        hist?.active === true ||
        summary?.status === "running" ||
        summary?.running === true;
      deltaCoalescer.discard();
      cancelReconnect();
      wsClose("chat");
      lastSeq = 0;
      set({
        conn: "connecting",
        reconnectGaveUp: false,
        historyGap: false,
        chat: {
          ...emptyChat(),
          sessionId: id,
          items,
          ...(isRunning ? { phase: "running" as const, startedAt: Date.now() } : {}),
        },
        pendingAttachments: [],
        attaching: false,
      });
      try {
        await connectSocket(
          `session=${encodeURIComponent(id)}`,
          isRunning ? { attachAfter: 0 } : {},
        );
        if (token !== openToken) return;
      } catch {
        /* conn 已由 onStatus 置 error；横幅呈现，并退出 running 旋转态 */
        if (token === openToken) {
          set((s) =>
            s.chat.phase === "running"
              ? { chat: { ...s.chat, phase: "idle" } }
              : s,
          );
        }
      }
    })();
    openingSessionPromise = task;
    try {
      await task;
    } finally {
      if (openingSessionPromise === task) {
        openingSessionId = null;
        openingSessionPromise = null;
      }
    }
  },

  refreshSessions: async () => {
    set({ sessionsLoading: true });
    try {
      set({ sessions: await fetchSessionListApi() });
    } finally {
      set({ sessionsLoading: false });
    }
  },

  deleteSession: async (id) => {
    await api.del(`/api/chat/sessions/${encodeURIComponent(id)}`);
    if (get().chat.sessionId === id) get().newSession();
    await get().refreshSessions();
  },

  promoteSession: async (id, opts) => {
    const jobId = await promoteSessionApi(id, opts);
    await get().refreshSessions();
    return jobId;
  },

  reconnectNow: () => {
    cancelReconnect();
    reconnectAttempts = 0;
    const sid = get().chat.sessionId;
    if (!sid) return;
    set({ conn: "connecting" });
    connectSocket(`session=${encodeURIComponent(sid)}`, {
      attachAfter: lastSeq,
    }).catch(() => giveUpReconnect());
  },

  dismissHistoryGap: () => {
    set({ historyGap: false });
  },
}));

function nudgeReconnectAfterSteerFailure(): void {
  deltaCoalescer.flush();
  if (!wsConnected("chat")) scheduleReconnect();
}

/** 当前连接附着的查询串（调试/视图判断用）。 */
export function activeChatQuery() {
  return activeQuery;
}

if (typeof window !== "undefined") {
  if (typeof window.addEventListener === "function") {
    window.addEventListener("ra:workspace-switched", () => {
      const st = useChatStore.getState();
      st.newSession();
      useChatStore.setState({ sessions: [] });
      void st.refreshSessions().catch(() => {});
    });
  }
  (window as unknown as Record<string, unknown>).__chatDebug = () => ({
    conn: useChatStore.getState().conn,
    phase: useChatStore.getState().chat.phase,
    sid: useChatStore.getState().chat.sessionId,
    wantConnected,
    attempts: reconnectAttempts,
    timerArmed: reconnectTimer !== null,
    lastSeq,
    activeQuery,
  });
}
