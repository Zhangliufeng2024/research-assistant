"""Phase 4 tests: Pinned Research Context, Empirical ANALYSIS stage, Vision defaults, Frozen PyKernel."""

from __future__ import annotations

import asyncio
import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from research_assistant.agent import AgentResult, RunConfig, run_agent
from research_assistant.kernel.context import (
    PINNED_CONTEXT_MARKER,
    SUMMARY_MARKER,
    ContextManager,
    maybe_compact,
)
from research_assistant.llm.base import LLMResponse, ToolCall
from research_assistant.models import TokenUsage
from research_assistant.pipeline import runner
from research_assistant.tools.factory import (
    build_tool_registry,
    resolve_vision_tool_results,
    supports_vision_model,
)
from research_assistant.tools.py_kernel import (
    WORKER_CLI_FLAG,
    PersistentPythonKernel,
    maybe_run_worker_from_argv,
)

# ---------------------------------------------------------------------------
# 1. Incompressible Pinned Research Context
# ---------------------------------------------------------------------------


class _FakeSummarizer:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def chat(
        self,
        messages: list[dict[str, Any]],
        system: str = "",
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.2,
        max_tokens: int = 1024,
        on_chunk: Any = None,
    ) -> LLMResponse:
        self.prompts.append(str(messages[0]["content"]))
        return LLMResponse(
            content="## Goal\nKeep going.\n## Decisions Made\n- OK",
            tool_calls=[],
            stop_reason="end_turn",
            usage=TokenUsage(input_tokens=10, output_tokens=10),
        )


def _make_long_history(n_exchanges: int = 20) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = [{"role": "user", "content": "Initial research task"}]
    for idx in range(n_exchanges):
        tc_id = f"tc_{idx}"
        msgs.append({
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": tc_id, "name": "read_file", "arguments": {"path": f"f{idx}.txt"}}],
        })
        msgs.append({"role": "tool", "tool_call_id": tc_id, "content": f"content_{idx}"})
        msgs.append({"role": "assistant", "content": f"Noted file {idx}"})
    return msgs


@pytest.mark.asyncio
async def test_pinned_context_survives_compaction_and_never_compressed() -> None:
    anchors = [
        "BibTeX keys: smith2024empirical, zhang2025scaling",
        "Dataset schema: id (int), treatment (str), outcome (float)",
        "Core metric: F1 = 0.914 (p < 0.001)",
    ]
    cm = ContextManager(anchors)
    msgs = _make_long_history(20)
    cm.inject_pinned(msgs)
    assert PINNED_CONTEXT_MARKER in msgs[1]["content"]

    client = _FakeSummarizer()
    before_len = len(msgs)
    out, compacted, info = await cm.maybe_compact(
        msgs,
        llm_client=client,
        model="claude-sonnet-4",
        last_input_tokens=190_000,
    )
    assert compacted is True
    assert info is not None
    assert len(out) == before_len + info["appended"] - info["deleted"]
    # Opening prompt at 0, pinned anchor at 1, summary at 2
    assert out[0]["content"] == "Initial research task"
    assert PINNED_CONTEXT_MARKER in out[1]["content"]
    assert "smith2024empirical" in out[1]["content"]
    assert "F1 = 0.914" in out[1]["content"]
    assert SUMMARY_MARKER in out[2]["content"]
    # Pinned context was never sent to the summarizer
    assert client.prompts
    assert "smith2024empirical" not in client.prompts[0]

    # Second compaction preserves pinned anchor and replaces only the summary
    msgs.extend(_make_long_history(15)[1:])
    before_len2 = len(msgs)
    out2, compacted2, info2 = await maybe_compact(
        msgs,
        llm_client=client,
        model="claude-sonnet-4",
        last_input_tokens=190_000,
    )
    assert compacted2 is True
    assert info2 is not None
    assert len(out2) == before_len2 + info2["appended"] - info2["deleted"]
    assert sum(PINNED_CONTEXT_MARKER in str(m.get("content", "")) for m in out2) == 1
    assert sum(SUMMARY_MARKER in str(m.get("content", "")) for m in out2) == 1
    assert "zhang2025scaling" in out2[1]["content"]


class _CompactingFakeLLM:
    model = "claude-sonnet-4"

    def __init__(self) -> None:
        self.seen_messages: list[list[dict[str, Any]]] = []
        self.turn = 0

    async def chat(
        self,
        messages: list[dict[str, Any]],
        system: str = "",
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.5,
        max_tokens: int = 1024,
        on_chunk: Any = None,
    ) -> LLMResponse:
        # Summarizer call has no tools
        if tools is None:
            return LLMResponse(
                content="## Goal\nSummarized.",
                tool_calls=[],
                stop_reason="end_turn",
                usage=TokenUsage(input_tokens=10, output_tokens=5),
            )
        self.seen_messages.append([dict(m) for m in messages])
        self.turn += 1
        if self.turn <= 10:
            return LLMResponse(
                content="",
                tool_calls=[ToolCall(id=f"c_{self.turn}", name="echo", arguments={"i": self.turn})],
                stop_reason="tool_use",
                usage=TokenUsage(input_tokens=180_000, output_tokens=20),
            )
        return LLMResponse(
            content="All done.",
            tool_calls=[],
            stop_reason="end_turn",
            usage=TokenUsage(input_tokens=1_000, output_tokens=10),
        )


class _EchoTools:
    def get_schemas(self) -> list[dict[str, Any]]:
        return [{"name": "echo", "description": "echo", "parameters": {"type": "object", "properties": {}}}]

    async def execute(self, name: str, arguments: dict[str, Any]) -> str:
        return f"ok:{arguments.get('i')}"


@pytest.mark.asyncio
async def test_run_agent_preserves_pinned_context_through_compaction() -> None:
    llm = _CompactingFakeLLM()
    res = await run_agent(
        prompt="Write empirical results.",
        system_prompt="You are a scientist.",
        llm_client=llm,
        tools=_EchoTools(),
        config=RunConfig(
            max_turns=15,
            auto_budget=False,
            pinned_context=["LOCKED OUTLINE: 1. Intro 2. Methods 3. Results", "KEY: doe2024"],
        ),
    )
    assert res.success
    assert "All done." in res.text_output
    # Every LLM turn saw the pinned anchor
    for turn_msgs in llm.seen_messages:
        assert any(
            PINNED_CONTEXT_MARKER in str(m.get("content", "")) and "LOCKED OUTLINE" in str(m.get("content", ""))
            for m in turn_msgs
        )


# ---------------------------------------------------------------------------
# 2. Empirical Pipeline ANALYSIS Stage
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pipeline_runs_analysis_before_figures_and_assemble_when_data_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    work_dir = tmp_path / "ws"
    out_dir = tmp_path / "out"
    (work_dir / "data").mkdir(parents=True)
    (work_dir / "data" / "experiment.csv").write_text("group,score\nA,10\nB,20\n", encoding="utf-8")
    (work_dir / "data" / ".hidden.csv").write_text("x\n1\n", encoding="utf-8")

    discovered = runner._discover_data_files(work_dir)
    assert len(discovered) == 1
    assert discovered[0].name == "experiment.csv"

    stage_order: list[str] = []
    captured_prompts: dict[str, str] = {}
    captured_pinned: dict[str, Any] = {}

    async def fake_run_stage_agent(
        stage_name: str,
        prompt: str,
        system_prompt: str,
        **kwargs: Any,
    ) -> AgentResult:
        stage_order.append(stage_name)
        captured_prompts[stage_name] = prompt
        if "pinned_context" in kwargs:
            captured_pinned[stage_name] = kwargs["pinned_context"]

        if stage_name == "plan":
            return AgentResult(
                text_output=json.dumps({
                    "paper_title": "Empirical Study",
                    "paper_type": "research_paper",
                    "venue": "NeurIPS",
                    "sections": [
                        {
                            "name": "results",
                            "title": "Results",
                            "description": "Empirical findings",
                            "estimated_words": 500,
                            "search_queries": ["empirical benchmark"],
                        }
                    ],
                    "figures": [
                        {
                            "name": "fig1",
                            "description": "Group score comparison",
                            "type": "bar",
                            "filename": "fig1.png",
                        }
                    ],
                    "total_estimated_words": 1500,
                    "citation_target": 5,
                }),
                stop_reason="end_turn",
            )
        if stage_name == "analysis":
            metrics_path = out_dir / "sources" / "metrics.json"
            summary_path = out_dir / "sources" / "analysis_summary.md"
            metrics_path.parent.mkdir(parents=True, exist_ok=True)
            metrics_path.write_text(
                json.dumps({"datasets": ["experiment.csv"], "metrics": {"mean_diff": 10.0, "p_value": 0.002}}),
                encoding="utf-8",
            )
            summary_path.write_text("| Group | Mean |\n|---|---|\n| A | 10 |\n| B | 20 |\n", encoding="utf-8")
            return AgentResult(text_output="Analysis complete", stop_reason="end_turn")
        if stage_name == "research_results":
            (out_dir / "sources" / "summary_results.md").write_text("Summary", encoding="utf-8")
            (out_dir / "sources" / "bib_results.bib").write_text(
                "@article{doe2024, title={Test}, author={Doe}, year={2024}, doi={10.1/x}}\n",
                encoding="utf-8",
            )
            return AgentResult(text_output="Research complete", stop_reason="end_turn")
        if stage_name == "figure_fig1":
            (out_dir / "figures" / "fig1.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            return AgentResult(text_output="Figure complete", stop_reason="end_turn")
        if stage_name == "assemble":
            (out_dir / "drafts" / "v1_draft.docx").write_bytes(b"PK\x03\x04")
            (out_dir / "references" / "references.bib").write_text(
                "@article{doe2024, title={Test}, author={Doe}, year={2024}, doi={10.1/x}}\n",
                encoding="utf-8",
            )
            return AgentResult(text_output="Assemble complete", stop_reason="end_turn")
        return AgentResult(text_output="ok", stop_reason="end_turn")

    import research_assistant.gates as gates_pkg
    from research_assistant.gates.base import GateResult

    class _PassGate:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def run(self, context: Any) -> GateResult:
            return GateResult(name="stub", passed=True, details={"stubbed": True})

    monkeypatch.setattr(runner, "_run_stage_agent", fake_run_stage_agent)
    monkeypatch.setattr(gates_pkg, "CitationGate", _PassGate)
    monkeypatch.setattr(gates_pkg, "DocGate", _PassGate)
    monkeypatch.setattr(gates_pkg, "FigureGate", _PassGate)
    monkeypatch.setattr(gates_pkg, "ClaimGroundingGate", _PassGate)

    events = [
        ev async for ev in runner.run_pipeline(
            "Analyze experiment.csv and write paper",
            "claude-sonnet-4",
            work_dir,
            out_dir,
            run_review=False,
        )
    ]
    assert any(ev.get("type") == "result" and ev.get("status") == "success" for ev in events)
    assert "analysis" in stage_order
    assert stage_order.index("analysis") < stage_order.index("figure_fig1")
    assert stage_order.index("analysis") < stage_order.index("assemble")
    assert "metrics.json" in captured_prompts["figure_fig1"]
    assert "10.0" in captured_prompts["figure_fig1"]
    assert "metrics.json" in captured_prompts["assemble"]
    assert "0.002" in captured_prompts["assemble"]
    assert "metrics.json" in str(captured_pinned.get("assemble", ""))


# ---------------------------------------------------------------------------
# 3. Vision Tool Results Default Logic
# ---------------------------------------------------------------------------


def test_vision_tool_results_default_and_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("RA_ENABLE_VISION_TOOL_RESULTS", raising=False)
    assert supports_vision_model("claude-sonnet-5") is True
    assert supports_vision_model("openai/gpt-4o") is True
    assert resolve_vision_tool_results(model="claude-sonnet-5") is True
    assert resolve_vision_tool_results() is True

    reg_default = build_tool_registry(tmp_path, model="claude-sonnet-5")
    assert reg_default.enable_vision_tool_results is True

    reg_explicit_off = build_tool_registry(tmp_path, enable_vision_tool_results=False)
    assert reg_explicit_off.enable_vision_tool_results is False

    monkeypatch.setenv("RA_ENABLE_VISION_TOOL_RESULTS", "0")
    assert resolve_vision_tool_results(model="claude-sonnet-5") is False
    reg_env_off = build_tool_registry(tmp_path, model="claude-sonnet-5")
    assert reg_env_off.enable_vision_tool_results is False

    monkeypatch.setenv("RA_ENABLE_VISION_TOOL_RESULTS", "false")
    assert resolve_vision_tool_results() is False


# ---------------------------------------------------------------------------
# 4. Frozen PersistentPythonKernel Worker Protocol
# ---------------------------------------------------------------------------


def test_frozen_kernel_worker_command_and_argv_protocol(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    kernel = PersistentPythonKernel(cwd=tmp_path, workspace_root=tmp_path, seed=77)
    cmd = kernel._worker_command()
    assert cmd == [sys.executable, WORKER_CLI_FLAG, str(tmp_path.resolve()), "77"]

    # Non-worker argv returns False
    assert maybe_run_worker_from_argv(["--other-flag"]) is False

    # Worker argv runs JSON-lines protocol in-process
    requests = "\n".join([
        json.dumps({"id": "1", "action": "ping"}),
        json.dumps({"id": "2", "action": "exec", "code": "a = 21\nb = a * 2"}),
        json.dumps({"id": "3", "action": "exec", "code": "print(b)"}),
        json.dumps({"id": "4", "action": "reset"}),
        json.dumps({"id": "5", "action": "exec", "code": "print('a' in globals())"}),
        json.dumps({"id": "6", "action": "shutdown"}),
    ]) + "\n"
    in_buf = io.StringIO(requests)
    out_buf = io.StringIO()

    handled = maybe_run_worker_from_argv(
        [WORKER_CLI_FLAG, str(tmp_path), "77"],
        stdin=in_buf,
        stdout=out_buf,
    )
    assert handled is True

    lines = [json.loads(line) for line in out_buf.getvalue().strip().splitlines()]
    assert [ln["id"] for ln in lines] == ["1", "2", "3", "4", "5", "6"]
    assert lines[0]["ok"] is True and lines[0]["seed"] == 77
    assert lines[1]["exit_code"] == 0 and "b" in lines[1]["variables"]
    assert "42" in lines[2]["stdout"]
    assert lines[3]["ok"] is True
    assert "False" in lines[4]["stdout"]
    assert lines[5]["ok"] is True


@pytest.mark.asyncio
async def test_frozen_kernel_subprocess_via_cli_flag(tmp_path: Path) -> None:
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "research_assistant.tools.py_kernel",
        WORKER_CLI_FLAG,
        str(tmp_path),
        "99",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    assert proc.stdin is not None and proc.stdout is not None
    payload = (
        json.dumps({"id": "p1", "action": "ping"}) + "\n"
        + json.dumps({"id": "e1", "action": "exec", "code": "print(6 * 7)"}) + "\n"
        + json.dumps({"id": "s1", "action": "shutdown"}) + "\n"
    ).encode("utf-8")
    stdout_bytes, _ = await asyncio.wait_for(proc.communicate(payload), timeout=10.0)
    assert proc.returncode == 0
    responses = [json.loads(line) for line in stdout_bytes.decode("utf-8").strip().splitlines()]
    assert responses[0]["ok"] is True and responses[0]["seed"] == 99
    assert "42" in responses[1]["stdout"]
    assert responses[2]["ok"] is True
