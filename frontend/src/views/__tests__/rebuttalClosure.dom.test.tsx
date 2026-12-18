// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { ResearchView } from "../ResearchView";

function jsonResp(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const origCreateObjectURL = URL.createObjectURL;
const origRevokeObjectURL = URL.revokeObjectURL;

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.restoreAllMocks();
  URL.createObjectURL = origCreateObjectURL;
  URL.revokeObjectURL = origRevokeObjectURL;
});

describe("T1: Rebuttal closure UI", () => {
  it("imports a review file, shows warnings, and exports Response_Letter.docx", async () => {
    const calls: Array<{ url: string; method: string; body: unknown }> = [];
    const downloads: string[] = [];
    URL.createObjectURL = vi.fn(() => "blob:mock");
    URL.revokeObjectURL = vi.fn();
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      downloads.push(this.download);
    });

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      const body =
        typeof init?.body === "string"
          ? JSON.parse(init.body)
          : init?.body instanceof FormData
            ? init.body
            : undefined;
      calls.push({ url, method, body });

      if (url === "/api/research/rebuttal" && method === "GET") {
        return jsonResp([]);
      }
      if (url === "/api/research/rebuttal/import" && method === "POST") {
        return jsonResp({
          ok: true,
          imported: 1,
          entries: [
            {
              id: "reb-import-1",
              reviewer: "R1",
              severity: "Major",
              status: "open",
              comment: "Please add an ablation study.",
            },
          ],
          warnings: ["第 9 行：未能归入任何审稿条目的文本（stray text）"],
        });
      }
      if (url === "/api/research/rebuttal/response-letter.docx" && method === "GET") {
        return new Response(new Uint8Array([80, 75, 3, 4]), {
          status: 200,
          headers: {
            "Content-Type":
              "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "Content-Disposition": 'attachment; filename="Response_Letter.docx"',
          },
        });
      }
      return jsonResp({ ok: true });
    }) as typeof globalThis.fetch;

    render(
      <MemoryRouter>
        <ResearchView />
      </MemoryRouter>,
    );
    expect(await screen.findByText("尚未添加审稿意见条目。")).toBeTruthy();

    const fileInput = screen.getByLabelText("审稿意见文件") as HTMLInputElement;
    const file = new File(["Reviewer 1\n1. Please add an ablation study."], "reviews.txt", {
      type: "text/plain",
    });
    fireEvent.change(fileInput, { target: { files: [file] } });
    fireEvent.click(screen.getByRole("button", { name: "导入审稿意见文件" }));

    expect(await screen.findByText("Please add an ablation study.")).toBeTruthy();
    expect(screen.getByText(/已从 reviews.txt 导入 1 条审稿意见/)).toBeTruthy();
    expect(screen.getByText(/未能归入任何审稿条目的文本/)).toBeTruthy();
    const importCall = calls.find(
      (c) => c.url === "/api/research/rebuttal/import" && c.method === "POST",
    );
    expect(importCall?.body).toBeInstanceOf(FormData);
    expect((importCall?.body as FormData).get("file")).toBeInstanceOf(File);

    fireEvent.click(screen.getByRole("button", { name: "导出 Response_Letter.docx" }));
    await waitFor(() => {
      expect(
        calls.some(
          (c) =>
            c.url === "/api/research/rebuttal/response-letter.docx" && c.method === "GET",
        ),
      ).toBe(true);
    });
    await waitFor(() => {
      expect(downloads).toContain("Response_Letter.docx");
    });
  });

  it("requires both original and revised docx files for redline export", async () => {
    const calls: Array<{ url: string; method: string; body: unknown }> = [];
    const downloads: string[] = [];
    URL.createObjectURL = vi.fn(() => "blob:mock");
    URL.revokeObjectURL = vi.fn();
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      downloads.push(this.download);
    });

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      const body = init?.body instanceof FormData ? init.body : undefined;
      calls.push({ url, method, body });

      if (url === "/api/research/rebuttal" && method === "GET") {
        return jsonResp([]);
      }
      if (url === "/api/research/rebuttal/redline" && method === "POST") {
        return new Response(new Uint8Array([80, 75, 3, 4]), {
          status: 200,
          headers: {
            "Content-Type":
              "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "Content-Disposition":
              "attachment; filename=\"draft_.docx\"; filename*=UTF-8''draft_%E4%BF%AE%E8%AE%A2%E7%89%88.docx",
          },
        });
      }
      return jsonResp({ ok: true });
    }) as typeof globalThis.fetch;

    render(
      <MemoryRouter>
        <ResearchView />
      </MemoryRouter>,
    );
    expect(await screen.findByText("尚未添加审稿意见条目。")).toBeTruthy();

    const exportBtn = screen.getByRole("button", {
      name: "导出 Word 修订版 (.docx)",
    }) as HTMLButtonElement;
    expect(exportBtn.disabled).toBe(true);

    const originalInput = screen.getByLabelText("原稿 .docx") as HTMLInputElement;
    const revisedInput = screen.getByLabelText("修订稿 .docx") as HTMLInputElement;
    const originalFile = new File(["old"], "draft.docx", {
      type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    });
    const revisedFile = new File(["new"], "draft_revised.docx", {
      type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    });

    fireEvent.change(originalInput, { target: { files: [originalFile] } });
    expect(exportBtn.disabled).toBe(true);
    fireEvent.change(revisedInput, { target: { files: [revisedFile] } });
    await waitFor(() => {
      expect(exportBtn.disabled).toBe(false);
    });

    fireEvent.click(exportBtn);
    await waitFor(() => {
      const redlineCall = calls.find(
        (c) => c.url === "/api/research/rebuttal/redline" && c.method === "POST",
      );
      expect(redlineCall).toBeTruthy();
      const form = redlineCall?.body as FormData;
      expect(form.get("original")).toBeInstanceOf(File);
      expect(form.get("revised")).toBeInstanceOf(File);
      expect((form.get("original") as File).name).toBe("draft.docx");
      expect((form.get("revised") as File).name).toBe("draft_revised.docx");
    });
    await waitFor(() => {
      expect(downloads).toContain("draft_修订版.docx");
    });
  });
});
