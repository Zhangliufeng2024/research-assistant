import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, api, authedFetch } from "@/lib/api";
import { COMMAND_CATALOG, parseCommand } from "@/lib/commands";
import {
  applyApprovalResponse,
  emptyChat,
  reduceChat,
} from "@/lib/protocolChat";
import {
  derivePipelineStages,
  emptyTask,
  reduceTask,
} from "@/lib/protocolTask";
import { wsClose, wsConnect, wsConnected } from "@/lib/ws";

describe("api.ts ApiError 与请求选项", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("422 FastAPI detail 数组格式化为可读字符串而非 [object Object]", async () => {
    const detailPayload = [
      { loc: ["body", "query"], msg: "Field required", type: "missing" },
      { loc: ["body", "mode"], msg: "Invalid mode", type: "value_error" },
    ];
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ detail: detailPayload }), {
          status: 422,
          headers: { "content-type": "application/json" },
        }),
      ),
    );

    let caught: unknown;
    try {
      await authedFetch("/api/tasks");
    } catch (err) {
      caught = err;
    }
    expect(caught).toBeInstanceOf(ApiError);
    const apiErr = caught as ApiError;
    expect(apiErr.status).toBe(422);
    expect(apiErr.detail).toEqual(detailPayload);
    expect(apiErr.message).not.toContain("[object Object]");
    expect(apiErr.message).toContain("body.query: Field required");
    expect(apiErr.message).toContain("body.mode: Invalid mode");
  });

  it("非 JSON 错误体抛出 ApiError 并保留状态码", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response("Internal Server Error", { status: 500 })),
    );
    await expect(authedFetch("/api/boom")).rejects.toMatchObject({
      name: "ApiError",
      status: 500,
      message: "HTTP 500",
    });
  });

  it("api.get / put / patch / del 支持可选 signal 与 timeoutMs", async () => {
    const fetchMock = vi.fn().mockImplementation((_url: string, init?: RequestInit) => {
      expect(init?.signal).toBeDefined();
      return Promise.resolve(
        new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const ctrl = new AbortController();
    await api.get("/api/a", { signal: ctrl.signal, timeoutMs: 5000 });
    await api.put("/api/b", { x: 1 }, { signal: ctrl.signal, timeoutMs: 5000 });
    await api.patch("/api/c", { y: 2 }, { signal: ctrl.signal, timeoutMs: 5000 });
    await api.del("/api/d", { signal: ctrl.signal, timeoutMs: 5000 });
    expect(fetchMock).toHaveBeenCalledTimes(4);

    // 外部信号中止时透传 abort
    const aborted = new AbortController();
    aborted.abort(new DOMException("cancelled", "AbortError"));
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((_url: string, init?: RequestInit) => {
        if (init?.signal?.aborted) {
          return Promise.reject(init.signal.reason ?? new Error("aborted"));
        }
        return Promise.resolve(new Response("{}"));
      }),
    );
    await expect(api.get("/api/aborted", { signal: aborted.signal })).rejects.toBeDefined();
  });

  it("timeoutMs 超时时中止 AbortSignal 并拒绝请求", async () => {
    vi.useFakeTimers();
    try {
      let capturedSignal: AbortSignal | undefined;
      vi.stubGlobal(
        "fetch",
        vi.fn().mockImplementation((_url: string, init?: RequestInit) => {
          capturedSignal = init?.signal ?? undefined;
          return new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener(
              "abort",
              () => reject(new DOMException("The operation was aborted.", "AbortError")),
              { once: true },
            );
          });
        }),
      );

      const pending = api.get("/api/slow", { timeoutMs: 2500 });
      const assertion = expect(pending).rejects.toThrow();
      expect(capturedSignal?.aborted).toBe(false);
      await vi.advanceTimersByTimeAsync(2500);
      expect(capturedSignal?.aborted).toBe(true);
      await assertion;
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("ws.ts 客户端心跳看门狗", () => {
  class WatchdogFakeWebSocket {
    static CONNECTING = 0;
    static OPEN = 1;
    static CLOSING = 2;
    static CLOSED = 3;
    static instances: WatchdogFakeWebSocket[] = [];

    url: string;
    readyState = WatchdogFakeWebSocket.CONNECTING;
    onopen: (() => void) | null = null;
    onmessage: ((ev: { data: string }) => void) | null = null;
    onerror: (() => void) | null = null;
    onclose: (() => void) | null = null;
    closedCount = 0;

    constructor(url: string) {
      this.url = url;
      WatchdogFakeWebSocket.instances.push(this);
    }

    send(): void {}

    close(): void {
      this.closedCount += 1;
      if (this.readyState === WatchdogFakeWebSocket.CLOSED) return;
      this.readyState = WatchdogFakeWebSocket.CLOSED;
      this.onclose?.();
    }

    simulateOpen(): void {
      this.readyState = WatchdogFakeWebSocket.OPEN;
      this.onopen?.();
    }

    simulateMessage(frame: unknown): void {
      this.onmessage?.({ data: JSON.stringify(frame) });
    }
  }

  beforeEach(() => {
    vi.useFakeTimers();
    WatchdogFakeWebSocket.instances = [];
    vi.stubGlobal("window", {});
    vi.stubGlobal("WebSocket", WatchdogFakeWebSocket);
    vi.stubGlobal("location", { protocol: "http:", host: "127.0.0.1:50000" });
  });

  afterEach(() => {
    wsClose();
    vi.clearAllTimers();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("静默超过 heartbeatTimeoutMs 时主动断开以触发上层重连；收到消息会续期", () => {
    const statuses: string[] = [];
    wsConnect({
      channel: "chat",
      heartbeatTimeoutMs: 1000,
      onStatus: (s) => statuses.push(s),
    });
    const sock = WatchdogFakeWebSocket.instances[0]!;
    sock.simulateOpen();
    expect(wsConnected("chat")).toBe(true);

    // 800ms 时收到心跳消息，看门狗续期
    vi.advanceTimersByTime(800);
    sock.simulateMessage({ type: "heartbeat" });
    vi.advanceTimersByTime(800);
    expect(wsConnected("chat")).toBe(true);
    expect(sock.closedCount).toBe(0);

    // 再静默 200ms（累计 1000ms 无消息）后触发断连
    vi.advanceTimersByTime(200);
    expect(sock.closedCount).toBe(1);
    expect(wsConnected("chat")).toBe(false);
    expect(statuses).toEqual(["connecting", "open", "closed"]);
  });

  it("heartbeatTimeoutMs <= 0 时禁用看门狗", () => {
    wsConnect({ channel: "task", heartbeatTimeoutMs: 0 });
    const sock = WatchdogFakeWebSocket.instances[0]!;
    sock.simulateOpen();
    vi.advanceTimersByTime(120_000);
    expect(sock.closedCount).toBe(0);
    expect(wsConnected("task")).toBe(true);
  });

  it("wsClose 清理看门狗定时器", () => {
    wsConnect({ channel: "chat", heartbeatTimeoutMs: 500 });
    const sock = WatchdogFakeWebSocket.instances[0]!;
    sock.simulateOpen();
    wsClose("chat");
    vi.advanceTimersByTime(2000);
    expect(sock.closedCount).toBe(1);
  });
});

describe("commands.ts /plan 用法与 rest 保留", () => {
  it("COMMAND_CATALOG 中 /plan 用法为 /plan <请求内容>", () => {
    const planCmd = COMMAND_CATALOG.find((c) => c.name === "plan");
    expect(planCmd?.usage).toBe("/plan <请求内容>");
  });

  it("parseCommand('/plan') 保持空 args；带参时保留 rest", () => {
    expect(parseCommand("/plan")).toEqual({
      raw: "/plan",
      name: "plan",
      kind: "plan",
      args: {},
    });
    expect(parseCommand("/plan 设计钙钛矿稳定性对比实验")).toEqual({
      raw: "/plan 设计钙钛矿稳定性对比实验",
      name: "plan",
      kind: "plan",
      args: { rest: "设计钙钛矿稳定性对比实验" },
    });
  });
});

describe("protocolTask.ts Phase 3 协议修复", () => {
  it("result 为 cancelled / interrupted 时 phase 落入 cancelled 且不标记全阶段 done", () => {
    let t = reduceTask(emptyTask(), { type: "connected", task_id: "t1" });
    t = reduceTask(t, { type: "progress", stage: "planning" });
    t = reduceTask(t, {
      type: "approval_request",
      id: "a1",
      tool: "bash",
      summary: "ls",
    });

    const cancelled = reduceTask(t, { type: "result", status: "cancelled" });
    expect(cancelled.phase).toBe("cancelled");
    expect(cancelled.timeline.every((x) => x === "done")).toBe(false);
    expect(cancelled.approval).toBeNull();
    expect(cancelled.approvals).toEqual([]);

    const interrupted = reduceTask(t, { type: "result", status: "interrupted" });
    expect(interrupted.phase).toBe("cancelled");
    expect(interrupted.timeline.every((x) => x === "done")).toBe(false);
    expect(interrupted.approval).toBeNull();
  });

  it("progress 消息体包含英文 'quantum gates' / 'revision' 时不误推进时间轴", () => {
    let t = reduceTask(emptyTask(), { type: "connected", task_id: "t1" });
    t = reduceTask(t, {
      type: "progress",
      stage: "planning",
      message: "Planning survey on quantum gates and paper revision benchmarks",
    });
    expect(t.timeline[0]).toBe("active");
    expect(t.timeline[4]).toBe("pending");
    expect(t.timeline[5]).toBe("pending");
  });

  it("progress 通过结构化 stage 或 details.step_id 推进质量门(4)与修订(5)", () => {
    let t = reduceTask(emptyTask(), { type: "connected", task_id: "t1" });
    t = reduceTask(t, {
      type: "progress",
      stage: "planning",
      details: { step_id: "gates" },
      message: "Checking",
    });
    expect(t.timeline[4]).toBe("active");

    t = reduceTask(t, {
      type: "progress",
      stage: "revision",
      message: "Iterating",
    });
    expect(t.timeline[5]).toBe("active");
  });

  it("derivePipelineStages 不让 liveTask.timeline 的 done 覆盖 runStages 的 skipped/failed/partial", () => {
    const liveTask = reduceTask(emptyTask(), { type: "result", status: "complete" });
    expect(liveTask.phase).toBe("done");
    expect(liveTask.timeline.every((s) => s === "done")).toBe(true);

    const stages = derivePipelineStages({
      liveTask,
      runStages: {
        plan: "done",
        research_figures: "partial",
        assemble: "done",
        gates: "skipped",
        finalize: "failed",
      },
    });
    const byKey = Object.fromEntries(stages.map((s) => [s.key, s.status]));
    expect(byKey.plan).toBe("done");
    expect(byKey.research_figures).toBe("partial");
    expect(byKey.assemble).toBe("done");
    expect(byKey.gates).toBe("skipped");
    expect(byKey.finalize).toBe("failed");
  });

  it("approval_request 支持 approvals 队列追加与按 id 去重", () => {
    let t = reduceTask(emptyTask(), {
      type: "approval_request",
      id: "a1",
      tool: "bash",
      summary: "cmd1",
    });
    t = reduceTask(t, {
      type: "approval_request",
      id: "a2",
      tool: "write_file",
      summary: "cmd2",
    });
    // 重复 id 去重，不增加长度
    t = reduceTask(t, {
      type: "approval_request",
      id: "a1",
      tool: "bash",
      summary: "cmd1-updated",
    });
    expect(t.approvals?.map((a) => a.id)).toEqual(["a1", "a2"]);
    expect(t.approval?.id).toBe("a1");
    expect(t.approval?.summary).toBe("cmd1-updated");
  });
});

describe("protocolChat.ts Phase 3 协议修复", () => {
  it("approval_request 校验 id、支持队列追加/去重，applyApprovalResponse 逐条弹出", () => {
    const base = emptyChat();
    expect(reduceChat(base, { type: "approval_request", tool: "bash" })).toBe(base);

    let c = reduceChat(base, {
      type: "approval_request",
      id: "a1",
      tool: "bash",
      summary: "first",
    });
    c = reduceChat(c, {
      type: "approval_request",
      id: "a2",
      tool: "write_file",
      summary: "second",
    });
    c = reduceChat(c, {
      type: "approval_request",
      id: "a1",
      tool: "bash",
      summary: "first-refreshed",
    });
    expect(c.approvals?.map((a) => a.id)).toEqual(["a1", "a2"]);
    expect(c.approval?.id).toBe("a1");
    expect(c.approval?.summary).toBe("first-refreshed");

    c = applyApprovalResponse(c);
    expect(c.approvals?.map((a) => a.id)).toEqual(["a2"]);
    expect(c.approval?.id).toBe("a2");

    c = applyApprovalResponse(c);
    expect(c.approvals).toEqual([]);
    expect(c.approval).toBeNull();
  });

  it("error 带 reset_phase:true 时清除 plan 与审批队列", () => {
    let c = reduceChat(emptyChat(), {
      type: "plan_proposal",
      id: "p1",
      plan: "1. step one",
    });
    c = reduceChat(c, {
      type: "approval_request",
      id: "a1",
      tool: "bash",
      summary: "ls",
    });
    c = reduceChat(
      { ...c, phase: "running" },
      { type: "error", message: "bad plan", reset_phase: true },
    );
    expect(c.phase).toBe("error");
    expect(c.plan).toBeNull();
    expect(c.approval).toBeNull();
    expect(c.approvals).toEqual([]);
  });
});
