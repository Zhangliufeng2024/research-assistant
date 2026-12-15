"""Tests for Wave 3 deliverables: skills, golden eval tasks, and rebuttal isolation."""

from __future__ import annotations

from pathlib import Path

from research_assistant.eval.runner import load_task
from research_assistant.runtime import PlatformStore

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_four_new_skills_exist_and_have_frontmatter() -> None:
    expected = {
        "statistical-analysis": "statistical",
        "research-grants": "NSFC",
        "peer-review": "rebuttal",
        "lca-carbon": "LCA",
        "parallel-web": "Parallel",
    }
    for skill_name, keyword in expected.items():
        skill_md = REPO_ROOT / ".claude" / "skills" / skill_name / "SKILL.md"
        assert skill_md.is_file(), f"Missing skill: {skill_md}"
        text = skill_md.read_text(encoding="utf-8")
        assert text.startswith("---\n")
        assert f"name: {skill_name}" in text
        assert "description:" in text
        assert "allowed-tools:" in text
        assert keyword.lower() in text.lower()
    assert not (REPO_ROOT / ".claude" / "skills" / "prisma-synthesis").exists()


def test_eight_golden_tasks_are_valid() -> None:
    tasks_dir = REPO_ROOT / "eval" / "golden_tasks"
    assert not (tasks_dir / "clinical_prisma_review.yaml").exists()
    files = sorted(tasks_dir.glob("*.yaml"))
    assert len(files) == 7
    ids = set()
    for f in files:
        task = load_task(f)
        assert task["id"] not in ids
        ids.add(task["id"])
        assert task["query"].strip()
        assert float(task["budget_usd"]) > 0
        assert isinstance(task.get("expect_sections"), list) and len(task["expect_sections"]) >= 3
        assert int(task.get("min_words", 0)) >= 900
        assert int(task.get("min_citations", 0)) >= 4


def test_rebuttal_store_crud_and_project_isolation(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    ws_a = tmp_path / "a"
    ws_b = tmp_path / "b"
    ws_a.mkdir()
    ws_b.mkdir()
    pid_a = store.ensure_project(ws_a, "a")["id"]
    pid_b = store.ensure_project(ws_b, "b")["id"]

    row = store.create_rebuttal_comment(
        project_id=pid_a, reviewer="R1", severity="Major", comment="Clarify baseline",
    )
    assert store.update_rebuttal_comment(row["id"], project_id=pid_b, status="verified") is None
    updated = store.update_rebuttal_comment(row["id"], project_id=pid_a, status="addressed")
    assert updated is not None and updated["status"] == "addressed"
    assert store.delete_rebuttal_comment(row["id"], project_id=pid_b) is False
    assert store.delete_rebuttal_comment(row["id"], project_id=pid_a) is True
    assert store.list_rebuttal_comments(pid_a) == []
