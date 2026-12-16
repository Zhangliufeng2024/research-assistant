// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PermissionModePicker } from "@/components/PermissionModePicker";
import { normalizePermissionMode } from "@/lib/permissionMode";

afterEach(() => {
  cleanup();
});

describe("normalizePermissionMode", () => {
  it("兼容旧 deny_dangerous / interactive / off 并映射到三档", () => {
    expect(normalizePermissionMode(undefined, undefined)).toBe("auto");
    expect(normalizePermissionMode("deny_dangerous", "off")).toBe("auto");
    expect(normalizePermissionMode("deny_dangerous", "interactive")).toBe("supervised");
    expect(normalizePermissionMode("supervised", "off")).toBe("supervised");
    expect(normalizePermissionMode("unattended", "off")).toBe("unattended");
    expect(normalizePermissionMode("off", "off")).toBe("unattended");
  });
});

describe("PermissionModePicker", () => {
  it("pill 模式点击弹出菜单并切换档位", () => {
    const onChange = vi.fn();
    render(<PermissionModePicker value="auto" onChange={onChange} variant="pill" />);

    fireEvent.click(screen.getByRole("button", { name: /执行权限模式：全自动工作区/ }));
    fireEvent.click(screen.getByRole("option", { name: /无人值守/ }));
    expect(onChange).toHaveBeenCalledWith("unattended");
  });

  it("cards 模式渲染三档单选卡并响应切换", () => {
    const onChange = vi.fn();
    render(<PermissionModePicker value="auto" onChange={onChange} variant="cards" />);

    fireEvent.click(screen.getByRole("radio", { name: /审慎审批/ }));
    expect(onChange).toHaveBeenCalledWith("supervised");
  });
});
