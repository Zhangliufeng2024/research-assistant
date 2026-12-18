"""投稿前体检报告渲染与可选「问题清单版 .docx」导出。

- ``render_precheck_markdown(report)``：把结构化体检报告渲染为中文 Markdown 摘要；
  严格区分 verified / exempted / unverified / weak，豁免条目一律标注「未独立核验」，
  绝不表述为通过。
- ``export_annotated_docx(source_docx, report, out_path)``：复制原稿后追加问题清单附录，
  并在命中占位符的段落上尝试写入 Word 批注；**绝不修改原文件**。
- ``export_revision_diff_docx(before_docx, after_docx, out_path)``：预留接口，仅在用户
  后续提供新版 .docx 时调用 ``docgen.docx_diff`` 生成 Track Changes 修订版；本流程不做
  单文件自动修订。
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from ..gates.doc_gate import _PLACEHOLDER_RE


def _pct(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{float(value) * 100:.1f}%"
    return "—"


def _escape_cell(value: Any) -> str:
    text = str(value if value is not None else "")
    return text.replace("|", "\\|").replace("\n", " ").strip()


def _md_table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    if not rows:
        return []
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_escape_cell(cell) for cell in row) + " |")
    return lines


def render_precheck_markdown(report: dict[str, Any]) -> str:
    """Render a structured pre-submission check / factory card report as Markdown."""
    categories = report.get("categories") or {}
    citations = report.get("citations") or {}
    document = report.get("document") or {}
    claim = report.get("claim_grounding") or {}
    risks = report.get("risks") or []
    weak_hints = report.get("weak_hints") or []
    warnings = report.get("warnings") or []
    exempted = report.get("exempted") or citations.get("exempted_entries") or []

    kind_label = (
        "论文出厂体检卡" if report.get("kind") == "factory_card" else "投稿前体检报告"
    )
    lines: list[str] = [f"# {kind_label}", ""]
    lines.append(f"- 生成时间：{report.get('generated_at', '—')}")
    lines.append(f"- 状态：**{report.get('status_label', report.get('status', '—'))}**")
    reasons = report.get("status_reasons") or []
    if reasons:
        lines.append(f"- 状态原因：{'；'.join(str(r) for r in reasons)}")
    input_info = report.get("input") or {}
    docx_info = input_info.get("docx") if isinstance(input_info, dict) else None
    if isinstance(docx_info, dict):
        lines.append(f"- 稿件：{docx_info.get('name', '—')}")
    lines.append("")

    lines.append("## 一、总体计数（严格口径）")
    lines.append("")
    rows = [
        ["已核验 (verified)", categories.get("verified", 0), "仅真正通过核验的条目（含可信标准/本地来源）"],
        ["豁免 (exempted)", categories.get("exempted", 0), "未独立核验，不计为通过"],
        ["未核验 (unverified)", categories.get("unverified", 0), "核验未通过"],
        ["存疑 (uncertain)", categories.get("uncertain", 0), "未能确认，非已核验"],
        ["网络错误 (network_error)", categories.get("network_error", 0), "核验源不可用"],
        ["已撤稿 (retracted)", categories.get("retracted", 0), "已撤稿文献"],
        ["弱提示 (weak)", categories.get("weak", 0), "启发式弱提示，需人工复核"],
        ["风险项 (risks)", categories.get("risks", 0), "阻断/失败项"],
    ]
    lines.extend(_md_table(["类别", "数量", "说明"], rows))
    lines.append("")
    if report.get("exempted_notice"):
        lines.append(f"> {report['exempted_notice']}")
        lines.append("")

    lines.append("## 二、引文核验")
    lines.append("")
    if citations.get("status") == "not_available":
        lines.append(f"- 未执行：{citations.get('reason', '未提供 .bib 或参考文献')}")
    else:
        lines.append(f"- 原始核验率 (verified / total)：{_pct(citations.get('verification_rate'))}")
        lines.append(
            f"- 豁免调整后通过率（门禁阈值口径，不改变原始核验率）："
            f"{_pct(citations.get('exemption_adjusted_rate'))}"
        )
        lines.append(
            f"- 含存疑通过率（非核验率）：{_pct(citations.get('pass_rate_including_uncertain'))}"
        )
        lines.append(f"- 总数：{citations.get('total', 0)}；已核验：{citations.get('verified', 0)}")
        lines.append(f"- 豁免条目数（未独立核验）：{citations.get('exempted_total', 0)}")
        lines.append(
            f"- 豁免比例上限是否超出：{'是' if citations.get('exemption_cap_exceeded') else '否'}"
        )
        if citations.get("bib_source"):
            lines.append(f"- 引文来源：{citations.get('bib_source')}")
        lines.append("")
        lines.append(f"### 豁免条目 ({len(exempted)}) — 未独立核验")
        lines.append("")
        if exempted:
            ex_rows = [
                [
                    item.get("key", ""),
                    item.get("year", ""),
                    item.get("authors", ""),
                    item.get("source", ""),
                    item.get("title", ""),
                ]
                for item in exempted
                if isinstance(item, dict)
            ]
            lines.extend(_md_table(["Bib Key", "Year", "Authors", "Source", "Title"], ex_rows))
        else:
            lines.append("无豁免条目。")
        lines.append("")
        failures = citations.get("failures") or []
        if failures:
            lines.append("### 引文门禁失败/风险原因")
            lines.append("")
            for failure in failures:
                lines.append(f"- {failure}")
            lines.append("")

    lines.append("## 三、文档结构与数值一致性")
    lines.append("")
    lines.append(f"- DocGate 通过：{'是' if document.get('gate_passed') else '否'}")
    lines.append(f"- 占位符命中数：{document.get('placeholders', 0)}")
    stats = document.get("stats") or {}
    if stats:
        lines.append(
            f"- 章节数：{stats.get('section_count', '—')}；"
            f"表格数：{stats.get('table_count', '—')}；"
            f"图标题数：{stats.get('figure_caption_count', '—')}；"
            f"参考文献数：{stats.get('reference_count', '—')}"
        )
    sections_info = document.get("sections") or {}
    if sections_info.get("expected_sections_missing"):
        lines.append(
            f"- 缺失期望章节：{', '.join(str(s) for s in sections_info['expected_sections_missing'])}"
        )
    numbering = document.get("numbering") or {}
    if numbering:
        for kind, label in (("figures", "图"), ("tables", "表")):
            info = numbering.get(kind) or {}
            if info:
                lines.append(
                    f"- {label}标题：{info.get('captions', [])}；正文引用：{info.get('referenced', [])}"
                    f"；缺标题引用：{info.get('uncaptioned_refs', [])}；未引用标题：{info.get('uncited_captions', [])}"
                )
    doc_failures = document.get("failures") or []
    if doc_failures:
        lines.append("")
        lines.append("### 文档门禁失败/风险原因")
        lines.append("")
        for failure in doc_failures:
            lines.append(f"- {failure}")
    numeric = document.get("numeric_consistency") or {}
    lines.append("")
    lines.append(
        "> 数值一致性说明：" + str(numeric.get("note", "启发式弱提示，不构成语义级核验。"))
    )
    metric_mismatches = numeric.get("metric_mismatches") or []
    if metric_mismatches:
        lines.append("")
        lines.append("#### 数据文件指标不一致")
        lines.append("")
        for item in metric_mismatches:
            lines.append(f"- {item}")
    for label, key in (("正文-表格数值弱提示", "text_table_hints"), ("数据文件数值弱提示", "data_file_hints")):
        items = numeric.get(key) or []
        if items:
            lines.append("")
            lines.append(f"#### {label}（{len(items)}）")
            lines.append("")
            for item in items:
                msg = item.get("message") if isinstance(item, dict) else str(item)
                lines.append(f"- {msg}")
    lines.append("")

    lines.append("## 四、主张-证据弱提示（启发式，非语义核验）")
    lines.append("")
    lines.append(f"> {claim.get('note', '启发式弱提示，不承诺语义级核验。')}")
    lines.append("")
    if claim.get("counts"):
        counts = claim["counts"]
        lines.append(
            "- 启发式计数："
            + "，".join(f"{k}={v}" for k, v in counts.items())
        )
    lines.append(
        f"- 说明：{claim.get('supported_note', 'supported 仅为词面提示，不是已核验。')}"
    )
    lines.append("")

    lines.append("## 五、风险项")
    lines.append("")
    if risks:
        for item in risks:
            if isinstance(item, dict):
                lines.append(
                    f"- [{item.get('category', 'risk')}] {item.get('message', '')}"
                )
            else:
                lines.append(f"- {item}")
    else:
        lines.append("未发现风险项。")
    lines.append("")

    lines.append("## 六、弱提示")
    lines.append("")
    if weak_hints:
        for item in weak_hints:
            if isinstance(item, dict):
                lines.append(f"- [{item.get('category', 'weak')}] {item.get('message', '')}")
            else:
                lines.append(f"- {item}")
    else:
        lines.append("无弱提示。")
    lines.append("")

    if warnings:
        lines.append("## 七、警告")
        lines.append("")
        for warning in warnings:
            lines.append(f"- {warning}")
        lines.append("")

    limitations = report.get("limitations") or []
    if limitations:
        lines.append("## 限制与口径说明")
        lines.append("")
        for item in limitations:
            lines.append(f"- {item}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _append_issue_list(doc: Any, report: dict[str, Any]) -> None:
    categories = report.get("categories") or {}
    citations = report.get("citations") or {}
    risks = report.get("risks") or []
    weak_hints = report.get("weak_hints") or []
    exempted = report.get("exempted") or citations.get("exempted_entries") or []

    doc.add_page_break()
    doc.add_heading("附录：投稿前体检问题清单", level=1)
    doc.add_paragraph(
        f"状态：{report.get('status_label', report.get('status', '—'))}；"
        f"已核验 {categories.get('verified', 0)} 条；"
        f"豁免（未独立核验）{categories.get('exempted', 0)} 条；"
        f"未核验 {categories.get('unverified', 0)} 条；"
        f"弱提示 {categories.get('weak', 0)} 条；风险项 {categories.get('risks', 0)} 条。"
    )
    doc.add_paragraph(
        "口径说明：豁免条目未独立核验，仅按门禁豁免规则从核验分母中排除，不计为通过；"
        "主张-证据与数值一致性为启发式弱提示，不构成语义级核验。"
    )
    doc.add_paragraph(
        f"引文比率：原始核验率 {_pct(citations.get('verification_rate'))}；"
        f"豁免调整后通过率 {_pct(citations.get('exemption_adjusted_rate'))}；"
        f"含存疑通过率（非核验率）{_pct(citations.get('pass_rate_including_uncertain'))}。"
    )
    if risks:
        doc.add_heading("风险项", level=2)
        for item in risks:
            if isinstance(item, dict):
                doc.add_paragraph(
                    f"[{item.get('category', 'risk')}] {item.get('message', '')}",
                    style="List Bullet",
                )
            else:
                doc.add_paragraph(str(item), style="List Bullet")
    if exempted:
        doc.add_heading("豁免条目（未独立核验）", level=2)
        for item in exempted:
            if not isinstance(item, dict):
                continue
            doc.add_paragraph(
                f"{item.get('key', '')} ({item.get('year', '')}) — "
                f"{item.get('title', '')} [{item.get('source', '')}]",
                style="List Bullet",
            )
    if weak_hints:
        doc.add_heading("弱提示（启发式，需人工复核）", level=2)
        for item in weak_hints:
            if isinstance(item, dict):
                doc.add_paragraph(
                    f"[{item.get('category', 'weak')}] {item.get('message', '')}",
                    style="List Bullet",
                )
            else:
                doc.add_paragraph(str(item), style="List Bullet")
    if not risks and not exempted and not weak_hints:
        doc.add_paragraph("未发现风险项、豁免条目或弱提示。")


def export_annotated_docx(
    source_docx: str | Path,
    report: dict[str, Any],
    out_path: str | Path,
) -> Path:
    """Write a copy of *source_docx* with an issue-list appendix and optional Word comments.

    The original file is never modified; *out_path* must differ from *source_docx*.
    """
    src = Path(source_docx).resolve()
    out = Path(out_path).resolve()
    if src == out:
        raise ValueError("输出路径不能覆盖原稿件（禁止破坏原文件）")
    if not src.is_file():
        raise FileNotFoundError(f"原稿件不存在: {src}")
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, out)

    from docx import Document

    doc = Document(str(out))
    comment_count = 0
    for paragraph in list(doc.paragraphs):
        text = paragraph.text or ""
        if not text.strip() or not paragraph.runs:
            continue
        match = _PLACEHOLDER_RE.search(text)
        if match is not None:
            try:
                doc.add_comment(
                    paragraph.runs,
                    text=f"投稿前体检：检测到占位符文本“{match.group(0)}”，请替换为正式内容。",
                    author="投稿前体检",
                    initials="PC",
                )
                comment_count += 1
            except Exception:  # noqa: BLE001 — 批注写入失败时仍保留问题清单附录
                continue

    _append_issue_list(doc, report)
    if comment_count:
        # Record comment count inside the appendix without touching the original file.
        try:
            doc.add_paragraph(f"（已在 {comment_count} 处占位符段落写入 Word 批注）")
        except Exception:  # noqa: BLE001
            pass
    doc.save(str(out))
    return out


def export_revision_diff_docx(
    before_docx: str | Path,
    after_docx: str | Path,
    out_path: str | Path,
) -> Path:
    """Reserved interface: Track Changes diff for a user-supplied revised .docx.

    Only call this after the user produces a new manuscript version; this flow never
    auto-revises a single manuscript file.
    """
    before = Path(before_docx).resolve()
    after = Path(after_docx).resolve()
    out = Path(out_path).resolve()
    if not before.is_file() or not after.is_file():
        raise FileNotFoundError("修订对比需要同时提供存在的原稿与修订稿 .docx")
    if before == after:
        raise ValueError("至少需要两个不同的 .docx 版本才能生成修订对比")
    if out in (before, after):
        raise ValueError("输出路径不能覆盖输入稿件")
    out.parent.mkdir(parents=True, exist_ok=True)
    from .docx_diff import export_tracked_changes_docx

    export_tracked_changes_docx(before, after, out)
    return out


__all__ = [
    "export_annotated_docx",
    "export_revision_diff_docx",
    "render_precheck_markdown",
]
