import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useEscapeStack } from "@/hooks/useEscapeStack";
import { api } from "@/lib/api";
import { formatRelative } from "@/lib/format";

export interface NotificationItem {
  id: string;
  kind: string;
  title: string;
  message: string;
  object_type?: string | null;
  object_id?: string | null;
  read_at?: number | null;
  created_at: number;
}

function objectLink(objectType: string | null | undefined, objectId: string | null | undefined): string | null {
  if (!objectId) return null;
  const kind = (objectType || "").toLowerCase();
  if (kind.includes("session") || kind.includes("chat")) {
    return `/chat/${encodeURIComponent(objectId)}`;
  }
  if (kind.includes("artifact")) return "/artifacts";
  if (kind.includes("analysis")) return "/analysis";
  if (kind.includes("task") || kind.includes("job") || kind.includes("run") || kind.includes("approval")) {
    return "/runs";
  }
  return null;
}

/** 侧栏铃铛通知浮层（Task 1）：展示最新通知与待审批摘要，保留 `/notifications` 路由兜底。 */
export function NotificationsPopover({
  open,
  pendingApprovals = 0,
  anchorRef,
  onClose,
}: {
  open: boolean;
  pendingApprovals?: number;
  anchorRef?: React.RefObject<HTMLButtonElement | null>;
  onClose: () => void;
}) {
  const [items, setItems] = useState<NotificationItem[]>([]);
  const [loading, setLoading] = useState(false);
  const panelRef = useRef<HTMLDivElement>(null);

  useEscapeStack(open, onClose);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const list = await api.get<NotificationItem[]>("/api/notifications?limit=20");
      setItems(Array.isArray(list) ? list : []);
    } catch {
      setItems([]);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (open) void refresh();
  }, [open, refresh]);

  useEffect(() => {
    if (!open) return;
    const onDown = (ev: MouseEvent) => {
      const target = ev.target as Node;
      if (panelRef.current?.contains(target)) return;
      if (anchorRef?.current?.contains(target)) return;
      onClose();
    };
    window.addEventListener("mousedown", onDown);
    return () => window.removeEventListener("mousedown", onDown);
  }, [open, anchorRef, onClose]);

  if (!open) return null;

  async function markRead(id: string) {
    try {
      await api.post(`/api/notifications/${encodeURIComponent(id)}/read`);
      setItems((cur) => cur.map((n) => (n.id === id ? { ...n, read_at: Date.now() / 1000 } : n)));
    } catch {
      /* 忽略瞬时错误 */
    }
  }

  const unreadCount = items.filter((n) => !n.read_at).length;

  return (
    <div
      ref={panelRef}
      role="dialog"
      aria-label="通知浮层"
      data-testid="notifications-popover"
      className="fixed bottom-14 left-3 z-40 flex max-h-[70vh] w-80 flex-col overflow-hidden rounded-2xl border border-edge bg-surface shadow-2xl sm:w-96 lg:bottom-3 lg:left-[260px]"
    >
      <div className="flex items-center justify-between border-b border-edge px-4 py-3">
        <div className="flex items-center gap-2">
          <h2 className="text-[14px] font-semibold text-ink">通知中心</h2>
          {unreadCount > 0 && (
            <span className="rounded-full bg-accent-tint px-1.5 py-0.5 text-[11px] font-medium text-accent-hover dark:text-accent">
              {unreadCount} 未读
            </span>
          )}
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => void refresh()}
            className="rounded-md px-2 py-1 text-[11px] text-ink-3 transition-colors hover:bg-surface-2 hover:text-ink"
          >
            刷新
          </button>
          <Link
            to="/notifications"
            onClick={onClose}
            className="text-[11px] font-medium text-accent hover:underline"
          >
            全部 →
          </Link>
        </div>
      </div>

      {pendingApprovals > 0 && (
        <div className="border-b border-warn/20 bg-warn/10 px-4 py-2 text-[12px] text-warn">
          当前有 {pendingApprovals} 项操作等待审批，请前往对话或任务页处理。
        </div>
      )}

      <div className="min-h-0 flex-1 space-y-1.5 overflow-y-auto p-3">
        {loading && items.length === 0 ? (
          <div className="py-8 text-center text-xs text-ink-3">加载通知中…</div>
        ) : items.length === 0 ? (
          <div className="py-8 text-center text-xs text-ink-3">暂无通知</div>
        ) : (
          items.map((item) => {
            const href = objectLink(item.object_type, item.object_id);
            return (
              <div
                key={item.id}
                className={`rounded-xl border p-3 transition-colors ${
                  item.read_at
                    ? "border-edge bg-canvas/50"
                    : "border-accent/35 bg-accent-tint/20"
                }`}
              >
                <div className="flex items-start gap-2">
                  <span
                    className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${
                      item.read_at ? "bg-ink-3/50" : "bg-accent"
                    }`}
                  />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-[12px] font-medium text-ink">
                        {item.title}
                      </span>
                      <span className="shrink-0 text-[11px] text-ink-3">
                        {formatRelative(item.created_at)}
                      </span>
                    </div>
                    <p className="mt-0.5 line-clamp-2 text-[12px] text-ink-2">
                      {item.message}
                    </p>
                    <div className="mt-1.5 flex items-center gap-2 text-[11px]">
                      {href && (
                        <Link
                          to={href}
                          onClick={onClose}
                          className="text-accent hover:underline"
                        >
                          查看来源 →
                        </Link>
                      )}
                      {!item.read_at && (
                        <button
                          type="button"
                          onClick={() => void markRead(item.id)}
                          className="ml-auto rounded border border-edge px-1.5 py-0.5 text-[11px] text-ink-2 hover:border-accent/50"
                        >
                          标为已读
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}
