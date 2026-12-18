/* quick_zh_paper 工程师向导表单：
 * 结构化收集工程名称/概况、核心工艺要点、检测数据（.xlsx/.csv/.tsv 拖拽上传）、
 * 资料库中已入库的现行国标/行标规范（/api/sources，失败时优雅降级为手动填写）、
 * 目标字数与版式，提交后生成清晰的结构化任务描述写入任务主题。
 * 原有自由输入启动方式保持不变。
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/lib/api";

export interface LibrarySourceItem {
  id?: string;
  name?: string;
  kind?: string;
  source_type?: string;
}

export interface QuickZhPaperBriefInput {
  projectName: string;
  overview: string;
  processPoints: string;
  standards: string[];
  dataFiles: string[];
  targetWords: string;
  layout: string;
}

export const DEFAULT_QUICK_ZH_LAYOUT = "中文 A4 + GB/T 7714-2015";
export const QUICK_ZH_LAYOUT_OPTIONS = [
  DEFAULT_QUICK_ZH_LAYOUT,
  "中文 A4 + GB/T 7714-2015（作者-年份制）",
] as const;

const STANDARD_NAME_RE =
  /\b(?:GB(?:\/T)?|JGJ|JTG|CJJ|CECS|DB\d+|JT\/T|SH\/T|HG\/T|DL\/T|NB\/T|TB|SL)\b|规范|标准|规程|code/i;

/** 判断资料库条目名称是否像现行国标/行标/工程规范。 */
export function isStandardSourceName(name: string): boolean {
  return STANDARD_NAME_RE.test(name);
}

/** 把向导表单组织为清晰的结构化任务描述。 */
export function buildQuickZhPaperBrief(input: QuickZhPaperBriefInput): string {
  const standards = input.standards.map((s) => s.trim()).filter(Boolean);
  const files = input.dataFiles.map((f) => f.trim()).filter(Boolean);
  const words = input.targetWords.trim() || "5000";
  const layout = input.layout.trim() || DEFAULT_QUICK_ZH_LAYOUT;
  return [
    "【quick_zh_paper 工程师向导任务】",
    `工程名称：${input.projectName.trim() || "（未填写）"}`,
    `项目概况：${input.overview.trim() || "（未填写）"}`,
    `核心工艺/技术要点：${input.processPoints.trim() || "（未填写）"}`,
    `监测/检测数据文件：${files.length > 0 ? files.join("、") : "（未提供）"}`,
    `参考现行规范：${standards.length > 0 ? standards.join("；") : "（未指定，请按工程专业检索现行国标/行标）"}`,
    `目标字数：约 ${words} 字`,
    `版式要求：${layout}`,
  ].join("\n");
}

export interface QuickZhPaperWizardProps {
  disabled?: boolean;
  dataFiles?: string[];
  onAddDataFile?: (path: string) => void;
  onRemoveDataFile?: (path: string) => void;
  onUploadDataFiles?: (files: File[]) => void;
  uploadingFiles?: boolean;
  onQueryChange: (value: string) => void;
}

const ACCEPTED_DATA_EXT = [".xlsx", ".csv", ".tsv"];

export function QuickZhPaperWizard({
  disabled = false,
  dataFiles = [],
  onRemoveDataFile,
  onUploadDataFiles,
  uploadingFiles = false,
  onQueryChange,
}: QuickZhPaperWizardProps) {
  const [projectName, setProjectName] = useState("");
  const [overview, setOverview] = useState("");
  const [processPoints, setProcessPoints] = useState("");
  const [targetWords, setTargetWords] = useState("5000");
  const [layout, setLayout] = useState<string>(DEFAULT_QUICK_ZH_LAYOUT);
  const [standards, setStandards] = useState<string[]>([]);
  const [manualStandard, setManualStandard] = useState("");
  const [librarySources, setLibrarySources] = useState<LibrarySourceItem[]>([]);
  const [sourcesFailed, setSourcesFailed] = useState(false);
  const [sourcesLoaded, setSourcesLoaded] = useState(false);
  const [applied, setApplied] = useState(false);
  const [dragActive, setDragActive] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    let alive = true;
    api
      .get<LibrarySourceItem[]>("/api/sources")
      .then((res) => {
        if (!alive) return;
        setLibrarySources(Array.isArray(res) ? res : []);
        setSourcesLoaded(true);
      })
      .catch(() => {
        if (!alive) return;
        setSourcesFailed(true);
        setSourcesLoaded(true);
      });
    return () => {
      alive = false;
    };
  }, []);

  const standardOptions = useMemo(() => {
    const seen = new Set<string>();
    const out: string[] = [];
    for (const src of librarySources) {
      const name = (src.name || "").trim();
      if (!name || seen.has(name)) continue;
      if (!isStandardSourceName(name)) continue;
      seen.add(name);
      out.push(name);
    }
    return out;
  }, [librarySources]);

  function toggleStandard(name: string, checked: boolean) {
    setApplied(false);
    setStandards((prev) => {
      if (checked) return prev.includes(name) ? prev : [...prev, name];
      return prev.filter((s) => s !== name);
    });
  }

  function addManualStandard() {
    const name = manualStandard.trim();
    if (!name) return;
    setApplied(false);
    setStandards((prev) => (prev.includes(name) ? prev : [...prev, name]));
    setManualStandard("");
  }

  function handleFiles(files: FileList | File[] | null) {
    if (!files || !onUploadDataFiles) return;
    const list = Array.from(files).filter((f) =>
      ACCEPTED_DATA_EXT.some((ext) => f.name.toLowerCase().endsWith(ext)),
    );
    if (list.length > 0) {
      setApplied(false);
      onUploadDataFiles(list);
    }
  }

  function handleSubmit() {
    const text = buildQuickZhPaperBrief({
      projectName,
      overview,
      processPoints,
      standards,
      dataFiles,
      targetWords,
      layout,
    });
    onQueryChange(text);
    setApplied(true);
  }

  const canSubmit =
    !disabled &&
    (projectName.trim().length > 0 ||
      overview.trim().length > 0 ||
      processPoints.trim().length > 0 ||
      standards.length > 0 ||
      dataFiles.length > 0);

  return (
    <section
      aria-label="工程师论文向导"
      className="space-y-3 rounded-xl border border-edge/80 bg-canvas/60 p-3"
    >
      <div className="flex items-center justify-between gap-2">
        <span className="text-[12px] font-semibold text-ink-2">工程师向导（结构化填写）</span>
        <span className="text-[11px] text-ink-3">可选；也可直接自由输入主题</span>
      </div>

      <div className="grid gap-2.5 sm:grid-cols-2">
        <div className="sm:col-span-2">
          <label htmlFor="qzw-project-name" className="mb-1 block text-[12px] font-medium text-ink-2">
            工程名称
          </label>
          <input
            id="qzw-project-name"
            value={projectName}
            onChange={(e) => {
              setProjectName(e.target.value);
              setApplied(false);
            }}
            disabled={disabled}
            placeholder="如：某跨江斜拉桥主塔施工工程"
            className="w-full rounded-lg border border-edge bg-surface px-2.5 py-1.5 text-[12.5px] outline-none placeholder:text-ink-3 focus:border-accent/60 disabled:opacity-60"
          />
        </div>

        <div className="sm:col-span-2">
          <label htmlFor="qzw-overview" className="mb-1 block text-[12px] font-medium text-ink-2">
            项目概况
          </label>
          <textarea
            id="qzw-overview"
            value={overview}
            onChange={(e) => {
              setOverview(e.target.value);
              setApplied(false);
            }}
            disabled={disabled}
            rows={2}
            placeholder="工程规模、建设背景、主要技术标准与实施难点…"
            className="w-full resize-y rounded-lg border border-edge bg-surface px-2.5 py-1.5 text-[12.5px] leading-5 outline-none placeholder:text-ink-3 focus:border-accent/60 disabled:opacity-60"
          />
        </div>

        <div className="sm:col-span-2">
          <label htmlFor="qzw-process" className="mb-1 block text-[12px] font-medium text-ink-2">
            核心工艺 / 技术要点
          </label>
          <textarea
            id="qzw-process"
            value={processPoints}
            onChange={(e) => {
              setProcessPoints(e.target.value);
              setApplied(false);
            }}
            disabled={disabled}
            rows={2}
            placeholder="关键施工工艺、技术创新点、质量控制措施…"
            className="w-full resize-y rounded-lg border border-edge bg-surface px-2.5 py-1.5 text-[12.5px] leading-5 outline-none placeholder:text-ink-3 focus:border-accent/60 disabled:opacity-60"
          />
        </div>

        <div className="sm:col-span-2">
          <div className="mb-1 text-[12px] font-medium text-ink-2">监测 / 检测数据</div>
          <div
            role="region"
            aria-label="检测数据拖拽区"
            onDragOver={(e) => {
              e.preventDefault();
              if (!disabled) setDragActive(true);
            }}
            onDragLeave={() => setDragActive(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDragActive(false);
              if (disabled) return;
              handleFiles(e.dataTransfer?.files ?? null);
            }}
            className={`flex flex-wrap items-center justify-between gap-2 rounded-lg border border-dashed px-2.5 py-2 text-[12px] transition-colors ${
              dragActive ? "border-accent bg-accent-tint/50 text-accent-hover" : "border-edge bg-surface text-ink-3"
            }`}
          >
            <span>拖入 .xlsx / .csv / .tsv 检测数据，或</span>
            <div className="flex items-center gap-2">
              <input
                ref={fileInputRef}
                type="file"
                multiple
                accept=".xlsx,.csv,.tsv"
                aria-label="选择检测数据文件"
                className="hidden"
                onChange={(e) => {
                  handleFiles(e.target.files);
                  e.target.value = "";
                }}
              />
              <button
                type="button"
                disabled={disabled || uploadingFiles || !onUploadDataFiles}
                onClick={() => fileInputRef.current?.click()}
                className="rounded-lg border border-edge bg-surface px-2.5 py-1 text-[12px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent disabled:opacity-50"
              >
                {uploadingFiles ? "上传中…" : "选择数据文件"}
              </button>
            </div>
          </div>
          {dataFiles.length > 0 && (
            <div className="mt-1.5 flex flex-wrap gap-1.5">
              {dataFiles.map((filePath) => (
                <span
                  key={filePath}
                  className="inline-flex max-w-full items-center gap-1 rounded-md border border-accent/25 bg-accent-tint/60 px-2 py-0.5 font-mono text-[11.5px] text-accent-hover dark:text-accent"
                >
                  <span className="max-w-[15rem] truncate" title={filePath}>
                    {filePath}
                  </span>
                  {onRemoveDataFile && (
                    <button
                      type="button"
                      aria-label={`移除数据文件 ${filePath}`}
                      onClick={() => {
                        setApplied(false);
                        onRemoveDataFile(filePath);
                      }}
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

        <div className="sm:col-span-2">
          <div className="mb-1 text-[12px] font-medium text-ink-2">
            现行国标 / 行标规范（勾选资料库中已入库规范）
          </div>
          {sourcesLoaded && standardOptions.length > 0 && (
            <div className="max-h-28 space-y-1 overflow-y-auto rounded-lg border border-edge bg-surface p-2">
              {standardOptions.map((name) => (
                <label
                  key={name}
                  className="flex cursor-pointer items-center gap-2 text-[12px] text-ink-2"
                >
                  <input
                    type="checkbox"
                    checked={standards.includes(name)}
                    disabled={disabled}
                    onChange={(e) => toggleStandard(name, e.target.checked)}
                    className="accent-[var(--ra-accent)]"
                  />
                  <span className="min-w-0 truncate" title={name}>
                    {name}
                  </span>
                </label>
              ))}
            </div>
          )}
          {sourcesLoaded && (sourcesFailed || standardOptions.length === 0) && (
            <p className="text-[11.5px] text-ink-3" data-testid="qzw-sources-fallback">
              {sourcesFailed
                ? "资料库暂不可用，可手动填写规范名称/编号。"
                : "资料库中暂未发现规范条目，可手动填写规范名称/编号。"}
            </p>
          )}
          <div className="mt-1.5 flex items-center gap-2">
            <input
              value={manualStandard}
              onChange={(e) => setManualStandard(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  addManualStandard();
                }
              }}
              disabled={disabled}
              placeholder="手动填写规范名称，如 GB/T 50001-2017"
              aria-label="手动填写规范名称"
              className="min-w-0 flex-1 rounded-lg border border-edge bg-surface px-2.5 py-1.5 text-[12px] outline-none placeholder:text-ink-3 focus:border-accent/60 disabled:opacity-60"
            />
            <button
              type="button"
              disabled={disabled || !manualStandard.trim()}
              onClick={addManualStandard}
              className="shrink-0 rounded-lg border border-edge bg-surface px-3 py-1.5 text-[12px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent disabled:opacity-45"
            >
              添加规范
            </button>
          </div>
          {standards.length > 0 && (
            <div className="mt-1.5 flex flex-wrap gap-1.5">
              {standards.map((name) => (
                <span
                  key={name}
                  className="inline-flex max-w-full items-center gap-1 rounded-md border border-accent/25 bg-accent-tint/60 px-2 py-0.5 text-[11.5px] text-accent-hover dark:text-accent"
                >
                  <span className="max-w-[15rem] truncate" title={name}>
                    {name}
                  </span>
                  <button
                    type="button"
                    aria-label={`移除规范 ${name}`}
                    onClick={() => toggleStandard(name, false)}
                    className="text-accent/70 hover:text-danger"
                  >
                    ✕
                  </button>
                </span>
              ))}
            </div>
          )}
        </div>

        <div>
          <label htmlFor="qzw-words" className="mb-1 block text-[12px] font-medium text-ink-2">
            目标字数
          </label>
          <input
            id="qzw-words"
            value={targetWords}
            onChange={(e) => {
              setTargetWords(e.target.value);
              setApplied(false);
            }}
            disabled={disabled}
            inputMode="numeric"
            placeholder="5000"
            className="w-full rounded-lg border border-edge bg-surface px-2.5 py-1.5 font-mono text-[12.5px] outline-none placeholder:font-sans placeholder:text-ink-3 focus:border-accent/60 disabled:opacity-60"
          />
        </div>

        <div>
          <label htmlFor="qzw-layout" className="mb-1 block text-[12px] font-medium text-ink-2">
            版式
          </label>
          <select
            id="qzw-layout"
            value={layout}
            onChange={(e) => {
              setLayout(e.target.value);
              setApplied(false);
            }}
            disabled={disabled}
            className="w-full rounded-lg border border-edge bg-surface px-2.5 py-1.5 text-[12.5px] text-ink outline-none focus:border-accent/60 disabled:opacity-60"
          >
            {QUICK_ZH_LAYOUT_OPTIONS.map((opt) => (
              <option key={opt} value={opt}>
                {opt}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          disabled={!canSubmit}
          onClick={handleSubmit}
          className="rounded-lg bg-accent-solid px-3 py-1.5 text-[12px] font-semibold text-on-accent transition-colors hover:bg-accent-solid-hover disabled:opacity-50"
        >
          生成结构化任务描述
        </button>
        {applied && (
          <span className="text-[11.5px] text-ink-3" data-testid="qzw-applied">
            已写入任务描述，可点击「开始执行」启动任务（数据文件将随任务透传）。
          </span>
        )}
      </div>
    </section>
  );
}
