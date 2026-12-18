// @vitest-environment jsdom
/* T8：投稿前体检专用入口 + 首屏快捷卡片 + 工作流画像同步。
 * - pre_submission_check 在任务模板弹窗内渲染专用表单，提交走 POST /api/precheck/run
 *   （multipart 上传或工作区路径 JSON），不经过通用 dispatcher 的「开始执行」；
 * - 展示 PreSubmissionReportPanel 报告并支持下载问题清单版 .docx；
 * - 快捷卡片按画像（sci_en / cn_eng / null）展示 3 张并归口任务模板表单；
 * - IdeaExecuteModal / workspaceStore 与后端标准工作流（含 pre_submission_check）同步。
 */
import type { ComponentProps } from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { IdeaExecuteModal } from "@/components/chat/IdeaExecuteModal";
import {
  PreSubmissionCheckPanel,
  type PrecheckRunResponse,
} from "@/components/tasks/PreSubmissionCheckPanel";
import {
  getQuickTemplateCards,
  QuickTemplateCards,
} from "@/components/tasks/QuickTemplateCards";
import { TaskLaunchSection } from "@/components/tasks/TaskLaunchSection";
import { api } from "@/lib/api";
import { emptyChat } from "@/lib/protocolChat";
import { emptyTask } from "@/lib/protocolTask";
import type { WorkspaceInfo, WorkspaceProfileId } from "@/lib/types";
import { useChatStore } from "@/stores/chatStore";
import { useTaskStore } from "@/stores/taskStore";
import { useUiStore } from "@/stores/uiStore";
import { useWorkspaceStore } from "@/stores/workspaceStore";
import { renderWithRouter } from "@/test/domTestUtils";
import { ChatView } from "@/views/ChatView";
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

const SAMPLE_REPORT = {
  schema_version: "precheck-v1",
  kind: "pre_submission_check",
  status: "needs_review",
  status_label: "需人工复核",
  status_reasons: ["存在 1 条豁免引文（未独立核验，不计为通过）"],
  categories: { verified: 8, exempted: 1, unverified: 0, weak: 0, risks: 0 },
  citations: {
    status: "evaluated",
    verification_rate: 0.8,
    exemption_adjusted_rate: 1.0,
    pass_rate_including_uncertain: 1.0,
    total: 10,
    verified: 8,
    exempted_total: 1,
    exempted_entries: [{ key: "zhang2021", year: 2021, source: "cjk_no_doi_unindexed", title: "再生骨料研究" }],
  },
  exempted_notice: "豁免条目未独立核验；豁免不等于通过或已核验。",
  risks: [],
  weak_hints: [],
};

function renderLaunch(overrides: Partial<ComponentProps<typeof TaskLaunchSection>> = {}) {
  const props: ComponentProps<typeof TaskLaunchSection> = {
    composerOpen: true,
    onToggleComposer: vi.fn(),
    listFilter: "",
    onListFilterChange: vi.fn(),
    statusFilter: "all",
    onStatusFilterChange: vi.fn(),
    query: "",
    onQueryChange: vi.fn(),
    multiAgent: true,
    onMultiAgentChange: vi.fn(),
    workflowId: "pre_submission_check",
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

function setupEmptyStores() {
  useUiStore.setState({
    paletteOpen: false,
    sessionDrawerOpen: false,
    inspectorDrawerOpen: false,
    inspectorOpen: false,
    wideLayout: true,
    composerFocusTick: 0,
  });
  useChatStore.setState({
    conn: "idle",
    reconnectGaveUp: false,
    historyGap: false,
    chat: emptyChat(),
    sessions: [],
    sessionsLoading: false,
    pendingAttachments: [],
    attaching: false,
  });
  useTaskStore.setState({
    conn: "idle",
    reconnectGaveUp: false,
    task: emptyTask(),
    lastSeq: 0,
    runs: [],
    runsLoading: false,
    durableTasks: [],
    durableLoading: false,
    workflows: [],
    workflowsLoading: false,
    refreshRuns: vi.fn(async () => {}),
    refreshDurableTasks: vi.fn(async () => {}),
    refreshWorkflows: vi.fn(async () => {}),
  });
}

beforeEach(() => {
  localStorage.clear();
  setupEmptyStores();
  useWorkspaceStore.getState().reset();
});

afterEach(() => {
  cleanup();
  globalThis.fetch = origFetch;
  localStorage.clear();
  useWorkspaceStore.getState().reset();
  vi.restoreAllMocks();
});

describe("投稿前体检专用入口（PreSubmissionCheckPanel）", () => {
  it("上传 .docx 经 multipart 调用 /api/precheck/run，展示报告并下载问题清单版；不触发通用 dispatcher", async () => {
    const uploadSpy = vi.spyOn(api, "upload").mockResolvedValue({
      ok: true,
      run_id: "abc123def456",
      workflow_id: "pre_submission_check",
      output_dir: "writing_outputs/precheck_20261218_abc123",
      report: SAMPLE_REPORT,
      files: { annotated_docx: "writing_outputs/precheck_20261218_abc123/manuscript_问题清单版.docx" },
    } as PrecheckRunResponse as never);
    const downloadSpy = vi.spyOn(api, "download").mockResolvedValue(undefined);
    const onLaunch = vi.fn();

    renderLaunch({ workflowId: "pre_submission_check", query: "", onLaunch });

    expect(screen.getByTestId("precheck-entry-panel")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "开始执行" })).toBeNull();
    expect(screen.queryByLabelText("研究主题 / 执行目标")).toBeNull();

    const docx = new File(["docx"], "manuscript.docx", {
      type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    });
    fireEvent.change(screen.getByLabelText("稿件 .docx 文件"), { target: { files: [docx] } });
    expect(screen.getByText("manuscript.docx")).toBeTruthy();

    fireEvent.click(screen.getByTestId("precheck-submit"));

    await waitFor(() => expect(uploadSpy).toHaveBeenCalledOnce());
    const [url, form, timeout] = uploadSpy.mock.calls[0]!;
    expect(url).toBe("/api/precheck/run");
    expect(timeout).toBe(300_000);
    const fd = form as FormData;
    expect((fd.get("file") as File).name).toBe("manuscript.docx");
    expect(fd.get("export_annotated")).toBe("1");
    expect(onLaunch).not.toHaveBeenCalled();

    expect(await screen.findByTestId("pre-submission-report-panel")).toBeTruthy();
    expect(screen.getByTestId("precheck-status-badge").textContent).toContain("需人工复核");
    expect(screen.getByTestId("precheck-exempted-notice").textContent).toContain("未独立核验");
    expect(screen.getByTestId("precheck-output-dir").textContent).toContain(
      "writing_outputs/precheck_20261218_abc123",
    );

    fireEvent.click(screen.getByTestId("precheck-download-annotated"));
    await waitFor(() =>
      expect(downloadSpy).toHaveBeenCalledWith(
        "/api/precheck/runs/abc123def456/annotated.docx",
        "问题清单版.docx",
      ),
    );
  });

  it("工作区路径模式经 JSON 调用 /api/precheck/run 并展示报告", async () => {
    const postSpy = vi.spyOn(api, "post").mockResolvedValue({
      ok: true,
      run_id: "r1",
      workflow_id: "pre_submission_check",
      output_dir: "writing_outputs/precheck_path",
      report: SAMPLE_REPORT,
      files: { report_md: "writing_outputs/precheck_path/precheck_report.md" },
    } as PrecheckRunResponse as never);

    render(<PreSubmissionCheckPanel />);
    fireEvent.change(screen.getByLabelText("稿件工作区路径"), {
      target: { value: "manuscript.docx" },
    });
    fireEvent.change(screen.getByLabelText(".bib 工作区路径"), {
      target: { value: "refs.bib" },
    });
    fireEvent.change(screen.getByLabelText("数据文件工作区路径"), {
      target: { value: "data/results.csv" },
    });
    fireEvent.change(screen.getByLabelText("期望章节（可选，逗号/顿号分隔）"), {
      target: { value: "引言、方法, 结果" },
    });
    fireEvent.click(screen.getByTestId("precheck-submit"));

    await waitFor(() => expect(postSpy).toHaveBeenCalledOnce());
    expect(postSpy).toHaveBeenCalledWith(
      "/api/precheck/run",
      expect.objectContaining({
        docx_path: "manuscript.docx",
        bib_path: "refs.bib",
        data_path: "data/results.csv",
        expected_sections: ["引言", "方法", "结果"],
        export_annotated: true,
      }),
      300_000,
    );
    expect(await screen.findByTestId("pre-submission-report-panel")).toBeTruthy();
    expect(screen.queryByTestId("precheck-download-annotated")).toBeNull();
  });

  it("缺少稿件时本地校验报错；接口失败展示错误且不渲染报告", async () => {
    const uploadSpy = vi.spyOn(api, "upload");
    render(<PreSubmissionCheckPanel />);

    fireEvent.click(screen.getByTestId("precheck-submit"));
    expect(screen.getByTestId("precheck-error").textContent).toContain(".docx");
    expect(uploadSpy).not.toHaveBeenCalled();

    uploadSpy.mockRejectedValueOnce(new Error("稿件格式无法解析"));
    fireEvent.change(screen.getByLabelText("稿件 .docx 文件"), {
      target: { files: [new File(["x"], "bad.docx")] },
    });
    fireEvent.click(screen.getByTestId("precheck-submit"));
    await waitFor(() =>
      expect(screen.getByTestId("precheck-error").textContent).toContain("稿件格式无法解析"),
    );
    expect(screen.queryByTestId("pre-submission-report-panel")).toBeNull();
  });

  it("支持清除已选文件，且工作区路径模式误选上传 .bib/数据文件时拦截提示", () => {
    const postSpy = vi.spyOn(api, "post");
    render(<PreSubmissionCheckPanel />);

    const docx = new File(["docx"], "draft.docx");
    fireEvent.change(screen.getByLabelText("稿件 .docx 文件"), { target: { files: [docx] } });
    expect((screen.getByLabelText("稿件工作区路径") as HTMLInputElement).disabled).toBe(true);

    fireEvent.click(screen.getByLabelText("清除已选 .docx 稿件"));
    expect((screen.getByLabelText("稿件工作区路径") as HTMLInputElement).disabled).toBe(false);

    fireEvent.change(screen.getByLabelText("稿件工作区路径"), {
      target: { value: "manuscript.docx" },
    });
    fireEvent.change(screen.getByLabelText("参考文献 .bib 文件"), {
      target: { files: [new File(["@article{a}"], "refs.bib")] },
    });
    fireEvent.click(screen.getByTestId("precheck-submit"));
    expect(screen.getByTestId("precheck-error").textContent).toContain("工作区路径");
    expect(postSpy).not.toHaveBeenCalled();

    fireEvent.click(screen.getByLabelText("清除已选 .bib 文件"));
    fireEvent.change(screen.getByLabelText("数据文件"), {
      target: { files: [new File(["a,b\n1,2"], "data.csv")] },
    });
    fireEvent.click(screen.getByTestId("precheck-submit"));
    expect(screen.getByTestId("precheck-error").textContent).toContain("工作区路径");
    expect(postSpy).not.toHaveBeenCalled();
  });
});

describe("首屏快捷卡片（按画像切换与点击行为）", () => {
  it("sci_en / cn_eng / null 各返回 3 张卡片并映射到对应工作流", () => {
    expect(getQuickTemplateCards("sci_en").map((c) => [c.workflowId, c.label])).toEqual([
      ["paper", "生成科研初稿"],
      ["pre_submission_check", "投稿前体检"],
      ["rebuttal", "审稿返修"],
    ]);
    expect(getQuickTemplateCards("cn_eng").map((c) => [c.workflowId, c.label])).toEqual([
      ["quick_zh_paper", "职称论文快写"],
      ["pre_submission_check", "工程稿件体检"],
      ["data_analysis", "数据分析与制图"],
    ]);
    expect(getQuickTemplateCards(null).map((c) => c.workflowId)).toEqual([
      "paper",
      "pre_submission_check",
      "rebuttal",
    ]);

    const onPick = vi.fn();
    const { rerender } = render(<QuickTemplateCards profile="cn_eng" onPick={onPick} />);
    expect(screen.getAllByTestId(/^quick-card-/)).toHaveLength(3);
    fireEvent.click(screen.getByTestId("quick-card-data_analysis"));
    expect(onPick).toHaveBeenCalledWith(expect.objectContaining({ workflowId: "data_analysis" }));

    rerender(<QuickTemplateCards profile="sci_en" onPick={onPick} />);
    expect(screen.getByTestId("quick-card-paper")).toBeTruthy();
    expect(screen.queryByTestId("quick-card-quick_zh_paper")).toBeNull();
  });

  it("TasksView 点击卡片只打开对应任务模板表单并预选模板（含投稿前体检专用表单）", async () => {
    useWorkspaceStore.getState().setInfo(makeWorkspaceInfo("cn_eng"));
    useTaskStore.setState({
      conn: "open",
      task: emptyTask(),
      runs: [],
      durableTasks: [],
      workflows: [],
      refreshRuns: vi.fn(async () => {}),
      refreshDurableTasks: vi.fn(async () => {}),
      refreshWorkflows: vi.fn(async () => {}),
    });
    globalThis.fetch = vi.fn(async () => jsonResp({})) as typeof globalThis.fetch;

    renderWithRouter(<TasksView />);

    const quickCard = await screen.findByTestId("quick-card-quick_zh_paper");
    expect(screen.getByTestId("quick-card-pre_submission_check").textContent).toContain("工程稿件体检");
    fireEvent.click(quickCard);

    const select = (await screen.findByRole("combobox", { name: "任务模板" })) as HTMLSelectElement;
    expect(select.value).toBe("quick_zh_paper");
    expect(screen.getByText("工程师向导（结构化填写）")).toBeTruthy();
    const queryBox = screen.getByPlaceholderText("研究主题 / 执行目标…") as HTMLTextAreaElement;
    expect(queryBox.value).toContain("工程/职称论文一键快写");

    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    fireEvent.click(screen.getByTestId("quick-card-pre_submission_check"));
    const select2 = (await screen.findByRole("combobox", { name: "任务模板" })) as HTMLSelectElement;
    expect(select2.value).toBe("pre_submission_check");
    expect(screen.getByTestId("precheck-entry-panel")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "开始执行" })).toBeNull();
  });

  it("TasksView 支持 ?compose=pre_submission_check 直接打开投稿前体检表单", async () => {
    useWorkspaceStore.getState().setInfo(makeWorkspaceInfo("sci_en"));
    useTaskStore.setState({
      conn: "open",
      task: emptyTask(),
      runs: [],
      durableTasks: [],
      workflows: [],
      refreshRuns: vi.fn(async () => {}),
      refreshDurableTasks: vi.fn(async () => {}),
      refreshWorkflows: vi.fn(async () => {}),
    });
    globalThis.fetch = vi.fn(async () => jsonResp({})) as typeof globalThis.fetch;

    renderWithRouter(<TasksView />, "/runs?compose=pre_submission_check");

    const select = (await screen.findByRole("combobox", { name: "任务模板" })) as HTMLSelectElement;
    expect(select.value).toBe("pre_submission_check");
    expect(screen.getByTestId("precheck-entry-panel")).toBeTruthy();
  });

  it("ChatView 空白新会话展示画像快捷卡片，点击非体检卡片打开预填的转任务表单，点击体检卡片跳转任务页专用表单", async () => {
    useWorkspaceStore.getState().setInfo(makeWorkspaceInfo("sci_en"));
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/settings")) {
        return jsonResp({ configured: true, llm_model: "m1", effective_permission_mode: "auto" });
      }
      if (url.includes("/api/chat/sessions")) return jsonResp([]);
      if (url.includes("/api/workspace/files")) return jsonResp({ entries: [] });
      if (url.includes("/api/workspace")) return jsonResp(makeWorkspaceInfo("sci_en"));
      return jsonResp({});
    }) as typeof fetch;

    function LocationProbe() {
      const loc = useLocation();
      return <div data-testid="location-probe">{loc.pathname + loc.search}</div>;
    }

    render(
      <MemoryRouter initialEntries={["/chat"]}>
        <Routes>
          <Route path="/chat" element={<ChatView />} />
          <Route path="/runs" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>,
    );

    const cards = await screen.findByTestId("quick-template-cards");
    expect(cards.querySelectorAll("[data-testid^='quick-card-']")).toHaveLength(3);
    expect(screen.getByTestId("quick-card-paper")).toBeTruthy();
    expect(screen.getByTestId("quick-card-rebuttal")).toBeTruthy();
    expect(screen.queryByTestId("quick-card-quick_zh_paper")).toBeNull();

    fireEvent.click(screen.getByTestId("quick-card-rebuttal"));
    const dialog = await screen.findByRole("dialog", { name: "转为任务" });
    const select = screen.getByRole("combobox", { name: "任务模板" }) as HTMLSelectElement;
    expect(select.value).toBe("rebuttal");
    expect((screen.getByPlaceholderText("简短概括这次要落地的目标…") as HTMLInputElement).value).toBe(
      "审稿返修",
    );
    expect(
      (screen.getByLabelText("执行方案（可直接编辑）") as HTMLTextAreaElement).value,
    ).toContain("审稿返修");
    fireEvent.click(screen.getByRole("button", { name: "继续聊聊" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "转为任务" })).toBeNull());
    expect(dialog).toBeTruthy();

    fireEvent.click(screen.getByTestId("quick-card-pre_submission_check"));
    expect(await screen.findByTestId("location-probe")).toBeTruthy();
    expect(screen.getByTestId("location-probe").textContent).toBe("/runs?compose=pre_submission_check");
  });

  it("ChatView 在 cn_eng 画像下展示中文工程快捷卡片", async () => {
    useWorkspaceStore.getState().setInfo(makeWorkspaceInfo("cn_eng"));
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/settings")) {
        return jsonResp({ configured: true, llm_model: "m1", effective_permission_mode: "auto" });
      }
      if (url.includes("/api/chat/sessions")) return jsonResp([]);
      if (url.includes("/api/workspace/files")) return jsonResp({ entries: [] });
      if (url.includes("/api/workspace")) return jsonResp(makeWorkspaceInfo("cn_eng"));
      return jsonResp({});
    }) as typeof fetch;

    renderWithRouter(<ChatView />);
    expect(await screen.findByTestId("quick-card-quick_zh_paper")).toBeTruthy();
    expect(screen.getByTestId("quick-card-pre_submission_check").textContent).toContain("工程稿件体检");
    expect(screen.getByTestId("quick-card-data_analysis")).toBeTruthy();
    expect(screen.queryByTestId("quick-card-paper")).toBeNull();

    fireEvent.click(screen.getByTestId("quick-card-quick_zh_paper"));
    const select = (await screen.findByRole("combobox", { name: "任务模板" })) as HTMLSelectElement;
    expect(select.value).toBe("quick_zh_paper");
  });
});

describe("IdeaExecuteModal · pre_submission_check 同步与防误走通用执行器", () => {
  it("模板下拉包含投稿前体检；选中后提示使用专用入口并禁用通用「转为任务」", async () => {
    const onLaunch = vi.fn(async () => {});
    render(
      <IdeaExecuteModal
        open
        sessionId={null}
        workspaceProfile="sci_en"
        draftMessages={[{ role: "user", content: "帮我看看稿件" }]}
        pendingAttachments={[]}
        taskBusy={false}
        onClose={vi.fn()}
        onLaunch={onLaunch}
      />,
    );

    const select = screen.getByRole("combobox", { name: "任务模板" }) as HTMLSelectElement;
    expect(Array.from(select.options).map((o) => o.value)).toEqual([
      "paper",
      "research_sprint",
      "data_analysis",
      "rebuttal",
      "pre_submission_check",
      "single",
    ]);
    expect(Array.from(select.options).some((o) => o.textContent?.includes("投稿前体检"))).toBe(true);

    fireEvent.change(select, { target: { value: "pre_submission_check" } });
    expect(screen.getByTestId("precheck-dedicated-hint")).toBeTruthy();
    const submitBtn = screen.getByRole("button", { name: "请使用专用体检入口" }) as HTMLButtonElement;
    expect(submitBtn.disabled).toBe(true);
    fireEvent.click(submitBtn);
    expect(onLaunch).not.toHaveBeenCalled();
  });
});
