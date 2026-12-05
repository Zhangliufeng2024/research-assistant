// @vitest-environment jsdom
/* Phase 6 学术能力前端测试：
 * - SourcesView：上传表格数据（.csv）后自动调用 POST /api/analysis/profile 展示「数据集自动画像卡片」（含 fail-open 降级）；
 * - SourcesView：可折叠「导入论文并同步 .bib」表单调用 POST /api/sources/import-paper、弹出含 bib_key 的 toast 并刷新列表；
 * - IdeaExecuteModal：新增「期刊返修 / 审稿回复（rebuttal）」工作流选项并可正常选中启动。
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { IdeaExecuteModal } from "@/components/chat/IdeaExecuteModal";
import { useToastStore } from "@/stores/toastStore";
import { renderWithRouter } from "@/test/domTestUtils";
import { SourcesView } from "@/views/SourcesView";

const origFetch = globalThis.fetch;

function jsonResp(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers({ "content-type": "application/json" }),
    json: async () => body,
    text: async () => JSON.stringify(body),
  } as unknown as Response;
}

function resetToasts() {
  for (const t of useToastStore.getState().toasts) {
    useToastStore.getState().dismiss(t.id);
  }
}

beforeEach(() => {
  localStorage.clear();
  resetToasts();
});

afterEach(() => {
  cleanup();
  globalThis.fetch = origFetch;
  localStorage.clear();
  resetToasts();
  vi.restoreAllMocks();
});

describe("SourcesView · 数据集自动画像与论文 .bib 导入", () => {
  it("上传 CSV 后自动调用 /api/analysis/profile 并渲染数据集自动画像卡片", async () => {
    const profileCalls: unknown[] = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/sources") {
        return jsonResp([{ id: "s-csv", name: "experiment.csv", kind: "csv", chunks: 1 }]);
      }
      if (url === "/api/sources/upload") {
        return jsonResp({
          ok: true,
          sources: [{ id: "s-csv", name: "experiment.csv", kind: "csv", chunks: 1 }],
        });
      }
      if (url === "/api/analysis/profile") {
        profileCalls.push(init?.body ? JSON.parse(String(init.body)) : null);
        return jsonResp({
          name: "experiment.csv",
          row_count: 120,
          column_count: 3,
          columns: [
            { name: "load_kn", dtype: "float64", missing_count: 2, min: 10.5, mean: 48.25, max: 99.0 },
            { name: "cycle", dtype: "int64", missing_count: 0, min: 1, mean: 15, max: 30 },
            { name: "specimen", dtype: "object", missing_count: 1 },
          ],
        });
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    const { container } = renderWithRouter(<SourcesView />);
    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    expect(input.getAttribute("accept")).toContain(".csv");
    expect(input.getAttribute("accept")).toContain(".parquet");

    const file = new File(["load_kn,cycle,specimen\n10.5,1,A\n"], "experiment.csv", { type: "text/csv" });
    fireEvent.change(input, { target: { files: [file] } });

    const card = await screen.findByTestId("dataset-profile-card");
    expect(profileCalls).toHaveLength(1);
    expect(within(card).getByText("数据集自动画像卡片")).toBeTruthy();
    expect(within(card).getByText("experiment.csv")).toBeTruthy();
    expect(within(card).getByText("120 × 3")).toBeTruthy();
    expect(within(card).getByText("load_kn")).toBeTruthy();
    expect(within(card).getByText("float64")).toBeTruthy();
    expect(within(card).getByText("2")).toBeTruthy();
    expect(within(card).getByText("10.5 / 48.25 / 99")).toBeTruthy();
    expect(within(card).getByText("specimen")).toBeTruthy();
    expect(within(card).getByText("object")).toBeTruthy();
  });

  it("画像接口失败时 fail-open 不影响资料上传与列表刷新", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/sources") return jsonResp([]);
      if (url === "/api/sources/upload") {
        return jsonResp({ sources: [{ id: "s-tsv", name: "metrics.tsv", kind: "tsv", chunks: 1 }] });
      }
      if (url === "/api/analysis/profile") {
        return jsonResp({ detail: "profiler unavailable" }, 500);
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    const { container } = renderWithRouter(<SourcesView />);
    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    const file = new File(["a\tb\n1\t2\n"], "metrics.tsv", { type: "text/tab-separated-values" });
    fireEvent.change(input, { target: { files: [file] } });

    await waitFor(() => expect(screen.getByText(/已导入 1 份资料/)).toBeTruthy());
    expect(screen.queryByTestId("dataset-profile-card")).toBeNull();
  });

  it("展开「导入论文并同步 .bib」提交后弹出含 bib_key 的 toast 并刷新资料列表", async () => {
    let imported = false;
    const importPayloads: Array<Record<string, unknown>> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/sources") {
        return jsonResp(
          imported
            ? [{ id: "s-paper", name: "Deep Seismic Modeling.pdf", kind: "pdf", chunks: 12 }]
            : [],
        );
      }
      if (url === "/api/sources/import-paper") {
        importPayloads.push(JSON.parse(String(init?.body)));
        imported = true;
        return jsonResp({ ok: true, bib_key: "smith2024deep", source_id: "s-paper" });
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    renderWithRouter(<SourcesView />);
    await waitFor(() => expect(screen.getByText("尚未导入资料。")).toBeTruthy());

    const toggle = screen.getByRole("button", { name: /导入论文并同步 \.bib/ });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");

    fireEvent.change(screen.getByLabelText("论文标题"), { target: { value: "Deep Seismic Modeling" } });
    fireEvent.change(screen.getByLabelText("作者"), { target: { value: "Alice Smith, Bob Lee" } });
    fireEvent.change(screen.getByLabelText("年份"), { target: { value: "2024" } });
    fireEvent.change(screen.getByLabelText("DOI"), { target: { value: "10.1000/seismic.2024" } });
    fireEvent.change(screen.getByLabelText("OA PDF 链接"), { target: { value: "https://example.org/deep.pdf" } });

    fireEvent.click(screen.getByRole("button", { name: /确认导入并同步 \.bib/ }));

    await waitFor(() => expect(importPayloads).toHaveLength(1));
    expect(importPayloads[0]).toEqual({
      title: "Deep Seismic Modeling",
      authors: "Alice Smith, Bob Lee",
      year: 2024,
      doi: "10.1000/seismic.2024",
      oa_pdf_url: "https://example.org/deep.pdf",
    });

    await waitFor(() => {
      const toasts = useToastStore.getState().toasts;
      expect(toasts.some((t) => t.kind === "success" && t.message.includes("smith2024deep"))).toBe(true);
    });
    expect(await screen.findByText("Deep Seismic Modeling.pdf")).toBeTruthy();
  });
});

describe("IdeaExecuteModal · rebuttal 工作流选项", () => {
  it("展示「期刊返修 / 审稿回复」选项并可选择 rebuttal 启动", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/brief")) {
        return jsonResp({
          ok: true,
          title: "响应审稿意见第一轮",
          goal: "逐条回应审稿人提出的方法与实验问题",
          workflow_id: "paper",
          reason: "涉及论文修改",
          attachments: [],
          used_llm: true,
        });
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    const onLaunch = vi.fn(async () => {});
    const onClose = vi.fn();
    render(
      <IdeaExecuteModal
        open
        sessionId="s-reb"
        draftMessages={[{ role: "user", content: "整理审稿人意见并准备返修" }]}
        pendingAttachments={[]}
        taskBusy={false}
        onClose={onClose}
        onLaunch={onLaunch}
      />,
    );

    const groups = await screen.findByTestId("primary-intent-groups");
    const rebuttalBtn = within(groups).getByRole("button", { name: /期刊返修 \/ 审稿回复/ });
    expect(rebuttalBtn.getAttribute("data-workflow-id")).toBe("rebuttal");

    fireEvent.click(rebuttalBtn);
    expect(rebuttalBtn.getAttribute("aria-pressed")).toBe("true");

    fireEvent.click(screen.getByRole("button", { name: /立即启动执行/ }));
    await waitFor(() => expect(onLaunch).toHaveBeenCalledOnce());
    expect(onLaunch).toHaveBeenCalledWith(
      expect.objectContaining({
        workflowId: "rebuttal",
      }),
    );
    expect(onClose).toHaveBeenCalledOnce();
  });
});
