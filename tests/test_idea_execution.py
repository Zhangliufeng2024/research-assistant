"""Idea 一键落地闭环后端测试：/brief、/tasks、/promote 扩展与 /ws/generate source_session_id 联动。"""

from __future__ import annotations

from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from research_assistant.llm.base import LLMResponse  # noqa: E402
from research_assistant.runtime import BackgroundTaskHub, PlatformStore  # noqa: E402
from research_assistant.web.chat import router as chat_router  # noqa: E402
from research_assistant.web.chat_state import _write_history  # noqa: E402
from research_assistant.web.ws import router as ws_router  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)


def _make_app(tmp_path: Path) -> FastAPI:
    app = FastAPI()
    app.include_router(chat_router, prefix="/api")
    app.include_router(chat_router)
    app.include_router(ws_router)
    app.state.cwd = tmp_path
    app.state.model = "test-model"
    app.state.output_folder = tmp_path / "writing_outputs"
    (tmp_path / "writing_outputs").mkdir(parents=True, exist_ok=True)
    app.state.active_tasks = {}
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    app.state.platform_store = store
    app.state.project = store.ensure_project(tmp_path)
    app.state.task_hub = BackgroundTaskHub(store)
    return app


def _create_session(client: TestClient, title: str = "实验讨论") -> str:
    resp = client.post("/api/chat/sessions", json={"title": title})
    assert resp.status_code == 200
    return resp.json()["id"]


class TestIdeaBriefEndpoint:
    def test_fallback_brief_without_api_key(self, tmp_path):
        app = _make_app(tmp_path)
        client = TestClient(app)
        sid = _create_session(client, "桥梁数据绘图")
        _write_history(
            tmp_path / ".ra" / "sessions" / sid,
            [
                {"role": "user", "content": "读取 data/bridge.csv 做统计分析并画图"},
                {"role": "assistant", "content": "建议先计算均值方差，再绘制箱线图。"},
            ],
        )

        resp = client.post(f"/api/chat/sessions/{sid}/brief", json={})
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["used_llm"] is False
        assert data["workflow_id"] == "data_analysis"
        assert "桥梁数据绘图" in data["title"]
        assert "bridge.csv" in data["goal"]

    def test_llm_brief_json_parsed_and_client_closed(self, tmp_path, monkeypatch):
        monkeypatch.setenv("LLM_API_KEY", "sk-mock")
        closed = {"v": False}

        class FakeClient:
            async def chat(self, messages, **kwargs):
                return LLMResponse(
                    content='```json\n{"title":"风荷载拟合分析","goal":"拟合风洞试验曲线并输出报告","workflow_id":"data_analysis","reason":"需要数据分析与绘图"}\n```'
                )

            async def close(self):
                closed["v"] = True

        monkeypatch.setattr(
            "research_assistant.llm.factory.create_llm_client",
            lambda **kw: FakeClient(),
        )

        app = _make_app(tmp_path)
        client = TestClient(app)
        sid = _create_session(client, "风洞试验")
        _write_history(
            tmp_path / ".ra" / "sessions" / sid,
            [{"role": "user", "content": "帮忙分析风洞数据"}],
        )

        resp = client.post(
            f"/api/chat/sessions/{sid}/brief",
            json={"focus_text": "重点拟合风压系数分布"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["used_llm"] is True
        assert data["title"] == "风荷载拟合分析"
        assert data["workflow_id"] == "data_analysis"
        assert closed["v"] is True

    def test_malformed_llm_output_falls_back_safely(self, tmp_path, monkeypatch):
        monkeypatch.setenv("LLM_API_KEY", "sk-mock")

        class BadClient:
            async def chat(self, messages, **kwargs):
                return LLMResponse(content="not json at all")

            async def close(self):
                return None

        monkeypatch.setattr(
            "research_assistant.llm.factory.create_llm_client",
            lambda **kw: BadClient(),
        )

        app = _make_app(tmp_path)
        client = TestClient(app)
        sid = _create_session(client, "综述写作")
        _write_history(
            tmp_path / ".ra" / "sessions" / sid,
            [{"role": "user", "content": "写一篇结构健康监测综述论文"}],
        )

        resp = client.post(f"/api/chat/sessions/{sid}/brief", json={})
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["used_llm"] is False
        assert data["workflow_id"] == "paper"

    def test_unknown_session_404(self, tmp_path):
        client = TestClient(_make_app(tmp_path))
        assert client.post(
            "/api/chat/sessions/20990101_000000_missing_a1b2/brief", json={},
        ).status_code == 404


class TestSessionDerivedTasksAndPromote:
    def test_lists_derived_tasks_artifacts_and_pending_jobs(self, tmp_path):
        app = _make_app(tmp_path)
        client = TestClient(app)
        sid = _create_session(client, "算图计划")
        store: PlatformStore = app.state.platform_store
        project = app.state.project

        out_dir = tmp_path / "writing_outputs" / "run_abc"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "chart.png").write_bytes(b"pngdata")
        (out_dir / ".ra").mkdir()
        (out_dir / ".ra" / "internal.json").write_text("{}", encoding="utf-8")

        store.create_task(
            task_id="t-1",
            project_id=project["id"],
            query="详细执行内容\n第二行",
            mode="workflow:data_analysis",
            output_dir=str(out_dir),
            metadata={"workflow_id": "data_analysis", "title": "图表生成落地"},
            source_session_id=sid,
        )
        store.create_steps("t-1", [{"id": "s1", "title": "绘图", "role": "data_analyst", "depends_on": []}])
        store.enqueue_job(
            project_id=project["id"],
            workflow_id="research_sprint",
            payload={"query": "排队任务", "title": "排队研究", "source_session_id": sid},
        )

        resp = client.get(f"/api/chat/sessions/{sid}/tasks")
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["tasks"]) == 1
        t = body["tasks"][0]
        assert t["id"] == "t-1"
        assert t["title"] == "图表生成落地"
        assert t["workflow_id"] == "data_analysis"
        assert t["output_dir_rel"] == "writing_outputs/run_abc"
        assert len(t["steps"]) == 1
        assert [a["name"] for a in t["artifacts"]] == ["chart.png"]

        assert len(body["jobs"]) == 1
        assert body["jobs"][0]["title"] == "排队研究"

    def test_promote_supports_title_and_skip_context(self, tmp_path):
        app = _make_app(tmp_path)
        client = TestClient(app)
        sid = _create_session(client, "话题")
        _write_history(
            tmp_path / ".ra" / "sessions" / sid,
            [{"role": "user", "content": "历史对话不应出现"}],
        )

        resp = client.post(
            f"/api/chat/sessions/{sid}/promote",
            json={
                "prompt": "只执行这段新目标",
                "workflow_id": "research_sprint",
                "title": "精准标题",
                "include_context": False,
            },
        )
        assert resp.status_code == 200
        store: PlatformStore = app.state.platform_store
        jobs = store.list_jobs(app.state.project["id"])
        assert jobs[0]["workflow_id"] == "research_sprint"
        assert jobs[0]["payload"]["title"] == "精准标题"
        assert jobs[0]["payload"]["query"] == "只执行这段新目标"

    def test_ws_generate_start_records_source_session_id_and_title(self, tmp_path, monkeypatch):
        async def fake_workflow(**kwargs):
            yield {"type": "progress", "stage": "planning", "message": "规划中"}
            yield {"type": "result", "status": "success", "metadata": {"title": "OK"}}

        monkeypatch.setattr(
            "research_assistant.web.ws.run_registered_workflow",
            fake_workflow,
        )

        app = _make_app(tmp_path)
        client = TestClient(app)
        sid = _create_session(client, "原会话")

        with client.websocket_connect("/ws/generate") as ws:
            ws.send_json({
                "action": "start",
                "query": "执行调研冲刺",
                "title": "调研冲刺落地",
                "multi_agent": True,
                "workflow_id": "research_sprint",
                "source_session_id": sid,
            })
            frames = []
            for _ in range(10):
                msg = ws.receive_json()
                frames.append(msg)
                if msg.get("type") == "done":
                    break
        connected = next(f for f in frames if f.get("type") == "connected")
        task_id = connected["task_id"]
        store: PlatformStore = app.state.platform_store
        task = store.get_task(task_id)
        assert task is not None
        assert task["source_session_id"] == sid
        assert task["metadata"]["title"] == "调研冲刺落地"

    def test_ws_generate_rejects_traversal_source_session_id(self, tmp_path):
        app = _make_app(tmp_path)
        client = TestClient(app)
        with client.websocket_connect("/ws/generate") as ws:
            ws.send_json({
                "action": "start",
                "query": "x",
                "source_session_id": "../escape",
            })
            err = ws.receive_json()
            assert err["type"] == "error"
            assert "source_session_id" in err["message"]


class TestIdeaSpecAndPipelineWiring:
    def test_idea_spec_to_prompt_block_formats_fields(self):
        from research_assistant.models import IdeaSpec

        spec = IdeaSpec(
            title="Composite Bridge SHM",
            goal="Evaluate acoustic emission features",
            outline_sections=["Introduction", "Methods"],
            approved_plan="1. Collect AE data\n2. Train classifier",
            target_venue="Mechanical Systems and Signal Processing",
            workflow_id="paper",
            data_files=["data/ae_runs.csv"],
            source_session_id="sess_123",
            prior_sources_index="sources/prior_chat/INDEX.md",
        )
        block = spec.to_prompt_block()
        assert "Composite Bridge SHM" in block
        assert "Evaluate acoustic emission features" in block
        assert "Mechanical Systems and Signal Processing" in block
        assert "- Introduction" in block
        assert "1. Collect AE data" in block
        assert "data/ae_runs.csv" in block
        assert "sources/prior_chat/INDEX.md" in block
        assert IdeaSpec(title="  ", goal="", workflow_id="").to_prompt_block() == ""

    @pytest.mark.asyncio
    async def test_generate_paper_wires_data_context_idea_spec_and_retrieval_into_pipeline(
        self, tmp_path, monkeypatch,
    ):
        import json

        import research_assistant.api as api_mod
        from research_assistant.agent import AgentResult
        from research_assistant.models import IdeaSpec
        from research_assistant.pipeline import runner as runner_mod

        data_dir = tmp_path / "data"
        data_dir.mkdir(parents=True)
        csv_file = data_dir / "metrics.csv"
        csv_file.write_text("x,y\n1,2\n", encoding="utf-8")

        monkeypatch.setattr(api_mod, "setup_claude_skills", lambda *a, **k: None)
        monkeypatch.setattr(api_mod, "get_api_key", lambda *a, **k: "sk-test")

        stage_prompts: dict[str, str] = {}
        plan_json = {
            "paper_title": "Test Paper",
            "paper_type": "research_paper",
            "venue": "ASCE",
            "sections": [
                {
                    "name": "intro",
                    "title": "Introduction",
                    "description": "Intro desc",
                    "estimated_words": 200,
                    "search_queries": ["shm"],
                },
            ],
            "figures": [
                {
                    "name": "fig1",
                    "description": "AE plot",
                    "type": "data",
                    "filename": "fig1.png",
                },
            ],
            "total_estimated_words": 200,
            "citation_target": 2,
        }

        async def fake_stage_agent(stage_name, prompt, system_prompt, **kwargs):
            stage_prompts[stage_name] = prompt
            if stage_name == "plan":
                return AgentResult(text_output=json.dumps(plan_json), stop_reason="completed")
            if stage_name.startswith("research_"):
                # Return failure after capturing prompt so we don't need full assembly/gates.
                return AgentResult(success=False, error="stop-after-capture")
            if stage_name.startswith("figure_"):
                return AgentResult(success=False, error="stop-after-capture")
            return AgentResult(stop_reason="completed")

        monkeypatch.setattr(runner_mod, "_run_stage_agent", fake_stage_agent)

        spec = IdeaSpec(
            title="SHM Idea",
            goal="Analyze metrics.csv",
            target_venue="ASCE",
            data_files=[str(csv_file)],
        )
        out_dir = tmp_path / "writing_outputs" / "idea_run"
        updates = [
            u
            async for u in api_mod.generate_paper(
                query="Write paper on SHM",
                output_dir=str(out_dir),
                model="test-model",
                data_files=[str(csv_file)],
                cwd=str(tmp_path),
                multi_agent=True,
                use_pipeline=True,
                retrieval_block="## Prior Retrieval\nKey note from library",
                idea_spec=spec,
            )
        ]
        assert updates
        for stage in ("plan", "research_intro", "figure_fig1"):
            prompt = stage_prompts[stage]
            assert "SHM Idea" in prompt, f"{stage} missing idea_spec"
            assert "Key note from library" in prompt, f"{stage} missing retrieval_block"
            assert "metrics.csv" in prompt, f"{stage} missing data_context"


class TestDualModeHandoffAndColdArchive:
    def test_brief_inherits_structured_plan_from_file_and_supports_mode_switch(self, tmp_path):
        app = _make_app(tmp_path)
        client = TestClient(app)
        sid = _create_session(client, "数值试验计划")
        _write_history(
            tmp_path / ".ra" / "sessions" / sid,
            [
                {"role": "user", "content": "请帮我制定一个桥梁非线性分析计划"},
                {"role": "assistant", "content": "好的，先了解基本需求。"},
            ],
        )
        plan_dir = tmp_path / ".ra" / "outputs" / sid / "sources"
        plan_dir.mkdir(parents=True, exist_ok=True)
        long_plan = (
            "# 桥梁非线性地震响应分析计划\n\n"
            "1. 第一阶段：数据清洗与传感器标定（采样率 200Hz，剔除异常漂移）。\n"
            "2. 第二阶段：建立 OpenSees 三维纤维梁柱有限元模型，验证基频误差 < 3%。\n"
            "3. 第三阶段：输入 15 条地震动记录进行 IDA 增量动力分析并绘制易损性曲线。\n"
            + ("补充参数说明：阻尼比取 0.05，积分步长 0.005s，输出 PNG 与 CSV。\n" * 10)
        )
        (plan_dir / "chat_plan.md").write_text(long_plan, encoding="utf-8")

        resp_plan = client.post(f"/api/chat/sessions/{sid}/brief", json={})
        assert resp_plan.status_code == 200
        d1 = resp_plan.json()
        assert d1["handoff_mode"] == "plan"
        assert d1["plan_detected"] is True
        assert d1["plan_source"] == "file"
        assert d1["plan_file"] == "sources/chat_plan.md"
        assert "阻尼比取 0.05" in d1["goal"]
        assert len(d1["goal"]) > 500

        resp_sum = client.post(f"/api/chat/sessions/{sid}/brief", json={"mode": "summary"})
        assert resp_sum.status_code == 200
        d2 = resp_sum.json()
        assert d2["handoff_mode"] == "summary"
        assert d2["plan_detected"] is True

    def test_brief_summary_does_not_truncate_500_char_turns_and_compresses_over_16k(
        self, tmp_path, monkeypatch,
    ):
        monkeypatch.setenv("LLM_API_KEY", "sk-mock")
        captured_calls: list[dict] = []

        class RecordingClient:
            async def chat(self, messages, **kwargs):
                captured_calls.append({"system": kwargs.get("system", ""), "content": messages[0]["content"]})
                if "压缩" in kwargs.get("system", ""):
                    return LLMResponse(content="- 早期约束：必须使用 Python + Matplotlib，严禁使用 R 语言。")
                return LLMResponse(
                    content='{"title":"综合分析落地","goal":"## 目标与交付物\\n完成分析","workflow_id":"data_analysis","reason":"数据分析"}'
                )

            async def close(self):
                return None

        monkeypatch.setattr(
            "research_assistant.llm.factory.create_llm_client",
            lambda **kw: RecordingClient(),
        )

        app = _make_app(tmp_path)
        client = TestClient(app)
        sid = _create_session(client, "长对话测试")
        early_msgs = [
            {"role": "user", "content": f"第{i}轮讨论：" + ("背景细节" * 750)}
            for i in range(1, 7)
        ]
        tail_long = "第7轮核心结论：" + ("前面铺垫" * 160) + "TAIL_MARKER_BEYOND_500"
        _write_history(
            tmp_path / ".ra" / "sessions" / sid,
            [*early_msgs, {"role": "assistant", "content": tail_long}, {"role": "user", "content": "补充一句"}, {"role": "assistant", "content": "好的"}],
        )

        resp = client.post(f"/api/chat/sessions/{sid}/brief", json={"mode": "summary"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["used_llm"] is True
        assert data["handoff_mode"] == "summary"
        assert len(captured_calls) == 2
        assert "早期对话压缩摘要" in captured_calls[1]["content"]
        assert "TAIL_MARKER_BEYOND_500" in captured_calls[1]["content"]

    def test_stage_prior_chat_sources_exports_transcript_artifacts_and_locked_plan(self, tmp_path):
        from research_assistant.pipeline.context_staging import stage_prior_chat_sources

        app = _make_app(tmp_path)
        client = TestClient(app)
        sid = _create_session(client, "完整冷档案")
        long_turn = "A" * 1200 + "_END_TOKEN"
        _write_history(
            tmp_path / ".ra" / "sessions" / sid,
            [
                {"role": "user", "content": "请分析数据"},
                {"role": "assistant", "content": long_turn},
            ],
        )
        sess_out = tmp_path / ".ra" / "outputs" / sid
        sess_out.mkdir(parents=True, exist_ok=True)
        (sess_out / "analysis.py").write_text("print('ok')\n", encoding="utf-8")

        out_dir = tmp_path / "writing_outputs" / "task_run_1"
        block = stage_prior_chat_sources(
            tmp_path,
            out_dir,
            sid,
            include_context=True,
            handoff_mode="plan",
            locked_plan="1. Step one\n2. Step two",
        )
        assert "LOCKED PLAN CONTRACT" in block
        assert "LOCKED_PLAN.md" in block
        assert (out_dir / "sources" / "prior_chat" / "LOCKED_PLAN.md").is_file()
        transcript = (out_dir / "sources" / "prior_chat" / "chat_transcript.md").read_text(encoding="utf-8")
        assert "_END_TOKEN" in transcript
        assert (out_dir / "sources" / "prior_chat" / "artifacts" / "analysis.py").is_file()

        out_dir_no_ctx = tmp_path / "writing_outputs" / "task_run_2"
        stage_prior_chat_sources(
            tmp_path,
            out_dir_no_ctx,
            sid,
            include_context=False,
            handoff_mode="summary",
        )
        assert not (out_dir_no_ctx / "sources" / "prior_chat" / "chat_transcript.md").exists()

    def test_promote_keeps_query_pure_and_ws_wires_locked_plan(self, tmp_path, monkeypatch):
        app = _make_app(tmp_path)
        client = TestClient(app)
        sid = _create_session(client, "纯净传参")
        _write_history(
            tmp_path / ".ra" / "sessions" / sid,
            [{"role": "user", "content": "旧对话闲聊不应污染query"}],
        )

        resp = client.post(
            f"/api/chat/sessions/{sid}/promote",
            json={
                "prompt": "严格执行这三步",
                "workflow_id": "research_sprint",
                "include_context": True,
                "handoff_mode": "plan",
            },
        )
        assert resp.status_code == 200
        store: PlatformStore = app.state.platform_store
        job = store.list_jobs(app.state.project["id"])[0]
        assert job["payload"]["query"] == "严格执行这三步"
        assert job["payload"]["handoff_mode"] == "plan"
        assert job["payload"]["include_context"] is True

        captured: dict = {}

        async def fake_workflow(**kwargs):
            captured.update(kwargs)
            yield {"type": "result", "status": "success"}

        monkeypatch.setattr("research_assistant.web.ws.run_registered_workflow", fake_workflow)
        with client.websocket_connect("/ws/generate") as ws:
            ws.send_json({
                "action": "start",
                "query": "1. 第一步\n2. 第二步",
                "title": "锁定计划测试",
                "multi_agent": True,
                "workflow_id": "research_sprint",
                "source_session_id": sid,
                "include_context": True,
                "handoff_mode": "plan",
            })
            for _ in range(10):
                if ws.receive_json().get("type") == "done":
                    break
        assert "LOCKED PLAN CONTRACT" in captured["retrieval_block"]
        assert "LOCKED_PLAN.md" in captured["retrieval_block"]


