"""P0/P1 修复的回归锁定（安全边界、科研闭环与工具原子性）。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from research_assistant.context.sources import query_terms
from research_assistant.core import safe_resolve
from research_assistant.runtime.platform_store import PlatformStore
from research_assistant.tools.file_ops import apply_patch


class TestSafeResolveRootSandbox:
    def test_root_sandbox_accepts_children(self, tmp_path):
        # Windows 根目录/盘符沙箱下路径前缀拼接会误拒（BUG-CORE-10）
        root = Path(tmp_path.anchor) if tmp_path.anchor else Path("/")
        target = tmp_path / "inside.txt"
        assert safe_resolve(target, root) == target.resolve()

    def test_escape_still_rejected(self, tmp_path):
        sandbox = tmp_path / "ws"
        sandbox.mkdir()
        outside = tmp_path / "outside.txt"
        with pytest.raises(ValueError):
            safe_resolve(outside, sandbox)

    def test_sibling_prefix_not_confused(self, tmp_path):
        # 字符串前缀比较会把 /a/bc 当成 /a/b 的子路径
        sandbox = tmp_path / "b"
        sandbox.mkdir()
        sibling = tmp_path / "bc"
        sibling.mkdir()
        with pytest.raises(ValueError):
            safe_resolve(sibling / "x.txt", sandbox)


class TestApplyPatchAtomicity:
    def test_aliased_paths_patch_once(self, tmp_path):
        # "a.md" 与 "./a.md" 曾被当作两个文件各自读写，后写覆盖前写
        doc = tmp_path / "a.md"
        doc.write_text("alpha beta\n", encoding="utf-8")
        result = asyncio.run(
            apply_patch(
                [
                    {"file_path": "a.md", "old_string": "alpha", "new_string": "ALPHA"},
                    {"file_path": "./a.md", "old_string": "beta", "new_string": "BETA"},
                ],
                sandbox=str(tmp_path),
            )
        )
        assert "ALPHA" in result or "Successfully" in result
        assert doc.read_text(encoding="utf-8") == "ALPHA BETA\n"

    def test_validation_failure_writes_nothing(self, tmp_path):
        a = tmp_path / "a.md"
        b = tmp_path / "b.md"
        a.write_text("one\n", encoding="utf-8")
        b.write_text("two\n", encoding="utf-8")
        result = asyncio.run(
            apply_patch(
                [
                    {"file_path": "a.md", "old_string": "one", "new_string": "ONE"},
                    {"file_path": "b.md", "old_string": "missing", "new_string": "X"},
                ],
                sandbox=str(tmp_path),
            )
        )
        assert result.startswith("Error")
        assert a.read_text(encoding="utf-8") == "one\n"
        assert b.read_text(encoding="utf-8") == "two\n"


class TestSourceQueryTerms:
    def test_cjk_bigram_terms(self):
        terms = query_terms("混凝土结构抗震性能")
        assert "混凝" in terms and "抗震" in terms

    def test_punctuation_split(self):
        assert query_terms('alpha:"beta"') == ["alpha", "beta"]


class TestResourceUsageFallsBackToAgentRuns:
    def test_agent_runs_aggregated_without_research_runs(self, tmp_path):
        # 主链路不写 research_runs 时，项目总览费用曾恒为 $0.000
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        project = store.ensure_project(tmp_path)
        store.create_task(task_id="t1", project_id=project["id"], query="q", mode="pipeline")
        store.create_steps("t1", [{"id": "research", "title": "调研", "role": "researcher"}])
        store.update_agent_run(
            "t1", "research", status="complete",
            budget={"cost_usd": 0.25, "total_tokens": 1000},
        )
        usage = store.resource_usage(project["id"])
        assert usage["summary"]["cost_usd"] > 0
        assert usage["summary"]["total_tokens"] >= 1000


class TestResearchEvidenceRelation:
    def test_contradicts_linked_and_surfaced(self, tmp_path):
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        project = store.ensure_project(tmp_path)
        claim = store.create_claim(project_id=project["id"], text="A 优于 B")
        support = store.create_evidence(
            project_id=project["id"], source_anchor="支持论文", excerpt="A 更优"
        )
        refute = store.create_evidence(
            project_id=project["id"], source_anchor="反例论文", excerpt="B 更优"
        )
        store.link_evidence(
            project_id=project["id"], claim_id=claim["id"],
            evidence_id=support["id"], relation="supports",
        )
        store.link_evidence(
            project_id=project["id"], claim_id=claim["id"],
            evidence_id=refute["id"], relation="contradicts",
        )
        report = store.research_quality_report(project["id"])
        assert report["claims"]["contradicted"] == 1
        assert report["claims"]["conflicted"] == 1
        # 冲突未解决时综合写作门禁必须保持关闭
        assert report["ready_for_synthesis"] is False
