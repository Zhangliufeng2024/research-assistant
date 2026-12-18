// @vitest-environment jsdom
/* quick_zh_paper 工程师向导表单：
 * - 结构化字段（工程名称/概况/核心工艺/目标字数/版式）生成结构化任务描述；
 * - 检测数据拖入/选择后调用 onUploadDataFiles 透传；
 * - 资料库规范勾选与请求失败时的手动填写降级；
 * - TasksView 全链路：向导 + 上传数据 → 开始执行，data_files 与 query 正确透传。
 */
import type { ComponentProps } from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  buildQuickZhPaperBrief,
  DEFAULT_QUICK_ZH_LAYOUT,
  isStandardSourceName,
} from "@/components/tasks/QuickZhPaperWizard";
import { TaskLaunchSection } from "@/components/tasks/TaskLaunchSection";
import { api } from "@/lib/api";
import { emptyTask } from "@/lib/protocolTask";
import { useTaskStore } from "@/stores/taskStore";
import { renderWithRouter } from "@/test/domTestUtils";
import { TasksView } from "@/views/TasksView";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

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
    workflowId: "quick_zh_paper",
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

describe("QuickZhPaperWizard 纯函数", () => {
  it("识别规范名称并生成结构化任务描述", () => {
    expect(isStandardSourceName("GB/T 50001-2017 房屋建筑制图统一标准")).toBe(true);
    expect(isStandardSourceName("JGJ 120-2012 建筑基坑支护技术规程")).toBe(true);
    expect(isStandardSourceName("某篇英文论文.pdf")).toBe(false);

    const text = buildQuickZhPaperBrief({
      projectName: "某斜拉桥主塔工程",
      overview: "主塔高 200m",
      processPoints: "液压爬模施工",
      standards: ["GB/T 50001-2017"],
      dataFiles: ["uploads/监测数据.xlsx"],
      targetWords: "6000",
      layout: DEFAULT_QUICK_ZH_LAYOUT,
    });
    expect(text).toContain("工程名称：某斜拉桥主塔工程");
    expect(text).toContain("项目概况：主塔高 200m");
    expect(text).toContain("核心工艺/技术要点：液压爬模施工");
    expect(text).toContain("参考现行规范：GB/T 50001-2017");
    expect(text).toContain("uploads/监测数据.xlsx");
    expect(text).toContain("目标字数：约 6000 字");
    expect(text).toContain("版式要求：中文 A4 + GB/T 7714-2015");
  });
});

describe("quick_zh_paper 工程师向导表单", () => {
  it("显示默认版式，勾选资料库中已入库规范并忽略非规范条目", async () => {
    vi.spyOn(api, "get").mockResolvedValue([
      { id: "s1", name: "GB/T 50001-2017 房屋建筑制图统一标准" },
      { id: "s2", name: "JGJ 120-2012 建筑基坑支护技术规程" },
      { id: "s3", name: "某篇普通论文.pdf" },
    ] as never);

    renderLaunch();
    expect(await screen.findByText("GB/T 50001-2017 房屋建筑制图统一标准")).toBeTruthy();
    expect(screen.getByText("JGJ 120-2012 建筑基坑支护技术规程")).toBeTruthy();
    expect(screen.queryByText("某篇普通论文.pdf")).toBeNull();

    const layout = screen.getByLabelText("版式") as HTMLSelectElement;
    expect(layout.value).toBe("中文 A4 + GB/T 7714-2015");

    fireEvent.click(screen.getByRole("checkbox", { name: /GB\/T 50001-2017/ }));
    expect(screen.getByRole("button", { name: "移除规范 GB/T 50001-2017 房屋建筑制图统一标准" })).toBeTruthy();
  });

  it("填写表单、拖入检测数据并提交后生成结构化任务描述", async () => {
    vi.spyOn(api, "get").mockResolvedValue([
      { id: "s1", name: "GB/T 50001-2017 房屋建筑制图统一标准" },
    ] as never);

    const onQueryChange = vi.fn();
    const onUploadDataFiles = vi.fn();
    renderLaunch({
      onQueryChange,
      onUploadDataFiles,
      dataFiles: ["uploads/既有监测数据.xlsx"],
    });

    fireEvent.change(screen.getByLabelText("工程名称"), {
      target: { value: "某跨江斜拉桥主塔工程" },
    });
    fireEvent.change(screen.getByLabelText("项目概况"), {
      target: { value: "主塔高 200m，采用液压爬模施工" },
    });
    fireEvent.change(screen.getByLabelText("核心工艺 / 技术要点"), {
      target: { value: "爬模爬升同步控制与线形监测" },
    });
    fireEvent.change(screen.getByLabelText("目标字数"), { target: { value: "6000" } });

    const checkbox = (await screen.findByRole("checkbox", {
      name: /GB\/T 50001-2017/,
    })) as HTMLInputElement;
    fireEvent.click(checkbox);

    // 拖入检测数据（.xlsx/.csv/.tsv）
    const dropZone = screen.getByRole("region", { name: "检测数据拖拽区" });
    const dropped = new File(["a,b\n1,2"], "应变监测.csv", { type: "text/csv" });
    fireEvent.drop(dropZone, { dataTransfer: { files: [dropped] } });
    expect(onUploadDataFiles).toHaveBeenCalledWith([dropped]);

    // 通过文件选择器上传（忽略非数据文件）
    const input = screen.getByLabelText("选择检测数据文件") as HTMLInputElement;
    expect(input.accept).toContain(".xlsx");
    expect(input.accept).toContain(".csv");
    expect(input.accept).toContain(".tsv");
    const csvFile = new File(["x"], "挠度.xlsx");
    const ignored = new File(["x"], "说明.pdf");
    fireEvent.change(input, { target: { files: [csvFile, ignored] } });
    expect(onUploadDataFiles).toHaveBeenLastCalledWith([csvFile]);

    fireEvent.click(screen.getByRole("button", { name: "生成结构化任务描述" }));
    expect(onQueryChange).toHaveBeenCalledOnce();
    const text = onQueryChange.mock.calls[0]![0] as string;
    expect(text).toContain("工程名称：某跨江斜拉桥主塔工程");
    expect(text).toContain("项目概况：主塔高 200m，采用液压爬模施工");
    expect(text).toContain("核心工艺/技术要点：爬模爬升同步控制与线形监测");
    expect(text).toContain("GB/T 50001-2017 房屋建筑制图统一标准");
    expect(text).toContain("uploads/既有监测数据.xlsx");
    expect(text).toContain("目标字数：约 6000 字");
    expect(text).toContain("版式要求：中文 A4 + GB/T 7714-2015");
    expect(screen.getByTestId("qzw-applied")).toBeTruthy();
  });

  it("资料库请求失败时优雅降级为手动填写规范", async () => {
    vi.spyOn(api, "get").mockRejectedValue(new Error("offline"));
    const onQueryChange = vi.fn();
    renderLaunch({ onQueryChange });

    expect(await screen.findByTestId("qzw-sources-fallback")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("工程名称"), { target: { value: "基坑支护工程" } });
    fireEvent.change(screen.getByLabelText("手动填写规范名称"), {
      target: { value: "JGJ 120-2012" },
    });
    fireEvent.click(screen.getByRole("button", { name: "添加规范" }));
    fireEvent.click(screen.getByRole("button", { name: "生成结构化任务描述" }));
    expect(onQueryChange).toHaveBeenCalledWith(expect.stringContaining("参考现行规范：JGJ 120-2012"));
  });

  it("保留原有自由输入启动方式（向导不是必填项）", () => {
    vi.spyOn(api, "get").mockResolvedValue([] as never);
    const onLaunch = vi.fn();
    renderLaunch({ query: "自由输入的主题", onLaunch });
    const launchBtn = screen.getByRole("button", { name: "开始执行" }) as HTMLButtonElement;
    expect(launchBtn.disabled).toBe(false);
    fireEvent.click(launchBtn);
    expect(onLaunch).toHaveBeenCalledOnce();
  });
});

describe("TasksView · quick_zh_paper 向导全链路", () => {
  it("仅填表单 + 上传数据即可启动，data_files 与结构化描述正确透传", async () => {
    const start = vi.fn(async (_opts: unknown) => "ok" as const);
    useTaskStore.setState({
      conn: "open",
      reconnectGaveUp: false,
      task: emptyTask(),
      runs: [],
      runsLoading: false,
      durableTasks: [],
      workflows: [],
      workflowsLoading: false,
      refreshRuns: vi.fn(async () => {}),
      refreshDurableTasks: vi.fn(async () => {}),
      refreshWorkflows: vi.fn(async () => {}),
      start,
      resume: vi.fn(async () => "ok" as const),
      respondApproval: vi.fn(),
      steer: vi.fn(),
      stop: vi.fn(async () => {}),
      observe: vi.fn(async () => "ok" as const),
      restart: vi.fn(async () => "ok" as const),
      reconnectNow: vi.fn(),
    });
    vi.spyOn(api, "get").mockImplementation(async (url: string) => {
      if (url === "/api/sources") {
        return [{ id: "s1", name: "GB/T 50001-2017 房屋建筑制图统一标准" }] as never;
      }
      if (url.includes("/api/runs/")) return { total: 0, events: [] } as never;
      return [] as never;
    });
    const uploadSpy = vi.spyOn(api, "upload").mockResolvedValue({
      ok: true,
      sources: [{ path: "uploads/应变监测.csv", name: "应变监测.csv" }],
    } as never);

    renderWithRouter(<TasksView />, "/runs");

    fireEvent.click(screen.getAllByRole("button", { name: "+ 新建任务" })[0]!);
    const select = (await screen.findByRole("combobox", { name: "任务模板" })) as HTMLSelectElement;
    fireEvent.change(select, { target: { value: "quick_zh_paper" } });

    fireEvent.change(screen.getByLabelText("工程名称"), {
      target: { value: "某跨江斜拉桥主塔工程" },
    });
    fireEvent.change(screen.getByLabelText("项目概况"), {
      target: { value: "主塔高 200m" },
    });
    fireEvent.change(screen.getByLabelText("核心工艺 / 技术要点"), {
      target: { value: "液压爬模施工" },
    });
    const checkbox = (await screen.findByRole("checkbox", {
      name: /GB\/T 50001-2017/,
    })) as HTMLInputElement;
    fireEvent.click(checkbox);

    const dataInput = screen.getByLabelText("选择检测数据文件") as HTMLInputElement;
    const csvFile = new File(["a,b\n1,2"], "应变监测.csv", { type: "text/csv" });
    fireEvent.change(dataInput, { target: { files: [csvFile] } });
    expect(uploadSpy).toHaveBeenCalledOnce();
    expect((await screen.findAllByText("uploads/应变监测.csv")).length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole("button", { name: "生成结构化任务描述" }));
    fireEvent.click(screen.getByRole("button", { name: "开始执行" }));

    await waitFor(() => expect(start).toHaveBeenCalledOnce());
    const payload = start.mock.calls[0]![0] as {
      query: string;
      workflowId: string;
      multiAgent: boolean;
      dataFiles?: string[];
    };
    expect(payload.workflowId).toBe("quick_zh_paper");
    expect(payload.multiAgent).toBe(true);
    expect(payload.dataFiles).toEqual(["uploads/应变监测.csv"]);
    expect(payload.query).toContain("工程名称：某跨江斜拉桥主塔工程");
    expect(payload.query).toContain("核心工艺/技术要点：液压爬模施工");
    expect(payload.query).toContain("GB/T 50001-2017 房屋建筑制图统一标准");
    expect(payload.query).toContain("uploads/应变监测.csv");
  });
});
