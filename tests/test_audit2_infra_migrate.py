"""Tests for scipy packaging/dependency specs and migrate_workspace.step_outputs."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_migrate_workspace():
    path = ROOT / "scripts" / "migrate_workspace.py"
    spec = importlib.util.spec_from_file_location("migrate_workspace", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_scipy_in_build_hidden_imports() -> None:
    import build as build_mod

    assert "scipy" in build_mod.HIDDEN_IMPORTS
    assert "scipy" not in build_mod.EXCLUDES


def test_scipy_in_pyproject_dependencies() -> None:
    pyproject_text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    try:
        import tomllib

        data = tomllib.loads(pyproject_text)
        deps = data["project"]["dependencies"]
    except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
        deps = [
            line.strip().strip('",')
            for line in pyproject_text.splitlines()
            if "scipy" in line
        ]

    assert "scipy>=1.11" in deps


def test_scipy_in_deploy_requirements() -> None:
    req_path = ROOT / ".deploy" / "requirements.txt"
    lines = [
        line.strip()
        for line in req_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert "scipy>=1.11" in lines


def test_step_outputs_dry_run_leaves_everything_untouched(tmp_path: Path) -> None:
    mw = _load_migrate_workspace()

    legacy_dir = tmp_path / "outputs" / "20260101_chat_a"
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "note.md").write_text("legacy", encoding="utf-8")

    active_dir = tmp_path / "writing_outputs" / "paper_run_1"
    active_dir.mkdir(parents=True)
    (active_dir / "manuscript.md").write_text("active", encoding="utf-8")

    ok = mw.step_outputs(tmp_path, apply=False)

    assert ok is True
    assert (legacy_dir / "note.md").read_text(encoding="utf-8") == "legacy"
    assert (active_dir / "manuscript.md").read_text(encoding="utf-8") == "active"
    assert not (tmp_path / ".ra" / "outputs").exists()
    assert not (tmp_path / ".ra" / "migration_backup").exists()


def test_step_outputs_apply_migrates_legacy_outputs_and_preserves_writing_outputs(
    tmp_path: Path,
) -> None:
    mw = _load_migrate_workspace()

    legacy_a = tmp_path / "outputs" / "20260101_chat_a"
    legacy_b = tmp_path / "outputs" / "20260102_chat_b"
    legacy_a.mkdir(parents=True)
    legacy_b.mkdir(parents=True)
    (legacy_a / "summary.md").write_text("chat-a", encoding="utf-8")
    (legacy_b / "summary.md").write_text("chat-b", encoding="utf-8")

    # Pre-existing target in .ra/outputs should be skipped without overwriting.
    existing_target = tmp_path / ".ra" / "outputs" / "20260102_chat_b"
    existing_target.mkdir(parents=True)
    (existing_target / "summary.md").write_text("already-migrated", encoding="utf-8")

    # Active pipeline/paper output root must remain completely untouched.
    active_paper = tmp_path / "writing_outputs" / "active_paper"
    active_paper.mkdir(parents=True)
    (active_paper / "draft.docx").write_text("do-not-touch", encoding="utf-8")

    ok = mw.step_outputs(tmp_path, apply=True)

    assert ok is True
    # Legacy outputs migrated to .ra/outputs/
    assert (tmp_path / ".ra" / "outputs" / "20260101_chat_a" / "summary.md").read_text(
        encoding="utf-8"
    ) == "chat-a"
    assert not legacy_a.exists()
    # Conflict was skipped, keeping existing .ra/outputs target intact
    assert (existing_target / "summary.md").read_text(encoding="utf-8") == "already-migrated"
    assert legacy_b.exists()

    # writing_outputs/ untouched and not moved to .ra/outputs/
    assert (active_paper / "draft.docx").read_text(encoding="utf-8") == "do-not-touch"
    assert not (tmp_path / ".ra" / "outputs" / "active_paper").exists()

    # Backup was created for outputs/, not writing_outputs/
    backup_dirs = list((tmp_path / ".ra" / "migration_backup").iterdir())
    assert len(backup_dirs) == 1
    assert (backup_dirs[0] / "outputs" / "20260101_chat_a" / "summary.md").is_file()
    assert not (backup_dirs[0] / "writing_outputs").exists()


def test_step_outputs_skips_when_legacy_outputs_missing(tmp_path: Path) -> None:
    mw = _load_migrate_workspace()

    active_paper = tmp_path / "writing_outputs" / "active_paper"
    active_paper.mkdir(parents=True)
    (active_paper / "manuscript.md").write_text("keep-me", encoding="utf-8")

    ok = mw.step_outputs(tmp_path, apply=True)

    assert ok is True
    assert (active_paper / "manuscript.md").read_text(encoding="utf-8") == "keep-me"
    assert not (tmp_path / ".ra" / "outputs").exists()
