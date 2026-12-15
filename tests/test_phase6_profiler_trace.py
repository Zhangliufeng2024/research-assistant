"""Phase 6 tests: dataset profiler."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from research_assistant.runtime.analysis import (
    format_dataset_profile_markdown,
    profile_dataset,
)


class TestDatasetProfiler:
    def test_profile_csv_numeric_missing_bool_and_string(self, tmp_path: Path) -> None:
        csv_path = tmp_path / "sample.csv"
        csv_path.write_text(
            "id,score,flag,label\n"
            "1,10.0,true,alpha\n"
            "2,,false,beta\n"
            "3,20.0,true,\n"
            "4,30.0,false,delta\n",
            encoding="utf-8",
        )

        profile = profile_dataset(csv_path)
        assert profile["path"] == str(csv_path)
        assert profile["format"] == "csv"
        assert profile["row_count"] == 4
        assert profile["column_count"] == 4

        by_name = {col["name"]: col for col in profile["columns"]}
        assert by_name["id"]["missing_count"] == 0
        assert by_name["id"]["missing_pct"] == 0.0
        assert by_name["id"]["min"] == 1.0
        assert by_name["id"]["max"] == 4.0
        assert by_name["id"]["mean"] == pytest.approx(2.5)

        assert by_name["score"]["missing_count"] == 1
        assert by_name["score"]["missing_pct"] == 25.0
        assert by_name["score"]["min"] == 10.0
        assert by_name["score"]["max"] == 30.0
        assert by_name["score"]["mean"] == pytest.approx(20.0)
        assert by_name["score"]["std"] == pytest.approx(10.0)

        assert "min" not in by_name["flag"]
        assert "mean" not in by_name["flag"]
        assert by_name["label"]["missing_count"] == 1
        assert "min" not in by_name["label"]
        assert "std" not in by_name["label"]

        md = format_dataset_profile_markdown(profile)
        assert "## Dataset Profile:" in md
        assert "`csv`" in md
        assert "| score |" in md
        assert "1 (25.00%)" in md
        assert "| label |" in md

    def test_profile_tsv_and_xlsx(self, tmp_path: Path) -> None:
        tsv_path = tmp_path / "data.tsv"
        tsv_path.write_text("x\tname\n5.0\tone\n", encoding="utf-8")
        tsv_prof = profile_dataset(tsv_path)
        assert tsv_prof["format"] == "tsv"
        assert tsv_prof["row_count"] == 1
        col_x = tsv_prof["columns"][0]
        assert col_x["min"] == 5.0
        assert col_x["max"] == 5.0
        assert col_x["mean"] == 5.0
        assert col_x["std"] == 0.0

        xlsx_path = tmp_path / "sheet.xlsx"
        pd.DataFrame({"a": [2, 4, 6], "b": ["u", "v", "w"]}).to_excel(
            xlsx_path, index=False,
        )
        xlsx_prof = profile_dataset(xlsx_path)
        assert xlsx_prof["format"] == "xlsx"
        assert xlsx_prof["row_count"] == 3
        assert xlsx_prof["column_count"] == 2
        assert xlsx_prof["columns"][0]["mean"] == pytest.approx(4.0)

    def test_profile_xls_and_parquet_dispatch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        xls_path = tmp_path / "legacy.xls"
        xls_path.write_bytes(b"stub")
        parquet_path = tmp_path / "table.parquet"
        parquet_path.write_bytes(b"stub")

        sample_df = pd.DataFrame({"val": [1.0, 3.0], "empty_num": [float("nan"), float("nan")]})
        monkeypatch.setattr(pd, "read_excel", lambda p: sample_df)
        monkeypatch.setattr(pd, "read_parquet", lambda p: sample_df)

        xls_prof = profile_dataset(xls_path)
        assert xls_prof["format"] == "xls"
        assert xls_prof["columns"][0]["mean"] == pytest.approx(2.0)
        assert "min" not in xls_prof["columns"][1]

        pq_prof = profile_dataset(parquet_path)
        assert pq_prof["format"] == "parquet"
        assert pq_prof["row_count"] == 2

    def test_profile_errors_and_empty_dataframe(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            profile_dataset(tmp_path / "missing.csv")

        bad_path = tmp_path / "notes.json"
        bad_path.write_text("{}", encoding="utf-8")
        with pytest.raises(ValueError, match="Unsupported dataset format"):
            profile_dataset(bad_path)

        empty_csv = tmp_path / "empty.csv"
        empty_csv.write_text("col_a,col_b\n", encoding="utf-8")
        empty_prof = profile_dataset(empty_csv)
        assert empty_prof["row_count"] == 0
        assert empty_prof["columns"][0]["missing_pct"] == 0.0

        md = format_dataset_profile_markdown({
            "path": "x.csv",
            "format": "csv",
            "row_count": 0,
            "column_count": 0,
            "columns": [],
        })
        assert "_No columns found._" in md

        pipe_md = format_dataset_profile_markdown({
            "path": "p.csv",
            "format": "csv",
            "row_count": 1,
            "column_count": 1,
            "columns": [{"name": "a|b", "dtype": "int64", "missing_count": 0, "missing_pct": 0.0}],
        })
        assert "a\\|b" in pipe_md

