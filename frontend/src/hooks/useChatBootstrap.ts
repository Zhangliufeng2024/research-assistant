/* 会话区首屏引导：标题、会话列表、设置与工作区信息（从 ChatView 抽出）。 */
import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { SettingsData, WorkspaceInfo } from "@/lib/types";

export function useChatBootstrap(
  refreshSessions: () => Promise<void>,
  active = true,
) {
  const [configured, setConfigured] = useState<boolean | null>(null);
  const [wsInfo, setWsInfo] = useState<WorkspaceInfo | null>(null);
  const refreshSettings = useCallback(() => {
    api
      .get<SettingsData>("/api/settings")
      .then((s) => setConfigured(!!s.configured))
      .catch(() => setConfigured(null));
  }, []);

  useEffect(() => {
    document.title = "研究助手 · 会话";
    refreshSessions().catch(() => {});
    refreshSettings();
    api
      .get<WorkspaceInfo>("/api/workspace")
      .then(setWsInfo)
      .catch(() => {});
  }, [refreshSessions, refreshSettings]);

  useEffect(() => {
    if (active) refreshSettings();
  }, [active, refreshSettings]);

  useEffect(() => {
    const onUpdated = () => refreshSettings();
    window.addEventListener("ra:settings-updated", onUpdated);
    return () => window.removeEventListener("ra:settings-updated", onUpdated);
  }, [refreshSettings]);

  return { configured, wsInfo, setWsInfo };
}
