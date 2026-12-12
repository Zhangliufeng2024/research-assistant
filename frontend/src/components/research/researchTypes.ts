export type Overview = { counts: Record<string, number>; uncovered_claims: number };
export type Item = {
  id: string;
  kind: string;
  title: string;
  body: string;
  status: string;
  version: number;
};
export type Claim = {
  id: string;
  text: string;
  status: string;
  confidence: number | null;
  evidence_links: { evidence_id: string; relation: string }[];
};
export type Decision = { id: string; title: string; rationale: string; status: string };
export type MatrixRowCell = {
  evidence_id: string;
  relation: string;
  evidence: { source_anchor: string; excerpt: string; artifact_path?: string | null };
};
export type Matrix = {
  rows: {
    claim: { id: string; text: string; status: string; confidence: number | null };
    cells: MatrixRowCell[];
  }[];
  unlinked_evidence: { id: string; source_anchor: string; excerpt: string }[];
  summary: {
    claims: { total: number; supported: number; uncovered: number; conflicted?: number };
    stale_evidence?: number;
    ready_for_synthesis: boolean;
  };
};
export type EvidenceOption = { id: string; label: string };
export type LinkDraft = { claimId: string; evidenceId: string; relation: "supports" | "contradicts" };
export type SourceRef = { id: string; name: string };

export type RebuttalComment = {
  id: string;
  reviewer: string;
  severity: "Major" | "Minor";
  status: "open" | "addressed" | "verified";
  comment: string;
  linkedClaimId: string;
  changeSummary: string;
  response: string;
};

export type RawRebuttalRow = {
  id: string;
  reviewer?: string;
  severity?: string;
  status?: string;
  comment?: string;
  linked_claim_id?: string;
  linkedClaimId?: string;
  change_summary?: string;
  changeSummary?: string;
  response?: string;
};

export const REBUTTAL_STORAGE_KEY = "ra.rebuttalComments";

export const KIND_LABEL: Record<string, string> = {
  question: "研究问题",
  hypothesis: "假设",
  objective: "目标",
  note: "笔记",
};

export const CLAIM_STATUS_LABEL: Record<string, string> = {
  proposed: "待验证",
  supported: "已支持",
  contested: "有冲突",
  refuted: "已证伪",
};

export const ITEM_STATUS_LABEL: Record<string, string> = {
  active: "进行中",
  resolved: "已解决",
  archived: "已归档",
};

export const DECISION_STATUS_LABEL: Record<string, string> = {
  active: "生效中",
  superseded: "已替代",
  archived: "已归档",
};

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
    linkedClaimId: String(row.linked_claim_id ?? row.linkedClaimId ?? ""),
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

export function parseSourceAnchor(anchor: string): { base: string; page: number } {
  const trimmed = anchor.trim();
  const hashMatch = trimmed.match(/^(.*?)#p(?:age=)?(\d+)$/i);
  if (hashMatch) {
    return { base: hashMatch[1]!.trim(), page: Math.max(1, Number(hashMatch[2]) || 1) };
  }
  const colonMatch = trimmed.match(/^(.*?):(\d+)$/);
  if (colonMatch) {
    return { base: colonMatch[1]!.trim(), page: Math.max(1, Number(colonMatch[2]) || 1) };
  }
  return { base: trimmed, page: 1 };
}

/** 证据下拉选项文案：来源锚点优先，其次摘录（截断），都没有时回退 id 前缀。 */
export function evidenceLabel(item: {
  id?: string;
  source_anchor?: string;
  excerpt?: string;
}): string {
  const anchor = (item.source_anchor || "").trim();
  if (anchor) return anchor;
  const excerpt = (item.excerpt || "").trim();
  if (excerpt) return excerpt.length > 40 ? `${excerpt.slice(0, 40)}…` : excerpt;
  return `证据 ${(item.id ?? "").slice(0, 8) || "?"}`;
}

export function buildRebuttalMarkdown(
  rebuttals: RebuttalComment[],
  claims: Claim[],
): string {
  const lines: string[] = ["# Point-by-Point Response to Reviewers", ""];
  for (const item of rebuttals) {
    const claim = claims.find((c) => c.id === item.linkedClaimId);
    lines.push(`## [${item.reviewer}] (${item.severity}) · Status: ${item.status}`);
    lines.push(`**Reviewer Comment:** ${item.comment}`);
    if (claim) lines.push(`**Linked Claim:** ${claim.text}`);
    if (item.changeSummary) lines.push(`**Manuscript Change:** ${item.changeSummary}`);
    lines.push(`**Author Response:** ${item.response || "_Pending response_"}`);
    lines.push("");
  }
  return lines.join("\n");
}
