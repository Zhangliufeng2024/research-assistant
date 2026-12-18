import { useCallback, useEffect, useRef, useState } from "react";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { PdfReaderDrawer } from "@/components/sources/PdfReaderDrawer";
import { api } from "@/lib/api";
import { toast } from "@/stores/toastStore";
import { useWorkspaceStore } from "@/stores/workspaceStore";

interface Source {
  id: string;
  name: string;
  kind: string;
  chunks: number;
  created_at?: string;
  path?: string;
  profile?: unknown;
}

interface SearchHit {
  anchor?: { source_id: string; file: string; kind: string; page?: number | null; chunk?: number; hash: string };
  snippet?: string;
}

interface ProfileColumnSummary {
  name: string;
  dtype: string;
  missing: number;
  min?: number | null;
  mean?: number | null;
  max?: number | null;
}

interface DatasetProfile {
  name: string;
  rowCount: number;
  columnCount: number;
  columns: ProfileColumnSummary[];
}

interface CitationImportEntry {
  index?: number;
  title?: string;
  status?: string;
  reason?: string;
  warnings?: string[];
}

interface CitationImportSummary {
  total?: number;
  imported?: number;
  duplicates?: number;
  failed?: number;
  files?: Array<{
    name?: string;
    format?: string;
    total?: number;
    imported?: number;
    duplicates?: number;
    failed?: number;
  }>;
  entries?: CitationImportEntry[];
  failed_entries?: CitationImportEntry[];
  warnings?: string[];
}

const TABULAR_EXT_RE = /\.(csv|tsv|xlsx|xls|parquet)$/i;

function toFiniteNum(val: unknown): number | null {
  return typeof val === "number" && Number.isFinite(val) ? val : null;
}

function formatStat(val: number | null | undefined): string {
  if (typeof val !== "number" || !Number.isFinite(val)) return "—";
  return Number.isInteger(val) ? String(val) : Number(val.toFixed(4)).toString();
}

function normalizeDatasetProfile(raw: unknown, fallbackName: string): DatasetProfile | null {
  if (!raw || typeof raw !== "object") return null;
  const root = raw as Record<string, unknown>;
  const data = (root.profile && typeof root.profile === "object" ? root.profile : root) as Record<string, unknown>;

  const dtypesMap = (data.dtypes && typeof data.dtypes === "object" ? data.dtypes : {}) as Record<string, unknown>;
  const missingMap = (
    (data.missing_counts && typeof data.missing_counts === "object" && data.missing_counts) ||
    (data.missing && typeof data.missing === "object" && data.missing) ||
    (data.null_counts && typeof data.null_counts === "object" && data.null_counts) ||
    {}
  ) as Record<string, unknown>;
  const numericMap = (
    (data.numeric_summary && typeof data.numeric_summary === "object" && data.numeric_summary) ||
    (data.numeric_stats && typeof data.numeric_stats === "object" && data.numeric_stats) ||
    (data.summary && typeof data.summary === "object" && data.summary) ||
    {}
  ) as Record<string, Record<string, unknown>>;

  const columns: ProfileColumnSummary[] = [];
  if (Array.isArray(data.columns)) {
    for (const item of data.columns) {
      if (typeof item === "string") {
        const stats = numericMap[item] ?? {};
        columns.push({
          name: item,
          dtype: String(dtypesMap[item] ?? "unknown"),
          missing: Number(missingMap[item] ?? 0) || 0,
          min: toFiniteNum(stats.min),
          mean: toFiniteNum(stats.mean),
          max: toFiniteNum(stats.max),
        });
      } else if (item && typeof item === "object") {
        const col = item as Record<string, unknown>;
        const colName = String(col.name ?? col.column ?? "");
        if (!colName) continue;
        const nestedNum = (col.numeric && typeof col.numeric === "object" ? col.numeric : numericMap[colName] ?? {}) as Record<string, unknown>;
        columns.push({
          name: colName,
          dtype: String(col.dtype ?? col.type ?? dtypesMap[colName] ?? "unknown"),
          missing: Number(col.missing ?? col.missing_count ?? col.null_count ?? missingMap[colName] ?? 0) || 0,
          min: toFiniteNum(col.min ?? nestedNum.min),
          mean: toFiniteNum(col.mean ?? nestedNum.mean),
          max: toFiniteNum(col.max ?? nestedNum.max),
        });
      }
    }
  } else {
    const names = Array.from(new Set([...Object.keys(dtypesMap), ...Object.keys(missingMap), ...Object.keys(numericMap)]));
    for (const name of names) {
      const stats = numericMap[name] ?? {};
      columns.push({
        name,
        dtype: String(dtypesMap[name] ?? "unknown"),
        missing: Number(missingMap[name] ?? 0) || 0,
        min: toFiniteNum(stats.min),
        mean: toFiniteNum(stats.mean),
        max: toFiniteNum(stats.max),
      });
    }
  }

  const rowCount = toFiniteNum(data.row_count ?? data.rows ?? data.n_rows);
  const columnCount = toFiniteNum(data.column_count ?? data.cols ?? data.n_cols) ?? (columns.length > 0 ? columns.length : null);
  if (rowCount === null && columnCount === null && columns.length === 0) return null;

  return {
    name: typeof data.name === "string" && data.name.trim() ? data.name : fallbackName,
    rowCount: rowCount ?? 0,
    columnCount: columnCount ?? columns.length,
    columns,
  };
}

const inputCls =
  "w-full rounded-xl border border-edge bg-canvas px-3 py-2 text-[14px] outline-none transition-colors placeholder:text-ink-3 focus:border-accent/60";

/** 项目资料库：上传、检索与清理。所有资料都将作为可追溯证据供研究流程检索。 */
export function SourcesView() {
  const input = useRef<HTMLInputElement>(null);
  const [sources, setSources] = useState<Source[]>([]);
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState("hybrid");
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [profiles, setProfiles] = useState<DatasetProfile[]>([]);
  const [pendingRemove, setPendingRemove] = useState<Source | null>(null);
  const [removing, setRemoving] = useState(false);

  const [paperOpen, setPaperOpen] = useState(false);
  const [paperTitle, setPaperTitle] = useState("");
  const [paperAuthors, setPaperAuthors] = useState("");
  const [paperYear, setPaperYear] = useState("");
  const [paperDoi, setPaperDoi] = useState("");
  const [paperPdfUrl, setPaperPdfUrl] = useState("");
  const [importingPaper, setImportingPaper] = useState(false);

  const [identifierOpen, setIdentifierOpen] = useState(false);
  const [identifierValue, setIdentifierValue] = useState("");
  const [fetchPdf, setFetchPdf] = useState(true);
  const [rawImportKind, setRawImportKind] = useState<"identifier" | "ris" | "bib">("identifier");
  const [rawImportText, setRawImportText] = useState("");
  const [importingIdentifier, setImportingIdentifier] = useState(false);
  const [exporting, setExporting] = useState<"" | "bib" | "ris">("");
  const [uploadSourceType, setUploadSourceType] = useState<"paper" | "standard">("paper");
  const [citationImport, setCitationImport] = useState<CitationImportSummary | null>(null);
  const [dragActive, setDragActive] = useState(false);

  const [oaOpen, setOaOpen] = useState(false);
  const [oaIdentifier, setOaIdentifier] = useState("");
  const [importingOa, setImportingOa] = useState(false);

  const [zoteroOpen, setZoteroOpen] = useState(false);
  const [zoteroDataDir, setZoteroDataDir] = useState("");
  const [zoteroCollection, setZoteroCollection] = useState("");
  const [zoteroCollections, setZoteroCollections] = useState<string[]>([]);
  const [zoteroBusy, setZoteroBusy] = useState(false);

  const [readerTarget, setReaderTarget] = useState<{
    sourceId: string;
    sourceName: string;
    page: number;
  } | null>(null);
  const wsProfile = useWorkspaceStore((s) => s.info?.profile);

  const load = useCallback(() => {
    api.get<Source[]>("/api/sources").then(setSources).catch((e: Error) => setNotice(e.message));
  }, []);

  const notifySourcesUpdated = useCallback(() => {
    load();
    window.dispatchEvent(new CustomEvent("ra:sources-updated"));
  }, [load]);

  useEffect(() => {
    document.title = "研究助手 · 资料库";
    load();
    if (!useWorkspaceStore.getState().info) {
      void useWorkspaceStore.getState().refresh();
    }
  }, [load]);

  async function upload(files: FileList | File[] | null) {
    if (!files?.length) return;
    setBusy(true);
    setNotice("");
    try {
      const fileList = Array.from(files);
      const body = new FormData();
      fileList.forEach((file) => body.append("files", file));
      body.append("source_type", uploadSourceType);
      const result = await api.upload<{
        detail?: string;
        path?: string;
        tabular_paths?: Record<string, string>;
        profile?: unknown;
        sources?: Source[];
        citation_import?: CitationImportSummary;
      }>("/api/sources/upload", body);
      const citation = result.citation_import;
      if (citation) {
        setCitationImport(citation);
        const importedCount = Number(citation.imported ?? 0);
        const duplicateCount = Number(citation.duplicates ?? 0);
        const failedCount = Number(citation.failed ?? 0);
        const msg = `中文文献批量导入：成功 ${importedCount} 条，重复 ${duplicateCount} 条，失败 ${failedCount} 条`;
        setNotice(msg);
        if (importedCount > 0) toast.success(msg);
        else if (failedCount > 0) toast.error(msg);
      } else {
        setCitationImport(null);
        setNotice(`已导入 ${result.sources?.length ?? fileList.length} 份资料，可立即被研究任务检索。`);
      }
      notifySourcesUpdated();

      const tabularFiles = fileList.filter((file) => TABULAR_EXT_RE.test(file.name));
      if (tabularFiles.length > 0) {
        const profiled = await Promise.all(
          tabularFiles.map(async (file) => {
            const matched = result.sources?.find((s) => s.name === file.name);
            const inlineProfile =
              matched?.profile ??
              (result.profile &&
              (tabularFiles.length === 1 ||
                (typeof result.profile === "object" &&
                  (result.profile as Record<string, unknown>).name === file.name))
                ? result.profile
                : undefined);
            if (inlineProfile !== undefined) {
              const direct = normalizeDatasetProfile(inlineProfile, file.name);
              if (direct) return direct;
            }
            const targetPath =
              matched?.path ||
              result.tabular_paths?.[file.name] ||
              (tabularFiles.length === 1 ? result.path : undefined) ||
              file.name;
            const raw = await api
              .post<unknown>("/api/analysis/profile", {
                path: targetPath,
                name: file.name,
                ...(matched?.id ? { source_id: matched.id } : {}),
              })
              .catch(() => null);
            return normalizeDatasetProfile(raw, file.name);
          }),
        );
        const valid = profiled.filter((item): item is DatasetProfile => item !== null);
        if (valid.length > 0) {
          setProfiles((prev) => {
            const nextNames = new Set(valid.map((v) => v.name));
            return [...valid, ...prev.filter((p) => !nextNames.has(p.name))];
          });
        }
      }
    } catch (e) {
      setNotice(`导入失败：${(e as Error).message}`);
    } finally {
      setBusy(false);
      if (input.current) input.current.value = "";
    }
  }

  async function importPaper() {
    if (importingPaper) return;
    const title = paperTitle.trim();
    const doi = paperDoi.trim();
    if (!title && !doi) return;
    setImportingPaper(true);
    setNotice("");
    try {
      const yearRaw = paperYear.trim();
      const year = yearRaw ? (/^\d+$/.test(yearRaw) ? Number(yearRaw) : yearRaw) : null;
      const res = await api.post<{ bib_key?: string; detail?: string }>("/api/sources/import-paper", {
        title,
        authors: paperAuthors.trim(),
        year,
        doi,
        oa_pdf_url: paperPdfUrl.trim(),
      });
      const bibKey = res?.bib_key?.trim();
      const msg = bibKey ? `已导入论文并同步 .bib（bib_key: ${bibKey}）` : "已导入论文并同步 .bib";
      toast.success(msg);
      setNotice(msg);
      setPaperTitle("");
      setPaperAuthors("");
      setPaperYear("");
      setPaperDoi("");
      setPaperPdfUrl("");
      load();
    } catch (e) {
      const errMsg = `导入论文失败：${(e as Error).message}`;
      toast.error(errMsg);
      setNotice(errMsg);
    } finally {
      setImportingPaper(false);
    }
  }

  async function importByIdentifier() {
    if (importingIdentifier) return;
    const idVal = identifierValue.trim();
    const rawVal = rawImportText.trim();
    if (rawImportKind === "identifier" && !idVal) return;
    if (rawImportKind !== "identifier" && !rawVal) return;

    setImportingIdentifier(true);
    setNotice("");
    try {
      const payload: Record<string, unknown> = {
        identifier: rawImportKind === "identifier" ? idVal : "",
        fetch_pdf: fetchPdf,
      };
      if (rawImportKind === "ris") payload.ris_text = rawVal;
      if (rawImportKind === "bib") payload.bib_text = rawVal;
      const res = await api.post<{
        ok?: boolean;
        imported?: unknown[] | number;
        imported_count?: number;
        bib_keys?: string[];
        pdf_downloaded?: boolean;
      }>("/api/sources/import-identifier", payload);
      const rawCount =
        res?.imported_count ??
        (Array.isArray(res?.imported)
          ? res.imported.length
          : res?.imported !== undefined && Number.isFinite(Number(res.imported))
            ? Number(res.imported)
            : (res?.bib_keys?.length ?? 0));
      const count = Number.isFinite(rawCount) ? rawCount : 0;
      const keysText = res?.bib_keys?.length ? `（${res.bib_keys.join(", ")}）` : "";
      const pdfText = res?.pdf_downloaded ? "，已自动下载 PDF" : "";
      const msg = `已导入 ${count} 条文献${keysText}${pdfText}`;
      toast.success(msg);
      setNotice(msg);
      setIdentifierValue("");
      setRawImportText("");
      load();
    } catch (e) {
      const errMsg = `标识符/文献导入失败：${(e as Error).message}`;
      toast.error(errMsg);
      setNotice(errMsg);
    } finally {
      setImportingIdentifier(false);
    }
  }

  async function search() {
    const q = query.trim();
    if (!q) {
      setHits([]);
      return;
    }
    setBusy(true);
    setNotice("");
    try {
      setHits(await api.get<SearchHit[]>(`/api/sources/search?q=${encodeURIComponent(q)}&mode=${mode}`));
    } catch (e) {
      setNotice(`检索失败：${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  async function exportLibrary(fmt: "bib" | "ris") {
    if (exporting) return;
    setExporting(fmt);
    try {
      await api.download(`/api/sources/library.${fmt}`, `library.${fmt}`);
    } catch (e) {
      const msg = `导出 .${fmt} 失败：${e instanceof Error ? e.message : "未知错误"}`;
      setNotice(msg);
      toast.error(msg);
    } finally {
      setExporting("");
    }
  }

  async function confirmRemove() {
    if (!pendingRemove || removing) return;
    setRemoving(true);
    try {
      await api.del(`/api/sources/${encodeURIComponent(pendingRemove.id)}`);
      setHits((items) => items.filter((item) => item.anchor?.source_id !== pendingRemove.id));
      toast.success(`已移除「${pendingRemove.name}」`);
      setPendingRemove(null);
      notifySourcesUpdated();
    } catch (e) {
      const msg = `移除失败：${(e as Error).message}`;
      setNotice(msg);
      toast.error(msg);
    } finally {
      setRemoving(false);
    }
  }

  async function importOaFullText() {
    const idVal = oaIdentifier.trim();
    if (!idVal || importingOa) return;
    setImportingOa(true);
    setNotice("");
    try {
      const res = await api.post<{
        title?: string;
        source_name?: string;
        bib_key?: string;
        detail?: string;
      }>("/api/sources/import-oa", { identifier: idVal });
      const label = res?.title || res?.source_name || idVal;
      const msg = res?.bib_key
        ? `已入库 OA 全文「${label}」（bib_key: ${res.bib_key}）`
        : `已入库 OA 全文「${label}」`;
      toast.success(msg);
      setNotice(msg);
      setOaIdentifier("");
      notifySourcesUpdated();
    } catch (e) {
      const errMsg = `OA 全文入库失败：${(e as Error).message}`;
      toast.error(errMsg);
      setNotice(errMsg);
    } finally {
      setImportingOa(false);
    }
  }

  async function runZoteroSync(action: "list" | "import") {
    if (zoteroBusy) return;
    setZoteroBusy(true);
    setNotice("");
    try {
      const payload: Record<string, unknown> = { action };
      if (zoteroDataDir.trim()) payload.data_dir = zoteroDataDir.trim();
      if (action === "import" && zoteroCollection.trim()) {
        payload.collection_name = zoteroCollection.trim();
      }
      const res = await api.post<{
        collections?: Array<string | { name?: string }>;
        imported?: unknown[] | number;
        imported_count?: number;
      }>("/api/sources/import-zotero", payload);
      if (action === "list") {
        const cols = (res?.collections ?? [])
          .map((c) => (typeof c === "string" ? c : String(c?.name ?? "")))
          .filter(Boolean);
        setZoteroCollections(cols);
        const msg = cols.length ? `发现 ${cols.length} 个 Zotero Collection` : "未发现 Zotero Collection";
        toast.success(msg);
        setNotice(msg);
      } else {
        const count =
          res?.imported_count ??
          (Array.isArray(res?.imported) ? res.imported.length : Number(res?.imported ?? 0));
        const msg = `已从 Zotero 同步导入 ${Number.isFinite(count) ? count : 0} 条文献`;
        toast.success(msg);
        setNotice(msg);
        notifySourcesUpdated();
      }
    } catch (e) {
      const errMsg = `Zotero 同步失败：${(e as Error).message}`;
      toast.error(errMsg);
      setNotice(errMsg);
    } finally {
      setZoteroBusy(false);
    }
  }

  return (
    <div className="mx-auto max-w-5xl px-7 py-8">
      <header className="mb-6">
        <h2 className="text-[20px] font-semibold tracking-tight">资料库</h2>
        <p className="mt-1 text-[14px] text-ink-2">上传项目资料，研究代理会按页码和片段检索，并保留可追溯锚点。</p>
      </header>

      <section
        data-testid="sources-profile-guide"
        className="mb-5 rounded-2xl border border-edge bg-surface px-4 py-3.5 shadow-card"
      >
        {wsProfile === "cn_eng" ? (
          <div>
            <div className="flex items-center gap-2">
              <span className="rounded-md bg-accent-tint px-2 py-0.5 text-[11px] font-medium text-accent-hover dark:text-accent">
                中文工程体系
              </span>
              <h3 className="text-[13.5px] font-semibold text-ink">中文工程与学术资料库</h3>
            </div>
            <p className="mt-1 text-[12.5px] leading-relaxed text-ink-2">
              建议优先导入本地中文文献 PDF、CNKI/万方导出的 BibTeX/RIS 题录与工程规范标准（上传时选择「工程规范标准」将记为可信本地标准源{" "}
              <code className="rounded bg-surface-2 px-1 py-0.5 font-mono text-[11px]">verified_local_source</code>
              ）。
            </p>
          </div>
        ) : wsProfile === "sci_en" ? (
          <div>
            <div className="flex items-center gap-2">
              <span className="rounded-md bg-accent-tint px-2 py-0.5 text-[11px] font-medium text-accent-hover dark:text-accent">
                SCI / 国际体系
              </span>
              <h3 className="text-[13.5px] font-semibold text-ink">国际学术文献库（SCI）</h3>
            </div>
            <p className="mt-1 text-[12.5px] leading-relaxed text-ink-2">
              推荐通过 DOI / arXiv / PMID 一键导入、Zotero 本地同步与 Open Access（OA）PDF 自动获取构建可追溯英文文献库。
            </p>
          </div>
        ) : (
          <p className="text-[12.5px] text-ink-2">
            支持本地文件上传、标识符导入与文献库同步；可在工作区设置中切换学术体系画像以获取针对性资料导入引导。
          </p>
        )}
      </section>

      <section
        data-testid="cn-lit-import-guide"
        className="mb-5 rounded-2xl border border-edge bg-surface p-5 shadow-card"
      >
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-[14px] font-semibold">中文文献批量导入（知网 / 万方 / NoteExpress）</h2>
          <span className="rounded-md bg-accent-tint px-2 py-0.5 font-mono text-[11px] font-medium text-accent-hover dark:text-accent">
            .ris / .bib
          </span>
        </div>
        <p className="mt-1 text-[12.5px] leading-relaxed text-ink-2">
          支持将知网（CNKI）、万方、NoteExpress 导出的 RIS / BibTeX 题录文件批量拖入：自动清洗中文字段与作者、去重、同步写入 project_library.bib 与本地资料库，并可被引文核验识别为{" "}
          <code className="rounded bg-surface-2 px-1 py-0.5 font-mono text-[11px]">verified_local_source</code>。
        </p>
        <ul className="mt-2 list-disc space-y-1 pl-5 text-[12.5px] leading-relaxed text-ink-2">
          <li>
            <strong>知网（CNKI）</strong>：在检索结果页勾选文献 →「导出与分析 / 导出文献」→ 选择「EndNote / RIS」或「BibTeX」→ 下载 .ris / .bib 文件。
          </li>
          <li>
            <strong>万方</strong>：选中文献 →「导出」→ 选择「RIS」或「BibTeX」格式 → 下载 .ris / .bib 文件。
          </li>
          <li>
            <strong>NoteExpress</strong>：在题录导出时选择 RIS 或 BibTeX 格式（UTF-8 / GB18030 编码均可）后拖入下方区域。
          </li>
        </ul>
        <div
          data-testid="cn-lit-dropzone"
          role="region"
          aria-label="中文文献拖入区域"
          onDragOver={(event) => {
            event.preventDefault();
            setDragActive(true);
          }}
          onDragLeave={() => setDragActive(false)}
          onDrop={(event) => {
            event.preventDefault();
            setDragActive(false);
            const dropped = event.dataTransfer?.files;
            if (dropped?.length) void upload(dropped);
          }}
          className={`mt-3 flex min-h-[76px] flex-col items-center justify-center rounded-xl border border-dashed px-4 py-4 text-center text-[13px] transition-colors ${
            dragActive
              ? "border-accent bg-accent-tint text-accent-hover"
              : "border-edge bg-canvas text-ink-2"
          }`}
        >
          <span className="font-medium">将知网 / 万方导出的 .ris / .bib 文件拖到此处</span>
          <span className="mt-1 text-[12px] text-ink-3">
            也可点击上方「选择文件」按钮批量选择；支持 UTF-8 / GB18030 编码，单文件 ≤ 50 MB。
          </span>
        </div>
        {citationImport && (
          <div
            data-testid="cn-lit-import-result"
            className="mt-3 rounded-xl border border-edge/70 bg-canvas px-3.5 py-3 text-[12.5px] text-ink-2"
          >
            <p className="font-medium text-ink">
              中文文献批量导入结果：成功 {Number(citationImport.imported ?? 0)} 条，重复{" "}
              {Number(citationImport.duplicates ?? 0)} 条，失败 {Number(citationImport.failed ?? 0)} 条
            </p>
            {(citationImport.failed_entries?.length ?? 0) > 0 && (
              <ul className="mt-1.5 list-disc space-y-0.5 pl-5 text-danger">
                {citationImport.failed_entries!.map((item, idx) => (
                  <li key={`${item.index ?? idx}-${item.title ?? ""}`}>
                    {item.title || `第 ${item.index ?? idx + 1} 条`}：{item.reason || "解析失败"}
                  </li>
                ))}
              </ul>
            )}
            {(citationImport.warnings?.length ?? 0) > 0 && (
              <details className="mt-1.5">
                <summary className="cursor-pointer text-ink-3">
                  字段清洗提示（{citationImport.warnings!.length} 条）
                </summary>
                <ul className="mt-1 list-disc space-y-0.5 pl-5 text-ink-3">
                  {citationImport.warnings!.map((warning, idx) => (
                    <li key={idx}>{warning}</li>
                  ))}
                </ul>
              </details>
            )}
          </div>
        )}
      </section>

      <section className="rounded-2xl border border-edge bg-surface p-5 shadow-card">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-[14px] font-semibold">导入资料</h2>
            <p className="mt-1 text-[13px] text-ink-3">支持 PDF、DOCX、Markdown、TXT、BibTeX、RIS 及表格数据（CSV、TSV、Excel、Parquet）；单个文件最大 50 MB。</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="文献类型"
              value={uploadSourceType}
              onChange={(e) => setUploadSourceType(e.target.value === "standard" ? "standard" : "paper")}
              className="rounded-xl border border-edge bg-canvas px-3 py-2 text-[13px] outline-none focus:border-accent/60"
            >
              <option value="paper">常规文献</option>
              <option value="standard">工程规范标准</option>
            </select>
            <input ref={input} type="file" multiple accept=".pdf,.docx,.md,.txt,.bib,.ris,.csv,.tsv,.xlsx,.xls,.parquet" className="hidden" onChange={(event) => void upload(event.target.files)} />
            <button type="button" onClick={() => input.current?.click()} disabled={busy} className="rounded-xl bg-accent-solid px-4 py-2 text-[13px] font-medium text-on-accent transition-opacity hover:opacity-90 disabled:opacity-50">
              {busy ? "处理中…" : "选择文件"}
            </button>
          </div>
        </div>
        {notice && <p className="mt-3 text-[13px] text-ink-2">{notice}</p>}

        <div className="mt-4 border-t border-edge/60 pt-3">
          <button
            type="button"
            aria-expanded={oaOpen}
            onClick={() => setOaOpen((prev) => !prev)}
            className="flex items-center gap-2 text-[13px] font-medium text-accent transition-colors hover:text-accent-hover"
          >
            <span>OA 全文一键入库</span>
            <span className="text-[11px] text-ink-3">{oaOpen ? "收起" : "展开"}</span>
          </button>
          {oaOpen && (
            <form
              className="mt-3 flex flex-wrap items-center gap-2"
              onSubmit={(event) => {
                event.preventDefault();
                void importOaFullText();
              }}
            >
              <input
                className={`${inputCls} min-w-[240px] flex-1`}
                aria-label="OA 文献标识（DOI / arXiv ID / URL）"
                value={oaIdentifier}
                onChange={(e) => setOaIdentifier(e.target.value)}
                placeholder="输入 DOI、arXiv ID 或开放获取 PDF/网页 URL"
              />
              <button
                type="submit"
                disabled={importingOa || !oaIdentifier.trim()}
                className="rounded-xl bg-accent-solid px-4 py-2 text-[13px] font-medium text-on-accent transition-opacity hover:opacity-90 disabled:opacity-50"
              >
                {importingOa ? "入库中…" : "一键入库 OA 全文"}
              </button>
            </form>
          )}
        </div>

        <div className="mt-4 border-t border-edge/60 pt-3">
          <button
            type="button"
            aria-expanded={zoteroOpen}
            onClick={() => setZoteroOpen((prev) => !prev)}
            className="flex items-center gap-2 text-[13px] font-medium text-accent transition-colors hover:text-accent-hover"
          >
            <span>Zotero 同步</span>
            <span className="text-[11px] text-ink-3">{zoteroOpen ? "收起" : "展开"}</span>
          </button>
          {zoteroOpen && (
            <div className="mt-3 space-y-2.5">
              <div className="grid gap-2 sm:grid-cols-2">
                <input
                  className={inputCls}
                  aria-label="Zotero 数据目录"
                  value={zoteroDataDir}
                  onChange={(e) => setZoteroDataDir(e.target.value)}
                  placeholder="Zotero 数据目录（留空自动探测）"
                />
                <input
                  className={inputCls}
                  aria-label="Zotero Collection 名称"
                  value={zoteroCollection}
                  onChange={(e) => setZoteroCollection(e.target.value)}
                  placeholder="Collection 名称（可选，留空同步全部）"
                />
              </div>
              {zoteroCollections.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {zoteroCollections.map((col) => (
                    <button
                      key={col}
                      type="button"
                      onClick={() => setZoteroCollection(col)}
                      className={`rounded-lg px-2.5 py-1 text-[12px] transition-colors ${
                        zoteroCollection === col
                          ? "bg-accent-tint font-medium text-accent-hover dark:text-accent"
                          : "border border-edge bg-canvas text-ink-2 hover:text-ink"
                      }`}
                    >
                      {col}
                    </button>
                  ))}
                </div>
              )}
              <div className="flex flex-wrap justify-end gap-2">
                <button
                  type="button"
                  disabled={zoteroBusy}
                  onClick={() => void runZoteroSync("list")}
                  className="rounded-xl border border-edge bg-canvas px-3.5 py-1.5 text-[13px] font-medium text-ink transition-colors hover:border-accent/50 disabled:opacity-50"
                >
                  {zoteroBusy ? "读取中…" : "列出 Collections"}
                </button>
                <button
                  type="button"
                  disabled={zoteroBusy}
                  onClick={() => void runZoteroSync("import")}
                  className="rounded-xl bg-accent-solid px-4 py-1.5 text-[13px] font-medium text-on-accent transition-opacity hover:opacity-90 disabled:opacity-50"
                >
                  {zoteroBusy ? "同步中…" : "同步导入 Zotero"}
                </button>
              </div>
            </div>
          )}
        </div>

        <div className="mt-4 border-t border-edge/60 pt-3">
          <button
            type="button"
            aria-expanded={identifierOpen}
            onClick={() => setIdentifierOpen((prev) => !prev)}
            className="flex items-center gap-2 text-[13px] font-medium text-accent transition-colors hover:text-accent-hover"
          >
            <span>一键导入 DOI / arXiv / PMID / RIS / Zotero .bib</span>
            <span className="text-[11px] text-ink-3">{identifierOpen ? "收起" : "展开"}</span>
          </button>
          {identifierOpen && (
            <form
              className="mt-3 space-y-2.5"
              onSubmit={(event) => {
                event.preventDefault();
                void importByIdentifier();
              }}
            >
              <div className="flex flex-wrap gap-1.5">
                {(
                  [
                    ["identifier", "DOI / arXiv / PMID"],
                    ["ris", "RIS 文本"],
                    ["bib", "Zotero .bib 文本"],
                  ] as const
                ).map(([k, label]) => (
                  <button
                    key={k}
                    type="button"
                    onClick={() => setRawImportKind(k)}
                    className={`rounded-lg px-2.5 py-1 text-[12px] transition-colors ${
                      rawImportKind === k
                        ? "bg-accent-tint font-medium text-accent-hover dark:text-accent"
                        : "border border-edge bg-canvas text-ink-2 hover:text-ink"
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>
              {rawImportKind === "identifier" ? (
                <div className="flex flex-wrap items-center gap-2">
                  <input
                    className={`${inputCls} min-w-[220px] flex-1`}
                    aria-label="DOI / arXiv ID / PMID"
                    value={identifierValue}
                    onChange={(e) => setIdentifierValue(e.target.value)}
                    placeholder="例如：10.1038/s41586-021-03819-2 或 2303.08774 或 PMID:34265844"
                  />
                  <label className="flex cursor-pointer items-center gap-1.5 text-[12px] text-ink-2">
                    <input
                      type="checkbox"
                      checked={fetchPdf}
                      onChange={(e) => setFetchPdf(e.target.checked)}
                      className="accent-[var(--ra-accent)]"
                    />
                    自动拉取 OA PDF
                  </label>
                </div>
              ) : (
                <textarea
                  rows={4}
                  aria-label={rawImportKind === "ris" ? "RIS 文献文本" : "BibTeX 文献文本"}
                  className={`${inputCls} font-mono text-[12px]`}
                  value={rawImportText}
                  onChange={(e) => setRawImportText(e.target.value)}
                  placeholder={
                    rawImportKind === "ris"
                      ? "粘贴 RIS 内容（TY  - JOUR ... ER  -）"
                      : "粘贴 Zotero 导出的 .bib 内容（@article{...}）"
                  }
                />
              )}
              <div className="flex justify-end">
                <button
                  type="submit"
                  disabled={
                    importingIdentifier ||
                    (rawImportKind === "identifier" ? !identifierValue.trim() : !rawImportText.trim())
                  }
                  className="rounded-xl bg-accent-solid px-4 py-1.5 text-[13px] font-medium text-on-accent transition-opacity hover:opacity-90 disabled:opacity-50"
                >
                  {importingIdentifier ? "解析导入中…" : "一键导入文献"}
                </button>
              </div>
            </form>
          )}
        </div>

        <div className="mt-4 border-t border-edge/60 pt-3">
          <button
            type="button"
            aria-expanded={paperOpen}
            onClick={() => setPaperOpen((prev) => !prev)}
            className="flex items-center gap-2 text-[13px] font-medium text-accent transition-colors hover:text-accent-hover"
          >
            <span>导入论文并同步 .bib</span>
            <span className="text-[11px] text-ink-3">{paperOpen ? "收起" : "展开"}</span>
          </button>
          {paperOpen && (
            <form
              className="mt-3 grid gap-2.5 sm:grid-cols-2"
              onSubmit={(event) => {
                event.preventDefault();
                void importPaper();
              }}
            >
              <label className="block sm:col-span-2">
                <span className="mb-1 block text-[12px] text-ink-2">论文标题</span>
                <input
                  className={inputCls}
                  value={paperTitle}
                  onChange={(e) => setPaperTitle(e.target.value)}
                  placeholder="输入论文标题"
                />
              </label>
              <label className="block">
                <span className="mb-1 block text-[12px] text-ink-2">作者</span>
                <input
                  className={inputCls}
                  value={paperAuthors}
                  onChange={(e) => setPaperAuthors(e.target.value)}
                  placeholder="如 Alice Smith, Bob Lee"
                />
              </label>
              <label className="block">
                <span className="mb-1 block text-[12px] text-ink-2">年份</span>
                <input
                  className={inputCls}
                  value={paperYear}
                  onChange={(e) => setPaperYear(e.target.value)}
                  placeholder="2024"
                />
              </label>
              <label className="block">
                <span className="mb-1 block text-[12px] text-ink-2">DOI</span>
                <input
                  className={inputCls}
                  value={paperDoi}
                  onChange={(e) => setPaperDoi(e.target.value)}
                  placeholder="10.1000/xyz123"
                />
              </label>
              <label className="block">
                <span className="mb-1 block text-[12px] text-ink-2">OA PDF 链接</span>
                <input
                  className={inputCls}
                  value={paperPdfUrl}
                  onChange={(e) => setPaperPdfUrl(e.target.value)}
                  placeholder="https://.../paper.pdf"
                />
              </label>
              <div className="flex items-center justify-end gap-2 sm:col-span-2">
                <button
                  type="submit"
                  disabled={importingPaper || (!paperTitle.trim() && !paperDoi.trim())}
                  className="rounded-xl bg-accent-solid px-4 py-1.5 text-[13px] font-medium text-on-accent transition-opacity hover:opacity-90 disabled:opacity-50"
                >
                  {importingPaper ? "同步导入中…" : "确认导入并同步 .bib"}
                </button>
              </div>
            </form>
          )}
        </div>
      </section>

      {profiles.length > 0 && (
        <section className="mt-5 space-y-3" aria-label="数据集自动画像">
          {profiles.map((profile) => (
            <div
              key={profile.name}
              data-testid="dataset-profile-card"
              className="rounded-2xl border border-edge bg-surface p-5 shadow-card"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-[14px] font-semibold">数据集自动画像卡片</h2>
                  <span className="rounded-md bg-surface-2 px-2 py-0.5 font-mono text-[12px] text-ink-2">
                    {profile.name}
                  </span>
                  <span className="rounded-md bg-accent-tint px-2 py-0.5 text-[12px] font-medium text-accent-hover dark:text-accent">
                    {profile.rowCount} × {profile.columnCount}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => setProfiles((prev) => prev.filter((p) => p.name !== profile.name))}
                  className="rounded-lg px-2 py-1 text-[12px] text-ink-3 hover:bg-surface-2 hover:text-ink"
                >
                  关闭
                </button>
              </div>
              {profile.columns.length > 0 && (
                <div className="mt-3 overflow-x-auto">
                  <table className="w-full border-collapse text-left text-[12px]">
                    <thead>
                      <tr className="border-b border-edge text-ink-3">
                        <th className="py-1.5 pr-3 font-medium">列名</th>
                        <th className="py-1.5 pr-3 font-medium">类型</th>
                        <th className="py-1.5 pr-3 font-medium">缺失数</th>
                        <th className="py-1.5 font-medium">数值摘要 (min / mean / max)</th>
                      </tr>
                    </thead>
                    <tbody>
                      {profile.columns.map((col) => {
                        const hasNumeric = col.min != null || col.mean != null || col.max != null;
                        return (
                          <tr key={col.name} className="border-b border-edge/50 last:border-0">
                            <td className="py-1.5 pr-3 font-mono font-medium text-ink">{col.name}</td>
                            <td className="py-1.5 pr-3 font-mono text-ink-2">{col.dtype}</td>
                            <td className="py-1.5 pr-3 text-ink-2">{col.missing}</td>
                            <td className="py-1.5 font-mono text-ink-2">
                              {hasNumeric
                                ? `${formatStat(col.min)} / ${formatStat(col.mean)} / ${formatStat(col.max)}`
                                : "—"}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          ))}
        </section>
      )}

      <section className="mt-5 rounded-2xl border border-edge bg-surface p-5 shadow-card">
        <h2 className="text-[14px] font-semibold">证据检索</h2>
        <form className="mt-3 flex gap-2" onSubmit={(event) => { event.preventDefault(); void search(); }}>
          <input className={inputCls} value={query} onChange={(event) => setQuery(event.target.value)} placeholder="输入研究问题、方法或关键词" />
          <select value={mode} onChange={(event) => setMode(event.target.value)} aria-label="检索模式" className="shrink-0 rounded-xl border border-edge bg-canvas px-2.5 text-[12px] outline-none focus:border-accent/60">
            <option value="hybrid">混合检索</option>
            <option value="keyword">关键词</option>
            <option value="semantic">语义近邻</option>
          </select>
          <button type="submit" disabled={busy} className="shrink-0 rounded-xl border border-edge px-4 text-[13px] font-medium hover:bg-surface-2 disabled:opacity-50">检索</button>
        </form>
        {hits.length > 0 && <div className="mt-4 space-y-3">
          {hits.map((hit, index) => (
            <article key={`${hit.anchor?.source_id}-${hit.anchor?.chunk ?? index}`} className="rounded-xl border border-edge/70 bg-canvas p-3.5">
              <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
                <div className="text-[12px] font-medium text-accent">
                  {hit.anchor?.file}
                  {hit.anchor?.page ? ` · 第 ${hit.anchor.page} 页` : ""}
                  {hit.anchor?.chunk != null ? ` · 片段 ${hit.anchor.chunk + 1}` : ""}
                </div>
                {hit.anchor?.source_id && (
                  <button
                    type="button"
                    onClick={() =>
                      setReaderTarget({
                        sourceId: hit.anchor!.source_id,
                        sourceName: hit.anchor!.file || hit.anchor!.source_id,
                        page: hit.anchor!.page ?? 1,
                      })
                    }
                    className="rounded-lg border border-edge bg-surface px-3 py-1.5 text-[12px] font-medium text-ink-2 hover:border-accent/50 hover:text-accent"
                  >
                    {hit.anchor?.page ? `跳转到第 ${hit.anchor.page} 页` : "阅读原文"}
                  </button>
                )}
              </div>
              <p className="whitespace-pre-wrap text-[13px] leading-5 text-ink-2">{hit.snippet}</p>
            </article>
          ))}
        </div>}
        {query && !busy && hits.length === 0 && <p className="mt-4 text-[13px] text-ink-3">没有找到匹配片段。</p>}
      </section>

      <section className="mt-5 overflow-hidden rounded-2xl border border-edge bg-surface shadow-card">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-edge px-5 py-3">
          <h2 className="text-[14px] font-semibold">已导入资料</h2>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={exporting !== ""}
              onClick={() => void exportLibrary("bib")}
              className="rounded-lg border border-edge bg-canvas px-3 py-1.5 text-[12px] font-medium text-ink-2 hover:border-accent/50 hover:text-accent disabled:opacity-50"
            >
              {exporting === "bib" ? "导出中…" : "导出 .bib"}
            </button>
            <button
              type="button"
              disabled={exporting !== ""}
              onClick={() => void exportLibrary("ris")}
              className="rounded-lg border border-edge bg-canvas px-3 py-1.5 text-[12px] font-medium text-ink-2 hover:border-accent/50 hover:text-accent disabled:opacity-50"
            >
              {exporting === "ris" ? "导出中…" : "导出 .ris"}
            </button>
            <span className="text-[12px] text-ink-3">{sources.length} 份</span>
          </div>
        </div>
        {sources.length === 0 ? <p className="p-5 text-[13px] text-ink-3">尚未导入资料。</p> : <ul>{sources.map((source) => <li key={source.id} className="flex items-center gap-3 border-b border-edge/60 px-5 py-3 last:border-0"><span className="flex h-8 w-8 items-center justify-center rounded-lg bg-accent-tint text-sm">{source.kind === "pdf" ? "PDF" : "文"}</span><div className="min-w-0 flex-1"><div className="truncate text-[13px] font-medium">{source.name}</div><div className="mt-0.5 text-[12px] text-ink-3">{source.kind.toUpperCase()} · {source.chunks} 个检索片段</div></div><button type="button" onClick={() => setReaderTarget({ sourceId: source.id, sourceName: source.name, page: 1 })} className="rounded-lg border border-edge bg-canvas px-2.5 py-1 text-[12px] text-ink-2 hover:border-accent/50 hover:text-accent">阅读原文</button><button type="button" onClick={() => setPendingRemove(source)} className="rounded-lg px-2 py-1 text-[12px] text-ink-3 hover:text-danger">移除</button></li>)}</ul>}
      </section>

      <PdfReaderDrawer
        open={readerTarget !== null}
        sourceId={readerTarget?.sourceId ?? null}
        sourceName={readerTarget?.sourceName}
        initialPage={readerTarget?.page ?? 1}
        onClose={() => setReaderTarget(null)}
      />

      <ConfirmDialog
        open={pendingRemove !== null}
        title="从资料库移除？"
        description={pendingRemove ? `确认从资料库移除「${pendingRemove.name}」？不会删除原始文件。` : ""}
        confirmLabel="移除"
        danger
        busy={removing}
        onCancel={() => { if (!removing) setPendingRemove(null); }}
        onConfirm={() => void confirmRemove()}
      />
    </div>
  );
}
