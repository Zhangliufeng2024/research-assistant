"""Regression tests for Phase 0 & Phase 1 hardening across routes and LLM clients."""

from __future__ import annotations

import asyncio
import copy
import io
import json
import uuid
import zipfile
from pathlib import Path

import httpx
import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import research_assistant.web.routes as routes_mod  # noqa: E402
from research_assistant.context import SourceStore  # noqa: E402
from research_assistant.llm.anthropic import (  # noqa: E402
    AnthropicClient,
    _apply_cache_control,
    _build_anthropic_messages,
    supports_sampling_params,
)
from research_assistant.llm.openai_compat import (  # noqa: E402
    OpenAICompatClient,
    uses_completion_tokens,
)
from research_assistant.runtime import PlatformStore  # noqa: E402
from research_assistant.web.routes import _safe_scheduler_payload  # noqa: E402
from research_assistant.web.routes import router as api_router  # noqa: E402


def _make_app(tmp_path: Path, *, with_sources: bool = False):
    out = tmp_path / "writing_outputs"
    out.mkdir(parents=True, exist_ok=True)
    app = FastAPI()
    app.include_router(api_router, prefix="/api")
    app.state.model = "test-model"
    app.state.output_folder = out
    app.state.cwd = tmp_path
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    app.state.platform_store = store
    app.state.project = project
    if with_sources:
        app.state.source_store = SourceStore(tmp_path / ".ra" / "sources.sqlite3")
    return app, store, project


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Routes: sensitive export suffixes, _json_dict, scheduler payload, upload, import
# ---------------------------------------------------------------------------


class TestRoutesJsonDictAndSensitiveExport:
    def test_p12_and_pfx_excluded_from_project_export(self, tmp_path: Path):
        app, _, _ = _make_app(tmp_path)
        (tmp_path / "cert.p12").write_bytes(b"secret-p12")
        (tmp_path / "bundle.pfx").write_bytes(b"secret-pfx")
        (tmp_path / "paper.md").write_text("public notes", encoding="utf-8")

        with TestClient(app) as client:
            resp = client.get("/api/project/export")

        assert resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            names = set(zf.namelist())
        assert "workspace/paper.md" in names
        assert "workspace/cert.p12" not in names
        assert "workspace/bundle.pfx" not in names

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("POST", "/api/research/rebuttal"),
            ("PUT", "/api/research/rebuttal/r-1"),
            ("POST", "/api/research/rebuttal/run"),
            ("POST", "/api/sources/upload"),
            ("PUT", "/api/settings/verbosity"),
            ("PUT", "/api/project/instructions"),
        ],
    )
    @pytest.mark.parametrize("raw_body", [b"{bad-json", b"[]", b"null", b'"hello"', b""])
    def test_malformed_or_non_dict_json_returns_400(
        self, tmp_path: Path, method: str, path: str, raw_body: bytes,
    ):
        app, _, _ = _make_app(tmp_path, with_sources=True)
        with TestClient(app) as client:
            resp = client.request(
                method,
                path,
                content=raw_body,
                headers={"content-type": "application/json"},
            )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "请求体必须是合法的 JSON 对象"


class TestSafeSchedulerPayload:
    def test_preserves_rerun_targets_and_stage_instructions(self, tmp_path: Path):
        long_val = "x" * 5000
        payload = _safe_scheduler_payload(
            {
                "query": "run",
                "rerun_targets": ["fig01", "  ", "fig02", "y" * 400],
                "stage_instructions": {
                    "writing": "Tighten prose",
                    "": "ignored",
                    "empty_val": "   ",
                    "k" * 200: long_val,
                },
            },
            cwd=tmp_path,
        )
        assert payload["rerun_targets"] == ["fig01", "fig02", "y" * 256]
        assert isinstance(payload["stage_instructions"], dict)
        assert payload["stage_instructions"]["writing"] == "Tighten prose"
        assert len(payload["stage_instructions"]["k" * 128]) == 4000
        assert "" not in payload["stage_instructions"]
        assert "empty_val" not in payload["stage_instructions"]

    def test_fences_output_dir_and_rejects_non_finite_numbers(self, tmp_path: Path):
        inside_rel = "writing_outputs/run_1"
        inside_abs = str((tmp_path / "writing_outputs" / "run_2").resolve())
        outside_abs = str((tmp_path.parent / "outside_dir").resolve())

        ok_rel = _safe_scheduler_payload(
            {
                "output_dir": inside_rel,
                "max_cost_usd": float("nan"),
                "max_wall_seconds": float("inf"),
            },
            cwd=tmp_path,
        )
        assert ok_rel["output_dir"] == str((tmp_path / inside_rel).resolve())
        assert "max_cost_usd" not in ok_rel
        assert "max_wall_seconds" not in ok_rel

        ok_abs = _safe_scheduler_payload(
            {
                "output_dir": inside_abs,
                "max_cost_usd": 2.5,
                "max_wall_seconds": 120,
            },
            cwd=tmp_path,
        )
        assert ok_abs["output_dir"] == inside_abs
        assert ok_abs["max_cost_usd"] == 2.5
        assert ok_abs["max_wall_seconds"] == 120.0

        escaped = _safe_scheduler_payload(
            {
                "output_dir": "../escape",
                "max_cost_usd": float("-inf"),
            },
            cwd=tmp_path,
        )
        assert "output_dir" not in escaped
        assert "max_cost_usd" not in escaped

        escaped_abs = _safe_scheduler_payload({"output_dir": outside_abs}, cwd=tmp_path)
        assert "output_dir" not in escaped_abs

        anchored = _safe_scheduler_payload({"output_dir": "/etc/evil"}, cwd=tmp_path)
        assert "output_dir" not in anchored


class TestUploadSourceJsonHardening:
    @pytest.mark.parametrize("bad_path", ["../outside.md", "/etc/passwd", ""])
    def test_traversal_or_anchored_path_returns_400(self, tmp_path: Path, bad_path: str):
        outside = tmp_path.parent / "outside.md"
        outside.write_text("secret", encoding="utf-8")
        app, _, _ = _make_app(tmp_path, with_sources=True)
        with TestClient(app) as client:
            resp = client.post("/api/sources/upload", json={"path": bad_path})
        assert resp.status_code == 400

    def test_outside_absolute_path_returns_400(self, tmp_path: Path):
        outside = tmp_path.parent / "abs_outside.md"
        outside.write_text("secret", encoding="utf-8")
        app, _, _ = _make_app(tmp_path, with_sources=True)
        with TestClient(app) as client:
            resp = client.post("/api/sources/upload", json={"path": str(outside)})
        assert resp.status_code == 400

    def test_in_workspace_file_accepted(self, tmp_path: Path):
        note = tmp_path / "notes.md"
        note.write_text("# Valid source\nContent", encoding="utf-8")
        app, _, _ = _make_app(tmp_path, with_sources=True)
        with TestClient(app) as client:
            resp = client.post("/api/sources/upload", json={"path": "notes.md"})
        assert resp.status_code == 200
        assert resp.json()["sources"][0]["name"] == "notes.md"


class TestImportProjectTempFileStreaming:
    def test_streams_to_temp_file_runs_off_loop_and_cleans_up(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        app, _, _ = _make_app(tmp_path)
        seen_paths: list[Path] = []
        loop_flags: list[bool] = []
        original_zip = routes_mod.zipfile.ZipFile

        def spy_zip(file, *args, **kwargs):
            try:
                asyncio.get_running_loop()
                loop_flags.append(True)
            except RuntimeError:
                loop_flags.append(False)
            assert isinstance(file, (str, Path)), f"expected temp file path, got {type(file)}"
            seen_paths.append(Path(file))
            return original_zip(file, *args, **kwargs)

        pkg = _make_zip({"workspace/hello.txt": b"streamed-ok"})
        monkeypatch.setattr(routes_mod.zipfile, "ZipFile", spy_zip)

        with TestClient(app) as client:
            resp = client.post(
                "/api/project/import",
                content=pkg,
                headers={"content-type": "application/zip"},
            )

        assert resp.status_code == 200, resp.text
        assert (tmp_path / "hello.txt").read_bytes() == b"streamed-ok"
        assert loop_flags == [False]
        assert len(seen_paths) == 1
        assert not seen_paths[0].exists()

    def test_oversize_stream_rejected_and_temp_cleaned(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        monkeypatch.setattr(routes_mod, "MAX_IMPORT_ARCHIVE_BYTES", 32)
        created_temps: list[Path] = []
        real_ntf = routes_mod.tempfile.NamedTemporaryFile

        def spy_ntf(*args, **kwargs):
            f = real_ntf(*args, **kwargs)
            created_temps.append(Path(f.name))
            return f

        monkeypatch.setattr(routes_mod.tempfile, "NamedTemporaryFile", spy_ntf)
        app, _, _ = _make_app(tmp_path)
        pkg = _make_zip({"workspace/big.txt": b"x" * 128})

        def chunked_body():
            yield pkg[:20]
            yield pkg[20:]

        with TestClient(app) as client:
            resp = client.post(
                "/api/project/import",
                content=chunked_body(),
                headers={"content-type": "application/zip"},
            )

        assert resp.status_code == 413
        assert created_temps
        assert all(not p.exists() for p in created_temps)


# ---------------------------------------------------------------------------
# OpenAI-compat hardening
# ---------------------------------------------------------------------------


class TestOpenAICompatHardening:
    def test_uses_completion_tokens_strips_gateway_prefix(self):
        assert uses_completion_tokens("openai/o3") is True
        assert uses_completion_tokens("openai/gpt-5") is True
        assert uses_completion_tokens("openrouter/openai/o3-mini") is True
        assert uses_completion_tokens("openai/gpt-4o") is False

    def test_parse_response_handles_null_fields_and_missing_id(self):
        client = OpenAICompatClient(api_key="k", model="gpt-4o")
        resp_nulls = client._parse_response({
            "choices": [{
                "message": {"content": None, "tool_calls": None},
                "finish_reason": None,
            }],
        })
        assert resp_nulls.content == ""
        assert resp_nulls.tool_calls == []
        assert resp_nulls.stop_reason == "end_turn"

        resp_tc = client._parse_response({
            "choices": [{
                "message": None,
                "finish_reason": "stop",
            }],
        })
        assert resp_tc.content == ""
        assert resp_tc.tool_calls == []

        resp_missing_id = client._parse_response({
            "choices": [{
                "message": {
                    "content": None,
                    "tool_calls": [
                        {"id": None, "function": None},
                        {"id": "", "function": {"name": "ping", "arguments": None}},
                    ],
                },
                "finish_reason": "tool_calls",
            }],
        })
        assert len(resp_missing_id.tool_calls) == 2
        for tc in resp_missing_id.tool_calls:
            assert tc.id
            uuid.UUID(tc.id)  # valid generated UUID
        assert resp_missing_id.tool_calls[1].name == "ping"
        assert resp_missing_id.tool_calls[1].arguments == {}

    @pytest.mark.asyncio
    async def test_streaming_handles_null_tool_calls_function_and_empty_id(
        self, monkeypatch: pytest.MonkeyPatch,
    ):
        monkeypatch.setenv("LLM_REQUEST_INTERVAL", "0")
        chunks = [
            {"choices": [{"delta": {"content": None, "tool_calls": None}}]},
            {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "id": None, "function": None},
            ]}}]},
            {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "id": "", "function": {"name": "read_file", "arguments": '{"a": 1}'}},
            ]}, "finish_reason": "tool_calls"}]},
        ]
        sse = "\n".join([*(f"data: {json.dumps(c)}" for c in chunks), "data: [DONE]"]) + "\n"
        client = OpenAICompatClient(api_key="k", base_url="http://fake.local", model="openai/o3")
        client._client = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, content=sse.encode("utf-8")),
            ),
        )
        try:
            resp = await client.chat([{"role": "user", "content": "hi"}], on_chunk=lambda _: None)
        finally:
            await client.close()

        assert len(resp.tool_calls) == 1
        tc = resp.tool_calls[0]
        assert tc.name == "read_file"
        assert tc.arguments == {"a": 1}
        assert tc.id
        uuid.UUID(tc.id)


# ---------------------------------------------------------------------------
# Anthropic hardening
# ---------------------------------------------------------------------------


class TestAnthropicHardening:
    def test_supports_sampling_params_strips_gateway_prefix(self):
        assert supports_sampling_params("anthropic/claude-sonnet-5") is False
        assert supports_sampling_params("openrouter/anthropic/claude-opus-4-7") is False
        assert supports_sampling_params("anthropic/claude-sonnet-4-6") is True

    @pytest.mark.asyncio
    async def test_streaming_invalid_tool_json_sets_argument_error(
        self, monkeypatch: pytest.MonkeyPatch,
    ):
        monkeypatch.setenv("LLM_REQUEST_INTERVAL", "0")
        events = [
            {"type": "message_start", "message": {"usage": {"input_tokens": 5}}},
            {"type": "content_block_start", "content_block": {
                "type": "tool_use", "id": "tu_1", "name": "bash",
            }},
            {"type": "content_block_delta", "delta": {
                "type": "input_json_delta", "partial_json": '{"command": "echo',
            }},
            {"type": "content_block_stop"},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 3}},
        ]
        sse = "\n".join(f"data: {json.dumps(e)}" for e in events) + "\n"
        client = AnthropicClient(api_key="k", base_url="http://fake.local", model="claude-sonnet-5")
        client._client = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, content=sse.encode("utf-8")),
            ),
        )
        try:
            resp = await client.chat([{"role": "user", "content": "hi"}], on_chunk=lambda _: None)
        finally:
            await client.close()

        assert len(resp.tool_calls) == 1
        tc = resp.tool_calls[0]
        assert tc.arguments == {}
        assert tc.argument_error is not None and len(tc.argument_error) > 0

    def test_apply_cache_control_does_not_mutate_inputs_and_skips_empty_strings(self):
        orig_tools = [{"name": "bash", "input_schema": {}}]
        orig_system = [{"type": "text", "text": "sys"}]
        orig_blocks = [{"type": "text", "text": "hello"}]
        orig_messages = [
            {"role": "assistant", "content": orig_blocks},
        ]
        snapshot_tools = copy.deepcopy(orig_tools)
        snapshot_system = copy.deepcopy(orig_system)
        snapshot_messages = copy.deepcopy(orig_messages)

        built_msgs = _build_anthropic_messages(orig_messages)
        body = {"tools": orig_tools, "system": orig_system, "messages": built_msgs}
        _apply_cache_control(body)

        assert orig_tools == snapshot_tools
        assert orig_system == snapshot_system
        assert orig_messages == snapshot_messages
        assert body["messages"][0]["content"][-1]["cache_control"] == {"type": "ephemeral"}

        # Empty system or content strings must not get cache_control blocks
        empty_body = {"system": "", "messages": [{"role": "user", "content": ""}]}
        _apply_cache_control(empty_body)
        assert empty_body["system"] == ""
        assert empty_body["messages"][0]["content"] == ""

    def test_merge_consecutive_user_messages_avoids_empty_text_blocks(self):
        msgs = [
            {"role": "user", "content": ""},
            {"role": "user", "content": [
                {"type": "text", "text": ""},
                {"type": "image", "media_type": "image/png", "data": "QUJD"},
            ]},
        ]
        built = _build_anthropic_messages(msgs)
        assert len(built) == 1
        assert all(
            not (b.get("type") == "text" and b.get("text") == "")
            for b in built[0]["content"]
        )
        assert len(built[0]["content"]) == 1
        assert built[0]["content"][0]["type"] == "image"

    def test_parse_response_null_content_safe(self):
        client = AnthropicClient(api_key="k", model="claude-sonnet-5")
        resp = client._parse_response({"content": None, "stop_reason": None, "usage": None})
        assert resp.content == ""
        assert resp.tool_calls == []
        assert resp.stop_reason == "end_turn"
