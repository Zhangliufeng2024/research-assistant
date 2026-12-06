/* 统一单列应用侧栏（对齐 Claude Desktop / Codex App / Antigravity 主流 Agent 布局）：
 * - 上部：品牌头 + 收起侧栏钮 + 「+ 新建对话」 + 3 个主工作面入口（对话 / 任务 / 资料）；
 * - 中部：同列可滚动历史会话列表（切到任务/资料页仍保持可见，点选即跳转）；
 * - 下部：紧凑工具簇（全局搜索 Ctrl+K / 通知浮层 / 主题切换 / 设置）。
 */
import { useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { useShallow } from "zustand/react/shallow";
import { SessionList } from "@/components/chat/SessionList";
import { IconBell, IconMoon, IconSettings, IconSun, LogoMark } from "@/components/icons";
import { go } from "@/hooks/useHotkeys";
import { useTheme } from "@/hooks/useTheme";
import { APP_VERSION } from "@/lib/version";
import { usePendingApprovalCount } from "@/stores/approvalSignal";
import { useChatStore } from "@/stores/chatStore";
import { useTaskStore } from "@/stores/taskStore";
import { toast } from "@/stores/toastStore";
import { useUiStore } from "@/stores/uiStore";
import { NotificationsPopover } from "./NotificationsPopover";
import { isChatEntry, isNavActive, NAV_ITEMS } from "./navModel";

/** 审批待办红点（UI-16：全局审批中心入口）。 */
function ApprovalDot({ count }: { count: number }) {
  if (count <= 0) return null;
  return (
    <span
      aria-hidden
      className="absolute right-1.5 top-1 flex h-[14px] min-w-[14px] items-center justify-center rounded-full bg-danger-solid px-0.5 text-[10px] font-semibold leading-none text-on-accent"
    >
      {count}
    </span>
  );
}

export function NavRail({
  inDrawer = false,
  onNavigate,
}: {
  inDrawer?: boolean;
  onNavigate?: () => void;
}) {
  const { theme, toggle } = useTheme();
  const { pathname } = useLocation();
  const pendingApprovals = usePendingApprovalCount();
  const setPaletteOpen = useUiStore((s) => s.setPaletteOpen);
  const toggleRailCollapsed = useUiStore((s) => s.toggleRailCollapsed);
  const bumpComposerFocus = useUiStore((s) => s.bumpComposerFocus);
  const [notifOpen, setNotifOpen] = useState(false);
  const bellRef = useRef<HTMLButtonElement>(null);

  const {
    chat,
    sessions,
    sessionsLoading,
    newSession,
    openSession,
    refreshSessions,
    deleteSession,
  } = useChatStore(
    useShallow((s) => ({
      chat: s.chat,
      sessions: s.sessions,
      sessionsLoading: s.sessionsLoading,
      newSession: s.newSession,
      openSession: s.openSession,
      refreshSessions: s.refreshSessions,
      deleteSession: s.deleteSession,
    })),
  );

  const activeTaskCount = useTaskStore((s) => {
    const runningDurable = s.durableTasks.filter((t) => t.status === "running").length;
    if (runningDurable > 0) return runningDurable;
    return s.task.phase === "running" ? 1 : 0;
  });

  // 侧栏独立挂载（如在 /runs 或 /library 首屏直入）时也拉一次会话列表，保证历史记录立即可见。
  useEffect(() => {
    if (sessions.length === 0 && !sessionsLoading) {
      refreshSessions().catch(() => {});
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const itemCls = (active: boolean) =>
    `relative flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-[13px] font-medium transition-all duration-150 active:scale-[0.99] ${
      active
        ? "bg-accent-tint text-accent font-semibold ring-1 ring-accent/15"
        : "text-ink-2 hover:bg-surface/75 hover:text-ink"
    }`;

  const waitingApprovalSessionId = chat.approval || chat.plan ? chat.sessionId : null;

  return (
    <aside
      aria-label="主导航"
      data-testid="app-sidebar"
      className="relative flex h-full w-[252px] shrink-0 flex-col border-r border-edge bg-rail"
    >
      {/* 上部固定区：品牌 + 收起按钮 + 新建对话 + 3 主功能入口 */}
      <div className="shrink-0 space-y-2.5 px-2.5 pb-2.5 pt-3">
        <div className="flex items-center justify-between gap-2 px-1">
          <button
            type="button"
            onClick={() => setPaletteOpen(true)}
            title="命令面板（Ctrl+K）"
            aria-label="打开命令面板"
            className="flex min-w-0 items-center gap-2 rounded-lg p-0.5 text-left transition-colors hover:text-accent"
          >
            <LogoMark className="h-7 w-7 shrink-0 rounded-[8px] shadow-xs" />
            <span className="truncate text-[13.5px] font-semibold tracking-[-0.015em] text-ink">
              Research Studio
            </span>
          </button>

          <button
            type="button"
            onClick={() => {
              if (inDrawer) onNavigate?.();
              else toggleRailCollapsed();
            }}
            title={inDrawer ? "关闭侧栏" : "收起侧栏（Ctrl+B）"}
            aria-label="收起侧栏"
            className="shrink-0 rounded-lg p-1.5 text-ink-3 transition-colors hover:bg-surface-2 hover:text-ink"
          >
            <svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.75"
              strokeLinecap="round"
              strokeLinejoin="round"
              className="h-4 w-4"
              aria-hidden
            >
              <rect x="3" y="4" width="18" height="16" rx="2" />
              <path d="M9 4v16" />
            </svg>
          </button>
        </div>

        {/* 全宽主行动按钮：新建对话 */}
        <button
          type="button"
          onClick={() => {
            go("/chat");
            newSession();
            bumpComposerFocus();
            onNavigate?.();
          }}
          title="新建对话（Ctrl+Shift+O）"
          aria-label="新建对话"
          className="flex w-full items-center justify-center gap-1.5 rounded-xl border border-edge bg-surface px-3 py-2 text-[13px] font-medium text-ink shadow-2xs transition-all hover:border-accent/40 hover:text-accent active:scale-[0.98]"
        >
          <svg
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            className="h-4 w-4"
            aria-hidden
          >
            <path d="M12 5v14M5 12h14" />
          </svg>
          <span>新建对话</span>
        </button>

        {/* 3 个核心工作面入口：对话 / 任务 / 资料 */}
        <nav className="flex flex-col gap-0.5">
          {NAV_ITEMS.map((item) => {
            const active = isNavActive(pathname, item);
            const Icon = item.icon;
            if (isChatEntry(item)) {
              return (
                <button
                  key={item.to}
                  type="button"
                  onClick={() => {
                    go("/");
                    onNavigate?.();
                  }}
                  aria-current={active ? "page" : undefined}
                  title="对话工作台"
                  aria-label={
                    pendingApprovals > 0
                      ? `${item.label}（${pendingApprovals} 项操作待审批，见通知中心）`
                      : item.label
                  }
                  className={itemCls(active)}
                >
                  <Icon className="h-[18px] w-[18px] shrink-0" />
                  <span className="truncate">{item.label}</span>
                </button>
              );
            }
            return (
              <Link
                key={item.to}
                to={item.to}
                onClick={() => onNavigate?.()}
                aria-current={active ? "page" : undefined}
                aria-label={item.label}
                title={item.label}
                className={itemCls(active)}
              >
                <Icon className="h-[18px] w-[18px] shrink-0" />
                <span className="truncate">{item.label}</span>
                {item.to === "/runs" && activeTaskCount > 0 && (
                  <span
                    aria-hidden
                    className="ml-auto rounded-full bg-accent-tint px-1.5 py-0.5 font-mono text-[10.5px] font-semibold tabular-nums text-accent"
                  >
                    {activeTaskCount}
                  </span>
                )}
              </Link>
            );
          })}
        </nav>
      </div>

      {/* 中部同列：可滚动历史会话列表 */}
      <div className="min-h-0 flex-1 border-t border-edge/60">
        <SessionList
          embedded
          sessions={sessions}
          activeId={chat.sessionId}
          loading={sessionsLoading}
          draftActive={chat.sessionId === null && chat.items.length === 0}
          waitingApprovalSessionId={waitingApprovalSessionId}
          onDraftClick={() => {
            go("/chat");
            bumpComposerFocus();
            onNavigate?.();
          }}
          onNew={() => {
            go("/chat");
            newSession();
            bumpComposerFocus();
            onNavigate?.();
          }}
          onOpen={(id) => {
            go(`/chat/${encodeURIComponent(id)}`);
            void openSession(id)
              .then(() => refreshSessions())
              .catch(() => {});
            onNavigate?.();
          }}
          onDelete={async (id) => {
            try {
              await deleteSession(id);
              toast.success("会话已删除");
            } catch {
              toast.error("删除失败");
            }
          }}
        />
      </div>

      {/* 下部固定工具簇：全局搜索(Ctrl+K) / 通知浮层 / 主题 / 设置 */}
      <div className="flex shrink-0 items-center justify-around border-t border-edge/70 px-2 py-2">
        <button
          type="button"
          onClick={() => setPaletteOpen(true)}
          title="全局搜索与命令（Ctrl+K）"
          aria-label="全局搜索"
          className="rounded-xl p-2 text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
        >
          <svg
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.75"
            strokeLinecap="round"
            className="h-[18px] w-[18px]"
            aria-hidden
          >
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
          className={`relative rounded-xl p-2 transition-colors ${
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
          className="rounded-xl p-2 text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
        >
          {theme === "dark" ? (
            <IconSun className="h-[18px] w-[18px]" />
          ) : (
            <IconMoon className="h-[18px] w-[18px]" />
          )}
        </button>

        <Link
          to="/settings"
          onClick={() => onNavigate?.()}
          title="设置（Ctrl+,）"
          aria-label="设置"
          aria-current={pathname === "/settings" ? "page" : undefined}
          className={`rounded-xl p-2 transition-colors ${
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
