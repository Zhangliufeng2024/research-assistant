/* 工作区与学术体系画像状态（zustand）：/api/workspace 与 /api/workspace/profile。
 *
 * 约定：
 * - refresh() 对网络/旧版后端错误静默回退 null，不弹 toast、不抛异常，以免未 mock
 *   /api/workspace 的现有 DOM 测试受影响；
 * - setProfile() 更新后端画像后同步刷新 taskStore 工作流列表并派发
 *   ra:workspace-profile-changed 事件，供跨页面组件响应。
 */
import { create } from "zustand";
import { api } from "@/lib/api";
import type {
  WorkspaceInfo,
  WorkspaceProfileId,
  WorkspaceProfileMeta,
} from "@/lib/types";
import { useTaskStore } from "@/stores/taskStore";

export const SCI_EN_WORKFLOW_IDS = [
  "paper",
  "research_sprint",
  "data_analysis",
  "rebuttal",
  "pre_submission_check",
] as const;

export const CN_ENG_WORKFLOW_IDS = [
  "quick_zh_paper",
  "paper",
  "data_analysis",
  "rebuttal",
  "research_sprint",
  "pre_submission_check",
] as const;

export const ALL_STANDARD_WORKFLOW_IDS = [
  "paper",
  "quick_zh_paper",
  "research_sprint",
  "data_analysis",
  "rebuttal",
  "pre_submission_check",
] as const;

/** 返回指定工作区体系允许的标准工作流 ID 列表；未设定或未知时回退全量标准工作流。 */
export function getAllowedWorkflowIdsForProfile(
  profile: WorkspaceProfileId | null | undefined,
): readonly string[] {
  if (profile === "sci_en") return SCI_EN_WORKFLOW_IDS;
  if (profile === "cn_eng") return CN_ENG_WORKFLOW_IDS;
  return ALL_STANDARD_WORKFLOW_IDS;
}

/** 判断指定工作流 ID 在当前体系下是否可用；自定义工作流一律放行。 */
export function isWorkflowAllowedForProfile(
  workflowId: string,
  profile: WorkspaceProfileId | null | undefined,
): boolean {
  if (!profile) return true;
  if (!(ALL_STANDARD_WORKFLOW_IDS as readonly string[]).includes(workflowId)) {
    return true;
  }
  return getAllowedWorkflowIdsForProfile(profile).includes(workflowId);
}

interface SetWorkspaceProfileResponse {
  ok: boolean;
  profile: WorkspaceProfileId | null;
  profile_meta?: WorkspaceProfileMeta | null;
}

export interface WorkspaceStore {
  info: WorkspaceInfo | null;
  loading: boolean;
  savingProfile: boolean;
  setInfo(info: WorkspaceInfo | null): void;
  refresh(): Promise<WorkspaceInfo | null>;
  setProfile(profile: WorkspaceProfileId | null): Promise<WorkspaceInfo | null>;
  reset(): void;
}

export const useWorkspaceStore = create<WorkspaceStore>()((set, get) => ({
  info: null,
  loading: false,
  savingProfile: false,

  setInfo: (info) => {
    set({ info });
  },

  refresh: async () => {
    set({ loading: true });
    try {
      const info = await api.get<WorkspaceInfo>("/api/workspace");
      set({ info });
      return info;
    } catch {
      return null;
    } finally {
      set({ loading: false });
    }
  },

  setProfile: async (profile) => {
    set({ savingProfile: true });
    try {
      const res = await api.put<SetWorkspaceProfileResponse>(
        "/api/workspace/profile",
        { profile },
      );
      const cur = get().info;
      let nextInfo: WorkspaceInfo | null;
      if (cur) {
        const nextMeta =
          res.profile_meta !== undefined
            ? res.profile_meta
            : (cur.available_profiles?.find((p) => p.id === res.profile) ?? null);
        nextInfo = {
          ...cur,
          profile: res.profile,
          profile_meta: nextMeta,
        };
        set({ info: nextInfo });
      } else {
        nextInfo = await get().refresh();
      }
      void useTaskStore.getState().refreshWorkflows().catch(() => {});
      if (typeof window !== "undefined") {
        window.dispatchEvent(
          new CustomEvent("ra:workspace-profile-changed", { detail: profile }),
        );
      }
      return nextInfo;
    } finally {
      set({ savingProfile: false });
    }
  },

  reset: () => {
    set({ info: null, loading: false, savingProfile: false });
  },
}));
