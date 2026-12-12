"""Phase 1 real HTTP contract smoke tests (with real create_app() & X-RA-Token enforced).

Every test runs against ``create_app()`` with its real lifespan, ``OriginGuardMiddleware``,
and generated ``app.state.api_token`` (NEVER bypassed). Unauthenticated requests must be
rejected with HTTP 401; authenticated requests must satisfy the locked P1 contracts.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from research_assistant.kernel.budget import BudgetExceededError, BudgetGuard, BudgetLimits
from research_assistant.llm.base import LLMResponse, TokenUsage
from research_assistant.runtime.task_hub import TaskHandle
from research_assistant.web.app import create_app


@pytest.fixture()
def authed_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, dict[str, str], Path]]:
    """Boot the real FastAPI app inside an isolated workspace with API token enabled."""
    monkeypatch.delenv("RA_DISABLE_API_TOKEN", raising=False)
    monkeypatch.delenv("RA_EXTRA_ORIGINS", raising=False)
    monkeypatch.chdir(tmp_path)
    app = create_app()
    with TestClient(app) as client:
        token = str(getattr(app.state, "api_token", "") or "")
        assert token, "lifespan must generate a non-empty local API token"
        yield client, {"X-RA-Token": token}, tmp_path


class TestP1RealHttpContracts:
    def test_project_instructions_put_contract_and_auth(self, authed_client) -> None:
        client, headers, _ = authed_client

        # Unauthenticated -> 401
        assert client.get("/api/project/instructions").status_code == 401
        assert (
            client.put("/api/project/instructions", json={"instructions": "unauthed"}).status_code
            == 401
        )

        # Wrong method (legacy POST) -> 405 when authenticated
        assert (
            client.post(
                "/api/project/instructions",
                headers=headers,
                json={"instructions": "wrong-method"},
            ).status_code
            == 405
        )

        # PUT + GET round-trip with token -> 200
        put_resp = client.put(
            "/api/project/instructions",
            headers=headers,
            json={"instructions": "所有实验结果必须附带 95% 置信区间"},
        )
        assert put_resp.status_code == 200, put_resp.text
        assert put_resp.json()["ok"] is True
        assert "95% 置信区间" in put_resp.json()["instructions"]

        get_resp = client.get("/api/project/instructions", headers=headers)
        assert get_resp.status_code == 200
        assert get_resp.json()["instructions"] == "所有实验结果必须附带 95% 置信区间"

    def test_workspace_file_auth_and_sensitive_block(self, authed_client) -> None:
        client, headers, root = authed_client
        fig = root / "figures" / "chart.png"
        fig.parent.mkdir(parents=True, exist_ok=True)
        fig.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        (root / ".env").write_text("LLM_API_KEY=sk-secret\n", encoding="utf-8")

        assert client.get("/api/workspace/file", params={"path": "figures/chart.png"}).status_code == 401

        ok = client.get(
            "/api/workspace/file",
            params={"path": "figures/chart.png"},
            headers=headers,
        )
        assert ok.status_code == 200
        assert ok.content.startswith(b"\x89PNG")

        blocked = client.get("/api/workspace/file", params={"path": ".env"}, headers=headers)
        assert blocked.status_code == 403

    def test_source_file_auth_and_svg_html_forced_attachment(self, authed_client) -> None:
        client, headers, root = authed_client
        store = client.app.state.source_store
        uploads = root / "sources" / "uploads"
        uploads.mkdir(parents=True, exist_ok=True)

        svg = uploads / "diagram.svg"
        svg.write_text('<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', encoding="utf-8")
        svg_rec = store.ingest_file(svg, name="diagram.svg", file_rel_path="sources/uploads/diagram.svg")

        html = uploads / "report.htm"
        html.write_text("<html><body><script>alert(1)</script></body></html>", encoding="utf-8")
        html_rec = store.ingest_file(html, name="report.htm", file_rel_path="sources/uploads/report.htm")

        # Unauthenticated -> 401
        assert client.get(f"/api/sources/{svg_rec['id']}/file").status_code == 401
        assert client.get(f"/api/sources/{html_rec['id']}/file").status_code == 401

        # Authenticated -> 200 but strictly forced attachment + nosniff
        r_svg = client.get(f"/api/sources/{svg_rec['id']}/file", headers=headers)
        assert r_svg.status_code == 200
        assert r_svg.headers["content-disposition"].lower().startswith("attachment")
        assert r_svg.headers.get("x-content-type-options") == "nosniff"

        r_html = client.get(f"/api/sources/{html_rec['id']}/file", headers=headers)
        assert r_html.status_code == 200
        assert r_html.headers["content-disposition"].lower().startswith("attachment")
        assert r_html.headers.get("x-content-type-options") == "nosniff"

    def test_library_bib_and_ris_exports_require_auth(self, authed_client) -> None:
        client, headers, root = authed_client
        bib_path = root / "references" / "project_library.bib"
        bib_path.parent.mkdir(parents=True, exist_ok=True)
        bib_path.write_text(
            "@article{curie2024solid,\n"
            "  author = {Curie, Marie},\n"
            "  title = {Solid Electrolyte Review},\n"
            "  journal = {Nature},\n"
            "  year = {2024},\n"
            "  doi = {10.1038/s41586-024-00001-1}\n"
            "}\n",
            encoding="utf-8",
        )

        # Unauthenticated -> 401
        assert client.get("/api/sources/library.bib").status_code == 401
        assert client.get("/api/sources/library.ris").status_code == 401

        # Authenticated -> 200 with attachment headers and content
        bib_resp = client.get("/api/sources/library.bib", headers=headers)
        assert bib_resp.status_code == 200
        assert "Solid Electrolyte Review" in bib_resp.text
        assert bib_resp.headers["content-disposition"].lower().startswith("attachment")

        ris_resp = client.get("/api/sources/library.ris", headers=headers)
        assert ris_resp.status_code == 200
        assert "TY  - JOUR" in ris_resp.text
        assert "10.1038/s41586-024-00001-1" in ris_resp.text

    def test_unified_search_auth_and_results(self, authed_client) -> None:
        client, headers, root = authed_client
        session_dir = root / ".ra" / "sessions" / "sess-perovskite"
        session_dir.mkdir(parents=True, exist_ok=True)
        (session_dir / "run.json").write_text(
            json.dumps({"query": "Perovskite Stability Benchmark", "updated_at": 1700000000}),
            encoding="utf-8",
        )

        assert client.get("/api/search", params={"q": "Perovskite", "scope": "all"}).status_code == 401

        resp = client.get(
            "/api/search",
            params={"q": "Perovskite", "scope": "all"},
            headers=headers,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert {"sessions", "tasks", "artifacts"} <= set(body)
        assert any(item["id"] == "sess-perovskite" for item in body["sessions"])

    def test_delete_paper_active_task_mutex_409(self, authed_client) -> None:
        client, headers, _ = authed_client
        out_dir = Path(client.app.state.output_folder)
        paper_dir = out_dir / "20260601_120000_active_study"
        paper_dir.mkdir(parents=True, exist_ok=True)
        (paper_dir / "draft.md").write_text("# Draft\n", encoding="utf-8")

        hub = client.app.state.task_hub
        project_id = client.app.state.project["id"]
        handle = TaskHandle(
            task_id="active-task-1",
            query="active study",
            project_id=project_id,
            output_dir=str(paper_dir),
            status="running",
        )
        hub.handles["active-task-1"] = handle

        # Unauthenticated -> 401
        assert client.delete("/api/papers/20260601_120000_active_study").status_code == 401

        # Authenticated while task running -> 409 Conflict, directory preserved
        r_conflict = client.delete(
            "/api/papers/20260601_120000_active_study",
            headers=headers,
        )
        assert r_conflict.status_code == 409
        assert paper_dir.exists()

        # Once task finishes -> 200 and directory removed
        handle.status = "complete"
        r_ok = client.delete(
            "/api/papers/20260601_120000_active_study",
            headers=headers,
        )
        assert r_ok.status_code == 200
        assert not paper_dir.exists()

    def test_settings_test_latency_ms_and_custom_model_prices_e2e(
        self,
        authed_client,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        client, headers, _ = authed_client

        class _FakeClient:
            async def chat(self, messages, **kwargs):
                return LLMResponse(content="正常")

            async def close(self):
                pass

        monkeypatch.setattr(
            "research_assistant.llm.factory.create_llm_client",
            lambda **kw: _FakeClient(),
        )

        # Unauthenticated -> 401
        assert (
            client.post(
                "/api/settings/test",
                json={"llm_api_key": "sk-test-1234567890", "llm_model": "cn-relay-pro"},
            ).status_code
            == 401
        )

        # Authenticated connection test returns integer latency_ms
        t_resp = client.post(
            "/api/settings/test",
            headers=headers,
            json={"llm_api_key": "sk-test-1234567890", "llm_model": "cn-relay-pro"},
        )
        assert t_resp.status_code == 200
        t_body = t_resp.json()
        assert t_body["ok"] is True
        assert isinstance(t_body["latency_ms"], int)
        assert t_body["latency_ms"] >= 0

        # Save custom_model_prices + RA_MAX_COST_USD via PUT /api/settings
        save_resp = client.put(
            "/api/settings",
            headers=headers,
            json={
                "llm_api_key": "sk-test-1234567890",
                "llm_base_url": "https://relay.example.com/v1",
                "llm_model": "cn-relay-pro",
                "llm_provider": "openai",
                "ra_max_cost_usd": 0.10,
                "custom_model_prices": {
                    "cn-relay-pro": {"input": 5.0, "output": 20.0},
                },
            },
        )
        assert save_resp.status_code == 200, save_resp.text

        get_resp = client.get("/api/settings", headers=headers)
        assert get_resp.status_code == 200
        assert get_resp.json()["custom_model_prices"] == {
            "cn-relay-pro": {"input": 5.0, "output": 20.0},
        }

        # Dynamic pricing immediately activates BudgetGuard cost cap
        guard = BudgetGuard(limits=BudgetLimits.from_env(), model="relay/cn-relay-pro")
        assert guard.cost_cap_enforceable is True
        guard.record(
            LLMResponse(
                content="done",
                usage=TokenUsage(input_tokens=10_000, output_tokens=5_000),
            )
        )
        # 10k * 5/1M + 5k * 20/1M = $0.05 + $0.10 = $0.15 > $0.10
        assert guard.state.cost_usd == pytest.approx(0.15)
        with pytest.raises(BudgetExceededError):
            guard.check()

    def test_origin_guard_tls_reverse_proxy_with_extra_origins(
        self,
        authed_client,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        client, headers, _ = authed_client

        # Without RA_EXTRA_ORIGINS, external HTTPS origin over HTTP backend is rejected (403)
        r_blocked = client.get(
            "/api/status",
            headers={
                **headers,
                "Origin": "https://research.example.com",
                "Host": "research.example.com",
            },
        )
        assert r_blocked.status_code == 403

        # Bare hostname in RA_EXTRA_ORIGINS allows TLS-terminated https(443) -> http(80)
        monkeypatch.setenv("RA_EXTRA_ORIGINS", "research.example.com")
        r_host_ok = client.get(
            "/api/status",
            headers={
                **headers,
                "Origin": "https://research.example.com",
                "Host": "research.example.com",
            },
        )
        assert r_host_ok.status_code == 200

        # Full explicit origin in RA_EXTRA_ORIGINS also allows TLS-terminated reverse proxy
        monkeypatch.setenv("RA_EXTRA_ORIGINS", "https://portal.lab.org")
        r_full_ok = client.get(
            "/api/status",
            headers={
                **headers,
                "Origin": "https://portal.lab.org",
                "Host": "127.0.0.1:8000",
            },
        )
        assert r_full_ok.status_code == 200

        # Non-whitelisted origin remains rejected (403)
        r_evil = client.get(
            "/api/status",
            headers={
                **headers,
                "Origin": "https://evil.example.com",
                "Host": "research.example.com",
            },
        )
        assert r_evil.status_code == 403

    def test_analysis_run_confirmation_gate_with_token(
        self,
        authed_client,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import research_assistant.web.routes as routes_mod

        client, headers, root = authed_client
        script = root / "analyze.py"
        script.write_text("print('contract-ok')\n", encoding="utf-8")

        async def _fake_run(*, script, cwd, env, timeout):
            return SimpleNamespace(returncode=0, stdout="contract-ok\n", stderr="")

        monkeypatch.setattr(routes_mod, "_run_reproduce_script", _fake_run)

        # Unauthenticated -> 401
        assert (
            client.post(
                "/api/analysis/runs/start",
                json={"script_path": "analyze.py", "confirm": True},
            ).status_code
            == 401
        )

        # Authenticated without confirmation -> 400
        r_no_confirm = client.post(
            "/api/analysis/runs/start",
            headers=headers,
            json={"script_path": "analyze.py"},
        )
        assert r_no_confirm.status_code == 400
        assert "确认" in r_no_confirm.json()["detail"]

        # Authenticated with confirm=True -> 200
        r_ok = client.post(
            "/api/analysis/runs/start",
            headers=headers,
            json={"script_path": "analyze.py", "confirm": True},
        )
        assert r_ok.status_code == 200, r_ok.text
        run_id = r_ok.json()["run"]["id"]

        # Rerun without confirm -> 400
        r_rerun_deny = client.post(
            f"/api/analysis/runs/{run_id}/rerun",
            headers=headers,
        )
        assert r_rerun_deny.status_code == 400

        # Rerun with X-RA-Confirmed: 1 -> 200
        r_rerun_ok = client.post(
            f"/api/analysis/runs/{run_id}/rerun",
            headers={**headers, "X-RA-Confirmed": "1"},
        )
        assert r_rerun_ok.status_code == 200, r_rerun_ok.text

    def test_dynamic_workflow_toggle_contracts(
        self,
        authed_client,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        from research_assistant.web.chat_protocol import (
            _chat_system_instructions,
            allowed_idea_workflows,
            idea_brief_system_prompt,
            parse_brief_json,
            parse_plan_supplement_json,
        )

        client, headers, root = authed_client
        monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.delenv("RA_ENABLE_DYNAMIC_WORKFLOW", raising=False)

        # 1. Default disabled: /api/workflows excludes dynamic
        wf_off = client.get("/api/workflows", headers=headers)
        assert wf_off.status_code == 200
        assert "dynamic" not in [w["id"] for w in wf_off.json()]

        # chat_protocol excludes dynamic
        assert "dynamic" not in allowed_idea_workflows()
        assert "dynamic" not in idea_brief_system_prompt()
        assert "run_workflow" not in _chat_system_instructions(root)
        parsed_off = parse_brief_json(json.dumps({
            "title": "t", "goal": "g", "workflow_id": "dynamic", "reason": "r",
        }))
        assert parsed_off is not None and parsed_off["workflow_id"] == "single"
        parsed_sup_off = parse_plan_supplement_json(json.dumps({
            "title": "t", "workflow_id": "dynamic", "reason": "r", "extra_constraints": "",
        }))
        assert parsed_sup_off is not None and parsed_sup_off["workflow_id"] == "single"

        # ws /ws/generate rejects workflow_id="dynamic" with clear message
        token = headers["X-RA-Token"]
        with client.websocket_connect(f"/ws/generate?token={token}") as ws:
            ws.send_json({"action": "start", "query": "起草论文", "workflow_id": "dynamic"})
            err = ws.receive_json()
            assert err["type"] == "error"
            assert "动态工作流未启用，请在设置中开启后再使用" in err["message"]

        # 2. Enable via PUT /api/settings
        save_resp = client.put(
            "/api/settings",
            headers=headers,
            json={"llm_api_key": "sk-contract-test-1234", "enable_dynamic_workflow": True},
        )
        assert save_resp.status_code == 200, save_resp.text
        assert client.get("/api/settings", headers=headers).json()["enable_dynamic_workflow"] is True

        wf_on = client.get("/api/workflows", headers=headers)
        assert wf_on.status_code == 200
        assert "dynamic" in [w["id"] for w in wf_on.json()]

        assert "dynamic" in allowed_idea_workflows()
        assert "dynamic" in idea_brief_system_prompt()
        assert "run_workflow" in _chat_system_instructions(root)
        parsed_on = parse_brief_json(json.dumps({
            "title": "t", "goal": "g", "workflow_id": "dynamic", "reason": "r",
        }))
        assert parsed_on is not None and parsed_on["workflow_id"] == "dynamic"

    def test_chat_ws_run_workflow_tool_injection_follows_toggle(
        self,
        authed_client,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import research_assistant.web.chat as chat_mod

        client, headers, _ = authed_client
        captured_has_tool: list[bool] = []
        orig_build = chat_mod._build_chat_tools

        async def _spy_build_chat_tools(*args, **kwargs):
            tools = await orig_build(*args, **kwargs)
            return tools

        monkeypatch.setattr(chat_mod, "_build_chat_tools", _spy_build_chat_tools)
        orig_chat_instructions = chat_mod._chat_system_instructions

        def _spy_instructions(*args, **kwargs):
            # By the time _chat_system_instructions runs, conn.tools registration is complete
            return orig_chat_instructions(*args, **kwargs)

        monkeypatch.setattr(chat_mod, "_chat_system_instructions", _spy_instructions)

        # Spy on register_extension on ToolRegistry
        from research_assistant.tools.registry import ToolRegistry
        orig_reg = ToolRegistry.register_extension

        def _spy_reg(self, ext):
            if getattr(ext, "name", "") == "run_workflow":
                captured_has_tool.append(True)
            return orig_reg(self, ext)

        monkeypatch.setattr(ToolRegistry, "register_extension", _spy_reg)

        # Disabled -> run_workflow NOT registered
        token = headers["X-RA-Token"]
        monkeypatch.delenv("RA_ENABLE_DYNAMIC_WORKFLOW", raising=False)
        with client.websocket_connect(f"/ws/chat?token={token}") as ws:
            frame = ws.receive_json()
            assert frame["type"] == "connected"
        assert captured_has_tool == []

        # Enabled -> run_workflow IS registered
        monkeypatch.setenv("RA_ENABLE_DYNAMIC_WORKFLOW", "true")
        with client.websocket_connect(f"/ws/chat?token={token}") as ws:
            frame = ws.receive_json()
            assert frame["type"] == "connected"
        assert captured_has_tool == [True]

