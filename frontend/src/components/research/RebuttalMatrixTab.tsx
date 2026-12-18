import { useRef, useState, type Dispatch, type SetStateAction } from "react";
import { api, authedFetch } from "@/lib/api";
import { copyText } from "@/lib/clipboard";
import { toast } from "@/stores/toastStore";
import {
  buildRebuttalMarkdown,
  errText,
  normalizeRebuttalRow,
  type RawRebuttalRow,
  type RebuttalComment,
} from "@/components/research/researchTypes";

type ImportedRebuttalResponse = {
  ok?: boolean;
  imported?: number;
  entries?: RawRebuttalRow[];
  warnings?: string[];
};

function parseDispositionFilename(header: string | null, fallback: string): string {
  if (!header) return fallback;
  const utf8 = header.match(/filename\*=UTF-8''([^;]+)/i);
  if (utf8?.[1]) {
    try {
      return decodeURIComponent(utf8[1].trim());
    } catch {
      /* 畸形编码回退普通文件名 */
    }
  }
  const plain = header.match(/filename="([^"]+)"/i) || header.match(/filename=([^;]+)/i);
  return plain?.[1]?.trim() || fallback;
}

function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  try {
    anchor.click();
  } finally {
    anchor.remove();
    setTimeout(() => {
      if (typeof URL.revokeObjectURL === "function") URL.revokeObjectURL(url);
    }, 1000);
  }
}

export function RebuttalMatrixTab({
  rebuttals,
  setRebuttals,
  busy,
  setBusy,
}: {
  rebuttals: RebuttalComment[];
  setRebuttals: Dispatch<SetStateAction<RebuttalComment[]>>;
  busy: string | null;
  setBusy: Dispatch<SetStateAction<string | null>>;
}) {
  const [rebReviewer, setRebReviewer] = useState("R1");
  const [rebSeverity, setRebSeverity] = useState<"Major" | "Minor">("Major");
  const [rebComment, setRebComment] = useState("");
  const [rebChange, setRebChange] = useState("");
  const [rebResponse, setRebResponse] = useState("");
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importWarnings, setImportWarnings] = useState<string[]>([]);
  const [importNotice, setImportNotice] = useState("");
  const [originalDocx, setOriginalDocx] = useState<File | null>(null);
  const [revisedDocx, setRevisedDocx] = useState<File | null>(null);
  const fieldSeqRef = useRef<
    Record<string, Partial<Record<"status" | "response" | "changeSummary", number>>>
  >({});

  function bumpFieldSeq(
    id: string,
    field: "status" | "response" | "changeSummary",
  ): number {
    const rowSeq = (fieldSeqRef.current[id] ??= {});
    const next = (rowSeq[field] ?? 0) + 1;
    rowSeq[field] = next;
    return next;
  }

  async function addRebuttalComment() {
    if (!rebComment.trim()) return;
    setBusy("rebuttal:create");
    try {
      const created = await api.post<RawRebuttalRow>("/api/research/rebuttal", {
        reviewer: rebReviewer.trim() || "R1",
        severity: rebSeverity,
        status: "open",
        comment: rebComment.trim(),
        change_summary: rebChange.trim(),
        response: rebResponse.trim(),
      });
      setRebuttals((prev) => [normalizeRebuttalRow(created), ...prev]);
      setRebComment("");
      setRebChange("");
      setRebResponse("");
      toast.success("已添加审稿意见条目");
    } catch (e) {
      toast.error(`添加失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function updateRebuttalItem(
    id: string,
    patch: Partial<RebuttalComment>,
    rollback?: Partial<RebuttalComment>,
  ) {
    const rowSeq = (fieldSeqRef.current[id] ??= {});
    const sentSeqs: Partial<Record<"status" | "response" | "changeSummary", number>> = {};
    if (patch.status !== undefined) sentSeqs.status = bumpFieldSeq(id, "status");
    if (patch.response !== undefined) sentSeqs.response = bumpFieldSeq(id, "response");
    if (patch.changeSummary !== undefined) sentSeqs.changeSummary = bumpFieldSeq(id, "changeSummary");
    const snapshot = {
      status: rowSeq.status ?? 0,
      response: rowSeq.response ?? 0,
      changeSummary: rowSeq.changeSummary ?? 0,
    };

    try {
      const updated = await api.put<RawRebuttalRow>(
        `/api/research/rebuttal/${encodeURIComponent(id)}`,
        {
          ...(patch.status !== undefined ? { status: patch.status } : {}),
          ...(patch.response !== undefined ? { response: patch.response } : {}),
          ...(patch.changeSummary !== undefined ? { change_summary: patch.changeSummary } : {}),
        },
      );
      const normalized = normalizeRebuttalRow(updated);
      setRebuttals((prev) =>
        prev.map((r) => {
          if (r.id !== id) return r;
          const cur = fieldSeqRef.current[id] ?? {};
          return {
            ...normalized,
            status: (cur.status ?? 0) === snapshot.status ? normalized.status : r.status,
            response: (cur.response ?? 0) === snapshot.response ? normalized.response : r.response,
            changeSummary:
              (cur.changeSummary ?? 0) === snapshot.changeSummary
                ? normalized.changeSummary
                : r.changeSummary,
          };
        }),
      );
    } catch (e) {
      if (rollback?.status !== undefined) {
        const curStatusSeq = fieldSeqRef.current[id]?.status ?? 0;
        if (curStatusSeq === snapshot.status) {
          setRebuttals((prev) =>
            prev.map((r) => (r.id === id ? { ...r, status: rollback.status! } : r)),
          );
        }
      }
      toast.error(`更新失败：${errText(e)}`);
    }
  }

  async function removeRebuttalItem(id: string) {
    setBusy(`rebuttal:delete:${id}`);
    try {
      await api.del(`/api/research/rebuttal/${encodeURIComponent(id)}`);
      setRebuttals((prev) => prev.filter((r) => r.id !== id));
    } catch (e) {
      toast.error(`删除失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function triggerRebuttalWorkflow() {
    if (rebuttals.length === 0) return;
    setBusy("rebuttal:workflow");
    try {
      const md = buildRebuttalMarkdown(rebuttals);
      await api.post("/api/research/rebuttal/run", {
        query: `请根据以下审稿返修矩阵执行 rebuttal 工作流，完善修改并撰写点对点回复：\n\n${md}`,
      });
      toast.success("已启动 Rebuttal 返修任务");
    } catch (e) {
      toast.error(`触发工作流失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function exportRebuttalMarkdown() {
    const md = buildRebuttalMarkdown(rebuttals);
    await copyText(md);
    const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
    triggerBlobDownload(blob, "rebuttal-response.md");
    toast.success("已导出回复信 Markdown 并复制到剪贴板");
  }

  async function importReviewFile() {
    if (!importFile) return;
    setBusy("rebuttal:import");
    try {
      const form = new FormData();
      form.append("file", importFile);
      const res = await api.upload<ImportedRebuttalResponse>(
        "/api/research/rebuttal/import",
        form,
      );
      const created = Array.isArray(res.entries)
        ? res.entries.map(normalizeRebuttalRow)
        : [];
      if (created.length > 0) {
        setRebuttals((prev) => [...created, ...prev]);
      }
      const warnings = Array.isArray(res.warnings) ? res.warnings : [];
      setImportWarnings(warnings);
      setImportNotice(
        `已从 ${importFile.name} 导入 ${created.length} 条审稿意见` +
          (warnings.length > 0 ? `（另有 ${warnings.length} 条内容未能识别，见下方提示）` : ""),
      );
      if (warnings.length > 0) {
        toast.info(`已导入 ${created.length} 条；${warnings.length} 条内容未能识别`);
      } else {
        toast.success(`已导入 ${created.length} 条审稿意见`);
      }
      setImportFile(null);
    } catch (e) {
      toast.error(`导入审稿意见失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function exportResponseLetterDocx() {
    if (rebuttals.length === 0) return;
    setBusy("rebuttal:export-docx");
    try {
      await api.download(
        "/api/research/rebuttal/response-letter.docx",
        "Response_Letter.docx",
      );
      toast.success("已导出 Response_Letter.docx");
    } catch (e) {
      toast.error(`导出 Response_Letter.docx 失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  async function exportRedlineDocx() {
    if (!originalDocx || !revisedDocx) {
      toast.error("必须同时选择原稿与修订稿两个 .docx 文件（不支持单文件自动修订）");
      return;
    }
    setBusy("rebuttal:redline");
    try {
      const form = new FormData();
      form.append("original", originalDocx);
      form.append("revised", revisedDocx);
      const res = await authedFetch(
        "/api/research/rebuttal/redline",
        { method: "POST", body: form },
        120_000,
      );
      const blob = await res.blob();
      const fallback = `${originalDocx.name.replace(/\.docx$/i, "") || "document"}_修订版.docx`;
      const filename = parseDispositionFilename(
        res.headers.get("content-disposition"),
        fallback,
      );
      triggerBlobDownload(blob, filename);
      toast.success("已导出 Word 修订版 (.docx)");
    } catch (e) {
      toast.error(`导出 Word 修订版失败：${errText(e)}`);
    } finally {
      setBusy(null);
    }
  }

  return (
    <section className="space-y-4">
      <div className="rounded-xl border border-edge bg-surface p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold">审稿返修矩阵（Point-by-Point Rebuttal）</h2>
            <p className="mt-0.5 text-[11px] text-ink-3">
              逐条跟踪审稿人意见、严重程度、修改位置与回复正文，并支持一键生成返修回复。
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={rebuttals.length === 0 || busy !== null}
              onClick={() => void triggerRebuttalWorkflow()}
              className="rounded-lg border border-accent/50 bg-accent-tint px-3 py-1.5 text-xs font-medium text-accent-hover dark:text-accent disabled:opacity-50"
            >
              一键触发 Rebuttal 工作流
            </button>
            <button
              type="button"
              disabled={rebuttals.length === 0 || busy !== null}
              onClick={() => void exportResponseLetterDocx()}
              className="rounded-lg border border-edge bg-surface px-3 py-1.5 text-xs font-medium text-ink transition-colors hover:border-accent/50 hover:text-accent disabled:opacity-50"
            >
              导出 Response_Letter.docx
            </button>
            <button
              type="button"
              disabled={rebuttals.length === 0}
              onClick={() => void exportRebuttalMarkdown()}
              className="rounded-lg bg-accent-solid px-3 py-1.5 text-xs font-medium text-on-accent disabled:opacity-50"
            >
              导出点对点回复信 (.md)
            </button>
          </div>
        </div>

        <div className="mt-3 rounded-lg border border-dashed border-edge bg-canvas/60 p-3">
          <div className="flex flex-wrap items-center gap-2">
            <label htmlFor="rebuttal-import-file" className="text-[11px] font-medium text-ink-2">
              审稿意见文件（.docx / .pdf / .txt / .md）
            </label>
            <input
              id="rebuttal-import-file"
              aria-label="审稿意见文件"
              type="file"
              accept=".docx,.pdf,.txt,.md"
              onChange={(e) => {
                setImportFile(e.target.files?.[0] ?? null);
                setImportWarnings([]);
                setImportNotice("");
              }}
              className="text-[11px]"
            />
            <button
              type="button"
              disabled={!importFile || busy !== null}
              onClick={() => void importReviewFile()}
              className="rounded-lg border border-accent/50 bg-accent-tint px-3 py-1.5 text-xs font-medium text-accent-hover dark:text-accent disabled:opacity-50"
            >
              导入审稿意见文件
            </button>
          </div>
          {importNotice && <p className="mt-1.5 text-[11px] text-accent">{importNotice}</p>}
          {importWarnings.length > 0 && (
            <div className="mt-2 rounded-lg border border-edge bg-surface-2 p-2 text-[11px] text-ink-2">
              <p className="font-medium">以下内容未能识别（未静默丢弃）：</p>
              <ul className="mt-1 list-disc space-y-0.5 pl-4">
                {importWarnings.map((warning, index) => (
                  <li key={`${index}-${warning}`}>{warning}</li>
                ))}
              </ul>
            </div>
          )}
        </div>

        <div className="mt-3 rounded-lg border border-edge bg-surface-2/60 p-3">
          <p className="text-[11px] font-medium text-ink-2">
            Word 修订版对比导出（需同时提供原稿与修订稿两个 .docx 文件，不做单文件自动修订）
          </p>
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <label htmlFor="rebuttal-original-docx" className="text-[11px] text-ink-3">
              原稿 .docx
            </label>
            <input
              id="rebuttal-original-docx"
              aria-label="原稿 .docx"
              type="file"
              accept=".docx"
              onChange={(e) => setOriginalDocx(e.target.files?.[0] ?? null)}
              className="text-[11px]"
            />
            <label htmlFor="rebuttal-revised-docx" className="text-[11px] text-ink-3">
              修订稿 .docx
            </label>
            <input
              id="rebuttal-revised-docx"
              aria-label="修订稿 .docx"
              type="file"
              accept=".docx"
              onChange={(e) => setRevisedDocx(e.target.files?.[0] ?? null)}
              className="text-[11px]"
            />
            <button
              type="button"
              disabled={!originalDocx || !revisedDocx || busy !== null}
              onClick={() => void exportRedlineDocx()}
              className="rounded-lg border border-edge bg-surface px-3 py-1.5 text-xs font-medium text-ink transition-colors hover:border-accent/50 hover:text-accent disabled:opacity-50"
            >
              导出 Word 修订版 (.docx)
            </button>
          </div>
        </div>
        <div className="mt-3 grid gap-2 sm:grid-cols-4">
          <select
            aria-label="审稿人"
            value={rebReviewer}
            onChange={(e) => setRebReviewer(e.target.value)}
            className="sm:col-span-2 rounded-lg border border-edge bg-canvas px-2.5 py-1.5 text-xs"
          >
            <option value="R1">R1</option>
            <option value="R2">R2</option>
            <option value="R3">R3</option>
            <option value="AE">AE / Editor</option>
          </select>
          <select
            aria-label="严重程度"
            value={rebSeverity}
            onChange={(e) => setRebSeverity(e.target.value === "Minor" ? "Minor" : "Major")}
            className="sm:col-span-2 rounded-lg border border-edge bg-canvas px-2.5 py-1.5 text-xs"
          >
            <option value="Major">Major</option>
            <option value="Minor">Minor</option>
          </select>
          <textarea
            rows={2}
            value={rebComment}
            onChange={(e) => setRebComment(e.target.value)}
            placeholder="审稿人意见原文…"
            className="sm:col-span-2 rounded-lg border border-edge bg-canvas px-3 py-2 text-xs outline-none focus:border-accent"
          />
          <textarea
            rows={2}
            value={rebResponse}
            onChange={(e) => setRebResponse(e.target.value)}
            placeholder="作者回复草稿…"
            className="sm:col-span-2 rounded-lg border border-edge bg-canvas px-3 py-2 text-xs outline-none focus:border-accent"
          />
          <input
            value={rebChange}
            onChange={(e) => setRebChange(e.target.value)}
            placeholder="文稿修改说明（如 Section 4.2, Table 2）"
            className="sm:col-span-3 rounded-lg border border-edge bg-canvas px-3 py-1.5 text-xs outline-none focus:border-accent"
          />
          <button
            type="button"
            disabled={!rebComment.trim() || busy !== null}
            onClick={() => void addRebuttalComment()}
            className="rounded-lg bg-accent-solid px-3 py-1.5 text-xs font-medium text-on-accent disabled:opacity-50"
          >
            添加返修条目
          </button>
        </div>
      </div>

      <div className="space-y-2.5">
        {rebuttals.length === 0 ? (
          <div className="rounded-xl border border-dashed border-edge p-8 text-center text-xs text-ink-3">
            尚未添加审稿意见条目。
          </div>
        ) : (
          rebuttals.map((item) => (
            <div key={item.id} className="rounded-xl border border-edge bg-surface p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="rounded bg-accent-tint px-2 py-0.5 font-mono text-[11px] font-semibold text-accent-hover dark:text-accent">
                    {item.reviewer}
                  </span>
                  <span
                    className={`rounded px-2 py-0.5 text-[11px] font-medium ${
                      item.severity === "Major"
                        ? "bg-danger/10 text-danger"
                        : "bg-surface-2 text-ink-2"
                    }`}
                  >
                    {item.severity}
                  </span>
                </div>
                <div className="flex items-center gap-2">
                  <select
                    aria-label={`返修状态 ${item.reviewer}`}
                    value={item.status}
                    onChange={(e) => {
                      const prevStatus = item.status;
                      const nextStatus = e.target.value as RebuttalComment["status"];
                      setRebuttals((prev) =>
                        prev.map((r) => (r.id === item.id ? { ...r, status: nextStatus } : r)),
                      );
                      void updateRebuttalItem(
                        item.id,
                        { status: nextStatus },
                        { status: prevStatus },
                      );
                    }}
                    className="rounded-lg border border-edge bg-canvas px-2 py-1 text-[11px]"
                  >
                    <option value="open">open（待处理）</option>
                    <option value="addressed">addressed（已修改）</option>
                    <option value="verified">verified（已核验）</option>
                  </select>
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={() => void removeRebuttalItem(item.id)}
                    className="rounded-lg px-2 py-1 text-[11px] text-ink-3 hover:text-danger disabled:opacity-50"
                  >
                    删除
                  </button>
                </div>
              </div>
              <p className="mt-2 text-xs font-medium text-ink">{item.comment}</p>
              {item.changeSummary && (
                <p className="mt-1 text-[11px] text-accent">修改位置：{item.changeSummary}</p>
              )}
              <textarea
                rows={2}
                value={item.response}
                onChange={(e) => {
                  const val = e.target.value;
                  bumpFieldSeq(item.id, "response");
                  setRebuttals((prev) =>
                    prev.map((r) => (r.id === item.id ? { ...r, response: val } : r)),
                  );
                }}
                onBlur={(e) => {
                  void updateRebuttalItem(item.id, { response: e.target.value });
                }}
                placeholder="填写作者回复…"
                className="mt-2 w-full rounded-lg border border-edge bg-canvas px-2.5 py-1.5 text-xs outline-none focus:border-accent"
              />
            </div>
          ))
        )}
      </div>
    </section>
  );
}
