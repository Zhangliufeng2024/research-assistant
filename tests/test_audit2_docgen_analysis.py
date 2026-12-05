"""Regression tests for audit-2 fixes across analysis_capture, analysis, docgen, and sources."""

from __future__ import annotations

import math
import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from docx.oxml.ns import qn

import research_assistant.context.sources as sources_module
from research_assistant.context import SourceStore
from research_assistant.context.sources import query_terms
from research_assistant.docgen import PaperBuilder, _split_math_and_text
from research_assistant.runtime import PlatformStore
from research_assistant.runtime.analysis import MAX_PROFILE_ROWS, profile_dataset
from research_assistant.tools.analysis_capture import (
    persist_analysis_script,
    record_analysis_run,
)
from research_assistant.tools.registry import ToolRegistry


def _omml_texts(el) -> str:
    return "".join(t.text or "" for t in el.iter(qn("m:t")))


class TestAnalysisCaptureCompletion:
    def test_record_analysis_run_marks_run_complete(self, tmp_path: Path) -> None:
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        project = store.ensure_project(tmp_path)
        code = "print('ok')\n"
        script = persist_analysis_script(code, tmp_path)

        record = record_analysis_run(
            store=store,
            project_id=project["id"],
            script_path=script,
            code=code,
            succeeded=True,
            outputs={"table": "results.csv"},
        )

        assert record is not None
        assert record["status"] == "complete"
        assert record["exit_code"] == 0
        assert record["outputs"] == {"table": "results.csv"}

        runs = store.list_analysis_runs(project["id"])
        assert len(runs) == 1
        assert runs[0]["status"] == "complete"
        assert runs[0]["exit_code"] == 0

    @pytest.mark.asyncio
    async def test_registry_run_python_finishes_captured_run(self, tmp_path: Path) -> None:
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        project = store.ensure_project(tmp_path)
        registry = ToolRegistry(
            work_dir=str(tmp_path),
            artifact_store=store,
            analysis_project_id=project["id"],
        )

        result = await registry.execute(
            "run_python", {"code": "print(99)", "cwd": str(tmp_path)},
        )

        assert "99" in result
        runs = store.list_analysis_runs(project["id"])
        assert len(runs) == 1
        assert runs[0]["status"] == "complete"
        assert runs[0]["exit_code"] == 0

    def test_store_without_finish_analysis_run_falls_back_to_created_run(
        self, tmp_path: Path,
    ) -> None:
        class CreateOnlyStore:
            def create_analysis_run(self, **kwargs):
                return {"id": "run-1", "status": "running", **kwargs}

        script = persist_analysis_script("print(1)\n", tmp_path)
        record = record_analysis_run(
            store=CreateOnlyStore(),
            project_id="proj-1",
            script_path=script,
            code="print(1)\n",
            succeeded=True,
        )
        assert record is not None
        assert record["id"] == "run-1"


class TestProfileDatasetHardening:
    def test_oversized_file_raises_value_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        csv_path = tmp_path / "huge.csv"
        csv_path.write_text("a,b\n1,2\n", encoding="utf-8")

        real_stat = Path.stat

        def fake_stat(self: Path, *args, **kwargs):
            st = real_stat(self, *args, **kwargs)
            if self == csv_path:
                vals = list(st)
                vals[6] = 50 * 1024 * 1024 + 1
                return os.stat_result(vals)
            return st

        monkeypatch.setattr(Path, "stat", fake_stat)
        with pytest.raises(ValueError, match="50 MB"):
            profile_dataset(csv_path)

    def test_row_cap_truncates_and_sets_flag(self, tmp_path: Path) -> None:
        csv_path = tmp_path / "many.csv"
        lines = ["v\n"] + ["1\n"] * (MAX_PROFILE_ROWS + 5)
        csv_path.write_text("".join(lines), encoding="utf-8")

        profile = profile_dataset(csv_path)
        assert profile["row_count"] == MAX_PROFILE_ROWS
        assert profile["truncated"] is True

        small_csv = tmp_path / "small.csv"
        small_csv.write_text("v\n1\n2\n", encoding="utf-8")
        small_profile = profile_dataset(small_csv)
        assert small_profile["row_count"] == 2
        assert small_profile["truncated"] is False

    def test_empty_csv_returns_empty_profile(self, tmp_path: Path) -> None:
        empty_csv = tmp_path / "zero_bytes.csv"
        empty_csv.write_bytes(b"")

        profile = profile_dataset(empty_csv)
        assert profile["row_count"] == 0
        assert profile["column_count"] == 0
        assert profile["columns"] == []
        assert profile["truncated"] is False

    def test_gb18030_and_latin1_fallback(self, tmp_path: Path) -> None:
        gb_csv = tmp_path / "gbk.csv"
        gb_csv.write_bytes("指标,数值\n温度,25.5\n".encode("gb18030"))
        gb_prof = profile_dataset(gb_csv)
        assert gb_prof["row_count"] == 1
        assert gb_prof["columns"][0]["name"] == "指标"
        assert gb_prof["columns"][1]["mean"] == pytest.approx(25.5)

        latin_tsv = tmp_path / "latin.tsv"
        latin_tsv.write_bytes("city\tscore\nZurich\t10\nM\xfcnchen\t20\n".encode("latin-1"))
        latin_prof = profile_dataset(latin_tsv)
        assert latin_prof["row_count"] == 2
        assert latin_prof["columns"][1]["mean"] == pytest.approx(15.0)

    def test_duplicate_column_names_do_not_crash(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        pq_path = tmp_path / "dups.parquet"
        pq_path.write_bytes(b"stub")
        dup_df = pd.DataFrame([[1.0, 10.0], [3.0, 30.0]], columns=["dup", "dup"])
        monkeypatch.setattr(pd, "read_parquet", lambda p: dup_df)

        prof = profile_dataset(pq_path)
        assert prof["column_count"] == 2
        assert prof["columns"][0]["name"] == "dup"
        assert prof["columns"][0]["mean"] == pytest.approx(2.0)
        assert prof["columns"][1]["name"] == "dup"
        assert prof["columns"][1]["mean"] == pytest.approx(20.0)

    def test_excludes_bool_complex_and_filters_inf(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        pq_path = tmp_path / "mixed.parquet"
        pq_path.write_bytes(b"stub")
        df = pd.DataFrame({
            "flag": [True, False, True],
            "cplx": [1 + 2j, 3 + 4j, 5 + 6j],
            "one_finite_plus_inf": [5.0, np.inf, -np.inf],
            "two_finite_plus_inf": [1.0, 3.0, np.inf],
            "only_inf": [np.inf, -np.inf, np.nan],
        })
        monkeypatch.setattr(pd, "read_parquet", lambda p: df)

        prof = profile_dataset(pq_path)
        by_name = {c["name"]: c for c in prof["columns"]}

        assert "min" not in by_name["flag"]
        assert "min" not in by_name["cplx"]

        one_fin = by_name["one_finite_plus_inf"]
        assert one_fin["min"] == 5.0
        assert one_fin["max"] == 5.0
        assert one_fin["mean"] == 5.0
        assert one_fin["std"] == 0.0

        two_fin = by_name["two_finite_plus_inf"]
        assert two_fin["min"] == 1.0
        assert two_fin["max"] == 3.0
        assert two_fin["mean"] == pytest.approx(2.0)
        assert two_fin["std"] == pytest.approx(math.sqrt(2.0))

        assert "min" not in by_name["only_inf"]
        assert "std" not in by_name["only_inf"]


class TestDocgenMathCurrencyAndMarkdown:
    def test_valid_math_with_leading_number_and_parens(self) -> None:
        assert _split_math_and_text("$2 (x + 1)$") == [("inline_math", "2 (x + 1)")]
        assert _split_math_and_text("$3.5 (a + b)$") == [("inline_math", "3.5 (a + b)")]

        paper = PaperBuilder("Math Parens")
        p = paper.add_paragraph("Compute $2 (x + 1)$ and $3.5 (a + b)$.")
        omaths = p._element.findall(qn("m:oMath"))
        assert len(omaths) == 2
        assert _omml_texts(omaths[0]) == "2 (x + 1)"
        assert _omml_texts(omaths[1]) == "3.5 (a + b)"

    def test_currency_does_not_bridge_into_adjacent_math(self) -> None:
        assert _split_math_and_text("$50($x$)") == [
            ("text", "$50("),
            ("inline_math", "x"),
            ("text", ")"),
        ]
        assert _split_math_and_text("$50–$x$") == [
            ("text", "$50–"),
            ("inline_math", "x"),
        ]
        assert _split_math_and_text("$50-$x$") == [
            ("text", "$50-"),
            ("inline_math", "x"),
        ]
        assert _split_math_and_text("$50/$x$") == [
            ("text", "$50/"),
            ("inline_math", "x"),
        ]
        assert _split_math_and_text("$50,$x$") == [
            ("text", "$50,"),
            ("inline_math", "x"),
        ]

        paper = PaperBuilder("Currency Bridge")
        p = paper.add_paragraph("Paid $50($x$) and $50–$y$ while spending $100 USD$.")
        omaths = p._element.findall(qn("m:oMath"))
        assert len(omaths) == 2
        assert _omml_texts(omaths[0]) == "x"
        assert _omml_texts(omaths[1]) == "y"
        assert "$50(" in p.text
        assert "$50–" in p.text
        assert "$100 USD$" in p.text

    def test_markdown_bold_and_italic_wrapping_inline_math(self) -> None:
        paper = PaperBuilder("Markdown Math")
        p = paper.add_paragraph(
            "Fit: **$R^2 = 0.95$**, significance *$p < 0.05$*, triple ***$x = 1$***, "
            "and **bold text $a + b$ tail**.",
        )

        omaths = p._element.findall(qn("m:oMath"))
        assert len(omaths) == 4
        assert "*" not in p.text
        assert any(r.bold and "bold text " in r.text for r in p.runs)
        assert any(r.bold and " tail" in r.text for r in p.runs)

    def test_literal_multiplication_asterisks_preserved(self) -> None:
        paper = PaperBuilder("Infix Asterisk")
        p = paper.add_paragraph("Compute 2 * 3 = 6 and 4 * 5 = 20.")
        assert p.text == "Compute 2 * 3 = 6 and 4 * 5 = 20."
        assert not any(r.italic for r in p.runs)


class TestSourcesKeywordAndMixedTerms:
    def test_keyword_mode_skips_query_vectors_and_vector_scan(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        doc = tmp_path / "paper.txt"
        doc.write_text("perovskite solar cell efficiency", encoding="utf-8")
        store = SourceStore(tmp_path / "sources.sqlite3")
        store.ingest_file(doc)

        def fail_query_vectors(_query: str):
            raise AssertionError("_query_vectors must not be called in keyword mode")

        monkeypatch.setattr(sources_module, "_query_vectors", fail_query_vectors)

        real_connect = store._connect

        class GuardedConn:
            def __init__(self, inner):
                self._inner = inner
                self._conn = None

            def __enter__(self):
                self._conn = self._inner.__enter__()
                return self

            def __exit__(self, *args):
                return self._inner.__exit__(*args)

            def execute(self, sql: str, params=()):
                if "embedding_json" in sql:
                    raise AssertionError("vector scan SQL must not run in keyword mode")
                assert self._conn is not None
                return self._conn.execute(sql, params)

        monkeypatch.setattr(store, "_connect", lambda: GuardedConn(real_connect()))

        hits = store.search("perovskite efficiency", mode="keyword")
        assert hits
        assert hits[0]["mode"] == "keyword"
        assert hits[0]["anchor"]["file"] == "paper.txt"

    def test_query_terms_extracts_both_cjk_bigrams_and_ascii_tokens(self) -> None:
        terms_arch = query_terms("基于Transformer的架构")
        assert "Transformer" in terms_arch
        assert "基于" in terms_arch
        assert "架构" in terms_arch

        terms_gpt = query_terms("GPT4模型")
        assert "GPT4" in terms_gpt
        assert "模型" in terms_gpt

    def test_mixed_cjk_ascii_keyword_search_recalls_ascii_term(self, tmp_path: Path) -> None:
        doc = tmp_path / "arch.txt"
        doc.write_text("We propose a novel Transformer backbone for forecasting.", encoding="utf-8")
        store = SourceStore(tmp_path / "sources.sqlite3")
        store.ingest_file(doc)

        hits = store.search("基于Transformer的架构", mode="keyword")
        assert hits
        assert hits[0]["anchor"]["file"] == "arch.txt"
