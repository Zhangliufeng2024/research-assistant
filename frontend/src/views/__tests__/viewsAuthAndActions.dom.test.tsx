// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FilePreview } from "@/components/chat/FilePreview";
import { Composer } from "@/components/chat/Composer";
import { SessionList } from "@/components/chat/SessionList";
import { PdfReaderDrawer } from "@/components/sources/PdfReaderDrawer";
import { EVENT_COMPOSER_SEND } from "@/hooks/useHotkeys";
import { renderWithRouter } from "@/test/domTestUtils";
import { useToastStore } from "@/stores/toastStore";
import { AnalysisRunsView } from "@/views/AnalysisRunsView";
import { WorkspaceChangesPane } from "@/components/chat/WorkspaceChangesPane";
import { LibraryView } from "@/views/LibraryView";
import { ResearchView } from "@/views/ResearchView";
import { SourcesView } from "@/views/SourcesView";

const HOME_PAYLOAD = {
  project: { id: "p1", name: "测试研究项目", root: "D:/ws/proj", instructions: "" },
  overview: { counts: {}, uncovered_claims: 0 },
  quality: {
    ready_for_synthesis: true,
    failed_runs: 0,
    orphan_evidence: 0,
    claims: { total: 1, supported: 1, uncovered: 0 },
  },
  threads: [],
  tasks: [],
  quality_items: [],
  artifacts: [],
  decisions: [],
  usage: { summary: { cost_usd: 0.1, total_tokens: 100, turns: 1, runs: 1, failed_runs: 0, seconds: 1.5 } },
  notifications: [],
  activity: [],
};

const origFetch = globalThis.fetch;
const origCreateObjectURL = URL.createObjectURL;
const origRevokeObjectURL = URL.revokeObjectURL;

function resetToasts() {
  for (const t of useToastStore.getState().toasts) {
    useToastStore.getState().dismiss(t.id);
  }
}

function jsonResponse(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  const hdrs = new Headers({ "content-type": "application/json", ...headers });
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: hdrs,
    json: async () => body,
    text: async () => JSON.stringify(body),
    blob: async () => new Blob([JSON.stringify(body)], { type: "application/json" }),
  } as unknown as Response;
}

describe("核心视图鉴权与交互回归锁", () => {
  beforeEach(() => {
    localStorage.clear();
    resetToasts();
    window.__RA_API_TOKEN__ = "secret-local-token";
    URL.createObjectURL = vi.fn(() => "blob:mock-object-url");
    URL.revokeObjectURL = vi.fn();
  });

  afterEach(() => {
    cleanup();
    localStorage.clear();
    resetToasts();
    delete window.__RA_API_TOKEN__;
    globalThis.fetch = origFetch;
    URL.createObjectURL = origCreateObjectURL;
    // api.download 在 1000ms 后异步调用 URL.revokeObjectURL；jsdom 下原值为 undefined，
    // 保留安全兜底避免用例结束后定时器触发未捕获 TypeError。
    URL.revokeObjectURL = typeof origRevokeObjectURL === "function" ? origRevokeObjectURL : () => {};
    vi.restoreAllMocks();
  });

  it("SourcesView 导入资料经 api.upload 携带 X-RA-Token", async () => {
    const calls: Array<{ url: string; token: string | null; isForm: boolean }> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({
        url,
        token: new Headers(init?.headers).get("X-RA-Token"),
        isForm: init?.body instanceof FormData,
      });
      if (url === "/api/sources") return jsonResponse([]);
      if (url === "/api/sources/upload") return jsonResponse({ sources: [{ id: "s1", name: "a.pdf", kind: "pdf", chunks: 2 }] });
      return jsonResponse({});
    }) as typeof globalThis.fetch;

    const { container } = renderWithRouter(<SourcesView />);
    await waitFor(() => expect(calls.some((c) => c.url === "/api/sources")).toBe(true));

    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    const file = new File(["hello"], "paper.pdf", { type: "application/pdf" });
    fireEvent.change(input, { target: { files: [file] } });

    await waitFor(() => expect(screen.getByText(/已导入 1 份资料/)).toBeTruthy());
    const uploadCall = calls.find((c) => c.url === "/api/sources/upload");
    expect(uploadCall).toBeTruthy();
    expect(uploadCall?.token).toBe("secret-local-token");
    expect(uploadCall?.isForm).toBe(true);
  });

  it("LibraryView 导出研究包附带 X-RA-Token 且切换失败弹错误 toast", async () => {
    // 断言方式随实现迁移而调整，语义保持等价：
    //   - 旧落地页视图是手写 <a href="/api/project/export"> + onClick 拦截；
    //   - LibraryView 是 <button> → api.download("/api/project/export", ...)
    //     → authedFetch 注入 X-RA-Token → blob → 临时 <a download>.click()。
    // 因此不再断言「存在 link 角色」，而是断言：
    //   ① 点击导出按钮后确实打到 /api/project/export 且带 X-RA-Token（token 注入点未丢）；
    //   ② 仍然触发了一次 anchor.click() 下载（用户可见行为未变）；
    //   ③ 切换工作区失败仍弹错误 toast。
    const calls: Array<{ url: string; token: string | null }> = [];
    const fetchSpy = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, token: new Headers(init?.headers).get("X-RA-Token") });
      if (url === "/api/project/export") {
        return {
          ok: true,
          status: 200,
          headers: new Headers({
            "content-type": "application/zip",
            "content-disposition": 'attachment; filename="pkg.zip"',
          }),
          blob: async () => new Blob(["zipdata"]),
        } as unknown as Response;
      }
      if (url === "/api/workspace/root") {
        return jsonResponse({ detail: "工作区目录无效" }, 400);
      }
      if (url.includes("/api/approvals")) return jsonResponse([]);
      return jsonResponse(HOME_PAYLOAD);
    });
    globalThis.fetch = fetchSpy as typeof globalThis.fetch;
    localStorage.setItem("ra.recent-workspaces.v1", JSON.stringify([{ root: "D:/bad/ws", name: "坏目录" }]));
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    renderWithRouter(<LibraryView defaultTab="overview" />);
    const exportButton = await screen.findByRole("button", { name: /导出研究归档包/ });
    fireEvent.click(exportButton);

    await waitFor(() => expect(calls.some((c) => c.url === "/api/project/export")).toBe(true));
    const exportCall = calls.find((c) => c.url === "/api/project/export");
    expect(exportCall?.token).toBe("secret-local-token");
    // 下载链路走完（createObjectURL → anchor.click）才会命中该 spy。
    await waitFor(() => expect(clickSpy).toHaveBeenCalled());

    const select = screen.getByLabelText("最近项目") as HTMLSelectElement;
    fireEvent.change(select, { target: { value: "D:/bad/ws" } });
    await waitFor(() =>
      expect(useToastStore.getState().toasts.some((t) => t.kind === "error" && t.message.includes("工作区目录无效"))).toBe(true),
    );
  });

  it("FilePreview 与 WorkspaceChangesPane 的下载/预览均携带 X-RA-Token", async () => {
    const seenUrls: Array<{ url: string; token: string | null }> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      seenUrls.push({ url, token: new Headers(init?.headers).get("X-RA-Token") });
      if (url.startsWith("/api/workspace/changes?") || url === "/api/workspace/changes") {
        return jsonResponse([
          {
            id: "chg-docx-1",
            path: "outputs/s1/draft.docx",
            tool: "run_python",
            created_at: 1000,
            status: "applied",
            size_before: 100,
            size_after: 200,
          },
        ]);
      }
      if (url === "/api/workspace/changes/chg-docx-1") {
        return jsonResponse({
          id: "chg-docx-1",
          path: "outputs/s1/draft.docx",
          tool: "run_python",
          created_at: 1000,
          status: "applied",
          size_before: 100,
          size_after: 200,
          binary: true,
          diff: "",
          before_available: true,
          after_available: true,
          docx_redline_available: true,
          docx_has_changes: true,
          docx_diff: "### 段落变更\n- 修改了结果数值",
        });
      }
      if (url === "/api/workspace/changes/chg-docx-1/redline") {
        return {
          ok: true,
          status: 200,
          headers: new Headers({
            "content-type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
          }),
          blob: async () => new Blob(["docx"]),
        } as unknown as Response;
      }
      if (url.startsWith("/api/workspace/file")) {
        return {
          ok: true,
          status: 200,
          headers: new Headers({ "content-type": "image/png" }),
          blob: async () => new Blob(["png"]),
        } as unknown as Response;
      }
      return jsonResponse({});
    }) as typeof globalThis.fetch;

    const fp = render(<FilePreview paths={["figures/chart.png"]} />);
    const img1 = await screen.findByAltText("figures/chart.png");
    expect((img1 as HTMLImageElement).src).toBe("blob:mock-object-url");
    fp.unmount();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:mock-object-url");

    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    render(<WorkspaceChangesPane rootRelPath="outputs/s1" refreshKey={0} />);
    fireEvent.click(await screen.findByText("outputs/s1/draft.docx"));
    const redlineBtn = await screen.findByRole("button", { name: "导出 Word 修订版 (.docx)" });
    fireEvent.click(redlineBtn);
    await waitFor(() => {
      const redlineReq = seenUrls.find((c) => c.url === "/api/workspace/changes/chg-docx-1/redline");
      expect(redlineReq?.token).toBe("secret-local-token");
    });
    expect(clickSpy).toHaveBeenCalled();
    expect(
      seenUrls.filter((c) => c.url.startsWith("/api/workspace/file")).every((c) => c.token === "secret-local-token"),
    ).toBe(true);
  });

  it("AnalysisRunsView 图库走 /api/workspace/file+鉴权、复现走确认框带 confirm:true 与 X-RA-Confirmed，失败弹 toast", async () => {
    const seen: Array<{ url: string; method: string; token: string | null; confirmed: string | null; body: unknown }> = [];
    const runItem = {
      id: "run-12345678",
      status: "complete",
      script_path: "analyze.py",
      script_sha256: "abc",
      inputs: { x: 1 },
      parameters: {},
      environment: {},
      outputs: { figures: ["figs/plot.png"] },
      exit_code: 0,
      started_at: 1,
    };
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const headers = new Headers(init?.headers);
      const method = (init?.method || "GET").toUpperCase();
      const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
      seen.push({
        url,
        method,
        token: headers.get("X-RA-Token"),
        confirmed: headers.get("X-RA-Confirmed"),
        body,
      });
      if (url === "/api/analysis/runs") return jsonResponse([runItem]);
      if (url === "/api/research/claims") return jsonResponse([{ id: "claim-9", text: "主张 9" }]);
      if (url.startsWith("/api/workspace/file?")) {
        return {
          ok: true,
          status: 200,
          headers: new Headers({ "content-type": "image/png" }),
          blob: async () => new Blob(["png"]),
        } as unknown as Response;
      }
      if (url.endsWith("/rerun")) return jsonResponse({ detail: "脚本执行异常" }, 500);
      if (url.endsWith("/evidence")) return jsonResponse({ ok: true });
      return jsonResponse({});
    }) as typeof globalThis.fetch;

    renderWithRouter(<AnalysisRunsView />);
    const galleryImg = await screen.findByAltText("figs/plot.png");
    expect((galleryImg as HTMLImageElement).src).toBe("blob:mock-object-url");
    expect(seen.some((c) => c.url.includes("/api/workspace/file/raw"))).toBe(false);
    const imgCall = seen.find((c) => c.url === "/api/workspace/file?path=figs%2Fplot.png");
    expect(imgCall?.token).toBe("secret-local-token");

    const rerunBtn = await screen.findByRole("button", { name: "复现运行" });
    fireEvent.click(rerunBtn);
    expect(seen.some((c) => c.url.endsWith("/rerun"))).toBe(false);

    const confirmBtn = await screen.findByRole("button", { name: "确认执行" });
    fireEvent.click(confirmBtn);

    await waitFor(() =>
      expect(useToastStore.getState().toasts.some((t) => t.kind === "error" && t.message.includes("脚本执行异常"))).toBe(true),
    );
    const rerunCall = seen.find((c) => c.url.endsWith("/rerun"));
    expect(rerunCall?.body).toEqual({ confirm: true });
    expect(rerunCall?.confirmed).toBe("1");
    expect(rerunCall?.token).toBe("secret-local-token");
  });

  it("PdfReaderDrawer 原文 iframe 走 useAuthedBlobUrl 鉴权，打开原文件走带 Token 下载而非裸链接", async () => {
    const calls: Array<{ url: string; token: string | null }> = [];
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, token: new Headers(init?.headers).get("X-RA-Token") });
      if (url === "/api/sources/s-pdf/pages/2") {
        return jsonResponse({
          source_id: "s-pdf",
          page: 2,
          total_pages: 5,
          text: "Page 2 text",
          file_url: "/api/sources/s-pdf/file",
        });
      }
      if (url === "/api/sources/s-pdf/file") {
        return {
          ok: true,
          status: 200,
          headers: new Headers({ "content-type": "application/pdf" }),
          blob: async () => new Blob(["%PDF-1.4"]),
        } as unknown as Response;
      }
      return jsonResponse({});
    }) as typeof globalThis.fetch;

    render(
      <PdfReaderDrawer
        open
        sourceId="s-pdf"
        sourceName="study.pdf"
        initialPage={2}
        onClose={vi.fn()}
      />,
    );

    await screen.findByText("Page 2 text");
    expect(screen.queryByRole("link", { name: "打开原文件" })).toBeNull();

    // 切到 PDF 原文视图 -> iframe 使用鉴权 Blob URL
    fireEvent.click(screen.getByRole("button", { name: "PDF 原文视图" }));
    const iframe = await screen.findByTitle("study.pdf PDF 预览");
    expect((iframe as HTMLIFrameElement).getAttribute("src")).toBe("blob:mock-object-url#page=2");

    // 点击「打开原文件」按钮 -> api.download 带 X-RA-Token
    fireEvent.click(screen.getByRole("button", { name: "打开原文件" }));
    await waitFor(() => expect(clickSpy).toHaveBeenCalled());
    const fileCalls = calls.filter((c) => c.url === "/api/sources/s-pdf/file");
    expect(fileCalls.length).toBeGreaterThanOrEqual(2);
    expect(fileCalls.every((c) => c.token === "secret-local-token")).toBe(true);
  });

  it("SourcesView 批量上传多表格各自使用自身 path 画像，且 .bib/.ris 导出走带 Token 下载", async () => {
    const profilePayloads: Array<Record<string, unknown>> = [];
    const downloadCalls: Array<{ url: string; token: string | null }> = [];
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const token = new Headers(init?.headers).get("X-RA-Token");
      if (url === "/api/sources") return jsonResponse([]);
      if (url === "/api/sources/upload") {
        return jsonResponse({
          ok: true,
          path: "data/second.csv",
          tabular_paths: { "first.csv": "data/first.csv", "second.csv": "data/second.csv" },
          sources: [
            { id: "s1", name: "first.csv", kind: "csv", chunks: 1, path: "data/first.csv" },
            { id: "s2", name: "second.csv", kind: "csv", chunks: 1, path: "data/second.csv" },
          ],
        });
      }
      if (url === "/api/analysis/profile") {
        const body = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
        profilePayloads.push(body);
        return jsonResponse({
          name: body.name,
          row_count: 10,
          column_count: 1,
          columns: [{ name: "v", dtype: "float64", missing_count: 0 }],
        });
      }
      if (url === "/api/sources/library.bib" || url === "/api/sources/library.ris") {
        downloadCalls.push({ url, token });
        return {
          ok: true,
          status: 200,
          headers: new Headers({ "content-type": "text/plain" }),
          blob: async () => new Blob(["ref"]),
        } as unknown as Response;
      }
      return jsonResponse({});
    }) as typeof globalThis.fetch;

    const { container } = renderWithRouter(<SourcesView />);
    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    const f1 = new File(["v\n1\n"], "first.csv", { type: "text/csv" });
    const f2 = new File(["v\n2\n"], "second.csv", { type: "text/csv" });
    fireEvent.change(input, { target: { files: [f1, f2] } });

    await waitFor(() => expect(profilePayloads).toHaveLength(2));
    const byName = Object.fromEntries(profilePayloads.map((p) => [String(p.name), String(p.path)]));
    expect(byName["first.csv"]).toBe("data/first.csv");
    expect(byName["second.csv"]).toBe("data/second.csv");

    fireEvent.click(screen.getByRole("button", { name: "导出 .bib" }));
    await waitFor(() => expect(downloadCalls.some((c) => c.url === "/api/sources/library.bib")).toBe(true));
    fireEvent.click(screen.getByRole("button", { name: "导出 .ris" }));
    await waitFor(() => expect(downloadCalls.some((c) => c.url === "/api/sources/library.ris")).toBe(true));
    expect(downloadCalls.every((c) => c.token === "secret-local-token")).toBe(true);
    expect(clickSpy).toHaveBeenCalledTimes(2);
  });

  it("ResearchView 添加返修条目失败展示错误 toast", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      if (url === "/api/research/rebuttal" && method === "GET") return jsonResponse([]);
      if (url === "/api/research/rebuttal" && method === "POST") {
        return jsonResponse({ detail: "审稿意见格式无效" }, 422);
      }
      return jsonResponse([]);
    }) as typeof globalThis.fetch;

    renderWithRouter(<ResearchView />);
    const commentBox = await screen.findByPlaceholderText("审稿人意见原文…");
    fireEvent.change(commentBox, { target: { value: "测试意见" } });
    fireEvent.click(screen.getByRole("button", { name: "添加返修条目" }));

    await waitFor(() =>
      expect(useToastStore.getState().toasts.some((t) => t.kind === "error" && t.message.includes("审稿意见格式无效"))).toBe(true),
    );
  });

  it("Composer 仅在 active=true 时响应全局发送快捷键事件", () => {
    const onSend = vi.fn(() => "ok" as const);
    const view = render(
      <Composer
        active={false}
        running={false}
        pendingAttachments={[]}
        attaching={false}
        onSend={onSend}
        onAttach={vi.fn()}
        onRemoveAttachment={vi.fn()}
      />,
    );
    const box = screen.getByRole("textbox");
    fireEvent.change(box, { target: { value: "隐藏页内容" } });
    window.dispatchEvent(new CustomEvent(EVENT_COMPOSER_SEND));
    expect(onSend).not.toHaveBeenCalled();

    view.rerender(
      <Composer
        active={true}
        running={false}
        pendingAttachments={[]}
        attaching={false}
        onSend={onSend}
        onAttach={vi.fn()}
        onRemoveAttachment={vi.fn()}
      />,
    );
    window.dispatchEvent(new CustomEvent(EVENT_COMPOSER_SEND));
    expect(onSend).toHaveBeenCalledWith("隐藏页内容");
  });

  it("SessionList 本地归档迁移部分失败时保留未迁移项且不置完成标记", async () => {
    localStorage.setItem("ra.archived-sessions.v1", JSON.stringify(["s1", "s2"]));
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/s1/flags")) return jsonResponse({ ok: true });
      if (url.includes("/s2/flags")) return jsonResponse({ detail: "暂不可用" }, 503);
      return jsonResponse([]);
    }) as typeof globalThis.fetch;

    renderWithRouter(
      <SessionList
        sessions={[
          { id: "s1", title: "会话1", last_message: "", turns: 1, created_at: 900, updated_at: 1000 },
          { id: "s2", title: "会话2", last_message: "", turns: 1, created_at: 800, updated_at: 900 },
        ]}
        activeId={null}
        loading={false}
        onNew={vi.fn()}
        onOpen={vi.fn()}
        onDelete={vi.fn()}
      />,
    );

    await waitFor(() =>
      expect(localStorage.getItem("ra.archived-sessions.v1")).toBe(JSON.stringify(["s2"])),
    );
    expect(localStorage.getItem("ra.flags-migrated.v1")).toBeNull();
  });
});
