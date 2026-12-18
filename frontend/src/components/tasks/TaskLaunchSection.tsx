import { useRef, useState } from "react";
import { PermissionModePicker } from "@/components/PermissionModePicker";
import { PreSubmissionCheckPanel } from "@/components/tasks/PreSubmissionCheckPanel";
import { QuickZhPaperWizard } from "@/components/tasks/QuickZhPaperWizard";
import { SourceSessionLink } from "@/components/tasks/taskPieces";
import { RUN_BADGE, runNameFromOutputDir, type StatusFilter } from "@/components/tasks/tasksViewModel";
import { useEscapeStack } from "@/hooks/useEscapeStack";
import { formatRelative, sessionTitle } from "@/lib/format";
import type { PermissionMode } from "@/lib/permissionMode";
import { isCompleteStatus, RUN_STATUS_LABEL } from "@/lib/protocolTask";
import { gateReason, type TaskGateCtx } from "@/lib/taskGate";
import type { WorkspaceProfileId } from "@/lib/types";
import type { DurableTask, RunSummary, WorkflowSummary } from "@/stores/taskStore";
import {
  getAllowedWorkflowIdsForProfile,
  isWorkflowAllowedForProfile,
  useWorkspaceStore,
} from "@/stores/workspaceStore";

interface TaskModeOption {
  id: string;
  label: string;
  hint: string;
}

/** 任务模板下拉框的标准工作流顺序（与后端 workflows/registry.py 的标准工作流一致）。 */
export const STANDARD_WORKFLOW_IDS = [
  "paper",
  "quick_zh_paper",
  "research_sprint",
  "data_analysis",
  "rebuttal",
  "pre_submission_check",
] as const;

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
    hint: "问题界定 → 证据梳理 → 行动方案",
  },
  data_analysis: {
    label: "数据分析",
    hint: "统计检验与出版级图表脚本",
  },
  rebuttal: {
    label: "审稿返修",
    hint: "逐条回应审稿意见与回复信",
  },
  pre_submission_check: {
    label: "投稿前体检",
    hint: "对已有 Word 稿件做引文/结构/数值体检",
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
  workspaceProfile?: WorkspaceProfileId | null;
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
  workspaceProfile?: WorkspaceProfileId | null;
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
  workspaceProfile,
}: TaskComposerModalProps) {
  const [filePathInput, setFilePathInput] = useState("");
  const fileInputRef = useRef<HTMLInputElement>(null);
  const storeProfile = useWorkspaceStore((s) => s.info?.profile);
  const effectiveProfile = workspaceProfile !== undefined ? workspaceProfile : storeProfile;

  useEscapeStack(open, onClose);

  if (!open) return null;

  // pre_submission_check 使用专用体检表单（POST /api/precheck/run），不走通用任务 dispatcher 与通用附件区。
  const precheckActive = multiAgent && workflowId === "pre_submission_check";

  const showAttachments =
    multiAgent &&
    !precheckActive &&
    (workflowId === "data_analysis" ||
      workflowId === "rebuttal" ||
      workflowId === "quick_zh_paper" ||
      workflowId === "paper");

  const activeMode = multiAgent ? workflowId : "single";
  // 模板下拉框按当前工作区学术体系画像过滤与排序；pre_submission_check 已纳入画像工作流列表
  // （sci_en / cn_eng / null 下均可见）。未设定画像时保持全部标准工作流 + 单代理快跑。
  const profileIds = getAllowedWorkflowIdsForProfile(effectiveProfile);
  const orderedStandardIds = [
    ...profileIds.filter((id) => (STANDARD_WORKFLOW_IDS as readonly string[]).includes(id)),
    ...STANDARD_WORKFLOW_IDS.filter(
      (id) => id === "pre_submission_check" && !profileIds.includes(id),
    ),
  ];
  const workflowById = new Map(workflows.map((wf) => [wf.id, wf]));
  const templateOptions: TaskModeOption[] = orderedStandardIds.map((id) => {
    const meta = TASK_MODE_META[id]!;
    const wf = workflowById.get(id);
    const hint =
      id === "paper" && effectiveProfile === "sci_en"
        ? "SCI / 英文期刊初稿 · 多阶段并行检索制图与严谨引文门禁"
        : meta.hint || wf?.description || "";
    return { id, label: meta.label, hint };
  });
  for (const wf of workflows) {
    if ((STANDARD_WORKFLOW_IDS as readonly string[]).includes(wf.id)) continue;
    if (!isWorkflowAllowedForProfile(wf.id, effectiveProfile)) continue;
    const meta = TASK_MODE_META[wf.id];
    templateOptions.push({
      id: wf.id,
      label: meta?.label ?? wf.title,
      hint: meta?.hint ?? wf.description ?? "",
    });
  }
  const modeOptions: TaskModeOption[] = [
    ...templateOptions,
    {
      id: "single",
      label: TASK_MODE_META.single.label,
      hint: TASK_MODE_META.single.hint,
    },
  ];
  const activeModeOption = modeOptions.find((m) => m.id === activeMode) ?? modeOptions[0];
  const selectValue = modeOptions.some((m) => m.id === activeMode)
    ? activeMode
    : (modeOptions[0]?.id ?? "single");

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
        className={`flex max-h-[88vh] w-full ${precheckActive ? "max-w-2xl" : "max-w-xl"} flex-col overflow-hidden rounded-2xl border border-edge bg-surface shadow-2xl`}
      >
        <div className="flex shrink-0 items-center justify-between border-b border-edge px-5 py-3.5">
          <div>
            <h3 className="text-[15px] font-semibold text-ink">新建研究任务</h3>
            <p className="mt-0.5 text-[12px] text-ink-3">
              {precheckActive
                ? "投稿前体检使用专用表单：上传或选择 .docx 稿件后运行确定性体检。"
                : "选择任务模板、输入研究主题与可选附件后启动任务。"}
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
          {!precheckActive && (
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
          )}

          <div>
            <div className="mb-1.5 flex items-center justify-between text-[12px] font-medium text-ink-2">
              <label htmlFor="task-template-select">任务模板</label>
              {workflowsLoading && <span className="text-ink-3">加载中…</span>}
            </div>
            <select
              id="task-template-select"
              aria-label="任务模板"
              value={selectValue}
              disabled={running || workflowsLoading}
              onChange={(e) => {
                const next = e.target.value;
                if (next === "single") {
                  onMultiAgentChange(false);
                } else {
                  if (!multiAgent) onMultiAgentChange(true);
                  onWorkflowIdChange(next);
                }
              }}
              className="w-full rounded-xl border border-edge bg-canvas px-3 py-2 text-[13px] text-ink outline-none transition-colors focus:border-accent/60 disabled:opacity-60"
            >
              {modeOptions.map((mode) => (
                <option key={mode.id} value={mode.id}>
                  {mode.label}
                </option>
              ))}
            </select>
            {activeModeOption?.hint && (
              <p className="mt-1.5 text-[11.5px] leading-snug text-ink-3">{activeModeOption.hint}</p>
            )}
          </div>

          {precheckActive && <PreSubmissionCheckPanel disabled={running} />}

          {multiAgent && workflowId === "quick_zh_paper" && (
            <QuickZhPaperWizard
              disabled={running}
              dataFiles={dataFiles}
              onAddDataFile={onAddDataFile}
              onRemoveDataFile={onRemoveDataFile}
              onUploadDataFiles={onUploadDataFiles}
              uploadingFiles={uploadingFiles}
              onQueryChange={onQueryChange}
            />
          )}

          {showAttachments && (onAddDataFile || onUploadDataFiles) && (
            <div className="space-y-2 rounded-xl border border-edge/80 bg-canvas/60 p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[12px] font-medium text-ink-2">
                  {workflowId === "rebuttal"
                    ? "原稿与审稿意见文件（可选）"
                    : workflowId === "quick_zh_paper"
                      ? "工程资料与检测数据（可选）"
                      : workflowId === "paper"
                        ? "实验数据与研究资料（可选）"
                        : "数据文件（可选）"}
                </span>
                {onUploadDataFiles && (
                  <>
                    <input
                      ref={fileInputRef}
                      type="file"
                      multiple
                      accept=".csv,.tsv,.xlsx,.xls,.parquet,.docx,.pdf,.md,.txt,.bib"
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
                          : workflowId === "paper"
                            ? "工作区路径，如 data/results.csv、experiment.xlsx、manuscript.docx、reference.pdf"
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

          {!precheckActive && permissionMode && onPermissionModeChange && (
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

          {!precheckActive && (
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
          )}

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
          {!precheckActive && (
            <button
              type="button"
              onClick={onLaunch}
              disabled={running || !query.trim()}
              className="rounded-xl bg-accent-solid px-5 py-2 text-[13px] font-semibold text-on-accent transition-colors hover:bg-accent-solid-hover disabled:opacity-50"
            >
              开始执行
            </button>
          )}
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
  workspaceProfile,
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
          workspaceProfile={workspaceProfile}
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
