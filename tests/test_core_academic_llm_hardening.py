"""Regression tests for FIX-06 (DD-07 & DD-08 hardening across docgen, doc_gate,
eval metrics, LLM streaming, agent RUN_END/tool-call pairing, and MCP sync loop).
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.text.run import Run

from research_assistant.agent import (
    RunConfig,
    _execute_tool_batch,
    _RunEnv,
    _RunState,
    _SessionMirror,
    run_agent,
)
from research_assistant.docgen import PaperBuilder, Reference, latex_to_omml_element
from research_assistant.eval.metrics import check_thresholds
from research_assistant.gates.doc_gate import DocGate
from research_assistant.kernel.budget import BudgetExceededError, BudgetGuard, BudgetLimits
from research_assistant.kernel.events import EventKind, HookBus
from research_assistant.llm.anthropic import AnthropicClient
from research_assistant.llm.base import LLMClient, LLMResponse, ToolCall
from research_assistant.llm.errors import ServerError
from research_assistant.llm.openai_compat import OpenAICompatClient
from research_assistant.mcp_client import connect_mcp_servers_sync
from research_assistant.models import TokenUsage
from research_assistant.tools.registry import ToolRegistry

ECHO_SERVER = str(Path(__file__).parent / "fixtures" / "mcp_echo_server.py")


# ---------------------------------------------------------------------------
# 1. docgen.py — contiguous <w:r> grouping around OMML & boundary fix
# ---------------------------------------------------------------------------


class TestDocgenOmmlRunBoundaries:
    def test_post_omath_split_citation_never_teleports_before_equation(self, tmp_path: Path):
        builder = PaperBuilder("Paper", template="ieee_journal")
        builder.add_references([Reference(key="smith2020", authors="Smith, J.", title="T", year=2020)])
        p = builder.doc.add_paragraph()
        r_before = p.add_run("Let ")
        p._element.append(latex_to_omml_element("x^2"))
        r_after_1 = p.add_run(" as shown in [smith")
        r_after_2 = p.add_run("2020].")

        out = builder.save(str(tmp_path / "omml_cite.docx"))
        saved = Document(out)
        para = saved.paragraphs[-1]

        children = list(para._element)
        tags = [c.tag for c in children]
        omath_idx = tags.index(qn("m:oMath"))
        before_texts = [Run(c, para).text for c in children[:omath_idx] if c.tag == qn("w:r")]
        after_texts = [Run(c, para).text for c in children[omath_idx + 1 :] if c.tag == qn("w:r")]

        assert "".join(before_texts) == "Let "
        assert "".join(after_texts) == " as shown in [1]."
        # Ensure original runs were updated in-place on their side of the equation
        assert r_before.text == "Let "
        assert r_after_1.text + r_after_2.text == " as shown in [1]."

    def test_adjacent_citations_across_omath_do_not_merge(self, tmp_path: Path):
        builder = PaperBuilder("Paper", template="ieee_journal")
        builder.add_references([
            Reference(key="a2020", authors="A", title="TA", year=2020),
            Reference(key="b2021", authors="B", title="TB", year=2021),
        ])
        p = builder.doc.add_paragraph()
        p.add_run("[a2020]")
        p._element.append(latex_to_omml_element("x"))
        p.add_run(", [b2021]")

        out = builder.save(str(tmp_path / "omml_no_merge.docx"))
        saved = Document(out)
        para = saved.paragraphs[-1]
        children = list(para._element)
        tags = [c.tag for c in children]
        omath_idx = tags.index(qn("m:oMath"))

        before_text = "".join(Run(c, para).text for c in children[:omath_idx] if c.tag == qn("w:r"))
        after_text = "".join(Run(c, para).text for c in children[omath_idx + 1 :] if c.tag == qn("w:r"))
        assert before_text == "[1]"
        assert after_text == ", [2]"

    def test_hyperlink_splits_contiguous_run_groups(self, tmp_path: Path):
        builder = PaperBuilder("Paper", template="ieee_journal")
        builder.add_references([
            Reference(key="k1", authors="A", title="TA", year=2020),
            Reference(key="k2", authors="B", title="TB", year=2021),
        ])
        p = builder.doc.add_paragraph()
        p.add_run("[k1]")
        hyperlink = OxmlElement("w:hyperlink")
        p._element.append(hyperlink)
        p.add_run(", [k2]")

        out = builder.save(str(tmp_path / "hyperlink_split.docx"))
        saved = Document(out)
        para = saved.paragraphs[-1]
        children = list(para._element)
        hl_idx = [c.tag for c in children].index(qn("w:hyperlink"))
        before_text = "".join(Run(c, para).text for c in children[:hl_idx] if c.tag == qn("w:r"))
        after_text = "".join(Run(c, para).text for c in children[hl_idx + 1 :] if c.tag == qn("w:r"))
        assert before_text == "[1]"
        assert after_text == ", [2]"

    def test_rewrite_changed_span_boundary_places_replacement_in_target_run(self):
        doc = Document()
        p = doc.add_paragraph()
        r0 = p.add_run("See ")
        r1 = p.add_run("[k1]")
        r2 = p.add_run(" end")
        runs = [r0, r1, r2]
        PaperBuilder._rewrite_changed_span(runs, "See [k1] end", "See (Smith, 2020) end")
        assert r0.text == "See "
        assert r1.text == "(Smith, 2020)"
        assert r2.text == " end"


# ---------------------------------------------------------------------------
# 2. gates/doc_gate.py — author regex & Chinese table ref regex
# ---------------------------------------------------------------------------


class TestDocGateHardening:
    @pytest.mark.asyncio
    async def test_department_of_civil_engineering_is_allowed(self, tmp_path: Path):
        docx = tmp_path / "civil.docx"
        doc = Document()
        doc.add_paragraph("Department of Civil Engineering")
        doc.add_heading("Introduction", level=1)
        doc.add_paragraph("Structural analysis results are presented.")
        doc.save(str(docx))

        res = await DocGate(docx, expected_sections=["Introduction"]).run({})
        assert res.passed, res.failures

    @pytest.mark.asyncio
    async def test_chinese_compound_words_with_biao_do_not_trigger_table_ref(self, tmp_path: Path):
        docx = tmp_path / "zh_compounds.docx"
        doc = Document()
        doc.add_heading("引言", level=1)
        doc.add_paragraph("近年来已发表3篇综述，代表2种主流方法。")
        doc.add_paragraph("采用量表1和仪表2完成测试，并绘制图表1。")
        doc.save(str(docx))

        res = await DocGate(docx, expected_sections=["引言"]).run({})
        assert res.passed, res.failures

    @pytest.mark.asyncio
    async def test_standalone_chinese_table_refs_still_caught(self, tmp_path: Path):
        docx = tmp_path / "zh_bad_refs.docx"
        doc = Document()
        doc.add_heading("引言", level=1)
        doc.add_paragraph("表1给出了参数，详见表2与表3（如表4所示）。")
        doc.save(str(docx))

        res = await DocGate(docx, expected_sections=["引言"]).run({})
        assert not res.passed
        assert any("[1, 2, 3, 4]" in f for f in res.failures)


# ---------------------------------------------------------------------------
# 3. eval/metrics.py — gates_passed & unverified enforcement
# ---------------------------------------------------------------------------


class TestEvalMetricsHardening:
    def test_fails_when_gates_passed_false_unless_waived(self):
        metrics = {"word_count": 1000, "gates_passed": False, "unverified": 0}
        failures = check_thresholds(metrics, {"min_words": 500})
        assert any("gates_passed" in f for f in failures)

        waived = check_thresholds(metrics, {"min_words": 500, "allow_gate_failures": True})
        assert waived == []

    def test_fails_when_unverified_positive_unless_waived(self):
        metrics = {"word_count": 1000, "gates_passed": True, "unverified": 2}
        failures = check_thresholds(metrics, {"min_words": 500})
        assert any("unverified" in f for f in failures)

        waived_flag = check_thresholds(metrics, {"min_words": 500, "allow_unverified": True})
        assert waived_flag == []

        waived_cap = check_thresholds(metrics, {"min_words": 500, "max_unverified": 2})
        assert waived_cap == []

        exceeded_cap = check_thresholds(metrics, {"min_words": 500, "max_unverified": 1})
        assert any("unverified" in f for f in exceeded_cap)


# ---------------------------------------------------------------------------
# 4. llm/anthropic.py — premature EOF detection
# ---------------------------------------------------------------------------


def _sse_resp(lines: list[str]) -> httpx.Response:
    return httpx.Response(
        200,
        content=("\n".join(lines) + "\n").encode("utf-8"),
        headers={"content-type": "text/event-stream"},
    )


class TestAnthropicStreamingEOF:
    @pytest.mark.asyncio
    async def test_eof_without_message_stop_raises_retryable_server_error(self, monkeypatch):
        monkeypatch.setenv("LLM_REQUEST_INTERVAL", "0")
        client = AnthropicClient(api_key="k", base_url="http://fake.local", model="claude-sonnet-5")
        client._client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _req: _sse_resp([
                'data: {"type":"message_start","message":{"usage":{"input_tokens":5}}}',
                'data: {"type":"content_block_start","content_block":{"type":"text"}}',
                'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"partial"}}',
            ])),
        )
        try:
            with pytest.raises(ServerError, match="Premature EOF in Anthropic stream") as exc_info:
                await client.chat([{"role": "user", "content": "hi"}], on_chunk=lambda _: None)
            assert exc_info.value.retryable is True
        finally:
            await client.close()

    @pytest.mark.asyncio
    async def test_eof_with_open_tool_block_raises_server_error(self, monkeypatch):
        monkeypatch.setenv("LLM_REQUEST_INTERVAL", "0")
        client = AnthropicClient(api_key="k", base_url="http://fake.local", model="claude-sonnet-5")
        client._client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _req: _sse_resp([
                'data: {"type":"message_start","message":{"usage":{"input_tokens":5}}}',
                'data: {"type":"content_block_start","content_block":{"type":"tool_use","id":"t1","name":"bash"}}',
                'data: {"type":"content_block_delta","delta":{"type":"input_json_delta","partial_json":"{\\"cmd\\":"}}',
            ])),
        )
        try:
            with pytest.raises(ServerError, match="Premature EOF in Anthropic stream"):
                await client.chat([{"role": "user", "content": "hi"}], on_chunk=lambda _: None)
        finally:
            await client.close()

    @pytest.mark.asyncio
    async def test_complete_stream_with_message_stop_succeeds(self, monkeypatch):
        monkeypatch.setenv("LLM_REQUEST_INTERVAL", "0")
        client = AnthropicClient(api_key="k", base_url="http://fake.local", model="claude-sonnet-5")
        client._client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _req: _sse_resp([
                'data: {"type":"message_start","message":{"usage":{"input_tokens":5}}}',
                'data: {"type":"content_block_start","content_block":{"type":"text"}}',
                'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"done"}}',
                'data: {"type":"content_block_stop"}',
                'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":2}}',
                'data: {"type":"message_stop"}',
            ])),
        )
        try:
            resp = await client.chat([{"role": "user", "content": "hi"}], on_chunk=lambda _: None)
        finally:
            await client.close()
        assert resp.content == "done"
        assert resp.stop_reason == "end_turn"


# ---------------------------------------------------------------------------
# 5. llm/openai_compat.py — synthetic indices by id & dict arguments
# ---------------------------------------------------------------------------


class TestOpenAIStreamToolCallHardeningV2:
    @pytest.mark.asyncio
    async def test_distinct_null_index_calls_not_collapsed_and_dict_args_serialized(self, monkeypatch):
        monkeypatch.setenv("LLM_REQUEST_INTERVAL", "0")
        chunks = [
            {"choices": [{"delta": {"tool_calls": [
                {"index": None, "id": "call_1", "function": {"name": "read_file", "arguments": {"path": "a.txt"}}},
                {"index": None, "id": "call_2", "function": {"name": "glob_files", "arguments": '{"pattern":'}},
            ]}}]},
            {"choices": [{"delta": {"tool_calls": [
                {"index": None, "id": "call_2", "function": {"arguments": ' "*.py"}'}},
            ]}, "finish_reason": "tool_calls"}]},
        ]
        lines = [f"data: {json.dumps(c)}" for c in chunks] + ["data: [DONE]"]
        client = OpenAICompatClient(api_key="k", base_url="http://fake.local", model="test")
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _req: _sse_resp(lines)))
        try:
            resp = await client.chat([{"role": "user", "content": "hi"}], on_chunk=lambda _: None)
        finally:
            await client.close()

        assert len(resp.tool_calls) == 2
        assert resp.tool_calls[0].id == "call_1"
        assert resp.tool_calls[0].name == "read_file"
        assert resp.tool_calls[0].arguments == {"path": "a.txt"}
        assert resp.tool_calls[1].id == "call_2"
        assert resp.tool_calls[1].name == "glob_files"
        assert resp.tool_calls[1].arguments == {"pattern": "*.py"}


# ---------------------------------------------------------------------------
# 6. agent.py — RUN_END guarantees & unpaired tool_call_id recovery
# ---------------------------------------------------------------------------


class _StubLLM(LLMClient):
    def __init__(self, responses: list[LLMResponse]):
        super().__init__()
        self._responses = list(responses)
        self.model = "stub-model"

    async def chat(self, messages, **kwargs) -> LLMResponse:
        if not self._responses:
            return LLMResponse(content="done", stop_reason="end_turn", usage=TokenUsage(1, 1))
        return self._responses.pop(0)

    async def close(self) -> None:
        pass


class _CommitBudgetExceedingGuard(BudgetGuard):
    def commit(self, reservation, response):
        raise BudgetExceededError("cost limit reached during commit")


class TestAgentHardening:
    @pytest.mark.asyncio
    async def test_run_end_emitted_on_budget_exceeded_from_llm_turn(self, tmp_path: Path):
        bus = HookBus()
        ended: list[dict[str, Any]] = []
        bus.on(EventKind.RUN_END, lambda e: ended.append(dict(e.payload)))

        guard = _CommitBudgetExceedingGuard(BudgetLimits(), model="stub-model")
        client = _StubLLM([LLMResponse(content="ok", stop_reason="end_turn", usage=TokenUsage(10, 5))])
        with pytest.raises(BudgetExceededError):
            await run_agent(
                prompt="p",
                system_prompt="s",
                llm_client=client,
                tools=ToolRegistry(work_dir=str(tmp_path)),
                config=RunConfig(budget=guard, hooks=bus, auto_continue=False),
            )
        assert len(ended) == 1
        assert ended[0]["stop_reason"] == "budget_exceeded"

    @pytest.mark.asyncio
    async def test_run_end_emitted_on_tool_exception_and_unpaired_tools_filled(self, tmp_path: Path):
        bus = HookBus()
        ended: list[dict[str, Any]] = []
        bus.on(EventKind.RUN_END, lambda e: ended.append(dict(e.payload)))

        class _ExplodingTools(ToolRegistry):
            async def execute(self, name: str, arguments: dict) -> str:
                if arguments.get("fail"):
                    raise RuntimeError("tool exploded")
                return "ok"

        client = _StubLLM([
            LLMResponse(
                content="",
                stop_reason="tool_use",
                tool_calls=[
                    ToolCall(id="tc_ok", name="write_file", arguments={"fail": False}),
                    ToolCall(id="tc_boom", name="write_file", arguments={"fail": True}),
                    ToolCall(id="tc_after", name="write_file", arguments={"fail": False}),
                ],
                usage=TokenUsage(5, 5),
            ),
        ])

        env = _RunEnv(
            cfg=RunConfig(hooks=bus, auto_continue=False, auto_budget=False),
            hooks=bus,
            tools=_ExplodingTools(work_dir=str(tmp_path)),
            llm_client=client,
            budget=None,
            heartbeat_timeout=30.0,
            max_retries=0,
            base_delay=0.1,
            tool_schemas=[],
            system_prompt="s",
            artifacts_dir=None,
            use_activity=False,
            streaming=False,
            steer_queue=None,
            on_text=None,
            on_thought=None,
            on_tool_use=None,
            on_tool_start=None,
            on_turn_start=None,
            on_steer_injected=None,
        )
        state = _RunState(messages=[{"role": "user", "content": "go"}], mirror=_SessionMirror(None))
        state.mirror.log_append(state.messages[-1])

        with pytest.raises(RuntimeError, match="tool exploded"):
            await _execute_tool_batch(env, state, 0, await client.chat([]))

        tool_msgs = [m for m in state.messages if m.get("role") == "tool"]
        assert [m["tool_call_id"] for m in tool_msgs] == ["tc_ok", "tc_boom", "tc_after"]
        assert tool_msgs[0]["content"] == "ok"
        assert tool_msgs[1]["is_error"] is True
        assert tool_msgs[2]["is_error"] is True
        assert state.mirror.expected_len == len(state.messages)

        # Also verify full run_agent emits RUN_END on tool exception
        client2 = _StubLLM([
            LLMResponse(
                content="",
                stop_reason="tool_use",
                tool_calls=[ToolCall(id="tc_1", name="write_file", arguments={"fail": True})],
                usage=TokenUsage(5, 5),
            ),
        ])
        with pytest.raises(RuntimeError, match="tool exploded"):
            await run_agent(
                prompt="p",
                system_prompt="s",
                llm_client=client2,
                tools=_ExplodingTools(work_dir=str(tmp_path)),
                config=RunConfig(hooks=bus, auto_continue=False, auto_budget=False),
            )
        assert len(ended) == 1
        assert ended[0]["stop_reason"] == "error"

    @pytest.mark.asyncio
    async def test_run_end_emitted_on_task_cancel_during_tool_and_mid_batch_cancel_pairs_tools(self, tmp_path: Path):
        bus = HookBus()
        ended: list[dict[str, Any]] = []
        started = asyncio.Event()
        bus.on(EventKind.RUN_END, lambda e: ended.append(dict(e.payload)))

        class _SlowTools(ToolRegistry):
            async def execute(self, name: str, arguments: dict) -> str:
                started.set()
                await asyncio.sleep(5)
                return "never"

        client = _StubLLM([
            LLMResponse(
                content="",
                stop_reason="tool_use",
                tool_calls=[ToolCall(id="tc_slow", name="write_file", arguments={})],
                usage=TokenUsage(5, 5),
            ),
        ])
        task = asyncio.create_task(run_agent(
            prompt="p",
            system_prompt="s",
            llm_client=client,
            tools=_SlowTools(work_dir=str(tmp_path)),
            config=RunConfig(hooks=bus, auto_continue=False, auto_budget=False),
        ))
        await asyncio.wait_for(started.wait(), timeout=2.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(ended) == 1
        assert ended[0]["stop_reason"] == "cancelled"

        # Mid-batch cancel via cancel_event pairs remaining tool_call_ids
        cancel = asyncio.Event()

        class _CancelSecondTool(ToolRegistry):
            async def execute(self, name: str, arguments: dict) -> str:
                if arguments.get("step") == 2:
                    cancel.set()
                    await asyncio.sleep(5)
                return "step1-ok"

        env = _RunEnv(
            cfg=RunConfig(cancel_event=cancel, auto_continue=False, auto_budget=False),
            hooks=HookBus(),
            tools=_CancelSecondTool(work_dir=str(tmp_path)),
            llm_client=_StubLLM([]),
            budget=None,
            heartbeat_timeout=30.0,
            max_retries=0,
            base_delay=0.1,
            tool_schemas=[],
            system_prompt="s",
            artifacts_dir=None,
            use_activity=False,
            streaming=False,
            steer_queue=None,
            on_text=None,
            on_thought=None,
            on_tool_use=None,
            on_tool_start=None,
            on_turn_start=None,
            on_steer_injected=None,
        )
        state = _RunState(messages=[{"role": "user", "content": "go"}], mirror=_SessionMirror(None))
        state.mirror.log_append(state.messages[-1])
        resp = LLMResponse(
            content="",
            stop_reason="tool_use",
            tool_calls=[
                ToolCall(id="t1", name="write_file", arguments={"step": 1}),
                ToolCall(id="t2", name="write_file", arguments={"step": 2}),
                ToolCall(id="t3", name="write_file", arguments={"step": 3}),
            ],
        )
        was_cancelled = await _execute_tool_batch(env, state, 0, resp)
        assert was_cancelled is True
        tool_msgs = [m for m in state.messages if m.get("role") == "tool"]
        assert [m["tool_call_id"] for m in tool_msgs] == ["t1", "t2", "t3"]
        assert tool_msgs[0]["content"] == "step1-ok"
        assert tool_msgs[1]["is_error"] is True
        assert tool_msgs[2]["is_error"] is True
        assert state.mirror.expected_len == len(state.messages)


# ---------------------------------------------------------------------------
# 7. mcp_client.py — dedicated daemon loop for connect_mcp_servers_sync
# ---------------------------------------------------------------------------


class TestMcpSyncLoopHardening:
    def test_connect_mcp_servers_sync_keeps_loop_and_reader_task_alive(self, tmp_path: Path):
        registry = ToolRegistry(work_dir=str(tmp_path))
        conns = connect_mcp_servers_sync(
            registry,
            [{"name": "echo", "command": sys.executable, "args": [ECHO_SERVER]}],
        )
        assert len(conns) == 1
        conn = conns[0]
        try:
            assert conn._loop is not None
            assert conn._loop.is_running()
            assert not conn._loop.is_closed()
            assert conn._reader_task is not None
            assert not conn._reader_task.done()
            assert conn._proc is not None
            assert conn._proc.returncode is None

            # Subsequent call from a fresh asyncio.run() bridges cleanly to conn's daemon loop
            out = asyncio.run(registry.execute("mcp_echo_echo", {"text": "sync-alive"}))
            assert out == "echo: sync-alive"
        finally:
            asyncio.run(conn.close())
        assert conn._proc is None
