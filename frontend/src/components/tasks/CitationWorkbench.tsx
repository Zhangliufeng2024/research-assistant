import { useMemo, useState } from "react";

export type CitationStatus =
  | "verified"
  | "uncertain"
  | "unverified"
  | "retracted"
  | "uncited";

export interface CitationEntry {
  key: string;
  title: string;
  status: CitationStatus;
  detail: string;
}

const STATUS_META: Record<CitationStatus, { label: string; badgeCls: string }> = {
  verified: { label: "已核验", badgeCls: "bg-ok/15 text-ok" },
  uncertain: { label: "存疑", badgeCls: "bg-warn/15 text-warn" },
  unverified: { label: "未核验", badgeCls: "bg-danger/15 text-danger" },
  retracted: { label: "已撤稿", badgeCls: "bg-danger/20 text-danger font-semibold" },
  uncited: { label: "未引用", badgeCls: "bg-surface-2 text-ink-3" },
};

function normalizeStatus(raw: string): CitationStatus {
  const s = raw.trim().toLowerCase();
  if (s.includes("retract") || s.includes("撤稿")) return "retracted";
  if (s.includes("unverified") || s.includes("未核验") || s.includes("fail") || s.includes("missing")) {
    return "unverified";
  }
  if (s.includes("uncertain") || s.includes("存疑") || s.includes("warn") || s.includes("partial")) {
    return "uncertain";
  }
  if (s.includes("uncited") || s.includes("未引用") || s.includes("unused")) return "uncited";
  return "verified";
}

export function parseCitationVerificationReport(markdown: string | null): CitationEntry[] {
  if (!markdown || !markdown.trim()) return [];
  const entries: CitationEntry[] = [];
  const seen = new Set<string>();
  const lines = markdown.split(/\r?\n/);

  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) continue;

    // Markdown table row: | key | status | title/detail | ... |
    if (line.startsWith("|") && line.endsWith("|")) {
      const cells = line
        .slice(1, -1)
        .split("|")
        .map((c) => c.trim());
      if (cells.length < 2) continue;
      if (cells.every((c) => /^[-:]+$/.test(c))) continue;
      const first = cells[0] || "";
      const statusCell = cells[1] || "verified";
      if (/^(key|bib[_ ]?key|citation|引文|编号)$/i.test(first) || /^(status|状态)$/i.test(statusCell)) continue;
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

  return entries;
}

export interface CitationWorkbenchProps {
  citationReport: string | null;
}

export function CitationWorkbench({ citationReport }: CitationWorkbenchProps) {
  const [statusFilter, setStatusFilter] = useState<"all" | CitationStatus>("all");
  const [search, setSearch] = useState("");

  const entries = useMemo(() => parseCitationVerificationReport(citationReport), [citationReport]);

  const counts = useMemo(() => {
    const c: Record<CitationStatus, number> = {
      verified: 0,
      uncertain: 0,
      unverified: 0,
      retracted: 0,
      uncited: 0,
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

  if (entries.length === 0) return null;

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
    </div>
  );
}
