"""Comprehensive tests for W3 deliverables: CSL, OMML, BibTeX, LatexPaperBuilder, TexGate, and docx_diff."""

from __future__ import annotations

import asyncio
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.oxml.ns import qn

from research_assistant.docgen.bibtex import Reference, parse_bibtex
from research_assistant.docgen.builder import PaperBuilder
from research_assistant.docgen.csl import (
    CSLFormatter,
    compress_numeric_ranges,
    format_gbt7714_authors,
)
from research_assistant.docgen.docx_diff import diff_docx
from research_assistant.docgen.latex_builder import LatexPaperBuilder
from research_assistant.docgen.omml import latex_to_omml_element
from research_assistant.gates.tex_gate import TexGate


def _sample_refs() -> list[Reference]:
    return [
        Reference(
            key="zhang2023",
            authors="Zhang, Wei and Li, Ming and Wang, Fang and Chen, Lei",
            title="Deep Learning for Science",
            year=2023,
            journal="Journal of AI",
            volume="15",
            issue="2",
            pages="10-25",
            doi="10.1000/z2023",
        ),
        Reference(
            key="adams2021",
            authors="Adams, Alice",
            title="Alpha Methods",
            year=2021,
            journal="Nature Methods",
            volume="8",
            pages="100-110",
        ),
        Reference(
            key="miller2022",
            authors="Miller, Bob and Davis, Carol",
            title="Beta Systems",
            year=2022,
            booktitle="Proc. NeurIPS",
            pages="50-60",
            ref_type="inproceedings",
        ),
        Reference(
            key="uncited2020",
            authors="Zeta, Zoe",
            title="Unused Paper",
            year=2020,
            journal="Archive",
        ),
    ]


class TestCSLFormatter:
    def test_compress_numeric_ranges(self):
        assert compress_numeric_ranges([1, 2, 3, 5]) == "1–3, 5"
        assert compress_numeric_ranges([1, 2]) == "1, 2"
        assert compress_numeric_ranges([5, 1, 3, 2, 7, 8, 9]) == "1–3, 5, 7–9"

    def test_appearance_vs_alphabetical_ordering_and_cited_only(self):
        refs = _sample_refs()
        cited = ["miller2022", "adams2021", "zhang2023"]

        ieee = CSLFormatter("ieee").format_bibliography(refs, cited_keys=cited, cited_only=True)
        assert [e.key for e in ieee] == ["miller2022", "adams2021", "zhang2023"]
        assert [e.number for e in ieee] == [1, 2, 3]

        nature = CSLFormatter("nature").format_bibliography(refs, cited_keys=cited, cited_only=True)
        assert [e.key for e in nature] == ["miller2022", "adams2021", "zhang2023"]

        apa = CSLFormatter("apa").format_bibliography(refs, cited_keys=cited, cited_only=True)
        assert [e.key for e in apa] == ["adams2021", "miller2022", "zhang2023"]
        assert all(e.number is None for e in apa)

        springer = CSLFormatter("springer").format_bibliography(refs, cited_keys=cited, cited_only=True)
        assert [e.key for e in springer] == ["adams2021", "miller2022", "zhang2023"]
        assert [e.number for e in springer] == [1, 2, 3]

    def test_gbt7714_uppercase_surnames_and_truncation(self):
        en_authors = format_gbt7714_authors("Zhang, Wei and Li, Ming and Wang, Fang and Chen, Lei")
        assert en_authors == "ZHANG W, LI M, WANG F, et al."

        zh_authors = format_gbt7714_authors("张三, 李四, 王五, 赵六")
        assert zh_authors == "张三, 李四, 王五, 等"

    def test_apa7_italic_spans_and_intext(self):
        refs = _sample_refs()
        fmt = CSLFormatter("apa")
        entries = fmt.format_bibliography(refs, cited_keys=["zhang2023", "adams2021"], cited_only=True)
        by_key = {e.key: e for e in entries}

        zhang_entry = by_key["zhang2023"]
        italic_texts = [s.text for s in zhang_entry.spans if s.italic]
        assert "Journal of AI" in italic_texts
        assert "15" in italic_texts
        assert fmt.format_in_text(["adams2021", "zhang2023"], by_key) == "(Adams, 2021; Zhang et al., 2023)"


class TestPaperBuilderWiringAndLayout:
    def test_cite_commands_range_compression_and_cited_only(self, tmp_path):
        refs = [
            Reference(key=f"k{i}", authors=f"Author{i}, A.", title=f"Paper {i}", year=2020 + i, journal="J")
            for i in range(1, 7)
        ]
        paper = PaperBuilder("Test Ranges", template="ieee_journal")
        paper.add_section(
            "Intro",
            r"First [k1], [k2], [k3], [k4], [k5]. Then \cite{k1, k2, k3, k5} and [k6].",
        )
        # Only k1, k2, k3, k4, k5, k6 cited; let's test cited_only with an extra uncited ref
        refs.append(Reference(key="unused", authors="Unused, U.", title="Ignored", year=2019, journal="X"))
        paper.add_references(refs, cited_only=True)
        out = paper.save(str(tmp_path / "ranges.docx"))

        body = "\n".join(p.text for p in Document(out).paragraphs)
        assert "[1–3, 5]" in body
        assert "Ignored" not in body

    def test_ieee_two_column_continuous_section_break(self, tmp_path):
        paper = PaperBuilder(
            "IEEE Two Column Title",
            authors=["Alice", "Bob"],
            abstract="Full width abstract text.",
            template="ieee_conference",
        )
        paper.add_section("Introduction", "Two-column body paragraph.")
        out = paper.save(str(tmp_path / "ieee_cols.docx"))

        doc = Document(out)
        assert len(doc.sections) == 2
        assert doc.sections[1].start_type == WD_SECTION.CONTINUOUS

        cols0 = doc.sections[0]._sectPr.find(qn("w:cols"))
        assert cols0 is None or cols0.get(qn("w:num")) in (None, "1")

        cols1 = doc.sections[1]._sectPr.find(qn("w:cols"))
        assert cols1 is not None
        assert cols1.get(qn("w:num")) == "2"


class TestBibtexMacros:
    def test_string_macro_expansion_and_hash_concatenation(self, tmp_path):
        bib = tmp_path / "macros.bib"
        bib.write_text(
            '@string{conf = "Proc. ICML"}\n'
            '@string{full_conf = conf # " (Workshop)"}\n'
            "@inproceedings{m2024,\n"
            "  author = {Doe, Jane},\n"
            '  title = "Macro " # {Testing},\n'
            "  booktitle = full_conf,\n"
            "  year = 2024,\n"
            "}\n",
            encoding="utf-8",
        )
        refs = parse_bibtex(str(bib))
        assert len(refs) == 1
        assert refs[0].title == "Macro Testing"
        assert refs[0].booktitle == "Proc. ICML (Workshop)"


class TestOmmlExtensions:
    def test_environments_matrices_cases_and_align(self):
        pmat = latex_to_omml_element(r"\begin{pmatrix} a & b \\ c & d \end{pmatrix}")
        assert pmat.find(qn("m:d")) is not None
        assert pmat.find(f".//{qn('m:m')}") is not None

        bmat = latex_to_omml_element(r"\begin{bmatrix} 1 & 0 \\ 0 & 1 \end{bmatrix}")
        beg = bmat.find(f".//{qn('m:begChr')}")
        assert beg is not None and beg.get(qn("m:val")) == "["

        cases = latex_to_omml_element(r"\begin{cases} x & x \geq 0 \\ -x & x < 0 \end{cases}")
        beg_c = cases.find(f".//{qn('m:begChr')}")
        assert beg_c is not None and beg_c.get(qn("m:val")) == "{"

        aligned = latex_to_omml_element(r"\begin{align} a &= b + c \\ d &= e \end{align}")
        assert aligned.find(qn("m:eqArr")) is not None

    def test_native_nary_overset_underset_and_full_mathbb(self):
        sum_el = latex_to_omml_element(r"\sum_{i=1}^{n} x_i")
        nary = sum_el.find(qn("m:nary"))
        assert nary is not None
        assert nary.find(f".//{qn('m:chr')}").get(qn("m:val")) == "\u2211"

        int_el = latex_to_omml_element(r"\int_0^1 f(x)")
        assert int_el.find(qn("m:nary")) is not None

        over = latex_to_omml_element(r"\overset{def}{=}")
        assert over.find(qn("m:limUpp")) is not None

        under = latex_to_omml_element(r"\underset{x}{\min}")
        assert under.find(qn("m:limLow")) is not None

        bb = latex_to_omml_element(r"\mathbb{A}\mathbb{B}\mathbb{Z}")
        txt = "".join(t.text or "" for t in bb.iter(qn("m:t")))
        assert "\U0001d538" in txt  # A
        assert "\U0001d539" in txt  # B
        assert "\u2124" in txt      # Z


class TestLatexPaperBuilderAndTexGate:
    def test_latex_builder_venues_and_save(self, tmp_path):
        for venue, cls in (
            ("ieee", "IEEEtran"),
            ("elsevier", "elsarticle"),
            ("springer", "sn-jnl"),
            ("acm", "acmart"),
            ("cn_xelatex", "ctexart"),
        ):
            lb = LatexPaperBuilder(
                "Sample Paper",
                authors=["Alice", "Bob"],
                abstract="Short abstract.",
                template=venue,
                keywords=["AI", "Science"],
            )
            tex = lb.render_tex()
            assert f"{{{cls}}}" in tex

        fig = tmp_path / "fig1.png"
        fig.write_bytes(b"PNG")
        lb = LatexPaperBuilder(
            "Complete Paper",
            authors=["Alice"],
            abstract="Abstract.",
            template="ieee",
        )
        lb.add_section("Introduction", "See [zhang2023] and {ref:tab:res}.", label="sec:intro")
        lb.add_equation("E = mc^2", label="eq:e")
        lb.add_figure("fig1.png", "Overview", label="fig:ov")
        lb.add_table(["Metric", "Score"], [["F1", "0.95"]], caption="Results", label="tab:res")
        lb.add_references([_sample_refs()[0]])
        tex_path, bib_path = lb.save(str(tmp_path / "paper.tex"))

        tex_src = Path(tex_path).read_text(encoding="utf-8")
        bib_src = Path(bib_path).read_text(encoding="utf-8")
        assert r"\toprule" in tex_src and r"\bottomrule" in tex_src
        assert r"\cite{zhang2023}" in tex_src
        assert "@article{zhang2023," in bib_src

        gate = TexGate(tex_path, bib_path, required_sections=["abstract", "introduction"], which_fn=lambda _: None)
        res = asyncio.run(gate.run({}))
        assert res.passed, res.failures
        assert res.details["compile_status"] == "skipped_no_compiler"

    def test_tex_gate_catches_errors_and_mocked_compiler(self, tmp_path):
        bad_tex = tmp_path / "bad.tex"
        bad_tex.write_text(
            r"\documentclass{article}" "\n"
            r"\begin{document}" "\n"
            r"\section{Intro}" "\n"
            r"TODO: fix \cite{missing_key} and \includegraphics{missing.png} {" "\n"
            r"\begin{itemize}\item x" "\n"
            r"\end{document}" "\n",
            encoding="utf-8",
        )
        bib = tmp_path / "refs.bib"
        bib.write_text("@article{other, author={A}, title={T}, year={2024}}\n", encoding="utf-8")

        gate = TexGate(bad_tex, bib, required_sections=["conclusion"], which_fn=lambda _: None)
        res = asyncio.run(gate.run({}))
        assert not res.passed
        joined = "\n".join(res.failures)
        assert "missing_key" in joined
        assert "missing.png" in joined
        assert "TODO" in joined
        assert "conclusion" in joined

        good_tex = tmp_path / "good.tex"
        good_tex.write_text("\\documentclass{article}\n\\begin{document}\nHello.\n\\end{document}\n", encoding="utf-8")
        gate_ok = TexGate(
            good_tex,
            which_fn=lambda c: "/usr/bin/tectonic" if c == "tectonic" else None,
            compile_fn=lambda comp, p: (True, "ok"),
        )
        res_ok = asyncio.run(gate_ok.run({}))
        assert res_ok.passed
        assert res_ok.details["compile_status"] == "passed"

        gate_fail = TexGate(
            good_tex,
            which_fn=lambda c: "/usr/bin/pdflatex" if c == "pdflatex" else None,
            compile_fn=lambda comp, p: (False, "! Undefined control sequence."),
        )
        res_fail = asyncio.run(gate_fail.run({}))
        assert not res_fail.passed
        assert res_fail.details["compile_status"] == "failed"


class TestDocxDiff:
    def test_diff_docx_paragraphs_tables_and_highlighted_export(self, tmp_path):
        old_p = PaperBuilder("Doc Title")
        old_p.add_section("Intro", "Unchanged line.\n\nOld sentence here.")
        old_p.add_table(["A", "B"], [["1", "2"]])
        old_file = old_p.save(str(tmp_path / "old.docx"))

        new_p = PaperBuilder("Doc Title")
        new_p.add_section("Intro", "Unchanged line.\n\nNew revised sentence.\n\nAdded paragraph.")
        new_p.add_table(["A", "B"], [["1", "99"]])
        new_file = new_p.save(str(tmp_path / "new.docx"))

        diff_out = tmp_path / "diff.docx"
        result = diff_docx(old_file, new_file, output_docx_path=diff_out)
        assert result.has_changes
        ops = {h.op for h in result.paragraph_hunks}
        assert "equal" in ops
        assert ops & {"replace", "insert"}
        assert any(th.op == "replace" and th.cell_diffs for th in result.table_hunks)
        assert "DOCX Diff Summary" in result.markdown_summary
        assert diff_out.exists()
        assert result.highlighted_docx_path is not None

        identical = diff_docx(old_file, old_file)
        assert not identical.has_changes
