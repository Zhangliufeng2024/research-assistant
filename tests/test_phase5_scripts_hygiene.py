"""Hygiene and Phase-5 selector regression tests for scripts/."""

from __future__ import annotations

import ast
import importlib.util
import sys
import threading
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO / "scripts"
E2E_SCRIPTS = (
    SCRIPTS_DIR / "e2e_research_os.py",
    SCRIPTS_DIR / "e2e_smoke_r14.py",
    SCRIPTS_DIR / "e2e_smoke_r16.py",
)


def _load_smoke_live():
    path = SCRIPTS_DIR / "smoke_live.py"
    spec = importlib.util.spec_from_file_location("smoke_live_test_import", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_smoke_live_imports_without_side_effects(monkeypatch: pytest.MonkeyPatch) -> None:
    """Importing scripts/smoke_live.py must not start uvicorn or make HTTP calls."""
    import uvicorn

    def _forbid(*_args, **_kwargs):
        raise AssertionError("side effect executed during import of scripts/smoke_live.py")

    monkeypatch.setattr(uvicorn, "Server", _forbid)
    monkeypatch.setattr(urllib.request, "urlopen", _forbid)
    monkeypatch.setattr(threading, "Thread", _forbid)
    sys.modules.pop("smoke_live_test_import", None)

    mod = _load_smoke_live()
    assert callable(getattr(mod, "main", None))


def test_smoke_live_main_returns_1_on_failure_and_stops_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """main() must return 1 when checks fail and set server.should_exit = True in finally."""
    mod = _load_smoke_live()

    class _FakeServer:
        def __init__(self, _config):
            self.started = True
            self.should_exit = False

        def run(self) -> None:
            return None

    fake_server_holder: list[_FakeServer] = []

    def _make_server(config):
        srv = _FakeServer(config)
        fake_server_holder.append(srv)
        return srv

    monkeypatch.setattr(mod, "create_app", lambda: object())
    monkeypatch.setattr(mod.uvicorn, "Server", _make_server)
    monkeypatch.setattr(mod.uvicorn, "Config", lambda *args, **kwargs: SimpleNamespace())

    def _failing_urlopen(*_args, **_kwargs):
        raise OSError("no live server")

    monkeypatch.setattr(mod.urllib.request, "urlopen", _failing_urlopen)

    exit_code = mod.main()
    assert exit_code == 1
    assert len(fake_server_holder) == 1
    assert fake_server_holder[0].should_exit is True


@pytest.mark.parametrize(
    "script_path",
    [SCRIPTS_DIR / "smoke_live.py", SCRIPTS_DIR / "e2e_common.py", *E2E_SCRIPTS],
    ids=lambda p: p.name,
)
def test_scripts_valid_python_ast(script_path: Path) -> None:
    source = script_path.read_text(encoding="utf-8")
    ast.parse(source, filename=str(script_path))


def test_e2e_common_exposes_shared_helpers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    common_path = SCRIPTS_DIR / "e2e_common.py"
    text = common_path.read_text(encoding="utf-8")
    assert 'os.environ.get("EDGE_EXE")' in text
    assert "def find_browser_executable" in text
    assert "def extract_api_token" in text

    spec = importlib.util.spec_from_file_location("e2e_common_test_import", common_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    fake_edge = tmp_path / "msedge.exe"
    fake_edge.write_bytes(b"")
    monkeypatch.setenv("EDGE_EXE", str(fake_edge))
    assert mod.find_browser_executable() == str(fake_edge)

    class _FakeResp:
        ok = True

        def text(self) -> str:
            return '<script>window.__RA_API_TOKEN__ = "tok-123";</script>'

    class _FakePage:
        request = SimpleNamespace(get=lambda *_a, **_kw: _FakeResp())

    assert mod.extract_api_token(_FakePage(), "http://127.0.0.1:8000") == "tok-123"


@pytest.mark.parametrize("script_path", E2E_SCRIPTS, ids=lambda p: p.name)
def test_e2e_scripts_have_no_stale_phase5_selectors_or_env(script_path: Path) -> None:
    text = script_path.read_text(encoding="utf-8")
    assert "div.w-60.bg-canvas" not in text
    assert "RA_RESEARCH_OS" not in text
    assert "ProjectHomeView" not in text
    assert "e2e_common" in text
    assert "def _find_browser_executable" not in text
    assert "def _extract_api_token" not in text
    assert "aside nav a, aside nav button" in text


def test_e2e_research_os_routes_export_to_library() -> None:
    text = (SCRIPTS_DIR / "e2e_research_os.py").read_text(encoding="utf-8")
    assert "/#/library" in text
    assert "导出研究归档包" in text
    assert "确认执行" in text
    assert 'get_by_role("link", name="导出研究包"' not in text


@pytest.mark.parametrize(
    "script_name",
    ["e2e_smoke_r14.py", "e2e_smoke_r16.py"],
)
def test_mock_e2e_scripts_use_lock_flush_and_current_session_aside(script_name: str) -> None:
    text = (SCRIPTS_DIR / script_name).read_text(encoding="utf-8")
    assert "threading.Lock()" in text
    assert "self.wfile.flush()" in text
    assert 'aside[aria-label="会话列表"]' in text
    assert 'NAV_LABELS = ["对话", "任务", "资料"]' in text


def test_e2e_smoke_r16_checks_res_ok_before_json() -> None:
    text = (SCRIPTS_DIR / "e2e_smoke_r16.py").read_text(encoding="utf-8")
    assert ".ok" in text
    # Every res*.json() call must be guarded by a preceding res*.ok assertion.
    assert "assert res.ok" in text
    assert "assert res2.ok" in text
