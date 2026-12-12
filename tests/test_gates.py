"""Tests for research_assistant.gates — citation and document gates."""

import pytest

from research_assistant.gates import (
    CitationGate,
    DocGate,
    FigureGate,
    GateReport,
    GateResult,
    render_gate_report_md,
)
from research_assistant.tools.citation_verify import CitationResult, VerificationReport


def _report(*statuses: str) -> VerificationReport:
    rep = VerificationReport(total=len(statuses))
    for i, s in enumerate(statuses):
        rep.results.append(CitationResult(
            key=f"key{i}", title=f"Paper {i}", status=s,
            confidence=0.95 if s == "verified" else 0.3,
            doi="", year=2024, authors="Author",
        ))
        if s == "verified":
            rep.verified += 1
        elif s == "uncertain":
            rep.uncertain += 1
        else:
            rep.unverified += 1
    return rep


class TestCitationGate:
    @pytest.mark.asyncio
    async def test_all_verified_passes(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text("@article{a, title={t}}")
        gate = CitationGate(bib, verify_fn=lambda p: _report("verified", "verified"))
        result = await gate.run({})
        assert result.passed
        assert result.details["unverified"] == 0

    @pytest.mark.asyncio
    async def test_unverified_blocks(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text("@article{a, title={t}}")
        gate = CitationGate(bib, verify_fn=lambda p: _report("verified", "unverified"))
        result = await gate.run({})
        assert not result.passed
        assert any("UNVERIFIED [key1]" in f for f in result.failures)

    @pytest.mark.asyncio
    async def test_uncertain_counts_toward_pass(self, tmp_path):
        """P2 修复：uncertain 计入 pass_rate（details 中 pass_rate=1.0），
        但通过判定绑定 verification_rate——全 uncertain 的 bib 不再伪装通过。"""
        bib = tmp_path / "refs.bib"
        bib.write_text("@article{a, title={t}}")
        gate = CitationGate(
            bib, min_pass_rate=0.90,
            verify_fn=lambda p: _report("uncertain", "uncertain", "uncertain"),
        )
        result = await gate.run({})
        # all-uncertain: verification_rate = 0/3 = 0 < 0.90 → fail（尽管 pass_rate = 1.0）
        assert not result.passed
        assert any("verification rate" in f and "below required" in f for f in result.failures)
        assert result.details["pass_rate"] == 1.0
        assert result.details["uncertain"] == 3

    @pytest.mark.asyncio
    async def test_high_uncertain_rate_still_passes_when_verified_enough(self, tmp_path):
        """对照：verified 占比达标时，少量 uncertain 不阻断通过。"""
        bib = tmp_path / "refs.bib"
        bib.write_text("@article{a, title={t}}")
        gate = CitationGate(
            bib, min_pass_rate=0.90,
            verify_fn=lambda p: _report("verified", "verified", "verified", "verified",
                                        "verified", "verified", "verified", "verified",
                                        "verified", "uncertain"),
        )
        result = await gate.run({})
        assert result.passed
        assert result.details["verification_rate"] == 0.9
        assert result.details["uncertain"] == 1

    @pytest.mark.asyncio
    async def test_missing_bib_fails(self, tmp_path):
        gate = CitationGate(tmp_path / "nope.bib")
        result = await gate.run({})
        assert not result.passed
        assert "not found" in result.failures[0]

    @pytest.mark.asyncio
    async def test_report_saved(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text("@article{a, title={t}}")
        out = tmp_path / "sources" / "CITATION_VERIFICATION.md"
        gate = CitationGate(
            bib, report_output=out,
            verify_fn=lambda p: _report("verified"),
        )
        await gate.run({})
        assert out.exists()


class TestGateReport:
    def test_passed_ignores_warn_severity(self):
        report = GateReport(results=[
            GateResult(name="a", passed=True),
            GateResult(name="b", passed=False, severity="warn", failures=["minor"]),
        ])
        assert report.passed
        assert report.blocking_failures == []

    def test_blocking_failure_detected(self):
        report = GateReport(results=[GateResult(name="a", passed=False, failures=["x"])])
        assert not report.passed
        assert "[a] x" in report.blocking_failures

    def test_save_load_roundtrip(self, tmp_path):
        report = GateReport(results=[
            GateResult(name="citations", passed=False, failures=["bad key"],
                       details={"total": 3}),
        ], revision_round=2)
        path = tmp_path / "gates_report.json"
        report.save(path)
        loaded = GateReport.load(path)
        assert loaded.revision_round == 2
        assert not loaded.passed
        assert loaded.results[0].details["total"] == 3

    def test_render_md_lists_failures(self):
        report = GateReport(results=[
            GateResult(name="doc", passed=False, failures=["missing sections: Methods"]),
        ])
        md = render_gate_report_md(report)
        assert "FAIL" in md
        assert "missing sections: Methods" in md


def _make_docx(path, sections, body_words=50, figure_refs=(), placeholder=None):
    from docx import Document

    doc = Document()
    doc.add_paragraph("Title of the Paper")
    for s in sections:
        doc.add_heading(s, level=1)
        doc.add_paragraph(" ".join(["word"] * body_words))
    for ref in figure_refs:
        doc.add_paragraph(f"See figures/{ref} for details.")
    if placeholder:
        doc.add_paragraph(placeholder)
    doc.save(str(path))


class TestDocGate:
    @pytest.mark.asyncio
    async def test_complete_document_passes(self, tmp_path):
        docx = tmp_path / "manuscript.docx"
        _make_docx(docx, ["Introduction", "Methods", "Results"],
                   figure_refs=["fig1.png"])
        figs = tmp_path / "figures"
        figs.mkdir()
        (figs / "fig1.png").write_bytes(b"png")

        gate = DocGate(docx, expected_sections=["Introduction", "Methods", "Results"],
                       figures_dir=figs, target_words=150)
        result = await gate.run({})
        assert result.passed, result.failures

    @pytest.mark.asyncio
    async def test_missing_section_fails(self, tmp_path):
        docx = tmp_path / "m.docx"
        _make_docx(docx, ["Introduction"])
        gate = DocGate(docx, expected_sections=["Introduction", "Discussion"])
        result = await gate.run({})
        assert not result.passed
        assert any("Discussion" in f for f in result.failures)

    @pytest.mark.asyncio
    async def test_placeholder_fails(self, tmp_path):
        docx = tmp_path / "m.docx"
        _make_docx(docx, ["Introduction"], placeholder="TODO: add more citations")
        gate = DocGate(docx, expected_sections=["Introduction"])
        result = await gate.run({})
        assert not result.passed
        assert any("placeholder" in f.lower() for f in result.failures)

    @pytest.mark.asyncio
    async def test_missing_figure_file_fails(self, tmp_path):
        docx = tmp_path / "m.docx"
        _make_docx(docx, ["Introduction"], figure_refs=["ghost.png"])
        figs = tmp_path / "figures"
        figs.mkdir()
        gate = DocGate(docx, expected_sections=["Introduction"], figures_dir=figs)
        result = await gate.run({})
        assert not result.passed
        assert any("ghost.png" in f for f in result.failures)

    @pytest.mark.asyncio
    async def test_word_floor_fails(self, tmp_path):
        docx = tmp_path / "m.docx"
        _make_docx(docx, ["Introduction"], body_words=20)
        gate = DocGate(docx, expected_sections=["Introduction"], target_words=5_000)
        result = await gate.run({})
        assert not result.passed
        assert any("below floor" in f for f in result.failures)

    @pytest.mark.asyncio
    async def test_missing_file_fails(self, tmp_path):
        gate = DocGate(tmp_path / "ghost.docx")
        result = await gate.run({})
        assert not result.passed


def test_count_words_cjk_and_mixed():
    from research_assistant.gates.doc_gate import count_words

    assert count_words("基于深度学习的结构健康监测方法研究") == 17
    assert count_words("PINN model 参数化分析 with 120 samples") == 10
    assert count_words("plain english words here") == 4


class TestDocGateHygieneChecks:
    @pytest.mark.asyncio
    async def test_catches_unresolved_bib_keys_and_hygiene_defects(self, tmp_path):
        from docx import Document

        bib = tmp_path / "refs.bib"
        bib.write_text("@article{lian2025review, title={Review}, year={2025}}\n", encoding="utf-8")

        docx = tmp_path / "bad.docx"
        doc = Document()
        doc.add_paragraph("Author Name")
        doc.add_heading("Introduction", level=1)
        doc.add_paragraph("Prior work [lian2025review] has **bold leak** and [??fig_x].")
        doc.add_paragraph("Table 1. 表1 重复前缀")
        doc.add_paragraph("见表3 详细数据。")
        t = doc.add_table(rows=1, cols=1)
        t.rows[0].cells[0].text = "Only 1 table"
        doc.add_paragraph(r"[1] Kishii and others. Optics \& Lasers.")
        doc.save(str(docx))

        gate = DocGate(docx, expected_sections=["Introduction"], bib_path=bib)
        res = await gate.run({})
        assert not res.passed
        joined = "\n".join(res.failures)
        assert "placeholder" in joined.lower()
        assert "unresolved BibTeX citation keys" in joined
        assert "lian2025review" in joined
        assert "raw Markdown bold" in joined
        assert "duplicate figure/table caption prefix" in joined
        assert "raw LaTeX syntax" in joined
        assert "exceed actual Word table count" in joined


def _make_valid_png(width: int = 120, height: int = 120) -> bytes:
    import struct
    import zlib

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    # Non-uniform pixel pattern so blank/uniform PNG detection does not reject test fixtures.
    row = b"\x00\xff\x00\x00" + b"\x00\xff\x00" * (width - 1) if width > 0 else b"\x00"
    raw = row * height
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


class TestFigureGate:
    @pytest.mark.asyncio
    async def test_valid_png_passes(self, tmp_path):
        figs = tmp_path / "figures"
        figs.mkdir()
        (figs / "fig1.png").write_bytes(_make_valid_png(200, 150))

        gate = FigureGate(figs, expected_figures=["fig1.png"])
        res = await gate.run({})
        assert res.passed, res.failures
        assert res.details["dimensions"]["fig1.png"] == [200, 150]

    @pytest.mark.asyncio
    async def test_png_ihdr_fallback_without_pillow(self, tmp_path, monkeypatch):
        import builtins

        real_import = builtins.__import__

        def block_pil(name, *args, **kwargs):
            if name == "PIL" or name.startswith("PIL."):
                raise ImportError("Pillow blocked")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", block_pil)

        figs = tmp_path / "figures"
        figs.mkdir()
        (figs / "fig1.png").write_bytes(_make_valid_png(160, 120))
        (figs / "tiny.png").write_bytes(_make_valid_png(32, 32))

        ok_res = await FigureGate(figs, expected_figures=["fig1.png"]).run({})
        assert ok_res.passed, ok_res.failures
        assert ok_res.details["dimensions"]["fig1.png"] == [160, 120]

        small_res = await FigureGate(figs, expected_figures=["tiny.png"]).run({})
        assert not small_res.passed
        assert any("below minimum" in f for f in small_res.failures)

    @pytest.mark.asyncio
    async def test_missing_empty_and_bad_header_fail(self, tmp_path):
        figs = tmp_path / "figures"
        figs.mkdir()
        (figs / "empty.png").write_bytes(b"")
        (figs / "bad.png").write_bytes(b"NOT_AN_IMAGE" * 10)

        gate = FigureGate(
            figs,
            expected_figures=["missing.png", "empty.png", "bad.png"],
        )
        res = await gate.run({})
        assert not res.passed
        joined = "\n".join(res.failures)
        assert "figure not found: missing.png" in joined
        assert "empty or too small" in joined
        assert "invalid PNG/JPEG image header: bad.png" in joined

    @pytest.mark.asyncio
    async def test_inspect_fn_sync_and_async(self, tmp_path):
        figs = tmp_path / "figures"
        figs.mkdir()
        (figs / "fig1.png").write_bytes(_make_valid_png(150, 150))

        seen: list[str] = []

        async def async_reject(path):
            seen.append(path.name)
            return (False, "overlapping axis labels")

        res = await FigureGate(figs, expected_figures=["fig1.png"], inspect_fn=async_reject).run({})
        assert not res.passed
        assert seen == ["fig1.png"]
        assert any("overlapping axis labels" in f for f in res.failures)

        res_ok = await FigureGate(figs, expected_figures=["fig1.png"], inspect_fn=lambda p: True).run({})
        assert res_ok.passed
        assert res_ok.details["inspected"] == ["fig1.png"]


# ---------------------------------------------------------------------------
# (a) FigureGate 视觉审图：无视觉配置 / 假 inspect_fn 拒绝 / inspect_fn 抛异常
# ---------------------------------------------------------------------------

class TestFigureGateVisionInspection:
    """RA-CORE-15：FigureGate 多模态审图的三种关键路径。"""

    @pytest.mark.asyncio
    async def test_no_vision_config_still_passes_on_resolution(self, tmp_path):
        """无视觉配置（inspect_fn=None）时行为不变：只看分辨率/格式。"""
        figs = tmp_path / "figures"
        figs.mkdir()
        (figs / "fig1.png").write_bytes(_make_valid_png(200, 160))

        res = await FigureGate(
            figs, expected_figures=["fig1.png"], inspect_fn=None,
        ).run({})

        assert res.passed, res.failures
        assert res.details["dimensions"]["fig1.png"] == [200, 160]
        # 无审图钩子时不写入 inspected 明细（保持既有 details 形状）
        assert "inspected" not in res.details

    @pytest.mark.asyncio
    async def test_injected_rejecting_inspect_fn_fails_with_issue(self, tmp_path):
        """假 inspect_fn 返回 {ok: False, issues: ["空白图"]} → gate 失败且含该 issue。"""
        figs = tmp_path / "figures"
        figs.mkdir()
        (figs / "fig1.png").write_bytes(_make_valid_png(200, 160))

        def fake_inspect(_path):
            return {"ok": False, "issues": ["空白图"]}

        res = await FigureGate(
            figs, expected_figures=["fig1.png"], inspect_fn=fake_inspect,
        ).run({})

        assert not res.passed
        joined = "\n".join(res.failures)
        assert "空白图" in joined
        assert res.details["inspected"] == ["fig1.png"]

    @pytest.mark.asyncio
    async def test_inspect_fn_exception_does_not_block(self, tmp_path):
        """审图抛异常时不崩、按通过处理（审图失败不得阻断发布）。"""
        figs = tmp_path / "figures"
        figs.mkdir()
        (figs / "fig1.png").write_bytes(_make_valid_png(200, 160))

        def boom(_path):
            raise RuntimeError("vision endpoint down")

        res = await FigureGate(
            figs, expected_figures=["fig1.png"], inspect_fn=boom,
        ).run({})

        assert res.passed, res.failures
        assert res.failures == []
        assert "vision endpoint down" in res.details["inspection_errors"]["fig1.png"]

    @pytest.mark.asyncio
    async def test_build_vision_inspect_fn_parses_json_and_degrades(self, tmp_path):
        """build_vision_inspect_fn：正常 JSON 解析；非法回复/异常一律降级为通过。"""
        from research_assistant.gates.figure_gate import build_vision_inspect_fn

        fig = tmp_path / "fig1.png"
        fig.write_bytes(_make_valid_png(120, 120))
        seen: list[dict] = []

        class _Client:
            def __init__(self, reply: str):
                self.reply = reply
                self.closed = False

            async def chat(self, messages, **kwargs):
                seen.append({"messages": messages, "kwargs": kwargs})
                return type("Resp", (), {"content": self.reply})()

            async def close(self):
                self.closed = True

        rejecting = _Client('```json\n{"ok": false, "issues": ["坐标轴缺单位"]}\n```')
        outcome = await build_vision_inspect_fn(lambda: rejecting)(fig)
        assert outcome == {"ok": False, "issues": ["坐标轴缺单位"]}
        assert rejecting.closed, "审图客户端必须被关闭"
        parts = seen[0]["messages"][0]["content"]
        assert any(p.get("type") == "image" and p.get("data") for p in parts)
        assert any("仅返回 JSON" in str(p.get("text", "")) for p in parts)

        # 非 JSON 回复 → 记录显式 inspection_error 状态与 warning（不静默返回 ok=True）
        garbage = await build_vision_inspect_fn(lambda: _Client("抱歉，我无法判断"))(fig)
        assert garbage["status"] == "inspection_error"
        assert garbage["ok"] is None
        assert garbage["warning"]

        # 客户端构造/调用直接抛异常 → 同样记录显式 inspection_error 与 warning
        def exploding_factory():
            raise RuntimeError("no api key")

        broke = await build_vision_inspect_fn(exploding_factory)(fig)
        assert broke["status"] == "inspection_error"
        assert broke["ok"] is None
        assert "no api key" in broke["warning"]
