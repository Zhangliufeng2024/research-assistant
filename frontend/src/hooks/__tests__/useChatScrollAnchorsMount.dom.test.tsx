// @vitest-environment jsdom
/* useChatScrollAnchors 容器延迟挂载回归：
 * ChatView 首屏空会话不渲染 MessageList，滚动容器在首条消息到达后才出现。
 * 滚动监听 effect 必须感知容器出现/卸载并重新绑定，否则上翻后锚点不会落盘。 */
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useChatScrollAnchors } from "@/hooks/useChatScrollAnchors";
import { usePinnedScroll } from "@/hooks/usePinnedScroll";
import type { ChatState } from "@/lib/types";
import { useSessionStore } from "@/stores/sessionStore";

function Harness({ show, chat }: { show: boolean; chat: ChatState }) {
  const { containerRef, pinned } = usePinnedScroll({
    contentToken: chat.items,
    messageCount: chat.items.length,
    sessionKey: chat.sessionId,
  });
  useChatScrollAnchors(true, chat, containerRef, pinned);
  return (
    <div>
      <span data-testid="pinned">{String(pinned)}</span>
      {show && <div data-testid="scroller" ref={containerRef} />}
    </div>
  );
}

function setMetrics(el: HTMLElement, top: number, scrollHeight: number, clientHeight: number) {
  Object.defineProperty(el, "scrollHeight", { configurable: true, value: scrollHeight });
  Object.defineProperty(el, "clientHeight", { configurable: true, value: clientHeight });
  el.scrollTop = top;
}

let rafQueue: FrameRequestCallback[] = [];

function flushRaf() {
  act(() => {
    const pending = rafQueue;
    rafQueue = [];
    for (const cb of pending) cb(0);
  });
}

function makeChat(sessionId: string): ChatState {
  return {
    sessionId,
    items: [{ kind: "user", text: "hi", t: 1 }],
  } as ChatState;
}

beforeEach(() => {
  rafQueue = [];
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
    rafQueue.push(cb);
    return rafQueue.length;
  });
  vi.stubGlobal("cancelAnimationFrame", () => {});
  useSessionStore.setState({ anchors: {}, drafts: {} });
});

afterEach(() => {
  vi.unstubAllGlobals();
  cleanup();
});

describe("useChatScrollAnchors 容器延迟挂载", () => {
  it("容器延迟挂载后滚动监听已绑定，上翻锚点防抖落盘", async () => {
    const chat = makeChat("s-delay");
    const { rerender } = render(<Harness show={false} chat={chat} />);
    expect(screen.queryByTestId("scroller")).toBeNull();

    // 首条消息到达，MessageList 的滚动容器此时才挂载
    rerender(<Harness show chat={chat} />);
    const el = screen.getByTestId("scroller");
    setMetrics(el, 500, 1000, 100);

    act(() => {
      el.dispatchEvent(new Event("scroll"));
    });
    flushRaf();
    expect(screen.getByTestId("pinned").textContent).toBe("false");

    // 解除跟随后再滚动：锚点记录路径才会启用
    act(() => {
      el.dispatchEvent(new Event("scroll"));
    });
    flushRaf();
    await act(async () => {
      await new Promise((r) => setTimeout(r, 320));
    });
    expect(useSessionStore.getState().getAnchor("s-delay")).toBe(500);
  });

  it("容器卸载后重新挂载，新容器同样绑定滚动监听", async () => {
    const chat = makeChat("s-remount");
    const { rerender } = render(<Harness show chat={chat} />);
    rerender(<Harness show={false} chat={chat} />);
    expect(screen.queryByTestId("scroller")).toBeNull();

    rerender(<Harness show chat={chat} />);
    const el = screen.getByTestId("scroller");
    setMetrics(el, 420, 1200, 100);
    act(() => {
      el.dispatchEvent(new Event("scroll"));
    });
    flushRaf();
    expect(screen.getByTestId("pinned").textContent).toBe("false");

    act(() => {
      el.dispatchEvent(new Event("scroll"));
    });
    flushRaf();
    await act(async () => {
      await new Promise((r) => setTimeout(r, 320));
    });
    expect(useSessionStore.getState().getAnchor("s-remount")).toBe(420);
  });
});
