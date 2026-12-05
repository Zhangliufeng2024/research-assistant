"""Phase 2 tests: /skill & /role context injection, dynamic idea workflow, data_analysis context, coordinator budget."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import research_assistant.web.chat as chat_mod  # noqa: E402
from research_assistant.agent import AgentResult  # noqa: E402
from research_assistant.llm.base import LLMResponse  # noqa: E402
from research_assistant.web.chat import router  # noqa: E402
from research_assistant.web.chat_protocol import (  # noqa: E402
    ALLOWED_IDEA_WORKFLOWS,
    parse_brief_json,
)
from research_assistant.workflows import get_workflow_registry  # noqa: E402


def _make_app(tmp_path: Path) -> FastAPI:
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.include_router(router)
    app.state.cwd = tmp_path
    app.state.model = "test-model"
    app.state.output_folder = tmp_path / "writing_outputs"
    app.state.active_tasks = {}
    return app


class _FakeLLMClient:
    model = "fake-model"

    async def chat(self, messages, **kwargs) -> LLMResponse:
        return LLMResponse(content="ok")

    async def close(self) -> None:
        return None


def _install_fakes(monkeypatch) -> dict:
    captured: dict = {}

    def fake_run_agent(**kwargs):
        captured.update(kwargs)

        async def behavior(kw):
            await kw["on_text"]("ok")
            return AgentResult(text_output="ok", turns=1, stop_reason="completed")

        return behavior(kwargs)

    monkeypatch.setattr(chat_mod, "run_agent", fake_run_agent)
    monkeypatch.setattr(chat_mod, "build_llm_client", lambda model=None: _FakeLLMClient())
    return captured


def _collect_until(ws, stop_types: tuple[str, ...], cap: int = 100) -> list[dict]:
    frames: list[dict] = []
    for _ in range(cap):
        msg = ws.receive_json()
        frames.append(msg)
        if msg.get("type") in stop_types:
            break
    return frames


class TestSlashSkillAndRoleInjection:
    def test_workspace_skill_markdown_injected_and_truncated_at_8000_chars(self, tmp_path, monkeypatch):
        skill_dir = tmp_path / ".claude" / "skills" / "custom-exp"
        skill_dir.mkdir(parents=True)
        head = "CUSTOM_SKILL_HEADER\n" + ("A" * 7990)
        tail = "TAIL_SHOULD_BE_TRUNCATED"
        (skill_dir / "SKILL.md").write_text(head + tail, encoding="utf-8")

        app = _make_app(tmp_path)
        captured = _install_fakes(monkeypatch)
        with TestClient(app) as client:
            sid = client.post("/api/chat/sessions", json={"title": "skill-ws-test"}).json()["id"]
            with client.websocket_connect(f"/ws/chat?session={sid}") as ws:
                ws.receive_json()
                ws.send_json({"action": "command", "text": "/skill custom-exp"})
                cmd = _collect_until(ws, ("command",))[-1]
                assert cmd["command"] == "skill"
                ws.send_json({"action": "user", "text": "执行"})
                _collect_until(ws, ("result",))

        sys_prompt = captured["system_prompt"]
        assert "技能注入：custom-exp" in sys_prompt
        assert "CUSTOM_SKILL_HEADER" in sys_prompt
        assert tail not in sys_prompt

    def test_package_skill_fallback_injected_when_workspace_lacks_skill(self, tmp_path, monkeypatch):
        app = _make_app(tmp_path)
        captured = _install_fakes(monkeypatch)
        with TestClient(app) as client:
            sid = client.post("/api/chat/sessions", json={"title": "skill-pkg-test"}).json()["id"]
            with client.websocket_connect(f"/ws/chat?session={sid}") as ws:
                ws.receive_json()
                ws.send_json({"action": "command", "text": "/skill scientific-writing"})
                _collect_until(ws, ("command",))
                ws.send_json({"action": "user", "text": "写摘要"})
                _collect_until(ws, ("result",))

        sys_prompt = captured["system_prompt"]
        assert "技能注入：scientific-writing" in sys_prompt
        assert "已加载" in sys_prompt
        assert "未找到对应技能文件" not in sys_prompt

    def test_missing_skill_injects_clear_fallback_note(self, tmp_path, monkeypatch):
        app = _make_app(tmp_path)
        captured = _install_fakes(monkeypatch)
        with TestClient(app) as client:
            sid = client.post("/api/chat/sessions", json={"title": "skill-missing-test"}).json()["id"]
            with client.websocket_connect(f"/ws/chat?session={sid}") as ws:
                ws.receive_json()
                ws.send_json({"action": "command", "text": "/skill nonexistent-skill-999"})
                _collect_until(ws, ("command",))
                ws.send_json({"action": "user", "text": "继续"})
                _collect_until(ws, ("result",))

        sys_prompt = captured["system_prompt"]
        assert "技能注入：nonexistent-skill-999" in sys_prompt
        assert "SKILL.md" in sys_prompt
        assert "未找到" in sys_prompt

    @pytest.mark.parametrize("bad_name", ["../secret", "a/b", r"a\b", ".."])
    def test_skill_rejects_traversal_names(self, tmp_path, monkeypatch, bad_name):
        app = _make_app(tmp_path)
        _install_fakes(monkeypatch)
        with TestClient(app) as client:
            sid = client.post("/api/chat/sessions", json={"title": f"skill-bad-{abs(hash(bad_name))}"}).json()["id"]
            with client.websocket_connect(f"/ws/chat?session={sid}") as ws:
                ws.receive_json()
                ws.send_json({"action": "command", "text": f"/skill {bad_name}"})
                err = _collect_until(ws, ("error",))[-1]
        assert err["type"] == "error"
        assert "无效技能" in err["message"]
        assert chat_mod._SESSIONS[sid].get("pending_context", []) == []

    def test_role_injects_registered_title_and_system_prompt_or_fallback(self, tmp_path, monkeypatch):
        app = _make_app(tmp_path)
        captured = _install_fakes(monkeypatch)
        planner_role = get_workflow_registry().get_role("planner")
        with TestClient(app) as client:
            sid = client.post("/api/chat/sessions", json={"title": "role-test"}).json()["id"]
            with client.websocket_connect(f"/ws/chat?session={sid}") as ws:
                ws.receive_json()
                ws.send_json({"action": "command", "text": "/role planner"})
                _collect_until(ws, ("command",))
                ws.send_json({"action": "command", "text": "/role unknown_role_abc"})
                _collect_until(ws, ("command",))
                ws.send_json({"action": "user", "text": "开始规划"})
                _collect_until(ws, ("result",))

        sys_prompt = captured["system_prompt"]
        assert f"角色设定：planner（{planner_role.title}）" in sys_prompt
        assert planner_role.system_prompt in sys_prompt
        assert "角色设定：unknown_role_abc" in sys_prompt
        assert "未在工作流角色注册表中找到该角色" in sys_prompt


class TestIdeaDynamicAndWorkflowRunner:
    def test_dynamic_allowed_in_idea_workflows(self):
        assert "dynamic" in ALLOWED_IDEA_WORKFLOWS
        parsed = parse_brief_json(
            json.dumps({
                "title": "跨学科多任务协同",
                "goal": "使用动态编排并行检索文献并同步分析实验数据",
                "workflow_id": "dynamic",
                "reason": "需要运行时动态编排",
            }),
        )
        assert parsed is not None
        assert parsed["workflow_id"] == "dynamic"

    def test_coordinator_role_budget_defaults_raised(self):
        coordinator = get_workflow_registry().get_role("coordinator")
        assert coordinator.max_total_tokens == 240_000
        assert coordinator.max_turns == 80

    def test_data_analysis_workflow_receives_data_context_at_analysis_run(self, tmp_path, monkeypatch):
        import research_assistant.workflows.runner as runner

        class FakeClient:
            async def close(self):
                return None

        prompts_by_step: dict[str, str] = {}

        async def fake_run_agent(**kwargs):
            step_id = kwargs["config"].agent_id
            prompts_by_step[step_id] = kwargs["prompt"]
            return AgentResult(text_output="step-done", success=True)

        monkeypatch.setattr(runner, "create_llm_client", lambda **kwargs: FakeClient())
        monkeypatch.setattr(runner, "run_agent", fake_run_agent)

        data_file = tmp_path / "measurements.csv"
        data_file.write_text("x,y\n1,2\n", encoding="utf-8")

        workflow = get_workflow_registry().get_workflow("data_analysis")

        async def collect():
            return [
                frame
                async for frame in runner.run_registered_workflow(
                    workflow,
                    "分析测量数据",
                    "test-model",
                    tmp_path,
                    tmp_path / "out",
                    data_files=[str(data_file)],
                    retrieval_block="# 检索片段\n- sensor calibration note",
                )
            ]

        frames = asyncio.run(collect())
        assert frames[-1]["status"] == "success"

        plan_prompt = prompts_by_step["analysis_plan"]
        run_prompt = prompts_by_step["analysis_run"]
        interp_prompt = prompts_by_step["interpretation"]

        assert "measurements.csv" in plan_prompt
        assert "measurements.csv" in run_prompt
        assert "sensor calibration note" in run_prompt
        assert "measurements.csv" not in interp_prompt
