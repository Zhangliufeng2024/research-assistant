/* 投稿前体检（pre_submission_check）专用表单：
 * 该工作流的执行器是后端专用确定性接口 POST /api/precheck/run（不经通用 LLM
 * 任务 dispatcher）。本组件提供稿件 .docx（上传或工作区路径）与可选 .bib /
 * 数据文件（.json/.csv/.tsv）输入，提交后展示 PreSubmissionReportPanel 报告，
 * 并支持下载问题清单版 .docx。
 */
import { useRef, useState } from "react";
import { PreSubmissionReportPanel, type PrecheckReportLike } from "@/components/tasks/PreSubmissionReportPanel";
import { api } from "@/lib/api";
import { toast } from "@/stores/toastStore";

export interface PrecheckRunFiles {
  report_json?: string | null;
  report_md?: string | null;
  annotated_docx?: string | null;
}

export interface PrecheckRunResponse {
  ok?: boolean;
  run_id?: string;
  workflow_id?: string;
  output_dir?: string;
  report?: PrecheckReportLike | null;
  files?: PrecheckRunFiles;
}

export interface PreSubmissionCheckPanelProps {
  disabled?: boolean;
}

const DATA_EXTENSIONS = [".json", ".csv", ".tsv"];

function splitExpectedSections(raw: string): string[] {
  return raw
    .split(/[,，\n;；、]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function errorMessage(err: unknown): string {
  if (err instanceof Error && err.message) return err.message;
  return String(err ?? "未知错误");
}

export function PreSubmissionCheckPanel({ disabled = false }: PreSubmissionCheckPanelProps) {
  const [docxFile, setDocxFile] = useState<File | null>(null);
  const [docxPath, setDocxPath] = useState("");
  const [bibFile, setBibFile] = useState<File | null>(null);
  const [bibPath, setBibPath] = useState("");
  const [dataFile, setDataFile] = useState<File | null>(null);
  const [dataPath, setDataPath] = useState("");
  const [expectedSections, setExpectedSections] = useState("");
  const [exportAnnotated, setExportAnnotated] = useState(true);
  const [minPassRate, setMinPassRate] = useState("");
  const [maxExemptionRatio, setMaxExemptionRatio] = useState("");
  const [maxNonDoiCarrierRatio, setMaxNonDoiCarrierRatio] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<PrecheckRunResponse | null>(null);
  const [downloading, setDownloading] = useState(false);

  const docxInputRef = useRef<HTMLInputElement>(null);
  const bibInputRef = useRef<HTMLInputElement>(null);
  const dataInputRef = useRef<HTMLInputElement>(null);

  const busy = disabled || submitting;
  const sections = splitExpectedSections(expectedSections);

  async function handleSubmit() {
    if (busy) return;
    setError(null);
    const cleanDocxPath = docxPath.trim();
    const cleanBibPath = bibPath.trim();
    const cleanDataPath = dataPath.trim();

    if (!docxFile && !cleanDocxPath) {
      setError("请上传 .docx 稿件或填写工作区内的 .docx 稿件路径");
      return;
    }

    let payload: PrecheckRunResponse;
    setSubmitting(true);
    try {
      if (docxFile) {
        if (cleanBibPath && !bibFile) {
          setError("上传 .docx 稿件时，.bib 请同时通过文件上传提供（不能只填工作区路径）");
          setSubmitting(false);
          return;
        }
        if (cleanDataPath && !dataFile) {
          setError("上传 .docx 稿件时，数据文件请同时通过文件上传提供（不能只填工作区路径）");
          setSubmitting(false);
          return;
        }
        const form = new FormData();
        form.append("file", docxFile, docxFile.name);
        if (bibFile) form.append("bib", bibFile, bibFile.name);
        if (dataFile) form.append("data", dataFile, dataFile.name);
        if (sections.length > 0) form.append("expected_sections", sections.join(","));
        form.append("export_annotated", exportAnnotated ? "1" : "0");
        if (minPassRate.trim()) form.append("min_pass_rate", minPassRate.trim());
        if (maxExemptionRatio.trim()) {
          form.append("max_exemption_ratio", maxExemptionRatio.trim());
        }
        if (maxNonDoiCarrierRatio.trim()) {
          form.append("max_non_doi_carrier_ratio", maxNonDoiCarrierRatio.trim());
        }
        payload = await api.upload<PrecheckRunResponse>("/api/precheck/run", form, 300_000);
      } else {
        if (bibFile) {
          setError("填写工作区 .docx 路径时，.bib 请填写工作区路径（或改用文件上传 .docx）");
          setSubmitting(false);
          return;
        }
        if (dataFile) {
          setError("填写工作区 .docx 路径时，数据文件请填写工作区路径（或改用文件上传 .docx）");
          setSubmitting(false);
          return;
        }
        const body: Record<string, unknown> = {
          docx_path: cleanDocxPath,
          export_annotated: exportAnnotated,
        };
        if (cleanBibPath) body.bib_path = cleanBibPath;
        if (cleanDataPath) body.data_path = cleanDataPath;
        if (sections.length > 0) body.expected_sections = sections;
        if (minPassRate.trim()) body.min_pass_rate = minPassRate.trim();
        if (maxExemptionRatio.trim()) body.max_exemption_ratio = maxExemptionRatio.trim();
        if (maxNonDoiCarrierRatio.trim()) {
          body.max_non_doi_carrier_ratio = maxNonDoiCarrierRatio.trim();
        }
        payload = await api.post<PrecheckRunResponse>("/api/precheck/run", body, 300_000);
      }
      setResult(payload);
      toast.success("投稿前体检完成");
    } catch (err) {
      const message = errorMessage(err);
      setError(`体检失败：${message}`);
      toast.error(`投稿前体检失败：${message}`);
    } finally {
      setSubmitting(false);
    }
  }

  async function handleDownloadAnnotated() {
    const runId = result?.run_id;
    if (!runId || downloading) return;
    setDownloading(true);
    try {
      await api.download(
        `/api/precheck/runs/${encodeURIComponent(runId)}/annotated.docx`,
        "问题清单版.docx",
      );
    } catch (err) {
      toast.error(`下载问题清单版 .docx 失败：${errorMessage(err)}`);
    } finally {
      setDownloading(false);
    }
  }

  const annotatedReady = Boolean(result?.files?.annotated_docx && result?.run_id);

  return (
    <section
      data-testid="precheck-entry-panel"
      aria-label="投稿前体检专用表单"
      className="space-y-3 rounded-xl border border-edge/80 bg-canvas/60 p-3"
    >
      <div className="flex items-center justify-between gap-2">
        <span className="text-[12px] font-semibold text-ink-2">投稿前体检专用入口</span>
        <span className="text-[11px] text-ink-3">确定性引文/结构/数值体检，不经 LLM 写作</span>
      </div>

      <div className="space-y-2">
        <div>
          <div className="mb-1 text-[12px] font-medium text-ink-2">
            稿件 .docx（必选：上传文件，或填写工作区路径）
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <input
              ref={docxInputRef}
              type="file"
              accept=".docx"
              aria-label="稿件 .docx 文件"
              disabled={busy}
              className="hidden"
              onChange={(e) => {
                const f = e.target.files?.[0] ?? null;
                setDocxFile(f);
                setError(null);
                e.target.value = "";
              }}
            />
            <button
              type="button"
              disabled={busy}
              onClick={() => docxInputRef.current?.click()}
              className="rounded-lg border border-edge bg-surface px-2.5 py-1 text-[12px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent disabled:opacity-50"
            >
              选择 .docx 稿件
            </button>
            <span className="max-w-[12rem] truncate font-mono text-[11.5px] text-ink-2" title={docxFile?.name}>
              {docxFile ? docxFile.name : "未选择文件"}
            </span>
            {docxFile && (
              <button
                type="button"
                disabled={busy}
                aria-label="清除已选 .docx 稿件"
                onClick={() => {
                  setDocxFile(null);
                  setError(null);
                }}
                className="text-[11px] text-ink-3 underline-offset-2 hover:text-ink hover:underline disabled:opacity-50"
              >
                清除
              </button>
            )}
          </div>
          <input
            value={docxPath}
            onChange={(e) => {
              setDocxPath(e.target.value);
              setError(null);
            }}
            disabled={busy || Boolean(docxFile)}
            placeholder="或填写工作区路径，如 manuscript.docx"
            aria-label="稿件工作区路径"
            className="mt-1.5 w-full rounded-lg border border-edge bg-surface px-2.5 py-1.5 font-mono text-[12px] outline-none placeholder:font-sans placeholder:text-ink-3 focus:border-accent/60 disabled:opacity-60"
          />
        </div>

        <div className="grid gap-2 sm:grid-cols-2">
          <div>
            <div className="mb-1 text-[12px] font-medium text-ink-2">参考文献 .bib（可选）</div>
            <div className="flex items-center gap-2">
              <input
                ref={bibInputRef}
                type="file"
                accept=".bib"
                aria-label="参考文献 .bib 文件"
                disabled={busy}
                className="hidden"
                onChange={(e) => {
                  const f = e.target.files?.[0] ?? null;
                  setBibFile(f);
                  e.target.value = "";
                }}
              />
              <button
                type="button"
                disabled={busy}
                onClick={() => bibInputRef.current?.click()}
                className="rounded-lg border border-edge bg-surface px-2.5 py-1 text-[12px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent disabled:opacity-50"
              >
                选择 .bib
              </button>
              <span className="max-w-[9rem] truncate font-mono text-[11.5px] text-ink-2" title={bibFile?.name}>
                {bibFile ? bibFile.name : "未选择"}
              </span>
              {bibFile && (
                <button
                  type="button"
                  disabled={busy}
                  aria-label="清除已选 .bib 文件"
                  onClick={() => {
                    setBibFile(null);
                    setError(null);
                  }}
                  className="text-[11px] text-ink-3 underline-offset-2 hover:text-ink hover:underline disabled:opacity-50"
                >
                  清除
                </button>
              )}
            </div>
            <input
              value={bibPath}
              onChange={(e) => setBibPath(e.target.value)}
              disabled={busy || Boolean(docxFile)}
              placeholder="或工作区路径，如 refs.bib"
              aria-label=".bib 工作区路径"
              className="mt-1.5 w-full rounded-lg border border-edge bg-surface px-2.5 py-1.5 font-mono text-[12px] outline-none placeholder:font-sans placeholder:text-ink-3 focus:border-accent/60 disabled:opacity-60"
            />
          </div>

          <div>
            <div className="mb-1 text-[12px] font-medium text-ink-2">
              数据文件 .json/.csv/.tsv（可选）
            </div>
            <div className="flex items-center gap-2">
              <input
                ref={dataInputRef}
                type="file"
                accept=".json,.csv,.tsv"
                aria-label="数据文件"
                disabled={busy}
                className="hidden"
                onChange={(e) => {
                  const f = e.target.files?.[0] ?? null;
                  if (f && !DATA_EXTENSIONS.some((ext) => f.name.toLowerCase().endsWith(ext))) {
                    toast.info("数据文件仅支持 .json / .csv / .tsv");
                    e.target.value = "";
                    return;
                  }
                  setDataFile(f);
                  e.target.value = "";
                }}
              />
              <button
                type="button"
                disabled={busy}
                onClick={() => dataInputRef.current?.click()}
                className="rounded-lg border border-edge bg-surface px-2.5 py-1 text-[12px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent disabled:opacity-50"
              >
                选择数据文件
              </button>
              <span className="max-w-[9rem] truncate font-mono text-[11.5px] text-ink-2" title={dataFile?.name}>
                {dataFile ? dataFile.name : "未选择"}
              </span>
              {dataFile && (
                <button
                  type="button"
                  disabled={busy}
                  aria-label="清除已选数据文件"
                  onClick={() => {
                    setDataFile(null);
                    setError(null);
                  }}
                  className="text-[11px] text-ink-3 underline-offset-2 hover:text-ink hover:underline disabled:opacity-50"
                >
                  清除
                </button>
              )}
            </div>
            <input
              value={dataPath}
              onChange={(e) => setDataPath(e.target.value)}
              disabled={busy || Boolean(docxFile)}
              placeholder="或工作区路径，如 data/results.csv"
              aria-label="数据文件工作区路径"
              className="mt-1.5 w-full rounded-lg border border-edge bg-surface px-2.5 py-1.5 font-mono text-[12px] outline-none placeholder:font-sans placeholder:text-ink-3 focus:border-accent/60 disabled:opacity-60"
            />
          </div>
        </div>

        <div>
          <label htmlFor="precheck-expected-sections" className="mb-1 block text-[12px] font-medium text-ink-2">
            期望章节（可选，逗号/顿号分隔）
          </label>
          <input
            id="precheck-expected-sections"
            value={expectedSections}
            onChange={(e) => setExpectedSections(e.target.value)}
            disabled={busy}
            placeholder="如：引言、方法、结果、讨论、结论"
            className="w-full rounded-lg border border-edge bg-surface px-2.5 py-1.5 text-[12px] outline-none placeholder:text-ink-3 focus:border-accent/60 disabled:opacity-60"
          />
        </div>

        <label className="flex cursor-pointer items-center gap-2 text-[12px] text-ink-2 select-none">
          <input
            type="checkbox"
            checked={exportAnnotated}
            disabled={busy}
            onChange={(e) => setExportAnnotated(e.target.checked)}
            className="accent-[var(--ra-accent)]"
          />
          同时生成「问题清单版 .docx」（原稿不改动）
        </label>

        <details className="rounded-lg border border-edge/70 bg-surface px-2.5 py-1.5 text-[12px] text-ink-2">
          <summary className="cursor-pointer select-none text-[11.5px] font-medium text-ink-3">
            高级门禁阈值（可选，0-1 小数）
          </summary>
          <div className="mt-2 grid gap-2 sm:grid-cols-3">
            <input
              value={minPassRate}
              onChange={(e) => setMinPassRate(e.target.value)}
              disabled={busy}
              inputMode="decimal"
              placeholder="min_pass_rate（默认 0.90）"
              aria-label="min_pass_rate"
              className="w-full rounded-lg border border-edge bg-canvas px-2 py-1 font-mono text-[11.5px] outline-none placeholder:font-sans placeholder:text-ink-3 focus:border-accent/60 disabled:opacity-60"
            />
            <input
              value={maxExemptionRatio}
              onChange={(e) => setMaxExemptionRatio(e.target.value)}
              disabled={busy}
              inputMode="decimal"
              placeholder="max_exemption_ratio（0.75）"
              aria-label="max_exemption_ratio"
              className="w-full rounded-lg border border-edge bg-canvas px-2 py-1 font-mono text-[11.5px] outline-none placeholder:font-sans placeholder:text-ink-3 focus:border-accent/60 disabled:opacity-60"
            />
            <input
              value={maxNonDoiCarrierRatio}
              onChange={(e) => setMaxNonDoiCarrierRatio(e.target.value)}
              disabled={busy}
              inputMode="decimal"
              placeholder="max_non_doi_carrier_ratio"
              aria-label="max_non_doi_carrier_ratio"
              className="w-full rounded-lg border border-edge bg-canvas px-2 py-1 font-mono text-[11.5px] outline-none placeholder:font-sans placeholder:text-ink-3 focus:border-accent/60 disabled:opacity-60"
            />
          </div>
        </details>
      </div>

      {error && (
        <p data-testid="precheck-error" className="text-[12px] text-danger">
          {error}
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          data-testid="precheck-submit"
          disabled={busy}
          onClick={() => void handleSubmit()}
          className="rounded-lg bg-accent-solid px-3 py-1.5 text-[12px] font-semibold text-on-accent transition-colors hover:bg-accent-solid-hover disabled:opacity-50"
        >
          {submitting ? "体检中…" : "开始体检"}
        </button>
        <span className="text-[11px] text-ink-3">
          提交调用 POST /api/precheck/run（不经过通用任务 dispatcher）
        </span>
      </div>

      {result && (
        <div className="space-y-2">
          <PreSubmissionReportPanel
            report={result.report ?? null}
            title="投稿前体检报告"
          />
          <div className="flex flex-wrap items-center gap-2 text-[11.5px] text-ink-3">
            {result.output_dir && (
              <span data-testid="precheck-output-dir" className="font-mono">
                输出目录：{result.output_dir}
              </span>
            )}
            {annotatedReady && (
              <button
                type="button"
                data-testid="precheck-download-annotated"
                disabled={downloading}
                onClick={() => void handleDownloadAnnotated()}
                className="rounded-lg border border-edge bg-surface px-2.5 py-1 text-[12px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent disabled:opacity-50"
              >
                {downloading ? "下载中…" : "下载问题清单版 .docx"}
              </button>
            )}
          </div>
        </div>
      )}
    </section>
  );
}

export default PreSubmissionCheckPanel;
