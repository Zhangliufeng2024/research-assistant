"""Wave 2 tests: dual-system profile skill filtering, prompt injection, and Idea brief routing."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from research_assistant.llm.base import LLMResponse  # noqa: E402
from research_assistant.profiles import get_profile, save_workspace_profile  # noqa: E402
from research_assistant.prompts import (  # noqa: E402
    compose_role_system_prompt,
    discover_skills,
    render_available_skills_block,
)
from research_assistant.runtime import BackgroundTaskHub, PlatformStore  # noqa: E402
from research_assistant.web import chat_protocol  # noqa: E402
from research_assistant.web.chat import router as chat_router  # noqa: E402
from research_assistant.web.chat_state import _write_history  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clean_profile_and_llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RA_DEFAULT_PROFILE", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.setattr(sys, "frozen", False, raising=False)


def _make_chat_app(tmp_path: Path) -> FastAPI:
    app = FastAPI()
    app.include_router(chat_router, prefix="/api")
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


def _create_session(client: TestClient, title: str) -> str:
    resp = client.post("/api/chat/sessions", json={"title": title})
    assert resp.status_code == 200
    return resp.json()["id"]


class TestSkillDiscoveryFiltering:
    def test_discover_skills_filters_excluded_skills_by_profile(self, tmp_path: Path) -> None:
        sci = get_profile("sci_en")
        cn = get_profile("cn_eng")
        assert sci is not None and cn is not None

        all_none = discover_skills(REPO_ROOT, profile=None)
        all_cn = discover_skills(REPO_ROOT, profile=cn)
        filtered_sci = discover_skills(REPO_ROOT, profile=sci)

        assert len(all_none) == 13
        assert len(all_cn) == 13
        assert "research-grants" in {e.name for e in all_none}
        assert "research-grants" in {e.name for e in all_cn}

        assert len(filtered_sci) == 12
        assert "research-grants" not in {e.name for e in filtered_sci}
        assert all(Path(e.rel_path).parent.name != "research-grants" for e in filtered_sci)

        # Disk-backed profile on work_dir is also respected when profile=None
        save_workspace_profile(tmp_path, "sci_en")
        disk_sci = discover_skills(tmp_path)
        assert len(disk_sci) == 12
        assert "research-grants" not in {e.name for e in disk_sci}

        block_sci = render_available_skills_block(tmp_path)
        assert "research-grants" not in block_sci
        block_cn = render_available_skills_block(REPO_ROOT, profile=cn)
        assert "research-grants" in block_cn
        block_none = render_available_skills_block(REPO_ROOT, profile=None)
        assert "research-grants" in block_none


class TestPromptProfileInjection:
    def test_compose_role_system_prompt_injects_and_dedupes_profile(self, tmp_path: Path) -> None:
        base_role = "<role_identity>\nResearcher\n</role_identity>"

        # None -> no <workspace_profile> block
        plain = compose_role_system_prompt(base_role, work_dir=tmp_path)
        assert "<workspace_profile" not in plain
        assert "research-grants" in plain

        # sci_en -> injects <workspace_profile id="sci_en"> & hides research-grants
        save_workspace_profile(tmp_path, "sci_en")
        sci_prompt = compose_role_system_prompt(base_role, work_dir=tmp_path)
        assert '<workspace_profile id="sci_en">' in sci_prompt
        assert "</workspace_profile>" in sci_prompt
        assert "research-grants" not in sci_prompt

        # cn_eng -> injects <workspace_profile id="cn_eng"> & keeps research-grants
        save_workspace_profile(tmp_path, "cn_eng")
        cn_prompt = compose_role_system_prompt(base_role, work_dir=tmp_path)
        assert '<workspace_profile id="cn_eng">' in cn_prompt
        assert "research-grants" in cn_prompt

        # Pre-tagged role_prompt is not duplicated
        pre_tagged = f'{base_role}\n\n<workspace_profile id="cn_eng">\ncustom\n</workspace_profile>'
        deduped = compose_role_system_prompt(pre_tagged, work_dir=tmp_path)
        assert deduped.count("<workspace_profile") == 1

    def test_chat_system_instructions_injects_profile_and_filters_skills(
        self, tmp_path: Path
    ) -> None:
        out_dir = tmp_path / "outputs" / "s1"

        plain = chat_protocol._chat_system_instructions(tmp_path, out_dir)
        assert "<workspace_profile" not in plain
        assert "research-grants" in plain

        save_workspace_profile(tmp_path, "sci_en")
        sci_text = chat_protocol._chat_system_instructions(tmp_path, out_dir)
        assert '<workspace_profile id="sci_en">' in sci_text
        assert "research-grants" not in sci_text

        save_workspace_profile(tmp_path, "cn_eng")
        cn_text = chat_protocol._chat_system_instructions(tmp_path, out_dir)
        assert '<workspace_profile id="cn_eng">' in cn_text
        assert "research-grants" in cn_text


class TestIdeaBriefProfileRouting:
    def test_idea_brief_system_prompt_varies_by_profile(self) -> None:
        sci = get_profile("sci_en")
        cn = get_profile("cn_eng")

        sci_prompt = chat_protocol.idea_brief_system_prompt(profile=sci)
        assert "quick_zh_paper" not in sci_prompt
        for wf in ("paper", "research_sprint", "data_analysis", "rebuttal", "single"):
            assert wf in sci_prompt

        cn_prompt = chat_protocol.idea_brief_system_prompt(profile=cn)
        default_prompt = chat_protocol.idea_brief_system_prompt()
        assert "quick_zh_paper" in cn_prompt
        assert "quick_zh_paper" in default_prompt

        sci_sup = chat_protocol.idea_plan_supplement_system_prompt(profile=sci)
        assert "quick_zh_paper" not in sci_sup
        assert "quick_zh_paper" in chat_protocol.idea_plan_supplement_system_prompt(profile=cn)

    def test_suggest_workflow_and_fallback_brief_by_profile(self) -> None:
        sci = get_profile("sci_en")
        cn = get_profile("cn_eng")
        eng_text = "根据工程概况与施工方案，结合现行规范撰写一篇中文职称论文"

        wf_sci, _ = chat_protocol.suggest_workflow_from_text(eng_text, profile=sci)
        wf_cn, _ = chat_protocol.suggest_workflow_from_text(eng_text, profile=cn)
        wf_none, _ = chat_protocol.suggest_workflow_from_text(eng_text, profile=None)

        assert wf_sci == "paper"
        assert wf_cn == "quick_zh_paper"
        assert wf_none == "quick_zh_paper"

        msgs = [{"role": "user", "content": eng_text}]
        brief_sci = chat_protocol.fallback_idea_brief("工程职称论文", msgs, profile=sci)
        brief_cn = chat_protocol.fallback_idea_brief("工程职称论文", msgs, profile=cn)
        brief_none = chat_protocol.fallback_idea_brief("工程职称论文", msgs, profile=None)

        assert brief_sci["workflow_id"] == "paper"
        assert brief_cn["workflow_id"] == "quick_zh_paper"
        assert brief_none["workflow_id"] == "quick_zh_paper"


class TestBriefEndpointProfileGuards:
    def test_brief_endpoint_offline_respects_profile(self, tmp_path: Path) -> None:
        app = _make_chat_app(tmp_path)
        client = TestClient(app)
        sid = _create_session(client, "桥梁施工职称论文")
        _write_history(
            tmp_path / ".ra" / "sessions" / sid,
            [{"role": "user", "content": "请基于施工方案和检测数据撰写一篇工程职称论文"}],
        )

        save_workspace_profile(tmp_path, "sci_en")
        resp_sci = client.post(f"/api/chat/sessions/{sid}/brief", json={})
        assert resp_sci.status_code == 200
        assert resp_sci.json()["used_llm"] is False
        assert resp_sci.json()["workflow_id"] == "paper"

        save_workspace_profile(tmp_path, "cn_eng")
        resp_cn = client.post(f"/api/chat/sessions/{sid}/brief", json={})
        assert resp_cn.status_code == 200
        assert resp_cn.json()["used_llm"] is False
        assert resp_cn.json()["workflow_id"] == "quick_zh_paper"

    def test_brief_endpoint_clamps_disallowed_llm_workflow_under_sci_en(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("LLM_API_KEY", "sk-mock")
        seen_systems: list[str] = []

        class FakeClient:
            async def chat(self, messages, **kwargs):
                seen_systems.append(str(kwargs.get("system") or ""))
                return LLMResponse(
                    content=json.dumps({
                        "title": "施工技术论文",
                        "goal": "## 目标与交付物\n撰写完整论文",
                        "workflow_id": "quick_zh_paper",
                        "reason": "中文工程快写",
                    })
                )

            async def close(self):
                return None

        monkeypatch.setattr(
            "research_assistant.llm.factory.create_llm_client",
            lambda **kw: FakeClient(),
        )

        app = _make_chat_app(tmp_path)
        client = TestClient(app)
        sid = _create_session(client, "施工技术研究")
        _write_history(
            tmp_path / ".ra" / "sessions" / sid,
            [{"role": "user", "content": "基于施工方案撰写工程论文"}],
        )

        # sci_en -> prompt omits quick_zh_paper & disallowed LLM output falls back to paper
        save_workspace_profile(tmp_path, "sci_en")
        resp_sci = client.post(f"/api/chat/sessions/{sid}/brief", json={})
        assert resp_sci.status_code == 200
        data_sci = resp_sci.json()
        assert data_sci["used_llm"] is True
        assert data_sci["workflow_id"] == "paper"
        assert "quick_zh_paper" not in seen_systems[-1]

        # cn_eng -> prompt includes quick_zh_paper & preserves quick_zh_paper
        save_workspace_profile(tmp_path, "cn_eng")
        resp_cn = client.post(f"/api/chat/sessions/{sid}/brief", json={})
        assert resp_cn.status_code == 200
        data_cn = resp_cn.json()
        assert data_cn["used_llm"] is True
        assert data_cn["workflow_id"] == "quick_zh_paper"
        assert "quick_zh_paper" in seen_systems[-1]
