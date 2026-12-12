"""测试分析运行留存（诊断报告遗留项 ②）。

覆盖三条红线：
1. 内容寻址留存：同代码只落一个文件、不同代码各自成文；
2. 失败执行**不得**记成可复现运行；
3. 留存与落账都是旁路——store 缺失/畸形/抛错时工具调用必须照常返回。
"""

from __future__ import annotations

import hashlib

import pytest

from research_assistant.runtime import PlatformStore
from research_assistant.tools.analysis_capture import (
    execution_succeeded,
    persist_analysis_script,
    record_analysis_run,
)
from research_assistant.tools.registry import ToolRegistry


def _sha8(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()[:8]


class TestPersistAnalysisScript:
    def test_writes_content_addressed_path(self, tmp_path):
        code = "print('analysis')\n"
        path = persist_analysis_script(code, tmp_path)

        assert path == tmp_path / "scripts" / f"analysis_{_sha8(code)}.py"
        assert path.is_file()
        assert path.read_text(encoding="utf-8") == code

    def test_same_code_is_deduplicated(self, tmp_path):
        code = "print('same')\n"
        first = persist_analysis_script(code, tmp_path)
        second = persist_analysis_script(code, tmp_path)

        assert first == second
        assert len(list((tmp_path / "scripts").iterdir())) == 1

    def test_different_code_produces_different_files(self, tmp_path):
        a = persist_analysis_script("print(1)\n", tmp_path)
        b = persist_analysis_script("print(2)\n", tmp_path)

        assert a != b
        assert a.read_text(encoding="utf-8") == "print(1)\n"
        assert b.read_text(encoding="utf-8") == "print(2)\n"
        assert len(list((tmp_path / "scripts").iterdir())) == 2

    def test_hash_collision_does_not_overwrite(self, tmp_path, monkeypatch):
        """同名不同内容（理论碰撞）必须退避，不能覆盖旧脚本。"""
        import research_assistant.tools.analysis_capture as capture

        monkeypatch.setattr(capture, "_code_sha256", lambda code: "deadbeef" + "0" * 56)

        first = persist_analysis_script("print('one')\n", tmp_path)
        second = persist_analysis_script("print('two')\n", tmp_path)

        assert first.name == "analysis_deadbeef.py"
        assert second.name == "analysis_deadbeef_1.py"
        assert first.read_text(encoding="utf-8") == "print('one')\n"
        assert second.read_text(encoding="utf-8") == "print('two')\n"


class TestRecordAnalysisRun:
    def test_failed_execution_is_recorded_as_failed(self, tmp_path):
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        project = store.ensure_project(tmp_path)
        script = persist_analysis_script("raise SystemExit(1)\n", tmp_path)

        result = record_analysis_run(
            store=store,
            project_id=project["id"],
            script_path=script,
            code="raise SystemExit(1)\n",
            succeeded=False,
        )

        assert result is not None
        assert result["status"] == "failed"
        assert result["exit_code"] == 1
        runs = store.list_analysis_runs(project["id"])
        assert len(runs) == 1
        assert runs[0]["status"] == "failed"

    def test_successful_run_is_recorded_with_real_script(self, tmp_path):
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        project = store.ensure_project(tmp_path)
        code = "print(42)\n"
        script = persist_analysis_script(code, tmp_path)

        record = record_analysis_run(
            store=store,
            project_id=project["id"],
            script_path=script,
            code=code,
            succeeded=True,
        )

        assert record is not None
        runs = store.list_analysis_runs(project["id"])
        assert len(runs) == 1
        assert runs[0]["script_path"] == str(script)
        assert runs[0]["script_sha256"], "script_sha256 不能为空——复现靠它判定同源"
        from pathlib import Path

        assert Path(runs[0]["script_path"]).is_file()

    def test_missing_store_is_a_noop(self, tmp_path):
        script = persist_analysis_script("print(1)\n", tmp_path)
        assert record_analysis_run(
            store=None, project_id="p", script_path=script, code="print(1)\n", succeeded=True,
        ) is None
        assert record_analysis_run(
            store=None, project_id=None, script_path=script, code="print(1)\n", succeeded=True,
        ) is None

    def test_store_without_api_is_a_noop(self, tmp_path):
        class Dumb:
            pass

        script = persist_analysis_script("print(1)\n", tmp_path)
        assert record_analysis_run(
            store=Dumb(), project_id="p", script_path=script, code="print(1)\n", succeeded=True,
        ) is None

    def test_store_failure_never_raises(self, tmp_path):
        class Exploding:
            def create_analysis_run(self, **kwargs):
                raise RuntimeError("db gone")

        script = persist_analysis_script("print(1)\n", tmp_path)
        assert record_analysis_run(
            store=Exploding(), project_id="p", script_path=script,
            code="print(1)\n", succeeded=True,
        ) is None


class TestSuccessConvention:
    @pytest.mark.parametrize(
        ("result", "expected"),
        [
            ("42", True),
            ("(no output)", True),
            ("Error executing run_python: boom", False),
            ("Exit code: 1\ntraceback", False),
        ],
    )
    def test_matches_display_convention(self, result, expected):
        assert execution_succeeded(result) is expected


class TestRegistryCapture:
    @pytest.fixture()
    def harness(self, tmp_path):
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        project = store.ensure_project(tmp_path)
        registry = ToolRegistry(
            work_dir=str(tmp_path),
            artifact_store=store,
            analysis_project_id=project["id"],
        )
        return store, project, registry

    async def test_successful_run_persists_script_and_record(self, tmp_path, harness):
        store, project, registry = harness

        result = await registry.execute(
            "run_python", {"code": "print(42)", "cwd": str(tmp_path)},
        )

        assert "42" in result
        scripts = list((tmp_path / "scripts").glob("analysis_*.py"))
        assert len(scripts) == 1
        assert scripts[0].read_text(encoding="utf-8") == "print(42)"

        runs = store.list_analysis_runs(project["id"])
        assert len(runs) == 1
        assert runs[0]["script_path"] == str(scripts[0])

    async def test_failed_run_records_nothing(self, tmp_path, harness):
        store, project, registry = harness

        result = await registry.execute("run_python", {"code": "raise SystemExit(1)"})

        assert result.startswith("Exit code: ")
        assert store.list_analysis_runs(project["id"]) == []

    async def test_bash_never_records_analysis_run(self, tmp_path, harness):
        store, project, registry = harness

        await registry.execute("bash", {"command": "echo bash_only"})

        assert store.list_analysis_runs(project["id"]) == []
        assert not (tmp_path / "scripts").exists()

    async def test_without_artifact_store_nothing_is_captured(self, tmp_path):
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        project = store.ensure_project(tmp_path)
        registry = ToolRegistry(work_dir=str(tmp_path), analysis_project_id=project["id"])

        result = await registry.execute("run_python", {"code": "print(7)"})

        assert "7" in result
        assert store.list_analysis_runs(project["id"]) == []

    async def test_store_failure_does_not_break_execution(self, tmp_path):
        class Exploding:
            def upsert_artifact(self, *args, **kwargs):
                return True

            def create_analysis_run(self, **kwargs):
                raise RuntimeError("db gone")

        registry = ToolRegistry(
            work_dir=str(tmp_path),
            artifact_store=Exploding(),
            analysis_project_id="p",
        )

        result = await registry.execute("run_python", {"code": "print(11)"})

        assert "11" in result
        assert not result.startswith("Error")


class TestAnalysisRunConfirmationGate:
    """POST /api/analysis/runs/start 与 /rerun 必须要求显式确认门控。"""

    def _make_app(self, tmp_path):
        from fastapi import FastAPI

        from research_assistant.web.routes import router as api_router

        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        project = store.ensure_project(tmp_path)
        app = FastAPI()
        app.include_router(api_router, prefix="/api")
        app.state.platform_store = store
        app.state.project = project
        app.state.cwd = tmp_path
        app.state.output_folder = tmp_path / "writing_outputs"
        app.state.output_folder.mkdir(parents=True, exist_ok=True)
        return app, store, project["id"]

    def test_start_and_rerun_reject_unconfirmed_with_400(self, tmp_path):
        from fastapi.testclient import TestClient

        app, store, pid = self._make_app(tmp_path)
        script = tmp_path / "calc.py"
        script.write_text("print('hi')\n", encoding="utf-8")
        existing = store.create_analysis_run(project_id=pid, script_path=str(script))

        with TestClient(app) as client:
            r_start = client.post("/api/analysis/runs/start", json={"script_path": "calc.py"})
            assert r_start.status_code == 400
            assert "确认" in r_start.json()["detail"]

            r_start_false = client.post(
                "/api/analysis/runs/start",
                json={"script_path": "calc.py", "confirm": False},
            )
            assert r_start_false.status_code == 400

            r_rerun = client.post(f"/api/analysis/runs/{existing['id']}/rerun")
            assert r_rerun.status_code == 400
            assert "确认" in r_rerun.json()["detail"]

            # No new run rows created when rejected
            assert len(store.list_analysis_runs(pid)) == 1

    def test_start_and_rerun_accept_confirm_body_or_header(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        from fastapi.testclient import TestClient

        import research_assistant.web.routes as routes_mod

        app, store, pid = self._make_app(tmp_path)
        script = tmp_path / "calc.py"
        script.write_text("print('ok')\n", encoding="utf-8")
        existing = store.create_analysis_run(project_id=pid, script_path=str(script))

        async def _fake_run(*, script, cwd, env, timeout):
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")

        monkeypatch.setattr(routes_mod, "_run_reproduce_script", _fake_run)

        with TestClient(app) as client:
            r1 = client.post(
                "/api/analysis/runs/start",
                json={"script_path": "calc.py", "confirm": True},
            )
            assert r1.status_code == 200, r1.text
            assert r1.json()["status"] == "queued"

            r2 = client.post(
                f"/api/analysis/runs/{existing['id']}/rerun",
                headers={"X-RA-Confirmed": "1"},
            )
            assert r2.status_code == 200, r2.text
            assert r2.json()["status"] == "queued"
