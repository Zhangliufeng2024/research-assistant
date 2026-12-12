"""Tests for research_assistant.steer — drain_steer_queue and SteerReader."""

import asyncio
import sys
import threading
import types

import pytest

from research_assistant.agent import _drain_steer_queue
from research_assistant.steer import SteerReader, _unix_reader, _win_reader


class TestDrainSteerQueue:
    def test_none_queue(self):
        messages = []
        result = _drain_steer_queue(None, messages)
        assert result == []
        assert messages == []

    def test_empty_queue(self):
        queue = asyncio.Queue()
        messages = []
        result = _drain_steer_queue(queue, messages)
        assert result == []
        assert messages == []

    def test_single_message(self):
        queue = asyncio.Queue()
        queue.put_nowait("focus on methods")
        messages = [{"role": "assistant", "content": "Working..."}]
        result = _drain_steer_queue(queue, messages)
        assert result == ["focus on methods"]
        assert len(messages) == 2
        assert messages[-1]["role"] == "user"
        assert "[USER STEER]: focus on methods" in messages[-1]["content"]

    def test_multiple_messages_batched(self):
        queue = asyncio.Queue()
        queue.put_nowait("change topic")
        queue.put_nowait("add more citations")
        messages = []
        result = _drain_steer_queue(queue, messages)
        assert len(result) == 2
        assert len(messages) == 1
        assert "[USER STEER]: change topic" in messages[0]["content"]
        assert "[USER STEER]: add more citations" in messages[0]["content"]

    def test_queue_is_drained(self):
        queue = asyncio.Queue()
        queue.put_nowait("msg1")
        queue.put_nowait("msg2")
        messages = []
        _drain_steer_queue(queue, messages)
        assert queue.empty()
        result2 = _drain_steer_queue(queue, messages)
        assert result2 == []


class TestSteerReader:
    def test_start_is_idempotent_and_delivers_lines_across_threads(self, monkeypatch):
        import research_assistant.steer as steer_mod

        calls = 0

        def _fake_reader(put, stop_event):
            nonlocal calls
            calls += 1
            put("focus on evaluation")
            put("cite 2025 papers")
            stop_event.wait(timeout=2.0)

        monkeypatch.setattr(steer_mod, "_win_reader", _fake_reader)
        monkeypatch.setattr(steer_mod, "_unix_reader", _fake_reader)

        async def _run():
            loop = asyncio.get_running_loop()
            queue: asyncio.Queue[str] = asyncio.Queue()
            reader = SteerReader()
            reader.start(queue, loop)
            first_thread = reader._thread
            reader.start(queue, loop)  # idempotent
            assert reader._thread is first_thread

            msg1 = await asyncio.wait_for(queue.get(), timeout=2.0)
            msg2 = await asyncio.wait_for(queue.get(), timeout=2.0)
            reader.stop(timeout=2.0)
            return msg1, msg2

        m1, m2 = asyncio.run(_run())
        assert calls == 1
        assert (m1, m2) == ("focus on evaluation", "cite 2025 papers")

    def test_win_reader_handles_chars_backspace_special_keys_and_ctrl_c(self, monkeypatch):
        keys = iter(["a", "b", "\x08", "c", "\xe0", "H", "\r", "\x03"])
        sent: list[str] = []
        stop = threading.Event()

        def _kbhit():
            return True

        def _getwch():
            try:
                return next(keys)
            except StopIteration:
                stop.set()
                return "\x03"

        fake_msvcrt = types.SimpleNamespace(kbhit=_kbhit, getwch=_getwch)
        monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)

        _win_reader(sent.append, stop)
        assert sent == ["ac"]

    def test_unix_reader_reads_lines_and_stops_on_eof(self, monkeypatch):
        chars = iter(["h", "i", "\n", ""])
        sent: list[str] = []
        stop = threading.Event()

        fake_select = types.SimpleNamespace(
            select=lambda r, _w, _x, _t: (r, [], []),
        )
        fake_stdin = types.SimpleNamespace(read=lambda _n: next(chars, ""))
        monkeypatch.setitem(sys.modules, "select", fake_select)
        monkeypatch.setattr(sys, "stdin", fake_stdin)

        _unix_reader(sent.append, stop)
        assert sent == ["hi"]

    @pytest.mark.asyncio
    async def test_real_thread_roundtrip_with_win_reader(self, monkeypatch):
        keys = iter(list("steer one\r") + list("steer two\n"))
        fake_msvcrt = types.SimpleNamespace(
            kbhit=lambda: True,
            getwch=lambda: next(keys, "\x03"),
        )
        monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
        monkeypatch.setattr(sys, "platform", "win32")

        reader = SteerReader()
        queue: asyncio.Queue[str] = asyncio.Queue()
        reader.start(queue, asyncio.get_running_loop())
        try:
            got = [
                await asyncio.wait_for(queue.get(), timeout=2.0),
                await asyncio.wait_for(queue.get(), timeout=2.0),
            ]
        finally:
            reader.stop(timeout=2.0)
        assert got == ["steer one", "steer two"]
