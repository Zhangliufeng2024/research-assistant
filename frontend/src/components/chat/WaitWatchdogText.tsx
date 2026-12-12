/* 孤立的 1 秒等待计时叶子组件：把每秒 tick 限制在叶子节点内部，避免宿主视图每秒重渲染。 */
import { useEffect, useState } from "react";
import { WAIT_HINT_THRESHOLD_S } from "@/lib/waitHint";

export function WaitWatchdogText({
  active,
  initialSeconds = WAIT_HINT_THRESHOLD_S,
}: {
  active: boolean;
  initialSeconds?: number;
}) {
  const [seconds, setSeconds] = useState(initialSeconds);

  useEffect(() => {
    setSeconds(initialSeconds);
    if (!active) return;
    const timer = window.setInterval(() => {
      setSeconds((s) => s + 1);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [active, initialSeconds]);

  if (!active) return null;
  return <span>已等待 {seconds} 秒未见模型输出</span>;
}
