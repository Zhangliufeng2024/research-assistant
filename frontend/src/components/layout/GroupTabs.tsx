/* 聚合组页内二级 tab 条（极简版）：主区只留 3~4 个核心 tab，
 * 二线审计/专家视图收纳在右侧「更多」下拉菜单与 Ctrl+K 命令面板。
 */
import { useEffect, useRef, useState } from "react";
import { NavLink, useLocation, useNavigate } from "react-router-dom";
import { useUiStore } from "@/stores/uiStore";
import { isPathWithin, type GroupLayoutDef } from "./navModel";

const itemCls = ({ isActive }: { isActive: boolean }) =>
  `rounded-lg px-3 py-1.5 text-[13px] font-medium transition-all duration-150 ${
    isActive
      ? "bg-accent-tint text-accent font-semibold ring-1 ring-accent/15"
      : "text-ink-2 hover:bg-surface-2 hover:text-ink"
  }`;

export function GroupTabs({ layout }: { layout: GroupLayoutDef }) {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const setPaletteOpen = useUiStore((s) => s.setPaletteOpen);
  const [moreOpen, setMoreOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setMoreOpen(false);
  }, [pathname]);

  useEffect(() => {
    if (!moreOpen) return;
    const onDown = (ev: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(ev.target as Node)) {
        setMoreOpen(false);
      }
    };
    window.addEventListener("mousedown", onDown);
    return () => window.removeEventListener("mousedown", onDown);
  }, [moreOpen]);

  const overflow = layout.overflowTabs ?? [];
  const overflowActive = overflow.find((t) => isPathWithin(pathname, [t.to]));

  return (
    <nav
      aria-label="分组页内导航"
      className="sticky top-0 z-10 flex h-[52px] shrink-0 items-center gap-1 border-b border-edge/80 bg-canvas/85 px-6 backdrop-blur-md group-data-[sidebar-expand=1]/main:pl-14"
    >
      {layout.tabs.map((tab) => (
        <NavLink key={tab.to} to={tab.to} end={tab.end} className={itemCls}>
          {tab.label}
        </NavLink>
      ))}

      {overflow.length > 0 && (
        <div ref={menuRef} className="relative ml-1">
          <button
            type="button"
            onClick={() => setMoreOpen((v) => !v)}
            aria-expanded={moreOpen}
            className={`flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-[12px] font-medium transition-colors ${
              overflowActive
                ? "bg-accent-tint text-accent-hover dark:text-accent"
                : "text-ink-3 hover:bg-surface-2 hover:text-ink"
            }`}
          >
            <span>{overflowActive ? overflowActive.label : "更多"}</span>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75"
              strokeLinecap="round" strokeLinejoin="round" className="h-3 w-3" aria-hidden>
              <path d="m6 9 6 6 6-6" />
            </svg>
          </button>
          {moreOpen && (
            <div className="absolute left-0 top-full z-30 mt-1.5 w-40 overflow-hidden rounded-xl border border-edge bg-surface p-1 shadow-card">
              {overflow.map((tab) => {
                const active = isPathWithin(pathname, [tab.to]);
                return (
                  <button
                    key={tab.to}
                    type="button"
                    onClick={() => {
                      setMoreOpen(false);
                      navigate(tab.to);
                    }}
                    className={`flex w-full items-center rounded-lg px-2.5 py-1.5 text-left text-[12px] transition-colors ${
                      active
                        ? "bg-accent-tint font-medium text-accent-hover dark:text-accent"
                        : "text-ink-2 hover:bg-surface-2 hover:text-ink"
                    }`}
                  >
                    {tab.label}
                  </button>
                );
              })}
            </div>
          )}
        </div>
      )}

      <button
        type="button"
        onClick={() => setPaletteOpen(true)}
        className="ml-auto hidden items-center gap-2.5 rounded-xl border border-edge bg-surface px-3 py-1.5 text-[12px] text-ink-3 shadow-2xs transition-all hover:border-accent/40 hover:text-ink sm:flex"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75"
          strokeLinecap="round" className="h-3.5 w-3.5 text-ink-3" aria-hidden>
          <circle cx="11" cy="11" r="7" />
          <path d="m20 20-3.5-3.5" />
        </svg>
        <span>搜索或跳转…</span>
        <kbd className="rounded-md border border-edge bg-surface-2 px-1.5 py-px font-mono text-[10px] font-medium text-ink-2">
          Ctrl K
        </kbd>
      </button>
    </nav>
  );
}
