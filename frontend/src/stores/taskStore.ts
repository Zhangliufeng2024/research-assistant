/* 任务视图状态（zustand）：/ws/generate 生命周期 + reduceTask 接线。
 *
 * 协议要点（web/ws.py）：
 * - 连接后首帧必须是 {action:"start", query, multi_agent?, max_cost_usd?,
 *   max_wall_seconds?, resume_run?}；
 * - WS 泵只路由审批与 steer；停止走 REST /api/tasks/{id}/stop；
 * - 后台任务：断连只断开观察，不取消任务；重连用 observe + 事件回放。
 */
import { create } from "zustand";
import type { PermissionMode } from "@/lib/permissionMode";
import { api } from "@/lib/api";
import { emptyTask, isCompleteStatus, reduceTask } from "@/lib/protocolTask";
import type {
  BudgetSnapshot,
  ConnStatus,
  PipelineStageKey,
  ServerFrame,
  StageRerunResponse,
  TaskState,
} from "@/lib/types";
import { wsClose, wsConnect, wsSend } from "@/lib/ws";
import { systemNotify } from "@/lib/desktopNotifications";

export interface StartOptions {
  query: string;
  title?: string | null;
  multiAgent?: boolean;
  workflowId?: string;
  sourceSessionId?: string | null;
  dataFiles?: string[];
  includeContext?: boolean;
  handoffMode?: "plan" | "summary";
  permissionMode?: PermissionMode;
  maxCostUsd?: number | null;
  maxWallSeconds?: number | null;
}

export interface PaperSummary {
  name: string;
  topic: string;
  date: string;
  status: string;
  title: string | null;
  word_count: number | null;
  figures_count: number;
  citations_count: number;
}

export interface RerunFromStageOptions {
  taskId?: string | null;
  resumeRun?: string | null;
  query?: string | null;
  startFromStage: PipelineStageKey | string;
  rerunTargets?: string[] | null;
  instructions?: string | null;
}

export interface DeleteTaskOptions {
  deleteOutput?: boolean;
}

export interface DeleteTaskResponse {
  ok: boolean;
  task_id: string;
  output_deleted: boolean;
}

export interface RunSummary {
  name: string;
  query: string;
  mode: string | null;
  status: string;
  stage: string | null;
  stages?: Record<string, string>;
  budget?: BudgetSnapshot | null;
  created_at: number | string;
  updated_at: number | string;
  paper: PaperSummary | null;
}

export interface DurableTask {
  id: string;
  query: string;
  mode: string;
  /** 工作流 id（paper / quick_zh_paper / research_sprint / data_analysis / rebuttal / single）。
   *  后端 /api/tasks 直接返回 tasks 表整行，该字段一直存在，此前后端有、前端类型漏声明。 */
  workflow_id?: string;
  status: string;
  created_at: number | string;
  updated_at: number | string;
  output_dir?: string | null;
  /** R17：来源会话 id（对话→任务互链锚点；旧任务为 null/undefined）。 */
  source_session_id?: string | null;
}

export interface WorkflowSummary {
  id: string;
  title: string;
  description: string;
  specialized_executor?: string | null;
  steps: Array<{ id: string; title: string; role: string; role_title: string; depends_on: string[] }>;
}

const ACTIVE_TASK_KEY = "ra.activeTaskId";
const ACTIVE_SEQ_KEY = "ra.activeTaskSeq";
const PERSIST_INTERVAL_MS = 2000;
const PERSIST_FRAME_STEP = 25;

let persistedTaskId: string | null = null;
let persistedSeq = 0;
let lastPersistAt = 0;

/** 最近一次通道动作（R13-E②）：区分 start/resume 与 observe。
 * connected 握手帧带 task_id 却不带 seq——observe 路径若命中
 * 「零值覆盖」分支，会把刚存好的续跑水位抹成 0，刷新后从头发全量回放。
 * 只有真正的新启动/续跑才允许把持久化 seq 清零。 */
let lastAction: "start" | "resume" | "observe" | null = null;
const MAX_RECONNECT_ATTEMPTS = 6;
let wantConnected = false;
let reconnectAttempts = 0;
let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
/** 单调代际令牌：防止并发 launch/start/resume/rerunFromStage/observe/restart/reset
 * 在 await 之后以过时结果覆盖状态、误置 conn:"error" 或误发 wsSend/observe。 */
let taskToken = 0;

function cancelReconnect(): void {
  if (reconnectTimer !== null) clearTimeout(reconnectTimer);
  reconnectTimer = null;
  wantConnected = false;
}

function giveUpReconnect(): void {
  // 对齐 chatStore：观察通道断连不等于后台任务出错，放弃自动重连时
  // 退出 running 脉冲态回落 idle，保留 reconnectGaveUp + conn="closed" 供手动重连。
  useTaskStore.setState((s) => ({
    conn: "closed",
    reconnectGaveUp: true,
    task:
      s.task.phase === "running"
        ? { ...s.task, phase: "idle" }
        : s.task,
  }));
}

function scheduleReconnect(): void {
  if (!wantConnected || reconnectTimer !== null) return;
  const current = useTaskStore.getState();
  if (!current.task.taskId || current.task.phase !== "running") return;
  if (reconnectAttempts >= MAX_RECONNECT_ATTEMPTS) {
    giveUpReconnect();
    return;
  }
  const delay = Math.min(800 * 2 ** reconnectAttempts, 8_000);
  reconnectAttempts += 1;
  useTaskStore.setState({ conn: "reconnecting" });
  const scheduledToken = taskToken;
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    const state = useTaskStore.getState();
    if (scheduledToken !== taskToken || !wantConnected || !state.task.taskId) return;
    lastAction = "observe";
    connectSocket(
      { observeTaskId: state.task.taskId, observeAfter: state.lastSeq },
      scheduledToken,
    ).catch(() => {
      if (scheduledToken === taskToken) scheduleReconnect();
    });
  }, delay);
}

function loadActive(): { taskId: string | null; lastSeq: number } {
  try {
    return {
      taskId: localStorage.getItem(ACTIVE_TASK_KEY),
      lastSeq: Number(localStorage.getItem(ACTIVE_SEQ_KEY) || 0) || 0,
    };
  } catch {
    return { taskId: null, lastSeq: 0 };
  }
}

function saveActive(taskId: string | null, lastSeq: number, force = false): void {
  try {
    if (!taskId) {
      localStorage.removeItem(ACTIVE_TASK_KEY);
      localStorage.removeItem(ACTIVE_SEQ_KEY);
      persistedTaskId = null;
      persistedSeq = 0;
      lastPersistAt = 0;
      return;
    }
    const now = Date.now();
    const taskChanged = taskId !== persistedTaskId;
    const firstNonZeroSeq = persistedSeq === 0 && lastSeq > 0;
    const frameDue = lastSeq - persistedSeq >= PERSIST_FRAME_STEP;
    const timeDue = now - lastPersistAt >= PERSIST_INTERVAL_MS;
    if (!force && !taskChanged && !firstNonZeroSeq && !frameDue && !timeDue) {
      return;
    }
    localStorage.setItem(ACTIVE_TASK_KEY, taskId);
    localStorage.setItem(ACTIVE_SEQ_KEY, String(lastSeq));
    persistedTaskId = taskId;
    persistedSeq = lastSeq;
    lastPersistAt = now;
  } catch {
    /* 隐私模式等场景忽略 */
  }
}

function connectSocket(
  opts: { observeTaskId?: string; observeAfter?: number } = {},
  expectedToken: number = taskToken,
): Promise<void> {
  return new Promise((resolve, reject) => {
    let opened = false;
    wsConnect({
      channel: "task",
      onMessage: (msg: ServerFrame) => {
        if (expectedToken !== taskToken) return;
        const seq = Number(msg.seq || 0);
        if (seq > 0) {
          const cur = useTaskStore.getState();
          if (seq > (cur.lastSeq ?? 0)) {
            useTaskStore.setState({ lastSeq: seq });
            if (cur.task.taskId && msg.type !== "done") {
              saveActive(cur.task.taskId, seq);
            }
          }
        }
        // R13-E②：observe 的握手/回放帧不做零值覆盖（见 lastAction 注释）
        if (!seq && "task_id" in msg && typeof msg.task_id === "string" && lastAction !== "observe") {
          saveActive(msg.task_id, 0);
        }
        if (msg.type === "done") {
          const status = String(msg.status || "complete");
          void systemNotify(
            isCompleteStatus(status) ? "研究任务已完成" : "研究任务需要关注",
            useTaskStore.getState().task.query || `任务 ${String(msg.task_id || "").slice(0, 8)}`,
            status,
          );
          wantConnected = false;
          saveActive(null, 0, true);
        }
        useTaskStore.setState((s) => ({ task: reduceTask(s.task, msg) }));
      },
      onStatus: (st: ConnStatus) => {
        if (expectedToken !== taskToken) {
          if (st === "open") resolve();
          else if (st === "error") reject(new Error("task-ws-error"));
          else if (st === "closed" && !opened) reject(new Error("task-ws-closed"));
          return;
        }
        if (st === "open") {
          useTaskStore.setState({ conn: "open", reconnectGaveUp: false });
        } else if (st === "closed" && reconnectTimer !== null) {
          useTaskStore.setState({ conn: "reconnecting" });
        } else {
          useTaskStore.setState({ conn: st });
        }
        if (st === "open") {
          opened = true;
          wantConnected = true;
          reconnectAttempts = 0;
          if (opts.observeTaskId) {
            wsSend({
              action: "observe",
              task_id: opts.observeTaskId,
              after: opts.observeAfter || 0,
            }, "task");
          }
          resolve();
        } else if (st === "error") {
          if (opened) scheduleReconnect();
          reject(new Error("task-ws-error"));
        } else if (st === "closed") {
          if (opened) scheduleReconnect();
          else reject(new Error("task-ws-closed"));
        }
      },
    });
  });
}

async function launch(
  payload: Record<string, unknown>,
  action: "start" | "resume_task" = "start",
): Promise<"ok" | "offline"> {
  const token = ++taskToken;
  try {
    cancelReconnect();
    await connectSocket({}, token);
  } catch {
    if (token !== taskToken) return "offline";
    useTaskStore.setState({ conn: "error" });
    return "offline";
  }
  if (token !== taskToken) return "offline";
  // 连接已 open；发送启动或精确续跑帧
  lastAction = action === "start" ? "start" : "resume";
  if (!wsSend({ action, ...payload }, "task")) return "offline";
  return "ok";
}

interface TaskStore {
  conn: ConnStatus;
  reconnectGaveUp: boolean;
  task: TaskState;
  lastSeq: number;
  runs: RunSummary[];
  runsLoading: boolean;
  durableTasks: DurableTask[];
  durableLoading: boolean;
  workflows: WorkflowSummary[];
  workflowsLoading: boolean;

  start(opts: StartOptions): Promise<"ok" | "empty" | "offline">;
  resume(name: string): Promise<"ok" | "offline">;
  /** 从指定流水线阶段重跑（支持 durable task REST /api/tasks/:id/rerun 与 WS resume_run）。 */
  rerunFromStage(opts: RerunFromStageOptions): Promise<"ok" | "offline">;
  /** 观察一个后台任务（重连/回放事件）。 */
  observe(taskId: string, after?: number): Promise<"ok" | "offline">;
  /** 从持久化任务记录重新发起一次生成（用于进程重启后的恢复）。 */
  restart(task: DurableTask): Promise<"ok" | "offline">;
  respondApproval(ok: boolean, opts?: { remember?: boolean }): void;
  steer(text: string): void;
  /** 停止当前运行（REST，服务端协作取消）。 */
  stop(): Promise<void>;
  /** 删除历史任务（可选同时删除工作区输出目录）。 */
  deleteTask(taskId: string, options?: DeleteTaskOptions): Promise<DeleteTaskResponse>;
  /** 删除纯磁盘旧任务输出目录（无对应 durableTask 记录）。 */
  deleteRun(runName: string): Promise<void>;
  refreshRuns(): Promise<void>;
  refreshDurableTasks(): Promise<void>;
  refreshWorkflows(): Promise<void>;
  reset(): void;
  reconnectNow(): void;
}

export const useTaskStore = create<TaskStore>()((set, get) => ({
  conn: "idle",
  reconnectGaveUp: false,
  task: emptyTask(),
  lastSeq: 0,
  runs: [],
  runsLoading: false,
  durableTasks: [],
  durableLoading: false,
  workflows: [],
  workflowsLoading: false,

  start: async (opts) => {
    const q = opts.query.trim();
    if (!q) return "empty";
    taskToken += 1;
    saveActive(null, 0);
    set({
      lastSeq: 0,
      reconnectGaveUp: false,
      task: { ...emptyTask(), query: opts.title?.trim() || q, mode: opts.multiAgent === false ? "single" : "pipeline" },
    });
    const r = await launch({
      query: q,
      ...(opts.title?.trim() ? { title: opts.title.trim() } : {}),
      multi_agent: opts.multiAgent !== false,
      workflow_id: opts.workflowId || (opts.multiAgent === false ? "single" : "paper"),
      ...(opts.sourceSessionId ? { source_session_id: opts.sourceSessionId } : {}),
      ...(opts.dataFiles?.length ? { data_files: opts.dataFiles } : {}),
      ...(opts.includeContext !== undefined ? { include_context: opts.includeContext } : {}),
      ...(opts.handoffMode ? { handoff_mode: opts.handoffMode } : {}),
      ...(opts.permissionMode ? { permission_mode: opts.permissionMode } : {}),
      max_cost_usd: opts.maxCostUsd || null,
      max_wall_seconds: opts.maxWallSeconds || null,
    });
    // connected 帧异步到达；taskId 在 onMessage 里持久化。
    return r;
  },

  resume: async (name) => {
    taskToken += 1;
    saveActive(null, 0);
    set({ lastSeq: 0, reconnectGaveUp: false, task: { ...emptyTask(), mode: `resume:${name}`, resumeRun: name } });
    return launch({ resume_run: name });
  },

  rerunFromStage: async (opts) => {
    const targets = opts.rerunTargets?.map((s) => s.trim()).filter(Boolean) ?? [];
    const inst = opts.instructions?.trim() || "";
    const payload: Record<string, unknown> = {
      start_from_stage: opts.startFromStage,
      ...(targets.length > 0 ? { rerun_targets: targets } : {}),
      ...(inst ? { instructions: inst } : {}),
    };

    if (opts.taskId) {
      const token = ++taskToken;
      const res = await api.post<StageRerunResponse>(
        `/api/tasks/${encodeURIComponent(opts.taskId)}/rerun`,
        payload,
      );
      if (token !== taskToken) return "offline";
      if (opts.query?.trim()) {
        set((s) => ({
          task: {
            ...s.task,
            query: opts.query!.trim(),
            resumeRun: opts.resumeRun ?? s.task.resumeRun,
          },
        }));
      }
      const observePromise = get().observe(res.task_id, 0);
      const observeToken = taskToken;
      const observed = await observePromise;
      if (observeToken !== taskToken) return "offline";
      if (opts.query?.trim() || opts.resumeRun) {
        set((s) => ({
          task: {
            ...s.task,
            query: s.task.query || opts.query?.trim() || "",
            resumeRun: opts.resumeRun ?? s.task.resumeRun,
          },
        }));
      }
      void get().refreshDurableTasks();
      void get().refreshRuns().catch(() => {});
      return observed;
    }

    if (opts.resumeRun) {
      taskToken += 1;
      saveActive(null, 0);
      set({
        lastSeq: 0,
        reconnectGaveUp: false,
        task: {
          ...emptyTask(),
          query: opts.query?.trim() || "",
          mode: `resume:${opts.resumeRun}`,
          resumeRun: opts.resumeRun,
        },
      });
      return launch({
        resume_run: opts.resumeRun,
        ...payload,
      });
    }

    return "offline";
  },

  observe: async (taskId, after) => {
    const token = ++taskToken;
    const saved = loadActive();
    const startSeq = after ?? (saved.taskId === taskId ? saved.lastSeq : 0);
    set({ reconnectGaveUp: false, task: { ...emptyTask(), taskId }, lastSeq: startSeq });
    saveActive(taskId, startSeq);
    // R13-E②：观察路径——onMessage 的零值覆盖分支必须跳过
    lastAction = "observe";
    try {
      cancelReconnect();
      await connectSocket({}, token);
    } catch {
      if (token !== taskToken) return "offline";
      useTaskStore.setState({ conn: "error" });
      return "offline";
    }
    if (token !== taskToken) return "offline";
    if (!wsSend({ action: "observe", task_id: taskId, after: startSeq }, "task"))
      return "offline";
    return "ok";
  },

  restart: async (task) => {
    const q = task.query.trim();
    if (!q) return "offline";
    taskToken += 1;
    saveActive(null, 0);
    set({
      lastSeq: 0,
      reconnectGaveUp: false,
      task: {
        ...emptyTask(),
        query: q,
        mode: task.mode === "single" ? "single" : "pipeline",
      },
    });
    return launch({ task_id: task.id }, "resume_task");
  },

  respondApproval: (ok, opts) => {
    // R13-E①：无待审时早退——旧实现会发出 id:undefined 的空帧并误清状态
    const currentTask = get().task;
    const approval = currentTask.approval ?? currentTask.approvals?.[0] ?? null;
    if (!approval) return;
    // R13-C：后端 120s 超时已自动 deny 且不发清除帧，过期回执不再发送
    if (Date.now() >= approval.deadline) return;
    // 先发后清（对齐 chatStore）：发送失败保留卡片可重试
    if (
      !wsSend(
        {
          action: "approval",
          id: approval.id,
          approved: ok,
          ...(opts?.remember ? { remember: true } : {}),
        },
        "task",
      )
    )
      return;
    set((s) => {
      if (Array.isArray(s.task.approvals)) {
        const idx = s.task.approvals.findIndex((item) => item.id === approval.id);
        const next =
          idx >= 0
            ? [...s.task.approvals.slice(0, idx), ...s.task.approvals.slice(idx + 1)]
            : s.task.approvals.slice(1);
        return {
          task: {
            ...s.task,
            approvals: next,
            approval: next[0] ?? null,
          },
        };
      }
      return { task: { ...s.task, approval: null } };
    });
  },

  steer: (text) => {
    const v = text.trim();
    if (!v) return;
    wsSend({ action: "steer", message: v.slice(0, 2000) }, "task");
  },

  stop: async () => {
    const taskId = get().task.taskId;
    if (!taskId) return;
    try {
      await api.post(`/api/tasks/${encodeURIComponent(taskId)}/stop`);
    } catch {
      /* 已结束等场景忽略 */
    }
  },

  deleteTask: async (taskId, options) => {
    const qs = options?.deleteOutput ? "?delete_output=true" : "";
    const res = await api.del<DeleteTaskResponse>(
      `/api/tasks/${encodeURIComponent(taskId)}${qs}`,
    );
    const matched = get().durableTasks.find((t) => t.id === taskId);
    const deletedRunName = matched?.output_dir
      ? matched.output_dir.replace(/\\/g, "/").replace(/\/+$/, "").split("/").pop() || null
      : null;

    if (get().task.taskId === taskId) {
      taskToken += 1;
      cancelReconnect();
      wsClose("task");
      saveActive(null, 0, true);
    }

    set((s) => ({
      durableTasks: s.durableTasks.filter((t) => t.id !== taskId),
      runs:
        res.output_deleted && deletedRunName
          ? s.runs.filter((r) => r.name !== deletedRunName)
          : s.runs,
      ...(s.task.taskId === taskId
        ? {
            conn: "idle" as const,
            reconnectGaveUp: false,
            task: emptyTask(),
            lastSeq: 0,
          }
        : {}),
    }));

    if (typeof window !== "undefined") {
      window.dispatchEvent(
        new CustomEvent("ra:task-deleted", { detail: { taskId, outputDeleted: res.output_deleted } }),
      );
    }
    return res;
  },

  deleteRun: async (runName) => {
    await api.del<{ ok: boolean }>(`/api/papers/${encodeURIComponent(runName)}`);
    set((s) => ({ runs: s.runs.filter((r) => r.name !== runName) }));
    await get().refreshRuns();
  },

  refreshRuns: async () => {
    set({ runsLoading: true });
    try {
      const runs = await api.get<RunSummary[]>("/api/runs");
      set({ runs });
    } finally {
      set({ runsLoading: false });
    }
  },

  refreshDurableTasks: async () => {
    set({ durableLoading: true });
    try {
      const tasks = await api.get<DurableTask[]>("/api/tasks?limit=50");
      set({ durableTasks: tasks });
    } catch {
      /* 服务端旧版本等情况忽略 */
    } finally {
      set({ durableLoading: false });
    }
  },

  refreshWorkflows: async () => {
    set({ workflowsLoading: true });
    try {
      const workflows = await api.get<WorkflowSummary[]>("/api/workflows");
      set({ workflows });
    } catch {
      /* 服务端旧版本等情况使用内置论文默认值 */
    } finally {
      set({ workflowsLoading: false });
    }
  },

  reset: () => {
    taskToken += 1;
    cancelReconnect();
    wsClose("task");
    saveActive(null, 0);
    set({ conn: "idle", reconnectGaveUp: false, task: emptyTask(), lastSeq: 0 });
  },

  reconnectNow: () => {
    const { task, lastSeq } = get();
    if (!task.taskId) return;
    cancelReconnect();
    reconnectAttempts = 0;
    lastAction = "observe";
    const token = ++taskToken;
    set({ conn: "connecting", reconnectGaveUp: false });
    connectSocket({ observeTaskId: task.taskId, observeAfter: lastSeq }, token)
      .catch(() => {
        if (token === taskToken) giveUpReconnect();
      });
  },
}));
