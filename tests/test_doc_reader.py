"""``read_document`` 的结构化读取回归锁（RA-CORE-12 / RA-CORE-21）。

核心断层：审稿 Agent 用纯文本 ``read_file`` 读 ``.docx``，拿到的是 ZIP
容器字节（``PK\\x03\\x04...``）而不是正文。这里既锁工具本身的 PDF/DOCX/
文本分派行为，也锁"审稿提示词改用 ``read_document``"与"reviewer 角色
白名单放行 ``read_document``"两条接线，防止断层复发。
"""

from __future__ import annotations

import pytest
from docx import Document

from research_assistant.tools.doc_reader import read_document

_BODY_TEXT = "本稿报告了再生骨料混凝土的抗压强度试验结果。"
_CELL_TEXTS = ("指标", "28 天抗压强度 / MPa", "再生骨料掺量 30%", "42.6")


def _make_docx(path):
    """现场生成一份含 1 段正文 + 1 个 2x2 表格的 .docx。"""
    doc = Document()
    doc.add_paragraph(_BODY_TEXT)
    table = doc.add_table(rows=2, cols=2)
    cells = [
        (_CELL_TEXTS[0], _CELL_TEXTS[1]),
        (_CELL_TEXTS[2], _CELL_TEXTS[3]),
    ]
    for row_index, row_texts in enumerate(cells):
        for col_index, text in enumerate(row_texts):
            table.rows[row_index].cells[col_index].text = text
    doc.save(str(path))
    return path


async def test_docx_returns_text_and_table_without_binary_garbage(tmp_path):
    path = _make_docx(tmp_path / "manuscript.docx")

    result = await read_document(str(path), sandbox=str(tmp_path))

    # 正文与表格单元格必须都能读到
    assert _BODY_TEXT in result
    assert "[表 1]" in result
    for text in _CELL_TEXTS:
        assert text in result
    assert " | ".join(_CELL_TEXTS[:2]) in result  # 单元格以 " | " 分隔

    # 绝不能回退成 ZIP 二进制乱码
    assert "PK" not in result
    assert "\x00" not in result
    assert result.startswith("Error") is False

    # 统计行：共 2 个段落块（正文 + 表格）
    assert "[共 2 段，已显示 1-2]" in result


async def test_docx_offset_and_limit_select_blocks(tmp_path):
    path = _make_docx(tmp_path / "manuscript.docx")

    result = await read_document(str(path), offset=1, limit=1, sandbox=str(tmp_path))

    assert "[表 1]" in result
    assert _BODY_TEXT not in result
    assert "[共 2 段，已显示 2-2]" in result


async def test_txt_falls_back_to_plain_text_reading(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("第一行\n第二行\n第三行\n", encoding="utf-8")

    result = await read_document(str(path), sandbox=str(tmp_path))

    # 与 read_file 一致：行号前缀
    assert "1\t第一行" in result
    assert "3\t第三行" in result


async def test_markdown_falls_back_to_plain_text_reading(tmp_path):
    path = tmp_path / "outline.md"
    path.write_text("# 大纲\n\n- 条目\n", encoding="utf-8")

    result = await read_document(str(path), sandbox=str(tmp_path))

    assert "# 大纲" in result
    assert "- 条目" in result


async def test_path_escaping_sandbox_raises_value_error(tmp_path):
    target = _make_docx(tmp_path / "outside.docx")
    inside = tmp_path / "inside"
    inside.mkdir()

    with pytest.raises(ValueError):
        await read_document(str(target), sandbox=str(inside))


async def test_unsupported_extension_returns_chinese_error(tmp_path):
    path = tmp_path / "data.xlsx"
    path.write_bytes(b"PK\x03\x04binary")

    result = await read_document(str(path), sandbox=str(tmp_path))

    assert result.startswith("Error")
    assert ".pdf" in result and ".docx" in result


async def test_missing_file_returns_error(tmp_path):
    result = await read_document(str(tmp_path / "ghost.docx"), sandbox=str(tmp_path))

    assert result.startswith("Error")
    assert "不存在" in result


async def test_registry_injects_sandbox_for_read_document(tmp_path):
    from research_assistant.tools.registry import TOOL_DEFINITIONS, ToolRegistry

    assert "read_document" in {td["name"] for td in TOOL_DEFINITIONS}
    schema = next(td for td in TOOL_DEFINITIONS if td["name"] == "read_document")
    assert schema["parameters"]["required"] == ["file_path"]

    _make_docx(tmp_path / "paper.docx")
    registry = ToolRegistry(work_dir=str(tmp_path))
    # 模型传入的伪造 sandbox 必须被 registry 覆盖
    result = await registry.execute(
        "read_document",
        {"file_path": "paper.docx", "sandbox": str(tmp_path.parent)},
    )
    assert _BODY_TEXT in result
    assert "\x00" not in result


def test_review_prompt_uses_read_document():
    from research_assistant.pipeline import runner

    prompt = runner._REVIEW_PROMPT
    assert "read_document" in prompt
    assert "read_file the final" not in prompt
    # 截断续读指引必须在提示里
    assert "offset" in prompt and "limit" in prompt


def test_reviewer_role_allows_read_document():
    from research_assistant.workflows.registry import get_workflow_registry

    reviewer = get_workflow_registry().get_role("reviewer")
    assert "read_document" in reviewer.tool_allowlist


async def test_read_document_write_anchor_prefers_anchor_and_falls_back_to_root(tmp_path):
    anchor = tmp_path / "outputs" / "session1"
    anchor.mkdir(parents=True)

    # 1. File exists only in write_anchor
    doc_anchor = Document()
    doc_anchor.add_paragraph("仅存在于会话锚点目录的稿件正文。")
    doc_anchor.save(str(anchor / "only_anchor.docx"))

    res_only_anchor = await read_document(
        "only_anchor.docx", sandbox=str(tmp_path), write_anchor=str(anchor),
    )
    assert "仅存在于会话锚点目录的稿件正文。" in res_only_anchor

    # 2. Same relative filename exists in both root and anchor -> prefers anchor
    doc_root = Document()
    doc_root.add_paragraph("工作区根目录共享版本。")
    doc_root.save(str(tmp_path / "shared.docx"))

    doc_anchor_dup = Document()
    doc_anchor_dup.add_paragraph("会话锚点覆盖版本。")
    doc_anchor_dup.save(str(anchor / "shared.docx"))

    res_dup = await read_document(
        "shared.docx", sandbox=str(tmp_path), write_anchor=str(anchor),
    )
    assert "会话锚点覆盖版本。" in res_dup
    assert "工作区根目录共享版本。" not in res_dup

    # 3. File exists only in sandbox root -> falls back to root
    doc_root_only = Document()
    doc_root_only.add_paragraph("根目录独有资料。")
    doc_root_only.save(str(tmp_path / "root_only.docx"))

    res_root = await read_document(
        "root_only.docx", sandbox=str(tmp_path), write_anchor=str(anchor),
    )
    assert "根目录独有资料。" in res_root


async def test_read_document_write_anchor_prevents_sandbox_escape(tmp_path):
    outside = _make_docx(tmp_path / "outside.docx")
    workspace = tmp_path / "ws"
    anchor = workspace / "outputs" / "s1"
    anchor.mkdir(parents=True)

    # Relative traversal escaping workspace via write_anchor
    with pytest.raises(ValueError):
        await read_document(
            "../../../outside.docx", sandbox=str(workspace), write_anchor=str(anchor),
        )

    # write_anchor itself outside sandbox
    with pytest.raises(ValueError):
        await read_document(
            "outside.docx", sandbox=str(workspace), write_anchor=str(outside.parent),
        )


async def test_registry_injects_and_protects_write_anchor_for_read_document(tmp_path):
    from research_assistant.tools.registry import ToolRegistry

    anchor = tmp_path / "outputs" / "s1"
    anchor.mkdir(parents=True)
    doc = Document()
    doc.add_paragraph("来自注册表注入锚点的论文草稿。")
    doc.save(str(anchor / "draft.docx"))

    outside = tmp_path.parent / "forged_doc_anchor"
    outside.mkdir(exist_ok=True)
    forged_doc = Document()
    forged_doc.add_paragraph("越界伪造内容。")
    forged_doc.save(str(outside / "draft.docx"))

    registry = ToolRegistry(work_dir=str(tmp_path), write_anchor=str(anchor))
    result = await registry.execute(
        "read_document",
        {"file_path": "draft.docx", "write_anchor": str(outside)},
    )
    assert "来自注册表注入锚点的论文草稿。" in result
    assert "越界伪造内容。" not in result


async def test_docx_extracts_structured_comments_with_anchors_and_dates(tmp_path):
    import xml.etree.ElementTree as ET
    import zipfile

    doc = Document()
    p = doc.add_paragraph("实验结果表明抗压强度提高了 18%。")
    doc.add_comment(p.runs, text="请补充样本量与标准差。", author="张导师")
    docx_path = tmp_path / "reviewed.docx"
    doc.save(str(docx_path))

    # Inject explicit w:date into word/comments.xml to verify date extraction
    buf_path = tmp_path / "reviewed_dated.docx"
    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    with zipfile.ZipFile(docx_path, "r") as zin, zipfile.ZipFile(buf_path, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "word/comments.xml":
                root = ET.fromstring(data)
                for c in root.findall(f"{{{w_ns}}}comment"):
                    c.set(f"{{{w_ns}}}date", "2026-04-01T09:30:00Z")
                data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
            zout.writestr(item, data)

    result = await read_document(str(buf_path), sandbox=str(tmp_path))
    assert "[批注]" in result
    assert "张导师" in result
    assert "2026-04-01T09:30:00Z" in result
    assert "实验结果表明抗压强度提高了 18%。" in result
    assert "请补充样本量与标准差。" in result
