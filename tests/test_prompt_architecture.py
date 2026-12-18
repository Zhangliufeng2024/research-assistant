"""Prompt architecture regression & unit tests (UPG-04)."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

from research_assistant import config
from research_assistant.prompts import (
    compose_role_system_prompt,
    discover_skills,
    parse_skill_frontmatter,
    render_available_skills_block,
)
from research_assistant.web import chat_protocol
from research_assistant.workflows.registry import get_workflow_registry

REPO_ROOT = Path(__file__).resolve().parents[1]
BARE_PYTHON_RE = re.compile(r"\bpython(?:\d+(?:\.\d+)?)?\s+[^\r\n]*\.py\b")


# ---------------------------------------------------------------------------
# 1. .claude/WRITER.md contract
# ---------------------------------------------------------------------------


def test_writer_md_size_structure_and_hygiene() -> None:
    writer_path = REPO_ROOT / ".claude" / "WRITER.md"
    assert writer_path.is_file()

    raw_bytes = writer_path.read_bytes()
    assert len(raw_bytes) <= 6_500

    text = raw_bytes.decode("utf-8")
    for required in (
        "<identity>",
        "<research_rigor>",
        "<tool_decision_tree>",
        "<verification>",
        "[TASK_COMPLETE]",
        "scientific writing assistant",
    ):
        assert required in text, f"Missing {required!r} in .claude/WRITER.md"

    assert "run_script" not in text
    assert not BARE_PYTHON_RE.search(text)


# ---------------------------------------------------------------------------
# 2. paper_builder_and_formats.md contract
# ---------------------------------------------------------------------------


def test_paper_builder_and_formats_reference_doc() -> None:
    ref_path = (
        REPO_ROOT
        / ".claude"
        / "skills"
        / "scientific-writing"
        / "references"
        / "paper_builder_and_formats.md"
    )
    assert ref_path.is_file()
    text = ref_path.read_text(encoding="utf-8")
    assert text.strip()
    assert not BARE_PYTHON_RE.search(text)


# ---------------------------------------------------------------------------
# 3. parse_skill_frontmatter
# ---------------------------------------------------------------------------


class TestParseSkillFrontmatter:
    def test_single_line_name_and_quoted_description(self) -> None:
        doc = (
            "---\n"
            'name: "demo-skill"\n'
            'description: "Generate structured \\"summary\\" tables for manuscripts."\n'
            "---\n\n"
            "# Demo Skill\n"
        )
        name, desc = parse_skill_frontmatter(doc, fallback_name="fallback")
        assert name == "demo-skill"
        assert desc == 'Generate structured "summary" tables for manuscripts.'

        single_quoted = (
            "---\n"
            "name: 'single-quoted-skill'\n"
            "description: 'It''s a single-quoted description.'\n"
            "---\n"
        )
        sq_name, sq_desc = parse_skill_frontmatter(single_quoted, fallback_name="fallback")
        assert sq_name == "single-quoted-skill"
        assert sq_desc == "It's a single-quoted description."

    def test_folded_scalar_on_real_figure_generation_skill(self) -> None:
        skill_path = REPO_ROOT / ".claude" / "skills" / "figure-generation" / "SKILL.md"
        text = skill_path.read_text(encoding="utf-8")
        name, desc = parse_skill_frontmatter(text, fallback_name="figure-generation")
        assert name == "figure-generation"
        assert desc != ">"
        assert not desc.startswith(">")
        assert "matplotlib" in desc
        assert "actual data values" in desc

    def test_literal_scalar_preserves_newlines(self) -> None:
        doc = (
            "---\n"
            "name: literal-skill\n"
            "description: |\n"
            "  First line of description.\n"
            "  Second line kept separate.\n"
            "\n"
            "  Third paragraph.\n"
            "---\n"
            "Body text\n"
        )
        name, desc = parse_skill_frontmatter(doc, fallback_name="fallback")
        assert name == "literal-skill"
        assert desc == (
            "First line of description.\n"
            "Second line kept separate.\n\n"
            "Third paragraph."
        )

    def test_missing_and_unclosed_frontmatter_fallback(self) -> None:
        no_fm = (
            "# Heading Should Be Skipped\n\n"
            "First meaningful line of documentation.\n"
            "Second line.\n"
        )
        name, desc = parse_skill_frontmatter(no_fm, fallback_name="my-skill")
        assert name == "my-skill"
        assert desc == "First meaningful line of documentation."

        unclosed = "---\nname: broken\n# comment\nFallback line here.\n"
        u_name, u_desc = parse_skill_frontmatter(unclosed, fallback_name="broken-skill")
        assert u_name == "broken-skill"
        assert u_desc == "name: broken"

        empty_name, empty_desc = parse_skill_frontmatter("", fallback_name="empty-skill")
        assert empty_name == "empty-skill"
        assert empty_desc == ""


# ---------------------------------------------------------------------------
# 4. discover_skills & render_available_skills_block
# ---------------------------------------------------------------------------


def test_discover_skills_and_render_block_on_repo() -> None:
    entries = discover_skills(REPO_ROOT)
    assert len(entries) >= 10
    for entry in entries:
        assert entry.name.strip()
        assert len(entry.description) >= 20
        assert (REPO_ROOT / entry.rel_path).is_file()

    block = render_available_skills_block(REPO_ROOT)
    assert "<available_skills>" in block
    assert "</available_skills>" in block
    assert len(block) <= 4_800
    assert "run_script" not in block


def test_discover_skills_workspace_override(tmp_path: Path) -> None:
    skill_md = tmp_path / ".claude" / "skills" / "custom-demo" / "SKILL.md"
    skill_md.parent.mkdir(parents=True)
    skill_md.write_text(
        "---\n"
        "name: custom-demo\n"
        "description: >\n"
        "  Custom workspace skill for verifying discovery override and\n"
        "  run_script sanitization in prompt rendering.\n"
        "---\n\n"
        "# Custom Demo\n",
        encoding="utf-8",
    )

    entries = discover_skills(tmp_path)
    assert len(entries) == 1
    assert entries[0].name == "custom-demo"
    assert entries[0].rel_path == ".claude/skills/custom-demo/SKILL.md"
    assert (tmp_path / entries[0].rel_path).is_file()

    block = render_available_skills_block(tmp_path)
    assert "<available_skills>" in block
    assert "</available_skills>" in block
    assert "custom-demo" in block
    assert ".claude/skills/custom-demo/SKILL.md" in block
    assert "run_script" not in block


# ---------------------------------------------------------------------------
# 5. All 6 AgentRoles in get_workflow_registry()
# ---------------------------------------------------------------------------


def test_workflow_registry_roles_prompts_and_domain_requirements() -> None:
    registry = get_workflow_registry()
    expected_roles = {
        "planner",
        "literature_researcher",
        "data_analyst",
        "scientific_writer",
        "rebuttal_writer",
        "reviewer",
        "precheck_auditor",
    }
    assert set(registry.roles.keys()) == expected_roles

    for role_id, role in registry.roles.items():
        prompt = role.system_prompt
        assert "run_script" not in prompt, f"Role {role_id!r} mentions run_script"
        if role_id == "precheck_auditor":
            # 确定性执行器角色：仅声明节点归属，不承载 LLM 写作提示词。
            assert role.tool_allowlist == ()
            assert role.max_turns == 1
            assert "<role_identity>" in prompt
            continue
        assert len(prompt) >= 400, f"Role {role_id!r} prompt too short"
        for tag in ("<role_identity>", "<methodology>", "<verification>"):
            assert tag in prompt, f"Role {role_id!r} missing {tag}"

    analyst_prompt = registry.get_role("data_analyst").system_prompt
    assert "effect size" in analyst_prompt or "效应量" in analyst_prompt
    assert "样本量" in analyst_prompt
    assert "数值一致性检查" in analyst_prompt

    reviewer_prompt = registry.get_role("reviewer").system_prompt
    assert "Major" in reviewer_prompt
    assert "Minor" in reviewer_prompt

    researcher_prompt = registry.get_role("literature_researcher").system_prompt
    assert "verify_citations" in researcher_prompt


# ---------------------------------------------------------------------------
# 6. Prompt assembly integration & dev-mode run_script safety
# ---------------------------------------------------------------------------


def test_build_system_instructions_dev_mode_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "frozen", False, raising=False)

    text = config.build_system_instructions(tmp_path, "demo")
    assert "<available_skills>" in text
    assert "<research_rigor>" in text
    assert "<tool_decision_tree>" in text
    assert "run_script" not in text


def test_chat_system_instructions_dev_mode_and_real_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "frozen", False, raising=False)

    tmp_text = chat_protocol._chat_system_instructions(tmp_path, tmp_path / "out")
    assert "<available_skills>" in tmp_text
    assert "<research_rigor>" in tmp_text
    assert "<cowork_mode>" in tmp_text
    assert "run_script" not in tmp_text

    repo_text = chat_protocol._chat_system_instructions(REPO_ROOT, tmp_path / "out")
    assert "<identity>" in repo_text
    assert "<available_skills>" in repo_text
    assert "<research_rigor>" in repo_text
    assert "<cowork_mode>" in repo_text
    assert "scientific writing assistant" in repo_text
    assert "run_script" not in repo_text


def test_compose_role_system_prompt_prefix_and_deduplication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "frozen", False, raising=False)

    base_role = "<role_identity>\nAnalyst\n</role_identity>"
    composed = compose_role_system_prompt(
        base_role,
        work_dir=tmp_path,
        output_dir=tmp_path / "out",
        include_skills=True,
        include_rigor=True,
        include_tool_tree=True,
        include_execution_contract=True,
    )
    assert composed.startswith(base_role)
    assert "<research_rigor>" in composed
    assert "<tool_decision_tree>" in composed
    assert "<available_skills>" in composed
    assert "<workspace_context>" in composed
    assert "run_script" not in composed

    pre_tagged_role = (
        "<role_identity>\nCustom\n</role_identity>\n\n"
        "<research_rigor>\nAlready present\n</research_rigor>\n\n"
        "<available_skills>\nAlready listed\n</available_skills>"
    )
    deduped = compose_role_system_prompt(
        pre_tagged_role,
        work_dir=tmp_path,
        include_skills=True,
        include_rigor=True,
        include_execution_contract=False,
    )
    assert deduped.startswith(pre_tagged_role)
    assert deduped.count("<research_rigor>") == 1
    assert deduped.count("<available_skills>") == 1
    assert "run_script" not in deduped


def test_runtime_environment_block_injects_os_and_routing_guardrails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from research_assistant.prompts import (
        TOOL_DECISION_TREE_BLOCK,
        render_runtime_environment_block,
    )

    for plat, expected_os in (
        ("win32", "Windows (cmd.exe)"),
        ("linux", "Linux"),
        ("darwin", "macOS"),
    ):
        monkeypatch.setattr(sys, "platform", plat)
        block = render_runtime_environment_block()
        assert "<runtime_environment>" in block
        assert expected_os in block
        assert "glob_files" in block
        assert "grep_search" in block
        assert "read_file" in block
        assert "read_document" in block
        assert "academic_search" in block
        assert ".env" in block
        assert "连续 2 次" in block
        assert "run_script" not in block

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    composed = compose_role_system_prompt(
        "<role_identity>\nResearcher\n</role_identity>",
        work_dir=tmp_path,
        include_tool_tree=True,
    )
    assert "<runtime_environment>" in composed
    assert "Windows (cmd.exe)" in composed
    assert "academic_search" in composed
    assert ".env" in composed
    assert "run_script" not in composed

    # Deduplication when role_prompt already provides <runtime_environment>
    pre_env = (
        "<role_identity>\nCustom\n</role_identity>\n\n"
        "<runtime_environment>\nCustom OS\n</runtime_environment>"
    )
    deduped = compose_role_system_prompt(
        pre_env, work_dir=tmp_path, include_execution_contract=False,
    )
    assert deduped.count("<runtime_environment>") == 1

    # TOOL_DECISION_TREE_BLOCK also carries academic_search & .env guardrails
    assert "academic_search" in TOOL_DECISION_TREE_BLOCK
    assert ".env" in TOOL_DECISION_TREE_BLOCK
    assert "glob_files" in TOOL_DECISION_TREE_BLOCK
    assert "grep_search" in TOOL_DECISION_TREE_BLOCK
    assert "run_script" not in TOOL_DECISION_TREE_BLOCK
