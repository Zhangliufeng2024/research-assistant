// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { WorkspaceInfo, WorkspaceProfileMeta } from "@/lib/types";

const h = vi.hoisted(() => ({
  get: vi.fn(),
  put: vi.fn(),
  refreshWorkflows: vi.fn(),
}));

vi.mock("@/lib/api", () => ({
  api: {
    get: h.get,
    put: h.put,
  },
}));

vi.mock("@/stores/taskStore", () => ({
  useTaskStore: {
    getState: () => ({
      refreshWorkflows: h.refreshWorkflows,
    }),
  },
}));

import {
  ALL_STANDARD_WORKFLOW_IDS,
  CN_ENG_WORKFLOW_IDS,
  SCI_EN_WORKFLOW_IDS,
  getAllowedWorkflowIdsForProfile,
  isWorkflowAllowedForProfile,
  useWorkspaceStore,
} from "@/stores/workspaceStore";

const SCI_EN_META: WorkspaceProfileMeta = {
  id: "sci_en",
  label: "International English Science",
  short_label: "SCI-EN",
  tagline: "English academic writing & international citations",
  default_language: "en",
  default_csl_style: "apa",
  allowed_workflows: [...SCI_EN_WORKFLOW_IDS],
  excluded_skills: [],
  citation_max_exemption_ratio: 0.1,
  citation_max_non_doi_carrier_ratio: 0.2,
  source_priority: "international",
};

const CN_ENG_META: WorkspaceProfileMeta = {
  id: "cn_eng",
  label: "Chinese Engineering",
  short_label: "CN-ENG",
  tagline: "Chinese engineering writing & GB/T 7714",
  default_language: "zh",
  default_csl_style: "china-national-standard-gb-t-7714-2015-numeric",
  allowed_workflows: [...CN_ENG_WORKFLOW_IDS],
  excluded_skills: [],
  citation_max_exemption_ratio: 0.2,
  citation_max_non_doi_carrier_ratio: 0.4,
  source_priority: "local_cn",
};

function makeWorkspaceInfo(overrides: Partial<WorkspaceInfo> = {}): WorkspaceInfo {
  return {
    root: "/tmp/workspace",
    name: "workspace",
    output_folder: "/tmp/workspace/output",
    has_git: true,
    profile: null,
    profile_meta: null,
    available_profiles: [SCI_EN_META, CN_ENG_META],
    ...overrides,
  };
}

describe("workspaceStore", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    h.refreshWorkflows.mockResolvedValue(undefined);
    useWorkspaceStore.getState().reset();
  });

  afterEach(() => {
    useWorkspaceStore.getState().reset();
  });

  describe("workflow profile helpers", () => {
    it("getAllowedWorkflowIdsForProfile returns expected lists for sci_en, cn_eng, null, and undefined", () => {
      expect(getAllowedWorkflowIdsForProfile("sci_en")).toEqual(SCI_EN_WORKFLOW_IDS);
      expect(getAllowedWorkflowIdsForProfile("sci_en")).not.toContain("quick_zh_paper");

      expect(getAllowedWorkflowIdsForProfile("cn_eng")).toEqual(CN_ENG_WORKFLOW_IDS);
      expect(getAllowedWorkflowIdsForProfile("cn_eng")).toContain("quick_zh_paper");

      expect(getAllowedWorkflowIdsForProfile(null)).toEqual(ALL_STANDARD_WORKFLOW_IDS);
      expect(getAllowedWorkflowIdsForProfile(undefined)).toEqual(ALL_STANDARD_WORKFLOW_IDS);

      // pre_submission_check 已与后端 profiles.py 同步：两个画像与全量标准工作流均包含
      expect(SCI_EN_WORKFLOW_IDS).toContain("pre_submission_check");
      expect(CN_ENG_WORKFLOW_IDS).toContain("pre_submission_check");
      expect(ALL_STANDARD_WORKFLOW_IDS).toContain("pre_submission_check");
      expect(isWorkflowAllowedForProfile("pre_submission_check", "sci_en")).toBe(true);
      expect(isWorkflowAllowedForProfile("pre_submission_check", "cn_eng")).toBe(true);
      expect(isWorkflowAllowedForProfile("pre_submission_check", null)).toBe(true);
    });

    it("isWorkflowAllowedForProfile filters standard workflows by profile and preserves custom workflows", () => {
      expect(isWorkflowAllowedForProfile("paper", "sci_en")).toBe(true);
      expect(isWorkflowAllowedForProfile("quick_zh_paper", "sci_en")).toBe(false);
      expect(isWorkflowAllowedForProfile("quick_zh_paper", "cn_eng")).toBe(true);

      expect(isWorkflowAllowedForProfile("quick_zh_paper", null)).toBe(true);
      expect(isWorkflowAllowedForProfile("quick_zh_paper", undefined)).toBe(true);

      // Custom workflow IDs are always allowed regardless of profile
      expect(isWorkflowAllowedForProfile("my_custom_pipeline", "sci_en")).toBe(true);
      expect(isWorkflowAllowedForProfile("my_custom_pipeline", "cn_eng")).toBe(true);
      expect(isWorkflowAllowedForProfile("my_custom_pipeline", null)).toBe(true);
    });
  });

  describe("refresh()", () => {
    it("fetches /api/workspace and updates info on success", async () => {
      const payload = makeWorkspaceInfo({ profile: "cn_eng", profile_meta: CN_ENG_META });
      h.get.mockResolvedValueOnce(payload);

      const res = await useWorkspaceStore.getState().refresh();

      expect(h.get).toHaveBeenCalledWith("/api/workspace");
      expect(res).toEqual(payload);
      expect(useWorkspaceStore.getState().info).toEqual(payload);
      expect(useWorkspaceStore.getState().loading).toBe(false);
    });

    it("silently catches errors and returns null without throwing", async () => {
      h.get.mockRejectedValueOnce(new Error("network down"));

      const res = await useWorkspaceStore.getState().refresh();

      expect(res).toBeNull();
      expect(useWorkspaceStore.getState().info).toBeNull();
      expect(useWorkspaceStore.getState().loading).toBe(false);
    });
  });

  describe("setProfile()", () => {
    it("calls PUT /api/workspace/profile, updates info.profile, refreshes workflows, and dispatches event", async () => {
      useWorkspaceStore.getState().setInfo(makeWorkspaceInfo());
      h.put.mockResolvedValueOnce({
        ok: true,
        profile: "sci_en",
        profile_meta: SCI_EN_META,
      });

      const events: Array<CustomEvent<unknown>> = [];
      const listener = (e: Event) => {
        events.push(e as CustomEvent<unknown>);
      };
      window.addEventListener("ra:workspace-profile-changed", listener);

      try {
        const updated = await useWorkspaceStore.getState().setProfile("sci_en");

        expect(h.put).toHaveBeenCalledWith("/api/workspace/profile", { profile: "sci_en" });
        expect(updated?.profile).toBe("sci_en");
        expect(updated?.profile_meta).toEqual(SCI_EN_META);
        expect(useWorkspaceStore.getState().info?.profile).toBe("sci_en");
        expect(useWorkspaceStore.getState().info?.profile_meta).toEqual(SCI_EN_META);
        expect(useWorkspaceStore.getState().savingProfile).toBe(false);
        expect(h.refreshWorkflows).toHaveBeenCalledTimes(1);
        expect(events).toHaveLength(1);
        expect(events[0]?.detail).toBe("sci_en");
      } finally {
        window.removeEventListener("ra:workspace-profile-changed", listener);
      }
    });

    it("refreshes /api/workspace if info was null before setProfile()", async () => {
      const refreshed = makeWorkspaceInfo({ profile: "sci_en", profile_meta: SCI_EN_META });
      h.put.mockResolvedValueOnce({
        ok: true,
        profile: "sci_en",
        profile_meta: SCI_EN_META,
      });
      h.get.mockResolvedValueOnce(refreshed);

      const updated = await useWorkspaceStore.getState().setProfile("sci_en");

      expect(h.get).toHaveBeenCalledWith("/api/workspace");
      expect(updated).toEqual(refreshed);
      expect(useWorkspaceStore.getState().info).toEqual(refreshed);
      expect(useWorkspaceStore.getState().savingProfile).toBe(false);
    });

    it("resets savingProfile in finally when PUT fails", async () => {
      useWorkspaceStore.getState().setInfo(makeWorkspaceInfo());
      h.put.mockRejectedValueOnce(new Error("put failed"));

      await expect(useWorkspaceStore.getState().setProfile("cn_eng")).rejects.toThrow("put failed");
      expect(useWorkspaceStore.getState().savingProfile).toBe(false);
    });
  });

  describe("reset()", () => {
    it("resets info, loading, and savingProfile to initial values", () => {
      useWorkspaceStore.setState({
        info: makeWorkspaceInfo({ profile: "sci_en", profile_meta: SCI_EN_META }),
        loading: true,
        savingProfile: true,
      });

      useWorkspaceStore.getState().reset();

      const state = useWorkspaceStore.getState();
      expect(state.info).toBeNull();
      expect(state.loading).toBe(false);
      expect(state.savingProfile).toBe(false);
    });
  });
});
