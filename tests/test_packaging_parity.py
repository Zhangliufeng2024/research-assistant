"""Packaging, execution bootstrap, deployment, CI, and .env.example parity tests."""

from __future__ import annotations

import pkgutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import build as build_mod
import research_assistant
from research_assistant.tools.exec_provider import DockerExecProvider
from research_assistant.tools.frozen_exec import _make_script_runner, run_python_inprocess

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestBuildDiscoveryAndScanner:
    def test_hidden_imports_discovers_all_submodules_and_keeps_third_party(self) -> None:
        for third_party in ("uvicorn", "fastapi", "scipy", "webview", "playwright"):
            assert third_party in build_mod.HIDDEN_IMPORTS

        discovered = {
            info.name
            for info in pkgutil.walk_packages(
                research_assistant.__path__,
                prefix="research_assistant.",
            )
        }
        assert "research_assistant" in build_mod.HIDDEN_IMPORTS
        assert discovered <= set(build_mod.HIDDEN_IMPORTS)
        for required in (
            "research_assistant.tools.frozen_exec",
            "research_assistant.tools.exec_provider",
            "research_assistant.kernel.budget",
            "research_assistant.gates.citation_gate",
            "research_assistant.pipeline.runner",
            "research_assistant.session.store",
            "research_assistant.web.routes_papers",
        ):
            assert required in build_mod.HIDDEN_IMPORTS

    def test_text_exts_includes_script_and_env_extensions(self) -> None:
        assert {".sh", ".ps1", ".bat", ".env"} <= build_mod.TEXT_EXTS

    def test_secret_scanner_detects_tvly_and_pplx_in_scripts_and_env(self, tmp_path: Path) -> None:
        tvly_real = "tvly-AbCdEfGhIjKlMnOpQrStUvWx"
        pplx_real = "pplx-1234567890AbCdEfGhIjKlMn"
        placeholder = "tvly-your_example_key_here_1234"

        (tmp_path / "run.sh").write_text(f"export TAVILY_API_KEY={tvly_real}\n", encoding="utf-8")
        (tmp_path / "run.ps1").write_text(f"$env:PERPLEXITY_KEY='{pplx_real}'\n", encoding="utf-8")
        (tmp_path / "run.bat").write_text(f"set TAVILY_API_KEY={tvly_real}\n", encoding="utf-8")
        (tmp_path / "prod.env").write_text(
            f"PPLX_KEY={pplx_real}\nSAMPLE_KEY={placeholder}\n",
            encoding="utf-8",
        )

        problems = build_mod._scan_leaked_keys(tmp_path)
        found = {(path.name, frag) for path, frag in problems}
        assert ("run.sh", tvly_real) in found
        assert ("run.ps1", pplx_real) in found
        assert ("run.bat", tvly_real) in found
        assert ("prod.env", pplx_real) in found
        assert all(frag != placeholder for _, frag in problems)

    def test_secret_scanner_detects_tvly_and_pplx_in_binaries(self, tmp_path: Path) -> None:
        tvly_real = "tvly-BinSecretValue12345678"
        pplx_real = "pplx-BinSecretValue87654321"
        bin_file = tmp_path / "module.pyc"
        bin_file.write_bytes(
            b"\x00\x01" + tvly_real.encode("ascii") + b"\x00" + pplx_real.encode("ascii") + b"\x00"
        )

        found = build_mod._scan_file_for_keys(bin_file)
        assert tvly_real in found
        assert pplx_real in found


class TestFrozenExecWSInjection:
    def test_make_script_runner_injects_ws_and_resolves_relative_path(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        ws = tmp_path / "ws"
        script_dir = ws / "scripts"
        script_dir.mkdir(parents=True)
        other_cwd = tmp_path / "other_cwd"
        other_cwd.mkdir()

        script = script_dir / "check_ws.py"
        script.write_text(
            "import sys\n"
            "print(f'WS={WS}')\n"
            "print(f'ARGS={sys.argv[1:]}')\n",
            encoding="utf-8",
        )

        exits: list[int] = []
        monkeypatch.chdir(other_cwd)
        runner = _make_script_runner(on_exit=exits.append, workspace_root=str(ws))
        result = runner("scripts/check_ws.py", ["alpha", "beta"])

        captured = capsys.readouterr()
        assert result is None
        assert exits == []
        assert f"WS={ws}" in captured.out
        assert "ARGS=['alpha', 'beta']" in captured.out

    async def test_run_python_inprocess_script_receives_ws_and_relative_fallback(
        self, tmp_path: Path,
    ) -> None:
        ws = tmp_path / "ws"
        tools_dir = ws / "tools"
        tools_dir.mkdir(parents=True)
        run_cwd = tmp_path / "session_out"
        run_cwd.mkdir()

        (tools_dir / "rel_tool.py").write_text(
            "import sys\n"
            "print(f'CHILD_WS={WS}')\n"
            "print(f'CHILD_ARGS={sys.argv[1:]}')\n",
            encoding="utf-8",
        )

        result = await run_python_inprocess(
            "run_script('tools/rel_tool.py', ['--flag'])",
            cwd=str(run_cwd),
            workspace_root=str(ws),
        )
        assert f"CHILD_WS={ws}" in result
        assert "CHILD_ARGS=['--flag']" in result


class TestDockerExecProviderBootstrap:
    async def test_run_python_wraps_code_with_workspace_bootstrap(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from research_assistant.tools import bash as bash_mod

        sub_cwd = tmp_path / "outputs"
        sub_cwd.mkdir()
        captured: dict[str, object] = {}

        async def fake_run(args, *, cwd, timeout, env=None, restricted=False):
            captured["args"] = args
            script_name = args[-1]
            script_path = sub_cwd / script_name
            captured["script_exists_during_run"] = script_path.is_file()
            captured["wrapped_source"] = script_path.read_text(encoding="utf-8")
            return 0, b"ok", b""

        monkeypatch.setattr(bash_mod, "_run_process", fake_run)
        provider = DockerExecProvider(tmp_path, image="ra-test-image")
        user_code = "from __future__ import annotations\nprint(WS)\n"

        out = await provider.run_python(user_code, timeout=15, cwd=str(sub_cwd))
        assert out == "ok"
        assert captured["script_exists_during_run"] is True
        args = captured["args"]
        assert isinstance(args, list)
        assert args[-2] == "python"
        assert str(args[-1]).startswith("_ra_exec_")
        assert not (sub_cwd / str(args[-1])).exists()

        wrapped = str(captured["wrapped_source"])
        assert 'WS = "/workspace"' in wrapped
        assert "def run_script(" in wrapped
        compile(wrapped, "_ra_exec_test.py", "exec")

    def test_docker_bootstrap_executes_future_import_and_relative_run_script(
        self, tmp_path: Path,
    ) -> None:
        ws = tmp_path / "ws"
        scripts = ws / "scripts"
        scripts.mkdir(parents=True)
        run_cwd = ws / "outputs"
        run_cwd.mkdir()

        (scripts / "helper.py").write_text(
            "import sys\n"
            "print(f'SCRIPT_WS={WS}')\n"
            "print(f'SCRIPT_ARGV={sys.argv[1:]}')\n",
            encoding="utf-8",
        )

        wrapped = DockerExecProvider._wrap_python_code(
            "from __future__ import annotations\n"
            "print(f'TOP_WS={WS}')\n"
            "run_script('scripts/helper.py', ['v1'])\n"
        )
        # Swap container mount root "/workspace" to tmp ws so the bootstrap runs on host Python.
        host_test_code = wrapped.replace('"/workspace"', repr(ws.as_posix()))
        entry = run_cwd / "wrapped_entry.py"
        entry.write_text(host_test_code, encoding="utf-8")

        proc = subprocess.run(
            [sys.executable, str(entry)],
            cwd=str(run_cwd),
            capture_output=True,
            text=True,
            check=True,
        )
        assert f"TOP_WS={ws.as_posix()}" in proc.stdout
        assert f"SCRIPT_WS={ws.as_posix()}" in proc.stdout
        assert "SCRIPT_ARGV=['v1']" in proc.stdout


class TestDeployCiAndEnvExampleParity:
    def test_deploy_files_updated_to_380_and_parameterized(self) -> None:
        from research_assistant import __version__

        deploy_sh = (REPO_ROOT / ".deploy" / "deploy-tumu.sh").read_text(encoding="utf-8")
        dockerfile = (REPO_ROOT / ".deploy" / "Dockerfile.offline").read_text(encoding="utf-8")
        readme = (REPO_ROOT / ".deploy" / "README-部署说明.md").read_text(encoding="utf-8")

        for text in (deploy_sh, dockerfile, readme):
            assert __version__ in text
            assert "APP_VERSION" in text
            assert "3.7.4" not in text
            assert "10.88.112.46" not in text
            assert "apihub.agnes-ai.com" not in text
            assert "agnes-image-2.0-flash" not in text
            assert "/app/workspace/.env" not in text
            assert "/api/status" not in text

        assert "HOST_IP" in deploy_sh
        assert "HOST_IP" in readme
        assert '--env-file "$INSTALL_DIR/.env"' in deploy_sh
        assert "LLM_API_KEY=\n" in deploy_sh
        assert "sk-在这里填入你的Key" not in deploy_sh
        assert "/healthz" in deploy_sh
        assert "/healthz" in dockerfile
        assert "/healthz" in readme

    def test_ci_matrix_includes_python_311(self) -> None:
        ci_data = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
        versions = ci_data["jobs"]["test"]["strategy"]["matrix"]["python-version"]
        assert versions == ["3.10", "3.11", "3.12", "3.13"]

    def test_env_example_documents_required_vars_without_claude_sonnet_5(self) -> None:
        text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        assert "claude-sonnet-5" not in text
        for var in (
            "LLM_BASE_URL",
            "LLM_MODEL",
            "LLM_PROVIDER",
            "IMAGE_BASE_URL",
            "IMAGE_MODEL",
            "RA_MAX_COST_USD",
            "RA_EXTRA_ORIGINS",
            "RA_PERMISSION_MODE",
            "RA_DISABLE_HTML_TOKEN_INJECTION",
        ):
            assert var in text
