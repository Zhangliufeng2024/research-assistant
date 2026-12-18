import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { AnimatePresence, motion } from "framer-motion";
import { useShallow } from "zustand/react/shallow";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { BudgetBar } from "@/components/chat/BudgetBar";
import { FilePreviewModal } from "@/components/chat/FilePreviewModal";
import { StageRerunModal } from "@/components/tasks/StageRerunModal";
import { StageStepper } from "@/components/tasks/StageStepper";
import {
  QuickTemplateCards,
  type QuickTemplateCardDef,
} from "@/components/tasks/QuickTemplateCards";
import {
  LogDrawer,
  TaskArtifactsDock,
} from "@/components/tasks/TaskDrawers";
import {
  TaskFilesPanel,
  WorkflowStepsStepper,
} from "@/components/tasks/TaskFilesPanel";
import {
  STANDARD_WORKFLOW_IDS,
  TaskComposerModal,
  TaskLaunchSection,
} from "@/components/tasks/TaskLaunchSection";
import { SourceSessionLink } from "@/components/tasks/taskPieces";
import {
  RUN_BADGE,
  runNameFromOutputDir,
  type StatusFilter,
} from "@/components/tasks/tasksViewModel";
import { useTaskWorkspace } from "@/components/tasks/useTaskWorkspace";
import { useEscapeStack } from "@/hooks/useEscapeStack";
import { api } from "@/lib/api";
import { normalizePermissionMode, type PermissionMode } from "@/lib/permissionMode";
import { RUN_STATUS_LABEL } from "@/lib/protocolTask";
import type { TaskGateCtx } from "@/lib/taskGate";
import type { PipelineStageKey } from "@/lib/types";
import { type DurableTask, type RunSummary, useTaskStore } from "@/stores/taskStore";
import { useChatStore } from "@/stores/chatStore";
import { useSessionStore } from "@/stores/sessionStore";
import { toast } from "@/stores/toastStore";
import { useUiStore } from "@/stores/uiStore";
import {
  getAllowedWorkflowIdsForProfile,
  isWorkflowAllowedForProfile,
  useWorkspaceStore,
} from "@/stores/workspaceStore";

export { extractCitationBlameTargets } from "@/components/tasks/tasksViewModel";

/* ---------- 主视图（Master-Detail 交付物优先） ---------- */

export function TasksView() {
  const {
    conn,
    reconnectGaveUp,
    task,
    runs,
    runsLoading,
    start,
    resume,
    respondApproval,
    steer,
    stop,
    deleteTask,
    deleteRun,
    refreshRuns,
    durableTasks,
    refreshDurableTasks,
    workflows,
    workflowsLoading,
    refreshWorkflows,
    observe,
    restart,
    reconnectNow,
  } = useTaskStore(
    useShallow((s) => ({
      conn: s.conn,
      reconnectGaveUp: s.reconnectGaveUp,
      task: s.task,
      runs: s.runs,
      runsLoading: s.runsLoading,
      start: s.start,
      resume: s.resume,
      respondApproval: s.respondApproval,
      steer: s.steer,
      stop: s.stop,
      deleteTask: s.deleteTask,
      deleteRun: s.deleteRun,
      refreshRuns: s.refreshRuns,
      durableTasks: s.durableTasks,
      refreshDurableTasks: s.refreshDurableTasks,
      workflows: s.workflows,
      workflowsLoading: s.workflowsLoading,
      refreshWorkflows: s.refreshWorkflows,
      observe: s.observe,
      restart: s.restart,
      reconnectNow: s.reconnectNow,
    })),
  );

  const [query, setQuery] = useState("");
  const [multiAgent, setMultiAgent] = useState(true);
  const [workflowId, setWorkflowId] = useState("paper");
  const [maxCost, setMaxCost] = useState("");
  const [permissionMode, setPermissionMode] = useState<PermissionMode>("auto");
  const permissionModeOverriddenRef = useRef(false);
  const [dataFiles, setDataFiles] = useState<string[]>([]);
  const [uploadingFiles, setUploadingFiles] = useState(false);
  const [steerText, setSteerText] = useState("");
  const [notice, setNotice] = useState("");
  const [composerOpen, setComposerOpen] = useState(false);
  const [listFilter, setListFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [mobileListOpen, setMobileListOpen] = useState(false);
  const [listCollapsed, setListCollapsed] = useState(false);
  const [logsOpen, setLogsOpen] = useState(false);
  const [errorExpanded, setErrorExpanded] = useState(false);
  const [previewPath, setPreviewPath] = useState<string | null>(null);
  const [confirmStop, setConfirmStop] = useState(false);
  const [stopBusy, setStopBusy] = useState(false);
  const navigate = useNavigate();
  const tasksRootRef = useRef<HTMLDivElement>(null);
  const [deleteTarget, setDeleteTarget] = useState<DurableTask | null>(null);
  const [deleteRunTarget, setDeleteRunTarget] = useState<RunSummary | null>(null);
  const [deleteOutput, setDeleteOutput] = useState(false);
  const [deleteBusy, setDeleteBusy] = useState(false);

  const [searchParams, setSearchParams] = useSearchParams();
  const deepId = searchParams.get("id");
  const composeParam = searchParams.get("compose");
  const composeHandledRef = useRef<string | null>(null);
  const wsProfile = useWorkspaceStore((s) => s.info?.profile);

  // 首屏快捷卡片 / 对话页跳转：?compose=<workflowId> 打开对应任务模板表单并预选模板。
  useEffect(() => {
    if (!composeParam) {
      composeHandledRef.current = null;
      return;
    }
    if (composeHandledRef.current === composeParam) return;
    if (!(STANDARD_WORKFLOW_IDS as readonly string[]).includes(composeParam)) return;
    composeHandledRef.current = composeParam;
    setMultiAgent(true);
    setWorkflowId(composeParam);
    setNotice("");
    setComposerOpen(true);
    const next = new URLSearchParams(searchParams);
    next.delete("compose");
    setSearchParams(next, { replace: true });
  }, [composeParam, searchParams, setSearchParams]);

  const [rerunModal, setRerunModal] = useState<{
    open: boolean;
    stage: PipelineStageKey | null;
    targets: string[] | null;
  }>({ open: false, stage: null, targets: null });

  const inspectorOpen = useUiStore((s) => s.inspectorOpen);
  const inspectorDrawerOpen = useUiStore((s) => s.inspectorDrawerOpen);
  const wideLayout = useUiStore((s) => s.wideLayout);
  const dockCollapsed = !inspectorOpen;
  const dockVisible = wideLayout ? inspectorOpen : inspectorDrawerOpen;
  const toggleDock = useCallback(() => {
    const ui = useUiStore.getState();
    if (ui.wideLayout) {
      ui.toggleInspector();
    } else {
      ui.setInspectorDrawerOpen(!ui.inspectorDrawerOpen);
    }
  }, []);

  useEscapeStack(mobileListOpen, () => setMobileListOpen(false));
  useEscapeStack(inspectorDrawerOpen, () => useUiStore.getState().setInspectorDrawerOpen(false));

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

  const running = task.phase === "running";

  useEffect(() => {
    if (!useWorkspaceStore.getState().info) {
      void useWorkspaceStore.getState().refresh();
    }
  }, []);

  const prevWsProfileRef = useRef(wsProfile);
  useEffect(() => {
    if (prevWsProfileRef.current !== wsProfile) {
      prevWsProfileRef.current = wsProfile;
      void refreshWorkflows().catch(() => {});
    }
    if (multiAgent && !isWorkflowAllowedForProfile(workflowId, wsProfile)) {
      setWorkflowId(getAllowedWorkflowIdsForProfile(wsProfile)[0] ?? "paper");
    }
  }, [wsProfile, multiAgent, workflowId, refreshWorkflows]);

  useEffect(() => {
    const onProfileChanged = () => {
      void refreshWorkflows().catch(() => {});
      const latestProfile = useWorkspaceStore.getState().info?.profile;
      setWorkflowId((prev) => {
        if (multiAgent && !isWorkflowAllowedForProfile(prev, latestProfile)) {
          return getAllowedWorkflowIdsForProfile(latestProfile)[0] ?? "paper";
        }
        return prev;
      });
    };
    window.addEventListener("ra:workspace-profile-changed", onProfileChanged);
    return () => {
      window.removeEventListener("ra:workspace-profile-changed", onProfileChanged);
    };
  }, [multiAgent, refreshWorkflows]);

  useEffect(() => {
    // 模板下拉框按当前体系提供允许的标准工作流，
    // 仅当当前选择是已消失的非标准工作流时才回退到列表首项。
    const isStandard = (STANDARD_WORKFLOW_IDS as readonly string[]).includes(workflowId);
    if (
      workflows.length > 0 &&
      !isStandard &&
      !workflows.some((item) => item.id === workflowId)
    ) {
      const allowed = getAllowedWorkflowIdsForProfile(wsProfile);
      setWorkflowId(
        workflows.find((w) => isWorkflowAllowedForProfile(w.id, wsProfile))?.id ??
          allowed[0] ??
          "paper",
      );
    }
  }, [workflows, workflowId, wsProfile]);

  const closeMobileList = useCallback(() => setMobileListOpen(false), []);
  const {
    setSelection,
    paperDetail,
    paperLoading,
    runEvents,
    dockRefreshKey,
    liveDurableTask,
    selectedRunSummary,
    selectedDurableTask,
    effectiveRunName,
    effectiveTaskId,
    isLiveSelected,
    dockRoot,
    bgRunning,
    recoverable,
    filteredRuns,
    selectedStatus,
    selectedTitle,
    selectedBudget,
    isSelectedRunning,
    isPaperWorkflow,
    stages,
    rfSubTargets,
    nonPaperSteps,
    logEntries,
    primaryFiles,
    selectRun,
    selectDurableTask,
  } = useTaskWorkspace({
    task,
    runs,
    durableTasks,
    workflows,
    deepId,
    listFilter,
    statusFilter,
    refreshRuns,
    refreshDurableTasks,
    refreshWorkflows,
    onSelectComplete: closeMobileList,
  });

  useEffect(() => {
    setErrorExpanded(false);
  }, [effectiveTaskId, task.error]);

  const isStopping = (isLiveSelected && liveDurableTask?.status === "stopping") || stopBusy;
  const canRerun = Boolean(
    (effectiveTaskId || effectiveRunName) && !isSelectedRunning && !running && !reconnectGaveUp,
  );
  const rerunDisabledReason = reconnectGaveUp
    ? "任务连接已断开，请先点击「立即重连」恢复观察"
    : isSelectedRunning || running
      ? "任务正在运行中，请先停止后再重跑阶段"
      : !effectiveTaskId && !effectiveRunName
        ? "请先选择一个已创建的运行记录"
        : null;

  const gateCtx: TaskGateCtx = {
    boundTaskId: task.taskId,
    localRunning: running,
    channelBusy: conn === "connecting" || conn === "open",
  };

  function observeTask(taskId: string) {
    setSelection({
      taskId,
      runName: runNameFromOutputDir(durableTasks.find((t) => t.id === taskId)?.output_dir),
    });
    void observe(taskId).then((res) => {
      if (res === "offline") toast.error("无法建立与服务端的连接");
      else setNotice("");
    });
  }

  async function performStop() {
    setStopBusy(true);
    try {
      await stop();
      toast.success("已发送停止指令，任务将在安全点退出");
      setNotice("");
    } catch (e) {
      toast.error(`停止失败：${(e as Error).message}`);
    } finally {
      setStopBusy(false);
      setConfirmStop(false);
    }
  }

  function openDeleteConfirm(target: DurableTask) {
    setDeleteTarget(target);
    setDeleteOutput(false);
  }

  async function performDelete() {
    if (!deleteTarget) return;
    setDeleteBusy(true);
    const targetId = deleteTarget.id;
    try {
      const res = await deleteTask(targetId, { deleteOutput });
      if (effectiveTaskId === targetId) {
        setSelection({ taskId: null, runName: null });
      }
      if (res.output_deleted) {
        toast.success("已删除历史任务及输出目录");
      } else {
        toast.success("已删除历史任务");
      }
      setDeleteTarget(null);
      setDeleteOutput(false);
    } catch (e) {
      toast.error(`删除失败：${e instanceof Error ? e.message : "未知错误"}`);
    } finally {
      setDeleteBusy(false);
    }
  }

  async function performDeleteRun() {
    if (!deleteRunTarget) return;
    setDeleteBusy(true);
    const targetName = deleteRunTarget.name;
    try {
      await deleteRun(targetName);
      if (effectiveRunName === targetName) {
        setSelection({ taskId: null, runName: null });
      }
      toast.success("已删除本地任务目录");
      setDeleteRunTarget(null);
    } catch (e) {
      toast.error(`删除失败：${e instanceof Error ? e.message : "未知错误"}`);
    } finally {
      setDeleteBusy(false);
    }
  }

  const handleRefineInChat = useCallback(
    (docxRelPath: string) => {
      const fullRel = dockRoot ? `${dockRoot}/${docxRelPath}` : docxRelPath;
      useChatStore.getState().newSession();
      const prompt = `请使用 read_document 读取 @${fullRel} ，帮我对其指定章节进行深度精修与论证加强（修改后请保留原结构以便导出 Word 原生修订版）。\n\n我想先精修的部分与要求：`;
      useSessionStore.getState().setDraft(null, prompt);
      useChatStore.getState().bumpDraftSync();
      navigate("/");
    },
    [dockRoot, navigate],
  );

  function handleQuickCardPick(card: QuickTemplateCardDef) {
    setMultiAgent(true);
    setWorkflowId(card.workflowId);
    setNotice("");
    setComposerOpen(true);
    if (card.workflowId !== "pre_submission_check") {
      setQuery((prev) => (prev.trim() ? prev : card.defaultGoal));
    }
  }

  function addDataFile(path: string) {
    const clean = path.trim();
    if (!clean) return;
    setDataFiles((prev) => (prev.includes(clean) ? prev : [...prev, clean]));
  }

  function removeDataFile(path: string) {
    setDataFiles((prev) => prev.filter((p) => p !== path));
  }

  async function uploadDataFiles(files: File[]) {
    if (files.length === 0) return;
    setUploadingFiles(true);
    try {
      const form = new FormData();
      for (const f of files) form.append("files", f, f.name);
      const res = await api.upload<{
        ok?: boolean;
        path?: string;
        sources?: Array<{ path?: string; name?: string }>;
      }>("/api/sources/upload", form);
      const added: string[] = [];
      for (const src of res.sources ?? []) {
        if (src.path) added.push(src.path);
      }
      if (added.length === 0 && res.path) added.push(res.path);
      if (added.length > 0) {
        setDataFiles((prev) => {
          const next = [...prev];
          for (const p of added) {
            if (!next.includes(p)) next.push(p);
          }
          return next;
        });
        toast.success(`已上传 ${added.length} 个文件`);
      } else {
        toast.info("文件已导入参考资料库");
      }
    } catch (e) {
      toast.error(`上传失败：${e instanceof Error ? e.message : "未知错误"}`);
    } finally {
      setUploadingFiles(false);
    }
  }

  async function launch() {
    const r = await start({
      query,
      multiAgent,
      workflowId,
      permissionMode,
      dataFiles: dataFiles.length > 0 ? dataFiles : undefined,
      maxCostUsd: maxCost.trim() ? Number(maxCost) : null,
    });
    if (r === "empty") setNotice("请填写研究主题");
    else if (r === "offline") setNotice("无法建立与服务端的连接");
    else {
      setQuery("");
      setDataFiles([]);
      setComposerOpen(false);
      setNotice("");
    }
  }

  const masterListContent = (
    <TaskLaunchSection
      composerOpen={composerOpen}
      onToggleComposer={() => setComposerOpen((v) => !v)}
      listFilter={listFilter}
      onListFilterChange={setListFilter}
      statusFilter={statusFilter}
      onStatusFilterChange={setStatusFilter}
      query={query}
      onQueryChange={setQuery}
      multiAgent={multiAgent}
      onMultiAgentChange={setMultiAgent}
      workflowId={workflowId}
      onWorkflowIdChange={setWorkflowId}
      workflows={workflows}
      workflowsLoading={workflowsLoading}
      maxCost={maxCost}
      onMaxCostChange={setMaxCost}
      permissionMode={permissionMode}
      onPermissionModeChange={handlePermissionModeChange}
      dataFiles={dataFiles}
      onAddDataFile={addDataFile}
      onRemoveDataFile={removeDataFile}
      onUploadDataFiles={(files) => void uploadDataFiles(files)}
      uploadingFiles={uploadingFiles}
      running={running}
      notice={notice}
      onLaunch={() => void launch()}
      runs={runs}
      runsLoading={runsLoading}
      durableTasks={durableTasks}
      bgRunning={bgRunning}
      recoverable={recoverable}
      filteredRuns={filteredRuns}
      effectiveTaskId={effectiveTaskId}
      effectiveRunName={effectiveRunName}
      gateCtx={gateCtx}
      onSelectDurableTask={selectDurableTask}
      onSelectRun={selectRun}
      onObserveTask={observeTask}
      onRestartTask={(t) => {
        void restart(t).then((res) => {
          if (res === "offline") toast.error("无法建立与服务端的连接");
        });
      }}
      onDeleteTask={openDeleteConfirm}
      onDeleteRun={(r) => setDeleteRunTarget(r)}
      onCollapseList={() => setListCollapsed(true)}
      renderComposer={false}
      workspaceProfile={wsProfile}
    />
  );

  return (
    <div ref={tasksRootRef} className="flex h-full min-h-0">
      {/* 桌面端左栏（>=1024px，可收起） */}
      {!listCollapsed && (
        <aside className="hidden w-72 shrink-0 border-r border-edge bg-canvas lg:block">
          {masterListContent}
        </aside>
      )}

      {/* 移动端/窄屏响应式抽屉（<1024px） */}
      {mobileListOpen && (
        <div
          className="fixed inset-0 z-40 flex bg-black/35 lg:hidden"
          onMouseDown={() => setMobileListOpen(false)}
        >
          <aside
            aria-label="运行列表抽屉"
            className="h-full w-80 max-w-[85vw] border-r border-edge bg-canvas shadow-2xl"
            onMouseDown={(e) => e.stopPropagation()}
          >
            {masterListContent}
          </aside>
        </div>
      )}

      {/* 右侧详情检查器 */}
      <div className="flex min-w-0 flex-1 flex-col">
        {(reconnectGaveUp || ((conn === "reconnecting" || conn === "closed") && running)) && (
          <div
            className={`flex shrink-0 items-center justify-center gap-3 px-4 py-1.5 text-[12px] ${
              conn === "reconnecting" ? "bg-warn/10 text-warn" : "bg-danger/10 text-danger"
            }`}
          >
            <span>
              {conn === "reconnecting"
                ? "任务连接中断，正在自动重连并回放遗漏事件…"
                : "自动重连已暂停；后台任务仍可能继续运行。"}
            </span>
            {(conn === "closed" || reconnectGaveUp) && (
              <button
                type="button"
                onClick={reconnectNow}
                className="rounded-md border border-danger/40 bg-surface px-2 py-0.5"
              >
                立即重连
              </button>
            )}
          </div>
        )}

        {/* 单一紧凑顶栏：元信息 + BudgetBar + 控制钮 + 阶段步进器 */}
        <header className="shrink-0 space-y-3 border-b border-edge bg-canvas px-5 py-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <button
              type="button"
              onClick={() => setMobileListOpen(true)}
              aria-label="打开运行列表"
              className="rounded-lg border border-edge bg-surface px-2.5 py-1 text-[12px] font-medium text-ink-2 hover:text-ink lg:hidden"
            >
              运行列表
            </button>

            {listCollapsed && (
              <button
                type="button"
                onClick={() => setListCollapsed(false)}
                aria-label="展开任务列表"
                title="展开任务列表"
                className="hidden items-center gap-1 rounded-lg border border-edge bg-surface px-2.5 py-1 text-[12px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-ink lg:inline-flex"
              >
                展开列表
              </button>
            )}

            <h1
              className="min-w-0 flex-1 truncate text-[15px] font-semibold text-ink"
              title={selectedTitle}
            >
              {selectedTitle}
            </h1>

            {selectedStatus !== "idle" && (
              <span
                className={`shrink-0 rounded-md px-2 py-0.5 text-[11px] font-medium ${
                  RUN_BADGE[selectedStatus] || RUN_BADGE.interrupted
                }`}
              >
                {RUN_STATUS_LABEL[selectedStatus] || selectedStatus}
              </span>
            )}

            <SourceSessionLink sessionId={selectedDurableTask?.source_session_id} />

            {selectedBudget && (
              <div className="hidden xl:block">
                <BudgetBar budget={selectedBudget} />
              </div>
            )}

            <div className="flex shrink-0 items-center gap-2">
              {!isLiveSelected && isSelectedRunning && effectiveTaskId && (
                <button
                  type="button"
                  onClick={() => observeTask(effectiveTaskId)}
                  className="rounded-lg bg-accent-tint px-2.5 py-1 text-[12px] font-medium text-accent-hover dark:text-accent"
                >
                  实时跟踪
                </button>
              )}

              {isPaperWorkflow && effectiveRunName && !isSelectedRunning && !running && (
                <button
                  type="button"
                  onClick={() =>
                    void resume(effectiveRunName).then((res) => {
                      if (res === "offline") toast.error("无法建立与服务端的连接");
                    })
                  }
                  className="rounded-lg border border-edge bg-surface px-2.5 py-1 text-[12px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent"
                >
                  断点续跑
                </button>
              )}

              {isLiveSelected && running && (
                <button
                  type="button"
                  onClick={() => setConfirmStop(true)}
                  disabled={isStopping}
                  className="rounded-lg border border-edge bg-surface px-2.5 py-1 text-[12px] font-medium text-danger transition-colors hover:bg-surface-2 disabled:opacity-60"
                >
                  {isStopping ? "正在停止…" : "停止"}
                </button>
              )}

              {(effectiveTaskId || (!selectedDurableTask && selectedRunSummary)) && (
                <>
                  <span className="h-4 w-px bg-edge" aria-hidden />
                  <button
                    type="button"
                    disabled={isSelectedRunning || isStopping}
                    title={
                      isSelectedRunning || isStopping
                        ? "任务正在运行中，请先停止后再删除"
                        : "删除当前任务"
                    }
                    onClick={() => {
                      if (effectiveTaskId) {
                        openDeleteConfirm(
                          selectedDurableTask ?? {
                            id: effectiveTaskId,
                            query: selectedTitle,
                            mode: task.mode || "pipeline",
                            status: selectedStatus,
                            created_at: 0,
                            updated_at: 0,
                            output_dir: dockRoot,
                          },
                        );
                      } else if (selectedRunSummary) {
                        setDeleteRunTarget(selectedRunSummary);
                      }
                    }}
                    className="rounded-lg border border-edge bg-surface px-2.5 py-1 text-[12px] font-medium text-danger transition-colors hover:border-danger/50 hover:bg-danger/5 disabled:cursor-not-allowed disabled:text-ink-3 disabled:opacity-45"
                  >
                    删除
                  </button>
                </>
              )}

              <button
                type="button"
                onClick={toggleDock}
                title={dockRoot ? `产出目录：${dockRoot}` : "产出文件树"}
                aria-pressed={dockVisible}
                className={`rounded-lg border px-2.5 py-1 text-[12px] font-medium transition-colors ${
                  dockVisible
                    ? "border-accent/50 bg-accent-tint text-accent-hover dark:text-accent"
                    : "border-edge bg-surface text-ink-2 hover:border-accent/40 hover:text-ink"
                }`}
              >
                产出树
              </button>
            </div>
          </div>

          {isPaperWorkflow ? (
            <StageStepper
              stages={stages}
              canRerun={canRerun}
              rerunDisabledReason={rerunDisabledReason}
              onRerunStage={(st, targets) =>
                setRerunModal({ open: true, stage: st, targets: targets ?? null })
              }
            />
          ) : (
            <WorkflowStepsStepper steps={nonPaperSteps} />
          )}
        </header>

        {/* 实时审批与错误提示 */}
        <AnimatePresence>
          {isLiveSelected && task.approval && (
            <motion.div
              initial={{ opacity: 0, y: 10 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: 10 }}
              className="mx-auto w-full max-w-2xl px-5 pt-3"
            >
              <ApprovalCard approval={task.approval} onRespond={respondApproval} />
            </motion.div>
          )}
        </AnimatePresence>

        {isLiveSelected && task.error && (
          <div className="shrink-0 border-b border-danger/20 bg-danger/10 px-5 py-2 text-[13px] text-danger">
            {task.error.length > 240 ? (
              <div className="space-y-1.5">
                <div className="flex items-start justify-between gap-3">
                  <p className={errorExpanded ? "font-medium" : "line-clamp-2 min-w-0 flex-1 break-words"}>
                    {errorExpanded ? "任务执行失败（详细门控/错误报告）" : task.error}
                  </p>
                  <button
                    type="button"
                    aria-expanded={errorExpanded}
                    onClick={() => setErrorExpanded((v) => !v)}
                    className="shrink-0 rounded-md border border-danger/30 bg-surface/80 px-2 py-0.5 text-[11.5px] font-medium text-danger transition-colors hover:bg-surface"
                  >
                    {errorExpanded ? "收起" : "展开详情"}
                  </button>
                </div>
                {errorExpanded && (
                  <pre className="max-h-56 overflow-y-auto whitespace-pre-wrap break-words rounded-lg border border-danger/20 bg-surface/85 p-2.5 font-mono text-[12px] leading-relaxed text-danger">
                    {task.error}
                  </pre>
                )}
              </div>
            ) : (
              <p className="break-words">{task.error}</p>
            )}
          </div>
        )}

        {/* 交付物优先的中心画布 */}
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-5">
          <QuickTemplateCards
            profile={wsProfile}
            onPick={handleQuickCardPick}
            className="mb-4"
          />
          <TaskFilesPanel
            effectiveRunName={effectiveRunName}
            effectiveTaskId={effectiveTaskId}
            paperDetail={paperDetail}
            paperLoading={paperLoading}
            primaryFiles={primaryFiles}
            isSelectedRunning={isSelectedRunning}
            dockRoot={dockRoot}
            dockRefreshKey={dockRefreshKey}
            canRerun={canRerun}
            isPaperWorkflow={isPaperWorkflow}
            rfSubTargets={rfSubTargets}
            runEvents={runEvents}
            onPreviewPath={setPreviewPath}
            onOpenRerun={(stage, targets) => setRerunModal({ open: true, stage, targets })}
            onRefineInChat={handleRefineInChat}
            onOpenNewTask={() => setComposerOpen(true)}
          />
        </div>

        {/* 实时引导输入（仅运行中显示） */}
        {isLiveSelected && running && (
          <div className="shrink-0 border-t border-edge bg-canvas px-5 py-2">
            <div className="mx-auto flex max-w-2xl items-center gap-2">
              <input
                value={steerText}
                onChange={(e) => setSteerText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && steerText.trim()) {
                    steer(steerText);
                    setSteerText("");
                  }
                }}
                placeholder="引导指令（Enter 注入下一步）…"
                className="flex-1 rounded-xl border border-edge bg-surface px-3.5 py-1.5 text-[13px] outline-none transition-colors placeholder:text-ink-3 focus:border-accent/60"
              />
              <button
                type="button"
                onClick={() => {
                  if (steerText.trim()) {
                    steer(steerText);
                    setSteerText("");
                  }
                }}
                disabled={!steerText.trim()}
                className="rounded-xl bg-surface-2 px-3 py-1.5 text-[13px] font-medium transition-colors hover:bg-edge disabled:opacity-50"
              >
                注入
              </button>
            </div>
          </div>
        )}

        <LogDrawer
          open={logsOpen}
          onToggle={() => setLogsOpen((v) => !v)}
          entries={logEntries}
        />
      </div>

      <TaskArtifactsDock
        dockCollapsed={dockCollapsed}
        inspectorDrawerOpen={inspectorDrawerOpen}
        dockRoot={dockRoot}
        dockRefreshKey={dockRefreshKey}
        onToggleDock={toggleDock}
        onCloseDrawer={() => useUiStore.getState().setInspectorDrawerOpen(false)}
        containerRef={tasksRootRef}
      />

      {previewPath && (
        <FilePreviewModal paths={[previewPath]} onClose={() => setPreviewPath(null)} />
      )}

      <StageRerunModal
        open={isPaperWorkflow && rerunModal.open}
        stage={rerunModal.stage}
        initialTargets={rerunModal.targets}
        availableSubTargets={rfSubTargets}
        taskId={effectiveTaskId}
        resumeRun={effectiveRunName}
        query={selectedDurableTask?.query || selectedRunSummary?.query || null}
        runTitle={selectedTitle}
        onClose={() => setRerunModal({ open: false, stage: null, targets: null })}
      />

      <ConfirmDialog
        open={confirmStop}
        title="停止当前任务？"
        description="任务会在下一个安全点中断，已完成的阶段性产物保留；之后可从任意阶段继续或重跑。"
        confirmLabel="停止任务"
        danger
        busy={stopBusy}
        onCancel={() => setConfirmStop(false)}
        onConfirm={() => void performStop()}
      />

      <ConfirmDialog
        open={deleteTarget !== null}
        title="删除历史任务？"
        description={
          deleteTarget
            ? (() => {
                const firstLine = (deleteTarget.query || deleteTarget.id)
                  .split(/\r?\n/)
                  .map((s: string) => s.trim())
                  .find(Boolean) || deleteTarget.id;
                const label = firstLine.length > 80 ? `${firstLine.slice(0, 80)}…` : firstLine;
                return `确定要删除任务「${label}」的历史记录吗？删除后将无法恢复任务日志与步骤记录。`;
              })()
            : undefined
        }
        confirmLabel="确认删除"
        danger
        busy={deleteBusy}
        onCancel={() => {
          setDeleteTarget(null);
          setDeleteOutput(false);
        }}
        onConfirm={() => void performDelete()}
      >
        <label className="mt-3 flex cursor-pointer items-center gap-2 rounded-lg border border-edge bg-canvas px-3 py-2 text-[12px] text-ink-2 select-none">
          <input
            type="checkbox"
            checked={deleteOutput}
            disabled={deleteBusy}
            onChange={(e) => setDeleteOutput(e.target.checked)}
            className="accent-[var(--ra-accent)]"
          />
          <span>同时删除该任务的输出目录文件</span>
        </label>
      </ConfirmDialog>

      <ConfirmDialog
        open={deleteRunTarget !== null}
        title="删除本地任务目录？"
        description={
          deleteRunTarget
            ? `确定要删除本地运行目录「${deleteRunTarget.paper?.title || deleteRunTarget.name}」吗？该操作会移除磁盘上的生成文件且不可恢复。`
            : undefined
        }
        confirmLabel="确认删除"
        danger
        busy={deleteBusy}
        onCancel={() => setDeleteRunTarget(null)}
        onConfirm={() => void performDeleteRun()}
      />

      <TaskComposerModal
        open={composerOpen}
        onClose={() => setComposerOpen(false)}
        query={query}
        onQueryChange={setQuery}
        multiAgent={multiAgent}
        onMultiAgentChange={setMultiAgent}
        workflowId={workflowId}
        onWorkflowIdChange={setWorkflowId}
        workflows={workflows}
        workflowsLoading={workflowsLoading}
        maxCost={maxCost}
        onMaxCostChange={setMaxCost}
        permissionMode={permissionMode}
        onPermissionModeChange={handlePermissionModeChange}
        dataFiles={dataFiles}
        onAddDataFile={addDataFile}
        onRemoveDataFile={removeDataFile}
        onUploadDataFiles={(files) => void uploadDataFiles(files)}
        uploadingFiles={uploadingFiles}
        running={running}
        notice={notice}
        onLaunch={() => void launch()}
        workspaceProfile={wsProfile}
      />
    </div>
  );
}
