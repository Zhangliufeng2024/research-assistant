// @vitest-environment jsdom
/* W7 写作入口收敛：任务入口的模板下拉框覆盖全部标准工作流（数量从 STANDARD_WORKFLOW_IDS 派生）；
 * 对话转任务弹窗共用同一模板选择，不再以「执行模式」按钮组/意图卡片作为独立入口。
 */
import type { ComponentProps } from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { IdeaExecuteModal } from "@/components/chat/IdeaExecuteModal";
import {
  STANDARD_WORKFLOW_IDS,
  TaskLaunchSection,
} from "@/components/tasks/TaskLaunchSection";

const ALL_WORKFLOWS = STANDARD_WORKFLOW_IDS;
/** 对话转任务弹窗（IdeaExecuteModal）已与 workspaceStore 同步全部标准工作流（含 pre_submission_check）。 */
const IDEA_MODAL_WORKFLOWS = ALL_WORKFLOWS;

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
    query: "测试主题",
    onQueryChange: vi.fn(),
    multiAgent: true,
    onMultiAgentChange: vi.fn(),
    workflowId: "paper",
    onWorkflowIdChange: vi.fn(),
    workflows: [],
    workflowsLoading: false,
    maxCost: "",
    onMaxCostChange: vi.fn(),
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

describe("任务入口 · 任务模板下拉框", () => {
  it("工作流元数据缺失时仍列出全部标准工作流（含 pre_submission_check）与单代理快跑", () => {
    renderLaunch();
    const select = screen.getByRole("combobox", { name: "任务模板" }) as HTMLSelectElement;
    expect(Array.from(select.options).map((o) => o.value)).toEqual([
      ...ALL_WORKFLOWS,
      "single",
    ]);
    expect(ALL_WORKFLOWS).toContain("pre_submission_check");
    const labels = Array.from(select.options).map((o) => o.textContent ?? "");
    expect(labels).toEqual(
      expect.arrayContaining([
        "论文流水线",
        "工程/职称论文一键快写",
        "深度调研",
        "数据分析",
        "审稿返修",
        "投稿前体检",
        "单代理快跑",
      ]),
    );
    cleanup();
    renderLaunch({ workflowId: "pre_submission_check" });
    expect(
      screen.getByText("对已有 Word 稿件做引文/结构/数值体检"),
    ).toBeTruthy();
  });

  it("选择任意工作流都会启用多代理并更新 workflowId；选择单代理关闭多代理", () => {
    const { props } = renderLaunch({ multiAgent: false, workflowId: "paper" });
    const select = screen.getByRole("combobox", { name: "任务模板" }) as HTMLSelectElement;

    for (const wf of ALL_WORKFLOWS) {
      vi.mocked(props.onWorkflowIdChange).mockClear();
      vi.mocked(props.onMultiAgentChange).mockClear();
      fireEvent.change(select, { target: { value: wf } });
      expect(props.onWorkflowIdChange).toHaveBeenCalledWith(wf);
      expect(props.onMultiAgentChange).toHaveBeenCalledWith(true);
    }

    vi.mocked(props.onMultiAgentChange).mockClear();
    fireEvent.change(select, { target: { value: "single" } });
    expect(props.onMultiAgentChange).toHaveBeenCalledWith(false);
  });

  it("后端只返回部分工作流时仍补齐全部标准模板并保留额外工作流", () => {
    renderLaunch({
      workflows: [
        { id: "quick_zh_paper", title: "工程/职称论文一键快写", description: "", steps: [] },
        { id: "custom_extra", title: "自定义模板", description: "额外能力", steps: [] },
      ],
    });
    const select = screen.getByRole("combobox", { name: "任务模板" }) as HTMLSelectElement;
    const values = Array.from(select.options).map((o) => o.value);
    expect(values).toEqual(expect.arrayContaining([...ALL_WORKFLOWS, "single", "custom_extra"]));
  });
});

describe("对话转任务 · 任务模板下拉框", () => {
  it("IdeaExecuteModal 列出全部模板，并可将所选工作流转为任务", async () => {
    const onLaunch = vi.fn(async () => {});
    const onClose = vi.fn();
    render(
      <IdeaExecuteModal
        open
        sessionId={null}
        draftMessages={[{ role: "user", content: "整理审稿意见并准备返修" }]}
        pendingAttachments={[]}
        taskBusy={false}
        onClose={onClose}
        onLaunch={onLaunch}
      />,
    );

    expect(screen.getByRole("dialog", { name: "转为任务" })).toBeTruthy();
    const select = screen.getByRole("combobox", { name: "任务模板" }) as HTMLSelectElement;
    expect(Array.from(select.options).map((o) => o.value)).toEqual([
      ...IDEA_MODAL_WORKFLOWS,
      "single",
    ]);

    fireEvent.change(select, { target: { value: "rebuttal" } });
    expect(select.value).toBe("rebuttal");
    fireEvent.click(screen.getByRole("button", { name: "转为任务" }));

    await waitFor(() => expect(onLaunch).toHaveBeenCalledOnce());
    expect(onLaunch).toHaveBeenCalledWith(expect.objectContaining({ workflowId: "rebuttal" }));
    expect(onClose).toHaveBeenCalledOnce();
  });
});
