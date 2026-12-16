"""End-to-end unit and numerical accuracy tests for the 3 engineering discipline skills."""

from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = REPO_ROOT / ".claude" / "skills"

CS_SCRIPT = SKILLS_DIR / "computer-science-ai" / "scripts" / "ml_benchmark_stats.py"
CIVIL_SCRIPT = SKILLS_DIR / "civil-structural-engineering" / "scripts" / "structural_curve_analyzer.py"
ENV_SCRIPT = SKILLS_DIR / "environmental-engineering" / "scripts" / "env_kinetics_isotherm.py"
RUNTIME_SCRIPT = SKILLS_DIR / "_shared" / "skill_runtime.py"


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_all_three_engineering_skills_contain_constraints_counterexamples_templates_and_scripts() -> None:
    """Each upgraded engineering skill must specify constraints, counter-examples, templates, and scripts."""
    expected = [
        (
            "computer-science-ai",
            "scripts/ml_benchmark_stats.py",
            "assets/cs_experiment_and_ablation_templates.md",
            "references/ml_systems_checklist.md",
        ),
        (
            "civil-structural-engineering",
            "scripts/structural_curve_analyzer.py",
            "assets/civil_test_and_fem_templates.md",
            "references/fem_and_code_checklist.md",
        ),
        (
            "environmental-engineering",
            "scripts/env_kinetics_isotherm.py",
            "assets/env_qaqc_and_kinetics_templates.md",
            "references/env_qaqc_and_modeling.md",
        ),
    ]
    for skill_name, script_rel, asset_rel, ref_rel in expected:
        root = SKILLS_DIR / skill_name
        text = (root / "SKILL.md").read_text(encoding="utf-8")
        assert "Constraints (Red Lines)" in text
        assert "Counter-Examples & Desk-Reject Traps" in text
        assert "run_script(" in text
        assert script_rel in text
        assert asset_rel in text
        assert ref_rel in text
        assert (root / script_rel).is_file()
        assert (root / asset_rel).is_file()
        assert (root / ref_rel).is_file()


def test_all_three_scripts_prevent_inplace_input_overwrite(tmp_path: Path) -> None:
    """All three helper scripts must refuse to overwrite their input file in-place."""
    cs_mod = _load_module("cs_stats", CS_SCRIPT)
    civil_mod = _load_module("civil_curve", CIVIL_SCRIPT)
    env_mod = _load_module("env_kin", ENV_SCRIPT)

    sample = tmp_path / "data.json"
    original = '{"methods": {"A": [1.0, 2.0, 3.0], "B": [2.0, 3.0, 4.0]}}'
    sample.write_text(original, encoding="utf-8")

    with pytest.raises(ValueError, match="Refusing to overwrite input file"):
        cs_mod.main(["--mode", "multi-seed", "--input", str(sample), "--output", str(sample)])
    with pytest.raises(ValueError, match="Refusing to overwrite input file"):
        civil_mod.main(["--mode", "monotonic", "--input", str(sample), "--output", str(sample)])
    with pytest.raises(ValueError, match="Refusing to overwrite input file"):
        env_mod.main(["--mode", "kinetics", "--input", str(sample), "--output", str(sample)])

    assert sample.read_text(encoding="utf-8") == original


def test_cs_ml_benchmark_stats_modes_and_inprocess_runtime(tmp_path: Path) -> None:
    """Verify multi-seed, paired-predictions (McNemar), latency, and unbiased Pass@k modes."""
    runtime = _load_module("skill_runtime", RUNTIME_SCRIPT)

    # 1. Multi-seed via run_script_inprocess (frozen-exe path)
    seeds_csv = tmp_path / "seeds.csv"
    seeds_csv.write_text(
        "seed,Baseline,Ours\n"
        "42,80.1,82.3\n"
        "43,79.8,82.0\n"
        "44,80.4,82.7\n"
        "45,80.0,82.2\n"
        "46,80.2,82.3\n",
        encoding="utf-8",
    )
    seeds_out = tmp_path / "seeds_out.json"
    res = runtime.run_script_inprocess(
        str(CS_SCRIPT),
        [
            "--mode",
            "multi-seed",
            "--input",
            str(seeds_csv),
            "--baseline",
            "Baseline",
            "--n-boot",
            "2000",
            "--output",
            str(seeds_out),
        ],
    )
    assert res == 0
    report = json.loads(seeds_out.read_text(encoding="utf-8"))
    assert report["summaries"]["Baseline"]["n_seeds"] == 5
    assert report["summaries"]["Baseline"]["mean"] == pytest.approx(80.10, abs=1e-6)
    assert report["summaries"]["Ours"]["mean"] == pytest.approx(82.30, abs=1e-6)
    comp = report["comparisons"][0]
    assert comp["mean_delta"] == pytest.approx(2.20, abs=1e-6)
    assert comp["holm_adjusted_pvalue"] < 0.05
    assert "| Ours |" in report["markdown_table"]

    # 2. Paired predictions (McNemar exact test: n10=2, n01=12 -> exact p = 2*binom.cdf(2, 14, 0.5))
    cs_mod = _load_module("cs_stats_direct", CS_SCRIPT)
    items = (
        [{"correct_a": 1, "correct_b": 1}] * 30
        + [{"correct_a": 1, "correct_b": 0}] * 2
        + [{"correct_a": 0, "correct_b": 1}] * 12
        + [{"correct_a": 0, "correct_b": 0}] * 6
    )
    preds_in = tmp_path / "preds.json"
    preds_out = tmp_path / "preds_out.json"
    preds_in.write_text(json.dumps({"items": items}), encoding="utf-8")
    assert (
        cs_mod.main(
            [
                "--mode",
                "paired-predictions",
                "--input",
                str(preds_in),
                "--n-boot",
                "2000",
                "--output",
                str(preds_out),
            ]
        )
        == 0
    )
    mcn = json.loads(preds_out.read_text(encoding="utf-8"))["mcnemar"]
    assert mcn["a_only_correct_n10"] == 2
    assert mcn["b_only_correct_n01"] == 12
    assert mcn["discordant_pairs"] == 14
    # Exact binomial two-sided for k=2, n=14, p=0.5: 2 * (1 + 14 + 91) / 16384 = 212 / 16384 = 0.012939453125
    assert mcn["exact_pvalue"] == pytest.approx(212.0 / 16384.0, rel=1e-6)

    # 3. Latency mode with warmup exclusion
    lat_in = tmp_path / "latency.json"
    lat_out = tmp_path / "latency_out.json"
    # 3 slow warmup runs (500 ms) followed by 10 steady runs (20 ms), 100 tokens/step -> 5000 tok/s
    lat_in.write_text(
        json.dumps({"latency_ms": [500.0, 450.0, 400.0] + [20.0] * 10}),
        encoding="utf-8",
    )
    assert (
        cs_mod.main(
            [
                "--mode",
                "latency",
                "--input",
                str(lat_in),
                "--warmup",
                "3",
                "--tokens-per-step",
                "100",
                "--output",
                str(lat_out),
            ]
        )
        == 0
    )
    lat_rep = json.loads(lat_out.read_text(encoding="utf-8"))
    assert lat_rep["steady_state_count"] == 10
    assert lat_rep["p50_ms"] == pytest.approx(20.0)
    assert lat_rep["p99_ms"] == pytest.approx(20.0)
    assert lat_rep["throughput_tokens_per_sec"] == pytest.approx(5000.0)

    # 4. Unbiased Pass@k: n=10, c=5 -> pass@1 = 0.5, pass@2 = 1 - C(5,2)/C(10,2) = 1 - 10/45 = 7/9
    pk_in = tmp_path / "passk.json"
    pk_out = tmp_path / "passk_out.json"
    pk_in.write_text(json.dumps({"problems": [{"n": 10, "c": 5}, {"n": 10, "c": 5}]}), encoding="utf-8")
    assert (
        cs_mod.main(
            [
                "--mode",
                "pass-at-k",
                "--input",
                str(pk_in),
                "--k",
                "1,2",
                "--n-boot",
                "500",
                "--output",
                str(pk_out),
            ]
        )
        == 0
    )
    pk_rep = json.loads(pk_out.read_text(encoding="utf-8"))
    assert pk_rep["metrics"]["pass@1"]["score"] == pytest.approx(0.5)
    assert pk_rep["metrics"]["pass@2"]["score"] == pytest.approx(7.0 / 9.0)


def test_civil_structural_curve_analyzer_monotonic_cyclic_and_fem(tmp_path: Path) -> None:
    """Verify monotonic Park/energy yield, 0.85*Pmax ultimate, cyclic energy/zeta_eq, and FEM audit."""
    runtime = _load_module("skill_runtime_civil", RUNTIME_SCRIPT)

    # Trilinear backbone: (0,0) -> (10, 200) [yield plateau] -> (30, 200) [peak] -> (50, 160) [softening]
    # P_max = 200 kN at d_max = 30 mm.
    # K0 at 0.40*P_max (80 kN, d=4 mm) = 20.0 kN/mm.
    # Park 0.75*P_max (150 kN, d=7.5 mm) -> dy_park = 7.5 / 0.75 = 10.0 mm!
    # Pre-peak area = 0.5*10*200 + 20*200 = 1000 + 4000 = 5000 kN*mm -> dy_energy = 2*(30 - 5000/200) = 10.0 mm!
    # Post-peak 0.85*P_max = 170 kN -> linearly between (30, 200) and (50, 160): d_u = 30 + (30/40)*20 = 45.0 mm!
    # Ductility mu = 45.0 / 10.0 = 4.5!
    exp_csv = tmp_path / "exp_pushover.csv"
    exp_csv.write_text(
        "displacement_mm,load_kn\n"
        "0,0\n"
        "5,100\n"
        "10,200\n"
        "30,200\n"
        "50,160\n",
        encoding="utf-8",
    )
    fem_csv = tmp_path / "fem_pushover.csv"
    fem_csv.write_text(
        "displacement_mm,load_kn\n"
        "0,0\n"
        "5,105\n"
        "10,210\n"
        "30,210\n"
        "50,168\n",
        encoding="utf-8",
    )
    mono_out = tmp_path / "mono_out.json"
    res = runtime.run_script_inprocess(
        str(CIVIL_SCRIPT),
        [
            "--mode",
            "monotonic",
            "--input",
            str(exp_csv),
            "--fem-input",
            str(fem_csv),
            "--height-mm",
            "1500",
            "--output",
            str(mono_out),
        ],
    )
    assert res == 0
    rep = json.loads(mono_out.read_text(encoding="utf-8"))
    bb = rep["backbone"]
    assert bb["initial_stiffness_k0_kn_per_mm"] == pytest.approx(20.0)
    assert bb["yield_park"]["displacement_mm"] == pytest.approx(10.0)
    assert bb["yield_energy"]["displacement_mm"] == pytest.approx(10.0)
    assert bb["ultimate"]["post_peak_drop_reached"] is True
    assert bb["ultimate"]["displacement_mm"] == pytest.approx(45.0)
    assert bb["ductility_mu_park"] == pytest.approx(4.5)
    assert bb["ultimate_drift_pct"] == pytest.approx(3.0)
    assert rep["fem_validation"]["peak_load_error_pct"] == pytest.approx(5.0)
    assert rep["fem_validation"]["passes_typical_structural_calibration"] is True

    # Cyclic rectangular loop: cycle 1 has corners (+10, +100), (+10, -100), (-10, -100), (-10, +100)
    # Loop area = 20 mm * 200 kN = 4000 kN*mm = 4000 J = 4.0 kJ.
    # Elastic triangles = 0.5*(10*100 + 10*100) = 1000 J -> zeta_eq = 4000 / (2 * pi * 1000) = 2 / pi!
    cyc_json = tmp_path / "cyclic.json"
    pts = [
        {"cycle": 1, "displacement_mm": 10.0, "load_kn": 100.0},
        {"cycle": 1, "displacement_mm": 10.0, "load_kn": -100.0},
        {"cycle": 1, "displacement_mm": -10.0, "load_kn": -100.0},
        {"cycle": 1, "displacement_mm": -10.0, "load_kn": 100.0},
        {"cycle": 2, "displacement_mm": 20.0, "load_kn": 150.0},
        {"cycle": 2, "displacement_mm": 20.0, "load_kn": -150.0},
        {"cycle": 2, "displacement_mm": -20.0, "load_kn": -150.0},
        {"cycle": 2, "displacement_mm": -20.0, "load_kn": 150.0},
    ]
    cyc_json.write_text(json.dumps({"points": pts}), encoding="utf-8")
    cyc_out = tmp_path / "cyclic_out.json"
    civil_mod = _load_module("civil_direct", CIVIL_SCRIPT)
    assert (
        civil_mod.main(["--mode", "cyclic", "--input", str(cyc_json), "--output", str(cyc_out)]) == 0
    )
    cyc_rep = json.loads(cyc_out.read_text(encoding="utf-8"))
    c1 = cyc_rep["cycles"][0]
    assert c1["loop_energy_kj"] == pytest.approx(4.0)
    assert c1["equivalent_viscous_damping_zeta_eq"] == pytest.approx(2.0 / math.pi, rel=1e-6)


def test_environmental_kinetics_isotherm_and_eeo_accuracy(tmp_path: Path) -> None:
    """Verify nonlinear PSO kinetics, nonlinear Langmuir + dimensionless K0, and IUPAC EE/O."""
    runtime = _load_module("skill_runtime_env", RUNTIME_SCRIPT)

    # 1. Exact synthetic PSO kinetics: q_e = 120.0 mg/g, k_2 = 0.001 g/(mg*min)
    qe_true = 120.0
    k2_true = 0.001
    times = [0.0, 5.0, 10.0, 20.0, 40.0, 60.0, 90.0, 120.0, 180.0]
    kin_rows = [
        {
            "t": t,
            "q_t": (qe_true * qe_true * k2_true * t) / (1.0 + qe_true * k2_true * t),
        }
        for t in times
    ]
    kin_in = tmp_path / "kin.json"
    kin_out = tmp_path / "kin_out.json"
    kin_in.write_text(json.dumps({"data": kin_rows}), encoding="utf-8")
    res = runtime.run_script_inprocess(
        str(ENV_SCRIPT),
        ["--mode", "kinetics", "--input", str(kin_in), "--output", str(kin_out)],
    )
    assert res == 0
    kin_rep = json.loads(kin_out.read_text(encoding="utf-8"))
    assert kin_rep["best_model_by_aicc"] == "Pseudo-Second-Order (PSO)"
    pso = kin_rep["models"][0]
    assert pso["parameters"]["q_e"]["estimate"] == pytest.approx(qe_true, rel=1e-4)
    assert pso["parameters"]["k_2"]["estimate"] == pytest.approx(k2_true, rel=1e-4)

    # 2. Exact synthetic Langmuir isotherm: q_max = 200.0 mg/g, K_L = 0.05 L/mg, M_w = 250 g/mol
    env_mod = _load_module("env_direct", ENV_SCRIPT)
    ce_vals = np.asarray([2.0, 5.0, 10.0, 25.0, 50.0, 100.0, 200.0])
    qmax_true = 200.0
    kl_true = 0.05
    iso_rows = [
        {"c_e": float(c), "q_e": float((qmax_true * kl_true * c) / (1.0 + kl_true * c))}
        for c in ce_vals
    ]
    iso_in = tmp_path / "iso.json"
    iso_out = tmp_path / "iso_out.json"
    iso_in.write_text(json.dumps(iso_rows), encoding="utf-8")
    assert (
        env_mod.main(
            [
                "--mode",
                "isotherm",
                "--input",
                str(iso_in),
                "--molar-mass-g-mol",
                "250.0",
                "--temp-k",
                "298.15",
                "--output",
                str(iso_out),
            ]
        )
        == 0
    )
    iso_rep = json.loads(iso_out.read_text(encoding="utf-8"))
    lang = next(m for m in iso_rep["models"] if m["model"] == "Langmuir")
    assert lang["parameters"]["q_max"]["estimate"] == pytest.approx(qmax_true, rel=1e-4)
    assert lang["parameters"]["K_L"]["estimate"] == pytest.approx(kl_true, rel=1e-4)
    # Dimensionless K0 = 0.05 (L/mg) * 1000 (mg/g) * 250 (g/mol) = 12500
    assert iso_rep["thermodynamics"]["k0_dimensionless_standard_state"] == pytest.approx(12500.0, rel=1e-4)
    assert iso_rep["thermodynamics"]["delta_G0_kj_per_mol"] < 0.0

    # 3. Batch AOP decay & IUPAC EE/O: C_t = 10.0 * exp(-0.1 * t), P = 0.05 kW, V = 0.5 L
    aop_times = [0.0, 5.0, 10.0, 15.0, 20.0, 30.0]
    aop_rows = [{"t": t, "c_t": 10.0 * math.exp(-0.1 * t)} for t in aop_times]
    aop_in = tmp_path / "aop.json"
    aop_out = tmp_path / "aop_out.json"
    aop_in.write_text(json.dumps(aop_rows), encoding="utf-8")
    assert (
        env_mod.main(
            [
                "--mode",
                "aop-eeo",
                "--input",
                str(aop_in),
                "--power-kw",
                "0.05",
                "--volume-l",
                "0.5",
                "--output",
                str(aop_out),
            ]
        )
        == 0
    )
    aop_rep = json.loads(aop_out.read_text(encoding="utf-8"))
    assert aop_rep["kinetics"]["k_obs_min_inv"] == pytest.approx(0.1, rel=1e-5)
    assert aop_rep["kinetics"]["half_life_min"] == pytest.approx(math.log(2.0) / 0.1, rel=1e-5)
    expected_eeo = (1000.0 * math.log(10.0) / 60.0) * 0.05 / (0.5 * 0.1)
    assert aop_rep["eeo_electrical_kwh_m3_order"] == pytest.approx(expected_eeo, rel=1e-5)
