// @vitest-environment jsdom
/* 极简壳层集成：默认落入常驻对话工作台（/）、导航切换保草稿（U-4）、
 * 检查器按需开关（默认不占位）、会话二级抽屉。
 */
import { render, cleanup, screen, fireEvent, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "@/App";
import { Composer } from "@/components/chat/Composer";
import { WorkspaceModal } from "@/components/chat/WorkspaceModal";
import { NavRail } from "@/components/layout/NavRail";
import { ChatView } from "@/views/ChatView";
import { SessionDrawer } from "@/components/layout/SessionDrawer";
import { useChatStore } from "@/stores/chatStore";
import { useUiStore } from "@/stores/uiStore";
import { recordConfiguredModels } from "@/lib/modelHistory";
import { recordRecentWorkspace } from "@/lib/workspaceHistory";
import { ONBOARDING_KEY } from "@/hooks/useFirstRunWizard";
import { useHotkeys } from "@/hooks/useHotkeys";
import { renderWithRouter } from "@/test/domTestUtils";

function stubMatchMedia(matches: boolean) {
  window.matchMedia = ((query: string) =>
    ({
      matches,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }) as unknown as MediaQueryList) as unknown as typeof window.matchMedia;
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
});

afterEach(() => {
  cleanup();
  // @ts-expect-error 测试后移除桩，避免影响其它用例
  delete window.matchMedia;
  localStorage.clear();
});

describe("默认首页与 U-4 常驻会话区", () => {
  it("默认根路径 / 直接展示对话工作台，切走再回草稿原样保留", async () => {
    const user = userEvent.setup();
    render(<App />);

    const composer = await screen.findByPlaceholderText("输入消息，与助手讨论…");
    const section = screen.getByRole("region", { name: "会话区" }) as HTMLElement;
    expect(section.className).not.toContain("hidden");

    await user.type(composer, "常驻草稿记忆");

    // 经导航栏切到「资料」
    await user.click(screen.getByRole("link", { name: "资料" }));
    await waitFor(() => {
      expect(screen.getByRole("main").className).not.toContain("hidden");
    });
    expect(section.className).toContain("hidden");
    expect((screen.getByPlaceholderText("输入消息，与助手讨论…") as HTMLTextAreaElement).value).toBe(
      "常驻草稿记忆",
    );

    // 切回「对话」：直接显示会话区且不强弹会话抽屉挡视野
    await user.click(screen.getByRole("button", { name: "对话" }));
    await waitFor(() => {
      expect(section.className).not.toContain("hidden");
    });
    expect(screen.queryByTestId("session-drawer")).toBeNull();
    expect((screen.getByPlaceholderText("输入消息，与助手讨论…") as HTMLTextAreaElement).value).toBe(
      "常驻草稿记忆",
    );
  });
});

describe("U-11 检查器形态与按需展开", () => {
  it("窄屏（<1280px）：顶栏「文件」入口滑出检查器抽屉", async () => {
    stubMatchMedia(false);
    useUiStore.setState({ inspectorOpen: false });
    renderWithRouter(<ChatView />, "/chat");
    const entry = await screen.findByRole("button", { name: "产出文件" });
    expect(screen.queryByTestId("inspector-drawer")).toBeNull();
    fireEvent.click(entry);
    expect(screen.getByTestId("inspector-drawer")).toBeTruthy();
    expect(screen.getByRole("complementary", { name: "检查器" })).toBeTruthy();
  });

  it("宽屏（≥1280px）：默认收起且无右侧竖条噪音；点击顶栏「文件」才展开内联 dock", async () => {
    stubMatchMedia(true);
    useUiStore.setState({ inspectorOpen: false });
    renderWithRouter(<ChatView />, "/chat");
    const entry = await screen.findByRole("button", { name: "产出文件" });
    expect(screen.queryByText("本会话还没有产物目录。")).toBeNull();
    expect(screen.queryByRole("button", { name: "展开产出文件面板" })).toBeNull();

    fireEvent.click(entry);
    expect(await screen.findByText(/本会话还没有产物目录/)).toBeTruthy();
    expect(screen.queryByTestId("inspector-drawer")).toBeNull();
  });
});

describe("导航栏会话二级抽屉", () => {
  it("打开时渲染会话列表（含新会话草稿行），全局 Esc 关闭", async () => {
    useUiStore.getState().setSessionDrawerOpen(true);
    function HotkeyHost() {
      useHotkeys();
      return null;
    }
    render(
      <>
        <HotkeyHost />
        <SessionDrawer />
      </>,
    );
    expect(screen.getByRole("complementary", { name: "会话列表" })).toBeTruthy();
    expect(screen.getByText("点击输入第一条消息")).toBeTruthy();
    fireEvent.keyDown(document.body, { key: "Escape" });
    await waitFor(() => {
      expect(useUiStore.getState().sessionDrawerOpen).toBe(false);
    });
  });
});

describe("P0/P1/P2 布局与交互改进", () => {
  it("P0：运行态 Composer 空输入显示底部停止按钮，有输入时并存引导发送与停止按钮", () => {
    const onStop = vi.fn();
    render(
      <Composer
        running={true}
        pendingAttachments={[]}
        attaching={false}
        onSend={vi.fn()}
        onAttach={vi.fn()}
        onRemoveAttachment={vi.fn()}
        onStop={onStop}
      />,
    );

    const stopBtn = screen.getByRole("button", { name: "停止生成" });
    expect(stopBtn).toBeTruthy();
    expect(screen.queryByRole("button", { name: "发送引导指令" })).toBeNull();

    fireEvent.click(stopBtn);
    expect(onStop).toHaveBeenCalledTimes(1);

    const box = screen.getByRole("textbox");
    fireEvent.change(box, { target: { value: "换个方向检索" } });
    expect(screen.getByRole("button", { name: "发送引导指令" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "停止生成" })).toBeTruthy();
  });

  it("P1：桌面端统一单列侧栏同时包含主导航与历史会话，收起后完全隐藏并可恢复", async () => {
    stubMatchMedia(true);
    render(<App />);

    const sidebar = await screen.findByTestId("app-sidebar");
    expect(sidebar).toBeTruthy();
    expect(screen.queryByTestId("session-sidebar")).toBeNull();
    expect(screen.getByRole("button", { name: "对话" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "任务" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "资料" })).toBeTruthy();
    expect(screen.getByRole("searchbox", { name: "搜索会话" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "收起侧栏" }));
    expect(screen.queryByTestId("app-sidebar")).toBeNull();

    const expandBtn = screen.getByRole("button", { name: "展开侧栏" });
    fireEvent.click(expandBtn);
    expect(await screen.findByTestId("app-sidebar")).toBeTruthy();
  });

  it("P1：NavRail 暴露新建对话入口，点击「对话」不再双入口切换抽屉", () => {
    const newSessionSpy = vi.spyOn(useChatStore.getState(), "newSession");
    renderWithRouter(<NavRail />, "/");

    fireEvent.click(screen.getByRole("button", { name: "对话" }));
    expect(useUiStore.getState().sessionDrawerOpen).toBe(false);

    fireEvent.click(screen.getByRole("button", { name: "新建对话" }));
    expect(newSessionSpy).toHaveBeenCalledTimes(1);
    newSessionSpy.mockRestore();
  });

  it("P2：窄窗口下工作目录胶囊位于输入框工具栏且保持可见", async () => {
    stubMatchMedia(false);
    const origFetch = globalThis.fetch;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/workspace") {
        return {
          ok: true,
          status: 200,
          headers: new Headers({ "content-type": "application/json" }),
          json: async () => ({
            root: "D:/ws/very-long-workspace-name",
            name: "very-long-workspace-name",
            output_folder: null,
            has_git: false,
          }),
        } as Response;
      }
      return {
        ok: true,
        status: 200,
        headers: new Headers({ "content-type": "application/json" }),
        json: async () => ({ configured: true, llm_model: "gpt-4o" }),
      } as Response;
    }) as typeof globalThis.fetch;

    try {
      renderWithRouter(<ChatView />, "/chat");
      const wsPill = await screen.findByRole("button", { name: /工作目录：very-long-workspace-name/ });
      expect(wsPill.className).toContain("inline-flex");
      expect(wsPill.className).not.toContain("hidden");
      expect(wsPill.className).toContain("max-w-[9rem]");
      expect(wsPill.closest("header")).toBeNull();
    } finally {
      globalThis.fetch = origFetch;
    }
  });

  it("Composer 模型选择器列出已配置模型并支持原地切换", async () => {
    recordConfiguredModels(["deepseek-chat"]);
    const onSelectModel = vi.fn();
    render(
      <Composer
        running={false}
        pendingAttachments={[]}
        attaching={false}
        currentModel="gpt-4o"
        modelOptions={[
          { id: "gpt-4o", badge: "当前" },
          { id: "gpt-4o-mini", badge: "快速" },
          { id: "deepseek-chat", badge: "已配置" },
        ]}
        configured={true}
        onSelectModel={onSelectModel}
        onOpenModelSettings={vi.fn()}
        onSend={vi.fn()}
        onAttach={vi.fn()}
        onRemoveAttachment={vi.fn()}
      />,
    );

    const trigger = screen.getByRole("button", { name: "切换模型" });
    expect(trigger.textContent).toContain("gpt-4o");
    fireEvent.click(trigger);

    const menu = await screen.findByTestId("model-switcher-menu");
    expect(menu.textContent).toContain("gpt-4o-mini");
    expect(menu.textContent).toContain("deepseek-chat");

    fireEvent.click(screen.getByRole("menuitem", { name: /gpt-4o-mini/ }));
    expect(onSelectModel).toHaveBeenCalledWith("gpt-4o-mini");
  });

  it("空会话居中首屏：欢迎语、Composer 与建议项同屏居中，有消息后切回底部布局", async () => {
    stubMatchMedia(true);
    renderWithRouter(<ChatView />, "/chat");

    expect(await screen.findByTestId("centered-empty-state")).toBeTruthy();
    expect(screen.getByText("今天想探索什么 Idea？")).toBeTruthy();

    useChatStore.setState((s) => ({
      chat: {
        ...s.chat,
        items: [{ kind: "user", text: "你好", t: Date.now() }],
      },
    }));

    await waitFor(() => {
      expect(screen.queryByTestId("centered-empty-state")).toBeNull();
    });
  });

  it("WorkspaceModal 展示最近工作目录并可一键切换", async () => {
    recordRecentWorkspace({ root: "D:/projects/alpha", name: "alpha" });
    recordRecentWorkspace({ root: "D:/projects/current", name: "current" });

    const origFetch = globalThis.fetch;
    const calls: Array<{ url: string; method?: string; body?: string }> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, method: init?.method, body: init?.body ? String(init.body) : undefined });
      if (url === "/api/workspace") {
        return {
          ok: true,
          status: 200,
          headers: new Headers({ "content-type": "application/json" }),
          json: async () => ({
            root: "D:/projects/alpha",
            name: "alpha",
            output_folder: null,
            has_git: false,
          }),
        } as Response;
      }
      return {
        ok: true,
        status: 200,
        headers: new Headers({ "content-type": "application/json" }),
        json: async () => ({ ok: true, root: "D:/projects/alpha" }),
      } as Response;
    }) as typeof globalThis.fetch;

    const onSwitched = vi.fn();
    try {
      render(
        <WorkspaceModal
          info={{ root: "D:/projects/current", name: "current", output_folder: null, has_git: false }}
          onClose={vi.fn()}
          onSwitched={onSwitched}
        />,
      );

      const recentBtn = screen.getByRole("button", { name: /alpha/ });
      fireEvent.click(recentBtn);

      await waitFor(() => {
        expect(onSwitched).toHaveBeenCalledTimes(1);
      });
      expect(calls.some((c) => c.url === "/api/workspace/root" && c.body?.includes("D:/projects/alpha"))).toBe(true);
    } finally {
      globalThis.fetch = origFetch;
    }
  });

  it("左下角统一设置菜单：支持切主题、开命令面板与 Esc 关闭", async () => {
    function HotkeyHost() {
      useHotkeys();
      return null;
    }
    renderWithRouter(
      <>
        <HotkeyHost />
        <NavRail />
      </>,
      "/",
    );

    const trigger = screen.getByTestId("sidebar-settings-trigger");
    fireEvent.click(trigger);
    expect(await screen.findByTestId("sidebar-settings-menu")).toBeTruthy();

    const themeItem = screen.getByRole("menuitem", { name: /外观主题/ });
    const before = themeItem.textContent;
    fireEvent.click(themeItem);
    expect(themeItem.textContent).not.toBe(before);

    fireEvent.keyDown(document.body, { key: "Escape" });
    await waitFor(() => {
      expect(screen.queryByTestId("sidebar-settings-menu")).toBeNull();
    });

    fireEvent.click(trigger);
    fireEvent.click(await screen.findByRole("menuitem", { name: /命令面板/ }));
    expect(useUiStore.getState().paletteOpen).toBe(true);
  });
});
