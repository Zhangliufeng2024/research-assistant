import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { AnimatePresence, motion } from "framer-motion";
import { useShallow } from "zustand/react/shallow";
import { api } from "@/lib/api";
import { candidatePreviewPaths } from "@/lib/artifacts";
import { sessionTitle } from "@/lib/format";
import { recordConfiguredModels } from "@/lib/modelHistory";
import { normalizePermissionMode, type PermissionMode } from "@/lib/permissionMode";
import { useChatStore } from "@/stores/chatStore";
import { NEW_DRAFT_KEY } from "@/stores/sessionStore";
import { usePrefsStore } from "@/stores/prefsStore";
import { useTaskStore } from "@/stores/taskStore";
import { toast } from "@/stores/toastStore";
import { useUiStore } from "@/stores/uiStore";
import { useWorkspaceStore } from "@/stores/workspaceStore";
import { usePinnedScroll } from "@/hooks/usePinnedScroll";
import { useMediaQuery } from "@/hooks/useMediaQuery";
import { useChatBootstrap } from "@/hooks/useChatBootstrap";
import { useChatDerivedTasks } from "@/hooks/useChatDerivedTasks";
import { useChatDockRefresh } from "@/hooks/useChatDockRefresh";
import { useChatInspector } from "@/hooks/useChatInspector";
import { useChatMessageActions } from "@/hooks/useChatMessageActions";
import { useChatScrollAnchors } from "@/hooks/useChatScrollAnchors";
import { useChatSessionRouting } from "@/hooks/useChatSessionRouting";
import { useChatWaitWatchdog } from "@/hooks/useChatWaitWatchdog";
import { IconArrowRight, IconSparkle, LogoMark } from "@/components/icons";
import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { ChatBanners } from "@/components/chat/ChatBanners";
import { ChatExecutionPanel } from "@/components/chat/ChatExecutionPanel";
import { ChatHeader } from "@/components/chat/ChatHeader";
import { ChatInspectorPane } from "@/components/chat/ChatInspectorPane";
import { Composer, type EnhanceOutcome } from "@/components/chat/Composer";
import { FilePreviewModal } from "@/components/chat/FilePreviewModal";
import { IdeaExecuteModal } from "@/components/chat/IdeaExecuteModal";
import { MessageList, SUGGESTIONS, WorkspaceProfileEmptyHint } from "@/components/chat/MessageList";
import { PlanCard } from "@/components/chat/PlanCard";
import { WorkspaceModal, type WorkspaceModalTab } from "@/components/chat/WorkspaceModal";
import {
  QuickTemplateCards,
  type QuickTemplateCardDef,
} from "@/components/tasks/QuickTemplateCards";

/** 极简主对话工作台（默认首页）：
 * 聚焦「聊 Idea → 转为任务 → 对话内跟进与迭代」主干道；
 * 费用指标、过程详细度等诊断项收进顶栏「···」菜单，空会话默认不占右侧栏。 */
export function ChatView({ active = true }: { active?: boolean }) {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const pathnameRef = useRef(pathname);
  pathnameRef.current = pathname;
  const {
    conn,
    reconnectGaveUp,
    historyGap,
    chat,
    sessions,
    pendingAttachments,
    attaching,
    storeDraftSyncTick,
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
      storeDraftSyncTick: s.draftSyncTick,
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
  const [wsModalTab, setWsModalTab] = useState<WorkspaceModalTab>("profile");
  const [executeOpen, setExecuteOpen] = useState(false);
  const [briefFocusText, setBriefFocusText] = useState("");
  const [quickPreset, setQuickPreset] = useState<QuickTemplateCardDef | null>(null);
  const [draftSyncTick, setDraftSyncTick] = useState(0);
  const [modelSwitching, setModelSwitching] = useState(false);
  const [permissionMode, setPermissionMode] = useState<PermissionMode>("auto");
  const permissionModeOverriddenRef = useRef(false);
  const chatRootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .get<{
        effective_permission_mode?: string;
        permission_mode?: string;
        approval_mode?: string;
      }>("/api/status")
      .then((res) => {
        if (cancelled || permissionModeOverriddenRef.current) return;
        setPermissionMode(
          normalizePermissionMode(
            res.effective_permission_mode ?? res.permission_mode,
            res.approval_mode,
          ),
        );
      })
      .catch(() => {});
    const onDefaultChanged = (ev: Event) => {
      if (permissionModeOverriddenRef.current) return;
      const next = (ev as CustomEvent<PermissionMode>).detail;
      if (next) setPermissionMode(next);
    };
    window.addEventListener("ra:permission-mode-default-changed", onDefaultChanged);
    return () => {
      cancelled = true;
      window.removeEventListener("ra:permission-mode-default-changed", onDefaultChanged);
    };
  }, []);

  const handlePermissionModeChange = useCallback((mode: PermissionMode) => {
    permissionModeOverriddenRef.current = true;
    setPermissionMode(mode);
  }, []);

  const {
    configured,
    wsInfo,
    setWsInfo,
    currentModel,
    modelOptions,
    refreshSettings,
  } = useChatBootstrap(refreshSessions, active);
  const storeWsInfo = useWorkspaceStore((s) => s.info);
  const activeWsInfo = storeWsInfo ?? wsInfo;

  useEffect(() => {
    const onWorkspaceSwitched = () => {
      setPreviewPaths(null);
      setExecuteOpen(false);
      useTaskStore.getState().reset();
      useChatStore.getState().newSession();
      useChatStore.setState({ sessions: [] });
      refreshSessions().catch((err) => {
        toast.error(`刷新会话列表失败：${err instanceof Error ? err.message : String(err)}`);
      });
      void api
        .get<NonNullable<typeof wsInfo>>("/api/workspace")
        .then((info) => {
          if (info?.root) {
            setWsInfo(info);
            useWorkspaceStore.getState().setInfo(info);
          }
        })
        .catch(() => {});
      refreshSettings();
      void useTaskStore.getState().refreshRuns().catch(() => {});
      void useTaskStore.getState().refreshDurableTasks().catch(() => {});
      void useTaskStore.getState().refreshWorkflows().catch(() => {});
      if (pathnameRef.current.startsWith("/chat/")) {
        navigate("/chat", { replace: true });
      }
    };
    const onProfileChanged = () => {
      void useTaskStore.getState().refreshWorkflows().catch(() => {});
    };
    const onOpenWorkspaceModal = (ev: Event) => {
      if (!useWorkspaceStore.getState().info) {
        void useWorkspaceStore.getState().refresh();
      }
      const tab = (ev as CustomEvent<{ tab?: WorkspaceModalTab } | undefined>).detail?.tab;
      setWsModalTab(tab === "directory" ? "directory" : "profile");
      setWsOpen(true);
    };
    window.addEventListener("ra:workspace-switched", onWorkspaceSwitched);
    window.addEventListener("ra:workspace-profile-changed", onProfileChanged);
    window.addEventListener("ra:open-workspace-modal", onOpenWorkspaceModal);
    return () => {
      window.removeEventListener("ra:workspace-switched", onWorkspaceSwitched);
      window.removeEventListener("ra:workspace-profile-changed", onProfileChanged);
      window.removeEventListener("ra:open-workspace-modal", onOpenWorkspaceModal);
    };
  }, [navigate, refreshSessions, refreshSettings, setWsInfo]);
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

  const bumpDraftSyncTick = useCallback(() => setDraftSyncTick((n) => n + 1), []);
  const {
    derivedTasks,
    derivedJobs,
    handleLaunchExecution,
    handleBringTaskToChat,
  } = useChatDerivedTasks({
    sessionId: chat.sessionId,
    liveTask,
    permissionMode,
    startTask,
    promoteSession,
    refreshSessions,
    onDraftSynced: bumpDraftSyncTick,
  });

  const handleOpenFile = useCallback(
    (p: string) => setPreviewPaths(candidatePreviewPaths(p, dockRoot)),
    [dockRoot],
  );
  const handleOpenDirectPath = useCallback((p: string) => setPreviewPaths([p]), []);
  const handleLaunchIdeaFromText = useCallback((text: string) => {
    setQuickPreset(null);
    setBriefFocusText(text);
    setExecuteOpen(true);
  }, []);

  // 首屏快捷卡片：只打开对应任务模板表单并预填默认配置。
  // 投稿前体检使用专用确定性入口，直接归口任务页的「投稿前体检」表单。
  const handleQuickCardPick = useCallback(
    (card: QuickTemplateCardDef) => {
      if (card.workflowId === "pre_submission_check") {
        navigate("/runs?compose=pre_submission_check");
        return;
      }
      setBriefFocusText("");
      setQuickPreset(card);
      setExecuteOpen(true);
    },
    [navigate],
  );

  const handleSend = useCallback(
    async (text: string) => {
      try {
        const r = await send(text, { permissionMode });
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
    [send, refreshSessions, permissionMode],
  );

  const handleEnhance = useCallback(async (text: string): Promise<EnhanceOutcome> => {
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
  }, []);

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

  const title = chat.sessionId
    ? sessionTitle(activeSummary?.title ?? null, activeSummary?.last_message ?? "")
    : chat.phase === "idle"
      ? "新对话"
      : sessionTitle(
          null,
          String(chat.items.find((i) => i.kind === "user")?.text ?? ""),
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
    draftSyncTick: draftSyncTick + storeDraftSyncTick,
    draftKey: chat.sessionId ?? NEW_DRAFT_KEY,
    pendingAttachments,
    attaching,
    workspaceName: activeWsInfo?.name,
    workspacePath: activeWsInfo?.root,
    onPickWorkspace: () => {
      setWsModalTab("directory");
      setWsOpen(true);
    },
    currentModel,
    modelOptions,
    modelSwitching,
    configured,
    permissionMode,
    onPermissionModeChange: handlePermissionModeChange,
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
        <ChatHeader
          showExpandButton={showExpandButton}
          onExpandSidebar={() => {
            if (isDesktop) toggleRailCollapsed();
            else setSessionDrawerOpen(true);
          }}
          onNewChat={() => {
            navigate("/chat");
            newSession();
            useUiStore.getState().bumpComposerFocus();
          }}
          phase={chat.phase}
          title={title}
          filesActive={filesActive}
          derivedArtifactsCount={derivedArtifactsCount}
          onToggleFilesPanel={toggleFilesPanel}
          budget={chat.budget}
          verbosity={verbosity}
          onChangeVerbosity={setVerbosity}
        />

        <ChatBanners
          configured={configured}
          conn={conn}
          reconnectGaveUp={reconnectGaveUp}
          historyGap={historyGap}
          chat={chat}
          verbosity={verbosity}
          silentSeconds={silentSeconds}
          onReconnectNow={reconnectNow}
          onDismissHistoryGap={dismissHistoryGap}
        />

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
                先自由聊聊想法、拖入数据或文献；思路成熟后，点输入框下方「转为任务」生成任务草稿。
              </p>
              <WorkspaceProfileEmptyHint className="-mt-3 mb-5" />

              <QuickTemplateCards
                profile={activeWsInfo?.profile ?? null}
                onPick={handleQuickCardPick}
                className="mb-4 w-full"
              />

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
                    <svg
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="2"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      className="h-3.5 w-3.5 text-ink-3"
                      aria-hidden
                    >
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

            {/* 轻量化记忆建议条 */}
            {firstMemory && !chat.approval && !chat.plan && (
              <div className="mx-auto w-full max-w-3xl px-4 pb-2">
                <div className="flex flex-wrap items-center gap-2 rounded-xl border border-accent/25 bg-accent-tint/55 px-3 py-1.5 text-[12px]">
                  <IconSparkle className="h-3.5 w-3.5 shrink-0 text-accent" />
                  <span className="min-w-0 flex-1 truncate text-ink">
                    建议记住：{firstMemory.text}
                    {chat.memoryCandidates.length > 1 &&
                      `（另有 ${chat.memoryCandidates.length - 1} 条）`}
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

      <ChatInspectorPane
        chatRootRef={chatRootRef}
        isWide={isWide}
        inspectorOpen={inspectorOpen}
        inspectorDrawerOpen={inspectorDrawerOpen}
        inspectorWidth={inspectorWidth}
        setInspectorWidth={setInspectorWidth}
        resetInspectorWidth={resetInspectorWidth}
        toggleInspector={toggleInspector}
        setInspectorDrawerOpen={setInspectorDrawerOpen}
        dockRoot={dockRoot}
        dockRefreshKey={dockRefreshKey}
      />

      {wsOpen && activeWsInfo && (
        <WorkspaceModal
          info={activeWsInfo}
          initialTab={wsModalTab}
          onClose={() => setWsOpen(false)}
          onSwitched={(next) => {
            setWsInfo(next);
            useWorkspaceStore.getState().setInfo(next);
            setWsOpen(false);
            window.dispatchEvent(new CustomEvent("ra:workspace-switched"));
            navigate("/chat");
            toast.success(`已切换到「${next.name}」`);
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
        preset={
          quickPreset
            ? {
                workflowId: quickPreset.workflowId,
                title: quickPreset.defaultTitle,
                goal: quickPreset.defaultGoal,
              }
            : null
        }
        onClose={() => {
          setExecuteOpen(false);
          setQuickPreset(null);
        }}
        onLaunch={handleLaunchExecution}
      />

      {previewPaths && previewPaths.length > 0 && (
        <FilePreviewModal paths={previewPaths} onClose={() => setPreviewPaths(null)} />
      )}
    </div>
  );
}
