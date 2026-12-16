#!/usr/bin/env python3
"""Deterministic structural load-displacement, hysteresis & FEM validation analyzer.

Capabilities:
1. Monotonic pushover / backbone curve milestone extraction:
   - Initial secant stiffness K0 (default at 0.40 * P_max)
   - Yield point (Delta_y, P_y) via BOTH R. Park (0.75 * P_max secant) and
     Equivalent Elastoplastic Energy (equal-area) methods
   - Peak point (Delta_max, P_max) and drift ratio (Delta / H)
   - Post-peak ultimate point (Delta_u, 0.85 * P_max) and ductility factor mu = Delta_u / Delta_y
2. Cyclic hysteresis analysis (when ``cycle`` column is supplied or ``--mode cyclic``):
   - Automatic positive/negative skeleton envelope extraction
   - Per-cycle enclosed energy dissipation E_i (kN*mm and kJ), cumulative energy,
     secant stiffness degradation K_i, and equivalent viscous damping ratio zeta_eq
3. Quantitative FEM-vs-Experiment calibration audit (via ``--fem-input``):
   - Relative errors (%) in K0, P_max, Delta_max, Delta_u, and absorbed energy

Safety invariant: never overwrites input files in-place.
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

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def _guard_output_paths(inputs: list[Path], output_path: Path) -> None:
    out_resolved = output_path.resolve()
    for in_path in inputs:
        if in_path.resolve() == out_resolved:
            raise ValueError(
                f"Refusing to overwrite input file in-place: {in_path}. "
                "Provide a distinct --output path."
            )


def _load_curve_records(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(f"Curve file not found: {path}")
    suffix = path.suffix.lower()
    text = path.read_text(encoding="utf-8-sig")
    if suffix == ".json":
        obj = json.loads(text)
        if isinstance(obj, dict) and "points" in obj:
            return list(obj["points"])
        if isinstance(obj, dict) and "displacement_mm" in obj and "load_kn" in obj:
            disps = obj["displacement_mm"]
            loads = obj["load_kn"]
            cycles = obj.get("cycle", [None] * len(disps))
            return [
                {"displacement_mm": d, "load_kn": p, "cycle": c}
                for d, p, c in zip(disps, loads, cycles, strict=True)
            ]
        if isinstance(obj, list):
            return list(obj)
        raise ValueError(f"Unsupported JSON curve layout in {path}")
    if suffix in (".csv", ".tsv"):
        delimiter = "\t" if suffix == ".tsv" else ","
        return list(csv.DictReader(text.splitlines(), delimiter=delimiter))
    raise ValueError(f"Unsupported curve file extension '{suffix}' (use .csv, .tsv, or .json).")


def _extract_arrays(
    records: list[dict[str, Any]],
) -> tuple[np.ndarray, np.ndarray, list[int] | None]:
    if not records:
        raise ValueError("Input curve contains zero data rows.")
    first = records[0]
    disp_col = next(
        (
            k
            for k in ("displacement_mm", "disp_mm", "delta_mm", "displacement", "disp")
            if k in first
        ),
        None,
    )
    load_col = next(
        (k for k in ("load_kn", "force_kn", "p_kn", "load", "force") if k in first),
        None,
    )
    if disp_col is None or load_col is None:
        raise ValueError(
            f"Could not locate displacement/load columns in {list(first.keys())}. "
            "Expected 'displacement_mm' and 'load_kn'."
        )
    cycle_col = "cycle" if "cycle" in first else None

    disp = np.asarray([float(r[disp_col]) for r in records], dtype=float)
    load = np.asarray([float(r[load_col]) for r in records], dtype=float)
    cycles: list[int] | None = None
    if cycle_col is not None and all(r.get(cycle_col) not in (None, "") for r in records):
        cycles = [int(float(r[cycle_col])) for r in records]
    return disp, load, cycles


def _interp_x_at_rising_y(x: np.ndarray, y: np.ndarray, target_y: float) -> float:
    """First crossing displacement x where load y reaches target_y on pre-peak rising branch."""
    for i in range(len(y) - 1):
        y0, y1 = float(y[i]), float(y[i + 1])
        if (y0 <= target_y <= y1) or (y1 <= target_y <= y0):
            if abs(y1 - y0) < 1e-12:
                return float(x[i])
            frac = (target_y - y0) / (y1 - y0)
            return float(x[i] + frac * (x[i + 1] - x[i]))
    return float(x[-1])


def _interp_y_at_x(x: np.ndarray, y: np.ndarray, target_x: float) -> float:
    order = np.argsort(x)
    xs = x[order]
    ys = y[order]
    return float(np.interp(target_x, xs, ys))


def analyze_backbone_branch(
    disp_pos: np.ndarray,
    load_pos: np.ndarray,
    elastic_ratio: float = 0.40,
    park_ratio: float = 0.75,
    ultimate_ratio: float = 0.85,
    height_mm: float | None = None,
) -> dict[str, Any]:
    """Compute stiffness, Park & energy yield points, peak, 0.85*Pmax ultimate, and ductility."""
    if len(disp_pos) < 3:
        raise ValueError("Backbone branch requires at least 3 data points.")

    # Sort strictly non-decreasing in displacement and prepend origin (0, 0) if absent
    order = np.argsort(disp_pos)
    d = disp_pos[order].astype(float)
    p = load_pos[order].astype(float)
    if d[0] > 1e-9:
        d = np.concatenate(([0.0], d))
        p = np.concatenate(([0.0], p))

    peak_idx = int(np.argmax(p))
    p_max = float(p[peak_idx])
    if p_max <= 0.0:
        raise ValueError("Peak load on positive branch must be > 0 kN.")
    d_max = float(d[peak_idx])

    d_pre = d[: peak_idx + 1]
    p_pre = p[: peak_idx + 1]

    # 1. Initial secant stiffness K0 at elastic_ratio * P_max (typically 0.40 P_max)
    p_el = elastic_ratio * p_max
    d_el = _interp_x_at_rising_y(d_pre, p_pre, p_el)
    k0 = float(p_el / d_el) if d_el > 1e-12 else 0.0

    # 2. R. Park (1988) secant method through park_ratio * P_max (0.75 P_max)
    p_park_ref = park_ratio * p_max
    d_park_ref = _interp_x_at_rising_y(d_pre, p_pre, p_park_ref)
    dy_park = float(d_park_ref / park_ratio) if park_ratio > 0 else d_max
    dy_park = min(dy_park, d_max)
    py_park = _interp_y_at_x(d_pre, p_pre, dy_park)

    # 3. Equivalent Elastoplastic Energy (Equal-Area) method
    # Area under pre-peak curve A = P_max * d_max - 0.5 * P_max * dy_energy
    area_pre = float(np.trapezoid(p_pre, d_pre))
    dy_energy = float(2.0 * (d_max - area_pre / p_max))
    dy_energy = max(1e-9, min(dy_energy, d_max))
    py_energy = _interp_y_at_x(d_pre, p_pre, dy_energy)

    # 4. Post-peak ultimate point at ultimate_ratio * P_max (default 0.85 * P_max)
    p_ult_target = ultimate_ratio * p_max
    d_post = d[peak_idx:]
    p_post = p[peak_idx:]
    reached_post_drop = False
    d_u = float(d[-1])
    p_u = float(p[-1])
    for i in range(len(p_post) - 1):
        y0, y1 = float(p_post[i]), float(p_post[i + 1])
        if y0 >= p_ult_target >= y1:
            reached_post_drop = True
            if abs(y0 - y1) < 1e-12:
                d_u = float(d_post[i])
            else:
                frac = (y0 - p_ult_target) / (y0 - y1)
                d_u = float(d_post[i] + frac * (d_post[i + 1] - d_post[i]))
            p_u = p_ult_target
            break

    total_area_kj = float(np.trapezoid(p, d)) / 1e6  # 1 kN*mm = 1 J = 1e-3 kJ -> wait: 1 kN * 1 mm = 1000 N * 0.001 m = 1 N*m = 1 J = 1e-3 kJ!
    # Double-check SI unit conversion: 1 kN * 1 mm = 10^3 N * 10^-3 m = 1.0 J = 0.001 kJ!
    total_area_kj = float(np.trapezoid(p, d)) * 1e-3

    mu_park = float(d_u / dy_park) if dy_park > 1e-12 else None
    mu_energy = float(d_u / dy_energy) if dy_energy > 1e-12 else None

    out: dict[str, Any] = {
        "initial_stiffness_k0_kn_per_mm": k0,
        "elastic_reference_ratio": elastic_ratio,
        "yield_park": {
            "method": f"R. Park ({park_ratio:.2f} P_max secant)",
            "displacement_mm": dy_park,
            "load_kn": py_park,
        },
        "yield_energy": {
            "method": "Equivalent elastoplastic energy (equal area)",
            "displacement_mm": dy_energy,
            "load_kn": py_energy,
        },
        "peak": {
            "displacement_mm": d_max,
            "load_kn": p_max,
        },
        "ultimate": {
            "definition": f"{ultimate_ratio:.2f} P_max post-peak"
            if reached_post_drop
            else "Test termination point (0.85 P_max post-peak drop not reached)",
            "post_peak_drop_reached": reached_post_drop,
            "displacement_mm": d_u,
            "load_kn": p_u,
        },
        "ductility_mu_park": mu_park,
        "ductility_mu_energy": mu_energy,
        "envelope_energy_kn_mm": float(np.trapezoid(p, d)),
        "envelope_energy_kj": total_area_kj,
    }
    if height_mm is not None and height_mm > 0:
        out["specimen_height_mm"] = height_mm
        out["yield_drift_park_pct"] = (dy_park / height_mm) * 100.0
        out["yield_drift_energy_pct"] = (dy_energy / height_mm) * 100.0
        out["peak_drift_pct"] = (d_max / height_mm) * 100.0
        out["ultimate_drift_pct"] = (d_u / height_mm) * 100.0
    return out


def analyze_cyclic_loops(
    disp: np.ndarray,
    load: np.ndarray,
    cycles: list[int],
    elastic_ratio: float = 0.40,
    park_ratio: float = 0.75,
    ultimate_ratio: float = 0.85,
    height_mm: float | None = None,
) -> dict[str, Any]:
    """Extract hysteresis loop energy, stiffness degradation, zeta_eq, and +/- envelopes."""
    unique_cycles = sorted(set(cycles))
    cyc_arr = np.asarray(cycles, dtype=int)

    pos_env_d: list[float] = [0.0]
    pos_env_p: list[float] = [0.0]
    neg_env_d: list[float] = [0.0]
    neg_env_p: list[float] = [0.0]

    loop_metrics: list[dict[str, Any]] = []
    cumulative_energy_j = 0.0
    k_first: float | None = None

    for cid in unique_cycles:
        mask = cyc_arr == cid
        d_c = disp[mask]
        p_c = load[mask]
        if len(d_c) < 3:
            continue

        # Close loop to calculate enclosed hysteresis energy E_i = |oint P dDelta|
        d_closed = np.append(d_c, d_c[0])
        p_closed = np.append(p_c, p_c[0])
        # Shoelace / Green's theorem integral oint P dDelta (1 kN*mm = 1 J)
        loop_energy_j = float(abs(np.sum(0.5 * (p_closed[:-1] + p_closed[1:]) * np.diff(d_closed))))
        cumulative_energy_j += loop_energy_j

        idx_pos = int(np.argmax(d_c))
        idx_neg = int(np.argmin(d_c))
        d_plus = float(d_c[idx_pos])
        p_plus = float(p_c[idx_pos])
        d_minus = float(d_c[idx_neg])
        p_minus = float(p_c[idx_neg])

        if d_plus > pos_env_d[-1] and p_plus > 0:
            pos_env_d.append(d_plus)
            pos_env_p.append(p_plus)
        if abs(d_minus) > neg_env_d[-1] and p_minus < 0:
            neg_env_d.append(abs(d_minus))
            neg_env_p.append(abs(p_minus))

        denom_d = abs(d_plus) + abs(d_minus)
        secant_k = float((abs(p_plus) + abs(p_minus)) / denom_d) if denom_d > 1e-12 else 0.0
        if k_first is None and secant_k > 0:
            k_first = secant_k

        # Elastic strain energy triangles S_OBE + S_ODF = 0.5*(|d+|*|p+| + |d-|*|p-|)
        elastic_energy_j = 0.5 * (abs(d_plus * p_plus) + abs(d_minus * p_minus))
        zeta_eq = (
            float(loop_energy_j / (2.0 * math.pi * elastic_energy_j))
            if elastic_energy_j > 1e-12
            else 0.0
        )

        loop_metrics.append(
            {
                "cycle": int(cid),
                "peak_pos_disp_mm": d_plus,
                "peak_pos_load_kn": p_plus,
                "peak_neg_disp_mm": d_minus,
                "peak_neg_load_kn": p_minus,
                "secant_stiffness_kn_per_mm": secant_k,
                "normalized_stiffness": float(secant_k / k_first) if k_first else 1.0,
                "loop_energy_j": loop_energy_j,
                "loop_energy_kj": loop_energy_j * 1e-3,
                "cumulative_energy_kj": cumulative_energy_j * 1e-3,
                "equivalent_viscous_damping_zeta_eq": zeta_eq,
            }
        )

    branches: dict[str, Any] = {}
    if len(pos_env_d) >= 3:
        branches["positive_push"] = analyze_backbone_branch(
            np.asarray(pos_env_d),
            np.asarray(pos_env_p),
            elastic_ratio=elastic_ratio,
            park_ratio=park_ratio,
            ultimate_ratio=ultimate_ratio,
            height_mm=height_mm,
        )
    if len(neg_env_d) >= 3:
        branches["negative_pull"] = analyze_backbone_branch(
            np.asarray(neg_env_d),
            np.asarray(neg_env_p),
            elastic_ratio=elastic_ratio,
            park_ratio=park_ratio,
            ultimate_ratio=ultimate_ratio,
            height_mm=height_mm,
        )

    return {
        "mode": "cyclic",
        "n_cycles": len(loop_metrics),
        "total_cumulative_energy_kj": cumulative_energy_j * 1e-3,
        "skeleton_branches": branches,
        "cycles": loop_metrics,
    }


def compare_fem_vs_experiment(
    exp_branch: dict[str, Any],
    fem_branch: dict[str, Any],
) -> dict[str, Any]:
    """Quantify percentage discrepancy between FEM prediction and physical test."""

    def _rel_err_pct(fem_v: float, exp_v: float) -> float | None:
        if abs(exp_v) < 1e-12:
            return None
        return float(((fem_v - exp_v) / exp_v) * 100.0)

    k0_err = _rel_err_pct(
        fem_branch["initial_stiffness_k0_kn_per_mm"],
        exp_branch["initial_stiffness_k0_kn_per_mm"],
    )
    pmax_err = _rel_err_pct(
        fem_branch["peak"]["load_kn"],
        exp_branch["peak"]["load_kn"],
    )
    dmax_err = _rel_err_pct(
        fem_branch["peak"]["displacement_mm"],
        exp_branch["peak"]["displacement_mm"],
    )
    du_err = _rel_err_pct(
        fem_branch["ultimate"]["displacement_mm"],
        exp_branch["ultimate"]["displacement_mm"],
    )
    energy_err = _rel_err_pct(
        fem_branch["envelope_energy_kj"],
        exp_branch["envelope_energy_kj"],
    )

    within_standard_bounds = bool(
        pmax_err is not None
        and abs(pmax_err) <= 10.0
        and k0_err is not None
        and abs(k0_err) <= 15.0
    )

    md_table = "\n".join(
        [
            "| Indicator | Experiment | FEM Simulation | Relative Error (%) | Calibration Check |",
            "| --- | :---: | :---: | :---: | :---: |",
            f"| Initial Stiffness $K_0$ (kN/mm) | {exp_branch['initial_stiffness_k0_kn_per_mm']:.2f} | "
            f"{fem_branch['initial_stiffness_k0_kn_per_mm']:.2f} | "
            f"{k0_err:+.2f}% | {'PASS (<=15%)' if k0_err is not None and abs(k0_err) <= 15.0 else 'CHECK'} |",
            f"| Peak Load $P_{{\\max}}$ (kN) | {exp_branch['peak']['load_kn']:.2f} | "
            f"{fem_branch['peak']['load_kn']:.2f} | "
            f"{pmax_err:+.2f}% | {'PASS (<=10%)' if pmax_err is not None and abs(pmax_err) <= 10.0 else 'CHECK'} |",
            f"| Peak Displacement $\\Delta_{{\\max}}$ (mm) | {exp_branch['peak']['displacement_mm']:.2f} | "
            f"{fem_branch['peak']['displacement_mm']:.2f} | {dmax_err:+.2f}% | — |",
            f"| Ultimate Displacement $\\Delta_u$ (mm) | {exp_branch['ultimate']['displacement_mm']:.2f} | "
            f"{fem_branch['ultimate']['displacement_mm']:.2f} | {du_err:+.2f}% | — |",
            f"| Envelope Energy (kJ) | {exp_branch['envelope_energy_kj']:.3f} | "
            f"{fem_branch['envelope_energy_kj']:.3f} | {energy_err:+.2f}% | — |",
        ]
    )

    return {
        "initial_stiffness_error_pct": k0_err,
        "peak_load_error_pct": pmax_err,
        "peak_displacement_error_pct": dmax_err,
        "ultimate_displacement_error_pct": du_err,
        "envelope_energy_error_pct": energy_err,
        "passes_typical_structural_calibration": within_standard_bounds,
        "markdown_table": md_table,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Deterministic structural load-displacement, ductility, hysteresis, and FEM validator."
    )
    parser.add_argument(
        "--mode",
        choices=("auto", "monotonic", "cyclic"),
        default="auto",
        help="Curve analysis mode ('auto' uses cyclic if 'cycle' column exists, else monotonic).",
    )
    parser.add_argument("--input", required=True, help="Path to experimental curve (.csv/.tsv/.json).")
    parser.add_argument(
        "--fem-input",
        default=None,
        help="Optional path to FEM simulation backbone curve (.csv/.tsv/.json) for error audit.",
    )
    parser.add_argument(
        "--output",
        required=True,
        help="Path to output JSON report (must differ from input files).",
    )
    parser.add_argument(
        "--height-mm",
        type=float,
        default=None,
        help="Effective specimen shear span / story height H (mm) to compute drift ratios (%).",
    )
    parser.add_argument(
        "--elastic-ratio",
        type=float,
        default=0.40,
        help="Fraction of P_max for initial secant stiffness K0 (default: 0.40).",
    )
    parser.add_argument(
        "--park-ratio",
        type=float,
        default=0.75,
        help="Fraction of P_max for R. Park secant yield method (default: 0.75).",
    )
    parser.add_argument(
        "--ultimate-ratio",
        type=float,
        default=0.85,
        help="Post-peak fraction of P_max defining ultimate failure point (default: 0.85).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    in_path = Path(args.input)
    out_path = Path(args.output)
    inputs = [in_path]
    fem_path = Path(args.fem_input) if args.fem_input else None
    if fem_path is not None:
        inputs.append(fem_path)
    _guard_output_paths(inputs, out_path)

    disp, load, cycles = _extract_arrays(_load_curve_records(in_path))
    effective_mode = args.mode
    if effective_mode == "auto":
        effective_mode = "cyclic" if cycles is not None else "monotonic"

    if effective_mode == "cyclic":
        if cycles is None:
            raise ValueError("Cyclic mode requires an explicit integer 'cycle' column in input.")
        report: dict[str, Any] = analyze_cyclic_loops(
            disp,
            load,
            cycles,
            elastic_ratio=args.elastic_ratio,
            park_ratio=args.park_ratio,
            ultimate_ratio=args.ultimate_ratio,
            height_mm=args.height_mm,
        )
        exp_ref_branch = report["skeleton_branches"].get("positive_push")
    else:
        branch = analyze_backbone_branch(
            disp,
            load,
            elastic_ratio=args.elastic_ratio,
            park_ratio=args.park_ratio,
            ultimate_ratio=args.ultimate_ratio,
            height_mm=args.height_mm,
        )
        report = {
            "mode": "monotonic",
            "backbone": branch,
        }
        exp_ref_branch = branch

    if fem_path is not None and exp_ref_branch is not None:
        fem_d, fem_p, _ = _extract_arrays(_load_curve_records(fem_path))
        fem_branch = analyze_backbone_branch(
            fem_d,
            fem_p,
            elastic_ratio=args.elastic_ratio,
            park_ratio=args.park_ratio,
            ultimate_ratio=args.ultimate_ratio,
            height_mm=args.height_mm,
        )
        report["fem_backbone"] = fem_branch
        report["fem_validation"] = compare_fem_vs_experiment(exp_ref_branch, fem_branch)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
