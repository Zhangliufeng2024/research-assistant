"""Budget guard: hard caps on tokens, cost, turns, and wall-clock time.

The agent loop consults :class:`BudgetGuard` before every LLM call. A hard
breach raises :class:`BudgetExceededError`, which the loop converts into a
graceful stop (state is saved; artifacts written so far are kept).

Environment variables:
    RA_MAX_COST_USD      float  Hard spend cap in USD (0/absent = unlimited)
    RA_MAX_TOKENS        int    Cap on total tokens (in+out, cache excluded)
    RA_MAX_TURNS         int    Max LLM call rounds
    RA_MAX_WALL_SECONDS  float  Max wall-clock seconds for the run

Prices are approximate USD per million tokens; unknown models are priced at
zero with a warning so cost tracking degrades gracefully instead of lying.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field

from ..llm.base import LLMResponse

LOG = logging.getLogger(__name__)

#: USD per million tokens: {"input": x, "output": y, "cache_write": z, "cache_read": w}
#:
#: price_for() 取**最长前缀**匹配，所以版本级条目（claude-opus-5）会自然优先于
#: 家族兜底条目（claude-opus），无需依赖字典顺序。
#:
#: 价格数据已收敛到 model_registry（P2-5）：此前价格表与窗口表各自维护，
#: ``gpt-4.1`` 有窗口条目却无价格条目 → 成本恒为 0，预算闸静默失效。
#: 新增/核实模型只改 kernel/model_registry.py。
from .model_registry import PRICES_USD_PER_MTOK, normalize_model_name  # noqa: E402

_DEFAULT_PRICE = {"input": 0.0, "output": 0.0, "cache_write": 0.0, "cache_read": 0.0}
_WARN_FRACTION = 0.8


def price_for(model: str) -> dict[str, float]:
    """Longest-prefix price match for *model*; zero-price default if unknown."""
    low = normalize_model_name(model)
    best_key = ""
    for key in PRICES_USD_PER_MTOK:
        if low.startswith(key) and len(key) > len(best_key):
            best_key = key
    return PRICES_USD_PER_MTOK.get(best_key, _DEFAULT_PRICE)


@dataclass
class BudgetLimits:
    """Hard caps. ``None`` or <=0 means unlimited for that dimension."""

    max_cost_usd: float | None = None
    max_total_tokens: int | None = None
    max_turns: int | None = None
    max_wall_seconds: float | None = None

    @classmethod
    def from_env(cls) -> BudgetLimits:
        """从 RA_MAX_COST_USD / RA_MAX_TOKENS / RA_MAX_TURNS / RA_MAX_WALL_SECONDS 构造。"""
        def _float(name: str) -> float | None:
            raw = os.getenv(name)
            if not raw:
                return None
            try:
                v = float(raw)
            except ValueError:
                return None
            return v if v > 0 else None

        def _int(name: str) -> int | None:
            v = _float(name)
            return int(v) if v is not None else None

        return cls(
            max_cost_usd=_float("RA_MAX_COST_USD"),
            max_total_tokens=_int("RA_MAX_TOKENS"),
            max_turns=_int("RA_MAX_TURNS"),
            max_wall_seconds=_float("RA_MAX_WALL_SECONDS"),
        )

    @property
    def any_limit(self) -> bool:
        """是否配置了任一上限（无上限时预算检查整体跳过）。"""
        return bool(
            self.max_cost_usd or self.max_total_tokens
            or self.max_turns or self.max_wall_seconds
        )


class BudgetExceededError(RuntimeError):
    """Raised when a hard budget limit is breached. Carries a human report."""

    def __init__(self, report: str) -> None:
        super().__init__(report)
        self.report = report


@dataclass
class BudgetState:
    """累计用量快照（token / 花费 / 轮次），由 :class:`BudgetGuard` 维护。"""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0
    turns: int = 0

    @property
    def total_tokens(self) -> int:
        """输入 + 输出 token 总量（缓存增量单列，不计入本口径）。"""
        return self.input_tokens + self.output_tokens


@dataclass
class BudgetVerdict:
    """Result of a budget check."""

    exceeded_reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """未触发任何硬限制时为 True。"""
        return not self.exceeded_reasons


@dataclass
class BudgetReservation:
    """Capacity reserved atomically for one in-flight LLM request."""

    max_output_tokens: int
    reserved_tokens: int = 0
    reserved_cost_usd: float = 0.0
    warnings: list[str] = field(default_factory=list)
    active: bool = True
    model: str = ""
    prices: dict[str, float] = field(default_factory=lambda: dict(_DEFAULT_PRICE))


class BudgetGuard:
    """Accumulates usage and enforces :class:`BudgetLimits`."""

    def __init__(
        self,
        limits: BudgetLimits | None = None,
        model: str = "",
        started_at: float | None = None,
    ) -> None:
        self.limits = limits or BudgetLimits.from_env()
        self.model = model
        self.prices = price_for(model)
        self.state = BudgetState()
        self.started_at = started_at if started_at is not None else time.monotonic()
        if not self.prices.get("input") and not self.prices.get("output"):
            if self.limits.max_cost_usd and self.limits.any_limit:
                LOG.warning(
                    "No price table entry for model %r — cost budget unenforceable", model
                )
        # 未知价格 + 设了成本上限 → 上限无法按美元强制执行（token/轮次/时长上限不受影响）。
        # 快照里如实上报，前端据此显示告示而不是静默展示 $0.00。
        price_known = bool(self.prices.get("input") or self.prices.get("output"))
        self.cost_cap_enforceable = (
            not self.limits.max_cost_usd or price_known
        )
        self._warned: set[str] = set()
        self._lock = threading.Lock()
        self._reserved_turns = 0
        self._reserved_tokens = 0
        self._reserved_cost_usd = 0.0

    def set_model(self, model: str) -> None:
        """Update model metadata and pricing for subsequent reservations."""
        with self._lock:
            self.model = model
            self.prices = price_for(model)
            price_known = bool(
                self.prices.get("input") or self.prices.get("output")
            )
            # 与 __init__ 同口径告警：切换到一个没有价格条目的模型，同样会让
            # 美元上限失去强制力。此前这里静默放行的结果是前端显示 $0.00。
            if not price_known and self.limits.max_cost_usd and self.limits.any_limit:
                LOG.warning(
                    "No price table entry for model %r — cost budget unenforceable", model
                )
            self.cost_cap_enforceable = (
                not self.limits.max_cost_usd or price_known
            )

    # -- accumulation -------------------------------------------------------

    def _record_unlocked(
        self,
        response: LLMResponse,
        *,
        prices: dict[str, float] | None = None,
    ) -> None:
        u = response.usage
        s = self.state
        s.input_tokens += u.input_tokens
        s.output_tokens += u.output_tokens
        s.cache_creation_tokens += u.cache_creation_input_tokens
        s.cache_read_tokens += u.cache_read_input_tokens
        s.turns += 1
        p = prices if prices is not None else self.prices
        s.cost_usd += (
            u.input_tokens * p["input"]
            + u.output_tokens * p["output"]
            + u.cache_creation_input_tokens * p["cache_write"]
            + u.cache_read_input_tokens * p["cache_read"]
        ) / 1_000_000.0

    def record(self, response: LLMResponse, *, model: str | None = None) -> None:
        """Record a completed unreserved call (legacy/direct API)."""
        prices = price_for(model) if model else None
        with self._lock:
            self._record_unlocked(response, prices=prices)

    def reserve(
        self,
        *,
        max_output_tokens: int,
        estimated_input_tokens: int = 0,
        model: str | None = None,
    ) -> BudgetReservation:
        """Atomically reserve capacity for an in-flight request.

        The returned output cap may be lower than requested when a token or
        enforceable cost limit is close.  Concurrent callers therefore cannot
        all pass the same pre-call check and oversubscribe the shared budget.
        """
        requested = max(1, int(max_output_tokens))
        estimated_input = max(0, int(estimated_input_tokens))
        with self._lock:
            eff_model = model if model else self.model
            prices = dict(price_for(model)) if model else dict(self.prices)
            price_known = bool(prices.get("input") or prices.get("output"))
            cost_cap_enforceable = (
                not self.limits.max_cost_usd or price_known
            ) if model else self.cost_cap_enforceable

            elapsed = time.monotonic() - self.started_at
            lim = self.limits
            s = self.state
            reasons: list[str] = []

            if lim.max_turns and s.turns + self._reserved_turns >= lim.max_turns:
                reasons.append(
                    f"turn limit reached ({s.turns + self._reserved_turns}/{lim.max_turns})"
                )
            if lim.max_wall_seconds and elapsed >= lim.max_wall_seconds:
                reasons.append(
                    f"wall-clock limit reached ({elapsed:.0f}s/{lim.max_wall_seconds:.0f}s)"
                )
            if reasons:
                raise BudgetExceededError("; ".join(reasons))

            allowed_output = requested
            if lim.max_total_tokens:
                remaining = (
                    lim.max_total_tokens - s.total_tokens - self._reserved_tokens
                    - estimated_input
                )
                if remaining <= 0:
                    raise BudgetExceededError(
                        "token limit reached "
                        f"({s.total_tokens + self._reserved_tokens}/"
                        f"{lim.max_total_tokens})"
                    )
                allowed_output = min(allowed_output, remaining)

            input_unit_price = max(
                prices["input"],
                prices["cache_write"],
                prices["cache_read"],
            )
            input_cost = estimated_input * input_unit_price / 1_000_000.0
            if lim.max_cost_usd and cost_cap_enforceable:
                remaining_cost = (
                    lim.max_cost_usd - s.cost_usd - self._reserved_cost_usd
                    - input_cost
                )
                if remaining_cost <= 0:
                    raise BudgetExceededError(
                        f"cost limit reached (${s.cost_usd + self._reserved_cost_usd:.2f}/"
                        f"${lim.max_cost_usd:.2f})"
                    )
                output_price = prices["output"]
                if output_price > 0:
                    affordable = int(remaining_cost * 1_000_000.0 / output_price)
                    if affordable <= 0:
                        raise BudgetExceededError(
                            f"cost limit reached (${s.cost_usd + self._reserved_cost_usd:.2f}/"
                            f"${lim.max_cost_usd:.2f})"
                        )
                    allowed_output = min(allowed_output, affordable)

            reserved_tokens = estimated_input + allowed_output
            reserved_cost = input_cost + (
                allowed_output * prices["output"] / 1_000_000.0
            )
            self._reserved_turns += 1
            self._reserved_tokens += reserved_tokens
            self._reserved_cost_usd += reserved_cost
            return BudgetReservation(
                max_output_tokens=allowed_output,
                reserved_tokens=reserved_tokens,
                reserved_cost_usd=reserved_cost,
                warnings=self._warnings(elapsed),
                model=eff_model,
                prices=prices,
            )

    def release(self, reservation: BudgetReservation) -> None:
        """Release an unfinished request reservation."""
        with self._lock:
            if not reservation.active:
                return
            self._reserved_turns -= 1
            self._reserved_tokens -= reservation.reserved_tokens
            self._reserved_cost_usd -= reservation.reserved_cost_usd
            reservation.active = False

    def commit(
        self,
        reservation: BudgetReservation,
        response: LLMResponse,
        *,
        model: str | None = None,
    ) -> None:
        """Replace a reservation with the completed request's actual usage."""
        with self._lock:
            if not reservation.active:
                raise RuntimeError("budget reservation is no longer active")
            self._reserved_turns -= 1
            self._reserved_tokens -= reservation.reserved_tokens
            self._reserved_cost_usd -= reservation.reserved_cost_usd
            reservation.active = False
            if model:
                prices = price_for(model)
            elif reservation.prices:
                prices = reservation.prices
            else:
                prices = self.prices
            self._record_unlocked(response, prices=prices)

    # -- checking -----------------------------------------------------------

    def check(self) -> BudgetVerdict:
        """Return current verdict; raise BudgetExceededError on hard breach."""
        with self._lock:
            return self._check_unlocked()

    def _check_unlocked(self) -> BudgetVerdict:
        s = self.state
        lim = self.limits
        verdict = BudgetVerdict()
        reasons: list[str] = []

        if lim.max_turns and s.turns >= lim.max_turns:
            reasons.append(f"turn limit reached ({s.turns}/{lim.max_turns})")
        if lim.max_total_tokens and s.total_tokens >= lim.max_total_tokens:
            reasons.append(
                f"token limit reached ({s.total_tokens}/{lim.max_total_tokens})"
            )
        if lim.max_cost_usd and s.cost_usd >= lim.max_cost_usd:
            reasons.append(f"cost limit reached (${s.cost_usd:.2f}/${lim.max_cost_usd:.2f})")
        elapsed = time.monotonic() - self.started_at
        if lim.max_wall_seconds and elapsed >= lim.max_wall_seconds:
            reasons.append(f"wall-clock limit reached ({elapsed:.0f}s/{lim.max_wall_seconds:.0f}s)")

        verdict.warnings.extend(self._warnings(elapsed))
        verdict.exceeded_reasons = reasons
        if reasons:
            raise BudgetExceededError("; ".join(reasons))
        return verdict

    def _warnings(self, elapsed: float) -> list[str]:
        lim = self.limits
        s = self.state
        out: list[str] = []
        if lim.max_cost_usd and s.cost_usd >= _WARN_FRACTION * lim.max_cost_usd \
                and "cost" not in self._warned:
            out.append(f"cost at ${s.cost_usd:.2f} of ${lim.max_cost_usd:.2f}")
            self._warned.add("cost")
        if lim.max_total_tokens and s.total_tokens >= _WARN_FRACTION * lim.max_total_tokens \
                and "tokens" not in self._warned:
            out.append(f"tokens at {s.total_tokens} of {lim.max_total_tokens}")
            self._warned.add("tokens")
        if lim.max_wall_seconds and elapsed >= _WARN_FRACTION * lim.max_wall_seconds \
                and "wall" not in self._warned:
            out.append(f"elapsed {elapsed:.0f}s of {lim.max_wall_seconds:.0f}s")
            self._warned.add("wall")
        return out

    # -- reporting ----------------------------------------------------------

    def snapshot(self, include_elapsed: bool = True) -> dict:
        """当前用量/预留/上限的可序列化快照（session 落盘与 API 返回共用）。"""
        with self._lock:
            s = self.state
            d = {
                "model": self.model,
                "input_tokens": s.input_tokens,
                "output_tokens": s.output_tokens,
                "cache_creation_tokens": s.cache_creation_tokens,
                "cache_read_tokens": s.cache_read_tokens,
                "total_tokens": s.total_tokens,
                "turns": s.turns,
                "cost_usd": round(s.cost_usd, 4),
                "cost_cap_enforceable": self.cost_cap_enforceable,
                "in_flight": self._reserved_turns,
                "reserved_tokens": self._reserved_tokens,
                "reserved_cost_usd": round(self._reserved_cost_usd, 4),
                "limits": {
                    "max_cost_usd": self.limits.max_cost_usd,
                    "max_total_tokens": self.limits.max_total_tokens,
                    "max_turns": self.limits.max_turns,
                    "max_wall_seconds": self.limits.max_wall_seconds,
                },
            }
            if include_elapsed:
                d["elapsed_seconds"] = round(time.monotonic() - self.started_at, 1)
            return d
