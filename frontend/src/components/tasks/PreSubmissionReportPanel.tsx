import type { ReactNode } from "react";

export interface PrecheckRiskItem {
  category?: string;
  message?: string;
  source?: string;
}

export interface PrecheckExemptedEntry {
  key?: string;
  year?: string | number;
  authors?: string;
  source?: string;
  title?: string;
}

export interface PrecheckCitations {
  status?: string;
  reason?: string;
  verification_rate?: number | null;
  exemption_adjusted_rate?: number | null;
  pass_rate_including_uncertain?: number | null;
  total?: number;
  verified?: number;
  exempted_total?: number;
  exemption_cap_exceeded?: boolean;
  counts?: Record<string, number>;
  exempted_entries?: PrecheckExemptedEntry[];
  failures?: string[];
}

export interface PrecheckReportLike {
  schema_version?: string;
  kind?: string;
  status?: string;
  status_label?: string;
  status_reasons?: string[];
  gate_passed?: boolean;
  revision_round?: number;
  categories?: Record<string, number>;
  citations?: PrecheckCitations;
  document?: {
    gate_passed?: boolean;
    failures?: string[];
    placeholders?: number;
  };
  claim_grounding?: {
    advisory?: boolean;
    note?: string;
    counts?: Record<string, number>;
  };
  exempted?: PrecheckExemptedEntry[];
  exempted_notice?: string;
  risks?: PrecheckRiskItem[];
  weak_hints?: PrecheckRiskItem[];
  warnings?: string[];
  limitations?: string[];
}

export function formatPrecheckRate(value: unknown): string {
  if (typeof value === "number" && Number.isFinite(value)) {
    return `${(value * 100).toFixed(1)}%`;
  }
  return "—";
}

const STATUS_STYLE: Record<string, { badge: string; label: string }> = {
  blocked: { badge: "bg-danger/10 text-danger", label: "存在阻断风险" },
  needs_review: { badge: "bg-warn/15 text-warn", label: "需人工复核" },
  no_issues_detected: { badge: "bg-ok/10 text-ok", label: "未发现明显问题" },
};

const DEFAULT_EXEMPTED_NOTICE =
  "豁免条目（exempted）未独立核验，仅按门禁豁免规则从核验分母中排除；豁免不等于通过或已核验。";

function CategoryTile({
  testId,
  label,
  value,
  hint,
  tone,
}: {
  testId: string;
  label: string;
  value: number;
  hint: string;
  tone: string;
}) {
  return (
    <div
      data-testid={testId}
      className="rounded-xl border border-edge bg-canvas px-3 py-2 text-[12px]"
    >
      <div className="flex items-baseline justify-between gap-2">
        <span className="font-medium text-ink-2">{label}</span>
        <span className={`text-[15px] font-semibold ${tone}`}>{value}</span>
      </div>
      <div className="mt-0.5 text-[11px] text-ink-3">{hint}</div>
    </div>
  );
}

function ReportList({
  testId,
  items,
  empty,
  className,
}: {
  testId: string;
  items: PrecheckRiskItem[];
  empty: string;
  className: string;
}): ReactNode {
  if (items.length === 0) {
    return (
      <p data-testid={testId} className="text-[12px] text-ink-3">
        {empty}
      </p>
    );
  }
  return (
    <ul data-testid={testId} className="space-y-1 text-[12px]">
      {items.map((item, idx) => (
        <li
          key={`${item.category ?? "item"}-${idx}`}
          className={`rounded-lg border px-2.5 py-1.5 ${className}`}
        >
          <span className="mr-1 font-medium">[{item.category ?? "item"}]</span>
          <span>{item.message ?? ""}</span>
        </li>
      ))}
    </ul>
  );
}

export interface PreSubmissionReportPanelProps {
  report: PrecheckReportLike | null;
  title?: string;
  loading?: boolean;
  error?: string | null;
}

/**
 * 投稿前体检 / 论文出厂体检卡展示组件。
 * 严格区分 verified / exempted / unverified / weak：豁免条目一律标注「未独立核验」，
 * 绝不展示为通过或已核验。
 */
export function PreSubmissionReportPanel({
  report,
  title = "投稿前体检报告",
  loading = false,
  error = null,
}: PreSubmissionReportPanelProps) {
  if (loading) {
    return (
      <section
        data-testid="pre-submission-report-panel"
        className="rounded-2xl border border-edge bg-surface p-4 text-[12px] text-ink-3 shadow-card"
      >
        {title}加载中…
      </section>
    );
  }
  if (error) {
    return (
      <section
        data-testid="pre-submission-report-panel"
        className="rounded-2xl border border-edge bg-surface p-4 text-[12px] text-ink-3 shadow-card"
      >
        {title}暂不可用：{error}
      </section>
    );
  }
  if (!report) return null;

  const categories = report.categories ?? {};
  const citations = report.citations ?? {};
  const exempted = report.exempted ?? citations.exempted_entries ?? [];
  const risks = report.risks ?? [];
  const weakHints = report.weak_hints ?? [];
  const status = report.status ?? "needs_review";
  const statusMeta = STATUS_STYLE[status] ?? {
    badge: "bg-surface-2 text-ink-2",
    label: report.status_label ?? "待复核",
  };
  const statusLabel = report.status_label ?? statusMeta.label;
  const exemptedCount = Number(
    categories.exempted ?? citations.exempted_total ?? exempted.length ?? 0,
  );
  const showExemptedNotice =
    exemptedCount > 0 || Boolean(report.exempted_notice) || exempted.length > 0;

  return (
    <section
      data-testid="pre-submission-report-panel"
      className="rounded-2xl border border-edge bg-surface p-4 shadow-card"
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <h3 className="text-[13px] font-semibold text-ink">{title}</h3>
          <span
            data-testid="precheck-status-badge"
            className={`rounded-md px-2 py-0.5 text-[11px] font-medium ${statusMeta.badge}`}
          >
            {statusLabel}
          </span>
          {typeof report.revision_round === "number" && report.revision_round > 0 && (
            <span className="text-[11px] text-ink-3">第 {report.revision_round} 轮修订</span>
          )}
        </div>
        {typeof report.gate_passed === "boolean" && (
          <span className="text-[11px] text-ink-3">
            流水线门禁：{report.gate_passed ? "通过" : "未通过"}
          </span>
        )}
      </div>

      {report.status_reasons && report.status_reasons.length > 0 && (
        <p data-testid="precheck-status-reasons" className="mb-3 text-[12px] text-ink-2">
          {report.status_reasons.join("；")}
        </p>
      )}

      <div className="mb-3 grid grid-cols-2 gap-2 sm:grid-cols-5">
        <CategoryTile
          testId="precheck-cat-verified"
          label="已核验 verified"
          value={Number(categories.verified ?? 0)}
          hint="仅真正通过核验"
          tone="text-ok"
        />
        <CategoryTile
          testId="precheck-cat-exempted"
          label="豁免 exempted（未独立核验）"
          value={exemptedCount}
          hint="不计为通过"
          tone="text-warn"
        />
        <CategoryTile
          testId="precheck-cat-unverified"
          label="未核验 unverified"
          value={Number(categories.unverified ?? 0)}
          hint="核验未通过"
          tone="text-danger"
        />
        <CategoryTile
          testId="precheck-cat-weak"
          label="弱提示 weak"
          value={Number(categories.weak ?? weakHints.length)}
          hint="启发式，需人工复核"
          tone="text-ink-2"
        />
        <CategoryTile
          testId="precheck-cat-risks"
          label="风险项 risks"
          value={Number(categories.risks ?? risks.length)}
          hint="阻断/失败项"
          tone="text-danger"
        />
      </div>

      {citations.status !== "not_available" && citations.verification_rate !== undefined && (
        <div
          data-testid="precheck-rates"
          className="mb-3 grid gap-1 rounded-xl border border-edge/70 bg-canvas px-3 py-2 text-[12px] text-ink-2 sm:grid-cols-3"
        >
          <div data-testid="precheck-rate-raw">
            原始核验率（verified / total）：
            <span className="font-medium text-ink">
              {formatPrecheckRate(citations.verification_rate)}
            </span>
          </div>
          <div data-testid="precheck-rate-adjusted">
            豁免调整后通过率（门禁阈值口径）：
            <span className="font-medium text-ink">
              {formatPrecheckRate(citations.exemption_adjusted_rate)}
            </span>
          </div>
          <div data-testid="precheck-rate-uncertain">
            含存疑通过率（非核验率）：
            <span className="font-medium text-ink">
              {formatPrecheckRate(citations.pass_rate_including_uncertain)}
            </span>
          </div>
        </div>
      )}
      {citations.status === "not_available" && (
        <p className="mb-3 text-[12px] text-ink-3">
          引文核验未执行：{citations.reason ?? "未提供 .bib 或参考文献条目"}
        </p>
      )}

      {showExemptedNotice && (
        <div
          data-testid="precheck-exempted-notice"
          className="mb-3 rounded-xl border border-warn/30 bg-warn/10 px-3 py-2 text-[12px] text-ink"
        >
          {report.exempted_notice ?? DEFAULT_EXEMPTED_NOTICE}
        </div>
      )}

      {exempted.length > 0 && (
        <div data-testid="precheck-exempted-table" className="mb-3 overflow-x-auto">
          <div className="mb-1 text-[12px] font-medium text-ink-2">
            豁免条目 ({exempted.length}) — 未独立核验
          </div>
          <table className="w-full border-collapse text-left text-[11px]">
            <thead>
              <tr className="border-b border-edge text-ink-3">
                <th className="py-1 pr-2 font-medium">Bib Key</th>
                <th className="py-1 pr-2 font-medium">Year</th>
                <th className="py-1 pr-2 font-medium">Source</th>
                <th className="py-1 font-medium">Title</th>
              </tr>
            </thead>
            <tbody>
              {exempted.map((entry, idx) => (
                <tr key={`${entry.key ?? "ex"}-${idx}`} className="border-b border-edge/50">
                  <td className="py-1 pr-2 font-mono text-ink-2">{entry.key ?? "—"}</td>
                  <td className="py-1 pr-2 text-ink-2">{entry.year ?? "—"}</td>
                  <td className="py-1 pr-2 text-ink-3">{entry.source ?? "—"}</td>
                  <td className="py-1 text-ink-2">{entry.title ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="mb-3">
        <div className="mb-1 text-[12px] font-semibold text-ink">风险项 ({risks.length})</div>
        <ReportList
          testId="precheck-risks"
          items={risks}
          empty="未发现风险项。"
          className="border-danger/30 bg-danger/5 text-ink"
        />
      </div>

      <div>
        <div className="mb-1 flex items-center justify-between gap-2">
          <span className="text-[12px] font-semibold text-ink">
            弱提示 ({weakHints.length})
          </span>
          <span className="text-[11px] text-ink-3">
            {report.claim_grounding?.note ??
              "启发式弱提示（含主张-证据词共现/数值比对），不构成语义级核验"}
          </span>
        </div>
        <ReportList
          testId="precheck-weak-hints"
          items={weakHints}
          empty="无弱提示。"
          className="border-warn/30 bg-warn/5 text-ink-2"
        />
      </div>

      {report.warnings && report.warnings.length > 0 && (
        <details className="mt-3 rounded-xl border border-edge/60 bg-canvas px-3 py-2">
          <summary className="cursor-pointer select-none text-[12px] font-medium text-ink-2">
            警告 ({report.warnings.length})
          </summary>
          <ul className="mt-1 list-disc space-y-1 pl-4 text-[11px] text-ink-2">
            {report.warnings.map((warning, idx) => (
              <li key={idx}>{warning}</li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}

export default PreSubmissionReportPanel;
