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
import { useEscapeStack } from "@/hooks/useEscapeStack";
import { go } from "@/hooks/useHotkeys";
import { useTheme } from "@/hooks/useTheme";
import { APP_VERSION } from "@/lib/version";
import { usePendingApprovalCount } from "@/stores/approvalSignal";
import { useChatStore } from "@/stores/chatStore";
import { useTaskStore } from "@/stores/taskStore";
import { toast } from "@/stores/toastStore";
import { useUiStore } from "@/stores/uiStore";
import { useWorkspaceStore } from "@/stores/workspaceStore";
import { NotificationsPopover } from "./NotificationsPopover";
import { isChatEntry, isNavActive, NAV_ITEMS } from "./navModel";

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
  const [settingsMenuOpen, setSettingsMenuOpen] = useState(false);
  const settingsBtnRef = useRef<HTMLButtonElement>(null);
  const settingsMenuRef = useRef<HTMLDivElement>(null);

  useEscapeStack(settingsMenuOpen, () => setSettingsMenuOpen(false));

  useEffect(() => {
    if (!settingsMenuOpen) return;
    const onDown = (ev: MouseEvent) => {
      const target = ev.target as Node;
      if (settingsMenuRef.current?.contains(target)) return;
      if (settingsBtnRef.current?.contains(target)) return;
      setSettingsMenuOpen(false);
    };
    window.addEventListener("mousedown", onDown);
    return () => window.removeEventListener("mousedown", onDown);
  }, [settingsMenuOpen]);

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

  const wsInfo = useWorkspaceStore((s) => s.info);

  // 侧栏独立挂载（如在 /runs 或 /library 首屏直入）时也拉一次会话列表与工作区信息，保证历史记录与体系徽章立即可见。
  useEffect(() => {
    if (sessions.length === 0 && !sessionsLoading) {
      refreshSessions().catch(() => {});
    }
    if (!useWorkspaceStore.getState().info) {
      void useWorkspaceStore.getState().refresh();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const profileBadgeLabel =
    wsInfo?.profile === "sci_en"
      ? "国际学术 · SCI"
      : wsInfo?.profile === "cn_eng"
        ? "中文工程 · CN"
        : wsInfo !== null
          ? "未选系统"
          : null;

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
            onClick={() => {
              go("/");
              onNavigate?.();
            }}
            title="返回对话工作台"
            aria-label="返回对话工作台"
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

        {profileBadgeLabel && (
          <button
            type="button"
            data-testid="workspace-profile-badge"
            onClick={() => {
              go("/");
              window.dispatchEvent(
                new CustomEvent("ra:open-workspace-modal", { detail: { tab: "profile" } }),
              );
              onNavigate?.();
            }}
            title={wsInfo?.root ? `当前工作区：${wsInfo.root}（点击切换系统或目录）` : "点击切换工作区系统或目录"}
            className={`flex w-full items-center justify-between gap-2 rounded-xl border px-2.5 py-1.5 text-left text-[11.5px] font-medium transition-colors ${
              wsInfo?.profile
                ? "border-edge bg-surface/80 text-ink-2 hover:border-accent/40 hover:text-ink"
                : "border-warn/40 bg-warn/10 text-warn hover:border-warn/60"
            }`}
          >
            <span className="flex min-w-0 items-center gap-1.5">
              <span
                className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                  wsInfo?.profile === "sci_en"
                    ? "bg-accent"
                    : wsInfo?.profile === "cn_eng"
                      ? "bg-ok"
                      : "bg-warn"
                }`}
                aria-hidden
              />
              <span className="truncate">{profileBadgeLabel}</span>
            </span>
            <span className="shrink-0 text-[10.5px] text-ink-3">切换</span>
          </button>
        )}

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
          draftActive={false}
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
            const targetPath = `/chat/${encodeURIComponent(id)}`;
            if (window.location.hash === `#${targetPath}`) {
              if (chat.sessionId !== id) {
                void openSession(id)
                  .then(() => refreshSessions())
                  .catch(() => {});
              }
            } else {
              go(targetPath);
            }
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

      {/* 下部统一入口：单个全宽「⚙ 设置」按钮 + 向上弹出菜单（Antigravity / Claude 风格） */}
      <div className="relative shrink-0 border-t border-edge/70 px-2.5 py-2">
        {settingsMenuOpen && (
          <div
            ref={settingsMenuRef}
            role="menu"
            aria-label="设置菜单"
            data-testid="sidebar-settings-menu"
            className="absolute bottom-full left-2.5 right-2.5 z-40 mb-1.5 overflow-hidden rounded-2xl border border-edge bg-surface p-1.5 shadow-2xl"
          >
            <button
              type="button"
              role="menuitem"
              onClick={() => {
                setSettingsMenuOpen(false);
                setNotifOpen(true);
              }}
              className="flex w-full items-center justify-between gap-2 rounded-xl px-2.5 py-2 text-left text-[13px] text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
            >
              <span className="flex items-center gap-2">
                <IconBell className="h-4 w-4 shrink-0" />
                <span>通知与待审批</span>
              </span>
              {pendingApprovals > 0 && (
                <span className="flex h-[18px] min-w-[18px] items-center justify-center rounded-full bg-danger-solid px-1 text-[10.5px] font-semibold leading-none text-on-accent">
                  {pendingApprovals}
                </span>
              )}
            </button>

            <button
              type="button"
              role="menuitem"
              onClick={() => {
                setSettingsMenuOpen(false);
                setPaletteOpen(true);
                if (inDrawer) onNavigate?.();
              }}
              className="flex w-full items-center justify-between gap-2 rounded-xl px-2.5 py-2 text-left text-[13px] text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
            >
              <span className="flex items-center gap-2">
                <svg
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.75"
                  strokeLinecap="round"
                  className="h-4 w-4 shrink-0"
                  aria-hidden
                >
                  <circle cx="11" cy="11" r="7" />
                  <path d="m20 20-3.5-3.5" />
                </svg>
                <span>命令面板</span>
              </span>
              <span className="font-mono text-[11px] text-ink-3">Ctrl+K</span>
            </button>

            <button
              type="button"
              role="menuitem"
              onClick={toggle}
              className="flex w-full items-center justify-between gap-2 rounded-xl px-2.5 py-2 text-left text-[13px] text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
            >
              <span className="flex items-center gap-2">
                {theme === "dark" ? (
                  <IconSun className="h-4 w-4 shrink-0" />
                ) : (
                  <IconMoon className="h-4 w-4 shrink-0" />
                )}
                <span>外观主题</span>
              </span>
              <span className="rounded-md bg-surface-2 px-1.5 py-0.5 text-[11px] font-medium text-ink">
                {theme === "dark" ? "深色" : "浅色"}
              </span>
            </button>

            <div className="my-1 border-t border-edge/60" />

            <Link
              to="/settings"
              role="menuitem"
              onClick={() => {
                setSettingsMenuOpen(false);
                onNavigate?.();
              }}
              className="flex w-full items-center justify-between gap-2 rounded-xl px-2.5 py-2 text-left text-[13px] text-ink-2 transition-colors hover:bg-surface-2 hover:text-ink"
            >
              <span className="flex items-center gap-2">
                <IconSettings className="h-4 w-4 shrink-0" />
                <span>模型与系统设置</span>
              </span>
              <span className="font-mono text-[11px] text-ink-3">Ctrl+,</span>
            </Link>
          </div>
        )}

        <button
          ref={settingsBtnRef}
          type="button"
          data-testid="sidebar-settings-trigger"
          aria-haspopup="menu"
          aria-expanded={settingsMenuOpen}
          aria-label={
            pendingApprovals > 0 ? `设置（${pendingApprovals} 项操作待审批）` : "设置"
          }
          onClick={() => {
            if (notifOpen) setNotifOpen(false);
            setSettingsMenuOpen((v) => !v);
          }}
          className={`flex w-full items-center justify-between gap-2 rounded-xl px-2.5 py-2 text-[13px] font-medium transition-colors ${
            settingsMenuOpen || notifOpen || pathname === "/settings" || pathname === "/notifications"
              ? "bg-accent-tint text-accent-hover dark:text-accent"
              : "text-ink-2 hover:bg-surface-2 hover:text-ink"
          }`}
        >
          <span className="flex items-center gap-2.5">
            <IconSettings className="h-[18px] w-[18px] shrink-0" />
            <span>设置</span>
          </span>
          {pendingApprovals > 0 ? (
            <span
              aria-hidden
              className="flex h-[18px] min-w-[18px] items-center justify-center rounded-full bg-danger-solid px-1 text-[10.5px] font-semibold leading-none text-on-accent"
            >
              {pendingApprovals}
            </span>
          ) : (
            <span className="font-mono text-[11px] text-ink-3">v{APP_VERSION}</span>
          )}
        </button>
      </div>

      <NotificationsPopover
        open={notifOpen}
        pendingApprovals={pendingApprovals}
        anchorRef={settingsBtnRef}
        onClose={() => setNotifOpen(false)}
      />
    </aside>
  );
}
