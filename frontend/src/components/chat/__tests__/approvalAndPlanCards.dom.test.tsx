// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { PlanCard } from "@/components/chat/PlanCard";

afterEach(() => {
  cleanup();
});

describe("ApprovalCard", () => {
  it("展示工具、角色与摘要并响应批准/拒绝", () => {
    const onRespond = vi.fn();
    render(
      <ApprovalCard
        approval={{
          id: "app-1",
          tool: "bash",
          summary: "python analyze.py",
          agentId: "worker-1",
          role: "data_analyst",
          deadline: Date.now() + 60_000,
        }}
        onRespond={onRespond}
      />,
    );

    expect(screen.getByText("工具调用待审批")).toBeTruthy();
    expect(screen.getByText("bash")).toBeTruthy();
    expect(screen.getByText("python analyze.py")).toBeTruthy();
    expect(screen.getByText(/Agent worker-1 · data_analyst/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "批准" }));
    fireEvent.click(screen.getByRole("button", { name: "本任务始终允许" }));
    fireEvent.click(screen.getByRole("button", { name: "拒绝" }));
    expect(onRespond).toHaveBeenNthCalledWith(1, true);
    expect(onRespond).toHaveBeenNthCalledWith(2, true, { remember: true });
    expect(onRespond).toHaveBeenNthCalledWith(3, false);
  });

  it("plan_approval 时不渲染「本任务始终允许」按钮", () => {
    render(
      <ApprovalCard
        approval={{
          id: "app-plan",
          tool: "plan_approval",
          summary: "Approve paper plan",
          deadline: Date.now() + 60_000,
        }}
        onRespond={vi.fn()}
      />,
    );

    expect(screen.queryByRole("button", { name: "本任务始终允许" })).toBeNull();
  });

  it("超时后禁用按钮并显示默认拒绝提示", () => {
    render(
      <ApprovalCard
        approval={{
          id: "app-2",
          tool: "write_file",
          summary: "out.txt",
          deadline: Date.now() - 1000,
        }}
        onRespond={vi.fn()}
      />,
    );

    expect(screen.getByText("已超时（默认拒绝）")).toBeTruthy();
    expect((screen.getByRole("button", { name: "批准" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "拒绝" }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("PlanCard", () => {
  it("展示计划全文并响应同意/拒绝", () => {
    const onRespond = vi.fn();
    render(
      <PlanCard
        plan={{
          id: "plan-1",
          plan: "1. 清洗数据\n2. 跑回归模型",
          deadline: Date.now() + 120_000,
        }}
        onRespond={onRespond}
      />,
    );

    expect(screen.getByText("执行计划待确认")).toBeTruthy();
    expect(screen.getByText(/清洗数据/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "同意，按计划执行" }));
    fireEvent.click(screen.getByRole("button", { name: "拒绝" }));
    expect(onRespond).toHaveBeenNthCalledWith(1, true);
    expect(onRespond).toHaveBeenNthCalledWith(2, false);
  });

  it("超时后禁用按钮并显示超时提示", () => {
    render(
      <PlanCard
        plan={{
          id: "plan-2",
          plan: "待执行步骤",
          deadline: Date.now() - 1000,
        }}
        onRespond={vi.fn()}
      />,
    );

    expect(screen.getByText("已超时（本轮不执行）")).toBeTruthy();
    expect(
      (screen.getByRole("button", { name: "同意，按计划执行" }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect((screen.getByRole("button", { name: "拒绝" }) as HTMLButtonElement).disabled).toBe(true);
  });
});
