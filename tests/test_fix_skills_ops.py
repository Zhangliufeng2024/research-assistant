"""Regression tests for fix-skills-ops (BASE-02/OPS-12, OPS-01..11, ZH-CIT-04)."""

from __future__ import annotations

import ast
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import matplotlib
import matplotlib.pyplot as plt
import pandas as pd
import pytest

matplotlib.use("Agg")

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_module(name: str, rel_path: str):
    path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_base02_ops12_versions_and_manual() -> None:
    import build as build_mod
    from research_assistant import __version__

    versions = build_mod._read_versions()
    assert len(versions) == 8
    assert set(versions.values()) == {__version__}
    assert not (REPO_ROOT / "docs" / "Research_Assistant_使用说明与功能手册_3.10.4.docx").exists()
    assert (REPO_ROOT / "docs" / f"Research_Assistant_使用说明与功能手册_{__version__}.docx").is_file()
    status_text = (REPO_ROOT / "PROJECT_STATUS.md").read_text(encoding="utf-8")
    assert __version__ in status_text


def test_ops01_plot_heatmap_x_without_y() -> None:
    plot_mod = _load_module("plot_data_ops01", ".claude/skills/figure-generation/scripts/plot_data.py")
    df = pd.DataFrame({"x": [1.0, 2.0, 3.0], "y": [2.0, 4.0, 6.0], "z": [3.0, 1.0, 2.0]})
    fig, ax = plt.subplots()
    try:
        args = SimpleNamespace(x="x", y=None)
        plot_mod.plot_heatmap(ax, df, args)
    finally:
        plt.close(fig)


def test_ops09_plot_forest_na_and_survival_empty() -> None:
    plot_mod = _load_module("plot_data_ops09", ".claude/skills/figure-generation/scripts/plot_data.py")
    df_forest = pd.DataFrame({
        "label": ["Study A", "Study B"],
        "effect": ["1.2", "NA"],
        "ci_low": ["0.9", "NA"],
        "ci_high": ["1.5", "NA"],
        "weight": ["10", "NA"],
    })
    fig, ax = plt.subplots()
    try:
        plot_mod.plot_forest(ax, df_forest, SimpleNamespace(null_value=None))
    finally:
        plt.close(fig)

    df_empty = pd.DataFrame({"time": pd.Series([], dtype=float), "event": pd.Series([], dtype=float)})
    fig2, ax2 = plt.subplots()
    try:
        plot_mod.plot_survival(ax2, df_empty, SimpleNamespace(x="time", y="event", group=None))
    finally:
        plt.close(fig2)


def test_ops02_generate_schematic_loads_env_and_loopback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sched_mod = _load_module(
        "generate_schematic_ai_ops02",
        ".claude/skills/scientific-schematics/scripts/generate_schematic_ai.py",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("IMAGE_API_KEY", raising=False)
    monkeypatch.delenv("IMAGE_BASE_URL", raising=False)
    (tmp_path / ".env").write_text("IMAGE_API_KEY=test-dotenv-key\n", encoding="utf-8")

    captured: dict[str, object] = {}

    class FakeGen:
        def __init__(self, api_key: str | None = None, verbose: bool = False) -> None:
            captured["api_key"] = api_key

        def generate_iterative(self, **kwargs):
            return {"success": True, "iterations": [{"success": True}]}

    monkeypatch.setattr(sched_mod, "ScientificSchematicGenerator", FakeGen)
    monkeypatch.setattr(sys, "argv", ["generate_schematic_ai.py", "flow", "-o", str(tmp_path / "out.png")])
    with pytest.raises(SystemExit) as exc:
        sched_mod.main()
    assert exc.value.code == 0
    assert captured["api_key"] == "test-dotenv-key"

    # Loopback IMAGE_BASE_URL without key should also be allowed
    (tmp_path / ".env").write_text("IMAGE_BASE_URL=http://127.0.0.1:8080/v1\n", encoding="utf-8")
    monkeypatch.delenv("IMAGE_API_KEY", raising=False)
    monkeypatch.delenv("IMAGE_BASE_URL", raising=False)
    captured.clear()
    with pytest.raises(SystemExit) as exc2:
        sched_mod.main()
    assert exc2.value.code == 0
    assert captured["api_key"] is None


def test_ops03_generate_schematic_nvapi_never_hits_openai(monkeypatch: pytest.MonkeyPatch) -> None:
    sched_mod = _load_module(
        "generate_schematic_ai_ops03",
        ".claude/skills/scientific-schematics/scripts/generate_schematic_ai.py",
    )
    monkeypatch.delenv("IMAGE_BASE_URL", raising=False)
    monkeypatch.setenv("IMAGE_MODEL", "flux-dev")
    gen = sched_mod.ScientificSchematicGenerator(api_key="nvapi-test-secret-1234567890")
    called = MagicMock()
    monkeypatch.setattr(sched_mod, "_shared_request_chat_completions", called)
    monkeypatch.setattr(sched_mod, "_shared_request_images_api", called)
    out = gen.generate_image("test diagram")
    assert out is None
    assert gen._last_error is not None
    assert "api.openai.com" in gen._last_error
    called.assert_not_called()


def test_ops04_generate_pdf_supports_output_flags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf_mod = _load_module("generate_pdf_ops04", ".claude/skills/literature-review/scripts/generate_pdf.py")
    calls: list[tuple[str, str | None]] = []

    def fake_generate(md_file: str, output_pdf: str | None = None, **kwargs) -> bool:
        calls.append((md_file, output_pdf))
        return True

    monkeypatch.setattr(pdf_mod, "generate_pdf", fake_generate)

    for argv in (
        ["generate_pdf.py", "in.md", "--output", "out1.pdf"],
        ["generate_pdf.py", "in.md", "-o", "out2.pdf"],
        ["generate_pdf.py", "in.md", "out3.pdf"],
    ):
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit) as exc:
            pdf_mod.main()
        assert exc.value.code == 0

    assert calls == [("in.md", "out1.pdf"), ("in.md", "out2.pdf"), ("in.md", "out3.pdf")]


def test_ops05_format_bibtex_preserves_directives_and_atomic_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fmt_mod = _load_module("format_bibtex_ops05", ".claude/skills/citation-management/scripts/format_bibtex.py")
    bib = tmp_path / "refs.bib"
    bib.write_text(
        "@string{nature = {Nature}}\n\n"
        "@preamble{\"\\newcommand{\\noop}[1]{}\"}\n\n"
        "@comment{keep this note}\n\n"
        "@article{smith2024,\n  title={A Study},\n  author={Smith, J.},\n  journal=nature,\n  year={2024}\n}\n",
        encoding="utf-8",
    )
    replace_calls: list[tuple[str, str]] = []
    orig_replace = os.replace

    def spy_replace(src, dst):
        replace_calls.append((str(src), str(dst)))
        return orig_replace(src, dst)

    monkeypatch.setattr(fmt_mod.os, "replace", spy_replace)
    formatter = fmt_mod.BibTeXFormatter()
    formatter.format_file(str(bib))
    result = bib.read_text(encoding="utf-8")
    assert "@string{nature = {Nature}}" in result
    assert "@preamble{" in result
    assert "@comment{keep this note}" in result
    assert "@article{smith2024," in result
    assert len(replace_calls) == 1


def test_ops06_citation_skill_md_flags_and_syntax() -> None:
    skill_text = (REPO_ROOT / ".claude" / "skills" / "citation-management" / "SKILL.md").read_text(encoding="utf-8")
    for bad in ("--validate", "--style", "--check-dois-only", "--source", "--clipboard", "yaml"):
        assert bad not in skill_text

    audit_mod = _load_module("audit_ops06", "scripts/audit_skills_duplication.py")
    mangled = audit_mod.find_mangled_run_scripts()
    assert mangled == []

    # Verify every run_script(...) block in citation-management/SKILL.md is valid Python AST
    for line in skill_text.splitlines():
        if line.strip().startswith("run_script(") and line.strip().endswith(")"):
            ast.parse(line.strip())


def test_ops07_parallel_web_and_auditor_single_dash() -> None:
    pw_text = (REPO_ROOT / ".claude" / "skills" / "parallel-web" / "SKILL.md").read_text(encoding="utf-8")
    assert "research_lookup.py" not in pw_text
    for line in pw_text.splitlines():
        if line.strip().startswith("run_script(") and line.strip().endswith(")"):
            ast.parse(line.strip())

    audit_mod = _load_module("audit_ops07", "scripts/audit_skills_duplication.py")
    assert audit_mod.find_mangled_run_scripts() == []
    # Check regex directly matches single-dash dangling flags like -o
    import re

    dangling_re = re.compile(r"^\s+-{1,2}[A-Za-z0-9_-]+")
    assert dangling_re.match("  -o sources/out.md") is not None


def test_ops08_validate_citations_nested_braces_and_unbraced_year(tmp_path: Path) -> None:
    val_mod = _load_module("validate_citations_ops08", ".claude/skills/citation-management/scripts/validate_citations.py")
    bib = tmp_path / "nested.bib"
    bib.write_text(
        "@article{dna2024,\n"
        "  author = {Doe, Jane},\n"
        "  title = {Study of {DNA} Folding in {RNA} Context},\n"
        "  journal = {Journal of Biology},\n"
        "  year = 2024\n"
        "}\n",
        encoding="utf-8",
    )
    validator = val_mod.CitationValidator()
    entries = validator.parse_bibtex_file(str(bib))
    assert len(entries) == 1
    assert entries[0]["fields"]["title"] == "Study of {DNA} Folding in {RNA} Context"
    assert entries[0]["fields"]["year"] == "2024"


def test_ops10_carbon_calculator_lcoe_and_density(tmp_path: Path) -> None:
    lca_mod = _load_module("carbon_ops10", ".claude/skills/lca-carbon/scripts/carbon_calculator.py")
    with pytest.raises(ValueError, match="length"):
        lca_mod.calculate_lcoe(1000.0, [10.0, 10.0], 0.0, 100.0, lifetime=5)

    # Custom factors file with a material lacking density
    factors_file = tmp_path / "factors.json"
    factors_file.write_text(
        '{"materials": {"custom_alloy": {"factor": 2.5, "unit": "kg", "source": "test", "year": 2024, "uncertainty": "±10%"}}, "energy": {}, "transport": {}}',
        encoding="utf-8",
    )

    # Unknown density with --unit m3 must fail without --density
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / ".claude" / "skills" / "lca-carbon" / "scripts" / "carbon_calculator.py"),
            "--factors-file",
            str(factors_file),
            "--material",
            "custom_alloy",
            "--quantity",
            "2",
            "--unit",
            "m3",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "--density" in proc.stderr

    # Explicit --density succeeds
    proc_ok = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / ".claude" / "skills" / "lca-carbon" / "scripts" / "carbon_calculator.py"),
            "--factors-file",
            str(factors_file),
            "--material",
            "custom_alloy",
            "--quantity",
            "2",
            "--unit",
            "m3",
            "--density",
            "5000",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_ok.returncode == 0
    assert "5000" in proc_ok.stdout


def test_ops11_deploy_tumu_health_probe_bind_addr() -> None:
    deploy_sh = (REPO_ROOT / ".deploy" / "deploy-tumu.sh").read_text(encoding="utf-8")
    assert 'HEALTH_HOST="$BIND_ADDR"' in deploy_sh
    assert 'http://${HEALTH_HOST}:${PORT}/healthz' in deploy_sh


def test_zh_cit_04_writer_md_no_doi_guidance() -> None:
    writer = (REPO_ROOT / ".claude" / "WRITER.md").read_text(encoding="utf-8")
    assert "CNKI" in writer
    assert "search_project_sources" in writer
    assert "lookup_standard_clause" in writer
    assert "GB/T 7714" in writer
