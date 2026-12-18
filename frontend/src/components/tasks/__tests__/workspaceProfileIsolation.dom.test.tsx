// @vitest-environment jsdom
/* Wave 2 双体系工作区画像隔离测试（sci_en vs cn_eng vs null）：
 * - TaskLaunchSection：工作流模板过滤/排序、paper SCI 提示语、sci_en 下 paper 附件区开启；
 * - TasksView：体系切换时自动重置不兼容 workflowId；
 * - IdeaExecuteModal：模板过滤/排序、中文工程本地兜底回落、/brief 越权工作流清洗；
 * - SourcesView：依据体系画像渲染中文工程与国际 SCI 资料库引导横幅。
 */
import type { ComponentProps } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { IdeaExecuteModal } from "@/components/chat/IdeaExecuteModal";
import { TaskLaunchSection } from "@/components/tasks/TaskLaunchSection";
import { emptyTask } from "@/lib/protocolTask";
import type { WorkspaceInfo, WorkspaceProfileId } from "@/lib/types";
import { useTaskStore } from "@/stores/taskStore";
import { useWorkspaceStore } from "@/stores/workspaceStore";
import { renderWithRouter } from "@/test/domTestUtils";
import { SourcesView } from "@/views/SourcesView";
import { TasksView } from "@/views/TasksView";

const origFetch = globalThis.fetch;

function jsonResp(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers({ "content-type": "application/json" }),
    json: async () => body,
    text: async () => JSON.stringify(body),
  } as unknown as Response;
}

function makeWorkspaceInfo(profile: WorkspaceProfileId | null): WorkspaceInfo {
  return {
    root: "D:/ws",
    name: "ws",
    output_folder: null,
    has_git: false,
    profile,
  };
}

function renderLaunch(overrides: Partial<ComponentProps<typeof TaskLaunchSection>> = {}) {
  const props: ComponentProps<typeof TaskLaunchSection> = {
    composerOpen: true,
    onToggleComposer: vi.fn(),
    listFilter: "",
    onListFilterChange: vi.fn(),
    statusFilter: "all",
    onStatusFilterChange: vi.fn(),
    query: "测试研究任务",
    onQueryChange: vi.fn(),
    multiAgent: true,
    onMultiAgentChange: vi.fn(),
    workflowId: "paper",
    onWorkflowIdChange: vi.fn(),
    workflows: [],
    workflowsLoading: false,
    maxCost: "",
    onMaxCostChange: vi.fn(),
    dataFiles: [],
    onAddDataFile: vi.fn(),
    onRemoveDataFile: vi.fn(),
    onUploadDataFiles: vi.fn(),
    running: false,
    notice: "",
    onLaunch: vi.fn(),
    runs: [],
    runsLoading: false,
    durableTasks: [],
    bgRunning: [],
    recoverable: [],
    filteredRuns: [],
    effectiveTaskId: null,
    effectiveRunName: null,
    gateCtx: { boundTaskId: null, localRunning: false, channelBusy: false },
    onSelectDurableTask: vi.fn(),
    onSelectRun: vi.fn(),
    onObserveTask: vi.fn(),
    onRestartTask: vi.fn(),
    ...overrides,
  };
  return { props, ...render(<TaskLaunchSection {...props} />) };
}

beforeEach(() => {
  localStorage.clear();
  useWorkspaceStore.getState().reset();
});

afterEach(() => {
  cleanup();
  globalThis.fetch = origFetch;
  localStorage.clear();
  useWorkspaceStore.getState().reset();
  vi.restoreAllMocks();
});

describe("TaskLaunchSection · 双体系工作流隔离", () => {
  it("sci_en 下隐藏 quick_zh_paper，更新 paper 提示并允许 paper 上传数据附件", () => {
    renderLaunch({ workspaceProfile: "sci_en", workflowId: "paper" });
    const select = screen.getByRole("combobox", { name: "任务模板" }) as HTMLSelectElement;
    const values = Array.from(select.options).map((o) => o.value);

    expect(values).toEqual([
      "paper",
      "research_sprint",
      "data_analysis",
      "rebuttal",
      "pre_submission_check",
      "single",
    ]);
    expect(values).not.toContain("quick_zh_paper");
    expect(
      screen.getByText("SCI / 英文期刊初稿 · 多阶段并行检索制图与严谨引文门禁"),
    ).toBeTruthy();
    expect(screen.getByLabelText("附件文件路径")).toBeTruthy();
    expect(screen.getByRole("button", { name: "上传文件" })).toBeTruthy();
  });

  it("cn_eng 下将 quick_zh_paper 排在首位", () => {
    renderLaunch({ workspaceProfile: "cn_eng", workflowId: "quick_zh_paper" });
    const select = screen.getByRole("combobox", { name: "任务模板" }) as HTMLSelectElement;
    const values = Array.from(select.options).map((o) => o.value);

    expect(values).toEqual([
      "quick_zh_paper",
      "paper",
      "data_analysis",
      "rebuttal",
      "research_sprint",
      "pre_submission_check",
      "single",
    ]);
  });

  it("profile 为 null 时保持向后兼容的全部标准工作流 + single", () => {
    renderLaunch({ workspaceProfile: null, workflowId: "paper" });
    const select = screen.getByRole("combobox", { name: "任务模板" }) as HTMLSelectElement;
    const values = Array.from(select.options).map((o) => o.value);

    expect(values).toEqual([
      "paper",
      "quick_zh_paper",
      "research_sprint",
      "data_analysis",
      "rebuttal",
      "pre_submission_check",
      "single",
    ]);
    // paper 模板在所有画像下都支持挂载附件（csv/xlsx/docx/pdf 等经 data_files 透传）
    expect(screen.getByLabelText("附件文件路径")).toBeTruthy();
    expect(screen.getByRole("button", { name: "上传文件" })).toBeTruthy();
    const uploadInput = screen.getByLabelText("上传任务附件") as HTMLInputElement;
    expect(uploadInput.accept).toContain(".csv");
    expect(uploadInput.accept).toContain(".xlsx");
    expect(uploadInput.accept).toContain(".docx");
    expect(uploadInput.accept).toContain(".pdf");
  });
});

describe("TasksView · 体系切换事件响应", () => {
  it("从 cn_eng 切换到 sci_en 时刷新工作流并将 quick_zh_paper 重置为 paper", async () => {
    const refreshWorkflows = vi.fn(async () => {});
    useWorkspaceStore.getState().setInfo(makeWorkspaceInfo("cn_eng"));
    useTaskStore.setState({
      conn: "open",
      task: emptyTask(),
      runs: [],
      durableTasks: [],
      workflows: [],
      refreshRuns: vi.fn(async () => {}),
      refreshDurableTasks: vi.fn(async () => {}),
      refreshWorkflows,
    });
    globalThis.fetch = vi.fn(async () => jsonResp({})) as typeof globalThis.fetch;

    renderWithRouter(<TasksView />);

    // 先打开弹窗并切到 quick_zh_paper
    fireEvent.click(screen.getAllByRole("button", { name: "+ 新建任务" })[0]!);
    const select = (await screen.findByRole("combobox", { name: "任务模板" })) as HTMLSelectElement;
    expect(Array.from(select.options)[0]?.value).toBe("quick_zh_paper");
    fireEvent.change(select, { target: { value: "quick_zh_paper" } });
    expect(select.value).toBe("quick_zh_paper");

    // 模拟切换工作区体系为 sci_en 并派发全局事件
    act(() => {
      useWorkspaceStore.getState().setInfo(makeWorkspaceInfo("sci_en"));
      window.dispatchEvent(new CustomEvent("ra:workspace-profile-changed", { detail: "sci_en" }));
    });

    await waitFor(() => {
      const updated = screen.getByRole("combobox", { name: "任务模板" }) as HTMLSelectElement;
      expect(Array.from(updated.options).map((o) => o.value)).not.toContain("quick_zh_paper");
      expect(updated.value).toBe("paper");
    });
    expect(refreshWorkflows).toHaveBeenCalled();
  });
});

describe("IdeaExecuteModal · 双体系模板过滤与简报回落", () => {
  it("sci_en 下隐藏 quick_zh_paper，中文工程文本本地兜底回落至 paper 且清洗 /brief 返回的 quick_zh_paper", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/brief")) {
        return jsonResp({
          ok: true,
          title: "桥梁施工方案论文",
          goal: "生成研究手稿",
          workflow_id: "quick_zh_paper",
          reason: "工程论文",
          attachments: [],
          used_llm: true,
        });
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    const onLaunch = vi.fn(async () => {});
    render(
      <IdeaExecuteModal
        open
        sessionId="s-sci-sanitize"
        workspaceProfile="sci_en"
        draftMessages={[
          { role: "user", content: "基于某斜拉桥施工方案和工程概况，快写一篇工程职称论文" },
        ]}
        pendingAttachments={[]}
        taskBusy={false}
        onClose={vi.fn()}
        onLaunch={onLaunch}
      />,
    );

    const select = screen.getByRole("combobox", { name: "任务模板" }) as HTMLSelectElement;
    const values = Array.from(select.options).map((o) => o.value);
    expect(values).toEqual([
      "paper",
      "research_sprint",
      "data_analysis",
      "rebuttal",
      "pre_submission_check",
      "single",
    ]);
    expect(values).not.toContain("quick_zh_paper");
    // 初始本地兜底 + /brief 返回 quick_zh_paper 清洗后均应落在 paper
    await waitFor(() => {
      expect(screen.getByTestId("brief-source-badge").textContent).toBe("AI 智能提炼");
    });
    expect(select.value).toBe("paper");

    screen.getByRole("button", { name: "转为任务" }).click();
    await waitFor(() => expect(onLaunch).toHaveBeenCalledOnce());
    expect(onLaunch).toHaveBeenCalledWith(expect.objectContaining({ workflowId: "paper" }));
  });

  it("sci_en 无 sessionId 离线兜底时中文工程文本映射为 paper", () => {
    render(
      <IdeaExecuteModal
        open
        sessionId={null}
        workspaceProfile="sci_en"
        draftMessages={[{ role: "user", content: "写一篇建筑工程施工方案职称论文" }]}
        pendingAttachments={[]}
        taskBusy={false}
        onClose={vi.fn()}
        onLaunch={vi.fn(async () => {})}
      />,
    );

    const select = screen.getByRole("combobox", { name: "任务模板" }) as HTMLSelectElement;
    expect(select.value).toBe("paper");
  });

  it("cn_eng 下将 quick_zh_paper 排在首位且允许选择", () => {
    render(
      <IdeaExecuteModal
        open
        sessionId={null}
        workspaceProfile="cn_eng"
        draftMessages={[{ role: "user", content: "写一篇施工方案职称论文" }]}
        pendingAttachments={[]}
        taskBusy={false}
        onClose={vi.fn()}
        onLaunch={vi.fn(async () => {})}
      />,
    );

    const select = screen.getByRole("combobox", { name: "任务模板" }) as HTMLSelectElement;
    expect(Array.from(select.options).map((o) => o.value)).toEqual([
      "quick_zh_paper",
      "paper",
      "data_analysis",
      "rebuttal",
      "research_sprint",
      "pre_submission_check",
      "single",
    ]);
    expect(select.value).toBe("quick_zh_paper");
  });
});

describe("SourcesView · 双体系资料库引导横幅", () => {
  it("cn_eng 下展示中文工程与学术资料库引导", async () => {
    useWorkspaceStore.getState().setInfo(makeWorkspaceInfo("cn_eng"));
    globalThis.fetch = vi.fn(async () => jsonResp([])) as typeof globalThis.fetch;

    renderWithRouter(<SourcesView />);
    const banner = await screen.findByTestId("sources-profile-guide");
    expect(within(banner).getByText("中文工程与学术资料库")).toBeTruthy();
    expect(banner.textContent).toContain("verified_local_source");
  });

  it("sci_en 下展示国际学术文献库（SCI）引导", async () => {
    useWorkspaceStore.getState().setInfo(makeWorkspaceInfo("sci_en"));
    globalThis.fetch = vi.fn(async () => jsonResp([])) as typeof globalThis.fetch;

    renderWithRouter(<SourcesView />);
    const banner = await screen.findByTestId("sources-profile-guide");
    expect(within(banner).getByText("国际学术文献库（SCI）")).toBeTruthy();
    expect(banner.textContent).toContain("DOI / arXiv / PMID");
    expect(banner.textContent).toContain("Zotero");
  });
});
