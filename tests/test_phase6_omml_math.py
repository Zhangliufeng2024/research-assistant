"""Phase 6 tests for zero-dependency LaTeX-to-Word-OMML math rendering."""

from __future__ import annotations

import zipfile
from xml.etree import ElementTree as ET

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn

from research_assistant.docgen import PaperBuilder, latex_to_omml_element

OMML_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"


def _omml_texts(el) -> str:
    """Collect all ``<m:t>`` text inside an OMML element in document order."""
    return "".join(t.text or "" for t in el.iter(qn("m:t")))


class TestLatexToOmmlElement:
    def test_inline_e_equals_mc2(self):
        omath = latex_to_omml_element(r"E = mc^2")
        assert omath.tag == qn("m:oMath")
        assert omath.tag == f"{{{OMML_NS}}}oMath"

        ssup = omath.find(qn("m:sSup"))
        assert ssup is not None
        assert _omml_texts(ssup.find(qn("m:e"))) == "c"
        assert _omml_texts(ssup.find(qn("m:sup"))) == "2"
        assert _omml_texts(omath) == "E = mc2"

    def test_fraction_with_greek_subscripts(self):
        omath = latex_to_omml_element(r"\frac{\sigma_1 + \sigma_2}{2}")
        frac = omath.find(qn("m:f"))
        assert frac is not None

        num = frac.find(qn("m:num"))
        den = frac.find(qn("m:den"))
        assert num is not None and den is not None

        subs = num.findall(qn("m:sSub"))
        assert len(subs) == 2
        assert _omml_texts(subs[0].find(qn("m:e"))) == "\u03c3"
        assert _omml_texts(subs[0].find(qn("m:sub"))) == "1"
        assert _omml_texts(subs[1].find(qn("m:e"))) == "\u03c3"
        assert _omml_texts(subs[1].find(qn("m:sub"))) == "2"
        assert "+" in _omml_texts(num)
        assert _omml_texts(den) == "2"

    def test_sqrt_with_sub_sup(self):
        omath = latex_to_omml_element(r"\sqrt{x_i^2 + y_i^2}")
        rad = omath.find(qn("m:rad"))
        assert rad is not None

        rad_pr = rad.find(qn("m:radPr"))
        assert rad_pr is not None
        deg_hide = rad_pr.find(qn("m:degHide"))
        assert deg_hide is not None and deg_hide.get(qn("m:val")) == "1"
        assert rad.find(qn("m:deg")) is not None

        e_el = rad.find(qn("m:e"))
        assert e_el is not None
        sub_sups = e_el.findall(qn("m:sSubSup"))
        assert len(sub_sups) == 2
        assert _omml_texts(sub_sups[0].find(qn("m:e"))) == "x"
        assert _omml_texts(sub_sups[0].find(qn("m:sub"))) == "i"
        assert _omml_texts(sub_sups[0].find(qn("m:sup"))) == "2"
        assert _omml_texts(sub_sups[1].find(qn("m:e"))) == "y"
        assert _omml_texts(sub_sups[1].find(qn("m:sub"))) == "i"
        assert _omml_texts(sub_sups[1].find(qn("m:sup"))) == "2"

    def test_nth_root_degree(self):
        omath = latex_to_omml_element(r"\sqrt[3]{a + b}")
        rad = omath.find(qn("m:rad"))
        assert rad is not None
        assert _omml_texts(rad.find(qn("m:deg"))) == "3"
        assert _omml_texts(rad.find(qn("m:e"))) == "a + b"

    def test_superscript_subscript_and_combined_order(self):
        omath = latex_to_omml_element(r"a^{n+1} + b_{ij} + c^2_k")
        assert omath.find(qn("m:sSup")) is not None
        assert omath.find(qn("m:sSub")) is not None
        ssubsup = omath.find(qn("m:sSubSup"))
        assert ssubsup is not None
        # OOXML schema requires m:e, m:sub, m:sup order even when LaTeX writes ^2_k.
        child_tags = [c.tag for c in ssubsup]
        assert child_tags == [qn("m:e"), qn("m:sub"), qn("m:sup")]
        assert _omml_texts(ssubsup.find(qn("m:e"))) == "c"
        assert _omml_texts(ssubsup.find(qn("m:sub"))) == "k"
        assert _omml_texts(ssubsup.find(qn("m:sup"))) == "2"

    def test_greek_letters_and_common_operators(self):
        latex = (
            r"\alpha \beta \gamma \Delta \Theta \Omega "
            r"\pm \times \cdot \leq \le \geq \ge \neq \approx "
            r"\infty \sum \int \partial \nabla \in \to"
        )
        txt = _omml_texts(latex_to_omml_element(latex))
        for expected in (
            "\u03b1", "\u03b2", "\u03b3", "\u0394", "\u0398", "\u03a9",
            "\u00b1", "\u00d7", "\u00b7", "\u2264", "\u2265", "\u2260",
            "\u2248", "\u221e", "\u2211", "\u222b", "\u2202", "\u2207",
            "\u2208", "\u2192",
        ):
            assert expected in txt

    def test_empty_and_nested_constructs(self):
        empty = latex_to_omml_element("   ")
        assert empty.tag == qn("m:oMath")
        assert len(list(empty)) == 0

        nested = latex_to_omml_element(r"\frac{\sqrt{a^2 + b^2}}{2\text{ units}}")
        frac = nested.find(qn("m:f"))
        assert frac is not None
        assert frac.find(qn("m:num")).find(qn("m:rad")) is not None
        assert "units" in _omml_texts(frac.find(qn("m:den")))


class TestPaperBuilderMath:
    def test_add_paragraph_inline_math_and_markdown(self):
        paper = PaperBuilder("Math Test")
        p = paper.add_paragraph(
            "By **Einstein**, energy is $E = mc^2$ and stress is $\\frac{\\sigma_1 + \\sigma_2}{2}$.",
        )
        omaths = p._element.findall(qn("m:oMath"))
        assert len(omaths) == 2
        assert _omml_texts(omaths[0]) == "E = mc2"
        assert omaths[1].find(qn("m:f")) is not None
        assert any(r.bold and r.text == "Einstein" for r in p.runs)

    def test_currency_and_escaped_dollar_untouched(self):
        paper = PaperBuilder("Currency Test")
        p1 = paper.add_paragraph("The sensor costs $100 and the cable costs $50.5.")
        assert p1._element.findall(qn("m:oMath")) == []
        assert p1.text == "The sensor costs $100 and the cable costs $50.5."

        p2 = paper.add_paragraph(r"Budget is \$100 to \$200, while $x_i^2 + y_i^2$ is computed.")
        omaths = p2._element.findall(qn("m:oMath"))
        assert len(omaths) == 1
        assert omaths[0].find(qn("m:sSubSup")) is not None
        assert "$100 to $200" in p2.text

        p3 = paper.add_paragraph("Costs $100-$200 and $50.5 ($x$ items) plus `$y$` code.")
        omaths_p3 = p3._element.findall(qn("m:oMath"))
        assert len(omaths_p3) == 1
        assert _omml_texts(omaths_p3[0]) == "x"
        assert "$100-$200" in p3.text
        assert "$50.5" in p3.text
        assert "$y$" in p3.text

    def test_add_paragraph_display_equation(self):
        paper = PaperBuilder("Display Test")
        p = paper.add_paragraph(r"  $$\sqrt{x_i^2 + y_i^2}$$  ")
        assert p.alignment == WD_ALIGN_PARAGRAPH.CENTER
        omath_para = p._element.find(qn("m:oMathPara"))
        assert omath_para is not None
        omath = omath_para.find(qn("m:oMath"))
        assert omath is not None
        assert omath.find(qn("m:rad")) is not None

    def test_add_equation_with_and_without_label(self, tmp_path):
        paper = PaperBuilder("Equation Test")
        p1 = paper.add_equation(r"\frac{\sigma_1 + \sigma_2}{2}")
        assert p1.alignment == WD_ALIGN_PARAGRAPH.CENTER
        assert p1._element.find(qn("m:oMathPara")) is not None
        assert p1.text == ""

        p2 = paper.add_equation(r"E = mc^2", label="(1)")
        assert p2.alignment == WD_ALIGN_PARAGRAPH.CENTER
        assert p2._element.find(qn("m:oMathPara")) is not None
        assert "(1)" in p2.text

        p3 = paper.add_equation(r"a^2 + b^2 = c^2", label="eq:pyth")
        assert "(3)" in p3.text
        paper.add_section(
            "Results",
            "Using {ref:eq:pyth}, we compute $\\sqrt{x_i^2 + y_i^2}$ for $100 samples.\n\n"
            "$$E = mc^2$$",
        )

        out = paper.save(str(tmp_path / "math_paper.docx"))
        doc = Document(out)
        assert any("Equation 3" in p.text for p in doc.paragraphs)
        assert any("$100 samples" in p.text for p in doc.paragraphs)

        # Re-open saved .docx archive and verify word/document.xml contains valid OMML.
        with zipfile.ZipFile(out, "r") as zf:
            doc_xml_bytes = zf.read("word/document.xml")

        doc_xml_text = doc_xml_bytes.decode("utf-8")
        assert "<m:oMath>" in doc_xml_text
        assert "<m:oMathPara>" in doc_xml_text
        assert OMML_NS in doc_xml_text

        root = ET.fromstring(doc_xml_bytes)
        omaths = root.findall(f".//{{{OMML_NS}}}oMath")
        omath_paras = root.findall(f".//{{{OMML_NS}}}oMathPara")
        assert len(omaths) == 5
        assert len(omath_paras) == 4
