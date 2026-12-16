#!/usr/bin/env python3
"""Deterministic nonlinear kinetics, adsorption isotherm & IUPAC EE/O analyzer.

Capabilities:
1. ``kinetics``: Nonlinear least-squares regression (``scipy.optimize.curve_fit``) for
   Pseudo-First-Order (PFO), Pseudo-Second-Order (PSO), Elovich, and Weber-Morris
   Intraparticle Diffusion models. Reports parameter estimates ± SE, 95% CI, nonlinear R^2,
   adjusted R^2, RMSE, reduced chi^2, and AICc rankings, plus a diagnostic check flagging
   spurious linearized Ho (t/q_t vs t) R^2 inflation.
2. ``isotherm``: Nonlinear regression for Langmuir (with separation factor R_L and optional
   dimensionless thermodynamic K0), Freundlich, Sips, and Temkin isotherms, flagging
   unconstrained q_max extrapolations when experimental saturation plateau is not reached.
3. ``aop-eeo``: Nonlinear pseudo-first-order pollutant decay fitting (k_obs, half-life t_1/2)
   and IUPAC Electrical Energy per Order (EE/O, kWh m^-3 order^-1) calculation for batch
   or flow reactors, including optional chemical-oxidant embodied energy equivalents.

Safety invariant: never overwrites the input file in-place.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
from scipy import optimize, stats

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def _guard_output_path(input_path: Path | None, output_path: Path) -> None:
    if input_path is not None and input_path.resolve() == output_path.resolve():
        raise ValueError(
            f"Refusing to overwrite input file in-place: {input_path}. "
            "Provide a distinct --output path."
        )


def _read_rows(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(f"Input file not found: {path}")
    suffix = path.suffix.lower()
    text = path.read_text(encoding="utf-8-sig")
    if suffix == ".json":
        obj = json.loads(text)
        if isinstance(obj, dict) and "data" in obj:
            return list(obj["data"])
        if isinstance(obj, list):
            return list(obj)
        raise ValueError(f"JSON input must be a list of row objects or {{'data': [...]}}: {path}")
    if suffix in (".csv", ".tsv"):
        delimiter = "\t" if suffix == ".tsv" else ","
        return list(csv.DictReader(text.splitlines(), delimiter=delimiter))
    raise ValueError(f"Unsupported input format '{suffix}' (use .csv, .tsv, or .json).")


def _fit_nonlinear_model(
    name: str,
    func: Callable[..., np.ndarray],
    param_names: list[str],
    x: np.ndarray,
    y: np.ndarray,
    p0: list[float],
    bounds: tuple[list[float], list[float]],
) -> dict[str, Any]:
    n = len(y)
    k = len(param_names)
    try:
        popt, pcov = optimize.curve_fit(
            func,
            x,
            y,
            p0=p0,
            bounds=bounds,
            maxfev=25000,
        )
    except Exception as exc:
        return {
            "model": name,
            "converged": False,
            "error": str(exc),
        }

    y_pred = func(x, *popt)
    residuals = y - y_pred
    rss = float(np.sum(residuals**2))
    tss = float(np.sum((y - np.mean(y)) ** 2))
    r2 = float(1.0 - rss / tss) if tss > 1e-15 else 1.0
    dof = n - k
    adj_r2 = float(1.0 - (1.0 - r2) * (n - 1) / dof) if dof > 0 else float("nan")
    rmse = float(math.sqrt(rss / n))

    # Marquardt's / environmental nonlinear reduced chi-squared: sum((y - y_hat)^2 / max(y_hat, eps)) / (n - k)
    denom_y = np.maximum(np.abs(y_pred), 1e-9)
    red_chi2 = float(np.sum((residuals**2) / denom_y) / dof) if dof > 0 else float("nan")

    rss_safe = max(rss, 1e-18)
    aic = float(n * math.log(rss_safe / n) + 2.0 * k)
    aicc = (
        float(aic + (2.0 * k * (k + 1)) / (n - k - 1))
        if (n - k - 1) > 0
        else aic
    )

    perr = (
        np.sqrt(np.maximum(np.diag(pcov), 0.0))
        if pcov is not None and np.all(np.isfinite(pcov))
        else np.full(k, float("nan"))
    )
    t_crit = float(stats.t.ppf(0.975, dof)) if dof > 0 else float("nan")

    params_out: dict[str, Any] = {}
    for pname, val, se in zip(param_names, popt, perr, strict=True):
        v_f = float(val)
        se_f = float(se) if np.isfinite(se) else None
        ci = (
            [v_f - t_crit * se_f, v_f + t_crit * se_f]
            if (se_f is not None and not math.isnan(t_crit))
            else None
        )
        params_out[pname] = {
            "estimate": v_f,
            "std_error": se_f,
            "ci95": ci,
        }

    return {
        "model": name,
        "converged": True,
        "n_points": n,
        "n_params": k,
        "parameters": params_out,
        "r2_nonlinear": r2,
        "adj_r2_nonlinear": None if math.isnan(adj_r2) else adj_r2,
        "rmse": rmse,
        "rss": rss,
        "reduced_chi2": None if math.isnan(red_chi2) else red_chi2,
        "aic": aic,
        "aicc": aicc,
    }


def _rank_models_by_aicc(models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    converged = [m for m in models if m.get("converged")]
    if not converged:
        return models
    min_aicc = min(float(m["aicc"]) for m in converged)
    weights_raw = [math.exp(-0.5 * (float(m["aicc"]) - min_aicc)) for m in converged]
    w_sum = sum(weights_raw) or 1.0
    for m, w in zip(converged, weights_raw, strict=True):
        m["delta_aicc"] = float(m["aicc"]) - min_aicc
        m["akaike_weight"] = float(w / w_sum)
    converged.sort(key=lambda item: float(item["aicc"]))
    failed = [m for m in models if not m.get("converged")]
    return converged + failed


def analyze_kinetics(
    rows: list[dict[str, Any]],
    c0: float | None = None,
    volume_l: float | None = None,
    mass_g: float | None = None,
) -> dict[str, Any]:
    """Fit nonlinear adsorption kinetics (PFO, PSO, Elovich, Weber-Morris) on (t, q_t)."""
    if not rows:
        raise ValueError("Empty input data for kinetics mode.")
    first = rows[0]
    t_col = next((k for k in ("t", "time", "time_min", "t_min") if k in first), None)
    if t_col is None:
        raise ValueError(f"Missing time column ('t' or 'time_min') in {list(first.keys())}.")

    q_col = next((k for k in ("q_t", "qt", "q_mg_g") if k in first), None)
    c_col = next((k for k in ("c_t", "ct", "c_mg_l") if k in first), None)

    t_all = np.asarray([float(r[t_col]) for r in rows], dtype=float)
    if q_col is not None:
        q_all = np.asarray([float(r[q_col]) for r in rows], dtype=float)
    elif c_col is not None:
        if c0 is None or volume_l is None or mass_g is None or mass_g <= 0 or volume_l <= 0:
            raise ValueError(
                "Computing q_t from c_t requires positive --c0, --volume-l, and --mass-g."
            )
        c_all = np.asarray([float(r[c_col]) for r in rows], dtype=float)
        q_all = ((c0 - c_all) * volume_l) / mass_g
    else:
        raise ValueError("Input must contain either 'q_t' or 'c_t' column.")

    # Filter t >= 0 and sort
    order = np.argsort(t_all)
    t = t_all[order]
    q = q_all[order]
    if np.any(t < 0):
        raise ValueError("Time values must be non-negative (>= 0).")
    pos_mask = t > 0
    if int(np.sum(pos_mask)) < 4:
        raise ValueError("Nonlinear kinetic model comparison requires >= 4 positive time points.")

    q_max_obs = float(np.max(q))
    if q_max_obs <= 0:
        raise ValueError("Observed uptake q_t must contain positive values.")

    def pfo(t_arr: np.ndarray, qe: float, k1: float) -> np.ndarray:
        return qe * (1.0 - np.exp(-k1 * t_arr))

    def pso(t_arr: np.ndarray, qe: float, k2: float) -> np.ndarray:
        return (qe * qe * k2 * t_arr) / (1.0 + qe * k2 * t_arr)

    def elovich(t_arr: np.ndarray, alpha: float, beta: float) -> np.ndarray:
        return (1.0 / beta) * np.log(1.0 + alpha * beta * t_arr)

    def intraparticle(t_arr: np.ndarray, k_id: float, intercept_c: float) -> np.ndarray:
        return k_id * np.sqrt(t_arr) + intercept_c

    t_mid = float(np.median(t[pos_mask]))
    k1_init = max(1e-4, 1.0 / max(t_mid, 1e-3))
    k2_init = max(1e-5, k1_init / max(q_max_obs, 1e-3))

    fits = [
        _fit_nonlinear_model(
            "Pseudo-First-Order (PFO)",
            pfo,
            ["q_e", "k_1"],
            t,
            q,
            p0=[q_max_obs, k1_init],
            bounds=([1e-9, 1e-9], [q_max_obs * 5.0, 1e4]),
        ),
        _fit_nonlinear_model(
            "Pseudo-Second-Order (PSO)",
            pso,
            ["q_e", "k_2"],
            t,
            q,
            p0=[q_max_obs * 1.05, k2_init],
            bounds=([1e-9, 1e-12], [q_max_obs * 5.0, 1e4]),
        ),
        _fit_nonlinear_model(
            "Elovich",
            elovich,
            ["alpha", "beta"],
            t[pos_mask],
            q[pos_mask],
            p0=[q_max_obs / max(t_mid, 1e-3), 2.0 / max(q_max_obs, 1e-3)],
            bounds=([1e-12, 1e-9], [1e8, 1e4]),
        ),
        _fit_nonlinear_model(
            "Weber-Morris Intraparticle Diffusion",
            intraparticle,
            ["k_id", "C"],
            t[pos_mask],
            q[pos_mask],
            p0=[q_max_obs / math.sqrt(float(np.max(t[pos_mask]))), 0.0],
            bounds=([0.0, -q_max_obs * 2.0], [1e6, q_max_obs * 2.0]),
        ),
    ]
    ranked = _rank_models_by_aicc(fits)

    # Diagnostic check for Ho's linearized PSO trap (t/q_t vs t)
    warnings: list[str] = []
    valid_lin = (t > 0) & (q > 0)
    lin_pso_r2: float | None = None
    if int(np.sum(valid_lin)) >= 3:
        t_v = t[valid_lin]
        tq_v = t_v / q[valid_lin]
        lin_res = stats.linregress(t_v, tq_v)
        lin_pso_r2 = float(lin_res.rvalue**2)
        pso_nl = next(
            (m for m in ranked if m["model"].startswith("Pseudo-Second-Order") and m["converged"]),
            None,
        )
        if pso_nl is not None and (lin_pso_r2 - float(pso_nl["r2_nonlinear"])) > 0.015:
            warnings.append(
                f"Linearized Ho PSO (t/q_t vs t) gives R^2={lin_pso_r2:.4f} vs true nonlinear "
                f"PSO R^2={pso_nl['r2_nonlinear']:.4f}: classic spurious correlation from plotting "
                "t on both axes. Report ONLY the nonlinear fit."
            )

    md_lines = [
        "| Kinetic Model (Nonlinear) | Key Parameters (± SE) | $R^2_{\\text{adj}}$ | RMSE | AICc | $\\Delta$AICc |",
        "| --- | --- | :---: | :---: | :---: | :---: |",
    ]
    for m in ranked:
        if not m.get("converged"):
            continue
        p_strs = []
        for pname, pinfo in m["parameters"].items():
            se = pinfo["std_error"]
            se_txt = f" ± {se:.4g}" if se is not None else ""
            p_strs.append(f"`{pname}` = {pinfo['estimate']:.4g}{se_txt}")
        adj_txt = f"{m['adj_r2_nonlinear']:.4f}" if m["adj_r2_nonlinear"] is not None else "—"
        md_lines.append(
            f"| {m['model']} | {', '.join(p_strs)} | {adj_txt} | {m['rmse']:.4g} | "
            f"{m['aicc']:.2f} | {m['delta_aicc']:.2f} |"
        )

    return {
        "mode": "kinetics",
        "best_model_by_aicc": ranked[0]["model"] if ranked and ranked[0].get("converged") else None,
        "linearized_pso_diagnostic_r2": lin_pso_r2,
        "models": ranked,
        "warnings": warnings,
        "markdown_table": "\n".join(md_lines),
    }


def analyze_isotherm(
    rows: list[dict[str, Any]],
    molar_mass_g_mol: float | None = None,
    temp_k: float = 298.15,
) -> dict[str, Any]:
    """Fit nonlinear Langmuir, Freundlich, Sips, and Temkin isotherms on (C_e, q_e)."""
    if not rows:
        raise ValueError("Empty input data for isotherm mode.")
    first = rows[0]
    ce_col = next((k for k in ("c_e", "ce", "ce_mg_l") if k in first), None)
    qe_col = next((k for k in ("q_e", "qe", "qe_mg_g") if k in first), None)
    if ce_col is None or qe_col is None:
        raise ValueError(
            f"Isotherm input requires 'c_e' and 'q_e' columns; got {list(first.keys())}."
        )

    ce_raw = np.asarray([float(r[ce_col]) for r in rows], dtype=float)
    qe_raw = np.asarray([float(r[qe_col]) for r in rows], dtype=float)
    mask = (ce_raw > 0) & (qe_raw > 0)
    ce = ce_raw[mask]
    qe = qe_raw[mask]
    if len(ce) < 4:
        raise ValueError("Nonlinear isotherm fitting requires >= 4 positive (C_e, q_e) points.")

    order = np.argsort(ce)
    ce = ce[order]
    qe = qe[order]
    q_max_obs = float(np.max(qe))
    ce_med = float(np.median(ce))

    def langmuir(c: np.ndarray, qmax: float, kl: float) -> np.ndarray:
        return (qmax * kl * c) / (1.0 + kl * c)

    def freundlich(c: np.ndarray, kf: float, inv_n: float) -> np.ndarray:
        return kf * np.power(c, inv_n)

    def sips(c: np.ndarray, qmax: float, ks: float, ms: float) -> np.ndarray:
        ksc = np.power(np.maximum(ks * c, 1e-15), ms)
        return (qmax * ksc) / (1.0 + ksc)

    def temkin(c: np.ndarray, bt: float, at: float) -> np.ndarray:
        return bt * np.log(np.maximum(at * c, 1e-12))

    fits = [
        _fit_nonlinear_model(
            "Langmuir",
            langmuir,
            ["q_max", "K_L"],
            ce,
            qe,
            p0=[q_max_obs * 1.15, 1.0 / max(ce_med, 1e-3)],
            bounds=([1e-6, 1e-9], [q_max_obs * 10.0, 1e5]),
        ),
        _fit_nonlinear_model(
            "Freundlich",
            freundlich,
            ["K_F", "inv_n"],
            ce,
            qe,
            p0=[q_max_obs / (max(float(np.max(ce)), 1.0) ** 0.4), 0.4],
            bounds=([1e-9, 1e-4], [1e6, 5.0]),
        ),
        _fit_nonlinear_model(
            "Sips (Langmuir-Freundlich)",
            sips,
            ["q_max", "K_S", "m_S"],
            ce,
            qe,
            p0=[q_max_obs * 1.2, 1.0 / max(ce_med, 1e-3), 1.0],
            bounds=([1e-6, 1e-9, 0.05], [q_max_obs * 10.0, 1e5, 5.0]),
        ),
        _fit_nonlinear_model(
            "Temkin",
            temkin,
            ["B_T", "A_T"],
            ce,
            qe,
            p0=[max(q_max_obs / 4.0, 1e-3), 10.0 / max(float(np.min(ce)), 1e-3)],
            bounds=([1e-9, 1e-9], [1e6, 1e8]),
        ),
    ]
    ranked = _rank_models_by_aicc(fits)
    warnings: list[str] = []
    thermodynamics: dict[str, Any] | None = None

    lang = next((m for m in ranked if m["model"] == "Langmuir" and m["converged"]), None)
    if lang is not None:
        qmax_est = float(lang["parameters"]["q_max"]["estimate"])
        kl_est = float(lang["parameters"]["K_L"]["estimate"])  # L/mg when C_e is mg/L
        if qmax_est > 1.8 * q_max_obs:
            warnings.append(
                f"Fitted Langmuir q_max ({qmax_est:.2f}) exceeds 1.8x maximum measured q_e "
                f"({q_max_obs:.2f}); experimental concentrations did not reach a saturation plateau."
            )
        c0_cols = [float(r["c_0"]) for r in rows if r.get("c_0") not in (None, "")]
        ref_concs = np.asarray(c0_cols, dtype=float) if c0_cols else ce
        rl_vals = 1.0 / (1.0 + kl_est * ref_concs)
        lang["separation_factor_RL_range"] = [float(np.min(rl_vals)), float(np.max(rl_vals))]

        if molar_mass_g_mol is not None and molar_mass_g_mol > 0:
            # Convert K_L (L/mg) -> L/mol: K_L * 1000 (mg/g) * M_w (g/mol), multiplied by C^0 = 1 mol/L
            k0_dimless = kl_est * 1000.0 * molar_mass_g_mol
            delta_g_kj_mol = -8.314462618 * temp_k * math.log(max(k0_dimless, 1e-15)) / 1000.0
            thermodynamics = {
                "temperature_k": temp_k,
                "adsorbate_molar_mass_g_mol": molar_mass_g_mol,
                "k_langmuir_l_per_mg": kl_est,
                "k0_dimensionless_standard_state": k0_dimless,
                "delta_G0_kj_per_mol": delta_g_kj_mol,
                "note": "K0 converted from L/mg to dimensionless standard state (1 mol/L, gamma=1) per Lima/Tran thermodynamic consistency rules.",
            }

    md_lines = [
        "| Isotherm Model (Nonlinear) | Key Parameters (± SE) | $R^2_{\\text{adj}}$ | RMSE | AICc | $\\Delta$AICc |",
        "| --- | --- | :---: | :---: | :---: | :---: |",
    ]
    for m in ranked:
        if not m.get("converged"):
            continue
        p_strs = []
        for pname, pinfo in m["parameters"].items():
            se = pinfo["std_error"]
            se_txt = f" ± {se:.4g}" if se is not None else ""
            p_strs.append(f"`{pname}` = {pinfo['estimate']:.4g}{se_txt}")
        adj_txt = f"{m['adj_r2_nonlinear']:.4f}" if m["adj_r2_nonlinear"] is not None else "—"
        md_lines.append(
            f"| {m['model']} | {', '.join(p_strs)} | {adj_txt} | {m['rmse']:.4g} | "
            f"{m['aicc']:.2f} | {m['delta_aicc']:.2f} |"
        )

    out: dict[str, Any] = {
        "mode": "isotherm",
        "max_observed_qe": q_max_obs,
        "best_model_by_aicc": ranked[0]["model"] if ranked and ranked[0].get("converged") else None,
        "models": ranked,
        "warnings": warnings,
        "markdown_table": "\n".join(md_lines),
    }
    if thermodynamics is not None:
        out["thermodynamics"] = thermodynamics
    return out


def analyze_aop_eeo(
    rows: list[dict[str, Any]] | None,
    power_kw: float,
    volume_l: float | None = None,
    flow_m3_h: float | None = None,
    c_in: float | None = None,
    c_out: float | None = None,
    oxidant_conc_mm: float = 0.0,
    oxidant_molar_mass_g_mol: float = 0.0,
    oxidant_kwh_per_kg: float = 0.0,
) -> dict[str, Any]:
    """Fit nonlinear pseudo-first-order decay k_obs and compute IUPAC EE/O (Bolton et al., 2001)."""
    if power_kw < 0:
        raise ValueError("--power-kw must be >= 0.")

    out: dict[str, Any] = {"mode": "aop-eeo", "power_kw": power_kw}

    if rows is not None:
        if not rows:
            raise ValueError("Empty time-series input for aop-eeo.")
        first = rows[0]
        t_col = next((k for k in ("t", "time", "time_min", "t_min") if k in first), None)
        c_col = next((k for k in ("c_t", "ct", "c", "c_mg_l", "c_over_c0") if k in first), None)
        if t_col is None or c_col is None:
            raise ValueError("aop-eeo input requires 't' (min) and 'c_t' (or 'c_over_c0') columns.")

        t = np.asarray([float(r[t_col]) for r in rows], dtype=float)
        c = np.asarray([float(r[c_col]) for r in rows], dtype=float)
        order = np.argsort(t)
        t = t[order]
        c = c[order]
        if len(t) < 3 or c[0] <= 0:
            raise ValueError("Require >= 3 time points with initial concentration > 0.")

        def decay(t_arr: np.ndarray, c_init: float, k_obs: float) -> np.ndarray:
            return c_init * np.exp(-k_obs * t_arr)

        k_guess = max(1e-4, -math.log(max(float(c[-1] / c[0]), 1e-6)) / max(float(t[-1]), 1e-3))
        fit = _fit_nonlinear_model(
            "Pseudo-First-Order Decay",
            decay,
            ["C_0_fitted", "k_obs_min_inv"],
            t,
            c,
            p0=[float(c[0]), k_guess],
            bounds=([1e-12, 1e-9], [float(c[0]) * 2.0, 1e3]),
        )
        if not fit.get("converged"):
            raise RuntimeError(f"Decay regression failed to converge: {fit.get('error')}")

        k_obs = float(fit["parameters"]["k_obs_min_inv"]["estimate"])
        half_life_min = math.log(2.0) / k_obs
        removal_pct = float((1.0 - c[-1] / c[0]) * 100.0)
        log_orders = float(math.log10(c[0] / max(float(c[-1]), 1e-12)))
        out["kinetics"] = {
            "fit": fit,
            "k_obs_min_inv": k_obs,
            "half_life_min": half_life_min,
            "total_time_min": float(t[-1]),
            "removal_efficiency_pct": removal_pct,
            "log10_orders_removed": log_orders,
        }

        if volume_l is not None:
            if volume_l <= 0:
                raise ValueError("--volume-l must be > 0 for batch EE/O.")
            # Exact IUPAC batch formula: EE/O = (1000 * ln(10) / 60) * P / (V * k_obs)
            eeo_elec = (1000.0 * math.log(10.0) / 60.0) * power_kw / (volume_l * k_obs)
            out["reactor_type"] = "batch"
            out["volume_l"] = volume_l
            out["eeo_electrical_kwh_m3_order"] = float(eeo_elec)
            if (
                oxidant_conc_mm > 0
                and oxidant_molar_mass_g_mol > 0
                and oxidant_kwh_per_kg > 0
                and log_orders > 0
            ):
                # mM = mmol/L = mol/m^3; mass per m^3 (kg/m^3) = (mM * M_w_g_mol) / 1000
                ox_kg_per_m3 = (oxidant_conc_mm * oxidant_molar_mass_g_mol) / 1000.0
                eeo_chem = (ox_kg_per_m3 * oxidant_kwh_per_kg) / log_orders
                out["eeo_chemical_equiv_kwh_m3_order"] = float(eeo_chem)
                out["eeo_total_kwh_m3_order"] = float(eeo_elec + eeo_chem)
    else:
        # Continuous-flow IUPAC formula: EE/O = P / (F * log10(C_in / C_out))
        if (
            flow_m3_h is None
            or flow_m3_h <= 0
            or c_in is None
            or c_out is None
            or c_in <= c_out
            or c_out <= 0
        ):
            raise ValueError(
                "Flow-mode EE/O without --input requires --flow-m3-h > 0 and --c-in > --c-out > 0."
            )
        log_orders = math.log10(c_in / c_out)
        eeo_elec = power_kw / (flow_m3_h * log_orders)
        out["reactor_type"] = "continuous-flow"
        out["flow_m3_h"] = flow_m3_h
        out["log10_orders_removed"] = log_orders
        out["eeo_electrical_kwh_m3_order"] = float(eeo_elec)

    return out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Environmental engineering nonlinear kinetics, isotherm & IUPAC EE/O analyzer."
    )
    parser.add_argument(
        "--mode",
        required=True,
        choices=("kinetics", "isotherm", "aop-eeo"),
        help="Modeling workflow to run.",
    )
    parser.add_argument(
        "--input",
        default=None,
        help="Path to input .csv, .tsv, or .json dataset.",
    )
    parser.add_argument(
        "--output",
        required=True,
        help="Path to output .json report (must differ from --input).",
    )
    parser.add_argument("--c0", type=float, default=None, help="Initial concentration C0 (mg/L).")
    parser.add_argument("--volume-l", type=float, default=None, help="Solution volume V (L).")
    parser.add_argument("--mass-g", type=float, default=None, help="Adsorbent mass m (g).")
    parser.add_argument(
        "--molar-mass-g-mol",
        type=float,
        default=None,
        help="Adsorbate molar mass (g/mol) for dimensionless thermodynamic K0 conversion.",
    )
    parser.add_argument(
        "--temp-k",
        type=float,
        default=298.15,
        help="Absolute temperature T in Kelvin (default: 298.15 K).",
    )
    parser.add_argument(
        "--power-kw",
        type=float,
        default=0.0,
        help="Applied electrical/lamp/ultrasound/electrochemical power P (kW) for aop-eeo.",
    )
    parser.add_argument(
        "--flow-m3-h",
        type=float,
        default=None,
        help="Volumetric flow rate F (m^3/h) for continuous-flow aop-eeo.",
    )
    parser.add_argument("--c-in", type=float, default=None, help="Influent concentration C_in.")
    parser.add_argument("--c-out", type=float, default=None, help="Effluent concentration C_out.")
    parser.add_argument(
        "--oxidant-conc-mm",
        type=float,
        default=0.0,
        help="Dosed chemical oxidant concentration (mM) for embodied energy EE/O.",
    )
    parser.add_argument(
        "--oxidant-molar-mass",
        type=float,
        default=0.0,
        help="Chemical oxidant molar mass (g/mol), e.g., 34.01 for H2O2 or 307.38 for Oxone.",
    )
    parser.add_argument(
        "--oxidant-kwh-per-kg",
        type=float,
        default=0.0,
        help="Embodied electrical energy factor of oxidant (kWh/kg).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    in_path = Path(args.input) if args.input else None
    out_path = Path(args.output)
    _guard_output_path(in_path, out_path)

    rows = _read_rows(in_path) if in_path is not None else None
    if args.mode == "kinetics":
        if rows is None:
            raise ValueError("--input is required for kinetics mode.")
        report = analyze_kinetics(
            rows,
            c0=args.c0,
            volume_l=args.volume_l,
            mass_g=args.mass_g,
        )
    elif args.mode == "isotherm":
        if rows is None:
            raise ValueError("--input is required for isotherm mode.")
        report = analyze_isotherm(
            rows,
            molar_mass_g_mol=args.molar_mass_g_mol,
            temp_k=args.temp_k,
        )
    elif args.mode == "aop-eeo":
        report = analyze_aop_eeo(
            rows,
            power_kw=args.power_kw,
            volume_l=args.volume_l,
            flow_m3_h=args.flow_m3_h,
            c_in=args.c_in,
            c_out=args.c_out,
            oxidant_conc_mm=args.oxidant_conc_mm,
            oxidant_molar_mass_g_mol=args.oxidant_molar_mass,
            oxidant_kwh_per_kg=args.oxidant_kwh_per_kg,
        )
    else:
        raise ValueError(f"Unsupported mode: {args.mode}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
