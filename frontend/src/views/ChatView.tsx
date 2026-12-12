import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { AnimatePresence, motion } from "framer-motion";
import { useShallow } from "zustand/react/shallow";
import { api } from "@/lib/api";
import { candidatePreviewPaths } from "@/lib/artifacts";
import { sessionTitle } from "@/lib/format";
import { recordConfiguredModels } from "@/lib/modelHistory";
import { shouldShowWaitHint } from "@/lib/waitHint";
import type { DerivedJob, DerivedTask, IdeaHandoffMode, IdeaWorkflowId } from "@/lib/types";
import { useChatStore } from "@/stores/chatStore";
import { NEW_DRAFT_KEY, useSessionStore } from "@/stores/sessionStore";
import { usePrefsStore, type Verbosity } from "@/stores/prefsStore";
import { useTaskStore } from "@/stores/taskStore";
import { toast } from "@/stores/toastStore";
import {
  MAX_INSPECTOR_WIDTH,
  MIN_INSPECTOR_WIDTH,
  useUiStore,
} from "@/stores/uiStore";
import { usePinnedScroll } from "@/hooks/usePinnedScroll";
import { useMediaQuery } from "@/hooks/useMediaQuery";
import { useChatBootstrap } from "@/hooks/useChatBootstrap";
import { useChatDockRefresh } from "@/hooks/useChatDockRefresh";
import { useChatInspector } from "@/hooks/useChatInspector";
import { useChatMessageActions } from "@/hooks/useChatMessageActions";
import { useChatScrollAnchors } from "@/hooks/useChatScrollAnchors";
import { useChatSessionRouting } from "@/hooks/useChatSessionRouting";
import { useChatSplitPeer } from "@/hooks/useChatSplitPeer";
import { useChatWaitWatchdog } from "@/hooks/useChatWaitWatchdog";
import { IconArrowRight, IconSparkle, LogoMark } from "@/components/icons";
import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { ArtifactsPanel } from "@/components/chat/ArtifactsPanel";
import { BudgetBar } from "@/components/chat/BudgetBar";
import { ChatExecutionPanel } from "@/components/chat/ChatExecutionPanel";
import { Composer, type EnhanceOutcome } from "@/components/chat/Composer";
import { FilePreviewModal } from "@/components/chat/FilePreviewModal";
import { IdeaExecuteModal } from "@/components/chat/IdeaExecuteModal";
import { MessageList, SUGGESTIONS } from "@/components/chat/MessageList";
import { PeerSessionPanel } from "@/components/chat/PeerSessionPanel";
import { PlanCard } from "@/components/chat/PlanCard";
import { WorkspaceModal } from "@/components/chat/WorkspaceModal";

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

/** 极简主对话工作台（默认首页）：
 * 聚焦「聊 Idea → 一键落地执行 → 对话内跟进与迭代」主干道；
 * 费用指标、过程详细度、分屏对照等诊断项收进顶栏「···」菜单，空会话默认不占右侧栏。 */
export function ChatView({ active = true }: { active?: boolean }) {
  const navigate = useNavigate();
  const {
    conn,
    reconnectGaveUp,
    historyGap,
    chat,
    sessions,
    pendingAttachments,
    attaching,
    send,
    attachFiles,
    removePendingAttachment,
    respondApproval,
    respondPlan,
    respondMemoryCandidate,
    stop,
    newSession,
    openSession,
    refreshSessions,
    promoteSession,
    regenerateMessage,
    editAndResend,
    reconnectNow,
    dismissHistoryGap,
  } = useChatStore(
    useShallow((s) => ({
      conn: s.conn,
      reconnectGaveUp: s.reconnectGaveUp,
      historyGap: s.historyGap,
      chat: s.chat,
      sessions: s.sessions,
      pendingAttachments: s.pendingAttachments,
      attaching: s.attaching,
      send: s.send,
      attachFiles: s.attachFiles,
      removePendingAttachment: s.removePendingAttachment,
      respondApproval: s.respondApproval,
      respondPlan: s.respondPlan,
      respondMemoryCandidate: s.respondMemoryCandidate,
      stop: s.stop,
      newSession: s.newSession,
      openSession: s.openSession,
      refreshSessions: s.refreshSessions,
      promoteSession: s.promoteSession,
      regenerateMessage: s.regenerateMessage,
      editAndResend: s.editAndResend,
      reconnectNow: s.reconnectNow,
      dismissHistoryGap: s.dismissHistoryGap,
    })),
  );

  const {
    liveTask,
    startTask,
    observeTask,
    stopTask,
    steerTask,
    respondTaskApproval,
  } = useTaskStore(
    useShallow((s) => ({
      liveTask: s.task,
      startTask: s.start,
      observeTask: s.observe,
      stopTask: s.stop,
      steerTask: s.steer,
      respondTaskApproval: s.respondApproval,
    })),
  );

  const verbosity = usePrefsStore((s) => s.verbosity);
  const setVerbosity = usePrefsStore((s) => s.setVerbosity);
  useEffect(() => {
    void usePrefsStore.getState().hydrate();
  }, []);

  const railCollapsed = useUiStore((s) => s.railCollapsed);
  const toggleRailCollapsed = useUiStore((s) => s.toggleRailCollapsed);
  const setSessionDrawerOpen = useUiStore((s) => s.setSessionDrawerOpen);
  const isDesktop = useMediaQuery("(min-width: 1024px)");

  const [previewPaths, setPreviewPaths] = useState<string[] | null>(null);
  const [wsOpen, setWsOpen] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const [executeOpen, setExecuteOpen] = useState(false);
  const [briefFocusText, setBriefFocusText] = useState("");
  const [draftSyncTick, setDraftSyncTick] = useState(0);
  const [modelSwitching, setModelSwitching] = useState(false);
  const [resizingInspector, setResizingInspector] = useState(false);
  const [derivedTasks, setDerivedTasks] = useState<DerivedTask[]>([]);
  const [derivedJobs, setDerivedJobs] = useState<DerivedJob[]>([]);
  const moreRef = useRef<HTMLDivElement>(null);
  const chatRootRef = useRef<HTMLDivElement>(null);
  const dragCleanupRef = useRef<(() => void) | null>(null);

  const {
    configured,
    wsInfo,
    setWsInfo,
    currentModel,
    modelOptions,
    refreshSettings,
  } = useChatBootstrap(refreshSessions, active);
  useChatSessionRouting(
    chat.sessionId,
    openSession,
    refreshSessions,
    (message) => toast.error(message),
  );

  useEffect(() => {
    if (!active) return;
    const title = sessions.find((s) => s.id === chat.sessionId)?.title?.trim();
    document.title = title ? `研究助手 · ${title}` : "研究助手 · 对话";
  }, [active, chat.sessionId, sessions]);

  const {
    isWide,
    inspectorOpen,
    inspectorDrawerOpen,
    setInspectorDrawerOpen,
    toggleInspector,
    inspectorWidth,
    setInspectorWidth,
    resetInspectorWidth,
    composerFocusTick,
  } = useChatInspector();

  const activeSummary = sessions.find((s) => s.id === chat.sessionId);
  const dockRoot = chat.outputsDir ?? activeSummary?.outputs_dir ?? null;
  const dockRefreshKey = useChatDockRefresh(chat);
  const silentSeconds = useChatWaitWatchdog(chat);

  const messageCount = useMemo(
    () => chat.items.reduce((n, i) => (i.kind === "tool" ? n : n + 1), 0),
    [chat.items],
  );
  const { containerRef, pinned, missedCount, scrollToBottom } = usePinnedScroll({
    contentToken: chat.items,
    messageCount,
    sessionKey: chat.sessionId,
  });
  useChatScrollAnchors(active, chat, containerRef, pinned);

  const {
    opsEnabled,
    handleRegenerate,
    handleEditSubmit,
    handleCopyMessage,
  } = useChatMessageActions(
    chat,
    refreshSessions,
    regenerateMessage,
    editAndResend,
  );

  const handleOpenFile = useCallback(
    (p: string) => setPreviewPaths(candidatePreviewPaths(p, dockRoot)),
    [dockRoot],
  );

  const handleOpenDirectPath = useCallback(
    (p: string) => setPreviewPaths([p]),
    [],
  );

  const handleLaunchIdeaFromText = useCallback((text: string) => {
    setBriefFocusText(text);
    setExecuteOpen(true);
  }, []);

  // 点击外部收起「···」菜单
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

  // 加载并跟进本会话派生的后台执行任务
  const refreshDerived = useCallback(async (sid: string | null) => {
    if (!sid) {
      setDerivedTasks([]);
      setDerivedJobs([]);
      return;
    }
    try {
      const res = await api.get<{ tasks?: DerivedTask[]; jobs?: DerivedJob[] }>(
        `/api/chat/sessions/${encodeURIComponent(sid)}/tasks`,
      );
      setDerivedTasks(res.tasks ?? []);
      setDerivedJobs(res.jobs ?? []);
    } catch {
      /* 忽略旧版本后端或已删会话 */
    }
  }, []);

  useEffect(() => {
    void refreshDerived(chat.sessionId);
  }, [chat.sessionId, refreshDerived]);

  const prevTaskPhaseRef = useRef(liveTask.phase);
  const prevTaskIdRef = useRef(liveTask.taskId);
  useEffect(() => {
    const taskIdChanged = liveTask.taskId && liveTask.taskId !== prevTaskIdRef.current;
    const phaseFinished = prevTaskPhaseRef.current === "running" && liveTask.phase !== "running";
    if ((taskIdChanged || phaseFinished) && chat.sessionId) {
      void refreshDerived(chat.sessionId);
      void refreshSessions().catch(() => {});
    }
    prevTaskIdRef.current = liveTask.taskId;
    prevTaskPhaseRef.current = liveTask.phase;
  }, [liveTask.taskId, liveTask.phase, chat.sessionId, refreshDerived, refreshSessions]);

  const hasActiveDerived =
    derivedJobs.length > 0 ||
    derivedTasks.some((t) => t.status === "queued" || t.status === "running" || t.status === "stopping");

  useEffect(() => {
    if (!chat.sessionId || !hasActiveDerived) return;
    const timer = window.setInterval(() => void refreshDerived(chat.sessionId), 2500);
    return () => window.clearInterval(timer);
  }, [chat.sessionId, hasActiveDerived, refreshDerived]);

  const handleSend = useCallback(
    async (text: string) => {
      try {
        const r = await send(text);
        if (r === "offline") toast.error("连接不可用，请稍候或新建会话");
        else if (r === "empty") toast.info("消息不能为空");
        if (r === "ok") {
          void refreshSessions().catch((err) => {
            toast.error(`刷新会话列表失败：${err instanceof Error ? err.message : String(err)}`);
          });
        }
        return r;
      } catch (err) {
        toast.error(`发送失败：${err instanceof Error ? err.message : String(err)}`);
        return "offline" as const;
      }
    },
    [send, refreshSessions],
  );

  const handleEnhance = useCallback(
    async (text: string): Promise<EnhanceOutcome> => {
      try {
        const r = await api.post<{ ok: boolean; enhanced?: string; error?: string }>(
          "/api/prompt/enhance",
          { text },
          60_000,
        );
        if (r.ok && r.enhanced) return { ok: true, text: r.enhanced };
        return { ok: false, error: r.error || "模型未返回有效内容，请重试" };
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        return { ok: false, error: `提示词增强失败：${msg}` };
      }
    },
    [],
  );

  const handleSelectModel = useCallback(
    async (model: string) => {
      if (!configured) {
        toast.info("请先在设置页填写 API Key");
        navigate("/settings");
        return;
      }
      setModelSwitching(true);
      try {
        await api.post("/api/settings", { llm_model: model });
        recordConfiguredModels([model]);
        window.dispatchEvent(new CustomEvent("ra:settings-updated"));
        refreshSettings();
        toast.success(`已切换模型：${model}`);
      } catch (err) {
        toast.error(`切换模型失败：${err instanceof Error ? err.message : String(err)}`);
      } finally {
        setModelSwitching(false);
      }
    },
    [configured, navigate, refreshSettings],
  );

  const draftMessages = useMemo(
    () =>
      chat.items
        .filter((it): it is Extract<typeof it, { kind: "user" | "text" }> =>
          it.kind === "user" || (it.kind === "text" && !it.channel),
        )
        .map((it) => ({
          role: (it.kind === "user" ? "user" : "assistant") as "user" | "assistant",
          content: it.text,
        })),
    [chat.items],
  );

  const handleLaunchExecution = async (spec: {
    title: string;
    goal: string;
    workflowId: IdeaWorkflowId;
    includeContext: boolean;
    handoffMode: IdeaHandoffMode;
    attachments: Array<{ name: string; path: string }>;
  }): Promise<boolean> => {
    try {
      const sid = chat.sessionId;
      const pureQuery = spec.goal.trim();

      const dataFiles = spec.attachments.map((a) => a.path);
      const busy = liveTask.phase === "running";
      if (sid && busy) {
        const jobId = await promoteSession(sid, {
          prompt: pureQuery,
          workflowId: spec.workflowId,
          title: spec.title,
          includeContext: spec.includeContext,
          handoffMode: spec.handoffMode,
          dataFiles,
        });
        if (jobId) {
          toast.success("已排入后台队列，完成后自动回传结果");
          void refreshDerived(sid);
          return true;
        }
        toast.error("排入后台队列失败");
        return false;
      }

      const res = await startTask({
        query: pureQuery,
        title: spec.title,
        multiAgent: spec.workflowId !== "single",
        workflowId: spec.workflowId,
        sourceSessionId: sid,
        includeContext: spec.includeContext,
        handoffMode: spec.handoffMode,
        dataFiles,
      });
      if (res === "ok") {
        toast.success("已启动执行，进度将在当前会话同步");
        // 派生任务将在 connected 帧落库 taskId 时由 useEffect 确定性刷新；此处补一次会话列表同步
        if (sid) {
          void refreshSessions().catch((err) => {
            toast.error(`刷新会话列表失败：${err instanceof Error ? err.message : String(err)}`);
          });
        }
        return true;
      }
      if (sid) {
        const jobId = await promoteSession(sid, {
          prompt: pureQuery,
          workflowId: spec.workflowId,
          title: spec.title,
          includeContext: spec.includeContext,
          handoffMode: spec.handoffMode,
          dataFiles,
        });
        if (jobId) {
          toast.success("已转交后台调度队列执行");
          void refreshDerived(sid);
          return true;
        }
        toast.error("无法建立与服务端的连接");
        return false;
      }
      toast.error("无法建立与服务端的连接");
      return false;
    } catch (err) {
      toast.error(`启动执行失败：${err instanceof Error ? err.message : String(err)}`);
      return false;
    }
  };

  const handleBringTaskToChat = useCallback(
    (t: DerivedTask) => {
      const paths = t.artifacts.slice(0, 3).map((a) => a.path).join("、");
      const text = paths
        ? `基于刚才执行「${t.title}」产出的文件（${paths}），我想继续：`
        : `基于刚才执行「${t.title}」的结果，我想继续：`;
      useSessionStore.getState().setDraft(chat.sessionId, text);
      setDraftSyncTick((n) => n + 1);
      useUiStore.getState().bumpComposerFocus();
    },
    [chat.sessionId],
  );

  const title = chat.sessionId
    ? sessionTitle(activeSummary?.title ?? null, activeSummary?.last_message ?? "")
    : chat.phase === "idle"
      ? "新对话"
      : sessionTitle(
          null,
          String(chat.items.find((i) => i.kind === "user")?.text ?? ""),
        );

  const reconnectBanner =
    conn === "reconnecting"
      ? { tone: "warn" as const, text: "连接中断，正在自动重连……回合仍在后台运行，完成后自动保存。" }
      : conn === "closed" && (chat.phase === "running" || reconnectGaveUp)
        ? {
            tone: "danger" as const,
            text: "连接已中断且未能自动恢复——回合仍在服务端继续并会保存到历史；重新打开本会话或点击重连查看进展。",
          }
        : null;

  const { splitOpen, peerSessionId, toggleSplit, pickPeer } = useChatSplitPeer(
    sessions,
    chat.sessionId,
  );

  useEffect(() => () => dragCleanupRef.current?.(), []);

  const startInspectorResize = useCallback(
    (mode: "inline" | "drawer") => (e: React.PointerEvent<HTMLDivElement>) => {
      e.preventDefault();
      e.stopPropagation();
      dragCleanupRef.current?.();

      const startX = e.clientX;
      const startW = inspectorWidth;
      setResizingInspector(true);
      const prevUserSelect = document.body.style.userSelect;
      document.body.style.userSelect = "none";

      const onMove = (ev: PointerEvent) => {
        const delta = startX - ev.clientX;
        const measuredW = chatRootRef.current?.clientWidth ?? 0;
        const containerW = measuredW > 0 ? measuredW : window.innerWidth;
        const maxW =
          mode === "inline"
            ? Math.min(
                MAX_INSPECTOR_WIDTH,
                Math.max(MIN_INSPECTOR_WIDTH, containerW - 360),
              )
            : Math.min(
                MAX_INSPECTOR_WIDTH,
                Math.max(MIN_INSPECTOR_WIDTH, Math.floor(window.innerWidth * 0.9)),
              );
        const next = Math.min(maxW, Math.max(MIN_INSPECTOR_WIDTH, Math.round(startW + delta)));
        setInspectorWidth(next);
      };

      const cleanup = () => {
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", cleanup);
        window.removeEventListener("pointercancel", cleanup);
        document.body.style.userSelect = prevUserSelect;
        setResizingInspector(false);
        dragCleanupRef.current = null;
      };

      dragCleanupRef.current = cleanup;
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", cleanup);
      window.addEventListener("pointercancel", cleanup);
    },
    [inspectorWidth, setInspectorWidth],
  );

  const handleInspectorKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLDivElement>) => {
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        setInspectorWidth(inspectorWidth + 24);
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        setInspectorWidth(inspectorWidth - 24);
      } else if (e.key === "Home") {
        e.preventDefault();
        resetInspectorWidth();
      }
    },
    [inspectorWidth, setInspectorWidth, resetInspectorWidth],
  );

  const filesActive = isWide ? inspectorOpen : inspectorDrawerOpen;
  const toggleFilesPanel = () => {
    if (isWide) toggleInspector();
    else setInspectorDrawerOpen(!inspectorDrawerOpen);
  };
  const derivedArtifactsCount = derivedTasks.reduce((n, t) => n + t.artifacts.length, 0);

  const firstMemory = chat.memoryCandidates[0] ?? null;

  const showExpandButton = railCollapsed || !isDesktop;
  const isEmptyChat =
    chat.items.length === 0 &&
    !chat.approval &&
    !chat.plan &&
    derivedTasks.length === 0 &&
    derivedJobs.length === 0;

  const composerProps = {
    active,
    running: chat.phase === "running",
    disabled: conn === "connecting" || conn === "reconnecting",
    focusSignal: composerFocusTick,
    draftSyncTick,
    draftKey: chat.sessionId ?? NEW_DRAFT_KEY,
    pendingAttachments,
    attaching,
    workspaceName: wsInfo?.name,
    workspacePath: wsInfo?.root,
    onPickWorkspace: () => setWsOpen(true),
    currentModel,
    modelOptions,
    modelSwitching,
    configured,
    onSelectModel: handleSelectModel,
    onOpenModelSettings: () => navigate("/settings"),
    onSend: handleSend,
    onAttach: (files: File[]) =>
      attachFiles(files).then((r) => {
        if (r === "offline") toast.error("附件上传失败——请检查连接后重试");
        else if (r === "limit") toast.info("单条消息最多 8 个附件");
        return r;
      }),
    onRemoveAttachment: removePendingAttachment,
    onEnhance: handleEnhance,
    onLaunchIdea: handleLaunchIdeaFromText,
    onStop: () => void stop(),
  };

  return (
    <div ref={chatRootRef} className="flex h-full min-h-0 flex-1">
      {/* 主对话列 */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* 极简顶栏：展开侧栏钮（仅侧栏隐藏时）+ 会话标题 ｜ 文件 + 更多 */}
        <header className="flex h-[52px] shrink-0 items-center gap-2.5 border-b border-edge/80 bg-canvas/85 px-5 backdrop-blur-md">
          {showExpandButton && (
            <>
              <button
                type="button"
                onClick={() => {
                  if (isDesktop) toggleRailCollapsed();
                  else setSessionDrawerOpen(true);
                }}
                title="展开侧栏（Ctrl+B）"
                aria-label="展开侧栏"
                className="rounded-lg p-1.5 text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75"
                  strokeLinecap="round" strokeLinejoin="round" className="h-4 w-4" aria-hidden>
                  <rect x="3" y="4" width="18" height="16" rx="2" />
                  <path d="M9 4v16" />
                </svg>
              </button>

              <button
                type="button"
                onClick={() => {
                  navigate("/chat");
                  newSession();
                  useUiStore.getState().bumpComposerFocus();
                }}
                title="新建对话（Ctrl+Shift+O）"
                className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-edge bg-surface px-2 py-1 text-[12px] font-medium text-ink transition-colors hover:border-accent/40 hover:text-accent"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
                  strokeLinecap="round" className="h-3.5 w-3.5" aria-hidden>
                  <path d="M12 5v14M5 12h14" />
                </svg>
                <span>新建对话</span>
              </button>
            </>
          )}

          {PHASE_DOT[chat.phase] && (
            <span className={`h-2 w-2 shrink-0 rounded-full ${PHASE_DOT[chat.phase]}`} />
          )}

          <span className="min-w-0 truncate text-[14px] font-semibold tracking-[-0.015em] text-ink">
            {title}
          </span>

          <div className="ml-auto flex shrink-0 items-center gap-2">
            <button
              type="button"
              onClick={toggleFilesPanel}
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

            {/* 更多诊断/高级菜单（收纳 BudgetBar / 过程档位 / 分屏） */}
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
                  {chat.budget && (
                    <div className="mb-2 rounded-xl bg-canvas p-2.5">
                      <div className="mb-1.5 text-[11px] font-medium text-ink-3">本会话消耗</div>
                      <BudgetBar budget={chat.budget} />
                    </div>
                  )}

                  <button
                    type="button"
                    onClick={() => setVerbosity(VERBOSITY_NEXT[verbosity])}
                    className="flex w-full items-center justify-between rounded-xl px-3 py-2 text-left text-[13px] text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
                  >
                    <span>过程细节档位</span>
                    <span className="rounded-md bg-surface-2 px-1.5 py-0.5 text-[11px] font-medium text-ink">
                      {VERBOSITY_LABEL[verbosity]}
                    </span>
                  </button>

                  <button
                    type="button"
                    onClick={() => {
                      toggleSplit();
                      setMoreOpen(false);
                    }}
                    className="hidden w-full items-center justify-between rounded-xl px-3 py-2 text-left text-[13px] text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink xl:flex"
                  >
                    <span>分屏对照另一会话</span>
                    <span className="text-[11px] text-ink-3">{splitOpen ? "开启" : "关闭"}</span>
                  </button>
                </div>
              )}
            </div>
          </div>
        </header>

        {/* 横幅区 */}
        {(configured === false || reconnectBanner || historyGap || chat.error || shouldShowWaitHint(chat.phase, silentSeconds)) && (
          <div className="shrink-0 space-y-px">
            {configured === false && (
              <Link
                to="/settings"
                className="block border-b border-accent/20 bg-accent-tint/70 px-5 py-2 text-center text-[13px] font-medium text-accent transition-colors hover:bg-accent-tint"
              >
                尚未配置模型服务——点击前往「设置」填写 API Key →
              </Link>
            )}
            {chat.error && (
              <div className="bg-danger/10 px-5 py-2 text-center text-[13px] text-danger">
                出错：{chat.error}（重新发送即可重试）
                {verbosity === "debug" && chat.errorTrace && (
                  <details className="mx-auto mt-1.5 max-w-3xl text-left">
                    <summary className="cursor-pointer text-[11px] text-danger/80">
                      堆栈详情（调试档）
                    </summary>
                    <pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap rounded-lg bg-canvas/60 p-2 font-mono text-[11px] leading-4 text-danger/90">
                      {chat.errorTrace}
                    </pre>
                  </details>
                )}
              </div>
            )}
            {historyGap && (
              <div className="flex items-center justify-center gap-3 bg-warn/10 px-5 py-2 text-center text-[13px] text-warn">
                <span>
                  重连后部分历史帧已被丢弃（缓冲区上限），中间一段对话未能恢复。
                </span>
                <button
                  type="button"
                  onClick={dismissHistoryGap}
                  className="shrink-0 rounded-lg border border-warn/40 bg-surface px-2 py-0.5 text-[12px] font-medium text-warn transition-colors hover:bg-surface-2"
                >
                  知道了
                </button>
              </div>
            )}
            {reconnectBanner && (
              <div
                className={`flex items-center justify-center gap-3 px-5 py-2 text-center text-[13px] ${
                  reconnectBanner.tone === "warn"
                    ? "bg-warn/10 text-warn"
                    : "bg-danger/10 text-danger"
                }`}
              >
                <span>{reconnectBanner.text}</span>
                {reconnectBanner.tone === "danger" && (
                  <button
                    type="button"
                    onClick={reconnectNow}
                    className="shrink-0 rounded-lg border border-danger/40 bg-surface px-2 py-0.5 text-[12px] font-medium text-danger transition-colors hover:bg-surface-2"
                  >
                    重连
                  </button>
                )}
              </div>
            )}
            {shouldShowWaitHint(chat.phase, silentSeconds) && (
              <div className="bg-warn/10 px-5 py-2 text-center text-[13px] text-warn">
                已等待 {silentSeconds} 秒未见模型输出——首次响应慢或网络较慢时会这样；
                若持续停滞，多为网络无法直连模型端点，可到「设置 → 测试连接」验证，
                或点底部「停止」。网络确属偏慢时，可在全局配置文件
                （%APPDATA%\ResearchAssistant\.env）中加 RA_LLM_FIRST_BYTE_TIMEOUT=30
                缩短首字节等待（单位秒）。
              </div>
            )}
          </div>
        )}

        {isEmptyChat ? (
          <div
            data-testid="centered-empty-state"
            className="flex min-h-0 flex-1 flex-col items-center justify-center overflow-y-auto px-6 py-8"
          >
            <div className="flex w-full max-w-2xl flex-col items-center text-center">
              <div className="mb-4 rounded-[18px] bg-surface p-1.5 shadow-card ring-1 ring-edge">
                <LogoMark className="h-10 w-10 rounded-[12px]" />
              </div>
              <div className="text-[11px] font-semibold uppercase tracking-[0.14em] text-accent">
                Research Studio
              </div>
              <h2 className="mt-1.5 text-[24px] font-semibold tracking-[-0.025em] text-ink">
                今天想探索什么 Idea？
              </h2>
              <p className="mt-2 mb-6 max-w-md text-[13.5px] leading-6 text-ink-2">
                先自由聊聊想法、拖入数据或文献；思路成熟后，点输入框下方「一键落地」自动执行交付。
              </p>

              <Composer {...composerProps} centered />

              <div className="mt-5 flex w-full flex-col gap-2">
                {SUGGESTIONS.map((s) => (
                  <button
                    key={s}
                    type="button"
                    onClick={() => void handleSend(s)}
                    className="group flex items-center justify-between gap-3 rounded-2xl border border-edge bg-surface px-4 py-2.5 text-left text-[13px] text-ink-2 shadow-card transition-all duration-150 hover:-translate-y-px hover:border-accent/40 hover:text-ink active:translate-y-0"
                  >
                    <span>{s}</span>
                    <IconArrowRight className="h-4 w-4 shrink-0 text-ink-3 transition-transform duration-150 group-hover:translate-x-0.5 group-hover:text-accent" />
                  </button>
                ))}
              </div>
            </div>
          </div>
        ) : (
          <>
            {/* 消息流 + 回到底部 pill */}
            <div className="relative min-h-0 flex-1">
              <MessageList
                chat={chat}
                containerRef={containerRef}
                opsEnabled={opsEnabled}
                onOpenFile={handleOpenFile}
                onPickSuggestion={(t) => void handleSend(t)}
                onCopyMessage={handleCopyMessage}
                onRegenerate={handleRegenerate}
                onEditSubmit={handleEditSubmit}
                onLaunchIdea={handleLaunchIdeaFromText}
              />
              <AnimatePresence>
                {!pinned && (
                  <motion.button
                    key="back-to-bottom"
                    type="button"
                    onClick={scrollToBottom}
                    initial={{ opacity: 0, y: 12, scale: 0.96 }}
                    animate={{ opacity: 1, y: 0, scale: 1 }}
                    exit={{ opacity: 0, y: 8, transition: { duration: 0.15, ease: "easeIn" } }}
                    transition={{ duration: 0.18, ease: "easeOut" }}
                    className="absolute bottom-4 right-5 z-20 flex items-center gap-2 rounded-full border border-edge bg-surface py-1.5 pl-3.5 pr-2.5 text-[13px] font-medium shadow-card transition-colors hover:bg-surface-2"
                  >
                    回到底部
                    {missedCount > 0 && (
                      <span className="rounded-full bg-accent-tint px-2 py-0.5 text-[11px] font-medium text-accent-hover dark:text-accent">
                        {missedCount} 条新消息
                      </span>
                    )}
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
                      strokeLinecap="round" strokeLinejoin="round" className="h-3.5 w-3.5 text-ink-3" aria-hidden>
                      <path d="M12 5v14" />
                      <path d="m19 12-7 7-7-7" />
                    </svg>
                  </motion.button>
                )}
              </AnimatePresence>
            </div>

            {/* 审批卡 / Plan 确认卡 */}
            <AnimatePresence>
              {chat.approval && (
                <motion.div
                  initial={{ opacity: 0, y: 12 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0, y: 12 }}
                  className="mx-auto w-full max-w-3xl px-4 pb-2"
                >
                  <ApprovalCard approval={chat.approval} onRespond={respondApproval} />
                </motion.div>
              )}
              {!chat.approval && chat.plan && (
                <motion.div
                  initial={{ opacity: 0, y: 12 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0, y: 12 }}
                  className="mx-auto w-full max-w-3xl px-4 pb-2"
                >
                  <PlanCard plan={chat.plan} onRespond={respondPlan} />
                </motion.div>
              )}
            </AnimatePresence>

            {/* 轻量化记忆建议条（收敛为单行胶囊，不堆叠多张大卡） */}
            {firstMemory && !chat.approval && !chat.plan && (
              <div className="mx-auto w-full max-w-3xl px-4 pb-2">
                <div className="flex flex-wrap items-center gap-2 rounded-xl border border-accent/25 bg-accent-tint/55 px-3 py-1.5 text-[12px]">
                  <IconSparkle className="h-3.5 w-3.5 shrink-0 text-accent" />
                  <span className="min-w-0 flex-1 truncate text-ink">
                    建议记住：{firstMemory.text}
                    {chat.memoryCandidates.length > 1 && `（另有 ${chat.memoryCandidates.length - 1} 条）`}
                  </span>
                  <button
                    type="button"
                    onClick={() => respondMemoryCandidate(firstMemory.id, true, "workspace")}
                    className="rounded-md bg-accent-solid px-2 py-0.5 font-medium text-on-accent"
                  >
                    记住
                  </button>
                  <button
                    type="button"
                    onClick={() => respondMemoryCandidate(firstMemory.id, true, "user")}
                    className="rounded-md border border-accent/40 bg-surface px-2 py-0.5 text-accent-hover dark:text-accent"
                  >
                    跨项目
                  </button>
                  <button
                    type="button"
                    onClick={() => respondMemoryCandidate(firstMemory.id, false)}
                    className="rounded-md px-1.5 py-0.5 text-ink-3 hover:text-ink"
                  >
                    忽略
                  </button>
                </div>
              </div>
            )}

            {/* 对话内原地「落地执行」追踪卡 */}
            <ChatExecutionPanel
              tasks={derivedTasks}
              jobs={derivedJobs}
              liveTask={liveTask}
              onObserve={(id) => void observeTask(id)}
              onStop={() => void stopTask()}
              onSteer={steerTask}
              onRespondApproval={respondTaskApproval}
              onOpenFile={handleOpenDirectPath}
              onBringToChat={handleBringTaskToChat}
            />

            <Composer {...composerProps} />
          </>
        )}
      </div>

      {/* 分屏对照栏 */}
      {splitOpen && (
        <div className="hidden w-[360px] shrink-0 border-l border-edge xl:block">
          <PeerSessionPanel
            sessionId={peerSessionId || null}
            sessions={sessions}
            excludeId={chat.sessionId}
            onPick={pickPeer}
            onClose={toggleSplit}
          />
        </div>
      )}

      {/* 宽屏按需内联产出面板（默认收起，支持左右拖拽调整宽度） */}
      {isWide && inspectorOpen && (
        <>
          <div
            role="separator"
            aria-orientation="vertical"
            aria-label="调整产出文件面板宽度"
            aria-valuemin={MIN_INSPECTOR_WIDTH}
            aria-valuemax={MAX_INSPECTOR_WIDTH}
            aria-valuenow={inspectorWidth}
            tabIndex={0}
            title="拖动调整宽度（双击恢复默认）"
            data-testid="inspector-resize-handle"
            onPointerDown={startInspectorResize("inline")}
            onDoubleClick={resetInspectorWidth}
            onKeyDown={handleInspectorKeyDown}
            className={`group relative w-1 shrink-0 cursor-col-resize select-none border-l border-edge transition-colors hover:bg-accent/40 focus:bg-accent/50 focus:outline-none ${
              resizingInspector ? "bg-accent/55" : "bg-transparent"
            }`}
          >
            <span
              aria-hidden
              className="absolute inset-y-0 -left-1 -right-1"
            />
          </div>
          <div
            data-testid="inspector-inline-pane"
            style={{
              width: `${inspectorWidth}px`,
              maxWidth: "min(720px, calc(100% - 360px))",
            }}
            className="flex h-full shrink-0 flex-col bg-canvas"
          >
            <ArtifactsPanel
              rootRelPath={dockRoot}
              refreshKey={dockRefreshKey}
              onCollapse={toggleInspector}
            />
          </div>
        </>
      )}

      {/* 窄屏检查器抽屉 */}
      {!isWide && inspectorDrawerOpen && (
        <div
          data-testid="inspector-drawer"
          className="fixed inset-0 z-30 bg-black/20"
          onMouseDown={() => setInspectorDrawerOpen(false)}
        >
          <aside
            aria-label="检查器"
            style={{ width: `${inspectorWidth}px`, maxWidth: "90vw" }}
            className="absolute bottom-0 right-0 top-0 border-l border-edge bg-canvas shadow-xl"
            onMouseDown={(e) => e.stopPropagation()}
          >
            <div
              role="separator"
              aria-orientation="vertical"
              aria-label="调整产出文件面板宽度"
              aria-valuemin={MIN_INSPECTOR_WIDTH}
              aria-valuemax={MAX_INSPECTOR_WIDTH}
              aria-valuenow={inspectorWidth}
              tabIndex={0}
              title="拖动调整宽度（双击恢复默认）"
              data-testid="inspector-drawer-resize-handle"
              onPointerDown={startInspectorResize("drawer")}
              onDoubleClick={resetInspectorWidth}
              onKeyDown={handleInspectorKeyDown}
              className={`absolute bottom-0 left-0 top-0 z-10 w-1.5 -translate-x-1/2 cursor-col-resize select-none transition-colors hover:bg-accent/40 focus:bg-accent/50 focus:outline-none ${
                resizingInspector ? "bg-accent/55" : "bg-transparent"
              }`}
            />
            <div className="flex h-full w-full flex-col">
              <ArtifactsPanel
                rootRelPath={dockRoot}
                refreshKey={dockRefreshKey}
                onCollapse={() => setInspectorDrawerOpen(false)}
              />
            </div>
          </aside>
        </div>
      )}

      {wsOpen && wsInfo && (
        <WorkspaceModal
          info={wsInfo}
          onClose={() => setWsOpen(false)}
          onSwitched={(next) => {
            setWsInfo(next);
            setWsOpen(false);
            setPreviewPaths(null);
            if (splitOpen) toggleSplit();
            pickPeer("");
            useTaskStore.getState().reset();
            newSession();
            navigate("/chat");
            toast.success(`已切换到「${next.name}」`);
            refreshSessions().catch((err) => {
              toast.error(`刷新会话列表失败：${err instanceof Error ? err.message : String(err)}`);
            });
            void useTaskStore.getState().refreshRuns().catch(() => {});
            void useTaskStore.getState().refreshDurableTasks().catch(() => {});
          }}
        />
      )}

      <IdeaExecuteModal
        open={executeOpen}
        sessionId={chat.sessionId}
        focusText={briefFocusText}
        draftMessages={draftMessages}
        pendingAttachments={pendingAttachments}
        taskBusy={liveTask.phase === "running"}
        onClose={() => setExecuteOpen(false)}
        onLaunch={handleLaunchExecution}
      />

      {previewPaths && previewPaths.length > 0 && (
        <FilePreviewModal paths={previewPaths} onClose={() => setPreviewPaths(null)} />
      )}
    </div>
  );
}
