// @vitest-environment jsdom
/* T4: 中文文献批量导入引导、拖入上传与结果反馈（知网 / 万方 / NoteExpress .ris/.bib） */
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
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

describe("SourcesView · 中文文献批量导入", () => {
  it("展示知网/万方/NoteExpress 导出引导、拖入区域与 .ris 文件选择器", async () => {
    globalThis.fetch = vi.fn(async () => jsonResp([])) as typeof globalThis.fetch;

    const { container } = renderWithRouter(<SourcesView />);
    const guide = await screen.findByTestId("cn-lit-import-guide");
    expect(guide.textContent).toContain("知网");
    expect(guide.textContent).toContain("万方");
    expect(guide.textContent).toContain("NoteExpress");
    expect(guide.textContent).toContain(".ris");
    expect(guide.textContent).toContain(".bib");
    expect(guide.textContent).toContain("verified_local_source");
    expect(screen.getByTestId("cn-lit-dropzone").textContent).toContain("拖到此处");

    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    expect(input.getAttribute("accept")).toContain(".ris");
    expect(input.getAttribute("accept")).toContain(".bib");
  });

  it("拖入 .ris 文件触发上传并展示成功/重复/失败条数与失败原因", async () => {
    const calls: Array<{ url: string; method: string; form?: FormData }> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      calls.push({
        url,
        method,
        form: init?.body instanceof FormData ? init.body : undefined,
      });
      if (url === "/api/sources") return jsonResp([]);
      if (url === "/api/sources/upload" && method === "POST") {
        return jsonResp({
          ok: true,
          sources: [
            { id: "raw-1", name: "cnki.ris", kind: "text", chunks: 1 },
            { id: "note-1", name: "基于深度学习的桥梁损伤识别方法研究.md", kind: "text", chunks: 1 },
          ],
          citation_import: {
            total: 4,
            imported: 2,
            duplicates: 1,
            failed: 1,
            files: [{ name: "cnki.ris", format: "ris", total: 4, imported: 2, duplicates: 1, failed: 1 }],
            failed_entries: [
              { index: 3, title: "缺标题条目", reason: "缺少标题（title）", warnings: [] },
            ],
            warnings: ["DOI 格式无效，已清空: 10.bad/not-a-doi"],
          },
        });
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    renderWithRouter(<SourcesView />);
    const zone = await screen.findByTestId("cn-lit-dropzone");
    fireEvent.dragOver(zone, { dataTransfer: { files: [], types: ["Files"] } });
    const file = new File(["TY  - JOUR\nTI  - 测试\nER  - \n"], "cnki.ris", {
      type: "application/x-research-info-systems",
    });
    fireEvent.drop(zone, { dataTransfer: { files: [file], types: ["Files"] } });

    await waitFor(() => {
      expect(calls.some((c) => c.url === "/api/sources/upload" && c.method === "POST")).toBe(true);
    });
    const uploadCall = calls.find((c) => c.url === "/api/sources/upload" && c.method === "POST");
    const form = uploadCall?.form as FormData;
    const uploaded = form.getAll("files") as File[];
    expect(uploaded).toHaveLength(1);
    expect(uploaded[0].name).toBe("cnki.ris");
    expect(form.get("source_type")).toBe("paper");

    const resultPanel = await screen.findByTestId("cn-lit-import-result");
    expect(resultPanel.textContent).toContain("成功 2 条");
    expect(resultPanel.textContent).toContain("重复 1 条");
    expect(resultPanel.textContent).toContain("失败 1 条");
    expect(resultPanel.textContent).toContain("缺少标题（title）");
    expect(resultPanel.textContent).toContain("字段清洗提示（1 条）");
    expect(screen.getByText(/中文文献批量导入：成功 2 条，重复 1 条，失败 1 条/)).toBeTruthy();
    expect(
      useToastStore.getState().toasts.some((t) => t.kind === "success" && t.message.includes("成功 2 条")),
    ).toBe(true);
  });

  it("不支持的格式/无法解析时展示明确错误提示", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/sources") return jsonResp([]);
      if (url === "/api/sources/upload" && (init?.method || "").toUpperCase() === "POST") {
        return jsonResp(
          {
            detail:
              "无法从 bad.ris 解析出文献题录；请从知网/万方/NoteExpress 导出为 RIS 或 BibTeX（.ris/.bib）格式后重试",
          },
          422,
        );
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    renderWithRouter(<SourcesView />);
    const zone = await screen.findByTestId("cn-lit-dropzone");
    const badFile = new File(["not a citation"], "bad.ris", { type: "text/plain" });
    fireEvent.drop(zone, { dataTransfer: { files: [badFile], types: ["Files"] } });

    expect(
      await screen.findByText(/无法从 bad\.ris 解析出文献题录/),
    ).toBeTruthy();
    expect(screen.getByText(/导入失败/)).toBeTruthy();
  });
});
