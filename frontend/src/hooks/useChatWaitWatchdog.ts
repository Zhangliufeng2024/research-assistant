/* 运行期静默看门狗（R9/R13-I）：长时无可见输出时给出等待提示。
 * 从 ChatView 抽出，工程债拆分 2026-08-31；改为单次阈值定时器，避免每秒重渲染 ChatView。 */
import { useEffect, useState } from "react";
import type { ChatState } from "@/lib/types";
import { WAIT_HINT_THRESHOLD_S } from "@/lib/waitHint";

export function useChatWaitWatchdog(chat: ChatState): number {
  const [timedOut, setTimedOut] = useState(false);

  useEffect(() => {
    setTimedOut(false);
    if (chat.phase !== "running") return;
    const timer = window.setTimeout(() => {
      setTimedOut(true);
    }, WAIT_HINT_THRESHOLD_S * 1000);
    return () => window.clearTimeout(timer);
  }, [chat.phase, chat.items, chat.cards, chat.budget]);

  return chat.phase === "running" && timedOut ? WAIT_HINT_THRESHOLD_S : 0;
}
