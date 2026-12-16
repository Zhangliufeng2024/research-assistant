"""Regression tests for tools, sandbox security, and CJK/standard citation fixes."""

from __future__ import annotations

import json
import signal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from research_assistant.docgen.bibtex import Reference
from research_assistant.tools import academic_search_snowball as snowball_mod
from research_assistant.tools import citation_import as ci_mod
from research_assistant.tools import citation_verify as cv_mod
from research_assistant.tools import frozen_exec as frozen_mod
from research_assistant.tools import py_kernel as kernel_mod
from research_assistant.tools import python_exec as py_exec_mod
from research_assistant.tools.analysis_capture import execution_succeeded
from research_assistant.tools.doc_reader import read_document
from research_assistant.tools.exec_provider import sanitized_exec_env
from research_assistant.tools.file_ops import _grep_scan
from research_assistant.tools.permissions import (
    PermissionPolicy,
    is_sensitive_credential_path,
)

# ---------------------------------------------------------------------------
# TOOL-01: .envrc and <prefix>.env isolation
# ---------------------------------------------------------------------------

def test_tool01_sensitive_dotenv_variants() -> None:
    assert is_sensitive_credential_path("prod.env")
    assert is_sensitive_credential_path("config/staging.env")
    assert is_sensitive_credential_path(".envrc")
    assert is_sensitive_credential_path(".env.local")
    assert not is_sensitive_credential_path(".env.example")
    assert not is_sensitive_credential_path(".env.sample")
    assert not is_sensitive_credential_path(".env.template")

    policy = PermissionPolicy("auto")
    assert not policy.check("read_file", {"file_path": "prod.env"}).allowed
    assert not policy.check("read_file", {"file_path": ".envrc"}).allowed


# ---------------------------------------------------------------------------
# TOOL-02: AST kwargs + constant folding in permissions.py
# ---------------------------------------------------------------------------

def test_tool02_ast_kwargs_and_constant_folding(tmp_path: Path) -> None:
    policy = PermissionPolicy("auto", work_dir=str(tmp_path))

    # os.remove / os.unlink with path= kwarg or dynamic target
    v_kw = policy.check("run_python", {"code": "import os; os.remove(path='/etc/hosts')"})
    assert v_kw.ask

    v_dyn = policy.check("run_python", {"code": "import os; p = '/etc/hosts'; os.unlink(path=p)"})
    assert v_dyn.ask

    # importlib.import_module / __import__ with name= kwarg
    v_imp1 = policy.check("run_python", {"code": "import importlib; importlib.import_module(name='dotenv')"})
    assert not v_imp1.allowed

    v_imp2 = policy.check("run_python", {"code": "__import__(name='dotenv')"})
    assert not v_imp2.allowed

    # Slice, %, .format(), base64.b64decode constant folding
    assert not policy.check("run_python", {"code": "open('vne.'[::-1]).read()"}).allowed
    assert not policy.check("run_python", {"code": "open('%s.env' % 'prod').read()"}).allowed
    assert not policy.check("run_python", {"code": "open('{}.env'.format('prod')).read()"}).allowed
    assert not policy.check("run_python", {"code": "import base64; open(base64.b64decode(b'LmVudg==')).read()"}).allowed


# ---------------------------------------------------------------------------
# TOOL-03, TOOL-17, TOOL-18: py_kernel hardening
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tool03_py_kernel_kills_worker_on_bad_json_and_nondict(tmp_path: Path) -> None:
    for raw_line in (b"not-json\n", b"123\n"):
        kernel = kernel_mod.PersistentPythonKernel(cwd=str(tmp_path), workspace_root=str(tmp_path))
        fake_stdin = MagicMock()
        fake_stdin.write = MagicMock()
        fake_stdin.drain = AsyncMock()
        fake_stdout = MagicMock()
        fake_stdout.readline = AsyncMock(return_value=raw_line)
        fake_proc = MagicMock()
        fake_proc.returncode = None
        fake_proc.stdin = fake_stdin
        fake_proc.stdout = fake_stdout
        fake_proc.pid = 99999
        kernel._proc = fake_proc
        kernel._kill_proc = AsyncMock()  # type: ignore[method-assign]

        res = await kernel.execute("print(1)")
        assert res["exit_code"] == -1
        assert "Error:" in res["stderr"]
        kernel._kill_proc.assert_awaited_once()


def test_tool17_snapshot_images_skips_excluded_dirs(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "ignored.png").write_bytes(b"png")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "ignored.png").write_bytes(b"png")
    (tmp_path / "figs").mkdir()
    kept = tmp_path / "figs" / "plot.png"
    kept.write_bytes(b"png")

    snaps = kernel_mod._worker_snapshot_images(tmp_path)
    assert str(kept.resolve()) in snaps
    assert not any("node_modules" in k or ".git" in k for k in snaps)


@pytest.mark.asyncio
async def test_tool18_kill_proc_uses_killpg_on_posix(tmp_path: Path) -> None:
    kernel = kernel_mod.PersistentPythonKernel(
        cwd=str(tmp_path), workspace_root=str(tmp_path), restricted=True,
    )
    fake_proc = MagicMock()
    fake_proc.returncode = None
    fake_proc.pid = 42424
    fake_proc.wait = AsyncMock(return_value=0)
    kernel._proc = fake_proc

    with patch.object(kernel_mod.sys, "platform", "linux"), \
         patch.object(kernel_mod.os, "killpg", create=True) as mock_killpg:
        await kernel._kill_proc()
        mock_killpg.assert_called_once_with(42424, getattr(signal, "SIGKILL", 9))


# ---------------------------------------------------------------------------
# TOOL-04: frozen_exec forwards restricted=True
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tool04_frozen_forwards_restricted(tmp_path: Path) -> None:
    mock_inproc = AsyncMock(return_value="ok")
    with patch.object(py_exec_mod.sys, "frozen", True, create=True), \
         patch.object(frozen_mod, "run_python_inprocess", mock_inproc):
        out = await py_exec_mod.run_python("print(1)", cwd=str(tmp_path), restricted=True)
    assert out == "ok"
    assert mock_inproc.await_args is not None
    assert mock_inproc.await_args.kwargs["restricted"] is True


# ---------------------------------------------------------------------------
# TOOL-05: citation_import _http_client trust_env=False
# ---------------------------------------------------------------------------

def test_tool05_citation_import_http_client_trust_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:8888")
    monkeypatch.delenv("RA_ALLOW_PRIVATE_HOSTS", raising=False)
    client, should_close = ci_mod._http_client(None)
    try:
        assert should_close is True
        assert client._trust_env is False
    finally:
        client.close()


# ---------------------------------------------------------------------------
# TOOL-06: verify_citations credential guard
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tool06_verify_citations_blocks_sensitive_output_file(tmp_path: Path) -> None:
    bib = tmp_path / "refs.bib"
    bib.write_text("@article{k, title={Test}, year={2024}}", encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("SECRET=1", encoding="utf-8")

    policy = PermissionPolicy("auto", work_dir=str(tmp_path))
    assert not policy.check("verify_citations", {"bib_file": str(bib), "output_file": ".env"}).allowed

    res = await cv_mod.verify_citations(str(bib), output_file=str(env_file), sandbox=str(tmp_path))
    assert res.startswith("Error:")
    assert env_file.read_text(encoding="utf-8") == "SECRET=1"


# ---------------------------------------------------------------------------
# TOOL-07 & TOOL-14: S2/Elsevier matched fields + fix_bibtex
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tool07_s2_and_elsevier_populate_matched_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    s2_payload = {
        "data": [{
            "title": "Deep Learning for Structural Health Monitoring",
            "year": 2023,
            "venue": "Automation in Construction",
            "journal": {"name": "Automation in Construction", "volume": "150", "pages": "104800"},
            "externalIds": {"DOI": "10.1016/j.autcon.2023.104800"},
            "authors": [{"name": "Alice Smith"}],
        }]
    }
    mock_client = MagicMock(spec=httpx.AsyncClient)
    with patch.object(cv_mod, "_get_with_429_retry", AsyncMock(return_value=SimpleNamespace(status_code=200, json=lambda: s2_payload))):
        s2_res = await cv_mod._semantic_scholar_title(
            "Deep Learning for Structural Health Monitoring", "", mock_client,
            expected_authors="Alice Smith", expected_year=2023,
        )
    assert s2_res is not None
    assert s2_res.matched_journal == "Automation in Construction"
    assert s2_res.matched_volume == "150"
    assert s2_res.matched_pages == "104800"
    assert s2_res.matched_year == 2023

    els_payload = {
        "search-results": {
            "entry": [{
                "dc:title": "Deep Learning for Structural Health Monitoring",
                "prism:doi": "10.1016/j.autcon.2023.104800",
                "prism:coverDate": "2023-05-01",
                "prism:publicationName": "Automation in Construction",
                "prism:volume": "150",
                "prism:issueIdentifier": "2",
                "prism:pageRange": "104800",
                "dc:creator": "Smith, Alice",
            }]
        }
    }
    with patch.object(cv_mod, "_get_with_429_retry", AsyncMock(return_value=SimpleNamespace(status_code=200, json=lambda: els_payload))):
        els_res = await cv_mod._elsevier_title(
            "Deep Learning for Structural Health Monitoring", "fake-key", mock_client,
            expected_authors="Alice Smith", expected_year=2023,
        )
    assert els_res is not None
    assert els_res.matched_journal == "Automation in Construction"
    assert els_res.matched_volume == "150"
    assert els_res.matched_issue == "2"
    assert els_res.matched_pages == "104800"
    assert els_res.matched_year == 2023


@pytest.mark.asyncio
async def test_tool14_fix_bibtex_gb18030_single_line_and_sandbox(tmp_path: Path) -> None:
    bib = tmp_path / "cnki.bib"
    content = "@article{k1, title={混凝土结构}, author={张三}, year={2022}, journal={旧刊}}\n"
    bib.write_bytes(content.encode("gb18030"))

    updated_entry = cv_mod._replace_or_add_bib_field(content.strip(), "journal", "新刊")
    assert updated_entry.lower().count("journal") == 1
    assert "新刊" in updated_entry

    fake_report = cv_mod.VerificationReport(
        bib_path=str(bib),
        total=1,
        verified=1,
        results=[
            cv_mod.CitationResult(
                key="k1", title="混凝土结构", doi="", year=2022, authors="张三",
                status="verified", confidence=0.95, matched_doi="10.1234/test",
            )
        ],
    )
    mock_verify = AsyncMock(return_value=fake_report)
    with patch.object(cv_mod, "verify_bibtex_file", mock_verify):
        out = await cv_mod.fix_bibtex(bib.name, dry_run=True, sandbox=str(tmp_path))
    assert "10.1234/test" in out
    assert mock_verify.await_args is not None
    assert mock_verify.await_args.kwargs["sandbox"] == str(tmp_path)


# ---------------------------------------------------------------------------
# TOOL-08: snowball_semantic_scholar fetches seed
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tool08_snowball_semantic_scholar_fetches_seed() -> None:
    async def fake_guarded_get(provider, client, url, **kwargs):
        if url.endswith("/citations") or url.endswith("/references"):
            return SimpleNamespace(status_code=200, json=lambda: {"data": []}), None
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "paperId": "abc",
                "title": "Seed Paper",
                "year": 2024,
                "venue": "NeurIPS",
                "citationCount": 10,
                "authors": [{"name": "Alice"}],
                "externalIds": {"DOI": "10.1000/seed"},
            },
        ), None

    fake_core = SimpleNamespace(
        _SEMANTIC_SCHOLAR_PAPER_URL="https://api.semanticscholar.org/graph/v1/paper",
        _HTTP_TIMEOUT=10,
        _guarded_get=fake_guarded_get,
    )
    with patch.object(snowball_mod, "_core", return_value=fake_core):
        seed, cb, refs = await snowball_mod._snowball_semantic_scholar(
            "doi", "10.1000/seed",
            need_cited_by=False, need_references=False, limit=5,
            client=MagicMock(spec=httpx.AsyncClient),
        )
    assert seed is not None
    assert seed["title"] == "Seed Paper"
    assert cb == [] and refs == []


# ---------------------------------------------------------------------------
# TOOL-09: execution_succeeded + run_script SystemExit propagation
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tool09_exit_code_and_run_script_system_exit(tmp_path: Path) -> None:
    assert execution_succeeded("Error: 0.01\n", exit_code=0) is True
    assert execution_succeeded("Error: 0.01\n", exit_code=None) is False
    assert execution_succeeded("ok\n", exit_code=1) is False

    bad_script = tmp_path / "fail_script.py"
    bad_script.write_text("import sys; sys.exit(2)\n", encoding="utf-8")
    out, code = await py_exec_mod.run_python_with_status(
        f"run_script({str(bad_script)!r})", cwd=str(tmp_path), workspace_root=str(tmp_path),
    )
    assert code == 2
    assert "Exit code: 2" in out


# ---------------------------------------------------------------------------
# TOOL-11: read_document credential check
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tool11_read_document_blocks_sensitive_paths(tmp_path: Path) -> None:
    ssh_dir = tmp_path / ".ssh"
    ssh_dir.mkdir()
    secret_pdf = ssh_dir / "secret.pdf"
    secret_pdf.write_bytes(b"%PDF-1.4")

    res = await read_document(".ssh/secret.pdf", sandbox=str(tmp_path))
    assert "禁止访问敏感凭据路径" in res


# ---------------------------------------------------------------------------
# TOOL-12: sanitized_exec_env strips cloud/DB/SSH secrets
# ---------------------------------------------------------------------------

def test_tool12_sanitized_exec_env_strips_secrets() -> None:
    raw = {
        "PATH": "/usr/bin",
        "AWS_ACCESS_KEY_ID": "AKIA...",
        "AWS_SECRET_ACCESS_KEY": "sec",
        "AWS_SESSION_TOKEN": "tok",
        "GOOGLE_APPLICATION_CREDENTIALS": "/tmp/gcp.json",
        "SSH_PRIVATE_KEY": "-----BEGIN",
        "DATABASE_URL": "postgres://u:p@host/db",
        "REDIS_URL": "redis://:pass@host:6379",
        "POSTGRES_PASSWORD": "pw",
        "ALL_PROXY": "socks5://127.0.0.1:1080",
        "HTTPS_PROXY": "http://user:pass@proxy.local:8080",
        "NO_PROXY": "localhost",
    }
    cleaned = sanitized_exec_env(raw)
    for k in (
        "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
        "GOOGLE_APPLICATION_CREDENTIALS", "SSH_PRIVATE_KEY",
        "DATABASE_URL", "REDIS_URL", "POSTGRES_PASSWORD", "ALL_PROXY",
    ):
        assert k not in cleaned
    assert cleaned["HTTPS_PROXY"] == "http://proxy.local:8080"
    assert cleaned["NO_PROXY"] == "localhost"


# ---------------------------------------------------------------------------
# TOOL-15: _grep_scan case-insensitive binary suffix skip
# ---------------------------------------------------------------------------

def test_tool15_grep_scan_skips_uppercase_binary_extensions(tmp_path: Path) -> None:
    pdf = tmp_path / "TEST.PDF"
    pdf.write_text("MATCH_ME", encoding="utf-8")
    txt = tmp_path / "notes.txt"
    txt.write_text("MATCH_ME", encoding="utf-8")

    results: list[str] = []
    import re
    _grep_scan(re.compile("MATCH_ME"), [pdf, txt], results)
    assert len(results) == 1
    assert "notes.txt" in results[0]


# ---------------------------------------------------------------------------
# ZH-CIT-01 & ZH-CIT-02: Standards & Chinese no-DOI handling
# ---------------------------------------------------------------------------

def test_zh_cit_01_expanded_standard_codes_and_local_store() -> None:
    for code in (
        "DB11/T 1234-2020", "JJF 1059.1-2012", "NB/T 32001-2018",
        "YD/T 1234-2020", "GA/T 123-2020", "GJB 9001C-2017",
        "Q/ABC 001-2021", "IEEE Std 802.11-2020", "IEC 61850-7-4", "RFC 9110",
    ):
        assert cv_mod._STANDARD_CODE_RE.search(code), f"Failed to match: {code}"

    ref = Reference(
        key="std1", ref_type="standard", title="建筑抗震设计规范",
        authors="中华人民共和国住房和城乡建设部", year=2016,
        standard_number="GB 50011-2010",
    )
    mock_store = MagicMock()
    mock_store.list_sources.return_value = [{"name": "GB50011-2010建筑抗震设计规范.pdf"}]
    res = cv_mod._match_local_source_store(ref, mock_store)
    assert res is not None
    assert res.status == "verified_local_source"


def test_zh_cit_02_venue_authors_cjk_no_doi_and_doi_404_invariant(tmp_path: Path) -> None:
    assert cv_mod._venue_conflict("土木工程学报", "China Civil Engineering Journal") is False
    assert cv_mod._authors_conflict(
        "张三、李四",
        [{"name": "San Zhang"}, {"name": "Si Li"}],
        allow_cross_script=True,
    ) is False

    valid_cn = Reference(
        key="cn1", ref_type="article", title="高强混凝土抗压强度试验研究",
        authors="张三、李四", year=2021, journal="土木工程学报",
    )
    assert cv_mod._is_cjk_no_doi_reference(valid_cn)[0] is True

    incomplete_cn = Reference(
        key="cn2", ref_type="article", title="短标题",
        authors="张三", year=2021, journal="土木工程学报",
    )
    assert cv_mod._is_cjk_no_doi_reference(incomplete_cn)[0] is False


@pytest.mark.asyncio
async def test_zh_cit_02_verify_one_cjk_fallback_and_doi_404_override(tmp_path: Path) -> None:
    mock_client = MagicMock(spec=httpx.AsyncClient)

    cn_ref = Reference(
        key="cn1", ref_type="article", title="高强混凝土抗压强度试验研究",
        authors="张三、李四", year=2021, journal="土木工程学报",
    )
    with patch.object(cv_mod, "_crossref_title", AsyncMock(return_value=None)), \
         patch.object(cv_mod, "_openalex_title", AsyncMock(return_value=None)), \
         patch.object(cv_mod, "_semantic_scholar_title", AsyncMock(return_value=None)):
        res = await cv_mod._verify_one(cn_ref, mock_client, "", "")
    assert res.status == "uncertain"
    assert res.confidence == 0.58
    assert res.source == "cjk_no_doi_unindexed"

    # CRITICAL INVARIANT: doi_404 ALWAYS overrides standard & CJK heuristics
    fake_404 = cv_mod.CitationResult(
        key="cn_bad", title="高强混凝土抗压强度试验研究", doi="10.9999/fake",
        year=2021, authors="张三", status="unverified", source="crossref_doi",
        note="DOI not found on Crossref (HTTP 404)",
    )
    bad_doi_ref = Reference(
        key="cn_bad", ref_type="article", title="高强混凝土抗压强度试验研究",
        authors="张三", year=2021, journal="土木工程学报", doi="10.9999/fake",
    )
    with patch.object(cv_mod, "_crossref_doi", AsyncMock(return_value=fake_404)), \
         patch.object(cv_mod, "_datacite_doi", AsyncMock(return_value=None)), \
         patch.object(cv_mod, "_crossref_title", AsyncMock(return_value=None)), \
         patch.object(cv_mod, "_openalex_title", AsyncMock(return_value=None)), \
         patch.object(cv_mod, "_semantic_scholar_title", AsyncMock(return_value=None)):
        res_404 = await cv_mod._verify_one(bad_doi_ref, mock_client, "", "")
    assert res_404.status == "unverified"

    # verify_bibtex_file must never cache standard_pattern_unverified or cjk_no_doi_unindexed
    bib = tmp_path / "refs.bib"
    bib.write_text(
        "@article{cn1, title={高强混凝土抗压强度试验研究}, author={张三}, year={2021}, journal={土木工程学报}}\n"
        "@standard{std1, title={建筑抗震设计规范}, year={2010}, standard_number={GB 50011-2010}}\n",
        encoding="utf-8",
    )
    cache_path = tmp_path / "citation_cache.json"
    with patch.object(cv_mod, "_crossref_title", AsyncMock(return_value=None)), \
         patch.object(cv_mod, "_openalex_title", AsyncMock(return_value=None)), \
         patch.object(cv_mod, "_semantic_scholar_title", AsyncMock(return_value=None)):
        report = await cv_mod.verify_bibtex_file(bib, cache_path=cache_path)
    assert report.uncertain == 2
    if cache_path.exists():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        assert cached == {}
