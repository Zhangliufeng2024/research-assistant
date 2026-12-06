/* 应用导航栏（极简窄栏 64px · Phase 5 3-Surface）：
 * 主区 3 个一级入口（对话 / 任务 / 资料）+ 底部工具簇（搜索 / 通知浮层 / 主题 / 设置）。
 */
import { useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { IconBell, IconMoon, IconSettings, IconSun, LogoMark } from "@/components/icons";
import { go } from "@/hooks/useHotkeys";
import { useTheme } from "@/hooks/useTheme";
import { APP_VERSION } from "@/lib/version";
import { usePendingApprovalCount } from "@/stores/approvalSignal";
import { useChatStore } from "@/stores/chatStore";
import { useUiStore } from "@/stores/uiStore";
import { NotificationsPopover } from "./NotificationsPopover";
import { isChatEntry, isNavActive, NAV_ITEMS } from "./navModel";

/** 审批待办红点（UI-16：全栏只在底部通知铃铛渲染一处，作为全局审批中心入口）。 */
function ApprovalDot({ count }: { count: number }) {
  if (count <= 0) return null;
  return (
    <span
      aria-hidden
      className="absolute right-2 top-1.5 flex h-[14px] min-w-[14px] items-center justify-center rounded-full bg-danger-solid px-0.5 text-[11px] font-semibold leading-none text-on-accent"
    >
      {count}
    </span>
  );
}

export function NavRail() {
  const { theme, toggle } = useTheme();
  const { pathname } = useLocation();
  const pendingApprovals = usePendingApprovalCount();
  const setPaletteOpen = useUiStore((s) => s.setPaletteOpen);
  const [notifOpen, setNotifOpen] = useState(false);
  const bellRef = useRef<HTMLButtonElement>(null);

  const itemCls = (active: boolean) =>
    `relative flex w-full flex-col items-center gap-1 rounded-xl py-2.5 text-[11px] font-medium transition-all duration-150 active:scale-[0.97] ${
      active
        ? "bg-accent-tint text-accent font-semibold ring-1 ring-accent/15"
        : "text-ink-2 hover:bg-surface/75 hover:text-ink"
    }`;

  return (
    <aside
      aria-label="主导航"
      className="relative flex w-16 shrink-0 flex-col items-center border-r border-edge bg-rail py-3"
    >
      {/* 品牌区 + 命令面板入口 */}
      <button
        type="button"
        onClick={() => setPaletteOpen(true)}
        title="命令面板（Ctrl+K）"
        aria-label="打开命令面板"
        className="mb-3 rounded-[11px] p-0.5 ring-1 ring-edge/60 transition-all duration-150 hover:scale-[1.03] hover:ring-accent/40 active:scale-95"
      >
        <LogoMark className="h-8 w-8 rounded-[9px] shadow-xs" />
      </button>

      {/* P1：显眼的新建对话快捷入口 */}
      <button
        type="button"
        onClick={() => {
          go("/chat");
          useChatStore.getState().newSession();
          useUiStore.getState().bumpComposerFocus();
        }}
        title="新建对话（Ctrl+Shift+O）"
        aria-label="新建对话"
        className="mb-3 flex w-[calc(100%-0.75rem)] flex-col items-center gap-0.5 rounded-xl border border-edge bg-surface py-2 text-[11px] font-medium text-ink shadow-2xs transition-all hover:border-accent/40 hover:text-accent active:scale-[0.97]"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
          strokeLinecap="round" className="h-4 w-4" aria-hidden>
          <path d="M12 5v14M5 12h14" />
        </svg>
        <span>新对话</span>
      </button>

      <nav className="flex w-full flex-1 flex-col gap-1 px-1.5">
        {NAV_ITEMS.map((item) => {
          const active = isNavActive(pathname, item);
          const Icon = item.icon;
          if (isChatEntry(item)) {
            return (
              <button
                key={item.to}
                type="button"
                onClick={() => go("/")}
                aria-current={active ? "page" : undefined}
                title="对话工作台"
                aria-label={
                  pendingApprovals > 0
                    ? `${item.label}（${pendingApprovals} 项操作待审批，见通知中心）`
                    : undefined
                }
                className={itemCls(active)}
              >
                <Icon className="h-5 w-5" />
                {item.label}
              </button>
            );
          }
          return (
            <Link
              key={item.to}
              to={item.to}
              aria-current={active ? "page" : undefined}
              title={item.label}
              className={itemCls(active)}
            >
              <Icon className="h-5 w-5" />
              {item.label}
            </Link>
          );
        })}
      </nav>

      {/* 底栏工具簇：搜索(Ctrl+K) / 通知浮层 / 主题 / 设置 */}
      <div className="flex w-full flex-col items-center gap-1 border-t border-edge/70 px-1.5 pt-2.5">
        <button
          type="button"
          onClick={() => setPaletteOpen(true)}
          title="全局搜索与命令（Ctrl+K）"
          aria-label="全局搜索"
          className="rounded-xl p-2.5 text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75"
            strokeLinecap="round" className="h-[18px] w-[18px]" aria-hidden>
            <circle cx="11" cy="11" r="7" />
            <path d="m20 20-3.5-3.5" />
          </svg>
        </button>

        <button
          ref={bellRef}
          type="button"
          onClick={() => setNotifOpen((v) => !v)}
          aria-expanded={notifOpen}
          title="通知中心"
          aria-label={`通知中心${pendingApprovals > 0 ? `（${pendingApprovals} 项操作待审批）` : ""}`}
          className={`relative rounded-xl p-2.5 transition-colors ${
            notifOpen || pathname === "/notifications"
              ? "bg-accent-tint text-accent-hover dark:text-accent"
              : "text-ink-2 hover:bg-surface-2 hover:text-ink"
          }`}
        >
          <IconBell className="h-[18px] w-[18px]" />
          <ApprovalDot count={pendingApprovals} />
        </button>

        <button
          type="button"
          onClick={toggle}
          title={`${theme === "dark" ? "切换到浅色主题" : "切换到深色主题"} · v${APP_VERSION}`}
          aria-label={theme === "dark" ? "切换到浅色主题" : "切换到深色主题"}
          className="rounded-xl p-2.5 text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
        >
          {theme === "dark" ? <IconSun className="h-[18px] w-[18px]" /> : <IconMoon className="h-[18px] w-[18px]" />}
        </button>

        <Link
          to="/settings"
          title="设置（Ctrl+,）"
          aria-label="设置"
          aria-current={pathname === "/settings" ? "page" : undefined}
          className={`rounded-xl p-2.5 transition-colors ${
            pathname === "/settings"
              ? "bg-accent-tint text-accent-hover dark:text-accent"
              : "text-ink-2 hover:bg-surface-2 hover:text-ink"
          }`}
        >
          <IconSettings className="h-[18px] w-[18px]" />
        </Link>
      </div>

      <NotificationsPopover
        open={notifOpen}
        pendingApprovals={pendingApprovals}
        anchorRef={bellRef}
        onClose={() => setNotifOpen(false)}
      />
    </aside>
  );
}
