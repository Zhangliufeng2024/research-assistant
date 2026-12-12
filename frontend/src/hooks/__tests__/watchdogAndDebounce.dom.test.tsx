// @vitest-environment jsdom
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { WaitWatchdogText } from "@/components/chat/WaitWatchdogText";
import { useChatWaitWatchdog } from "@/hooks/useChatWaitWatchdog";
import { WAIT_HINT_THRESHOLD_S } from "@/lib/waitHint";
import type { ChatState } from "@/lib/types";

function makeChat(phase: ChatState["phase"] = "running"): ChatState {
  return {
    sessionId: "s-1",
    outputsDir: null,
    items: [],
    cards: {},
    approval: null,
    plan: null,
    memoryCandidates: [],
    budget: null,
    phase,
    error: null,
    stopReason: null,
    turns: 0,
    startedAt: null,
    finishedAt: null,
  };
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
  cleanup();
});

describe("useChatWaitWatchdog 性能隔离", () => {
  it("运行中在阈值前不触发每秒重渲染，达到阈值时触发一次", () => {
    let renders = 0;
    function Host({ chat }: { chat: ChatState }) {
      renders += 1;
      const s = useChatWaitWatchdog(chat);
      return <span data-testid="val">{s}</span>;
    }

    const chat = makeChat("running");
    render(<Host chat={chat} />);
    expect(renders).toBe(1);
    expect(screen.getByTestId("val").textContent).toBe("0");

    act(() => {
      vi.advanceTimersByTime((WAIT_HINT_THRESHOLD_S - 1) * 1000);
    });
    expect(renders).toBe(1);
    expect(screen.getByTestId("val").textContent).toBe("0");

    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(renders).toBe(2);
    expect(screen.getByTestId("val").textContent).toBe(String(WAIT_HINT_THRESHOLD_S));
  });

  it("WaitWatchdogText 在叶子节点内部每秒递增", () => {
    render(<WaitWatchdogText active initialSeconds={20} />);
    expect(screen.getByText("已等待 20 秒未见模型输出")).toBeTruthy();

    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(screen.getByText("已等待 23 秒未见模型输出")).toBeTruthy();
  });
});
