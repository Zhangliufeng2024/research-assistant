// @vitest-environment jsdom
/* Phase 5：LibraryView（4 标签统一资料工作面）、SettingsView（4 标签 + 单一吸底保存栏）、
 * NotificationsPopover 与 3 工作面导航集成测试。 */
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "@/App";
import { NavRail } from "@/components/layout/NavRail";
import { ONBOARDING_KEY } from "@/hooks/useFirstRunWizard";
import { useUiStore } from "@/stores/uiStore";
import { LibraryView } from "@/views/LibraryView";
import { SettingsView } from "@/views/SettingsView";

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

const HOME_MOCK = {
  project: { id: "p1", name: "研究测试项目", root: "D:/ws/demo", instructions: "" },
  overview: { counts: {}, uncovered_claims: 1 },
  quality: {
    ready_for_synthesis: false,
    failed_runs: 0,
    orphan_evidence: 0,
    stale_evidence: 0,
    claims: { total: 3, supported: 2, uncovered: 1, conflicted: 0 },
  },
  threads: [],
  tasks: [],
  usage: { summary: { cost_usd: 0.25, total_tokens: 1200, turns: 2, runs: 1, seconds: 5.0 } },
};

function installMockFetch() {
  globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url === "/api/project/home") return jsonResp(HOME_MOCK);
    if (url === "/api/approvals") return jsonResp([]);
    if (url.startsWith("/api/notifications")) {
      return jsonResp([
        {
          id: "n1",
          kind: "task_done",
          title: "论文流水线已完成",
          message: "生成完成，点击查看交付物",
          object_type: "task",
          object_id: "t1",
          read_at: null,
          created_at: Date.now() / 1000,
        },
      ]);
    }
    if (url === "/api/settings") {
      return jsonResp({
        configured: true,
        llm_provider: "openai",
        llm_model: "gpt-4o",
        llm_base_url: "https://api.openai.com/v1",
        llm_api_key: "sk-1***9",
        ra_fast_model: "gpt-4o-mini",
        ra_context_window: 128000,
        openalex_email: "scholar@univ.edu",
        elsevier_api_key_masked: "elsv***9999",
        elsevier_insttoken_masked: "",
        springer_api_key_masked: "spri***8888",
        semantic_scholar_api_key_masked: "",
        tavily_api_key_masked: "",
      });
    }
    if (url === "/api/status") {
      return jsonResp({
        model: "gpt-4o",
        model_profiles: { default: "gpt-4o", fast: "gpt-4o-mini", strong: "gpt-4o" },
        provider: "openai",
        base_url_host: "api.openai.com",
        output_folder: "writing_outputs",
        repeat_limit: 3,
        pipeline: true,
        auto_continue: true,
        version: "3.7.4",
        python: "3.13",
        active_tasks: 0,
      });
    }
    if (url === "/api/project/instructions") return jsonResp({ instructions: "保持严谨学术风" });
    if (url === "/api/research/overview") return jsonResp({ counts: {}, uncovered_claims: 0 });
    if (url === "/api/research/evidence-matrix") {
      return jsonResp({
        rows: [],
        unlinked_evidence: [],
        summary: { claims: { total: 0, supported: 0, uncovered: 0 }, ready_for_synthesis: true },
      });
    }
    if (url === "/api/workspace") return jsonResp({ root: "D:/ws", name: "ws", output_folder: null, has_git: false });
    return jsonResp([]);
  }) as typeof globalThis.fetch;
}

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem(ONBOARDING_KEY, "1");
  window.location.hash = "";
  useUiStore.setState({
    paletteOpen: false,
    sessionDrawerOpen: false,
    inspectorDrawerOpen: false,
    railCollapsed: false,
    inspectorOpen: false,
    wideLayout: true,
    composerFocusTick: 0,
  });
  installMockFetch();
});

afterEach(() => {
  cleanup();
  globalThis.fetch = origFetch;
  localStorage.clear();
  vi.restoreAllMocks();
});

describe("LibraryView（统一资料工作面）", () => {
  it("呈现 4 个标签页，总览包含至多 3 个行动卡与写作就绪门禁", async () => {
    render(
      <MemoryRouter initialEntries={["/library"]}>
        <LibraryView />
      </MemoryRouter>,
    );

    expect(screen.getByRole("tab", { name: "项目总览" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "参考资料" })).toBeTruthy();
    // B-2：原「成果与变更」已拆成三个平级 tab
    expect(screen.getByRole("tab", { name: "成果文库" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "产物审阅" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "文件变更" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "证据与主张" })).toBeTruthy();

    const cards = await screen.findByTestId("library-action-cards");
    expect(cards.children).toHaveLength(3);
    expect(screen.getByTestId("readiness-gate")).toBeTruthy();
    expect(screen.getByText(/当前尚未满足综合写作就绪门禁/)).toBeTruthy();

    fireEvent.click(screen.getByRole("tab", { name: "参考资料" }));
    expect(await screen.findByText("导入资料")).toBeTruthy();

    // B-2：三层 Tab 已扁平化，「文件变更」是平级 tab（不再是成果与变更下的二级）
    fireEvent.click(screen.getByRole("tab", { name: "文件变更" }));
    expect(await screen.findByRole("heading", { name: "产物变更" })).toBeTruthy();

    fireEvent.click(screen.getByRole("tab", { name: "证据与主张" }));
    expect(await screen.findByText("研究工作台")).toBeTruthy();
  });

  it("兼容 /papers 与 /sources 深链初始落点", async () => {
    const { unmount } = render(
      <MemoryRouter initialEntries={["/sources"]}>
        <LibraryView />
      </MemoryRouter>,
    );
    expect(screen.getByRole("tab", { name: "参考资料" }).getAttribute("aria-selected")).toBe("true");
    unmount();

    render(
      <MemoryRouter initialEntries={["/papers"]}>
        <LibraryView />
      </MemoryRouter>,
    );
    // B-2：/papers 深链直落平级「成果文库」标签
    expect(screen.getByRole("tab", { name: "成果文库" }).getAttribute("aria-selected")).toBe("true");
  });
});

describe("SettingsView（4 标签设置页 + 唯一吸底保存栏）", () => {
  it("展示模型与分级（含 RA_FAST_MODEL 与 RA_CONTEXT_WINDOW）及唯一底部保存栏", async () => {
    render(
      <MemoryRouter>
        <SettingsView />
      </MemoryRouter>,
    );

    expect(screen.getByRole("tab", { name: "模型与分级" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "预算与安全" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "项目指令" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "运行状态" })).toBeTruthy();

    expect(await screen.findByDisplayValue("gpt-4o-mini")).toBeTruthy();
    expect(screen.getByDisplayValue("128000")).toBeTruthy();
    expect(screen.getByText("学术文献检索与防限流增强（可选）")).toBeTruthy();
    expect(screen.getByText("图像生成与视觉审阅")).toBeTruthy();
    expect(screen.getByDisplayValue("scholar@univ.edu")).toBeTruthy();
    expect(screen.getByLabelText(/爱思唯尔 API Key/)).toBeTruthy();
    expect(screen.getByLabelText(/爱思唯尔机构令牌/)).toBeTruthy();
    expect(screen.getByLabelText(/Springer Nature API Key/)).toBeTruthy();
    expect(screen.getByLabelText(/Semantic Scholar API Key/)).toBeTruthy();
    expect(screen.getByLabelText(/TAVILY_API_KEY/)).toBeTruthy();
    expect(screen.getAllByTestId("settings-save-bar")).toHaveLength(1);

    fireEvent.click(screen.getByRole("tab", { name: "预算与安全" }));
    expect(screen.getByText("审批与权限策略")).toBeTruthy();

    fireEvent.click(screen.getByRole("tab", { name: "项目指令" }));
    expect(await screen.findByDisplayValue("保持严谨学术风")).toBeTruthy();
    expect(screen.getByRole("button", { name: "保存项目指令" })).toBeTruthy();

    fireEvent.click(screen.getByRole("tab", { name: "运行状态" }));
    expect(screen.getByText("模型与端点")).toBeTruthy();
  });

  it("支持切换清除已保存的可选学术检索密钥并随表单保存 __CLEAR__", async () => {
    const postBodies: Array<Record<string, unknown>> = [];
    const baseFetch = globalThis.fetch;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/settings" && init?.method === "POST") {
        postBodies.push(JSON.parse(String(init.body || "{}")));
        return jsonResp({
          ok: true,
          env_file: ".env",
          llm_api_key_masked: "sk-1***9",
          elsevier_api_key_masked: "",
          springer_api_key_masked: "spri***8888",
        });
      }
      return baseFetch(input, init);
    }) as typeof globalThis.fetch;

    render(
      <MemoryRouter>
        <SettingsView />
      </MemoryRouter>,
    );

    await screen.findByDisplayValue("scholar@univ.edu");
    const clearButtons = screen.getAllByRole("button", { name: "清除" });
    expect(clearButtons.length).toBeGreaterThanOrEqual(2);

    // 切换清除再撤销再清除第一个（Elsevier API Key）
    fireEvent.click(clearButtons[0]);
    expect(screen.getByRole("button", { name: "撤销清除" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "撤销清除" }));
    expect(screen.queryByRole("button", { name: "撤销清除" })).toBeNull();
    fireEvent.click(screen.getAllByRole("button", { name: "清除" })[0]);

    const s2Input = screen.getByLabelText(/Semantic Scholar API Key/) as HTMLInputElement;
    fireEvent.change(s2Input, { target: { value: "s2-new-key-123456" } });

    fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
    fireEvent.click(await screen.findByRole("button", { name: "覆盖保存" }));

    await waitFor(() => {
      expect(postBodies).toHaveLength(1);
    });
    expect(postBodies[0].openalex_email).toBe("scholar@univ.edu");
    expect(postBodies[0].elsevier_api_key).toBe("__CLEAR__");
    expect(postBodies[0].springer_api_key).toBe("");
    expect(postBodies[0].semantic_scholar_api_key).toBe("s2-new-key-123456");
    await waitFor(() => {
      expect(s2Input.value).toBe("");
      expect(screen.queryByRole("button", { name: "撤销清除" })).toBeNull();
    });
  });
});

describe("NavRail 3 工作面导航与 NotificationsPopover", () => {
  it("侧栏含 3 个主入口 + 左下角统一「设置」菜单，点击「通知与待审批」打开通知浮层", async () => {
    render(
      <MemoryRouter initialEntries={["/"]}>
        <NavRail />
      </MemoryRouter>,
    );

    expect(screen.getByRole("button", { name: "对话" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "任务" }).getAttribute("href")).toBe("/runs");
    expect(screen.getByRole("link", { name: "资料" }).getAttribute("href")).toBe("/library");
    expect(screen.queryByRole("button", { name: "全局搜索" })).toBeNull();
    expect(screen.queryByRole("button", { name: /切换到(浅色|深色)主题/ })).toBeNull();

    const settingsBtn = screen.getByTestId("sidebar-settings-trigger");
    fireEvent.click(settingsBtn);

    const menu = await screen.findByTestId("sidebar-settings-menu");
    expect(menu).toBeTruthy();
    expect(screen.getByRole("menuitem", { name: /模型与系统设置/ }).getAttribute("href")).toBe("/settings");
    expect(screen.getByRole("menuitem", { name: /外观主题/ })).toBeTruthy();
    expect(screen.getByRole("menuitem", { name: /命令面板/ })).toBeTruthy();

    fireEvent.click(screen.getByRole("menuitem", { name: /通知与待审批/ }));
    const popover = await screen.findByTestId("notifications-popover");
    expect(popover).toBeTruthy();
    expect(await screen.findByText("论文流水线已完成")).toBeTruthy();
  });

  it("App 路由支持 /runs、/library 与兼容别名 /tasks、/papers", async () => {
    window.location.hash = "#/runs";
    render(<App />);
    expect(await screen.findByText("运行与队列")).toBeTruthy();

    window.location.hash = "#/library";
    expect(await screen.findByRole("tab", { name: "项目总览" })).toBeTruthy();

    window.location.hash = "#/papers";
    await waitFor(() => {
      // B-2：三层 Tab 已扁平化，/papers 直落到平级的「成果文库」标签
      expect(screen.getByRole("tab", { name: "成果文库" }).getAttribute("aria-selected")).toBe("true");
    });
  });
});

describe("SettingsView 拉取站点模型与启用列表联动", () => {
  it("点击「拉取站点模型」后可搜索、勾选启用、设为主模型并随设置保存 ra_enabled_models", async () => {
    const postCalls: Array<{ url: string; body: Record<string, unknown> }> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/settings/models") {
        const body = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
        postCalls.push({ url, body });
        return jsonResp({
          ok: true,
          models: ["claude-sonnet-5", "deepseek-chat", "gpt-4o", "gpt-4o-mini"],
          count: 4,
        });
      }
      if (url === "/api/settings" && (init?.method === "POST" || init?.method === "PUT")) {
        const body = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
        postCalls.push({ url, body });
        return jsonResp({ ok: true, env_file: ".env", llm_api_key_masked: "sk-1***9" });
      }
      if (url === "/api/settings") {
        return jsonResp({
          configured: true,
          llm_provider: "openai",
          llm_model: "gpt-4o",
          llm_base_url: "https://api.openai.com/v1",
          llm_api_key: "sk-1***9",
          ra_fast_model: "gpt-4o-mini",
          ra_enabled_models: "gpt-4o",
        });
      }
      if (url === "/api/status") return jsonResp({ model: "gpt-4o", model_profiles: {} });
      return jsonResp({});
    }) as typeof globalThis.fetch;

    render(
      <MemoryRouter>
        <SettingsView />
      </MemoryRouter>,
    );

    const fetchBtn = await screen.findByTestId("fetch-models-btn");
    await waitFor(() => expect((fetchBtn as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(fetchBtn);

    const list = await screen.findByTestId("fetched-models-list");
    expect(list.textContent).toContain("deepseek-chat");
    expect(list.textContent).toContain("claude-sonnet-5");

    // 勾选 deepseek-chat
    const checkbox = screen.getByLabelText("deepseek-chat") as HTMLInputElement;
    fireEvent.click(checkbox);
    expect(checkbox.checked).toBe(true);
    expect(screen.getByTestId("enabled-models-chips").textContent).toContain("deepseek-chat");

    // 搜索过滤只剩 claude-sonnet-5
    fireEvent.change(screen.getByRole("searchbox", { name: "搜索筛选站点模型" }), {
      target: { value: "claude" },
    });
    expect(list.textContent).toContain("claude-sonnet-5");
    expect(list.textContent).not.toContain("deepseek-chat");

    // 保存设置并核对 ra_enabled_models
    fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
    fireEvent.click(await screen.findByRole("button", { name: "覆盖保存" }));

    await waitFor(() => {
      const saveReq = postCalls.find((c) => c.url === "/api/settings");
      expect(saveReq).toBeTruthy();
      expect(saveReq?.body.ra_enabled_models).toBe("gpt-4o,deepseek-chat");
    });
  });

  it("buildModelOptions 优先使用 ra_enabled_models 且不限制 12 条上限", async () => {
    const { buildModelOptions } = await import("@/lib/modelHistory");
    const many = Array.from({ length: 15 }, (_, i) => `model-${i + 1}`).join(",");
    const opts = buildModelOptions({
      llm_model: "model-1",
      ra_enabled_models: many,
    });
    expect(opts.length).toBe(15);
    expect(opts[0]).toEqual({ id: "model-1", badge: "当前" });
    expect(opts[14]).toEqual({ id: "model-15", badge: "已启用" });
  });

  it("支持选择 Magpie 预设自动探活并支持生图模型点选", async () => {
    const postCalls: Array<{ url: string; body: Record<string, unknown> }> = [];
    const probeUrls: string[] = [];

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === "POST") {
        const body = init.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
        postCalls.push({ url, body });
        if (url === "/api/settings/models" && body.target === "image") {
          return jsonResp({
            ok: true,
            models: ["claude-sonnet-4-6", "gpt-image-2", "gemini-2.5-flash-image-preview"],
            image_models: ["gemini-2.5-flash-image-preview", "gpt-image-2"],
            count: 3,
          });
        }
        return jsonResp({ ok: true });
      }
      if (url.startsWith("/api/settings/magpie/probe")) {
        probeUrls.push(url);
        return jsonResp({
          ok: true,
          reachable: true,
          models: ["claude-sonnet-4-6", "gpt-5.2", "gpt-image-2"],
          image_models: ["gpt-image-2"],
          count: 3,
        });
      }
      if (url === "/api/settings") {
        return jsonResp({
          configured: false,
          llm_provider: "",
          llm_model: "",
          llm_base_url: "",
          llm_api_key_masked: "",
        });
      }
      if (url === "/api/status") return jsonResp({ model: "", model_profiles: {} });
      return jsonResp({});
    }) as typeof globalThis.fetch;

    render(
      <MemoryRouter>
        <SettingsView />
      </MemoryRouter>,
    );

    const presetSelect = await screen.findByLabelText("服务商预设");
    fireEvent.change(presetSelect, { target: { value: "magpie" } });

    await waitFor(() => {
      expect(probeUrls.length).toBe(1);
    });
    expect((await screen.findByTestId("magpie-probe-status")).textContent).toContain("本地 Magpie 网关在线");
    expect((await screen.findByTestId("fetched-models-list")).textContent).toContain("claude-sonnet-4-6");

    // 点击生图卡片「使用 Magpie 本地网关」并点选生图模型
    fireEvent.click(screen.getByTestId("image-use-magpie-btn"));
    const imagePicker = await screen.findByTestId("image-models-picker");
    expect(imagePicker.textContent).toContain("gpt-image-2");
    expect(imagePicker.textContent).toContain("gemini-2.5-flash-image-preview");

    fireEvent.click(screen.getByRole("button", { name: "gpt-image-2" }));
    const imageModelInput = screen.getByLabelText("IMAGE_MODEL") as HTMLInputElement;
    expect(imageModelInput.value).toBe("gpt-image-2");
    expect(postCalls.some((c) => c.url === "/api/settings/models" && c.body.target === "image")).toBe(true);
  });
});
