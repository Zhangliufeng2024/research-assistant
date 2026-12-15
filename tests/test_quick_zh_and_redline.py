"""Tests for quick_zh_paper output normalization and dispatcher title directory naming."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from research_assistant.runtime.platform_store import PlatformStore
from research_assistant.runtime.scheduler_dispatcher import build_task_dispatcher
from research_assistant.runtime.task_hub import BackgroundTaskHub
from research_assistant.workflows.registry import get_workflow_registry
from research_assistant.workflows.runner import _normalize_workflow_outputs


def test_quick_zh_paper_prompts_enforce_final_manuscript_and_bib():
    wf = get_workflow_registry().get_workflow("quick_zh_paper")
    prompts = {s.id: s.prompt for s in wf.steps}
    assert "references/references.bib" in prompts["gather_material"]
    assert "final/manuscript.docx" in prompts["draft_docx"]
    assert "scripts/" in prompts["draft_docx"]
    assert "final/manuscript.docx" in prompts["light_verify"]


def test_normalize_workflow_outputs_moves_draft_and_bib_for_quick_zh_paper(tmp_path: Path):
    drafts = tmp_path / "drafts"
    sources = tmp_path / "sources"
    drafts.mkdir()
    sources.mkdir()

    older = drafts / "v1_draft.docx"
    older.write_bytes(b"old-docx")
    newer = tmp_path / "engineer_report.docx"
    newer.write_bytes(b"new-docx")
    bak = drafts / "v1_draft.bak_before_r2.docx"
    bak.write_bytes(b"bak-docx")
    lock = drafts / "~$v1_draft.docx"
    lock.write_bytes(b"lock")

    os.utime(older, (1000, 1000))
    os.utime(newer, (2000, 2000))
    os.utime(bak, (3000, 3000))

    (sources / "references.bib").write_text("@standard{gb55038, title={住宅项目规范}}", encoding="utf-8")

    _normalize_workflow_outputs("quick_zh_paper", tmp_path)

    final_docx = tmp_path / "final" / "manuscript.docx"
    ref_bib = tmp_path / "references" / "references.bib"
    assert final_docx.read_bytes() == b"new-docx"
    assert ref_bib.read_text(encoding="utf-8") == "@standard{gb55038, title={住宅项目规范}}"


@pytest.mark.asyncio
async def test_dispatcher_prefers_payload_title_for_output_dir(tmp_path: Path):
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    dispatch = build_task_dispatcher(
        store=store,
        hub=hub,
        cwd=tmp_path,
        project=project,
        source_store=None,
        default_model="claude-sonnet-4-5-20250929",
    )

    handle = dispatch(
        "single",
        {
            "title": "住宅项目规范影响分析",
            "query": "我先按三步执行：①请帮我查看工作区里有没有相关文件然后写一篇长长的说明...",
        },
    )
    rec = store.get_task(handle.task_id)
    assert rec is not None
    assert "住宅项目规范影响分析" in str(rec["output_dir"])
    assert "我先按三步执行" not in str(rec["output_dir"])
    handle.cancel_event.set()
    if handle.task is not None:
        handle.task.cancel()
        await asyncio.gather(handle.task, return_exceptions=True)
