/* 会话 WS 消息 → 会话态的纯函数归约（旧前端 protocol_chat.js 的忠实移植）。
 *
 * 与 docs/protocol.md「§ 会话协议 (/ws/chat)」及后端 web/chat.py 对齐；
 * 纯函数不碰 DOM，供 vitest 覆盖。
 *
 * 流模型：items 是有序聊天流（用户气泡 / 助手文本气泡 / 工具卡占位），
 * 卡片实体存于 cards 映射、按 ref 引用——工具卡的多次推送合并在同一位置。
 */
import { reduceDynamicWorkflow } from "./dynamicWorkflow";
import type {
  ApprovalInfo,
  AttachmentRef,
  BudgetSnapshot,
  ChatItem,
  ChatPhase,
  ChatState,
  FileRef,
  HistoryMessage,
  ServerFrame,
  ToolCard,
} from "./types";

export const APPROVAL_TIMEOUT_S = 120;

/** Plan 门（方案 1）本地倒计时口径；与后端 PLAN_DECISION_TIMEOUT_S 对齐。
 * 到点只置灰按钮——真正的超时裁决由服务端做出（按 deny 收场）。 */
export const PLAN_DECISION_TIMEOUT_S = 600;

export function emptyChat(): ChatState {
  return {
    sessionId: null,
    outputsDir: null,
    items: [],
    cards: {},
    approval: null,
    approvals: [],
    plan: null,
    memoryCandidates: [],
    budget: null,
    phase: "idle",
    error: null,
    errorTrace: null,
    stopReason: null,
    turns: 0,
    startedAt: null,
    finishedAt: null,
  };
}

function clone(c: ChatState): ChatState {
  return { ...c, items: [...c.items], cards: { ...c.cards } };
}

/* ---- 本地动作（不经服务端回显，由视图在发送时调用） ---- */

/** 用户发言；agent 运行中发送视为 steer（服务端并入下一步），
 * 不重启回合计时，也不清除已有错误之外的状态。
 * attachments（R16）：随消息上传的附件引用，乐观上屏到同一气泡。 */
export function applyUserMessage(
  prev: ChatState,
  text: string,
  attachments?: AttachmentRef[],
): ChatState {
  if (!text) return prev;
  const c = clone(prev);
  c.items.push({
    kind: "user",
    text,
    t: Date.now(),
    steer: prev.phase === "running",
    ...(attachments && attachments.length ? { attachments } : {}),
  });
  if (prev.phase !== "running") {
    c.phase = "running";
    c.error = null;
    c.errorTrace = null;
    c.stopReason = null;
    c.turns = 0;
    c.startedAt = Date.now();
    c.finishedAt = null;
  }
  return c;
}

export function applyApprovalResponse(prev: ChatState): ChatState {
  if (!prev.approval && !(prev.approvals && prev.approvals.length)) return prev;
  const c = clone(prev);
  const targetId = prev.approval?.id;
  const queue = (prev.approvals ?? []).filter((a, idx) =>
    targetId ? a.id !== targetId : idx > 0,
  );
  c.approvals = queue;
  c.approval = queue[0] ?? null;
  return c;
}

/** 发送失败兜底（R9）：乐观置位的 running 必须有人复位。
 * applyUserMessage 在连接建立前就把 phase 置为 running——若随后 WS 连不上，
 * 旧逻辑只弹 toast，状态永远停在「思考中」（用户看到的褐色原点死转）。
 * 这里把 running 显式落到 error，让红点与错误横幅如实呈现。 */
export function applySendFailure(prev: ChatState, message: string): ChatState {
  if (prev.phase !== "running") return prev;
  const c = clone(prev);
  c.phase = "error";
  c.error = message;
  c.finishedAt = Date.now();
  return c;
}

/* ---- 服务端消息归约 ---- */

/** 文本增量：接续最后一个同 channel 的 text 气泡；被工具卡/用户消息/
 * channel 切换打断后另起新气泡。R17：thought/plan channel 的气泡与正文
 * 气泡互不合并（否则思考会拼接进正文 Markdown）。 */
function appendDelta(
  items: ChatItem[],
  delta: string,
  channel?: "thought" | "plan",
): ChatItem[] {
  const last = items[items.length - 1];
  if (last && last.kind === "text" && last.channel === channel) {
    return [...items.slice(0, -1), { kind: "text", text: last.text + delta, t: last.t, ...(channel ? { channel } : {}) }];
  }
  return [...items, { kind: "text", text: delta, t: Date.now(), ...(channel ? { channel } : {}) }];
}

function mergeFiles(oldFiles: FileRef[], incoming: unknown): FileRef[] {
  if (!Array.isArray(incoming)) return oldFiles;
  const seen = new Set(oldFiles.map((f) => f.path));
  return oldFiles.concat(
    incoming.filter(
      (f): f is FileRef =>
        !!f &&
        typeof f === "object" &&
        typeof (f as FileRef).path === "string" &&
        !seen.has((f as FileRef).path),
    ),
  );
}

export function isResyncGapFrame(msg: ServerFrame): boolean {
  return msg.type === "resync_gap";
}

/** 归约单条服务端消息；无可观测变化时返回原引用（订阅方按引用跳过重绘）。 */
export function reduceChat(prev: ChatState, msg: ServerFrame): ChatState {
  switch (msg.type) {
    case "connected": {
      // R12 B4：outputs_dir 是 dock 的权威源（REST 列表在工作区切换后会把
      // dock 错接到另一工作区的同名目录）。旧服务端/空串归 null。
      const sessionId = typeof msg.session_id === "string" ? msg.session_id : "";
      const dir =
        typeof msg.outputs_dir === "string" && msg.outputs_dir
          ? msg.outputs_dir
          : null;
      if (
        !sessionId ||
        (sessionId === prev.sessionId && dir === prev.outputsDir)
      ) {
        return prev;
      }
      const c = clone(prev);
      c.sessionId = sessionId;
      c.outputsDir = dir;
      return c;
    }

    case "text": {
      const delta = typeof msg.delta === "string" ? msg.delta : "";
      if (!delta) return prev;
      const channel =
        msg.channel === "thought" || msg.channel === "plan"
          ? msg.channel
          : undefined;
      const c = clone(prev);
      c.items = appendDelta(c.items, delta, channel);
      return c;
    }

    case "tool_card": {
      const id = typeof msg.id === "string" ? msg.id : "";
      if (!id) return prev;
      const c = clone(prev);
      const old = c.cards[id];
      const tool = typeof msg.tool === "string" ? msg.tool : "";
      const args =
        msg.arguments && typeof msg.arguments === "object"
          ? (msg.arguments as Record<string, unknown>)
          : {};
      const status = typeof msg.status === "string" ? msg.status : "";
      const preview =
        typeof msg.result_preview === "string" ? msg.result_preview : undefined;
      if (!old) {
        const card: ToolCard = {
          id,
          tool,
          args,
          status: status || "running",
          preview: preview ?? "",
          files: mergeFiles([], msg.files),
          t: Date.now(),
        };
        c.cards[id] = card;
        c.items.push({ kind: "tool", ref: id, t: Date.now() });
      } else {
        c.cards[id] = {
          ...old,
          status: status || old.status,
          preview: preview !== undefined ? preview : old.preview,
          files: mergeFiles(old.files, msg.files),
        };
      }
      return c;
    }

    case "workflow_event": {
      const ev = msg.event;
      if (!ev || typeof ev !== "object") return prev;
      const c = clone(prev);
      const msgId = typeof msg.id === "string" ? msg.id : "";
      let targetId = msgId && c.cards[msgId] ? msgId : "";
      if (!targetId) {
        for (let i = c.items.length - 1; i >= 0; i -= 1) {
          const item = c.items[i];
          if (item.kind !== "tool") continue;
          const card = c.cards[item.ref];
          if (card?.tool === "run_workflow" && card.status === "running") {
            targetId = card.id;
            break;
          }
          if (!targetId && card?.tool === "run_workflow") {
            targetId = card.id;
          }
        }
      }
      if (!targetId || !c.cards[targetId]) return prev;
      const prevCard = c.cards[targetId];
      c.cards[targetId] = {
        ...prevCard,
        workflow: reduceDynamicWorkflow(prevCard.workflow, ev as ServerFrame),
      };
      return c;
    }

    case "usage": {
      if (!msg.budget || typeof msg.budget !== "object") return prev;
      const c = clone(prev);
      c.budget = msg.budget as BudgetSnapshot;
      return c;
    }

    case "approval_request": {
      if (typeof msg.id !== "string" || !msg.id) return prev;
      const c = clone(prev);
      const entry: ApprovalInfo = {
        id: msg.id,
        tool: typeof msg.tool === "string" ? msg.tool : "",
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
      c.approvals = queue;
      c.approval = queue[0] ?? null;
      return c;
    }

    case "command": {
      // 方案 4：slash 命令回执（不占回合、不落史）。raw=用户原文渲染成
      // 普通用户气泡（标记 command:true 防错位历史索引），message=服务端确认文案；
      // chatStore 在发送命令时不做乐观上屏，两端在这里汇合。
      const raw = typeof msg.raw === "string" ? msg.raw : "";
      const message = typeof msg.message === "string" ? msg.message : "";
      if (!raw && !message) return prev;
      const c = clone(prev);
      if (raw) c.items.push({ kind: "user", text: raw, t: Date.now(), command: true });
      if (message) c.items.push({ kind: "text", text: message, t: Date.now() });
      return c;
    }

    case "plan_proposal": {
      // 方案 1：/plan 回合的待决计划。计划全文已在 text 帧里直播过，
      // 卡片再完整呈现一次供确认；deadline 只用于本地置灰，超时裁决
      // 由服务端做出（按 deny 收场并发 result 帧）。
      const id = typeof msg.id === "string" ? msg.id : "";
      if (!id) return prev;
      const c = clone(prev);
      c.plan = {
        id,
        plan: typeof msg.plan === "string" ? msg.plan : "",
        deadline: Date.now() + PLAN_DECISION_TIMEOUT_S * 1000,
      };
      return c;
    }

    case "memory_candidates": {
      if (!Array.isArray(msg.candidates)) return prev;
      const c = clone(prev);
      const known = new Set(c.memoryCandidates.map((item) => item.id));
      c.memoryCandidates = c.memoryCandidates.concat(
        msg.candidates.filter((item: any) => item?.id && item?.text && !known.has(item.id)),
      );
      return c;
    }

    case "memory_candidate_resolved": {
      const c = clone(prev);
      c.memoryCandidates = c.memoryCandidates.filter((item) => item.id !== msg.id);
      return c;
    }

    case "result": {
      const c = clone(prev);
      // 后端口径：result 是唯一收尾帧。stop_reason=error 时终态就是出错——
      // 若无条件置 done，工具条会亮绿点「已完成」而红色出错横幅同时挂着，
      // 「终态是谁」前后端互相打架（对抗性审查抓出）。
      const stop = typeof msg.stop_reason === "string" ? msg.stop_reason : "";
      const failed = stop === "error";
      c.phase = failed ? "error" : "done";
      c.finishedAt = Date.now();
      c.stopReason = stop || c.stopReason;
      if (typeof msg.turns === "number") c.turns = msg.turns;
      // 5 类非正常中止的流式文本是残缺回答：标记末条正文气泡（跳过 thought/plan
      // 渠道，与 history.json 落盘的 partial 标记同口径），视图据此提示续问。
      if (
        stop === "cancelled" ||
        stop === "error" ||
        stop === "max_turns" ||
        stop === "budget_exceeded" ||
        stop === "loop_detected"
      ) {
        for (let i = c.items.length - 1; i >= 0; i--) {
          const it = c.items[i]!;
          if (it.kind === "text") {
            if (it.channel === "thought" || it.channel === "plan") continue;
            c.items[i] = { ...it, partial: true };
            break;
          }
          if (it.kind === "user") break; // 本回合没有正文气泡，无需标记
        }
      }
      c.approval = null;
      c.approvals = [];
      c.plan = null; // Plan 门随回合终态一并收场（拒绝/超时/批准执行完）
      return c;
    }

    case "replay_begin": {
      // R16 断线重连回放：服务端回合仍在跑时恢复「思考中」——否则重连后
      // 帧继续流入而 phase 还停在 idle，停止按钮/占位符全错位。
      if (msg.status === "running" && prev.phase !== "running") {
        const c = clone(prev);
        c.phase = "running";
        c.startedAt = c.startedAt || Date.now();
        return c;
      }
      return prev;
    }

    case "error": {
      // error 是伴随通知、不是终态帧：失败回合后端紧跟着还会发
      // result{stop_reason:"error"}（唯一收尾帧），但回合前校验拒绝
      // （空消息/附件异常/空 /plan 等）服务端带 reset_phase:true 且无后续
      // result，必须恢复 phase 以免卡死在 running。
      const c = clone(prev);
      c.error = typeof msg.message === "string" && msg.message ? msg.message : "未知错误";
      // R17：可选 traceback 字段（L2 调试档展示堆栈；旧服务端无此字段归 null）
      c.errorTrace = typeof msg.traceback === "string" ? msg.traceback : null;
      if (msg.reset_phase) {
        c.approval = null;
        c.approvals = [];
        c.plan = null;
        if (prev.phase === "running") {
          c.phase = "error";
          c.finishedAt = Date.now();
        }
      }
      return c;
    }

    case "resync_gap": {
      // 服务端出站信箱背压丢帧通知：由 chatStore 标记 historyGap 并触发会话历史重拉同步；
      // 归约器显式承接该帧型，不中断当前运行相位也不向消息流注入伪气泡。
      return prev;
    }

    // 注：chat 通道不存在 {type:"done"} 帧（server→client 帧型见协议文档
    // §10.3；/ws/task 任务通道的 done 由 protocolTask 自行归约）。旧代码
    // 的死分支已删，避免误导协议读者。

    default:
      return prev;
  }
}

/** history.json 归约历史 → 聊天流条目（会话恢复用；t=0 表示无时间信息）。
 * 附件与 partial 标记随条目透传（R16 全路径持久化的 UI 口径）。 */
export function historyToItems(messages: HistoryMessage[]): ChatItem[] {
  return messages.map((m) =>
    m.role === "user"
      ? {
          kind: "user" as const,
          text: m.content,
          t: 0,
          ...(m.attachments && m.attachments.length
            ? { attachments: m.attachments }
            : {}),
        }
      : {
          kind: "text" as const,
          text: m.content,
          t: 0,
          ...(m.partial ? { partial: true } : {}),
        },
  );
}

export const CHAT_PHASE_LABEL: Record<ChatPhase, string> = {
  idle: "待命",
  running: "思考中",
  done: "已完成",
  error: "出错",
};
