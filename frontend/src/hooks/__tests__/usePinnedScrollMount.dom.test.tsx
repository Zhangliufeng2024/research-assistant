// @vitest-environment jsdom
/* usePinnedScroll 延迟挂载回归（评估 P0-1）：
 * ChatView 首屏空会话不渲染 MessageList，滚动容器在首条消息到达后才出现。
 * 监听 effect 必须能感知容器出现并绑定 scroll 监听，否则 pinned 永久为 true。 */
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { usePinnedScroll } from "@/hooks/usePinnedScroll";

function Harness({ show, tick }: { show: boolean; tick: number }) {
  const { containerRef, pinned, missedCount } = usePinnedScroll({
    contentToken: tick,
    messageCount: tick,
    sessionKey: "s-1",
  });
  return (
    <div>
      <span data-testid="pinned">{String(pinned)}</span>
      <span data-testid="missed">{String(missedCount)}</span>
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

beforeEach(() => {
  rafQueue = [];
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
    rafQueue.push(cb);
    return rafQueue.length;
  });
  vi.stubGlobal("cancelAnimationFrame", () => {});
});

afterEach(() => {
  vi.unstubAllGlobals();
  cleanup();
});

describe("usePinnedScroll 容器延迟挂载", () => {
  it("容器延迟挂载后派发 scroll 事件，pinned 正确解除并在回底后恢复", () => {
    const { rerender } = render(<Harness show={false} tick={0} />);
    expect(screen.queryByTestId("scroller")).toBeNull();
    expect(screen.getByTestId("pinned").textContent).toBe("true");

    // 首条消息到达，MessageList 的滚动容器此时才挂载
    rerender(<Harness show tick={1} />);
    const el = screen.getByTestId("scroller");
    setMetrics(el, 500, 1000, 100);

    // 用户上翻（距底 400 > 80）：监听已绑定 → 解除跟随
    act(() => {
      fireEvent.scroll(el);
    });
    flushRaf();
    expect(screen.getByTestId("pinned").textContent).toBe("false");

    // 未跟随期间内容增长：不拉底，累计未读
    setMetrics(el, 500, 1400, 100);
    rerender(<Harness show tick={2} />);
    expect(el.scrollTop).toBe(500);
    expect(screen.getByTestId("missed").textContent).toBe("1");

    // 用户手动滚回底部：恢复跟随并清零未读
    el.scrollTop = 1295; // 距底 5 < 80
    act(() => {
      fireEvent.scroll(el);
    });
    flushRaf();
    expect(screen.getByTestId("pinned").textContent).toBe("true");
    expect(screen.getByTestId("missed").textContent).toBe("0");
  });

  it("容器卸载后重新挂载，新容器同样绑定滚动监听", () => {
    const { rerender } = render(<Harness show tick={1} />);
    rerender(<Harness show={false} tick={1} />);
    expect(screen.queryByTestId("scroller")).toBeNull();

    rerender(<Harness show tick={1} />);
    const el = screen.getByTestId("scroller");
    setMetrics(el, 100, 1200, 100);
    act(() => {
      fireEvent.scroll(el);
    });
    flushRaf();
    expect(screen.getByTestId("pinned").textContent).toBe("false");
  });
});
