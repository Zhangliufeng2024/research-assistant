"""Wave 1.1 & 1.3 security core regression tests.

Covers:
1. file_ops.py & permissions.py: unified sensitive credential path blocking (.env*, private keys)
2. bash.py & exec_provider.py: .env* / wildcard & PowerShell -ec/-enc/-encodedcommand blocking,
   plus proxy URL credential stripping in sanitized_exec_env
3. kernel/events.py: Fail-Closed HookBus.emit on PRE_TOOL_USE exceptions
4. kernel/tracing.py: secret/key redaction & explicit file handle closure on RUN_END/close/__del__
5. workflows/dynamic_runner.py: default registered role & Fail-Closed unknown role,
   removal of time module, AST DoS guards (** / << non-constant RHS, itertools infinite iterators),
   and _FencedPath.glob/rglob safe_resolve filtering
6. prompts.py: decoupling run_workflow guidance from default-off RA_ENABLE_DYNAMIC_WORKFLOW
"""

from __future__ import annotations

import base64
import json
import logging
from pathlib import Path
from typing import Any

import pytest

from research_assistant import config
from research_assistant.kernel.events import AgentEvent, EventKind, HookBus
from research_assistant.kernel.tracing import TraceRecorder, attach_tracing
from research_assistant.prompts import (
    TOOL_DECISION_TREE_BLOCK,
    compose_role_system_prompt,
    render_tool_decision_tree_block,
)
from research_assistant.tools import bash as bash_mod
from research_assistant.tools.exec_provider import _strip_proxy_credentials, sanitized_exec_env
from research_assistant.tools.file_ops import (
    apply_patch,
    edit_file,
    glob_files,
    grep_search,
    read_file,
    write_file,
)
from research_assistant.tools.permissions import (
    PermissionPolicy,
    is_sensitive_credential_glob,
    is_sensitive_credential_path,
)
from research_assistant.workflows import WorkflowContext, execute_dynamic_workflow
from research_assistant.workflows.dynamic_runner import _ALLOWED_IMPORT_MODULES, _FencedPath

# ---------------------------------------------------------------------------
# 1. file_ops.py & permissions.py: sensitive credential path guards
# ---------------------------------------------------------------------------


class TestSensitiveCredentialPathGuards:
    @pytest.mark.parametrize(
        "path",
        [
            ".env",
            ".env.local",
            ".env.production",
            "sub/.env",
            "sub/.env.dev",
            r"C:\work\.env",
            ".env ",
            ".env.",
            "server.pem",
            "certs/private.key",
            "bundle.p12",
            "export.pfx",
            "client.ppk",
            "id_rsa",
            "backups/id_ed25519",
            "id_ecdsa.bak",
            ".ssh/id_rsa",
            ".ssh/config",
            ".aws/credentials",
            ".kube/config",
            ".netrc",
            ".pypirc",
            ".git-credentials",
        ],
    )
    def test_sensitive_paths_blocked(self, path: str) -> None:
        assert is_sensitive_credential_path(path), f"Expected sensitive: {path}"

    @pytest.mark.parametrize(
        "path",
        [
            ".env.example",
            ".env.sample",
            ".env.template",
            "sub/.env.example",
            "notes.md",
            "data/results.csv",
            "id_rsa.pub",
            "environment.yml",
            ".venv/pyvenv.cfg",
        ],
    )
    def test_safe_paths_and_templates_allowed(self, path: str) -> None:
        assert not is_sensitive_credential_path(path), f"Unexpected false positive: {path}"

    @pytest.mark.parametrize(
        ("pattern", "expected"),
        [
            (".env", True),
            (".env*", True),
            (".env.*", True),
            ("**/.env", True),
            ("**/.env*", True),
            (".en?", True),
            (".e?v", True),
            (".[e]nv", True),
            ("*.pem", True),
            ("*.key", True),
            ("id_rsa*", True),
            (".env.example", False),
            (".env.sample", False),
            (".env.template", False),
            ("*", False),
            ("**/*", False),
            (".*", False),
            ("*.py", False),
            ("*.md", False),
        ],
    )
    def test_sensitive_glob_detection(self, pattern: str, expected: bool) -> None:
        assert is_sensitive_credential_glob(pattern) is expected

    def test_permission_policy_blocks_read_only_and_write_tools_on_sensitive_paths(self) -> None:
        policy = PermissionPolicy()
        blocked_calls = [
            ("read_file", {"file_path": ".env"}),
            ("read_file", {"file_path": "sub/.env.local"}),
            ("read_file", {"file_path": "certs/server.pem"}),
            ("read_file", {"file_path": "id_rsa"}),
            ("write_file", {"file_path": ".env", "content": "A=1"}),
            ("edit_file", {"file_path": ".env", "old_string": "A", "new_string": "B"}),
            ("apply_patch", {"patches": [{"file_path": "private.key", "old_string": "a", "new_string": "b"}]}),
            ("glob_files", {"pattern": ".env*", "path": "."}),
            ("glob_files", {"pattern": ".en?", "path": "."}),
            ("glob_files", {"pattern": "*.pem", "path": "."}),
            ("glob_files", {"pattern": "*", "path": ".ssh"}),
            ("grep_search", {"pattern": "API_KEY", "path": ".env"}),
            ("grep_search", {"pattern": "API_KEY", "path": ".", "glob": ".env*"}),
            ("grep_search", {"pattern": "PRIVATE", "path": ".", "glob": "*.key"}),
        ]
        for tool_name, args in blocked_calls:
            verdict = policy.check(tool_name, args)
            assert not verdict.allowed, f"Expected deny for {tool_name}({args})"
            assert "sensitive" in verdict.reason.lower()

        allowed_calls = [
            ("read_file", {"file_path": ".env.example"}),
            ("read_file", {"file_path": "notes.md"}),
            ("write_file", {"file_path": ".env.template", "content": "KEY="}),
            ("glob_files", {"pattern": "**/*", "path": "."}),
            ("grep_search", {"pattern": "hello", "path": ".", "glob": "*.md"}),
        ]
        for tool_name, args in allowed_calls:
            verdict = policy.check(tool_name, args)
            assert verdict.allowed, f"Unexpected deny for {tool_name}({args}): {verdict.reason}"

    @pytest.mark.asyncio
    async def test_file_ops_enforce_sensitive_credential_guard(self, tmp_path: Path) -> None:
        (tmp_path / ".env").write_text("LLM_API_KEY=sk-secret-value-123456\n", encoding="utf-8")
        (tmp_path / ".env.local").write_text("TOKEN=local-secret\n", encoding="utf-8")
        (tmp_path / ".env.example").write_text("LLM_API_KEY=your-key-here\n", encoding="utf-8")
        (tmp_path / "server.key").write_text("PRIVATE_KEY_DATA\n", encoding="utf-8")
        (tmp_path / "id_rsa").write_text("SSH_PRIVATE_DATA\n", encoding="utf-8")
        (tmp_path / "notes.md").write_text("LLM_API_KEY doc reference\n", encoding="utf-8")

        sb = str(tmp_path)
        for bad in (".env", ".env.local", "server.key", "id_rsa", ".env.nonexistent"):
            r_read = await read_file(bad, sandbox=sb)
            assert r_read.startswith("Error:"), f"read_file failed to block {bad}: {r_read}"
            assert "sk-secret-value" not in r_read
            assert "PRIVATE_KEY_DATA" not in r_read

            r_write = await write_file(bad, "x", sandbox=sb)
            assert r_write.startswith("Error:"), f"write_file failed to block {bad}"

            r_edit = await edit_file(bad, "a", "b", sandbox=sb)
            assert r_edit.startswith("Error:"), f"edit_file failed to block {bad}"

            r_patch = await apply_patch(
                [{"file_path": bad, "old_string": "a", "new_string": "b"}],
                sandbox=sb,
            )
            assert r_patch.startswith("Error:"), f"apply_patch failed to block {bad}"

        # Safe templates still readable and writable
        ex_read = await read_file(".env.example", sandbox=sb)
        assert "your-key-here" in ex_read

        # glob_files rejects explicit sensitive globs and filters generic globs
        for bad_glob in (".env", ".env*", ".en?", "*.key", "id_rsa*"):
            g_bad = await glob_files(bad_glob, path=sb, sandbox=sb)
            assert g_bad.startswith("Error:"), f"glob_files failed to reject {bad_glob}: {g_bad}"

        g_all = await glob_files("*", path=sb, sandbox=sb)
        assert "notes.md" in g_all
        assert ".env.example" in g_all
        for leaked in (".env.local", "server.key", "id_rsa"):
            assert leaked not in g_all
        assert all(Path(line).name != ".env" for line in g_all.splitlines() if line.strip())

        # grep_search rejects direct sensitive path/glob and skips sensitive files on broad scans
        assert (await grep_search("LLM_API_KEY", path=str(tmp_path / ".env"), sandbox=sb)).startswith("Error:")
        assert (await grep_search("LLM_API_KEY", path=sb, glob=".env*", sandbox=sb)).startswith("Error:")

        broad_grep = await grep_search("LLM_API_KEY|PRIVATE_KEY_DATA|SSH_PRIVATE_DATA", path=sb, sandbox=sb)
        assert "notes.md" in broad_grep
        assert ".env.example" in broad_grep
        assert "sk-secret-value-123456" not in broad_grep
        assert "PRIVATE_KEY_DATA" not in broad_grep
        assert "SSH_PRIVATE_DATA" not in broad_grep


# ---------------------------------------------------------------------------
# 2. bash.py & exec_provider.py: .env wildcards, PowerShell -ec/-enc, proxy URLs
# ---------------------------------------------------------------------------


class TestBashAndProxySanitization:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "cmd",
        [
            "type .env*",
            "cat .env*",
            "cat .env.*",
            "type .en?",
            "cat .en?",
            "cat .e?v",
            "cat .[e]nv",
            "Get-Content .en?",
            "more < .en?",
            "findstr KEY .env*",
            "powershell -ec SQBFAFgA",
            "powershell -enc SQBFAFgA",
            "powershell -EncodedCommand SQBFAFgA",
            "pwsh -NoProfile -e SQBFAFgA",
            'cmd /c "powershell -enc SQBFAFgA"',
            "powershell /enc SQBFAFgA",
        ],
    )
    async def test_bash_blocks_dotenv_wildcards_and_encoded_powershell(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cmd: str,
    ) -> None:
        spawned = False

        async def _fail_spawn(*_a: Any, **_kw: Any) -> tuple[int, bytes, bytes]:
            nonlocal spawned
            spawned = True
            raise AssertionError(f"must not spawn subprocess for blocked command: {cmd}")

        monkeypatch.setattr(bash_mod, "_run_process", _fail_spawn)
        res = await bash_mod.run_bash(cmd, cwd=str(tmp_path))
        assert res.startswith("Error:"), f"Expected Error for {cmd!r}, got: {res!r}"
        assert spawned is False

    def test_encoded_powershell_dotenv_payload_detected_by_is_dotenv_read(self) -> None:
        encoded = base64.b64encode("Get-Content .env".encode("utf-16-le")).decode("ascii")
        assert bash_mod._is_dotenv_read(f"powershell -enc {encoded}")
        assert bash_mod._is_dotenv_read(f"pwsh -EncodedCommand {encoded}")
        assert bash_mod._is_dotenv_read("cat .en?")
        assert bash_mod._is_dotenv_read("type .env*")
        assert not bash_mod._is_dotenv_read("type .env.example")
        assert not bash_mod._has_encoded_powershell('powershell -NoProfile -Command "echo ok"')

    def test_sanitized_exec_env_strips_proxy_url_credentials(self) -> None:
        raw_env = {
            "HTTP_PROXY": "http://alice:s3cr3t@proxy.corp:8080",
            "HTTPS_PROXY": "https://bob:p%40ss@proxy.corp:8443/path",
            "http_proxy": "http://tokenonly@127.0.0.1:7890",
            "https_proxy": "http://user:p@ss@[::1]:7890",
            "ALL_PROXY": "socks5://user:topsecret@127.0.0.1:1080",
            "all_proxy": "socks5://user:topsecret@127.0.0.1:1080",
            "NO_PROXY": "localhost,127.0.0.1",
            "PATH": "/usr/bin",
        }
        snapshot = dict(raw_env)
        cleaned = sanitized_exec_env(raw_env)
        assert raw_env == snapshot  # must not mutate input
        assert cleaned["HTTP_PROXY"] == "http://proxy.corp:8080"
        assert cleaned["HTTPS_PROXY"] == "https://proxy.corp:8443/path"
        assert cleaned["http_proxy"] == "http://127.0.0.1:7890"
        assert cleaned["https_proxy"] == "http://[::1]:7890"
        assert "ALL_PROXY" not in cleaned
        assert "all_proxy" not in cleaned
        assert cleaned["NO_PROXY"] == "localhost,127.0.0.1"
        assert "s3cr3t" not in str(cleaned)
        assert "p%40ss" not in str(cleaned)
        assert "topsecret" not in str(cleaned)
        # Helper also strips schemeless and socks5 credentials directly
        assert _strip_proxy_credentials("user:pass@proxy.local:8080") == "proxy.local:8080"
        assert _strip_proxy_credentials("socks5://u:p@127.0.0.1:1080") == "socks5://127.0.0.1:1080"
        assert _strip_proxy_credentials("http://127.0.0.1:7890") == "http://127.0.0.1:7890"


# ---------------------------------------------------------------------------
# 3. kernel/events.py: Fail-Closed PRE_TOOL_USE on exception
# ---------------------------------------------------------------------------


class TestHookBusFailClosed:
    @pytest.mark.asyncio
    async def test_pre_tool_use_exception_is_fail_closed_and_logged(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        bus = HookBus()

        async def broken_policy(event: AgentEvent) -> None:
            raise RuntimeError("policy parser exploded")

        bus.on(EventKind.PRE_TOOL_USE, broken_policy)
        with caplog.at_level(logging.ERROR, logger="research_assistant.kernel.events"):
            verdict = await bus.emit(
                AgentEvent(EventKind.PRE_TOOL_USE, tool_name="bash", payload={"arguments": {"command": "echo hi"}}),
            )
        assert verdict.allowed is False
        assert "fail-closed" in verdict.reason.lower()
        assert "policy parser exploded" in verdict.reason
        assert any(rec.levelno >= logging.ERROR for rec in caplog.records)

    @pytest.mark.asyncio
    async def test_non_pre_tool_use_exception_remains_non_blocking(self) -> None:
        bus = HookBus()

        def broken_observer(event: AgentEvent) -> None:
            raise ValueError("observer bug")

        bus.on(EventKind.TOOL_END, broken_observer)
        verdict = await bus.emit(AgentEvent(EventKind.TOOL_END, tool_name="bash"))
        assert verdict.allowed is True


# ---------------------------------------------------------------------------
# 4. kernel/tracing.py: secret redaction & handle closure
# ---------------------------------------------------------------------------


class TestTracingRedactionAndLifecycle:
    @pytest.mark.asyncio
    async def test_tracing_redacts_secrets_and_closes_handle_on_run_end(self, tmp_path: Path) -> None:
        bus = HookBus()
        trace_path = tmp_path / "trace-test.jsonl"
        recorder = attach_tracing(bus, trace_path)
        assert recorder._fh is not None and not recorder._fh.closed

        await bus.emit(AgentEvent(EventKind.RUN_START, payload={"prompt_chars": 10}, ts=1.0))
        await bus.emit(
            AgentEvent(
                EventKind.PRE_TOOL_USE,
                turn=1,
                tool_name="http_call",
                payload={
                    "arguments": {
                        "api_key": "raw-secret-key-999",
                        "password": "my-db-password",
                        "token": "tok-secret-abc",
                        "url": "https://alice:proxysecret@api.example.com/v1",
                        "header": "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
                    }
                },
                ts=1.1,
            )
        )
        await bus.emit(
            AgentEvent(
                EventKind.TOOL_END,
                turn=1,
                tool_name="http_call",
                payload={
                    "result": "leaked sk-proj-1234567890abcdef and password=supersecret",
                    "input_tokens": 120,
                    "total_tokens": 250,
                },
                ts=1.2,
            )
        )
        await bus.emit(AgentEvent(EventKind.RUN_END, payload={"stop_reason": "completed"}, ts=1.3))

        # File handle must be explicitly closed upon RUN_END
        assert recorder._fh is None
        recorder.close()  # idempotent

        raw_text = trace_path.read_text(encoding="utf-8")
        for leaked in (
            "raw-secret-key-999",
            "my-db-password",
            "tok-secret-abc",
            "proxysecret",
            "eyJhbGciOiJIUzI1NiJ9",
            "sk-proj-1234567890abcdef",
            "supersecret",
        ):
            assert leaked not in raw_text, f"Secret leaked into trace JSONL: {leaked}"

        records = [json.loads(line) for line in raw_text.splitlines()]
        tool_end = next(r for r in records if r["event"] == "tool_end")
        assert tool_end["payload"]["input_tokens"] == 120
        assert tool_end["payload"]["total_tokens"] == 250
        assert "[REDACTED]" in raw_text

    def test_trace_recorder_close_and_del_release_handle(self, tmp_path: Path) -> None:
        trace_path = tmp_path / "trace-del.jsonl"
        rec = TraceRecorder(trace_path)
        fh = rec._fh
        assert fh is not None and not fh.closed
        rec.__del__()
        assert fh.closed
        assert rec._fh is None


# ---------------------------------------------------------------------------
# 5. workflows/dynamic_runner.py: 4 high-severity security fixes
# ---------------------------------------------------------------------------


class TestDynamicRunnerHardening:
    @pytest.mark.asyncio
    async def test_default_role_is_literature_researcher_and_unknown_role_fails_closed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import research_assistant.workflows.dynamic_runner as dr_mod
        from research_assistant.agent import AgentResult

        seen_roles: list[str] = []

        async def _fake_run_typed_agent(ctx: WorkflowContext, **kwargs: Any) -> AgentResult:
            seen_roles.append(kwargs["agent_role"])
            return AgentResult(text_output="ok", success=True)

        monkeypatch.setattr(dr_mod, "run_typed_agent", _fake_run_typed_agent)
        ctx = WorkflowContext(work_dir=tmp_path, output_dir=tmp_path / "out", model="m", enable_mcp=False)

        # Default role must resolve to registered "literature_researcher"
        res_default = await execute_dynamic_workflow('result = await agent("find papers")', ctx)
        assert res_default.success, res_default.error
        assert seen_roles == ["literature_researcher"]

        # Unregistered roles (including legacy "researcher") must fail closed with ValueError
        for bad_role in ("researcher", "unregistered_admin", "custom_full_access"):
            res_bad = await execute_dynamic_workflow(
                f'result = await agent("x", role="{bad_role}")',
                ctx,
            )
            assert not res_bad.success
            assert "ValueError" in (res_bad.error or "")
            assert "未注册" in (res_bad.error or "")

    @pytest.mark.asyncio
    async def test_time_module_removed_and_time_sleep_blocked(self, tmp_path: Path) -> None:
        assert "time" not in _ALLOWED_IMPORT_MODULES
        ctx = WorkflowContext(work_dir=tmp_path, output_dir=tmp_path / "out", model="m")
        for script in ("import time\ntime.sleep(1)", "from time import sleep\nsleep(1)"):
            res = await execute_dynamic_workflow(script, ctx)
            assert not res.success
            assert "安全校验拒绝" in (res.error or "")

    @pytest.mark.asyncio
    async def test_ast_dos_blocks_non_constant_pow_lshift_and_infinite_itertools(
        self, tmp_path: Path,
    ) -> None:
        ctx = WorkflowContext(work_dir=tmp_path, output_dir=tmp_path / "out", model="m")
        blocked_scripts = [
            "n = 1000000\nresult = 2 ** n",
            "n = 1000000\nresult = 1 << n",
            "x = 2\nn = 1000000\nx **= n\nresult = x",
            "x = 1\nn = 1000000\nx <<= n\nresult = x",
            "result = 2 ** (1000 * 1000)",
            "result = 2 ** -1000000",
            "from itertools import count\nresult = count()",
            "from itertools import cycle\nresult = cycle([1])",
            "from itertools import repeat\nresult = repeat(1)",
            "import itertools\nresult = itertools.count()",
            "import itertools\nresult = itertools.cycle([1])",
            "import itertools\nresult = itertools.repeat(1)",
            "import itertools as it\nresult = it.repeat(1)",
        ]
        for script in blocked_scripts:
            res = await execute_dynamic_workflow(script, ctx)
            assert not res.success, f"Expected DoS block for: {script}"

        # Safe small constant exponents/shifts continue to work
        res_ok = await execute_dynamic_workflow("x = 3\nresult = (x ** 2, 1 << 4)", ctx)
        assert res_ok.success, res_ok.error
        assert res_ok.result == (9, 16)

    @pytest.mark.asyncio
    async def test_fenced_path_glob_and_rglob_block_parent_traversal(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "inside.txt").write_text("ok", encoding="utf-8")
        (tmp_path / "outside_secret.txt").write_text("secret", encoding="utf-8")

        fenced = _FencedPath(ws, roots=(ws.resolve(),))
        assert [p.name for p in fenced.glob("*.txt")] == ["inside.txt"]
        assert [p.name for p in fenced.rglob("*.txt")] == ["inside.txt"]
        assert list(fenced.glob("../*")) == []
        assert list(fenced.rglob("../*")) == []

        with pytest.raises(ValueError, match="安全校验拒绝"):
            list(fenced.glob("/etc/*"))

        ctx = WorkflowContext(work_dir=ws, output_dir=ws / "out", model="m")
        res = await execute_dynamic_workflow(
            "result = ([str(p) for p in work_dir.glob('../*')], [str(p) for p in work_dir.rglob('../*')])",
            ctx,
        )
        assert res.success, res.error
        assert res.result == ([], [])
        assert "outside_secret.txt" not in str(res.result)


# ---------------------------------------------------------------------------
# 6. prompts.py: run_workflow gated by is_dynamic_workflow_enabled()
# ---------------------------------------------------------------------------


class TestPromptDynamicWorkflowDecoupling:
    def test_tool_decision_tree_excludes_run_workflow_when_disabled_and_includes_when_enabled(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from research_assistant.web import chat_protocol

        monkeypatch.delenv("RA_ENABLE_DYNAMIC_WORKFLOW", raising=False)
        assert "run_workflow" not in TOOL_DECISION_TREE_BLOCK
        assert "run_workflow" not in render_tool_decision_tree_block()

        composed_off = compose_role_system_prompt(
            "<role_identity>\nDemo\n</role_identity>",
            work_dir=tmp_path,
            include_tool_tree=True,
            include_execution_contract=False,
        )
        assert "<tool_decision_tree>" in composed_off
        assert "run_workflow" not in composed_off
        assert "run_workflow" not in config.build_system_instructions(tmp_path, "demo")
        assert "run_workflow" not in chat_protocol._chat_system_instructions(tmp_path)

        monkeypatch.setenv("RA_ENABLE_DYNAMIC_WORKFLOW", "1")
        assert "run_workflow" in render_tool_decision_tree_block()
        composed_on = compose_role_system_prompt(
            "<role_identity>\nDemo\n</role_identity>",
            work_dir=tmp_path,
            include_tool_tree=True,
            include_execution_contract=False,
        )
        assert "run_workflow" in composed_on
        assert "run_workflow" in chat_protocol._chat_system_instructions(tmp_path)
