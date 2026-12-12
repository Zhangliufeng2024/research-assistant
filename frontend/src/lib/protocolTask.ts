/* 服务端 WS 消息 → 前端任务态的纯函数归约。
 *
 * 旧前端 protocol.js 的忠实移植；与 docs/protocol.md「生成协议 (/ws/generate)」
 * 及 web/ws.py 对齐。时间轴阶段与 pipeline 状态机一一映射。
 */
import { reduceDynamicWorkflow } from "./dynamicWorkflow";
import type {
  ActivityEntry,
  ActivityKind,
  ApprovalInfo,
  BudgetSnapshot,
  PaperDetail,
  PipelineStageKey,
  RunEventRecord,
  ServerFrame,
  StageNodeInfo,
  StageStatus,
  StageSubTarget,
  TaskState,
  TimelineStatus,
} from "./types";

export const APPROVAL_TIMEOUT_S = 120;
export const ACTIVITY_CAP = 400;

/** 阶段时间轴定义：与 pipeline 状态机对齐。 */
export const TL_STAGES = [
  { key: "plan", label: "规划" },
  { key: "research", label: "研究" },
  { key: "figures", label: "图表" },
  { key: "assemble", label: "组装" },
  { key: "gates", label: "质量门" },
  { key: "revision", label: "修订" },
  { key: "finalize", label: "定稿" },
] as const;

/** progress.stage → 时间轴下标；undefined = 不改变。 */
const PROGRESS_IDX: Record<string, number> = {
  planning: 0,
  plan: 0,
  research: 1,
  research_figures: 1,
  writing: 3,
  assemble: 3,
  gates: 4,
  revision: 5,
  compilation: 6,
  finalize: 6,
};

export function emptyTask(): TaskState {
  return {
    phase: "idle",
    taskId: null,
    query: "",
    mode: null,
    resumeRun: null,
    startedAt: null,
    finishedAt: null,
    timeline: TL_STAGES.map(() => "pending"),
    tlNote: {},
    activity: [],
    budget: null,
    approval: null,
    approvals: [],
    result: null,
    error: null,
    lastStage: "",
    dynamicWorkflow: null,
  };
}

function addActivity(
  task: TaskState,
  kind: ActivityKind,
  text: string,
  content?: string,
): ActivityEntry[] {
  const entry: ActivityEntry = content !== undefined
    ? { t: Date.now(), kind, text, content }
    : { t: Date.now(), kind, text };
  const activity = task.activity.concat(entry);
  if (activity.length > ACTIVITY_CAP) {
    activity.splice(0, activity.length - ACTIVITY_CAP);
  }
  return activity;
}

/** 推进时间轴到 idx：之前的 done、当前 active（research 阶段并行激活 figures）。 */
function applyTimeline(tl: TimelineStatus[], idx: number): TimelineStatus[] {
  return tl.map((_, i) => {
    if (i < idx) return "done";
    if (i === idx) return "active";
    // 研究与图表并行执行（research_figures 阶段）
    if (idx === 1 && i === 2) return "active";
    return "pending";
  });
}

function completeTimeline(tl: TimelineStatus[]): TimelineStatus[] {
  return tl.map(() => "done");
}

/** 由结构化 stage/step_id 或中文阶段关键词推断更细的阶段（质量门/修订轮）；只前进不回退。
 * 不再对任意英文消息做 /gates/i 或 /revision/i 匹配，防止论文标题（如 "quantum gates"）误锁定时间轴。 */
function refineIdx(
  current: number,
  message: string,
  stage?: string,
  stepId?: string,
): number {
  const st = (stage || "").toLowerCase();
  const sid = (stepId || "").toLowerCase();
  if (
    st === "revision" ||
    sid === "revision" ||
    sid.startsWith("revision_") ||
    sid.startsWith("stage_revision")
  ) {
    return Math.max(current, 5);
  }
  if (
    st === "gates" ||
    sid === "gates" ||
    sid === "review" ||
    sid.startsWith("gate_") ||
    sid.startsWith("stage_review")
  ) {
    return Math.max(current, 4);
  }
  if (/修订/.test(message)) return Math.max(current, 5);
  if (/质量门/.test(message)) return Math.max(current, 4);
  return current;
}

function clone(t: TaskState): TaskState {
  return { ...t, timeline: [...t.timeline], tlNote: { ...t.tlNote } };
}

/** 归约单条消息；返回新 task 对象（不修改入参）。
 * 克隆契约对齐 protocolChat「无可观测变化返回原引用」：default 帧型与
 * 无关帧（空 usage、空白 text、已收束后的重复 done）原样返回——
 * usage 帧频率极高，无谓的新引用只会让订阅方整面板重绘。 */
export function reduceTask(prev: TaskState, msg: ServerFrame): TaskState {
  switch (msg.type) {
    case "connected": {
      const t = clone(prev);
      const status = typeof msg.status === "string" ? msg.status : "";
      if (msg.observing && status) {
        if (isCompleteStatus(status)) {
          t.phase = "done";
          t.timeline = completeTimeline(t.timeline);
          t.approval = null;
          t.approvals = [];
        } else if (status === "failed" || status === "interrupted") {
          t.phase = "failed";
          t.approval = null;
          t.approvals = [];
        } else if (status === "cancelled") {
          t.phase = "cancelled";
          t.approval = null;
          t.approvals = [];
        } else {
          t.phase = "running";
        }
      } else {
        t.phase = "running";
      }
      t.taskId = (typeof msg.task_id === "string" && msg.task_id) || t.taskId;
      t.startedAt = t.startedAt || Date.now();
      return t;
    }

    case "progress": {
      const t = clone(prev);
      // 未收到 connected 的 progress（如重放/异常路径）也应推进状态
      if (t.phase === "idle") t.phase = "running";
      const stage = typeof msg.stage === "string" ? msg.stage : "";
      const message = typeof msg.message === "string" ? msg.message : "";
      if (stage === "cancelled") {
        t.phase = "cancelled";
        t.finishedAt = Date.now();
        t.approval = null;
        t.approvals = [];
        t.activity = addActivity(t, "warn", message || "任务已停止");
        return t;
      }
      const stageChanged = !!stage && stage !== t.lastStage;
      t.lastStage = stage || t.lastStage;

      if (message) {
        const kind: ActivityKind = /失败|错误|error/i.test(message)
          ? "err"
          : /完成|成功|通过|✓/i.test(message)
            ? "ok"
            : "log";
        t.activity = addActivity(t, kind, message);
      }

      if (stage === "complete") {
        t.timeline = completeTimeline(t.timeline);
        return t;
      }

      const details =
        msg.details && typeof msg.details === "object"
          ? (msg.details as Record<string, unknown>)
          : undefined;
      const stepId = typeof details?.step_id === "string" ? details.step_id : "";
      let idx = PROGRESS_IDX[stage];
      if (idx === undefined) idx = refineIdx(-1, message, stage, stepId);
      else idx = refineIdx(idx, message, stage, stepId);
      if (idx >= 0 && t.phase === "running") {
        // 只前进：修订(5)之后回到 compilation(6) 正常；但不要从 6 退回 3
        const cur = t.timeline.lastIndexOf("active");
        if (idx >= cur || cur === -1) t.timeline = applyTimeline(t.timeline, idx);
      }
      if (stageChanged && stage) {
        const label =
          { initialization: "初始化", planning: "规划", research: "研究",
            writing: "写作", compilation: "定稿", complete: "完成" }[stage] || stage;
        t.activity = addActivity(t, "stage", `▶ ${label} ${stage.toUpperCase()}`);
      }
      return t;
    }

    case "text": {
      const content = typeof msg.content === "string" ? msg.content : "";
      if (!content.trim()) return prev;
      const t = clone(prev);
      t.activity = addActivity(t, "text", "模型输出", content);
      return t;
    }

    case "workflow_event": {
      const rawEv = msg.event;
      if (!rawEv || typeof rawEv !== "object") return prev;
      const ev = rawEv as Record<string, unknown>;
      const t = clone(prev);
      t.dynamicWorkflow = reduceDynamicWorkflow(t.dynamicWorkflow, ev as ServerFrame);
      if (ev.type === "phase" && typeof ev.phase === "string" && ev.phase) {
        const statusLabel = ev.status === "done" ? "完成阶段" : ev.status === "failed" ? "阶段失败" : "进入阶段";
        t.activity = addActivity(t, ev.status === "failed" ? "err" : "info", `${statusLabel}：${ev.phase}`);
      } else if (ev.type === "agent_status" && ev.status === "failed") {
        const aid = typeof ev.agent_id === "string" ? ev.agent_id : "";
        const err = typeof ev.error === "string" ? ev.error : "";
        t.activity = addActivity(t, "err", `子 Agent ${aid} 失败：${err}`);
      }
      return t;
    }

    case "usage":
      if (!msg.budget || typeof msg.budget !== "object") return prev;
      {
        const t = clone(prev);
        t.budget = msg.budget as BudgetSnapshot;
        return t;
      }

    case "approval_request": {
      if (typeof msg.id !== "string" || !msg.id) return prev;
      const t = clone(prev);
      const tool = typeof msg.tool === "string" ? msg.tool : "";
      const entry: ApprovalInfo = {
        id: msg.id,
        tool,
        summary: typeof msg.summary === "string" ? msg.summary : "",
        agentId: typeof msg.agent_id === "string" ? msg.agent_id : "",
        role: typeof msg.role === "string" ? msg.role : "",
        deadline: Date.now() + APPROVAL_TIMEOUT_S * 1000,
      };
      const base = prev.approvals ?? (prev.approval ? [prev.approval] : []);
      const idx = base.findIndex((a) => a.id === entry.id);
      const queue = idx >= 0
        ? base.map((a, i) => (i === idx ? entry : a))
        : [...base, entry];
      t.approvals = queue;
      t.approval = queue[0] ?? null;
      t.activity = addActivity(t, "warn", `待审批：${tool || "工具调用"}`);
      return t;
    }

    case "steer_ok": {
      const t = clone(prev);
      t.activity = addActivity(t, "info", "转向指令已注入 agent");
      return t;
    }

    case "result": {
      const t = clone(prev);
      t.finishedAt = Date.now();
      t.result = msg;
      const status = typeof msg.status === "string" ? msg.status : "";
      if (status === "failed") {
        t.phase = "failed";
        const errs = Array.isArray(msg.errors)
          ? msg.errors.filter((e): e is string => typeof e === "string")
          : [];
        const errText =
          errs.join("\n") ||
          (typeof msg.error === "string" ? msg.error : "") ||
          "文档生成失败";
        t.error = errText;
        t.activity = addActivity(t, "err", errText);
      } else if (status === "cancelled" || status === "interrupted") {
        t.phase = "cancelled";
        const errText =
          (typeof msg.error === "string" && msg.error) ||
          (status === "interrupted" ? "任务进程中断" : "任务已取消");
        t.activity = addActivity(t, "warn", errText);
      } else {
        t.phase = "done";
        t.timeline = completeTimeline(t.timeline);
        const meta =
          msg.metadata && typeof msg.metadata === "object"
            ? (msg.metadata as Record<string, unknown>)
            : {};
        const title =
          (typeof meta.title === "string" && meta.title) ||
          (typeof msg.paper_name === "string" ? msg.paper_name : "");
        t.activity = addActivity(t, "ok", `生成完成：${title}`);
      }
      t.approval = null;
      t.approvals = [];
      return t;
    }

    case "error": {
      const t = clone(prev);
      const errText =
        typeof msg.message === "string" && msg.message ? msg.message : "未知错误";
      t.phase = "error";
      t.error = errText;
      t.finishedAt = Date.now();
      t.approval = null;
      t.approvals = [];
      t.activity = addActivity(t, "err", errText);
      return t;
    }

    case "done": {
      const hasStaleApprovals =
        prev.approval !== null || (prev.approvals?.length ?? 0) > 0;
      // 已收束（非 running 且 finishedAt 已记且无残留审批）的重复 done：原引用返回
      if (prev.phase !== "running" && prev.finishedAt !== null && !hasStaleApprovals) {
        return prev;
      }
      const t = clone(prev);
      if (t.phase === "running") t.phase = "done";
      t.finishedAt = t.finishedAt || Date.now();
      t.approval = null;
      t.approvals = [];
      return t;
    }

    default:
      return prev;
  }
}

/** R17 状态枚举收敛（3.2）：任务状态文案唯一来源。
 * 队列/运行/三终态 + interrupted（进程中断，可恢复）。
 * 「legacy/早期文档」不再作为状态出现——它不是状态而是数据来源标记，
 * 需要时由列表行自行附加，不得占用状态徽标。 */
export const RUN_STATUS_LABEL: Record<string, string> = {
  queued: "排队中",
  running: "运行中",
  stopping: "停止中",
  complete: "已完成",
  // 后端阶段/步骤层事件用 "done"，结果层用 "complete"；两者都展示为已完成。
  done: "已完成",
  failed: "失败",
  cancelled: "已取消",
  interrupted: "进程中断",
};

/** 完成态判定：后端结果层写 "complete"、阶段/步骤层写 "done"，
 * 任何「是否完成」的比较都应走这里，不得只比字面量 "complete"。 */
export function isCompleteStatus(raw: string | undefined | null): boolean {
  const s = String(raw ?? "").toLowerCase();
  return s === "complete" || s === "done";
}

/** 终态集合：看板/状态带据此判断流转终点。 */
export const TERMINAL_STATUSES: ReadonlySet<string> = new Set([
  "complete",
  "failed",
  "cancelled",
  "interrupted",
]);

/** 需要用户行动的状态（全局红点/看板独立列）。 */
export const ACTIONABLE_STATUSES: ReadonlySet<string> = new Set([
  "awaiting_approval",
]);

/* ---------- 5 阶段交互流水线模型（Phase 5） ---------- */

export const PIPELINE_STAGES: readonly {
  key: PipelineStageKey;
  label: string;
  description: string;
}[] = [
  { key: "plan", label: "规划", description: "拆分论文结构、实验与图表计划" },
  { key: "research_figures", label: "调研与制图", description: "并行章节调研与科学图表生成" },
  { key: "assemble", label: "组装", description: "整合成稿并编排公式与交叉引用" },
  { key: "gates", label: "门控", description: "引文核验、质量检查与自动修订" },
  { key: "finalize", label: "定稿", description: "输出最终论文文档与可下载归档" },
] as const;

export const STAGE_LABEL: Record<PipelineStageKey, string> = {
  plan: "规划",
  research_figures: "调研与制图",
  assemble: "组装",
  gates: "门控",
  finalize: "定稿",
};

function normalizeStageStatus(raw: string | undefined | null): StageStatus {
  const s = String(raw || "").toLowerCase();
  if (s === "done" || s === "complete") return "done";
  if (s === "running" || s === "active") return "running";
  if (s === "failed" || s === "error") return "failed";
  if (s === "skipped") return "skipped";
  if (s === "partial") return "partial";
  if (s === "cancelled") return "cancelled";
  return "pending";
}

function tlStatusPair(a: TimelineStatus | undefined, b: TimelineStatus | undefined): StageStatus {
  if (a === "active" || b === "active") return "running";
  if (a === "done" && b === "done") return "done";
  if (a === "done" || b === "done") return "partial";
  return "pending";
}

function tlStatusOne(a: TimelineStatus | undefined): StageStatus {
  if (a === "active") return "running";
  if (a === "done") return "done";
  return "pending";
}

/** 计算从某阶段重跑时「保留上游 / 重跑下游」分区。 */
export function getRerunStagePartition(
  startFromStage: PipelineStageKey,
  rerunTargets?: string[] | null,
): {
  preserved: PipelineStageKey[];
  rerun: PipelineStageKey[];
  targetedPartial: boolean;
} {
  const idx = PIPELINE_STAGES.findIndex((s) => s.key === startFromStage);
  const split = idx >= 0 ? idx : 0;
  return {
    preserved: PIPELINE_STAGES.slice(0, split).map((s) => s.key),
    rerun: PIPELINE_STAGES.slice(split).map((s) => s.key),
    targetedPartial: startFromStage === "research_figures" && Boolean(rerunTargets && rerunTargets.length > 0),
  };
}

export interface DeriveStagesInput {
  liveTask?: TaskState | null;
  runStages?: Record<string, string> | null;
  runStatus?: string | null;
  events?: RunEventRecord[] | null;
  paperDetail?: PaperDetail | null;
  planSections?: string[] | null;
  planFigures?: Array<{ name: string; filename?: string }> | null;
}

/** 融合实时 TaskState、run.json stages、events.jsonl 与 paper 产出，生成 5 阶段展示数据。 */
export function derivePipelineStages(input: DeriveStagesInput): StageNodeInfo[] {
  const { liveTask, runStages, runStatus, events, paperDetail, planSections, planFigures } = input;
  const metrics = new Map<PipelineStageKey, { elapsed: number; tokens: number }>();
  const subMap = new Map<string, StageSubTarget>();

  for (const st of PIPELINE_STAGES) {
    metrics.set(st.key, { elapsed: 0, tokens: 0 });
  }

  // 1) 从 plan.json 提取期望的章节与图表子目标
  for (const sec of planSections ?? []) {
    const clean = sec.trim();
    if (!clean) continue;
    const target = clean.startsWith("research_") ? clean : `research_${clean}`;
    subMap.set(target, {
      target,
      kind: "section",
      label: clean.replace(/^research_/, ""),
      status: "pending",
    });
  }
  for (const fg of planFigures ?? []) {
    const rawName = (fg.filename || fg.name || "").trim();
    if (!rawName) continue;
    const target = rawName.startsWith("figure_") ? rawName : `figure_${rawName}`;
    subMap.set(target, {
      target,
      kind: "figure",
      label: fg.name || rawName,
      status: "pending",
    });
  }

  // 2) 从 events.jsonl 累加阶段耗时/tokens 及子目标完成状态
  for (const ev of events ?? []) {
    const kind = String(ev.kind || "");
    const data = ev.data || {};
    const dur = typeof data.duration_seconds === "number" ? data.duration_seconds : 0;
    const tok = typeof data.tokens === "number" ? data.tokens : 0;

    if (kind === "stage_plan") {
      const m = metrics.get("plan")!;
      m.elapsed += dur;
      m.tokens += tok;
    } else if (kind.startsWith("stage_research_")) {
      const m = metrics.get("research_figures")!;
      m.elapsed += dur;
      m.tokens += tok;
      const name = kind.slice("stage_research_".length);
      const target = `research_${name}`;
      const existing = subMap.get(target);
      subMap.set(target, {
        target,
        kind: "section",
        label: existing?.label || name,
        status: data.stop_reason === "error" ? "failed" : "done",
        elapsedSeconds: (existing?.elapsedSeconds ?? 0) + dur,
        tokens: (existing?.tokens ?? 0) + tok,
      });
    } else if (kind.startsWith("stage_figure_")) {
      const m = metrics.get("research_figures")!;
      m.elapsed += dur;
      m.tokens += tok;
      const name = kind.slice("stage_figure_".length);
      const existingKey = Array.from(subMap.keys()).find(
        (k) => k === `figure_${name}` || subMap.get(k)?.label === name,
      );
      const key = existingKey || `figure_${name}`;
      const existing = subMap.get(key);
      subMap.set(key, {
        target: key,
        kind: "figure",
        label: existing?.label || name,
        status: data.stop_reason === "error" ? "failed" : "done",
        elapsedSeconds: (existing?.elapsedSeconds ?? 0) + dur,
        tokens: (existing?.tokens ?? 0) + tok,
      });
    } else if (kind === "stage_assemble") {
      const m = metrics.get("assemble")!;
      m.elapsed += dur;
      m.tokens += tok;
    } else if (kind === "stage_review" || kind.startsWith("stage_revision_")) {
      const m = metrics.get("gates")!;
      m.elapsed += dur;
      m.tokens += tok;
    } else if (kind === "stage_finalize") {
      const m = metrics.get("finalize")!;
      m.elapsed += dur;
      m.tokens += tok;
    }
  }

  // 3) 若 paperDetail.files.figures 存在而 plan/events 中尚未登记，补充图表 chip
  for (const figPath of paperDetail?.files?.figures ?? []) {
    const fileName = figPath.split(/[\\/]/).pop() || figPath;
    const stem = fileName.replace(/\.[^.]+$/, "");
    const hit = Array.from(subMap.values()).find(
      (s) =>
        s.kind === "figure" &&
        (s.target === `figure_${fileName}` || s.target === `figure_${stem}` || s.label === stem),
    );
    if (hit) {
      if (hit.status === "pending") hit.status = "done";
    } else {
      subMap.set(`figure_${fileName}`, {
        target: `figure_${fileName}`,
        kind: "figure",
        label: fileName,
        status: "done",
      });
    }
  }

  // 4) 各阶段状态：优先结合 liveTask（若处于运行/刚完成），再回退 runStages / paperDetail
  const liveTl = liveTask && liveTask.phase !== "idle" ? liveTask.timeline : null;
  const fromRun = (key: PipelineStageKey): StageStatus => {
    if (runStages && key in runStages) return normalizeStageStatus(runStages[key]);
    if (key === "research_figures" && runStages) {
      const r = runStages.research ? normalizeStageStatus(runStages.research) : null;
      const f = runStages.figures ? normalizeStageStatus(runStages.figures) : null;
      if (r === "running" || f === "running") return "running";
      if (r === "done" && f === "done") return "done";
      if (r || f) return r || f || "pending";
    }
    if (isCompleteStatus(runStatus)) return "done";
    if (paperDetail?.status === "success") return "done";
    return "pending";
  };

  const statusFor = (key: PipelineStageKey): StageStatus => {
    const rs = fromRun(key);
    if (!liveTl) return rs;
    const tlSt: StageStatus =
      key === "plan"
        ? tlStatusOne(liveTl[0])
        : key === "research_figures"
          ? tlStatusPair(liveTl[1], liveTl[2])
          : key === "assemble"
            ? tlStatusOne(liveTl[3])
            : key === "gates"
              ? tlStatusPair(liveTl[4], liveTl[5])
              : tlStatusOne(liveTl[6]);
    if (liveTask?.phase === "failed" || liveTask?.phase === "error") {
      if (tlSt === "running") return "failed";
    }
    if (liveTask?.phase === "cancelled" && tlSt === "running") {
      return "cancelled";
    }
    // 实时 running 优先；若仅从历史 runStages 已知 skipped/failed/partial，不被 liveTask.timeline 的 done 覆盖
    if (tlSt === "done" && (rs === "skipped" || rs === "failed" || rs === "partial")) {
      return rs;
    }
    if (tlSt !== "pending") return tlSt;
    return rs;
  };

  return PIPELINE_STAGES.map((stage) => {
    const m = metrics.get(stage.key)!;
    return {
      key: stage.key,
      label: stage.label,
      description: stage.description,
      status: statusFor(stage.key),
      elapsedSeconds: m.elapsed > 0 ? m.elapsed : undefined,
      tokens: m.tokens > 0 ? m.tokens : undefined,
      subTargets: stage.key === "research_figures" ? Array.from(subMap.values()) : undefined,
    };
  });
}
