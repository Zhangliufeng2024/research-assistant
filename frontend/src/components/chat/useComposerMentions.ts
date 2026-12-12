import { useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import { useEscapeStack } from "@/hooks/useEscapeStack";
import { NEW_DRAFT_KEY, useSessionStore } from "@/stores/sessionStore";

export interface MentionSourceItem {
  id: string;
  name: string;
  kind?: string;
}

export interface MentionClaimItem {
  id: string;
  text: string;
  status?: string;
}

export interface MentionCandidate {
  key: string;
  kind: "source" | "claim";
  label: string;
  sublabel: string;
  insertText: string;
}

export interface MentionTrigger {
  start: number;
  end: number;
  query: string;
}

export const DRAFT_DEBOUNCE_MS = 300;
const MAX_DRAFT_ENTRIES = 50;

export function writeDraftBounded(key: string | null, value: string): void {
  const store = useSessionStore.getState();
  store.setDraft(key, value);
  const drafts = useSessionStore.getState().drafts;
  const keys = Object.keys(drafts);
  if (keys.length > MAX_DRAFT_ENTRIES) {
    const activeKey = key ?? NEW_DRAFT_KEY;
    const excess = keys.length - MAX_DRAFT_ENTRIES;
    const pruned = { ...drafts };
    let removed = 0;
    for (const k of keys) {
      if (k === activeKey) continue;
      delete pruned[k];
      removed += 1;
      if (removed >= excess) break;
    }
    useSessionStore.setState({ drafts: pruned });
  }
}

export function detectMentionTrigger(
  text: string,
  cursorPos: number | null,
): MentionTrigger | null {
  const pos = cursorPos === null ? text.length : Math.max(0, Math.min(cursorPos, text.length));
  const prefix = text.slice(0, pos);
  const match = prefix.match(/(?:^|\s)@([^\s@]*)$/);
  if (!match) return null;
  const query = match[1] ?? "";
  const atOffset = prefix.lastIndexOf("@");
  if (atOffset < 0) return null;
  return { start: atOffset, end: pos, query };
}

export function useComposerMentions(params: {
  value: string;
  menuActive: boolean;
  onInsertMention: (nextValue: string, nextCursor: number) => void;
}) {
  const { value, menuActive, onInsertMention } = params;
  const [cursorPos, setCursorPos] = useState<number | null>(null);
  const [mentionDismissed, setMentionDismissed] = useState(false);
  const [mentionIdx, setMentionIdx] = useState(0);
  const [mentionSources, setMentionSources] = useState<MentionSourceItem[]>([]);
  const [mentionClaims, setMentionClaims] = useState<MentionClaimItem[]>([]);
  const [mentionLoading, setMentionLoading] = useState(false);

  const mentionTrigger = useMemo(
    () => (mentionDismissed ? null : detectMentionTrigger(value, cursorPos)),
    [mentionDismissed, value, cursorPos],
  );
  const mentionActive = mentionTrigger !== null && !menuActive;

  useEffect(() => {
    if (!mentionActive) return;
    let cancelled = false;
    const fetchMentions = () => {
      setMentionLoading(true);
      Promise.all([
        api.get<MentionSourceItem[]>("/api/sources").catch(() => [] as MentionSourceItem[]),
        api.get<MentionClaimItem[]>("/api/research/claims").catch(() => [] as MentionClaimItem[]),
      ])
        .then(([srcs, clms]) => {
          if (cancelled) return;
          setMentionSources(Array.isArray(srcs) ? srcs : []);
          setMentionClaims(Array.isArray(clms) ? clms : []);
        })
        .finally(() => {
          if (!cancelled) setMentionLoading(false);
        });
    };
    fetchMentions();
    const onSourcesUpdated = () => fetchMentions();
    window.addEventListener("ra:sources-updated", onSourcesUpdated);
    return () => {
      cancelled = true;
      window.removeEventListener("ra:sources-updated", onSourcesUpdated);
    };
  }, [mentionActive]);

  const mentionCandidates = useMemo<MentionCandidate[]>(() => {
    if (!mentionTrigger) return [];
    const q = mentionTrigger.query.trim().toLowerCase();
    const out: MentionCandidate[] = [];
    for (const s of mentionSources) {
      if (!s?.name) continue;
      if (q && !s.name.toLowerCase().includes(q)) continue;
      out.push({
        key: `source:${s.id}`,
        kind: "source",
        label: s.name,
        sublabel: `资料 · ${(s.kind || "file").toUpperCase()}`,
        insertText: `@[source:${s.name}]`,
      });
    }
    for (const c of mentionClaims) {
      if (!c?.text) continue;
      if (q && !c.text.toLowerCase().includes(q)) continue;
      const short = c.text.length > 60 ? `${c.text.slice(0, 60)}…` : c.text;
      out.push({
        key: `claim:${c.id}`,
        kind: "claim",
        label: short,
        sublabel: `研究主张 · ${c.status || "proposed"}`,
        insertText: `@[claim:${short}]`,
      });
    }
    return out.slice(0, 12);
  }, [mentionTrigger, mentionSources, mentionClaims]);

  const activeMentionIdx =
    mentionCandidates.length > 0 ? mentionIdx % mentionCandidates.length : 0;

  useEscapeStack(mentionActive, () => setMentionDismissed(true));

  function applyMention(candidate: MentionCandidate) {
    if (!mentionTrigger) return;
    const before = value.slice(0, mentionTrigger.start);
    const after = value.slice(mentionTrigger.end);
    const nextValue = `${before}${candidate.insertText} ${after}`;
    const nextCursor = before.length + candidate.insertText.length + 1;
    setMentionDismissed(false);
    setMentionIdx(0);
    setCursorPos(nextCursor);
    onInsertMention(nextValue, nextCursor);
  }

  function handleMentionKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>): boolean {
    if (!mentionActive) return false;
    if (e.key === "ArrowDown" && mentionCandidates.length > 0) {
      e.preventDefault();
      setMentionIdx((i) => (i + 1) % mentionCandidates.length);
      return true;
    }
    if (e.key === "ArrowUp" && mentionCandidates.length > 0) {
      e.preventDefault();
      setMentionIdx((i) => (i - 1 + mentionCandidates.length) % mentionCandidates.length);
      return true;
    }
    if (
      mentionCandidates.length > 0 &&
      (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing))
    ) {
      e.preventDefault();
      applyMention(mentionCandidates[activeMentionIdx]!);
      return true;
    }
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      setMentionDismissed(true);
      return true;
    }
    return false;
  }

  function resetMentionOnInput(selectionStart: number | null) {
    setCursorPos(selectionStart);
    setMentionDismissed(false);
    setMentionIdx(0);
  }

  return {
    mentionActive,
    mentionLoading,
    mentionCandidates,
    activeMentionIdx,
    setMentionIdx,
    setCursorPos,
    applyMention,
    handleMentionKeyDown,
    resetMentionOnInput,
  };
}
