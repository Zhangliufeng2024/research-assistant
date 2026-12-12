"""Tests for Wave 2 unified tool factory, pruning, and execution defaults."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from research_assistant.kernel.memory import build_memory_store
from research_assistant.tools.exec_provider import DockerExecProvider, sanitized_exec_env
from research_assistant.tools.factory import build_tool_registry, build_tool_registry_async
from research_assistant.tools.registry import (
    _RESEARCH_LEDGER_TOOLS,
    ToolExtension,
    _snapshot_exec_outputs,
)
from research_assistant.workflows import get_workflow_registry


class _FakeSourceStore:
    def search(self, query: str, limit: int = 6, mode: str = "hybrid") -> list[dict[str, Any]]:
        return [{"snippet": f"hit for {query}", "anchor": {"file": "paper.pdf", "page": 3}}]


class _FakeArtifactStore:
    def __init__(self) -> None:
        self.upserted: list[tuple[str, str]] = []

    def upsert_artifact(self, session_id: str, path: Path, *, workspace: Path) -> bool:
        self.upserted.append((session_id, Path(path).name))
        return True


def _schema_names(reg: Any) -> set[str]:
    return {str(item["name"]) for item in reg.get_schemas()}


class TestBuildToolRegistry:
    def test_defaults_and_output_dir_wiring(self, tmp_path: Path) -> None:
        reg_plain = build_tool_registry(tmp_path)
        assert reg_plain.work_dir == str(tmp_path)
        assert reg_plain.write_anchor is None
        assert reg_plain.exec_cwd == str(tmp_path)

        out = tmp_path / "outputs" / "s1"
        reg_out = build_tool_registry(tmp_path, output_dir=out)
        assert reg_out.write_anchor == str(out)
        assert reg_out.exec_cwd == str(out)

    def test_source_store_and_memory_tools_wiring(self, tmp_path: Path) -> None:
        mem_store = build_memory_store(tmp_path)
        reg_off = build_tool_registry(
            tmp_path,
            source_store=_FakeSourceStore(),
            memory_store=mem_store,
            enable_memory_tools=False,
        )
        names_off = _schema_names(reg_off)
        assert "search_project_sources" in names_off
        assert "save_memory" not in names_off

        reg_on = build_tool_registry(
            tmp_path,
            memory_store=mem_store,
            enable_memory_tools=True,
        )
        names_on = _schema_names(reg_on)
        assert "search_project_sources" not in names_on
        assert {"save_memory", "recall_memory", "forget_memory"} <= names_on

    def test_enable_research_os_false_excludes_ledger_tools(self, tmp_path: Path) -> None:
        ext = ToolExtension(name="custom_ping", description="ping", handler=lambda: "pong")
        reg = build_tool_registry(
            tmp_path,
            enable_research_os=False,
            extra_extensions=[ext],
        )
        names = _schema_names(reg)
        assert not (names & _RESEARCH_LEDGER_TOOLS)
        assert "read_file" in names
        assert "custom_ping" in names

    def test_allowed_tools_and_approval_tools_and_stores(self, tmp_path: Path) -> None:
        store = _FakeArtifactStore()
        reg = build_tool_registry(
            tmp_path,
            platform_store=store,
            analysis_project_id="proj-1",
            allowed_tools=["read_file", "write_file"],
            approval_tools=["run_python"],
            artifact_session="sess-1",
        )
        assert _schema_names(reg) == {"read_file", "write_file"}
        assert reg.artifact_store is store
        assert reg.analysis_project_id == "proj-1"
        assert reg.artifact_session == "sess-1"
        assert reg.approval_tools == frozenset({"run_python"})

    @pytest.mark.asyncio
    async def test_async_mcp_attachment_merges_when_filtered(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import research_assistant.mcp_client as mcp_mod

        async def _fake_attach(registry: Any) -> list[Any]:
            registry.register_extension(
                ToolExtension(name="mcp_demo_tool", description="demo", handler=lambda: "ok")
            )
            return []

        monkeypatch.setattr(mcp_mod, "attach_configured_mcp", _fake_attach)

        reg_merged = await build_tool_registry_async(
            tmp_path,
            allowed_tools=["read_file"],
            enable_mcp=True,
            include_mcp_when_filtered=True,
        )
        assert _schema_names(reg_merged) == {"read_file", "mcp_demo_tool"}

        reg_excluded = await build_tool_registry_async(
            tmp_path,
            allowed_tools=["read_file"],
            enable_mcp=True,
            include_mcp_when_filtered=False,
        )
        assert _schema_names(reg_excluded) == {"read_file"}


class TestSnapshotDiffingAndExecDefaults:
    @pytest.mark.asyncio
    async def test_snapshot_uses_metadata_and_records_new_and_modified_files(
        self, tmp_path: Path,
    ) -> None:
        unchanged = tmp_path / "unchanged.txt"
        unchanged.write_text("same", encoding="utf-8")
        modified = tmp_path / "modified.txt"
        modified.write_text("v1", encoding="utf-8")

        before, stats = _snapshot_exec_outputs([tmp_path], tmp_path)
        assert stats.files_captured == 2
        assert isinstance(before[unchanged], tuple)
        assert len(before[unchanged]) == 2

        # Modify one file and create a new file
        await asyncio.sleep(0.02)
        modified.write_text("v2-longer", encoding="utf-8")
        created = tmp_path / "created.txt"
        created.write_text("new", encoding="utf-8")

        reg = build_tool_registry(tmp_path)
        out = await reg._record_exec_changes(before, [tmp_path], "run_python", "ok")
        assert "已记录 2 个脚本产物变更" in out

        records = reg.version_store.list()
        by_path = {rec["path"]: rec for rec in records}
        assert "unchanged.txt" not in by_path
        assert by_path["created.txt"]["before_exists"] is False
        assert by_path["modified.txt"]["before_unknown"] is True

    def test_sanitized_exec_env_preserves_standard_proxy_vars(self) -> None:
        env = sanitized_exec_env({
            "HTTP_PROXY": "http://127.0.0.1:7890",
            "https_proxy": "http://127.0.0.1:7890",
            "NO_PROXY": "localhost,127.0.0.1",
            "ALL_PROXY": "socks5://127.0.0.1:7891",
            "LLM_API_KEY": "secret",
            "PATH": "/usr/bin",
        })
        assert env["HTTP_PROXY"] == "http://127.0.0.1:7890"
        assert env["https_proxy"] == "http://127.0.0.1:7890"
        assert env["NO_PROXY"] == "localhost,127.0.0.1"
        assert "ALL_PROXY" not in env
        assert "LLM_API_KEY" not in env
        assert env["PATH"] == "/usr/bin"

    @pytest.mark.asyncio
    async def test_docker_exec_provider_missing_package_hint(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import research_assistant.tools.bash as bash_mod

        async def _fake_run_process(args: list[str], *, cwd: str, timeout: int):
            return 1, b"", b"ModuleNotFoundError: No module named 'scipy'"

        monkeypatch.setattr(bash_mod, "_run_process", _fake_run_process)
        provider = DockerExecProvider(tmp_path, image="python:3.12-slim")
        out = await provider.run_python("import scipy", timeout=30, cwd=str(tmp_path))
        assert "ModuleNotFoundError: No module named 'scipy'" in out
        assert "RA_EXEC_DOCKER_IMAGE" in out
        assert "RA_EXEC_PROVIDER=restricted" in out


class TestApiAndRegistryContracts:
    def test_declarative_workflows_registered_without_dynamic_or_coordinator(self) -> None:
        reg = get_workflow_registry()
        wf_ids = {wf["id"] for wf in reg.list_workflows()}
        assert "dynamic" not in wf_ids
        assert {"paper", "quick_zh_paper", "research_sprint", "data_analysis", "rebuttal"} <= wf_ids
        assert "coordinator" not in set(reg.roles.keys())

    def test_api_single_agent_passes_source_store_to_factory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import research_assistant.api as api_mod
        from research_assistant.agent import AgentResult

        seen_stores: list[Any] = []
        orig_factory = api_mod.build_tool_registry_async

        async def _spy_factory(*args: Any, **kwargs: Any):
            seen_stores.append(kwargs.get("source_store"))
            return await orig_factory(*args, **kwargs)

        async def _fake_run_agent(**kwargs: Any) -> AgentResult:
            return AgentResult(text="done", success=True)

        class _DummyLLM:
            async def close(self) -> None:
                return None

        monkeypatch.setattr(api_mod, "build_tool_registry_async", _spy_factory)
        monkeypatch.setattr(api_mod, "run_agent", _fake_run_agent)
        monkeypatch.setattr(api_mod, "build_llm_client", lambda **kw: _DummyLLM())
        monkeypatch.setattr(api_mod, "get_api_key", lambda k=None: "sk-test")

        fake_store = _FakeSourceStore()

        async def _collect() -> list[dict[str, Any]]:
            frames = []
            async for frame in api_mod.generate_paper(
                "test query",
                cwd=str(tmp_path),
                use_pipeline=False,
                source_store=fake_store,
            ):
                frames.append(frame)
            return frames

        frames = asyncio.run(_collect())
        assert frames
        assert seen_stores == [fake_store]
