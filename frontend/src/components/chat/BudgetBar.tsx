import { formatDuration, formatTokens } from "@/lib/format";
import type { BudgetSnapshot } from "@/lib/types";

function Chip({
  label,
  value,
  title,
  tone = "neutral",
}: {
  label: string;
  value: string;
  title?: string;
  tone?: "neutral" | "warn" | "danger";
}) {
  const toneCls =
    tone === "danger"
      ? "bg-danger/10 text-danger"
      : tone === "warn"
        ? "bg-warn/10 text-warn"
        : "bg-surface-2 text-ink-2";
  return (
    <span
      title={title}
      className={`inline-flex items-center gap-1 rounded-lg px-2 py-1 font-mono text-[11px] ${toneCls}`}
    >
      <span className="opacity-70">{label}</span>
      {value}
    </span>
  );
}

function usageTone(used: number, limit: number | null | undefined): "neutral" | "warn" | "danger" {
  if (!limit || limit <= 0) return "neutral";
  const ratio = used / limit;
  if (ratio >= 0.9) return "danger";
  if (ratio >= 0.75) return "warn";
  return "neutral";
}

/** 预算状态条：token / 费用 / 回合 / 用时；显示实际限额与预警色，上限不可执行时给 ⚠ 提示。 */
export function BudgetBar({ budget }: { budget: BudgetSnapshot }) {
  const limits = (budget.limits || {}) as Record<string, number | null>;
  const capSet = !!limits.max_cost_usd;
  const enforceable = budget.cost_cap_enforceable !== false;
  const totalTokens = Number(budget.total_tokens ?? 0);
  const maxTokens = limits.max_total_tokens;
  const turns = Number(budget.turns ?? 0);
  const maxTurns = limits.max_turns;

  const tokValue = maxTokens
    ? `${formatTokens(totalTokens)}/${formatTokens(maxTokens)}`
    : formatTokens(totalTokens);
  const turnValue = maxTurns ? `${turns}/${maxTurns}` : String(turns);

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <Chip
        label="tok"
        value={tokValue}
        tone={usageTone(totalTokens, maxTokens)}
        title={maxTokens ? `已用 ${totalTokens.toLocaleString()} / 上限 ${maxTokens.toLocaleString()} tokens` : "总 token 数"}
      />
      <Chip
        label="$"
        value={String(budget.cost_usd ?? "0")}
        title={capSet && !enforceable ? "已设费用上限，但当前模型价格未知，无法强制执行" : "累计费用（USD）"}
      />
      {capSet && !enforceable && (
        <span
          title="已设费用上限，但当前模型价格未知，无法强制执行"
          className="text-[13px] leading-none text-warn"
        >
          ⚠
        </span>
      )}
      <Chip
        label="轮"
        value={turnValue}
        tone={usageTone(turns, maxTurns)}
        title={maxTurns ? `已执行 ${turns} / 上限 ${maxTurns} 轮` : "agent 回合数"}
      />
      <Chip label="⏱" value={formatDuration(budget.elapsed_seconds)} title="运行用时" />
    </div>
  );
}
