#!/usr/bin/env python3
"""Deterministic statistical & systems benchmarking helper for CS/AI manuscripts.

Capabilities:
1. ``multi-seed``: Multi-seed aggregation (mean, SD, median, IQR, 95% bootstrap CI)
   and paired comparisons against a baseline (paired bootstrap p-value, Wilcoxon
   signed-rank, paired t-test, Cohen's dz, Holm-Bonferroni correction).
2. ``paired-predictions``: Item-level paired model comparison on a shared test set
   using exact/mid-p McNemar's test (for classification) and paired bootstrap CI.
3. ``latency``: Systems latency & throughput profiler with warmup exclusion, reporting
   P50/P90/P95/P99/P99.9, tail-to-median ratio, and steady-state throughput.
4. ``pass-at-k``: Overflow-safe unbiased Pass@k estimator (Chen et al., 2021)
   with problem-level bootstrap 95% confidence intervals.

Safety invariant: never overwrites the input file in-place.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np
from scipy import stats

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def _guard_output_path(input_path: Path, output_path: Path) -> None:
    if input_path.resolve() == output_path.resolve():
        raise ValueError(
            f"Refusing to overwrite input file in-place: {input_path}. "
            "Provide a distinct --output path."
        )


def _read_structured_input(path: Path) -> Any:
    if not path.is_file():
        raise FileNotFoundError(f"Input file not found: {path}")
    suffix = path.suffix.lower()
    text = path.read_text(encoding="utf-8-sig")
    if suffix == ".json":
        return json.loads(text)
    if suffix in (".csv", ".tsv"):
        delimiter = "\t" if suffix == ".tsv" else ","
        reader = csv.DictReader(text.splitlines(), delimiter=delimiter)
        return list(reader)
    raise ValueError(f"Unsupported input file extension '{suffix}' (use .json, .csv, or .tsv).")


def _bootstrap_mean_ci(
    values: np.ndarray,
    n_boot: int = 10000,
    alpha: float = 0.05,
    rng: np.random.Generator | None = None,
) -> tuple[float, float]:
    n = len(values)
    if n == 0:
        raise ValueError("Cannot compute bootstrap CI on empty array.")
    if n == 1:
        v = float(values[0])
        return v, v
    gen = rng if rng is not None else np.random.default_rng(42)
    idx = gen.integers(0, n, size=(n_boot, n))
    boot_means = values[idx].mean(axis=1)
    low = float(np.percentile(boot_means, 100.0 * (alpha / 2.0)))
    high = float(np.percentile(boot_means, 100.0 * (1.0 - alpha / 2.0)))
    return low, high


def _paired_bootstrap_pvalue(
    diffs: np.ndarray,
    n_boot: int = 10000,
    rng: np.random.Generator | None = None,
) -> tuple[float, tuple[float, float]]:
    """Two-sided paired bootstrap p-value via studentized/shifted null resampling + 95% CI."""
    n = len(diffs)
    if n < 2:
        v = float(diffs[0]) if n == 1 else 0.0
        return 1.0, (v, v)
    obs = float(np.mean(diffs))
    if np.allclose(diffs, 0.0):
        return 1.0, (0.0, 0.0)
    gen = rng if rng is not None else np.random.default_rng(42)
    idx = gen.integers(0, n, size=(n_boot, n))
    boot_means = diffs[idx].mean(axis=1)
    ci_low = float(np.percentile(boot_means, 2.5))
    ci_high = float(np.percentile(boot_means, 97.5))

    # Null-centered bootstrap distribution: H0: E[diff] = 0
    centered = diffs - obs
    null_means = centered[idx].mean(axis=1)
    p_val = float((np.sum(np.abs(null_means) >= abs(obs)) + 1) / (n_boot + 1))
    return min(1.0, p_val), (ci_low, ci_high)


def _holm_bonferroni(p_values: list[float]) -> list[float]:
    m = len(p_values)
    if m == 0:
        return []
    order = np.argsort(p_values)
    adjusted = [0.0] * m
    running_max = 0.0
    for rank, idx in enumerate(order):
        adj = min(1.0, p_values[int(idx)] * (m - rank))
        running_max = max(running_max, adj)
        adjusted[int(idx)] = running_max
    return adjusted


def analyze_multi_seed(
    raw_data: Any,
    baseline_name: str | None = None,
    higher_is_better: bool = True,
    n_boot: int = 10000,
    seed: int = 42,
    decimals: int = 2,
) -> dict[str, Any]:
    """Aggregate multi-seed runs and test paired improvements vs baseline."""
    methods: dict[str, np.ndarray] = {}
    if isinstance(raw_data, dict):
        src = raw_data.get("methods", raw_data)
        if not isinstance(src, dict):
            raise ValueError("JSON input for multi-seed must map method names to numeric lists.")
        for name, vals in src.items():
            if isinstance(vals, list):
                methods[str(name)] = np.asarray([float(x) for x in vals], dtype=float)
    elif isinstance(raw_data, list) and raw_data:
        ignore_cols = {"seed", "run", "fold", "split", "id"}
        cols = [c for c in raw_data[0].keys() if c and c.strip().lower() not in ignore_cols]
        for col in cols:
            vals = [float(row[col]) for row in raw_data if row.get(col) not in (None, "")]
            methods[col] = np.asarray(vals, dtype=float)
    else:
        raise ValueError("No valid multi-seed method series found in input.")

    if not methods:
        raise ValueError("No method columns found for multi-seed analysis.")

    for name, arr in methods.items():
        if len(arr) < 2:
            raise ValueError(
                f"Method '{name}' has only {len(arr)} run(s); CS/AI multi-seed reporting "
                "requires at least 3 seeds (minimum 2 for variance estimation)."
            )

    chosen_baseline = baseline_name or next(iter(methods.keys()))
    if chosen_baseline not in methods:
        raise ValueError(
            f"Baseline '{chosen_baseline}' not found. Available: {', '.join(methods.keys())}"
        )

    rng = np.random.default_rng(seed)
    summaries: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []

    for name, arr in methods.items():
        if len(arr) < 3:
            warnings.append(
                f"Method '{name}' has n={len(arr)} seeds (< 3 recommended by NeurIPS/ICML)."
            )
        mean = float(np.mean(arr))
        sd = float(np.std(arr, ddof=1))
        se = float(sd / math.sqrt(len(arr)))
        median = float(np.median(arr))
        q25, q75 = np.percentile(arr, [25.0, 75.0])
        ci_low, ci_high = _bootstrap_mean_ci(arr, n_boot=n_boot, rng=rng)
        summaries[name] = {
            "n_seeds": int(len(arr)),
            "mean": mean,
            "sd": sd,
            "se": se,
            "median": median,
            "iqr": float(q75 - q25),
            "min": float(np.min(arr)),
            "max": float(np.max(arr)),
            "ci95_bootstrap": [ci_low, ci_high],
            "formatted_mean_sd": f"{mean:.{decimals}f} ± {sd:.{decimals}f}",
        }

    base_arr = methods[chosen_baseline]
    comparisons: list[dict[str, Any]] = []
    raw_boot_ps: list[float] = []

    for name, arr in methods.items():
        if name == chosen_baseline:
            continue
        paired = len(arr) == len(base_arr)
        sign = 1.0 if higher_is_better else -1.0
        if paired:
            diffs = (arr - base_arr) * sign
            mean_delta = float(np.mean(arr - base_arr))
            sd_diff = float(np.std(diffs, ddof=1))
            cohens_dz = float(np.mean(diffs) / sd_diff) if sd_diff > 1e-12 else 0.0
            if np.allclose(diffs, 0.0):
                t_p = 1.0
                w_p = 1.0
            else:
                _, t_p_raw = stats.ttest_rel(arr, base_arr)
                t_p = float(t_p_raw) if not np.isnan(t_p_raw) else 1.0
                if len(arr) >= 5 and not np.allclose(arr - base_arr, 0.0):
                    try:
                        _, w_p_raw = stats.wilcoxon(arr - base_arr, zero_method="wilcox")
                        w_p = float(w_p_raw)
                    except ValueError:
                        w_p = 1.0
                else:
                    w_p = float("nan")
            boot_p, diff_ci = _paired_bootstrap_pvalue(arr - base_arr, n_boot=n_boot, rng=rng)
            raw_boot_ps.append(boot_p)
            comparisons.append(
                {
                    "method": name,
                    "baseline": chosen_baseline,
                    "paired": True,
                    "mean_delta": mean_delta,
                    "delta_ci95_bootstrap": [diff_ci[0], diff_ci[1]],
                    "paired_t_pvalue": t_p,
                    "wilcoxon_pvalue": None if math.isnan(w_p) else w_p,
                    "paired_bootstrap_pvalue": boot_p,
                    "cohens_dz": cohens_dz,
                }
            )
        else:
            warnings.append(
                f"Method '{name}' (n={len(arr)}) and baseline '{chosen_baseline}' "
                f"(n={len(base_arr)}) have unequal seed counts; falling back to Welch's t-test."
            )
            _, welch_p = stats.ttest_ind(arr, base_arr, equal_var=False)
            p_val = float(welch_p) if not np.isnan(welch_p) else 1.0
            raw_boot_ps.append(p_val)
            comparisons.append(
                {
                    "method": name,
                    "baseline": chosen_baseline,
                    "paired": False,
                    "mean_delta": float(np.mean(arr) - np.mean(base_arr)),
                    "welch_t_pvalue": p_val,
                }
            )

    adj_ps = _holm_bonferroni(raw_boot_ps)
    for comp, adj_p in zip(comparisons, adj_ps, strict=True):
        comp["holm_adjusted_pvalue"] = adj_p
        comp["significant_at_0_05"] = bool(adj_p < 0.05)

    comp_by_name = {c["method"]: c for c in comparisons}
    md_lines = [
        "| Method | Seeds ($n$) | Mean ± SD | 95% Bootstrap CI | $\\Delta$ vs Baseline | $p_{\\text{Holm}}$ |",
        "| --- | :---: | :---: | :---: | :---: | :---: |",
    ]
    for name, summ in summaries.items():
        ci_l, ci_h = summ["ci95_bootstrap"]
        ci_str = f"[{ci_l:.{decimals}f}, {ci_h:.{decimals}f}]"
        if name == chosen_baseline:
            md_lines.append(
                f"| {name} (Baseline) | {summ['n_seeds']} | {summ['formatted_mean_sd']} | {ci_str} | — | — |"
            )
        else:
            c = comp_by_name[name]
            delta = c["mean_delta"]
            sign_prefix = "+" if delta >= 0 else ""
            md_lines.append(
                f"| {name} | {summ['n_seeds']} | {summ['formatted_mean_sd']} | {ci_str} | "
                f"{sign_prefix}{delta:.{decimals}f} | {c['holm_adjusted_pvalue']:.4f} |"
            )

    return {
        "mode": "multi-seed",
        "baseline": chosen_baseline,
        "higher_is_better": higher_is_better,
        "summaries": summaries,
        "comparisons": comparisons,
        "warnings": warnings,
        "markdown_table": "\n".join(md_lines),
    }


def analyze_paired_predictions(
    raw_data: Any,
    n_boot: int = 10000,
    seed: int = 42,
) -> dict[str, Any]:
    """Item-level paired test: exact/mid-p McNemar for classification + paired bootstrap."""
    rows: list[dict[str, Any]]
    if isinstance(raw_data, dict) and "items" in raw_data:
        rows = list(raw_data["items"])
    elif isinstance(raw_data, list):
        rows = list(raw_data)
    else:
        raise ValueError(
            "paired-predictions requires a CSV or JSON list of item dicts with either "
            "(y_true, pred_a, pred_b) or (correct_a, correct_b) or (score_a, score_b)."
        )

    if not rows:
        raise ValueError("Empty item list for paired-predictions.")

    rng = np.random.default_rng(seed)
    first = rows[0]
    if {"y_true", "pred_a", "pred_b"}.issubset(first.keys()):
        corr_a = np.asarray([str(r["pred_a"]) == str(r["y_true"]) for r in rows], dtype=float)
        corr_b = np.asarray([str(r["pred_b"]) == str(r["y_true"]) for r in rows], dtype=float)
        is_binary = True
    elif {"correct_a", "correct_b"}.issubset(first.keys()):
        corr_a = np.asarray([float(int(bool(int(r["correct_a"])))) for r in rows], dtype=float)
        corr_b = np.asarray([float(int(bool(int(r["correct_b"])))) for r in rows], dtype=float)
        is_binary = True
    elif {"score_a", "score_b"}.issubset(first.keys()):
        corr_a = np.asarray([float(r["score_a"]) for r in rows], dtype=float)
        corr_b = np.asarray([float(r["score_b"]) for r in rows], dtype=float)
        is_binary = bool(np.isin(corr_a, [0.0, 1.0]).all() and np.isin(corr_b, [0.0, 1.0]).all())
    else:
        raise ValueError(
            "Columns must include (y_true, pred_a, pred_b), (correct_a, correct_b), "
            "or (score_a, score_b)."
        )

    n_items = len(corr_a)
    mean_a = float(np.mean(corr_a))
    mean_b = float(np.mean(corr_b))
    diffs = corr_b - corr_a
    boot_p, diff_ci = _paired_bootstrap_pvalue(diffs, n_boot=n_boot, rng=rng)

    result: dict[str, Any] = {
        "mode": "paired-predictions",
        "n_items": n_items,
        "mean_a": mean_a,
        "mean_b": mean_b,
        "delta_b_minus_a": float(mean_b - mean_a),
        "delta_ci95_bootstrap": [diff_ci[0], diff_ci[1]],
        "paired_bootstrap_pvalue": boot_p,
    }

    if is_binary:
        a_bool = corr_a.astype(bool)
        b_bool = corr_b.astype(bool)
        n11 = int(np.sum(a_bool & b_bool))
        n10 = int(np.sum(a_bool & ~b_bool))  # A right, B wrong
        n01 = int(np.sum(~a_bool & b_bool))  # A wrong, B right
        n00 = int(np.sum(~a_bool & ~b_bool))
        discordant = n10 + n01
        if discordant == 0:
            exact_p = 1.0
            mid_p = 1.0
        else:
            k = min(n10, n01)
            exact_p = float(min(1.0, 2.0 * stats.binom.cdf(k, discordant, 0.5)))
            mid_p = float(
                min(1.0, exact_p - float(stats.binom.pmf(k, discordant, 0.5)))
                if n10 != n01
                else 1.0 - 0.5 * float(stats.binom.pmf(k, discordant, 0.5))
            )
        result["mcnemar"] = {
            "both_correct_n11": n11,
            "a_only_correct_n10": n10,
            "b_only_correct_n01": n01,
            "both_wrong_n00": n00,
            "discordant_pairs": discordant,
            "exact_pvalue": exact_p,
            "mid_pvalue": max(0.0, mid_p),
        }

    return result


def analyze_latency(
    raw_data: Any,
    warmup: int = 0,
    batch_size: int = 1,
    tokens_per_step: int | None = None,
) -> dict[str, Any]:
    """Compute steady-state systems latency percentiles and throughput after warmup."""
    latencies: list[float] = []
    tokens_list: list[float] = []
    if isinstance(raw_data, dict):
        vals = raw_data.get("latency_ms", raw_data.get("latencies_ms", []))
        latencies = [float(x) for x in vals]
        if "tokens" in raw_data and isinstance(raw_data["tokens"], list):
            tokens_list = [float(x) for x in raw_data["tokens"]]
    elif isinstance(raw_data, list) and raw_data:
        if isinstance(raw_data[0], (int, float)):
            latencies = [float(x) for x in raw_data]
        elif isinstance(raw_data[0], dict):
            col = "latency_ms" if "latency_ms" in raw_data[0] else next(iter(raw_data[0].keys()))
            latencies = [float(r[col]) for r in raw_data if r.get(col) not in (None, "")]
            if "tokens" in raw_data[0]:
                tokens_list = [
                    float(r["tokens"]) for r in raw_data if r.get("tokens") not in (None, "")
                ]
    if not latencies:
        raise ValueError("No latency_ms measurements found.")
    if warmup < 0 or warmup >= len(latencies):
        raise ValueError(
            f"Invalid --warmup {warmup} for {len(latencies)} total measurements "
            "(warmup must be >= 0 and strictly less than total count)."
        )

    steady = np.asarray(latencies[warmup:], dtype=float)
    if np.any(steady <= 0):
        raise ValueError("Latency measurements must be strictly positive (> 0 ms).")

    p50, p90, p95, p99, p999 = np.percentile(steady, [50.0, 90.0, 95.0, 99.0, 99.9])
    mean_ms = float(np.mean(steady))
    sd_ms = float(np.std(steady, ddof=1)) if len(steady) > 1 else 0.0
    total_sec = float(np.sum(steady)) / 1000.0
    samples_per_sec = float((len(steady) * batch_size) / total_sec)

    out: dict[str, Any] = {
        "mode": "latency",
        "total_recorded": len(latencies),
        "warmup_excluded": warmup,
        "steady_state_count": int(len(steady)),
        "batch_size": batch_size,
        "mean_ms": mean_ms,
        "sd_ms": sd_ms,
        "min_ms": float(np.min(steady)),
        "p50_ms": float(p50),
        "p90_ms": float(p90),
        "p95_ms": float(p95),
        "p99_ms": float(p99),
        "p99_9_ms": float(p999),
        "max_ms": float(np.max(steady)),
        "tail_jitter_p99_minus_p50_ms": float(p99 - p50),
        "tail_ratio_p99_over_p50": float(p99 / p50),
        "throughput_items_per_sec": samples_per_sec,
    }
    if tokens_list and len(tokens_list) == len(latencies):
        steady_tokens = float(np.sum(tokens_list[warmup:]))
        out["throughput_tokens_per_sec"] = steady_tokens / total_sec
    elif tokens_per_step is not None and tokens_per_step > 0:
        out["throughput_tokens_per_sec"] = float((len(steady) * tokens_per_step) / total_sec)

    tok_str = (
        f"{out['throughput_tokens_per_sec']:.1f} tok/s"
        if "throughput_tokens_per_sec" in out
        else f"{samples_per_sec:.2f} items/s"
    )
    out["markdown_table"] = "\n".join(
        [
            "| Batch | Steady $N$ (Warmup) | P50 (ms) | P95 (ms) | P99 (ms) | P99/P50 | Throughput |",
            "| :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
            f"| {batch_size} | {len(steady)} ({warmup}) | {p50:.2f} | {p95:.2f} | {p99:.2f} | "
            f"{(p99 / p50):.2f}x | {tok_str} |",
        ]
    )
    return out


def unbiased_pass_at_k(n: int, c: int, k: int) -> float:
    """Overflow-safe unbiased estimator 1 - C(n - c, k) / C(n, k) from Chen et al. (2021)."""
    if k <= 0 or n < k:
        raise ValueError(f"Require 1 <= k <= n, got n={n}, k={k}.")
    if c < 0 or c > n:
        raise ValueError(f"Require 0 <= c <= n, got n={n}, c={c}.")
    if n - c < k:
        return 1.0
    # Compute product_{i=0}^{k-1} (n - c - i) / (n - i) in float64
    prod = 1.0
    for i in range(k):
        prod *= (n - c - i) / (n - i)
    return float(1.0 - prod)


def analyze_pass_at_k(
    raw_data: Any,
    ks: list[int],
    n_boot: int = 10000,
    seed: int = 42,
) -> dict[str, Any]:
    """Compute dataset-averaged unbiased Pass@k with 95% problem-level bootstrap CIs."""
    rows: list[dict[str, Any]]
    if isinstance(raw_data, dict) and "problems" in raw_data:
        rows = list(raw_data["problems"])
    elif isinstance(raw_data, list):
        rows = list(raw_data)
    else:
        raise ValueError("pass-at-k input must be a CSV or JSON list of {n, c} per problem.")
    if not rows:
        raise ValueError("Empty problem list for pass-at-k.")

    rng = np.random.default_rng(seed)
    metrics: dict[str, Any] = {}
    for k in ks:
        per_problem = np.asarray(
            [unbiased_pass_at_k(int(r["n"]), int(r["c"]), k) for r in rows],
            dtype=float,
        )
        mean_val = float(np.mean(per_problem))
        ci_l, ci_h = _bootstrap_mean_ci(per_problem, n_boot=n_boot, rng=rng)
        metrics[f"pass@{k}"] = {
            "k": k,
            "n_problems": len(per_problem),
            "score": mean_val,
            "score_pct": mean_val * 100.0,
            "ci95_pct": [ci_l * 100.0, ci_h * 100.0],
        }
    return {
        "mode": "pass-at-k",
        "n_problems": len(rows),
        "metrics": metrics,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="CS & AI deterministic benchmark statistics and systems latency analyzer."
    )
    parser.add_argument(
        "--mode",
        required=True,
        choices=("multi-seed", "paired-predictions", "latency", "pass-at-k"),
        help="Analysis mode to execute.",
    )
    parser.add_argument("--input", required=True, help="Path to input .json, .csv, or .tsv file.")
    parser.add_argument(
        "--output",
        required=True,
        help="Path to output .json report (must differ from --input).",
    )
    parser.add_argument(
        "--baseline",
        default=None,
        help="Baseline method column/key for multi-seed comparisons (defaults to first method).",
    )
    parser.add_argument(
        "--lower-is-better",
        action="store_true",
        help="Set when lower metric values indicate better performance (e.g., RMSE, perplexity, FID).",
    )
    parser.add_argument(
        "--warmup",
        type=int,
        default=0,
        help="Number of initial warmup iterations to exclude in latency mode.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=1,
        help="Batch size per iteration in latency mode.",
    )
    parser.add_argument(
        "--tokens-per-step",
        type=int,
        default=None,
        help="Fixed generated/processed tokens per iteration in latency mode.",
    )
    parser.add_argument(
        "--k",
        default="1,5,10",
        help="Comma-separated k values for pass-at-k mode (e.g. '1,5,10').",
    )
    parser.add_argument(
        "--n-boot",
        type=int,
        default=10000,
        help="Number of bootstrap resamples (default: 10000).",
    )
    parser.add_argument("--seed", type=int, default=42, help="Random seed for bootstrap.")
    parser.add_argument(
        "--decimals",
        type=int,
        default=2,
        help="Decimal precision for formatted Markdown summary table.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    in_path = Path(args.input)
    out_path = Path(args.output)
    _guard_output_path(in_path, out_path)

    raw_data = _read_structured_input(in_path)
    if args.mode == "multi-seed":
        report = analyze_multi_seed(
            raw_data,
            baseline_name=args.baseline,
            higher_is_better=not args.lower_is_better,
            n_boot=args.n_boot,
            seed=args.seed,
            decimals=args.decimals,
        )
    elif args.mode == "paired-predictions":
        report = analyze_paired_predictions(raw_data, n_boot=args.n_boot, seed=args.seed)
    elif args.mode == "latency":
        report = analyze_latency(
            raw_data,
            warmup=args.warmup,
            batch_size=args.batch_size,
            tokens_per_step=args.tokens_per_step,
        )
    elif args.mode == "pass-at-k":
        ks = [int(tok.strip()) for tok in args.k.split(",") if tok.strip()]
        report = analyze_pass_at_k(raw_data, ks=ks, n_boot=args.n_boot, seed=args.seed)
    else:
        raise ValueError(f"Unsupported mode: {args.mode}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
