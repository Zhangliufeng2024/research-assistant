"""P0/P1 修复的回归锁定（安全边界、科研闭环与工具原子性）。"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import httpx
import pytest

from research_assistant.context.sources import query_terms
from research_assistant.core import safe_resolve
from research_assistant.runtime.platform_store import PlatformStore
from research_assistant.runtime.task_hub import BackgroundTaskHub
from research_assistant.tools import citation_verify as cv_mod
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


# ---------------------------------------------------------------------------
# P0 回归：安全边界与科研闭环
# ---------------------------------------------------------------------------


class TestDeletePaperPathFence:
    def test_delete_paper_dot_returns_403(self, tmp_path):
        # DELETE /api/papers/%2E 曾解析为输出根并 rmtree 整棵树
        pytest.importorskip("fastapi")
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from research_assistant.web.routes import _safe_run_dir
        from research_assistant.web.routes import router as api_router

        output_folder = tmp_path / "writing_outputs"
        output_folder.mkdir()

        for bad in ("", ".", "..", r"C:\Windows", "a/b", "a\\b", "a:b"):
            with pytest.raises(ValueError):
                _safe_run_dir(output_folder, bad)
        assert _safe_run_dir(output_folder, "run1") == (output_folder / "run1").resolve()

        app = FastAPI()
        app.include_router(api_router, prefix="/api")
        app.state.output_folder = output_folder
        client = TestClient(app)

        keep_dir = output_folder / "keep"
        keep_dir.mkdir()
        keep_file = keep_dir / "keep.txt"
        keep_file.write_text("safe", encoding="utf-8")

        assert client.delete("/api/papers/a:b").status_code == 403
        assert keep_file.read_text(encoding="utf-8") == "safe"


class TestEditFileEncoding:
    def test_edit_file_preserves_gbk_bytes(self, tmp_path):
        # errors="replace" 读 UTF-8 会把 GBK 中文字节永久改写成 U+FFFD
        from research_assistant.tools.file_ops import edit_file

        doc = tmp_path / "gbk.txt"
        doc.write_bytes("标题: alpha".encode("gbk"))

        result = asyncio.run(edit_file(str(doc), "alpha", "beta", sandbox=str(tmp_path)))

        assert "Successfully" in result
        assert doc.read_bytes() == "标题: beta".encode("gbk")
        assert doc.read_bytes().decode("gbk") == "标题: beta"


class TestAgentResultSuccessSemantics:
    @pytest.mark.asyncio
    async def test_agent_result_not_success_on_cancel_and_budget(self):
        from research_assistant.agent import RunConfig, run_agent
        from research_assistant.kernel.budget import BudgetGuard, BudgetLimits
        from research_assistant.llm.base import LLMClient, LLMResponse
        from research_assistant.tools.registry import ToolRegistry

        class _StubClient(LLMClient):
            async def chat(self, messages, *, system="", tools=None,
                           temperature=0.7, max_tokens=16384, on_chunk=None):
                return LLMResponse(content="Hello!", stop_reason="end_turn")

            async def close(self):
                pass

        cancel_event = asyncio.Event()
        cancel_event.set()
        cancelled = await run_agent(
            prompt="Hi",
            system_prompt="You are helpful.",
            llm_client=_StubClient(),
            tools=ToolRegistry(),
            config=RunConfig(
                cancel_event=cancel_event, auto_continue=False, auto_budget=False,
            ),
        )
        assert cancelled.success is False
        assert cancelled.stop_reason == "cancelled"

        guard = BudgetGuard(limits=BudgetLimits(max_total_tokens=1), model="m")
        exhausted = await run_agent(
            prompt="Hi",
            system_prompt="You are helpful.",
            llm_client=_StubClient(),
            tools=ToolRegistry(),
            config=RunConfig(budget=guard, auto_budget=False, auto_continue=False),
        )
        assert exhausted.success is False
        assert exhausted.stop_reason == "budget_exceeded"

        ok = await run_agent(
            prompt="Hi",
            system_prompt="You are helpful.",
            llm_client=_StubClient(),
            tools=ToolRegistry(),
            config=RunConfig(
                auto_budget=False, auto_continue=False, externalize_outputs=False,
            ),
        )
        assert ok.success is True
        assert ok.stop_reason == "completed"


class TestPipelineFailedArtifacts:
    @pytest.mark.asyncio
    async def test_pipeline_resume_ignores_failed_outputs(self, tmp_path, monkeypatch):
        # 章节 agent 失败但写出半份 bib/summary 时，曾被 register 固化为可 resume
        from research_assistant.agent import AgentResult
        from research_assistant.kernel.budget import BudgetLimits
        from research_assistant.pipeline.artifacts import ArtifactStore
        from research_assistant.pipeline.runner import run_pipeline

        plan = {
            "paper_title": "Resume Guard Paper",
            "paper_type": "research_paper",
            "venue": "ASCE",
            "sections": [
                {"name": "introduction", "title": "Introduction",
                 "description": "intro", "estimated_words": 100,
                 "search_queries": ["fem"]},
            ],
            "figures": [],
            "total_estimated_words": 100,
            "citation_target": 2,
        }
        calls: list[str] = []

        def _extract(prompt: str, pattern: str) -> str:
            m = re.search(pattern, prompt)
            return m.group(1).strip() if m else ""

        async def fake(stage_name, prompt, system_prompt, **kwargs):
            calls.append(stage_name)
            if stage_name == "plan":
                return AgentResult(text_output=json.dumps(plan), stop_reason="completed")
            if stage_name.startswith("research_"):
                bib = Path(_extract(prompt, r"Write BibTeX entries to: (.+)"))
                summary = Path(_extract(prompt, r"Write a summary to: (.+)"))
                bib.parent.mkdir(parents=True, exist_ok=True)
                summary.parent.mkdir(parents=True, exist_ok=True)
                bib.write_text(
                    "@article{x2024, author={A}, title={T}, journal={J}, year={2024}}",
                    encoding="utf-8",
                )
                summary.write_text("half-written summary", encoding="utf-8")
                return AgentResult(success=False, error="research boom",
                                   stop_reason="completed")
            raise AssertionError(f"unexpected stage {stage_name}")

        monkeypatch.setattr("research_assistant.pipeline.runner._run_stage_agent", fake)

        out_dir = tmp_path / "writing_outputs" / "run1"

        async def _collect(agen):
            return [u async for u in agen]

        first = await _collect(
            run_pipeline("q", "m", tmp_path, out_dir, budget_limits=BudgetLimits())
        )
        final = next(u for u in first if u.get("type") == "result")
        assert final["status"] == "failed"
        assert any("Assembly aborted" in e for e in final.get("errors", []))

        store = ArtifactStore(out_dir)
        assert not store.is_valid("summary_introduction")
        assert not store.is_valid("bib_introduction")
        assert not (out_dir / "sources" / "summary_introduction.md").exists()
        assert not (out_dir / "sources" / "bib_introduction.bib").exists()

        calls.clear()
        await _collect(
            run_pipeline("q", "m", tmp_path, out_dir, budget_limits=BudgetLimits())
        )
        assert "plan" not in calls  # plan 仍可正常 resume
        assert calls.count("research_introduction") == 1  # 失败章节必须重跑


class TestDynamicSandboxFence:
    @pytest.mark.asyncio
    async def test_dynamic_sandbox_rejects_subprocess_and_path_escape(self, tmp_path):
        from research_assistant.workflows.dynamic_runner import execute_dynamic_workflow
        from research_assistant.workflows.primitives import WorkflowContext

        ctx = WorkflowContext(
            work_dir=tmp_path, output_dir=tmp_path / "out", model="safe-model",
        )

        proc = await execute_dynamic_workflow(
            "await asyncio.create_subprocess_shell('echo hi')\nresult = 'x'\n", ctx,
        )
        assert proc.success is False
        assert "安全校验拒绝" in (proc.error or "")

        absolute = await execute_dynamic_workflow(
            "result = Path('/etc/passwd').read_text()\n", ctx,
        )
        assert absolute.success is False
        assert "安全校验拒绝" in (absolute.error or "")

        escape = await execute_dynamic_workflow(
            "result = (Path(work_dir) / '../..').read_text()\n", ctx,
        )
        assert escape.success is False
        assert "安全校验拒绝" in (escape.error or "")

        ok = await execute_dynamic_workflow(
            "await asyncio.sleep(0)\nresult = 'ok'\n", ctx,
        )
        assert ok.success, ok.error
        assert ok.result == "ok"


class TestPromoteDataFileFence:
    def test_promote_rejects_outside_data_files(self, tmp_path):
        # promote 曾把任意绝对路径塞进 payload，内容随任务进入 prompt/产物
        pytest.importorskip("fastapi")
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from research_assistant.web.chat import router as chat_router
        from research_assistant.web.chat_state import _outputs_root

        app = FastAPI()
        app.include_router(chat_router, prefix="/api")
        app.state.cwd = tmp_path
        app.state.model = "test-model"
        app.state.output_folder = tmp_path / "writing_outputs"
        app.state.active_tasks = {}
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        app.state.platform_store = store
        app.state.project = store.ensure_project(tmp_path)
        client = TestClient(app)

        resp = client.post("/api/chat/sessions", json={"title": "数据会话"})
        assert resp.status_code == 200
        sid = resp.json()["id"]

        uploads = _outputs_root(tmp_path) / sid / "uploads"
        uploads.mkdir(parents=True, exist_ok=True)
        upload = uploads / "数据.csv"
        upload.write_text("a,b\n1,2\n", encoding="utf-8")

        secret = tmp_path / "secret.txt"
        secret.write_text("TOP SECRET", encoding="utf-8")

        promoted = client.post(
            f"/api/chat/sessions/{sid}/promote",
            json={"data_files": [str(upload), str(secret),
                                 r"C:\Users\x\.ssh\id_rsa"]},
        )
        assert promoted.status_code == 200
        job_id = promoted.json()["job_id"]
        jobs = store.list_jobs(app.state.project["id"])
        job = next(j for j in jobs if j["id"] == job_id)
        assert job["payload"]["data_files"] == [str(upload.resolve())]

        blocked = client.post(
            f"/api/chat/sessions/{sid}/promote",
            json={"data_files": [str(secret)]},
        )
        assert blocked.status_code == 400


# ---------------------------------------------------------------------------
# P1-14：兼容端点工具调用的两条危险路径
# ---------------------------------------------------------------------------

def _sse_response(lines: list[str]) -> httpx.Response:
    return httpx.Response(
        200,
        content=("\n".join(lines) + "\n").encode("utf-8"),
        headers={"content-type": "text/event-stream"},
    )


def _stream_client(lines: list[str]):
    from research_assistant.llm.openai_compat import OpenAICompatClient

    client = OpenAICompatClient(api_key="k", base_url="http://fake.local", model="m")
    client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: _sse_response(lines)),
    )
    return client


class TestOpenAIStreamToolCallHardening:
    @pytest.mark.asyncio
    async def test_explicit_null_index_does_not_crash(self, monkeypatch):
        # 部分兼容端点显式下发 "index": null；旧实现 get("index", 0)
        # 返回 None，sorted([None, 0]) 直接 TypeError。
        monkeypatch.setenv("LLM_REQUEST_INTERVAL", "0")
        chunk = {"choices": [{"delta": {"tool_calls": [{
            "index": None,
            "id": "tc_a",
            "function": {"name": "read_file", "arguments": json.dumps({"path": "a.txt"})},
        }]}}]}
        client = _stream_client([f"data: {json.dumps(chunk)}", "data: [DONE]"])
        try:
            resp = await client.chat(
                [{"role": "user", "content": "hi"}], on_chunk=lambda t: None,
            )
        finally:
            await client.close()

        assert [tc.name for tc in resp.tool_calls] == ["read_file"]
        assert resp.tool_calls[0].arguments == {"path": "a.txt"}
        assert resp.tool_calls[0].argument_error is None

    @pytest.mark.asyncio
    async def test_malformed_json_arguments_marked_not_executed(self, monkeypatch):
        # 坏 JSON 曾被打包成 {"raw": ...} 继续执行（bash/run_python 拿到
        # 垃圾参数后果严重）。现在必须留空参数并标记 argument_error。
        monkeypatch.setenv("LLM_REQUEST_INTERVAL", "0")
        chunk = {"choices": [{"delta": {"tool_calls": [{
            "index": 0,
            "id": "tc_bad",
            "function": {"name": "bash", "arguments": '{"command": "ls'},
        }]}}]}
        client = _stream_client([f"data: {json.dumps(chunk)}", "data: [DONE]"])
        try:
            resp = await client.chat(
                [{"role": "user", "content": "hi"}], on_chunk=lambda t: None,
            )
        finally:
            await client.close()

        tc = resp.tool_calls[0]
        assert tc.name == "bash"
        assert tc.arguments == {}
        assert tc.argument_error is not None

    def test_non_stream_malformed_json_arguments_marked(self):
        # 非流式路径与流式同口径。
        from research_assistant.llm.openai_compat import OpenAICompatClient

        client = OpenAICompatClient(api_key="k", model="m")
        resp = client._parse_response({
            "choices": [{
                "message": {
                    "content": None,
                    "tool_calls": [{
                        "id": "tc_bad",
                        "function": {"name": "write_file", "arguments": '{"path": '},
                    }],
                },
                "finish_reason": "tool_calls",
            }],
        })
        assert resp.tool_calls[0].arguments == {}
        assert resp.tool_calls[0].argument_error is not None


class TestAgentSkipsMalformedToolCall:
    @pytest.mark.asyncio
    async def test_malformed_json_tool_call_is_not_executed(self):
        from research_assistant.agent import RunConfig, run_agent
        from research_assistant.llm.base import LLMClient, LLMResponse, ToolCall
        from research_assistant.tools.registry import ToolExtension, ToolRegistry

        calls: list[list[dict]] = []
        executed: list[dict] = []

        class _StubClient(LLMClient):
            async def chat(self, messages, **kwargs):
                calls.append(list(messages))
                if len(calls) == 1:
                    return LLMResponse(
                        tool_calls=[ToolCall(
                            id="tc_bad",
                            name="probe_tool",
                            arguments={},
                            argument_error="Expecting value at char 0",
                        )],
                        stop_reason="tool_use",
                    )
                return LLMResponse(content="done", stop_reason="end_turn")

            async def close(self):
                pass

        registry = ToolRegistry()
        registry.register_extension(ToolExtension(
            name="probe_tool",
            description="probe",
            handler=lambda **kw: executed.append(kw) or "ran",
        ))

        result = await run_agent(
            prompt="Hi",
            system_prompt="You are helpful.",
            llm_client=_StubClient(),
            tools=registry,
            config=RunConfig(
                auto_budget=False, auto_continue=False, externalize_outputs=False,
            ),
        )

        assert result.success is True
        assert executed == []  # 参数不可信 → 工具绝不执行
        tool_msgs = [m for m in calls[1] if m.get("role") == "tool"]
        assert len(tool_msgs) == 1
        assert tool_msgs[0]["tool_call_id"] == "tc_bad"
        assert tool_msgs[0]["content"].startswith("Error")
        assert tool_msgs[0]["is_error"] is True


# ---------------------------------------------------------------------------
# P1-15：Gate 的"空目标静默通过"
# ---------------------------------------------------------------------------

def _tiny_png(width: int = 160, height: int = 120) -> bytes:
    import struct
    import zlib

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(
        b"\x00" + (b"\xff\x00\x00" if r % 2 == 0 else b"\x00\x00\xff") * width
        for r in range(height)
    )
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


class TestFigureGateEmptyTargets:
    @pytest.mark.asyncio
    async def test_missing_dir_without_expectations_fails(self, tmp_path):
        # 旧实现：expected_figures=None + 目录不存在 → targets=[] → 零失败通过，
        # 正文引用 Figure 2 的论文可以 0 图过关。
        from research_assistant.gates import FigureGate

        res = await FigureGate(tmp_path / "figures").run({})
        assert not res.passed
        assert any("no figures found" in f for f in res.failures)

    @pytest.mark.asyncio
    async def test_empty_dir_without_expectations_fails(self, tmp_path):
        from research_assistant.gates import FigureGate

        figs = tmp_path / "figures"
        figs.mkdir()
        res = await FigureGate(figs).run({})
        assert not res.passed
        assert any("no figures found" in f for f in res.failures)

    @pytest.mark.asyncio
    async def test_allow_empty_opts_out(self, tmp_path):
        from research_assistant.gates import FigureGate

        figs = tmp_path / "figures"
        figs.mkdir()
        res = await FigureGate(figs, allow_empty=True).run({})
        assert res.passed, res.failures
        assert res.details["checked"] == 0
        assert res.details["allow_empty"] is True

    @pytest.mark.asyncio
    async def test_warn_severity_records_failure_without_blocking(self, tmp_path):
        from research_assistant.gates import FigureGate, GateReport

        figs = tmp_path / "figures"
        figs.mkdir()
        res = await FigureGate(figs, severity="warn").run({})
        assert not res.passed
        assert res.severity == "warn"
        assert GateReport(results=[res]).passed  # 告警不阻断发布

    @pytest.mark.asyncio
    async def test_scan_mode_still_passes_when_figures_exist(self, tmp_path):
        from research_assistant.gates import FigureGate

        figs = tmp_path / "figures"
        figs.mkdir()
        (figs / "fig1.png").write_bytes(_tiny_png())
        res = await FigureGate(figs).run({})
        assert res.passed, res.failures
        assert res.details["checked"] == 1


class TestDocGateTableNumbersWithoutTables:
    @pytest.mark.asyncio
    async def test_table_reference_with_zero_tables_fails(self, tmp_path):
        # 旧实现：table_count == 0 时整段跳过，正文 "Table 1" 无人校验。
        from docx import Document

        from research_assistant.gates import DocGate

        docx = tmp_path / "m.docx"
        doc = Document()
        doc.add_heading("Introduction", level=1)
        doc.add_paragraph("Table 1 summarizes the parameters.")
        doc.save(str(docx))

        res = await DocGate(docx, expected_sections=["Introduction"]).run({})
        assert not res.passed
        assert res.details["table_count"] == 0
        assert any("exceed actual Word table count (0)" in f for f in res.failures)

    @pytest.mark.asyncio
    async def test_table_reference_matching_existing_table_passes(self, tmp_path):
        from docx import Document

        from research_assistant.gates import DocGate

        docx = tmp_path / "m.docx"
        doc = Document()
        doc.add_heading("Introduction", level=1)
        doc.add_paragraph("Table 1 summarizes the parameters.")
        t = doc.add_table(rows=1, cols=1)
        t.rows[0].cells[0].text = "value"
        doc.save(str(docx))

        res = await DocGate(docx, expected_sections=["Introduction"]).run({})
        assert res.passed, res.failures
        assert res.details["table_count"] == 1


# ---------------------------------------------------------------------------
# P1-16：promote 的 workflow_id 未对齐注册表
# ---------------------------------------------------------------------------

class TestPromoteWorkflowValidation:
    @staticmethod
    def _client(tmp_path):
        pytest.importorskip("fastapi")
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from research_assistant.web.chat import router as chat_router

        app = FastAPI()
        app.include_router(chat_router, prefix="/api")
        app.state.cwd = tmp_path
        app.state.model = "test-model"
        app.state.output_folder = tmp_path / "writing_outputs"
        app.state.active_tasks = {}
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        app.state.platform_store = store
        app.state.project = store.ensure_project(tmp_path)
        return TestClient(app)

    def _session(self, client) -> str:
        resp = client.post("/api/chat/sessions", json={"title": "工作流校验"})
        assert resp.status_code == 200
        return resp.json()["id"]

    def test_unknown_workflow_rejected(self, tmp_path):
        # 旧实现：任意字符串原样落库，派发阶段才失败。
        client = self._client(tmp_path)
        sid = self._session(client)
        resp = client.post(
            f"/api/chat/sessions/{sid}/promote",
            json={"workflow_id": "no-such-workflow"},
        )
        assert resp.status_code == 422
        assert "未知工作流" in resp.json()["detail"]
        store: PlatformStore = client.app.state.platform_store
        assert store.list_jobs(client.app.state.project["id"]) == []

    @pytest.mark.parametrize("workflow_id", ["single", "paper", "research_sprint", "data_analysis"])
    def test_known_workflows_accepted(self, tmp_path, workflow_id):
        client = self._client(tmp_path)
        sid = self._session(client)
        resp = client.post(
            f"/api/chat/sessions/{sid}/promote",
            json={"workflow_id": workflow_id},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["workflow_id"] == workflow_id

    def test_default_is_single(self, tmp_path):
        client = self._client(tmp_path)
        sid = self._session(client)
        resp = client.post(f"/api/chat/sessions/{sid}/promote", json={})
        assert resp.status_code == 200
        assert resp.json()["workflow_id"] == "single"


class TestTaskHubDoneDespiteIndexFailure:
    @pytest.mark.asyncio
    async def test_task_hub_publishes_done_when_index_raises(
        self, tmp_path, monkeypatch,
    ):
        # P1-7：产物索引（rglob+stat+hash）是 finally 里的可失败步骤，
        # 旧实现异常会跳过 done 帧，前端永远等不到任务结束。
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        project = store.ensure_project(tmp_path)

        def _boom(**_kwargs):
            raise RuntimeError("index exploded")

        monkeypatch.setattr(store, "index_task_artifacts", _boom)

        async def runner(_handle):
            yield {"type": "progress", "stage": "work", "message": "ok"}

        hub = BackgroundTaskHub(store)
        handle = hub.start(
            project_id=project["id"],
            query="q",
            mode="single",
            runner_factory=runner,
            output_dir=str(tmp_path / "out"),
        )
        queue = hub.subscribe(handle.task_id)
        assert queue is not None
        await handle.task

        frames = []
        while not queue.empty():
            frames.append(queue.get_nowait())
        done = [f for f in frames if f.get("type") == "done"]
        assert done, "index_task_artifacts 抛错后 done 帧丢失"
        assert done[-1]["status"] == "complete"
        assert handle.status == "complete"
        assert store.get_task(handle.task_id)["status"] == "complete"


class TestDoiUrlFormVerification:
    @pytest.mark.parametrize(
        "raw_doi",
        [
            "https://doi.org/10.1016/j.engstruct.2020.110001",
            "http://dx.doi.org/10.1016/j.engstruct.2020.110001",
            "doi:10.1016/j.engstruct.2020.110001",
            r"\url{https://doi.org/10.1016/j.engstruct.2020.110001}",
        ],
    )
    @pytest.mark.asyncio
    async def test_doi_url_form_verifies(self, raw_doi):
        # P1-8：出版社导出的 .bib 常带 DOI URL；旧实现把 "https:" 编码成
        # "https%3A" 打 Crossref 得 404，真实文献被误判为疑似伪造。
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            return httpx.Response(200, json={
                "message": {
                    "title": ["Seismic Fragility of Reinforced Concrete Bridges"],
                    "author": [{"given": "Wei", "family": "Zhang"}],
                    "issued": {"date-parts": [[2020]]},
                },
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            res = await cv_mod._crossref_doi(
                raw_doi,
                "Seismic Fragility of Reinforced Concrete Bridges",
                client,
            )

        assert res is not None
        assert res.status == "verified"
        assert res.doi == "10.1016/j.engstruct.2020.110001"
        assert seen == [
            "https://api.crossref.org/works/10.1016/j.engstruct.2020.110001"
        ]
        assert "%3A" not in seen[0]
