import type {
  DynamicPhaseState,
  DynamicWorkflowState,
  DynamicWorkerState,
  ServerFrame,
} from "./types";

const MAX_WORKFLOW_LOGS = 200;

/** Pure reducer applying a single ``workflow_event`` payload into DynamicWorkflowState. */
export function reduceDynamicWorkflow(
  prev: DynamicWorkflowState | null | undefined,
  ev: ServerFrame | null | undefined,
): DynamicWorkflowState {
  const base: DynamicWorkflowState = prev
    ? {
        ...prev,
        phases: prev.phases.map((p) => ({ ...p })),
        workers: prev.workers.map((w) => ({ ...w })),
        logs: [...prev.logs],
      }
    : {
        title: "动态工作流",
        status: "running",
        phases: [],
        workers: [],
        logs: [],
      };

  if (!ev || typeof ev !== "object") {
    return base;
  }

  switch (ev.type) {
    case "workflow_meta": {
      if (typeof ev.title === "string" && ev.title.trim()) {
        base.title = ev.title.trim();
      }
      if (
        ev.status === "running" ||
        ev.status === "done" ||
        ev.status === "failed" ||
        ev.status === "cancelled"
      ) {
        base.status = ev.status;
      }
      if (typeof ev.elapsed === "number") {
        base.elapsed = ev.elapsed;
      }
      if (typeof ev.error === "string" && ev.error) {
        base.error = ev.error;
      }
      return base;
    }

    case "phase": {
      const name = typeof ev.phase === "string" ? ev.phase.trim() : "";
      if (!name) return base;
      const status: DynamicPhaseState["status"] =
        ev.status === "done" || ev.status === "failed" ? ev.status : "running";
      const idx = base.phases.findIndex((p) => p.name === name);
      if (idx >= 0) {
        base.phases[idx] = { name, status };
      } else {
        base.phases.push({ name, status });
      }
      return base;
    }

    case "agent_status": {
      const id = typeof ev.agent_id === "string" ? ev.agent_id.trim() : "";
      if (!id) return base;
      const status: DynamicWorkerState["status"] =
        ev.status === "pending" ||
        ev.status === "running" ||
        ev.status === "done" ||
        ev.status === "failed" ||
        ev.status === "cancelled"
          ? ev.status
          : "running";
      const nextWorker: DynamicWorkerState = {
        id,
        role: typeof ev.role === "string" && ev.role ? ev.role : "worker",
        status,
        ...(typeof ev.elapsed === "number" ? { elapsed: ev.elapsed } : {}),
        ...(typeof ev.summary === "string" && ev.summary ? { summary: ev.summary } : {}),
        ...(typeof ev.error === "string" && ev.error ? { error: ev.error } : {}),
      };
      const idx = base.workers.findIndex((w) => w.id === id);
      if (idx >= 0) {
        base.workers[idx] = { ...base.workers[idx], ...nextWorker };
      } else {
        base.workers.push(nextWorker);
      }
      return base;
    }

    case "workflow_log": {
      const msg = typeof ev.message === "string" ? ev.message : "";
      if (!msg) return base;
      base.logs.push(msg);
      if (base.logs.length > MAX_WORKFLOW_LOGS) {
        base.logs = base.logs.slice(-MAX_WORKFLOW_LOGS);
      }
      return base;
    }

    default:
      return base;
  }
}
