import { useRef, useState } from "react";
import { SourceSessionLink } from "@/components/tasks/taskPieces";
import { RUN_BADGE, type StatusFilter } from "@/components/tasks/tasksViewModel";
import { formatRelative, sessionTitle } from "@/lib/format";
import { RUN_STATUS_LABEL } from "@/lib/protocolTask";
import { gateReason, type TaskGateCtx } from "@/lib/taskGate";
import type { DurableTask, RunSummary, WorkflowSummary } from "@/stores/taskStore";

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
  outputFormat?: "docx" | "tex" | "both";
  onOutputFormatChange?: (value: "docx" | "tex" | "both") => void;
  journalTemplate?: string;
  onJournalTemplateChange?: (value: string) => void;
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
  outputFormat = "both",
  onOutputFormatChange,
  journalTemplate = "IEEE",
  onJournalTemplateChange,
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
}: TaskLaunchSectionProps) {
  const [filePathInput, setFilePathInput] = useState("");
  const fileInputRef = useRef<HTMLInputElement>(null);
  const showAttachments =
    multiAgent && (workflowId === "data_analysis" || workflowId === "rebuttal" || workflowId === "dynamic");

  function submitFilePath() {
    const trimmed = filePathInput.trim();
    if (!trimmed || !onAddDataFile) return;
    onAddDataFile(trimmed);
    setFilePathInput("");
  }

  return (
    <div className="flex h-full flex-col gap-3 p-3">
      <div className="flex items-center justify-between px-1">
        <h2 className="text-[13px] font-semibold text-ink">运行与队列</h2>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={onToggleComposer}
            className="rounded-lg border border-edge bg-surface px-2 py-0.5 text-[11px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent"
          >
            {composerOpen ? "收起" : "+ 新建"}
          </button>
        </div>
      </div>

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

      {(composerOpen || (runs.length === 0 && durableTasks.length === 0)) && (
        <div className="rounded-xl border border-edge bg-surface p-3 shadow-card">
          <textarea
            value={query}
            onChange={(e) => onQueryChange(e.target.value)}
            placeholder="研究主题 / 执行目标…"
            rows={3}
            disabled={running}
            className="w-full resize-none rounded-lg border border-edge bg-canvas px-2.5 py-2 text-[13px] outline-none transition-colors placeholder:text-ink-3 focus:border-accent/60 disabled:opacity-60"
          />
          <label className="mt-2 flex cursor-pointer items-center gap-2 text-[12px] text-ink-2 select-none">
            <input
              type="checkbox"
              checked={multiAgent}
              onChange={(e) => onMultiAgentChange(e.target.checked)}
              disabled={running}
              className="accent-[var(--ra-accent)]"
            />
            多代理工作流
          </label>
          {multiAgent && workflows.length > 0 && (
            <select
              value={workflowId}
              onChange={(e) => onWorkflowIdChange(e.target.value)}
              disabled={running || workflowsLoading}
              aria-label="选择工作流"
              className="mt-2 w-full rounded-lg border border-edge bg-canvas px-2.5 py-1.5 text-[12px] outline-none focus:border-accent/60 disabled:opacity-60"
            >
              {workflows.map((workflow) => (
                <option key={workflow.id} value={workflow.id}>
                  {workflow.title}
                </option>
              ))}
            </select>
          )}
          <input
            value={maxCost}
            onChange={(e) => onMaxCostChange(e.target.value)}
            placeholder="费用上限 USD（可选）"
            inputMode="decimal"
            disabled={running}
            className="mt-2 w-full rounded-lg border border-edge bg-canvas px-2.5 py-1.5 font-mono text-[12px] outline-none placeholder:font-sans placeholder:text-ink-3 focus:border-accent/60"
          />
          {multiAgent && (workflowId === "paper" || workflowId === "rebuttal") && (
            <div className="mt-2 grid grid-cols-2 gap-1.5">
              <select
                aria-label="输出格式"
                value={outputFormat}
                onChange={(e) =>
                  onOutputFormatChange?.(e.target.value as "docx" | "tex" | "both")
                }
                disabled={running}
                className="rounded-lg border border-edge bg-canvas px-2 py-1.5 text-[11px] outline-none focus:border-accent/60 disabled:opacity-60"
              >
                <option value="docx">Word .docx</option>
                <option value="tex">LaTeX .tex</option>
                <option value="both">双输出</option>
              </select>
              <select
                aria-label="期刊模板"
                value={journalTemplate}
                onChange={(e) => onJournalTemplateChange?.(e.target.value)}
                disabled={running}
                className="rounded-lg border border-edge bg-canvas px-2 py-1.5 text-[11px] outline-none focus:border-accent/60 disabled:opacity-60"
              >
                <option value="IEEE">IEEE</option>
                <option value="Elsevier">Elsevier</option>
                <option value="Springer">Springer</option>
                <option value="ACM">ACM</option>
                <option value="GB/T 7714">GB/T 7714</option>
                <option value="APA 7">APA 7</option>
              </select>
            </div>
          )}
          {showAttachments && (onAddDataFile || onUploadDataFiles) && (
            <div className="mt-2 space-y-1.5 rounded-lg border border-edge/80 bg-canvas/60 p-2">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[11px] font-medium text-ink-2">
                  {workflowId === "rebuttal"
                    ? "原稿与审稿意见文件（可选）"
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
                      className="rounded-md border border-edge bg-surface px-2 py-0.5 text-[11px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent disabled:opacity-50"
                    >
                      {uploadingFiles ? "上传中…" : "上传文件"}
                    </button>
                  </>
                )}
              </div>
              {onAddDataFile && (
                <div className="flex items-center gap-1.5">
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
                        : "工作区路径，如 data/results.csv"
                    }
                    aria-label="附件文件路径"
                    disabled={running}
                    className="min-w-0 flex-1 rounded-md border border-edge bg-surface px-2 py-1 font-mono text-[11px] outline-none placeholder:font-sans placeholder:text-ink-3 focus:border-accent/60 disabled:opacity-60"
                  />
                  <button
                    type="button"
                    disabled={running || !filePathInput.trim()}
                    onClick={submitFilePath}
                    className="shrink-0 rounded-md border border-edge bg-surface px-2 py-1 text-[11px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent disabled:opacity-45"
                  >
                    添加
                  </button>
                </div>
              )}
              {dataFiles.length > 0 && (
                <div className="flex flex-wrap gap-1 pt-0.5">
                  {dataFiles.map((filePath) => (
                    <span
                      key={filePath}
                      className="inline-flex max-w-full items-center gap-1 rounded-md border border-accent/25 bg-accent-tint/60 px-2 py-0.5 font-mono text-[11px] text-accent-hover dark:text-accent"
                    >
                      <span className="max-w-[11rem] truncate" title={filePath}>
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
          <button
            type="button"
            onClick={onLaunch}
            disabled={running || !query.trim()}
            className="mt-2.5 w-full rounded-lg bg-accent-solid px-3 py-1.5 text-[12px] font-semibold text-on-accent transition-colors hover:bg-accent-solid-hover disabled:opacity-50"
          >
            开始执行
          </button>
          {notice && <p className="mt-2 text-[12px] text-danger">{notice}</p>}
        </div>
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
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          onObserveTask(t.id);
                        }}
                        disabled={!!reason}
                        className="ml-auto rounded border border-edge px-1.5 py-0.5 text-[11px] hover:border-accent/50 hover:text-accent disabled:opacity-50"
                      >
                        观察
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          <div className="space-y-1.5">
            <div className="px-1 text-[11px] font-semibold text-ink-2">
              历史任务 ({recoverable.length + filteredRuns.length})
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
                    <button
                      type="button"
                      disabled={!!reason}
                      onClick={(e) => {
                        e.stopPropagation();
                        onRestartTask(t);
                      }}
                      className="ml-auto rounded border border-edge px-1.5 py-0.5 text-[11px] hover:border-accent/50 hover:text-accent disabled:opacity-50"
                    >
                      重跑
                    </button>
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
            {!runsLoading && recoverable.length === 0 && filteredRuns.length === 0 && (
              <div className="px-1 py-4 text-center text-[12px] text-ink-3">暂无历史任务</div>
            )}
            {filteredRuns.slice(0, 30).map((r) => {
              const selected = effectiveRunName === r.name;
              const title = r.paper?.title || sessionTitle(r.query || null, r.name);
              return (
                <button
                  key={r.name}
                  type="button"
                  onClick={() => onSelectRun(r)}
                  aria-pressed={selected}
                  className={`w-full rounded-xl border px-3 py-2 text-left transition-colors ${
                    selected
                      ? "border-accent/60 bg-accent-tint/40"
                      : "border-edge bg-surface hover:border-accent/30"
                  }`}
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
                  <div className="mt-1 flex items-center gap-2 text-[11px] text-ink-3">
                    <span>{formatRelative(r.updated_at)}</span>
                    {r.paper?.figures_count ? <span>· {r.paper.figures_count} 图</span> : null}
                    {r.paper?.word_count ? <span>· {r.paper.word_count.toLocaleString()} 字</span> : null}
                  </div>
                </button>
              );
            })}
          </div>
        </div>
      </div>
    </div>
  );
}
