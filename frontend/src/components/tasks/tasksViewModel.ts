import type { ActivityEntry, PipelineStageKey, RunEventRecord } from "@/lib/types";

export type StatusFilter = "all" | "active" | "done" | "failed";
export type LogSeverityFilter = "all" | "stage" | "ok" | "warn_err";
export type LogStageFilter = "all" | PipelineStageKey;

export interface SelectionState {
  runName: string | null;
  taskId: string | null;
}

export interface ParsedPlan {
  sections: string[];
  figures: Array<{ name: string; filename?: string }>;
}

export interface SchedulerJob {
  id: string;
  workflow_id: string;
  status: string;
  attempts?: number;
  max_attempts?: number;
  last_error?: string | null;
  created_at?: number;
  task_id?: string | null;
  payload?: { query?: string } | null;
}

export interface NormalizedGateItem {
  key: string;
  label: string;
  passed: boolean;
  severity: string;
  failures: string[];
  details?: Record<string, unknown>;
}

export interface NormalizedGatesReport {
  passed: boolean;
  revisionRound: number;
  results: NormalizedGateItem[];
}

export function canonicalGateKey(rawName: string): string {
  const s = rawName.trim().toLowerCase();
  if (s === "citation" || s === "citations") return "citation";
  if (s === "doc" || s === "document") return "doc";
  if (s === "figure" || s === "figures") return "figure";
  return s || rawName;
}

export function gateDisplayLabel(key: string): string {
  if (key === "citation") return "citation · 引文核验";
  if (key === "doc") return "doc · 文档规范";
  if (key === "figure") return "figure · 图表质量";
  return key;
}

export function normalizeGateEntry(rawName: string, entry: Record<string, unknown>): NormalizedGateItem {
  const key = canonicalGateKey(rawName);
  const failures = Array.isArray(entry.failures)
    ? entry.failures.filter((f): f is string => typeof f === "string" && f.trim().length > 0)
    : [];
  const details =
    entry.details && typeof entry.details === "object" && !Array.isArray(entry.details)
      ? (entry.details as Record<string, unknown>)
      : undefined;
  return {
    key,
    label: gateDisplayLabel(key),
    passed: Boolean(entry.passed),
    severity: typeof entry.severity === "string" ? entry.severity : "blocking",
    failures,
    details,
  };
}

export function normalizeGatesReport(raw: unknown): NormalizedGatesReport | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const obj = raw as Record<string, unknown>;
  const results: NormalizedGateItem[] = [];

  if (Array.isArray(obj.results)) {
    for (const item of obj.results) {
      if (!item || typeof item !== "object" || Array.isArray(item)) continue;
      const rec = item as Record<string, unknown>;
      const rawName = typeof rec.name === "string" ? rec.name.trim() : "";
      if (!rawName) continue;
      results.push(normalizeGateEntry(rawName, rec));
    }
  } else {
    const gateMap =
      obj.gates && typeof obj.gates === "object" && !Array.isArray(obj.gates)
        ? (obj.gates as Record<string, unknown>)
        : obj;
    for (const [k, v] of Object.entries(gateMap)) {
      if (!/^(citations?|doc|document|figures?|latex)$/i.test(k)) continue;
      if (!v || typeof v !== "object" || Array.isArray(v)) continue;
      results.push(normalizeGateEntry(k, v as Record<string, unknown>));
    }
  }

  if (results.length === 0) return null;
  const passed =
    typeof obj.passed === "boolean"
      ? obj.passed
      : results.every((r) => r.passed || r.severity !== "blocking");
  const revisionRound = typeof obj.revision_round === "number" ? obj.revision_round : 0;
  return { passed, revisionRound, results };
}

export function sanitizeSectionToken(raw: string): string {
  return raw.replace(/[^\p{L}\p{N}_.\-]/gu, "_");
}

export function looseSectionToken(raw: string): string {
  return raw
    .trim()
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, "_")
    .replace(/^_+|_+$/g, "");
}

export function extractCitationBlameTargets(
  report: NormalizedGatesReport | null,
  availableSubTargets: Array<{ target: string; kind: string }>,
): string[] | null {
  if (!report) return null;
  const citationGate = report.results.find((g) => g.key === "citation" && !g.passed);
  if (!citationGate?.details) return null;
  const blameRouting = citationGate.details.blame_routing;
  if (!blameRouting || typeof blameRouting !== "object" || Array.isArray(blameRouting)) {
    return null;
  }
  const sectionTargets = availableSubTargets
    .filter((s) => s.kind === "section")
    .map((s) => s.target);
  const targets = new Set<string>();
  for (const files of Object.values(blameRouting as Record<string, unknown>)) {
    if (!Array.isArray(files)) continue;
    for (const f of files) {
      if (typeof f !== "string") continue;
      const base = f.trim().split(/[\\/]/).pop() ?? "";
      const m = /^bib_(.+)\.bib$/i.exec(base);
      if (!m?.[1]) continue;
      const rawSection = m[1].trim();
      if (!rawSection) continue;
      const candidate = `research_${rawSection}`;
      if (sectionTargets.length === 0) {
        targets.add(candidate);
        continue;
      }
      const rawSanitized = sanitizeSectionToken(rawSection);
      const rawLoose = looseSectionToken(rawSection);
      const matched =
        sectionTargets.find((t) => t === candidate) ??
        sectionTargets.find(
          (t) => sanitizeSectionToken(t.replace(/^research_/, "")) === rawSanitized,
        ) ??
        sectionTargets.find(
          (t) => looseSectionToken(t.replace(/^research_/, "")) === rawLoose,
        );
      if (matched) {
        targets.add(matched);
      }
    }
  }
  return targets.size > 0 ? Array.from(targets) : null;
}

export function summarizeCitationVerification(md: string): string {
  const lines = md
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l && !l.startsWith("#") && !/^[-|:=]+$/.test(l));
  if (lines.length === 0) return "";
  const first = lines[0]!;
  return first.length > 100 ? `${first.slice(0, 100)}…` : first;
}

export const RUN_BADGE: Record<string, string> = {
  queued: "bg-surface-2 text-ink-3",
  running: "bg-warn/10 text-warn",
  stopping: "bg-warn/10 text-warn",
  complete: "bg-ok/10 text-ok",
  failed: "bg-danger/10 text-danger",
  cancelled: "bg-surface-2 text-ink-3",
  interrupted: "bg-warn/10 text-warn",
  legacy: "bg-surface-2 text-ink-3",
};

export const KIND_COLOR: Record<string, string> = {
  ok: "text-ok",
  err: "text-danger",
  warn: "text-warn",
  info: "text-ink-2",
  stage: "text-accent font-medium",
  log: "text-ink-2",
  text: "text-ink",
};

export function runNameFromOutputDir(outputDir: string | null | undefined): string | null {
  if (!outputDir) return null;
  const norm = outputDir.trim().replace(/\\/g, "/").replace(/\/+$/, "");
  const last = norm.split("/").pop();
  return last || null;
}

export function classifyEventStage(kind: string): PipelineStageKey | undefined {
  if (kind.includes("plan")) return "plan";
  if (kind.includes("research") || kind.includes("figure")) return "research_figures";
  if (kind.includes("assemble") || kind.includes("writing")) return "assemble";
  if (kind.includes("gate") || kind.includes("review") || kind.includes("revision")) return "gates";
  if (kind.includes("finalize") || kind.includes("compilation")) return "finalize";
  return undefined;
}

export function classifyActivityStage(entry: ActivityEntry): PipelineStageKey | undefined {
  const txt = entry.text.toLowerCase();
  if (/规划|planning|\bplan\b/.test(txt)) return "plan";
  if (/研究|调研|图表|figure|research/.test(txt)) return "research_figures";
  if (/组装|写作|writing|assemble/.test(txt)) return "assemble";
  if (/门控|质量门|修订|gates|review|revision/.test(txt)) return "gates";
  if (/定稿|编译|finalize|compilation|完成/.test(txt)) return "finalize";
  return undefined;
}

export function mapRunEventsToActivity(
  events: RunEventRecord[],
): Array<ActivityEntry & { stage?: PipelineStageKey }> {
  return events.map((ev) => {
    const t = typeof ev.ts === "number" ? ev.ts * 1000 : Date.now();
    const kind = String(ev.kind || "event");
    const data = ev.data || {};
    const stage = classifyEventStage(kind);
    if (kind === "stage_invalidated") {
      return {
        t,
        kind: "warn",
        text: `↻ 从阶段「${String(data.start_from_stage || "")}」重跑（已清理 ${Array.isArray(data.removed_keys) ? data.removed_keys.length : 0} 项下游缓存）`,
        stage: classifyEventStage(String(data.start_from_stage || "")),
      };
    }
    if (kind.startsWith("stage_")) {
      const dur = typeof data.duration_seconds === "number" ? ` · ${data.duration_seconds.toFixed(1)}s` : "";
      const tok = typeof data.tokens === "number" ? ` · ${data.tokens} tok` : "";
      const stopReason = data.stop_reason ? ` (${String(data.stop_reason)})` : "";
      const isErr = data.stop_reason === "error";
      return {
        t,
        kind: isErr ? "err" : "stage",
        text: `${kind.replace(/^stage_/, "")}${stopReason}${dur}${tok}`,
        stage,
      };
    }
    const msg =
      typeof data.message === "string"
        ? data.message
        : typeof data.error === "string"
          ? data.error
          : JSON.stringify(data);
    return {
      t,
      kind: /error|fail/i.test(kind) ? "err" : /warn/i.test(kind) ? "warn" : "log",
      text: `${kind}: ${msg.slice(0, 220)}`,
      stage,
    };
  });
}
