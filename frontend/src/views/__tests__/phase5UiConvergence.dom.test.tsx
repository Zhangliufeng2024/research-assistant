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
import { SettingsView } from "@/views/SettingsView";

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

describe("IdeaExecuteModal 研究意图分组", () => {
  it("呈现 3 大主意图组，并可切换至研究冲刺与完整论文成稿", async () => {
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

    expect(within(groups).getByRole("button", { name: /研究冲刺/ })).toBeTruthy();
    expect(within(groups).getByRole("button", { name: /数据分析/ })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /动态编排/ })).toBeNull();

    const sprintBtn = within(groups).getByRole("button", { name: /研究冲刺/ });
    fireEvent.click(sprintBtn);
    expect(sprintBtn.getAttribute("aria-pressed")).toBe("true");

    fireEvent.click(screen.getByRole("button", { name: /立即启动执行/ }));
    await waitFor(() => expect(onLaunch).toHaveBeenCalledOnce());
    expect(onLaunch).toHaveBeenCalledWith(expect.objectContaining({ workflowId: "research_sprint" }));
  });

  it("当 enable_dynamic_workflow 开启时展示动态编排卡片并支持选中启动", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/settings") {
        return jsonResp({ configured: true, enable_dynamic_workflow: true });
      }
      if (url.endsWith("/brief")) {
        return jsonResp({
          ok: true,
          title: "快速起草工程职称论文",
          goal: "按多阶段协同撰写中文工程职称论文",
          workflow_id: "dynamic",
          reason: "适合灵活多阶段协同编排",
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
        draftMessages={[{ role: "user", content: "起草一篇中文工程职称论文" }]}
        pendingAttachments={[]}
        taskBusy={false}
        onClose={() => {}}
        onLaunch={onLaunch}
      />,
    );

    const groups = await screen.findByTestId("primary-intent-groups");
    const dynBtn = await within(groups).findByRole("button", { name: /动态编排/ });
    expect(dynBtn).toBeTruthy();
    await waitFor(() => expect(dynBtn.getAttribute("aria-pressed")).toBe("true"));

    fireEvent.click(screen.getByRole("button", { name: /立即启动执行/ }));
    await waitFor(() => expect(onLaunch).toHaveBeenCalledOnce());
    expect(onLaunch).toHaveBeenCalledWith(expect.objectContaining({ workflowId: "dynamic" }));
  });
});

describe("SettingsView 动态工作流开关", () => {
  it("展示动态工作流开关并随配置保存持久化", async () => {
    const savedBodies: Array<Record<string, unknown>> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/settings" && (!init?.method || init.method === "GET")) {
        return jsonResp({
          configured: true,
          llm_model: "deepseek-chat",
          llm_base_url: "https://api.deepseek.com",
          llm_provider: "openai",
          llm_api_key_masked: "sk-1***234",
          enable_dynamic_workflow: false,
        });
      }
      if (url === "/api/settings" && init?.method === "POST") {
        savedBodies.push(JSON.parse(String(init.body || "{}")));
        return jsonResp({
          ok: true,
          env_file: ".env",
          llm_api_key_masked: "sk-1***234",
        });
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    render(
      <MemoryRouter>
        <SettingsView />
      </MemoryRouter>,
    );

    const toggle = (await screen.findByLabelText(/启用动态工作流（实验性/)) as HTMLInputElement;
    expect(toggle.checked).toBe(false);

    fireEvent.click(toggle);
    expect(toggle.checked).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
    await waitFor(() => expect(savedBodies).toHaveLength(1));
    expect(savedBodies[0]?.enable_dynamic_workflow).toBe(true);
  });
});

describe("LibraryView 全局快速导出", () => {
  it("在 sources/artifacts/evidence 等非总览标签页均直接暴露 .research.zip 导出按钮", async () => {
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
      <MemoryRouter initialEntries={["/artifacts"]}>
        <LibraryView />
      </MemoryRouter>,
    );

    expect(screen.getByRole("tab", { name: "产物审阅" }).getAttribute("aria-selected")).toBe("true");
    await waitFor(() => {
      expect(fetchCalls.some((c) => c.url === "/api/project/home")).toBe(true);
    });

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
