"""Phase 4 tests: rebuttal_comments SQLite/API, @mention injection, and vision default."""
from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from research_assistant.context.sources import SourceStore
from research_assistant.runtime.platform_store import SCHEMA_VERSION, PlatformStore
from research_assistant.web import chat as chat_mod
from research_assistant.web import routes as routes_mod


def test_rebuttal_comments_crud_and_manifest_roundtrip(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / "platform.db")
    assert SCHEMA_VERSION >= 14
    p1 = store.ensure_project(tmp_path / "proj1", name="proj1")
    p2 = store.ensure_project(tmp_path / "proj2", name="proj2")

    claim = store.create_claim(project_id=p1["id"], text="Method A outperforms baseline")
    created = store.create_rebuttal_comment(
        project_id=p1["id"],
        reviewer="R1",
        severity="Major",
        status="open",
        comment="Please add ablation study on alpha.",
        linked_claim_id=claim["id"],
        change_summary="Section 4.2",
        response="We added Table 3.",
    )
    assert created["reviewer"] == "R1"
    assert created["severity"] == "Major"
    assert created["linked_claim_id"] == claim["id"]

    listed = store.list_rebuttal_comments(p1["id"])
    assert len(listed) == 1
    assert listed[0]["id"] == created["id"]

    updated = store.update_rebuttal_comment(
        created["id"],
        project_id=p1["id"],
        status="addressed",
        response="Updated Table 3 and Section 4.2.",
    )
    assert updated is not None
    assert updated["status"] == "addressed"
    assert updated["response"] == "Updated Table 3 and Section 4.2."

    manifest = store.export_project_manifest(p1["id"])
    assert len(manifest.get("rebuttal_comments", [])) == 1

    imported_counts = store.import_project_manifest(p2["id"], manifest)
    assert imported_counts.get("rebuttal_comments") == 1
    p2_claims = store.list_claims(p2["id"])
    p2_rebuttals = store.list_rebuttal_comments(p2["id"])
    assert len(p2_claims) == 1
    assert len(p2_rebuttals) == 1
    assert p2_rebuttals[0]["id"] != created["id"]
    assert p2_rebuttals[0]["linked_claim_id"] == p2_claims[0]["id"]

    assert store.delete_rebuttal_comment(created["id"], project_id=p1["id"]) is True
    assert store.list_rebuttal_comments(p1["id"]) == []


def test_rebuttal_rest_endpoints(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / "platform.db")
    project = store.ensure_project(tmp_path, name="reb-proj")
    app = FastAPI()
    app.include_router(routes_mod.router, prefix="/api")
    app.state.cwd = tmp_path
    app.state.platform_store = store
    app.state.project = project
    with TestClient(app) as client:
        r_empty = client.get("/api/research/rebuttal")
        assert r_empty.status_code == 200
        assert r_empty.json() == []

        r_bad = client.post("/api/research/rebuttal", json={"reviewer": "R1", "comment": "  "})
        assert r_bad.status_code == 422

        r_create = client.post(
            "/api/research/rebuttal",
            json={
                "reviewer": "R2",
                "severity": "Minor",
                "comment": "Fix typo in Eq. (3).",
                "changeSummary": "Eq. (3)",
                "response": "Fixed.",
            },
        )
        assert r_create.status_code == 200
        item = r_create.json()
        assert item["reviewer"] == "R2"
        assert item["severity"] == "Minor"
        assert item["change_summary"] == "Eq. (3)"

        r_list = client.get("/api/research/rebuttal")
        assert r_list.status_code == 200
        assert len(r_list.json()) == 1

        r_put = client.put(
            f"/api/research/rebuttal/{item['id']}",
            json={"status": "verified", "response": "Fixed and verified."},
        )
        assert r_put.status_code == 200
        assert r_put.json()["status"] == "verified"
        assert r_put.json()["response"] == "Fixed and verified."

        r_del = client.delete(f"/api/research/rebuttal/{item['id']}")
        assert r_del.status_code == 200
        assert r_del.json()["deleted"] is True

        r_missing = client.delete(f"/api/research/rebuttal/{item['id']}")
        assert r_missing.status_code == 404


def test_resolve_mention_context_sources_and_claims(tmp_path: Path) -> None:
    source_store = SourceStore(tmp_path / "sources.db")
    platform_store = PlatformStore(tmp_path / "platform.db")
    project = platform_store.ensure_project(tmp_path, name="test-proj")

    refs_dir = tmp_path / "references"
    refs_dir.mkdir(parents=True, exist_ok=True)
    (refs_dir / "project_library.bib").write_text(
        "@article{smith2024_attention,\n"
        "  title={Sparse Attention Mechanisms for Long Context},\n"
        "  author={Smith, Alice},\n"
        "  year={2024},\n"
        "  doi={10.1000/sparse.2024}\n"
        "}\n",
        encoding="utf-8",
    )

    md_file = tmp_path / "smith2024_attention.md"
    md_file.write_text(
        "# Sparse Attention Mechanisms for Long Context\n\n"
        "- DOI: 10.1000/sparse.2024\n"
        "- BibTeX Key: `smith2024_attention`\n\n"
        "Sparse attention reduces memory complexity from quadratic to linear.\n",
        encoding="utf-8",
    )
    source_store.ingest_file(md_file)

    claim = platform_store.create_claim(
        project_id=project["id"],
        text="Sparse attention reduces memory usage by 50%",
        status="supported",
    )
    ev = platform_store.create_evidence(
        project_id=project["id"],
        source_anchor="smith2024_attention.md#p1",
        excerpt="Memory complexity drops to O(n).",
    )
    platform_store.link_evidence(
        project_id=project["id"],
        claim_id=claim["id"],
        evidence_id=ev["id"],
    )

    ctx = chat_mod._resolve_mention_context(
        "请对比 @[source:smith2024_attention.md] 与 @[claim:Sparse attention reduces memory usage] 中的复杂度结论",
        cwd=tmp_path,
        source_store=source_store,
        platform_store=platform_store,
        project_id=project["id"],
    )
    assert "Sparse Attention Mechanisms for Long Context" in ctx
    assert "smith2024_attention" in ctx
    assert "10.1000/sparse.2024" in ctx
    assert "[p." in ctx
    assert "Sparse attention reduces memory usage by 50%" in ctx
    assert "smith2024_attention.md#p1" in ctx


def test_chat_tools_vision_enabled_by_default(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("RA_VISION_DISABLED", raising=False)
    monkeypatch.delenv("RA_VISION_TOOL_RESULTS", raising=False)
    platform_store = PlatformStore(tmp_path / "platform.db")
    project = platform_store.ensure_project(tmp_path, name="vision-proj")

    tools_default = asyncio.run(
        chat_mod._build_chat_tools(
            cwd=tmp_path,
            outputs_abs=tmp_path / "outputs",
            platform_store=platform_store,
            project_id=project["id"],
            source_store=None,
            memory_store=None,
            session_id="s1",
        )
    )
    assert tools_default.enable_vision_tool_results is True

    monkeypatch.setenv("RA_VISION_TOOL_RESULTS", "0")
    tools_disabled = asyncio.run(
        chat_mod._build_chat_tools(
            cwd=tmp_path,
            outputs_abs=tmp_path / "outputs",
            platform_store=platform_store,
            project_id=project["id"],
            source_store=None,
            memory_store=None,
            session_id="s2",
        )
    )
    assert tools_disabled.enable_vision_tool_results is False
