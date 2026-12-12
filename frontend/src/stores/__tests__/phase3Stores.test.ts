// @vitest-environment jsdom
import { act, cleanup, render } from "@testing-library/react";
import { createElement, useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinnedScrollCore, usePinnedScroll, type ScrollSurface } from "@/hooks/usePinnedScroll";
import { useChatScrollAnchors } from "@/hooks/useChatScrollAnchors";
import { emptyChat } from "@/lib/protocolChat";
import { emptyTask } from "@/lib/protocolTask";
import type { ApprovalInfo, ChatState, ServerFrame, TaskState } from "@/lib/types";
import { NEW_DRAFT_KEY, useSessionStore } from "@/stores/sessionStore";

const h = vi.hoisted(() => ({
  wsConnect: vi.fn(),
  wsConnected: vi.fn(),
  wsSend: vi.fn(),
  wsClose: vi.fn(),
  MockApiError: class MockApiError extends Error {
    status: number;
    constructor(status: number, message = `HTTP ${status}`) {
      super(message);
      this.name = "ApiError";
      this.status = status;
    }
  },
}));

vi.mock("@/lib/ws", () => ({
  wsConnect: h.wsConnect,
  wsConnected: h.wsConnected,
  wsSend: h.wsSend,
  wsClose: h.wsClose,
}));

vi.mock("@/lib/api", () => ({
  ApiError: h.MockApiError,
  api: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    del: vi.fn(),
    upload: vi.fn(),
  },
}));

import { api } from "@/lib/api";
import { useChatStore } from "@/stores/chatStore";
import { useTaskStore } from "@/stores/taskStore";

function stubStorage(): {
  map: Map<string, string>;
  setItemSpy: ReturnType<typeof vi.fn>;
} {
  const map = new Map<string, string>();
  const setItemSpy = vi.fn((k: string, v: string) => void map.set(k, v));
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => (map.has(k) ? map.get(k)! : null),
    setItem: setItemSpy,
    removeItem: (k: string) => void map.delete(k),
    clear: () => void map.clear(),
  });
  return { map, setItemSpy };
}

describe("Phase 3 stores & scroll anchors", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useChatStore.getState().newSession();
    useTaskStore.getState().reset();
    useSessionStore.setState({ drafts: {}, anchors: {} });
  });

  afterEach(() => {
    cleanup();
    useChatStore.getState().newSession();
    useTaskStore.getState().reset();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  describe("taskStore", () => {
    it("throttles saveActive localStorage writes by 25 frames or 2000ms and flushes on done", async () => {
      vi.useFakeTimers();
      vi.setSystemTime(10_000);
      const { map, setItemSpy } = stubStorage();

      let onMessage: ((m: ServerFrame) => void) | undefined;
      h.wsConnect.mockImplementation(
        (opts: { onMessage?: (m: ServerFrame) => void; onStatus?: (s: string) => void }) => {
          onMessage = opts.onMessage;
          opts.onStatus?.("open");
        },
      );
      h.wsSend.mockReturnValue(true);

      await useTaskStore.getState().start({ query: "throttle test" });
      onMessage?.({ type: "connected", task_id: "t-throttle" });
      const afterConnectedCalls = setItemSpy.mock.calls.length;
      expect(afterConnectedCalls).toBe(2);

      onMessage?.({ type: "usage", seq: 1, budget: { cost_usd: 0.1 } });
      expect(setItemSpy.mock.calls.length).toBe(4);
      expect(map.get("ra.activeTaskSeq")).toBe("1");

      // Frames 2..25 (< 25 delta and < 2000ms) must not trigger synchronous writes
      for (let seq = 2; seq <= 25; seq += 1) {
        onMessage?.({ type: "usage", seq, budget: { cost_usd: 0.1 } });
      }
      expect(setItemSpy.mock.calls.length).toBe(4);
      expect(map.get("ra.activeTaskSeq")).toBe("1");

      // Frame 26 (26 - 1 >= 25) persists
      onMessage?.({ type: "usage", seq: 26, budget: { cost_usd: 0.2 } });
      expect(setItemSpy.mock.calls.length).toBe(6);
      expect(map.get("ra.activeTaskSeq")).toBe("26");

      // Advance >= 2000ms -> next frame persists even with delta = 1
      vi.advanceTimersByTime(2000);
      onMessage?.({ type: "usage", seq: 27, budget: { cost_usd: 0.3 } });
      expect(setItemSpy.mock.calls.length).toBe(8);
      expect(map.get("ra.activeTaskSeq")).toBe("27");

      // Terminal done clears active keys immediately
      onMessage?.({ type: "done", status: "complete", task_id: "t-throttle" });
      expect(map.has("ra.activeTaskId")).toBe(false);
      expect(map.has("ra.activeTaskSeq")).toBe(false);
    });

    it("giveUpReconnect transitions running task phase out of running to idle (never error)", async () => {
      vi.useFakeTimers();
      let onMessage: ((m: ServerFrame) => void) | undefined;
      let onStatus: ((s: string) => void) | undefined;
      let shouldFailConnect = false;

      h.wsConnect.mockImplementation(
        (opts: { onMessage?: (m: ServerFrame) => void; onStatus?: (s: string) => void }) => {
          onMessage = opts.onMessage;
          onStatus = opts.onStatus;
          opts.onStatus?.(shouldFailConnect ? "error" : "open");
        },
      );
      h.wsSend.mockReturnValue(true);

      await useTaskStore.getState().start({ query: "reconnect exhaustion" });
      onMessage?.({ type: "connected", task_id: "t-drop" });
      expect(useTaskStore.getState().task.phase).toBe("running");

      shouldFailConnect = true;
      onStatus?.("closed");

      // Exhaust all 6 reconnect attempts
      for (let i = 0; i < 6; i += 1) {
        await vi.advanceTimersByTimeAsync(8_000);
      }

      expect(useTaskStore.getState().conn).toBe("closed");
      expect(useTaskStore.getState().reconnectGaveUp).toBe(true);
      expect(useTaskStore.getState().task.phase).toBe("idle");
      expect(useTaskStore.getState().task.phase).not.toBe("error");
    });

    it("respondApproval pops resolved approval from task.approvals and advances approval", () => {
      const a1: ApprovalInfo = { id: "t-a1", tool: "bash", summary: "1", deadline: Date.now() + 60_000 };
      const a2: ApprovalInfo = { id: "t-a2", tool: "write", summary: "2", deadline: Date.now() + 60_000 };
      const taskWithQueue = {
        ...emptyTask(),
        approval: a1,
        approvals: [a1, a2],
      } as TaskState & { approvals: ApprovalInfo[] };
      useTaskStore.setState({ task: taskWithQueue });
      h.wsSend.mockReturnValue(true);

      useTaskStore.getState().respondApproval(true);
      const afterFirst = useTaskStore.getState().task as TaskState & { approvals?: ApprovalInfo[] };
      expect(h.wsSend).toHaveBeenCalledWith({ action: "approval", id: "t-a1", approved: true }, "task");
      expect(afterFirst.approval?.id).toBe("t-a2");
      expect(afterFirst.approvals?.map((a) => a.id)).toEqual(["t-a2"]);

      useTaskStore.getState().respondApproval(false);
      const afterSecond = useTaskStore.getState().task as TaskState & { approvals?: ApprovalInfo[] };
      expect(h.wsSend).toHaveBeenCalledWith({ action: "approval", id: "t-a2", approved: false }, "task");
      expect(afterSecond.approval).toBeNull();
      expect(afterSecond.approvals).toEqual([]);
    });
  });

  describe("chatStore", () => {
    it("guards concurrent draft-mode send() calls and reconciles phase on session race", async () => {
      let resolvePost!: (v: { id: string }) => void;
      vi.mocked(api.post).mockImplementation(
        () =>
          new Promise<{ id: string }>((res) => {
            resolvePost = res;
          }),
      );
      h.wsConnected.mockReturnValue(false);
      h.wsConnect.mockImplementation((opts: { onStatus?: (s: string) => void }) => {
        opts.onStatus?.("open");
      });
      h.wsSend.mockReturnValue(true);

      const p1 = useChatStore.getState().send("first draft prompt");
      const p2 = useChatStore.getState().send("concurrent second prompt");

      expect(await p2).toBe("offline");
      expect(vi.mocked(api.post)).toHaveBeenCalledTimes(1);
      expect(useChatStore.getState().chat.items).toHaveLength(1);

      resolvePost({ id: "s-draft-1" });
      expect(await p1).toBe("ok");
      expect(useChatStore.getState().chat.sessionId).toBe("s-draft-1");
      expect(useChatStore.getState().chat.phase).toBe("running");
    });

    it("early-return race in send() calls failOffline so chat.phase never sticks in running", async () => {
      let resolvePost!: (v: { id: string }) => void;
      vi.mocked(api.post).mockImplementation(
        () =>
          new Promise<{ id: string }>((res) => {
            resolvePost = res;
          }),
      );
      vi.mocked(api.del).mockResolvedValue({});
      h.wsConnected.mockReturnValue(false);

      const p1 = useChatStore.getState().send("race prompt");
      // Simulate attachFiles or another caller setting sessionId under the same openToken
      useChatStore.setState((s) => ({ chat: { ...s.chat, sessionId: "s-other" } }));
      resolvePost({ id: "s-discarded" });

      expect(await p1).toBe("offline");
      expect(vi.mocked(api.del)).toHaveBeenCalledWith("/api/chat/sessions/s-discarded");
      expect(useChatStore.getState().chat.phase).toBe("error");
    });

    it("attachFiles migrates draft text from __new__ to newly created sid", async () => {
      useSessionStore.getState().setDraft(NEW_DRAFT_KEY, "unsent prompt text");
      vi.mocked(api.post).mockResolvedValue({ id: "s-attached" });
      vi.mocked(api.upload).mockResolvedValue({
        files: [{ name: "data.csv", path: "/tmp/data.csv" }],
      });

      const file = new File(["a,b\n1,2"], "data.csv", { type: "text/csv" });
      const res = await useChatStore.getState().attachFiles([file]);

      expect(res).toBe("ok");
      expect(useChatStore.getState().chat.sessionId).toBe("s-attached");
      expect(useSessionStore.getState().getDraft("s-attached")).toBe("unsent prompt text");
      expect(useSessionStore.getState().getDraft(NEW_DRAFT_KEY)).toBe("");
    });

    it("uses ApiError 4xx status check instead of HTTP 4 regex", async () => {
      h.wsConnected.mockReturnValue(true);
      h.wsSend.mockReturnValue(true);
      useChatStore.setState({
        conn: "open",
        chat: {
          ...emptyChat(),
          sessionId: "s-err",
          items: [{ kind: "user", text: "q1", t: 1 }],
        },
      });
      vi.mocked(api.get).mockResolvedValue({
        messages: [{ role: "user", content: "q1" }],
      });
      vi.mocked(api.patch).mockRejectedValueOnce(new h.MockApiError(409, "Conflict"));

      expect(await useChatStore.getState().editAndResend("s-err", 0, "edited")).toBe("empty");

      // 500 with misleading message "HTTP 400" must still be treated as offline, not 4xx
      vi.mocked(api.patch).mockRejectedValueOnce(new h.MockApiError(500, "HTTP 400"));
      expect(await useChatStore.getState().editAndResend("s-err", 0, "edited")).toBe("offline");
    });

    it("respondApproval pops resolved approval from chat.approvals and advances approval", () => {
      const a1: ApprovalInfo = { id: "c-a1", tool: "bash", summary: "1", deadline: Date.now() + 60_000 };
      const a2: ApprovalInfo = { id: "c-a2", tool: "edit", summary: "2", deadline: Date.now() + 60_000 };
      const chatWithQueue = {
        ...emptyChat(),
        approval: a1,
        approvals: [a1, a2],
      } as ChatState & { approvals: ApprovalInfo[] };
      useChatStore.setState({ chat: chatWithQueue });
      h.wsSend.mockReturnValue(true);

      useChatStore.getState().respondApproval(true);
      const afterFirst = useChatStore.getState().chat as ChatState & { approvals?: ApprovalInfo[] };
      expect(h.wsSend).toHaveBeenCalledWith({ action: "approval", id: "c-a1", approved: true }, "chat");
      expect(afterFirst.approval?.id).toBe("c-a2");
      expect(afterFirst.approvals?.map((a) => a.id)).toEqual(["c-a2"]);

      useChatStore.getState().respondApproval(true);
      const afterSecond = useChatStore.getState().chat as ChatState & { approvals?: ApprovalInfo[] };
      expect(afterSecond.approval).toBeNull();
      expect(afterSecond.approvals).toEqual([]);
    });
  });

  describe("usePinnedScroll & useChatScrollAnchors", () => {
    it("createPinnedScrollCore.restorePosition updates prevTop and unpins so rAF handleScroll stays unpinned", () => {
      const core = createPinnedScrollCore();
      const el: ScrollSurface = { scrollTop: 0, scrollHeight: 2000, clientHeight: 400 };
      core.reset(el); // prevTop = 0, pinned = true

      el.scrollTop = 500;
      core.restorePosition(500);
      expect(core.pinned).toBe(false);

      // Next rAF handleScroll sees scrollTop = 500 (goingUp === false); must remain unpinned
      core.handleScroll(el);
      expect(core.pinned).toBe(false);

      core.handleContentGrew(el, 0);
      expect(el.scrollTop).toBe(500);
    });

    it("restoring anchor > 0 keeps viewport at anchor across rAF and clears anchor at scrollTop=0 or pinned=true", async () => {
      const rafQueue: FrameRequestCallback[] = [];
      vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
        rafQueue.push(cb);
        return rafQueue.length;
      });
      vi.stubGlobal("cancelAnimationFrame", vi.fn());

      const flushRaf = () => {
        while (rafQueue.length > 0) {
          const cb = rafQueue.shift()!;
          cb(performance.now());
        }
      };

      useSessionStore.getState().setAnchor("s-anc", 420);

      let latestPinned = true;
      let latestScrollToBottom!: () => void;
      let containerEl: HTMLDivElement | null = null;

      function Harness({ active, chat }: { active: boolean; chat: ChatState }) {
        const messageCount = chat.items.length;
        const { containerRef, pinned, scrollToBottom, restorePosition } = usePinnedScroll({
          contentToken: chat.items,
          messageCount,
          sessionKey: chat.sessionId,
        });
        useChatScrollAnchors(active, chat, containerRef, pinned, restorePosition);

        useEffect(() => {
          latestPinned = pinned;
          latestScrollToBottom = scrollToBottom;
          containerEl = containerRef.current;
        });

        return createElement("div", { ref: containerRef });
      }

      const initialChat: ChatState = {
        ...emptyChat(),
        sessionId: "s-anc",
        items: [{ kind: "user", text: "hi", t: 1 }],
      };

      const { rerender } = render(createElement(Harness, { active: true, chat: initialChat }));
      expect(containerEl).not.toBeNull();
      Object.defineProperty(containerEl!, "scrollHeight", { value: 2000, configurable: true });
      Object.defineProperty(containerEl!, "clientHeight", { value: 400, configurable: true });

      // Re-activate after layout metrics are known to simulate tab activation restore
      rerender(createElement(Harness, { active: false, chat: initialChat }));
      rerender(createElement(Harness, { active: true, chat: initialChat }));

      expect(containerEl!.scrollTop).toBe(420);
      expect(latestPinned).toBe(false);

      // Native scroll event fires at restored anchor 420 -> rAF handleScroll must not re-pin
      act(() => {
        containerEl!.dispatchEvent(new Event("scroll"));
        flushRaf();
      });
      expect(latestPinned).toBe(false);
      expect(containerEl!.scrollTop).toBe(420);
      expect(useSessionStore.getState().getAnchor("s-anc")).toBe(420);

      // Streaming content arrives -> viewport stays at restored anchor
      rerender(
        createElement(Harness, {
          active: true,
          chat: { ...initialChat, items: [...initialChat.items, { kind: "text", text: "more", t: 2 }] },
        }),
      );
      expect(containerEl!.scrollTop).toBe(420);

      // User scrolls to top (scrollTop === 0) -> saved anchor cleared to 0
      act(() => {
        containerEl!.scrollTop = 0;
        containerEl!.dispatchEvent(new Event("scroll"));
        flushRaf();
      });
      expect(useSessionStore.getState().getAnchor("s-anc")).toBe(0);

      // Scroll away again to save anchor (debounced 300ms), then return to bottom (pinned = true) -> anchor cleared to 0
      act(() => {
        containerEl!.scrollTop = 300;
        containerEl!.dispatchEvent(new Event("scroll"));
        flushRaf();
      });
      await act(async () => {
        await new Promise((r) => setTimeout(r, 320));
      });
      expect(useSessionStore.getState().getAnchor("s-anc")).toBe(300);

      act(() => {
        latestScrollToBottom();
      });
      expect(latestPinned).toBe(true);
      expect(useSessionStore.getState().getAnchor("s-anc")).toBe(0);
    });

    it("4-arg useChatScrollAnchors also notifies usePinnedScroll via element registry fallback", () => {
      const rafQueue: FrameRequestCallback[] = [];
      vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
        rafQueue.push(cb);
        return rafQueue.length;
      });
      vi.stubGlobal("cancelAnimationFrame", vi.fn());

      useSessionStore.getState().setAnchor("s-fallback", 260);
      let latestPinned = true;
      let containerEl: HTMLDivElement | null = null;

      function FourArgHarness({ active, chat }: { active: boolean; chat: ChatState }) {
        const { containerRef, pinned } = usePinnedScroll({
          contentToken: chat.items,
          messageCount: chat.items.length,
          sessionKey: chat.sessionId,
        });
        useChatScrollAnchors(active, chat, containerRef, pinned);

        useEffect(() => {
          latestPinned = pinned;
          containerEl = containerRef.current;
        });

        return createElement("div", { ref: containerRef });
      }

      const chat: ChatState = {
        ...emptyChat(),
        sessionId: "s-fallback",
        items: [{ kind: "user", text: "hi", t: 1 }],
      };

      const { rerender } = render(createElement(FourArgHarness, { active: true, chat }));
      Object.defineProperty(containerEl!, "scrollHeight", { value: 2000, configurable: true });
      Object.defineProperty(containerEl!, "clientHeight", { value: 400, configurable: true });

      rerender(createElement(FourArgHarness, { active: false, chat }));
      rerender(createElement(FourArgHarness, { active: true, chat }));

      expect(containerEl!.scrollTop).toBe(260);
      expect(latestPinned).toBe(false);

      act(() => {
        containerEl!.dispatchEvent(new Event("scroll"));
        while (rafQueue.length > 0) rafQueue.shift()!(performance.now());
      });
      expect(latestPinned).toBe(false);
    });
  });
});
