// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";

afterEach(() => {
  cleanup();
});

describe("ConfirmDialog", () => {
  it("使用高对比度 token 类名（accent-solid / danger-solid + text-on-accent）", () => {
    const { rerender } = render(
      <ConfirmDialog
        open
        title="确认操作"
        confirmLabel="确定"
        onConfirm={vi.fn()}
        onCancel={vi.fn()}
      />,
    );

    const confirmBtn = screen.getByRole("button", { name: "确定" });
    expect(confirmBtn.className).toContain("bg-accent-solid");
    expect(confirmBtn.className).toContain("text-on-accent");

    rerender(
      <ConfirmDialog
        open
        danger
        title="删除任务"
        confirmLabel="删除"
        onConfirm={vi.fn()}
        onCancel={vi.fn()}
      />,
    );

    const dangerBtn = screen.getByRole("button", { name: "删除" });
    expect(dangerBtn.className).toContain("bg-danger-solid");
    expect(dangerBtn.className).toContain("text-on-accent");
  });

  it("Esc 触发取消，busy 期间冻结关闭路径", () => {
    const onCancel = vi.fn();
    const { rerender } = render(
      <ConfirmDialog
        open
        title="停止任务"
        onConfirm={vi.fn()}
        onCancel={onCancel}
      />,
    );

    fireEvent.keyDown(window, { key: "Escape" });
    expect(onCancel).toHaveBeenCalledTimes(1);

    rerender(
      <ConfirmDialog
        open
        busy
        title="停止任务"
        onConfirm={vi.fn()}
        onCancel={onCancel}
      />,
    );
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onCancel).toHaveBeenCalledTimes(1);
  });
});
