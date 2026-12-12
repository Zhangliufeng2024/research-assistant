"""Tests for Wave 3 deliverables: 4 new research skills, 8 golden eval tasks, and Research OS CRUD."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from research_assistant.eval.runner import load_task
from research_assistant.runtime import PlatformStore
from research_assistant.web.routes import router

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_client(tmp_path: Path) -> tuple[TestClient, PlatformStore, dict, dict]:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    ws_a = tmp_path / "proj_a"
    ws_b = tmp_path / "proj_b"
    ws_a.mkdir()
    ws_b.mkdir()
    proj_a = store.ensure_project(ws_a, "proj-a")
    proj_b = store.ensure_project(ws_b, "proj-b")

    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.state.platform_store = store
    app.state.project = proj_a
    return TestClient(app), store, proj_a, proj_b


def test_four_new_skills_exist_and_have_frontmatter() -> None:
    expected = {
        "rebuttal-response": "rebuttal",
        "statistical-analysis": "statistical",
        "nsfc-grants": "NSFC",
        "prisma-synthesis": "PRISMA",
    }
    for skill_name, keyword in expected.items():
        skill_md = REPO_ROOT / ".claude" / "skills" / skill_name / "SKILL.md"
        assert skill_md.is_file(), f"Missing skill: {skill_md}"
        text = skill_md.read_text(encoding="utf-8")
        assert text.startswith("---\n")
        assert f"name: {skill_name}" in text
        assert "description:" in text
        assert "allowed-tools:" in text
        assert keyword.lower() in text.lower()


def test_eight_golden_tasks_are_valid() -> None:
    tasks_dir = REPO_ROOT / "eval" / "golden_tasks"
    files = sorted(tasks_dir.glob("*.yaml"))
    assert len(files) == 8
    ids = set()
    for f in files:
        task = load_task(f)
        assert task["id"] not in ids
        ids.add(task["id"])
        assert task["query"].strip()
        assert float(task["budget_usd"]) > 0
        assert isinstance(task.get("expect_sections"), list) and len(task["expect_sections"]) >= 3
        assert int(task.get("min_words", 0)) >= 900
        assert int(task.get("min_citations", 0)) >= 4


def test_store_crud_and_project_isolation(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    ws_a = tmp_path / "a"
    ws_b = tmp_path / "b"
    ws_a.mkdir()
    ws_b.mkdir()
    pid_a = store.ensure_project(ws_a, "a")["id"]
    pid_b = store.ensure_project(ws_b, "b")["id"]

    # Research item
    item = store.create_research_item(project_id=pid_a, kind="hypothesis", title="H1", body="init")
    assert store.update_research_item(item["id"], project_id=pid_b, title="HACK") is None
    updated_item = store.update_research_item(item["id"], project_id=pid_a, title="H1-rev", status="active")
    assert updated_item is not None and updated_item["title"] == "H1-rev" and updated_item["version"] == 2
    assert store.delete_research_item(item["id"], project_id=pid_b) is False
    assert store.delete_research_item(item["id"], project_id=pid_a) is True
    assert store.delete_research_item(item["id"], project_id=pid_a) is False

    # Claim + Evidence + Link/Unlink
    claim = store.create_claim(project_id=pid_a, text="C1", confidence=0.5)
    ev = store.create_evidence(project_id=pid_a, excerpt="E1", source_anchor="p.1")
    store.link_evidence(project_id=pid_a, claim_id=claim["id"], evidence_id=ev["id"], relation="supports")

    assert store.update_claim(claim["id"], project_id=pid_b, text="X") is None
    updated_claim = store.update_claim(claim["id"], project_id=pid_a, text="C1-rev", confidence=0.9, status="verified")
    assert updated_claim is not None and updated_claim["text"] == "C1-rev" and updated_claim["confidence"] == 0.9

    assert store.update_evidence(ev["id"], project_id=pid_b, excerpt="X") is None
    updated_ev = store.update_evidence(ev["id"], project_id=pid_a, excerpt="E1-rev", source_anchor="p.2")
    assert updated_ev is not None and updated_ev["excerpt"] == "E1-rev" and updated_ev["source_anchor"] == "p.2"

    assert store.unlink_evidence(project_id=pid_b, claim_id=claim["id"], evidence_id=ev["id"]) is False
    assert store.unlink_evidence(project_id=pid_a, claim_id=claim["id"], evidence_id=ev["id"]) is True
    assert store.unlink_evidence(project_id=pid_a, claim_id=claim["id"], evidence_id=ev["id"]) is False

    assert store.delete_evidence(ev["id"], project_id=pid_b) is False
    assert store.delete_evidence(ev["id"], project_id=pid_a) is True
    assert store.delete_claim(claim["id"], project_id=pid_b) is False
    assert store.delete_claim(claim["id"], project_id=pid_a) is True

    # Decision
    dec = store.create_decision(project_id=pid_a, title="D1", rationale="why")
    assert store.update_decision(dec["id"], project_id=pid_b, title="X") is None
    updated_dec = store.update_decision(dec["id"], project_id=pid_a, title="D1-rev", status="superseded")
    assert updated_dec is not None and updated_dec["title"] == "D1-rev" and updated_dec["status"] == "superseded"
    assert store.delete_decision(dec["id"], project_id=pid_b) is False
    assert store.delete_decision(dec["id"], project_id=pid_a) is True


def test_contract3_rest_endpoints(tmp_path: Path) -> None:
    client, store, _proj_a, proj_b = _make_client(tmp_path)

    # 1. Items PATCH + DELETE
    item = client.post("/api/research/items", json={"kind": "question", "title": "Q1"}).json()
    r = client.patch(f"/api/research/items/{item['id']}", json={"title": "Q1-updated", "status": "resolved"})
    assert r.status_code == 200 and r.json()["title"] == "Q1-updated"
    assert client.patch(f"/api/research/items/{item['id']}", json={"title": "   "}).status_code == 422
    assert client.delete(f"/api/research/items/{item['id']}").status_code == 200
    assert client.delete(f"/api/research/items/{item['id']}").status_code == 404
    assert client.patch(f"/api/research/items/{item['id']}", json={"title": "x"}).status_code == 404

    # 2. Claims PATCH + DELETE
    claim = client.post("/api/research/claims", json={"text": "Claim A"}).json()
    r = client.patch(f"/api/research/claims/{claim['id']}", json={"text": "Claim A+", "confidence": 0.85})
    assert r.status_code == 200 and r.json()["text"] == "Claim A+"
    assert client.patch(f"/api/research/claims/{claim['id']}", json={"confidence": 1.5}).status_code == 422

    # 3. Evidence PATCH + DELETE + Unlink
    ev = client.post("/api/research/evidence", json={"excerpt": "Quote 1", "source_anchor": "Sec 2"}).json()
    r = client.patch(f"/api/research/evidence/{ev['id']}", json={"excerpt": "Quote 1+", "source_anchor": "Sec 2.1"})
    assert r.status_code == 200 and r.json()["excerpt"] == "Quote 1+"

    assert client.post(
        f"/api/research/claims/{claim['id']}/evidence",
        json={"evidence_id": ev["id"], "relation": "supports"},
    ).status_code == 200
    assert client.delete(f"/api/research/claims/{claim['id']}/evidence/{ev['id']}").status_code == 200
    assert client.delete(f"/api/research/claims/{claim['id']}/evidence/{ev['id']}").status_code == 404

    assert client.delete(f"/api/research/evidence/{ev['id']}").status_code == 200
    assert client.delete(f"/api/research/evidence/{ev['id']}").status_code == 404
    assert client.patch(f"/api/research/evidence/{ev['id']}", json={"excerpt": "x"}).status_code == 404

    assert client.delete(f"/api/research/claims/{claim['id']}").status_code == 200
    assert client.delete(f"/api/research/claims/{claim['id']}").status_code == 404

    # 4. Decisions PATCH + DELETE
    dec = client.post("/api/research/decisions", json={"title": "Use REML", "rationale": "small k"}).json()
    r = client.patch(f"/api/research/decisions/{dec['id']}", json={"title": "Use HKSJ-REML", "status": "accepted"})
    assert r.status_code == 200 and r.json()["title"] == "Use HKSJ-REML"
    assert client.patch(f"/api/research/decisions/{dec['id']}", json={"title": ""}).status_code == 422
    assert client.delete(f"/api/research/decisions/{dec['id']}").status_code == 200
    assert client.delete(f"/api/research/decisions/{dec['id']}").status_code == 404
    assert client.patch(f"/api/research/decisions/{dec['id']}", json={"title": "x"}).status_code == 404

    # 5. Cross-project 404 via API
    other_item = store.create_research_item(project_id=proj_b["id"], kind="note", title="Other")
    assert client.patch(f"/api/research/items/{other_item['id']}", json={"title": "Hijack"}).status_code == 404
    assert client.delete(f"/api/research/items/{other_item['id']}").status_code == 404
