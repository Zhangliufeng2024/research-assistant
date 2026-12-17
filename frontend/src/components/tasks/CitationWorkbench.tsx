import { useMemo, useState } from "react";

export type CitationStatus =
  | "verified"
  | "uncertain"
  | "unverified"
  | "network_error"
  | "retracted"
  | "uncited"
  | "unknown";

export interface CitationEntry {
  key: string;
  title: string;
  status: CitationStatus;
  detail: string;
  year?: string;
  authors?: string;
  source?: string;
}

export interface CitationReportSummary {
  verificationRate?: string;
  passRateIncludingUncertain?: string;
  exemptionAdjustedRate?: string;
  exemptedCount?: string;
}

export interface ExemptedCitationEntry {
  key: string;
  year: string;
  authors: string;
  source: string;
  title: string;
}

const STATUS_META: Record<CitationStatus, { label: string; badgeCls: string }> = {
  verified: { label: "已核验", badgeCls: "bg-ok/15 text-ok" },
  uncertain: { label: "存疑", badgeCls: "bg-warn/15 text-warn" },
  unverified: { label: "未核验", badgeCls: "bg-danger/15 text-danger" },
  network_error: {
    label: "网络错误",
    badgeCls: "bg-orange-500/15 text-orange-700 dark:text-orange-300",
  },
  retracted: { label: "已撤稿", badgeCls: "bg-danger/20 text-danger font-semibold" },
  uncited: { label: "未引用", badgeCls: "bg-surface-2 text-ink-3" },
  unknown: { label: "未知", badgeCls: "bg-slate-500/15 text-ink-2" },
};

function normalizeStatus(raw: string): CitationStatus {
  const s = raw.trim().toLowerCase();
  if (!s) return "unknown";
  if (s.includes("retract") || s.includes("撤稿")) return "retracted";
  if (
    s.includes("network_error") ||
    s.includes("network error") ||
    s.includes("网络错误") ||
    s.includes("unavailable")
  ) {
    return "network_error";
  }
  if (
    s.includes("unverified") ||
    s.includes("not verified") ||
    s.includes("not_verified") ||
    s.includes("non-verified") ||
    s.includes("non_verified") ||
    s.includes("未核验") ||
    s.includes("fail") ||
    s.includes("missing")
  ) {
    return "unverified";
  }
  if (
    s.includes("uncertain") ||
    s.includes("存疑") ||
    s.includes("warn") ||
    s.includes("partial")
  ) {
    return "uncertain";
  }
  if (s.includes("uncited") || s.includes("未引用") || s.includes("unused")) return "uncited";
  if (
    s.includes("verified") ||
    s.includes("已核验") ||
    /\bpass\b/.test(s) ||
    /\bok\b/.test(s)
  ) {
    return "verified";
  }
  return "unknown";
}

const SUMMARY_METRIC_RE =
  /^(total\s+citations|verified\s*\(|uncertain\s*\(|unverified\s*\(|network\s+error\s*\(|retracted|preprint\s+upgrades\s+available|verification\s+rate|pass\s+rate|exemption[-\s]*adjusted\s+pass\s+rate|exempted\s+entries)/i;

const EXEMPTED_SECTION_RE = /^##\s+(?:exempted\s+entries|豁免条目)/i;

function stripMarkdownValue(raw: string): string {
  return raw
    .replace(/\*\*/g, "")
    .replace(/`/g, "")
    .trim();
}

/**
 * Parse the summary table rows emitted by backend `_format_report()`.
 * Keeps raw verification rate and exemption-adjusted pass rate distinct.
 */
export function parseCitationSummary(markdown: string | null): CitationReportSummary {
  const summary: CitationReportSummary = {};
  if (!markdown || !markdown.trim()) return summary;
  for (const rawLine of markdown.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line.startsWith("|") || !line.endsWith("|")) continue;
    const cells = line
      .slice(1, -1)
      .split("|")
      .map((c) => stripMarkdownValue(c));
    if (cells.length !== 2) continue;
    const [rawLabel, rawValue] = cells;
    const label = rawLabel.toLowerCase();
    const value = rawValue;
    if (!value) continue;
    if (/^exemption[-\s]*adjusted\s+pass\s+rate\b/.test(label)) {
      summary.exemptionAdjustedRate = value;
    } else if (/^pass\s+rate\b/.test(label)) {
      summary.passRateIncludingUncertain = value;
    } else if (/^verification\s+rate\b/.test(label)) {
      summary.verificationRate = value;
    } else if (/^exempted\s+entries\b/.test(label)) {
      summary.exemptedCount = value;
    }
  }
  return summary;
}

/**
 * Parse the `## Exempted Entries` table emitted by `_format_report()` when the
 * citation gate reports exemption-adjusted results.
 */
export function parseExemptedCitationEntries(
  markdown: string | null,
): ExemptedCitationEntry[] {
  if (!markdown || !markdown.trim()) return [];
  const entries: ExemptedCitationEntry[] = [];
  let inSection = false;
  for (const rawLine of markdown.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (/^##(?!#)\s+/.test(line)) {
      inSection = EXEMPTED_SECTION_RE.test(line);
      continue;
    }
    if (!inSection) continue;
    if (!line.startsWith("|") || !line.endsWith("|")) continue;
    const cells = line
      .slice(1, -1)
      .split("|")
      .map((c) => stripMarkdownValue(c));
    if (cells.length < 5) continue;
    if (cells.every((c) => /^[-:]+$/.test(c) || c === "")) continue;
    const first = cells[0] || "";
    if (/^(bib[_ ]?key|key|citation|引文|编号)$/i.test(first)) continue;
    const key = first.replace(/^`|`$/g, "");
    if (!key) continue;
    entries.push({
      key,
      year: cells[1] || "",
      authors: cells[2] || "",
      source: cells[3] || "",
      title: cells.slice(4).join(" | ") || key,
    });
  }
  return entries;
}

export function parseCitationVerificationReport(markdown: string | null): CitationEntry[] {
  if (!markdown || !markdown.trim()) return [];
  const entries: CitationEntry[] = [];
  const seen = new Set<string>();
  const lines = markdown.split(/\r?\n/);

  let inSummarySection = false;
  let inSummaryTable = false;
  let inExemptionsSection = false;
  let activeHeading: {
    key: string;
    status: CitationStatus;
    title: string;
    doi: string;
    note: string;
    confidence: string;
    year: string;
    authors: string;
    source: string;
  } | null = null;

  const flushHeading = () => {
    if (!activeHeading) return;
    const { key, status, title, doi, note, confidence, year, authors, source } =
      activeHeading;
    activeHeading = null;
    if (!key || seen.has(key)) return;
    seen.add(key);
    const detailParts = [
      note,
      doi ? `DOI: ${doi}` : "",
      confidence ? `Confidence: ${confidence}` : "",
    ].filter(Boolean);
    const entry: CitationEntry = {
      key,
      title: title || key,
      status,
      detail: detailParts.join(" · ") || title || key,
    };
    if (year) entry.year = year;
    if (authors) entry.authors = authors;
    if (source) entry.source = source;
    entries.push(entry);
  };

  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) {
      inSummaryTable = false;
      continue;
    }

    // Level-2 section headings: skip ## Summary, skip ## Exempted Entries
    if (/^##(?!#)\s+/.test(line)) {
      flushHeading();
      inSummaryTable = false;
      inExemptionsSection = EXEMPTED_SECTION_RE.test(line);
      inSummarySection = /^##\s+(?:summary|摘要)\b/i.test(line);
      continue;
    }

    if (inExemptionsSection) continue;

    // Level-3 citation heading from backend _format_report():
    // ### [VERIFIED] `key`  or  ### [VERIFIED] [RETRACTED] `key` (with optional trailing notes)
    const h3Match = line.match(
      /^###\s+\[([^\]]+)\](?:\s+\[([^\]]+)\])?\s+`?([^`\s]+)`?/,
    );
    if (h3Match) {
      flushHeading();
      inSummarySection = false;
      inSummaryTable = false;
      const [, primaryTag, secondaryTag, key] = h3Match;
      const combinedTag = secondaryTag ? `${primaryTag} ${secondaryTag}` : primaryTag;
      activeHeading = {
        key: key.trim(),
        status: normalizeStatus(combinedTag),
        title: "",
        doi: "",
        note: "",
        confidence: "",
        year: "",
        authors: "",
        source: "",
      };
      continue;
    }

    // Collect metadata bullets underneath ### [TAG] `key`
    if (activeHeading) {
      const metaMatch = line.match(/^[-*]\s+\*\*([^*]+)\*\*:\s*(.*)$/);
      if (metaMatch) {
        const field = metaMatch[1].trim().toLowerCase();
        const val = metaMatch[2].trim();
        if (field === "title") activeHeading.title = val;
        else if (field === "doi") activeHeading.doi = val.replace(/^`|`$/g, "");
        else if (field === "note") activeHeading.note = val;
        else if (field === "confidence") activeHeading.confidence = val;
        else if (field === "year") activeHeading.year = val;
        else if (field === "authors") activeHeading.authors = val;
        else if (field === "source") activeHeading.source = val.replace(/^`|`$/g, "");
        continue;
      }
      // Any non-bullet line ends the active heading block
      if (!line.startsWith("-") && !line.startsWith("*")) {
        flushHeading();
      }
    }

    if (inSummarySection) continue;

    // Markdown table row: | key | status | title/detail | ... |
    if (line.startsWith("|") && line.endsWith("|")) {
      const cells = line
        .slice(1, -1)
        .split("|")
        .map((c) => c.trim());
      if (cells.length < 2) continue;
      if (cells.every((c) => /^[-:]+$/.test(c))) continue;
      const first = cells[0] || "";
      const statusCell = cells[1] || "";
      if (
        cells.length === 2 &&
        (/^(metric|指标|统计|summary|item)$/i.test(first) &&
          /^(value|值|count|数量)$/i.test(statusCell))
      ) {
        inSummaryTable = true;
        continue;
      }
      if (inSummaryTable) continue;
      if (cells.length === 2 && SUMMARY_METRIC_RE.test(first)) continue;
      if (
        /^(key|bib[_ ]?key|citation|引文|编号)$/i.test(first) ||
        /^(status|状态)$/i.test(statusCell)
      ) {
        continue;
      }
      const titleCell = cells[2] || "";
      const detailCell = cells.slice(3).join(" · ") || titleCell;
      if (first && !seen.has(first)) {
        seen.add(first);
        entries.push({
          key: first,
          title: titleCell || first,
          status: normalizeStatus(statusCell),
          detail: detailCell,
        });
      }
      continue;
    }

    inSummaryTable = false;

    // Bullet item: - [status] key: detail  OR  - **key** (status): detail
    const bulletMatch = line.match(
      /^[-*]\s+(?:\[([^\]]+)\]\s+)?\*{0,2}([A-Za-z0-9_.:-]+)\*{0,2}(?:\s*\(([^)]+)\))?\s*[:：-]?\s*(.*)$/,
    );
    if (bulletMatch) {
      const [, bracketStatus, key, parenStatus, rest] = bulletMatch;
      const statusToken = bracketStatus || parenStatus || "";
      if (key && statusToken && !seen.has(key)) {
        seen.add(key);
        entries.push({
          key,
          title: key,
          status: normalizeStatus(statusToken),
          detail: (rest || "").trim(),
        });
      }
    }
  }

  flushHeading();
  return entries;
}

export interface CitationWorkbenchProps {
  citationReport: string | null;
}

export function CitationWorkbench({ citationReport }: CitationWorkbenchProps) {
  const [statusFilter, setStatusFilter] = useState<"all" | CitationStatus>("all");
  const [search, setSearch] = useState("");

  const entries = useMemo(() => parseCitationVerificationReport(citationReport), [citationReport]);
  const summary = useMemo(() => parseCitationSummary(citationReport), [citationReport]);
  const exemptedEntries = useMemo(
    () => parseExemptedCitationEntries(citationReport),
    [citationReport],
  );

  const counts = useMemo(() => {
    const c: Record<CitationStatus, number> = {
      verified: 0,
      uncertain: 0,
      unverified: 0,
      network_error: 0,
      retracted: 0,
      uncited: 0,
      unknown: 0,
    };
    for (const item of entries) c[item.status] += 1;
    return c;
  }, [entries]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return entries.filter((item) => {
      if (statusFilter !== "all" && item.status !== statusFilter) return false;
      if (!q) return true;
      return (
        item.key.toLowerCase().includes(q) ||
        item.title.toLowerCase().includes(q) ||
        item.detail.toLowerCase().includes(q)
      );
    });
  }, [entries, statusFilter, search]);

  if (entries.length === 0 && exemptedEntries.length === 0) return null;

  return (
    <div
      data-testid="citation-workbench"
      className="rounded-xl border border-edge bg-canvas p-3.5"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-[12px] font-semibold text-ink">
          引文核验工作台 ({entries.length})
        </div>
        <input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="搜索 bib_key 或说明…"
          aria-label="搜索引文"
          className="w-48 rounded-lg border border-edge bg-surface px-2.5 py-1 text-[11px] outline-none focus:border-accent/60"
        />
      </div>

      {(summary.verificationRate || summary.exemptionAdjustedRate) && (
        <div
          data-testid="citation-rates"
          className="mt-2.5 flex flex-wrap gap-1.5 text-[11px]"
        >
          {summary.verificationRate && (
            <span className="rounded-md bg-surface px-2 py-0.5 text-ink-2">
              原始核验率（verified / total）：
              <span className="font-semibold text-ink">{summary.verificationRate}</span>
            </span>
          )}
          {summary.exemptionAdjustedRate && (
            <span className="rounded-md bg-surface px-2 py-0.5 text-ink-2">
              豁免调整后通过率：
              <span className="font-semibold text-ink">{summary.exemptionAdjustedRate}</span>
            </span>
          )}
          {summary.passRateIncludingUncertain && (
            <span className="rounded-md bg-surface px-2 py-0.5 text-ink-3">
              含存疑通过率（非核验率）：
              <span className="font-semibold text-ink-2">
                {summary.passRateIncludingUncertain}
              </span>
            </span>
          )}
        </div>
      )}

      <div className="mt-2.5 flex flex-wrap gap-1.5">
        <button
          type="button"
          onClick={() => setStatusFilter("all")}
          className={`rounded-md px-2 py-0.5 text-[11px] transition-colors ${
            statusFilter === "all"
              ? "bg-accent-tint font-medium text-accent-hover dark:text-accent"
              : "bg-surface text-ink-3 hover:text-ink"
          }`}
        >
          全部 ({entries.length})
        </button>
        {(Object.keys(STATUS_META) as CitationStatus[]).map((st) => (
          <button
            key={st}
            type="button"
            onClick={() => setStatusFilter(st)}
            className={`rounded-md px-2 py-0.5 text-[11px] transition-colors ${
              statusFilter === st
                ? "bg-accent-tint font-medium text-accent-hover dark:text-accent"
                : "bg-surface text-ink-3 hover:text-ink"
            }`}
          >
            {STATUS_META[st].label} ({counts[st]})
          </button>
        ))}
      </div>

      <div className="mt-3 max-h-64 overflow-auto rounded-lg border border-edge bg-surface">
        <table className="w-full border-collapse text-left text-[11px]">
          <thead className="sticky top-0 bg-surface-2">
            <tr className="border-b border-edge text-ink-3">
              <th className="px-2.5 py-1.5 font-medium">Bib Key</th>
              <th className="px-2.5 py-1.5 font-medium">状态</th>
              <th className="px-2.5 py-1.5 font-medium">核验详情</th>
            </tr>
          </thead>
          <tbody>
            {filtered.length === 0 ? (
              <tr>
                <td colSpan={3} className="px-2.5 py-4 text-center text-ink-3">
                  当前筛选条件下无匹配引文
                </td>
              </tr>
            ) : (
              filtered.map((item) => (
                <tr key={item.key} className="border-b border-edge/50 last:border-0">
                  <td className="px-2.5 py-1.5 font-mono font-medium text-ink">{item.key}</td>
                  <td className="px-2.5 py-1.5">
                    <span className={`inline-block rounded px-1.5 py-0.5 text-[10px] ${STATUS_META[item.status].badgeCls}`}>
                      {STATUS_META[item.status].label}
                    </span>
                  </td>
                  <td className="px-2.5 py-1.5 text-ink-2">{item.detail || item.title}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {exemptedEntries.length > 0 && (
        <div data-testid="citation-exempted" className="mt-3">
          <div className="text-[11px] font-semibold text-ink">
            豁免条目 ({exemptedEntries.length}) — 未独立核验
          </div>
          <div className="mt-1 max-h-48 overflow-auto rounded-lg border border-edge bg-surface">
            <table className="w-full border-collapse text-left text-[11px]">
              <thead className="sticky top-0 bg-surface-2">
                <tr className="border-b border-edge text-ink-3">
                  <th className="px-2.5 py-1.5 font-medium">Bib Key</th>
                  <th className="px-2.5 py-1.5 font-medium">Year</th>
                  <th className="px-2.5 py-1.5 font-medium">Authors</th>
                  <th className="px-2.5 py-1.5 font-medium">Source</th>
                  <th className="px-2.5 py-1.5 font-medium">Title</th>
                </tr>
              </thead>
              <tbody>
                {exemptedEntries.map((item) => (
                  <tr key={item.key} className="border-b border-edge/50 last:border-0">
                    <td className="px-2.5 py-1.5 font-mono font-medium text-ink">{item.key}</td>
                    <td className="px-2.5 py-1.5 text-ink-2">{item.year || "—"}</td>
                    <td className="px-2.5 py-1.5 text-ink-2">{item.authors || "—"}</td>
                    <td className="px-2.5 py-1.5 font-mono text-ink-2">{item.source}</td>
                    <td className="px-2.5 py-1.5 text-ink-2">{item.title}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
