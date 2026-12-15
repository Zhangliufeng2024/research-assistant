export type RebuttalComment = {
  id: string;
  reviewer: string;
  severity: "Major" | "Minor";
  status: "open" | "addressed" | "verified";
  comment: string;
  changeSummary: string;
  response: string;
};

export type RawRebuttalRow = {
  id: string;
  reviewer?: string;
  severity?: string;
  status?: string;
  comment?: string;
  change_summary?: string;
  changeSummary?: string;
  response?: string;
};

export const REBUTTAL_STORAGE_KEY = "ra.rebuttalComments";

export function errText(e: unknown): string {
  return e instanceof Error ? e.message : "未知错误";
}

export function normalizeRebuttalRow(row: RawRebuttalRow): RebuttalComment {
  return {
    id: String(row.id),
    reviewer: String(row.reviewer || "R1"),
    severity: row.severity === "Minor" ? "Minor" : "Major",
    status:
      row.status === "addressed" || row.status === "verified" ? row.status : "open",
    comment: String(row.comment || ""),
    changeSummary: String(row.change_summary ?? row.changeSummary ?? ""),
    response: String(row.response || ""),
  };
}

export function loadLegacyRebuttalComments(): RebuttalComment[] {
  try {
    const raw = localStorage.getItem(REBUTTAL_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed)
      ? (parsed as RawRebuttalRow[])
          .filter((r) => r && typeof r.comment === "string" && r.comment.trim())
          .map(normalizeRebuttalRow)
      : [];
  } catch {
    return [];
  }
}

export function buildRebuttalMarkdown(rebuttals: RebuttalComment[]): string {
  const lines: string[] = ["# Point-by-Point Response to Reviewers", ""];
  for (const item of rebuttals) {
    lines.push(`## [${item.reviewer}] (${item.severity}) · Status: ${item.status}`);
    lines.push(`**Reviewer Comment:** ${item.comment}`);
    if (item.changeSummary) lines.push(`**Manuscript Change:** ${item.changeSummary}`);
    lines.push(`**Author Response:** ${item.response || "_Pending response_"}`);
    lines.push("");
  }
  return lines.join("\n");
}
