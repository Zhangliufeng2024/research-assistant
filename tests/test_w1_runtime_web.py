"""Regression tests for w1-runtime-web fixes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from research_assistant.artifacts import ArtifactVersionStore
from research_assistant.context import SourceStore
from research_assistant.runtime import BackgroundTaskHub, PlatformStore
from research_assistant.runtime.evidence_trace import generate_evidence_trace
from research_assistant.tools.doc_reader import _parse_docx_sync
from research_assistant.web import routes, routes_analysis, workspace
from research_assistant.workflows.runner import _load_checkpoint, _query_fingerprint


def _make_app(tmp_path: Path) -> tuple[FastAPI, PlatformStore, dict[str, Any], SourceStore]:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    source_store = SourceStore(tmp_path / ".ra" / "sources.sqlite3")
    hub = BackgroundTaskHub(store)
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    app.include_router(workspace.router, prefix="/api")
    app.state.cwd = tmp_path
    app.state.output_folder = tmp_path / "writing_outputs"
    app.state.output_folder.mkdir(parents=True, exist_ok=True)
    app.state.platform_store = store
    app.state.project = project
    app.state.source_store = source_store
    app.state.task_hub = hub
    app.state.model = "test-model"
    return app, store, project, source_store


# ---------------------------------------------------------------------------
# 1. store_base._connect() reuse inside transaction()
# ---------------------------------------------------------------------------

def test_store_base_connect_reuses_tx_local_without_deadlock(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    pid = project["id"]

    with pytest.raises(RuntimeError, match="abort outer"):
        with store.transaction() as outer_conn:
            # Calling a method that uses `with self._lock, self._connect()` must reuse
            # outer_conn instead of opening a second connection and deadlocking.
            store.create_task(task_id="t-inner", project_id=pid, query="q", mode="pipeline")
            with store._connect() as inner_conn:
                assert inner_conn is outer_conn
                assert store._tx_local.depth == 2
            assert store._tx_local.depth == 1
            raise RuntimeError("abort outer")

    # Outer rollback must have rolled back the inner _connect() write too.
    assert store.get_task("t-inner") is None


# ---------------------------------------------------------------------------
# 2. evidence_trace.py task_id scoping + legacy fallback
# ---------------------------------------------------------------------------

def test_evidence_trace_scopes_by_task_id_with_legacy_fallback(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    pid = store.ensure_project(tmp_path)["id"]
    store.create_task(task_id="task-1", project_id=pid, query="q1", mode="pipeline")
    store.create_task(task_id="task-2", project_id=pid, query="q2", mode="pipeline")

    c_t1 = store.create_claim(project_id=pid, text="Claim for task 1", metadata={"task_id": "task-1"})
    c_t2 = store.create_claim(project_id=pid, text="Claim for task 2", metadata={"task_id": "task-2"})
    c_legacy = store.create_claim(project_id=pid, text="Legacy claim without task_id")

    ev_t1 = store.create_evidence(
        project_id=pid, source_id="s1", source_anchor="A1", excerpt="Ev for task 1",
        metadata={"task_id": "task-1"},
    )
    ev_t2 = store.create_evidence(
        project_id=pid, source_id="s2", source_anchor="A2", excerpt="Ev for task 2",
        metadata={"task_id": "task-2"},
    )
    ev_legacy = store.create_evidence(
        project_id=pid, source_id="s3", source_anchor="A3", excerpt="Legacy ev",
    )

    store.link_evidence(project_id=pid, claim_id=c_t1["id"], evidence_id=ev_t1["id"])
    store.link_evidence(project_id=pid, claim_id=c_t2["id"], evidence_id=ev_t2["id"])

    out_path = generate_evidence_trace(
        store, pid, tmp_path / "out", task_id="task-1", include_untagged=True,
    )
    assert out_path is not None
    content = out_path.read_text(encoding="utf-8")
    assert "Claim for task 1" in content
    assert "Legacy claim without task_id" in content
    assert "Claim for task 2" not in content
    assert "Ev for task 1" in content
    assert "Legacy ev" in content
    assert "Ev for task 2" not in content
    assert c_legacy["id"] in content
    assert ev_legacy["id"] in content


# ---------------------------------------------------------------------------
# 3. web/workspace.py read-only .ra fences
# ---------------------------------------------------------------------------

def test_workspace_allows_chat_outputs_and_plan_json_blocks_internal_ra(tmp_path: Path) -> None:
    app, _store, _project, _src = _make_app(tmp_path)
    (tmp_path / ".env").write_text("SECRET=1", encoding="utf-8")
    (tmp_path / ".ra" / "sessions" / "sess1").mkdir(parents=True, exist_ok=True)
    (tmp_path / ".ra" / "sessions" / "sess1" / "history.json").write_text("[]", encoding="utf-8")

    chat_out = tmp_path / ".ra" / "outputs" / "20260101_120000_demo"
    chat_out.mkdir(parents=True, exist_ok=True)
    (chat_out / "summary.md").write_text("# Hello", encoding="utf-8")

    plan_dir = tmp_path / "writing_outputs" / "my-paper" / ".ra" / "artifacts"
    plan_dir.mkdir(parents=True, exist_ok=True)
    (plan_dir / "plan.json").write_text('{"paper_title":"Demo"}', encoding="utf-8")
    (plan_dir / "secret.txt").write_text("nope", encoding="utf-8")

    client = TestClient(app)

    # Allowed reads
    r1 = client.get("/api/workspace/file", params={"path": ".ra/outputs/20260101_120000_demo/summary.md"})
    assert r1.status_code == 200
    assert r1.json()["content"] == "# Hello"

    r2 = client.get("/api/workspace/tree", params={"path": ".ra/outputs/20260101_120000_demo"})
    assert r2.status_code == 200
    assert [i["name"] for i in r2.json()["items"]] == ["summary.md"]

    r3 = client.get("/api/workspace/file", params={"path": "writing_outputs/my-paper/.ra/artifacts/plan.json"})
    assert r3.status_code == 200
    assert "Demo" in r3.json()["content"]

    r4 = client.get("/api/workspace/tree", params={"path": "writing_outputs/my-paper/.ra/artifacts"})
    assert r4.status_code == 200
    assert [i["name"] for i in r4.json()["items"]] == ["plan.json"]

    # Blocked internal .ra/ & .env
    for blocked in (
        ".ra/platform.sqlite3",
        ".ra/sources.sqlite3",
        ".ra/sessions/sess1/history.json",
        ".env",
        "writing_outputs/my-paper/.ra/artifacts/secret.txt",
    ):
        resp = client.get("/api/workspace/file", params={"path": blocked})
        assert resp.status_code == 403, f"expected 403 for {blocked}, got {resp.status_code}"

    assert client.get("/api/workspace/tree", params={"path": ".ra/sessions"}).status_code == 403


# ---------------------------------------------------------------------------
# 4. routes_sources.py & context/sources.py retention + non-overwrite
# ---------------------------------------------------------------------------

def test_source_upload_persists_original_and_disambiguates_same_name(tmp_path: Path) -> None:
    app, _store, _project, source_store = _make_app(tmp_path)
    client = TestClient(app)

    bib_bytes = b"@article{smith2024,\n  title={Test},\n  author={Smith},\n  year={2024}\n}\n"
    r1 = client.post("/api/sources/upload", files={"file": ("refs.bib", bib_bytes, "text/plain")})
    assert r1.status_code == 200
    d1 = r1.json()
    src1 = d1["sources"][0]
    assert d1["replaced_source_ids"] == []
    assert src1["file_path"].startswith("sources/uploads/")
    assert (tmp_path / src1["file_path"]).is_file()

    # Preview / download endpoint serves persisted file
    f1 = client.get(f"/api/sources/{src1['id']}/file")
    assert f1.status_code == 200
    assert b"@article{smith2024" in f1.content

    # Second same-name upload without replace=true must NOT delete src1
    r2 = client.post("/api/sources/upload", files={"file": ("refs.bib", bib_bytes, "text/plain")})
    assert r2.status_code == 200
    d2 = r2.json()
    src2 = d2["sources"][0]
    assert d2["replaced_source_ids"] == []
    assert src2["id"] != src1["id"]
    assert src2["name"] != src1["name"]
    assert source_store.get_source(src1["id"]) is not None
    assert source_store.get_source(src2["id"]) is not None

    # Explicit replace=true replaces matching name
    r3 = client.post(
        "/api/sources/upload?replace=true",
        files={"file": ("refs.bib", bib_bytes, "text/plain")},
    )
    assert r3.status_code == 200
    assert src1["id"] in r3.json()["replaced_source_ids"]
    assert source_store.get_source(src1["id"]) is None


# ---------------------------------------------------------------------------
# 5. tools/doc_reader.py docx body order, OMML & comments
# ---------------------------------------------------------------------------

def test_parse_docx_sync_preserves_order_and_extracts_omml_and_comments(tmp_path: Path) -> None:
    from docx import Document
    from docx.oxml import parse_xml

    doc = Document()
    p1 = doc.add_paragraph("Intro paragraph")
    # Inject inline OMML equation inside p1
    omath = parse_xml(
        '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
        "<m:r><m:t>E=mc^2</m:t></m:r>"
        "</m:oMath>"
    )
    p1._p.append(omath)

    tbl = doc.add_table(rows=1, cols=2)
    tbl.cell(0, 0).text = "ColA"
    tbl.cell(0, 1).text = "ColB"

    p2 = doc.add_paragraph("Conclusion paragraph")
    doc.add_comment(p2.runs or [p2.add_run("!")], text="Verify numbers", author="Reviewer1")

    docx_path = tmp_path / "ordered.docx"
    doc.save(str(docx_path))

    blocks, err = _parse_docx_sync(docx_path)
    assert err is None
    assert len(blocks) == 4
    assert "Intro paragraph" in blocks[0] and "E=mc^2" in blocks[0]
    assert blocks[1].startswith("[表 1]") and "ColA | ColB" in blocks[1]
    assert "Conclusion paragraph" in blocks[2]
    assert blocks[3].startswith("[批注]") and "Reviewer1" in blocks[3] and "Verify numbers" in blocks[3]


# ---------------------------------------------------------------------------
# 6. routes_analysis.py cwd fence + output capture + point lookup
# ---------------------------------------------------------------------------

def test_reproduce_analysis_uses_recorded_cwd_and_captures_outputs(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    pid = store.ensure_project(tmp_path)["id"]

    exp_dir = tmp_path / "experiments" / "exp1"
    exp_dir.mkdir(parents=True, exist_ok=True)
    (exp_dir / "input.txt").write_text("42", encoding="utf-8")
    script = exp_dir / "run.py"
    script.write_text(
        "from pathlib import Path\n"
        "val = Path('input.txt').read_text(encoding='utf-8').strip()\n"
        "Path('out_rel.txt').write_text(f'res={val}', encoding='utf-8')\n",
        encoding="utf-8",
    )

    run = store.create_analysis_run(
        project_id=pid,
        script_path=str(script),
        inputs={"cwd": "experiments/exp1"},
    )
    asyncio.run(
        routes_analysis._reproduce_analysis(
            store=store,
            run_id=run["id"],
            project_id=pid,
            script=script,
            root=tmp_path,
            inputs=run["inputs"],
            parameters={},
            environment={},
        )
    )
    updated = routes_analysis._get_analysis_run(store, pid, run["id"])
    assert updated is not None
    assert updated["status"] == "complete"
    assert updated["exit_code"] == 0
    captured = tmp_path / ".ra" / "analysis_runs" / run["id"] / "out_rel.txt"
    assert captured.is_file()
    assert captured.read_text(encoding="utf-8") == "res=42"
    assert ArtifactVersionStore(tmp_path).list(limit=10)


def test_reproduce_analysis_rejects_out_of_fence_cwd(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    pid = store.ensure_project(tmp_path)["id"]
    script = tmp_path / "run.py"
    script.write_text("print('ok')\n", encoding="utf-8")
    run = store.create_analysis_run(
        project_id=pid,
        script_path=str(script),
        inputs={"cwd": "../outside"},
    )
    asyncio.run(
        routes_analysis._reproduce_analysis(
            store=store,
            run_id=run["id"],
            project_id=pid,
            script=script,
            root=tmp_path,
            inputs=run["inputs"],
            parameters={},
            environment={},
        )
    )
    updated = routes_analysis._get_analysis_run(store, pid, run["id"])
    assert updated is not None
    assert updated["status"] == "failed"


# ---------------------------------------------------------------------------
# 7. routes.py docx revision prompt, skip/takeover checkpoint & step rerun
# ---------------------------------------------------------------------------

def test_artifact_revision_runner_prompt_for_docx_and_md(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_prompts: list[str] = []

    async def fake_run_agent(*, prompt, system_prompt, **kwargs):
        captured_prompts.append(system_prompt)
        return type("Res", (), {"success": True, "files_written": [], "error": None})()

    class DummyClient:
        async def close(self) -> None:
            pass

    import research_assistant.agent as agent_mod
    import research_assistant.config as config_mod

    monkeypatch.setattr(agent_mod, "run_agent", fake_run_agent)
    monkeypatch.setattr(config_mod, "build_llm_client", lambda **kw: DummyClient())

    async def _run_one(target: Path) -> None:
        factory = routes._artifact_revision_runner(
            artifact_path=target.name,
            target=target,
            root=tmp_path,
            comment="fix",
            store=None,
            session_id="s1",
            model=None,
            provider=None,
        )
        handle = type("H", (), {"task_id": "t1", "cancel_event": None})()
        async for _ in factory(handle):
            pass

    asyncio.run(_run_one(tmp_path / "paper.docx"))
    asyncio.run(_run_one(tmp_path / "notes.md"))

    assert "read_document" in captured_prompts[0]
    assert "run_python" in captured_prompts[0]
    assert "python-docx" in captured_prompts[0]
    assert "read_file" in captured_prompts[1]
    assert "edit_file" in captured_prompts[1]


def test_step_skip_writes_checkpoint_and_rerun_preserves_metadata(tmp_path: Path) -> None:
    app, store, project, _src = _make_app(tmp_path)
    pid = project["id"]
    out_dir = tmp_path / "writing_outputs" / "sprint1"
    out_dir.mkdir(parents=True, exist_ok=True)
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "exp.csv").write_text("a,b\n1,2\n", encoding="utf-8")

    task = store.create_task(
        task_id="task-sprint",
        project_id=pid,
        query="Analyze exp.csv",
        mode="pipeline",
        output_dir=str(out_dir),
        metadata={
            "workflow_id": "data_analysis",
            "data_files": ["data/exp.csv"],
            "model": "gpt-custom",
            "provider": "openai",
            "source_session_id": "20260101_120000_chat",
        },
    )
    store.update_task(task["id"], status="failed")
    store.create_steps(task["id"], [{"id": "step-clean", "title": "Clean", "status": "failed"}])

    client = TestClient(app)

    skip_resp = client.post(f"/api/tasks/{task['id']}/steps/step-clean/skip")
    assert skip_resp.status_code == 200
    cp_path = out_dir / ".ra" / "workflow" / "step-clean.json"
    assert cp_path.is_file()
    loaded = _load_checkpoint(cp_path, _query_fingerprint("Analyze exp.csv"))
    assert loaded is not None

    rerun_resp = client.post(f"/api/tasks/{task['id']}/steps/step-clean/rerun")
    assert rerun_resp.status_code == 200
    payload = rerun_resp.json()["job"]["payload"]
    assert payload["data_files"] == [str((tmp_path / "data" / "exp.csv").resolve())]
    assert payload["model"] == "gpt-custom"
    assert payload["provider"] == "openai"
    assert payload["source_session_id"] == "20260101_120000_chat"
    assert payload["rerun_step"] == "step-clean"
