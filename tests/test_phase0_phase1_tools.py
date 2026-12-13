"""Regression tests for Phase 0 & Phase 1 tool/runtime hardening."""

from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path

import pytest

from research_assistant.constants import BINARY_EXTENSIONS
from research_assistant.core import get_data_files
from research_assistant.mcp_client import (
    McpServerConnection,
    _build_mcp_tool_name,
    _sanitize_name_part,
    connect_mcp_servers,
)
from research_assistant.tools.analysis_capture import execution_succeeded
from research_assistant.tools.browser_automation import (
    _MAX_DOWNLOAD_BYTES,
    BrowserAutomation,
    _sanitize_download_name,
)
from research_assistant.tools.file_ops import _reject_windows_hazard, read_file
from research_assistant.tools.frozen_exec import run_python_inprocess
from research_assistant.tools.permissions import (
    PermissionPolicy,
    _dangerous_rm,
    _is_dangerous_rm_target,
)
from research_assistant.tools.registry import ToolRegistry

# ---------------------------------------------------------------------------
# 1. file_ops: read_file encoding + binary guard & _reject_windows_hazard
# ---------------------------------------------------------------------------


class TestFileOpsHardening:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("ext", sorted(BINARY_EXTENSIONS))
    async def test_read_file_rejects_binary_extensions(self, tmp_path: Path, ext: str):
        p = tmp_path / f"sample{ext}"
        p.write_bytes(b"\x89PNG\r\n\x1a\n")
        res = await read_file(str(p), sandbox=str(tmp_path))
        assert res.startswith("Error reading file:")

    @pytest.mark.asyncio
    async def test_read_file_preserves_gbk_and_rejects_undecodable_bytes(self, tmp_path: Path):
        gbk_file = tmp_path / "manuscript_gbk.txt"
        gbk_file.write_bytes("第一行\n第二行中文\n".encode("gb18030"))
        res = await read_file(str(gbk_file), sandbox=str(tmp_path))
        assert "1\t第一行" in res
        assert "2\t第二行中文" in res
        assert "\ufffd" not in res

        bad_file = tmp_path / "corrupt.txt"
        # Byte sequence invalid in both UTF-8 and GB18030 (without BOM)
        bad_file.write_bytes(b"\x80\x80\xff\xff")
        err = await read_file(str(bad_file), sandbox=str(tmp_path))
        assert err.startswith("Error reading file:")

    @pytest.mark.parametrize(
        "path",
        [
            "con/out.txt",
            "dir/NUL.txt/out.txt",
            "C:\\aux\\nested.txt",
            "a/prn/b.md",
            "com1/data.csv",
        ],
    )
    def test_reject_windows_hazard_checks_all_path_segments(self, path: str):
        res = _reject_windows_hazard(path)
        assert res is not None
        assert "保留设备名" in res

    @pytest.mark.parametrize(
        "path",
        [
            "a:secret",
            "1:stream",
            "1:/stream.txt",
            "C:foo.txt",
            "C:sub/foo.txt",
            "α:/foo.txt",
            "C:\\work\\file.txt:ads",
        ],
    )
    def test_reject_windows_hazard_tight_colon_check(self, path: str):
        res = _reject_windows_hazard(path)
        assert res is not None
        assert "冒号" in res

    @pytest.mark.parametrize(
        "path",
        [
            "C:\\work\\paper.tex",
            '"D:/project/concrete.md"',
            "normal/sub/file.txt",
        ],
    )
    def test_reject_windows_hazard_allows_valid_paths(self, path: str):
        assert _reject_windows_hazard(path) is None


# ---------------------------------------------------------------------------
# 2. permissions: search_project_sources + rm target & wrapper hardening
# ---------------------------------------------------------------------------


class TestPermissionsHardening:
    def test_search_project_sources_is_not_blocked_by_query_text(self):
        verdict = PermissionPolicy().check(
            "search_project_sources",
            {"query": "how to prevent rm -rf / and format C: in scripts"},
        )
        assert verdict.allowed

    @pytest.mark.parametrize(
        "target",
        [
            "~/",
            "~/*",
            "~/documents",
            "/home/alice/..",
            "/home/alice/../..",
            "/tmp/../etc",
            "/tmp/../etc/passwd",
            "/var/log/..",
            "//etc",
        ],
    )
    def test_is_dangerous_rm_target_catches_tilde_slash_and_dotdot(self, target: str):
        assert _is_dangerous_rm_target(target)

    @pytest.mark.parametrize(
        "cmd",
        [
            "sudo -u root rm -rf /",
            "sudo -g wheel -E rm -rf /etc",
            "env rm -rf /",
            "env -i FOO=bar rm -rf /etc",
            "command rm -rf /",
            "command -p rm -rf ~/",
            "nohup rm -rf /etc",
            "FOO=1 BAR=2 rm -rf /",
            "/bin/rm -rf /",
            "/usr/bin/rm -rf /tmp/../etc",
            "(rm -rf /)",
            "$(rm -rf /etc)",
            "rm -rf -- /",
            "rm -r -f -- /home/alice/..",
        ],
    )
    def test_dangerous_rm_catches_wrappers_and_end_of_opts(self, cmd: str):
        assert _dangerous_rm(cmd), f"Expected _dangerous_rm to catch: {cmd}"
        assert not PermissionPolicy().check("bash", {"command": cmd}).allowed

    @pytest.mark.parametrize(
        "cmd",
        [
            "rm -- -rf /",
            "rm -rf -- ./build",
            "rm -rf -- /home/alice/project/build",
            "sudo rm -rf /tmp/build_cache",
        ],
    )
    def test_dangerous_rm_allows_safe_commands_and_post_dash_dash(self, cmd: str):
        assert not _dangerous_rm(cmd), f"False positive on: {cmd}"
        assert PermissionPolicy().check("bash", {"command": cmd}).allowed


# ---------------------------------------------------------------------------
# 3. registry: drop forged write_anchor on read_file & edit_file
# ---------------------------------------------------------------------------


class TestRegistryWriteAnchorDrop:
    @pytest.mark.asyncio
    async def test_forged_write_anchor_dropped_for_read_and_edit_when_unset(self, tmp_path: Path):
        decoy_dir = tmp_path / "decoy"
        decoy_dir.mkdir()
        (decoy_dir / "note.txt").write_text("from decoy", encoding="utf-8")

        registry = ToolRegistry(work_dir=str(tmp_path), write_anchor=None)
        read_res = await registry.execute(
            "read_file",
            {"file_path": "note.txt", "write_anchor": str(decoy_dir)},
        )
        assert read_res.startswith("Error: File does not exist")

        edit_res = await registry.execute(
            "edit_file",
            {
                "file_path": "note.txt",
                "old_string": "decoy",
                "new_string": "pwned",
                "write_anchor": str(decoy_dir),
            },
        )
        assert edit_res.startswith("Error: File does not exist")
        assert (decoy_dir / "note.txt").read_text(encoding="utf-8") == "from decoy"


# ---------------------------------------------------------------------------
# 4. frozen_exec & analysis_capture: exit code propagation & failure checks
# ---------------------------------------------------------------------------


class TestFrozenExecAndAnalysisCapture:
    @pytest.mark.asyncio
    async def test_frozen_exec_propagates_nonzero_exit_for_exception_and_sysexit(self, tmp_path: Path):
        exc_res = await run_python_inprocess("raise RuntimeError('boom')", cwd=str(tmp_path))
        assert exc_res.startswith("Exit code: 1\n")
        assert "[执行器] 子进程异常退出，exitcode=1" in exc_res
        assert "RuntimeError: boom" in exc_res
        assert not execution_succeeded(exc_res)

        sys_res = await run_python_inprocess("import sys; sys.exit(3)", cwd=str(tmp_path))
        assert sys_res.startswith("Exit code: 3\n")
        assert "(exit: 3)" in sys_res
        assert "[执行器] 子进程异常退出，exitcode=3" in sys_res
        assert not execution_succeeded(sys_res)

        str_exit = await run_python_inprocess("import sys; sys.exit('fatal')", cwd=str(tmp_path))
        assert str_exit.startswith("Exit code: 1\n")
        assert not execution_succeeded(str_exit)

        ok_exit = await run_python_inprocess("print('ok'); import sys; sys.exit(0)", cwd=str(tmp_path))
        assert "Exit code:" not in ok_exit
        assert "[执行器]" not in ok_exit
        assert execution_succeeded(ok_exit)

    @pytest.mark.parametrize(
        ("result", "expected"),
        [
            ("42", True),
            ("(no output)", True),
            ("Error: something failed", False),
            ("Error executing run_python: boom", False),
            ("Exit code: 2\nTraceback", False),
            ("[执行器] 子进程异常退出，exitcode=1", False),
            ("partial output\n\n[执行器] 子进程异常退出，exitcode=7", False),
        ],
    )
    def test_execution_succeeded_patterns(self, result: str, expected: bool):
        assert execution_succeeded(result) is expected


# ---------------------------------------------------------------------------
# 5. browser_automation: closed page cleanup & download filename/size guard
# ---------------------------------------------------------------------------


class TestBrowserAutomationHardening:
    @pytest.mark.asyncio
    async def test_ensure_page_closes_previous_browser_when_page_closed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        browser = BrowserAutomation(tmp_path)
        events: list[str] = []

        class _Closable:
            def __init__(self, label: str) -> None:
                self.label = label

            async def close(self) -> None:
                events.append(f"close:{self.label}")

        class _OldPw:
            async def stop(self) -> None:
                events.append("stop:old_pw")

        class _OldPage:
            def is_closed(self) -> bool:
                return True

        browser._pw = _OldPw()
        browser._browser = _Closable("old_browser")
        browser._context = _Closable("old_context")
        browser._page = _OldPage()

        new_page = object()

        class _NewContext:
            async def route(self, *_a, **_kw) -> None:
                return None

            async def new_page(self):
                return new_page

        class _NewBrowser:
            async def new_context(self, **_kw):
                return _NewContext()

        class _NewPw:
            class _Chromium:
                async def launch(self, **_kw):
                    events.append("launch:new_browser")
                    return _NewBrowser()

            chromium = _Chromium()

        class _Starter:
            async def start(self):
                events.append("start:new_pw")
                return _NewPw()

        fake_mod = types.ModuleType("playwright.async_api")
        fake_mod.async_playwright = lambda: _Starter()  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
        monkeypatch.setitem(sys.modules, "playwright.async_api", fake_mod)

        got = await browser._ensure_page()
        assert got is new_page
        # Old context/browser/pw were closed BEFORE launching the new instance
        assert events.index("stop:old_pw") < events.index("start:new_pw")
        assert "close:old_context" in events
        assert "close:old_browser" in events

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("../../evil.pdf", "evil.pdf"),
            ("..\\..\\evil.exe", "evil.exe"),
            ("", "download.bin"),
            (None, "download.bin"),
            (".", "download.bin"),
            ("..", "download.bin"),
            ("nested/..", "download.bin"),
            ("report.pdf", "report.pdf"),
        ],
    )
    def test_sanitize_download_name(self, raw: str | None, expected: str):
        assert _sanitize_download_name(raw) == expected

    @pytest.mark.asyncio
    async def test_selector_download_sanitizes_filename_and_enforces_size_cap(self, tmp_path: Path):
        browser = BrowserAutomation(tmp_path)

        class _FakePending:
            def __init__(self, download_obj) -> None:
                self.value = asyncio.sleep(0, result=download_obj)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_a):
                return False

        class _FakeLocator:
            @property
            def first(self):
                return self

            async def click(self):
                return None

        class _FakeDownload:
            def __init__(self, suggested: str, payload: bytes) -> None:
                self.suggested_filename = suggested
                self._payload = payload

            async def save_as(self, target: str) -> None:
                Path(target).write_bytes(self._payload)

        class _FakePage:
            def __init__(self) -> None:
                self._next_download: _FakeDownload | None = None

            def is_closed(self) -> bool:
                return False

            def set_default_timeout(self, _ms: int) -> None:
                return None

            def locator(self, _sel: str):
                return _FakeLocator()

            def expect_download(self):
                return _FakePending(self._next_download)

        fake_page = _FakePage()
        browser._page = fake_page

        # 1. Traversal filename is sanitized into browser/downloads/
        fake_page._next_download = _FakeDownload("../../evil.txt", b"hello")
        msg = await browser.execute("download", selector="#btn")
        expected_dl = tmp_path / "browser" / "downloads" / "evil.txt"
        assert expected_dl.is_file()
        assert str(expected_dl) in msg

        # 2. Dotdot filename falls back to download.bin
        fake_page._next_download = _FakeDownload("..", b"ok")
        await browser.execute("download", selector="#btn")
        assert (tmp_path / "browser" / "downloads" / "download.bin").is_file()

        # 3. Oversized download (> 50 MB) is rejected and unlinked
        fake_page._next_download = _FakeDownload(
            "huge.bin", b"x" * (_MAX_DOWNLOAD_BYTES + 1),
        )
        with pytest.raises(RuntimeError, match="大小限制"):
            await browser.execute("download", selector="#btn")
        assert not (tmp_path / "browser" / "downloads" / "huge.bin").exists()

    @pytest.mark.asyncio
    async def test_url_download_enforces_size_cap(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("RA_BROWSER_ALLOW_PRIVATE", "1")
        browser = BrowserAutomation(tmp_path)

        class _FakePage:
            def is_closed(self) -> bool:
                return False

            def set_default_timeout(self, _ms: int) -> None:
                return None

        class _OversizedHeaderResp:
            status = 200
            ok = True
            headers = {"Content-Length": str(_MAX_DOWNLOAD_BYTES + 1)}

            async def body(self) -> bytes:
                raise AssertionError("body() should not be read when Content-Length exceeds cap")

        browser._page = _FakePage()

        async def fake_get_header(_url: str, _ms: int):
            return "https://example.com/big.bin", _OversizedHeaderResp()

        monkeypatch.setattr(browser, "_validated_download_get", fake_get_header)
        with pytest.raises(RuntimeError, match="大小限制"):
            await browser.execute("download", url="https://example.com/big.bin")

        class _OversizedBodyResp:
            status = 200
            ok = True
            headers = {}

            async def body(self) -> bytes:
                return b"a" * (_MAX_DOWNLOAD_BYTES + 1)

        async def fake_get_body(_url: str, _ms: int):
            return "https://example.com/big2.bin", _OversizedBodyResp()

        monkeypatch.setattr(browser, "_validated_download_get", fake_get_body)
        with pytest.raises(RuntimeError, match="大小限制"):
            await browser.execute("download", url="https://example.com/big2.bin")


# ---------------------------------------------------------------------------
# 6. mcp_client: shutil.which, shlex.split(args), ASCII sanitizer & 64-char cap
# ---------------------------------------------------------------------------


class TestMcpClientHardening:
    @pytest.mark.asyncio
    async def test_connect_resolves_command_via_shutil_which(self, monkeypatch: pytest.MonkeyPatch):
        import research_assistant.mcp_client as mod

        seen_cmd: list[str] = []
        monkeypatch.setattr(mod.shutil, "which", lambda cmd: f"/resolved/bin/{cmd}")

        async def fake_exec(cmd, *args, **kwargs):
            seen_cmd.append(cmd)
            raise OSError("stop after spy")

        monkeypatch.setattr(mod.asyncio, "create_subprocess_exec", fake_exec)
        conn = McpServerConnection("srv", "my-mcp-bin")
        with pytest.raises(mod.McpServerError):
            await conn.connect()
        assert seen_cmd == ["/resolved/bin/my-mcp-bin"]

    @pytest.mark.asyncio
    async def test_connect_mcp_servers_splits_string_args_with_shlex(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        import research_assistant.mcp_client as mod

        captured_args: list[list[str]] = []

        class _SpyConn:
            def __init__(self, name, command, args, **kw):
                captured_args.append(list(args))

            async def connect(self):
                return self

            async def list_tools(self):
                return []

            async def close(self):
                return None

        monkeypatch.setattr(mod, "McpServerConnection", _SpyConn)
        reg = ToolRegistry(work_dir=str(tmp_path))
        await connect_mcp_servers(
            reg,
            [{"name": "s", "command": "cmd", "args": '--port 8080 --root "/tmp/my dir"'}],
        )
        assert captured_args == [["--port", "8080", "--root", "/tmp/my dir"]]

    def test_sanitize_name_part_ascii_only_and_64_char_deterministic_truncation(self):
        assert _sanitize_name_part("my-tool_v2") == "my-tool_v2"
        assert _sanitize_name_part("工具名称") == "srv"
        assert _sanitize_name_part("alpha:beta/γ") == "alpha_beta"

        existing: set[str] = set()
        long_a = _build_mcp_tool_name("server-name", "very_long_tool_name_" + "a" * 80, existing)
        existing.add(long_a)
        long_b = _build_mcp_tool_name("server-name", "very_long_tool_name_" + "b" * 80, existing)
        assert len(long_a) <= 64
        assert len(long_b) <= 64
        assert long_a != long_b
        assert all(ch.isascii() and (ch.isalnum() or ch in "_-") for ch in long_a)
        # Deterministic for identical inputs
        assert _build_mcp_tool_name("server-name", "very_long_tool_name_" + "a" * 80, set()) == long_a

        # Colliding sanitized names get distinct hashed names
        first = _build_mcp_tool_name("srv", "foo:bar", set())
        second = _build_mcp_tool_name("srv", "foo/bar", {first})
        assert first == "mcp_srv_foo_bar"
        assert second != first
        assert len(second) <= 64
        assert second.startswith("mcp_srv_foo_bar_")

    @pytest.mark.asyncio
    async def test_connect_mcp_servers_registers_colliding_tools_with_hash_suffix(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        import research_assistant.mcp_client as mod

        class _FakeConn:
            def __init__(self, name, command, args, **kw):
                self.name = name

            async def connect(self):
                return self

            async def list_tools(self):
                return [
                    {"name": "tool:one", "description": "first"},
                    {"name": "tool/one", "description": "second"},
                    {"name": "x" * 90, "description": "long"},
                ]

            async def close(self):
                return None

        monkeypatch.setattr(mod, "McpServerConnection", _FakeConn)
        reg = ToolRegistry(work_dir=str(tmp_path))
        conns = await connect_mcp_servers(reg, [{"name": "srv", "command": "cmd"}])
        assert len(conns) == 1
        assert len(reg.extensions) == 3
        assert all(len(n) <= 64 for n in reg.extensions)
        assert json.loads(json.dumps(list(reg.extensions.keys())))


# ---------------------------------------------------------------------------
# 7. core.get_data_files: cwd-relative resolution, sandbox check & filtering
# ---------------------------------------------------------------------------


class TestGetDataFilesHardening:
    def test_resolves_relative_to_cwd_filters_missing_and_rejects_escape(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        other_dir = tmp_path / "other_process_cwd"
        other_dir.mkdir()
        monkeypatch.chdir(other_dir)

        workspace = tmp_path / "workspace"
        (workspace / "data").mkdir(parents=True)
        rel_file = workspace / "data" / "metrics.csv"
        rel_file.write_text("x,y\n1,2\n", encoding="utf-8")
        abs_file = workspace / "extra.json"
        abs_file.write_text("{}", encoding="utf-8")
        subdir = workspace / "subdir"
        subdir.mkdir()

        outside_file = tmp_path / "outside.csv"
        outside_file.write_text("secret", encoding="utf-8")

        result = get_data_files(
            workspace,
            [
                "data/metrics.csv",          # relative to workspace, NOT Process CWD
                str(abs_file),               # valid absolute inside workspace
                "data/nonexistent.csv",      # missing -> filtered out
                "subdir",                    # directory -> filtered out
                "../outside.csv",            # escapes workspace -> skipped
                str(outside_file),           # escapes workspace -> skipped
            ],
        )
        assert result == [rel_file.resolve(), abs_file.resolve()]
