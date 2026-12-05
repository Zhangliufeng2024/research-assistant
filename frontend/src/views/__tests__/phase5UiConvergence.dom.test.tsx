// @vitest-environment jsdom
/* Phase 5 UI 收敛回归测试：
 * - IdeaExecuteModal：3 大研究意图分组（快速直出 / 深度调研与分析 / 完整论文成稿）+ 可折叠「高级编排（dynamic）」；
 * - LibraryView：顶部 header 在所有标签页均展示工作区信息与 `.research.zip` 快速导出按钮。
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { IdeaExecuteModal } from "@/components/chat/IdeaExecuteModal";
import { useToastStore } from "@/stores/toastStore";
import { LibraryView } from "@/views/LibraryView";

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
  } as unknown as Response;
}

const HOME_MOCK = {
  project: { id: "p-conv", name: "收敛测试工作区", root: "D:/ws/convergence-demo", instructions: "" },
  overview: { counts: {}, uncovered_claims: 0 },
  quality: {
    ready_for_synthesis: true,
    failed_runs: 0,
    orphan_evidence: 0,
    stale_evidence: 0,
    claims: { total: 2, supported: 2, uncovered: 0, conflicted: 0 },
  },
  tasks: [],
  usage: { summary: { cost_usd: 0.12, total_tokens: 600, turns: 1, runs: 1, seconds: 2.0 } },
};

beforeEach(() => {
  localStorage.clear();
  for (const t of useToastStore.getState().toasts) {
    useToastStore.getState().dismiss(t.id);
  }
  URL.createObjectURL = vi.fn(() => "blob:mock-zip");
  URL.revokeObjectURL = vi.fn();
});

afterEach(() => {
  cleanup();
  globalThis.fetch = origFetch;
  URL.createObjectURL = origCreateObjectURL;
  URL.revokeObjectURL = origRevokeObjectURL;
  delete window.__RA_API_TOKEN__;
  localStorage.clear();
  vi.restoreAllMocks();
});

describe("IdeaExecuteModal 研究意图分组与高级编排折叠", () => {
  it("呈现 3 大主意图组，高级编排默认折叠且展开后可切换至 dynamic", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/brief")) {
        return jsonResp({
          ok: true,
          title: "整理实验思路",
          goal: "完成最小可行验证脚本",
          workflow_id: "single",
          reason: "适合快速直接产出",
          attachments: [],
          used_llm: false,
        });
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    const onLaunch = vi.fn(async () => {});
    render(
      <IdeaExecuteModal
        open
        sessionId="s-group"
        draftMessages={[{ role: "user", content: "写一个最小脚本验证思路" }]}
        pendingAttachments={[]}
        taskBusy={false}
        onClose={() => {}}
        onLaunch={onLaunch}
      />,
    );

    const groups = await screen.findByTestId("primary-intent-groups");
    expect(within(groups).getByText("快速直出")).toBeTruthy();
    expect(within(groups).getByText("深度调研与分析")).toBeTruthy();
    expect(within(groups).getByText("完整论文成稿")).toBeTruthy();

    // 深度调研与分析下包含 research_sprint 与 data_analysis 两个子模式
    expect(within(groups).getByRole("button", { name: /研究冲刺/ })).toBeTruthy();
    expect(within(groups).getByRole("button", { name: /数据分析/ })).toBeTruthy();

    // 高级编排默认折叠，未展开时不展示 dynamic 选项按钮
    const advToggle = screen.getByRole("button", { name: /高级编排/ });
    expect(advToggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("button", { name: /动态编排/ })).toBeNull();

    // 点击切换到 research_sprint，验证 aria-pressed 更新
    const sprintBtn = within(groups).getByRole("button", { name: /研究冲刺/ });
    fireEvent.click(sprintBtn);
    expect(sprintBtn.getAttribute("aria-pressed")).toBe("true");

    // 展开高级编排并选择 dynamic
    fireEvent.click(advToggle);
    expect(advToggle.getAttribute("aria-expanded")).toBe("true");
    const dynamicBtn = screen.getByRole("button", { name: /动态编排/ });
    fireEvent.click(dynamicBtn);
    expect(dynamicBtn.getAttribute("aria-pressed")).toBe("true");

    fireEvent.click(screen.getByRole("button", { name: /立即启动执行/ }));
    await waitFor(() => expect(onLaunch).toHaveBeenCalledOnce());
    expect(onLaunch).toHaveBeenCalledWith(expect.objectContaining({ workflowId: "dynamic" }));
  });

  it("当 /brief 推荐 dynamic 时自动展开高级编排，并保留全部 5 个工作流 ID", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/brief")) {
        return jsonResp({
          ok: true,
          title: "多视角并行编排任务",
          goal: "由协调 Agent 动态编排多路任务",
          workflow_id: "dynamic",
          reason: "多路任务结构不固定",
          attachments: [],
          used_llm: true,
        });
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    const onLaunch = vi.fn(async () => {});
    render(
      <IdeaExecuteModal
        open
        sessionId="s-dyn"
        draftMessages={[{ role: "user", content: "多任务动态编排" }]}
        pendingAttachments={[]}
        taskBusy={false}
        onClose={() => {}}
        onLaunch={onLaunch}
      />,
    );

    const dynamicBtn = await screen.findByRole("button", { name: /动态编排/ });
    expect(dynamicBtn.getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByRole("button", { name: /高级编排/ }).getAttribute("aria-expanded")).toBe("true");

    // 切换回完整论文成稿（paper）并提交
    const paperBtn = screen.getByRole("button", { name: /完整论文成稿/ });
    fireEvent.click(paperBtn);
    expect(paperBtn.getAttribute("aria-pressed")).toBe("true");

    fireEvent.click(screen.getByRole("button", { name: /立即启动执行/ }));
    await waitFor(() => expect(onLaunch).toHaveBeenCalledOnce());
    expect(onLaunch).toHaveBeenCalledWith(expect.objectContaining({ workflowId: "paper" }));
  });
});

describe("LibraryView 顶部工作区信息与全局快速导出", () => {
  it("在 papers/sources/evidence 等非总览标签页均直接暴露工作区信息与 .research.zip 导出按钮", async () => {
    window.__RA_API_TOKEN__ = "token-conv";
    const fetchCalls: Array<{ url: string; token: string | null }> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      fetchCalls.push({ url, token: new Headers(init?.headers).get("X-RA-Token") });
      if (url === "/api/project/home") return jsonResp(HOME_MOCK);
      if (url === "/api/project/export") {
        return {
          ok: true,
          status: 200,
          headers: new Headers({
            "content-type": "application/zip",
            "content-disposition": 'attachment; filename="convergence.research.zip"',
          }),
          blob: async () => new Blob(["zip"]),
        } as unknown as Response;
      }
      if (url === "/api/research/overview") return jsonResp({ counts: {}, uncovered_claims: 0 });
      if (url === "/api/research/evidence-matrix") {
        return jsonResp({
          rows: [],
          unlinked_evidence: [],
          summary: { claims: { total: 0, supported: 0, uncovered: 0 }, ready_for_synthesis: true },
        });
      }
      return jsonResp([]);
    }) as typeof globalThis.fetch;

    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    render(
      <MemoryRouter initialEntries={["/papers"]}>
        <LibraryView />
      </MemoryRouter>,
    );

    // 初始落在「成果文库 (papers)」标签页，顶部已显示工作区信息与导出按钮
    expect(screen.getByRole("tab", { name: "成果文库" }).getAttribute("aria-selected")).toBe("true");
    const headerWorkspace = await screen.findByTestId("library-header-workspace");
    expect(within(headerWorkspace).getByText("收敛测试工作区")).toBeTruthy();
    expect(within(headerWorkspace).getByText("D:/ws/convergence-demo")).toBeTruthy();

    const headerExportBtn = screen.getByTestId("library-header-export");
    expect(headerExportBtn.textContent).toContain(".research.zip");

    // 切换到「参考资料 (sources)」与「证据与主张 (evidence)」，header 导出入口依然可见
    fireEvent.click(screen.getByRole("tab", { name: "参考资料" }));
    expect(await screen.findByText("导入资料")).toBeTruthy();
    expect(screen.getByTestId("library-header-export")).toBeTruthy();

    fireEvent.click(screen.getByRole("tab", { name: "证据与主张" }));
    expect(await screen.findByText("研究工作台")).toBeTruthy();
    expect(screen.getByTestId("library-header-export")).toBeTruthy();

    // 无需切回总览，直接点击顶部导出按钮即可触发下载
    fireEvent.click(screen.getByTestId("library-header-export"));
    await waitFor(() => expect(fetchCalls.some((c) => c.url === "/api/project/export")).toBe(true));
    const exportCall = fetchCalls.find((c) => c.url === "/api/project/export");
    expect(exportCall?.token).toBe("token-conv");
    await waitFor(() => expect(clickSpy).toHaveBeenCalled());
  });
});
