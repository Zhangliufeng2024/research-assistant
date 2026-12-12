"""P2 修复回归测试：健壮性与债务清理。

每个测试对应 P2 修复清单中的一处改动（见 docs/plan 与 progress.md）：
- 引文缓存损坏条目不得抛 TypeError（citation_verify / academic_search）
- 重复 BibTeX key 不得静默折叠
- BibTeX 解码兜底（GB18030 / UTF-16 BOM 不再整份丢失）
- LaTeX 格式命令剥离（\\textit / \\emph 不再以字面量出现在 docx）
- docx 单一 w:cols 与分栏正文 run 格式保留
- ensure_output_folder / _image_parts_from_entry 的路径围栏
- 队列 cancel_job 支持 queued、claim_job 跳过 poison-pill 继续
- CitationGate min_pass_rate 真正绑定
- openai_compat 空 choices 视为 ServerError
- janitor gzip 追加不截断既有归档
- externalize_tool_result 独占创建避免同轮覆盖（TOCTOU）
"""

from __future__ import annotations

import asyncio
import gzip
import json
import time
from pathlib import Path

import httpx
import pytest

import research_assistant.tools.academic_search as acad_mod
import research_assistant.tools.citation_verify as cv_mod
from research_assistant.core import ensure_output_folder
from research_assistant.docgen import (
    DocumentTemplate,
    PaperBuilder,
    _clean_bibtex_text,
    parse_bibtex,
)
from research_assistant.gates.citation_gate import CitationGate
from research_assistant.kernel.context import externalize_tool_result
from research_assistant.llm.errors import ServerError
from research_assistant.llm.openai_compat import OpenAICompatClient
from research_assistant.runtime.janitor import JanitorConfig, _sweep_cold
from research_assistant.runtime.platform_store import PlatformStore
from research_assistant.web.chat_protocol import _image_parts_from_entry

# ---------------------------------------------------------------------------
# 引文核验缓存健壮性（citation_verify）
# ---------------------------------------------------------------------------


def _write_bib(path: Path, count: int = 1) -> Path:
    entries = "\n\n".join(
        f"@article{{key{i},\n title = {{Paper {i}}},\n author = {{A, B}},\n"
        f" year = {{2024}},\n doi = {{10.1000/p{i}}}\n}}"
        for i in range(count)
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(entries, encoding="utf-8")
    return path


class TestCitationCacheRobustness:
    def test_duplicate_bib_keys_both_in_results(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """P2：重复 BibTeX key 在 results_by_key 中静默折叠 → 两条都保留。"""
        bib = tmp_path / "references" / "references.bib"
        bib.parent.mkdir()
        bib.write_text(
            "@article{dup2024,\n title = {First Title},\n author = {A},\n year = {2024}}\n\n"
            "@article{dup2024,\n title = {Second Title},\n author = {B},\n year = {2024}}\n",
            encoding="utf-8",
        )
        cache_path = tmp_path / ".ra" / "citation_cache.json"
        cache_path.parent.mkdir()

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.crossref.org":
                return httpx.Response(200, json={"message": {"items": []}})
            if request.url.host == "api.openalex.org":
                return httpx.Response(200, json={"results": []})
            if request.url.host == "api.semanticscholar.org":
                return httpx.Response(200, json={"data": []})
            if request.url.host == "api.elsevier.com":
                return httpx.Response(200, json={"search-results": {"entry": []}})
            raise AssertionError(f"Unexpected HTTP host: {request.url}")

        async def _run() -> cv_mod.VerificationReport:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as fake_client:
                monkeypatch.setattr(cv_mod, "_shared_client", lambda: fake_client)
                return await cv_mod.verify_bibtex_file(bib, cache_path=cache_path)

        report = asyncio.run(_run())
        assert len(report.results) == 2
        titles = {r.title for r in report.results}
        assert {"First Title", "Second Title"} <= titles

    @pytest.mark.parametrize(
        "entry",
        [
            None,
            "corrupted",
            [],
            {"cached_at": None},
            {"cached_at": "not-a-number"},
            {"cached_at": [1, 2]},
        ],
    )
    def test_cache_entry_fresh_survives_corruption(self, entry: object) -> None:
        """P2：缓存条目损坏（cached_at 非数值等）→ 判为不新鲜，不抛 TypeError。"""
        assert cv_mod._cache_entry_fresh(entry, time.time()) is False

    def test_cache_entry_fresh_accepts_valid_entry(self) -> None:
        assert (
            cv_mod._cache_entry_fresh(
                {"cached_at": time.time(), "schema_version": cv_mod._CACHE_SCHEMA_VERSION},
                time.time(),
            )
            is True
        )

    def test_academic_search_corrupted_disk_cache_falls_through(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """P2：academic_search 磁盘缓存条目损坏 → 不中断，落到在线检索（这里 mock 为失败）。"""
        acad_mod.clear_cache()
        query = "corrupted cache probe"
        q_key = acad_mod._query_cache_key(query, 10, None, None, "both")
        disk_path = tmp_path / ".ra" / "academic_search_cache.json"
        disk_path.parent.mkdir()
        disk_path.write_text(
            json.dumps({q_key: {"cached_at": None, "results": [{"title": "stale"}]}}),
            encoding="utf-8",
        )

        async def _fail(*_args: object, **_kwargs: object) -> tuple[list[dict], str]:
            return [], "boom"

        monkeypatch.setattr(acad_mod, "_search_crossref", _fail)
        monkeypatch.setattr(acad_mod, "_search_openalex", _fail)

        result = asyncio.run(
            acad_mod.academic_search(query, max_results=10, sandbox=str(tmp_path))
        )
        assert result.startswith("Error: academic_search failed")

    def test_academic_search_valid_disk_cache_hits(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """P2 对照：完好缓存条目仍正常命中，且坏条目不影响他条。"""
        acad_mod.clear_cache()
        query = "valid cache probe"
        q_key = acad_mod._query_cache_key(query, 10, None, None, "both")
        disk_path = tmp_path / ".ra" / "academic_search_cache.json"
        disk_path.parent.mkdir()
        disk_path.write_text(
            json.dumps(
                {
                    q_key: {
                        "cached_at": time.time(),
                        "results": [{"title": "Cached Paper", "doi": "10.1/x"}],
                    }
                }
            ),
            encoding="utf-8",
        )

        def _unexpected_client() -> httpx.AsyncClient:
            raise AssertionError("Disk cache hit should not invoke _shared_client")

        monkeypatch.setattr(acad_mod, "_shared_client", _unexpected_client)
        result = asyncio.run(
            acad_mod.academic_search(query, max_results=10, sandbox=str(tmp_path))
        )
        assert "Cached Paper" in result

    def test_academic_search_inflight_leader_cancel_preserves_waiter(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Cancelling the first _INFLIGHT caller must not cancel a sibling waiter."""

        async def _run() -> None:
            started = asyncio.Event()
            release = asyncio.Event()
            shared_cancelled = asyncio.Event()

            async def handler(request: httpx.Request) -> httpx.Response:
                started.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    shared_cancelled.set()
                    raise
                if request.url.host == "api.crossref.org":
                    return httpx.Response(200, json={
                        "message": {"items": [{"DOI": "10.1/survived", "title": ["Survived Paper"]}]},
                    })
                return httpx.Response(200, json={"results": []})

            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as fake_client:
                monkeypatch.setattr(acad_mod, "_shared_client", lambda: fake_client)

                leader = asyncio.create_task(
                    acad_mod.academic_search("shared inflight query", sandbox=str(tmp_path))
                )
                await asyncio.wait_for(started.wait(), timeout=2.0)

                waiter = asyncio.create_task(
                    acad_mod.academic_search("shared inflight query", sandbox=str(tmp_path))
                )
                await asyncio.sleep(0)

                leader.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await leader
                assert not shared_cancelled.is_set()

                release.set()
                out = await asyncio.wait_for(waiter, timeout=2.0)
                assert "Survived Paper" in out

        asyncio.run(_run())

    def test_academic_search_inflight_cancels_shared_task_when_last_waiter_cancels(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Cancelling all waiters cancels the shared _INFLIGHT task."""

        async def _run() -> None:
            started = asyncio.Event()
            release = asyncio.Event()
            shared_cancelled = asyncio.Event()

            async def handler(request: httpx.Request) -> httpx.Response:
                started.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    shared_cancelled.set()
                    raise
                return httpx.Response(200, json={"results": []})

            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as fake_client:
                monkeypatch.setattr(acad_mod, "_shared_client", lambda: fake_client)

                w1 = asyncio.create_task(
                    acad_mod.academic_search("cancel all query", sandbox=str(tmp_path))
                )
                await asyncio.wait_for(started.wait(), timeout=2.0)
                w2 = asyncio.create_task(
                    acad_mod.academic_search("cancel all query", sandbox=str(tmp_path))
                )
                await asyncio.sleep(0)

                w1.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await w1
                assert not shared_cancelled.is_set()

                w2.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await w2
                await asyncio.wait_for(shared_cancelled.wait(), timeout=2.0)

        asyncio.run(_run())

    def test_verify_batch_reraises_cancelled_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """_verify_batch must propagate CancelledError instead of recording it in results."""
        from research_assistant.docgen import Reference

        async def _fake_verify_one(*_args: object, **_kwargs: object) -> cv_mod.CitationResult:
            raise asyncio.CancelledError()

        monkeypatch.setattr(cv_mod, "_verify_one", _fake_verify_one)
        refs = [Reference(key="k1", title="Some Title", year=2024, authors="A")]

        async def _run() -> list:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r: httpx.Response(200))
            ) as fake_client:
                monkeypatch.setattr(cv_mod, "_shared_client", lambda: fake_client)
                return await cv_mod._verify_batch(refs, "", "")

        with pytest.raises(asyncio.CancelledError):
            asyncio.run(_run())


# ---------------------------------------------------------------------------
# BibTeX 解码与 LaTeX 清洗（docgen）
# ---------------------------------------------------------------------------


class TestBibtexDecodingAndCleaning:
    def test_clean_bibtex_text_strips_formatting_commands(self) -> None:
        """P2：\\textit / \\emph 剥命令留内容，docx 不再出现字面 \\textitFoo。"""
        out = _clean_bibtex_text(r"\textit{Foo} and \emph{Bar}")
        assert out == "Foo and Bar"
        assert "\\" not in out

    def test_parse_bibtex_gb18030_not_dropped(self, tmp_path: Path) -> None:
        """P2：GB18030 编码 .bib 解码兜底，不再静默 return []。"""
        bib = tmp_path / "legacy.bib"
        bib.write_bytes(
            "@article{zhou2020,\n title = {混凝土裂缝检测},\n author = {周, 三},\n year = {2020}}\n".encode(
                "gb18030"
            )
        )
        refs = parse_bibtex(str(bib))
        assert len(refs) == 1
        assert refs[0].title == "混凝土裂缝检测"

    def test_parse_bibtex_utf16_bom(self, tmp_path: Path) -> None:
        bib = tmp_path / "utf16.bib"
        bib.write_bytes(
            b"\xff\xfe"
            + "@article{li2021,\n title = {桥梁健康监测},\n year = {2021}}\n".encode("utf-16")
        )
        refs = parse_bibtex(str(bib))
        assert len(refs) == 1
        assert refs[0].title == "桥梁健康监测"


# ---------------------------------------------------------------------------
# docx 双栏与 run 格式（M1 / M2）
# ---------------------------------------------------------------------------


class TestDocgenColumnsAndRuns:
    def test_two_column_template_has_single_w_cols_with_num_2(self, tmp_path: Path) -> None:
        """P2-M1：sectPr 下恰好一个 w:cols 且 num=2（重复 w:cols 修复）。"""
        from docx import Document
        from docx.oxml.ns import qn

        two_col = DocumentTemplate(name="two_col", display_name="Two Column", columns=2)
        paper = PaperBuilder("Two Column Check", template=two_col)
        paper.add_section("Introduction", "Body text.")
        out = tmp_path / "m1.docx"
        paper.save(str(out))
        doc = Document(str(out))
        assert len(doc.sections) >= 2
        cols = doc.sections[-1]._sectPr.findall(qn("w:cols"))
        assert len(cols) == 1
        assert cols[0].get(qn("w:num")) == "2"

    def test_split_cite_runs_keep_formatting(self) -> None:
        """P2-M2：跨 run 的 cite key 替换只动目标片段，前后 run 格式保留。"""
        paper2 = PaperBuilder("Run Format Check")
        paper2._cite_key_to_num = {"key1": 3}
        p = paper2.doc.add_paragraph()
        p.add_run("Intro ")
        r1 = p.add_run("Text [key")
        r1.bold = True
        r2 = p.add_run("1] more")
        r2.italic = True
        r3 = p.add_run(" end")
        r3.bold = True
        paper2._resolve_all_references()
        assert p.text == "Intro Text [3] more end"
        assert len(p.runs) == 4
        assert p.runs[0].text == "Intro "
        assert p.runs[3].text == " end"
        assert p.runs[3].bold is True
        assert p.runs[1].bold is True
        assert p.runs[2].italic is True


# ---------------------------------------------------------------------------
# 路径围栏（ensure_output_folder / _image_parts_from_entry）
# ---------------------------------------------------------------------------


class TestPathFences:
    def test_ensure_output_folder_rejects_outside_absolute(self, tmp_path: Path) -> None:
        """P2：custom_dir 绝对路径越出 cwd → ValueError 围栏拒绝。"""
        outside = tmp_path.parent / "elsewhere"
        with pytest.raises(ValueError, match="输出目录必须位于工作目录内"):
            ensure_output_folder(tmp_path, str(outside))

    def test_ensure_output_folder_accepts_relative_inside(self, tmp_path: Path) -> None:
        out = ensure_output_folder(tmp_path, "writing_outputs")
        assert out.is_dir()
        assert out.parent.resolve() == tmp_path.resolve()

    def test_image_parts_skips_paths_outside_fence(self, tmp_path: Path) -> None:
        """P2：附件路径越出 fence_root → 跳过；内部路径 → 正常编码。"""
        fence = tmp_path / "session"
        fence.mkdir()
        inside = fence / "figure.png"
        inside.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
        outside = tmp_path / "secret.png"
        outside.write_bytes(b"\x89PNG\r\n\x1a\n" + b"1" * 32)

        entry = {
            "attachments": [
                {"path": str(inside)},
                {"path": str(outside)},
            ]
        }
        parts = _image_parts_from_entry(entry, fence_root=fence)
        assert len(parts) == 1
        assert parts[0]["type"] == "image"
        assert parts[0]["media_type"] == "image/png"

    def test_image_parts_skips_missing_files(self, tmp_path: Path) -> None:
        fence = tmp_path / "session"
        fence.mkdir()
        entry = {"attachments": [{"path": str(fence / "ghost.png")}]}
        assert _image_parts_from_entry(entry, fence_root=fence) == []


# ---------------------------------------------------------------------------
# 任务队列（cancel_job / claim_job poison-pill）
# ---------------------------------------------------------------------------


class TestJobQueue:
    def test_cancel_queued_job(self, tmp_path: Path) -> None:
        """P2：cancel_job 可取消 queued 任务，且不再被 claim。"""
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        project = store.ensure_project(tmp_path)
        job = store.enqueue_job(
            project_id=project["id"], workflow_id="wf", payload={"q": 1}
        )
        row = store.cancel_job(job["id"])
        assert row is not None
        assert row["status"] == "cancelled"
        assert store.claim_job(worker_id="w1") is None

    def test_cancel_unknown_job_returns_none(self, tmp_path: Path) -> None:
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        store.ensure_project(tmp_path)
        assert store.cancel_job("no-such-job") is None

    def test_claim_job_skips_poison_and_continues(self, tmp_path: Path) -> None:
        """P2：超过最大尝试次数的行标记 failed 并跳过，不阻塞后续任务。"""
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        project = store.ensure_project(tmp_path)
        pid = project["id"]

        poison = store.enqueue_job(
            project_id=pid, workflow_id="poison", payload={}, max_attempts=1
        )
        claimed = store.claim_job(worker_id="w1", lease_seconds=300)
        assert claimed["id"] == poison["id"]

        # 直接把 lease_until 改到过去模拟 worker 崩溃（effective_lease 有下限，
        # 不能通过负 lease_seconds 触发）。
        with store._connect() as conn:
            conn.execute(
                "UPDATE job_queue SET lease_until = ? WHERE id = ?",
                (time.time() - 10, poison["id"]),
            )

        healthy = store.enqueue_job(project_id=pid, workflow_id="healthy", payload={})
        nxt = store.claim_job(worker_id="w2", lease_seconds=300)
        assert nxt is not None
        assert nxt["id"] == healthy["id"]

        rows = store.list_jobs(pid, limit=10)
        poison_row = next(r for r in rows if r["id"] == poison["id"])
        assert poison_row["status"] == "failed"
        assert "超过最大尝试次数" in (poison_row["last_error"] or "")


# ---------------------------------------------------------------------------
# CitationGate min_pass_rate 绑定
# ---------------------------------------------------------------------------


class TestCitationGateMinPassRate:
    def test_gate_fails_when_rate_below_min_pass_rate(self, tmp_path: Path) -> None:
        """P2：unverified=0 但 verification_rate 低于阈值 → Gate 仍失败。"""
        bib = _write_bib(tmp_path / "references" / "references.bib", count=1)
        from research_assistant.tools.citation_verify import VerificationReport

        report = VerificationReport(
            bib_path=str(bib), total=10, verified=9, uncertain=1, unverified=0,
        )
        gate = CitationGate(
            bib, min_pass_rate=0.95, verify_fn=lambda p: report
        )
        result = asyncio.run(gate.run({}))
        assert result.passed is False
        assert any("verification rate" in f and "below required" in f for f in result.failures)
        assert result.details["min_pass_rate"] == 0.95

    def test_gate_passes_when_rate_meets_threshold(self, tmp_path: Path) -> None:
        bib = _write_bib(tmp_path / "references" / "references.bib", count=1)
        from research_assistant.tools.citation_verify import VerificationReport

        report = VerificationReport(bib_path=str(bib), total=10, verified=9, uncertain=1, unverified=0)
        gate = CitationGate(bib, min_pass_rate=0.90, verify_fn=lambda p: report)
        result = asyncio.run(gate.run({}))
        assert result.passed is True

    def test_gate_missing_bib_fails(self, tmp_path: Path) -> None:
        gate = CitationGate(tmp_path / "missing" / "references.bib", verify_fn=lambda p: None)
        result = asyncio.run(gate.run({}))
        assert result.passed is False
        assert any("not found" in f for f in result.failures)


# ---------------------------------------------------------------------------
# openai_compat 空 choices
# ---------------------------------------------------------------------------


class TestOpenAICompatEmptyChoices:
    def test_empty_choices_raises_server_error(self) -> None:
        """P2：{"choices": []} 不是成功响应 → 可重试的 ServerError。"""
        client = OpenAICompatClient.__new__(OpenAICompatClient)
        with pytest.raises(ServerError):
            client._parse_response({"choices": []})


# ---------------------------------------------------------------------------
# janitor gzip 追加
# ---------------------------------------------------------------------------


class TestJanitorGzipAppend:
    def test_sweep_cold_appends_without_truncation(self, tmp_path: Path) -> None:
        """P2：冷层压缩对已有 .gz 追加（多成员 gzip），不截断既有归档。"""
        cwd = tmp_path
        sid = "sess-gzip"
        cfg = JanitorConfig(cold_days=0.0, warm_days=0.0)
        # _sweep_cold 只做 +=，不初始化键；与 run_janitor 的初始 stats 保持一致
        stats: dict[str, int] = {
            "archived": 0, "gzipped": 0, "drafts_removed": 0,
            "changes_evicted": 0, "rotated": 0, "tmp_removed": 0,
            "tool_outputs_removed": 0, "audit_rotated": 0, "db_rows_removed": 0,
        }

        def _make_events() -> Path:
            d = cwd / ".ra" / "sessions" / sid
            d.mkdir(parents=True, exist_ok=True)
            f = d / "events.jsonl"
            f.write_text('{"k": 1}\n{"k": 2}\n', encoding="utf-8")
            return f

        _make_events()
        _sweep_cold(cwd, None, cfg, stats)
        assert stats["gzipped"] == 1
        gz = cwd / ".ra" / "sessions" / sid / "events.jsonl.gz"
        first_pass = gzip.decompress(gz.read_bytes()).decode("utf-8")

        # 第二轮：events 重新出现（模拟新事件），再次压缩必须追加而非覆盖
        _make_events()
        _sweep_cold(cwd, None, cfg, stats)
        assert stats["gzipped"] == 2
        combined = gzip.decompress(gz.read_bytes()).decode("utf-8")
        assert combined.startswith(first_pass)
        assert '{"k": 1}' in combined
        assert not (cwd / ".ra" / "sessions" / sid / "events.jsonl").exists()


# ---------------------------------------------------------------------------
# externalize_tool_result TOCTOU
# ---------------------------------------------------------------------------


class TestExternalizeToolResult:
    def test_same_turn_same_tool_creates_distinct_files(self, tmp_path: Path) -> None:
        """P2：同轮同工具两次外化 → 独占创建两个文件，互不覆盖。"""
        artifacts = tmp_path / "artifacts"
        big = "x" * 5000
        out1 = externalize_tool_result(big, "search", 7, artifacts)
        out2 = externalize_tool_result(big.replace("x", "y", 1), "search", 7, artifacts)
        assert out1 != out2
        m1 = out1.split('"', 2)[-2]  # 提示语里带引号的路径
        m2 = out2.split('"', 2)[-2]
        assert Path(m1).read_text(encoding="utf-8") == big
        assert Path(m2).read_text(encoding="utf-8") == big.replace("x", "y", 1)

    def test_short_result_not_externalized(self, tmp_path: Path) -> None:
        assert externalize_tool_result("short", "tool", 1, tmp_path / "a") == "short"
