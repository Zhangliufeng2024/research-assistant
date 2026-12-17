/* 会话滚动锚点持久化（从 ChatView 抽出，工程债拆分 2026-08-31）。
 * 仅非贴底（用户上翻过）时记录 scrollTop；切走/重进恢复。
 * 对 localStorage 持久化做 300ms 防抖，并限制最大条目数上限。 */
import { useEffect, useRef, useState } from "react";
import { notifyPinnedScrollRestore } from "@/hooks/usePinnedScroll";
import type { ChatState } from "@/lib/types";
import { useSessionStore } from "@/stores/sessionStore";

const ANCHOR_DEBOUNCE_MS = 300;
const MAX_ANCHOR_ENTRIES = 50;

function writeAnchorBounded(sid: string, top: number): void {
  const store = useSessionStore.getState();
  if (store.getAnchor(sid) === top) return;
  store.setAnchor(sid, top);
  const keys = Object.keys(useSessionStore.getState().anchors);
  if (keys.length > MAX_ANCHOR_ENTRIES) {
    const excess = keys.length - MAX_ANCHOR_ENTRIES;
    const pruned = { ...useSessionStore.getState().anchors };
    let removed = 0;
    for (const k of keys) {
      if (k === sid) continue;
      delete pruned[k];
      removed += 1;
      if (removed >= excess) break;
    }
    useSessionStore.setState({ anchors: pruned });
  }
}

export function useChatScrollAnchors(
  active: boolean,
  chat: ChatState,
  containerRef: React.RefObject<HTMLElement | null>,
  pinned: boolean,
  onRestorePosition?: (top: number) => void,
) {
  const sidForAnchor = chat.sessionId;
  const pinnedRef = useRef(pinned);
  pinnedRef.current = pinned;
  const restoreRef = useRef(onRestorePosition);
  restoreRef.current = onRestorePosition;
  const pendingAnchorSidRef = useRef<string | null>(null);

  // 容器可能延迟挂载（首屏空会话不渲染 MessageList）：跟踪元素出现/卸载，
  // 驱动下方滚动监听 effect 重新绑定（与 usePinnedScroll 的 callback ref 方案同源）。
  const [containerEl, setContainerEl] = useState<HTMLElement | null>(
    () => containerRef.current,
  );
  useEffect(() => {
    const el = containerRef.current;
    if (el !== containerEl) setContainerEl(el);
  });

  const applyRestore = (el: HTMLElement, anchor: number) => {
    el.scrollTop = anchor;
    if (restoreRef.current) {
      restoreRef.current(anchor);
    } else {
      notifyPinnedScrollRestore(el, anchor);
    }
  };

  useEffect(() => {
    const el = containerEl;
    if (!el || !sidForAnchor) return;
    let raf = 0;
    let debounceTimer: ReturnType<typeof setTimeout> | null = null;
    let pendingTop: number | null = null;

    const flushAnchor = () => {
      if (debounceTimer !== null) {
        clearTimeout(debounceTimer);
        debounceTimer = null;
      }
      if (pendingTop !== null) {
        const top = pendingTop;
        pendingTop = null;
        writeAnchorBounded(sidForAnchor, top);
      }
    };

    const onScroll = () => {
      if (raf) return;
      raf = requestAnimationFrame(() => {
        raf = 0;
        if (pendingAnchorSidRef.current === sidForAnchor) return;
        if (pinnedRef.current || el.scrollTop <= 0) {
          if (debounceTimer !== null) {
            clearTimeout(debounceTimer);
            debounceTimer = null;
          }
          pendingTop = null;
          writeAnchorBounded(sidForAnchor, 0);
        } else {
          pendingTop = el.scrollTop;
          if (debounceTimer !== null) clearTimeout(debounceTimer);
          debounceTimer = setTimeout(flushAnchor, ANCHOR_DEBOUNCE_MS);
        }
      });
    };
    el.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      el.removeEventListener("scroll", onScroll);
      if (raf) cancelAnimationFrame(raf);
      flushAnchor();
    };
  }, [sidForAnchor, containerEl]);

  const prevPinnedRef = useRef(pinned);
  const prevSidRef = useRef(sidForAnchor);
  useEffect(() => {
    const sameSession = prevSidRef.current === sidForAnchor;
    const becamePinned = !prevPinnedRef.current && pinned;
    prevSidRef.current = sidForAnchor;
    prevPinnedRef.current = pinned;
    if (
      sameSession &&
      becamePinned &&
      sidForAnchor &&
      pendingAnchorSidRef.current !== sidForAnchor
    ) {
      const store = useSessionStore.getState();
      if (store.getAnchor(sidForAnchor) !== 0) {
        store.setAnchor(sidForAnchor, 0);
      }
    }
  }, [pinned, sidForAnchor]);

  useEffect(() => {
    if (!active || !sidForAnchor) return;
    const el = containerRef.current;
    const anchor = useSessionStore.getState().getAnchor(sidForAnchor);
    if (el && anchor > 0) {
      applyRestore(el, anchor);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active]);

  useEffect(() => {
    if (
      sidForAnchor &&
      useSessionStore.getState().getAnchor(sidForAnchor) > 0
    ) {
      pendingAnchorSidRef.current = sidForAnchor;
    } else {
      pendingAnchorSidRef.current = null;
    }
  }, [sidForAnchor]);

  useEffect(() => {
    const pending = pendingAnchorSidRef.current;
    if (!pending || pending !== chat.sessionId || chat.items.length === 0) return;
    const el = containerRef.current;
    const anchor = useSessionStore.getState().getAnchor(pending);
    if (el && anchor > 0) {
      applyRestore(el, anchor);
    }
    pendingAnchorSidRef.current = null;
  }, [chat.items, chat.sessionId, containerRef]);
}
