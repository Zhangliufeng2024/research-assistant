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


def test_user_manual_matches_current_version_and_structure() -> None:
    """User manual .docx must align with package version, drop stale manuals, and keep full tables."""
    from research_assistant import __version__

    manuals = sorted((REPO_ROOT / "docs").glob("Research_Assistant_使用说明与功能手册_*.docx"))
    assert manuals, "Missing docs/Research_Assistant_使用说明与功能手册_*.docx"

    old_manual = REPO_ROOT / "docs" / "Research_Assistant_使用说明与功能手册_3.7.4.docx"
    assert not old_manual.exists(), "Stale 3.7.4 user manual .docx should be removed"

    expected_manual = REPO_ROOT / "docs" / f"Research_Assistant_使用说明与功能手册_{__version__}.docx"
    target_manual = expected_manual if expected_manual.is_file() else manuals[-1]
    ver_match = re.search(r"_(\d+\.\d+\.\d+)\.docx$", target_manual.name)
    assert ver_match is not None, f"Unexpected manual filename format: {target_manual.name}"
    manual_version = ver_match.group(1)
    assert manual_version == __version__, (
        f"User manual version ({manual_version}) must match research_assistant.__version__ ({__version__})"
    )

    doc = Document(str(target_manual))
    full_text = "\n".join(p.text for p in doc.paragraphs)
    assert manual_version in full_text
    assert len(doc.tables) >= 29
    table_text = "\n".join(
        cell.text for tbl in doc.tables for row in tbl.rows for cell in row.cells
    )
    combined_manual_text = f"{full_text}\n{table_text}"
    for required_topic in (
        "Zotero 同步",
        "OA 全文一键入库",
        "lookup_standard_clause",
        "RA_MCP_SERVERS",
        "run_script(",
        "computer-science-ai",
        "civil-structural-engineering",
        "environmental-engineering",
    ):
        assert required_topic in combined_manual_text, f"Manual missing topic: {required_topic}"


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
    """Pruned/merged skills and duplicate stubs must stay removed; retained targets must exist."""
    skills = REPO_ROOT / ".claude" / "skills"
    for removed in [
        "market-research-reports",
        "frontend-design",
        "paper-2-web",
        "infographics",
        "scientific-critical-thinking",
        "scholar-evaluation",
        "venue-templates",
        "latex-posters",
        "scientific-slides",
        "pptx-posters",
        "document-skills",
        "_shared/posters",
        "_shared/ooxml",
        "research-lookup",
        "markitdown",
        "literature-review/scripts/search_databases.py",
        "research-grants/references/nsfc_guidelines.md",
        "research-grants/scripts/compliance_checker.py",
        "research-grants/scripts/budget_calculator.py",
        "research-grants/references/nih_guidelines.md",
        "research-grants/references/nsf_guidelines.md",
        "research-grants/references/darpa_guidelines.md",
        "prisma-synthesis",
        "nsfc-grants",
        "rebuttal-response",
        "generate-image",
        "hypothesis-generation",
    ]:
        assert not (skills / removed).exists(), f"Should be removed: {removed}"
    skill_dirs = sorted(
        p.name for p in skills.iterdir() if p.is_dir() and not p.name.startswith("_")
    )
    assert len(skill_dirs) == 13, f"Expected 13 skills, got {len(skill_dirs)}: {skill_dirs}"
    assert (skills / "lca-carbon" / "SKILL.md").is_file()
    assert (skills / "lca-carbon" / "assets" / "emission_factors.json").is_file()
    assert (skills / "computer-science-ai" / "SKILL.md").is_file()
    assert (skills / "computer-science-ai" / "references" / "ml_systems_checklist.md").is_file()
    assert (
        skills / "computer-science-ai" / "assets" / "cs_experiment_and_ablation_templates.md"
    ).is_file()
    assert (skills / "computer-science-ai" / "scripts" / "ml_benchmark_stats.py").is_file()
    assert (skills / "civil-structural-engineering" / "SKILL.md").is_file()
    assert (
        skills / "civil-structural-engineering" / "references" / "fem_and_code_checklist.md"
    ).is_file()
    assert (
        skills / "civil-structural-engineering" / "assets" / "civil_test_and_fem_templates.md"
    ).is_file()
    assert (
        skills / "civil-structural-engineering" / "scripts" / "structural_curve_analyzer.py"
    ).is_file()
    assert (skills / "environmental-engineering" / "SKILL.md").is_file()
    assert (
        skills / "environmental-engineering" / "references" / "env_qaqc_and_modeling.md"
    ).is_file()
    assert (
        skills / "environmental-engineering" / "assets" / "env_qaqc_and_kinetics_templates.md"
    ).is_file()
    assert (
        skills / "environmental-engineering" / "scripts" / "env_kinetics_isotherm.py"
    ).is_file()
    assert (skills / "parallel-web" / "SKILL.md").is_file()
    assert (skills / "research-grants" / "SKILL.md").is_file()
    assert (skills / "research-grants" / "references" / "foreign_scholars_in_china.md").is_file()
    assert (skills / "research-grants" / "references" / "provincial_grants.md").is_file()
    assert (skills / "peer-review" / "references" / "rebuttal_response.md").is_file()
    assert (skills / "peer-review" / "scripts" / "calculate_scores.py").is_file()
    assert (skills / "scientific-schematics" / "SKILL.md").is_file()
    assert (skills / "_shared" / "image_gen.py").is_file()


def test_no_anthropic_proprietary_license_files_in_repo() -> None:
    """Repository must contain zero Anthropic PBC / proprietary non-distributable license files."""
    offenders: list[str] = []
    skip_dirs = {".git", ".venv", "node_modules", "dist", "build"}
    for path in sorted(REPO_ROOT.rglob("*")):
        if not path.is_file() or any(
            part in skip_dirs or part.startswith(".pytest") for part in path.parts
        ):
            continue
        if path.resolve() == Path(__file__).resolve():
            continue
        if path.suffix.lower() not in (".txt", ".md", ".py", ".json", ".yml", ".yaml", ""):
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "Anthropic, PBC" in text:
            offenders.append(path.relative_to(REPO_ROOT).as_posix())
        elif "LICENSE" in path.name.upper() and "Proprietary" in text:
            offenders.append(path.relative_to(REPO_ROOT).as_posix())
    assert offenders == [], f"Found proprietary/non-distributable license files: {offenders}"


def test_nsfc_general_program_duration_and_cross_reference() -> None:
    """China-localized research-grants skill must be the single authoritative guide with current codes/budget and RFIS."""
    rg_skill = (REPO_ROOT / ".claude" / "skills" / "research-grants" / "SKILL.md").read_text(encoding="utf-8")

    # Authoritative Chinese grants skill covers current durations, discipline codes, 3-category direct costs, and RFIS
    assert "面上项目" in rg_skill and "4 年" in rg_skill
    assert "青年科学基金" in rg_skill and "3 年" in rg_skill
    assert "外国学者研究基金" in rg_skill
    for code in ("E08", "E0802", "E0805", "E0808"):
        assert code in rg_skill, f"Missing NSFC discipline code {code} in research-grants/SKILL.md"
    for budget_cat in ("设备费", "业务费", "劳务费"):
        assert budget_cat in rg_skill, f"Missing current NSFC budget category {budget_cat}"

    # US agency guidelines removed; Chinese provincial and foreign-scholar guides present
    for us_ref in ("nih_guidelines.md", "nsf_guidelines.md", "darpa_guidelines.md"):
        assert not (REPO_ROOT / ".claude" / "skills" / "research-grants" / "references" / us_ref).exists()
    assert (REPO_ROOT / ".claude" / "skills" / "research-grants" / "references" / "foreign_scholars_in_china.md").is_file()
    assert (REPO_ROOT / ".claude" / "skills" / "research-grants" / "references" / "provincial_grants.md").is_file()


def test_claude_settings_disallows_wildcard_rm() -> None:
    """Dangerous Bash(rm:*) rule must not be pre-approved in .claude/settings.json."""
    settings = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    allow = settings.get("permissions", {}).get("allow", [])
    assert "Bash(rm:*)" not in allow


def test_retained_skills_hygiene_no_mojibake_or_stale_refs() -> None:
    """Retained skills and WRITER.md must be free of mojibake, dead tools, and pruned skill refs."""
    moji_re = re.compile(r"[鉁鈿闁閹绾鐠闂閳埀弨銏煘顒鍩橀柍鈫閴]|[\ufffd]")
    stale_re = re.compile(
        r"\b(?:WebSearch|WebFetch)\b|workbuddy/hunyuan-image-alpha|PaperBuilder\)s|"
        r"venue-templates|scientific-slides|latex-posters|pptx-posters|document-skills|"
        r"research-lookup|markitdown|_shared/ooxml|nsfc_guidelines\.md|"
        r"compliance_checker\.py|budget_calculator\.py|"
        r"prisma-synthesis|hypothesis-generation|"
        r"generate-image|rebuttal-response|nsfc-grants|"
        r"sci_figure_style|datacommons-client",
        re.IGNORECASE,
    )
    targets = [REPO_ROOT / ".claude" / "WRITER.md"] + sorted((REPO_ROOT / ".claude" / "skills").rglob("*"))
    hits: list[str] = []
    for path in targets:
        if not path.is_file() or path.suffix not in (".md", ".py"):
            continue
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel.endswith("_shared/skill_runtime.py"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if moji_re.search(text):
            hits.append(f"mojibake:{rel}")
        if stale_re.search(text):
            hits.append(f"stale_ref:{rel}")
    assert hits == [], f"Hygiene issues in skills/WRITER.md: {hits}"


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
    """IPCC AR6 CH4_biogenic GWP100 must be 27.0 (not 29.8) in externalized emission_factors.json."""
    factors_path = REPO_ROOT / ".claude" / "skills" / "lca-carbon" / "assets" / "emission_factors.json"
    data = json.loads(factors_path.read_text(encoding="utf-8"))
    assert data["gwp"]["CH4_biogenic"]["factor"] == 27.0

    calc = (REPO_ROOT / ".claude" / "skills" / "lca-carbon" / "scripts" / "carbon_calculator.py").read_text(
        encoding="utf-8"
    )
    assert "emission_factors.json" in calc
    assert "--factors-file" in calc



