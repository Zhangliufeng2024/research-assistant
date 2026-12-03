"""论文流水线阶段 Agent 的资料库主动检索（诊断遗留项 ①）。

覆盖三层：
1. ``build_source_store_extension`` 的只读检索行为与错误文案；
2. ``_tools_for`` 按是否传入 ``source_store`` 决定是否注册该工具；
3. ``run_pipeline`` / ``_run_stage_agent`` 的参数贯通与 research 阶段提示词说明。
"""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from research_assistant.context import SourceStore
from research_assistant.pipeline import runner
from research_assistant.tools.source_tools import build_source_store_extension

TOOL_NAME = "search_project_sources"
UNIQUE_KEYWORD = "alpha42"
SAMPLE_TEXT = (
    "Photovoltaic degradation study.\n"
    "The photovoltaic degradation alpha42 coefficient dominates long-term yield loss.\n"
    "Secondary measurements confirm the trend across three sites."
)


@pytest.fixture
def store(tmp_path: Path) -> SourceStore:
    """真实 SourceStore：写入含独特关键词 alpha42 的文本。"""
    doc = tmp_path / "pv_degradation.txt"
    doc.write_text(SAMPLE_TEXT, encoding="utf-8")
    source_store = SourceStore(tmp_path / "sources.sqlite3")
    source_store.ingest_file(doc)
    return source_store


def _schema_names(registry) -> set[str]:
    return {schema["name"] for schema in registry.get_schemas()}


# ---------------------------------------------------------------------------
# _tools_for：是否注册
# ---------------------------------------------------------------------------


def test_tools_for_registers_search_when_store_present(tmp_path, store):
    registry = runner._tools_for(tmp_path, None, source_store=store)
    assert TOOL_NAME in _schema_names(registry)


def test_tools_for_omits_search_without_store(tmp_path):
    registry = runner._tools_for(tmp_path, None, source_store=None)
    assert TOOL_NAME not in _schema_names(registry)


def test_tools_for_keeps_builtin_tools(tmp_path, store):
    names = _schema_names(runner._tools_for(tmp_path, None, source_store=store))
    assert {"read_file", "write_file", "run_python"} <= names


def test_tools_for_registers_search_when_playwright_available(tmp_path, store, monkeypatch):
    """allowed_tools 为 None（playwright 存在）时扩展也必须出现在工具面。"""
    import importlib.util

    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    registry = runner._tools_for(tmp_path, None, source_store=store)
    names = _schema_names(registry)
    assert TOOL_NAME in names
    assert "browser" in names


# ---------------------------------------------------------------------------
# 工具行为：检索返回带文件名/页码锚点的片段
# ---------------------------------------------------------------------------


async def test_extension_returns_snippet_with_anchor(tmp_path, store):
    registry = runner._tools_for(tmp_path, None, source_store=store)
    result = await registry.execute(TOOL_NAME, {"query": UNIQUE_KEYWORD})
    assert UNIQUE_KEYWORD in result
    assert "pv_degradation.txt" in result
    assert "以下为项目资料库命中片段" in result


async def test_extension_blank_query_matches_chat_error_text(tmp_path, store):
    registry = runner._tools_for(tmp_path, None, source_store=store)
    result = await registry.execute(TOOL_NAME, {"query": "  "})
    assert result == "Error: query 不能为空"


def test_extension_requires_store():
    with pytest.raises(ValueError):
        build_source_store_extension(None)  # type: ignore[arg-type]


def test_extension_schema_contract(tmp_path, store):
    ext = build_source_store_extension(store)
    assert ext.name == TOOL_NAME
    props = ext.schema["properties"]
    assert ext.schema["required"] == ["query"]
    assert props["limit"]["type"] == "integer"
    assert props["mode"]["enum"] == ["keyword", "semantic", "hybrid"]


# ---------------------------------------------------------------------------
# 参数贯通 + 提示词
# ---------------------------------------------------------------------------


def test_run_pipeline_signature_carries_source_store():
    params = inspect.signature(runner.run_pipeline).parameters
    assert "source_store" in params
    assert params["source_store"].default is None
    # 关键字参数：位于 * 之后，向后兼容
    assert params["source_store"].kind is inspect.Parameter.KEYWORD_ONLY


def test_stage_agent_signature_carries_source_store():
    params = inspect.signature(runner._run_stage_agent).parameters
    assert params["source_store"].default is None


def test_research_prompt_note_mentions_tool():
    assert TOOL_NAME in runner._SOURCE_SEARCH_PROMPT_NOTE


async def _capture_system_prompt(monkeypatch, stage_name: str, source_store):
    captured: dict = {}

    async def fake_run_agent(**kwargs):
        captured["system_prompt"] = kwargs["system_prompt"]
        captured["tools"] = kwargs["tools"]
        return object()

    class _FakeClient:
        async def close(self) -> None:
            pass

    monkeypatch.setattr(runner, "run_agent", fake_run_agent)
    monkeypatch.setattr(runner, "create_llm_client", lambda **kw: _FakeClient())

    await runner._run_stage_agent(
        stage_name,
        "do the research",
        "BASE RESEARCH PROMPT",
        model="m",
        work_dir=Path("."),
        api_key=None,
        base_url=None,
        provider=None,
        budget=None,
        hooks=None,
        cancel_event=None,
        source_store=source_store,
    )
    return captured


async def test_research_system_prompt_announces_tool(monkeypatch, store):
    captured = await _capture_system_prompt(monkeypatch, "research_intro", store)
    assert TOOL_NAME in captured["system_prompt"]
    assert captured["system_prompt"].startswith("BASE RESEARCH PROMPT")
    assert TOOL_NAME in _schema_names(captured["tools"])


async def test_non_research_stage_prompt_untouched(monkeypatch, store):
    captured = await _capture_system_prompt(monkeypatch, "assemble", store)
    assert TOOL_NAME not in captured["system_prompt"]
    # 工具仍然可用：任一阶段都能主动检索资料库
    assert TOOL_NAME in _schema_names(captured["tools"])


async def test_no_store_means_no_prompt_note(monkeypatch):
    captured = await _capture_system_prompt(monkeypatch, "research_intro", None)
    assert TOOL_NAME not in captured["system_prompt"]
    assert TOOL_NAME not in _schema_names(captured["tools"])


# ---------------------------------------------------------------------------
# run_pipeline 端到端：source_store 一路下传到阶段 Agent
# ---------------------------------------------------------------------------


async def test_run_pipeline_threads_source_store_to_stage(monkeypatch, tmp_path, store):
    captured: list[dict] = []

    async def fake_stage_agent(stage_name, prompt, system_prompt, **kwargs):
        captured.append({"stage": stage_name, "kwargs": kwargs})
        from research_assistant.agent import AgentResult

        # 计划阶段返回空输出 → pipeline 立即以 failed 结束，无需跑完全流程
        return AgentResult(text_output="", success=False, error="stub stop")

    monkeypatch.setattr(runner, "_run_stage_agent", fake_stage_agent)

    async for _frame in runner.run_pipeline(
        query="write a pv paper",
        model="test-model",
        work_dir=tmp_path,
        output_dir=tmp_path / "out",
        run_review=False,
        source_store=store,
    ):
        pass

    assert captured, "plan stage should run"
    assert captured[0]["kwargs"]["source_store"] is store


async def test_run_pipeline_without_store_keeps_old_call_shape(monkeypatch, tmp_path):
    captured: list[dict] = []

    async def fake_stage_agent(stage_name, prompt, system_prompt, **kwargs):
        captured.append({"stage": stage_name, "kwargs": kwargs})
        from research_assistant.agent import AgentResult

        return AgentResult(text_output="", success=False, error="stub stop")

    monkeypatch.setattr(runner, "_run_stage_agent", fake_stage_agent)

    async for _frame in runner.run_pipeline(
        query="write a pv paper",
        model="test-model",
        work_dir=tmp_path,
        output_dir=tmp_path / "out",
        run_review=False,
    ):
        pass

    assert captured and "source_store" not in captured[0]["kwargs"]
