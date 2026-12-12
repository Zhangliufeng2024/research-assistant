"""Wave 3.2b regression tests: py_kernel, doc_reader, vision/context, llm fallback/SSE, pipeline."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import fitz
import httpx
import pytest

from research_assistant.docgen import PaperBuilder
from research_assistant.gates import GateReport, GateResult
from research_assistant.kernel.context import (
    IMAGE_BLOCK_TOKEN_ESTIMATE,
    estimate_tokens,
    maybe_compact,
)
from research_assistant.llm.anthropic import AnthropicClient
from research_assistant.llm.base import LLMClient, LLMResponse
from research_assistant.llm.errors import AuthError, ContextLimitError, ServerError
from research_assistant.llm.factory import create_llm_client
from research_assistant.llm.fallback import FallbackLLMClient
from research_assistant.llm.openai_compat import OpenAICompatClient
from research_assistant.models import TokenUsage
from research_assistant.pipeline import runner as pipeline_runner
from research_assistant.pipeline.artifacts import ArtifactStore
from research_assistant.pipeline.gates_runner import _build_vision_inspect_hook
from research_assistant.pipeline.stages import (
    _is_stage_transient_error,
    _stage_max_retries,
    _stage_timeout_seconds,
)
from research_assistant.tools.doc_reader import _extract_oxml_text, read_document
from research_assistant.tools.factory import build_tool_registry, resolve_vision_tool_results
from research_assistant.tools.py_kernel import PersistentPythonKernel

_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


# ---------------------------------------------------------------------------
# 1. tools/py_kernel.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_py_kernel_large_stdout_above_64kib_and_stderr_drain(tmp_path: Path) -> None:
    kernel = PersistentPythonKernel(cwd=tmp_path, workspace_root=tmp_path)
    try:
        # >64 KiB stdout should not trigger StreamReader 64 KiB ValueError
        res_big = await kernel.execute("print('A' * 200_000)")
        assert res_big["exit_code"] == 0
        assert "AAAA" in res_big["stdout"]

        # >100 KiB written directly to real stderr fd must be drained without pipe deadlock
        res_err = await kernel.execute(
            "import sys\n"
            "sys.__stderr__.write('E' * 120_000 + '\\n')\n"
            "sys.__stderr__.flush()\n"
            "print('after_stderr')\n"
        )
        assert res_err["exit_code"] == 0
        assert "after_stderr" in res_err["stdout"]
        assert len(kernel._stderr_buf) <= 64 * 1024
    finally:
        await kernel.close()


@pytest.mark.asyncio
async def test_py_kernel_no_cumulative_cpu_limit_and_req_id_after_cancel(tmp_path: Path) -> None:
    src = Path("research_assistant/tools/py_kernel.py").read_text(encoding="utf-8")
    assert "RLIMIT_CPU" not in src
    assert "0x0004" not in src

    kernel = PersistentPythonKernel(cwd=tmp_path, workspace_root=tmp_path, timeout=2)
    try:
        # Run multiple 0.45s turns exceeding cumulative timeout=1s per call -> must not kill process
        await kernel.execute("kept = 10")
        for i in range(3):
            r = await kernel.execute(f"import time; time.sleep(0.4); kept += 1; print('step', {i})", timeout=1)
            assert r["exit_code"] == 0
            assert f"step {i}" in r["stdout"]

        r_check = await kernel.execute("print('kept=', kept)")
        assert r_check["exit_code"] == 0
        assert "kept= 13" in r_check["stdout"]

        # Cancel an in-flight execution, then run a fresh execution: stale response must be discarded
        slow_task = asyncio.create_task(
            kernel.execute("import time; time.sleep(0.25); print('STALE_RESPONSE')")
        )
        await asyncio.sleep(0.05)
        slow_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await slow_task

        fresh = await kernel.execute("print('FRESH_RESPONSE')", timeout=5)
        assert fresh["exit_code"] == 0
        assert "FRESH_RESPONSE" in fresh["stdout"]
        assert "STALE_RESPONSE" not in fresh["stdout"]
    finally:
        await kernel.close()


@pytest.mark.asyncio
async def test_py_kernel_does_not_replay_user_code_on_oversize_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    kernel = PersistentPythonKernel(cwd=tmp_path, workspace_root=tmp_path)
    marker = tmp_path / "side_effect_count.txt"
    try:
        await kernel.start()
        assert kernel._proc is not None and kernel._proc.stdout is not None
        orig_readline = kernel._proc.stdout.readline

        async def _oversize_readline() -> bytes:
            # Let worker finish executing the command first so side effect is observable
            await orig_readline()
            raise ValueError("Separator is not found, and chunk exceed the limit")

        monkeypatch.setattr(kernel._proc.stdout, "readline", _oversize_readline)

        res = await kernel.execute(
            "from pathlib import Path\n"
            f"p = Path(r'{marker}')\n"
            "p.write_text((p.read_text() if p.exists() else '') + '1\\n')\n"
        )
        assert res["exit_code"] == -1
        assert "ValueError" in res["stderr"]
        # Side effect must have executed ONLY ONCE (no automatic replay)
        assert marker.read_text().splitlines() == ["1"]
    finally:
        await kernel.close()


# ---------------------------------------------------------------------------
# 2. tools/doc_reader.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_doc_reader_two_column_pdf_reading_order_and_single_column(tmp_path: Path) -> None:
    pdf_2col = tmp_path / "two_col_paper.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    # Full-width title spanning across center
    page.insert_text((50, 50), "PAPER TITLE SPANNING BOTH COLUMNS FULL WIDTH")
    # Interleaved content stream order in two columns
    page.insert_text((50, 120), "LEFT_PARA_1")
    page.insert_text((320, 120), "RIGHT_PARA_1")
    page.insert_text((50, 160), "LEFT_PARA_2")
    page.insert_text((320, 160), "RIGHT_PARA_2")
    doc.save(str(pdf_2col))
    doc.close()

    res_2col = await read_document(str(pdf_2col), sandbox=str(tmp_path))
    idx_title = res_2col.index("PAPER TITLE")
    idx_l1 = res_2col.index("LEFT_PARA_1")
    idx_l2 = res_2col.index("LEFT_PARA_2")
    idx_r1 = res_2col.index("RIGHT_PARA_1")
    idx_r2 = res_2col.index("RIGHT_PARA_2")
    assert idx_title < idx_l1 < idx_l2 < idx_r1 < idx_r2

    # Single-column PDF preserves top-to-bottom order
    pdf_1col = tmp_path / "single_col.pdf"
    doc1 = fitz.open()
    p1 = doc1.new_page(width=595, height=842)
    p1.insert_text((50, 80), "LINE_ONE_SINGLE_COLUMN_SPANNING_ACROSS_MIDPOINT_HERE")
    p1.insert_text((50, 140), "LINE_TWO_SHORT")
    p1.insert_text((50, 200), "LINE_THREE_SINGLE_COLUMN_SPANNING_ACROSS_MIDPOINT_HERE")
    doc1.save(str(pdf_1col))
    doc1.close()

    res_1col = await read_document(str(pdf_1col), sandbox=str(tmp_path))
    assert res_1col.index("LINE_ONE") < res_1col.index("LINE_TWO_SHORT") < res_1col.index("LINE_THREE")


@pytest.mark.asyncio
async def test_doc_reader_preserves_omml_semantics_in_docx(tmp_path: Path) -> None:
    pb = PaperBuilder("OMML Read Test")
    pb.add_paragraph(r"Energy density is $10^6$, ratio is $\frac{a}{b}$, term is $x_i^2$, root is $\sqrt{u+v}$.")
    docx_path = tmp_path / "math.docx"
    pb.save(str(docx_path))

    res = await read_document(str(docx_path), sandbox=str(tmp_path))
    assert "10^{6}" in res
    assert "(a)/(b)" in res
    assert "x_{i}^{2}" in res
    assert "sqrt(u + v)" in res or "sqrt(u+v)" in res
    assert "106" not in res

    # Direct _extract_oxml_text sanity check
    import xml.etree.ElementTree as ET

    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    m_ns = "http://schemas.openxmlformats.org/officeDocument/2006/math"
    xml_el = ET.fromstring(
        f'<w:p xmlns:w="{w_ns}" xmlns:m="{m_ns}">'
        '<m:oMath>'
        '<m:sSup><m:e><m:r><m:t>10</m:t></m:r></m:e><m:sup><m:r><m:t>6</m:t></m:r></m:sup></m:sSup>'
        '<m:r><m:t> and </m:t></m:r>'
        '<m:sSub><m:e><m:r><m:t>x</m:t></m:r></m:e><m:sub><m:r><m:t>i</m:t></m:r></m:sub></m:sSub>'
        '<m:r><m:t> and </m:t></m:r>'
        '<m:f><m:num><m:r><m:t>a</m:t></m:r></m:num><m:den><m:r><m:t>b</m:t></m:r></m:den></m:f>'
        '</m:oMath>'
        '</w:p>'
    )
    extracted = _extract_oxml_text(
        xml_el,
        w_t=f"{{{w_ns}}}t",
        m_t=f"{{{m_ns}}}t",
        w_tab=f"{{{w_ns}}}tab",
        w_br=f"{{{w_ns}}}br",
    )
    assert extracted == "10^{6} and x_{i} and (a)/(b)"


# ---------------------------------------------------------------------------
# 3. tools/factory.py & kernel/context.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resolve_vision_tool_results_excludes_text_only_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("RA_ENABLE_VISION_TOOL_RESULTS", raising=False)
    assert resolve_vision_tool_results(model="deepseek-chat") is False
    assert resolve_vision_tool_results(model="deepseek-reasoner") is False
    assert resolve_vision_tool_results(model="claude-sonnet-5") is True
    assert resolve_vision_tool_results(model="gpt-4o") is True

    reg = build_tool_registry(tmp_path, stateful_python=False, model="deepseek-chat")
    try:
        assert reg.enable_vision_tool_results is False
        code = (
            "from pathlib import Path\n"
            f"Path('plot.png').write_bytes({_TINY_PNG!r})\n"
            "print('done_plot')\n"
        )
        out = await reg.execute("run_python", {"code": code})
        assert isinstance(out, str)
        assert "done_plot" in out
    finally:
        await reg.close()


@pytest.mark.asyncio
async def test_context_image_token_estimation_avoids_base64_bloat() -> None:
    big_b64 = "A" * 1_200_000
    msgs = [
        {"role": "user", "content": "Inspect these plots"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Here is plot 1"},
                {"type": "image", "media_type": "image/png", "data": big_b64},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{big_b64}"},
                },
            ],
        },
    ]
    tokens = estimate_tokens(msgs)
    assert 2 * IMAGE_BLOCK_TOKEN_ESTIMATE <= tokens <= 2 * IMAGE_BLOCK_TOKEN_ESTIMATE + 100

    class _DummyLLM(LLMClient):
        async def chat(self, messages, **kwargs) -> LLMResponse:  # pragma: no cover
            raise AssertionError("Compaction must not be triggered for 2 images")

        async def close(self) -> None:
            return None

    # Even with enough messages to satisfy find_cut_point, total tokens << 128k*0.7
    long_msgs = list(msgs) + [
        {"role": "assistant" if i % 2 else "user", "content": f"msg {i}"}
        for i in range(18)
    ]
    _, compacted, _ = await maybe_compact(
        long_msgs, llm_client=_DummyLLM(), model="claude-sonnet-5",
    )
    assert compacted is False


# ---------------------------------------------------------------------------
# 4. llm/fallback.py, llm/factory.py, SSE parsing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fallback_allows_context_limit_error_failover() -> None:
    class _SmallWindowPrimary(LLMClient):
        model = "short-ctx"

        async def chat(self, messages, **kwargs) -> LLMResponse:
            raise ContextLimitError("context length exceeded")

        async def close(self) -> None:
            return None

    class _LongWindowBackup(LLMClient):
        model = "long-ctx"

        async def chat(self, messages, **kwargs) -> LLMResponse:
            return LLMResponse(content="succeeded-on-long", stop_reason="end_turn")

        async def close(self) -> None:
            return None

    chain = FallbackLLMClient(
        [_SmallWindowPrimary(), _LongWindowBackup()],
        labels=["short", "long"],
    )
    resp = await chain.chat([{"role": "user", "content": "hi"}])
    assert resp.content == "succeeded-on-long"
    assert chain.active_index == 1
    assert chain.model == "long-ctx"


def test_factory_blocks_cross_provider_key_leak_unless_explicitly_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in (
        "LLM_PROVIDER",
        "LLM_BASE_URL",
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_BASE_URL",
    ):
        monkeypatch.delenv(var, raising=False)

    monkeypatch.setenv("LLM_API_KEY", "sk-ant-primary-secret")
    monkeypatch.setenv("RA_MODEL_FALLBACK", "openai:gpt-4o,anthropic:claude-sonnet-5")

    # Without OPENAI_API_KEY, openai:gpt-4o must be skipped (never send sk-ant key to OpenAI)
    client1 = create_llm_client(model="claude-opus-4-6")
    assert isinstance(client1, FallbackLLMClient)
    assert len(client1.clients) == 2
    assert all(isinstance(c, AnthropicClient) for c in client1.clients)

    # If only cross-provider fallback exists without independent config, return primary directly
    monkeypatch.setenv("RA_MODEL_FALLBACK", "openai:gpt-4o")
    client2 = create_llm_client(model="claude-opus-4-6")
    assert isinstance(client2, AnthropicClient)

    # With explicit OPENAI_API_KEY, cross-provider fallback uses OPENAI_API_KEY (not primary key)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-independent")
    client3 = create_llm_client(model="claude-opus-4-6")
    assert isinstance(client3, FallbackLLMClient)
    assert len(client3.clients) == 2
    assert isinstance(client3.clients[1], OpenAICompatClient)
    assert client3.clients[1].api_key == "sk-openai-independent"


@pytest.mark.asyncio
async def test_sse_parses_data_frames_without_space() -> None:
    async def _fake_stream(lines: list[str]):
        body = ("\n".join(lines) + "\n").encode("utf-8")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=body,
        )

    # Anthropic without space after data:
    anth_lines = [
        'data:{"type":"message_start","message":{"usage":{"input_tokens":5}}}',
        'data:{"type":"content_block_delta","delta":{"type":"text_delta","text":"Hello"}}',
        'data:{"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":2}}',
        'data:{"type":"message_stop"}',
    ]

    anth_client = AnthropicClient(api_key="sk-ant-test")

    class _AnthTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return await _fake_stream(anth_lines)

    anth_client._client = httpx.AsyncClient(transport=_AnthTransport())
    anth_chunks: list[str] = []
    try:
        anth_resp = await anth_client.chat(
            [{"role": "user", "content": "hi"}],
            on_chunk=anth_chunks.append,
        )
        assert anth_resp.content == "Hello"
        assert anth_chunks == ["Hello"]
        assert anth_resp.usage.input_tokens == 5
        assert anth_resp.usage.output_tokens == 2
    finally:
        await anth_client.close()

    # OpenAI without space after data:
    oai_lines = [
        'data:{"choices":[{"delta":{"content":"World"}}]}',
        'data:{"choices":[{"delta":{},"finish_reason":"stop"}]}',
        "data:[DONE]",
    ]
    oai_client = OpenAICompatClient(api_key="sk-openai-test")

    class _OaiTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return await _fake_stream(oai_lines)

    oai_client._client = httpx.AsyncClient(transport=_OaiTransport())
    oai_chunks: list[str] = []
    try:
        oai_resp = await oai_client.chat(
            [{"role": "user", "content": "hi"}],
            on_chunk=oai_chunks.append,
        )
        assert oai_resp.content == "World"
        assert oai_chunks == ["World"]
    finally:
        await oai_client.close()


# ---------------------------------------------------------------------------
# 5. pipeline/: timeouts, retries, assemble inputs_hash, revision round, vision env
# ---------------------------------------------------------------------------


def test_pipeline_stage_timeout_and_retry_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RA_STAGE_TIMEOUT_PLAN", "12.5")
    monkeypatch.setenv("RA_STAGE_TIMEOUT_SECONDS", "45")
    monkeypatch.setenv("RA_STAGE_MAX_RETRIES", "3")
    assert _stage_timeout_seconds("plan") == 12.5
    assert _stage_timeout_seconds("assemble") == 45.0
    assert _stage_max_retries() == 3
    assert _is_stage_transient_error(TimeoutError("t")) is True
    assert _is_stage_transient_error(ServerError("503")) is True
    assert _is_stage_transient_error(AuthError("401")) is False
    assert _is_stage_transient_error(ValueError("bad json")) is False


@pytest.mark.asyncio
async def test_pipeline_stage_timeout_retries_transient_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.gates as gates_pkg
    from research_assistant.agent import AgentResult

    class _PassGate:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        async def run(self, ctx: dict[str, Any]) -> GateResult:
            return GateResult(name="pass", passed=True)

    monkeypatch.setattr(gates_pkg, "CitationGate", _PassGate)
    monkeypatch.setattr(gates_pkg, "DocGate", _PassGate)
    monkeypatch.setattr(gates_pkg, "ClaimGroundingGate", _PassGate)
    monkeypatch.setattr(gates_pkg, "FigureGate", _PassGate)

    monkeypatch.setenv("RA_STAGE_TIMEOUT_PLAN", "0.08")
    monkeypatch.setenv("RA_STAGE_MAX_RETRIES", "1")
    monkeypatch.setenv("RA_STAGE_RETRY_DELAY_SECONDS", "0")

    out_dir = tmp_path / "retry_run"
    plan_attempts = 0

    async def fake_stage(stage_name: str, prompt: str, system_prompt: str, **kw: Any) -> AgentResult:
        nonlocal plan_attempts
        usage = TokenUsage(input_tokens=5, output_tokens=5, model="m")
        if stage_name == "plan":
            plan_attempts += 1
            if plan_attempts == 1:
                await asyncio.sleep(0.5)  # Exceeds 0.08s stage timeout -> retried
            return AgentResult(
                text_output=json.dumps({
                    "paper_title": "Retry Paper",
                    "paper_type": "research",
                    "venue": "Conf",
                    "total_estimated_words": 100,
                    "citation_target": 0,
                    "sections": [{"name": "intro", "title": "Introduction", "description": "d", "estimated_words": 100}],
                    "figures": [],
                }),
                token_usage=usage,
            )
        if stage_name.startswith("research_"):
            (out_dir / "sources").mkdir(parents=True, exist_ok=True)
            (out_dir / "sources" / "summary_intro.md").write_text("Intro", encoding="utf-8")
            (out_dir / "sources" / "bib_intro.bib").write_text("", encoding="utf-8")
            return AgentResult(token_usage=usage)
        if stage_name == "assemble":
            (out_dir / "drafts").mkdir(parents=True, exist_ok=True)
            pb = PaperBuilder("Retry Paper", abstract="Abs", keywords=["a", "b", "c", "d"])
            pb.add_section("Introduction", "Body.")
            pb.save(str(out_dir / "drafts" / "v1_draft.docx"))
            return AgentResult(token_usage=usage)
        return AgentResult(token_usage=usage)

    monkeypatch.setattr(pipeline_runner, "_run_stage_agent", fake_stage)
    frames = [
        f async for f in pipeline_runner.run_pipeline(
            "q", "m", tmp_path, out_dir, run_review=False,
        )
    ]
    assert plan_attempts == 2
    assert any(f.get("type") == "result" and f.get("status") == "success" for f in frames)


@pytest.mark.asyncio
async def test_pipeline_assemble_validates_inputs_hash_and_revision_preserves_round(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.gates as gates_pkg
    from research_assistant.agent import AgentResult

    gate_mode = {"pass": True}

    class _ToggleDocGate:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        async def run(self, ctx: dict[str, Any]) -> GateResult:
            return GateResult(
                name="document",
                passed=gate_mode["pass"],
                failures=None if gate_mode["pass"] else ["needs fix"],
            )

    class _PassGate:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        async def run(self, ctx: dict[str, Any]) -> GateResult:
            return GateResult(name="ok", passed=True)

    monkeypatch.setattr(gates_pkg, "CitationGate", _PassGate)
    monkeypatch.setattr(gates_pkg, "DocGate", _ToggleDocGate)
    monkeypatch.setattr(gates_pkg, "ClaimGroundingGate", _PassGate)
    monkeypatch.setattr(gates_pkg, "FigureGate", _PassGate)

    out_dir = tmp_path / "hash_rev_run"
    active_out = {"dir": out_dir}
    calls: list[str] = []
    crash_rev2 = {"active": False}

    async def fake_stage(stage_name: str, prompt: str, system_prompt: str, **kw: Any) -> AgentResult:
        calls.append(stage_name)
        usage = TokenUsage(input_tokens=5, output_tokens=5, model="m")
        target_dir = Path(kw.get("write_anchor") or active_out["dir"])
        if stage_name == "plan":
            return AgentResult(
                text_output=json.dumps({
                    "paper_title": "Hash Paper",
                    "paper_type": "research",
                    "venue": "Conf",
                    "total_estimated_words": 100,
                    "citation_target": 0,
                    "sections": [{"name": "intro", "title": "Introduction", "description": "d", "estimated_words": 100}],
                    "figures": [],
                }),
                token_usage=usage,
            )
        if stage_name.startswith("research_"):
            (target_dir / "sources").mkdir(parents=True, exist_ok=True)
            (target_dir / "sources" / "summary_intro.md").write_text("v1 summary", encoding="utf-8")
            (target_dir / "sources" / "bib_intro.bib").write_text("", encoding="utf-8")
            return AgentResult(token_usage=usage)
        if stage_name == "assemble":
            (target_dir / "drafts").mkdir(parents=True, exist_ok=True)
            pb = PaperBuilder("Hash Paper", abstract="Abs", keywords=["a", "b", "c", "d"])
            pb.add_section("Introduction", "Body.")
            pb.save(str(target_dir / "drafts" / "v1_draft.docx"))
            return AgentResult(token_usage=usage)
        if stage_name.startswith("revision_"):
            if stage_name == "revision_2" and crash_rev2["active"]:
                raise RuntimeError("simulated crash during revision 2")
            n = int(stage_name.split("_")[1])
            pb = PaperBuilder("Hash Paper", abstract="Abs", keywords=["a", "b", "c", "d"])
            pb.add_section("Introduction", f"Revised body round {n}.")
            pb.save(str(target_dir / "drafts" / f"v{n + 1}_draft.docx"))
            return AgentResult(token_usage=usage)
        return AgentResult(token_usage=usage)

    monkeypatch.setattr(pipeline_runner, "_run_stage_agent", fake_stage)

    # 1. Initial complete run
    [f async for f in pipeline_runner.run_pipeline("q", "m", tmp_path, out_dir, run_review=False)]
    assert calls.count("assemble") == 1

    # 2. Mutate upstream summary_intro and re-register -> assemble MUST re-run on resume!
    calls.clear()
    sum_path = out_dir / "sources" / "summary_intro.md"
    sum_path.write_text("v2 updated summary evidence", encoding="utf-8")
    ArtifactStore(out_dir).register("summary_intro", sum_path, stage="research")

    [f async for f in pipeline_runner.run_pipeline("q", "m", tmp_path, out_dir, run_review=False)]
    assert "assemble" in calls

    # 3. Revision crash recovery preserves round number (does not reset to 0 / revision_1)
    out_rev = tmp_path / "rev_resume_run"
    calls.clear()
    gate_mode["pass"] = False
    crash_rev2["active"] = True
    [
        f async for f in pipeline_runner.run_pipeline(
            "q", "m", tmp_path, out_rev, max_revision_rounds=2, run_review=False,
        )
    ]
    assert "revision_1" in calls
    assert "revision_2" in calls
    assert (out_rev / "drafts" / "v2_draft.docx").exists()

    # Now resume with crash cleared and gate passing after revision_2 -> must run revision_2, NOT revision_1
    calls.clear()
    crash_rev2["active"] = False
    gate_mode["pass"] = False

    async def fake_stage_pass_on_rev2(stage_name: str, prompt: str, system_prompt: str, **kw: Any) -> AgentResult:
        res = await fake_stage(stage_name, prompt, system_prompt, **kw)
        if stage_name == "revision_2":
            gate_mode["pass"] = True
        return res

    monkeypatch.setattr(pipeline_runner, "_run_stage_agent", fake_stage_pass_on_rev2)
    frames_resumed = [
        f async for f in pipeline_runner.run_pipeline(
            "q", "m", tmp_path, out_rev, max_revision_rounds=2, run_review=False,
        )
    ]
    assert "revision_1" not in calls
    assert "revision_2" in calls
    assert (out_rev / "drafts" / "v3_draft.docx").exists()
    assert any(f.get("type") == "result" and f.get("status") == "success" for f in frames_resumed)
    loaded_report = GateReport.load(out_rev / "gates_report.json")
    assert loaded_report.revision_round == 2


def test_vision_model_env_alias_and_disable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RA_VISION_DISABLED", raising=False)
    monkeypatch.delenv("RA_VISION_MODEL", raising=False)
    monkeypatch.delenv("IMAGE_REVIEW_MODEL", raising=False)
    assert _build_vision_inspect_hook("k", None) is None

    monkeypatch.setenv("IMAGE_REVIEW_MODEL", "gpt-4o-mini")
    hook_alias = _build_vision_inspect_hook("k", None)
    assert hook_alias is not None

    monkeypatch.setenv("RA_VISION_MODEL", "claude-sonnet-5")
    hook_primary = _build_vision_inspect_hook("k", None)
    assert hook_primary is not None

    monkeypatch.setenv("RA_VISION_DISABLED", "1")
    assert _build_vision_inspect_hook("k", None) is None
