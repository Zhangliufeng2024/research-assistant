// @vitest-environment jsdom
/* RA-PROD-9 / RA-PROD-18：ResearchView 证据/关联 CRUD 的 DOM 集成测试。
 *
 * 覆盖点：
 *   ① 页面不再提供手输主张 UUID 的输入框（placeholder 含「主张 ID」）；
 *   ② 矩阵行点击「关联证据」后渲染选择证据的 <select>（而非文本框）；
 *   ③ 提交新增证据表单会发出 POST /api/research/evidence。
 */
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ResearchView } from "@/views/ResearchView";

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

const OVERVIEW = { counts: { research_items: 1, claims: 1, evidence: 1, decisions: 0, research_runs: 0 }, uncovered_claims: 1 };
const CLAIMS = [{ id: "c1", text: "方法 A 在三个数据集上优于基线", status: "proposed", confidence: null, evidence_links: [] }];
const MATRIX = {
  rows: [
    {
      claim: { id: "c1", text: "方法 A 在三个数据集上优于基线", status: "proposed", confidence: null },
      cells: [],
    },
  ],
  unlinked_evidence: [{ id: "e1", source_anchor: "paper.pdf#p3", excerpt: "在数据集 X 上提升 3.2%" }],
  summary: { claims: { total: 1, supported: 0, uncovered: 1, conflicted: 0 }, stale_evidence: 0, ready_for_synthesis: false },
};

type FetchCall = { url: string; method: string; body: unknown };

let calls: FetchCall[] = [];

function installMockFetch() {
  calls = [];
  globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method || "GET").toUpperCase();
    const rawBody = typeof init?.body === "string" ? (JSON.parse(init.body) as unknown) : undefined;
    calls.push({ url, method, body: rawBody });

    if (method === "POST" && url === "/api/research/evidence") {
      return jsonResp({ id: "e-new", source_anchor: "paper.pdf#p7", excerpt: "新摘录", kind: "source" });
    }
    if (method === "POST" && url.startsWith("/api/research/claims/") && url.endsWith("/evidence")) {
      return jsonResp({ claim_id: "c1", evidence_id: "e1", relation: "supports", strength: null, created_at: 1 });
    }
    if (method === "POST" && url === "/api/research/decisions") {
      return jsonResp({ id: "d1", title: "采用方法 A", rationale: "", status: "active" });
    }
    if (method === "PATCH" && url === "/api/research/claims/c1") {
      return jsonResp({ id: "c1", text: "更新后的主张" });
    }
    if (url === "/api/research/overview") return jsonResp(OVERVIEW);
    if (url === "/api/research/items") return jsonResp([]);
    if (url === "/api/research/claims") return jsonResp(CLAIMS);
    if (url === "/api/research/decisions") return jsonResp([]);
    if (url === "/api/research/evidence-matrix") return jsonResp(MATRIX);
    return jsonResp([]);
  }) as typeof globalThis.fetch;
}

beforeEach(() => {
  localStorage.clear();
  installMockFetch();
});

afterEach(() => {
  cleanup();
  globalThis.fetch = origFetch;
  vi.restoreAllMocks();
});

async function renderView() {
  render(<ResearchView />);
  // 等待首次 refresh 完成（证据矩阵已被拉取即代表初始数据到位）。
  await waitFor(() => {
    expect(calls.filter(c => c.url === "/api/research/evidence-matrix").length).toBeGreaterThan(0);
  });
  await screen.findByText("研究工作台");
}

describe("ResearchView 证据/关联 CRUD", () => {
  it("不再存在 placeholder 含「主张 ID」的手输 UUID 输入框", async () => {
    await renderView();

    expect(screen.queryByPlaceholderText(/主张 ID/)).toBeNull();
    const inputs = Array.from(document.querySelectorAll("input, textarea"));
    const idInputs = inputs.filter(node => {
      const placeholder = node.getAttribute("placeholder") || "";
      return placeholder.includes("主张 ID") || placeholder.trim() === "ID";
    });
    expect(idInputs).toHaveLength(0);
  });

  it("点击矩阵行的「关联证据」会渲染证据下拉 select", async () => {
    await renderView();

    fireEvent.click(screen.getByRole("button", { name: "证据矩阵" }));
    const linkBtn = await screen.findByRole("button", { name: "关联证据" });
    fireEvent.click(linkBtn);

    const select = await screen.findByTestId("link-evidence-select");
    expect(select.tagName).toBe("SELECT");
    // 选项来自 matrix.unlinked_evidence，展示来源锚点而非 UUID。
    expect(screen.getByRole("option", { name: "paper.pdf#p3" })).toBeTruthy();
    // 关系可选支持/反驳。
    expect(screen.getByRole("option", { name: "支持" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "反驳" })).toBeTruthy();
  });

  it("提交新增证据表单会 POST /api/research/evidence 并刷新矩阵", async () => {
    await renderView();

    fireEvent.change(screen.getByPlaceholderText(/来源锚点/), { target: { value: "paper.pdf#p7" } });
    fireEvent.change(screen.getByPlaceholderText(/证据摘录/), { target: { value: "新摘录" } });
    fireEvent.click(screen.getByRole("button", { name: "保存证据" }));

    await waitFor(() => {
      const post = calls.find(c => c.method === "POST" && c.url === "/api/research/evidence");
      expect(post).toBeTruthy();
      expect(post?.body).toEqual({ source_anchor: "paper.pdf#p7", excerpt: "新摘录" });
    });

    // 提交后触发刷新（证据矩阵被重新拉取）。
    await waitFor(() => {
      expect(calls.filter(c => c.url === "/api/research/evidence-matrix").length).toBeGreaterThan(1);
    });
  });
});
