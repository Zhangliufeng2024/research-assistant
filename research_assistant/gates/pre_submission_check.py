"""投稿前体检（``pre_submission_check``）门禁编排与结构化报告。

面向**外部 .docx 稿件**（用户/合作者/审稿人返回的 Word 稿），不调用 LLM 写作角色，
而是复用现有质量门禁口径做确定性体检：

1. ``manuscript_adapter.parse_manuscript`` 解析外部稿件（章节/参考文献/图表/数值）；
2. ``CitationGate`` 口径引文核验：严格区分**原始核验率** ``verification_rate``、
   **豁免调整后通过率** ``exemption_adjusted_rate`` 与**豁免清单**，豁免条目一律
   标注为「未独立核验」，绝不表述为通过；
3. ``DocGate`` 口径结构与数值检查：占位符、章节完整性、图表编号连续性、
   正文与表格/可选数据文件数值一致性（启发式弱提示）；
4. ``ClaimGroundingGate`` 启发式弱提示：不承诺语义级核验，低召回词共现仅标 weak。

本模块同时提供 ``build_factory_card``：把 paper 流水线落盘的 ``gates_report.json``
转换为与投稿前体检**同口径**的「论文出厂体检卡」，供任务详情页展示。
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

from .citation_gate import CitationGate
from .claim_grounding_gate import ClaimGroundingGate
from .doc_gate import (
    DocGate,
    _check_metrics_consistency,
    _collect_metrics,
)
from .manuscript_adapter import (
    MAX_MANUSCRIPT_FILE_BYTES,
    MAX_MANUSCRIPT_UNCOMPRESSED_BYTES,
    MAX_MANUSCRIPT_ZIP_ENTRIES,
    MAX_MANUSCRIPT_ZIP_RATIO,
    ManuscriptDocument,
    parse_manuscript,
)

PRECHECK_SCHEMA_VERSION = "precheck-v1"
PRECHECK_KIND = "pre_submission_check"
FACTORY_CARD_KIND = "factory_card"

#: 引文核验中真正计入 verified 的状态（与 CitationGate 口径一致）。
_VERIFIED_STATUSES: frozenset[str] = frozenset({
    "verified",
    "verified_standard",
    "verified_local_source",
})
_UNTRUSTED_STANDARD_SOURCES: frozenset[str] = frozenset({
    "",
    "standard_whitelist",
    "standard_pattern_unverified",
})
_WEAK_HINT_LIMIT = 20
_MAX_CLAIM_HINT_LINKS = 50
_MAX_DATA_FILE_ROWS = 20_000

_LIMITATIONS: tuple[str, ...] = (
    "引文核验依赖外部核验源（Crossref/OpenAlex/Open Library/arXiv/SourceStore 等）与已提供的 .bib；"
    "未提供 .bib 时仅能按稿件参考文献表推导条目，核验结论受元数据完整度限制。",
    "豁免条目（exempted）仅按门禁豁免规则从核验分母中排除，表示「未独立核验」，不等于通过或已核验。",
    "正文与表格/数据文件的数值一致性为启发式词面比对，只做弱提示，不构成语义级核验。",
    "主张-证据（ClaimGrounding）为启发式弱提示（低召回词共现/数值类别比对），不承诺语义级核验。",
    "本流程不自动修改原稿件；仅在用户显式请求时生成独立的「问题清单版 .docx」副本。",
    "若后续提供修订版 .docx，可另行调用 docx_diff 生成 Word 修订版；本流程不做单文件自动修订。",
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _as_dict(value: Any) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return ""


def _classify_citation_entry(entry: dict[str, Any]) -> str:
    """Map a CitationGate entry dict to verified/exempted/unverified/... category."""
    status = str(entry.get("status") or "").lower()
    source = str(entry.get("source") or "")
    if entry.get("exempted"):
        return "exempted"
    if entry.get("retracted") or status == "retracted":
        return "retracted"
    if status == "network_error" or entry.get("network_error"):
        return "network_error"
    if status == "verified_standard":
        return "verified" if source not in _UNTRUSTED_STANDARD_SOURCES else "uncertain"
    if status in _VERIFIED_STATUSES:
        return "verified"
    if status == "unverified":
        return "unverified"
    if status == "uncertain":
        return "uncertain"
    return "unknown"


def _normalize_unit(unit: str) -> str:
    cleaned = str(unit or "").strip().lower().replace("℃", "°c").replace(" ", "")
    return cleaned


def _approx_equal(a: float, b: float) -> bool:
    tol = max(0.015, 0.02 * abs(b))
    return abs(a - b) <= tol


def _bibtex_safe(value: Any) -> str:
    return (
        str(value or "")
        .replace("{", "(")
        .replace("}", ")")
        .replace("\n", " ")
        .replace("\r", " ")
        .strip()
    )


def _synthesize_bibtex_from_manuscript(manuscript: ManuscriptDocument) -> str:
    """Build a minimal BibTeX file from parsed manuscript references."""
    blocks: list[str] = []
    used: set[str] = set()
    for ref in manuscript.references:
        base_key = ref.bib_key or ref.key or f"ref{ref.index}"
        key = re.sub(r"[^A-Za-z0-9_:.\-]", "_", str(base_key)).strip("_") or f"ref{ref.index}"
        candidate = key
        suffix = ref.index
        while candidate.lower() in used:
            candidate = f"{key}_{suffix}"
            suffix += 1
        used.add(candidate.lower())
        fields: list[str] = []
        if ref.authors:
            fields.append(f"  author = {{{_bibtex_safe(ref.authors)}}}")
        if ref.title:
            fields.append(f"  title = {{{_bibtex_safe(ref.title)}}}")
        if ref.year:
            fields.append(f"  year = {{{ref.year}}}")
        if ref.doi:
            fields.append(f"  doi = {{{_bibtex_safe(ref.doi)}}}")
        if not fields:
            fields.append(f"  title = {{{_bibtex_safe(ref.raw[:500] or candidate)}}}")
        entry_type = "article" if ref.year else "misc"
        blocks.append(f"@{entry_type}{{{candidate},\n" + ",\n".join(fields) + "\n}")
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def _citation_not_available(reason: str, manuscript_bib: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": "not_available",
        "reason": reason,
        "bib_source": None,
        "bib_path": None,
        "gate_passed": None,
        "verification_rate": None,
        "exemption_adjusted_rate": None,
        "pass_rate_including_uncertain": None,
        "pass_rate_note": "含存疑通过率 (verified+uncertain)/total，仅用于展示，不是核验率",
        "min_pass_rate": None,
        "total": 0,
        "verified": 0,
        "verified_standard": 0,
        "verified_local_source": 0,
        "uncertain": 0,
        "unverified": 0,
        "network_errors": 0,
        "retracted": 0,
        "exempted_total": 0,
        "exempted_entries": [],
        "exemption_ratio": 0.0,
        "cjk_standard_exemption_ratio": 0.0,
        "max_exemption_ratio": None,
        "max_non_doi_carrier_ratio": None,
        "exemption_cap_exceeded": False,
        "counts": {
            "verified": 0,
            "exempted": 0,
            "unverified": 0,
            "uncertain": 0,
            "network_error": 0,
            "retracted": 0,
            "unknown": 0,
        },
        "exempted_note": (
            "豁免条目未独立核验，仅按门禁豁免规则从核验分母中排除；豁免不等于通过或已核验。"
        ),
        "entries": [],
        "failures": [],
        "manuscript_bib_match": manuscript_bib,
    }


def _build_citation_section(
    gate_result: Any,
    *,
    bib_source: str,
    effective_bib_path: Path | None,
    manuscript_bib: dict[str, Any],
) -> dict[str, Any]:
    details = dict(getattr(gate_result, "details", {}) or {})
    counts: dict[str, int] = {
        "verified": 0,
        "exempted": 0,
        "unverified": 0,
        "uncertain": 0,
        "network_error": 0,
        "retracted": 0,
        "unknown": 0,
    }
    entries: list[dict[str, Any]] = []
    for raw in details.get("entries", []) or []:
        if not isinstance(raw, dict):
            continue
        category = _classify_citation_entry(raw)
        counts[category] = counts.get(category, 0) + 1
        entries.append({
            **raw,
            "category": category,
            "independently_verified": category == "verified",
            "exempted_not_verified": category == "exempted",
        })
    exempted_entries: list[dict[str, Any]] = []
    for raw in details.get("exempted_entries", []) or []:
        if not isinstance(raw, dict):
            continue
        exempted_entries.append({
            **raw,
            "category": "exempted",
            "independently_verified": False,
            "exempted_not_verified": True,
        })
    return {
        "status": "evaluated",
        "bib_source": bib_source,
        "bib_path": str(effective_bib_path) if effective_bib_path else None,
        "gate_passed": bool(getattr(gate_result, "passed", False)),
        "verification_rate": details.get("verification_rate"),
        "exemption_adjusted_rate": details.get("exemption_adjusted_rate"),
        "pass_rate_including_uncertain": details.get("pass_rate_including_uncertain"),
        "pass_rate_note": "含存疑通过率 (verified+uncertain)/total，仅用于展示，不是核验率",
        "min_pass_rate": details.get("min_pass_rate"),
        "total": details.get("total", 0),
        "verified": details.get("verified", 0),
        "verified_standard": details.get("verified_standard", 0),
        "verified_local_source": details.get("verified_local_source", 0),
        "uncertain": details.get("uncertain", 0),
        "unverified": details.get("unverified", 0),
        "network_errors": details.get("network_errors", 0),
        "retracted": details.get("retracted", 0),
        "exempted_total": details.get("exempted_total", len(exempted_entries)),
        "exempted_entries": exempted_entries,
        "exemption_ratio": details.get("exemption_ratio"),
        "cjk_standard_exemption_ratio": details.get("cjk_standard_exemption_ratio"),
        "max_exemption_ratio": details.get("max_exemption_ratio"),
        "max_non_doi_carrier_ratio": details.get("max_non_doi_carrier_ratio"),
        "exemption_cap_exceeded": bool(details.get("exemption_cap_exceeded", False)),
        "counts": counts,
        "exempted_note": (
            "豁免条目未独立核验，仅按门禁豁免规则从核验分母中排除；豁免不等于通过或已核验。"
        ),
        "entries": entries,
        "failures": list(getattr(gate_result, "failures", []) or []),
        "manuscript_bib_match": manuscript_bib,
    }


def _numbering_findings(
    manuscript: ManuscriptDocument,
) -> tuple[list[dict[str, Any]], list[str]]:
    risks: list[dict[str, Any]] = []
    warnings: list[str] = []
    for kind, label in (("figures", "图"), ("tables", "表")):
        info = (manuscript.numbering or {}).get(kind) or {}
        captions = [int(n) for n in (info.get("captions") or [])]
        expected = list(range(1, len(captions) + 1))
        if captions and captions != expected:
            risks.append({
                "category": "numbering",
                "source": "manuscript_adapter",
                "message": f"{label}标题编号不连续: {captions}（期望 {expected}）",
            })
        uncaptioned = [int(n) for n in (info.get("uncaptioned_refs") or [])]
        if uncaptioned:
            nums = ", ".join(str(n) for n in uncaptioned)
            risks.append({
                "category": "numbering",
                "source": "manuscript_adapter",
                "message": f"正文引用了{label} {nums}，但未找到对应的{label}标题",
            })
        uncited = [int(n) for n in (info.get("uncited_captions") or [])]
        if uncited:
            nums = ", ".join(str(n) for n in uncited)
            warnings.append(f"{label} {nums} 有标题但正文未引用")
    for warning in manuscript.warnings:
        if "编号重复" in warning:
            risks.append({
                "category": "numbering",
                "source": "manuscript_adapter",
                "message": warning,
            })
    return risks, warnings


def _text_table_numeric_hints(
    manuscript: ManuscriptDocument,
    *,
    limit: int = _WEAK_HINT_LIMIT,
) -> list[dict[str, Any]]:
    """Heuristic: body numeric values with a unit should match some table cell value."""
    table_by_unit: dict[str, list[float]] = {}
    for table in manuscript.tables:
        for cell in table.numeric_cells:
            unit = _normalize_unit(cell.unit)
            if not unit:
                continue
            table_by_unit.setdefault(unit, []).append(float(cell.value))
    if not table_by_unit:
        return []
    hints: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for value in manuscript.numeric_values:
        if value.source != "text":
            continue
        unit = _normalize_unit(value.unit)
        if not unit or unit not in table_by_unit:
            continue
        dedupe_key = (value.raw, unit)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        candidates = table_by_unit[unit]
        if any(_approx_equal(float(value.value), tv) for tv in candidates):
            continue
        hints.append({
            "category": "numeric_consistency",
            "message": (
                f"正文数值 {value.raw}（{value.context[:60]}）在表格同单位（{value.unit}）"
                f"数值中未找到匹配项（表格值示例: {sorted(set(candidates))[:5]}）"
            ),
        })
        if len(hints) >= limit:
            break
    return hints


def _load_data_file(
    data_path: Path,
) -> tuple[dict[str, list[float]], list[float], list[str]]:
    """Load optional JSON metrics or CSV/TSV numeric data (bounded)."""
    warnings: list[str] = []
    metrics: dict[str, list[float]] = {}
    values: list[float] = []
    suffix = data_path.suffix.lower()
    try:
        if suffix == ".json":
            raw = json.loads(data_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                _collect_metrics(raw, metrics)
            _collect_numbers(raw, values)
        elif suffix in (".csv", ".tsv"):
            delimiter = "\t" if suffix == ".tsv" else ","
            with data_path.open("r", encoding="utf-8-sig", newline="") as fh:
                reader = csv.reader(fh, delimiter=delimiter)
                for idx, row in enumerate(reader):
                    if idx >= _MAX_DATA_FILE_ROWS:
                        warnings.append(
                            f"数据文件 {data_path.name} 超过 {_MAX_DATA_FILE_ROWS} 行，后续行已截断"
                        )
                        break
                    for cell in row:
                        token = str(cell).strip().replace(",", "")
                        if not token:
                            continue
                        try:
                            values.append(float(token))
                        except ValueError:
                            continue
        else:
            warnings.append(
                f"数据文件 {data_path.name} 类型不受支持（仅支持 .json/.csv/.tsv），已跳过数值比对"
            )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, csv.Error) as exc:
        warnings.append(f"读取数据文件 {data_path.name} 失败: {exc}")
    return metrics, values, warnings


def _collect_numbers(obj: Any, out: list[float], *, limit: int = 100_000) -> None:
    if len(out) >= limit:
        return
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        out.append(float(obj))
        return
    if isinstance(obj, dict):
        for value in obj.values():
            _collect_numbers(value, out, limit=limit)
    elif isinstance(obj, list):
        for item in obj:
            _collect_numbers(item, out, limit=limit)


def _data_numeric_findings(
    manuscript: ManuscriptDocument,
    *,
    data_path: Path,
    metrics: dict[str, list[float]],
    data_values: list[float],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    risks: list[dict[str, Any]] = []
    hints: list[dict[str, Any]] = []
    if metrics:
        mismatches = _check_metrics_consistency(manuscript.body_text, metrics)
        for message in mismatches:
            risks.append({
                "category": "numeric_consistency",
                "source": f"data_file:{data_path.name}",
                "message": message,
            })
    if not data_values:
        return risks, hints
    seen: set[tuple[int, int, float]] = set()
    for table in manuscript.tables:
        for cell in table.numeric_cells:
            key = (table.number, cell.row, round(float(cell.value), 6))
            if key in seen:
                continue
            seen.add(key)
            if any(_approx_equal(float(cell.value), dv) for dv in data_values):
                continue
            hints.append({
                "category": "numeric_consistency",
                "message": (
                    f"表格 {table.number} 数值 {cell.raw}（第 {cell.row + 1} 行第 {cell.col + 1} 列）"
                    f"在数据文件 {data_path.name} 中未找到匹配值"
                ),
            })
            if len(hints) >= _WEAK_HINT_LIMIT:
                return risks, hints
    return risks, hints


def _build_document_section(
    manuscript: ManuscriptDocument,
    *,
    doc_gate_result: Any,
    expected_sections: list[str],
    numbering_risks: list[dict[str, Any]],
    numbering_warnings: list[str],
    numeric_hints: list[dict[str, Any]],
    data_risks: list[dict[str, Any]],
    data_hints: list[dict[str, Any]],
    data_warnings: list[str],
) -> dict[str, Any]:
    details = dict(getattr(doc_gate_result, "details", {}) or {})
    expected_missing: list[str] = []
    if expected_sections:
        found_norm = {
            str(getattr(section, "normalized", "") or "").strip().lower()
            for section in manuscript.sections
        }
        for raw in expected_sections:
            norm = str(raw or "").strip().lower()
            if norm and not any(norm == item or norm in item for item in found_norm):
                expected_missing.append(str(raw))
    structure_checks = {
        "sections_detected": [section.title for section in manuscript.sections],
        "expected_sections": list(expected_sections),
        "expected_sections_missing": expected_missing,
        "references_heading": manuscript.references_heading,
        "reference_count": len(manuscript.references),
        "unparsed_reference_count": sum(1 for r in manuscript.references if r.unparsed),
        "body_paragraph_count": manuscript.stats.get("body_paragraph_count", 0),
    }
    return {
        "gate_passed": bool(getattr(doc_gate_result, "passed", False)),
        "failures": list(getattr(doc_gate_result, "failures", []) or []),
        "doc_gate": details,
        "placeholders": details.get("placeholders", 0),
        "sections": structure_checks,
        "numbering": manuscript.numbering,
        "numbering_risks": numbering_risks,
        "numbering_warnings": numbering_warnings,
        "numeric_consistency": {
            "note": "正文/表格/数据文件数值比对为启发式弱提示，不构成语义级核验。",
            "metric_mismatches": details.get("metric_mismatches", []),
            "text_table_hints": numeric_hints,
            "data_file_risks": data_risks,
            "data_file_hints": data_hints,
            "data_file_warnings": data_warnings,
        },
        "stats": manuscript.stats,
    }


def _claim_grounding_section(gate_result: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    details = dict(getattr(gate_result, "details", {}) or {})
    counts = dict(details.get("counts", {}) or {})
    links = [item for item in (details.get("links", []) or []) if isinstance(item, dict)]
    hints: list[dict[str, Any]] = []
    hinted_keys: set[str] = set()
    for link in links:
        status = str(link.get("status") or "weak")
        if status == "supported":
            continue
        key = str(link.get("key") or "")
        hinted_keys.add(key)
        reason = str(link.get("reason") or "")
        sentence = str(link.get("sentence") or "")[:100]
        hints.append({
            "category": "claim_grounding",
            "message": f"[{status}] {key}: {reason} — {sentence}",
        })
        if len(hints) >= _MAX_CLAIM_HINT_LINKS:
            break
    for failure in getattr(gate_result, "failures", []) or []:
        failure_text = str(failure)
        if any(key and f"[{key}]" in failure_text for key in hinted_keys):
            continue
        hints.append({
            "category": "claim_grounding",
            "message": failure_text[:300],
        })
        if len(hints) >= _MAX_CLAIM_HINT_LINKS:
            break
    section = {
        "advisory": True,
        "gate_passed": bool(getattr(gate_result, "passed", False)),
        "note": (
            "主张-证据核验为启发式弱提示（低召回词共现/数值类别比对），"
            "不承诺语义级核验，也不将 supported 计为已核验。"
        ),
        "counts": counts,
        "supported_note": "supported 仅为启发式词面支持提示，不是语义级核验结论。",
        "total_links": details.get("total_links", len(links)),
        "links": links[:200],
        "warnings": list(details.get("warnings", []) or []),
    }
    return section, hints


def _compute_status(
    *,
    risks: list[dict[str, Any]],
    citation: dict[str, Any],
    weak_hints: list[dict[str, Any]],
    warnings: list[str],
) -> tuple[str, str, list[str]]:
    counts = citation.get("counts", {}) if isinstance(citation, dict) else {}
    reasons: list[str] = []
    hard = False
    if risks:
        hard = True
        reasons.append(f"存在 {len(risks)} 项风险/失败项")
    for key, label in (
        ("unverified", "未核验引文"),
        ("network_error", "网络核验失败引文"),
        ("retracted", "已撤稿引文"),
    ):
        num = int(counts.get(key, 0) or 0)
        if num:
            hard = True
            reasons.append(f"存在 {num} 条{label}")
    exempted_total = int(citation.get("exempted_total", 0) or 0) if isinstance(citation, dict) else 0
    if exempted_total:
        reasons.append(f"存在 {exempted_total} 条豁免引文（未独立核验，不计为通过）")
    if weak_hints:
        reasons.append(f"存在 {len(weak_hints)} 条弱提示（启发式，需人工复核）")
    if warnings:
        reasons.append(f"存在 {len(warnings)} 条警告")
    if hard:
        return "blocked", "存在阻断风险", reasons
    if exempted_total or weak_hints or warnings:
        return "needs_review", "需人工复核", reasons
    return "no_issues_detected", "未发现明显问题", reasons


async def run_pre_submission_check(
    docx_path: str | Path,
    *,
    bib_path: str | Path | None = None,
    data_path: str | Path | None = None,
    expected_sections: list[str] | None = None,
    source_store: Any | None = None,
    verify_fn: Any | None = None,
    output_dir: str | Path | None = None,
    sandbox: str | Path | None = None,
    min_pass_rate: float = 0.90,
    max_exemption_ratio: float = 0.75,
    max_non_doi_carrier_ratio: float = 0.25,
    export_annotated: bool = False,
    max_file_bytes: int = MAX_MANUSCRIPT_FILE_BYTES,
    max_uncompressed_bytes: int = MAX_MANUSCRIPT_UNCOMPRESSED_BYTES,
    max_compression_ratio: float = MAX_MANUSCRIPT_ZIP_RATIO,
    max_entries: int = MAX_MANUSCRIPT_ZIP_ENTRIES,
    write_files: bool = True,
) -> dict[str, Any]:
    """Run the pre-submission check pipeline on an external ``.docx`` manuscript.

    Raises ``ManuscriptError`` subclasses from ``parse_manuscript`` for invalid or
    unsafe inputs (format/size/zip-bomb/path-traversal/security).
    """
    docx = Path(docx_path)
    bib = Path(bib_path) if bib_path else None
    data = Path(data_path) if data_path else None
    out_dir = Path(output_dir) if output_dir else None

    manuscript = await asyncio.to_thread(
        parse_manuscript,
        docx,
        bib_path=bib,
        sandbox=sandbox,
        max_file_bytes=max_file_bytes,
        max_uncompressed_bytes=max_uncompressed_bytes,
        max_compression_ratio=max_compression_ratio,
        max_entries=max_entries,
    )

    warnings: list[str] = list(manuscript.warnings)
    risks: list[dict[str, Any]] = []
    weak_hints: list[dict[str, Any]] = []

    # --- 1. Citation verification (CitationGate semantics) ---
    effective_bib: Path | None = None
    bib_source: str | None = None
    temp_bib_dir: Path | None = None
    if bib is not None and bib.exists():
        effective_bib = bib
        bib_source = "provided_bib"
    elif manuscript.references:
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            effective_bib = out_dir / "references_from_manuscript.bib"
            effective_bib.write_text(
                _synthesize_bibtex_from_manuscript(manuscript), encoding="utf-8"
            )
            bib_source = "derived_from_manuscript"
        else:
            import tempfile

            temp_bib_dir = Path(tempfile.mkdtemp(prefix="ra_precheck_bib_"))
            effective_bib = temp_bib_dir / "references_from_manuscript.bib"
            effective_bib.write_text(
                _synthesize_bibtex_from_manuscript(manuscript), encoding="utf-8"
            )
            bib_source = "derived_from_manuscript"
    elif bib is not None:
        warnings.append(f"提供的 .bib 文件不存在: {bib}")

    if effective_bib is None:
        citation_section = _citation_not_available(
            "未提供 .bib 且稿件未解析出参考文献条目，未执行引文核验",
            manuscript.bib,
        )
    else:
        citation_gate = CitationGate(
            effective_bib,
            min_pass_rate=min_pass_rate,
            verify_fn=verify_fn,
            source_store=source_store,
            max_exemption_ratio=max_exemption_ratio,
            max_non_doi_carrier_ratio=max_non_doi_carrier_ratio,
        )
        citation_result = await citation_gate.run({})
        citation_section = _build_citation_section(
            citation_result,
            bib_source=str(bib_source or "provided_bib"),
            effective_bib_path=effective_bib,
            manuscript_bib=manuscript.bib,
        )

    if temp_bib_dir is not None:
        import shutil

        shutil.rmtree(temp_bib_dir, ignore_errors=True)

    for failure in citation_section.get("failures", []):
        risks.append({
            "category": "citations",
            "source": "citation_gate",
            "message": str(failure),
        })
    exempted_total = int(citation_section.get("exempted_total", 0) or 0)
    if exempted_total:
        warnings.append(
            f"有 {exempted_total} 条参考文献被豁免（未独立核验，不计为通过）；"
            "豁免清单见 citations.exempted_entries"
        )

    # --- 2. Document gate + manuscript adapter structure/numeric checks ---
    doc_gate = DocGate(
        docx,
        expected_sections=list(expected_sections or []),
        bib_path=bib if bib is not None and bib.exists() else None,
        metrics_path=data if data is not None and data.suffix.lower() == ".json" else None,
    )
    doc_result = await doc_gate.run({})
    numbering_risks, numbering_warnings = _numbering_findings(manuscript)
    numeric_hints = _text_table_numeric_hints(manuscript)
    data_risks: list[dict[str, Any]] = []
    data_hints: list[dict[str, Any]] = []
    data_warnings: list[str] = []
    if data is not None:
        if data.exists():
            metrics, data_values, data_warnings = await asyncio.to_thread(
                _load_data_file, data
            )
            data_risks, data_hints = _data_numeric_findings(
                manuscript,
                data_path=data,
                metrics=metrics,
                data_values=data_values,
            )
        else:
            data_warnings.append(f"数据文件不存在: {data}")
    document_section = _build_document_section(
        manuscript,
        doc_gate_result=doc_result,
        expected_sections=list(expected_sections or []),
        numbering_risks=numbering_risks,
        numbering_warnings=numbering_warnings,
        numeric_hints=numeric_hints,
        data_risks=data_risks,
        data_hints=data_hints,
        data_warnings=data_warnings,
    )
    for failure in document_section.get("failures", []):
        risks.append({
            "category": "document",
            "source": "doc_gate",
            "message": str(failure),
        })
    risks.extend(numbering_risks)
    risks.extend(data_risks)
    weak_hints.extend(numeric_hints)
    weak_hints.extend(data_hints)
    warnings.extend(numbering_warnings)
    warnings.extend(data_warnings)
    if not manuscript.references_heading:
        warnings.append("未检测到参考文献章节（References / 参考文献）")

    # --- 3. Claim grounding: advisory heuristic weak hints only ---
    try:
        claim_gate = ClaimGroundingGate(
            docx,
            bib if bib is not None and bib.exists() else None,
            source_store=source_store,
            severity="warn",
        )
        claim_result = await claim_gate.run({})
        claim_section, claim_hints = _claim_grounding_section(claim_result)
        weak_hints.extend(claim_hints)
        warnings.extend(claim_section.get("warnings", []))
    except Exception as exc:  # noqa: BLE001 — 启发式提示失败不应阻断体检
        claim_section = {
            "advisory": True,
            "gate_passed": None,
            "note": "主张-证据弱提示执行失败，已降级为警告；不构成语义级核验。",
            "counts": {},
            "total_links": 0,
            "links": [],
            "warnings": [f"claim_grounding_failed: {type(exc).__name__}: {exc}"],
        }
        warnings.append(f"主张-证据弱提示执行失败: {type(exc).__name__}: {exc}")

    # --- 4. Assemble structured report ---
    status, status_label, status_reasons = _compute_status(
        risks=risks,
        citation=citation_section,
        weak_hints=weak_hints,
        warnings=warnings,
    )
    categories = {
        "verified": int(citation_section.get("counts", {}).get("verified", 0) or 0),
        "exempted": int(citation_section.get("counts", {}).get("exempted", 0) or 0),
        "unverified": int(citation_section.get("counts", {}).get("unverified", 0) or 0),
        "uncertain": int(citation_section.get("counts", {}).get("uncertain", 0) or 0),
        "network_error": int(citation_section.get("counts", {}).get("network_error", 0) or 0),
        "retracted": int(citation_section.get("counts", {}).get("retracted", 0) or 0),
        "weak": len(weak_hints),
        "risks": len(risks),
    }
    report: dict[str, Any] = {
        "schema_version": PRECHECK_SCHEMA_VERSION,
        "kind": PRECHECK_KIND,
        "generated_at": _utc_now_iso(),
        "status": status,
        "status_label": status_label,
        "status_reasons": status_reasons,
        "input": {
            "docx": {
                "name": docx.name,
                "path": str(docx),
                "size_bytes": docx.stat().st_size if docx.exists() else None,
                "sha256": _sha256_file(docx) if docx.exists() else "",
            },
            "bib": {"name": bib.name, "path": str(bib)} if bib is not None else None,
            "data": {"name": data.name, "path": str(data)} if data is not None else None,
            "expected_sections": list(expected_sections or []),
        },
        "manuscript": {
            "stats": manuscript.stats,
            "container": manuscript.container,
            "sections": [
                {"title": s.title, "level": s.level, "normalized": s.normalized}
                for s in manuscript.sections
            ],
            "bib": manuscript.bib,
            "numbering": manuscript.numbering,
            "warnings": list(manuscript.warnings),
        },
        "citations": citation_section,
        "document": document_section,
        "claim_grounding": claim_section,
        "categories": categories,
        "exempted": list(citation_section.get("exempted_entries", [])),
        "exempted_notice": (
            "豁免条目（exempted）未独立核验，仅按门禁豁免规则从核验分母中排除；"
            "豁免不等于通过或已核验。"
        ),
        "risks": risks,
        "weak_hints": weak_hints,
        "warnings": warnings,
        "limitations": list(_LIMITATIONS),
        "outputs": {},
    }

    # --- 5. Persist report files & optional annotated copy ---
    if out_dir is not None and write_files:
        out_dir.mkdir(parents=True, exist_ok=True)
        if export_annotated:
            from ..docgen.pre_submission_report import export_annotated_docx

            annotated_path = out_dir / f"{docx.stem}_问题清单版.docx"
            await asyncio.to_thread(export_annotated_docx, docx, report, annotated_path)
            report["outputs"]["annotated_docx"] = str(annotated_path)
        report_json = out_dir / "precheck_report.json"
        report_md = out_dir / "precheck_report.md"
        report_json.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        from ..docgen.pre_submission_report import render_precheck_markdown

        report_md.write_text(render_precheck_markdown(report), encoding="utf-8")
        report["outputs"]["report_json"] = str(report_json)
        report["outputs"]["report_md"] = str(report_md)
        # Rewrite JSON so outputs paths are present on disk as well.
        report_json.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    return report


def _factory_citation_section(details: dict[str, Any]) -> dict[str, Any]:
    counts: dict[str, int] = {
        "verified": 0,
        "exempted": 0,
        "unverified": 0,
        "uncertain": 0,
        "network_error": 0,
        "retracted": 0,
        "unknown": 0,
    }
    entries: list[dict[str, Any]] = []
    for raw in details.get("entries", []) or []:
        if not isinstance(raw, dict):
            continue
        category = _classify_citation_entry(raw)
        counts[category] = counts.get(category, 0) + 1
        entries.append({
            **raw,
            "category": category,
            "independently_verified": category == "verified",
            "exempted_not_verified": category == "exempted",
        })
    exempted_entries = [
        {
            **raw,
            "category": "exempted",
            "independently_verified": False,
            "exempted_not_verified": True,
        }
        for raw in (details.get("exempted_entries", []) or [])
        if isinstance(raw, dict)
    ]
    return {
        "status": "evaluated",
        "bib_source": "pipeline_references_bib",
        "gate_passed": None,
        "verification_rate": details.get("verification_rate"),
        "exemption_adjusted_rate": details.get("exemption_adjusted_rate"),
        "pass_rate_including_uncertain": details.get("pass_rate_including_uncertain"),
        "pass_rate_note": "含存疑通过率 (verified+uncertain)/total，仅用于展示，不是核验率",
        "min_pass_rate": details.get("min_pass_rate"),
        "total": details.get("total", 0),
        "verified": details.get("verified", 0),
        "verified_standard": details.get("verified_standard", 0),
        "verified_local_source": details.get("verified_local_source", 0),
        "uncertain": details.get("uncertain", 0),
        "unverified": details.get("unverified", 0),
        "network_errors": details.get("network_errors", 0),
        "retracted": details.get("retracted", 0),
        "exempted_total": details.get("exempted_total", len(exempted_entries)),
        "exempted_entries": exempted_entries,
        "exemption_ratio": details.get("exemption_ratio"),
        "cjk_standard_exemption_ratio": details.get("cjk_standard_exemption_ratio"),
        "max_exemption_ratio": details.get("max_exemption_ratio"),
        "max_non_doi_carrier_ratio": details.get("max_non_doi_carrier_ratio"),
        "exemption_cap_exceeded": bool(details.get("exemption_cap_exceeded", False)),
        "counts": counts,
        "exempted_note": (
            "豁免条目未独立核验，仅按门禁豁免规则从核验分母中排除；豁免不等于通过或已核验。"
        ),
        "entries": entries,
    }


def build_factory_card(gates_report: dict[str, Any]) -> dict[str, Any]:
    """Build the same-rubric factory check card from a pipeline ``gates_report.json``."""
    results = gates_report.get("results") if isinstance(gates_report, dict) else None
    results = results if isinstance(results, list) else []
    by_name: dict[str, dict[str, Any]] = {}
    for item in results:
        if isinstance(item, dict):
            name = str(item.get("name") or "")
            if name:
                by_name[name] = item
    citation_res = by_name.get("citations") or by_name.get("citation") or {}
    doc_res = by_name.get("document") or {}
    claim_res = by_name.get("claim_grounding") or {}

    citation_details = _as_dict(citation_res.get("details"))
    citation_section = _factory_citation_section(citation_details)
    citation_section["gate_passed"] = bool(citation_res.get("passed", False))
    citation_section["failures"] = list(citation_res.get("failures", []) or [])

    doc_details = _as_dict(doc_res.get("details"))
    document_section = {
        "gate_passed": bool(doc_res.get("passed", False)),
        "failures": list(doc_res.get("failures", []) or []),
        "placeholders": doc_details.get("placeholders", 0),
        "sections": {
            "sections_missing": list(doc_details.get("sections_missing", []) or []),
            "sections_expected": doc_details.get("sections_expected", 0),
        },
        "numbering": {
            "figure_numbers": doc_details.get("figure_numbers", []),
            "figure_caption_numbers": doc_details.get("figure_caption_numbers", []),
            "table_count": doc_details.get("table_count", 0),
        },
        "numeric_consistency": {
            "note": "正文/表格/数据文件数值比对为启发式弱提示，不构成语义级核验。",
            "metric_mismatches": list(doc_details.get("metric_mismatches", []) or []),
        },
        "word_count": doc_details.get("word_count"),
        "stats": {},
    }

    claim_details = _as_dict(claim_res.get("details"))
    claim_links = [
        item for item in (claim_details.get("links", []) or []) if isinstance(item, dict)
    ]
    claim_counts = dict(claim_details.get("counts", {}) or {})
    claim_section = {
        "advisory": True,
        "gate_passed": bool(claim_res.get("passed", False)),
        "note": (
            "主张-证据核验为启发式弱提示（低召回词共现/数值类别比对），"
            "不承诺语义级核验，也不将 supported 计为已核验。"
        ),
        "counts": claim_counts,
        "supported_note": "supported 仅为启发式词面支持提示，不是语义级核验结论。",
        "total_links": claim_details.get("total_links", len(claim_links)),
        "links": claim_links[:200],
        "warnings": list(claim_details.get("warnings", []) or []),
    }

    risks: list[dict[str, Any]] = []
    for failure in citation_section.get("failures", []):
        risks.append({"category": "citations", "source": "citation_gate", "message": str(failure)})
    for failure in doc_res.get("failures", []) or []:
        risks.append({"category": "document", "source": "doc_gate", "message": str(failure)})
    if claim_res and claim_res.get("severity") == "blocking" and not claim_res.get("passed", True):
        for failure in claim_res.get("failures", []) or []:
            risks.append({
                "category": "claim_grounding",
                "source": "claim_grounding_gate",
                "message": str(failure),
            })
    # De-duplicate risks while preserving order.
    deduped_risks: list[dict[str, Any]] = []
    seen_risk: set[tuple[str, str]] = set()
    for item in risks:
        key = (str(item.get("category")), str(item.get("message")))
        if key in seen_risk:
            continue
        seen_risk.add(key)
        deduped_risks.append(item)
    risks = deduped_risks

    weak_hints: list[dict[str, Any]] = []
    for link in claim_links:
        status = str(link.get("status") or "weak")
        if status == "supported":
            continue
        weak_hints.append({
            "category": "claim_grounding",
            "message": (
                f"[{status}] {link.get('key', '')}: {link.get('reason', '')} — "
                f"{str(link.get('sentence') or '')[:100]}"
            ),
        })
        if len(weak_hints) >= _MAX_CLAIM_HINT_LINKS:
            break
    for failure in claim_res.get("failures", []) or []:
        if any(item.get("message") == str(failure) for item in weak_hints):
            continue
        weak_hints.append({
            "category": "claim_grounding",
            "message": str(failure)[:300],
        })
        if len(weak_hints) >= _MAX_CLAIM_HINT_LINKS:
            break

    warnings: list[str] = []
    exempted_total = int(citation_section.get("exempted_total", 0) or 0)
    if exempted_total:
        warnings.append(
            f"有 {exempted_total} 条参考文献被豁免（未独立核验，不计为通过）；"
            "豁免清单见 citations.exempted_entries"
        )
    warnings.extend(str(w) for w in (citation_details.get("warnings") or []))
    warnings.extend(str(w) for w in (claim_details.get("warnings") or []))

    status, status_label, status_reasons = _compute_status(
        risks=risks,
        citation=citation_section,
        weak_hints=weak_hints,
        warnings=warnings,
    )
    categories = {
        "verified": int(citation_section.get("counts", {}).get("verified", 0) or 0),
        "exempted": int(citation_section.get("counts", {}).get("exempted", 0) or 0),
        "unverified": int(citation_section.get("counts", {}).get("unverified", 0) or 0),
        "uncertain": int(citation_section.get("counts", {}).get("uncertain", 0) or 0),
        "network_error": int(citation_section.get("counts", {}).get("network_error", 0) or 0),
        "retracted": int(citation_section.get("counts", {}).get("retracted", 0) or 0),
        "weak": len(weak_hints),
        "risks": len(risks),
    }
    return {
        "schema_version": PRECHECK_SCHEMA_VERSION,
        "kind": FACTORY_CARD_KIND,
        "generated_at": _utc_now_iso(),
        "source": "gates_report.json",
        "status": status,
        "status_label": status_label,
        "status_reasons": status_reasons,
        "gate_passed": bool(gates_report.get("passed", False)) if isinstance(gates_report, dict) else False,
        "revision_round": gates_report.get("revision_round", 0) if isinstance(gates_report, dict) else 0,
        "categories": categories,
        "citations": citation_section,
        "document": document_section,
        "claim_grounding": claim_section,
        "exempted": list(citation_section.get("exempted_entries", [])),
        "exempted_notice": (
            "豁免条目（exempted）未独立核验，仅按门禁豁免规则从核验分母中排除；"
            "豁免不等于通过或已核验。"
        ),
        "risks": risks,
        "weak_hints": weak_hints,
        "warnings": warnings,
        "limitations": list(_LIMITATIONS),
    }


__all__ = [
    "PRECHECK_SCHEMA_VERSION",
    "PRECHECK_KIND",
    "FACTORY_CARD_KIND",
    "build_factory_card",
    "run_pre_submission_check",
]
