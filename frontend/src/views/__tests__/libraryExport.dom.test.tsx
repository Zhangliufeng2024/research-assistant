// @vitest-environment jsdom
/* T7: 资料库 BibTeX / RIS 一键导出（带鉴权下载、Content-Disposition 文件名解析、失败提示） */
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useToastStore } from "@/stores/toastStore";
import { renderWithRouter } from "@/test/domTestUtils";
import { SourcesView } from "@/views/SourcesView";

const origFetch = globalThis.fetch;
const origCreateObjectURL = URL.createObjectURL;
const origRevokeObjectURL = URL.revokeObjectURL;

function jsonResp(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers({ "content-type": "application/json" }),
    json: async () => body,
    text: async () => JSON.stringify(body),
    blob: async () => new Blob([JSON.stringify(body)], { type: "application/json" }),
  } as unknown as Response;
}

function fileResp(body: string, disposition: string): Response {
  return {
    ok: true,
    status: 200,
    headers: new Headers({
      "content-type": "text/plain; charset=utf-8",
      "content-disposition": disposition,
    }),
    blob: async () => new Blob([body], { type: "text/plain" }),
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
  window.__RA_API_TOKEN__ = ["unit", "test", "token"].join("-");
  URL.createObjectURL = vi.fn(() => "blob:mock-export");
  URL.revokeObjectURL = vi.fn();
});

afterEach(() => {
  cleanup();
  resetToasts();
  delete window.__RA_API_TOKEN__;
  globalThis.fetch = origFetch;
  URL.createObjectURL = origCreateObjectURL;
  URL.revokeObjectURL = typeof origRevokeObjectURL === "function" ? origRevokeObjectURL : () => {};
  vi.restoreAllMocks();
});

describe("SourcesView · 资料库 BibTeX / RIS 一键导出", () => {
  it("点击「导出 .bib」「导出 .ris」带鉴权下载并解析后端文件名", async () => {
    const calls: Array<{ url: string; token: string | null }> = [];
    const downloads: string[] = [];
    const clickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(function (this: HTMLAnchorElement) {
        downloads.push(this.download);
      });
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const token = new Headers(init?.headers).get("X-RA-Token");
      if (url === "/api/sources") return jsonResp([]);
      calls.push({ url, token });
      if (url === "/api/sources/library.bib") {
        return fileResp("@article{k,title={T}}", 'attachment; filename="project_library.bib"');
      }
      if (url === "/api/sources/library.ris") {
        return fileResp("TY  - JOUR\nER  -", "attachment; filename*=UTF-8''project_library.ris");
      }
      return jsonResp({ detail: "unexpected" }, 404);
    }) as typeof globalThis.fetch;

    renderWithRouter(<SourcesView />);
    await waitFor(() => expect(screen.getByRole("button", { name: "导出 .bib" })).toBeTruthy());

    fireEvent.click(screen.getByRole("button", { name: "导出 .bib" }));
    await waitFor(() => expect(downloads).toHaveLength(1));
    expect(downloads[0]).toBe("project_library.bib");

    fireEvent.click(screen.getByRole("button", { name: "导出 .ris" }));
    await waitFor(() => expect(downloads).toHaveLength(2));
    expect(downloads[1]).toBe("project_library.ris");

    const exportCalls = calls.filter((c) => c.url.startsWith("/api/sources/library."));
    expect(exportCalls.map((c) => c.url)).toEqual([
      "/api/sources/library.bib",
      "/api/sources/library.ris",
    ]);
    expect(exportCalls.every((c) => c.token === "unit-test-token")).toBe(true);
    expect(clickSpy).toHaveBeenCalledTimes(2);
  });

  it("导出失败时展示错误 toast 与页面提示，且不触发下载", async () => {
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/sources") return jsonResp([]);
      if (url === "/api/sources/library.bib") return jsonResp({ detail: "项目资料库不可用" }, 500);
      return jsonResp({});
    }) as typeof globalThis.fetch;

    renderWithRouter(<SourcesView />);
    await waitFor(() => expect(screen.getByRole("button", { name: "导出 .bib" })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "导出 .bib" }));

    await waitFor(() =>
      expect(
        useToastStore
          .getState()
          .toasts.some((t) => t.kind === "error" && t.message.includes("导出 .bib 失败")),
      ).toBe(true),
    );
    expect(screen.getByText(/导出 \.bib 失败：项目资料库不可用/)).toBeTruthy();
    expect(clickSpy).not.toHaveBeenCalled();
  });
});
