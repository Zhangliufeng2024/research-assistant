"""Audit-2 regression tests for web/chat.py, web/ws.py, web/chat_protocol.py, and web/routes.py."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import research_assistant.web.chat as chat_mod  # noqa: E402
import research_assistant.web.chat_protocol as proto_mod  # noqa: E402
import research_assistant.web.routes as routes_mod  # noqa: E402
import research_assistant.web.ws as ws_mod  # noqa: E402
from research_assistant.agent import AgentResult  # noqa: E402
from research_assistant.context import SourceStore  # noqa: E402
from research_assistant.docgen import parse_bibtex  # noqa: E402
from research_assistant.kernel.approval import ToolApprovalRequest  # noqa: E402
from research_assistant.runtime import BackgroundTaskHub, PlatformStore  # noqa: E402
from research_assistant.web.chat_state import _ACTIVE, _TurnHandle  # noqa: E402
from tests.test_chat_api import _collect_until, _install_fakes, _make_app  # noqa: E402

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def _make_routes_app(tmp_path: Path, *, with_sources: bool = True) -> FastAPI:
    app = FastAPI()
    app.include_router(routes_mod.router, prefix="/api")
    app.state.cwd = tmp_path
    app.state.project = {"id": "proj-audit2", "root": str(tmp_path)}
    app.state.source_store = (
        SourceStore(tmp_path / ".ra" / "sources.sqlite3") if with_sources else None
    )
    return app


def _make_ws_generate_app(tmp_path: Path) -> FastAPI:
    app = FastAPI()
    app.include_router(ws_mod.router)
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    app.state.platform_store = store
    app.state.project = store.ensure_project(tmp_path)
    app.state.task_hub = BackgroundTaskHub(store)
    app.state.cwd = tmp_path
    app.state.output_folder = tmp_path / "writing_outputs"
    app.state.active_tasks = {}
    return app


# ---------------------------------------------------------------------------
# 1. Server-side WS Heartbeat (chat.py & ws.py)
# ---------------------------------------------------------------------------


class TestWebSocketHeartbeat:
    def test_ws_chat_emits_heartbeat_while_idle_without_polluting_history(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(chat_mod, "_WS_HEARTBEAT_INTERVAL_S", 0.02)
        app = _make_app(tmp_path)
        with TestClient(app) as client:
            with client.websocket_connect("/ws/chat?session=hb-chat") as ws:
                hello = ws.receive_json()
                assert hello["type"] == "connected"
                hb = ws.receive_json()
                assert hb == {"type": "heartbeat"}
                hb2 = ws.receive_json()
                assert hb2 == {"type": "heartbeat"}

            hist = client.get("/api/chat/sessions/hb-chat")
            assert hist.status_code == 200
            assert hist.json()["messages"] == []

    def test_ws_generate_emits_heartbeat_while_waiting_on_task(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(ws_mod, "_WS_HEARTBEAT_INTERVAL_S", 0.02)
        app = _make_ws_generate_app(tmp_path)
        release = threading.Event()

        async def fake_generate(**kwargs):
            yield {"type": "progress", "stage": "writing", "message": "working"}
            while not release.is_set():
                await asyncio.sleep(0.01)
            yield {"type": "result", "status": "complete"}

        monkeypatch.setattr(ws_mod, "generate_paper", fake_generate)

        with TestClient(app) as client:
            with client.websocket_connect("/ws/generate") as ws:
                ws.send_json({"action": "start", "query": "Test heartbeat"})
                connected = ws.receive_json()
                assert connected["type"] == "connected"
                seen_hb = False
                for _ in range(30):
                    frame = ws.receive_json()
                    if frame == {"type": "heartbeat"}:
                        seen_hb = True
                        break
                assert seen_hb
                release.set()
                frames = _collect_until(ws, ("done",), cap=30)
                assert frames[-1]["type"] == "done"


# ---------------------------------------------------------------------------
# 2. ws_chat Stop / Delete / Orphan Reap approval wakeup
# ---------------------------------------------------------------------------


class TestCancelTurnHandleWakeup:
    @pytest.mark.asyncio
    async def test_cancel_turn_handle_wakes_waiters_and_queue(self) -> None:
        loop = asyncio.get_running_loop()
        fut1 = loop.create_future()
        fut2 = loop.create_future()
        fut_done = loop.create_future()
        fut_done.set_result(True)
        q: asyncio.Queue = asyncio.Queue(maxsize=1)
        handle = _TurnHandle(
            cancel_event=asyncio.Event(),
            approvals=q,
            approval_waiters={"r1": fut1, "r2": fut2, "r3": fut_done},
        )
        chat_mod._cancel_turn_handle(handle)
        assert handle.cancel_event.is_set()
        assert fut1.done() and fut1.result() is False
        assert fut2.done() and fut2.result() is False
        assert fut_done.result() is True
        assert handle.approval_waiters == {}
        assert q.get_nowait() is None

        # QueueFull is ignored gracefully
        q.put_nowait("already-full")
        chat_mod._cancel_turn_handle(handle)
        assert q.qsize() == 1

    def test_ws_chat_stop_unblocks_pending_approval_immediately(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        app = _make_app(tmp_path)
        decision_box: list[tuple[bool, str]] = []

        async def behavior(kw):
            approver = kw["config"].approver
            decision = await approver(
                ToolApprovalRequest(
                    tool_name="bash",
                    arguments={"command": "echo hi"},
                    request_id="req-stop-1",
                )
            )
            decision_box.append((decision.approved, decision.note))
            return AgentResult(text_output="", stop_reason="cancelled", turns=1)

        _install_fakes(monkeypatch, behavior)
        t0 = time.monotonic()
        with TestClient(app) as client:
            with client.websocket_connect("/ws/chat?session=stop-wait") as ws:
                assert ws.receive_json()["type"] == "connected"
                ws.send_json({"action": "user", "text": "run tool"})
                _collect_until(ws, ("approval_request",), cap=30)
                ws.send_json({"action": "stop"})
                tail = _collect_until(ws, ("result",), cap=30)
        elapsed = time.monotonic() - t0
        assert elapsed < 3.0
        assert tail[-1]["stop_reason"] == "cancelled"
        assert decision_box == [(False, "rejected")]

    def test_delete_session_unblocks_pending_approval_immediately(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        app = _make_app(tmp_path)
        decision_box: list[bool] = []

        async def behavior(kw):
            approver = kw["config"].approver
            decision = await approver(
                ToolApprovalRequest(
                    tool_name="bash",
                    arguments={"command": "echo hi"},
                    request_id="req-del-1",
                )
            )
            decision_box.append(decision.approved)
            return AgentResult(text_output="", stop_reason="cancelled", turns=1)

        _install_fakes(monkeypatch, behavior)
        with TestClient(app) as client:
            with client.websocket_connect("/ws/chat?session=del-wait") as ws:
                assert ws.receive_json()["type"] == "connected"
                ws.send_json({"action": "user", "text": "run tool"})
                _collect_until(ws, ("approval_request",), cap=30)
                t0 = time.monotonic()
                resp = client.delete("/api/chat/sessions/del-wait")
                elapsed = time.monotonic() - t0
        assert resp.status_code == 200
        assert elapsed < 3.0
        assert decision_box == [False]

    @pytest.mark.asyncio
    async def test_orphan_reap_wakes_pending_approval_waiters(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(chat_mod, "ORPHAN_GRACE_S", 0.01)
        monkeypatch.setattr(chat_mod, "ORPHAN_HARD_CANCEL_S", 0.2)
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        done_event = asyncio.Event()

        async def dummy_turn() -> None:
            await fut
            done_event.set()

        handle = _TurnHandle(
            cancel_event=asyncio.Event(),
            approval_waiters={"req-orphan": fut},
        )
        handle.task = asyncio.create_task(dummy_turn())
        sid = "orphan-approval-sid"
        _ACTIVE.set_scoped(None, sid, handle)
        try:
            await chat_mod._orphan_reap(sid, handle, ws_key=None)
            assert handle.cancel_event.is_set()
            assert fut.done() and fut.result() is False
            assert done_event.is_set()
        finally:
            _ACTIVE.pop_scoped(None, sid, None)
            if not handle.task.done():
                handle.task.cancel()


# ---------------------------------------------------------------------------
# 3. chat_protocol.py (rebuttal + vision/attachment guards)
# ---------------------------------------------------------------------------


class TestChatProtocolGuards:
    def test_rebuttal_allowed_and_suggested(self) -> None:
        assert "rebuttal" in proto_mod.ALLOWED_IDEA_WORKFLOWS
        parsed = proto_mod.parse_brief_json(
            json.dumps({
                "title": "回复审稿人",
                "goal": "逐条回应审稿意见并修订论文实验部分",
                "workflow_id": "rebuttal",
                "reason": "需要逐条返修",
            })
        )
        assert parsed is not None
        assert parsed["workflow_id"] == "rebuttal"

        for kw in ("审稿意见处理", "大修返修", "draft rebuttal", "reviewer 2 asked", "major revision"):
            wf_id, _ = proto_mod.suggest_workflow_from_text(kw)
            assert wf_id == "rebuttal"

        # Even when paper/manuscript also appears, rebuttal takes precedence
        wf_id, _ = proto_mod.suggest_workflow_from_text("请帮我根据审稿意见修改论文 manuscript")
        assert wf_id == "rebuttal"

    def test_image_parts_enforces_vision_disabled_and_max_images_for_path_refs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        uploads = tmp_path / "uploads"
        uploads.mkdir()
        atts = []
        for idx in range(proto_mod.VISION_MAX_IMAGES + 3):
            img = uploads / f"fig_{idx}.png"
            img.write_bytes(PNG_BYTES)
            atts.append({"name": img.name, "path": str(img), "mime_type": "image/png"})

        entry = {"role": "user", "content": "check figs", "attachments": atts}
        parts = proto_mod._image_parts_from_entry(entry, fence_root=uploads)
        assert len(parts) == proto_mod.VISION_MAX_IMAGES

        monkeypatch.setenv("RA_VISION_DISABLED", "1")
        assert proto_mod._image_parts_from_entry(entry, fence_root=uploads) == []

    def test_validate_attachment_refs_rejects_directories(self, tmp_path: Path) -> None:
        uploads = proto_mod._outputs_root(tmp_path) / "sid-dir" / "uploads"
        subdir = uploads / "nested_dir"
        subdir.mkdir(parents=True)
        err = proto_mod._validate_attachment_refs(
            tmp_path, "sid-dir", [{"name": "nested_dir", "path": str(subdir)}],
        )
        assert isinstance(err, str)
        assert "不是文件" in err

        real_file = subdir / "ok.txt"
        real_file.write_text("ok", encoding="utf-8")
        ok = proto_mod._validate_attachment_refs(
            tmp_path, "sid-dir", [{"name": "ok.txt", "path": str(real_file)}],
        )
        assert isinstance(ok, list) and len(ok) == 1

    def test_attachment_text_block_includes_oversized_and_vision_disabled_images(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        small = tmp_path / "small.png"
        small.write_bytes(PNG_BYTES)
        big = tmp_path / "big.png"
        big.write_bytes(PNG_BYTES + b"x" * 64)

        monkeypatch.setattr(proto_mod, "VISION_IMAGE_MAX_BYTES", len(PNG_BYTES) + 10)
        atts = [
            {"name": "small.png", "path": str(small), "mime_type": "image/png"},
            {"name": "big.png", "path": str(big), "mime_type": "image/png"},
        ]

        block = proto_mod._attachment_text_block(atts)
        assert "big.png" in block
        assert "small.png" not in block

        flat = proto_mod._content_for_llm({"role": "user", "content": "看图", "attachments": atts})
        assert isinstance(flat["content"], list)
        assert flat["content"][0]["type"] == "text"
        assert "big.png" in flat["content"][0]["text"]
        assert len(flat["content"]) == 2  # text + small image only

        monkeypatch.setenv("RA_VISION_DISABLED", "1")
        disabled_block = proto_mod._attachment_text_block(atts)
        assert "small.png" in disabled_block
        assert "big.png" in disabled_block
        flat_disabled = proto_mod._content_for_llm(
            {"role": "user", "content": "看图", "attachments": atts}
        )
        assert isinstance(flat_disabled["content"], str)
        assert "small.png" in flat_disabled["content"]
        assert "big.png" in flat_disabled["content"]


# ---------------------------------------------------------------------------
# 4. web/routes.py (Tabular upload + profile, safe .bib sync, error handling)
# ---------------------------------------------------------------------------


class TestRoutesTabularAndBibSync:
    def test_upload_tabular_multipart_saves_under_data_profiles_and_ingests(
        self, tmp_path: Path,
    ) -> None:
        app = _make_routes_app(tmp_path)
        csv_bytes = b"sample,value\nA,10.5\nB,20.5\n"
        with TestClient(app) as client:
            resp = client.post(
                "/api/sources/upload",
                files={"files": ("../evil/metrics.csv", csv_bytes, "text/csv")},
            )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["ok"] is True
        assert data["path"] == "data/metrics.csv"
        assert data["profile"]["row_count"] == 2
        assert data["profile"]["column_count"] == 2
        saved_file = tmp_path / "data" / "metrics.csv"
        assert saved_file.is_file()
        assert saved_file.read_bytes() == csv_bytes
        hits = app.state.source_store.search("metrics.csv", mode="keyword")
        assert hits

    def test_upload_tabular_profile_fail_open_on_corrupt_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        app = _make_routes_app(tmp_path)
        monkeypatch.setattr(
            routes_mod,
            "profile_dataset",
            lambda _p: (_ for _ in ()).throw(ImportError("missing openpyxl")),
        )
        with TestClient(app) as client:
            resp = client.post(
                "/api/sources/upload",
                files={"files": ("sheet.xlsx", b"not-a-real-xlsx", "application/octet-stream")},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["path"] == "data/sheet.xlsx"
        assert body["profile"] is None
        assert (tmp_path / "data" / "sheet.xlsx").is_file()
        assert app.state.source_store.list_sources()[0]["name"] == "sheet.xlsx"

    def test_upload_tabular_json_path_copies_into_data_and_profiles(self, tmp_path: Path) -> None:
        raw_dir = tmp_path / "raw"
        raw_dir.mkdir()
        tsv = raw_dir / "readings.tsv"
        tsv.write_text("id\tscore\n1\t9.5\n2\t8.5\n", encoding="utf-8")
        app = _make_routes_app(tmp_path)
        with TestClient(app) as client:
            resp = client.post("/api/sources/upload", json={"path": "raw/readings.tsv"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["path"] == "data/readings.tsv"
        assert body["profile"]["format"] == "tsv"
        assert (tmp_path / "data" / "readings.tsv").is_file()

    def test_sync_project_bib_dedup_title_year_disambiguates_key_and_preserves_gbk(
        self, tmp_path: Path,
    ) -> None:
        bib_path = tmp_path / "references" / "project_library.bib"
        bib_path.parent.mkdir(parents=True)
        gbk_entry = (
            "@article{smith2024physics,\n"
            "  author = {Alice Smith},\n"
            "  title = {桥梁物理信息神经网络综述},\n"
            "  year = {2024},\n"
            "  journal = {中国科学}\n"
            "}\n"
        )
        bib_path.write_bytes(gbk_entry.encode("gb18030"))

        app = _make_routes_app(tmp_path)
        with TestClient(app) as client:
            # Same (title, year) -> deduplicates without appending
            dup = client.post("/api/sources/import-paper", json={
                "title": "桥梁物理信息神经网络综述",
                "authors": ["Alice Smith"],
                "year": 2024,
            })
            assert dup.status_code == 200
            assert dup.json()["added_to_bib"] is False
            assert dup.json()["bib_key"] == "smith2024physics"

            # Different title, same (author, year, first word) -> key collides -> disambiguate to _2
            # Force exact colliding bib_key by using same first word "Physics" on two English papers
            first = client.post("/api/sources/import-paper", json={
                "title": "Physics Guided Bridge Analysis",
                "authors": ["Bob Lee"],
                "year": 2024,
                "abstract": "First paper abstract.",
            })
            assert first.status_code == 200
            assert first.json()["added_to_bib"] is True
            assert first.json()["bib_key"] == "lee2024physics"

            second = client.post("/api/sources/import-paper", json={
                "title": "Physics Inspired Crack Models",
                "authors": ["Bob Lee"],
                "year": 2024,
                "abstract": "Second paper abstract.",
            })
            assert second.status_code == 200
            assert second.json()["added_to_bib"] is True
            assert second.json()["bib_key"] == "lee2024physics_2"

        # Verify GBK original entry was not corrupted with U+FFFD
        decoded_text = bib_path.read_bytes().decode("gb18030")
        assert "桥梁物理信息神经网络综述" in decoded_text
        assert "\ufffd" not in decoded_text

        refs = parse_bibtex(str(bib_path))
        keys = [r.key for r in refs]
        assert keys == ["smith2024physics", "lee2024physics", "lee2024physics_2"]

        # Verify SourceStore did not overwrite lee2024physics.md with lee2024physics_2.md
        source_names = {s["name"] for s in app.state.source_store.list_sources()}
        assert "lee2024physics.md" in source_names
        assert "lee2024physics_2.md" in source_names

    def test_sync_project_bib_preserves_utf16_and_is_thread_safe(self, tmp_path: Path) -> None:
        bib_path = tmp_path / "references" / "utf16.bib"
        bib_path.parent.mkdir(parents=True)
        init_entry = "@article{init2024base,\n  title = {Base Paper},\n  year = {2024}\n}\n"
        bib_path.write_bytes(init_entry.encode("utf-16"))

        def worker(idx: int) -> tuple[str, bool]:
            return routes_mod._sync_project_bib(
                bib_path,
                bib_key="same2024key",
                doi="",
                entry_text=f"@article{{same2024key,\n  title = {{Paper {idx}}},\n  year = {{2024}}\n}}",
                title=f"Paper {idx}",
                year=2024,
            )

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(worker, range(6)))

        assert all(added for _, added in results)
        keys = {k for k, _ in results}
        assert len(keys) == 6
        raw = bib_path.read_bytes()
        assert raw.startswith((b"\xff\xfe", b"\xfe\xff"))
        refs = parse_bibtex(str(bib_path))
        assert len(refs) == 7

    def test_profile_analysis_dataset_returns_400_on_runtime_errors(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        bad_xlsx = data_dir / "broken.xlsx"
        bad_xlsx.write_bytes(b"not-a-zip")
        app = _make_routes_app(tmp_path)

        with TestClient(app) as client:
            # Corrupt xlsx raises ValueError in pandas/openpyxl -> 400 instead of 500
            r_bad = client.post("/api/analysis/profile", json={"path": "data/broken.xlsx"})
            assert r_bad.status_code == 400

            for exc_type in (OSError, ImportError, KeyError, TypeError, ValueError):
                monkeypatch.setattr(
                    routes_mod,
                    "profile_dataset",
                    lambda _p, e=exc_type: (_ for _ in ()).throw(e("boom")),
                )
                r = client.post("/api/analysis/profile", json={"path": "data/broken.xlsx"})
                assert r.status_code == 400
