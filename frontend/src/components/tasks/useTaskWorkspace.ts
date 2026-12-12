import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  mapRunEventsToActivity,
  runNameFromOutputDir,
  type ParsedPlan,
  type SchedulerJob,
  type SelectionState,
  type StatusFilter,
} from "@/components/tasks/tasksViewModel";
import { api } from "@/lib/api";
import { resolveTaskDockRoot } from "@/lib/artifacts";
import { reduceDynamicWorkflow } from "@/lib/dynamicWorkflow";
import { sessionTitle } from "@/lib/format";
import { derivePipelineStages, isCompleteStatus } from "@/lib/protocolTask";
import type { PaperDetail, RunEventRecord, TaskState } from "@/lib/types";
import type { DurableTask, RunSummary, WorkflowSummary } from "@/stores/taskStore";
import { toast } from "@/stores/toastStore";

export type WorkflowStepStatus = "pending" | "running" | "done" | "failed" | "cancelled";

export interface WorkflowStepNode {
  id: string;
  title: string;
  role?: string;
  status: WorkflowStepStatus;
  elapsedSeconds?: number;
}

export interface PrimaryFileItem {
  label: string;
  rel: string;
  full: string;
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
  quick_zh_paper: [
    { id: "gather_material", title: "资料与规范快搜", role: "literature_researcher" },
    { id: "draft_docx", title: "一键生成 Word 稿", role: "scientific_writer" },
    { id: "light_verify", title: "轻量质量核查", role: "reviewer" },
  ],
};

function normalizeStepStatus(raw: unknown): WorkflowStepStatus {
  if (raw === "complete" || raw === "done") return "done";
  if (raw === "running" || raw === "start") return "running";
  if (raw === "failed" || raw === "error") return "failed";
  if (raw === "cancelled") return "cancelled";
  return "pending";
}

export function useTaskWorkspace(params: {
  task: TaskState;
  runs: RunSummary[];
  durableTasks: DurableTask[];
  workflows: WorkflowSummary[];
  deepId: string | null;
  queueOpen: boolean;
  listFilter: string;
  statusFilter: StatusFilter;
  refreshRuns: () => Promise<void>;
  refreshDurableTasks: () => Promise<void>;
  refreshWorkflows: () => Promise<void>;
  onSelectComplete: () => void;
}) {
  const {
    task,
    runs,
    durableTasks,
    workflows,
    deepId,
    queueOpen,
    listFilter,
    statusFilter,
    refreshRuns,
    refreshDurableTasks,
    refreshWorkflows,
    onSelectComplete,
  } = params;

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

  const liveDurableTask = useMemo(
    () =>
      durableTasks.find((t) => t.id === task.taskId) ??
      durableTasks.find(
        (t) => t.status === "running" || t.status === "stopping" || t.status === "queued",
      ) ??
      null,
    [durableTasks, task.taskId],
  );

  // 若 liveTask 正在运行或刚切换到新 taskId，自动同步选区并刷新持久化列表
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
      if (cur.taskId && cur.taskId === task.taskId) return cur;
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
      return (
        durableTasks.find((t) => runNameFromOutputDir(t.output_dir) === selection.runName) ?? null
      );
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
        setRunEvents(
          eRes.status === "fulfilled" && Array.isArray(eRes.value.events) ? eRes.value.events : [],
        );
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

  function selectRun(r: RunSummary) {
    const matchedTask = durableTasks.find((t) => runNameFromOutputDir(t.output_dir) === r.name);
    setSelection({ runName: r.name, taskId: matchedTask?.id ?? null });
    onSelectComplete();
  }

  function selectDurableTask(t: DurableTask) {
    setSelection({
      taskId: t.id,
      runName: runNameFromOutputDir(t.output_dir),
    });
    onSelectComplete();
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
    (t) =>
      ["interrupted", "failed", "cancelled"].includes(t.status) && matchesFilter(t.query, t.status),
  );
  const filteredRuns = runs.filter((r) => {
    const title = r.paper?.title || r.query || r.name;
    return matchesFilter(title, r.status);
  });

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

  const selectedBudget = isLiveSelected ? task.budget : (selectedRunSummary?.budget ?? null);
  const isSelectedRunning =
    selectedStatus === "running" || selectedStatus === "queued" || selectedStatus === "stopping";

  const selectedWorkflowId =
    selectedDurableTask?.workflow_id ??
    (isLiveSelected && task.mode?.startsWith("workflow:")
      ? task.mode.slice("workflow:".length)
      : "");
  const isPaperWorkflow = selectedWorkflowId === "paper" || selectedWorkflowId === "";

  const dynamicWorkflowView = useMemo(() => {
    if (isLiveSelected && task.dynamicWorkflow) return task.dynamicWorkflow;
    let acc: ReturnType<typeof reduceDynamicWorkflow> | null = null;
    for (const ev of taskEvents) {
      if (ev.kind !== "workflow_event") continue;
      const payload =
        ev.data && typeof ev.data === "object"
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
    const defs = wfMeta?.steps?.length
      ? wfMeta.steps.map((s) => ({ id: s.id, title: s.title, role: s.role_title || s.role }))
      : (FALLBACK_WORKFLOW_STEPS[selectedWorkflowId] ?? []);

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
      let status: WorkflowStepStatus = fromWorker?.status ?? fromPhase ?? "pending";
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

  const logEntries = useMemo(() => {
    if (isLiveSelected && task.activity.length > 0) return task.activity;
    if (runEvents.length > 0) return mapRunEventsToActivity(runEvents);
    if (taskEvents.length > 0) return mapRunEventsToActivity(taskEvents);
    return [];
  }, [isLiveSelected, task.activity, runEvents, taskEvents]);

  const primaryFiles = useMemo<PrimaryFileItem[]>(() => {
    if (!paperDetail?.files || !dockRoot) return [];
    const root = dockRoot.replace(/\/+$/, "");
    const list: PrimaryFileItem[] = [];
    if (paperDetail.files.pdf_final) {
      list.push({
        label: "最终 PDF",
        rel: paperDetail.files.pdf_final,
        full: `${root}/${paperDetail.files.pdf_final}`,
      });
    }
    if (paperDetail.files.docx_final) {
      list.push({
        label: "最终 DOCX",
        rel: paperDetail.files.docx_final,
        full: `${root}/${paperDetail.files.docx_final}`,
      });
    }
    if (paperDetail.files.bibliography) {
      list.push({
        label: "参考文献 .bib",
        rel: paperDetail.files.bibliography,
        full: `${root}/${paperDetail.files.bibliography}`,
      });
    }
    for (const d of paperDetail.files.pdf_drafts ?? []) {
      list.push({ label: `草稿 ${d.split("/").pop()}`, rel: d, full: `${root}/${d}` });
    }
    for (const d of paperDetail.files.docx_drafts ?? []) {
      list.push({ label: `草稿 ${d.split("/").pop()}`, rel: d, full: `${root}/${d}` });
    }
    return list;
  }, [paperDetail, dockRoot]);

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

  return {
    setSelection,
    paperDetail,
    paperLoading,
    runEvents,
    schedulerJobs,
    retryingJobId,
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
    dynamicWorkflowView,
    stages,
    rfSubTargets,
    nonPaperSteps,
    logEntries,
    primaryFiles,
    selectRun,
    selectDurableTask,
    retrySchedulerJob,
  };
}
