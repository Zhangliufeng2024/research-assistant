/* 会话内「落地执行」实时追踪卡：把后台执行状态、审批与产出直接带回当前对话，
 * 让「chat 聊 idea → 一键去执行落地」在一个平面内自然闭环，不必跳去多栏大后台捞任务。 */
import { useState } from "react";
import { Link } from "react-router-dom";
import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { formatRelative } from "@/lib/format";
import { isCompleteStatus, RUN_STATUS_LABEL } from "@/lib/protocolTask";
import type { DerivedJob, DerivedTask, TaskState } from "@/lib/types";

const WF_LABEL: Record<string, string> = {
  single: "快速直出",
  research_sprint: "研究冲刺",
  data_analysis: "数据分析",
  paper: "论文流水线",
  quick_zh_paper: "工程/职称论文",
  rebuttal: "审稿返修",
};

const STATUS_DOT: Record<string, string> = {
  queued: "bg-ink-3 animate-pulse",
  running: "bg-warn animate-pulse",
  stopping: "bg-warn animate-pulse",
  complete: "bg-ok",
  done: "bg-ok",
  failed: "bg-danger",
  cancelled: "bg-ink-3",
  interrupted: "bg-warn",
};

export function ChatExecutionPanel({
  tasks,
  jobs,
  liveTask,
  onObserve,
  onStop,
  onSteer,
  onRespondApproval,
  onOpenFile,
  onBringToChat,
}: {
  tasks: DerivedTask[];
  jobs: DerivedJob[];
  liveTask: TaskState;
  onObserve: (taskId: string) => void;
  onStop: () => void;
  onSteer: (text: string) => void;
  onRespondApproval: (ok: boolean, opts?: { remember?: boolean }) => void;
  onOpenFile: (path: string) => void;
  onBringToChat: (task: DerivedTask) => void;
}) {
  const [collapsed, setCollapsed] = useState(false);
  const [selectedIdx, setSelectedIdx] = useState(0);
  const [steerInput, setSteerInput] = useState("");
  /** 停止任务的二次确认（UI-15：与 TasksView 的确认口径一致）。 */
  const [confirmStopOpen, setConfirmStopOpen] = useState(false);

  if (tasks.length === 0 && jobs.length === 0) return null;

  const activeTask = tasks[Math.min(selectedIdx, Math.max(0, tasks.length - 1))] ?? null;
  const activeJob = !activeTask ? jobs[0] ?? null : null;

  const isLiveBound = Boolean(activeTask && liveTask.taskId === activeTask.id);
  const effectiveStatus = activeTask
    ? isLiveBound && liveTask.phase === "running"
      ? "running"
      : isLiveBound && liveTask.phase === "done"
        ? "complete"
        : isLiveBound && (liveTask.phase === "failed" || liveTask.phase === "error")
          ? "failed"
          : isLiveBound && liveTask.phase === "cancelled"
            ? "cancelled"
            : activeTask.status
    : activeJob?.status || "queued";

  const isRunning = effectiveStatus === "running" || effectiveStatus === "queued" || effectiveStatus === "stopping";
  const lastActivity = isLiveBound && liveTask.activity.length > 0
    ? liveTask.activity[liveTask.activity.length - 1]!
    : null;
  const headerTitle = activeTask?.title || activeJob?.title || "落地执行任务";
  const wfKey = activeTask?.workflow_id || activeJob?.workflow_id || "single";

  return (
    <div className="mx-auto w-full max-w-3xl px-4 pb-2">
      <div className="overflow-hidden rounded-2xl border border-edge bg-surface shadow-card">
        {/* 顶部摘要栏（始终轻量可见，可折叠） */}
        <div className="flex items-center gap-2.5 px-3.5 py-2">
          <span className={`h-2 w-2 shrink-0 rounded-full ${STATUS_DOT[effectiveStatus] || "bg-ink-3"}`} />
          <span className="shrink-0 rounded-md bg-accent-tint px-1.5 py-0.5 text-[11px] font-medium text-accent-hover dark:text-accent">
            {WF_LABEL[wfKey] || wfKey}
          </span>
          <span className="min-w-0 flex-1 truncate text-[13px] font-medium text-ink" title={headerTitle}>
            {headerTitle}
          </span>
          <span className="shrink-0 text-[11px] text-ink-3">
            {RUN_STATUS_LABEL[effectiveStatus] || effectiveStatus}
          </span>

          {tasks.length > 1 && (
            <div className="hidden items-center gap-1 sm:flex">
              {tasks.slice(0, 4).map((t, i) => (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => setSelectedIdx(i)}
                  title={t.title}
                  className={`h-5 min-w-5 rounded-md px-1 text-[11px] font-medium transition-colors ${
                    i === Math.min(selectedIdx, tasks.length - 1)
                      ? "bg-accent-tint text-accent-hover dark:text-accent"
                      : "text-ink-3 hover:bg-surface-2 hover:text-ink"
                  }`}
                >
                  #{i + 1}
                </button>
              ))}
            </div>
          )}

          <button
            type="button"
            onClick={() => setCollapsed((v) => !v)}
            aria-expanded={!collapsed}
            aria-label={collapsed ? "展开落地进度" : "收起落地进度"}
            className="rounded-lg p-1 text-ink-3 transition-colors hover:bg-surface-2 hover:text-ink"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75"
              strokeLinecap="round" strokeLinejoin="round"
              className={`h-3.5 w-3.5 transition-transform ${collapsed ? "" : "rotate-180"}`} aria-hidden>
              <path d="m6 9 6 6 6-6" />
            </svg>
          </button>
        </div>

        {/* 展开详情 */}
        {!collapsed && (
          <div className="space-y-2.5 border-t border-edge/70 px-3.5 py-2.5 text-[12px]">
            {activeJob && !activeTask && (
              <div className="flex items-center justify-between text-ink-2">
                <span>已进入后台队列，调度器将在数秒内启动执行…</span>
                <Link to="/runs" className="text-[11px] text-accent hover:underline">
                  前往任务工作台 →
                </Link>
              </div>
            )}

            {activeTask && (
              <>
                {/* 工作流步骤胶囊（多步工作流时展示） */}
                {activeTask.steps.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5">
                    {activeTask.steps.map((step, i) => (
                      <div key={step.id} className="flex items-center gap-1">
                        {i > 0 && <span className="text-ink-3/50">→</span>}
                        <span
                          className={`rounded-md px-2 py-0.5 text-[11px] ${
                            step.status === "done"
                              ? "bg-ok/10 text-ok"
                              : step.status === "running"
                                ? "bg-accent-tint font-medium text-accent-hover dark:text-accent"
                                : step.status === "failed"
                                  ? "bg-danger/10 text-danger"
                                  : "bg-surface-2 text-ink-3"
                          }`}
                        >
                          {step.status === "done" ? "✓ " : step.status === "running" ? "● " : ""}
                          {step.title}
                        </span>
                      </div>
                    ))}
                  </div>
                )}

                {/* 实时一行动态 or 后台跟踪入口 */}
                {isRunning && (
                  <div className="flex flex-wrap items-center gap-2 rounded-xl bg-canvas px-3 py-2">
                    {isLiveBound ? (
                      <>
                        <span className="min-w-0 flex-1 truncate text-[12px] text-ink-2">
                          {lastActivity?.text || "正在准备执行环境…"}
                        </span>
                        <button
                          type="button"
                          onClick={() => setConfirmStopOpen(true)}
                          className="shrink-0 rounded-lg border border-edge bg-surface px-2.5 py-1 text-[11px] font-medium text-danger transition-colors hover:bg-surface-2"
                        >
                          停止
                        </button>
                      </>
                    ) : (
                      <>
                        <span className="min-w-0 flex-1 text-[12px] text-ink-2">
                          后台执行中（更新于 {formatRelative(activeTask.updated_at)}）
                        </span>
                        <button
                          type="button"
                          onClick={() => onObserve(activeTask.id)}
                          className="shrink-0 rounded-lg bg-accent-tint px-2.5 py-1 text-[11px] font-medium text-accent-hover transition-colors hover:brightness-95 dark:text-accent"
                        >
                          实时跟踪
                        </button>
                      </>
                    )}
                  </div>
                )}

                {/* 内联审批卡（运行中需要人工确认时直接在对话里处理） */}
                {isLiveBound && liveTask.approval && (
                  <ApprovalCard approval={liveTask.approval} onRespond={onRespondApproval} />
                )}

                {/* 运行中快捷引导输入 */}
                {isLiveBound && liveTask.phase === "running" && !liveTask.approval && (
                  <div className="flex items-center gap-1.5">
                    <input
                      value={steerInput}
                      onChange={(e) => setSteerInput(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                        if (e.key === "Enter" && steerInput.trim()) {
                          onSteer(steerInput);
                          setSteerInput("");
                        }
                      }}
                      placeholder="临时补充引导指令（Enter 注入任务下一步）…"
                      className="min-w-0 flex-1 rounded-lg border border-edge bg-canvas px-2.5 py-1.5 text-[12px] outline-none focus:border-accent/60"
                    />
                    <button
                      type="button"
                      disabled={!steerInput.trim()}
                      onClick={() => {
                        if (steerInput.trim()) {
                          onSteer(steerInput);
                          setSteerInput("");
                        }
                      }}
                      className="rounded-lg border border-edge px-2.5 py-1.5 text-[11px] font-medium text-ink-2 transition-colors hover:bg-surface-2 disabled:opacity-40"
                    >
                      注入
                    </button>
                  </div>
                )}

                {/* 错误提示 */}
                {activeTask.error && (
                  <div className="rounded-xl bg-danger/10 px-3 py-2 text-[12px] text-danger">
                    {activeTask.error}
                  </div>
                )}

                {/* 交付产物列表 + 带回对话继续迭代 */}
                {activeTask.artifacts.length > 0 && (
                  <div className="space-y-1.5">
                    <div className="text-[11px] font-medium text-ink-3">
                      已交付产物（{activeTask.artifacts.length}）
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {activeTask.artifacts.slice(0, 8).map((art) => (
                        <button
                          key={art.path}
                          type="button"
                          onClick={() => onOpenFile(art.path)}
                          title={`预览 ${art.path}`}
                          className="inline-flex max-w-full items-center gap-1 rounded-lg bg-accent-tint px-2 py-1 font-mono text-[11px] text-accent-hover transition-colors hover:brightness-95 dark:text-accent"
                        >
                          <span aria-hidden>📄</span>
                          <span className="max-w-[14rem] truncate">{art.rel_path || art.name}</span>
                        </button>
                      ))}
                    </div>
                  </div>
                )}

                <div className="flex flex-wrap items-center gap-2 pt-0.5 text-[11px]">
                  {isCompleteStatus(effectiveStatus) && (
                    <button
                      type="button"
                      onClick={() => onBringToChat(activeTask)}
                      className="rounded-lg bg-accent-solid px-2.5 py-1 font-medium text-on-accent transition-colors hover:bg-accent-solid-hover"
                    >
                      把成果带入对话继续优化
                    </button>
                  )}
                  <Link
                    to="/tasks"
                    onClick={() => {
                      if (!isLiveBound) onObserve(activeTask.id);
                    }}
                    className="ml-auto text-ink-3 transition-colors hover:text-accent"
                  >
                    打开完整任务面板 →
                  </Link>
                </div>
              </>
            )}
          </div>
        )}
      </div>

      <ConfirmDialog
        open={confirmStopOpen}
        title="停止这个后台任务？"
        description={
          <>
            停止后将中断「{headerTitle}」的当前执行，已产生的中间结果可能不完整；
            之后可在任务中心重新运行。
          </>
        }
        confirmLabel="停止任务"
        cancelLabel="继续执行"
        danger
        onConfirm={() => {
          setConfirmStopOpen(false);
          onStop();
        }}
        onCancel={() => setConfirmStopOpen(false)}
      />
    </div>
  );
}
