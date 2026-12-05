"""Regression tests for Phase 0/1 CI, packaging, and offline deployment fixes."""

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_ci_workflow_installs_web_extra() -> None:
    """CI must install the [web] extra so FastAPI/Uvicorn web tests run."""
    ci_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    data = yaml.safe_load(ci_path.read_text(encoding="utf-8"))

    steps = data["jobs"]["test"]["steps"]
    install_steps = [step for step in steps if step.get("name") == "Install"]
    assert len(install_steps) == 1
    run_cmd = install_steps[0]["run"]
    assert 'pip install -e ".[web]"' in run_cmd


def test_pyproject_uv_dev_dependencies() -> None:
    """[tool.uv].dev-dependencies must be valid TOML and include websockets, ruff, mypy."""
    pyproject_path = REPO_ROOT / "pyproject.toml"
    raw = pyproject_path.read_text(encoding="utf-8")

    try:
        import tomllib  # Python 3.11+
    except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
        tomllib = None

    if tomllib is not None:
        parsed = tomllib.loads(raw)
        dev_deps = parsed["tool"]["uv"]["dev-dependencies"]
        joined = "\n".join(dev_deps)
    else:
        match = re.search(r"\[tool\.uv\]\s*(?:#.*\n)*dev-dependencies\s*=\s*\[(.*?)\]", raw, re.S)
        assert match is not None
        joined = match.group(1)

    assert "websockets>=12.0" in joined
    assert "ruff" in joined
    assert "mypy" in joined


def test_offline_requirements_includes_matplotlib() -> None:
    """Offline Docker requirements must include matplotlib matching pyproject.toml."""
    req_path = REPO_ROOT / ".deploy" / "requirements.txt"
    lines = [
        line.strip()
        for line in req_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert any(line.startswith("matplotlib>=3.8") for line in lines)


def test_dockerfile_offline_healthcheck_and_config_dir() -> None:
    """Dockerfile.offline must probe /healthz and prepare appuser's config directory."""
    dockerfile_path = REPO_ROOT / ".deploy" / "Dockerfile.offline"
    text = dockerfile_path.read_text(encoding="utf-8")

    assert "http://127.0.0.1:8000/healthz" in text
    assert "/api/status" not in text
    assert "/home/appuser/.research-assistant" in text
    assert "chown -R appuser:appuser" in text


def test_deploy_tumu_mounts_and_healthcheck() -> None:
    """deploy-tumu.sh must use --env-file, mount persistent dirs without .env in workspace, and check /healthz."""
    script_path = REPO_ROOT / ".deploy" / "deploy-tumu.sh"
    text = script_path.read_text(encoding="utf-8")

    assert 'mkdir -p "$INSTALL_DIR/workspace" "$INSTALL_DIR/config"' in text
    assert '--env-file "$INSTALL_DIR/.env"' in text
    assert "/app/workspace/.env" not in text
    assert ":/app/.env" not in text
    assert '-v "$INSTALL_DIR/workspace:/app/workspace"' in text
    assert '-v "$INSTALL_DIR/config:/home/appuser/.research-assistant"' in text
    assert "/healthz" in text
    assert "/api/status" not in text
