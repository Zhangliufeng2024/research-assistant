// @vitest-environment jsdom
/* Wave 2 双体系工作区前端壳层测试：WorkspaceModal、NavRail 徽章、MessageList 空态提示、StatusSettingsPanel。 */
import { createRef } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MessageList } from "@/components/chat/MessageList";
import { WorkspaceModal } from "@/components/chat/WorkspaceModal";
import { NavRail } from "@/components/layout/NavRail";
import { StatusSettingsPanel } from "@/components/settings/StatusSettingsPanel";
import { emptyChat } from "@/lib/protocolChat";
import { usePrefsStore } from "@/stores/prefsStore";
import { useWorkspaceStore } from "@/stores/workspaceStore";
import { renderWithRouter } from "@/test/domTestUtils";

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

beforeEach(() => {
  localStorage.clear();
  usePrefsStore.setState({ verbosity: "standard", hydrated: true });
  useWorkspaceStore.getState().reset();
});

afterEach(() => {
  cleanup();
  globalThis.fetch = origFetch;
  useWorkspaceStore.getState().reset();
  localStorage.clear();
  vi.restoreAllMocks();
});

describe("WorkspaceModal 双体系切换与双 Tab", () => {
  it("工作区系统 Tab 未改动时仅显示关闭按钮；选中新系统后点击「应用切换」才调用 PUT 并关闭", async () => {
    const calls: Array<{ url: string; method?: string; body?: string }> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, method: init?.method, body: init?.body ? String(init.body) : undefined });
      if (url === "/api/workspace/profile" && init?.method === "PUT") {
        return jsonResp({ ok: true, profile: "sci_en", profile_meta: null });
      }
      if (url === "/api/workflows") {
        return jsonResp({ workflows: [] });
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    const onClose = vi.fn();
    render(
      <WorkspaceModal
        info={{
          root: "D:/projects/demo",
          name: "demo",
          output_folder: null,
          has_git: false,
          profile: "cn_eng",
        }}
        initialTab="profile"
        onClose={onClose}
        onSwitched={vi.fn()}
      />,
    );

    expect(screen.getByRole("button", { name: "关闭" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "切换" })).toBeNull();
    expect(screen.queryByRole("button", { name: "应用切换" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /国际学术系统 · SCI/ }));
    expect(calls.filter((c) => c.url === "/api/workspace/profile")).toHaveLength(0);

    const applyBtn = screen.getByRole("button", { name: "应用切换" });
    fireEvent.click(applyBtn);

    await waitFor(() => {
      expect(useWorkspaceStore.getState().info?.profile).toBe("sci_en");
    });
    expect(onClose).toHaveBeenCalledTimes(1);

    const putCall = calls.find((c) => c.url === "/api/workspace/profile" && c.method === "PUT");
    expect(putCall).toBeTruthy();
    expect(JSON.parse(putCall!.body!)).toEqual({ profile: "sci_en" });
  });

  it("切换到「更换工作目录」Tab 后可输入路径并点击「切换目录」", async () => {
    const calls: Array<{ url: string; method?: string; body?: string }> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, method: init?.method, body: init?.body ? String(init.body) : undefined });
      if (url === "/api/workspace/root") {
        return jsonResp({ ok: true, root: "D:/projects/next-cn" });
      }
      if (url === "/api/workspace") {
        return jsonResp({
          root: "D:/projects/next-cn",
          name: "next-cn",
          output_folder: null,
          has_git: false,
          profile: "cn_eng",
        });
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    const onSwitched = vi.fn();
    render(
      <WorkspaceModal
        info={{
          root: "D:/projects/demo",
          name: "demo",
          output_folder: null,
          has_git: false,
          profile: "sci_en",
        }}
        onClose={vi.fn()}
        onSwitched={onSwitched}
      />,
    );

    fireEvent.click(screen.getByRole("tab", { name: "更换工作目录" }));

    const pathInput = screen.getByPlaceholderText("D:\\\\papers\\\\我的研究");
    fireEvent.change(pathInput, { target: { value: "D:/projects/next-cn" } });

    fireEvent.click(screen.getByRole("button", { name: "切换目录" }));

    await waitFor(() => {
      expect(onSwitched).toHaveBeenCalledTimes(1);
    });
    const switchCall = calls.find((c) => c.url === "/api/workspace/root");
    expect(switchCall).toBeTruthy();
    expect(JSON.parse(switchCall!.body!)).toEqual({
      path: "D:/projects/next-cn",
    });
  });
});

describe("NavRail 工作区系统徽章", () => {
  it("依据 useWorkspaceStore 状态渲染 国际学术 · SCI / 中文工程 · CN / 未选系统，并支持点击打开弹窗事件", () => {
    useWorkspaceStore.getState().setInfo({
      root: "D:/ws/sci",
      name: "sci",
      output_folder: null,
      has_git: false,
      profile: "sci_en",
    });

    renderWithRouter(<NavRail />, "/");
    const badge = screen.getByTestId("workspace-profile-badge");
    expect(badge.textContent).toContain("国际学术 · SCI");

    const openSpy = vi.fn();
    window.addEventListener("ra:open-workspace-modal", openSpy);
    fireEvent.click(badge);
    expect(openSpy).toHaveBeenCalledTimes(1);
    expect((openSpy.mock.calls[0]?.[0] as CustomEvent)?.detail).toEqual({ tab: "profile" });
    window.removeEventListener("ra:open-workspace-modal", openSpy);

    act(() => {
      useWorkspaceStore.getState().setInfo({
        root: "D:/ws/cn",
        name: "cn",
        output_folder: null,
        has_git: false,
        profile: "cn_eng",
      });
    });
    expect(screen.getByTestId("workspace-profile-badge").textContent).toContain("中文工程 · CN");

    act(() => {
      useWorkspaceStore.getState().setInfo({
        root: "D:/ws/none",
        name: "none",
        output_folder: null,
        has_git: false,
        profile: null,
      });
    });
    expect(screen.getByTestId("workspace-profile-badge").textContent).toContain("未选系统");
  });
});

describe("MessageList 空态工作区系统提示与快速选择", () => {
  const baseProps = {
    chat: emptyChat(),
    containerRef: createRef<HTMLDivElement>(),
    opsEnabled: true,
    onOpenFile: vi.fn(),
    onPickSuggestion: vi.fn(),
    onCopyMessage: vi.fn(),
    onRegenerate: vi.fn(),
    onEditSubmit: vi.fn(async () => "ok" as const),
  };

  it("sci_en 与 cn_eng 时显示对应系统副标题", () => {
    useWorkspaceStore.getState().setInfo({
      root: "D:/ws/sci",
      name: "sci",
      output_folder: null,
      has_git: false,
      profile: "sci_en",
    });
    const view = render(<MessageList {...baseProps} />);
    expect(screen.getByTestId("workspace-profile-subtitle").textContent).toContain(
      "当前工作区：国际学术系统（SCI 英文成稿 · 8 源引文核验 · Rebuttal 返修）",
    );

    useWorkspaceStore.getState().setInfo({
      root: "D:/ws/cn",
      name: "cn",
      output_folder: null,
      has_git: false,
      profile: "cn_eng",
    });
    view.rerender(<MessageList {...baseProps} />);
    expect(screen.getByTestId("workspace-profile-subtitle").textContent).toContain(
      "当前工作区：中文工程与学术系统（本地资料/规范库 · GB/T 7714 Word 成稿）",
    );
  });

  it("profile === null 时渲染快速选择按钮，点击可绑定工作区系统", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/workspace/profile" && init?.method === "PUT") {
        return jsonResp({ ok: true, profile: "cn_eng", profile_meta: null });
      }
      if (url === "/api/workflows") return jsonResp({ workflows: [] });
      return jsonResp({});
    }) as typeof globalThis.fetch;

    useWorkspaceStore.getState().setInfo({
      root: "D:/ws/unset",
      name: "unset",
      output_folder: null,
      has_git: false,
      profile: null,
    });

    render(<MessageList {...baseProps} />);
    const selector = screen.getByTestId("workspace-profile-quick-select");
    expect(selector.textContent).toContain("选择当前工作区系统：");

    fireEvent.click(screen.getByRole("button", { name: "中文工程 · CN" }));
    await waitFor(() => {
      expect(useWorkspaceStore.getState().info?.profile).toBe("cn_eng");
    });
    expect(screen.getByTestId("workspace-profile-subtitle").textContent).toContain(
      "当前工作区：中文工程与学术系统（本地资料/规范库 · GB/T 7714 Word 成稿）",
    );
  });
});

describe("StatusSettingsPanel 工作区系统显示", () => {
  it("展示 workspace_profile_label，缺失时回退为兼容模式（未绑定）", () => {
    const view = render(
      <StatusSettingsPanel
        sys={{
          model: "gpt-4o",
          provider: "openai",
          version: "1.0.0",
          python: "3.11",
          active_tasks: 0,
          workspace_profile: "sci_en",
          workspace_profile_label: "国际学术系统 · SCI",
        }}
      />,
    );
    expect(screen.getByText("工作区系统")).toBeTruthy();
    expect(screen.getByText("国际学术系统 · SCI")).toBeTruthy();

    view.rerender(
      <StatusSettingsPanel
        sys={{
          model: "gpt-4o",
          provider: "openai",
          version: "1.0.0",
          python: "3.11",
          active_tasks: 0,
          workspace_profile: null,
          workspace_profile_label: null,
        }}
      />,
    );
    expect(screen.getByText("兼容模式（未绑定）")).toBeTruthy();
  });
});
