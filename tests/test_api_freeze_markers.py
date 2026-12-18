"""V2 阶段 4-2（T7）：悬空/冻结 API 标记回归测试。

验证以下前端暂无消费者的端点按「非破坏性冻结」方案保留，行为不变，
且成功响应附带 ``X-RA-API-Status`` 头、OpenAPI summary 带 ``[internal]`` / ``[experimental]``：
- 审阅中心 7 个端点（routes_reviews.py）：internal；
- 任务 Agent roster、节点 skip/takeover（routes.py）：experimental；
- POST /api/project/import（routes_export.py）：experimental；
- GET /api/research/overview（routes_rebuttal.py）：internal。
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from research_assistant.runtime import PlatformStore  # noqa: E402
from research_assistant.web.routes import router as api_router  # noqa: E402


def _make_app(tmp_path: Path):
    out = tmp_path / "writing_outputs"
    out.mkdir(parents=True, exist_ok=True)
    app = FastAPI()
    app.include_router(api_router, prefix="/api")
    app.state.model = "test-model"
    app.state.output_folder = out
    app.state.cwd = tmp_path
    app.state.active_tasks = {}
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    app.state.platform_store = store
    app.state.project = project
    return app, store, project


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_reviews_endpoints_marked_internal(tmp_path: Path):
    app, _store, _project = _make_app(tmp_path)
    with TestClient(app) as client:
        resp = client.get("/api/artifacts/reviews")
        assert resp.status_code == 200
        assert resp.headers["X-RA-API-Status"] == "internal"

        created = client.post("/api/artifacts/reviews", json={"artifact_path": "draft.md"})
        assert created.status_code == 200
        assert created.headers["X-RA-API-Status"] == "internal"

        missing = client.get("/api/artifacts/reviews/not-exist")
        assert missing.status_code == 404

    schema = app.openapi()
    review_ops = [
        ("get", "/api/artifacts/reviews"),
        ("post", "/api/artifacts/reviews"),
        ("get", "/api/artifacts/reviews/{review_id}"),
        ("get", "/api/artifacts/reviews/{review_id}/provenance"),
        ("get", "/api/artifacts/reviews/{review_id}/preview"),
        ("get", "/api/artifacts/reviews/{review_id}/diff"),
        ("post", "/api/artifacts/reviews/{review_id}/request-changes"),
    ]
    for method, path in review_ops:
        summary = schema["paths"][path][method]["summary"]
        assert summary.startswith("[internal]"), f"{method.upper()} {path}: {summary}"


def test_agents_and_step_controls_marked_experimental(tmp_path: Path):
    app, store, project = _make_app(tmp_path)
    task = store.create_task(
        task_id="t-freeze",
        project_id=project["id"],
        query="q",
        mode="pipeline",
        output_dir=str(tmp_path / "writing_outputs" / "run1"),
    )
    store.update_task(task["id"], status="failed")
    store.create_steps(task["id"], [
        {"id": "step-a", "title": "A", "status": "failed"},
        {"id": "step-b", "title": "B", "status": "failed"},
    ])

    with TestClient(app) as client:
        agents = client.get(f"/api/tasks/{task['id']}/agents")
        assert agents.status_code == 200
        assert agents.headers["X-RA-API-Status"] == "experimental"
        assert [a["agent_id"] for a in agents.json()["agents"]] == ["step-a", "step-b"]

        skip = client.post(f"/api/tasks/{task['id']}/steps/step-a/skip")
        assert skip.status_code == 200
        assert skip.headers["X-RA-API-Status"] == "experimental"
        assert skip.json()["status"] == "skipped"

        takeover = client.post(f"/api/tasks/{task['id']}/steps/step-b/takeover")
        assert takeover.status_code == 200
        assert takeover.headers["X-RA-API-Status"] == "experimental"
        assert takeover.json()["status"] == "done"

    schema = app.openapi()
    for method, path in [
        ("get", "/api/tasks/{task_id}/agents"),
        ("post", "/api/tasks/{task_id}/steps/{step_id}/skip"),
        ("post", "/api/tasks/{task_id}/steps/{step_id}/takeover"),
    ]:
        summary = schema["paths"][path][method]["summary"]
        assert summary.startswith("[experimental]"), f"{method.upper()} {path}: {summary}"


def test_project_import_marked_experimental(tmp_path: Path):
    app, _store, _project = _make_app(tmp_path)
    pkg = _make_zip({"workspace/hello.txt": b"ok"})
    with TestClient(app) as client:
        resp = client.post(
            "/api/project/import",
            content=pkg,
            headers={"content-type": "application/zip"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.headers["X-RA-API-Status"] == "experimental"
    assert (tmp_path / "hello.txt").read_bytes() == b"ok"

    schema = app.openapi()
    assert schema["paths"]["/api/project/import"]["post"]["summary"].startswith("[experimental]")


def test_research_overview_marked_internal(tmp_path: Path):
    app, _store, _project = _make_app(tmp_path)
    with TestClient(app) as client:
        resp = client.get("/api/research/overview")
        assert resp.status_code == 200
        assert resp.headers["X-RA-API-Status"] == "internal"
        assert resp.json()["counts"] == {"tasks": 0, "rebuttals": 0}

    schema = app.openapi()
    assert schema["paths"]["/api/research/overview"]["get"]["summary"].startswith("[internal]")
