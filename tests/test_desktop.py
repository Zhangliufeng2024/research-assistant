"""Tests for research_assistant.desktop — 入口防线（R12 P1/A5）。

只测可导入的纯逻辑（工作区参数分类），不启动窗口/服务。
模块顶部无 tkinter/webview 依赖，import 安全。
"""

from research_assistant.desktop import (
    DesktopBridge,
    SingleInstanceLock,
    _graceful_shutdown_server,
    acquire_single_instance_lock,
    mutex_name_for_workspace,
    workspace_arg_error,
)


class TestWorkspaceArgError:
    def test_existing_directory_ok(self, tmp_path):
        assert workspace_arg_error(str(tmp_path)) is None

    def test_nonexistent_path_generic_message(self, tmp_path):
        missing = tmp_path / "no_such_dir"
        msg = workspace_arg_error(str(missing))
        assert msg is not None
        assert "目录不存在" in msg
        assert str(missing) in msg

    def test_file_argument_gets_targeted_guidance(self, tmp_path):
        """目标机事故的直接症状：脚本把 .py 文件当工作区参数传进来——
        必须解释 sys.executable 成因并指向 run_python，而非泛泛的目录不存在。"""
        f = tmp_path / "make_fig7.py"
        f.write_text("print('x')", encoding="utf-8")
        msg = workspace_arg_error(str(f))
        assert msg is not None
        assert "文件" in msg
        assert "sys.executable" in msg
        assert "run_python" in msg


class TestDesktopShellOpenGate:
    def test_main_sets_allow_shell_open_default(self):
        """桌面壳受信：main() 应把 RA_ALLOW_SHELL_OPEN 默认置 1
        （dock 的「打开所在文件夹」依赖它；显式设置的用户值不被覆盖）。"""
        import inspect
        import re

        from research_assistant import desktop

        source = inspect.getsource(desktop.main)
        assert re.search(
            r'setdefault\(\s*"RA_ALLOW_SHELL_OPEN",\s*"1"', source
        )


def test_desktop_bridge_routes_native_notifications():
    calls = []
    bridge = DesktopBridge(notifier=lambda message, title: calls.append((title, message)))
    assert bridge.notify("任务完成", "结果已生成", "complete") is True
    assert calls == [("任务完成", "结果已生成")]


def test_desktop_bridge_notification_fallback_is_nonfatal():
    assert DesktopBridge().notify("x", "y") is False


def test_desktop_bridge_truncates_win32_notify_limits():
    calls = []
    bridge = DesktopBridge(notifier=lambda message, title: calls.append((title, message)))
    assert bridge.notify("T" * 100, "M" * 400) is True
    title, msg = calls[0]
    assert len(title) <= 64
    assert len(msg) <= 256


def test_uvicorn_config_safe_with_none_stdio(monkeypatch):
    import sys

    import uvicorn

    from research_assistant.web.app import create_app

    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    cfg = uvicorn.Config(create_app(), host="127.0.0.1", port=0, log_level="warning", log_config=None)
    assert cfg.log_config is None


class TestSingleInstanceAndGracefulShutdown:
    def test_mutex_name_deterministic_and_scoped(self, tmp_path):
        ws_a = tmp_path / "alpha"
        ws_b = tmp_path / "beta"
        ws_a.mkdir()
        ws_b.mkdir()
        name_a1 = mutex_name_for_workspace(ws_a)
        name_a2 = mutex_name_for_workspace(ws_a)
        name_b = mutex_name_for_workspace(ws_b)
        assert name_a1 == name_a2
        assert name_a1 != name_b
        assert name_a1.startswith("Global\\ResearchAssistant_")

    def test_single_instance_lock_blocks_second_acquire_until_released(self, tmp_path):
        ws = tmp_path / "ws"
        ws.mkdir()
        first = acquire_single_instance_lock(ws)
        assert first.acquired is True
        try:
            second = acquire_single_instance_lock(ws)
            assert second.acquired is False
            second.release()
        finally:
            first.release()

        third = acquire_single_instance_lock(ws)
        assert third.acquired is True
        third.release()

    def test_main_exits_cleanly_when_instance_already_running(self, tmp_path, monkeypatch):
        import sys

        from research_assistant import desktop

        ws = tmp_path / "ws"
        ws.mkdir()
        monkeypatch.chdir(ws)
        notified: list[tuple[str, str]] = []
        setup_called = False

        monkeypatch.setattr(sys, "argv", ["research-assistant-desktop", str(ws)])
        monkeypatch.setattr(
            desktop,
            "acquire_single_instance_lock",
            lambda _p: SingleInstanceLock(acquired=False, name="Global\\ResearchAssistant_test"),
        )
        monkeypatch.setattr(desktop, "gui_info", lambda title, msg: notified.append((title, msg)))
        monkeypatch.setattr(
            desktop,
            "setup_logging",
            lambda _p: (_ for _ in ()).throw(AssertionError("must not open desktop.log when locked")),
        )

        rc = desktop.main()
        assert rc == 0
        assert not setup_called
        assert len(notified) == 1
        assert "已在运行" in notified[0][0]

    def test_graceful_shutdown_sets_event_and_forces_if_stuck(self):
        import threading

        class _FakeServer:
            should_exit = False
            force_exit = False

        stuck = threading.Event()
        thread = threading.Thread(target=lambda: stuck.wait(timeout=2.0), daemon=True)
        thread.start()
        stop_ev = threading.Event()
        srv = _FakeServer()
        try:
            _graceful_shutdown_server(srv, thread, shutdown_event=stop_ev, timeout=0.05)
            assert stop_ev.is_set()
            assert srv.should_exit is True
            assert srv.force_exit is True
        finally:
            stuck.set()
            thread.join(timeout=1.0)
