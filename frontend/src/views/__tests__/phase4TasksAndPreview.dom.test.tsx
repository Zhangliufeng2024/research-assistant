// @vitest-environment jsdom
/* Phase 4：TasksView 合并后台任务队列 + 质量门控/引文审计面板，以及 FilePreview .docx Markdown 富文本预览。 */
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FilePreview } from "@/components/chat/FilePreview";
import { emptyTask } from "@/lib/protocolTask";
import { useTaskStore } from "@/stores/taskStore";
import { useToastStore } from "@/stores/toastStore";
import { useUiStore } from "@/stores/uiStore";
import { renderWithRouter } from "@/test/domTestUtils";
import { TasksView } from "@/views/TasksView";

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
  Object.defineProperty(document, "hidden", { configurable: true, value: false });
  useUiStore.setState({
    paletteOpen: false,
    sessionDrawerOpen: false,
    inspectorDrawerOpen: false,
    railCollapsed: false,
    inspectorOpen: false,
    wideLayout: true,
    composerFocusTick: 0,
  });
  useTaskStore.setState({
    conn: "idle",
    task: emptyTask(),
    lastSeq: 0,
    runs: [],
    runsLoading: false,
    durableTasks: [],
    durableLoading: false,
    workflows: [],
    workflowsLoading: false,
    refreshRuns: vi.fn(async () => {}),
    refreshDurableTasks: vi.fn(async () => {}),
    refreshWorkflows: vi.fn(async () => {}),
  });
});

afterEach(() => {
  cleanup();
  globalThis.fetch = origFetch;
  localStorage.clear();
  resetToasts();
  vi.useRealTimers();
  vi.restoreAllMocks();
  Object.defineProperty(document, "hidden", { configurable: true, value: false });
});

describe("TasksView · 合并后台任务队列", () => {
  it("渲染折叠摘要计数，展开后展示任务详情并对失败任务点击「重试」触发 POST retry 并立即刷新", async () => {
    let retried = false;
    const calls: Array<{ url: string; method: string }> = [];

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      calls.push({ url, method });

      if (url === "/api/scheduler/jobs" && method === "GET") {
        return jsonResp([
          {
            id: "job-q-1",
            workflow_id: "research_sprint",
            status: "queued",
            last_error: "",
            payload: { query: "锂电池固态电解质综述" },
          },
          {
            id: "job-r-1",
            workflow_id: "data_analysis",
            status: "running",
            last_error: "",
            payload: { query: "电化学阻抗谱拟合" },
          },
          {
            id: "job-fail-1",
            workflow_id: "paper",
            status: retried ? "queued" : "failed",
            last_error: retried ? "" : "OpenAlex 请求超时 (504)",
            payload: { query: "钙钛矿光伏效率演化分析" },
          },
        ]);
      }

      if (url === "/api/scheduler/jobs/job-fail-1/retry" && method === "POST") {
        retried = true;
        return jsonResp({ id: "job-retry-2", status: "queued" });
      }

      return jsonResp({});
    }) as typeof globalThis.fetch;

    renderWithRouter(<TasksView />);

    const drawer = await screen.findByTestId("scheduler-queue-drawer");
    expect(drawer.textContent).toContain("后台任务队列 (3)");
    await waitFor(() => {
      expect(drawer.textContent).toContain("排队 1");
      expect(drawer.textContent).toContain("运行 1");
      expect(drawer.textContent).toContain("失败 1");
    });

    // 默认折叠：展开后显示任务、错误信息与「重试」按钮
    expect(screen.queryByText("OpenAlex 请求超时 (504)")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /后台任务队列/ }));

    expect(await screen.findByText("OpenAlex 请求超时 (504)")).toBeTruthy();
    expect(screen.getByText("钙钛矿光伏效率演化分析")).toBeTruthy();

    const retryBtn = screen.getByRole("button", { name: "重试" });
    fireEvent.click(retryBtn);

    await waitFor(() =>
      expect(
        calls.some(
          (c) => c.url === "/api/scheduler/jobs/job-fail-1/retry" && c.method === "POST",
        ),
      ).toBe(true),
    );

    await waitFor(() => {
      expect(drawer.textContent).toContain("排队 2");
      expect(drawer.textContent).toContain("失败 0");
    });
    expect(
      useToastStore.getState().toasts.some((t) => t.kind === "success" && t.message.includes("队列")),
    ).toBe(true);
  });
});

describe("TasksView · 质量门控与引文审计面板", () => {
  it("选中论文运行时解析 gates_report.json 与 CITATION_VERIFICATION.md，渲染状态徽标、失败原因并支持定向重跑修复", async () => {
    useTaskStore.setState({
      runs: [
        {
          name: "paper-run-1",
          query: "固态电池界面演进",
          mode: "pipeline",
          status: "failed",
          stage: "gates",
          created_at: 100,
          updated_at: 200,
          paper: null,
        },
      ],
      durableTasks: [
        {
          id: "task-paper-1",
          query: "固态电池界面演进",
          mode: "pipeline",
          workflow_id: "paper",
          status: "failed",
          created_at: 100,
          updated_at: 200,
          output_dir: "writing_outputs/paper-run-1",
        },
      ],
    });

    const gatesReportJson = {
      passed: false,
      revision_round: 1,
      results: [
        {
          name: "citations",
          passed: false,
          severity: "blocking",
          failures: ["UNVERIFIED [smith2025] 'Nonexistent Study' — replace with a real paper"],
        },
        {
          name: "document",
          passed: true,
          severity: "blocking",
          failures: [],
        },
        {
          name: "figures",
          passed: true,
          severity: "blocking",
          failures: [],
        },
      ],
    };

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/scheduler/jobs") return jsonResp([]);
      if (url.startsWith("/api/papers/")) {
        return jsonResp({
          name: "paper-run-1",
          topic: "固态电池界面演进",
          date: "2026-12-05",
          status: "partial",
          title: "固态电池界面演进综述",
          word_count: 3200,
          figures_count: 2,
          citations_count: 15,
          files: { figures: [] },
          summary_content: "摘要内容",
          progress_content: "",
        });
      }
      if (url.includes("/events")) return jsonResp({ total: 0, events: [] });
      if (url.includes("gates_report.json")) {
        return jsonResp({ kind: "text", content: JSON.stringify(gatesReportJson), truncated: false, size: 300 });
      }
      if (url.includes("CITATION_VERIFICATION.md")) {
        return jsonResp({
          kind: "text",
          content: "# Citation Verification\n\nVerified 14/15 entries; 1 unverified key: smith2025",
          truncated: false,
          size: 80,
        });
      }
      if (url.includes("plan.json")) {
        return jsonResp({ detail: "not found" }, 404);
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    renderWithRouter(<TasksView />);

    const citationPill = await screen.findByTestId("gate-pill-citation");
    const docPill = screen.getByTestId("gate-pill-doc");
    const figurePill = screen.getByTestId("gate-pill-figure");

    expect(citationPill.textContent).toContain("未通过");
    expect(docPill.textContent).toContain("通过");
    expect(figurePill.textContent).toContain("通过");

    expect(
      screen.getByText(/UNVERIFIED \[smith2025\] 'Nonexistent Study'/),
    ).toBeTruthy();
    expect(screen.getByText(/CITATION_VERIFICATION\.md/)).toBeTruthy();

    // 引文门控失败时，点击「定向重跑修复」应打开 StageRerunModal 并预选「调研与制图」阶段
    const fixBtn = screen.getByRole("button", { name: "定向重跑修复" });
    fireEvent.click(fixBtn);
    expect(await screen.findByRole("dialog", { name: "确认重跑：调研与制图" })).toBeTruthy();
  });

  it("仅文档/图表门控失败时，「定向重跑修复」打开 StageRerunModal 预选「门控」阶段且忽略 404 引文报告", async () => {
    useTaskStore.setState({
      runs: [
        {
          name: "paper-run-2",
          query: "热电材料优化",
          mode: "pipeline",
          status: "failed",
          stage: "gates",
          created_at: 100,
          updated_at: 200,
          paper: null,
        },
      ],
      durableTasks: [
        {
          id: "task-paper-2",
          query: "热电材料优化",
          mode: "pipeline",
          workflow_id: "paper",
          status: "failed",
          created_at: 100,
          updated_at: 200,
          output_dir: "writing_outputs/paper-run-2",
        },
      ],
    });

    const gatesReportJson = {
      passed: false,
      revision_round: 0,
      results: [
        { name: "citations", passed: true, severity: "blocking", failures: [] },
        { name: "document", passed: false, severity: "blocking", failures: ["缺少结论章节"] },
      ],
    };

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/scheduler/jobs") return jsonResp([]);
      if (url.startsWith("/api/papers/")) {
        return jsonResp({
          name: "paper-run-2",
          topic: "热电材料优化",
          date: "2026-12-05",
          status: "partial",
          title: "热电材料优化研究",
          word_count: 1800,
          figures_count: 0,
          citations_count: 8,
          files: { figures: [] },
          summary_content: "",
          progress_content: "",
        });
      }
      if (url.includes("/events")) return jsonResp({ total: 0, events: [] });
      if (url.includes("gates_report.json")) {
        return jsonResp({ kind: "text", content: JSON.stringify(gatesReportJson), truncated: false, size: 200 });
      }
      if (url.includes("CITATION_VERIFICATION.md") || url.includes("plan.json")) {
        return jsonResp({ detail: "文件不存在" }, 404);
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    renderWithRouter(<TasksView />);

    await screen.findByTestId("gate-pill-doc");
    expect(screen.getByText(/缺少结论章节/)).toBeTruthy();
    expect(screen.queryByText(/CITATION_VERIFICATION\.md/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "定向重跑修复" }));
    expect(await screen.findByRole("dialog", { name: "确认重跑：门控" })).toBeTruthy();
  });
});

describe("FilePreview · Markdown 富文本预览 (.docx)", () => {
  it("当返回 kind === 'markdown' 时使用 Markdown 组件渲染 h1 与 table，并保留截断提示", async () => {
    const mdContent = [
      "# 实验结果汇总",
      "",
      "| 方法 | 准确率 |",
      "| --- | --- |",
      "| Baseline | 82.4% |",
      "| Ours | 91.7% |",
    ].join("\n");

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/workspace/file")) {
        return jsonResp({
          kind: "markdown",
          content: mdContent,
          truncated: true,
          size: 4096,
        });
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    const { container } = render(<FilePreview paths={["writing_outputs/run-1/paper_final.docx"]} />);

    const heading = await screen.findByRole("heading", { level: 1, name: "实验结果汇总" });
    expect(heading.tagName).toBe("H1");

    const table = container.querySelector("table");
    expect(table).toBeTruthy();
    expect(screen.getByText("Baseline")).toBeTruthy();
    expect(screen.getByText("91.7%")).toBeTruthy();
    expect(screen.getByText(/内容过长，仅显示头部/)).toBeTruthy();
    expect(container.querySelector("pre")).toBeNull();
  });
});
