// @vitest-environment jsdom
/* T5：投稿前体检 / 论文出厂体检卡展示（严格区分 verified / exempted / unverified / weak）。 */
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  PreSubmissionReportPanel,
  formatPrecheckRate,
  type PrecheckReportLike,
} from "@/components/tasks/PreSubmissionReportPanel";
import { TaskQualityAuditPanel } from "@/components/tasks/TaskQualityAuditPanel";
import { api } from "@/lib/api";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const SAMPLE_REPORT: PrecheckReportLike = {
  schema_version: "precheck-v1",
  kind: "pre_submission_check",
  status: "needs_review",
  status_label: "需人工复核",
  status_reasons: ["存在 2 条豁免引文（未独立核验，不计为通过）", "存在 1 条弱提示（启发式，需人工复核）"],
  categories: {
    verified: 8,
    exempted: 2,
    unverified: 0,
    uncertain: 0,
    network_error: 0,
    retracted: 0,
    weak: 1,
    risks: 0,
  },
  citations: {
    status: "evaluated",
    verification_rate: 0.8,
    exemption_adjusted_rate: 1.0,
    pass_rate_including_uncertain: 1.0,
    total: 10,
    verified: 8,
    exempted_total: 2,
    exemption_cap_exceeded: false,
    counts: { verified: 8, exempted: 2, unverified: 0 },
  },
  claim_grounding: {
    advisory: true,
    note: "主张-证据核验为启发式弱提示，不承诺语义级核验",
    counts: { supported: 1, weak: 1 },
  },
  exempted: [
    { key: "zhang2021", year: 2021, authors: "张三", source: "cjk_no_doi_unindexed", title: "再生骨料研究" },
    { key: "gb51129", year: 2015, authors: "住建部", source: "standard_pattern_unverified", title: "标准条文" },
  ],
  exempted_notice: "豁免条目（exempted）未独立核验，仅按门禁豁免规则从核验分母中排除；豁免不等于通过或已核验。",
  risks: [],
  weak_hints: [{ category: "claim_grounding", message: "[weak] smith2020: 词面重合不足" }],
  warnings: ["图 1 有标题但正文未引用"],
};

describe("PreSubmissionReportPanel · 严格口径展示", () => {
  it("区分 verified / exempted / unverified / weak，且豁免不展示为通过", () => {
    render(<PreSubmissionReportPanel report={SAMPLE_REPORT} title="投稿前体检报告" />);

    expect(screen.getByTestId("precheck-status-badge").textContent).toContain("需人工复核");
    expect(screen.getByTestId("precheck-cat-verified").textContent).toContain("8");
    const exemptedTile = screen.getByTestId("precheck-cat-exempted");
    expect(exemptedTile.textContent).toContain("2");
    expect(exemptedTile.textContent).toContain("未独立核验");
    expect(exemptedTile.textContent).not.toContain("已通过");
    expect(screen.getByTestId("precheck-cat-unverified").textContent).toContain("0");
    expect(screen.getByTestId("precheck-cat-weak").textContent).toContain("1");

    expect(screen.getByTestId("precheck-rate-raw").textContent).toContain("80.0%");
    expect(screen.getByTestId("precheck-rate-adjusted").textContent).toContain("100.0%");
    expect(screen.getByTestId("precheck-rate-uncertain").textContent).toContain("非核验率");

    expect(screen.getByTestId("precheck-exempted-notice").textContent).toContain("未独立核验");
    expect(screen.getByTestId("precheck-exempted-notice").textContent).toContain("不等于通过");

    const exemptedTable = screen.getByTestId("precheck-exempted-table");
    expect(within(exemptedTable).getByText("zhang2021")).toBeTruthy();
    expect(within(exemptedTable).getByText("cjk_no_doi_unindexed")).toBeTruthy();
    expect(exemptedTable.textContent).toContain("未独立核验");

    expect(screen.getByTestId("precheck-weak-hints").textContent).toContain("词面重合不足");
    expect(screen.getByText(/启发式弱提示/)).toBeTruthy();
  });

  it("formatPrecheckRate 处理数值与空值", () => {
    expect(formatPrecheckRate(0.8125)).toBe("81.3%");
    expect(formatPrecheckRate(null)).toBe("—");
    expect(formatPrecheckRate(undefined)).toBe("—");
  });
});

describe("TaskQualityAuditPanel · 论文出厂体检卡", () => {
  it("从 /api/precheck/factory-card 加载同口径体检卡并渲染", async () => {
    const card: PrecheckReportLike = {
      ...SAMPLE_REPORT,
      kind: "factory_card",
      gate_passed: true,
      revision_round: 1,
    };
    const getSpy = vi.spyOn(api, "get").mockImplementation(async (url: string) => {
      if (url.includes("/api/precheck/factory-card/")) {
        return card;
      }
      if (url.includes("gates_report.json")) {
        return {
          kind: "text",
          content: JSON.stringify({ passed: true, revision_round: 1, results: [] }),
          truncated: false,
          size: 64,
        };
      }
      if (url.includes("CITATION_VERIFICATION.md")) {
        return { kind: "text", content: "", truncated: false, size: 0 };
      }
      return {};
    });

    render(
      <TaskQualityAuditPanel
        isPaperWorkflow
        dockRoot="writing_outputs/20261218_120000_paper_abc123"
        dockRefreshKey={0}
        runName="20261218_120000_paper_abc123"
        canRerun={false}
        rfSubTargets={[]}
        runEvents={[]}
        paperDetail={null}
        onOpenRerun={vi.fn()}
      />,
    );

    expect(await screen.findByTestId("pre-submission-report-panel")).toBeTruthy();
    expect(screen.getByText("论文出厂体检卡")).toBeTruthy();
    expect(
      getSpy.mock.calls.some(([url]) =>
        String(url).includes("/api/precheck/factory-card/20261218_120000_paper_abc123"),
      ),
    ).toBe(true);
    expect(screen.getByTestId("precheck-exempted-notice").textContent).toContain("未独立核验");
    expect(screen.getByTestId("precheck-rate-raw").textContent).toContain("80.0%");
  });
});
