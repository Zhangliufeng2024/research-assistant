"""Numerical and rendering tests for Wave 2.1 scientific script fixes."""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import matplotlib
import numpy as np
import pandas as pd
import pytest
from scipy import stats as sp_stats

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
PLOT_DATA_PATH = REPO_ROOT / ".claude" / "skills" / "figure-generation" / "scripts" / "plot_data.py"
CARBON_CALC_PATH = REPO_ROOT / ".claude" / "skills" / "lca-carbon" / "scripts" / "carbon_calculator.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def plot_mod():
    return _load_module("wave2_plot_data", PLOT_DATA_PATH)


@pytest.fixture(scope="module")
def carbon_mod():
    return _load_module("wave2_carbon_calculator", CARBON_CALC_PATH)


# ---------------------------------------------------------------------------
# 1. plot_data.py: Scatter regression 95% CI band
# ---------------------------------------------------------------------------


class TestPlotScatterConfidenceBand:
    def test_ci_band_matches_analytic_student_t_formula(self, plot_mod):
        x = np.array([1.0, 2.0, 3.0, 4.0], dtype=float)
        y = np.array([2.1, 3.9, 6.2, 7.8], dtype=float)
        df = pd.DataFrame({"x": x, "y": y})

        n = len(x)
        slope, intercept, _r, _p, std_err = sp_stats.linregress(x, y)
        y_hat = slope * x + intercept
        s_e = float(np.sqrt(np.sum((y - y_hat) ** 2) / (n - 2)))
        x_mean = float(np.mean(x))
        s_xx = float(np.sum((x - x_mean) ** 2))
        t_crit = float(sp_stats.t.ppf(0.975, df=n - 2))

        fig, ax = plt.subplots(figsize=(4, 3))
        try:
            args = argparse.Namespace(x="x", y="y", group=None)
            plot_mod.plot_scatter(ax, df, args)

            # fill_between creates a PolyCollection after scatter's PathCollection
            assert len(ax.collections) >= 2
            ci_poly = ax.collections[-1]
            verts = ci_poly.get_paths()[0].vertices

            # Check CI bounds at x_min (1.0) and x_max (4.0)
            for x0 in (1.0, 4.0):
                matching = verts[np.isclose(verts[:, 0], x0, atol=1e-9)]
                assert len(matching) >= 2
                y_low = float(matching[:, 1].min())
                y_high = float(matching[:, 1].max())
                half_width = 0.5 * (y_high - y_low)

                expected_se = s_e * np.sqrt(1.0 / n + ((x0 - x_mean) ** 2) / s_xx)
                expected_half_width = t_crit * expected_se
                assert half_width == pytest.approx(expected_half_width, rel=1e-6, abs=1e-9)

                # Guard against regression to old buggy 1.96 * slope_std_err formula
                buggy_half_width = 1.96 * std_err * np.sqrt(1.0 / n + ((x0 - x_mean) ** 2) / s_xx)
                assert half_width > buggy_half_width * 2.0
        finally:
            plt.close(fig)

    @pytest.mark.parametrize(
        "df",
        [
            pd.DataFrame({"x": [1.0, 2.0], "y": [3.0, 5.0]}),  # n <= 2
            pd.DataFrame({"x": [4.0, 4.0, 4.0, 4.0], "y": [1.0, 2.0, 3.0, 4.0]}),  # S_xx == 0
        ],
    )
    def test_scatter_handles_degenerate_regression_boundaries(self, plot_mod, df):
        fig, ax = plt.subplots(figsize=(4, 3))
        try:
            args = argparse.Namespace(x="x", y="y", group=None)
            plot_mod.plot_scatter(ax, df, args)
            # Points are plotted, but no regression line or CI band is drawn
            assert len(ax.lines) == 0
            assert len(ax.collections) == 1
        finally:
            plt.close(fig)


# ---------------------------------------------------------------------------
# 2. plot_data.py: ROC curve AUC under NumPy 2.x
# ---------------------------------------------------------------------------


class TestPlotRocNumpy2:
    def test_plot_roc_computes_exact_auc_and_renders(self, plot_mod, tmp_path):
        assert hasattr(np, "trapezoid")

        df = pd.DataFrame(
            {
                "fpr": [0.0, 0.2, 0.5, 1.0],
                "tpr": [0.0, 0.7, 0.9, 1.0],
            }
        )
        # Expected area = 0.5*(0+0.7)*0.2 + 0.5*(0.7+0.9)*0.3 + 0.5*(0.9+1.0)*0.5 = 0.785
        fig, ax = plt.subplots(figsize=(4, 4))
        try:
            args = argparse.Namespace(x="fpr", y="tpr", group=None)
            plot_mod.plot_roc(ax, df, args)
            legend = ax.get_legend()
            assert legend is not None
            labels = [t.get_text() for t in legend.get_texts()]
            assert labels == ["AUC = 0.785"]
        finally:
            plt.close(fig)

        # Verify grouped ROC and end-to-end CLI output
        grouped_csv = tmp_path / "roc_grouped.csv"
        out_png = tmp_path / "roc.png"
        pd.DataFrame(
            {
                "fpr": [0.0, 0.0, 1.0, 0.0, 0.5, 1.0],
                "tpr": [0.0, 1.0, 1.0, 0.0, 0.5, 1.0],
                "model": ["perfect", "perfect", "perfect", "random", "random", "random"],
            }
        ).to_csv(grouped_csv, index=False)

        proc = subprocess.run(
            [
                sys.executable,
                str(PLOT_DATA_PATH),
                str(grouped_csv),
                "--type",
                "roc",
                "--group",
                "model",
                "-o",
                str(out_png),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert out_png.is_file() and out_png.stat().st_size > 0


# ---------------------------------------------------------------------------
# 3. plot_data.py: Forest plot null reference line & right-side CI coordinates
# ---------------------------------------------------------------------------


def _extract_axvline_x(ax: plt.Axes) -> float:
    vertical_xs = []
    for line in ax.lines:
        xdata = np.asarray(line.get_xdata(), dtype=float)
        if len(xdata) == 2 and np.isclose(xdata[0], xdata[1]):
            vertical_xs.append(float(xdata[0]))
    assert len(vertical_xs) == 1, f"Expected 1 vertical reference line, found {vertical_xs}"
    return vertical_xs[0]


class TestPlotForestFixes:
    def test_positive_ratio_metrics_default_null_to_one(self, plot_mod):
        # Typical OR / HR values (all > 0) must get null line at 1.0, NOT 0.0
        df = pd.DataFrame(
            {
                "label": ["Study A", "Study B", "Study C"],
                "effect": [0.75, 1.25, 2.40],
                "ci_low": [0.55, 0.95, 1.50],
                "ci_high": [1.02, 1.65, 3.80],
            }
        )
        fig, ax = plt.subplots(figsize=(5, 3))
        try:
            plot_mod.plot_forest(ax, df, argparse.Namespace())
            assert _extract_axvline_x(ax) == pytest.approx(1.0)
        finally:
            plt.close(fig)

    def test_difference_metrics_default_null_to_zero(self, plot_mod):
        # Negative MD (< -5) previously triggered the inverted heuristic -> 1; must be 0.0
        df_neg = pd.DataFrame(
            {
                "label": ["Trial 1", "Trial 2"],
                "effect": [-8.0, -2.5],
                "ci_low": [-12.0, -5.0],
                "ci_high": [-4.0, 0.0],
            }
        )
        fig, ax = plt.subplots(figsize=(5, 3))
        try:
            plot_mod.plot_forest(ax, df_neg, argparse.Namespace())
            assert _extract_axvline_x(ax) == pytest.approx(0.0)
        finally:
            plt.close(fig)

        # Positive MD / SMD indicated by metric/xlabel must also use 0.0
        df_pos_md = pd.DataFrame(
            {
                "label": ["Trial 1", "Trial 2"],
                "effect": [0.45, 0.80],
                "ci_low": [0.15, 0.30],
                "ci_high": [0.75, 1.30],
            }
        )
        fig2, ax2 = plt.subplots(figsize=(5, 3))
        try:
            plot_mod.plot_forest(ax2, df_pos_md, argparse.Namespace(xlabel="Mean Difference (MD)"))
            assert _extract_axvline_x(ax2) == pytest.approx(0.0)
        finally:
            plt.close(fig2)

    def test_explicit_null_value_overrides_inference(self, plot_mod):
        df = pd.DataFrame(
            {
                "label": ["A", "B"],
                "effect": [1.5, 2.2],
                "ci_low": [1.1, 1.6],
                "ci_high": [2.0, 3.1],
            }
        )
        fig, ax = plt.subplots(figsize=(5, 3))
        try:
            plot_mod.plot_forest(ax, df, argparse.Namespace(), null_value=0.0)
            assert _extract_axvline_x(ax) == pytest.approx(0.0)
        finally:
            plt.close(fig)

        fig2, ax2 = plt.subplots(figsize=(5, 3))
        try:
            plot_mod.plot_forest(ax2, df, argparse.Namespace(null_value=0.5))
            assert _extract_axvline_x(ax2) == pytest.approx(0.5)
        finally:
            plt.close(fig2)

    def test_ci_annotations_stay_within_reasonable_axes_coordinates(self, plot_mod, tmp_path):
        # Large data scale (ci_high up to 500) previously blew text out to x=550 in axes coords
        df = pd.DataFrame(
            {
                "label": ["S1", "S2", "S3"],
                "effect": [120.0, 250.0, 400.0],
                "ci_low": [80.0, 190.0, 310.0],
                "ci_high": [160.0, 310.0, 500.0],
            }
        )
        fig, ax = plt.subplots(figsize=(5, 3))
        try:
            plot_mod.plot_forest(ax, df, argparse.Namespace(null_value=0.0))
            fig.canvas.draw()
            assert len(ax.texts) == 3

            for txt in ax.texts:
                disp_pt = txt.get_transform().transform(txt.get_position())
                axes_x, axes_y = ax.transAxes.inverted().transform(disp_pt)
                assert 1.0 <= axes_x <= 1.1
                assert 0.0 <= axes_y <= 1.0

            out_pdf = tmp_path / "forest.png"
            fig.savefig(out_pdf, dpi=150, bbox_inches="tight")
            assert out_pdf.is_file() and out_pdf.stat().st_size > 0
        finally:
            plt.close(fig)


# ---------------------------------------------------------------------------
# 4. carbon_calculator.py: Unknown factors & building cooling energy balance
# ---------------------------------------------------------------------------


class TestCarbonCalculatorFixes:
    def test_unknown_factors_raise_value_error(self, carbon_mod):
        with pytest.raises(ValueError, match="unobtanium"):
            carbon_mod.calculate_material_emissions("unobtanium", 100.0)

        with pytest.raises(ValueError, match="fusion_power"):
            carbon_mod.calculate_energy_emissions("fusion_power", 500.0)

        with pytest.raises(ValueError, match="hyperloop"):
            carbon_mod.calculate_transport_emissions("hyperloop", 10.0, 200.0)

    def test_project_emissions_strict_by_default_and_nonstrict_records_warnings(self, carbon_mod):
        project = {
            "name": "Mixed Project",
            "materials": [
                {"name": "concrete_c30", "quantity_kg": 1000.0},
                {"name": "mystery_alloy", "quantity_kg": 200.0},
            ],
            "energy": [{"type": "plasma_grid", "quantity": 100.0}],
            "transport": [{"mode": "teleport", "mass_tonnes": 5.0, "distance_km": 10.0}],
        }

        with pytest.raises(ValueError) as exc_info:
            carbon_mod.calculate_project_emissions(project)
        msg = str(exc_info.value)
        assert "mystery_alloy" in msg
        assert "plasma_grid" in msg
        assert "teleport" in msg

        non_strict = carbon_mod.calculate_project_emissions(project, strict=False)
        assert non_strict["total_emissions_kg_CO2eq"] == pytest.approx(132.1)
        unknown_names = {u["name"] for u in non_strict["unknown_factors"]}
        assert unknown_names == {"mystery_alloy", "plasma_grid", "teleport"}

    def test_cli_rejects_unknown_factors_by_default(self, tmp_path):
        proc_mat = subprocess.run(
            [sys.executable, str(CARBON_CALC_PATH), "--material", "unobtanium", "--quantity", "50"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc_mat.returncode != 0
        assert "unobtanium" in proc_mat.stderr

        proj_file = tmp_path / "project.json"
        proj_file.write_text(
            json.dumps(
                {
                    "name": "CLI Test",
                    "materials": [
                        {"name": "concrete_c30", "quantity_kg": 1000.0},
                        {"name": "mystery_brick", "quantity_kg": 500.0},
                    ],
                }
            ),
            encoding="utf-8",
        )

        proc_strict = subprocess.run(
            [sys.executable, str(CARBON_CALC_PATH), "--input", str(proj_file)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc_strict.returncode != 0
        assert "mystery_brick" in proc_strict.stderr

        proc_nonstrict = subprocess.run(
            [sys.executable, str(CARBON_CALC_PATH), "--input", str(proj_file), "--non-strict"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc_nonstrict.returncode == 0, proc_nonstrict.stderr
        assert "mystery_brick" in proc_nonstrict.stderr
        payload = json.loads(proc_nonstrict.stdout)
        assert payload["total_emissions_kg_CO2eq"] == pytest.approx(132.1)
        assert payload["unknown_factors"][0]["name"] == "mystery_brick"

    def test_energy_balance_cooling_removes_heat_thermodynamically(self, carbon_mod):
        # Steady-state cooling: 100 + 50 heat gains balanced by 30 envelope/vent losses + 120 cooling extraction
        res = carbon_mod.calculate_energy_balance(
            solar_gains=100.0,
            internal_gains=50.0,
            heating_input=0.0,
            cooling_input=120.0,
            transmission_losses=20.0,
            infiltration_losses=5.0,
            ventilation_losses=5.0,
            dhw=0.0,
        )
        assert res["inputs"]["total"] == pytest.approx(150.0)
        assert res["outputs"]["total"] == pytest.approx(150.0)
        assert res["outputs"]["cooling_input"] == pytest.approx(120.0)
        assert res["net_storage"] == pytest.approx(0.0)
        assert res["balance_check"] is True

        # Increasing cooling must decrease net thermal storage (heat extraction)
        res_more_cooling = carbon_mod.calculate_energy_balance(
            solar_gains=100.0,
            internal_gains=50.0,
            heating_input=0.0,
            cooling_input=140.0,
            transmission_losses=20.0,
            infiltration_losses=5.0,
            ventilation_losses=5.0,
            dhw=0.0,
        )
        assert res_more_cooling["net_storage"] == pytest.approx(-20.0)
        assert res_more_cooling["balance_check"] is False
