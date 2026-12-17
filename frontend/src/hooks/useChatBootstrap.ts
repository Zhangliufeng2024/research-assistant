/* 会话区首屏引导：标题、会话列表、设置与工作区信息（从 ChatView 抽出）。 */
import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import {
  buildModelOptions,
  recordConfiguredModels,
  type ModelOption,
} from "@/lib/modelHistory";
import { recordRecentWorkspace } from "@/lib/workspaceHistory";
import type { SettingsData, WorkspaceInfo } from "@/lib/types";
import { useWorkspaceStore } from "@/stores/workspaceStore";

export function useChatBootstrap(
  refreshSessions: () => Promise<void>,
  active = true,
) {
  const [configured, setConfigured] = useState<boolean | null>(null);
  const [wsInfo, setWsInfo] = useState<WorkspaceInfo | null>(null);
  const [currentModel, setCurrentModel] = useState("");
  const [modelOptions, setModelOptions] = useState<ModelOption[]>(() =>
    buildModelOptions(null),
  );

  const refreshSettings = useCallback(() => {
    api
      .get<SettingsData>("/api/settings")
      .then((s) => {
        setConfigured(!!s.configured);
        const primary = typeof s.llm_model === "string" ? s.llm_model.trim() : "";
        const fast = typeof s.ra_fast_model === "string" ? s.ra_fast_model.trim() : "";
        const writing = typeof s.ra_writing_model === "string" ? s.ra_writing_model.trim() : "";
        recordConfiguredModels([primary, fast, writing]);
        setCurrentModel(primary);
        setModelOptions(buildModelOptions(s));
      })
      .catch(() => setConfigured(null));
  }, []);

  useEffect(() => {
    document.title = "研究助手 · 会话";
    refreshSessions().catch(() => {});
    refreshSettings();
    api
      .get<WorkspaceInfo>("/api/workspace")
      .then((info) => {
        setWsInfo(info);
        useWorkspaceStore.getState().setInfo(info);
        if (info?.root && info?.name) {
          recordRecentWorkspace({ root: info.root, name: info.name });
        }
      })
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

  return {
    configured,
    wsInfo,
    setWsInfo,
    currentModel,
    modelOptions,
    refreshSettings,
  };
}
