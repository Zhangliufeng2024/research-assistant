/* 壳层 UI 状态（阶段 4）：命令面板 / 会话抽屉 / 检查器抽屉 / 导航栏折叠。
 *
 * 全局快捷键（useHotkeys）与组件（NavRail / SessionDrawer / CommandPalette /
 * ChatView）共享同一份状态，避免 props 层层穿透。检查器展开态复用
 * lib/artifacts 的 localStorage 键（R12 P3 的折叠记忆语义不变，仅迁入 store）。
 */
import { create } from "zustand";
import { DOCK_COLLAPSED_KEY, saveDockCollapsed } from "@/lib/artifacts";

export const INSPECTOR_WIDTH_KEY = "ra.inspector-width.v1";
export const DEFAULT_INSPECTOR_WIDTH = 320;
export const MIN_INSPECTOR_WIDTH = 240;
export const MAX_INSPECTOR_WIDTH = 960;

export function clampInspectorWidth(w: number): number {
  if (!Number.isFinite(w)) return DEFAULT_INSPECTOR_WIDTH;
  return Math.min(MAX_INSPECTOR_WIDTH, Math.max(MIN_INSPECTOR_WIDTH, Math.round(w)));
}

function readInitialInspectorWidth(): number {
  try {
    const raw = globalThis.localStorage?.getItem(INSPECTOR_WIDTH_KEY);
    if (!raw) return DEFAULT_INSPECTOR_WIDTH;
    const parsed = Number(raw);
    if (!Number.isFinite(parsed)) return DEFAULT_INSPECTOR_WIDTH;
    return clampInspectorWidth(parsed);
  } catch {
    return DEFAULT_INSPECTOR_WIDTH;
  }
}

function saveInspectorWidth(w: number): void {
  try {
    globalThis.localStorage?.setItem(INSPECTOR_WIDTH_KEY, String(w));
  } catch {
    /* 隐私模式或存储不可用时静默降级 */
  }
}

/** 首屏默认收起右侧产出栏，保持对话画布清爽；仅当用户显式存过 "0" 时才默认展开。 */
function readInitialInspectorOpen(): boolean {
  try {
    return globalThis.localStorage?.getItem(DOCK_COLLAPSED_KEY) === "0";
  } catch {
    return false;
  }
}

interface UiStore {
  /** 命令面板（Ctrl/Cmd+K）。 */
  paletteOpen: boolean;
  /** 导航栏二级抽屉：会话列表。 */
  sessionDrawerOpen: boolean;
  /** 窄屏（<1280px）检查器抽屉。 */
  inspectorDrawerOpen: boolean;
  /** 导航栏折叠（Ctrl/Cmd+B）。 */
  railCollapsed: boolean;
  /** 宽屏（≥1280px）检查器内联 dock 展开态（持久化，R12 P3 语义）。 */
  inspectorOpen: boolean;
  /** 右侧产出面板宽度（px，宽屏内联 dock 与窄屏抽屉共用并持久化）。 */
  inspectorWidth: number;
  /** 视口是否 ≥1280px（App 用 useMediaQuery 同步，供全局命令分流）。 */
  wideLayout: boolean;
  /** 右侧检查器当前标签（文件列表 / 变更与 Word 修订）。 */
  inspectorTab: "files" | "changes";
  /** 深链直达的变更 ID（WorkspaceChangesPane 消费后置空）。 */
  inspectorChangeId: string | null;
  /** 自增信号：请求把焦点拉到会话输入框（Ctrl+J / 草稿行点击）。 */
  composerFocusTick: number;

  setPaletteOpen(v: boolean): void;
  setSessionDrawerOpen(v: boolean): void;
  setInspectorDrawerOpen(v: boolean): void;
  toggleRailCollapsed(): void;
  toggleInspector(): void;
  setInspectorWidth(w: number): void;
  resetInspectorWidth(): void;
  setWideLayout(v: boolean): void;
  setInspectorTab(tab: "files" | "changes"): void;
  setInspectorChangeId(id: string | null): void;
  openInspectorChanges(changeId?: string | null): void;
  bumpComposerFocus(): void;
  /** Esc 关闭最上层浮层；无浮层打开时返回 false（无操作）。 */
  closeTopOverlay(): boolean;
}

export const useUiStore = create<UiStore>()((set, get) => ({
  paletteOpen: false,
  sessionDrawerOpen: false,
  inspectorDrawerOpen: false,
  railCollapsed: false,
  inspectorOpen: readInitialInspectorOpen(),
  inspectorWidth: readInitialInspectorWidth(),
  wideLayout: true,
  inspectorTab: "files",
  inspectorChangeId: null,
  composerFocusTick: 0,

  setPaletteOpen: (v) => set({ paletteOpen: v }),
  setSessionDrawerOpen: (v) => set({ sessionDrawerOpen: v }),
  setInspectorDrawerOpen: (v) => set({ inspectorDrawerOpen: v }),
  toggleRailCollapsed: () => set((s) => ({ railCollapsed: !s.railCollapsed })),
  toggleInspector: () =>
    set((s) => {
      const next = !s.inspectorOpen;
      saveDockCollapsed(!next); // localStorage 键语义是「折叠」
      return { inspectorOpen: next };
    }),
  setInspectorWidth: (w) => {
    const clamped = clampInspectorWidth(w);
    saveInspectorWidth(clamped);
    set({ inspectorWidth: clamped });
  },
  resetInspectorWidth: () => {
    saveInspectorWidth(DEFAULT_INSPECTOR_WIDTH);
    set({ inspectorWidth: DEFAULT_INSPECTOR_WIDTH });
  },
  setWideLayout: (v) => set({ wideLayout: v }),
  setInspectorTab: (tab) => set({ inspectorTab: tab }),
  setInspectorChangeId: (id) => set({ inspectorChangeId: id }),
  openInspectorChanges: (changeId) =>
    set((s) => {
      if (s.wideLayout) {
        saveDockCollapsed(false);
        return {
          inspectorOpen: true,
          inspectorTab: "changes",
          inspectorChangeId: changeId ?? null,
        };
      }
      return {
        inspectorDrawerOpen: true,
        inspectorTab: "changes",
        inspectorChangeId: changeId ?? null,
      };
    }),
  bumpComposerFocus: () => set((s) => ({ composerFocusTick: s.composerFocusTick + 1 })),
  closeTopOverlay: () => {
    const s = get();
    if (s.paletteOpen) {
      set({ paletteOpen: false });
      return true;
    }
    if (s.sessionDrawerOpen) {
      set({ sessionDrawerOpen: false });
      return true;
    }
    if (s.inspectorDrawerOpen) {
      set({ inspectorDrawerOpen: false });
      return true;
    }
    return false;
  },
}));
