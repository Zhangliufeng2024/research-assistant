import { Link } from "react-router-dom";

/* ---------- 来源会话回链（对话↔任务互链） ---------- */

/** 任务卡上的来源会话链接；无来源（旧任务）不渲染。 */
export function SourceSessionLink({ sessionId }: { sessionId?: string | null }) {
  if (!sessionId) return null;
  return (
    <Link
      to={`/chat/${encodeURIComponent(sessionId)}`}
      title="打开派生本任务的来源对话"
      className="inline-flex items-center gap-0.5 rounded-md bg-accent-tint px-1.5 py-0.5 text-[11px] font-medium text-accent-hover transition-colors hover:bg-accent-tint/70 dark:text-accent"
    >
      <svg
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
        className="h-2.5 w-2.5"
        aria-hidden
      >
        <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2Z" />
      </svg>
      来源对话
    </Link>
  );
}
