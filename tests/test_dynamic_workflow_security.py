"""Security regression tests for dynamic workflow sandbox and DoS protection (FIX-01)."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from research_assistant.tools.registry import ToolRegistry
from research_assistant.tools.workflow_tool import build_workflow_extension
from research_assistant.workflows import WorkflowContext, execute_dynamic_workflow
from research_assistant.workflows.dynamic_runner import (
    _ALLOWED_IMPORT_MODULES,
    _SAFE_ASYNCIO,
    _SAFE_MODULE_PROXIES,
    _restricted_import,
)


@pytest.mark.asyncio
async def test_module_proxy_blocks_escape_chains_and_exposes_no_modules(tmp_path: Path) -> None:
    ctx = WorkflowContext(work_dir=tmp_path, output_dir=tmp_path / "out", model="m")

    escape_scripts = [
        "import typing\nresult = typing.sys.modules",
        "import json\nresult = json.codecs.open('/etc/passwd')",
        "result = json.codecs.open('/etc/passwd')",
        "import re\nresult = re.functools",
        "import datetime\nresult = datetime.sys",
        "import collections\nresult = collections._sys",
        "import functools\nresult = functools.attrgetter('__globals__')",
        "import functools\nresult = functools.singledispatch",
        "from typing import sys\nresult = sys",
        "from json import codecs\nresult = codecs",
        "from functools import attrgetter\nresult = attrgetter",
        "from functools import singledispatch\nresult = singledispatch",
        "from math import *\nresult = pi",
        "from math import sqrt as _hidden\nresult = _hidden(4)",
        "from math import sqrt as eval\nresult = eval(4)",
        "import math as sys\nresult = sys.sqrt(4)",
        "import typing\ntyping.injected = 1\nresult = 1",
    ]
    for script in escape_scripts:
        res = await execute_dynamic_workflow(script, ctx)
        assert not res.success, f"Expected failure for escape script: {script}"

    # Verify runtime _restricted_import returns read-only proxies with zero real modules
    for mod_name in _ALLOWED_IMPORT_MODULES:
        if mod_name == "asyncio":
            assert _restricted_import("asyncio") is _SAFE_ASYNCIO
            continue
        proxy = _restricted_import(mod_name)
        assert proxy is _SAFE_MODULE_PROXIES[mod_name]
        for forbidden_attr in ("sys", "os", "codecs", "inspect", "__dict__", "__builtins__"):
            assert not hasattr(proxy, forbidden_attr), f"{mod_name} exposed {forbidden_attr}"
        for attr in dir(proxy):
            val = getattr(proxy, attr)
            assert not isinstance(val, type(time)), f"{mod_name}.{attr} is a real module"
        with pytest.raises(AttributeError):
            proxy.evil = 1

    with pytest.raises(ImportError):
        _restricted_import("typing", fromlist=("sys",))
    with pytest.raises(ImportError):
        _restricted_import("functools", fromlist=("attrgetter",))
    with pytest.raises(ImportError):
        _restricted_import("asyncio", fromlist=("CancelledError",))


@pytest.mark.asyncio
async def test_except_handlers_block_bare_and_cancellation_swallowing(tmp_path: Path) -> None:
    ctx = WorkflowContext(work_dir=tmp_path, output_dir=tmp_path / "out", model="m")

    blocked = [
        "try:\n    x = 1 / 0\nexcept:\n    x = 0\nresult = x",
        "try:\n    x = 1 / 0\nexcept BaseException:\n    x = 0\nresult = x",
        "try:\n    x = 1 / 0\nexcept CancelledError:\n    x = 0\nresult = x",
        "try:\n    x = 1 / 0\nexcept asyncio.CancelledError:\n    x = 0\nresult = x",
        "try:\n    x = 1 / 0\nexcept (ValueError, asyncio.CancelledError):\n    x = 0\nresult = x",
        "from asyncio import CancelledError\nresult = CancelledError",
    ]
    for script in blocked:
        res = await execute_dynamic_workflow(script, ctx)
        assert not res.success, f"Expected AST rejection for: {script}"
        assert "安全校验拒绝" in (res.error or ""), f"Unexpected error: {res.error}"

    assert not hasattr(_SAFE_ASYNCIO, "CancelledError")


@pytest.mark.asyncio
async def test_sync_infinite_loop_aborts_quickly_without_hanging(tmp_path: Path) -> None:
    ctx = WorkflowContext(work_dir=tmp_path, output_dir=tmp_path / "out", model="m")

    t0 = time.monotonic()
    res_while = await execute_dynamic_workflow("while True:\n    pass\n", ctx)
    elapsed_while = time.monotonic() - t0
    assert not res_while.success
    assert elapsed_while < 2.0
    assert "step limit" in (res_while.error or "").lower()

    # Even wrapped in except Exception:, _WorkflowAbortError (BaseException) cannot be caught
    t1 = time.monotonic()
    res_caught = await execute_dynamic_workflow(
        "try:\n    while True:\n        pass\nexcept Exception:\n    result = 'escaped'\n",
        ctx,
    )
    elapsed_caught = time.monotonic() - t1
    assert not res_caught.success
    assert elapsed_caught < 2.0
    assert res_caught.result != "escaped"

    # Infinite iterator in for-loop and generator comprehension also aborts quickly
    res_for = await execute_dynamic_workflow(
        "import itertools\nfor _ in itertools.count():\n    pass\n",
        ctx,
    )
    assert not res_for.success

    res_comp = await execute_dynamic_workflow(
        "import itertools\nresult = sum(1 for _ in itertools.count())\n",
        ctx,
    )
    assert not res_comp.success

    # Deadline check catches slow sync loops within timeout_seconds
    res_deadline = await execute_dynamic_workflow(
        "import time\nwhile True:\n    time.sleep(0.05)\n",
        ctx,
        timeout_seconds=0.15,
    )
    assert not res_deadline.success
    assert "TimeoutError" in (res_deadline.error or "")

    # Cancel event aborts synchronous loop cleanly
    cancel_ev = asyncio.Event()
    cancel_ev.set()
    cancel_ctx = WorkflowContext(work_dir=tmp_path, cancel_event=cancel_ev)
    res_cancel = await execute_dynamic_workflow("while True:\n    pass\n", cancel_ctx)
    assert not res_cancel.success
    assert res_cancel.cancelled

    # Script cannot shadow internal _ra_tick guard
    for shadow_script in (
        "def _ra_tick():\n    pass\nwhile True:\n    pass\n",
        "_ra_tick = lambda: None\nwhile True:\n    pass\n",
    ):
        res_shadow = await execute_dynamic_workflow(shadow_script, ctx)
        assert not res_shadow.success
        assert "安全校验拒绝" in (res_shadow.error or "")


@pytest.mark.asyncio
async def test_allowed_safe_module_proxies_preserve_functionality(tmp_path: Path) -> None:
    ctx = WorkflowContext(work_dir=tmp_path, output_dir=tmp_path / "out", model="m")
    script = """
import json
import math
import statistics
import re
import datetime
import collections
import itertools
import functools
import dataclasses
import typing
import time
import textwrap

Item = collections.namedtuple("Item", ["name", "score"])

@functools.lru_cache(maxsize=8)
def double(n: int) -> int:
    return n * 2

t0 = time.monotonic()
item = Item("alpha", math.sqrt(16))
counts = collections.Counter(["a", "b", "a"])
add_ten = functools.partial(lambda x, y: x + y, 10)
total = functools.reduce(lambda a, b: a + b, itertools.islice(itertools.count(1), 4))
result = {
    "item": {"name": item.name, "score": item.score},
    "has_dc": callable(dataclasses.dataclass) and callable(dataclasses.asdict),
    "mean": statistics.mean([2, 4, 6]),
    "regex": re.findall(r"\\d+", "v12-34"),
    "date": datetime.date(2026, 1, 2).isoformat(),
    "counts": counts["a"],
    "double": double(5),
    "add_ten": add_ten(5),
    "total": total,
    "dedented": textwrap.dedent("  hi").strip(),
    "json": json.loads(json.dumps({"ok": True}))["ok"],
    "elapsed_ok": time.monotonic() >= t0,
    "typed": typing.Optional[int] is not None,
}
"""
    res = await execute_dynamic_workflow(script, ctx)
    assert res.success, res.error
    assert res.result == {
        "item": {"name": "alpha", "score": 4.0},
        "has_dc": True,
        "mean": 4,
        "regex": ["12", "34"],
        "date": "2026-01-02",
        "counts": 2,
        "double": 10,
        "add_ten": 15,
        "total": 10,
        "dedented": "hi",
        "json": True,
        "elapsed_ok": True,
        "typed": True,
    }


@pytest.mark.asyncio
async def test_workflow_tool_clamps_timeout_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.tools.workflow_tool as wt_mod

    seen_timeouts: list[float] = []

    async def _fake_execute(script: str, ctx: WorkflowContext, **kwargs: Any) -> Any:
        from research_assistant.workflows.dynamic_runner import DynamicWorkflowResult

        seen_timeouts.append(kwargs["timeout_seconds"])
        return DynamicWorkflowResult(success=True, result="ok")

    monkeypatch.setattr(wt_mod, "execute_dynamic_workflow", _fake_execute)

    reg = ToolRegistry(work_dir=str(tmp_path))
    reg.register_extension(build_workflow_extension(lambda: WorkflowContext(work_dir=tmp_path)))

    await reg.execute("run_workflow", {"script": "result = 1"})
    await reg.execute("run_workflow", {"script": "result = 1", "timeout_seconds": 0.01})
    await reg.execute("run_workflow", {"script": "result = 1", "timeout_seconds": -5})
    await reg.execute("run_workflow", {"script": "result = 1", "timeout_seconds": 999999})
    await reg.execute("run_workflow", {"script": "result = 1", "timeout_seconds": 120.0})

    assert seen_timeouts == [600.0, 1.0, 1.0, 3600.0, 120.0]


@pytest.mark.asyncio
async def test_hardened_sandbox_blocks_trystar_matchclass_pow_dos_and_oversized_script(
    tmp_path: Path,
) -> None:
    ctx = WorkflowContext(work_dir=tmp_path, output_dir=tmp_path / "out", model="m", enable_mcp=False)

    blocked_scripts = [
        "try:\n    raise ValueError('x')\nexcept* BaseException:\n    result = 1",
        "try:\n    raise ValueError('x')\nexcept* CancelledError:\n    result = 1",
        "match {'a': 1}:\n    case object(__class__=x):\n        result = x",
        "result = 2 ** 1000000",
        "result = 1 << 1000000",
        "result = pow(2, 1000000)",
        "x = 1\n" * 10000,  # > 32,000 chars
    ]
    for script in blocked_scripts:
        res = await execute_dynamic_workflow(script, ctx)
        assert not res.success, f"Expected sandbox rejection for: {script[:60]}"
        assert "安全校验拒绝" in (res.error or ""), f"Unexpected error: {res.error}"


@pytest.mark.asyncio
async def test_tools_factory_cannot_leak_run_workflow_to_child_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.workflows.dynamic_runner as dr_mod
    from research_assistant.agent import AgentResult

    seen_tools: list[set[str]] = []

    async def _fake_run_typed_agent(ctx: WorkflowContext, **kwargs: Any) -> AgentResult:
        tools = kwargs["tools"]
        seen_tools.append({str(s["name"]) for s in tools.get_schemas()})
        return AgentResult(text_output="ok", success=True)

    monkeypatch.setattr(dr_mod, "run_typed_agent", _fake_run_typed_agent)

    def _custom_factory(_ctx: WorkflowContext) -> ToolRegistry:
        reg = ToolRegistry(work_dir=str(tmp_path), allowed_tools=["read_file", "run_workflow"])
        reg.register_extension(build_workflow_extension(lambda: _ctx))
        return reg

    ctx = WorkflowContext(
        work_dir=tmp_path,
        output_dir=tmp_path / "out",
        model="m",
        tools_factory=_custom_factory,
    )
    res = await execute_dynamic_workflow('result = await agent("x")', ctx)
    assert res.success, res.error
    assert seen_tools == [{"read_file"}]
