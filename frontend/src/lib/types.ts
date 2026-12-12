/* 共享类型定义。协议语义见 docs/protocol.md 与后端 web/chat.py、web/ws.py；
 * 归约器（protocolChat/protocolTask）是旧前端同名模块的忠实移植。 */

export type ConnStatus =
  | "idle"
  | "connecting"
  | "open"
  /** 断连后的自动重连进行中（R16：回合在服务端继续跑，非致命） */
  | "reconnecting"
  | "error"
  | "closed";

export type WsChannel = "task" | "chat";

/** 已知服务端 WS 帧联合类型（覆盖 chat / generate / dynamicWorkflow 全量帧）。 */
export type KnownServerFrame =
  | {
      type: "connected";
      session_id?: string;
      outputs_dir?: string;
      task_id?: string;
      status?: string;
      observing?: boolean;
      seq?: number;
    }
  | {
      type: "text";
      delta?: string;
      content?: string;
      channel?: "thought" | "plan";
      seq?: number;
    }
  | {
      type: "delta";
      delta?: string;
      content?: string;
      channel?: "thought" | "plan";
      seq?: number;
    }
  | {
      type: "thought";
      delta?: string;
      content?: string;
      seq?: number;
    }
  | {
      type: "plan";
      delta?: string;
      content?: string;
      plan?: string;
      seq?: number;
    }
  | {
      type: "tool_start";
      id?: string;
      tool?: string;
      arguments?: Record<string, unknown>;
      seq?: number;
    }
  | {
      type: "tool_use";
      id?: string;
      tool?: string;
      arguments?: Record<string, unknown>;
      status?: string;
      result_preview?: string;
      files?: FileRef[];
      seq?: number;
    }
  | {
      type: "tool_card";
      id?: string;
      tool?: string;
      arguments?: Record<string, unknown>;
      status?: string;
      result_preview?: string;
      files?: FileRef[];
      seq?: number;
    }
  | {
      type: "approval_request";
      id?: string;
      tool?: string;
      summary?: string;
      agent_id?: string;
      role?: string;
      seq?: number;
    }
  | {
      type: "plan_proposal";
      id?: string;
      plan?: string;
      seq?: number;
    }
  | {
      type: "usage";
      budget?: BudgetSnapshot | null;
      seq?: number;
    }
  | {
      type: "progress";
      stage?: string;
      message?: string;
      details?: Record<string, unknown>;
      seq?: number;
    }
  | {
      type: "result";
      status?: string;
      stop_reason?: string;
      turns?: number;
      metadata?: Record<string, unknown>;
      paper_name?: string;
      errors?: string[];
      error?: string;
      seq?: number;
    }
  | {
      type: "done";
      status?: string;
      task_id?: string;
      seq?: number;
    }
  | {
      type: "error";
      message?: string;
      traceback?: string;
      reset_phase?: boolean;
      seq?: number;
    }
  | {
      type: "command";
      raw?: string;
      message?: string;
      seq?: number;
    }
  | { type: "ping"; ts?: number; seq?: number }
  | { type: "heartbeat"; ts?: number; seq?: number }
  | {
      type: "dynamic_workflow";
      workflow?: DynamicWorkflowState;
      event?: Record<string, unknown>;
      seq?: number;
    }
  | {
      type: "workflow_event";
      id?: string;
      event?: ServerFrame;
      seq?: number;
    }
  | {
      type: "memory_candidates";
      candidates?: MemoryCandidate[];
      seq?: number;
    }
  | {
      type: "memory_candidate_resolved";
      id?: string;
      saved?: boolean;
      seq?: number;
    }
  | {
      type: "replay_begin";
      status?: string;
      first_seq?: number;
      last_seq?: number;
      seq?: number;
    }
  | { type: "history_gap"; first_seq?: number; after?: number; seq?: number }
  | { type: "replay_end"; last_seq?: number; seq?: number }
  | { type: "steer"; message?: string; seq?: number }
  | { type: "steer_ok"; seq?: number }
  | {
      type: "workflow_meta";
      title?: string;
      status?: "running" | "done" | "failed" | "cancelled";
      elapsed?: number;
      error?: string;
      seq?: number;
    }
  | {
      type: "phase";
      phase?: string;
      status?: "running" | "done" | "failed";
      seq?: number;
    }
  | {
      type: "agent_status";
      agent_id?: string;
      role?: string;
      status?: "pending" | "running" | "done" | "failed" | "cancelled";
      elapsed?: number;
      summary?: string;
      error?: string;
      seq?: number;
    }
  | { type: "workflow_log"; message?: string; seq?: number };

/** 服务端 WS 帧：已知帧结构化联合 + 未知扩展帧兜底。 */
export type ServerFrame =
  | KnownServerFrame
  | { type: string; [key: string]: unknown };

export interface FileRef {
  path: string;
}

/** 用户消息携带的附件引用（R16）：上传后由服务端返回，发送时随 user 帧
 * 透传；历史恢复时来自 history.json 的 attachments 字段。 */
export interface AttachmentRef {
  name: string;
  /** 服务端绝对路径（上传返回）；历史里的条目同样带路径供模型读取 */
  path: string;
  size?: number;
}

export interface DynamicWorkerState {
  id: string;
  role: string;
  status: "pending" | "running" | "done" | "failed" | "cancelled";
  elapsed?: number;
  summary?: string;
  error?: string;
}

export interface DynamicPhaseState {
  name: string;
  status: "running" | "done" | "failed";
}

export interface DynamicWorkflowState {
  title: string;
  status: "running" | "done" | "failed" | "cancelled";
  phases: DynamicPhaseState[];
  workers: DynamicWorkerState[];
  logs: string[];
  elapsed?: number;
  error?: string;
}

export interface ToolCard {
  id: string;
  tool: string;
  args: Record<string, unknown>;
  status: string;
  preview: string;
  files: FileRef[];
  t: number;
  workflow?: DynamicWorkflowState;
}

export type ChatItem =
  | {
      kind: "user";
      text: string;
      t: number;
      steer?: boolean;
      command?: boolean;
      attachments?: AttachmentRef[];
    }
  | {
      kind: "text";
      text: string;
      t: number;
      /** 被打断/失败的残缺回答 */
      partial?: boolean;
      /** R17 思考链分级：undefined=正文（L0 始终显示）；
       * "thought"=模型思考（L1 默认折叠）；"plan"=planner 直播（L1 折叠区） */
      channel?: "thought" | "plan";
    }
  | { kind: "tool"; ref: string; t: number };

export type ChatPhase = "idle" | "running" | "done" | "error";

export interface ApprovalInfo {
  id: string;
  tool: string;
  summary: string;
  agentId?: string;
  role?: string;
  /** 绝对截止时间（ms）；倒计时由视图渲染 */
  deadline: number;
}

/** Plan 确认门（方案 1）：/plan 回合的待决计划卡。
 * 服务端超时 600s 按 deny 收场，本地到点只置灰按钮。 */
export interface PlanProposal {
  id: string;
  /** planner 产出的计划全文（已在消息流中直播过，卡内再完整呈现） */
  plan: string;
  /** 绝对截止时间（ms） */
  deadline: number;
}

export interface MemoryCandidate {
  id: string;
  text: string;
  tag: "fact" | "preference" | "decision" | "todo";
}

/** BudgetGuard.snapshot() 帧（含 cost_cap_enforceable 标记）。 */
export type BudgetSnapshot = Record<string, any>;

export interface ChatState {
  sessionId: string | null;
  /** 本会话产物目录（相对工作区根的 POSIX 路径）；权威源是 connected 帧
   * （R12 B4），REST 列表仅作恢复期兜底，旧会话为 null。 */
  outputsDir: string | null;
  /** 有序聊天流：用户气泡 / 助手文本气泡 / 工具卡占位（卡片实体在 cards） */
  items: ChatItem[];
  cards: Record<string, ToolCard>;
  approval: ApprovalInfo | null;
  /** 待审批队列（按到达先后排队；approval 始终与 approvals[0] ?? null 同步） */
  approvals?: ApprovalInfo[];
  /** Plan 确认门待决计划（/plan 回合中间态，result 帧清除） */
  plan: PlanProposal | null;
  /** 回合结束后等待用户确认的自动记忆候选。 */
  memoryCandidates: MemoryCandidate[];
  budget: BudgetSnapshot | null;
  phase: ChatPhase;
  error: string | null;
  /** R17：错误堆栈（L2 调试档展示；error 帧的可选 traceback 字段） */
  errorTrace?: string | null;
  stopReason: string | null;
  turns: number;
  startedAt: number | null;
  finishedAt: number | null;
}

export interface HistoryMessage {
  role: "user" | "assistant";
  content: string;
  attachments?: AttachmentRef[];
  /** cancelled/failed 回合的残缺回答标记（R16 全路径持久化） */
  partial?: boolean;
}

export interface SessionSummary {
  id: string;
  title: string | null;
  last_message: string;
  turns: number;
  created_at: number | string;
  updated_at: number | string;
  /** 会话产物目录（相对 POSIX 路径）；B4 之前的旧会话为 null。 */
  outputs_dir?: string | null;
  /** R17：置顶（持久在 platform.sqlite3，跨端可见；服务端已按 pinned 优先排序）。 */
  pinned?: boolean;
  /** R17：归档（替代旧 localStorage 方案，换浏览器不再丢失）。 */
  archived?: boolean;
  /** R17：本会话派生的后台任务数（对话↔任务互链徽标）。 */
  derived_run_count?: number;
}

/* ---------- 任务（generate 流水线）状态 ---------- */

export type TimelineStatus = "pending" | "active" | "done";

export type ActivityKind =
  | "log"
  | "ok"
  | "err"
  | "warn"
  | "info"
  | "stage"
  | "text";

export interface ActivityEntry {
  t: number;
  kind: ActivityKind;
  text: string;
  content?: string;
}

export type TaskPhase =
  | "idle"
  | "running"
  | "done"
  | "failed"
  | "error"
  | "cancelled";

export interface TaskState {
  phase: TaskPhase;
  taskId: string | null;
  query: string;
  /** pipeline | single | resume:<name> */
  mode: string | null;
  resumeRun: string | null;
  startedAt: number | null;
  finishedAt: number | null;
  timeline: TimelineStatus[];
  tlNote: Record<string, string>;
  activity: ActivityEntry[];
  budget: BudgetSnapshot | null;
  approval: ApprovalInfo | null;
  /** 待审批队列（按到达先后排队；approval 始终与 approvals[0] ?? null 同步） */
  approvals?: ApprovalInfo[];
  result: ServerFrame | null;
  error: string | null;
  lastStage: string;
  dynamicWorkflow?: DynamicWorkflowState | null;
}

/* ---------- 设置 ---------- */

export interface SettingsData {
  llm_provider: string;
  llm_model: string;
  llm_base_url: string;
  llm_api_key: string; // 掩码回显：first4***last4 或 ***
  ra_enabled_models?: string;
  enable_dynamic_workflow?: boolean;
  cost_cap_enforceable?: boolean;
  [k: string]: unknown;
}

/* ---------- 轻提示（R14-T：全局 toast 体系） ---------- */

export type ToastKind = "info" | "success" | "error";

export interface ToastData {
  id: string;
  kind: ToastKind;
  message: string;
  /** 自动消失毫秒数；info/success 默认 4000、error 默认 8000，可按条覆盖 */
  duration: number;
}

/* ---------- 全局审批信号（R14-A：跨会话/任务通道聚合） ---------- */

/** 审批来源通道（chatStore.chat.approval / taskStore.task.approval 二选一）。 */
export type ApprovalSource = "chat" | "task";

/** 最近一次「新审批到达」的信号（他页 toast 提醒用）。
 * 只在审批首次出现或换新 id 时更新；随后被解决与否不影响保留。 */
export interface ApprovalSignal {
  id: string;
  /** 到达时刻（Date.now()，ms） */
  at: number;
  source: ApprovalSource;
  /** 冗余字段，供提醒文案直接取用，免回查源 store */
  tool: string;
  summary: string;
}

/* ---------- 工作区（R8：界面内切换工作目录） ---------- */

/** GET /api/workspace 名片；POST /api/workspace/root 切换后同构返回。 */
export interface WorkspaceInfo {
  root: string;
  name: string;
  output_folder: string | null;
  has_git: boolean;
}

/* ---------- Idea 一键落地执行（会话 → 任务闭环） ---------- */

export type IdeaWorkflowId =
  | "single"
  | "research_sprint"
  | "data_analysis"
  | "paper"
  | "quick_zh_paper"
  | "rebuttal"
  | "dynamic";

export type IdeaHandoffMode = "plan" | "summary";

export interface IdeaBrief {
  title: string;
  goal: string;
  workflow_id: IdeaWorkflowId;
  reason: string;
  attachments: AttachmentRef[];
  used_llm?: boolean;
  handoff_mode?: IdeaHandoffMode;
  plan_detected?: boolean;
  plan_source?: "file" | "focus" | "message" | null;
  plan_file?: string | null;
  message_count?: number;
  session_artifacts?: AttachmentRef[];
}

export interface DerivedTaskStep {
  id: string;
  title: string;
  role: string;
  status: string;
  depends_on?: string[];
  error?: string;
}

export interface DerivedTaskArtifact {
  name: string;
  path: string;
  rel_path: string;
  size: number;
  mtime: number;
}

export interface DerivedTask {
  id: string;
  title: string;
  query: string;
  mode: string;
  workflow_id: string;
  status: string;
  error?: string | null;
  created_at: number;
  updated_at: number;
  finished_at?: number | null;
  output_dir_rel?: string | null;
  steps: DerivedTaskStep[];
  artifacts: DerivedTaskArtifact[];
}

export interface DerivedJob {
  id: string;
  workflow_id: string;
  status: string;
  title: string;
  created_at: number;
  updated_at: number;
}

/* ---------- 5 阶段流水线与阶段重跑（Phase 5） ---------- */

export type PipelineStageKey =
  | "plan"
  | "research_figures"
  | "assemble"
  | "gates"
  | "finalize";

export type StageStatus =
  | "pending"
  | "running"
  | "done"
  | "failed"
  | "skipped"
  | "partial"
  | "cancelled";

export interface StageSubTarget {
  /** 传给后端 rerun_targets 的精确标识（如 research_引言 / figure_fig1.png） */
  target: string;
  kind: "section" | "figure";
  label: string;
  status: StageStatus;
  elapsedSeconds?: number;
  tokens?: number;
}

export interface StageNodeInfo {
  key: PipelineStageKey;
  label: string;
  description: string;
  status: StageStatus;
  elapsedSeconds?: number;
  tokens?: number;
  error?: string;
  subTargets?: StageSubTarget[];
}

export interface StageRerunRequest {
  start_from_stage: PipelineStageKey | string;
  rerun_targets?: string[] | null;
  instructions?: string | null;
  stage_instructions?: Record<string, string> | string | null;
}

export interface StageRerunResponse {
  ok: boolean;
  task_id: string;
  task?: Record<string, unknown>;
  rerun_from?: string;
  start_from_stage: string;
  rerun_targets: string[];
}

export interface RunEventRecord {
  ts?: number;
  kind: string;
  data?: Record<string, unknown>;
}

export interface PaperDetailFiles {
  pdf_final?: string | null;
  docx_final?: string | null;
  tex_final?: string | null;
  pdf_drafts?: string[];
  docx_drafts?: string[];
  tex_drafts?: string[];
  figures?: string[];
  bibliography?: string | null;
  data?: string[];
  sources?: string[];
}

export interface PaperDetail {
  name: string;
  topic: string;
  date: string;
  status: string;
  title: string | null;
  word_count: number | null;
  figures_count: number;
  citations_count: number;
  files: PaperDetailFiles;
  summary_content: string;
  progress_content: string;
}
