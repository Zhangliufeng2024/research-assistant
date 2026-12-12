"""Tests for Wave 3 kernel, multimodal tool results, and analysis matrix/preview API."""

from __future__ import annotations

import base64
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from research_assistant.agent import MultimodalToolResult, RunConfig, run_agent
from research_assistant.llm.anthropic import _build_anthropic_messages
from research_assistant.llm.base import LLMResponse, ToolCall
from research_assistant.llm.openai_compat import _build_openai_messages
from research_assistant.models import TokenUsage
from research_assistant.runtime import BackgroundTaskHub, PlatformStore
from research_assistant.tools import academic_search as acad_mod
from research_assistant.tools import registry as registry_mod
from research_assistant.tools.exec_provider import DockerExecProvider
from research_assistant.tools.factory import build_tool_registry
from research_assistant.tools.py_kernel import PersistentPythonKernel
from research_assistant.web import routes, routes_analysis, workspace

# 1x1 transparent PNG bytes
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _make_app(tmp_path: Path) -> tuple[FastAPI, PlatformStore, dict[str, Any]]:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    app.include_router(workspace.router, prefix="/api")
    app.state.cwd = tmp_path
    app.state.output_folder = tmp_path / "writing_outputs"
    app.state.output_folder.mkdir(parents=True, exist_ok=True)
    app.state.platform_store = store
    app.state.project = project
    app.state.task_hub = hub
    app.state.model = "test-model"
    return app, store, project


# ---------------------------------------------------------------------------
# 1. PersistentPythonKernel
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_persistent_kernel_persists_state_and_resets(tmp_path: Path) -> None:
    kernel = PersistentPythonKernel(cwd=tmp_path, workspace_root=tmp_path, seed=123)
    try:
        r1 = await kernel.execute("x = 40\ny = [1, 2, 3]")
        assert r1["exit_code"] == 0
        assert r1["seed"] == 123
        assert "x" in r1["variables"]
        assert "y" in r1["variables"]

        r2 = await kernel.execute("print(x + sum(y))")
        assert r2["exit_code"] == 0
        assert "46" in r2["stdout"]

        await kernel.reset()
        r3 = await kernel.execute("print('x' in globals())")
        assert r3["exit_code"] == 0
        assert "False" in r3["stdout"]
    finally:
        await kernel.close()
    assert not kernel.is_alive


@pytest.mark.asyncio
async def test_persistent_kernel_timeout_and_crash_recovery(tmp_path: Path) -> None:
    kernel = PersistentPythonKernel(cwd=tmp_path, workspace_root=tmp_path, timeout=2)
    try:
        # Timeout kills hung process
        r_to = await kernel.execute("import time\ntime.sleep(5)", timeout=1)
        assert r_to["exit_code"] == -1
        assert "timed out" in r_to["stderr"].lower()

        # Auto-restarts cleanly after timeout
        r_ok = await kernel.execute("z = 99\nprint(z)")
        assert r_ok["exit_code"] == 0
        assert "99" in r_ok["stdout"]

        # Simulate sudden worker crash via os._exit(1)
        r_crash = await kernel.execute("import os\nos._exit(1)")
        assert r_crash["exit_code"] == -1

        # Next call auto-restarts and succeeds
        r_after = await kernel.execute("print('recovered')")
        assert r_after["exit_code"] == 0
        assert "recovered" in r_after["stdout"]
    finally:
        await kernel.close()


# ---------------------------------------------------------------------------
# 2. MultimodalToolResult in agent.py + Anthropic/OpenAI conversion
# ---------------------------------------------------------------------------


class _FakeVisionLLM:
    model = "fake-vision-model"

    def __init__(self) -> None:
        self.calls: list[list[dict[str, Any]]] = []

    async def chat(
        self,
        messages: list[dict[str, Any]],
        system: str = "",
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.5,
        max_tokens: int = 1024,
        on_chunk: Any = None,
    ) -> LLMResponse:
        self.calls.append([dict(m) for m in messages])
        if len(self.calls) == 1:
            return LLMResponse(
                content="Running plot tool",
                tool_calls=[ToolCall(id="tc_1", name="make_plot", arguments={})],
                stop_reason="tool_use",
                usage=TokenUsage(input_tokens=10, output_tokens=10),
            )
        return LLMResponse(
            content="Plot looks good.",
            tool_calls=[],
            stop_reason="end_turn",
            usage=TokenUsage(input_tokens=10, output_tokens=10),
        )


class _FakeMultimodalTools:
    def get_schemas(self) -> list[dict[str, Any]]:
        return [{"name": "make_plot", "description": "plot", "parameters": {"type": "object", "properties": {}}}]

    async def execute(self, name: str, arguments: dict[str, Any]) -> MultimodalToolResult:
        return MultimodalToolResult(
            text="Saved fig1.png",
            images=[{
                "type": "image",
                "media_type": "image/png",
                "data": base64.b64encode(_TINY_PNG).decode("ascii"),
            }],
        )


@pytest.mark.asyncio
async def test_agent_multimodal_tool_result_formats_anthropic_and_openai(tmp_path: Path) -> None:
    llm = _FakeVisionLLM()
    tools = _FakeMultimodalTools()
    res = await run_agent(
        prompt="Generate and inspect a plot.",
        system_prompt="You are a test assistant.",
        llm_client=llm,
        tools=tools,
        config=RunConfig(max_turns=5, auto_budget=False),
    )
    assert res.success
    assert "Plot looks good." in res.text_output
    second_turn_msgs = llm.calls[1]
    tool_msgs = [m for m in second_turn_msgs if m.get("role") == "tool"]
    assert len(tool_msgs) == 1
    assert isinstance(tool_msgs[0]["content"], str)
    assert "Saved fig1.png" in tool_msgs[0]["content"]

    user_vision_msgs = [
        m for m in second_turn_msgs
        if m.get("role") == "user" and isinstance(m.get("content"), list)
    ]
    assert len(user_vision_msgs) == 1
    assert any(p.get("type") == "image" for p in user_vision_msgs[0]["content"])

    # Verify both provider adapters accept the resulting message history cleanly
    anth_msgs = _build_anthropic_messages(second_turn_msgs)
    assert anth_msgs[-1]["role"] == "user"
    assert isinstance(anth_msgs[-1]["content"], list)
    assert any(b.get("type") == "tool_result" for b in anth_msgs[-1]["content"])
    assert any(b.get("type") == "image" for b in anth_msgs[-1]["content"])

    oai_msgs = _build_openai_messages(second_turn_msgs, system="sys")
    assert oai_msgs[-2]["role"] == "tool"
    assert oai_msgs[-1]["role"] == "user"
    assert any(p.get("type") == "image_url" for p in oai_msgs[-1]["content"])


# ---------------------------------------------------------------------------
# 3. ToolRegistry: stateful_python, vision tool results, snowball_citations
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_registry_stateful_python_and_vision_preview_cap(tmp_path: Path) -> None:
    reg = build_tool_registry(
        tmp_path,
        stateful_python=True,
        enable_vision_tool_results=True,
    )
    try:
        out1 = await reg.execute("run_python", {"code": "val = 7 * 6"})
        assert isinstance(out1, str)

        # Write 3 PNG files; only up to 2 previews should be attached
        code_imgs = (
            "from pathlib import Path\n"
            f"png = {_TINY_PNG!r}\n"
            "for i in range(3):\n"
            "    Path(f'fig_{i}.png').write_bytes(png)\n"
            "print('val=', val)\n"
        )
        out2 = await reg.execute("run_python", {"code": code_imgs})
        assert isinstance(out2, MultimodalToolResult)
        assert "val= 42" in out2.text
        assert len(out2.images) == 2
        assert all(img["media_type"] == "image/png" for img in out2.images)
    finally:
        await reg.close()


@pytest.mark.asyncio
async def test_registry_stateful_python_frozen_and_docker_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Frozen desktop builds allow PersistentPythonKernel; DockerExecProvider still disables it."""
    kernel_calls: list[str] = []

    class _StubKernel:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            self.closed = False

        async def execute(self, code: str, timeout: int = 120, cwd: str | None = None) -> dict[str, Any]:
            kernel_calls.append(code)
            return {
                "stdout": "frozen-kernel-ok\n",
                "stderr": "",
                "exit_code": 0,
                "duration_ms": 1,
                "seed": 42,
                "variables": {},
                "new_images": [],
            }

        async def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(registry_mod, "PersistentPythonKernel", _StubKernel)

    reg = build_tool_registry(tmp_path, stateful_python=True)
    try:
        out = await reg.execute("run_python", {"code": "print(1)"})
        assert isinstance(out, str)
        assert "frozen-kernel-ok" in out
        assert reg._py_kernel is not None
        assert kernel_calls == ["print(1)"]
    finally:
        await reg.close()

    docker_calls: list[str] = []
    docker_provider = DockerExecProvider(tmp_path)

    async def _fake_docker_run_python(
        *, code: str, timeout: int, cwd: str, workspace_root: str | None = None,
    ) -> str:
        docker_calls.append(code)
        return "docker-exec-ok"

    monkeypatch.setattr(docker_provider, "run_python", _fake_docker_run_python)

    reg_docker = build_tool_registry(
        tmp_path,
        stateful_python=True,
        exec_provider=docker_provider,
    )
    try:
        out_docker = await reg_docker.execute("run_python", {"code": "print(2)"})
        assert isinstance(out_docker, str)
        assert "docker-exec-ok" in out_docker
        assert reg_docker._py_kernel is None
        assert docker_calls == ["print(2)"]
        assert kernel_calls == ["print(1)"]
    finally:
        await reg_docker.close()


@pytest.mark.asyncio
async def test_registry_snowball_citations_dynamic_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_snowball(identifier: str, *, direction: str = "both", limit: int = 20) -> dict[str, Any]:
        return {"identifier": identifier, "direction": direction, "limit": limit, "cited_by": [], "references": []}

    monkeypatch.setattr(acad_mod, "snowball_citations", fake_snowball, raising=False)
    reg = build_tool_registry(tmp_path)
    try:
        names = {s["name"] for s in reg.get_schemas()}
        assert "snowball_citations" in names
        raw = await reg.execute(
            "snowball_citations",
            {"identifier": "10.1000/test", "direction": "forward", "limit": 5},
        )
        assert isinstance(raw, str)
        assert '"identifier": "10.1000/test"' in raw
        assert '"direction": "forward"' in raw
    finally:
        await reg.close()


# ---------------------------------------------------------------------------
# 4. Contract 2: Analysis Matrix, Dataset Preview & Start Run API
# ---------------------------------------------------------------------------


def test_analysis_runs_matrix_and_dataset_preview_and_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, store, project = _make_app(tmp_path)

    # Seed two completed analysis runs with parameters & metrics
    r1 = store.create_analysis_run(
        project_id=project["id"],
        script_path=str(tmp_path / "train.py"),
        parameters={"lr": 0.01, "epochs": 10},
    )
    store.finish_analysis_run(
        r1["id"], status="complete", outputs={"metrics": {"f1": 0.82, "loss": 0.31}},
    )
    r2 = store.create_analysis_run(
        project_id=project["id"],
        script_path=str(tmp_path / "train.py"),
        parameters={"lr": 0.001, "batch_size": 32},
    )
    store.finish_analysis_run(
        r2["id"], status="complete", outputs={"metrics": {"f1": 0.88}, "accuracy": 0.91},
    )

    # Create a workspace CSV dataset
    csv_path = tmp_path / "data.csv"
    csv_path.write_text("a,b,label\n1,2.5,x\n3,4.5,y\n5,,z\n", encoding="utf-8")

    # Create a workspace script
    script_path = tmp_path / "analyze.py"
    script_path.write_text("print('ok')\n", encoding="utf-8")

    async def fake_reproduce(**kwargs: Any) -> None:
        return None

    monkeypatch.setattr(routes_analysis, "_reproduce_analysis", fake_reproduce)

    client = TestClient(app)

    # 1. GET /api/analysis/runs/matrix
    resp_matrix = client.get("/api/analysis/runs/matrix")
    assert resp_matrix.status_code == 200
    mdata = resp_matrix.json()
    assert len(mdata["runs"]) == 2
    assert set(mdata["parameter_keys"]) == {"batch_size", "epochs", "lr"}
    assert set(mdata["metric_keys"]) == {"accuracy", "f1", "loss"}

    # 2. POST /api/analysis/datasets/preview
    resp_prev = client.post("/api/analysis/datasets/preview", json={"path": "data.csv", "limit": 2})
    assert resp_prev.status_code == 200
    pdata = resp_prev.json()
    assert pdata["columns"] == ["a", "b", "label"]
    assert pdata["total_rows"] == 3
    assert len(pdata["rows"]) == 2
    assert pdata["stats"]["a"]["min"] == 1
    assert pdata["stats"]["a"]["max"] == 5
    assert pdata["stats"]["b"]["nulls"] == 1

    # Workspace fence check
    resp_esc = client.post("/api/analysis/datasets/preview", json={"path": "../outside.csv"})
    assert resp_esc.status_code == 403

    # 3. POST /api/analysis/runs/start
    resp_start = client.post(
        "/api/analysis/runs/start",
        json={"script_path": "analyze.py", "parameters": {"seed": 42}, "confirm": True},
    )
    assert resp_start.status_code == 200
    sdata = resp_start.json()
    assert sdata["status"] == "queued"
    assert sdata["run"]["parameters"] == {"seed": 42}
    assert sdata["run"]["script_path"].endswith("analyze.py")
