"""Regression tests for Audit-2 security & correctness fixes in tools/*."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from research_assistant.docgen import parse_bibtex
from research_assistant.tools import academic_search as acad_mod
from research_assistant.tools import citation_verify as cv_mod
from research_assistant.tools.analysis_capture import execution_succeeded
from research_assistant.tools.file_ops import (
    _reject_windows_hazard,
    apply_patch,
    edit_file,
    write_file,
)
from research_assistant.tools.frozen_exec import run_python_inprocess
from research_assistant.tools.permissions import PermissionPolicy

# ---------------------------------------------------------------------------
# 1. academic_search: BibTeX escaping & OpenAlex OA PDF priority
# ---------------------------------------------------------------------------


class TestAcademicSearchSecurity:
    @pytest.mark.parametrize(
        "adversarial_title",
        [
            "Trailing backslash\\",
            "Double backslash\\\\",
            "Triple backslash\\\\\\",
            "Escaped brace \\\\{x\\\\}",
            "Unbalanced } and { braces \\}",
            "Mixed \\\\} and trailing \\",
        ],
    )
    def test_escape_bibtex_value_roundtrips_with_parse_bibtex(
        self, tmp_path: Path, adversarial_title: str,
    ):
        entry1 = acad_mod.format_result_as_bibtex({
            "title": adversarial_title,
            "authors": ["Alice Smith\\", "Bob \\\\{Jones\\\\}"],
            "year": 2024,
            "venue": "Journal of {Testing}\\",
            "doi": "10.1000/test1",
        })
        entry2 = acad_mod.format_result_as_bibtex({
            "title": "Subsequent Clean Paper",
            "authors": ["Carol Lee"],
            "year": 2025,
            "venue": "Clean Venue",
            "doi": "10.1000/test2",
        })
        bib_path = tmp_path / "adversarial.bib"
        bib_path.write_text(f"{entry1}\n\n{entry2}\n", encoding="utf-8")

        refs = parse_bibtex(str(bib_path))
        assert len(refs) == 2
        assert refs[0].doi == "10.1000/test1"
        assert refs[1].doi == "10.1000/test2"
        assert refs[1].title == "Subsequent Clean Paper"

    def test_crossref_oa_pdf_skips_similarity_and_prefers_non_tdm(self):
        assert acad_mod._extract_crossref_oa_pdf_url({
            "link": [
                {
                    "URL": "https://simcheck.example/1.pdf",
                    "content-type": "application/pdf",
                    "intended-application": "similarity-checking",
                },
            ],
        }) == ""

        assert acad_mod._extract_crossref_oa_pdf_url({
            "link": [
                {
                    "URL": "https://tdm.example/paywalled.pdf",
                    "content-type": "application/pdf",
                    "intended-application": "text-mining",
                },
                {
                    "URL": "https://open.example/vor.pdf",
                    "content-type": "application/pdf",
                    "intended-application": "unspecified",
                },
            ],
        }) == "https://open.example/vor.pdf"

    @pytest.mark.asyncio
    async def test_openalex_oa_pdf_takes_priority_over_crossref_tdm(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        acad_mod.clear_cache()

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.crossref.org":
                return httpx.Response(200, json={
                    "message": {
                        "items": [{
                            "DOI": "10.1000/tdm-dup",
                            "title": ["Bridge Fatigue Modeling"],
                            "author": [{"given": "Alice", "family": "Smith"}],
                            "issued": {"date-parts": [[2024]]},
                            "link": [{
                                "URL": "https://publisher.example/tdm-paywalled.pdf",
                                "content-type": "application/pdf",
                                "intended-application": "text-mining",
                            }],
                        }],
                    },
                })
            if request.url.host == "api.openalex.org":
                return httpx.Response(200, json={
                    "results": [{
                        "doi": "https://doi.org/10.1000/tdm-dup",
                        "title": "Bridge Fatigue Modeling",
                        "authorships": [{"author": {"display_name": "Alice Smith"}}],
                        "publication_year": 2024,
                        "best_oa_location": {"pdf_url": "https://arxiv.org/pdf/2401.00001.pdf"},
                    }],
                })
            raise AssertionError(f"Unexpected host: {request.url}")

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(acad_mod, "_shared_client", lambda: client)
        try:
            out = await acad_mod.academic_search("bridge fatigue", sandbox=str(tmp_path))
        finally:
            await client.aclose()
            acad_mod.clear_cache()

        assert "https://arxiv.org/pdf/2401.00001.pdf" in out
        assert "https://publisher.example/tdm-paywalled.pdf" not in out

        # Also verify direct _merge_and_rank in both batch orderings.
        cr_rec = {
            "title": "Same Paper",
            "doi": "10.1000/same",
            "oa_pdf_url": "https://tdm.example/paywall.pdf",
            "sources": ["crossref"],
            "score": 1.0,
        }
        oa_rec = {
            "title": "Same Paper",
            "doi": "10.1000/same",
            "oa_pdf_url": "https://oa.example/free.pdf",
            "sources": ["openalex"],
            "score": 1.0,
        }
        assert acad_mod._merge_and_rank([[cr_rec], [oa_rec]], 5, None, None)[0]["oa_pdf_url"] == "https://oa.example/free.pdf"
        assert acad_mod._merge_and_rank([[oa_rec], [cr_rec]], 5, None, None)[0]["oa_pdf_url"] == "https://oa.example/free.pdf"


# ---------------------------------------------------------------------------
# 2. citation_verify: LaTeX accents, suffixes, and surname-only conflict check
# ---------------------------------------------------------------------------


class TestCitationVerifyAuthorsConflict:
    @pytest.mark.parametrize(
        ("expected", "candidates"),
        [
            (r'M{\"u}ller, Hans', [{"given": "Hans", "family": "Müller"}]),
            (r"Hans M{\"u}ller", [{"display_name": "Hans Müller"}]),
            (r"M\"uller, Hans", [{"display_name": "Hans Muller"}]),
            (r"Garc\'{\i}a, Mar\'{\i}a", [{"given": "María", "family": "García"}]),
            ("Smith, John", [{"display_name": "John Smith Jr."}]),
            ("Alice Smith and Bob Jones", [{"display_name": "Alice Smith"}, {"display_name": "Bob Jones"}]),
            ("张三 and 李四", [{"display_name": "张三"}, {"display_name": "李四"}]),
        ],
    )
    def test_valid_author_variants_do_not_conflict(self, expected: str, candidates: list):
        assert not cv_mod._authors_conflict(expected, candidates)

    @pytest.mark.parametrize(
        ("expected", "candidates"),
        [
            ("Bob John", [{"display_name": "John Smith"}]),
            ("John Smith", [{"display_name": "Bob John"}]),
            ("Alice Smith and Bob Jones", [{"family": "And"}]),
            ("Alice Smith", [{"family": "Alice"}]),
            ("张三", [{"display_name": "王五"}]),
            ("Alice Smith and Bob Jones", [{"display_name": "Bob Jones"}]),
            ("张三 and 李四", [{"display_name": "李四"}]),
        ],
    )
    def test_non_overlapping_surnames_detected_as_conflict(self, expected: str, candidates: list):
        assert cv_mod._authors_conflict(expected, candidates)

    @pytest.mark.parametrize(
        ("raw", "expected_surname"),
        [
            ("John Smith Jr.", "smith"),
            ("John Smith, Jr.", "smith"),
            ("Smith Jr., John", "smith"),
            ("John Smith Sr.", "smith"),
            ("John Smith II", "smith"),
            ("John Smith III", "smith"),
            ("John Smith IV", "smith"),
            ("Jane Doe PhD", "doe"),
            ("Jane Doe, Ph.D.", "doe"),
            ("Jane Doe MD", "doe"),
            ("Jane Doe M.D.", "doe"),
            (r"Hans M{\"u}ller Jr.", "muller"),
        ],
    )
    def test_candidate_surname_token_strips_suffixes_and_accents(
        self, raw: str, expected_surname: str,
    ):
        assert cv_mod._candidate_surname_token(raw) == expected_surname


# ---------------------------------------------------------------------------
# 3. file_ops: Windows device prefixes & trailing spaces/dots on reserved names
# ---------------------------------------------------------------------------


class TestFileOpsWindowsHazard:
    @pytest.mark.parametrize(
        "path",
        [
            r"\\.\NUL",
            r"\\.\COM1",
            r"\\.\C:\work\out.txt",
            r"\\?\C:\work\out.txt",
            "//./NUL",
            "//?/C:/work/out.txt",
            r'"\\.\NUL"',
            "NUL ",
            "NUL.",
            "NUL . ",
            "CON .txt",
            "dir/COM1 .txt",
            "dir/LPT9 . /out.txt",
            "aux. .md",
        ],
    )
    def test_reject_windows_hazard_catches_device_prefix_and_trailing_spaces(self, path: str):
        err = _reject_windows_hazard(path)
        assert err is not None
        assert err.startswith("Error:")

    @pytest.mark.parametrize(
        "path",
        [
            r"C:\work\concrete notes.md",
            "dir/my con .txt",
            "dir/con_notes.md",
            "foo.con",
        ],
    )
    def test_reject_windows_hazard_allows_safe_names_with_spaces(self, path: str):
        assert _reject_windows_hazard(path) is None

    @pytest.mark.asyncio
    async def test_write_edit_and_patch_reject_trailing_space_reserved_names(self, tmp_path: Path):
        res_write = await write_file("NUL ", "x", sandbox=str(tmp_path))
        assert res_write.startswith("Error:")

        res_edit = await edit_file("CON .txt", "a", "b", sandbox=str(tmp_path))
        assert res_edit.startswith("Error:")

        res_patch = await apply_patch(
            [{"file_path": r"\\.\NUL", "old_string": "a", "new_string": "b"}],
            sandbox=str(tmp_path),
        )
        assert res_patch.startswith("Error:")


# ---------------------------------------------------------------------------
# 4. permissions: Windows delete patterns (quotes, aliases, forward slashes)
# ---------------------------------------------------------------------------


class TestPermissionsWindowsDelete:
    @pytest.mark.parametrize(
        "cmd",
        [
            r'del /s /q "C:\Users"',
            r"del /s /q 'C:\Users'",
            r'del /s /q "C:\"',
            r"del /s /q C:/Users",
            r'erase /s /q "C:\Users"',
            r"erase /s /q C:/Windows/System32",
            r'rd /s /q "C:\Windows"',
            r'rmdir /s /q "C:\Windows"',
            r"rmdir /s /q C:/Users/Alice",
            r'Remove-Item -Recurse "C:\Users"',
            r"Remove-Item -Recurse 'C:\Program Files'",
            r'Remove-Item -Recurse "C:\"',
            r'ri -Recurse "C:\Users"',
            r'ri -Path "C:/ProgramData/test" -Recurse -Force',
            r"rmdir -Recurse C:/Windows",
        ],
    )
    def test_destructive_windows_deletes_denied(self, cmd: str):
        verdict = PermissionPolicy().check("bash", {"command": cmd})
        assert not verdict.allowed, f"Expected denial for: {cmd}"

    @pytest.mark.parametrize(
        "cmd",
        [
            r'del /s /q "C:\work\project\dist"',
            r"rmdir /s /q ./build",
            "erase temp_output.log",
            r'ri -Recurse "D:\workspace\tmp"',
            "Remove-Item -Recurse ./dist",
        ],
    )
    def test_legitimate_workspace_deletes_allowed(self, cmd: str):
        verdict = PermissionPolicy().check("bash", {"command": cmd})
        assert verdict.allowed, f"Unexpected denial for: {cmd}"


# ---------------------------------------------------------------------------
# 5. frozen_exec: run_script exit code propagation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestFrozenExecRunScriptExitPropagation:
    async def test_run_script_nonzero_sysexit_sets_child_exitcode(self, tmp_path: Path):
        script = tmp_path / "fail_exit.py"
        script.write_text("import sys\nraise SystemExit(3)\n", encoding="utf-8")

        res = await run_python_inprocess(
            f"run_script(r'{script}')\nprint('after')",
            cwd=str(tmp_path),
        )
        assert res.startswith("Exit code: 3\n")
        assert "(exit: 3)" in res
        assert "after" in res
        assert "exitcode=3" in res
        assert not execution_succeeded(res)

    async def test_run_script_unhandled_exception_sets_child_exitcode(self, tmp_path: Path):
        script = tmp_path / "crash.py"
        script.write_text("raise RuntimeError('script boom')\n", encoding="utf-8")

        res = await run_python_inprocess(f"run_script(r'{script}')", cwd=str(tmp_path))
        assert res.startswith("Exit code: 1\n")
        assert "RuntimeError: script boom" in res
        assert "exitcode=1" in res
        assert not execution_succeeded(res)

    async def test_run_script_string_sysexit_sets_exitcode_1(self, tmp_path: Path):
        script = tmp_path / "str_exit.py"
        script.write_text("import sys\nsys.exit('fatal script error')\n", encoding="utf-8")

        res = await run_python_inprocess(f"run_script(r'{script}')", cwd=str(tmp_path))
        assert res.startswith("Exit code: 1\n")
        assert "exitcode=1" in res
        assert not execution_succeeded(res)

    async def test_run_script_zero_sysexit_stays_clean(self, tmp_path: Path):
        script = tmp_path / "ok_exit.py"
        script.write_text("import sys\nprint('done')\nsys.exit(0)\n", encoding="utf-8")

        res = await run_python_inprocess(f"run_script(r'{script}')", cwd=str(tmp_path))
        assert "done" in res
        assert "Exit code:" not in res
        assert execution_succeeded(res)

    async def test_nested_run_script_failure_propagates(self, tmp_path: Path):
        inner = tmp_path / "inner_fail.py"
        inner.write_text("raise ValueError('inner oops')\n", encoding="utf-8")
        outer = tmp_path / "outer.py"
        outer.write_text(
            "run_script(r'" + str(inner).replace("\\", "\\\\") + "')\nprint('outer continued')\n",
            encoding="utf-8",
        )

        res = await run_python_inprocess(f"run_script(r'{outer}')", cwd=str(tmp_path))
        assert res.startswith("Exit code: 1\n")
        assert "ValueError: inner oops" in res
        assert "outer continued" in res
        assert not execution_succeeded(res)


class TestPythonHighRiskPermissionPolicy:
    @pytest.mark.parametrize(
        "code",
        [
            "import shutil\nshutil.rmtree('/tmp/data')",
            "import os\nos.remove('../secret.txt')",
            "from pathlib import Path\nPath('/etc/passwd').unlink()",
        ],
    )
    @pytest.mark.asyncio
    async def test_high_risk_run_python_triggers_ask_verdict(self, code: str):
        from research_assistant.kernel.events import AgentEvent, EventKind

        policy = PermissionPolicy()
        verdict = policy.check("run_python", {"code": code})
        assert verdict.allowed is True
        assert verdict.ask is True
        hook_verdict = await policy.as_hook(
            AgentEvent(kind=EventKind.PRE_TOOL_USE, tool_name="run_python", payload={"arguments": {"code": code}})
        )
        assert hook_verdict is not None
        assert hook_verdict.ask is True

    @pytest.mark.parametrize(
        "code",
        [
            "import requests\nrequests.get('https://example.com')",
            "import urllib.request\nurllib.request.urlopen('https://example.com')",
            "import socket\nsocket.socket()",
        ],
    )
    def test_network_python_allowed_in_auto_mode(self, code: str):
        verdict = PermissionPolicy(mode="auto").check("run_python", {"code": code})
        assert verdict.allowed is True
        assert verdict.ask is False

    def test_workspace_inside_absolute_delete_allowed_in_auto_mode(self, tmp_path):
        target = tmp_path / "figures" / "tmp_chart.png"
        policy = PermissionPolicy(mode="auto", work_dir=tmp_path)
        for code in (
            f"import os\nos.remove({repr(str(target))})",
            f"from pathlib import Path\nPath({repr(str(target))}).unlink()",
            f"import shutil\nshutil.rmtree({repr(str(tmp_path / 'tmp_dir'))})",
        ):
            verdict = policy.check("run_python", {"code": code})
            assert verdict.allowed is True
            assert verdict.ask is False

    def test_run_python_sensitive_credential_read_is_hard_denied(self):
        verdict = PermissionPolicy().check("run_python", {"code": "open('.env').read()"})
        assert verdict.allowed is False

    def test_normal_scientific_python_does_not_trigger_ask(self):
        verdict = PermissionPolicy().check(
            "run_python",
            {"code": "import math\nprint(math.sqrt(16))\nwith open('result.txt', 'w') as f: f.write('ok')"},
        )
        assert verdict.allowed is True
        assert verdict.ask is False
