"""Wave 2 tests: workspace profile wiring in pipeline runner, gates_runner, and build.py."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from research_assistant.gates import GateReport
from research_assistant.gates import base as gates_base
from research_assistant.kernel.budget import BudgetGuard
from research_assistant.pipeline import gates_runner, runner
from research_assistant.pipeline.artifacts import ArtifactStore
from research_assistant.profiles import save_workspace_profile
from research_assistant.session.store import SessionStore
from research_assistant.tools import citation_verify as cv_mod


def _make_citation_result(
    key: str,
    *,
    status: str = "verified",
    source: str = "crossref_doi",
    confidence: float = 0.95,
) -> cv_mod.CitationResult:
    return cv_mod.CitationResult(
        key=key,
        title=f"Title for {key}",
        doi="10.1000/test" if status == "verified" else "",
        year=2023,
        authors="Alice Smith",
        status=status,
        confidence=confidence,
        source=source,
    )


def _eight_verified_two_cjk_report() -> cv_mod.VerificationReport:
    results = [_make_citation_result(f"v{i}") for i in range(8)] + [
        _make_citation_result(
            f"zh{i}",
            status="uncertain",
            source="cjk_no_doi_unindexed",
            confidence=0.58,
        )
        for i in range(2)
    ]
    return cv_mod.VerificationReport(
        bib_path="refs.bib",
        total=10,
        verified=8,
        uncertain=2,
        unverified=0,
        results=results,
    )


async def _run_gates_with_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    profile_id: str | None,
    pass_work_dir: bool = True,
) -> gates_base.GateResult:
    import research_assistant.gates as gates_pkg

    monkeypatch.delenv("RA_DEFAULT_PROFILE", raising=False)

    work_dir = tmp_path / "ws"
    work_dir.mkdir(parents=True, exist_ok=True)
    if profile_id is not None:
        save_workspace_profile(work_dir, profile_id)

    out_dir = tmp_path / "out"
    (out_dir / "drafts").mkdir(parents=True)
    (out_dir / "references").mkdir(parents=True)
    (out_dir / "sources").mkdir(parents=True)
    (out_dir / "figures").mkdir(parents=True)

    docx_file = out_dir / "drafts" / "v1_draft.docx"
    docx_file.write_bytes(b"PK\x03\x04stub")
    bib_file = out_dir / "references" / "references.bib"
    bib_file.write_text("@article{v0, title={Test}, year={2023}}\n", encoding="utf-8")

    class _PassGate:
        def __init__(self, *args, **kwargs):
            pass

        async def run(self, ctx):
            return gates_base.GateResult(name="stub", passed=True, failures=[], details={})

    monkeypatch.setattr(gates_pkg, "DocGate", _PassGate)
    monkeypatch.setattr(gates_pkg, "ClaimGroundingGate", _PassGate)

    report = _eight_verified_two_cjk_report()

    async def _fake_verify_bibtex_file(bib_path, **kwargs):
        return report

    monkeypatch.setattr(cv_mod, "verify_bibtex_file", _fake_verify_bibtex_file)

    store = ArtifactStore(out_dir)
    session = SessionStore.create(out_dir, query="q", model="m", mode="pipeline")
    plan = SimpleNamespace(
        paper_title="T",
        paper_type="research_paper",
        venue="V",
        total_estimated_words=100,
        citation_target=10,
        sections=[
            SimpleNamespace(name="intro", title="Intro", description="desc", estimated_words=100)
        ],
        figures=[],
    )
    out_state: dict[str, object] = {}

    async def _noop_agent(*args, **kwargs):
        if False:
            yield {}

    async for _ in gates_runner.run_gates_and_revision_loop(
        plan=plan,
        work_dir=work_dir if pass_work_dir else None,
        output_dir=out_dir,
        sources_dir=out_dir / "sources",
        figures_dir=out_dir / "figures",
        docx_file=docx_file,
        bib_file=bib_file,
        store=store,
        session=session,
        budget=BudgetGuard(),
        api_key=None,
        base_url=None,
        source_store=None,
        assemble_resumed=False,
        assemble_inputs_hash="h0",
        assemble_deps=[],
        max_revision_rounds=0,
        instructions_for=lambda _k: "",
        agent_runner=_noop_agent,
        cancelled_fn=lambda: False,
        out_state=out_state,
    ):
        pass

    gate_report = GateReport.load(out_dir / "gates_report.json")
    cit_results = [r for r in gate_report.results if r.name == "citations"]
    assert len(cit_results) == 1
    return cit_results[0]


@pytest.mark.asyncio
async def test_gates_runner_sci_en_blocks_20pct_cjk_exemptions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    res = await _run_gates_with_profile(tmp_path, monkeypatch, profile_id="sci_en")
    assert res.passed is False
    assert res.details["exemption_cap_exceeded"] is True


@pytest.mark.asyncio
async def test_gates_runner_cn_eng_allows_20pct_cjk_exemptions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    res = await _run_gates_with_profile(tmp_path, monkeypatch, profile_id="cn_eng")
    assert res.passed is True, res.failures
    assert res.details["exemption_cap_exceeded"] is False


@pytest.mark.asyncio
async def test_gates_runner_unconfigured_keeps_default_75pct_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    res = await _run_gates_with_profile(
        tmp_path, monkeypatch, profile_id=None, pass_work_dir=False
    )
    assert res.passed is True, res.failures
    assert res.details["exemption_cap_exceeded"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("profile_id", ["sci_en", "cn_eng", None])
async def test_run_stage_agent_injects_workspace_profile_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile_id: str | None
) -> None:
    import research_assistant.mcp_client as mcp_mod

    monkeypatch.delenv("RA_DEFAULT_PROFILE", raising=False)
    work_dir = tmp_path / "ws"
    work_dir.mkdir()
    if profile_id is not None:
        save_workspace_profile(work_dir, profile_id)

    captured: dict[str, str] = {}

    class _FakeTools:
        async def close(self) -> None:
            pass

    class _FakeClient:
        async def close(self) -> None:
            pass

    async def _fake_attach_mcp(tools) -> None:
        return None

    async def _fake_run_agent(**kwargs):
        captured["system_prompt"] = kwargs["system_prompt"]
        return object()

    monkeypatch.setattr(runner, "_tools_for", lambda *a, **kw: _FakeTools())
    monkeypatch.setattr(runner, "_sync_allowed_tools", lambda *a, **kw: None)
    monkeypatch.setattr(mcp_mod, "attach_configured_mcp", _fake_attach_mcp)
    monkeypatch.setattr(runner, "create_llm_client", lambda **kw: _FakeClient())
    monkeypatch.setattr(runner, "run_agent", _fake_run_agent)

    await runner._run_stage_agent(
        "plan",
        "do the plan",
        "BASE STAGE PROMPT",
        model="m",
        work_dir=work_dir,
        api_key=None,
        base_url=None,
        provider=None,
        budget=None,
        hooks=None,
        cancel_event=None,
    )

    sp = captured["system_prompt"]
    if profile_id is None:
        assert "<workspace_profile" not in sp
    else:
        assert f'<workspace_profile id="{profile_id}">' in sp
        assert "</workspace_profile>" in sp


def test_build_py_profile_flag_check_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import build as build_mod

    called = {"version": 0, "safety": 0}
    monkeypatch.setattr(
        build_mod, "check_version_consistency", lambda: called.__setitem__("version", called["version"] + 1)
    )
    monkeypatch.setattr(
        build_mod, "check_env_safety", lambda: called.__setitem__("safety", called["safety"] + 1)
    )

    build_mod.main(["--check-only", "--profile", "sci_en"])
    out = capsys.readouterr().out
    assert "[BUILD] Target profile edition: sci_en" in out
    assert called == {"version": 1, "safety": 1}

    with pytest.raises(SystemExit):
        build_mod.main(["--check-only", "--profile", "unknown_profile"])
