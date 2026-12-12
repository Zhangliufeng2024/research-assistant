"""Comprehensive tests for W3 deliverables: CSL, OMML, BibTeX, PaperBuilder, and docx_diff."""

from __future__ import annotations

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
from research_assistant.docgen.docx_diff import diff_docx, export_tracked_changes_docx
from research_assistant.docgen.omml import latex_to_omml_element
from research_assistant.docgen.templates import DocumentTemplate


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

    def test_custom_two_column_continuous_section_break_and_legacy_fallback(self, tmp_path):
        fallback_paper = PaperBuilder(
            "Legacy Venue Name Fallback",
            authors=["Alice", "Bob"],
            abstract="Full width abstract text.",
            template="ieee_conference",
        )
        assert fallback_paper.template.name == "default"
        assert fallback_paper.template.columns == 1

        two_col = DocumentTemplate(name="two_col", display_name="Two Column", columns=2)
        paper = PaperBuilder(
            "Custom Two Column Title",
            authors=["Alice", "Bob"],
            abstract="Full width abstract text.",
            template=two_col,
        )
        paper.add_section("Introduction", "Two-column body paragraph.")
        out = paper.save(str(tmp_path / "two_cols.docx"))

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

    def test_export_tracked_changes_docx_native_ooxml(self, tmp_path):
        old_p = PaperBuilder("Doc Title")
        old_p.add_section("Intro", "Unchanged line.\n\nOld sentence here.")
        old_p.add_table(["A", "B"], [["1", "2"]])
        old_file = old_p.save(str(tmp_path / "old_tc.docx"))

        new_p = PaperBuilder("Doc Title")
        new_p.add_section("Intro", "Unchanged line.\n\nNew revised sentence.\n\nAdded paragraph.")
        new_p.add_table(["A", "B"], [["1", "99"]])
        new_file = new_p.save(str(tmp_path / "new_tc.docx"))

        tc_out = tmp_path / "tracked.docx"
        saved = export_tracked_changes_docx(
            old_file,
            new_file,
            tc_out,
            author="Advisor Bot",
            date_iso="2026-05-01T12:00:00Z",
        )
        assert tc_out.exists()
        assert saved == str(tc_out.resolve())

        tc_doc = Document(str(tc_out))
        assert tc_doc.settings.element.find(qn("w:trackRevisions")) is not None
        ins_nodes = list(tc_doc.element.body.iter(qn("w:ins")))
        del_nodes = list(tc_doc.element.body.iter(qn("w:del")))
        del_texts = list(tc_doc.element.body.iter(qn("w:delText")))
        assert ins_nodes
        assert del_nodes
        assert del_texts
        assert any(el.get(qn("w:author")) == "Advisor Bot" for el in ins_nodes)
        assert any(el.get(qn("w:date")) == "2026-05-01T12:00:00Z" for el in del_nodes)
