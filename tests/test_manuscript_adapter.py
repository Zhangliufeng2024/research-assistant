"""外部 .docx 稿件解析适配层（manuscript_adapter）测试。

所有 fixture 均由 ``python-docx`` / ``zipfile`` 在 ``tmp_path`` 动态生成，
不在仓库落盘任何二进制样稿。
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from docx import Document

from research_assistant.gates.manuscript_adapter import (
    ManuscriptFormatError,
    ManuscriptPathTraversalError,
    ManuscriptSecurityError,
    ManuscriptSizeError,
    ManuscriptZipBombError,
    parse_manuscript,
    validate_docx_container,
)

_EN_TITLE_1 = "Deep learning for materials"
_ZH_TITLE_2 = "再生骨料混凝土研究"


def _add_table(doc: Document, rows: list[list[str]]) -> None:
    table = doc.add_table(rows=len(rows), cols=len(rows[0]))
    for r_idx, row in enumerate(rows):
        for c_idx, value in enumerate(row):
            table.rows[r_idx].cells[c_idx].text = value


def _build_english_docx(path: Path) -> Path:
    doc = Document()
    doc.add_heading("1 Introduction", level=1)
    doc.add_paragraph(
        "Recent studies report a 23.5% improvement in accuracy (Figure 1). "
        "Table 1 summarizes the results [1], [2]."
    )
    doc.add_heading("2 Methods", level=1)
    doc.add_paragraph("Samples were heated to 120 °C for 2.5 h, as shown in Fig. 2.")
    doc.add_paragraph("Table 1: Experimental results")
    _add_table(doc, [
        ["Method", "Accuracy (%)", "RMSE"],
        ["Ours", "95.2", "0.12"],
        ["Baseline", "88.4", "0.35"],
    ])
    doc.add_heading("3 Results", level=1)
    doc.add_paragraph("The coefficient reached 0.87 and p-value was 0.03 (Table 2).")
    doc.add_paragraph("Figure 1: Overall workflow")
    doc.add_paragraph("Figure 2: Accuracy comparison")
    doc.add_paragraph("Table 2: Parameter settings")
    _add_table(doc, [
        ["Parameter", "Value"],
        ["Temperature", "120 °C"],
    ])
    doc.add_heading("References", level=1)
    doc.add_paragraph(
        '[1] A. Smith, "Deep learning for materials," Nature, vol. 10, pp. 1-5, 2020.'
    )
    doc.add_paragraph(
        "[2] 张三, 李四. 再生骨料混凝土研究[J]. 建筑材料学报, 2021, 24(3): 45-52."
    )
    doc.add_paragraph(
        "Smith, J., & Doe, A. (2019). Graph models in chemistry. "
        "Journal of Testing, 12(2), 100-110."
    )
    doc.add_paragraph("This line is completely unparseable ???")
    doc.save(str(path))
    return path


def _build_chinese_docx(path: Path) -> Path:
    doc = Document()
    # 手工编号标题（Normal 样式），验证无 Heading 样式时的回退识别
    doc.add_paragraph("1 引言")
    doc.add_paragraph(
        "本文研究了再生骨料掺量为 30% 时抗压强度达到 42.6 MPa（图 1）。"
        "具体配合比与强度见表 1 [1]。"
    )
    doc.add_paragraph("图 1 试验流程")
    doc.add_paragraph("表 1 配合比与强度")
    _add_table(doc, [
        ["组别", "抗压强度/MPa"],
        ["RAC-30", "42.6"],
    ])
    doc.add_paragraph("2 方法")
    doc.add_paragraph("试件在 20 ℃ 下养护 28 d，采用 0.5 水灰比。")
    doc.add_paragraph("参考文献")
    doc.add_paragraph(
        "张三, 李四. 再生骨料混凝土研究[J]. 建筑材料学报, 2021, 24(3): 45-52."
    )
    doc.add_paragraph("王五. (2020). 混凝土耐久性分析. 土木工程学报, 5(1), 1-10.")
    doc.save(str(path))
    return path


def _write_bib(path: Path) -> Path:
    path.write_text(
        "@article{smith2020,\n"
        "  author = {Smith, Alice and Brown, Bob},\n"
        "  title = {Deep Learning for Materials},\n"
        "  journal = {Nature},\n"
        "  year = {2020},\n"
        "  doi = {10.1000/xyz123},\n"
        "}\n"
        "@article{zhang2021,\n"
        "  author = {张三 and 李四},\n"
        "  title = {再生骨料混凝土研究},\n"
        "  journal = {建筑材料学报},\n"
        "  year = {2021},\n"
        "}\n"
        "@article{unused2022,\n"
        "  author = {Nobody, N.},\n"
        "  title = {Unused Work},\n"
        "  year = {2022},\n"
        "}\n",
        encoding="utf-8",
    )
    return path


def test_english_manuscript_full_parse(tmp_path: Path):
    path = _build_english_docx(tmp_path / "en.docx")

    container = validate_docx_container(path)
    assert container["file_size"] > 0
    assert container["uncompressed_bytes"] > 0
    assert container["entry_count"] > 0

    result = parse_manuscript(path)
    data = result.to_dict()
    # JSON 可序列化
    json.dumps(data, ensure_ascii=False)

    # 章节结构
    titles = [s.title for s in result.sections]
    assert titles == ["1 Introduction", "2 Methods", "3 Results", "References"]
    assert all(s.level == 1 for s in result.sections)
    intro = result.sections[0]
    assert intro.normalized == "introduction"
    assert len(intro.paragraph_indices) >= 1
    assert any(p.kind == "heading" for p in result.paragraphs)
    assert any(p.kind == "body" for p in result.paragraphs)

    # 参考文献：编号 + 作者-年份 + 未能解析
    assert result.references_heading == "References"
    assert len(result.references) == 4
    r1, r2, r3, r4 = result.references
    assert r1.parse_format == "numbered"
    assert r1.label == "1"
    assert r1.title == _EN_TITLE_1
    assert r1.authors == "A. Smith"
    assert r1.year == 2020
    assert r1.parse_status == "parsed"
    assert r1.parsed is True and r1.unparsed is False
    assert 0.5 <= r1.confidence <= 1.0
    assert r1.raw.startswith("[1]")

    assert r2.parse_format == "numbered"
    assert r2.title == _ZH_TITLE_2
    assert r2.year == 2021
    assert "张三" in r2.authors
    assert r2.parse_status == "parsed"

    assert r3.parse_format == "author-year"
    assert r3.title == "Graph models in chemistry"
    assert r3.year == 2019
    assert "Smith" in r3.authors
    assert r3.parse_status == "parsed"

    assert r4.unparsed is True
    assert r4.parsed is False
    assert r4.parse_status == "unparsed"
    assert r4.confidence == 0.0
    assert r4.title == ""
    assert r4.unparsed_reason
    assert any("未能解析参考文献条目 #4" in w for w in result.warnings)
    # 绝不能把无法解析条目误判为 unverified
    assert "unverified" not in json.dumps(data, ensure_ascii=False).lower()

    # 图编号与正文引用映射
    assert [f.number for f in result.figures] == [1, 2]
    assert result.figures[0].caption_text == "Overall workflow"
    assert result.figures[1].caption_text == "Accuracy comparison"
    assert sorted({r.number for r in result.figure_references}) == [1, 2]
    assert all(r.paragraph_index >= 0 for r in result.figure_references)
    assert result.numbering["figures"]["uncaptioned_refs"] == []
    assert result.numbering["figures"]["uncited_captions"] == []

    # 表格结构与数值
    assert len(result.tables) == 2
    t1, t2 = result.tables
    assert t1.number == 1
    assert t1.caption_text == "Experimental results"
    assert t1.rows[0] == ["Method", "Accuracy (%)", "RMSE"]
    assert t1.header == ["Method", "Accuracy (%)", "RMSE"]
    assert t1.rows[1] == ["Ours", "95.2", "0.12"]
    assert {(c.row, c.col): c.value for c in t1.numeric_cells} == {
        (1, 1): 95.2, (1, 2): 0.12, (2, 1): 88.4, (2, 2): 0.35,
    }
    assert t2.caption_text == "Parameter settings"
    assert t2.numeric_cells[0].value == 120.0
    assert t2.numeric_cells[0].unit == "°C"

    assert sorted({r.number for r in result.table_references}) == [1, 2]

    # 正文与表格关键数值
    text_vals = {(n.value, n.unit) for n in result.numeric_values if n.source == "text"}
    assert (23.5, "%") in text_vals
    assert (120.0, "°C") in text_vals
    assert (2.5, "h") in text_vals
    assert (0.87, "") in text_vals
    assert (0.03, "") in text_vals
    table_vals = [n for n in result.numeric_values if n.source == "table"]
    assert any(n.value == 95.2 and n.table_number == 1 for n in table_vals)
    assert any(n.value == 120.0 and n.unit == "°C" and n.table_number == 2 for n in table_vals)

    assert result.stats["reference_count"] == 4
    assert result.stats["unparsed_reference_count"] == 1
    assert result.stats["table_count"] == 2
    assert result.stats["figure_caption_count"] == 2


def test_chinese_manuscript_manual_headings_and_author_year_refs(tmp_path: Path):
    path = _build_chinese_docx(tmp_path / "zh.docx")

    result = parse_manuscript(path)

    # 手工编号标题（Normal 样式）也能识别
    assert [s.title for s in result.sections] == ["1 引言", "2 方法", "参考文献"]
    assert result.sections[0].normalized == "引言"
    assert result.sections[1].normalized == "方法"
    assert result.references_heading == "参考文献"

    # 图/表标题与正文引用
    assert [f.number for f in result.figures] == [1]
    assert result.figures[0].caption_text == "试验流程"
    assert [r.number for r in result.figure_references] == [1]
    assert len(result.tables) == 1
    assert result.tables[0].caption_text == "配合比与强度"
    assert result.tables[0].rows == [["组别", "抗压强度/MPa"], ["RAC-30", "42.6"]]
    assert result.tables[0].numeric_cells[0].value == 42.6
    assert [r.number for r in result.table_references] == [1]

    # 正文数值
    text_vals = [(n.value, n.unit) for n in result.numeric_values if n.source == "text"]
    assert (30.0, "%") in text_vals
    assert (42.6, "MPa") in text_vals
    assert (20.0, "℃") in text_vals
    assert (28.0, "d") in text_vals
    assert (0.5, "") in text_vals
    # 表格数值
    assert any(
        n.source == "table" and n.value == 42.6 and n.table_number == 1
        for n in result.numeric_values
    )

    # GB/T 作者-年份（无括号年份）与 APA 风格（括号年份）
    assert len(result.references) == 2
    ref_gbt, ref_apa = result.references
    assert ref_gbt.title == _ZH_TITLE_2
    assert "张三" in ref_gbt.authors
    assert ref_gbt.year == 2021
    assert ref_gbt.parse_format == "author-year"
    assert ref_gbt.parse_status == "parsed"

    assert ref_apa.title == "混凝土耐久性分析"
    assert ref_apa.authors == "王五"
    assert ref_apa.year == 2020
    assert ref_apa.parse_format == "author-year"
    assert ref_apa.parse_status == "parsed"
    assert result.stats["unparsed_reference_count"] == 0


def test_bib_merge_matches_and_reports_unmatched(tmp_path: Path):
    path = _build_english_docx(tmp_path / "en.docx")
    bib = _write_bib(tmp_path / "refs.bib")

    result = parse_manuscript(path, bib_path=bib)

    by_title = {r.title: r for r in result.references if r.title}
    matched_en = by_title[_EN_TITLE_1]
    assert matched_en.bib_key == "smith2020"
    assert matched_en.matched_by == "title"
    assert matched_en.key == "smith2020"
    # 命中 .bib 后用 .bib 作者补全/提升置信度
    assert "Alice Smith" in matched_en.authors or "Smith" in matched_en.authors
    assert matched_en.confidence >= 0.9

    matched_zh = by_title[_ZH_TITLE_2]
    assert matched_zh.bib_key == "zhang2021"
    assert matched_zh.matched_by == "title"

    assert result.bib["entry_count"] == 3
    assert result.bib["matched_reference_count"] == 2
    assert result.bib["unmatched_bib_keys"] == ["unused2022"]
    # 第 3 条（Smith 2019）与第 4 条（未能解析）未匹配
    assert set(result.bib["unmatched_reference_indices"]) == {3, 4}


def test_bib_missing_file_degrades_to_warning(tmp_path: Path):
    path = _build_english_docx(tmp_path / "en.docx")
    result = parse_manuscript(path, bib_path=tmp_path / "missing.bib")
    assert any("外部 .bib 文件不存在" in w for w in result.warnings)
    assert result.bib["entry_count"] == 0
    assert len(result.references) == 4


def test_missing_references_section_is_warning_not_error(tmp_path: Path):
    path = tmp_path / "norefs.docx"
    doc = Document()
    doc.add_heading("Introduction", level=1)
    doc.add_paragraph("A short manuscript without a reference list.")
    doc.save(str(path))

    result = parse_manuscript(path)
    assert result.references_heading is None
    assert result.references == []
    assert any("未找到参考文献章节" in w for w in result.warnings)
    assert result.stats["reference_count"] == 0


def test_unsupported_and_corrupt_files_raise_clear_errors(tmp_path: Path):
    txt = tmp_path / "manuscript.txt"
    txt.write_text("hello", encoding="utf-8")
    with pytest.raises(ManuscriptFormatError, match="不支持"):
        parse_manuscript(txt)

    bad = tmp_path / "broken.docx"
    bad.write_bytes(b"this is not a zip file")
    with pytest.raises(ManuscriptFormatError, match="不是有效的 .docx"):
        parse_manuscript(bad)

    not_word = tmp_path / "notword.docx"
    with zipfile.ZipFile(not_word, "w") as zf:
        zf.writestr("hello.txt", "hi")
    with pytest.raises(ManuscriptFormatError, match="word/document.xml"):
        parse_manuscript(not_word)

    empty = tmp_path / "empty.docx"
    empty.write_bytes(b"")
    with pytest.raises(ManuscriptFormatError, match="为空"):
        parse_manuscript(empty)

    missing = tmp_path / "does-not-exist.docx"
    with pytest.raises(ManuscriptFormatError, match="不存在"):
        parse_manuscript(missing)


def test_file_size_limit_rejected(tmp_path: Path):
    path = _build_english_docx(tmp_path / "en.docx")
    with pytest.raises(ManuscriptSizeError, match="过大"):
        parse_manuscript(path, max_file_bytes=100)


def test_zip_bomb_ratio_and_uncompressed_limits_rejected(tmp_path: Path):
    # 高压缩比（大量零字节高度可压缩）触发 zip 炸弹拦截
    bomb = tmp_path / "bomb.docx"
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", b"\x00" * (4 * 1024 * 1024))
    with pytest.raises(ManuscriptZipBombError, match="压缩比"):
        parse_manuscript(bomb)

    # 正常稿件在收紧的解压总量上限下被拦截
    normal = _build_english_docx(tmp_path / "en.docx")
    with pytest.raises(ManuscriptZipBombError, match="超过上限"):
        parse_manuscript(normal, max_uncompressed_bytes=1024)

    # 多条目累计解压总量超限（单条均未超限）
    multi = tmp_path / "multi.docx"
    with zipfile.ZipFile(multi, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("[Content_Types].xml", "x" * 600)
        zf.writestr("word/document.xml", "y" * 600)
    with pytest.raises(ManuscriptZipBombError, match="解压后总量"):
        parse_manuscript(multi, max_uncompressed_bytes=1000)

    # 条目数上限
    with pytest.raises(ManuscriptZipBombError, match="条目数过多"):
        parse_manuscript(normal, max_entries=2)


@pytest.mark.parametrize(
    "evil_name",
    ["../evil.xml", "word/../../evil.xml", "/abs/evil.xml", "..\\evil.xml"],
)
def test_zip_path_traversal_rejected(tmp_path: Path, evil_name: str):
    evil = tmp_path / "evil.docx"
    with zipfile.ZipFile(evil, "w") as zf:
        zf.writestr(evil_name, "<evil/>")
        zf.writestr("word/document.xml", "<w:document/>")
    with pytest.raises(ManuscriptPathTraversalError, match="路径穿越"):
        parse_manuscript(evil)
    with pytest.raises(ManuscriptPathTraversalError):
        validate_docx_container(evil)


def test_sandbox_escape_rejected(tmp_path: Path):
    path = _build_english_docx(tmp_path / "en.docx")
    sub = tmp_path / "sandbox"
    sub.mkdir()
    with pytest.raises(ManuscriptSecurityError, match="沙箱"):
        parse_manuscript(path, sandbox=sub)
    # 在沙箱内可正常解析
    inside = _build_english_docx(sub / "inside.docx")
    result = parse_manuscript(inside, sandbox=sub)
    assert result.stats["reference_count"] == 4
