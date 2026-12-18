"""T4: Chinese literature batch import (.ris/.bib) parsing, dedupe, cleaning & local verification."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from research_assistant.context import SourceStore
from research_assistant.docgen.bibtex import Reference, parse_bibtex
from research_assistant.runtime import BackgroundTaskHub, PlatformStore
from research_assistant.tools import citation_import as ci
from research_assistant.tools.citation_verify import _match_local_source_store
from research_assistant.web import routes, workspace


def _make_app(tmp_path: Path) -> tuple[FastAPI, SourceStore]:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    source_store = SourceStore(tmp_path / ".ra" / "sources.sqlite3")
    hub = BackgroundTaskHub(store)
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    app.include_router(workspace.router, prefix="/api")
    app.state.cwd = tmp_path
    app.state.output_folder = tmp_path / "writing_outputs"
    app.state.output_folder.mkdir(parents=True, exist_ok=True)
    app.state.platform_store = store
    app.state.project = project
    app.state.source_store = source_store
    app.state.task_hub = hub
    app.state.model = "test-model"
    return app, source_store


_CNKI_RIS = (
    "TY  - JOUR\r\n"
    "TI  - 基于深度学习的桥梁损伤识别方法研究[J]\r\n"
    "AU  - 张三\r\n"
    "AU  - 李四;王五\r\n"
    "T2  - 土木工程学报\r\n"
    "PY  - 2023-05-15\r\n"
    "VL  - 第45卷\r\n"
    "IS  - 第4期\r\n"
    "SP  - 1\r\n"
    "EP  - 8\r\n"
    "DO  - https://doi.org/10.15951/j.tmgcxb.2023.04.001\r\n"
    "UR  - https://example.org/paper\r\n"
    "SN  - 1000-131X\r\n"
    "KW  - 桥梁损伤\r\n"
    "KW  - 深度学习\r\n"
    "DB  - CNKI\r\n"
    "ER  - \r\n"
    "\r\n"
    "TY  - CONF\r\n"
    "TI  - 大跨度斜拉桥健康监测综述\r\n"
    "AU  - 赵六, 钱七\r\n"
    "T2  - 中国土木工程学会年会论文集\r\n"
    "PY  - 2022\r\n"
    "SP  - 100\r\n"
    "EP  - 108\r\n"
    "ER  - \r\n"
)


def test_cnki_ris_batch_upload_parses_cleans_dedupes_and_verifies_local_source(
    tmp_path: Path,
) -> None:
    app, source_store = _make_app(tmp_path)
    client = TestClient(app)

    raw_bytes = _CNKI_RIS.encode("gb18030")
    resp = client.post(
        "/api/sources/upload",
        files={"files": ("知网导出.ris", raw_bytes, "application/x-research-info-systems")},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    # 原始 RIS 文件仍然持久化入库（向后兼容既有上传语义）
    assert data["sources"][0]["file_path"].startswith("sources/uploads/")
    assert (tmp_path / data["sources"][0]["file_path"]).is_file()

    summary = data["citation_import"]
    assert summary["total"] == 2
    assert summary["imported"] == 2
    assert summary["duplicates"] == 0
    assert summary["failed"] == 0
    assert summary["files"][0]["format"] == "ris"

    bib_path = tmp_path / "references" / "project_library.bib"
    assert bib_path.is_file()
    bib_text = bib_path.read_text(encoding="utf-8")
    assert "基于深度学习的桥梁损伤识别方法研究" in bib_text
    assert "[J]" not in bib_text
    assert "1000-131X" in bib_text
    refs = parse_bibtex(str(bib_path))
    by_title = {ref.title: ref for ref in refs}
    cn_ref = by_title["基于深度学习的桥梁损伤识别方法研究"]
    assert cn_ref.journal == "土木工程学报"
    assert str(cn_ref.year) == "2023"
    assert cn_ref.volume == "45"
    assert cn_ref.issue == "4"
    assert cn_ref.pages == "1-8"
    assert cn_ref.doi == "10.15951/j.tmgcxb.2023.04.001"
    assert "张三" in cn_ref.authors and "王五" in cn_ref.authors

    # 本地资料库题录笔记可直接核验为 verified_local_source（含无 DOI 中文会议论文）
    with_doi = Reference(
        key="cn2023bridge",
        authors="张三 等",
        title="基于深度学习的桥梁损伤识别方法研究",
        year=2023,
        journal="土木工程学报",
        doi="10.15951/j.tmgcxb.2023.04.001",
    )
    no_doi = Reference(
        key="zhao2022cable",
        authors="赵六 等",
        title="大跨度斜拉桥健康监测综述",
        year=2022,
        journal="中国土木工程学会年会论文集",
    )
    res_doi = _match_local_source_store(with_doi, source_store)
    res_no_doi = _match_local_source_store(no_doi, source_store)
    assert res_doi is not None and res_doi.status == "verified_local_source"
    assert res_no_doi is not None and res_no_doi.status == "verified_local_source"

    # 重复拖入同一份文件：全部识别为重复，不重复写入 bib / SourceStore
    bib_before = bib_path.read_text(encoding="utf-8")
    count_before = len(source_store.list_all_sources())
    resp2 = client.post(
        "/api/sources/upload",
        files={"files": ("知网导出.ris", raw_bytes, "application/x-research-info-systems")},
    )
    assert resp2.status_code == 200, resp2.text
    summary2 = resp2.json()["citation_import"]
    assert summary2["total"] == 2
    assert summary2["imported"] == 0
    assert summary2["duplicates"] == 2
    assert summary2["failed"] == 0
    assert bib_path.read_text(encoding="utf-8") == bib_before
    # 仅多出第二次上传的原始 RIS 文本源，不会新增题录笔记
    assert len(source_store.list_all_sources()) == count_before + 1


def test_wanfang_bibtex_upload_dedupes_in_batch_reports_missing_fields_and_cleans(
    tmp_path: Path,
) -> None:
    app, source_store = _make_app(tmp_path)
    client = TestClient(app)

    bib_text = (
        "\ufeff@article{cnki2024gnn,\n"
        "  author = {张三 and 李四},\n"
        "  title = {{基于\\textit{图神经网络}的斜拉桥损伤识别}[J]},\n"
        "  journal = {桥梁建设},\n"
        "  year = {2024年},\n"
        "  volume = {第12卷},\n"
        "  number = {(3)},\n"
        "  pages = {5--9},\n"
        "  issn = {1003-4722},\n"
        "  keywords = {斜拉桥, 损伤识别},\n"
        "  doi = {https://doi.org/10.1234/abc.1}\n"
        "}\n"
        "@article{dup2024gnn,\n"
        "  author = {张三 and 李四},\n"
        "  title = {基于图神经网络的斜拉桥损伤识别},\n"
        "  journal = {桥梁建设},\n"
        "  year = {2024},\n"
        "}\n"
        "@article{missing_title,\n"
        "  author = {王五},\n"
        "  journal = {未知期刊},\n"
        "  year = {2020}\n"
        "}\n"
        "@article{clean2021,\n"
        "  author = {赵六；钱七},\n"
        "  title = {混凝土耐久性研究},\n"
        "  journal = {建筑材料学报},\n"
        "  year = {2021},\n"
        "  doi = {10.bad/not-a-doi},\n"
        "  url = {javascript:alert(1)}\n"
        "}\n"
    ).encode("utf-8")

    resp = client.post(
        "/api/sources/upload",
        files={"files": ("wanfang.bib", bib_text, "text/plain")},
    )
    assert resp.status_code == 200, resp.text
    summary = resp.json()["citation_import"]
    assert summary["total"] == 4
    assert summary["imported"] == 2
    assert summary["duplicates"] == 1
    assert summary["failed"] == 1
    assert summary["files"][0]["format"] == "bib"

    failed = summary["failed_entries"]
    assert len(failed) == 1
    assert failed[0]["index"] == 3
    assert "标题" in failed[0]["reason"]

    joined_warnings = " ".join(summary["warnings"])
    assert "DOI 格式无效" in joined_warnings
    assert "URL 非 http/https" in joined_warnings

    bib_path = tmp_path / "references" / "project_library.bib"
    written = bib_path.read_text(encoding="utf-8")
    assert "基于图神经网络的斜拉桥损伤识别" in written
    assert "\\textit" not in written
    assert "[J]" not in written
    assert "10.bad" not in written
    assert "javascript:" not in written
    refs = parse_bibtex(str(bib_path))
    assert len(refs) == 2
    gnn = next(r for r in refs if "图神经网络" in r.title)
    assert gnn.pages == "5-9"
    assert gnn.volume == "12"
    assert gnn.issue == "3"
    assert str(gnn.year) == "2024"
    assert gnn.doi == "10.1234/abc.1"

    # 再次上传：有效条目均判为重复，缺标题条目仍明确报失败
    resp2 = client.post(
        "/api/sources/upload",
        files={"files": ("wanfang.bib", bib_text, "text/plain")},
    )
    assert resp2.status_code == 200, resp2.text
    summary2 = resp2.json()["citation_import"]
    assert summary2["imported"] == 0
    assert summary2["duplicates"] == 3
    assert summary2["failed"] == 1

    # 同批重复条目不会产生重复题录笔记
    note_names = [s["name"] for s in source_store.list_all_sources()]
    assert sum(1 for n in note_names if "斜拉桥损伤识别" in n) == 1


def test_unsupported_and_unparseable_citation_uploads_return_clear_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.web.routes_sources as rs

    app, _source_store = _make_app(tmp_path)
    client = TestClient(app)

    bad_ext = client.post(
        "/api/sources/upload",
        files={"files": ("refs.noteexpress", b"whatever", "application/octet-stream")},
    )
    assert bad_ext.status_code == 415
    assert "ris" in bad_ext.json()["detail"].lower()
    assert "bib" in bad_ext.json()["detail"].lower()

    unparseable = client.post(
        "/api/sources/upload",
        files={"files": ("broken.ris", b"hello world\nno tags here\n", "text/plain")},
    )
    assert unparseable.status_code == 422
    assert "解析" in unparseable.json()["detail"]
    assert "RIS" in unparseable.json()["detail"]

    bad_encoding = client.post(
        "/api/sources/upload",
        files={"files": ("gbk_broken.ris", b"\xff\xff\xff", "text/plain")},
    )
    assert bad_encoding.status_code == 422
    assert "编码" in bad_encoding.json()["detail"]

    uploads_dir = tmp_path / "sources" / "uploads"
    leftovers = [p for p in uploads_dir.glob("*") if p.is_file()] if uploads_dir.exists() else []
    assert leftovers == []

    # 大小上限沿用流式 50MB 守卫
    monkeypatch.setattr(rs, "_UPLOAD_MAX_BYTES", 32)
    oversized = client.post(
        "/api/sources/upload",
        files={"files": ("big.ris", _CNKI_RIS.encode("utf-8") * 2, "text/plain")},
    )
    assert oversized.status_code == 413
    assert not list(uploads_dir.glob("*.tmp")) if uploads_dir.exists() else True


def test_upload_ris_by_workspace_path_and_path_traversal_blocked(tmp_path: Path) -> None:
    app, _source_store = _make_app(tmp_path)
    client = TestClient(app)

    ws = tmp_path
    ris_file = ws / "cn_export.ris"
    ris_file.write_text(_CNKI_RIS, encoding="utf-8")
    resp = client.post("/api/sources/upload", json={"path": "cn_export.ris"})
    assert resp.status_code == 200, resp.text
    summary = resp.json()["citation_import"]
    assert summary["imported"] == 2
    assert summary["failed"] == 0

    outside = tmp_path.parent / "outside_t4.ris"
    outside.write_text(_CNKI_RIS, encoding="utf-8")
    try:
        blocked = client.post("/api/sources/upload", json={"path": "../outside_t4.ris"})
        assert blocked.status_code in {400, 403}
    finally:
        outside.unlink(missing_ok=True)


def test_import_identifier_text_uses_cleaning_and_reports_failed_entries(tmp_path: Path) -> None:
    app, _source_store = _make_app(tmp_path)
    client = TestClient(app)

    bib_text = (
        "@article{ok2023,\n"
        "  author = {张三 and 李四},\n"
        "  title = {隧道衬砌裂缝检测方法},\n"
        "  journal = {岩石力学与工程学报},\n"
        "  year = {2023},\n"
        "  pages = {10--20}\n"
        "}\n"
        "@article{bad_no_title,\n"
        "  author = {王五},\n"
        "  year = {2020}\n"
        "}\n"
    )
    resp = client.post(
        "/api/sources/import-identifier",
        json={"identifier": "", "bib_text": bib_text, "fetch_pdf": False},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["imported_count"] == 1
    assert data["failed_count"] == 1
    assert "标题" in data["failed_entries"][0]["reason"]
    assert data["imported"][0]["title"] == "隧道衬砌裂缝检测方法"

    only_bad = client.post(
        "/api/sources/import-identifier",
        json={
            "identifier": "",
            "ris_text": "TY  - JOUR\nAU  - 张三\nPY  - 2020\nER  - \n",
            "fetch_pdf": False,
        },
    )
    assert only_bad.status_code == 422
    assert "标题" in only_bad.json()["detail"]


def test_parse_citation_text_detection_and_normalize_entry() -> None:
    assert ci.detect_citation_format("plain text without tags") == ""
    assert ci.detect_citation_format("@article{k, title={T}}") == "bib"
    assert ci.detect_citation_format("TY  - JOUR\nTI  - 测试\nER  - ") == "ris"
    fmt, entries = ci.parse_citation_text("not a citation file")
    assert fmt == "" and entries == []

    cleaned, warnings, errors = ci.normalize_citation_entry({
        "title": "  {混凝土}结构设计 [J] ",
        "authors": "张三；李四、王五",
        "year": "2023年",
        "venue": "建筑结构学报",
        "volume": "第 8 卷",
        "number": "第 2 期",
        "pages": "12 — 20",
        "doi": "https://doi.org/10.14006/j.jzjgxb.2023.02.001",
        "url": "https://example.org/a",
    })
    assert errors == []
    assert warnings == []
    assert cleaned["title"] == "混凝土结构设计"
    assert cleaned["authors"] == ["张三", "李四、王五"]
    assert cleaned["year"] == 2023
    assert cleaned["volume"] == "8"
    assert cleaned["number"] == "2"
    assert cleaned["pages"] == "12-20"
    assert cleaned["doi"] == "10.14006/j.jzjgxb.2023.02.001"

    _cleaned_missing, _warnings, errors = ci.normalize_citation_entry({
        "title": "", "authors": [], "year": None, "venue": "",
    })
    assert errors and "标题" in errors[0]


def test_normalize_entry_preserves_standard_author_forms() -> None:
    cleaned, _warnings, _errors = ci.normalize_citation_entry({
        "title": "Graphene Thermal Transport",
        "authors": ["Zhang, Wei", "Li, Na"],
        "year": 2022,
        "venue": "Nano Letters",
    })
    assert cleaned["authors"] == ["Zhang, Wei", "Li, Na"]
    assert isinstance(cleaned, dict)
