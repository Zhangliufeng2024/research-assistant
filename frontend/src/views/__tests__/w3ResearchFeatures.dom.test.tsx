// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Composer } from "@/components/chat/Composer";
import { CitationWorkbench } from "@/components/tasks/CitationWorkbench";
import { TaskLaunchSection } from "@/components/tasks/TaskLaunchSection";
import { useChatStore } from "@/stores/chatStore";
import { useSessionStore } from "@/stores/sessionStore";
import { useToastStore } from "@/stores/toastStore";
import { renderWithRouter } from "@/test/domTestUtils";
import { AnalysisRunsView } from "@/views/AnalysisRunsView";
import { ResearchView } from "@/views/ResearchView";
import { SourcesView } from "@/views/SourcesView";

const origFetch = globalThis.fetch;
const origRevokeObjectURL = URL.revokeObjectURL;

afterAll(() => {
  URL.revokeObjectURL = origRevokeObjectURL;
});

function jsonResp(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers({ "content-type": "application/json" }),
    json: async () => body,
    text: async () => JSON.stringify(body),
  } as unknown as Response;
}

function resetStores() {
  for (const t of useToastStore.getState().toasts) {
    useToastStore.getState().dismiss(t.id);
  }
  useSessionStore.setState({ drafts: {}, anchors: {} });
}

beforeEach(() => {
  localStorage.clear();
  resetStores();
});

afterEach(() => {
  cleanup();
  globalThis.fetch = origFetch;
  localStorage.clear();
  resetStores();
  vi.restoreAllMocks();
});

describe("W3 Task 1: SourcesView + PdfReaderDrawer", () => {
  it("supports identifier import, .bib/.ris authed exports, search page jump, and PdfReaderDrawer actions", async () => {
    const calls: Array<{ url: string; method: string; body: unknown }> = [];
    const origCreateObjectURL = URL.createObjectURL;
    URL.createObjectURL = vi.fn(() => "blob:mock-export");
    URL.revokeObjectURL = vi.fn();
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    try {
      globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || "GET").toUpperCase();
        const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
        calls.push({ url, method, body });

        if (url === "/api/sources") {
          return jsonResp([{ id: "src-1", name: "paper.pdf", kind: "pdf", chunks: 8 }]);
        }
        if (url === "/api/sources/library.bib" || url === "/api/sources/library.ris") {
          return {
            ok: true,
            status: 200,
            headers: new Headers({ "content-type": "text/plain" }),
            blob: async () => new Blob(["@article{vaswani2017}"]),
          } as unknown as Response;
        }
        if (url === "/api/sources/import-identifier" && method === "POST") {
          return jsonResp({
            ok: true,
            imported: [{ id: "src-2", bib_key: "vaswani2017attention", title: "Attention Is All You Need" }],
            imported_count: 1,
            bib_keys: ["vaswani2017attention"],
            pdf_downloaded: true,
          });
        }
        if (url.startsWith("/api/sources/search")) {
          return jsonResp([
            {
              anchor: { source_id: "src-1", file: "paper.pdf", kind: "pdf", page: 4, chunk: 2, hash: "h1" },
              snippet: "Self-attention layers connect all positions with O(1) operations.",
            },
          ]);
        }
        if (url === "/api/sources/src-1/pages/4") {
          return jsonResp({
            source_id: "src-1",
            page: 4,
            total_pages: 12,
            text: "Page 4 content: Scaled Dot-Product Attention.",
            file_url: "/api/sources/src-1/file",
          });
        }
        if (url === "/api/sources/src-1/pages/5") {
          return jsonResp({
            source_id: "src-1",
            page: 5,
            total_pages: 12,
            text: "Page 5 content: Multi-Head Attention.",
            file_url: "/api/sources/src-1/file",
          });
        }
        if (url === "/api/research/evidence" && method === "POST") {
          return jsonResp({ id: "ev-99", source_anchor: "paper.pdf#p5", excerpt: "Page 5 content", kind: "source" });
        }
        return jsonResp({});
      }) as typeof globalThis.fetch;

      renderWithRouter(<SourcesView />);
      await screen.findByText("paper.pdf");

      // Export buttons (no bare <a href> links)
      expect(screen.queryByRole("link", { name: "导出 .bib" })).toBeNull();
      expect(screen.queryByRole("link", { name: "导出 .ris" })).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "导出 .bib" }));
      await waitFor(() => expect(calls.some((c) => c.url === "/api/sources/library.bib")).toBe(true));
      fireEvent.click(screen.getByRole("button", { name: "导出 .ris" }));
      await waitFor(() => expect(calls.some((c) => c.url === "/api/sources/library.ris")).toBe(true));
      expect(clickSpy).toHaveBeenCalled();

      // Identifier import panel (real array imported + imported_count)
      fireEvent.click(screen.getByRole("button", { name: /一键导入 DOI \/ arXiv/ }));
      fireEvent.change(screen.getByLabelText("DOI / arXiv ID / PMID"), {
        target: { value: "1706.03762" },
      });
      fireEvent.click(screen.getByRole("button", { name: "一键导入文献" }));
      await waitFor(() => {
        const hit = calls.find((c) => c.url === "/api/sources/import-identifier");
        expect(hit?.body).toEqual({ identifier: "1706.03762", fetch_pdf: true });
      });
      await screen.findByText(/已导入 1 条文献/);
      expect(document.body.textContent).not.toContain("[object Object]");

      // Search + page jump into PdfReaderDrawer
      fireEvent.change(screen.getByPlaceholderText("输入研究问题、方法或关键词"), {
        target: { value: "attention" },
      });
      fireEvent.click(screen.getByRole("button", { name: "检索" }));
      const jumpBtn = await screen.findByRole("button", { name: "跳转到第 4 页" });
      fireEvent.click(jumpBtn);

      const dialog = await screen.findByRole("dialog", { name: /文档阅读器：paper\.pdf/ });
      await within(dialog).findByText(/Page 4 content/);

      // Next page
      fireEvent.click(within(dialog).getByRole("button", { name: "下一页" }));
      await within(dialog).findByText(/Page 5 content/);

      // Save as evidence
      fireEvent.click(within(dialog).getByRole("button", { name: "保存为证据" }));
      await waitFor(() => {
        const evCall = calls.find((c) => c.url === "/api/research/evidence" && c.method === "POST");
        expect(evCall).toBeTruthy();
        expect((evCall?.body as Record<string, unknown>).source_anchor).toBe("paper.pdf#p5");
      });

      // Quote to chat
      useChatStore.setState((s) => ({ chat: { ...s.chat, sessionId: "sess-1" } }));
      fireEvent.click(within(dialog).getByRole("button", { name: "引用到对话" }));
      expect(useSessionStore.getState().getDraft("sess-1")).toContain("@[source:paper.pdf#p5]");
    } finally {
      URL.createObjectURL = origCreateObjectURL;
    }
  });
});

describe("W3 Task 2: Composer @-mention popover", () => {
  it("lists sources and claims on @ and inserts structured @[source:...] / @[claim:...]", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/sources") {
        return jsonResp([{ id: "s1", name: "baseline_2024.pdf", kind: "pdf" }]);
      }
      if (url === "/api/research/claims") {
        return jsonResp([{ id: "c1", text: "Method A improves F1 by 4.2%", status: "supported" }]);
      }
      return jsonResp([]);
    }) as typeof globalThis.fetch;

    render(
      <Composer
        running={false}
        pendingAttachments={[]}
        attaching={false}
        onSend={vi.fn()}
        onAttach={vi.fn()}
        onRemoveAttachment={vi.fn()}
      />,
    );

    const textarea = screen.getByPlaceholderText("输入消息，与助手讨论…") as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: "请结合 @base", selectionStart: 9 } });

    const listbox = await screen.findByRole("listbox", { name: "引用资料与研究主张" });
    const srcOpt = await within(listbox).findByRole("option", { name: /baseline_2024\.pdf/ });
    fireEvent.mouseDown(srcOpt);
    expect(textarea.value).toContain("@[source:baseline_2024.pdf]");

    fireEvent.change(textarea, {
      target: { value: `${textarea.value}@Method`, selectionStart: textarea.value.length + 7 },
    });
    const claimOpt = await screen.findByRole("option", { name: /Method A improves F1/ });
    fireEvent.mouseDown(claimOpt);
    expect(textarea.value).toContain("@[claim:Method A improves F1 by 4.2%]");
  });
});

describe("W3 Task 3: AnalysisRunsView matrix, gallery, preview & start modal", () => {
  it("renders comparison matrix, figure gallery, dataset preview, and starts new analysis", async () => {
    const calls: Array<{ url: string; method: string; body: unknown }> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
      calls.push({ url, method, body });

      if (url === "/api/analysis/runs") {
        return jsonResp([
          {
            id: "run-11112222",
            status: "completed",
            script_path: "scripts/eval.py",
            inputs: { dataset: "data/metrics.csv" },
            parameters: { lr: 0.01 },
            environment: {},
            outputs: { accuracy: 0.92, figures: ["figs/loss.png"] },
            exit_code: 0,
            started_at: 1,
          },
        ]);
      }
      if (url === "/api/research/claims") return jsonResp([]);
      if (url === "/api/analysis/runs/matrix") {
        return jsonResp({
          runs: [
            {
              id: "run-11112222",
              status: "completed",
              script_path: "scripts/eval.py",
              parameters: { lr: 0.01 },
              metrics: { accuracy: 0.92 },
              outputs: { figures: ["figs/loss.png"] },
            },
          ],
          parameter_keys: ["lr"],
          metric_keys: ["accuracy"],
        });
      }
      if (url === "/api/analysis/datasets/preview" && method === "POST") {
        return jsonResp({
          columns: ["epoch", "loss"],
          rows: [[1, 0.45], [2, 0.21]],
          total_rows: 50,
          stats: {},
        });
      }
      if (url === "/api/analysis/runs/start" && method === "POST") {
        return jsonResp({
          run: {
            id: "run-99998888",
            status: "running",
            script_path: "scripts/train.py",
            inputs: {},
            parameters: { epochs: 10 },
            environment: {},
            outputs: {},
            started_at: 2,
          },
        });
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    renderWithRouter(<AnalysisRunsView />);
    await screen.findByText("多运行参数与指标对比矩阵");
    expect(screen.getByText("param:lr")).toBeTruthy();
    expect(screen.getByText("0.92")).toBeTruthy();
    expect(screen.getByText("生成图表画廊 (1)")).toBeTruthy();
    const img = await screen.findByAltText("figs/loss.png");
    expect((img as HTMLImageElement).getAttribute("src")).toBe(
      "/api/workspace/file?path=figs%2Floss.png",
    );

    // Dataset preview
    fireEvent.click(screen.getByRole("button", { name: "data/metrics.csv" }));
    await screen.findByText("共 50 行 · 2 列");
    expect(screen.getByText("0.45")).toBeTruthy();

    // Start new analysis modal -> ConfirmDialog -> POST with confirm: true
    fireEvent.click(screen.getByRole("button", { name: "启动新分析" }));
    const modal = await screen.findByRole("dialog", { name: "启动新分析" });
    fireEvent.change(within(modal).getByLabelText("脚本路径"), {
      target: { value: "scripts/train.py" },
    });
    fireEvent.change(within(modal).getByLabelText("运行参数（JSON）"), {
      target: { value: '{"epochs": 10}' },
    });
    fireEvent.click(within(modal).getByRole("button", { name: "确认启动" }));
    const confirmDialog = await screen.findByRole("alertdialog", { name: "确认执行分析脚本？" });
    fireEvent.click(within(confirmDialog).getByRole("button", { name: "确认执行" }));
    await waitFor(() => {
      const startCall = calls.find((c) => c.url === "/api/analysis/runs/start");
      expect(startCall?.body).toEqual({
        script_path: "scripts/train.py",
        parameters: { epochs: 10 },
        confirm: true,
      });
    });
  });
});

describe("W3 Task 4: ResearchView full CRUD, clickable anchor & Rebuttal matrix", () => {
  it("supports unlink/delete/status CRUD, clickable anchor reader, and Rebuttal tab", async () => {
    const calls: Array<{ url: string; method: string; body: unknown }> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
      calls.push({ url, method, body });

      if (url === "/api/research/overview") {
        return jsonResp({ counts: { research_items: 1, claims: 1, evidence: 1, decisions: 1, research_runs: 0 }, uncovered_claims: 0 });
      }
      if (url === "/api/research/items") {
        return jsonResp([{ id: "i1", kind: "question", title: "Q1", body: "", status: "active", version: 1 }]);
      }
      if (url === "/api/research/claims") {
        return jsonResp([{ id: "c1", text: "Claim 1", status: "proposed", confidence: null, evidence_links: [{ evidence_id: "e1", relation: "supports" }] }]);
      }
      if (url === "/api/research/evidence") {
        return jsonResp([{ id: "e1", source_id: "s1", source_anchor: "paper.pdf#p3", excerpt: "Result excerpt", kind: "source" }]);
      }
      if (url === "/api/research/decisions") {
        return jsonResp([{ id: "d1", title: "Decision 1", rationale: "Because", status: "active" }]);
      }
      if (url === "/api/research/evidence-matrix") {
        return jsonResp({
          rows: [
            {
              claim: { id: "c1", text: "Claim 1", status: "proposed", confidence: null },
              cells: [
                {
                  evidence_id: "e1",
                  relation: "supports",
                  evidence: { source_anchor: "paper.pdf#p3", excerpt: "Result excerpt" },
                },
              ],
            },
          ],
          unlinked_evidence: [],
          summary: { claims: { total: 1, supported: 1, uncovered: 0 }, ready_for_synthesis: true },
        });
      }
      if (url === "/api/sources") {
        return jsonResp([{ id: "s1", name: "paper.pdf" }]);
      }
      if (url === "/api/research/rebuttal" && method === "GET") {
        return jsonResp([]);
      }
      if (url === "/api/research/rebuttal" && method === "POST") {
        const payload = (body ?? {}) as Record<string, unknown>;
        return jsonResp({ id: "reb-1", ...payload });
      }
      if (url === "/api/sources/s1/pages/3") {
        return jsonResp({ source_id: "s1", page: 3, total_pages: 10, text: "Anchor page 3 text" });
      }
      return jsonResp({ ok: true });
    }) as typeof globalThis.fetch;

    renderWithRouter(<ResearchView />);
    await screen.findByText("Claim 1");

    // Clickable source_anchor opens PdfReaderDrawer at page 3
    const anchorBtns = await screen.findAllByRole("button", { name: "paper.pdf#p3" });
    fireEvent.click(anchorBtns[0]!);
    const drawer = await screen.findByRole("dialog", { name: /文档阅读器：paper\.pdf/ });
    await within(drawer).findByText("Anchor page 3 text");
    fireEvent.click(within(drawer).getByLabelText("关闭阅读器"));

    // Unlink evidence
    fireEvent.click(screen.getByRole("button", { name: "取消关联" }));
    await waitFor(() => {
      expect(calls.some((c) => c.method === "DELETE" && c.url === "/api/research/claims/c1/evidence/e1")).toBe(true);
    });

    // Update claim status
    fireEvent.change(screen.getByLabelText("主张状态 Claim 1"), { target: { value: "supported" } });
    await waitFor(() => {
      const patch = calls.find((c) => c.method === "PATCH" && c.url === "/api/research/claims/c1");
      expect(patch?.body).toEqual({ status: "supported" });
    });

    // Switch to Rebuttal tab
    fireEvent.click(screen.getByRole("tab", { name: /审稿返修矩阵/ }));
    fireEvent.change(screen.getByPlaceholderText("审稿人意见原文…"), {
      target: { value: "Please clarify ablation settings." },
    });
    fireEvent.change(screen.getByPlaceholderText("文稿修改说明（如 Section 4.2, Table 2）"), {
      target: { value: "Section 4.2" },
    });
    fireEvent.click(screen.getByRole("button", { name: "添加返修条目" }));
    expect(await screen.findByText("Please clarify ablation settings.")).toBeTruthy();
    expect(screen.getByText("修改位置：Section 4.2")).toBeTruthy();
  });
});

describe("W3 Task 5: CitationWorkbench & TaskLaunchSection options", () => {
  it("filters citations by status and omits removed output format & journal template pickers", () => {
    const report = [
      "| Bib Key | Status | Detail |",
      "| --- | --- | --- |",
      "| smith2024 | verified | Crossref DOI confirmed |",
      "| doe2023 | retracted | Retracted in 2024 |",
      "| lee2022 | uncertain | Author mismatch |",
    ].join("\n");

    render(<CitationWorkbench citationReport={report} />);
    expect(screen.getByText("引文核验工作台 (3)")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /已撤稿 \(1\)/ }));
    expect(screen.getByText("doe2023")).toBeTruthy();
    expect(screen.queryByText("smith2024")).toBeNull();

    cleanup();

    render(
      <TaskLaunchSection
        composerOpen
        onToggleComposer={vi.fn()}
        listFilter=""
        onListFilterChange={vi.fn()}
        statusFilter="all"
        onStatusFilterChange={vi.fn()}
        query="Test paper"
        onQueryChange={vi.fn()}
        multiAgent
        onMultiAgentChange={vi.fn()}
        workflowId="paper"
        onWorkflowIdChange={vi.fn()}
        workflows={[{ id: "paper", title: "学术论文", description: "", steps: [] }]}
        workflowsLoading={false}
        maxCost=""
        onMaxCostChange={vi.fn()}
        running={false}
        notice=""
        onLaunch={vi.fn()}
        runs={[]}
        runsLoading={false}
        durableTasks={[]}
        bgRunning={[]}
        recoverable={[]}
        filteredRuns={[]}
        effectiveTaskId={null}
        effectiveRunName={null}
        gateCtx={{ boundTaskId: null, localRunning: false, channelBusy: false }}
        onSelectDurableTask={vi.fn()}
        onSelectRun={vi.fn()}
        onObserveTask={vi.fn()}
        onRestartTask={vi.fn()}
      />,
    );

    expect(screen.queryByLabelText("输出格式")).toBeNull();
    expect(screen.queryByLabelText("期刊模板")).toBeNull();
  });
});
