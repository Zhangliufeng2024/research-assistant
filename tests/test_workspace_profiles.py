"""Tests for dual-system workspace profiles (``sci_en`` vs ``cn_eng``) and web API contracts."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from research_assistant.profiles import (
    VALID_PROFILE_IDS,
    filter_workflows_for_profile,
    get_profile,
    list_profiles,
    load_workspace_profile,
    render_workspace_profile_block,
    save_workspace_profile,
)
from research_assistant.web.app import create_app
from research_assistant.workflows import get_workflow_registry


@pytest.fixture()
def authed_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, dict[str, str], Path]]:
    """Boot the real FastAPI app inside an isolated workspace with API token enabled."""
    monkeypatch.delenv("RA_DISABLE_API_TOKEN", raising=False)
    monkeypatch.delenv("RA_EXTRA_ORIGINS", raising=False)
    monkeypatch.delenv("RA_DEFAULT_PROFILE", raising=False)
    monkeypatch.chdir(tmp_path)
    app = create_app()
    with TestClient(app) as client:
        token = str(getattr(app.state, "api_token", "") or "")
        assert token
        yield client, {"X-RA-Token": token}, tmp_path


class TestProfileUnitContracts:
    def test_profile_definitions_and_serialization(self) -> None:
        assert VALID_PROFILE_IDS == ("sci_en", "cn_eng")
        sci = get_profile("sci_en")
        cn = get_profile("cn_eng")
        assert sci is not None and cn is not None
        assert get_profile(None) is None
        assert get_profile("") is None
        assert get_profile("unknown") is None

        assert sci.default_language == "en"
        assert sci.default_csl_style == "ieee"
        assert "quick_zh_paper" not in sci.allowed_workflows
        assert sci.excluded_skills == frozenset({"research-grants"})
        assert sci.citation_max_exemption_ratio == 0.15
        assert sci.citation_max_non_doi_carrier_ratio == 0.25
        assert sci.source_priority == "international"

        assert cn.default_language == "zh"
        assert cn.default_csl_style == "gbt7714"
        assert cn.allowed_workflows[0] == "quick_zh_paper"
        assert cn.excluded_skills == frozenset()
        assert cn.citation_max_exemption_ratio == 0.75
        assert cn.citation_max_non_doi_carrier_ratio == 0.25
        assert cn.source_priority == "local_cn"

        sci_dict = sci.to_dict()
        assert "prompt_block" not in sci_dict
        assert isinstance(sci_dict["allowed_workflows"], list)
        assert sci_dict["excluded_skills"] == ["research-grants"]

        listed = list_profiles()
        assert [item["id"] for item in listed] == ["sci_en", "cn_eng"]
        assert all("prompt_block" not in item for item in listed)

    def test_load_and_save_workspace_profile_edge_cases(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("RA_DEFAULT_PROFILE", raising=False)

        # Missing file -> None
        assert load_workspace_profile(tmp_path) is None
        assert render_workspace_profile_block(tmp_path) == ""

        # Corrupt JSON -> silently ignored -> None
        cfg_path = tmp_path / ".ra" / "workspace_profile.json"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text("{not valid json", encoding="utf-8")
        assert load_workspace_profile(tmp_path) is None

        # Unknown profile ID in JSON -> silently ignored -> None
        cfg_path.write_text(json.dumps({"profile": "mystery"}), encoding="utf-8")
        assert load_workspace_profile(tmp_path) is None

        # Fallback to RA_DEFAULT_PROFILE when disk config missing/invalid
        monkeypatch.setenv("RA_DEFAULT_PROFILE", "cn_eng")
        fallback = load_workspace_profile(tmp_path)
        assert fallback is not None and fallback.id == "cn_eng"
        assert load_workspace_profile(None) == fallback

        # Invalid RA_DEFAULT_PROFILE -> None
        monkeypatch.setenv("RA_DEFAULT_PROFILE", "invalid_env")
        assert load_workspace_profile(tmp_path) is None

        # Save valid profile -> persists JSON and overrides RA_DEFAULT_PROFILE
        monkeypatch.setenv("RA_DEFAULT_PROFILE", "cn_eng")
        saved = save_workspace_profile(tmp_path, "sci_en")
        assert saved is not None and saved.id == "sci_en"
        stored = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert stored["profile"] == "sci_en"
        assert isinstance(stored["updated_at"], float)
        loaded = load_workspace_profile(tmp_path)
        assert loaded is not None and loaded.id == "sci_en"
        assert '<workspace_profile id="sci_en">' in render_workspace_profile_block(tmp_path)

        # Save unknown string -> raises ValueError without clobbering existing valid file
        with pytest.raises(ValueError, match="Unknown workspace profile"):
            save_workspace_profile(tmp_path, "nonexistent_mode")
        assert load_workspace_profile(tmp_path).id == "sci_en"  # type: ignore[union-attr]

        # Save None / blank -> unlinks file and returns None
        monkeypatch.delenv("RA_DEFAULT_PROFILE", raising=False)
        assert save_workspace_profile(tmp_path, None) is None
        assert not cfg_path.exists()
        assert load_workspace_profile(tmp_path) is None

        save_workspace_profile(tmp_path, "cn_eng")
        assert cfg_path.is_file()
        assert save_workspace_profile(tmp_path, "   ") is None
        assert not cfg_path.exists()

    def test_filter_workflows_for_profile_and_custom_preservation(self) -> None:
        base_workflows = get_workflow_registry().list_workflows()
        custom_wf = {
            "id": "lab_custom_pipeline",
            "title": "Lab Custom",
            "description": "Custom workflow",
            "specialized_executor": None,
            "steps": [],
        }
        all_workflows = [*base_workflows, custom_wf]

        # None profile -> unchanged
        assert filter_workflows_for_profile(all_workflows, None) == all_workflows

        # sci_en -> excludes quick_zh_paper, follows allowed_workflows order, preserves custom
        sci = get_profile("sci_en")
        sci_filtered = filter_workflows_for_profile(all_workflows, sci)
        assert [w["id"] for w in sci_filtered] == [
            "paper",
            "research_sprint",
            "data_analysis",
            "rebuttal",
            "pre_submission_check",
            "lab_custom_pipeline",
        ]

        # cn_eng -> quick_zh_paper first, follows allowed_workflows order, preserves custom
        cn = get_profile("cn_eng")
        cn_filtered = filter_workflows_for_profile(all_workflows, cn)
        assert [w["id"] for w in cn_filtered] == [
            "quick_zh_paper",
            "paper",
            "data_analysis",
            "rebuttal",
            "research_sprint",
            "pre_submission_check",
            "lab_custom_pipeline",
        ]


class TestWorkspaceProfileWebContracts:
    def test_workspace_profile_put_get_status_and_workflows(
        self, authed_client: tuple[TestClient, dict[str, str], Path]
    ) -> None:
        client, headers, root = authed_client

        # Initial state: profile is None, available_profiles exposed, all workflows visible
        ws_resp = client.get("/api/workspace", headers=headers)
        assert ws_resp.status_code == 200
        ws_data = ws_resp.json()
        assert ws_data["profile"] is None
        assert ws_data["profile_meta"] is None
        assert [p["id"] for p in ws_data["available_profiles"]] == ["sci_en", "cn_eng"]

        status_resp = client.get("/api/status", headers=headers)
        assert status_resp.status_code == 200
        assert status_resp.json()["workspace_profile"] is None
        assert status_resp.json()["workspace_profile_label"] is None

        wf_initial = client.get("/api/workflows", headers=headers)
        assert wf_initial.status_code == 200
        assert "quick_zh_paper" in {w["id"] for w in wf_initial.json()}

        # Invalid profile -> 422
        bad_put = client.put(
            "/api/workspace/profile",
            headers=headers,
            json={"profile": "bogus_profile"},
        )
        assert bad_put.status_code == 422

        # Switch to sci_en -> persists and filters workflows
        put_sci = client.put(
            "/api/workspace/profile",
            headers=headers,
            json={"profile": "sci_en"},
        )
        assert put_sci.status_code == 200, put_sci.text
        sci_body = put_sci.json()
        assert sci_body["ok"] is True
        assert sci_body["profile"] == "sci_en"
        assert sci_body["profile_meta"]["default_csl_style"] == "ieee"
        assert (root / ".ra" / "workspace_profile.json").is_file()

        ws_after_sci = client.get("/api/workspace", headers=headers).json()
        assert ws_after_sci["profile"] == "sci_en"
        assert ws_after_sci["profile_meta"]["id"] == "sci_en"

        status_sci = client.get("/api/status", headers=headers).json()
        assert status_sci["workspace_profile"] == "sci_en"
        assert status_sci["workspace_profile_label"] == "国际学术 · SCI"

        wf_sci = client.get("/api/workflows", headers=headers).json()
        assert [w["id"] for w in wf_sci] == [
            "paper",
            "research_sprint",
            "data_analysis",
            "rebuttal",
            "pre_submission_check",
        ]

        # ?all=true bypasses profile filtering
        wf_all = client.get("/api/workflows", params={"all": "true"}, headers=headers).json()
        assert "quick_zh_paper" in {w["id"] for w in wf_all}

        # Switch to cn_eng -> quick_zh_paper comes first
        put_cn = client.put(
            "/api/workspace/profile",
            headers=headers,
            json={"profile": "cn_eng"},
        )
        assert put_cn.status_code == 200
        wf_cn = client.get("/api/workflows", headers=headers).json()
        assert [w["id"] for w in wf_cn] == [
            "quick_zh_paper",
            "paper",
            "data_analysis",
            "rebuttal",
            "research_sprint",
            "pre_submission_check",
        ]
        status_cn = client.get("/api/status", headers=headers).json()
        assert status_cn["workspace_profile"] == "cn_eng"
        assert status_cn["workspace_profile_label"] == "中文工程 · CN"

        # Reset with null -> clears profile file and restores default workflow list
        put_reset = client.put(
            "/api/workspace/profile",
            headers=headers,
            json={"profile": None},
        )
        assert put_reset.status_code == 200
        assert put_reset.json()["profile"] is None
        assert put_reset.json()["profile_meta"] is None
        assert not (root / ".ra" / "workspace_profile.json").exists()
        assert client.get("/api/status", headers=headers).json()["workspace_profile"] is None

    def test_switch_workspace_root_with_profile_and_validation(
        self, authed_client: tuple[TestClient, dict[str, str], Path], tmp_path: Path
    ) -> None:
        client, headers, root = authed_client
        target_ws = root / "next_project"
        target_ws.mkdir()

        # Invalid profile in POST /api/workspace/root -> 422 BEFORE switching
        bad_switch = client.post(
            "/api/workspace/root",
            headers=headers,
            json={"path": str(target_ws), "profile": "invalid_system"},
        )
        assert bad_switch.status_code == 422
        assert Path(client.get("/api/workspace", headers=headers).json()["root"]) == root.resolve()
        assert not (target_ws / ".ra" / "workspace_profile.json").exists()

        # Valid profile in POST /api/workspace/root -> switches and persists profile
        ok_switch = client.post(
            "/api/workspace/root",
            headers=headers,
            json={"path": str(target_ws), "profile": "cn_eng"},
        )
        assert ok_switch.status_code == 200, ok_switch.text
        body = ok_switch.json()
        assert body["ok"] is True
        assert Path(body["root"]) == target_ws.resolve()
        assert body["profile"] == "cn_eng"
        assert (target_ws / ".ra" / "workspace_profile.json").is_file()

        card = client.get("/api/workspace", headers=headers).json()
        assert Path(card["root"]) == target_ws.resolve()
        assert card["profile"] == "cn_eng"
        assert client.get("/api/status", headers=headers).json()["workspace_profile"] == "cn_eng"
