/* 会话滚动锚点持久化（从 ChatView 抽出，工程债拆分 2026-08-31）。
 * 仅非贴底（用户上翻过）时记录 scrollTop；切走/重进恢复。 */
import { useEffect, useRef } from "react";
import { notifyPinnedScrollRestore } from "@/hooks/usePinnedScroll";
import type { ChatState } from "@/lib/types";
import { useSessionStore } from "@/stores/sessionStore";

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

  const applyRestore = (el: HTMLElement, anchor: number) => {
    el.scrollTop = anchor;
    if (restoreRef.current) {
      restoreRef.current(anchor);
    } else {
      notifyPinnedScrollRestore(el, anchor);
    }
  };

  useEffect(() => {
    const el = containerRef.current;
    if (!el || !sidForAnchor) return;
    let raf = 0;
    const onScroll = () => {
      if (raf) return;
      raf = requestAnimationFrame(() => {
        raf = 0;
        if (pendingAnchorSidRef.current === sidForAnchor) return;
        const store = useSessionStore.getState();
        if (pinnedRef.current || el.scrollTop <= 0) {
          if (store.getAnchor(sidForAnchor) !== 0) {
            store.setAnchor(sidForAnchor, 0);
          }
        } else {
          store.setAnchor(sidForAnchor, el.scrollTop);
        }
      });
    };
    el.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      el.removeEventListener("scroll", onScroll);
      if (raf) cancelAnimationFrame(raf);
    };
  }, [sidForAnchor, containerRef]);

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
