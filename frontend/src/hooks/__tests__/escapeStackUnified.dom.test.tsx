// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Composer } from "@/components/chat/Composer";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { useHotkeys } from "@/hooks/useHotkeys";
import { useUiStore } from "@/stores/uiStore";

function HotkeyHarness() {
  useHotkeys();
  return null;
}

beforeEach(() => {
  useUiStore.setState({
    paletteOpen: false,
    sessionDrawerOpen: false,
    inspectorDrawerOpen: false,
  });
});

afterEach(() => {
  cleanup();
});

describe("统一 Escape 浮层栈（useHotkeys + useEscapeStack + Composer）", () => {
  it("命令面板与 ConfirmDialog 叠加时，Esc 只关闭最顶层的 ConfirmDialog", () => {
    useUiStore.setState({ paletteOpen: true });
    const onCancel = vi.fn();

    render(
      <>
        <HotkeyHarness />
        <ConfirmDialog
          open
          title="确认停止"
          onConfirm={vi.fn()}
          onCancel={onCancel}
        />
      </>,
    );

    fireEvent.keyDown(window, { key: "Escape" });
    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(useUiStore.getState().paletteOpen).toBe(true);
  });

  it("Composer 模型菜单打开时，Esc 只关闭菜单而不触发底层 uiStore 抽屉关闭", () => {
    useUiStore.setState({ inspectorDrawerOpen: true });

    render(
      <>
        <HotkeyHarness />
        <Composer
          running={false}
          pendingAttachments={[]}
          attaching={false}
          currentModel="gpt-4o"
          modelOptions={[{ id: "gpt-4o" }, { id: "claude-3-7" }]}
          onSelectModel={vi.fn()}
          onSend={vi.fn()}
          onAttach={vi.fn()}
          onRemoveAttachment={vi.fn()}
        />
      </>,
    );

    fireEvent.click(screen.getByRole("button", { name: "切换模型" }));
    expect(screen.getByTestId("model-switcher-menu")).toBeTruthy();

    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByTestId("model-switcher-menu")).toBeNull();
    expect(useUiStore.getState().inspectorDrawerOpen).toBe(true);

    // 再次按 Esc，此时栈已空，才关闭底层的 inspectorDrawer
    fireEvent.keyDown(window, { key: "Escape" });
    expect(useUiStore.getState().inspectorDrawerOpen).toBe(false);
  });
});
