/* WebSocket 客户端（命名通道：task = /ws/generate，chat = /ws/chat）。
 *
 * 双通道并存是有意的：从运行中的任务切到会话页不应断开生成连接。
 * 生成任务在服务端后台执行，断开只是停止观察；重连用 observe 协议回放
 * 错过的事件（docs/protocol.md §5.3）。
 * 有意不做自动重连——静默重连只会造成「看起来还在跑」的假象；
 * 断开由 UI 层给出明确横幅，pipeline 任务可从运行历史一键续跑。
 * （移植自旧前端 ws.js；socket 登记表为模块级，路由切换不断连。）
 */
import type { ConnStatus, ServerFrame, WsChannel } from "./types";
import { apiToken } from "./apiToken";

const PATHS: Record<WsChannel, string> = { task: "/ws/generate", chat: "/ws/chat" };
const DEFAULT_HEARTBEAT_TIMEOUT_MS = 60_000;

const socks = new Map<WsChannel, WebSocket>();
const heartbeatTimers = new Map<WsChannel, ReturnType<typeof setTimeout>>();
const statusHandlers = new Map<WsChannel, (status: ConnStatus) => void>();

function clearHeartbeat(channel: WsChannel): void {
  const timer = heartbeatTimers.get(channel);
  if (timer !== undefined) {
    clearTimeout(timer);
    heartbeatTimers.delete(channel);
  }
}

export function wsConnected(channel: WsChannel = "task"): boolean {
  const s = socks.get(channel);
  return !!s && s.readyState === WebSocket.OPEN;
}

/** 发送 JSON；返回是否成功入发。 */
export function wsSend(obj: unknown, channel: WsChannel = "task"): boolean {
  const s = socks.get(channel);
  if (!s || s.readyState !== WebSocket.OPEN) return false;
  s.send(JSON.stringify(obj));
  return true;
}

function closeSocket(channel: WsChannel, replacing: boolean): void {
  clearHeartbeat(channel);
  const s = socks.get(channel);
  if (s) {
    const wasConnecting = s.readyState === WebSocket.CONNECTING;
    const shouldNotifyClosed =
      wasConnecting ||
      (!replacing &&
        (s.readyState === WebSocket.OPEN || s.readyState === WebSocket.CLOSING));
    const onStatus = statusHandlers.get(channel);
    statusHandlers.delete(channel);
    // BUG-FE-3：关闭旧 socket 前清空回调，杜绝旧连接迟到帧污染新会话与 lastSeq；
    // onclose 在 close() 之后同步置 null（浏览器 close 永远异步派发，而单测
    // FakeWebSocket.close() 同步触发以验证有意关闭的 "closed" 上报）。
    // 主动调用 wsClose()（非 wsConnect 替换）关闭 CONNECTING/OPEN/CLOSING 连接时，
    // 同步清理 onclose 并上报 "closed"，防止真实浏览器下异步派发被提前置 null
    // 导致上层 connectSocket Promise 永久悬空或丢失 "closed" 状态回调。
    s.onopen = null;
    s.onmessage = null;
    s.onerror = null;
    if (shouldNotifyClosed) {
      s.onclose = null;
    }
    try {
      s.close();
    } catch {
      /* ignore */
    } finally {
      s.onclose = null;
      socks.delete(channel);
      if (shouldNotifyClosed) {
        onStatus?.("closed");
      }
    }
  }
}

/** 关闭指定通道；不传参则全关。 */
export function wsClose(channel?: WsChannel): void {
  if (channel === undefined) {
    for (const ch of [...socks.keys()]) closeSocket(ch, false);
    return;
  }
  closeSocket(channel, false);
}

export function wsConnect({
  channel = "task",
  query = "",
  onMessage,
  onStatus,
  heartbeatTimeoutMs = DEFAULT_HEARTBEAT_TIMEOUT_MS,
}: {
  channel?: WsChannel;
  query?: string;
  onMessage?: (msg: ServerFrame) => void;
  onStatus?: (status: ConnStatus) => void;
  heartbeatTimeoutMs?: number;
}): WebSocket {
  closeSocket(channel, true);
  // P1-3：浏览器 API 无法给 WebSocket 设自定义请求头，token 只能走查询串。
  // 后端在守卫中间件里同时接受头（REST）与查询串（WS）两种携带方式。
  const token = apiToken();
  const sep = query ? "&" : "?";
  const auth = token ? `${sep}token=${encodeURIComponent(token)}` : "";
  const path = (PATHS[channel] ?? channel) + (query ? `?${query}` : "") + auth;
  onStatus?.("connecting");

  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  let opened = false;
  const sock = new WebSocket(`${proto}//${location.host}${path}`);
  // R10 关键修复：socket 必须登记进 socks 表，否则 wsSend/wsConnected 永远
  // 失败——会话/任务的帧根本发不出去（服务端握手成功却永远等不到首帧，
  // 前端则表现为「永久思考中」或「无法建立与服务端的连接」）。
  socks.set(channel, sock);
  if (onStatus) statusHandlers.set(channel, onStatus);
  else statusHandlers.delete(channel);

  const resetHeartbeat = () => {
    clearHeartbeat(channel);
    if (
      typeof window === "undefined" ||
      !Number.isFinite(heartbeatTimeoutMs) ||
      heartbeatTimeoutMs <= 0
    ) {
      return;
    }
    const timer = setTimeout(() => {
      heartbeatTimers.delete(channel);
      if (socks.get(channel) !== sock) return;
      if (sock.readyState === WebSocket.OPEN) {
        try {
          sock.close();
        } catch {
          /* ignore */
        }
      }
    }, heartbeatTimeoutMs);
    heartbeatTimers.set(channel, timer);
  };

  sock.onopen = () => {
    if (socks.get(channel) !== sock) return;
    opened = true;
    resetHeartbeat();
    onStatus?.("open");
  };
  sock.onmessage = (ev) => {
    if (socks.get(channel) !== sock) return;
    resetHeartbeat();
    let msg: ServerFrame;
    try {
      msg = JSON.parse(ev.data);
    } catch {
      return;
    }
    if (!msg || typeof msg !== "object") return;
    if (msg.type === "heartbeat" || msg.type === "ping") return;
    onMessage?.(msg);
  };
  sock.onerror = () => {
    // R13-G：身份守卫同样覆盖状态上报——旧 socket 的迟到 onerror/onclose
    // 属于已被接任的连接，状态归新连接管，不得用旧回调污染
    // （典型症状：新会话刚 open，横幅却被旧连的 closed/error 打成断连）。
    if (socks.get(channel) !== sock) return;
    onStatus?.("error");
  };
  sock.onclose = () => {
    if (socks.get(channel) !== sock) return;
    clearHeartbeat(channel);
    statusHandlers.delete(channel);
    // 身份守卫：仅当表里仍是本 socket 才清除——重连竞态下旧 socket 的
    // onclose 迟到触发时，不能误删已接任的新连接。
    socks.delete(channel);
    onStatus?.(opened ? "closed" : "error");
  };
  return sock;
}
