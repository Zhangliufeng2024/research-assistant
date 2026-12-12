"""Wave 2.2 regression tests for research_assistant.docgen."""

from __future__ import annotations

import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from docx import Document
from docx.oxml.ns import qn

from research_assistant.docgen import (
    CrossReferenceManager,
    PaperBuilder,
    Reference,
    latex_to_omml_element,
    parse_bibtex,
)
from research_assistant.docgen.csl import (
    CSLFormatter,
    format_apa7_authors,
    format_gbt7714_authors,
)
from research_assistant.docgen.templates import (
    A4_HEIGHT_INCHES,
    A4_WIDTH_INCHES,
    LETTER_HEIGHT_INCHES,
    LETTER_WIDTH_INCHES,
)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"

THEME_ATTRS = (
    f"{{{W_NS}}}asciiTheme",
    f"{{{W_NS}}}eastAsiaTheme",
    f"{{{W_NS}}}hAnsiTheme",
    f"{{{W_NS}}}csTheme",
    f"{{{W_NS}}}cstheme",
)


def _omml_texts(el) -> str:
    return "".join(t.text or "" for t in el.iter(qn("m:t")))


class TestPersistentCslStyleAndLocalization:
    def test_add_references_style_override_persists_for_intext_resolution(self, tmp_path: Path):
        refs = [
            Reference(
                key="smith2020",
                authors="Smith, John",
                title="Structural Reliability",
                year=2020,
                journal="Engineering Structures",
            ),
        ]
        # Default template ("ieee") overridden at add_references(..., style="apa")
        paper = PaperBuilder("Concrete Analysis")
        paper.add_section("Introduction", "Previous work [smith2020] showed good agreement.")
        paper.add_references(refs, style="apa")
        out = paper.save(str(tmp_path / "apa_override.docx"))

        body = "\n".join(p.text for p in Document(out).paragraphs)
        assert "[smith2020]" not in body
        assert "(Smith, 2020)" in body
        assert paper._csl_style == "apa"

    def test_constructor_csl_style_persists(self, tmp_path: Path):
        refs = [
            Reference(
                key="doe2022",
                authors="Doe, Jane",
                title="Bridge Dynamics",
                year=2022,
                journal="J. Bridge Eng.",
            ),
        ]
        paper = PaperBuilder("Bridge Paper", csl_style="apa")
        paper.add_section("Method", "We extend [doe2022].")
        paper.add_references(refs)
        out = paper.save(str(tmp_path / "ctor_apa.docx"))

        body = "\n".join(p.text for p in Document(out).paragraphs)
        assert "[doe2022]" not in body
        assert "(Doe, 2022)" in body

    def test_cross_reference_manager_localization(self):
        zh_refs = CrossReferenceManager(language="zh")
        zh_refs.register("fig:a", "Figure", 1)
        zh_refs.register("tab:b", "Table", 2)
        zh_refs.register("eq:c", "Equation", 3)
        zh_refs.register("sec:d", "Section", "1.2")
        assert zh_refs.resolve("见{ref:fig:a}、{ref:tab:b}、{ref:eq:c}及{ref:sec:d}。") == (
            "见图 1、表 2、式 (3)及第 1.2 节。"
        )

        en_refs = CrossReferenceManager(language="en")
        en_refs.register("fig:a", "Figure", 1)
        en_refs.register("tab:b", "Table", 2)
        en_refs.register("eq:c", "Equation", 3)
        assert en_refs.resolve("See {ref:fig:a}, {ref:tab:b}, {ref:eq:c}.") == (
            "See Figure 1, Table 2, Equation 3."
        )

    def test_page_size_defaults_and_override(self):
        en_paper = PaperBuilder("English Structural Analysis")
        assert en_paper.doc.sections[0].page_width.inches == pytest.approx(LETTER_WIDTH_INCHES, abs=0.01)
        assert en_paper.doc.sections[0].page_height.inches == pytest.approx(LETTER_HEIGHT_INCHES, abs=0.01)

        zh_paper = PaperBuilder("中文混凝土桥梁结构研究")
        assert zh_paper.doc.sections[0].page_width.inches == pytest.approx(A4_WIDTH_INCHES, abs=0.02)
        assert zh_paper.doc.sections[0].page_height.inches == pytest.approx(A4_HEIGHT_INCHES, abs=0.02)
        assert zh_paper._csl_style == "gbt7714"

        zh_letter = PaperBuilder("中文混凝土桥梁结构研究", page_size="letter")
        assert zh_letter.doc.sections[0].page_width.inches == pytest.approx(LETTER_WIDTH_INCHES, abs=0.01)

        en_a4 = PaperBuilder("English Paper", page_size="a4")
        assert en_a4.doc.sections[0].page_width.inches == pytest.approx(A4_WIDTH_INCHES, abs=0.02)


class TestBibtexAndGbt7714Fixes:
    def test_corporate_authors_not_inverted(self, tmp_path: Path):
        bib = tmp_path / "standards.bib"
        bib.write_text(
            "@standard{gb50010,\n"
            "  author = {{中华人民共和国住房和城乡建设部}},\n"
            "  title = {混凝土结构设计规范},\n"
            "  number = {GB 50010-2010},\n"
            "  address = {北京},\n"
            "  publisher = {中国建筑工业出版社},\n"
            "  year = {2010},\n"
            "}\n"
            "@standard{aci318,\n"
            "  author = {{American Concrete Institute}},\n"
            "  title = {Building Code Requirements for Structural Concrete},\n"
            "  standard_number = {ACI 318-19},\n"
            "  address = {Farmington Hills, MI},\n"
            "  publisher = {American Concrete Institute},\n"
            "  year = {2019},\n"
            "}\n",
            encoding="utf-8",
        )
        refs = parse_bibtex(str(bib))
        assert len(refs) == 2
        assert refs[0].standard_number == "GB 50010-2010"
        assert refs[0].address == "北京"
        assert refs[1].standard_number == "ACI 318-19"

        fmt = CSLFormatter("gbt7714")
        s1 = fmt.format_reference(refs[0], 1).text
        s2 = fmt.format_reference(refs[1], 2).text
        assert "中华人民共和国住房和城乡建设部." in s1
        assert "混凝土结构设计规范: GB 50010-2010[S]." in s1
        assert "北京: 中国建筑工业出版社, 2010." in s1

        assert "American Concrete Institute." in s2
        assert "INSTITUTE" not in s2
        assert "Building Code Requirements for Structural Concrete: ACI 318-19[S]." in s2
        assert "Farmington Hills, MI: American Concrete Institute, 2019." in s2

    def test_gbt7714_dissertation_book_online_and_punctuation_fixes(self):
        thesis = Reference(
            key="wang2021",
            authors="王 伟",
            title="大跨度斜拉桥抗震性能研究",
            year=2021,
            address="上海",
            school="同济大学",
            ref_type="phdthesis",
        )
        book = Reference(
            key="guo2013",
            authors="过 镇 海",
            title="钢筋混凝土原理",
            year=2013,
            address="北京",
            publisher="清华大学出版社",
            pages="45-60",
            ref_type="book",
        )
        online = Reference(
            key="mohurd2024",
            authors="{住房和城乡建设部}",
            title="绿色建筑评价标准修订通知",
            year=2024,
            urldate="2024-08-15",
            url="https://www.mohurd.gov.cn/notice",
            ref_type="online",
        )
        four_authors = Reference(
            key="multi2022",
            authors="Smith, John and Doe, Jane and Lee, Kevin and Brown, Alice",
            title="Multi Author Paper",
            year=2022,
            journal="J. Struct. Eng.",
            volume="148",
            issue="4",
            pages="1-12",
            ref_type="article",
        )
        conf_no_booktitle = Reference(
            key="conf_empty",
            authors="Li, Ming",
            title="Conference Talk Without Proceedings",
            year=2023,
            booktitle="",
            ref_type="inproceedings",
        )
        conf_with_booktitle = Reference(
            key="conf_ok",
            authors="Li, Ming",
            title="Seismic Test",
            year=2023,
            booktitle="Proc. WCEE",
            pages="10-20",
            ref_type="inproceedings",
        )

        fmt = CSLFormatter("gbt7714")
        t_txt = fmt.format_reference(thesis, 1).text
        b_txt = fmt.format_reference(book, 2).text
        o_txt = fmt.format_reference(online, 3).text
        m_txt = fmt.format_reference(four_authors, 4).text
        ce_txt = fmt.format_reference(conf_no_booktitle, 5).text
        co_txt = fmt.format_reference(conf_with_booktitle, 6).text

        assert t_txt == "[1] 王伟. 大跨度斜拉桥抗震性能研究[D]. 上海: 同济大学, 2021."
        assert b_txt == "[2] 过镇海. 钢筋混凝土原理[M]. 北京: 清华大学出版社, 2013: 45-60."
        assert "[EB/OL]." in o_txt and "(2024)[2024-08-15]." in o_txt
        assert "https://www.mohurd.gov.cn/notice." in o_txt

        assert "et al.." not in m_txt
        assert "SMITH J, DOE J, LEE K, et al. Multi Author Paper[J]." in m_txt

        assert "//" not in ce_txt
        assert "[C]. 2023." in ce_txt
        assert "[C]//Proc. WCEE, 2023: 10-20." in co_txt
        assert "[C]. //" not in co_txt

    def test_cjk_spaced_and_comma_names_keep_surname(self):
        assert format_gbt7714_authors("张 三, 李 伟 明") == "张三, 李伟明"
        assert format_gbt7714_authors("张 伟 明") == "张伟明"
        assert format_apa7_authors("张 三") == "张三"
        assert format_apa7_authors("王 小 明") == "王小明"


class TestOmmlEngineeringFixes:
    def test_upright_bold_italic_text_recurse_into_scripts(self):
        co2 = latex_to_omml_element(r"\mathrm{CO_2}")
        ssub = co2.find(qn("m:sSub"))
        assert ssub is not None
        assert _omml_texts(ssub.find(qn("m:e"))) == "O"
        assert _omml_texts(ssub.find(qn("m:sub"))) == "2"
        stys = [el.get(qn("m:val")) for el in co2.iter(qn("m:sty"))]
        assert stys and all(s == "p" for s in stys)

        knm2 = latex_to_omml_element(r"\mathrm{kN/m^2}")
        ssup = knm2.find(qn("m:sSup"))
        assert ssup is not None
        assert _omml_texts(ssup.find(qn("m:e"))) == "m"
        assert _omml_texts(ssup.find(qn("m:sup"))) == "2"
        assert all(el.get(qn("m:val")) == "p" for el in knm2.iter(qn("m:sty")))

        ke_outer = latex_to_omml_element(r"\mathbf{K}_e")
        sub_ke = ke_outer.find(qn("m:sSub"))
        assert sub_ke is not None
        assert sub_ke.find(qn("m:e")).find(f".//{qn('m:sty')}").get(qn("m:val")) == "b"
        assert _omml_texts(sub_ke.find(qn("m:sub"))) == "e"

        ke_inner = latex_to_omml_element(r"\mathbf{K_e}")
        sub_inner = ke_inner.find(qn("m:sSub"))
        assert sub_inner is not None
        assert all(el.get(qn("m:val")) == "b" for el in sub_inner.iter(qn("m:sty")))

        txt_co2 = latex_to_omml_element(r"\text{CO_2 emission}")
        assert txt_co2.find(qn("m:sSub")) is not None
        assert "emission" in _omml_texts(txt_co2)

        it_a1 = latex_to_omml_element(r"\mathit{A_1}")
        assert it_a1.find(qn("m:sSub")) is not None
        assert all(el.get(qn("m:val")) == "i" for el in it_a1.iter(qn("m:sty")))

    def test_limits_and_matrix_mcs_jagged_columns(self):
        sum_lim = latex_to_omml_element(r"\sum\limits_{i=1}^{n} x_i")
        assert "limits" not in _omml_texts(sum_lim)
        nary = sum_lim.find(qn("m:nary"))
        assert nary is not None
        assert nary.find(f".//{qn('m:limLoc')}").get(qn("m:val")) == "undOvr"
        assert _omml_texts(nary.find(qn("m:sub"))) == "i=1"
        assert _omml_texts(nary.find(qn("m:sup"))) == "n"

        lim_op = latex_to_omml_element(r"\lim\limits_{x \to 0} f(x)")
        assert "limits" not in _omml_texts(lim_op)
        assert lim_op.find(qn("m:limLow")) is not None

        jagged = latex_to_omml_element(r"\begin{bmatrix} 1 & 0 & 0 \\ 0 & 1 \end{bmatrix}")
        m_el = jagged.find(f".//{qn('m:m')}")
        assert m_el is not None
        m_pr = m_el.find(qn("m:mPr"))
        assert m_pr is not None
        cnt = m_pr.find(f".//{qn('m:count')}")
        jc = m_pr.find(f".//{qn('m:mcJc')}")
        assert cnt is not None and cnt.get(qn("m:val")) == "3"
        assert jc is not None and jc.get(qn("m:val")) == "center"
        rows = m_el.findall(qn("m:mr"))
        assert len(rows) == 2
        assert all(len(r.findall(qn("m:e"))) == 3 for r in rows)


class TestEndToEndChineseCivilEngineeringDocx:
    def test_real_chinese_civil_docx_xml_integrity(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        svg_path = tmp_path / "bridge_scheme.svg"
        svg_path.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="240" height="120">'
            '<rect width="240" height="120" fill="#f0f4f8"/>'
            '<line x1="20" y1="80" x2="220" y2="80" stroke="#1f2937" stroke-width="4"/>'
            "</svg>",
            encoding="utf-8",
        )
        bib_path = tmp_path / "civil.bib"
        bib_path.write_text(
            "@standard{gb50010,\n"
            "  author = {{中华人民共和国住房和城乡建设部}},\n"
            "  title = {混凝土结构设计规范},\n"
            "  number = {GB 50010-2010},\n"
            "  address = {北京},\n"
            "  publisher = {中国建筑工业出版社},\n"
            "  year = {2010},\n"
            "}\n"
            "@standard{aci318,\n"
            "  author = {{American Concrete Institute}},\n"
            "  title = {Building Code Requirements for Structural Concrete},\n"
            "  standard_number = {ACI 318-19},\n"
            "  address = {Farmington Hills, MI},\n"
            "  publisher = {American Concrete Institute},\n"
            "  year = {2019},\n"
            "}\n"
            "@phdthesis{wang2021,\n"
            "  author = {王 伟},\n"
            "  title = {斜拉桥结构抗震与低碳设计方法研究},\n"
            "  school = {同济大学},\n"
            "  address = {上海},\n"
            "  year = {2021},\n"
            "}\n"
            "@article{zhang2023,\n"
            "  author = {Zhang, Wei and Li, Ming and Wang, Fang and Chen, Lei},\n"
            "  title = {Carbon Footprint of UHPC Bridges},\n"
            "  journal = {Journal of Cleaner Production},\n"
            "  volume = {390},\n"
            "  pages = {136001-136015},\n"
            "  year = {2023},\n"
            "}\n",
            encoding="utf-8",
        )

        paper = PaperBuilder(
            "超高性能混凝土桥梁全寿命周期碳排放与抗震性能研究",
            authors=["张 伟", "李 明"],
            affiliation="同济大学土木工程学院",
            abstract="本文基于\\mathrm{CO_2}当量指标与现行规范，评估混凝土桥梁结构方案。",
            keywords=["超高性能混凝土", "碳排放", "抗震性能"],
        )
        paper.add_section(
            "引言",
            "依据现行混凝土结构设计规范[gb50010]和美国规范[aci318]，"
            "并结合已有研究[wang2021][zhang2023]，分析单元刚度矩阵$\\mathbf{K}_e$与"
            "单位面积荷载$\\mathrm{kN/m^2}$及$\\mathrm{CO_2}$排放。\x0c此段包含PDF控制符\x00与\x0b。",
            label="sec:intro",
        )
        paper.add_figure(str(svg_path), "图1 桥梁结构碳排放计算框架", label="fig:framework")
        paper.add_table(
            ["工况", "强度等级", "单位排放 ($\\mathrm{CO_2}$)"],
            [["方案A\x0c", "C50", "320.5\x08"]],
            caption="表1 混凝土配合比及排放参数",
            label="tab:params",
        )
        paper.add_equation(
            r"\sum\limits_{i=1}^{n} E_i = \begin{bmatrix} k_{11} & k_{12} \\ k_{21} \end{bmatrix}",
            label="eq:carbon",
        )
        paper.add_section(
            "结果与分析",
            "如{ref:fig:framework}和{ref:tab:params}所示，利用{ref:eq:carbon}及{ref:sec:intro}可完成碳排核算。",
        )
        paper.add_references_from_bibtex(str(bib_path))
        out_path = Path(paper.save(str(tmp_path / "civil_zh.docx")))
        assert out_path.exists()

        # Verify unpacked word/document.xml and word/styles.xml
        with zipfile.ZipFile(out_path, "r") as zf:
            names = set(zf.namelist())
            styles_bytes = zf.read("word/styles.xml")
            doc_bytes = zf.read("word/document.xml")

        styles_root = ET.fromstring(styles_bytes)
        doc_root = ET.fromstring(doc_bytes)

        # 1) No *Theme font attributes remaining on <w:rFonts>
        for rfonts in list(styles_root.iter(f"{{{W_NS}}}rFonts")) + list(
            doc_root.iter(f"{{{W_NS}}}rFonts")
        ):
            for attr in THEME_ATTRS:
                assert attr not in rfonts.attrib, f"Unexpected {attr} in rFonts"

        # 2) Full text checks on document.xml
        doc_text = "".join(t.text or "" for t in doc_root.iter(f"{{{W_NS}}}t"))
        for leaked in ("[gb50010]", "[aci318]", "[wang2021]", "[zhang2023]", "{ref:"):
            assert leaked not in doc_text
        assert "图 1" in doc_text
        assert "表 1" in doc_text
        assert "式 (1)" in doc_text
        assert "第 1 节" in doc_text
        assert "中华人民共和国住房和城乡建设部. 混凝土结构设计规范: GB 50010-2010[S]." in doc_text
        assert "American Concrete Institute. Building Code Requirements for Structural Concrete: ACI 318-19[S]." in doc_text
        assert "INSTITUTE" not in doc_text
        assert "王伟. 斜拉桥结构抗震与低碳设计方法研究[D]. 上海: 同济大学, 2021." in doc_text
        assert "et al.." not in doc_text
        assert "\x0c" not in doc_text and "\x00" not in doc_text and "\x0b" not in doc_text

        # 3) SVG rendered to PNG media & embedded via <a:blip>
        assert any(n.startswith("word/media/") and n.endswith(".png") for n in names)
        assert list(doc_root.iter(f"{{{A_NS}}}blip"))

        # 4) OMML integrity in document.xml
        omml_txt = "".join(t.text or "" for t in doc_root.iter(f"{{{M_NS}}}t"))
        assert "limits" not in omml_txt
        assert any(el.find(f".//{{{M_NS}}}sSub") is not None for el in doc_root.iter(f"{{{M_NS}}}oMath"))
        m_counts = [el.get(f"{{{M_NS}}}val") for el in doc_root.iter(f"{{{M_NS}}}count")]
        assert "2" in m_counts

        # 5) A4 page dimensions in <w:pgSz>
        pg_sz = doc_root.find(f".//{{{W_NS}}}pgSz")
        assert pg_sz is not None
        assert int(pg_sz.get(f"{{{W_NS}}}w", "0")) == pytest.approx(int(round(A4_WIDTH_INCHES * 1440)), abs=15)
        assert int(pg_sz.get(f"{{{W_NS}}}h", "0")) == pytest.approx(int(round(A4_HEIGHT_INCHES * 1440)), abs=15)

        # 6) SVG graceful degradation when conversion library is unavailable
        monkeypatch.setattr("research_assistant.docgen.builder.convert_svg_to_png_bytes", lambda *_a, **_kw: None)
        fb_paper = PaperBuilder("SVG 降级测试")
        fb_paper.add_figure(str(svg_path), "降级测试图", label="fig:fb")
        fb_out = fb_paper.save(str(tmp_path / "svg_fallback.docx"))
        fb_texts = [p.text for p in Document(fb_out).paragraphs]
        assert any("bridge_scheme.svg" in t for t in fb_texts)
        assert any("图1 降级测试图" in t for t in fb_texts)
