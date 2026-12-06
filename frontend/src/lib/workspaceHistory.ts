const RECENT_WORKSPACES_KEY = "ra.recent-workspaces.v1";
const MAX_WORKSPACES = 5;

export interface RecentWorkspace {
  root: string;
  name: string;
}

function normalizeRoot(root: string): string {
  return root.trim().replace(/[\\/]+$/, "").toLowerCase();
}

export function loadRecentWorkspaces(): RecentWorkspace[] {
  try {
    const raw = globalThis.localStorage?.getItem(RECENT_WORKSPACES_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    const seen = new Set<string>();
    const out: RecentWorkspace[] = [];
    for (const item of parsed) {
      if (!item || typeof item !== "object") continue;
      const root = typeof item.root === "string" ? item.root.trim() : "";
      const name = typeof item.name === "string" ? item.name.trim() : "";
      if (!root || !name) continue;
      const key = normalizeRoot(root);
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({ root, name });
      if (out.length >= MAX_WORKSPACES) break;
    }
    return out;
  } catch {
    return [];
  }
}

export function recordRecentWorkspace(ws: RecentWorkspace): RecentWorkspace[] {
  const root = ws.root.trim();
  const name = ws.name.trim();
  if (!root || !name) return loadRecentWorkspaces();

  const existing = loadRecentWorkspaces();
  const key = normalizeRoot(root);
  const next: RecentWorkspace[] = [{ root, name }];
  for (const item of existing) {
    if (normalizeRoot(item.root) === key) continue;
    next.push(item);
    if (next.length >= MAX_WORKSPACES) break;
  }
  try {
    globalThis.localStorage?.setItem(RECENT_WORKSPACES_KEY, JSON.stringify(next));
  } catch {
    /* 隐私模式或无 storage 时忽略 */
  }
  return next;
}
