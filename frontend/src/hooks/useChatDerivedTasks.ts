import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { PermissionMode } from "@/lib/permissionMode";
import type {
  DerivedJob,
  DerivedTask,
  IdeaHandoffMode,
  IdeaWorkflowId,
  TaskState,
} from "@/lib/types";
import type { PromoteOptions } from "@/stores/chatStore";
import { useSessionStore } from "@/stores/sessionStore";
import { toast } from "@/stores/toastStore";
import { useUiStore } from "@/stores/uiStore";

export interface LaunchExecutionSpec {
  title: string;
  goal: string;
  workflowId: IdeaWorkflowId;
  includeContext: boolean;
  handoffMode: IdeaHandoffMode;
  attachments: Array<{ name: string; path: string }>;
}

export function useChatDerivedTasks(params: {
  sessionId: string | null;
  liveTask: TaskState;
  permissionMode?: PermissionMode;
  startTask: (opts: {
    query: string;
    title?: string;
    multiAgent: boolean;
    workflowId?: string;
    sourceSessionId?: string | null;
    includeContext?: boolean;
    handoffMode?: IdeaHandoffMode;
    permissionMode?: PermissionMode;
    dataFiles?: string[];
  }) => Promise<"ok" | "empty" | "offline">;
  promoteSession: (id: string, opts?: string | PromoteOptions) => Promise<string | null>;
  refreshSessions: () => Promise<void>;
  onDraftSynced: () => void;
}) {
  const {
    sessionId,
    liveTask,
    permissionMode,
    startTask,
    promoteSession,
    refreshSessions,
    onDraftSynced,
  } = params;
  const [derivedTasks, setDerivedTasks] = useState<DerivedTask[]>([]);
  const [derivedJobs, setDerivedJobs] = useState<DerivedJob[]>([]);
  const derivedReqRef = useRef(0);
  const derivedAbortRef = useRef<AbortController | null>(null);

  useEffect(() => () => derivedAbortRef.current?.abort(), []);

  const refreshDerived = useCallback(async (sid: string | null) => {
    const reqId = ++derivedReqRef.current;
    derivedAbortRef.current?.abort();
    if (!sid) {
      derivedAbortRef.current = null;
      setDerivedTasks([]);
      setDerivedJobs([]);
      return;
    }
    const ctrl = new AbortController();
    derivedAbortRef.current = ctrl;
    try {
      const res = await api.get<{ tasks?: DerivedTask[]; jobs?: DerivedJob[] }>(
        `/api/chat/sessions/${encodeURIComponent(sid)}/tasks`,
        { signal: ctrl.signal },
      );
      if (reqId !== derivedReqRef.current || ctrl.signal.aborted) return;
      setDerivedTasks(res.tasks ?? []);
      setDerivedJobs(res.jobs ?? []);
    } catch {
      /* 忽略旧版本后端、已删会话或已取消请求 */
    }
  }, []);

  useEffect(() => {
    void refreshDerived(sessionId);
  }, [sessionId, refreshDerived]);

  useEffect(() => {
    const onTaskDeleted = (ev: Event) => {
      const taskId = (ev as CustomEvent<{ taskId?: string }>).detail?.taskId;
      if (!taskId) return;
      setDerivedTasks((prev) => prev.filter((t) => t.id !== taskId));
      setDerivedJobs((prev) => prev.filter((j) => j.id !== taskId));
    };
    window.addEventListener("ra:task-deleted", onTaskDeleted);
    return () => window.removeEventListener("ra:task-deleted", onTaskDeleted);
  }, []);

  const prevTaskPhaseRef = useRef(liveTask.phase);
  const prevTaskIdRef = useRef(liveTask.taskId);
  useEffect(() => {
    const taskIdChanged = liveTask.taskId && liveTask.taskId !== prevTaskIdRef.current;
    const phaseFinished =
      prevTaskPhaseRef.current === "running" && liveTask.phase !== "running";
    if ((taskIdChanged || phaseFinished) && sessionId) {
      void refreshDerived(sessionId);
      void refreshSessions().catch(() => {});
    }
    prevTaskIdRef.current = liveTask.taskId;
    prevTaskPhaseRef.current = liveTask.phase;
  }, [liveTask.taskId, liveTask.phase, sessionId, refreshDerived, refreshSessions]);

  const hasActiveDerived =
    derivedJobs.length > 0 ||
    derivedTasks.some(
      (t) => t.status === "queued" || t.status === "running" || t.status === "stopping",
    );

  useEffect(() => {
    if (!sessionId || !hasActiveDerived) return;
    const timer = window.setInterval(() => void refreshDerived(sessionId), 2500);
    return () => window.clearInterval(timer);
  }, [sessionId, hasActiveDerived, refreshDerived]);

  const handleLaunchExecution = async (spec: LaunchExecutionSpec): Promise<boolean> => {
    try {
      const sid = sessionId;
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
        permissionMode,
        dataFiles,
      });
      if (res === "ok") {
        toast.success("已启动执行，进度将在当前会话同步");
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
      useSessionStore.getState().setDraft(sessionId, text);
      onDraftSynced();
      useUiStore.getState().bumpComposerFocus();
    },
    [sessionId, onDraftSynced],
  );

  return {
    derivedTasks,
    derivedJobs,
    handleLaunchExecution,
    handleBringTaskToChat,
  };
}
