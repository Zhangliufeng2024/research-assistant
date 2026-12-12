"""Governance regression locks for skills docs, prompt hygiene, manual, and CI gates."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from docx import Document

REPO_ROOT = Path(__file__).resolve().parents[1]
BARE_PYTHON_RE = re.compile(r"\bpython3?\s+[^\r\n]*\.py\b")
PRIVATE_GATEWAY_RE = re.compile(
    r"apihub\.agnes-ai\.com|agnes-image-2\.0-flash|agnes-2\.0-flash"
)


def test_skills_docs_have_zero_bare_python_invocations() -> None:
    """All .claude/skills/**/*.md files must use frozen-safe run_script() rather than bare python."""
    skills_dir = REPO_ROOT / ".claude" / "skills"
    offenders: list[str] = []
    for md in sorted(skills_dir.rglob("*.md")):
        text = md.read_text(encoding="utf-8", errors="replace")
        if BARE_PYTHON_RE.search(text):
            offenders.append(md.relative_to(REPO_ROOT).as_posix())
    assert offenders == [], f"Found bare python *.py in skills docs: {offenders}"


def test_core_docs_and_deploy_have_no_private_gateway_residuals() -> None:
    """Core instructions, README, user guide, and deploy script must not reference private gateway."""
    targets = [
        REPO_ROOT / "README.md",
        REPO_ROOT / "CLAUDE.md",
        REPO_ROOT / ".claude" / "WRITER.md",
        REPO_ROOT / "docs" / "USER_GUIDE.md",
        REPO_ROOT / ".deploy" / "deploy-tumu.sh",
    ]
    hits: list[str] = []
    for path in targets:
        text = path.read_text(encoding="utf-8", errors="replace")
        if PRIVATE_GATEWAY_RE.search(text):
            hits.append(path.relative_to(REPO_ROOT).as_posix())
    assert hits == [], f"Private gateway residuals found in: {hits}"


def test_user_manual_updated_to_v380() -> None:
    """User manual .docx must be updated to 3.8.0 and remove stale 3.7.4 manual."""
    new_manual = REPO_ROOT / "docs" / "Research_Assistant_使用说明与功能手册_3.8.0.docx"
    old_manual = REPO_ROOT / "docs" / "Research_Assistant_使用说明与功能手册_3.7.4.docx"
    assert new_manual.is_file(), "Missing 3.8.0 user manual .docx"
    assert not old_manual.exists(), "Stale 3.7.4 user manual .docx should be removed"

    doc = Document(str(new_manual))
    full_text = "\n".join(p.text for p in doc.paragraphs)
    assert "3.8.0" in full_text
    assert len(doc.tables) >= 29


def test_ci_enforces_coverage_floor_and_python_311() -> None:
    """CI workflow must enforce --cov-fail-under=78 and test Python 3.11."""
    ci_text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "--cov-fail-under=78" in ci_text
    assert '"3.11"' in ci_text


def test_skills_audit_strict_passes() -> None:
    """audit_skills_duplication.py --strict must report 0 duplicates, 0 broken refs, 0 mangled calls."""
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "audit_skills_duplication.py"), "--strict", "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"Audit failed:\n{proc.stdout}\n{proc.stderr}"
    data = json.loads(proc.stdout)
    assert data["duplicate_groups"] == 0
    assert data["broken_file_refs"] == []
    assert data["mangled_run_scripts"] == []


def test_off_mission_and_consolidated_skills_removed() -> None:
    """Pruned/merged skills and duplicate stubs must stay removed; consolidated targets must exist."""
    skills = REPO_ROOT / ".claude" / "skills"
    for removed in [
        "market-research-reports",
        "frontend-design",
        "paper-2-web",
        "infographics",
        "scientific-critical-thinking",
        "scholar-evaluation",
        "literature-review/scripts/search_databases.py",
        "research-lookup/scripts/research_lookup.py",
    ]:
        assert not (skills / removed).exists(), f"Should be removed: {removed}"
    assert (skills / "peer-review" / "scripts" / "calculate_scores.py").is_file()
    assert (skills / "_shared" / "image_gen.py").is_file()


def test_writer_md_epistemic_tags_and_venue_formatting() -> None:
    """WRITER.md must forbid Chinese epistemic tags in final prose and allow venue-standard bullets."""
    writer = (REPO_ROOT / ".claude" / "WRITER.md").read_text(encoding="utf-8")
    assert "never" in writer.lower() and "[已验证实证]" in writer
    assert "allowing bullet points and structured abstracts" in writer


def test_sync_manifest_has_no_settings_local_or_stale_entries() -> None:
    """Sync manifest must not reference settings.local.json or deleted skill files."""
    manifest = json.loads((REPO_ROOT / ".claude" / ".sync_manifest.json").read_text(encoding="utf-8"))
    assert "settings.local.json" not in manifest
    missing = [k for k in manifest if not (REPO_ROOT / ".claude" / k).exists()]
    assert missing == [], f"Stale entries in .sync_manifest.json: {missing}"


def test_lca_carbon_ch4_biogenic_factor() -> None:
    """IPCC AR6 CH4_biogenic GWP100 must be 27.0 (not 29.8)."""
    calc = (REPO_ROOT / ".claude" / "skills" / "lca-carbon" / "scripts" / "carbon_calculator.py").read_text(
        encoding="utf-8"
    )
    assert '"CH4_biogenic": 27.0' in calc
