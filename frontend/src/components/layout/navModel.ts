/* 侧栏导航模型（Phase 5 · 3 工作面信息架构）：
 *
 * 左侧主导航收敛为 3 个核心工作面：
 * - 对话（/）：Idea 讨论、实时协作与一键落地；
 * - 任务（/runs）：Master-Detail 运行工作台（兼容 /tasks、/scheduler 等旧深链）；
 * - 资料（/library）：统一资料与项目库（兼容 /papers、/sources、/overview、/changes、/artifacts、/research 等旧深链）。
 *
 * 底部工具簇：全局搜索（Ctrl+K）、通知浮层（Bell + /notifications 兜底）、主题切换、设置（/settings）。
 */
import type { ComponentType, SVGProps } from "react";
import {
  IconChat,
  IconLibrary,
  IconTasks,
} from "@/components/icons";

export type NavIcon = ComponentType<SVGProps<SVGSVGElement>>;

export interface NavItemDef {
  /** 入口点击后落地的主路由。 */
  to: string;
  label: string;
  icon: NavIcon;
  /** 激活匹配前缀（含自身）；聚合组列出全部成员根路径。 */
  match: readonly string[];
}

/** 侧栏 3 主入口：对话 / 任务 / 资料。 */
export const NAV_ITEMS: readonly NavItemDef[] = [
  { to: "/", label: "对话", icon: IconChat, match: ["/", "/chat"] },
  {
    to: "/runs",
    label: "任务",
    icon: IconTasks,
    match: ["/runs", "/tasks", "/scheduler", "/analysis", "/notifications"],
  },
  {
    to: "/library",
    label: "资料",
    icon: IconLibrary,
    match: [
      "/library",
      "/papers",
      "/sources",
      "/overview",
      "/changes",
      "/artifacts",
      "/research",
    ],
  },
] as const;

/** 会话项在 Sidebar 中需要审批徽标的标记（数据驱动，避免字符串特判散落）。 */
export function isChatEntry(item: NavItemDef): boolean {
  return item.to === "/" || item.to === "/chat";
}

/**
 * 段边界感知的前缀匹配：`/tasks` 匹配 `/tasks` 与 `/tasks/x`，
 * 不匹配 `/tasks-x`；`/` 只匹配根自身。pathname 来自 useLocation
 * （HashRouter 下不含 query），无需处理查询串。
 */
export function isPathWithin(pathname: string, prefixes: readonly string[]): boolean {
  return prefixes.some(
    (p) => pathname === p || (p !== "/" && pathname.startsWith(`${p}/`)),
  );
}

/** 侧栏项激活判断。 */
export function isNavActive(pathname: string, item: Pick<NavItemDef, "match">): boolean {
  return isPathWithin(pathname, item.match);
}

/* ---------- 二级兼容路由的辅助 tab 条 ---------- */

export interface GroupTabDef {
  to: string;
  label: string;
  end?: boolean;
}

export interface GroupLayoutDef {
  key: string;
  tabs: readonly GroupTabDef[];
  overflowTabs?: readonly GroupTabDef[];
}

interface GroupLayoutRule {
  match: readonly string[];
  layout: GroupLayoutDef;
}

/**
 * 仅在访问独立二级审计页（/tasks/board、/tasks/history、/scheduler、/analysis）
 * 时提供返回主工作面（/runs 或 /library）的轻量导航条；
 * 主工作面（/runs、/tasks、/library 等）自带单行紧凑顶栏或页内 Tab，不叠双层导航条。
 */
const RUN_TABS: readonly GroupTabDef[] = [
  { to: "/runs", label: "运行工作台", end: true },
  { to: "/tasks/board", label: "看板" },
  { to: "/scheduler", label: "队列与定时" },
  { to: "/tasks/history", label: "历史检索" },
  { to: "/analysis", label: "分析运行" },
];

const GROUP_LAYOUT_RULES: readonly GroupLayoutRule[] = [
  {
    // 主工作面 /runs 本身也渲染 tab 栏，否则 4 个二级页没有任何可视化入口
    // （此前只能在已身处二级页时才看到 nav 条，等价于「不可发现」）。
    match: ["/runs", "/tasks", "/scheduler", "/analysis", "/notifications"],
    layout: {
      key: "task-secondary",
      tabs: RUN_TABS,
    },
  },
];

/** 当前路径所属聚合组的 tab 布局；主工作面返回 null（不渲染额外 tab 条）。 */
export function findGroupLayout(pathname: string): GroupLayoutDef | null {
  for (const rule of GROUP_LAYOUT_RULES) {
    if (isPathWithin(pathname, rule.match)) return rule.layout;
  }
  return null;
}
