/* 命令面板（阶段 4，设计文档 §4）：Ctrl/Cmd+K 打开。
 *
 * 数据源三合一（文档口径）：命令注册表（useHotkeys.buildCommands）+
 * 会话列表（chatStore）+ 项目对象/产物检索（沿用 WorkspaceSearch 的
 * /api/project/search 与 /api/search 管线，180ms 防抖）。
 * 模糊匹配走 paletteModel（fuse.js）；↑↓ 选择、Enter 执行、Esc 关闭。
 * 开关状态在 uiStore.paletteOpen —— 全局 Ctrl+K 由 useHotkeys 统一分发。
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/lib/api";
import { sessionDisplayTitle } from "@/components/chat/sessionSearch";
import {
  mergeArtifactHits,
  searchHitPath,
  type ArtifactRow,
  type SearchHit,
} from "./workspaceSearchModel";
import { filterItems } from "./paletteModel";
import { visibleCommands, go } from "@/hooks/useHotkeys";
import { useChatStore } from "@/stores/chatStore";
import { useUiStore } from "@/stores/uiStore";

interface UnifiedSearchSession {
  id: string;
  title?: string | null;
  updated_at?: number | string | null;
}

interface UnifiedSearchTask {
  id: string;
  query?: string | null;
  title?: string | null;
  status?: string | null;
  mode?: string | null;
}

interface UnifiedSearchResponse {
  sessions?: UnifiedSearchSession[];
  tasks?: UnifiedSearchTask[];
  artifacts?: ArtifactRow[];
}

interface PaletteEntry {
  id: string;
  title: string;
  detail?: string;
  hotkey?: string;
  kind: "command" | "session" | "hit";
  badge?: string;
  run(): void;
}

const KIND_LABELS: Record<PaletteEntry["kind"], string> = {
  command: "命令",
  session: "会话",
  hit: "项目",
};

export function CommandPalette() {
  const open = useUiStore((s) => s.paletteOpen);
  const setOpen = useUiStore((s) => s.setPaletteOpen);
  const sessions = useChatStore((s) => s.sessions);
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [highlight, setHighlight] = useState(0);
  const listRef = useRef<HTMLDivElement | null>(null);

  // 关闭即清空查询态，下次打开是干净的默认视图
  useEffect(() => {
    if (!open) {
      setQuery("");
      setHits([]);
      setHighlight(0);
    }
  }, [open]);

  // 统一检索：≥2 字符防抖 180ms，走 GET /api/search?scope=all&q=...
  useEffect(() => {
    if (!open || query.trim().length < 2) {
      setHits([]);
      return;
    }
    let cancelled = false;
    const timer = window.setTimeout(() => {
      const q = encodeURIComponent(query.trim());
      void api
        .get<UnifiedSearchResponse>(`/api/search?scope=all&q=${q}&limit=20`)
        .then((res) => {
          if (cancelled) return;
          const base: SearchHit[] = [];
          for (const s of res?.sessions ?? []) {
            if (!s?.id) continue;
            const title = (s.title || "").trim() || s.id;
            base.push({
              kind: "session",
              id: s.id,
              title,
              detail: `会话 · ${s.id}`,
              sessionId: s.id,
            });
          }
          for (const t of res?.tasks ?? []) {
            if (!t?.id) continue;
            const title = (t.title || t.query || "").trim() || t.id;
            base.push({
              kind: "task",
              id: t.id,
              title,
              detail: [t.status, t.id].filter(Boolean).join(" · "),
            });
          }
          const artifacts = Array.isArray(res?.artifacts) ? res.artifacts : [];
          setHits(mergeArtifactHits(base, artifacts, 20));
        })
        .catch(() => {
          if (!cancelled) setHits([]);
        });
    }, 180);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [open, query]);

  // 条目装配：命令 + 会话 + 检索命中，统一走 filterItems 模糊过滤
  const entries = useMemo<PaletteEntry[]>(() => {
    const cmds: PaletteEntry[] = visibleCommands().map((c) => ({
      id: c.id,
      title: c.title,
      hotkey: c.hotkey,
      kind: "command",
      run: c.run,
    }));
    const activeSessions = sessions.filter((s) => !s.archived);
    const localSessionIds = new Set(activeSessions.map((s) => s.id));
    const sess: PaletteEntry[] = activeSessions.map((s) => ({
      id: `session:${s.id}`,
      title: sessionDisplayTitle(s),
      detail: "跳转到该会话",
      kind: "session",
      run: () => go(`/chat/${encodeURIComponent(s.id)}`),
    }));
    const searchHits: PaletteEntry[] = [];
    for (const h of hits) {
      if (h.kind === "session") {
        if (localSessionIds.has(h.id)) continue;
        searchHits.push({
          id: `hit:session-${h.id}`,
          title: h.title || h.id,
          detail: h.detail || h.id,
          kind: "session",
          run: () => go(`/chat/${encodeURIComponent(h.sessionId || h.id)}`),
        });
        continue;
      }
      searchHits.push({
        id: `hit:${h.kind}-${h.id}`,
        title: h.title || h.id,
        detail: h.detail || h.id,
        kind: "hit",
        badge: h.kind === "task" ? "任务" : h.kind === "artifact_file" ? "产物" : undefined,
        run: () =>
          go(
            h.kind === "artifact_file" && !h.sessionId
              ? "/artifacts"
              : searchHitPath(h),
          ),
      });
    }
    return filterItems([...cmds, ...sess, ...searchHits], query);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, hits, sessions]);

  // 候选集变化后高亮回位，避免越界
  useEffect(() => {
    setHighlight(0);
  }, [query, entries.length]);

  // 高亮项滚入可视区（jsdom 等环境无 scrollIntoView，需守卫）
  useEffect(() => {
    const el = listRef.current
      ?.querySelector<HTMLElement>(`[data-entry-index="${highlight}"]`);
    if (el && typeof el.scrollIntoView === "function") {
      el.scrollIntoView({ block: "nearest" });
    }
  }, [highlight]);

  if (!open) return null;

  const choose = (entry: PaletteEntry) => {
    entry.run();
    setOpen(false);
  };

  const onKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Escape") {
      event.preventDefault();
      // 只关面板，不落进全局 Esc 分发（useHotkeys 的 overlay.close 会再关一次
      // 下层抽屉——这里是面板最上层，关一次即止）。
      event.stopPropagation();
      setOpen(false);
      return;
    }
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const delta = event.key === "ArrowDown" ? 1 : -1;
      setHighlight((cur) => {
        if (entries.length === 0) return 0;
        return (cur + delta + entries.length) % entries.length;
      });
      return;
    }
    // isComposing 守卫：中文/日文输入法回车用于上屏候选，不应执行条目
    if (event.key === "Enter" && !event.nativeEvent.isComposing) {
      event.preventDefault();
      const entry = entries[highlight];
      if (entry) choose(entry);
    }
  };

  return (
    <div
      className="fixed inset-0 z-40 bg-ink/20 p-4 backdrop-blur-[2px]"
      data-testid="command-palette"
      // 遮罩按 mousedown 关闭：面板内拖选文本后松手落到遮罩上不会误关（UI-3）
      onMouseDown={() => setOpen(false)}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="命令面板"
        className="mx-auto mt-[8vh] w-full max-w-2xl overflow-hidden rounded-2xl border border-edge bg-surface shadow-composer"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <input
          autoFocus
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={onKeyDown}
          placeholder="搜索命令、会话与项目对象…（↑↓ 选择，Enter 执行，Esc 关闭）"
          className="w-full border-b border-edge bg-transparent px-4 py-3.5 text-sm outline-none placeholder:text-ink-3"
        />
        <div ref={listRef} className="max-h-96 overflow-y-auto p-2">
          {entries.length === 0 ? (
            <div className="p-6 text-center text-xs text-ink-3">没有匹配的命令或对象</div>
          ) : (
            entries.map((entry, i) => (
              <button
                type="button"
                key={entry.id}
                data-entry-index={i}
                onClick={() => choose(entry)}
                onMouseEnter={() => setHighlight(i)}
                className={`flex w-full items-start gap-3 rounded-xl px-3 py-2 text-left transition-colors ${
                  i === highlight ? "bg-surface-2" : ""
                }`}
              >
                <span className="mt-0.5 rounded-md bg-accent-tint px-1.5 py-0.5 text-[11px] font-medium text-accent">
                  {entry.badge ?? KIND_LABELS[entry.kind]}
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[13px] font-medium text-ink">{entry.title}</span>
                  {entry.detail && (
                    <span className="mt-0.5 block truncate text-[11px] text-ink-3">
                      {entry.detail}
                    </span>
                  )}
                </span>
                {entry.hotkey && (
                  <kbd className="shrink-0 rounded-md border border-edge bg-surface-2 px-1.5 py-0.5 font-mono text-[11px] text-ink-2">
                    {entry.hotkey}
                  </kbd>
                )}
              </button>
            ))
          )}
        </div>
      </div>
    </div>
  );
}
