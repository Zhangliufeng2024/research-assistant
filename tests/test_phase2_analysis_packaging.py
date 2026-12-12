"""Phase 2 regression tests for analysis capture isolation, rerun storage, and packaging."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from research_assistant.runtime import PlatformStore
from research_assistant.tools.registry import ToolRegistry, _snapshot_exec_outputs

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from research_assistant.web.routes import router as api_router  # noqa: E402


class _StubExecProvider:
    """Minimal exec provider that executes inline file writes without spawning subprocesses."""

    def __init__(self, output_file: str | None = None, content: str = "ok") -> None:
        self.output_file = output_file
        self.content = content

    async def run_bash(self, command: str, timeout: int, cwd: str) -> str:
        return "bash-ok"

    async def run_python(
        self, code: str, timeout: int, cwd: str, workspace_root: str | None = None,
    ) -> str:
        if self.output_file:
            target = Path(cwd) / self.output_file
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(self.content, encoding="utf-8")
        return "python-ok"


class TestAnalysisCaptureGuards:
    @pytest.mark.asyncio
    async def test_run_python_without_analysis_project_id_does_not_persist_script(
        self, tmp_path: Path,
    ) -> None:
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        project = store.ensure_project(tmp_path)
        registry = ToolRegistry(
            work_dir=str(tmp_path),
            exec_provider=_StubExecProvider(),
            artifact_store=store,
            analysis_project_id=None,
        )

        result = await registry.execute("run_python", {"code": "print(1)\n"})

        assert result == "python-ok"
        assert not (tmp_path / "scripts").exists()
        assert store.list_analysis_runs(project["id"]) == []
        assert registry.version_store.list() == []

    @pytest.mark.asyncio
    async def test_captured_analysis_script_is_excluded_from_version_store(
        self, tmp_path: Path,
    ) -> None:
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        project = store.ensure_project(tmp_path)
        registry = ToolRegistry(
            work_dir=str(tmp_path),
            exec_provider=_StubExecProvider(output_file="out.txt", content="data"),
            artifact_store=store,
            analysis_project_id=project["id"],
        )

        result = await registry.execute("run_python", {"code": "print(2)\n"})

        assert "python-ok" in result
        scripts = list((tmp_path / "scripts").glob("analysis_*.py"))
        assert len(scripts) == 1
        assert len(store.list_analysis_runs(project["id"])) == 1

        recorded_paths = {item["path"] for item in registry.version_store.list()}
        assert recorded_paths == {"out.txt"}

    def test_snapshot_exec_outputs_excludes_only_internal_analysis_scripts(
        self, tmp_path: Path,
    ) -> None:
        scripts_dir = tmp_path / "scripts"
        scripts_dir.mkdir()
        (scripts_dir / "analysis_deadbeef.py").write_text("print(1)\n", encoding="utf-8")
        (scripts_dir / "helper.py").write_text("print(2)\n", encoding="utf-8")
        (tmp_path / "analysis_user.py").write_text("print(3)\n", encoding="utf-8")

        snap, stats = _snapshot_exec_outputs([tmp_path], tmp_path)
        captured_names = {p.relative_to(tmp_path).as_posix() for p in snap}

        assert captured_names == {"scripts/helper.py", "analysis_user.py"}
        assert stats.exec_scripts_skipped == 1
        assert stats.files_captured == 2
        assert stats.has_gaps is False


def _wait_analysis_terminal(
    store: PlatformStore, project_id: str, run_id: str, timeout: float = 30.0,
) -> dict:
    deadline = time.monotonic() + timeout
    row = None
    while time.monotonic() < deadline:
        rows = store.list_analysis_runs(project_id, limit=500)
        row = next((item for item in rows if item.get("id") == run_id), None)
        if row and row.get("status") in {"complete", "failed"}:
            return row
        time.sleep(0.05)
    raise AssertionError(f"Analysis run did not reach terminal state: {row}")


class TestReproduceAnalysisLocation:
    def test_rerun_writes_to_dot_ra_and_not_listed_in_paper_runs(
        self, tmp_path: Path,
    ) -> None:
        out_folder = tmp_path / "writing_outputs"
        out_folder.mkdir(parents=True)

        script = tmp_path / "scripts" / "analysis_12345678.py"
        script.parent.mkdir(parents=True)
        script.write_text(
            "import os\n"
            "from pathlib import Path\n"
            "out = Path(os.environ['RA_ANALYSIS_OUTPUT_DIR'])\n"
            "(out / 'summary.txt').write_text('repro-ok', encoding='utf-8')\n"
            "print('done')\n",
            encoding="utf-8",
        )

        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        project = store.ensure_project(tmp_path)
        original = store.create_analysis_run(
            project_id=project["id"], script_path=str(script),
        )

        app = FastAPI()
        app.include_router(api_router, prefix="/api")
        app.state.platform_store = store
        app.state.project = project
        app.state.cwd = tmp_path
        app.state.output_folder = out_folder
        app.state.model = "test-model"

        with TestClient(app) as client:
            resp = client.post(
                f"/api/analysis/runs/{original['id']}/rerun",
                json={"confirm": True},
            )
            assert resp.status_code == 200, resp.text
            fresh_id = resp.json()["run"]["id"]
            row = _wait_analysis_terminal(store, project["id"], fresh_id)
            runs_resp = client.get("/api/runs")

        assert row["status"] == "complete"
        expected_dir = tmp_path / ".ra" / "analysis_runs" / fresh_id
        assert (expected_dir / "summary.txt").read_text(encoding="utf-8") == "repro-ok"
        assert row["outputs"]["artifact_dir"] == f".ra/analysis_runs/{fresh_id}"
        assert not (out_folder / "analysis-runs").exists()
        assert runs_resp.status_code == 200
        assert runs_resp.json() == []


class TestBuildPackagingExcludes:
    def test_scipy_is_not_excluded_in_build_spec(self) -> None:
        import build as build_mod

        assert "scipy" not in build_mod.EXCLUDES
        assert "cv2" in build_mod.EXCLUDES
        assert os.path.basename(build_mod.__file__) == "build.py"
