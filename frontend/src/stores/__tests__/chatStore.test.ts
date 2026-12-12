/* chatStore.send() 的空会话治理回归（§6.4）。
 *
 * 背景：前端时序是「先 POST 建目录、再连 WS、再发首帧」。POST 成功后若
 * 连接失败或帧发不出去，目录已落盘但回合永远不会开始——成为列表里的
 * 零轮次「空会话」（测试机曾堆积 4 个）。契约：
 * - 只有**本次调用新建**的目录才补偿删除（复用既有会话失败绝不误删）；
 * - 补偿同时把本地 sessionId 复位为 null，下次重发重新建干净目录；
 * - steer 路径永不触碰目录。
 * api / ws 层整体 mock，只验证 store 的编排决策。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { emptyChat } from "@/lib/protocolChat";
import type { HistoryMessage } from "@/lib/types";
import { useChatStore } from "@/stores/chatStore";
import { NEW_DRAFT_KEY, useSessionStore } from "@/stores/sessionStore";

const h = vi.hoisted(() => ({
  wsConnect: vi.fn(),
  wsConnected: vi.fn(),
  wsSend: vi.fn(),
  wsClose: vi.fn(),
}));

vi.mock("@/lib/ws", () => h);
vi.mock("@/lib/api", () => ({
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

/** 让 connectSocket 立即以指定状态收场。 */
function fakeConnect(finalStatus: "open" | "error"): void {
  h.wsConnect.mockImplementation((opts: { onStatus?: (s: string) => void }) => {
    opts.onStatus?.(finalStatus);
  });
}

describe("chatStore.send 空会话治理（§6.4 回归）", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    // 生产 api.* 均返回 Promise；mock 默认成功兑现
    vi.mocked(api.post).mockResolvedValue({ id: "s-x" });
    vi.mocked(api.del).mockResolvedValue({});
    useChatStore.setState({
      conn: "idle",
      chat: emptyChat(),
      sessions: [],
      sessionsLoading: false,
    });
  });

  it("新建后连接失败：补偿删除本次目录 + sessionId 复位 + 落 error 态", async () => {
    vi.mocked(api.post).mockResolvedValue({ id: "s-new" });
    h.wsConnected.mockReturnValue(false);
    fakeConnect("error");

    const r = await useChatStore.getState().send("你好");

    expect(r).toBe("offline");
    expect(vi.mocked(api.post)).toHaveBeenCalledWith("/api/chat/sessions", {
      title: "你好",
    });
    expect(vi.mocked(api.del)).toHaveBeenCalledWith("/api/chat/sessions/s-new");
    const chat = useChatStore.getState().chat;
    expect(chat.sessionId).toBeNull();
    expect(chat.phase).toBe("error");
  });

  it("新建后发送成功：绝不删除，sessionId 保持", async () => {
    vi.mocked(api.post).mockResolvedValue({ id: "s-live" });
    h.wsConnected.mockReturnValue(false);
    fakeConnect("open");
    h.wsSend.mockReturnValue(true);

    const r = await useChatStore.getState().send("帮我调研");

    expect(r).toBe("ok");
    expect(vi.mocked(api.del)).not.toHaveBeenCalled();
    expect(useChatStore.getState().chat.sessionId).toBe("s-live");
  });

  it("新建后连接成功但帧发不出去：同样补偿删除", async () => {
    vi.mocked(api.post).mockResolvedValue({ id: "s-dead" });
    h.wsConnected.mockReturnValue(false);
    fakeConnect("open");
    h.wsSend.mockReturnValue(false);

    const r = await useChatStore.getState().send("第二条");

    expect(r).toBe("offline");
    expect(vi.mocked(api.del)).toHaveBeenCalledWith("/api/chat/sessions/s-dead");
    expect(useChatStore.getState().chat.sessionId).toBeNull();
  });

  it("复用既有会话失败：不删除既有目录（只删本次新建的）", async () => {
    useChatStore.setState({
      chat: { ...emptyChat(), sessionId: "s-old" },
    });
    h.wsConnected.mockReturnValue(false);
    fakeConnect("error");

    const r = await useChatStore.getState().send("继续聊");

    expect(r).toBe("offline");
    expect(vi.mocked(api.post)).not.toHaveBeenCalled();
    expect(vi.mocked(api.del)).not.toHaveBeenCalled();
    expect(useChatStore.getState().chat.sessionId).toBe("s-old");
  });

  it("steer 失败：不触碰任何目录", async () => {
    useChatStore.setState({
      chat: { ...emptyChat(), phase: "running", sessionId: "s-run" },
    });
    h.wsConnected.mockReturnValue(true);
    h.wsSend.mockReturnValue(false);

    const r = await useChatStore.getState().send("插一句话");

    expect(r).toBe("offline");
    expect(vi.mocked(api.post)).not.toHaveBeenCalled();
    expect(vi.mocked(api.del)).not.toHaveBeenCalled();
  });
});

/* ---------- R13-A / R13-D 回归 ---------- */
describe("chatStore 断连复位与切换竞态（R13-A/D）", () => {
  /** 最近一次 wsConnect 捕获的 onStatus（模拟底层 socket 事件用）。 */
  let capturedStatus: ((st: "connecting" | "open" | "error" | "closed") => void) | null;

  beforeEach(() => {
    vi.clearAllMocks();
    capturedStatus = null;
    vi.mocked(api.post).mockResolvedValue({ id: "s-x" });
    vi.mocked(api.del).mockResolvedValue({});
    useChatStore.setState({
      conn: "idle",
      chat: emptyChat(),
      sessions: [],
      sessionsLoading: false,
    });
  });

  it("R16：回合中途 closed → 进入自动重连，phase 保持 running（服务端继续跑）", async () => {
    h.wsConnect.mockImplementation(
      (opts: { onStatus?: (s: "connecting" | "open" | "error" | "closed") => void }) => {
        capturedStatus = opts.onStatus ?? null;
        opts.onStatus?.("open");
      },
    );
    h.wsConnected.mockReturnValue(false); // 首条消息走建连
    h.wsSend.mockReturnValue(true);

    expect(await useChatStore.getState().send("开始调研")).toBe("ok");
    expect(useChatStore.getState().chat.phase).toBe("running");

    capturedStatus!("closed"); // 服务端/网络断开

    // R16 耐久化：断线不再终止回合——前端转自动重连（非致命态），
    // phase 保持 running 与服务端真实状态一致；错误横幅不出现。
    const st = useChatStore.getState();
    expect(st.conn).toBe("reconnecting");
    expect(st.chat.phase).toBe("running");
    expect(st.chat.error).toBeNull();
    useChatStore.getState().newSession(); // 清理重连定时器，避免跨测试泄漏
  });

  it("R16：open 之后的 error 同样转入自动重连（close 未及触发的场景）", async () => {
    h.wsConnect.mockImplementation(
      (opts: { onStatus?: (s: "connecting" | "open" | "error" | "closed") => void }) => {
        capturedStatus = opts.onStatus ?? null;
        opts.onStatus?.("open");
      },
    );
    // 首条消息走一次建连（捕获 onStatus），此后通道视为已连
    h.wsConnected.mockReturnValueOnce(false).mockReturnValue(true);
    h.wsSend.mockReturnValue(true);
    expect(await useChatStore.getState().send("第一条")).toBe("ok");
    expect(useChatStore.getState().chat.phase).toBe("running");

    capturedStatus!("error");

    expect(useChatStore.getState().conn).toBe("reconnecting");
    expect(useChatStore.getState().chat.phase).toBe("running");
    useChatStore.getState().newSession();
  });

  it("R16：steer 发送失败 → 保持 running（回合仍在后台跑），返回 offline", async () => {
    useChatStore.setState({
      chat: { ...emptyChat(), phase: "running", sessionId: "s-run" },
      conn: "closed",
    });
    h.wsConnected.mockReturnValue(false); // 表里无 socket → wsSend 必败
    h.wsSend.mockReturnValue(false);

    expect(await useChatStore.getState().send("插一句话")).toBe("offline");
    // R16 耐久化契约：断线不终止回合——phase 不得被打成 error。旧实现
    // 的「本回合已终止」会掩盖重连横幅与手动重连入口，且随后 attach 到
    // 仍在跑的回合时 replay_begin 又把相位翻回 running（状态跳动）。
    expect(useChatStore.getState().chat.phase).toBe("running");
  });

  it("R13-D：快速连点两个会话——后发起的赢，先到的历史静默放弃", async () => {
    let resolveA!: (v: { messages: HistoryMessage[] }) => void;
    vi.mocked(api.get).mockImplementation(((url: string) => {
      if (String(url).includes("s-a")) {
        return new Promise<{ messages: HistoryMessage[] }>((res) => {
          resolveA = res;
        });
      }
      return Promise.resolve({
        messages: [{ role: "assistant", content: "B 的历史" }],
      });
    }) as typeof api.get);
    fakeConnect("open");

    const pA = useChatStore.getState().openSession("s-a");
    const pB = useChatStore.getState().openSession("s-b");
    await pB; // B 的历史先返回并完成落位
    resolveA({ messages: [] }); // A 的历史此刻才到——必须被丢弃
    await pA;

    expect(useChatStore.getState().chat.sessionId).toBe("s-b");
    // A 全程不得触碰连接（wsClose 仅 B 落位时调用过一次）
    expect(h.wsClose).toHaveBeenCalledTimes(1);
    expect(h.wsConnect).toHaveBeenLastCalledWith(
      expect.objectContaining({ query: "session=s-b" }),
    );
  });
});

describe("P0-3 放弃重连必须让相位落地（「永远思考中」残留路径回归）", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.post).mockResolvedValue({ id: "s-x" });
    vi.mocked(api.del).mockResolvedValue({});
    useChatStore.setState({
      conn: "idle",
      chat: emptyChat(),
      sessions: [],
      sessionsLoading: false,
    });
  });

  it("重连失败并放弃：conn=closed 且 phase 回落到 idle", async () => {
    // 场景：回合在跑、连接已断（steer 失败后的放弃重连路径）。
    // 修复前 giveUpReconnect 只置 conn，phase 永远停在 running：
    // 状态点永久脉冲、「停止」按钮常驻、等待横幅永不消失。
    useChatStore.setState((s) => ({
      chat: { ...s.chat, sessionId: "s-run", phase: "running" },
    }));
    h.wsConnected.mockReturnValue(false);
    // 未 open 即 error → connectSocket reject → reconnectNow 的 catch 放弃
    h.wsConnect.mockImplementation(
      (opts: { onStatus?: (s: string) => void }) => {
        opts.onStatus?.("error");
      },
    );

    useChatStore.getState().reconnectNow();

    await vi.waitFor(() => {
      expect(useChatStore.getState().conn).toBe("closed");
    });
    expect(useChatStore.getState().chat.phase).toBe("idle");
  });

  it("放弃重连不得清掉会话上下文（只收尾相位）", async () => {
    useChatStore.setState((s) => ({
      chat: { ...s.chat, sessionId: "s-keep", phase: "running" },
    }));
    h.wsConnected.mockReturnValue(false);
    h.wsConnect.mockImplementation(
      (opts: { onStatus?: (s: string) => void }) => {
        opts.onStatus?.("closed");
      },
    );

    useChatStore.getState().reconnectNow();
    await vi.waitFor(() => {
      expect(useChatStore.getState().conn).toBe("closed");
    });

    const chat = useChatStore.getState().chat;
    // sessionId 必须保留——否则用户点手动「重连」时无从 attach 回放
    expect(chat.sessionId).toBe("s-keep");
    expect(chat.phase).toBe("idle");
  });

  it("无会话时放弃：不得抛错，且相位同样落地", async () => {
    useChatStore.setState((s) => ({
      conn: "idle",
      chat: { ...s.chat, sessionId: null, phase: "running" },
    }));
    h.wsConnected.mockReturnValue(false);

    // sid 为空 → reconnectNow 直接 return；相位需由给出路径以外兜底，
    // 这里锁定「不抛错、连接态不被误标成 closed」
    expect(() => useChatStore.getState().reconnectNow()).not.toThrow();
    expect(useChatStore.getState().conn).toBe("idle");
  });

  it("slash 命令（如 /help）不置 running、不发 user 帧，且保持空闲可继续对话", async () => {
    h.wsConnected.mockReturnValue(true);
    h.wsSend.mockReturnValue(true);

    const r = await useChatStore.getState().send("/help");

    expect(r).toBe("ok");
    expect(h.wsSend).toHaveBeenCalledWith({ action: "command", text: "/help" }, "chat");
    expect(useChatStore.getState().chat.phase).toBe("idle");
    expect(useChatStore.getState().chat.items).toEqual([]);
  });

  it("运行中流式合帧保留 channel=thought 与 channel=plan", () => {
    let onMsg: ((msg: Record<string, unknown>) => void) | undefined;
    h.wsConnected.mockReturnValue(false);
    h.wsSend.mockReturnValue(true);
    h.wsConnect.mockImplementation((opts: { onStatus?: (s: string) => void; onMessage?: (m: Record<string, unknown>) => void }) => {
      onMsg = opts.onMessage;
      opts.onStatus?.("open");
    });

    useChatStore.setState({
      chat: { ...emptyChat(), sessionId: "s-ch", phase: "running" },
    });
    useChatStore.getState().reconnectNow();
    onMsg?.({ type: "text", delta: "正在思考", channel: "thought" });
    onMsg?.({ type: "text", delta: "制定计划", channel: "plan" });
    onMsg?.({ type: "text", delta: "正文回复" });
    onMsg?.({ type: "result", stop_reason: "complete", turns: 1 });

    const texts = useChatStore.getState().chat.items.filter((i) => i.kind === "text");
    expect(texts.map((t) => (t.kind === "text" ? [t.channel ?? null, t.text] : []))).toEqual([
      ["thought", "正在思考"],
      ["plan", "制定计划"],
      [null, "正文回复"],
    ]);
  });
});

/* ---------- P1-13 回放缺口提示 ---------- */
describe("chatStore 回放缺口（P1-13）：first_seq 晚于续传点即提示历史缺失", () => {
  /** 最近一次 wsConnect 捕获的 onMessage（模拟服务端推帧）。 */
  let onMsg: ((msg: Record<string, unknown>) => void) | null;

  beforeEach(() => {
    vi.clearAllMocks();
    // newSession 同时清掉模块级 lastSeq 游标与重连定时器，保证用例互不串扰
    useChatStore.getState().newSession();
    useChatStore.setState((s) => ({
      chat: { ...s.chat, sessionId: "s-gap", phase: "running" },
    }));
    onMsg = null;
    h.wsConnected.mockReturnValue(false);
    h.wsSend.mockReturnValue(true);
    h.wsConnect.mockImplementation(
      (opts: { onStatus?: (s: string) => void; onMessage?: (m: Record<string, unknown>) => void }) => {
        onMsg = opts.onMessage ?? null;
        opts.onStatus?.("open");
      },
    );
  });

  /** 建连 → 用带 seq 的帧把游标推进到 1000 → 再重连（attach after=1000）。 */
  function reconnectAt1000(): void {
    useChatStore.getState().reconnectNow();
    onMsg?.({ type: "text", delta: "旧帧", seq: 1000 });
    useChatStore.getState().reconnectNow();
  }

  it("first_seq > after+1 → historyGap 置真；dismiss 可关闭", () => {
    reconnectAt1000();
    onMsg?.({ type: "replay_begin", last_seq: 2500, first_seq: 2000, status: "running" });

    expect(useChatStore.getState().historyGap).toBe(true);

    useChatStore.getState().dismissHistoryGap();
    expect(useChatStore.getState().historyGap).toBe(false);
    useChatStore.getState().newSession();
  });

  it("first_seq == after+1（紧邻、无缺口）→ 不提示", () => {
    reconnectAt1000();
    onMsg?.({ type: "replay_begin", last_seq: 1500, first_seq: 1001, status: "running" });

    expect(useChatStore.getState().historyGap).toBe(false);
    useChatStore.getState().newSession();
  });

  it("冷连接（send 建连，无 attach 游标）收到 replay_begin 不误报", async () => {
    // 首条消息建连路径不带 attachAfter；服务端不应回放，但即便收到也不能提示。
    useChatStore.setState({ chat: { ...emptyChat(), sessionId: "s-cold", phase: "idle" } });
    expect(await useChatStore.getState().send("你好")).toBe("ok");
    onMsg?.({ type: "replay_begin", last_seq: 10, first_seq: 9, status: "running" });

    expect(useChatStore.getState().historyGap).toBe(false);
    useChatStore.getState().newSession();
  });

  it("收到服务端 resync_gap 帧时标记 historyGap 并触发会话历史重拉同步", async () => {
    vi.mocked(api.get).mockResolvedValueOnce({
      messages: [
        { role: "user", content: "原始问题" },
        { role: "assistant", content: "服务端补齐后的完整回答" },
      ],
    });
    useChatStore.setState((s) => ({
      chat: {
        ...s.chat,
        sessionId: "s-gap",
        phase: "idle",
        items: [{ kind: "user", text: "原始问题", t: 1 }],
      },
    }));

    useChatStore.getState().reconnectNow();
    onMsg?.({
      type: "resync_gap",
      resync_required: true,
      dropped: 4,
      last_dropped_seq: 120,
    });

    expect(useChatStore.getState().historyGap).toBe(true);
    expect(vi.mocked(api.get)).toHaveBeenCalledWith("/api/chat/sessions/s-gap");

    await vi.waitFor(() => {
      const items = useChatStore.getState().chat.items;
      expect(items).toHaveLength(2);
      expect(items[1]).toMatchObject({ kind: "text", text: "服务端补齐后的完整回答" });
    });
    useChatStore.getState().newSession();
  });
});

describe("chatStore 并发锁与 attachFiles 懒建目录清理（DD-09）", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useChatStore.getState().newSession();
    useSessionStore.setState({ drafts: {}, anchors: {} });
    vi.mocked(api.post).mockResolvedValue({ id: "s-new" });
    vi.mocked(api.del).mockResolvedValue({});
    vi.mocked(api.patch).mockResolvedValue({ ok: true });
    vi.mocked(api.upload).mockResolvedValue({ files: [] });
  });

  it("regenerateMessage 与 editAndResend 互斥：进行中二次调用返回 busy 且不重复截断", async () => {
    let resolveHist!: (v: { messages: HistoryMessage[] }) => void;
    vi.mocked(api.get).mockImplementationOnce(
      () =>
        new Promise((res) => {
          resolveHist = res;
        }) as ReturnType<typeof api.get>,
    );
    h.wsConnected.mockReturnValue(true);
    h.wsSend.mockReturnValue(true);
    useChatStore.setState({
      conn: "open",
      chat: {
        ...emptyChat(),
        sessionId: "s-op",
        items: [
          { kind: "user", text: "第一问", t: 1 },
          { kind: "text", text: "第一答", t: 2 },
        ],
      },
    });

    const first = useChatStore.getState().regenerateMessage("s-op", 1);
    const second = await useChatStore.getState().editAndResend("s-op", 0, "改写");
    expect(second).toBe("busy");

    resolveHist({
      messages: [
        { role: "user", content: "第一问" },
        { role: "assistant", content: "第一答" },
      ],
    });
    expect(await first).toBe("ok");
    expect(vi.mocked(api.post)).toHaveBeenCalledTimes(1);
    expect(vi.mocked(api.patch)).not.toHaveBeenCalled();
  });

  it("await 期间 chat.phase 变成 running 时中止 regenerateMessage / editAndResend", async () => {
    let resolveHist!: (v: { messages: HistoryMessage[] }) => void;
    vi.mocked(api.get).mockImplementation(
      () =>
        new Promise((res) => {
          resolveHist = res;
        }) as ReturnType<typeof api.get>,
    );
    h.wsConnected.mockReturnValue(true);
    h.wsSend.mockReturnValue(true);
    useChatStore.setState({
      conn: "open",
      chat: {
        ...emptyChat(),
        sessionId: "s-race",
        items: [
          { kind: "user", text: "第一问", t: 1 },
          { kind: "text", text: "第一答", t: 2 },
        ],
      },
    });

    const regenP = useChatStore.getState().regenerateMessage("s-race", 1);
    // await 期间外部触发新一轮发送使 phase=running
    await useChatStore.getState().send("新提问");
    expect(useChatStore.getState().chat.phase).toBe("running");

    resolveHist({
      messages: [
        { role: "user", content: "第一问" },
        { role: "assistant", content: "第一答" },
      ],
    });
    expect(await regenP).toBe("busy");
    // 不得裁剪新插入的用户气泡，也不得发 steer
    expect(vi.mocked(api.post)).not.toHaveBeenCalled();
    expect(h.wsSend).toHaveBeenCalledTimes(1);
  });

  it("editAndResend 在 PATCH 之后 phase 变成 running 时不截断也不重发", async () => {
    vi.mocked(api.get).mockResolvedValue({
      messages: [
        { role: "user", content: "第一问" },
        { role: "assistant", content: "第一答" },
      ],
    });
    let resolvePatch!: (v: unknown) => void;
    vi.mocked(api.patch).mockImplementationOnce(
      () =>
        new Promise((res) => {
          resolvePatch = res;
        }),
    );
    h.wsConnected.mockReturnValue(true);
    h.wsSend.mockReturnValue(true);
    useChatStore.setState({
      conn: "open",
      chat: {
        ...emptyChat(),
        sessionId: "s-edit-race",
        items: [
          { kind: "user", text: "第一问", t: 1 },
          { kind: "text", text: "第一答", t: 2 },
        ],
      },
    });

    const editP = useChatStore.getState().editAndResend("s-edit-race", 0, "新问法");
    await vi.waitFor(() => expect(vi.mocked(api.patch)).toHaveBeenCalled());
    await useChatStore.getState().send("插队发送");

    resolvePatch({ ok: true });
    expect(await editP).toBe("busy");
    expect(vi.mocked(api.post)).not.toHaveBeenCalled();
  });

  it("attachFiles 懒建目录后 upload 失败：删除空会话并恢复草稿与 sessionId=null", async () => {
    useSessionStore.getState().setDraft(NEW_DRAFT_KEY, "未发出的草稿");
    vi.mocked(api.post).mockResolvedValueOnce({ id: "s-att-fail" });
    vi.mocked(api.upload).mockRejectedValueOnce(new Error("upload failed"));

    const file = new File(["abc"], "data.csv", { type: "text/csv" });
    const res = await useChatStore.getState().attachFiles([file]);

    expect(res).toBe("offline");
    expect(vi.mocked(api.del)).toHaveBeenCalledWith(
      "/api/chat/sessions/s-att-fail",
    );
    expect(useChatStore.getState().chat.sessionId).toBeNull();
    expect(useChatStore.getState().attaching).toBe(false);
    expect(useSessionStore.getState().getDraft(NEW_DRAFT_KEY)).toBe("未发出的草稿");
    expect(useSessionStore.getState().getDraft("s-att-fail")).toBe("");
  });

  it("attachFiles 懒建目录后 upload 期间切换会话：清理临时会话且不污染新会话", async () => {
    useSessionStore.getState().setDraft(NEW_DRAFT_KEY, "草稿");
    vi.mocked(api.post).mockResolvedValueOnce({ id: "s-att-stale" });
    let resolveUpload!: (v: { files: Array<{ name: string; path: string }> }) => void;
    vi.mocked(api.upload).mockImplementationOnce(
      () =>
        new Promise((res) => {
          resolveUpload = res;
        }),
    );
    vi.mocked(api.get).mockResolvedValueOnce({ messages: [] });
    h.wsConnect.mockImplementation((opts: { onStatus?: (s: string) => void }) => {
      opts.onStatus?.("open");
    });

    const file = new File(["abc"], "data.csv", { type: "text/csv" });
    const attachP = useChatStore.getState().attachFiles([file]);
    await vi.waitFor(() => expect(vi.mocked(api.upload)).toHaveBeenCalled());

    await useChatStore.getState().openSession("s-other");
    resolveUpload({ files: [{ name: "data.csv", path: "/tmp/data.csv" }] });

    expect(await attachP).toBe("offline");
    expect(vi.mocked(api.del)).toHaveBeenCalledWith(
      "/api/chat/sessions/s-att-stale",
    );
    expect(useChatStore.getState().chat.sessionId).toBe("s-other");
    expect(useChatStore.getState().pendingAttachments).toEqual([]);
  });
});
