// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Markdown } from "@/components/Markdown";

const origFetch = globalThis.fetch;
const origCreateObjectUrl = URL.createObjectURL;
const origRevokeObjectUrl = URL.revokeObjectURL;

afterEach(() => {
  cleanup();
  delete window.__RA_API_TOKEN__;
  globalThis.fetch = origFetch;
  URL.createObjectURL = origCreateObjectUrl;
  URL.revokeObjectURL = origRevokeObjectUrl;
  vi.restoreAllMocks();
});

describe("Markdown 内嵌鉴权图片", () => {
  it("遇到 /api/workspace/docx-media 时携带 X-RA-Token 拉取 Blob URL 并渲染 img", async () => {
    window.__RA_API_TOKEN__ = "tok-docx-img";
    const fetchMock = vi.fn(async () => {
      return {
        ok: true,
        status: 200,
        blob: async () => new Blob([new Uint8Array([137, 80, 78, 71])], { type: "image/png" }),
      } as unknown as Response;
    });
    globalThis.fetch = fetchMock as typeof globalThis.fetch;
    URL.createObjectURL = vi.fn(() => "blob:docx-img-1");
    URL.revokeObjectURL = vi.fn();

    render(<Markdown>{"![图4](/api/workspace/docx-media?path=draft.docx&rel_id=rId5&v=1)"}</Markdown>);

    const img = await screen.findByRole("img", { name: "图4" });
    expect(img.getAttribute("src")).toBe("blob:docx-img-1");
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/workspace/docx-media?path=draft.docx&rel_id=rId5&v=1");
    expect(new Headers(init.headers).get("X-RA-Token")).toBe("tok-docx-img");
  });

  it("普通外链图片直接透传 src，不走 Blob 代理", () => {
    render(<Markdown>{"![外链](https://example.com/a.png)"}</Markdown>);
    const img = screen.getByRole("img", { name: "外链" });
    expect(img.getAttribute("src")).toBe("https://example.com/a.png");
  });
});
