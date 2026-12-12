// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { Composer } from "@/components/chat/Composer";
import { ResearchView } from "../ResearchView";
import { SourcesView } from "../SourcesView";

function jsonResp(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.restoreAllMocks();
});

describe("P4: ResearchView Rebuttal SQLite migration & workflow trigger", () => {
  it("migrates legacy localStorage rebuttals, updates/deletes via API, and triggers rebuttal workflow", async () => {
    localStorage.setItem(
      "ra.rebuttalComments",
      JSON.stringify([
        {
          id: "legacy-1",
          reviewer: "R1",
          severity: "Major",
          status: "open",
          comment: "Legacy comment to migrate",
          linkedClaimId: "",
          changeSummary: "Sec 3",
          response: "Initial draft",
        },
      ]),
    );

    const calls: Array<{ url: string; method: string; body: unknown }> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
      calls.push({ url, method, body });

      if (url === "/api/research/overview") {
        return jsonResp({ counts: {}, uncovered_claims: 0 });
      }
      if (url === "/api/research/items" || url === "/api/research/claims" || url === "/api/research/decisions" || url === "/api/research/evidence" || url === "/api/sources") {
        return jsonResp([]);
      }
      if (url === "/api/research/evidence-matrix") {
        return jsonResp({ rows: [], unlinked_evidence: [], summary: { claims: { total: 0, supported: 0, uncovered: 0 }, ready_for_synthesis: true } });
      }
      if (url === "/api/research/rebuttal" && method === "GET") {
        return jsonResp([]);
      }
      if (url === "/api/research/rebuttal" && method === "POST") {
        return jsonResp({ id: "reb-sqlite-1", ...(body as Record<string, unknown>) });
      }
      if (url === "/api/research/rebuttal/reb-sqlite-1" && method === "PUT") {
        return jsonResp({
          id: "reb-sqlite-1",
          reviewer: "R1",
          severity: "Major",
          comment: "Legacy comment to migrate",
          change_summary: "Sec 3",
          ...(body as Record<string, unknown>),
        });
      }
      if (url === "/api/research/rebuttal/reb-sqlite-1" && method === "DELETE") {
        return jsonResp({ deleted: true, id: "reb-sqlite-1" });
      }
      return jsonResp({ ok: true });
    }) as typeof globalThis.fetch;

    render(
      <MemoryRouter>
        <ResearchView />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(
        calls.some(
          (c) =>
            c.url === "/api/research/rebuttal" &&
            c.method === "POST" &&
            (c.body as Record<string, unknown>)?.comment === "Legacy comment to migrate",
        ),
      ).toBe(true);
    });
    expect(localStorage.getItem("ra.rebuttalComments")).toBeNull();

    fireEvent.click(screen.getByRole("tab", { name: /审稿返修矩阵/ }));
    expect(await screen.findByText("Legacy comment to migrate")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("返修状态 R1"), { target: { value: "addressed" } });
    await waitFor(() => {
      expect(calls.some((c) => c.url === "/api/research/rebuttal/reb-sqlite-1" && c.method === "PUT")).toBe(true);
    });

    fireEvent.click(screen.getByRole("button", { name: "一键触发 Rebuttal 工作流" }));
    await waitFor(() => {
      const jobCall = calls.find((c) => c.url === "/api/scheduler/jobs" && c.method === "POST");
      expect(jobCall).toBeTruthy();
      expect((jobCall?.body as Record<string, unknown>)?.workflow_id).toBe("rebuttal");
    });

    fireEvent.click(screen.getByRole("button", { name: "删除" }));
    await waitFor(() => {
      expect(calls.some((c) => c.url === "/api/research/rebuttal/reb-sqlite-1" && c.method === "DELETE")).toBe(true);
    });
  });
});

describe("P4: SourcesView Zotero, OA import, and source_type upload", () => {
  it("supports standard upload source_type, OA import, and Zotero list/import", async () => {
    const calls: Array<{ url: string; method: string; body: unknown }> = [];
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

      if (url === "/api/sources") {
        return jsonResp([]);
      }
      if (url === "/api/sources/import-oa") {
        return jsonResp({ title: "OA Paper", bib_key: "oa2025" });
      }
      if (url === "/api/sources/import-zotero") {
        const b = body as Record<string, unknown>;
        if (b?.action === "list") {
          return jsonResp({ collections: ["MyCol"] });
        }
        return jsonResp({ imported_count: 2 });
      }
      return jsonResp({ sources: [] });
    }) as typeof globalThis.fetch;

    const { container } = render(
      <MemoryRouter>
        <SourcesView />
      </MemoryRouter>,
    );

    // Upload with source_type=standard
    fireEvent.change(screen.getByLabelText("文献类型"), { target: { value: "standard" } });
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    const file = new File(["std content"], "GB50010.pdf", { type: "application/pdf" });
    fireEvent.change(fileInput, { target: { files: [file] } });
    await waitFor(() => {
      const up = calls.find((c) => c.url === "/api/sources/upload" && c.method === "POST");
      expect(up).toBeTruthy();
      expect((up?.body as FormData).get("source_type")).toBe("standard");
    });

    // OA import
    fireEvent.click(screen.getByRole("button", { name: /OA 全文一键入库/ }));
    fireEvent.change(screen.getByLabelText("OA 文献标识（DOI / arXiv ID / URL）"), {
      target: { value: "2303.08774" },
    });
    fireEvent.click(screen.getByRole("button", { name: "一键入库 OA 全文" }));
    await waitFor(() => {
      const oa = calls.find((c) => c.url === "/api/sources/import-oa" && c.method === "POST");
      expect(oa?.body).toEqual({ identifier: "2303.08774" });
    });

    // Zotero sync
    fireEvent.click(screen.getByRole("button", { name: /Zotero 同步/ }));
    fireEvent.click(screen.getByRole("button", { name: "列出 Collections" }));
    expect(await screen.findByRole("button", { name: "MyCol" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "MyCol" }));
    fireEvent.click(screen.getByRole("button", { name: "同步导入 Zotero" }));
    await waitFor(() => {
      const imp = calls.find(
        (c) =>
          c.url === "/api/sources/import-zotero" &&
          (c.body as Record<string, unknown>)?.action === "import",
      );
      expect(imp?.body).toEqual({ action: "import", collection_name: "MyCol" });
    });
  });
});

describe("P4: Composer @mention real-time refresh", () => {
  it("refreshes /api/sources and /api/research/claims every time @ popover opens", async () => {
    let sourceFetchCount = 0;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/sources") {
        sourceFetchCount += 1;
        return jsonResp(
          sourceFetchCount === 1
            ? [{ id: "s1", name: "first.pdf", kind: "pdf" }]
            : [{ id: "s2", name: "second.pdf", kind: "pdf" }],
        );
      }
      if (url === "/api/research/claims") {
        return jsonResp([]);
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    const onSend = vi.fn();
    render(
      <Composer
        running={false}
        pendingAttachments={[]}
        attaching={false}
        onAttach={vi.fn()}
        onRemoveAttachment={vi.fn()}
        onSend={onSend}
        onStop={vi.fn()}
      />,
    );
    const textarea = screen.getByRole("textbox");

    // First @ open
    fireEvent.change(textarea, { target: { value: "@", selectionStart: 1 } });
    fireEvent.select(textarea, { target: { selectionStart: 1 } });
    expect(await screen.findByText("first.pdf")).toBeTruthy();

    // Close popover by clearing text, then reopen @
    fireEvent.change(textarea, { target: { value: "", selectionStart: 0 } });
    fireEvent.select(textarea, { target: { selectionStart: 0 } });
    fireEvent.change(textarea, { target: { value: "@", selectionStart: 1 } });
    fireEvent.select(textarea, { target: { selectionStart: 1 } });

    expect(await screen.findByText("second.pdf")).toBeTruthy();
    expect(sourceFetchCount).toBeGreaterThanOrEqual(2);
  });
});
