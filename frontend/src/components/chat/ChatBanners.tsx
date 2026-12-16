import { Link } from "react-router-dom";
import type { ChatState, ConnStatus } from "@/lib/types";
import { shouldShowWaitHint } from "@/lib/waitHint";
import type { Verbosity } from "@/stores/prefsStore";

export function ChatBanners({
  configured,
  conn,
  reconnectGaveUp,
  historyGap,
  chat,
  verbosity,
  silentSeconds,
  onReconnectNow,
  onDismissHistoryGap,
}: {
  configured: boolean | null;
  conn: ConnStatus;
  reconnectGaveUp: boolean;
  historyGap: boolean;
  chat: ChatState;
  verbosity: Verbosity;
  silentSeconds: number;
  onReconnectNow: () => void;
  onDismissHistoryGap: () => void;
}) {
  const reconnectBanner =
    conn === "reconnecting"
      ? {
          tone: "warn" as const,
          text: "连接中断，正在自动重连……回合仍在后台运行，完成后自动保存。",
        }
      : conn === "error"
        ? {
            tone: "danger" as const,
            text: "连接失败或已断开——请检查后端服务状态后点击重连。",
          }
        : conn === "closed" && (chat.phase === "running" || reconnectGaveUp)
          ? {
              tone: "danger" as const,
              text: "连接已中断且未能自动恢复——回合仍在服务端继续并会保存到历史；重新打开本会话或点击重连查看进展。",
            }
          : null;

  const showWaitHint = shouldShowWaitHint(chat.phase, silentSeconds);
  if (
    configured !== false &&
    !reconnectBanner &&
    !historyGap &&
    !chat.error &&
    !showWaitHint
  ) {
    return null;
  }

  return (
    <div className="shrink-0 space-y-px">
      {configured === false && (
        <Link
          to="/settings"
          className="block border-b border-accent/20 bg-accent-tint/70 px-5 py-2 text-center text-[13px] font-medium text-accent transition-colors hover:bg-accent-tint"
        >
          尚未配置模型服务——点击前往「设置」填写 API Key →
        </Link>
      )}
      {chat.error && (
        <div className="bg-danger/10 px-5 py-2 text-center text-[13px] text-danger">
          出错：{chat.error}（重新发送即可重试）
          {verbosity === "debug" && chat.errorTrace && (
            <details className="mx-auto mt-1.5 max-w-3xl text-left">
              <summary className="cursor-pointer text-[11px] text-danger/80">
                堆栈详情（调试档）
              </summary>
              <pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap rounded-lg bg-canvas/60 p-2 font-mono text-[11px] leading-4 text-danger/90">
                {chat.errorTrace}
              </pre>
            </details>
          )}
        </div>
      )}
      {historyGap && (
        <div className="flex items-center justify-center gap-3 bg-warn/10 px-5 py-2 text-center text-[13px] text-warn">
          <span>重连后部分历史帧已被丢弃（缓冲区上限），中间一段对话未能恢复。</span>
          <button
            type="button"
            onClick={onDismissHistoryGap}
            className="shrink-0 rounded-lg border border-warn/40 bg-surface px-2 py-0.5 text-[12px] font-medium text-warn transition-colors hover:bg-surface-2"
          >
            知道了
          </button>
        </div>
      )}
      {reconnectBanner && (
        <div
          className={`flex items-center justify-center gap-3 px-5 py-2 text-center text-[13px] ${
            reconnectBanner.tone === "warn"
              ? "bg-warn/10 text-warn"
              : "bg-danger/10 text-danger"
          }`}
        >
          <span>{reconnectBanner.text}</span>
          {reconnectBanner.tone === "danger" && (
            <button
              type="button"
              onClick={onReconnectNow}
              className="shrink-0 rounded-lg border border-danger/40 bg-surface px-2 py-0.5 text-[12px] font-medium text-danger transition-colors hover:bg-surface-2"
            >
              重连
            </button>
          )}
        </div>
      )}
      {showWaitHint && (
        <div className="bg-warn/10 px-5 py-2 text-center text-[13px] text-warn">
          已等待 {silentSeconds} 秒未见模型输出——首次响应慢或网络较慢时会这样；
          若持续停滞，多为网络无法直连模型端点，可到「设置 → 测试连接」验证，
          或点底部「停止」。网络确属偏慢时，可在全局配置文件
          （%APPDATA%\ResearchAssistant\.env）中加 RA_LLM_FIRST_BYTE_TIMEOUT=30
          缩短首字节等待（单位秒）。
        </div>
      )}
    </div>
  );
}
