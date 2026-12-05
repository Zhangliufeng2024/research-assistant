/* 全局审批 pending 信号（R14-A）：跨会话/任务通道的聚合感知。
 *
 * 数据流：approval_request 帧 → chatStore.chat.approval 或
 * taskStore.task.approval（各通道单槽位，回执/超时/result/error 后归约清空）。
 * 审批卡片只在对应视图可见——本模块在模块加载时订阅两个 store，维护：
 * - count：当前未决审批总数（0-2）；
 * - last：最近一次「新审批到达」信号（含到达时刻与来源），供非对应页面
 *   弹 toast 提醒「某会话/任务有操作待审批」。已解决与否不影响 last 保留。
 *
 * 注意：本文件被导入时即开始订阅（副作用在模块顶层）；视图侧只需 import
 * hooks 使用。count 用差量比较写回，避免无谓的订阅者通知。
 */
import { create } from "zustand";
import type { ApprovalInfo, ApprovalSignal, ApprovalSource } from "@/lib/types";
import { useChatStore } from "./chatStore";
import { useTaskStore } from "./taskStore";
import { systemNotify } from "@/lib/desktopNotifications";

interface ApprovalSignalState {
  /** 当前未决审批总数（chat + task 两通道各至多 1）。 */
  count: number;
  /** 最近一次新审批到达的信号；应用启动后尚无审批时为 null。 */
  last: ApprovalSignal | null;
}

export const useApprovalSignalStore = create<ApprovalSignalState>()(() => ({
  count: 0,
  last: null,
}));

function listApprovals(slice: {
  approval: ApprovalInfo | null;
  approvals?: ApprovalInfo[];
}): ApprovalInfo[] {
  if (slice.approvals && slice.approvals.length > 0) {
    return slice.approvals;
  }
  return slice.approval ? [slice.approval] : [];
}

/** 记录一次新到达。 */
function emitArrival(source: ApprovalSource, next: ApprovalInfo): void {
  const signal: ApprovalSignal = {
    id: next.id,
    at: Date.now(),
    source,
    tool: next.tool,
    summary: next.summary,
  };
  useApprovalSignalStore.setState({ last: signal });
  void systemNotify(
    "研究助手 · 等待审批",
    `${source === "task" ? "任务" : "会话"}请求执行 ${next.tool || "工具"}${next.summary ? `：${next.summary}` : ""}`,
    "approval",
  );
}

function trackChannel(
  source: ApprovalSource,
  prevList: ApprovalInfo[],
  nextList: ApprovalInfo[],
): void {
  const prevIds = new Set(prevList.map((item) => item.id));
  for (const item of nextList) {
    if (!prevIds.has(item.id)) {
      emitArrival(source, item);
    }
  }
  const count =
    listApprovals(useChatStore.getState().chat).length +
    listApprovals(useTaskStore.getState().task).length;
  if (useApprovalSignalStore.getState().count !== count) {
    useApprovalSignalStore.setState({ count });
  }
}

useChatStore.subscribe((s, prev) => {
  if (s.chat === prev.chat) return;
  trackChannel("chat", listApprovals(prev.chat), listApprovals(s.chat));
});
useTaskStore.subscribe((s, prev) => {
  if (s.task === prev.task) return;
  trackChannel("task", listApprovals(prev.task), listApprovals(s.task));
});

/** 未决审批总数（React 订阅；无审批时为 0）。 */
export function usePendingApprovalCount(): number {
  return useApprovalSignalStore((s) => s.count);
}

/** 最近一次新审批到达信号（React 订阅）；用于他页 toast 提醒。 */
export function useLastApprovalSignal(): ApprovalSignal | null {
  return useApprovalSignalStore((s) => s.last);
}

/* 非组件上下文（store action / 测试 / 工具函数）用的命令式读取。 */
export function getPendingApprovalCount(): number {
  return useApprovalSignalStore.getState().count;
}

export function getLastApprovalSignal(): ApprovalSignal | null {
  return useApprovalSignalStore.getState().last;
}
