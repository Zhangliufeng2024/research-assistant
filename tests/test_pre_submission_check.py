"""T5：投稿前体检（pre_submission_check）工作流、门禁编排、报告与路由测试。"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from docx import Document
from fastapi.testclient import TestClient

from research_assistant.docgen.pre_submission_report import (
    export_annotated_docx,
    export_revision_diff_docx,
    render_precheck_markdown,
)
from research_assistant.gates.manuscript_adapter import (
    ManuscriptFormatError,
    ManuscriptPathTraversalError,
    ManuscriptSizeError,
)
from research_assistant.gates.pre_submission_check import (
    build_factory_card,
    run_pre_submission_check,
)
from research_assistant.profiles import filter_workflows_for_profile, get_profile
from research_assistant.tools import citation_verify as cv_mod
from research_assistant.tools.citation_verify import CitationResult, VerificationReport
from research_assistant.web.app import create_app
from research_assistant.workflows import get_workflow_registry

DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _add_table(doc: Document, rows: list[list[str]]) -> None:
    table = doc.add_table(rows=len(rows), cols=len(rows[0]))
    for r_idx, row in enumerate(rows):
        for c_idx, value in enumerate(row):
            table.rows[r_idx].cells[c_idx].text = value


def _build_docx(
    path: Path,
    *,
    placeholder: bool = False,
    figure_ref_only: bool = False,
    metrics_sentence: bool = False,
) -> Path:
    doc = Document()
    doc.add_heading("1 Introduction", level=1)
    body = (
        "Recent studies report a 23.5% improvement (Figure 1). "
        "Table 1 summarizes the results [1], [2]."
    )
    if placeholder:
        body += " TODO fix this placeholder."
    if metrics_sentence:
        body += " The accuracy = 95.2% on the test set."
    doc.add_paragraph(body)
    if not figure_ref_only:
        doc.add_paragraph("Figure 1: Overall workflow")
    doc.add_paragraph("Table 1: Experimental results")
    _add_table(doc, [["Method", "Accuracy (%)"], ["Ours", "95.2 %"]])
    doc.add_heading("2 Methods", level=1)
    doc.add_paragraph("Samples were heated to 120 °C for 2.5 h.")
    doc.add_heading("References", level=1)
    doc.add_paragraph('[1] A. Smith, "Deep learning for materials," Nature, 2020.')
    doc.add_paragraph('[2] B. Lee, "Graph models in chemistry," Science, 2021.')
    doc.save(str(path))
    return path


def _write_bib(path: Path) -> Path:
    path.write_text(
        "@article{smith2020, author={A. Smith}, "
        "title={Deep learning for materials}, year={2020}}\n"
        "@article{lee2021, author={B. Lee}, "
        "title={Graph models in chemistry}, year={2021}}\n",
        encoding="utf-8",
    )
    return path


def _verification_report(
    specs: list[tuple[str, str]],
) -> VerificationReport:
    """specs: list of (status, source); status 'verified' or 'uncertain'."""
    report = VerificationReport(total=len(specs))
    for i, (status, source) in enumerate(specs):
        report.results.append(
            CitationResult(
                key=f"key{i}",
                title=f"Title {i}",
                doi="" if status != "verified" else f"10.1000/test{i}",
                year=2020,
                authors="A. Author",
                status=status,
                confidence=0.95 if status == "verified" else 0.55,
                source=source,
            )
        )
        if status == "verified":
            report.verified += 1
        elif status == "uncertain":
            report.uncertain += 1
        else:
            report.unverified += 1
    return report


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture()
def authed_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, dict[str, str], Path]]:
    monkeypatch.delenv("RA_DISABLE_API_TOKEN", raising=False)
    monkeypatch.delenv("RA_EXTRA_ORIGINS", raising=False)
    monkeypatch.delenv("RA_DEFAULT_PROFILE", raising=False)
    monkeypatch.chdir(tmp_path)
    app = create_app()
    with TestClient(app) as client:
        token = str(getattr(app.state, "api_token", "") or "")
        assert token
        yield client, {"X-Ra-Token": token}, tmp_path


# ---------------------------------------------------------------------------
# 工作流注册与画像可见性
# ---------------------------------------------------------------------------


def test_workflow_registered_and_visible_in_both_profiles() -> None:
    registry = get_workflow_registry()
    wf = registry.get_workflow("pre_submission_check")
    assert wf.id == "pre_submission_check"
    assert wf.specialized_executor == "pre_submission_check"
    assert [step.id for step in wf.steps] == [
        "parse_manuscript",
        "verify_citations",
        "check_document",
        "weak_claim_hints",
        "report",
    ]
    role = registry.get_role("precheck_auditor")
    assert role.tool_allowlist == ()
    assert "dynamic" not in {item["id"] for item in registry.list_workflows()}

    for profile_id in ("sci_en", "cn_eng"):
        profile = get_profile(profile_id)
        assert profile is not None
        assert "pre_submission_check" in profile.allowed_workflows
        filtered = filter_workflows_for_profile(registry.list_workflows(), profile)
        assert "pre_submission_check" in {item["id"] for item in filtered}


# ---------------------------------------------------------------------------
# 引文豁免口径：绝不把豁免表述为通过
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_citation_exemption_rates_and_exempted_list_not_reported_as_passed(
    tmp_path: Path,
) -> None:
    docx = _build_docx(tmp_path / "manuscript.docx")
    bib = _write_bib(tmp_path / "refs.bib")
    specs = [("verified", "crossref_doi")] * 8 + [
        ("uncertain", "cjk_no_doi_unindexed"),
        ("uncertain", "cjk_no_doi_unindexed"),
    ]
    report = await run_pre_submission_check(
        docx,
        bib_path=bib,
        verify_fn=lambda _p: _verification_report(specs),
    )
    citations = report["citations"]
    assert citations["verification_rate"] == 0.8
    assert citations["exemption_adjusted_rate"] == 1.0
    assert citations["exempted_total"] == 2
    assert citations["gate_passed"] is True
    assert citations["exempted_note"].startswith("豁免条目未独立核验")
    assert len(report["exempted"]) == 2
    for entry in report["exempted"]:
        assert entry["category"] == "exempted"
        assert entry["independently_verified"] is False
        assert entry["exempted_not_verified"] is True
    assert report["categories"]["verified"] == 8
    assert report["categories"]["exempted"] == 2
    # 有豁免条目时整体状态必须是需人工复核，而不是“未发现问题/通过”
    assert report["status"] == "needs_review"
    assert report["status_label"] == "需人工复核"
    entry_categories = [entry["category"] for entry in citations["entries"]]
    assert entry_categories.count("verified") == 8
    assert entry_categories.count("exempted") == 2

    md = render_precheck_markdown(report)
    assert "豁免条目 (2) — 未独立核验" in md
    assert "未独立核验，不计为通过" in md
    assert "原始核验率 (verified / total)：80.0%" in md
    assert "豁免调整后通过率" in md


@pytest.mark.asyncio
async def test_citation_exemption_cap_and_unverified_risks(tmp_path: Path) -> None:
    docx = _build_docx(tmp_path / "manuscript.docx")
    bib = _write_bib(tmp_path / "refs.bib")
    specs = [("verified", "crossref_doi")] + [
        ("uncertain", "cjk_no_doi_unindexed")
    ] * 9
    report = await run_pre_submission_check(
        docx,
        bib_path=bib,
        verify_fn=lambda _p: _verification_report(specs),
    )
    citations = report["citations"]
    assert citations["verification_rate"] == 0.1
    assert citations["exemption_adjusted_rate"] == 0.1
    assert citations["exemption_cap_exceeded"] is True
    assert citations["exempted_total"] == 0
    assert report["status"] == "blocked"
    messages = " ".join(item["message"] for item in report["risks"])
    assert "exemption cap" in messages
    assert "verification rate" in messages

    unverified_report = await run_pre_submission_check(
        docx,
        bib_path=bib,
        verify_fn=lambda _p: _verification_report(
            [("verified", "crossref_doi"), ("unverified", "")]
        ),
    )
    assert unverified_report["categories"]["unverified"] == 1
    assert unverified_report["status"] == "blocked"
    assert any("UNVERIFIED" in item["message"] for item in unverified_report["risks"])


# ---------------------------------------------------------------------------
# 文档结构、占位符、图表编号与数值一致性
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_document_checks_placeholders_sections_numbering_and_numeric(
    tmp_path: Path,
) -> None:
    docx = _build_docx(
        tmp_path / "manuscript.docx",
        placeholder=True,
        figure_ref_only=True,
        metrics_sentence=True,
    )
    bib = _write_bib(tmp_path / "refs.bib")
    data = tmp_path / "metrics.json"
    data.write_text(json.dumps({"accuracy": 0.5, "extra": [1, 2, 3]}), encoding="utf-8")

    report = await run_pre_submission_check(
        docx,
        bib_path=bib,
        data_path=data,
        expected_sections=["Introduction", "Methods", "Discussion"],
        verify_fn=lambda _p: _verification_report(
            [("verified", "crossref_doi"), ("verified", "crossref_doi")]
        ),
    )
    document = report["document"]
    assert document["gate_passed"] is False
    failures = " ".join(document["failures"])
    assert "placeholder" in failures
    assert "missing sections" in failures and "Discussion" in failures
    assert document["sections"]["expected_sections_missing"] == ["Discussion"]
    numbering_risks = " ".join(item["message"] for item in document["numbering_risks"])
    assert "图 1" in numbering_risks
    numeric = document["numeric_consistency"]
    assert numeric["metric_mismatches"]
    assert any("accuracy" in msg for msg in numeric["metric_mismatches"])
    assert numeric["text_table_hints"]
    assert any("23.5" in hint["message"] for hint in numeric["text_table_hints"])
    assert numeric["data_file_hints"]

    risk_categories = {item["category"] for item in report["risks"]}
    assert "document" in risk_categories
    assert "numbering" in risk_categories
    assert "numeric_consistency" in risk_categories

    claim = report["claim_grounding"]
    assert claim["advisory"] is True
    assert "启发式" in claim["note"]
    assert "不承诺语义级核验" in claim["note"]
    assert report["status"] == "blocked"


@pytest.mark.asyncio
async def test_csv_data_file_numeric_hints(tmp_path: Path) -> None:
    docx = _build_docx(tmp_path / "manuscript.docx")
    bib = _write_bib(tmp_path / "refs.bib")
    data = tmp_path / "data.csv"
    data.write_text("method,value\na,1.0\nb,2.0\n", encoding="utf-8")
    report = await run_pre_submission_check(
        docx,
        bib_path=bib,
        data_path=data,
        verify_fn=lambda _p: _verification_report(
            [("verified", "crossref_doi"), ("verified", "crossref_doi")]
        ),
    )
    hints = report["document"]["numeric_consistency"]["data_file_hints"]
    assert hints
    assert any("95.2" in hint["message"] for hint in hints)


# ---------------------------------------------------------------------------
# 出厂体检卡（与体检同口径）
# ---------------------------------------------------------------------------


def _sample_gates_report() -> dict:
    entries = [
        {
            "key": f"v{i}",
            "title": f"Verified {i}",
            "year": 2020,
            "authors": "A",
            "source": "crossref_doi",
            "status": "verified",
            "exempted": False,
        }
        for i in range(8)
    ] + [
        {
            "key": f"zh{i}",
            "title": f"中文文献 {i}",
            "year": 2021,
            "authors": "张三",
            "source": "cjk_no_doi_unindexed",
            "status": "uncertain",
            "exempted": True,
        }
        for i in range(2)
    ]
    exempted = [
        {
            "key": f"zh{i}",
            "title": f"中文文献 {i}",
            "year": 2021,
            "authors": "张三",
            "source": "cjk_no_doi_unindexed",
            "status": "uncertain",
        }
        for i in range(2)
    ]
    return {
        "passed": True,
        "revision_round": 1,
        "results": [
            {
                "name": "citations",
                "passed": True,
                "severity": "blocking",
                "failures": [],
                "details": {
                    "total": 10,
                    "verified": 8,
                    "verified_standard": 0,
                    "verified_local_source": 0,
                    "uncertain": 2,
                    "unverified": 0,
                    "network_errors": 0,
                    "retracted": 0,
                    "exempted_total": 2,
                    "exempted_entries": exempted,
                    "entries": entries,
                    "verification_rate": 0.8,
                    "exemption_adjusted_rate": 1.0,
                    "pass_rate_including_uncertain": 1.0,
                    "min_pass_rate": 0.9,
                    "exemption_cap_exceeded": False,
                    "max_exemption_ratio": 0.75,
                    "max_non_doi_carrier_ratio": 0.25,
                },
            },
            {
                "name": "document",
                "passed": True,
                "severity": "blocking",
                "failures": [],
                "details": {
                    "placeholders": 0,
                    "sections_missing": [],
                    "sections_expected": 3,
                    "table_count": 1,
                    "word_count": 1200,
                },
            },
            {
                "name": "claim_grounding",
                "passed": True,
                "severity": "warn",
                "failures": [],
                "details": {
                    "total_links": 2,
                    "counts": {"supported": 1, "weak": 1},
                    "links": [
                        {
                            "key": "v0",
                            "sentence": "A claim",
                            "status": "supported",
                            "overlap_score": 0.9,
                            "reason": "ok",
                        },
                        {
                            "key": "v1",
                            "sentence": "Another claim",
                            "status": "weak",
                            "overlap_score": 0.2,
                            "reason": "low overlap",
                        },
                    ],
                },
            },
        ],
    }


def test_factory_card_same_rubric_and_exemption_notice() -> None:
    card = build_factory_card(_sample_gates_report())
    assert card["kind"] == "factory_card"
    assert card["gate_passed"] is True
    assert card["categories"]["verified"] == 8
    assert card["categories"]["exempted"] == 2
    assert card["citations"]["verification_rate"] == 0.8
    assert card["citations"]["exemption_adjusted_rate"] == 1.0
    assert len(card["exempted"]) == 2
    assert all(item["independently_verified"] is False for item in card["exempted"])
    assert card["status"] == "needs_review"
    assert "未独立核验" in card["exempted_notice"]
    assert card["claim_grounding"]["advisory"] is True
    assert card["weak_hints"] and card["weak_hints"][0]["category"] == "claim_grounding"
    md = render_precheck_markdown(card)
    assert "论文出厂体检卡" in md
    assert "豁免条目 (2) — 未独立核验" in md


# ---------------------------------------------------------------------------
# 路由：触发、上传、报告、恶意/超大输入、出厂体检卡
# ---------------------------------------------------------------------------


def test_route_run_json_and_factory_card(
    authed_client: tuple[TestClient, dict[str, str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, headers, root = authed_client
    docx = _build_docx(root / "manuscript.docx")
    _write_bib(root / "refs.bib")
    original_hash = _sha256(docx)

    async def _fake_verify(_bib_path: Path, **_kwargs: object) -> VerificationReport:
        return _verification_report(
            [("verified", "crossref_doi"), ("verified", "crossref_doi")]
        )

    monkeypatch.setattr(cv_mod, "verify_bibtex_file", _fake_verify)

    resp = client.post(
        "/api/precheck/run",
        headers=headers,
        json={
            "docx_path": "manuscript.docx",
            "bib_path": "refs.bib",
            "expected_sections": ["Introduction", "Methods"],
            "export_annotated": True,
            "output_dir": "precheck_out",
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["workflow_id"] == "pre_submission_check"
    report = body["report"]
    assert report["categories"]["verified"] == 2
    assert report["citations"]["verification_rate"] == 1.0
    assert report["status"] != "blocked"
    assert report["categories"]["risks"] == 0
    out_dir = root / "precheck_out"
    assert (out_dir / "precheck_report.json").is_file()
    assert (out_dir / "precheck_report.md").is_file()
    annotated = out_dir / "manuscript_问题清单版.docx"
    assert annotated.is_file()
    assert _sha256(docx) == original_hash  # 原文件未被破坏
    annotated_doc = Document(str(annotated))
    assert any("投稿前体检问题清单" in p.text for p in annotated_doc.paragraphs)

    run_id = body["run_id"]
    get_run = client.get(f"/api/precheck/runs/{run_id}", headers=headers)
    assert get_run.status_code == 200
    assert get_run.json()["report"]["categories"]["verified"] == 2
    dl = client.get(f"/api/precheck/runs/{run_id}/annotated.docx", headers=headers)
    assert dl.status_code == 200
    assert dl.content[:2] == b"PK"

    # 出厂体检卡：从 paper 运行目录的 gates_report.json 构建同口径卡
    output_folder = Path(client.app.state.output_folder)  # type: ignore[attr-defined]
    paper_dir = output_folder / "20261218_120000_paper_abc123"
    paper_dir.mkdir(parents=True, exist_ok=True)
    (paper_dir / "gates_report.json").write_text(
        json.dumps(_sample_gates_report(), ensure_ascii=False), encoding="utf-8"
    )
    card_resp = client.get(
        "/api/precheck/factory-card/20261218_120000_paper_abc123", headers=headers
    )
    assert card_resp.status_code == 200, card_resp.text
    card = card_resp.json()
    assert card["kind"] == "factory_card"
    assert card["categories"]["verified"] == 8
    assert card["categories"]["exempted"] == 2
    assert card["status"] == "needs_review"
    assert "未独立核验" in card["exempted_notice"]

    missing_card = client.get("/api/precheck/factory-card/no_such_run", headers=headers)
    assert missing_card.status_code == 404


def test_route_upload_and_malicious_inputs(
    authed_client: tuple[TestClient, dict[str, str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, headers, root = authed_client
    docx = _build_docx(root / "upload_src.docx")
    docx_bytes = docx.read_bytes()

    async def _fake_verify(_bib_path: Path, **_kwargs: object) -> VerificationReport:
        return _verification_report(
            [("verified", "crossref_doi"), ("verified", "crossref_doi")]
        )

    monkeypatch.setattr(cv_mod, "verify_bibtex_file", _fake_verify)

    up = client.post(
        "/api/precheck/run",
        headers=headers,
        files={"file": ("external.docx", docx_bytes, DOCX_MEDIA_TYPE)},
        data={"export_annotated": "1", "expected_sections": "Introduction,Methods"},
    )
    assert up.status_code == 200, up.text
    up_body = up.json()
    assert up_body["report"]["input"]["docx"]["name"] == "external.docx"
    assert up_body["files"]["report_json"]
    assert up_body["files"]["annotated_docx"]

    # 非 .docx 扩展名 -> 415
    bad_ext = client.post(
        "/api/precheck/run",
        headers=headers,
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert bad_ext.status_code == 415

    # 损坏的 docx -> 422
    corrupt = client.post(
        "/api/precheck/run",
        headers=headers,
        files={"file": ("broken.docx", b"not a zip", DOCX_MEDIA_TYPE)},
    )
    assert corrupt.status_code == 422

    # 路径穿越的 ZIP 条目 -> 403（安全校验）
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", "<w:document/>")
        zf.writestr("../evil.xml", "x")
    traversal = client.post(
        "/api/precheck/run",
        headers=headers,
        files={"file": ("evil.docx", buf.getvalue(), DOCX_MEDIA_TYPE)},
    )
    assert traversal.status_code == 403

    # 超大上传 -> 413
    import research_assistant.web.routes_precheck as rp

    original_limit = rp.MAX_DOCX_UPLOAD_BYTES
    monkeypatch.setattr(rp, "MAX_DOCX_UPLOAD_BYTES", 16)
    too_big = client.post(
        "/api/precheck/run",
        headers=headers,
        files={"file": ("big.docx", docx_bytes, DOCX_MEDIA_TYPE)},
    )
    assert too_big.status_code == 413
    monkeypatch.setattr(rp, "MAX_DOCX_UPLOAD_BYTES", original_limit)

    # JSON 路径越界 / 缺失 / 类型错误
    escape = client.post(
        "/api/precheck/run",
        headers=headers,
        json={"docx_path": "../outside.docx"},
    )
    assert escape.status_code == 403
    missing = client.post(
        "/api/precheck/run",
        headers=headers,
        json={"docx_path": "nope.docx"},
    )
    assert missing.status_code == 404
    bad_type = client.post(
        "/api/precheck/run",
        headers=headers,
        json={"docx_path": "upload_src.docx", "bib_path": "upload_src.docx"},
    )
    assert bad_type.status_code == 415


@pytest.mark.asyncio
async def test_direct_malicious_and_oversized_inputs(tmp_path: Path) -> None:
    docx = _build_docx(tmp_path / "manuscript.docx")
    with pytest.raises(ManuscriptSizeError):
        await run_pre_submission_check(docx, max_file_bytes=16)

    fake = tmp_path / "fake.docx"
    fake.write_bytes(b"not a real docx")
    with pytest.raises(ManuscriptFormatError):
        await run_pre_submission_check(fake)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", "<w:document/>")
        zf.writestr("../evil.xml", "x")
    traversal = tmp_path / "traversal.docx"
    traversal.write_bytes(buf.getvalue())
    with pytest.raises(ManuscriptPathTraversalError):
        await run_pre_submission_check(traversal)


@pytest.mark.asyncio
async def test_annotated_docx_and_revision_diff_interface(tmp_path: Path) -> None:
    docx = _build_docx(tmp_path / "manuscript.docx", placeholder=True)
    original_hash = _sha256(docx)
    report = await run_pre_submission_check(
        docx,
        verify_fn=lambda _p: _verification_report(
            [("verified", "crossref_doi"), ("verified", "crossref_doi")]
        ),
        output_dir=tmp_path / "out",
        export_annotated=True,
    )
    assert report["outputs"]["annotated_docx"]
    annotated = Path(report["outputs"]["annotated_docx"])
    assert annotated.is_file()
    assert _sha256(docx) == original_hash
    assert _sha256(annotated) != original_hash
    with pytest.raises(ValueError):
        export_annotated_docx(docx, report, docx)

    revised = tmp_path / "revised.docx"
    doc = Document(str(docx))
    doc.add_paragraph("A newly added paragraph in the revised version.")
    doc.save(str(revised))
    out = tmp_path / "diff.docx"
    produced = export_revision_diff_docx(docx, revised, out)
    assert produced == out.resolve()
    assert out.is_file() and out.stat().st_size > 0
    with pytest.raises(ValueError):
        export_revision_diff_docx(docx, docx, tmp_path / "same.docx")
    with pytest.raises(ValueError):
        export_revision_diff_docx(docx, revised, docx)


def test_run_without_bib_derives_references_bib(tmp_path: Path) -> None:
    docx = _build_docx(tmp_path / "manuscript.docx")

    def _verify(_p: Path) -> VerificationReport:
        return _verification_report(
            [("verified", "crossref_doi"), ("verified", "crossref_doi")]
        )

    report = asyncio.run(
        run_pre_submission_check(
            docx,
            output_dir=tmp_path / "out",
            verify_fn=_verify,
        )
    )
    assert report["citations"]["bib_source"] == "derived_from_manuscript"
    assert (tmp_path / "out" / "references_from_manuscript.bib").is_file()
    assert report["categories"]["verified"] == 2
