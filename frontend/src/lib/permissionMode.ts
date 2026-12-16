export type PermissionMode = "supervised" | "auto" | "unattended";

export interface PermissionModeOption {
  id: PermissionMode;
  shortLabel: string;
  label: string;
  description: string;
  badge: string;
}

export const PERMISSION_MODE_OPTIONS: readonly PermissionModeOption[] = [
  {
    id: "supervised",
    shortLabel: "审慎审批",
    label: "审慎审批",
    description: "只读自动放行；写文件、终端与 Python 执行前均需人工确认，适合重要稿件精修。",
    badge: "逐项确认",
  },
  {
    id: "auto",
    shortLabel: "全自动工作区",
    label: "全自动工作区（推荐）",
    description: "工作区内读写、画图、联网调研与常规命令自动放行；仅越界删除触发审批。",
    badge: "默认",
  },
  {
    id: "unattended",
    shortLabel: "无人值守",
    label: "无人值守（挂机）",
    description: "L0/L1/L2 全流程免打断自动执行，仍死守 .env 密钥与系统毁灭命令红线。",
    badge: "高权限",
  },
] as const;

export function normalizePermissionMode(
  rawMode?: string | null,
  rawApproval?: string | null,
): PermissionMode {
  const mode = (rawMode ?? "").trim().toLowerCase();
  if (mode === "supervised" || mode === "auto" || mode === "unattended") {
    return mode;
  }
  if (mode === "off") {
    return "unattended";
  }
  const appr = (rawApproval ?? "").trim().toLowerCase();
  return appr === "interactive" ? "supervised" : "auto";
}

export function getPermissionModeMeta(mode: PermissionMode): PermissionModeOption {
  return PERMISSION_MODE_OPTIONS.find((item) => item.id === mode) ?? PERMISSION_MODE_OPTIONS[1]!;
}
