// @vitest-environment jsdom
/* Phase 5：StageStepper（5 阶段交互步进器 + 可展开章节/图表芯片）与 StageRerunModal 测试。 */
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { StageRerunModal } from "@/components/tasks/StageRerunModal";
import { StageStepper } from "@/components/tasks/StageStepper";
import { derivePipelineStages } from "@/lib/protocolTask";
import type { StageNodeInfo } from "@/lib/types";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const SAMPLE_STAGES: StageNodeInfo[] = [
  { key: "plan", label: "规划", description: "plan", status: "done", elapsedSeconds: 3.2, tokens: 1200 },
  {
    key: "research_figures",
    label: "调研与制图",
    description: "rf",
    status: "done",
    elapsedSeconds: 45.0,
    tokens: 18500,
    subTargets: [
      { target: "research_引言", kind: "section", label: "引言", status: "done", elapsedSeconds: 12.1 },
      { target: "figure_fig2.png", kind: "figure", label: "fig2.png", status: "done", elapsedSeconds: 18.4 },
    ],
  },
  { key: "assemble", label: "组装", description: "assemble", status: "done", elapsedSeconds: 20.5, tokens: 9000 },
  { key: "gates", label: "门控", description: "gates", status: "failed", elapsedSeconds: 8.0, tokens: 2400 },
  { key: "finalize", label: "定稿", description: "finalize", status: "pending" },
];

describe("StageStepper（5 阶段交互步进器）", () => {
  it("渲染 5 个核心阶段、耗时/tokens 与每个节点的「从此阶段重跑」按钮", () => {
    const onRerunStage = vi.fn();
    render(
      <StageStepper
        stages={SAMPLE_STAGES}
        canRerun={true}
        onRerunStage={onRerunStage}
      />,
    );

    expect(screen.getByText("规划")).toBeTruthy();
    expect(screen.getByText("调研与制图")).toBeTruthy();
    expect(screen.getByText("组装")).toBeTruthy();
    expect(screen.getByText("门控")).toBeTruthy();
    expect(screen.getByText("定稿")).toBeTruthy();
    expect(screen.getByText("3.2s")).toBeTruthy();
    expect(screen.getByText("· 18.5k tok")).toBeTruthy();

    const rerunButtons = screen.getAllByRole("button", { name: "从此阶段重跑" });
    expect(rerunButtons).toHaveLength(5);

    fireEvent.click(rerunButtons[2]!);
    expect(onRerunStage).toHaveBeenCalledWith("assemble");
  });

  it("展开「调研与制图」子项后支持单个章节或图表定向重跑", () => {
    const onRerunStage = vi.fn();
    render(
      <StageStepper
        stages={SAMPLE_STAGES}
        canRerun={true}
        onRerunStage={onRerunStage}
      />,
    );

    expect(screen.queryByTestId("research-figures-subtargets")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "子项 (2)" }));

    const drawer = screen.getByTestId("research-figures-subtargets");
    expect(drawer).toBeTruthy();
    expect(screen.getByText("引言")).toBeTruthy();
    expect(screen.getByText("fig2.png")).toBeTruthy();

    const singleBtns = screen.getAllByRole("button", { name: "重跑此项" });
    expect(singleBtns).toHaveLength(2);
    fireEvent.click(singleBtns[1]!);
    expect(onRerunStage).toHaveBeenCalledWith("research_figures", ["figure_fig2.png"]);
  });

  it("derivePipelineStages 能从 events 与 plan 数据正确推导耗时、tokens 与子项", () => {
    const derived = derivePipelineStages({
      runStages: { plan: "done", research_figures: "done", assemble: "done", gates: "pending", finalize: "pending" },
      events: [
        { kind: "stage_plan", data: { duration_seconds: 2.5, tokens: 800 } },
        { kind: "stage_research_方法", data: { duration_seconds: 10.0, tokens: 3000 } },
        { kind: "stage_figure_fig1", data: { duration_seconds: 15.0, tokens: 1500 } },
      ],
      planSections: ["方法"],
      planFigures: [{ name: "fig1", filename: "fig1.png" }],
    });

    expect(derived).toHaveLength(5);
    expect(derived[0]?.elapsedSeconds).toBe(2.5);
    expect(derived[1]?.tokens).toBe(4500);
    expect(derived[1]?.subTargets?.map((t) => t.target)).toEqual([
      "research_方法",
      "figure_fig1.png",
    ]);
  });
});

describe("StageRerunModal（阶段重跑确认弹窗）", () => {
  it("展示保留的上游阶段、将重跑的下游阶段，并可填写 instructions 提交", async () => {
    const onSubmit = vi.fn(async () => {});
    const onClose = vi.fn();

    render(
      <StageRerunModal
        open={true}
        stage="assemble"
        runTitle="钙钛矿稳定性论文"
        onClose={onClose}
        onSubmit={onSubmit}
      />,
    );

    expect(screen.getByText("从「组装」阶段重跑")).toBeTruthy();
    expect(screen.getByText("✓ 规划")).toBeTruthy();
    expect(screen.getByText("✓ 调研与制图")).toBeTruthy();
    expect(screen.getByText("↻ 组装")).toBeTruthy();
    expect(screen.getByText("↻ 门控")).toBeTruthy();
    expect(screen.getByText("↻ 定稿")).toBeTruthy();

    const textarea = screen.getByPlaceholderText(
      "可选：填写本次重跑补充要求，例如加强表3对比或调整图2排版",
    );
    fireEvent.change(textarea, { target: { value: "加强表3对比分析" } });
    fireEvent.click(screen.getByRole("button", { name: "确认重跑" }));

    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce());
    expect(onSubmit).toHaveBeenCalledWith({
      startFromStage: "assemble",
      rerunTargets: [],
      instructions: "加强表3对比分析",
    });
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("定向重跑「调研与制图」子目标时可勾选目标并声明保留其余章节与图表", async () => {
    const onSubmit = vi.fn(async () => {});
    render(
      <StageRerunModal
        open={true}
        stage="research_figures"
        initialTargets={["figure_fig2.png"]}
        availableSubTargets={SAMPLE_STAGES[1]!.subTargets}
        onClose={() => {}}
        onSubmit={onSubmit}
      />,
    );

    expect(screen.getByText("✓ 其余章节与图表")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "确认重跑" }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce());
    expect(onSubmit).toHaveBeenCalledWith({
      startFromStage: "research_figures",
      rerunTargets: ["figure_fig2.png"],
      instructions: "",
    });
  });
});
