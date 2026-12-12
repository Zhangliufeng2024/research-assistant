import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { AnimatePresence, motion } from "framer-motion";
import { useShallow } from "zustand/react/shallow";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { Markdown } from "@/components/Markdown";
import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { BudgetBar } from "@/components/chat/BudgetBar";
import { FilePreviewModal } from "@/components/chat/FilePreviewModal";
import { DynamicWorkflowPanel } from "@/components/tasks/DynamicWorkflowPanel";
import { StageRerunModal } from "@/components/tasks/StageRerunModal";
import { StageStepper } from "@/components/tasks/StageStepper";
import {
  FigureCard,
  LogDrawer,
  SchedulerQueueDrawer,
  TaskArtifactsDock,
} from "@/components/tasks/TaskDrawers";
import { TaskLaunchSection } from "@/components/tasks/TaskLaunchSection";
import { TaskQualityAuditPanel } from "@/components/tasks/TaskQualityAuditPanel";
import { SourceSessionLink } from "@/components/tasks/taskPieces";
import {
  mapRunEventsToActivity,
  RUN_BADGE,
  runNameFromOutputDir,
  type ParsedPlan,
  type SchedulerJob,
  type SelectionState,
  type StatusFilter,
} from "@/components/tasks/tasksViewModel";
import { useEscapeStack } from "@/hooks/useEscapeStack";
import { api } from "@/lib/api";
import { resolveTaskDockRoot } from "@/lib/artifacts";
import { reduceDynamicWorkflow } from "@/lib/dynamicWorkflow";
import { sessionTitle } from "@/lib/format";
import {
  derivePipelineStages,
  isCompleteStatus,
  RUN_STATUS_LABEL,
} from "@/lib/protocolTask";
import type { TaskGateCtx } from "@/lib/taskGate";
import type {
  PaperDetail,
  PipelineStageKey,
  RunEventRecord,
} from "@/lib/types";
import {
  useTaskStore,
  type DurableTask,
  type RunSummary,
} from "@/stores/taskStore";
import { toast } from "@/stores/toastStore";
import { useUiStore } from "@/stores/uiStore";

export { extractCitationBlameTargets } from "@/components/tasks/tasksViewModel";

type WorkflowStepStatus = "pending" | "running" | "done" | "failed" | "cancelled";

interface WorkflowStepNode {
  id: string;
  title: string;
  role?: string;
  status: WorkflowStepStatus;
  elapsedSeconds?: number;
}

const FALLBACK_WORKFLOW_STEPS: Record<
  string,
  Array<{ id: string; title: string; role: string }>
> = {
  research_sprint: [
    { id: "scope", title: "问题界定", role: "planner" },
    { id: "evidence", title: "证据汇总", role: "literature_researcher" },
    { id: "action", title: "研究行动方案", role: "reviewer" },
  ],
  data_analysis: [
    { id: "analysis_plan", title: "分析计划", role: "planner" },
    { id: "analysis_run", title: "执行分析", role: "data_analyst" },
    { id: "interpretation", title: "结果解释", role: "scientific_writer" },
  ],
  rebuttal: [
    { id: "triage_comments", title: "拆解审稿意见", role: "planner" },
    { id: "revise_manuscript", title: "修订稿件内容", role: "scientific_writer" },
    { id: "draft_response", title: "撰写返修回复", role: "rebuttal_writer" },
  ],
};

function normalizeStepStatus(raw: unknown): WorkflowStepStatus {
  if (raw === "complete" || raw === "done") return "done";
  if (raw === "running" || raw === "start") return "running";
  if (raw === "failed" || raw === "error") return "failed";
  if (raw === "cancelled") return "cancelled";
  return "pending";
}

const WF_STEP_STYLE: Record<
  WorkflowStepStatus,
  { label: string; nodeCls: string; pillCls: string }
> = {
  done: {
    label: "已完成",
    nodeCls: "border-ok/50 bg-ok/5",
    pillCls: "bg-ok/15 text-ok",
  },
  running: {
    label: "执行中",
    nodeCls: "border-accent bg-accent-tint/50 ring-1 ring-accent/25",
    pillCls: "bg-accent-tint text-accent-hover dark:text-accent",
  },
  failed: {
    label: "失败",
    nodeCls: "border-danger/50 bg-danger/5",
    pillCls: "bg-danger/15 text-danger",
  },
  cancelled: {
    label: "已取消",
    nodeCls: "border-edge bg-surface-2/50",
    pillCls: "bg-surface-2 text-ink-3",
  },
  pending: {
    label: "等待",
    nodeCls: "border-edge bg-surface",
    pillCls: "bg-surface-2 text-ink-3",
  },
};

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
  const [outputFormat, setOutputFormat] = useState<"docx" | "tex" | "both">("both");
  const [journalTemplate, setJournalTemplate] = useState("IEEE");
  const [dataFiles, setDataFiles] = useState<string[]>([]);
  const [uploadingFiles, setUploadingFiles] = useState(false);
  const [steerText, setSteerText] = useState("");
  const [notice, setNotice] = useState("");
  const [composerOpen, setComposerOpen] = useState(false);
  const [listFilter, setListFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [mobileListOpen, setMobileListOpen] = useState(false);
  const [logsOpen, setLogsOpen] = useState(false);
  const [queueOpen, setQueueOpen] = useState(false);
  const [previewPath, setPreviewPath] = useState<string | null>(null);

  const [confirmStop, setConfirmStop] = useState(false);
  const [stopBusy, setStopBusy] = useState(false);

  const [searchParams] = useSearchParams();
  const deepId = searchParams.get("id");

  const [selection, setSelection] = useState<SelectionState>({
    runName: null,
    taskId: null,
  });

  useEffect(() => {
    if (!deepId) return;
    const matchedTask = durableTasks.find((t) => t.id === deepId);
    if (matchedTask) {
      setSelection({
        taskId: matchedTask.id,
        runName: runNameFromOutputDir(matchedTask.output_dir),
      });
      return;
    }
    const matchedRun = runs.find((r) => r.name === deepId);
    if (matchedRun) {
      setSelection({ runName: matchedRun.name, taskId: null });
    }
  }, [deepId, durableTasks, runs]);

  const [paperDetail, setPaperDetail] = useState<PaperDetail | null>(null);
  const [paperLoading, setPaperLoading] = useState(false);
  const [runEvents, setRunEvents] = useState<RunEventRecord[]>([]);
  const [taskEvents, setTaskEvents] = useState<RunEventRecord[]>([]);
  const [planData, setPlanData] = useState<ParsedPlan | null>(null);
  const [schedulerJobs, setSchedulerJobs] = useState<SchedulerJob[]>([]);
  const [retryingJobId, setRetryingJobId] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const schedulerInFlightRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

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

  const running = task.phase === "running";

  const fetchSchedulerJobs = useCallback(async () => {
    if (schedulerInFlightRef.current) return;
    schedulerInFlightRef.current = true;
    try {
      const res = await api.get<SchedulerJob[]>("/api/scheduler/jobs");
      if (!mountedRef.current) return;
      setSchedulerJobs(Array.isArray(res) ? res : []);
    } catch {
      /* 后台队列查询失败或未在测试中 mock 时静默忽略 */
    } finally {
      schedulerInFlightRef.current = false;
    }
  }, []);

  // 初始加载
  useEffect(() => {
    document.title = "研究助手 · 任务";
    refreshRuns().catch(() => {});
    refreshDurableTasks().catch(() => {});
    refreshWorkflows().catch(() => {});
    void fetchSchedulerJobs();
  }, [refreshRuns, refreshDurableTasks, refreshWorkflows, fetchSchedulerJobs]);

  // 展开后台任务队列时，每 5s 轮询一次（带 hidden 与 in-flight 守卫）
  useEffect(() => {
    if (!queueOpen) return;
    void fetchSchedulerJobs();
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      void fetchSchedulerJobs();
    }, 5000);
    return () => window.clearInterval(timer);
  }, [queueOpen, fetchSchedulerJobs]);

  useEffect(() => {
    if (workflows.length > 0 && !workflows.some((item) => item.id === workflowId)) {
      setWorkflowId(workflows[0].id);
    }
  }, [workflows, workflowId]);

  const [dockRefreshKey, setDockRefreshKey] = useState(0);
  const prevPhaseRef = useRef(task.phase);
  useEffect(() => {
    if (prevPhaseRef.current === "running" && task.phase !== "running") {
      setDockRefreshKey((k) => k + 1);
      refreshRuns().catch(() => {});
      refreshDurableTasks().catch(() => {});
    }
    prevPhaseRef.current = task.phase;
  }, [task.phase, refreshRuns, refreshDurableTasks]);

  // 当前 liveTask 关联的持久化任务
  const liveDurableTask = useMemo(
    () =>
      durableTasks.find((t) => t.id === task.taskId) ??
      durableTasks.find((t) => t.status === "running" || t.status === "stopping" || t.status === "queued") ??
      null,
    [durableTasks, task.taskId],
  );

  // 初始化或跟踪默认选中项：若 liveTask 正在运行或刚切换到新 taskId，自动同步选区并刷新持久化列表
  const prevLiveTaskIdRef = useRef<string | null>(null);
  useEffect(() => {
    if (task.taskId && task.taskId !== prevLiveTaskIdRef.current) {
      prevLiveTaskIdRef.current = task.taskId;
      const matched = durableTasks.find((t) => t.id === task.taskId);
      const rn = runNameFromOutputDir(matched?.output_dir) ?? task.resumeRun ?? null;
      setSelection({ taskId: task.taskId, runName: rn });
      refreshDurableTasks().catch(() => {});
    } else if (!task.taskId) {
      prevLiveTaskIdRef.current = null;
    }
  }, [task.taskId, task.resumeRun, durableTasks, refreshDurableTasks]);

  useEffect(() => {
    setSelection((cur) => {
      if (cur.runName && runs.some((r) => r.name === cur.runName)) return cur;
      if (cur.taskId && durableTasks.some((t) => t.id === cur.taskId)) {
        const matched = durableTasks.find((t) => t.id === cur.taskId);
        const nextRun = runNameFromOutputDir(matched?.output_dir);
        if (!cur.runName && nextRun) {
          return { taskId: cur.taskId, runName: nextRun };
        }
        return cur;
      }
      if (cur.taskId && cur.taskId === task.taskId) {
        return cur;
      }
      if (liveDurableTask) {
        return {
          taskId: liveDurableTask.id,
          runName: runNameFromOutputDir(liveDurableTask.output_dir),
        };
      }
      if (runs[0]) {
        const matchedTask = durableTasks.find(
          (t) => runNameFromOutputDir(t.output_dir) === runs[0]!.name,
        );
        return { runName: runs[0]!.name, taskId: matchedTask?.id ?? null };
      }
      if (durableTasks[0]) {
        return {
          taskId: durableTasks[0].id,
          runName: runNameFromOutputDir(durableTasks[0].output_dir),
        };
      }
      return cur;
    });
  }, [runs, durableTasks, liveDurableTask, task.taskId]);

  const selectedRunSummary = useMemo(
    () => (selection.runName ? runs.find((r) => r.name === selection.runName) ?? null : null),
    [runs, selection.runName],
  );
  const selectedDurableTask = useMemo(() => {
    if (selection.taskId) {
      const byId = durableTasks.find((t) => t.id === selection.taskId);
      if (byId) return byId;
    }
    if (selection.runName) {
      return durableTasks.find((t) => runNameFromOutputDir(t.output_dir) === selection.runName) ?? null;
    }
    return null;
  }, [durableTasks, selection.taskId, selection.runName]);

  const effectiveRunName =
    selection.runName ?? runNameFromOutputDir(selectedDurableTask?.output_dir) ?? null;
  const effectiveTaskId = selection.taskId ?? selectedDurableTask?.id ?? null;

  const isLiveSelected = Boolean(
    task.phase !== "idle" &&
      ((task.taskId && effectiveTaskId && task.taskId === effectiveTaskId) ||
        (task.resumeRun && effectiveRunName && task.resumeRun === effectiveRunName) ||
        (!effectiveTaskId && !effectiveRunName)),
  );

  const dockRoot = resolveTaskDockRoot(selectedDurableTask?.output_dir, effectiveRunName);

  // 切换选中运行/任务时，完整拉取论文交付物、stage events 与 plan.json
  useEffect(() => {
    let alive = true;
    if (!effectiveRunName) {
      setPaperDetail(null);
      setRunEvents([]);
      setPlanData(null);
      return;
    }
    setPaperLoading(true);
    Promise.allSettled([
      api.get<PaperDetail>(`/api/papers/${encodeURIComponent(effectiveRunName)}`),
      api.get<{ total: number; events: RunEventRecord[] }>(
        `/api/runs/${encodeURIComponent(effectiveRunName)}/events?tail=500`,
      ),
    ])
      .then(([pRes, eRes]) => {
        if (!alive) return;
        setPaperDetail(pRes.status === "fulfilled" ? pRes.value : null);
        setRunEvents(eRes.status === "fulfilled" && Array.isArray(eRes.value.events) ? eRes.value.events : []);
      })
      .finally(() => {
        if (alive) setPaperLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [effectiveRunName, dockRefreshKey]);

  useEffect(() => {
    let alive = true;
    if (!dockRoot) {
      setPlanData(null);
      return;
    }
    api
      .get<{ kind?: string; content?: string }>(
        `/api/workspace/file?path=${encodeURIComponent(`${dockRoot}/.ra/artifacts/plan.json`)}`,
      )
      .then((res) => {
        if (!alive || !res?.content) return;
        const parsed = JSON.parse(res.content) as {
          sections?: Array<{ name?: string } | string>;
          figures?: Array<{ name?: string; filename?: string }>;
        };
        const sections = (parsed.sections ?? [])
          .map((s) => (typeof s === "string" ? s : s.name || ""))
          .filter(Boolean);
        const figures = (parsed.figures ?? [])
          .map((f) => ({ name: f.name || f.filename || "", filename: f.filename }))
          .filter((f) => f.name);
        setPlanData({ sections, figures });
      })
      .catch(() => {
        if (alive) setPlanData(null);
      });
    return () => {
      alive = false;
    };
  }, [dockRoot, dockRefreshKey]);

  useEffect(() => {
    let alive = true;
    if (!effectiveTaskId || isLiveSelected) {
      setTaskEvents([]);
      return;
    }
    api
      .get<{ events?: RunEventRecord[] }>(
        `/api/tasks/${encodeURIComponent(effectiveTaskId)}/events?after=0&limit=300`,
      )
      .then((res) => {
        if (alive) setTaskEvents(Array.isArray(res.events) ? res.events : []);
      })
      .catch(() => {
        if (alive) setTaskEvents([]);
      });
    return () => {
      alive = false;
    };
  }, [effectiveTaskId, isLiveSelected]);

  // 选区辅助函数
  function selectRun(r: RunSummary) {
    const matchedTask = durableTasks.find(
      (t) => runNameFromOutputDir(t.output_dir) === r.name,
    );
    setSelection({ runName: r.name, taskId: matchedTask?.id ?? null });
    setMobileListOpen(false);
  }

  function selectDurableTask(t: DurableTask) {
    setSelection({
      taskId: t.id,
      runName: runNameFromOutputDir(t.output_dir),
    });
    setMobileListOpen(false);
  }

  // 左侧筛选
  const qLower = listFilter.trim().toLowerCase();
  const matchesFilter = (title: string, status: string) => {
    if (qLower && !title.toLowerCase().includes(qLower)) return false;
    if (statusFilter === "active") return ["queued", "running", "stopping"].includes(status);
    if (statusFilter === "done") return isCompleteStatus(status);
    if (statusFilter === "failed") return ["failed", "interrupted", "cancelled"].includes(status);
    return true;
  };

  const bgRunning = durableTasks.filter(
    (t) => ["queued", "running", "stopping"].includes(t.status) && matchesFilter(t.query, t.status),
  );
  const recoverable = durableTasks.filter(
    (t) => ["interrupted", "failed", "cancelled"].includes(t.status) && matchesFilter(t.query, t.status),
  );
  const filteredRuns = runs.filter((r) => {
    const title = r.paper?.title || r.query || r.name;
    return matchesFilter(title, r.status);
  });

  // 头部展示信息（跟随选中的任意运行/任务！）
  const selectedStatus = isLiveSelected
    ? task.phase === "running"
      ? "running"
      : task.phase === "done"
        ? "complete"
        : task.phase === "cancelled"
          ? "cancelled"
          : task.phase === "failed" || task.phase === "error"
            ? "failed"
            : selectedDurableTask?.status || selectedRunSummary?.status || "idle"
    : selectedDurableTask?.status || selectedRunSummary?.status || "idle";

  const selectedTitle =
    paperDetail?.title ||
    selectedRunSummary?.paper?.title ||
    (isLiveSelected && task.query) ||
    selectedDurableTask?.query ||
    sessionTitle(selectedRunSummary?.query || null, selectedRunSummary?.name || "") ||
    "选择或新建一次研究任务";

  const selectedBudget = isLiveSelected
    ? task.budget
    : selectedRunSummary?.budget ?? null;

  const isSelectedRunning =
    selectedStatus === "running" || selectedStatus === "queued" || selectedStatus === "stopping";
  const isStopping =
    (isLiveSelected && liveDurableTask?.status === "stopping") || stopBusy;

  // 只有论文流水线才有 5 阶段；其它工作流（research_sprint / data_analysis /
  // rebuttal）展示各自的工作流步骤进度。
  const selectedWorkflowId =
    selectedDurableTask?.workflow_id ??
    (isLiveSelected && task.mode?.startsWith("workflow:")
      ? task.mode.slice("workflow:".length)
      : "");
  // 旧运行（无 workflow_id）按论文流水线处理，保持向后兼容。
  const isPaperWorkflow = selectedWorkflowId === "paper" || selectedWorkflowId === "";

  const dynamicWorkflowView = useMemo(() => {
    if (isLiveSelected && task.dynamicWorkflow) return task.dynamicWorkflow;
    let acc: ReturnType<typeof reduceDynamicWorkflow> | null = null;
    for (const ev of taskEvents) {
      if (ev.kind !== "workflow_event") continue;
      const payload = ev.data && typeof ev.data === "object"
        ? (ev.data as { event?: unknown }).event
        : undefined;
      if (payload && typeof payload === "object") {
        acc = reduceDynamicWorkflow(acc, payload as never);
      }
    }
    return acc;
  }, [isLiveSelected, task.dynamicWorkflow, taskEvents]);

  const stages = useMemo(
    () =>
      derivePipelineStages({
        liveTask: isLiveSelected ? task : null,
        runStages: selectedRunSummary?.stages ?? null,
        runStatus: selectedStatus,
        events: runEvents,
        paperDetail,
        planSections: planData?.sections ?? null,
        planFigures: planData?.figures ?? null,
      }),
    [isLiveSelected, task, selectedRunSummary, selectedStatus, runEvents, paperDetail, planData],
  );

  const rfSubTargets = stages.find((s) => s.key === "research_figures")?.subTargets ?? [];

  const nonPaperSteps = useMemo<WorkflowStepNode[]>(() => {
    if (isPaperWorkflow || !selectedWorkflowId) return [];
    const wfMeta = workflows.find((w) => w.id === selectedWorkflowId);
    const defs =
      wfMeta?.steps?.length
        ? wfMeta.steps.map((s) => ({ id: s.id, title: s.title, role: s.role_title || s.role }))
        : FALLBACK_WORKFLOW_STEPS[selectedWorkflowId] ?? [];

    const statusById = new Map<string, { status: WorkflowStepStatus; elapsed?: number }>();
    const statusByPhase = new Map<string, WorkflowStepStatus>();

    const allEvents = [...runEvents, ...taskEvents];
    for (const ev of allEvents) {
      if (ev.kind !== "workflow_event") continue;
      const payload =
        ev.data && typeof ev.data === "object"
          ? (ev.data as { event?: Record<string, unknown> }).event
          : undefined;
      if (!payload || typeof payload !== "object") continue;
      if (payload.type === "agent_status" && typeof payload.agent_id === "string") {
        const elapsed =
          typeof payload.seconds === "number"
            ? payload.seconds
            : typeof payload.elapsed === "number"
              ? payload.elapsed
              : undefined;
        statusById.set(payload.agent_id, {
          status: normalizeStepStatus(payload.status),
          elapsed,
        });
      } else if (payload.type === "phase" && typeof payload.phase === "string") {
        statusByPhase.set(payload.phase, normalizeStepStatus(payload.status));
      }
    }

    if (dynamicWorkflowView) {
      for (const w of dynamicWorkflowView.workers) {
        if (!statusById.has(w.id)) {
          statusById.set(w.id, {
            status: normalizeStepStatus(w.status),
            elapsed: w.elapsed,
          });
        }
      }
      for (const p of dynamicWorkflowView.phases) {
        if (!statusByPhase.has(p.name)) {
          statusByPhase.set(p.name, normalizeStepStatus(p.status));
        }
      }
    }

    if (defs.length === 0) {
      if (!dynamicWorkflowView?.phases?.length) return [];
      return dynamicWorkflowView.phases.map((p, idx) => ({
        id: `phase-${idx}`,
        title: p.name,
        status: normalizeStepStatus(p.status),
      }));
    }

    const overallDone = isCompleteStatus(selectedStatus);
    return defs.map((def) => {
      const fromWorker = statusById.get(def.id);
      const fromPhase = statusByPhase.get(def.title) ?? statusByPhase.get(def.id);
      let status: WorkflowStepStatus =
        fromWorker?.status ?? fromPhase ?? "pending";
      if (status === "pending" && overallDone) {
        status = "done";
      } else if (
        status === "running" &&
        (selectedStatus === "failed" || selectedStatus === "cancelled")
      ) {
        status = selectedStatus;
      }
      return {
        id: def.id,
        title: def.title,
        role: def.role,
        status,
        elapsedSeconds: fromWorker?.elapsed,
      };
    });
  }, [
    isPaperWorkflow,
    selectedWorkflowId,
    workflows,
    runEvents,
    taskEvents,
    dynamicWorkflowView,
    selectedStatus,
  ]);

  // 是否支持阶段重跑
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

  // 日志抽屉数据源：live 走 task.activity，历史走 runEvents / taskEvents
  const logEntries = useMemo(() => {
    if (isLiveSelected && task.activity.length > 0) {
      return task.activity;
    }
    if (runEvents.length > 0) {
      return mapRunEventsToActivity(runEvents);
    }
    if (taskEvents.length > 0) {
      return mapRunEventsToActivity(taskEvents);
    }
    return [];
  }, [isLiveSelected, task.activity, runEvents, taskEvents]);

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
      if (res === "offline") setNotice("无法建立与服务端的连接");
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

  async function retrySchedulerJob(jobId: string) {
    setRetryingJobId(jobId);
    try {
      await api.post(`/api/scheduler/jobs/${encodeURIComponent(jobId)}/retry`);
      toast.success("已重新加入后台任务队列");
      await fetchSchedulerJobs();
    } catch (e) {
      toast.error(`重试失败：${e instanceof Error ? e.message : "未知错误"}`);
    } finally {
      setRetryingJobId((cur) => (cur === jobId ? null : cur));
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
      if (added.length === 0 && res.path) {
        added.push(res.path);
      }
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
      dataFiles: dataFiles.length > 0 ? dataFiles : undefined,
      outputFormat: multiAgent && (workflowId === "paper" || workflowId === "rebuttal") ? outputFormat : undefined,
      journalTemplate: multiAgent && (workflowId === "paper" || workflowId === "rebuttal") ? journalTemplate : undefined,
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
      outputFormat={outputFormat}
      onOutputFormatChange={setOutputFormat}
      journalTemplate={journalTemplate}
      onJournalTemplateChange={setJournalTemplate}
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
          if (res === "offline") setNotice("无法建立与服务端的连接");
        });
      }}
    />
  );

  const primaryFiles = useMemo(() => {
    if (!paperDetail?.files || !dockRoot) return [];
    const root = dockRoot.replace(/\/+$/, "");
    const list: Array<{ label: string; rel: string; full: string }> = [];
    if (paperDetail.files.pdf_final) {
      list.push({ label: "最终 PDF", rel: paperDetail.files.pdf_final, full: `${root}/${paperDetail.files.pdf_final}` });
    }
    if (paperDetail.files.docx_final) {
      list.push({ label: "最终 DOCX", rel: paperDetail.files.docx_final, full: `${root}/${paperDetail.files.docx_final}` });
    }
    if (paperDetail.files.tex_final) {
      list.push({ label: "LaTeX 源码", rel: paperDetail.files.tex_final, full: `${root}/${paperDetail.files.tex_final}` });
    }
    if (paperDetail.files.bibliography) {
      list.push({ label: "参考文献 .bib", rel: paperDetail.files.bibliography, full: `${root}/${paperDetail.files.bibliography}` });
    }
    for (const d of paperDetail.files.pdf_drafts ?? []) {
      list.push({ label: `草稿 ${d.split("/").pop()}`, rel: d, full: `${root}/${d}` });
    }
    for (const d of paperDetail.files.docx_drafts ?? []) {
      list.push({ label: `草稿 ${d.split("/").pop()}`, rel: d, full: `${root}/${d}` });
    }
    return list;
  }, [paperDetail, dockRoot]);

  return (
    <div className="flex h-full min-h-0">
      {/* 桌面端左栏（>=1024px） */}
      <aside className="hidden w-72 shrink-0 border-r border-edge bg-canvas lg:block">
        {masterListContent}
      </aside>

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

        {/* 单一紧凑顶栏：元信息 + BudgetBar + 控制钮 + 5 阶段 StageStepper */}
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

            <h1 className="min-w-0 flex-1 truncate text-[15px] font-semibold text-ink" title={selectedTitle}>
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

          {/* 论文流水线 5 阶段步进器；其它多阶段工作流显示对应步骤进度 */}
          {isPaperWorkflow ? (
            <StageStepper
              stages={stages}
              canRerun={canRerun}
              rerunDisabledReason={rerunDisabledReason}
              onRerunStage={(st, targets) =>
                setRerunModal({ open: true, stage: st, targets: targets ?? null })
              }
            />
          ) : nonPaperSteps.length > 0 ? (
            <div
              data-testid="workflow-stepper"
              className="grid grid-cols-[repeat(auto-fit,minmax(165px,1fr))] gap-2"
            >
              {nonPaperSteps.map((step, idx) => {
                const badge = WF_STEP_STYLE[step.status];
                return (
                  <div
                    key={step.id}
                    data-step-id={step.id}
                    data-step-status={step.status}
                    className={`flex flex-col justify-between rounded-xl border px-3 py-2 transition-colors ${badge.nodeCls}`}
                  >
                    <div className="flex items-center gap-2">
                      {step.status === "done" ? (
                        <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-ok/15 text-[11px] font-bold text-ok">
                          ✓
                        </span>
                      ) : step.status === "running" ? (
                        <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-accent-solid text-[11px] font-semibold text-on-accent">
                          <span className="h-2 w-2 animate-ping rounded-full bg-white" />
                        </span>
                      ) : step.status === "failed" ? (
                        <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-danger/15 text-[11px] font-bold text-danger">
                          !
                        </span>
                      ) : (
                        <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-edge bg-canvas text-[11px] font-semibold text-ink-3">
                          {idx + 1}
                        </span>
                      )}
                      <span className="min-w-0 flex-1 truncate text-[13px] font-semibold text-ink">
                        {step.title}
                      </span>
                      <span className={`shrink-0 rounded-md px-1.5 py-0.5 text-[11px] font-medium ${badge.pillCls}`}>
                        {badge.label}
                      </span>
                    </div>
                    {(step.role || typeof step.elapsedSeconds === "number") && (
                      <div className="mt-1 flex items-center gap-2 text-[11px] text-ink-3">
                        {step.role && <span className="truncate">{step.role}</span>}
                        {typeof step.elapsedSeconds === "number" && step.elapsedSeconds > 0 && (
                          <span className="font-mono">
                            · {step.elapsedSeconds < 60
                              ? `${step.elapsedSeconds.toFixed(1)}s`
                              : `${Math.floor(step.elapsedSeconds / 60)}m${Math.round(step.elapsedSeconds % 60)}s`}
                          </span>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          ) : null}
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
          <div className="shrink-0 bg-danger/10 px-5 py-2 text-[13px] text-danger">
            {task.error}
          </div>
        )}

        {/* 交付物优先的中心画布 */}
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-5">
          {!effectiveRunName && !effectiveTaskId ? (
            <div className="flex h-full flex-col items-center justify-center gap-2 text-center text-sm text-ink-3">
              <p>从左侧选择一次运行，或点击「+ 新建」启动研究任务。</p>
            </div>
          ) : (
            <div className="mx-auto max-w-5xl space-y-5">
              {dynamicWorkflowView && (
                <DynamicWorkflowPanel workflow={dynamicWorkflowView} />
              )}

              {/* 1. 核心交付文件 + 摘要预览 */}
              <section className="rounded-2xl border border-edge bg-surface p-5 shadow-card">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <h2 className="text-[14px] font-semibold text-ink">论文成果与摘要</h2>
                    {paperDetail && (
                      <p className="mt-0.5 text-[12px] text-ink-3">
                        {paperDetail.word_count != null ? `${paperDetail.word_count.toLocaleString()} 字 · ` : ""}
                        {paperDetail.figures_count} 图 · {paperDetail.citations_count} 引用
                      </p>
                    )}
                  </div>
                  {effectiveRunName && (
                    <button
                      type="button"
                      onClick={() =>
                        void api
                          .download(
                            `/api/papers/${encodeURIComponent(effectiveRunName)}/export`,
                            `${effectiveRunName}.zip`,
                          )
                          .catch((e) => toast.error(e instanceof Error ? e.message : "导出失败"))
                      }
                      className="rounded-lg border border-edge bg-canvas px-3 py-1.5 text-[12px] font-medium text-ink transition-colors hover:border-accent/50 hover:text-accent"
                    >
                      导出 ZIP
                    </button>
                  )}
                </div>

                {primaryFiles.length > 0 && (
                  <div className="mt-3 flex flex-wrap gap-2">
                    {primaryFiles.map((f) => (
                      <button
                        key={f.full}
                        type="button"
                        onClick={() => setPreviewPath(f.full)}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-edge bg-canvas px-2.5 py-1 text-[12px] font-medium text-ink-2 transition-colors hover:border-accent/50 hover:text-accent"
                      >
                        <span>📄</span>
                        <span>{f.label}</span>
                      </button>
                    ))}
                  </div>
                )}

                {paperLoading && !paperDetail ? (
                  <div className="mt-4 py-6 text-center text-xs text-ink-3">正在加载交付物…</div>
                ) : paperDetail?.summary_content ? (
                  <div className="mt-4 max-h-96 overflow-y-auto rounded-xl border border-edge/60 bg-canvas p-4">
                    <Markdown>{paperDetail.summary_content}</Markdown>
                  </div>
                ) : (
                  <p className="mt-3 text-[12px] text-ink-3">
                    {isSelectedRunning
                      ? "任务正在执行中，产出文件与摘要生成后将自动出现在此处。"
                      : "暂无摘要文本，可在右侧「产出树」浏览原始生成文件。"}
                  </p>
                )}
              </section>

              {/* 2. 图表画廊 */}
              {dockRoot && (paperDetail?.files?.figures?.length ?? 0) > 0 && (
                <section className="rounded-2xl border border-edge bg-surface p-5 shadow-card">
                  <div className="mb-3 flex items-center justify-between">
                    <h2 className="text-[14px] font-semibold text-ink">
                      图表画廊 ({paperDetail!.files.figures!.length})
                    </h2>
                    <span className="text-[11px] text-ink-3">
                      {isPaperWorkflow ? "点击放大预览，或定向重制单张图表" : "点击放大预览"}
                    </span>
                  </div>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                    {paperDetail!.files.figures!.map((figRel) => (
                      <FigureCard
                        key={figRel}
                        dockRoot={dockRoot}
                        relPath={figRel}
                        canRerun={canRerun}
                        showRerun={isPaperWorkflow}
                        onPreview={setPreviewPath}
                        onRerunFigure={(fileName) =>
                          setRerunModal({
                            open: true,
                            stage: "research_figures",
                            targets: [`figure_${fileName}`],
                          })
                        }
                      />
                    ))}
                  </div>
                </section>
              )}

              {/* 3. 质量门控与引文核验结果 */}
              <TaskQualityAuditPanel
                isPaperWorkflow={isPaperWorkflow}
                dockRoot={dockRoot}
                dockRefreshKey={dockRefreshKey}
                canRerun={canRerun}
                rfSubTargets={rfSubTargets}
                runEvents={runEvents}
                paperDetail={paperDetail}
                onOpenRerun={(stage, targets) => setRerunModal({ open: true, stage, targets })}
              />
            </div>
          )}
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

        {/* 可折叠的后台任务队列抽屉 */}
        <SchedulerQueueDrawer
          open={queueOpen}
          onToggle={() => setQueueOpen((v) => !v)}
          jobs={schedulerJobs}
          retryingJobId={retryingJobId}
          onRetry={(jobId) => void retrySchedulerJob(jobId)}
        />

        {/* 可折叠、可按级别与阶段筛选的日志抽屉 */}
        <LogDrawer
          open={logsOpen}
          onToggle={() => setLogsOpen((v) => !v)}
          entries={logEntries}
        />
      </div>

      {/* 右侧产出文件树（默认 deliverablesOnly）：>=1280px 固定并排，<1280px 抽屉弹出 */}
      <TaskArtifactsDock
        dockCollapsed={dockCollapsed}
        inspectorDrawerOpen={inspectorDrawerOpen}
        dockRoot={dockRoot}
        dockRefreshKey={dockRefreshKey}
        onToggleDock={toggleDock}
        onCloseDrawer={() => useUiStore.getState().setInspectorDrawerOpen(false)}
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
    </div>
  );
}
