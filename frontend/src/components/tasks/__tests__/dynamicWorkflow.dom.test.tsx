// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { DynamicWorkflowPanel } from "@/components/tasks/DynamicWorkflowPanel";
import { ToolCardView } from "@/components/chat/ToolCardView";
import { reduceDynamicWorkflow } from "@/lib/dynamicWorkflow";
import { emptyChat, reduceChat } from "@/lib/protocolChat";
import { emptyTask, reduceTask } from "@/lib/protocolTask";

afterEach(() => {
  cleanup();
});

describe("Dynamic workflow reducers and UI", () => {
  it("reduces workflow_event across reduceChat and reduceTask", () => {
    let wf = reduceDynamicWorkflow(null, {
      type: "workflow_meta",
      title: "文献并行对比",
      status: "running",
    });
    wf = reduceDynamicWorkflow(wf, { type: "phase", phase: "Discover", status: "running" });
    wf = reduceDynamicWorkflow(wf, {
      type: "agent_status",
      agent_id: "researcher_1",
      role: "researcher",
      status: "done",
      elapsed: 1.2,
      summary: "提取 5 篇论文指标",
    });
    wf = reduceDynamicWorkflow(wf, { type: "workflow_log", message: "checkpoint saved" });
    expect(wf.title).toBe("文献并行对比");
    expect(wf.phases).toEqual([{ name: "Discover", status: "running" }]);
    expect(wf.workers[0]).toMatchObject({
      id: "researcher_1",
      role: "researcher",
      status: "done",
      elapsed: 1.2,
    });
    expect(wf.logs).toEqual(["checkpoint saved"]);

    let chat = emptyChat();
    chat = reduceChat(chat, {
      type: "tool_card",
      id: "c1",
      tool: "run_workflow",
      arguments: { description: "文献并行对比" },
      status: "running",
    });
    chat = reduceChat(chat, {
      type: "workflow_event",
      event: { type: "phase", phase: "Analyze", status: "running" },
    });
    chat = reduceChat(chat, {
      type: "workflow_event",
      event: { type: "workflow_meta", title: "文献并行对比", status: "done", elapsed: 2.5 },
    });
    expect(chat.cards.c1?.workflow?.phases).toEqual([{ name: "Analyze", status: "running" }]);
    expect(chat.cards.c1?.workflow?.status).toBe("done");

    let task = emptyTask();
    task = reduceTask(task, {
      type: "workflow_event",
      event: { type: "phase", phase: "Synthesize", status: "done" },
    });
    expect(task.dynamicWorkflow?.phases).toEqual([{ name: "Synthesize", status: "done" }]);
    expect(task.activity.some((a) => a.text.includes("Synthesize"))).toBe(true);
  });

  it("renders DynamicWorkflowPanel standalone and inside ToolCardView", () => {
    render(
      <DynamicWorkflowPanel
        workflow={{
          title: "多视角审稿",
          status: "done",
          elapsed: 4.2,
          phases: [
            { name: "Discover", status: "done" },
            { name: "Review", status: "done" },
          ],
          workers: [
            {
              id: "reviewer_1",
              role: "reviewer",
              status: "done",
              elapsed: 3.1,
              summary: "结构清晰，建议补充消融表。",
            },
          ],
          logs: ["step 1 ok", "step 2 ok"],
        }}
      />,
    );

    expect(screen.getByText("多视角审稿")).toBeTruthy();
    expect(screen.getByText("已完成")).toBeTruthy();
    expect(screen.getByText("Discover")).toBeTruthy();
    expect(screen.getByText("reviewer")).toBeTruthy();
    expect(screen.getByText("结构清晰，建议补充消融表。")).toBeTruthy();

    fireEvent.click(screen.getByText(/执行日志 \(2\)/));
    expect(screen.getByText(/step 1 ok/)).toBeTruthy();

    cleanup();
    render(
      <ToolCardView
        card={{
          id: "c_wf",
          tool: "run_workflow",
          args: { script: "phase('Run')" },
          status: "running",
          preview: "",
          files: [],
          t: Date.now(),
          workflow: {
            title: "内嵌动态卡片",
            status: "running",
            phases: [{ name: "Run", status: "running" }],
            workers: [],
            logs: [],
          },
        }}
      />,
    );
    expect(screen.getByText("动态工作流")).toBeTruthy();
    expect(screen.getByText("内嵌动态卡片")).toBeTruthy();
  });
});
