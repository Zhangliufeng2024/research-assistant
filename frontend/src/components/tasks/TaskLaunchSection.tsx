import { useRef, useState } from "react";
import { PermissionModePicker } from "@/components/PermissionModePicker";
import { SourceSessionLink } from "@/components/tasks/taskPieces";
import { RUN_BADGE, runNameFromOutputDir, type StatusFilter } from "@/components/tasks/tasksViewModel";
import { useEscapeStack } from "@/hooks/useEscapeStack";
import { formatRelative, sessionTitle } from "@/lib/format";
import type { PermissionMode } from "@/lib/permissionMode";
import { isCompleteStatus, RUN_STATUS_LABEL } from "@/lib/protocolTask";
import { gateReason, type TaskGateCtx } from "@/lib/taskGate";
import type { DurableTask, RunSummary, WorkflowSummary } from "@/stores/taskStore";

interface TaskModeOption {
  id: string;
  label: string;
  hint: string;
}

const TASK_MODE_META: Record<string, { label: string; hint: string }> = {
  paper: {
    label: "论文流水线",
    hint: "研究生综述/期刊初稿 · 多阶段并行检索制图与门禁定稿",
  },
  quick_zh_paper: {
    label: "工程/职称论文一键快写",
    hint: "工程师职称论文 · 规范快搜直出 GB/T 7714 Word",
  },
  research_sprint: {
    label: "深度调研",
    hint: "选题论证与多角度文献证据包",
  },
  data_analysis: {
    label: "数据分析",
    hint: "统计检验与出版级图表脚本",
  },
  rebuttal: {
    label: "审稿返修",
    hint: "逐条回应审稿意见与回复信",
  },
  single: {
    label: "单代理快跑",
    hint: "单 Agent 快速执行轻量任务",
  },
};

export interface TaskLaunchSectionProps {
  composerOpen: boolean;
  onToggleComposer: () => void;
  listFilter: string;
  onListFilterChange: (value: string) => void;
  statusFilter: StatusFilter;
  onStatusFilterChange: (value: StatusFilter) => void;
  query: string;
  onQueryChange: (value: string) => void;
  multiAgent: boolean;
  onMultiAgentChange: (value: boolean) => void;
  workflowId: string;
  onWorkflowIdChange: (value: string) => void;
  workflows: WorkflowSummary[];
  workflowsLoading: boolean;
  maxCost: string;
  onMaxCostChange: (value: string) => void;
  permissionMode?: PermissionMode;
  onPermissionModeChange?: (mode: PermissionMode) => void;
  dataFiles?: string[];
  onAddDataFile?: (path: string) => void;
  onRemoveDataFile?: (path: string) => void;
  onUploadDataFiles?: (files: File[]) => void;
  uploadingFiles?: boolean;
  running: boolean;
  notice: string;
  onLaunch: () => void;
  runs: RunSummary[];
  runsLoading: boolean;
  durableTasks: DurableTask[];
  bgRunning: DurableTask[];
  recoverable: DurableTask[];
  filteredRuns: RunSummary[];
  effectiveTaskId: string | null;
  effectiveRunName: string | null;
  gateCtx: TaskGateCtx;
  onSelectDurableTask: (task: DurableTask) => void;
  onSelectRun: (run: RunSummary) => void;
  onObserveTask: (taskId: string) => void;
  onRestartTask: (task: DurableTask) => void;
  onDeleteTask?: (task: DurableTask) => void;
  onDeleteRun?: (run: RunSummary) => void;
  onCollapseList?: () => void;
  renderComposer?: boolean;
}

export interface TaskComposerModalProps {
  open: boolean;
  onClose: () => void;
  query: string;
  onQueryChange: (value: string) => void;
  multiAgent: boolean;
  onMultiAgentChange: (value: boolean) => void;
  workflowId: string;
  onWorkflowIdChange: (value: string) => void;
  workflows: WorkflowSummary[];
  workflowsLoading: boolean;
  maxCost: string;
  onMaxCostChange: (value: string) => void;
  permissionMode?: PermissionMode;
  onPermissionModeChange?: (mode: PermissionMode) => void;
  dataFiles?: string[];
  onAddDataFile?: (path: string) => void;
  onRemoveDataFile?: (path: string) => void;
  onUploadDataFiles?: (files: File[]) => void;
  uploadingFiles?: boolean;
  running: boolean;
  notice: string;
  onLaunch: () => void;
}

export function TaskComposerModal({
  open,
  onClose,
  query,
  onQueryChange,
  multiAgent,
  onMultiAgentChange,
  workflowId,
  onWorkflowIdChange,
  workflows,
  workflowsLoading,
  maxCost,
  onMaxCostChange,
  permissionMode,
  onPermissionModeChange,
  dataFiles = [],
  onAddDataFile,
  onRemoveDataFile,
  onUploadDataFiles,
  uploadingFiles = false,
  running,
  notice,
  onLaunch,
}: TaskComposerModalProps) {
  const [filePathInput, setFilePathInput] = useState("");
  const fileInputRef = useRef<HTMLInputElement>(null);

  useEscapeStack(open, onClose);

  if (!open) return null;

  const showAttachments =
    multiAgent &&
    (workflowId === "data_analysis" ||
      workflowId === "rebuttal" ||
      workflowId === "quick_zh_paper");

  const activeMode = multiAgent ? workflowId : "single";
  const baseWorkflows =
    workflows.length > 0
      ? workflows
      : [
          { id: "paper", title: TASK_MODE_META.paper.label, description: "", steps: [] },
          {
            id: "quick_zh_paper",
            title: TASK_MODE_META.quick_zh_paper.label,
            description: "",
            steps: [],
          },
        ];
  const modeOptions: TaskModeOption[] = [
    ...baseWorkflows.map((wf) => {
      const meta = TASK_MODE_META[wf.id];
      return {
        id: wf.id,
        label: meta?.label ?? wf.title,
        hint: meta?.hint ?? wf.description ?? "",
      };
    }),
    {
      id: "single",
      label: TASK_MODE_META.single.label,
      hint: TASK_MODE_META.single.hint,
    },
  ];
  const activeModeOption = modeOptions.find((m) => m.id === activeMode) ?? modeOptions[0];

  function submitFilePath() {
    const trimmed = filePathInput.trim();
    if (!trimmed || !onAddDataFile) return;
    onAddDataFile(trimmed);
    setFilePathInput("");
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/35 p-4"
      onMouseDown={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="新建任务"
        onMouseDown={(e) => e.stopPropagation()}
        className="flex max-h-[88vh] w-full max-w-xl flex-col overflow-hidden rounded-2xl border border-edge bg-surface shadow-2xl"
      >
        <div className="flex shrink-0 items-center justify-between border-b border-edge px-5 py-3.5">
          <div>
            <h3 className="text-[15px] font-semibold text-ink">新建研究任务</h3>
            <p className="mt-0.5 text-[12px] text-ink-3">
              选择执行模式、输入研究主题与可选附件后立即启动。
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭新建任务弹窗"
            className="rounded-lg p-1.5 text-ink-3 transition-colors hover:bg-surface-2 hover:text-ink"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" className="h-4 w-4" aria-hidden>
              <path d="M18 6 6 18M6 6l12 12" />
            </svg>
          </button>
        </div>

        <div className="min-h-0 flex-1 space-y-3.5 overflow-y-auto px-5 py-4">
          <div>
            <label className="mb-1.5 block text-[12px] font-medium text-ink-2">
              研究主题 / 执行目标
            </label>
            <textarea
              value={query}
              onChange={(e) => onQueryChange(e.target.value)}
              placeholder="研究主题 / 执行目标…"
              rows={4}
              disabled={running}
              className="w-full resize-y rounded-xl border border-edge bg-canvas px-3 py-2 text-[13px] leading-6 outline-none transition-colors placeholder:text-ink-3 focus:border-accent/60 disabled:opacity-60"
            />
          </div>

          <div>
            <div className="mb-1.5 flex items-center justify-between text-[12px] font-medium text-ink-2">
              <span>执行模式</span>
              {workflowsLoading && <span className="text-ink-3">加载中…</span>}
            </div>
            <div
              role="group"
              aria-label="选择任务模式"
              className="grid grid-cols-2 gap-2 sm:grid-cols-3"
            >
              {modeOptions.map((mode) => {
                const pressed = activeMode === mode.id;
                return (
                  <button
                    key={mode.id}
                    type="button"
                    data-mode-id={mode.id}
                    aria-pressed={pressed}
                    disabled={running || (mode.id !== "single" && workflowsLoading)}
                    onClick={() => {
                      if (mode.id === "single") {
                        onMultiAgentChange(false);
                      } else {
                        if (!multiAgent) onMultiAgentChange(true);
                        onWorkflowIdChange(mode.id);
                      }
                    }}
                    className={`rounded-xl border px-3 py-2 text-left text-[12px] font-medium transition-colors disabled:opacity-60 ${
                      pressed
                        ? "border-accent bg-accent-tint/60 text-accent-hover dark:text-accent"
                        : "border-edge bg-canvas text-ink-2 hover:border-accent/40 hover:text-ink"
                    }`}
                  >
                    <span className="block truncate">{mode.label}</span>
                  </button>
                );
              })}
            </div>
            {activeModeOption?.hint && (
              <p className="mt-1.5 text-[11.5px] leading-snug text-ink-3">{activeModeOption.hint}</p>
            )}
          </div>

          {showAttachments && (onAddDataFile || onUploadDataFiles) && (
            <div className="space-y-2 rounded-xl border border-edge/80 bg-canvas/60 p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[12px] font-medium text-ink-2">
                  {workflowId === "rebuttal"
                    ? "原稿与审稿意见文件（可选）"
                    : workflowId === "quick_zh_paper"
                      ? "工程资料与检测数据（可选）"
                      : "数据文件（可选）"}
                </span>
                {onUploadDataFiles && (
                  <>
                    <input
                      ref={fileInputRef}
                      type="file"
                      multiple
                      aria-label="上传任务附件"
                      className="hidden"
                      onChange={(e) => {
                        const list = e.target.files ? Array.from(e.target.files) : [];
                        if (list.length > 0) onUploadDataFiles(list);
                        e.target.value = "";
                      }}
                    />
                    <button
                      type="button"
                      disabled={running || uploadingFiles}
                      onClick={() => fileInputRef.current?.click()}
                      className="rounded-lg border border-edge bg-surface px-2.5 py-1 text-[12px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent disabled:opacity-50"
                    >
                      {uploadingFiles ? "上传中…" : "上传文件"}
                    </button>
                  </>
                )}
              </div>
              {onAddDataFile && (
                <div className="flex items-center gap-2">
                  <input
                    value={filePathInput}
                    onChange={(e) => setFilePathInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        submitFilePath();
                      }
                    }}
                    placeholder={
                      workflowId === "rebuttal"
                        ? "工作区路径，如 manuscript.pdf、reviews.md"
                        : workflowId === "quick_zh_paper"
                          ? "工作区路径，如 施工方案.pdf、检测数据.xlsx"
                          : "工作区路径，如 data/results.csv"
                    }
                    aria-label="附件文件路径"
                    disabled={running}
                    className="min-w-0 flex-1 rounded-lg border border-edge bg-surface px-2.5 py-1.5 font-mono text-[12px] outline-none placeholder:font-sans placeholder:text-ink-3 focus:border-accent/60 disabled:opacity-60"
                  />
                  <button
                    type="button"
                    disabled={running || !filePathInput.trim()}
                    onClick={submitFilePath}
                    className="shrink-0 rounded-lg border border-edge bg-surface px-3 py-1.5 text-[12px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent disabled:opacity-45"
                  >
                    添加
                  </button>
                </div>
              )}
              {dataFiles.length > 0 && (
                <div className="flex flex-wrap gap-1.5 pt-0.5">
                  {dataFiles.map((filePath) => (
                    <span
                      key={filePath}
                      className="inline-flex max-w-full items-center gap-1 rounded-md border border-accent/25 bg-accent-tint/60 px-2 py-0.5 font-mono text-[11.5px] text-accent-hover dark:text-accent"
                    >
                      <span className="max-w-[16rem] truncate" title={filePath}>
                        {filePath}
                      </span>
                      {onRemoveDataFile && (
                        <button
                          type="button"
                          aria-label={`移除附件 ${filePath}`}
                          onClick={() => onRemoveDataFile(filePath)}
                          className="text-accent/70 hover:text-danger"
                        >
                          ✕
                        </button>
                      )}
                    </span>
                  ))}
                </div>
              )}
            </div>
          )}

          {permissionMode && onPermissionModeChange && (
            <div>
              <label className="mb-1.5 block text-[12px] font-medium text-ink-2">
                执行权限模式
              </label>
              <PermissionModePicker
                value={permissionMode}
                onChange={onPermissionModeChange}
                variant="cards"
                compact
                disabled={running}
              />
            </div>
          )}

          <div>
            <label className="mb-1.5 block text-[12px] font-medium text-ink-2">
              费用上限 USD（可选）
            </label>
            <input
              value={maxCost}
              onChange={(e) => onMaxCostChange(e.target.value)}
              placeholder="费用上限 USD（可选）"
              inputMode="decimal"
              disabled={running}
              className="w-full rounded-xl border border-edge bg-canvas px-3 py-2 font-mono text-[12.5px] outline-none placeholder:font-sans placeholder:text-ink-3 focus:border-accent/60"
            />
          </div>

          {notice && <p className="text-[12px] text-danger">{notice}</p>}
        </div>

        <div className="flex shrink-0 items-center justify-end gap-2.5 border-t border-edge px-5 py-3.5">
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl border border-edge bg-surface px-4 py-2 text-[13px] font-medium text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
          >
            取消
          </button>
          <button
            type="button"
            onClick={onLaunch}
            disabled={running || !query.trim()}
            className="rounded-xl bg-accent-solid px-5 py-2 text-[13px] font-semibold text-on-accent transition-colors hover:bg-accent-solid-hover disabled:opacity-50"
          >
            开始执行
          </button>
        </div>
      </div>
    </div>
  );
}

export function TaskLaunchSection({
  composerOpen,
  onToggleComposer,
  listFilter,
  onListFilterChange,
  statusFilter,
  onStatusFilterChange,
  query,
  onQueryChange,
  multiAgent,
  onMultiAgentChange,
  workflowId,
  onWorkflowIdChange,
  workflows,
  workflowsLoading,
  maxCost,
  onMaxCostChange,
  permissionMode,
  onPermissionModeChange,
  dataFiles = [],
  onAddDataFile,
  onRemoveDataFile,
  onUploadDataFiles,
  uploadingFiles = false,
  running,
  notice,
  onLaunch,
  runs,
  runsLoading,
  durableTasks,
  bgRunning,
  recoverable,
  filteredRuns,
  effectiveTaskId,
  effectiveRunName,
  gateCtx,
  onSelectDurableTask,
  onSelectRun,
  onObserveTask,
  onRestartTask,
  onDeleteTask,
  onDeleteRun,
  onCollapseList,
  renderComposer = true,
}: TaskLaunchSectionProps) {

  const runNameSet = new Set(runs.map((r) => r.name));
  const bgIds = new Set(bgRunning.map((t) => t.id));
  const recIds = new Set(recoverable.map((t) => t.id));
  const qLower = listFilter.trim().toLowerCase();
  const extraDurableTasks = durableTasks.filter((t) => {
    if (bgIds.has(t.id) || recIds.has(t.id)) return false;
    if (["queued", "running", "stopping", "pending"].includes(t.status)) return false;
    const rn = runNameFromOutputDir(t.output_dir);
    if (rn && runNameSet.has(rn)) return false;
    if (qLower && !t.query.toLowerCase().includes(qLower)) return false;
    if (statusFilter === "active") return false;
    if (statusFilter === "done") return isCompleteStatus(t.status);
    if (statusFilter === "failed") return ["failed", "interrupted", "cancelled"].includes(t.status);
    return true;
  });

  return (
    <div className="flex h-full flex-col gap-3 p-3">
      <div className="flex items-center justify-between px-1">
        <h2 className="text-[13px] font-semibold text-ink">运行与队列</h2>
        {onCollapseList && (
          <button
            type="button"
            onClick={onCollapseList}
            aria-label="收起任务列表"
            title="收起任务列表，扩大阅读空间"
            className="hidden rounded-lg p-1.5 text-ink-3 transition-colors hover:bg-surface-2 hover:text-ink lg:inline-flex"
          >
            <svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.75"
              strokeLinecap="round"
              strokeLinejoin="round"
              className="h-4 w-4"
              aria-hidden
            >
              <rect x="3" y="4" width="18" height="16" rx="2" />
              <path d="M9 4v16" />
            </svg>
          </button>
        )}
      </div>

      {/* 通栏主行动按钮：新建任务 */}
      <button
        type="button"
        onClick={onToggleComposer}
        className="flex w-full items-center justify-center gap-1.5 rounded-xl bg-accent-solid px-3 py-2 text-[13px] font-semibold text-on-accent shadow-xs transition-all hover:bg-accent-solid-hover active:scale-[0.98]"
      >
        <span>+ 新建任务</span>
      </button>

      {/* 过滤栏 */}
      <div className="space-y-1.5">
        <input
          value={listFilter}
          onChange={(e) => onListFilterChange(e.target.value)}
          placeholder="搜索任务标题或运行 ID…"
          aria-label="筛选运行列表"
          className="w-full rounded-lg border border-edge bg-canvas px-2.5 py-1.5 text-[12px] outline-none placeholder:text-ink-3 focus:border-accent/60"
        />
        <div className="flex flex-wrap gap-1">
          {(
            [
              ["all", "全部"],
              ["active", "进行中"],
              ["done", "已完成"],
              ["failed", "失败/中断"],
            ] as const
          ).map(([k, label]) => (
            <button
              key={k}
              type="button"
              onClick={() => onStatusFilterChange(k)}
              className={`rounded-md px-2 py-0.5 text-[11px] transition-colors ${
                statusFilter === k
                  ? "bg-accent-tint font-medium text-accent-hover dark:text-accent"
                  : "bg-surface-2/70 text-ink-3 hover:text-ink"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {renderComposer && (
        <TaskComposerModal
          open={composerOpen}
          onClose={onToggleComposer}
          query={query}
          onQueryChange={onQueryChange}
          multiAgent={multiAgent}
          onMultiAgentChange={onMultiAgentChange}
          workflowId={workflowId}
          onWorkflowIdChange={onWorkflowIdChange}
          workflows={workflows}
          workflowsLoading={workflowsLoading}
          maxCost={maxCost}
          onMaxCostChange={onMaxCostChange}
          permissionMode={permissionMode}
          onPermissionModeChange={onPermissionModeChange}
          dataFiles={dataFiles}
          onAddDataFile={onAddDataFile}
          onRemoveDataFile={onRemoveDataFile}
          onUploadDataFiles={onUploadDataFiles}
          uploadingFiles={uploadingFiles}
          running={running}
          notice={notice}
          onLaunch={onLaunch}
        />
      )}

      <div className="min-h-0 flex-1 overflow-y-auto pr-0.5">
        <div className="space-y-3">
          {bgRunning.length > 0 && (
            <div className="space-y-1.5">
              <div className="px-1 text-[11px] font-semibold text-warn">
                进行中 ({bgRunning.length})
              </div>
              {bgRunning.map((t) => {
                const selected = effectiveTaskId === t.id;
                const reason = gateReason(gateCtx, t.id);
                return (
                  <div
                    key={t.id}
                    className={`rounded-xl border px-3 py-2 transition-colors ${
                      selected
                        ? "border-accent bg-accent-tint/40"
                        : "border-warn/40 bg-surface hover:border-accent/40"
                    }`}
                  >
                    {/* 选中任务用独立按钮承载（WAI-ARIA：button 角色不得嵌套可交互后代） */}
                    <button
                      type="button"
                      onClick={() => onSelectDurableTask(t)}
                      aria-pressed={selected}
                      className="block w-full truncate text-left text-[12px] font-medium text-ink"
                    >
                      {t.query}
                    </button>
                    <div className="mt-1 flex items-center gap-1.5 text-[11px] text-ink-3">
                      <span className="rounded bg-warn/10 px-1.5 py-0.5 font-medium text-warn">
                        {RUN_STATUS_LABEL[t.status] || t.status}
                      </span>
                      <span>{formatRelative(t.updated_at)}</span>
                      <SourceSessionLink sessionId={t.source_session_id} />
                      <div className="ml-auto flex items-center gap-1">
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            onObserveTask(t.id);
                          }}
                          disabled={!!reason}
                          className="rounded border border-edge px-1.5 py-0.5 text-[11px] hover:border-accent/50 hover:text-accent disabled:opacity-50"
                        >
                          观察
                        </button>
                        {onDeleteTask && (
                          <button
                            type="button"
                            disabled
                            title="任务正在运行中，请先停止后再删除"
                            aria-label={`删除任务 ${t.query}`}
                            className="cursor-not-allowed rounded border border-edge px-1.5 py-0.5 text-[11px] text-ink-3 opacity-45"
                          >
                            删除
                          </button>
                        )}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          <div className="space-y-1.5">
            <div className="px-1 text-[11px] font-semibold text-ink-2">
              历史任务 ({recoverable.length + extraDurableTasks.length + filteredRuns.length})
            </div>
            {recoverable.slice(0, 6).map((t) => {
              const selected = effectiveTaskId === t.id;
              const reason = gateReason(gateCtx, t.id);
              return (
                <div
                  key={t.id}
                  className={`rounded-xl border px-3 py-2 transition-colors ${
                    selected
                      ? "border-accent bg-accent-tint/40"
                      : "border-edge bg-surface hover:border-accent/35"
                  }`}
                >
                  {/* 同上：外层不再承担 button 角色，选中有独立按钮 */}
                  <button
                    type="button"
                    onClick={() => onSelectDurableTask(t)}
                    aria-pressed={selected}
                    className="block w-full truncate text-left text-[12px] font-medium text-ink"
                  >
                    {t.query}
                  </button>
                  <div className="mt-1 flex items-center gap-1.5 text-[11px] text-ink-3">
                    <span className={`rounded px-1.5 py-0.5 ${RUN_BADGE[t.status] || "bg-surface-2"}`}>
                      {RUN_STATUS_LABEL[t.status] || t.status}
                    </span>
                    <span>{formatRelative(t.updated_at)}</span>
                    <div className="ml-auto flex items-center gap-2">
                      <button
                        type="button"
                        disabled={!!reason}
                        onClick={(e) => {
                          e.stopPropagation();
                          onRestartTask(t);
                        }}
                        className="rounded-md border border-edge px-2 py-1 text-[11.5px] hover:border-accent/50 hover:text-accent disabled:opacity-50"
                      >
                        重跑
                      </button>
                      {onDeleteTask && (
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            onDeleteTask(t);
                          }}
                          aria-label={`删除任务 ${t.query}`}
                          className="rounded-md border border-edge px-2 py-1 text-[11.5px] text-danger transition-colors hover:border-danger/50 hover:bg-danger/5"
                        >
                          删除
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              );
            })}
            {extraDurableTasks.slice(0, 20).map((t) => {
              const selected = effectiveTaskId === t.id;
              return (
                <div
                  key={t.id}
                  className={`rounded-xl border px-3 py-2 transition-colors ${
                    selected
                      ? "border-accent bg-accent-tint/40"
                      : "border-edge bg-surface hover:border-accent/35"
                  }`}
                >
                  <button
                    type="button"
                    onClick={() => onSelectDurableTask(t)}
                    aria-pressed={selected}
                    className="block w-full truncate text-left text-[12px] font-medium text-ink"
                  >
                    {t.query}
                  </button>
                  <div className="mt-1 flex items-center gap-1.5 text-[11px] text-ink-3">
                    <span className={`rounded px-1.5 py-0.5 ${RUN_BADGE[t.status] || "bg-surface-2"}`}>
                      {RUN_STATUS_LABEL[t.status] || t.status}
                    </span>
                    <span>{formatRelative(t.updated_at)}</span>
                    <SourceSessionLink sessionId={t.source_session_id} />
                    {onDeleteTask && (
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          onDeleteTask(t);
                        }}
                        aria-label={`删除任务 ${t.query}`}
                        className="ml-auto rounded-md border border-edge px-2 py-1 text-[11.5px] text-danger transition-colors hover:border-danger/50 hover:bg-danger/5"
                      >
                        删除
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
            {runsLoading && runs.length === 0 && (
              <div aria-hidden className="space-y-2">
                {[0, 1, 2].map((i) => (
                  <div
                    key={i}
                    className="h-14 animate-pulse rounded-xl border border-edge/60 bg-surface"
                  />
                ))}
              </div>
            )}
            {!runsLoading && recoverable.length === 0 && extraDurableTasks.length === 0 && filteredRuns.length === 0 && (
              <div className="px-1 py-4 text-center text-[12px] text-ink-3">暂无历史任务</div>
            )}
            {filteredRuns.slice(0, 30).map((r) => {
              const selected = effectiveRunName === r.name;
              const title = r.paper?.title || sessionTitle(r.query || null, r.name);
              const matchedTask = durableTasks.find(
                (t) => runNameFromOutputDir(t.output_dir) === r.name,
              );
              const isMatchedActive = matchedTask
                ? ["queued", "running", "stopping", "pending"].includes(matchedTask.status)
                : false;
              return (
                <div
                  key={r.name}
                  className={`w-full rounded-xl border px-3 py-2 transition-colors ${
                    selected
                      ? "border-accent/60 bg-accent-tint/40"
                      : "border-edge bg-surface hover:border-accent/30"
                  }`}
                >
                  <button
                    type="button"
                    onClick={() => onSelectRun(r)}
                    aria-pressed={selected}
                    className="block w-full text-left"
                  >
                    <div className="flex items-center gap-2">
                      <span
                        className={`min-w-0 flex-1 truncate text-[13px] font-medium ${
                          selected ? "text-accent-hover dark:text-accent" : "text-ink"
                        }`}
                      >
                        {title}
                      </span>
                      <span
                        className={`shrink-0 rounded-md px-1.5 py-0.5 text-[11px] font-medium ${
                          RUN_BADGE[r.status] || RUN_BADGE.interrupted
                        }`}
                      >
                        {RUN_STATUS_LABEL[r.status] || r.status}
                      </span>
                    </div>
                  </button>
                  <div className="mt-1 flex items-center gap-2 text-[11px] text-ink-3">
                    <span>{formatRelative(r.updated_at)}</span>
                    {r.paper?.figures_count ? <span>· {r.paper.figures_count} 图</span> : null}
                    {r.paper?.word_count ? <span>· {r.paper.word_count.toLocaleString()} 字</span> : null}
                    {matchedTask && onDeleteTask ? (
                      <button
                        type="button"
                        disabled={isMatchedActive}
                        title={isMatchedActive ? "任务正在运行中，请先停止后再删除" : "删除任务"}
                        aria-label={`删除任务 ${title}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          onDeleteTask(matchedTask);
                        }}
                        className="ml-auto shrink-0 rounded-md border border-edge px-2 py-1 text-[11.5px] text-danger transition-colors hover:border-danger/50 hover:bg-danger/5 disabled:cursor-not-allowed disabled:text-ink-3 disabled:opacity-45"
                      >
                        删除
                      </button>
                    ) : (
                      onDeleteRun && (
                        <button
                          type="button"
                          title="删除本地输出目录"
                          aria-label={`删除旧记录 ${title}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            onDeleteRun(r);
                          }}
                          className="ml-auto shrink-0 rounded-md border border-edge px-2 py-1 text-[11.5px] text-danger transition-colors hover:border-danger/50 hover:bg-danger/5"
                        >
                          删除
                        </button>
                      )
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </div>
  );
}
