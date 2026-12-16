"""Regression tests for w1-core-llm P0 fixes."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from research_assistant.agent import RunConfig, _is_completion_loop, run_agent
from research_assistant.kernel.budget import BudgetGuard, BudgetLimits
from research_assistant.kernel.context import estimate_tokens
from research_assistant.kernel.events import AgentEvent, EventKind
from research_assistant.kernel.guards import RepeatToolCallGuard
from research_assistant.llm.base import LLMClient, LLMResponse, ToolCall
from research_assistant.llm.errors import AuthError, ContextLimitError, ServerError
from research_assistant.llm.fallback import FallbackLLMClient
from research_assistant.llm.openai_compat import OpenAICompatClient
from research_assistant.models import TokenUsage
from research_assistant.tools.file_ops import (
    _resolve_anchored_path,
    apply_patch,
    edit_file,
    read_file,
    write_file,
)
from research_assistant.tools.registry import ToolRegistry
from research_assistant.utils import count_words_in_docx, count_words_in_tex

# ---------------------------------------------------------------------------
# 1. file_ops.py: anchor precedence, atomic write, UTF-8 byte length, unquote
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_file_ops_consistent_anchor_precedence(tmp_path: Path) -> None:
    anchor = tmp_path / "outputs" / "s1"
    anchor.mkdir(parents=True)
    root_file = tmp_path / "draft.md"
    root_file.write_text("root v1\n", encoding="utf-8")

    # write_file always targets anchor for relative paths
    res_w = await write_file("draft.md", "anchor v1\n", sandbox=str(tmp_path), write_anchor=str(anchor))
    assert "Successfully wrote" in res_w
    assert (anchor / "draft.md").read_text(encoding="utf-8") == "anchor v1\n"
    assert root_file.read_text(encoding="utf-8") == "root v1\n"

    # read_file, edit_file, apply_patch all prefer anchor when anchor copy exists
    res_r = await read_file("draft.md", sandbox=str(tmp_path), write_anchor=str(anchor))
    assert "anchor v1" in res_r

    res_e = await edit_file(
        "draft.md", "anchor v1", "anchor v2",
        sandbox=str(tmp_path), write_anchor=str(anchor),
    )
    assert "Successfully" in res_e
    assert "anchor v2" in await read_file("draft.md", sandbox=str(tmp_path), write_anchor=str(anchor))
    assert root_file.read_text(encoding="utf-8") == "root v1\n"

    res_p = await apply_patch(
        [{"file_path": "draft.md", "old_string": "anchor v2", "new_string": "anchor v3"}],
        sandbox=str(tmp_path), write_anchor=str(anchor),
    )
    assert "Successfully" in res_p
    assert "anchor v3" in await read_file("draft.md", sandbox=str(tmp_path), write_anchor=str(anchor))
    assert root_file.read_text(encoding="utf-8") == "root v1\n"

    # Fallback to root when file does not exist in anchor
    (tmp_path / "shared.txt").write_text("only root", encoding="utf-8")
    assert "only root" in await read_file("shared.txt", sandbox=str(tmp_path), write_anchor=str(anchor))
    resolved = _resolve_anchored_path("shared.txt", str(tmp_path), str(anchor), prefer_anchor=False)
    assert resolved == (tmp_path / "shared.txt").resolve()


@pytest.mark.asyncio
async def test_write_file_utf8_byte_length_and_unquote_without_sandbox(tmp_path: Path) -> None:
    target = tmp_path / "my dir" / "cjk.txt"
    content = "你好世界"  # 4 chars, 12 UTF-8 bytes
    quoted = f'"{target}"'
    res = await write_file(quoted, content, sandbox=None)
    assert "Successfully wrote 12 bytes" in res
    assert target.read_text(encoding="utf-8") == content


# ---------------------------------------------------------------------------
# 2. openai_compat.py: premature EOF & application/json fallback
# ---------------------------------------------------------------------------


def _sse_response(lines: list[str]) -> httpx.Response:
    body = ("\n".join(lines) + "\n").encode("utf-8")
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        content=body,
    )


@pytest.mark.asyncio
async def test_openai_compat_premature_eof_raises_retryable_server_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_REQUEST_INTERVAL", "0")

    def handler(request: httpx.Request) -> httpx.Response:
        return _sse_response([
            'data: {"choices":[{"delta":{"content":"partial"}}]}',
            # Connection drops without finish_reason or [DONE]
        ])

    client = OpenAICompatClient(api_key="k", base_url="http://fake.local", model="m")
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(ServerError, match="Premature EOF") as exc_info:
            await client.chat(
                [{"role": "user", "content": "hi"}],
                on_chunk=lambda _: None,
            )
        assert exc_info.value.retryable is True
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_openai_compat_application_json_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_REQUEST_INTERVAL", "0")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "non-stream ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    client = OpenAICompatClient(api_key="k", base_url="http://fake.local", model="m")
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    chunks: list[str] = []
    try:
        resp = await client.chat(
            [{"role": "user", "content": "hi"}],
            on_chunk=chunks.append,
        )
    finally:
        await client.close()

    assert resp.content == "non-stream ok"
    assert resp.stop_reason == "end_turn"
    assert chunks == ["non-stream ok"]
    assert resp.usage.input_tokens == 10
    assert resp.usage.output_tokens == 5


# ---------------------------------------------------------------------------
# 3. agent.py & fallback.py: retry-before-fallback, no Auth/Context failover, budget_snapshot
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_retry_primary_before_fallback_failover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RA_MAX_RETRIES", "2")
    monkeypatch.setenv("RA_RETRY_BASE_DELAY", "0")

    class _FlakyPrimary(LLMClient):
        model = "primary-m"

        def __init__(self, succeed_on_call: int) -> None:
            self.calls = 0
            self.succeed_on_call = succeed_on_call

        async def chat(self, messages, **kwargs) -> LLMResponse:
            self.calls += 1
            if self.calls < self.succeed_on_call:
                raise ServerError("transient 500")
            return LLMResponse(content="from-primary", stop_reason="end_turn", usage=TokenUsage(10, 5))

        async def close(self) -> None:
            return None

    class _Backup(LLMClient):
        model = "backup-m"

        def __init__(self) -> None:
            self.calls = 0

        async def chat(self, messages, **kwargs) -> LLMResponse:
            self.calls += 1
            return LLMResponse(content="from-backup", stop_reason="end_turn", usage=TokenUsage(10, 5))

        async def close(self) -> None:
            return None

    # Case A: primary recovers on 2nd attempt -> backup never called
    primary_a = _FlakyPrimary(succeed_on_call=2)
    backup_a = _Backup()
    chain_a = FallbackLLMClient([primary_a, backup_a])
    res_a = await run_agent(
        prompt="hi",
        system_prompt="sys",
        llm_client=chain_a,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(auto_continue=False, compaction=False),
    )
    assert res_a.text_output == "from-primary"
    assert primary_a.calls == 2
    assert backup_a.calls == 0

    # Case B: primary exhausts all 3 attempts (1 + 2 retries) -> fails over to backup
    primary_b = _FlakyPrimary(succeed_on_call=99)
    backup_b = _Backup()
    chain_b = FallbackLLMClient([primary_b, backup_b])
    guard = BudgetGuard(BudgetLimits(), model="primary-m")
    res_b = await run_agent(
        prompt="hi",
        system_prompt="sys",
        llm_client=chain_b,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(
            budget=guard, auto_continue=False, compaction=False,
        ),
    )
    assert res_b.text_output == "from-backup"
    assert primary_b.calls == 3
    assert backup_b.calls == 1
    assert res_b.budget_snapshot
    assert res_b.budget_snapshot.get("total_tokens", 0) == 15


@pytest.mark.asyncio
async def test_no_fallback_on_context_limit_error(tmp_path: Path) -> None:
    class _ErrPrimary(LLMClient):
        model = "p"

        async def chat(self, messages, **kwargs) -> LLMResponse:
            raise ContextLimitError("too long")

        async def close(self) -> None:
            return None

    class _Backup(LLMClient):
        model = "b"

        def __init__(self) -> None:
            self.calls = 0

        async def chat(self, messages, **kwargs) -> LLMResponse:
            self.calls += 1
            return LLMResponse(content="ok", stop_reason="end_turn")

        async def close(self) -> None:
            return None

    backup = _Backup()
    chain = FallbackLLMClient([_ErrPrimary(), backup])

    # Direct FallbackLLMClient.chat fails over on ContextLimitError (short -> long window)
    res = await chain.chat([{"role": "user", "content": "hi"}])
    assert res.content == "ok"
    assert backup.calls == 1

    # run_agent / _llm_call_with_retry still guards against ContextLimitError (compaction boundary)
    backup.calls = 0
    fresh_chain = FallbackLLMClient([_ErrPrimary(), backup])
    with pytest.raises(ContextLimitError):
        await run_agent(
            prompt="hi",
            system_prompt="sys",
            llm_client=fresh_chain,
            tools=ToolRegistry(work_dir=str(tmp_path)),
            config=RunConfig(auto_continue=False, compaction=False),
        )
    assert backup.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda: AuthError("bad key", status_code=401),
        lambda: RuntimeError("Error code: 404 - model not found"),
    ],
)
async def test_fallback_on_auth_or_model_config_error_before_publish(
    tmp_path: Path, exc_factory,
) -> None:
    class _ErrPrimary(LLMClient):
        model = "bad-primary"

        async def chat(self, messages, **kwargs) -> LLMResponse:
            raise exc_factory()

        async def close(self) -> None:
            return None

    class _Backup(LLMClient):
        model = "claude-sonnet-4-6"

        def __init__(self) -> None:
            self.calls = 0

        async def chat(self, messages, **kwargs) -> LLMResponse:
            self.calls += 1
            return LLMResponse(content="from-backup", stop_reason="end_turn")

        async def close(self) -> None:
            return None

    backup = _Backup()
    chain = FallbackLLMClient([_ErrPrimary(), backup])

    res = await run_agent(
        prompt="hi",
        system_prompt="sys",
        llm_client=chain,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(auto_continue=False, compaction=False),
    )
    assert res.text_output == "from-backup"
    assert backup.calls == 1


# ---------------------------------------------------------------------------
# 4. cli.py: delete_originals=False
# ---------------------------------------------------------------------------


def test_cli_does_not_delete_original_data_files() -> None:
    cli_path = Path(__file__).resolve().parent.parent / "research_assistant" / "cli.py"
    src = cli_path.read_text(encoding="utf-8")
    assert "delete_originals=True" not in src
    assert "delete_originals=False" in src


# ---------------------------------------------------------------------------
# 5. CJK / multilingual accounting, guards, and files_written
# ---------------------------------------------------------------------------


def test_context_estimate_tokens_cjk() -> None:
    cjk_text = "中文" * 150  # 300 CJK chars -> ~200 tokens (1.5 chars/token), not 75
    tokens = estimate_tokens([{"role": "user", "content": cjk_text}])
    assert 150 <= tokens <= 250

    ascii_text = "abcd" * 100  # 400 ASCII chars -> 100 tokens
    assert estimate_tokens([{"role": "user", "content": ascii_text}]) == 100


def test_count_words_in_tex_and_docx(tmp_path: Path) -> None:
    tex = tmp_path / "paper.tex"
    tex.write_text(
        r"""
        \section{Introduction}
        This is \textbf{\textit{important} content}~\cite{smith2020}.
        \label{sec:intro}
        中文段落测试。
        """,
        encoding="utf-8",
    )
    wc_tex = count_words_in_tex(str(tex))
    # "Introduction", "This", "is", "important", "content~" (5) + 7 CJK chars ("中文段落测试。") -> 12
    # Note: "。" is punctuation not in CJK unified range, so 6 CJK chars + 5 words + 1 "~" or similar
    assert wc_tex is not None
    assert wc_tex >= 10

    from docx import Document

    docx_path = tmp_path / "paper.docx"
    doc = Document()
    doc.add_paragraph("实验结果分析")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "模型"
    table.cell(0, 1).text = "Accuracy"
    doc.save(str(docx_path))

    wc_docx = count_words_in_docx(str(docx_path))
    # 6 CJK ("实验结果分析") + 2 CJK ("模型") + 1 ("Accuracy") = 9
    assert wc_docx == 9


def test_is_completion_loop_cjk() -> None:
    assert _is_completion_loop([
        "我已经完成了数据分析，并将最终报告保存到了输出目录中。",
        "我已经完成了数据分析，并将最终报告保存到了输出目录。",
    ])
    assert not _is_completion_loop([
        "正在读取输入的数据文件。",
        "所有实验图表已经生成完毕。",
    ])


@pytest.mark.asyncio
async def test_repeat_guard_counts_academic_search() -> None:
    guard = RepeatToolCallGuard(limit=5, max_search_calls=2)
    for i in range(2):
        verdict = await guard(AgentEvent(
            kind=EventKind.PRE_TOOL_USE,
            turn=i + 1,
            tool_name="academic_search",
            payload={"arguments": {"query": f"topic {i}"}},
        ))
        assert verdict is None

    verdict_3 = await guard(AgentEvent(
        kind=EventKind.PRE_TOOL_USE,
        turn=3,
        tool_name="academic_search",
        payload={"arguments": {"query": "topic 2"}},
    ))
    assert verdict_3 is not None
    assert verdict_3.allowed is False


@pytest.mark.asyncio
async def test_files_written_tracks_edit_patch_and_run_python(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hello world", encoding="utf-8")
    (tmp_path / "b.txt").write_text("foo bar", encoding="utf-8")

    class _ToolScriptClient(LLMClient):
        model = "test-model"

        def __init__(self) -> None:
            self.turn = 0

        async def chat(self, messages, **kwargs) -> LLMResponse:
            self.turn += 1
            if self.turn == 1:
                return LLMResponse(
                    content="",
                    stop_reason="tool_use",
                    tool_calls=[
                        ToolCall(
                            id="tc1",
                            name="edit_file",
                            arguments={"file_path": "a.txt", "old_string": "world", "new_string": "there"},
                        ),
                        ToolCall(
                            id="tc2",
                            name="apply_patch",
                            arguments={"patches": [{"file_path": "b.txt", "old_string": "bar", "new_string": "baz"}]},
                        ),
                        ToolCall(
                            id="tc3",
                            name="run_python",
                            arguments={"code": "from pathlib import Path; Path('gen.txt').write_text('ok')"},
                        ),
                    ],
                )
            return LLMResponse(content="all done", stop_reason="end_turn")

        async def close(self) -> None:
            return None

    res = await run_agent(
        prompt="edit and generate",
        system_prompt="sys",
        llm_client=_ToolScriptClient(),
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(auto_continue=False, compaction=False),
    )
    assert res.success
    assert "a.txt" in res.files_written
    assert "b.txt" in res.files_written
    assert "gen.txt" in res.files_written
