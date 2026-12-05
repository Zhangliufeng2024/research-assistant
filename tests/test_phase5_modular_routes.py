"""Phase 5 regression tests for modularized web route sub-routers."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from research_assistant.runtime import PlatformStore  # noqa: E402
from research_assistant.web import routes, routes_analysis, routes_papers  # noqa: E402


def _route_signatures(router_or_app, prefix: str = "") -> set[tuple[str, frozenset[str]]]:
    sigs: set[tuple[str, frozenset[str]]] = set()
    for route in router_or_app.routes:
        included = getattr(route, "original_router", None)
        if included is not None:
            ctx = getattr(route, "include_context", None)
            sub_prefix = prefix + (getattr(ctx, "prefix", "") or "")
            sigs |= _route_signatures(included, prefix=sub_prefix)
            continue
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", None)
        if path and methods:
            sigs.add((f"{prefix}{path}", frozenset(methods)))
    return sigs


class TestModularRoutesStructure:
    def test_subrouters_import_cleanly_in_isolation(self) -> None:
        """Importing sub-routers before routes.py must not trigger circular imports."""
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import research_assistant.web.routes_analysis as ra; "
                    "import research_assistant.web.routes_papers as rp; "
                    "assert len(ra.router.routes) > 0 and len(rp.router.routes) > 0"
                ),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr

    def test_paper_and_analysis_routes_registered_on_main_router(self) -> None:
        main_sigs = _route_signatures(routes.router)
        paper_sigs = _route_signatures(routes_papers.router)
        analysis_sigs = _route_signatures(routes_analysis.router)

        expected_paper = {
            ("/papers", frozenset({"GET"})),
            ("/runs", frozenset({"GET"})),
            ("/runs/{run_name}/events", frozenset({"GET"})),
            ("/papers/{paper_name}", frozenset({"GET"})),
            ("/papers/{paper_name}/files/{file_path:path}", frozenset({"GET"})),
            ("/papers/{paper_name}/export", frozenset({"GET"})),
            ("/papers/{paper_name}", frozenset({"DELETE"})),
        }
        expected_analysis = {
            ("/analysis/runs", frozenset({"GET"})),
            ("/analysis/environment", frozenset({"GET"})),
            ("/analysis/runs/compare", frozenset({"GET"})),
            ("/analysis/runs", frozenset({"POST"})),
            ("/analysis/runs/{run_id}", frozenset({"PATCH"})),
            ("/analysis/runs/{run_id}/evidence", frozenset({"POST"})),
            ("/analysis/runs/{run_id}/rerun", frozenset({"POST"})),
        }

        app = FastAPI()
        app.include_router(routes.router, prefix="/api")
        app_sigs = _route_signatures(app)

        assert expected_paper <= paper_sigs
        assert expected_paper <= main_sigs
        assert expected_analysis <= analysis_sigs
        assert expected_analysis <= main_sigs
        assert {(f"/api{p}", m) for p, m in expected_paper} <= app_sigs
        assert {(f"/api{p}", m) for p, m in expected_analysis} <= app_sigs

    def test_backward_compatible_reexports_on_routes(self) -> None:
        paper_symbols = (
            "DEFAULT_TAIL_EVENTS",
            "MAX_TAIL_EVENTS",
            "_EXPORT_SKIP_DIRS",
            "_EXPORT_SENSITIVE_PREFIXES",
            "_EXPORT_SENSITIVE_SUFFIXES",
            "_content_disposition",
            "_is_sensitive_export_path",
            "_paper_summary",
            "_safe_run_dir",
            "_run_summary",
            "_parse_events_file",
            "_build_paper_export_bytes",
            "_rel",
        )
        for name in paper_symbols:
            assert getattr(routes, name) is getattr(routes_papers, name), name

        analysis_symbols = (
            "_is_frozen",
            "_ScriptResult",
            "_frozen_reproduce_bootstrap",
            "_run_reproduce_script_frozen",
            "_run_reproduce_script",
            "_reproduce_analysis",
        )
        for name in analysis_symbols:
            assert getattr(routes, name) is getattr(routes_analysis, name), name

    def test_routes_line_count_decreased_meaningfully(self) -> None:
        web_dir = Path(routes.__file__).resolve().parent
        routes_lines = len((web_dir / "routes.py").read_text(encoding="utf-8").splitlines())
        papers_lines = len((web_dir / "routes_papers.py").read_text(encoding="utf-8").splitlines())
        analysis_lines = len((web_dir / "routes_analysis.py").read_text(encoding="utf-8").splitlines())

        # Original routes.py was ~2556 lines; extracting papers & analysis removes >700 lines.
        assert routes_lines < 2000, f"routes.py still too large: {routes_lines} lines"
        assert papers_lines >= 250
        assert analysis_lines >= 250

    def test_subrouter_endpoints_work_through_main_router(self, tmp_path: Path) -> None:
        out = tmp_path / "writing_outputs"
        paper_dir = out / "20260101_000000_demo"
        (paper_dir / "drafts").mkdir(parents=True)
        (paper_dir / "drafts" / "draft.tex").write_text("\\title{Demo}\nHello world", encoding="utf-8")

        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        project = store.ensure_project(tmp_path)

        app = FastAPI()
        app.include_router(routes.router, prefix="/api")
        app.state.output_folder = out
        app.state.cwd = tmp_path
        app.state.platform_store = store
        app.state.project = project

        client = TestClient(app)

        papers_resp = client.get("/api/papers")
        assert papers_resp.status_code == 200
        assert [p["name"] for p in papers_resp.json()] == ["20260101_000000_demo"]

        runs_resp = client.get("/api/runs")
        assert runs_resp.status_code == 200
        assert [r["name"] for r in runs_resp.json()] == ["20260101_000000_demo"]

        env_resp = client.get("/api/analysis/environment")
        assert env_resp.status_code == 200
        assert "environment" in env_resp.json()

        create_resp = client.post("/api/analysis/runs", json={"parameters": {"seed": 42}})
        assert create_resp.status_code == 200
        run_id = create_resp.json()["id"]

        list_resp = client.get("/api/analysis/runs")
        assert list_resp.status_code == 200
        assert any(item["id"] == run_id for item in list_resp.json())
