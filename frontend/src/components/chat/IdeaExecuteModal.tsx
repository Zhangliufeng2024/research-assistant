/* Idea 一键落地确认框：从当前对话自动提炼标题、可执行指令与推荐工作流，
 * 允许用户微调后直接启动后台执行并把进度/产物带回当前对话流。 */
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { useEscapeStack } from "@/hooks/useEscapeStack";
import type { AttachmentRef, IdeaBrief, IdeaHandoffMode, IdeaWorkflowId } from "@/lib/types";

type ModalWorkflowId = IdeaWorkflowId | "rebuttal";

const PRIMARY_INTENTS: Array<{
  intentId: "quick" | "deep" | "paper" | "rebuttal";
  title: string;
  subtitle: string;
  options: Array<{
    id: ModalWorkflowId;
    label: string;
    desc: string;
  }>;
}> = [
  {
    intentId: "quick",
    title: "快速直出",
    subtitle: "单 Agent 快速交付",
    options: [
      {
        id: "single",
        label: "快速直出",
        desc: "单 Agent 动手生成代码、分析或文档，最快落地",
      },
    ],
  },
  {
    intentId: "deep",
    title: "深度调研与分析",
    subtitle: "多阶段证据梳理或数据算图",
    options: [
      {
        id: "research_sprint",
        label: "研究冲刺",
        desc: "问题拆解 → 文献证据汇总 → 行动方案（3 阶段）",
      },
      {
        id: "data_analysis",
        label: "数据分析",
        desc: "统计方法规划 → 脚本算图执行 → 结果解读",
      },
    ],
  },
  {
    intentId: "paper",
    title: "完整论文成稿",
    subtitle: "多阶段协作与引用门禁",
    options: [
      {
        id: "paper",
        label: "论文流水线",
        desc: "规划 → 并行调研与制图 → 组装 → 引用门禁定稿",
      },
    ],
  },
  {
    intentId: "rebuttal",
    title: "期刊返修 / 审稿回复",
    subtitle: "逐条回应审稿意见与定稿",
    options: [
      {
        id: "rebuttal",
        label: "期刊返修 / 审稿回复",
        desc: "拆解审稿意见 → 补实验与证据核对 → 生成 Response Letter",
      },
    ],
  },
];

const ADVANCED_OPTION: {
  id: ModalWorkflowId;
  label: string;
  desc: string;
} = {
  id: "dynamic",
  label: "动态编排",
  desc: "由协调 Agent 在运行时自主编写多 Agent 并行/流水线脚本",
};

interface DraftMsg {
  role: "user" | "assistant";
  content: string;
}

function buildLocalFallbackBrief(
  draftMessages: DraftMsg[],
  focusText: string,
  attachments: AttachmentRef[],
): Omit<IdeaBrief, "workflow_id"> & { workflow_id: ModalWorkflowId } {
  const userMsgs = draftMessages.filter((m) => m.role === "user").map((m) => m.content.trim()).filter(Boolean);
  const assistantMsgs = draftMessages.filter((m) => m.role === "assistant").map((m) => m.content.trim()).filter(Boolean);
  const rawTitle = userMsgs[userMsgs.length - 1] || focusText || "对话想法落地";
  const title = rawTitle.split("\n")[0]!.trim().slice(0, 36) || "对话想法落地";

  const parts: string[] = [];
  if (focusText.trim()) {
    parts.push(`核心落地方向：\n${focusText.trim().slice(0, 1200)}`);
  } else if (userMsgs.length > 0) {
    parts.push(`任务目标：\n${userMsgs[userMsgs.length - 1]!.slice(0, 800)}`);
    if (assistantMsgs.length > 0) {
      parts.push(`参考对话结论：\n${assistantMsgs[assistantMsgs.length - 1]!.slice(0, 800)}`);
    }
  }
  const combined = `${title}\n${focusText}\n${userMsgs.slice(-3).join("\n")}`.toLowerCase();
  let workflow_id: ModalWorkflowId = "single";
  let reason = "适合快速把讨论想法产成可交付结果";
  if (/返修|审稿|rebuttal|response letter|reviewer|revision/.test(combined)) {
    workflow_id = "rebuttal";
    reason = "适合逐条回应审稿意见、核对补充实验并生成回复信";
  } else if (/论文|投稿|imrad|manuscript|paper|综述|期刊/.test(combined)) {
    workflow_id = "paper";
    reason = "适合需要文献核验与门禁的完整成稿流程";
  } else if (attachments.length > 0 || /\.csv|\.xlsx|数据|统计|图表|画图|回归|plot|chart/.test(combined)) {
    workflow_id = "data_analysis";
    reason = "适合先规划指标与绘图，再执行并解读";
  } else if (/调研|研究问题|假设|文献|对比|可行性/.test(combined)) {
    workflow_id = "research_sprint";
    reason = "适合拆解子问题并汇总多角度证据";
  }
  return {
    title,
    goal: parts.join("\n\n") || "把本轮讨论的思路整理并生成可交付产物。",
    workflow_id,
    reason,
    attachments,
  };
}

export function IdeaExecuteModal({
  open,
  sessionId,
  focusText = "",
  draftMessages,
  pendingAttachments,
  taskBusy,
  onClose,
  onLaunch,
}: {
  open: boolean;
  sessionId: string | null;
  focusText?: string;
  draftMessages: DraftMsg[];
  pendingAttachments: AttachmentRef[];
  taskBusy: boolean;
  onClose: () => void;
  onLaunch: (spec: {
    title: string;
    goal: string;
    workflowId: IdeaWorkflowId;
    includeContext: boolean;
    handoffMode: IdeaHandoffMode;
    attachments: AttachmentRef[];
  }) => Promise<boolean | void>;
}) {
  const [title, setTitle] = useState("");
  const [goal, setGoal] = useState("");
  const [workflowId, setWorkflowId] = useState<ModalWorkflowId>("single");
  const [recommendedId, setRecommendedId] = useState<ModalWorkflowId>("single");
  const [reason, setReason] = useState("");
  const [attachments, setAttachments] = useState<AttachmentRef[]>([]);
  const [sessionArtifacts, setSessionArtifacts] = useState<AttachmentRef[]>([]);
  const [usedLlm, setUsedLlm] = useState<boolean | null>(null);
  const [handoffMode, setHandoffMode] = useState<IdeaHandoffMode>("summary");
  const [planDetected, setPlanDetected] = useState(false);
  const [messageCount, setMessageCount] = useState(0);
  const [requestedMode, setRequestedMode] = useState<"auto" | "plan" | "summary">("auto");
  const [includeContext, setIncludeContext] = useState(true);
  const [extracting, setExtracting] = useState(false);
  const [launching, setLaunching] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const userEditedRef = useRef(false);

  useEscapeStack(open, () => {
    if (!launching) onClose();
  });

  useEffect(() => {
    if (!open) {
      setRequestedMode("auto");
    }
  }, [open]);

  useEffect(() => {
    if (!open) return;
    userEditedRef.current = false;
    if (requestedMode === "auto") {
      const local = buildLocalFallbackBrief(draftMessages, focusText, pendingAttachments);
      setTitle(local.title);
      setGoal(local.goal);
      setWorkflowId(local.workflow_id);
      setRecommendedId(local.workflow_id);
      setReason(local.reason);
      setAttachments(local.attachments);
      setSessionArtifacts([]);
      setUsedLlm(null);
      setHandoffMode("summary");
      setPlanDetected(false);
      setMessageCount(draftMessages.length);
      setIncludeContext(true);
      setAdvancedOpen(local.workflow_id === "dynamic");
    }

    if (!sessionId) {
      setExtracting(false);
      return;
    }

    let cancelled = false;
    setExtracting(true);
    api
      .post<IdeaBrief & { ok?: boolean }>(
        `/api/chat/sessions/${encodeURIComponent(sessionId)}/brief`,
        {
          ...(focusText ? { focus_text: focusText } : {}),
          mode: requestedMode,
        },
        30_000,
      )
      .then((res) => {
        if (cancelled) return;
        if (!userEditedRef.current) {
          if (res.title) setTitle(res.title);
          if (res.goal) setGoal(res.goal);
          if (res.workflow_id) {
            setWorkflowId(res.workflow_id);
            if (res.workflow_id === "dynamic") setAdvancedOpen(true);
          }
        }
        if (res.workflow_id) setRecommendedId(res.workflow_id);
        if (res.reason) setReason(res.reason);
        if (typeof res.used_llm === "boolean") setUsedLlm(res.used_llm);
        if (res.handoff_mode === "plan" || res.handoff_mode === "summary") {
          setHandoffMode(res.handoff_mode);
        }
        if (typeof res.plan_detected === "boolean") setPlanDetected(res.plan_detected);
        if (typeof res.message_count === "number") setMessageCount(res.message_count);
        if (Array.isArray(res.session_artifacts)) setSessionArtifacts(res.session_artifacts);
        if (Array.isArray(res.attachments)) {
          const merged = [...res.attachments];
          for (const p of pendingAttachments) {
            if (!merged.some((x) => x.path === p.path)) merged.push(p);
          }
          setAttachments(merged);
        }
      })
      .catch(() => {
        /* 已用本地兜底简报填好，静默降级即可，不打断用户编辑启动 */
      })
      .finally(() => {
        if (!cancelled) setExtracting(false);
      });

    return () => {
      cancelled = true;
    };
    // 仅在弹窗打开瞬间或用户显式切换模式时提炼
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, sessionId, focusText, requestedMode]);

  if (!open) return null;

  const submit = async () => {
    const cleanGoal = goal.trim();
    if (!cleanGoal || launching) return;
    setLaunching(true);
    try {
      const ok = await onLaunch({
        title: title.trim() || "对话想法落地",
        goal: cleanGoal,
        workflowId: workflowId as IdeaWorkflowId,
        includeContext,
        handoffMode,
        attachments,
      });
      if (ok !== false) onClose();
    } finally {
      setLaunching(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/35 p-4 backdrop-blur-[1px]"
      onMouseDown={() => !launching && onClose()}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="一键落地执行"
        className="w-full max-w-2xl overflow-hidden rounded-2xl border border-edge bg-surface shadow-2xl"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3 border-b border-edge px-6 py-4">
          <div>
            <div className="flex items-center gap-2">
              <span className="text-base" aria-hidden>⚡</span>
              <h2 className="text-[15px] font-semibold tracking-tight">把想法变成可执行任务</h2>
              {extracting ? (
                <span className="inline-flex items-center gap-1.5 rounded-full bg-accent-tint px-2 py-0.5 text-[11px] text-accent-hover dark:text-accent">
                  <span className="h-2.5 w-2.5 animate-spin rounded-full border-[1.5px] border-current border-t-transparent" />
                  正在提炼对话要点…
                </span>
              ) : (handoffMode === "plan" || usedLlm !== null) && (
                <span
                  data-testid="brief-source-badge"
                  className={`inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-medium ${
                    handoffMode === "plan" || usedLlm
                      ? "bg-accent-tint text-accent-hover dark:text-accent"
                      : "bg-surface-2 text-ink-3"
                  }`}
                >
                  {handoffMode === "plan"
                    ? "已继承对话计划（锁定执行）"
                    : usedLlm
                      ? "AI 智能提炼"
                      : "本地规则提炼"}
                </span>
              )}
            </div>
            <p className="mt-0.5 text-[12px] text-ink-3">
              确认或微调方案后启动后台执行，进度与产出将直接回流到当前对话。
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={launching}
            aria-label="关闭"
            className="rounded-lg p-1.5 text-ink-3 transition-colors hover:bg-surface-2 hover:text-ink disabled:opacity-40"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75"
              strokeLinecap="round" className="h-4 w-4" aria-hidden>
              <path d="M18 6 6 18M6 6l12 12" />
            </svg>
          </button>
        </div>

        <div className="max-h-[75vh] space-y-4 overflow-y-auto px-6 py-5">
          <label className="block">
            <span className="mb-1.5 block text-[12px] font-medium text-ink-2">任务名称</span>
            <input
              value={title}
              onChange={(e) => {
                userEditedRef.current = true;
                setTitle(e.target.value);
              }}
              placeholder="简短概括这次要落地的目标…"
              className="w-full rounded-xl border border-edge bg-canvas px-3 py-2 text-[14px] outline-none transition-colors placeholder:text-ink-3 focus:border-accent/60"
            />
          </label>

          <div>
            <div className="mb-1.5 flex items-center justify-between gap-2">
              <span className="text-[12px] font-medium text-ink-2">执行方案（可直接编辑）</span>
              {sessionId && (planDetected || handoffMode === "plan") && (
                <button
                  type="button"
                  data-testid="toggle-handoff-mode"
                  disabled={extracting || launching}
                  onClick={() =>
                    setRequestedMode(handoffMode === "plan" ? "summary" : "plan")
                  }
                  className="rounded-lg border border-edge bg-canvas px-2 py-0.5 text-[11px] font-medium text-accent transition-colors hover:border-accent/40 hover:bg-accent-tint/50 disabled:opacity-50"
                >
                  {handoffMode === "plan" ? "切换为全量对话提炼" : "恢复继承对话计划"}
                </button>
              )}
            </div>
            <textarea
              aria-label="执行方案（可直接编辑）"
              value={goal}
              onChange={(e) => {
                userEditedRef.current = true;
                setGoal(e.target.value);
              }}
              rows={8}
              placeholder="描述要完成的具体目标、方法、约束与期望产出文件…"
              className="w-full resize-y rounded-xl border border-edge bg-canvas px-3 py-2.5 text-[13px] leading-6 outline-none transition-colors placeholder:text-ink-3 focus:border-accent/60"
            />
          </div>

          <div>
            <div className="mb-2 flex items-center justify-between gap-2">
              <span className="text-[12px] font-medium text-ink-2">选择研究意图与执行方式</span>
              {reason && (
                <span className="truncate text-[11px] text-ink-3">推荐理由：{reason}</span>
              )}
            </div>
            <div className="grid gap-2.5 sm:grid-cols-2" data-testid="primary-intent-groups">
              {PRIMARY_INTENTS.map((group) => {
                if (group.options.length === 1) {
                  const opt = group.options[0]!;
                  const selected = workflowId === opt.id;
                  const isRec = recommendedId === opt.id;
                  return (
                    <button
                      key={group.intentId}
                      type="button"
                      data-workflow-id={opt.id}
                      onClick={() => {
                        userEditedRef.current = true;
                        setWorkflowId(opt.id);
                      }}
                      aria-pressed={selected}
                      className={`flex flex-col justify-between rounded-2xl border p-3 text-left transition-all ${
                        selected
                          ? "border-accent bg-accent-tint/50 ring-1 ring-accent/30"
                          : "border-edge bg-canvas hover:border-accent/40 hover:bg-surface-2/60"
                      }`}
                    >
                      <div>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span
                            className={`text-[13px] font-semibold ${
                              selected ? "text-accent-hover dark:text-accent" : "text-ink"
                            }`}
                          >
                            {group.title}
                          </span>
                          {isRec && (
                            <span className="rounded-md bg-accent-tint px-1.5 py-0.5 text-[11px] font-medium text-accent-hover dark:text-accent">
                              推荐
                            </span>
                          )}
                        </div>
                        <div className="mt-0.5 text-[11px] text-ink-3">{group.subtitle}</div>
                        <p className="mt-2 text-[12px] leading-4 text-ink-3">{opt.desc}</p>
                      </div>
                      {opt.label !== group.title && (
                        <span className="mt-2 inline-block self-start rounded-md bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-2">
                          {opt.label}
                        </span>
                      )}
                    </button>
                  );
                }

                const groupSelected = group.options.some((o) => o.id === workflowId);
                const groupRecommended = group.options.some((o) => o.id === recommendedId);
                return (
                  <div
                    key={group.intentId}
                    data-intent-group={group.intentId}
                    className={`flex flex-col rounded-2xl border p-3 transition-all ${
                      groupSelected
                        ? "border-accent bg-accent-tint/30 ring-1 ring-accent/25"
                        : "border-edge bg-canvas"
                    }`}
                  >
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span
                        className={`text-[13px] font-semibold ${
                          groupSelected ? "text-accent-hover dark:text-accent" : "text-ink"
                        }`}
                      >
                        {group.title}
                      </span>
                      {groupRecommended && (
                        <span className="rounded-md bg-accent-tint px-1.5 py-0.5 text-[11px] font-medium text-accent-hover dark:text-accent">
                          推荐
                        </span>
                      )}
                    </div>
                    <div className="mt-0.5 text-[11px] text-ink-3">{group.subtitle}</div>
                    <div className="mt-2 flex flex-1 flex-col gap-1.5">
                      {group.options.map((opt) => {
                        const selected = workflowId === opt.id;
                        const isRec = recommendedId === opt.id;
                        return (
                          <button
                            key={opt.id}
                            type="button"
                            data-workflow-id={opt.id}
                            onClick={() => {
                              userEditedRef.current = true;
                              setWorkflowId(opt.id);
                            }}
                            aria-pressed={selected}
                            className={`rounded-xl border px-2.5 py-2 text-left transition-all ${
                              selected
                                ? "border-accent bg-accent-tint/60 shadow-xs"
                                : "border-edge/80 bg-surface hover:border-accent/40 hover:bg-surface-2/60"
                            }`}
                          >
                            <div className="flex items-center gap-1.5">
                              <span
                                className={`text-[12px] font-semibold ${
                                  selected ? "text-accent-hover dark:text-accent" : "text-ink"
                                }`}
                              >
                                {opt.label}
                              </span>
                              {isRec && (
                                <span className="rounded bg-accent-tint px-1 py-0.5 text-[10px] font-medium text-accent-hover dark:text-accent">
                                  推荐
                                </span>
                              )}
                            </div>
                            <p className="mt-0.5 text-[11px] leading-4 text-ink-3">{opt.desc}</p>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                );
              })}
            </div>

            <div className="mt-2.5 rounded-xl border border-edge/80 bg-canvas/70 px-3 py-2">
              <button
                type="button"
                aria-expanded={advancedOpen}
                onClick={() => setAdvancedOpen((prev) => !prev)}
                className="flex w-full items-center justify-between gap-2 text-left text-[12px] font-medium text-ink-2 transition-colors hover:text-ink"
              >
                <span className="flex items-center gap-2">
                  <span>高级编排</span>
                  <span className="text-[11px] font-normal text-ink-3">
                    自定义多 Agent 动态脚本
                  </span>
                  {workflowId === ADVANCED_OPTION.id && (
                    <span className="rounded-md bg-accent-tint px-1.5 py-0.5 text-[10px] font-medium text-accent-hover dark:text-accent">
                      已选
                    </span>
                  )}
                  {recommendedId === ADVANCED_OPTION.id && (
                    <span className="rounded-md bg-accent-tint px-1.5 py-0.5 text-[10px] font-medium text-accent-hover dark:text-accent">
                      推荐
                    </span>
                  )}
                </span>
                <span className="text-[11px] text-ink-3">{advancedOpen ? "收起" : "展开"}</span>
              </button>
              {advancedOpen && (
                <div className="mt-2 border-t border-edge/60 pt-2">
                  <button
                    type="button"
                    data-workflow-id={ADVANCED_OPTION.id}
                    onClick={() => {
                      userEditedRef.current = true;
                      setWorkflowId(ADVANCED_OPTION.id);
                    }}
                    aria-pressed={workflowId === ADVANCED_OPTION.id}
                    className={`w-full rounded-xl border px-3 py-2 text-left transition-all ${
                      workflowId === ADVANCED_OPTION.id
                        ? "border-accent bg-accent-tint/50 ring-1 ring-accent/30"
                        : "border-edge bg-surface hover:border-accent/40 hover:bg-surface-2/60"
                    }`}
                  >
                    <div className="flex items-center gap-2">
                      <span
                        className={`text-[12px] font-semibold ${
                          workflowId === ADVANCED_OPTION.id
                            ? "text-accent-hover dark:text-accent"
                            : "text-ink"
                        }`}
                      >
                        {ADVANCED_OPTION.label}
                      </span>
                      {recommendedId === ADVANCED_OPTION.id && (
                        <span className="rounded-md bg-accent-tint px-1.5 py-0.5 text-[10px] font-medium text-accent-hover dark:text-accent">
                          推荐
                        </span>
                      )}
                    </div>
                    <p className="mt-0.5 text-[11px] leading-4 text-ink-3">{ADVANCED_OPTION.desc}</p>
                  </button>
                </div>
              )}
            </div>
          </div>

          <div className="space-y-2 rounded-xl bg-surface-2/60 px-3.5 py-2.5 text-[12px] text-ink-2">
            <div className="flex flex-wrap items-center gap-4">
              <label className="flex cursor-pointer items-center gap-2 select-none">
                <input
                  type="checkbox"
                  checked={includeContext}
                  onChange={(e) => setIncludeContext(e.target.checked)}
                  className="accent-[var(--ra-accent)]"
                />
                带入本会话完整对话记录与产物（零截断，按需查阅）
                {messageCount > 0 && (
                  <span className="rounded-md bg-surface px-1.5 py-px text-[11px] text-ink-3">
                    共 {messageCount} 条记录
                  </span>
                )}
              </label>
              {taskBusy && (
                <span className="ml-auto text-[11px] text-warn">
                  当前已有实时任务在执行，本次将安全排入后台队列
                </span>
              )}
            </div>
            {(attachments.length > 0 || sessionArtifacts.length > 0) && (
              <div className="flex flex-wrap items-center gap-1.5 border-t border-edge/50 pt-2 text-[11px]">
                <span className="text-ink-3">
                  将自动继承 {attachments.length + sessionArtifacts.length} 个会话文件：
                </span>
                {[...attachments, ...sessionArtifacts].map((att) => (
                  <span
                    key={att.path || att.name}
                    title={att.path}
                    className="inline-flex items-center gap-1 rounded-md border border-edge bg-surface px-2 py-0.5 font-mono text-[11px] text-ink-2"
                  >
                    {att.name}
                    {typeof att.size === "number" && att.size > 0 && (
                      <span className="text-ink-3">
                        ({att.size >= 1024 * 1024 ? `${(att.size / 1024 / 1024).toFixed(1)}MB` : `${Math.max(1, Math.round(att.size / 1024))}KB`})
                      </span>
                    )}
                  </span>
                ))}
              </div>
            )}
          </div>
        </div>

        <div className="flex items-center justify-end gap-2.5 border-t border-edge bg-canvas/50 px-6 py-3.5">
          <button
            type="button"
            onClick={onClose}
            disabled={launching}
            className="rounded-xl border border-edge bg-surface px-4 py-2 text-[13px] font-medium text-ink-2 transition-colors hover:bg-surface-2 disabled:opacity-40"
          >
            继续聊聊
          </button>
          <button
            type="button"
            onClick={() => void submit()}
            disabled={!goal.trim() || launching}
            className="rounded-xl bg-accent-solid px-5 py-2 text-[13px] font-semibold text-on-accent transition-colors hover:bg-accent-solid-hover disabled:opacity-50"
          >
            {launching
              ? "正在启动…"
              : taskBusy
                ? "加入后台队列"
                : "立即启动执行"}
          </button>
        </div>
      </div>
    </div>
  );
}
