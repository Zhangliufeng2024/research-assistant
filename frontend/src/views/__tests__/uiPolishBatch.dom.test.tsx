// @vitest-environment jsdom
/* UI #1~#9 综合回归测试：
 * - #4/#5/#6: NavRail 品牌点击回首页、内嵌 SessionList 无「新会话 [未发送]」草稿行、
 *   SessionItem 单呼吸灯与无固定 pr-24 过早截断；
 * - #7: ArtifactsPanel 顶栏高度 h-[52px] 对齐且「收起」位于最右侧；
 * - #8: 非对话页收起侧栏时 main[data-sidebar-expand="1"] 与顶栏安全边距；
 * - #9: 右侧产出面板支持左右拖拽调宽、边界钳制、localStorage 持久化与双击/键盘复位。
 */
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "@/App";
import { ArtifactsPanel } from "@/components/chat/ArtifactsPanel";
import { SessionList } from "@/components/chat/SessionList";
import { NavRail } from "@/components/layout/NavRail";
import { ONBOARDING_KEY } from "@/hooks/useFirstRunWizard";
import { emptyChat } from "@/lib/protocolChat";
import { useChatStore } from "@/stores/chatStore";
import {
  DEFAULT_INSPECTOR_WIDTH,
  INSPECTOR_WIDTH_KEY,
  MAX_INSPECTOR_WIDTH,
  MIN_INSPECTOR_WIDTH,
  useUiStore,
} from "@/stores/uiStore";
import { renderWithRouter } from "@/test/domTestUtils";
import { ChatView } from "@/views/ChatView";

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
    inspectorWidth: DEFAULT_INSPECTOR_WIDTH,
    wideLayout: true,
    composerFocusTick: 0,
  });
  useChatStore.setState({
    conn: "idle",
    chat: emptyChat(),
    sessions: [],
    sessionsLoading: false,
    pendingAttachments: [],
    attaching: false,
  });
  globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url === "/api/settings") return jsonResp({ configured: true, llm_model: "gpt-4o" });
    if (url === "/api/workspace") return jsonResp({ root: "D:/ws", name: "ws", output_folder: null, has_git: false });
    if (url === "/api/project/home") {
      return jsonResp({
        project: { id: "p1", name: "Demo", root: "D:/ws", instructions: "" },
        overview: { counts: {}, uncovered_claims: 0 },
        quality: {
          ready_for_synthesis: true,
          failed_runs: 0,
          orphan_evidence: 0,
          stale_evidence: 0,
          claims: { total: 0, supported: 0, uncovered: 0, conflicted: 0 },
        },
        threads: [],
        tasks: [],
        usage: { summary: { cost_usd: 0, total_tokens: 0, turns: 0, runs: 0, seconds: 0 } },
      });
    }
    if (url.startsWith("/api/workspace/tree")) return jsonResp({ items: [] });
    return jsonResp([]);
  }) as typeof globalThis.fetch;
});

afterEach(() => {
  cleanup();
  globalThis.fetch = origFetch;
  // @ts-expect-error 测试后清理桩
  delete window.matchMedia;
  localStorage.clear();
  vi.restoreAllMocks();
});

describe("侧栏与会话列表布局优化（#4/#5/#6）", () => {
  it("#4 & #6：NavRail 点击左上角 Logo 返回首页而非弹命令面板，且内嵌列表不显示未发送草稿行", () => {
    renderWithRouter(<NavRail />, "/runs");

    expect(screen.queryByText("点击输入第一条消息")).toBeNull();
    expect(screen.queryByLabelText("回到未发送的新会话草稿")).toBeNull();

    const brandBtn = screen.getByRole("button", { name: "返回对话工作台" });
    fireEvent.click(brandBtn);
    expect(useUiStore.getState().paletteOpen).toBe(false);
    expect(window.location.hash).toBe("#/");
  });

  it("#5：运行中会话行仅保留 1 个状态脉冲点，且常态不再使用 pr-24 截断标题", () => {
    useChatStore.setState({
      chat: { ...emptyChat(), sessionId: "s-run", phase: "running" },
    });
    const { container } = renderWithRouter(
      <SessionList
        sessions={[
          {
            id: "s-run",
            title: "一个比较长的科研讨论会话标题用于验证宽度不被截断",
            last_message: "上一条消息",
            created_at: Date.now() / 1000,
            updated_at: Date.now() / 1000,
            turns: 2,
          },
        ]}
        activeId="s-run"
        loading={false}
        draftActive={false}
        onNew={vi.fn()}
        onOpen={vi.fn()}
        onDelete={vi.fn()}
      />,
      "/",
    );

    const rowBtn = screen.getByRole("button", { name: /一个比较长的科研讨论会话标题/ });
    expect(rowBtn.className).toContain("pr-3");
    expect(rowBtn.className).not.toContain("pr-24");

    const pulsingDots = container.querySelectorAll(".animate-pulse");
    expect(pulsingDots.length).toBe(1);
    expect(screen.queryByTitle("回合生成中")).toBeNull();
  });
});

describe("产出面板顶栏与非对话页展开按钮防遮挡（#7/#8）", () => {
  it("#7：ArtifactsPanel 头部高度 h-[52px] 与主顶栏对齐，且「收起」按钮位于最右侧", () => {
    const { container } = render(
      <ArtifactsPanel rootRelPath={null} refreshKey={0} onCollapse={vi.fn()} />,
    );
    const headerBar = container.querySelector(".border-b") as HTMLElement;
    expect(headerBar.className).toContain("h-[52px]");

    const buttons = Array.from(headerBar.querySelectorAll("button"));
    const lastBtn = buttons[buttons.length - 1];
    expect(lastBtn?.getAttribute("aria-label")).toBe("收起产出文件面板");
  });

  it("#8：在资料页收起侧栏时 main 标记 data-sidebar-expand=1，顶栏自动左让边距", async () => {
    stubMatchMedia(true);
    window.location.hash = "#/library";
    render(<App />);

    await screen.findByRole("heading", { name: "资料中心" });
    fireEvent.click(screen.getByRole("button", { name: "收起侧栏" }));

    const main = screen.getByRole("main");
    await waitFor(() => {
      expect(main.getAttribute("data-sidebar-expand")).toBe("1");
    });
    expect(main.className).toContain("group/main");

    const libHeader = screen.getByRole("heading", { name: "资料中心" }).closest("header")!;
    expect(libHeader.className).toContain("group-data-[sidebar-expand=1]/main:pl-14");
  });
});

describe("右侧产出面板与中间对话区自由调整宽度（#9）", () => {
  it("uiStore 钳制宽度区间（240~720）、持久化至 localStorage 并支持复位", () => {
    useUiStore.getState().setInspectorWidth(100);
    expect(useUiStore.getState().inspectorWidth).toBe(MIN_INSPECTOR_WIDTH);
    expect(localStorage.getItem(INSPECTOR_WIDTH_KEY)).toBe(String(MIN_INSPECTOR_WIDTH));

    useUiStore.getState().setInspectorWidth(999);
    expect(useUiStore.getState().inspectorWidth).toBe(MAX_INSPECTOR_WIDTH);

    useUiStore.getState().setInspectorWidth(460);
    expect(useUiStore.getState().inspectorWidth).toBe(460);

    useUiStore.getState().resetInspectorWidth();
    expect(useUiStore.getState().inspectorWidth).toBe(DEFAULT_INSPECTOR_WIDTH);
    expect(localStorage.getItem(INSPECTOR_WIDTH_KEY)).toBe(String(DEFAULT_INSPECTOR_WIDTH));
  });

  it("宽屏展开产出面板时可通过拖拽分割线、键盘方向键调整宽度，双击恢复默认", async () => {
    stubMatchMedia(true);
    useUiStore.setState({ inspectorOpen: true, inspectorWidth: 320 });
    renderWithRouter(<ChatView />, "/chat");

    const pane = await screen.findByTestId("inspector-inline-pane");
    const handle = screen.getByTestId("inspector-resize-handle");
    expect(pane.style.width).toBe("320px");

    // 模拟向左拖动 80px（右侧面板应变宽至 400px；jsdom 无原生 PointerEvent，需显式附带 clientX）
    const downEvt = new MouseEvent("pointerdown", { bubbles: true, clientX: 600 });
    handle.dispatchEvent(downEvt);
    const moveEvt = new MouseEvent("pointermove", { bubbles: true, clientX: 520 });
    window.dispatchEvent(moveEvt);
    window.dispatchEvent(new MouseEvent("pointerup", { bubbles: true }));

    await waitFor(() => {
      expect(useUiStore.getState().inspectorWidth).toBe(400);
      expect(pane.style.width).toBe("400px");
    });

    // 键盘左移 +24px
    fireEvent.keyDown(handle, { key: "ArrowLeft" });
    expect(useUiStore.getState().inspectorWidth).toBe(424);

    // 双击恢复默认 320px
    fireEvent.doubleClick(handle);
    expect(useUiStore.getState().inspectorWidth).toBe(DEFAULT_INSPECTOR_WIDTH);
    expect(pane.style.width).toBe("320px");
  });
});
