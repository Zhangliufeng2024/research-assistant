"""Tests for research_assistant.gates.tex_gate and docgen.export_latex."""

from __future__ import annotations

from research_assistant.docgen import export_latex
from research_assistant.gates import TexGate

BIB = """@article{known,
  author = {Doe, Jane},
  title = {A Known Paper},
  journal = {Journal of Tests},
  year = {2024},
}

@article{unused,
  author = {Roe, Richard},
  title = {Never Cited},
  journal = {Journal of Tests},
  year = {2023},
}
"""


def _write(tmp_path, tex_body: str, bib: str = BIB) -> tuple:
    tex = tmp_path / "paper.tex"
    tex.write_text(tex_body, encoding="utf-8")
    bib_path = tmp_path / "references.bib"
    bib_path.write_text(bib, encoding="utf-8")
    return tex, bib_path


class TestTexGateCitations:
    async def test_undefined_citation_fails(self, tmp_path):
        tex, _ = _write(
            tmp_path,
            "\\documentclass{article}\n\\begin{document}\n"
            "Known \\cite{known} and broken \\citep{missing}.\n"
            "\\end{document}\n",
        )
        result = await TexGate(tex).run({})
        assert not result.passed
        assert any("missing" in f for f in result.failures)
        assert result.details["undefined_cite_keys"] == ["missing"]
        assert "known" in result.details["cite_keys"]

    async def test_all_keys_defined_passes(self, tmp_path):
        tex, _ = _write(
            tmp_path,
            "\\documentclass{article}\n\\begin{document}\n"
            "Known \\cite{known} and \\citet{known}.\n"
            "\\end{document}\n",
        )
        result = await TexGate(tex).run({})
        assert result.passed, result.failures

    async def test_uncited_bib_entry_is_warning_only(self, tmp_path):
        tex, _ = _write(
            tmp_path,
            "\\documentclass{article}\n\\begin{document}\nCite \\cite{known}.\n"
            "\\end{document}\n",
        )
        result = await TexGate(tex).run({})
        assert result.passed
        assert result.details["unused_cite_keys"] == ["unused"]
        assert any("unused" in w for w in result.details["warnings"])

    async def test_commented_out_citation_is_ignored(self, tmp_path):
        tex, _ = _write(
            tmp_path,
            "\\documentclass{article}\n\\begin{document}\n"
            "Cite \\cite{known}.\n% \\cite{ghost}\n\\end{document}\n",
        )
        result = await TexGate(tex).run({})
        assert result.passed, result.failures


class TestTexGateFiguresAndEnvironments:
    async def test_missing_graphic_fails(self, tmp_path):
        tex, _ = _write(
            tmp_path,
            "\\documentclass{article}\n\\begin{document}\n"
            "Cite \\cite{known}.\n"
            "\\includegraphics[width=0.8\\linewidth]{nope.png}\n"
            "\\end{document}\n",
        )
        result = await TexGate(tex).run({})
        assert not result.passed
        assert any("nope.png" in f for f in result.failures)
        assert result.details["figures_missing"] == ["nope.png"]

    async def test_existing_graphic_without_extension_passes(self, tmp_path):
        (tmp_path / "figures").mkdir()
        (tmp_path / "figures" / "plot.png").write_bytes(b"png")
        tex, _ = _write(
            tmp_path,
            "\\documentclass{article}\n\\begin{document}\n"
            "Cite \\cite{known}.\n\\includegraphics{figures/plot}\n"
            "\\end{document}\n",
        )
        result = await TexGate(tex).run({})
        assert result.passed, result.failures

    async def test_unbalanced_environment_is_warning(self, tmp_path):
        tex, _ = _write(
            tmp_path,
            "\\documentclass{article}\n\\begin{document}\n"
            "Cite \\cite{known}.\n\\begin{figure}\nno end\n\\end{document}\n",
        )
        result = await TexGate(tex).run({})
        assert result.passed
        assert result.details["environment_mismatches"]["figure"] == {"begin": 1, "end": 0}
        assert any("unbalanced" in w for w in result.details["warnings"])


class TestExportLatex:
    def test_writes_tex_and_bib_with_escaped_text(self, tmp_path):
        bib = tmp_path / "sources" / "refs.bib"
        bib.parent.mkdir(parents=True)
        bib.write_text(BIB, encoding="utf-8")

        out_tex = tmp_path / "export" / "paper.tex"
        written = export_latex(
            {
                "Introduction": "We report a 50% gain and costs of $5 & 3_runs.",
                "Methods": "Cite this \\cite{known}.",
            },
            title="A Title With 100% Value",
            authors=["Alice", "Bob"],
            abstract="An abstract with 20% improvement.",
            bib_path=str(bib),
            out_tex=out_tex,
        )

        assert written == out_tex
        assert out_tex.exists()
        out_bib = out_tex.parent / "references.bib"
        assert out_bib.exists()
        assert "known" in out_bib.read_text(encoding="utf-8")

        tex = out_tex.read_text(encoding="utf-8")
        assert "\\documentclass[11pt]{article}" in tex
        assert "\\usepackage{graphicx}" in tex
        assert "\\usepackage{booktabs}" in tex
        assert "\\usepackage{natbib}" in tex
        assert "\\title{A Title With 100\\% Value}" in tex
        assert "\\section{Introduction}" in tex
        assert "\\section{Methods}" in tex
        assert "50\\% gain" in tex
        assert "\\$5 \\& 3\\_runs" in tex
        assert "\\cite{known}" in tex
        assert "\\bibliography{references}" in tex
        assert "\\bibliographystyle{plainnat}" in tex
        assert tex.rstrip().endswith("\\end{document}")

    def test_custom_bib_target_and_section_order(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(BIB, encoding="utf-8")
        out_bib = tmp_path / "out" / "mybib.bib"
        out_tex = tmp_path / "out" / "paper.tex"

        export_latex(
            {"Results": "First in output.", "Discussion": "Second in output."},
            title="T",
            authors=None,
            abstract="",
            bib_path=str(bib),
            out_tex=out_tex,
            out_bib=out_bib,
        )

        tex = out_tex.read_text(encoding="utf-8")
        assert out_bib.exists()
        assert tex.index("\\section{Results}") < tex.index("\\section{Discussion}")
        assert "\\bibliography{mybib}" in tex
        assert "\\begin{abstract}" not in tex


class TestExportLatexThenGate:
    async def test_round_trip_export_passes_gate(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(BIB, encoding="utf-8")
        out_tex = tmp_path / "build" / "paper.tex"
        export_latex(
            {"Introduction": "Cite \\cite{known} and \\cite{unused}."},
            title="Round Trip",
            authors=["A"],
            abstract="Done.",
            bib_path=str(bib),
            out_tex=out_tex,
        )
        result = await TexGate(out_tex).run({})
        assert result.passed, result.failures
        assert result.details["unused_cite_keys"] == []
