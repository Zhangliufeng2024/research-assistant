"""Tests for unified 3-tier permission modes (supervised / auto / unattended)."""

from __future__ import annotations

import asyncio

import pytest

from research_assistant.kernel.approval import ToolApprovalRequest
from research_assistant.runtime.approval_push import push_platform_approval
from research_assistant.runtime.platform_store import PlatformStore
from research_assistant.runtime.task_hub import BackgroundTaskHub
from research_assistant.tools.permissions import (
    PermissionPolicy,
    effective_ui_permission_mode,
    normalize_permission_mode,
)


def test_normalize_and_effective_ui_permission_mode():
    assert normalize_permission_mode(None) == "auto"
    assert normalize_permission_mode("deny_dangerous") == "auto"
    assert normalize_permission_mode("deny_dangerous", approval_mode="interactive") == "supervised"
    assert normalize_permission_mode("supervised") == "supervised"
    assert normalize_permission_mode("unattended") == "unattended"
    assert normalize_permission_mode("off") == "off"
    assert effective_ui_permission_mode(env={"RA_PERMISSION_MODE": "off"}) == "unattended"
    assert effective_ui_permission_mode(env={"RA_PERMISSION_MODE": "deny_dangerous"}) == "auto"
    assert (
        effective_ui_permission_mode(
            env={"RA_PERMISSION_MODE": "deny_dangerous", "RA_APPROVAL_MODE": "interactive"}
        )
        == "supervised"
    )


def test_three_tier_matrix(tmp_path):
    outside = tmp_path.parent / "outside_secret.txt"
    inside = tmp_path / "figures" / "tmp.png"

    # 1. supervised: L0 auto, L1/L2 ask, L3 deny
    sup = PermissionPolicy(mode="supervised", work_dir=tmp_path)
    assert sup.check("read_file", {"file_path": "a.md"}).ask is False
    assert sup.check("academic_search", {"query": "concrete"}).ask is False
    assert sup.check("write_file", {"file_path": "a.md", "content": "hi"}).ask is True
    assert sup.check("bash", {"command": "ls"}).ask is True
    assert sup.check("run_python", {"code": "print(1)"}).ask is True
    assert sup.check("bash", {"command": "rm -rf /"}).allowed is False
    assert sup.check("read_file", {"file_path": ".env"}).allowed is False

    # 2. auto: L0/L1 auto (incl. net python, workspace-local delete, normal bash), L2 ask, L3 deny
    auto = PermissionPolicy(mode="auto", work_dir=tmp_path)
    assert auto.check("write_file", {"file_path": "a.md", "content": "hi"}).ask is False
    assert auto.check("bash", {"command": "python scripts/plot.py"}).ask is False
    assert auto.check("run_python", {"code": "import requests\nrequests.get('https://example.com')"}).ask is False
    assert auto.check("run_python", {"code": f"import os\nos.remove({repr(str(inside))})"}).ask is False
    assert auto.check("run_python", {"code": f"import os\nos.remove({repr(str(outside))})"}).ask is True
    assert auto.check("bash", {"command": "rm -rf /"}).allowed is False
    assert auto.check("run_python", {"code": "open('.env').read()"}).allowed is False

    # 3. unattended: L0/L1/L2 auto, L3 still denied
    unatt = PermissionPolicy(mode="unattended", work_dir=tmp_path)
    assert unatt.check("write_file", {"file_path": "a.md", "content": "hi"}).ask is False
    assert unatt.check("run_python", {"code": f"import os\nos.remove({repr(str(outside))})"}).ask is False
    assert unatt.check("run_python", {"code": "import shutil\nshutil.rmtree('/tmp/x')"}).ask is False
    assert unatt.check("bash", {"command": "rm -rf /"}).allowed is False
    assert unatt.check("read_file", {"file_path": ".env"}).allowed is False


def test_session_allowlist_skips_ask_but_never_bypasses_l3(tmp_path):
    allowed: set[str] = set()
    sup = PermissionPolicy(mode="supervised", work_dir=tmp_path, session_allowed_tools=allowed)
    assert sup.check("bash", {"command": "echo ok"}).ask is True

    sup.allow_tool_for_session("bash")
    assert sup.check("bash", {"command": "echo ok"}).ask is False
    # L3 red line remains enforced even when tool is in session allowlist
    assert sup.check("bash", {"command": "rm -rf /"}).allowed is False
    assert sup.check("bash", {"command": "cat .env"}).allowed is False


@pytest.mark.asyncio
async def test_task_hub_approve_with_remember_populates_session_allowed_tools(tmp_path):
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    proj = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)

    gate = asyncio.Event()

    async def _runner(handle):
        req = ToolApprovalRequest(
            tool_name="run_python",
            arguments={"code": "import shutil\nshutil.rmtree('/tmp/x')"},
            turn=1,
            request_id="req-task-1",
        )
        push_platform_approval(
            store=store,
            hub=hub,
            handle=handle,
            project_id=proj["id"],
            task_metadata={},
            request=req,
        )
        fut = asyncio.get_running_loop().create_future()
        handle.pending_approvals["req-task-1"] = fut
        gate.set()
        await fut
        yield {"type": "result", "status": "complete"}

    handle = hub.start(project_id=proj["id"], query="test", mode="pipeline", runner_factory=_runner)
    await asyncio.wait_for(gate.wait(), timeout=2.0)
    assert hub.approve(handle.task_id, True, "req-task-1", remember=True) is True
    assert "run_python" in handle.session_allowed_tools
    if handle.task is not None:
        await asyncio.wait_for(handle.task, timeout=2.0)
