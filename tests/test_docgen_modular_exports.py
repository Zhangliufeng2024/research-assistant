"""Tests verifying the modular research_assistant.docgen package structure and exports."""

from __future__ import annotations

from pathlib import Path

import research_assistant.docgen as docgen

DOCGEN_DIR = Path(__file__).resolve().parent.parent / "research_assistant" / "docgen"


def test_docgen_submodules_under_line_limit() -> None:
    """All submodules in research_assistant/docgen/ must be < 1050 lines each."""
    py_files = sorted(DOCGEN_DIR.glob("*.py"))
    assert py_files, "Expected modular Python files in research_assistant/docgen/"
    for py_file in py_files:
        line_count = len(py_file.read_text(encoding="utf-8").splitlines())
        assert line_count < 1050, f"{py_file.name} has {line_count} lines (>= 1050)"


def test_docgen_legacy_exports_resolve() -> None:
    """All legacy public and helper imports resolve cleanly from research_assistant.docgen."""
    from research_assistant.docgen import (
        CrossReferenceManager,
        DocumentTemplate,
        PaperBuilder,
        Reference,
        _clean_bibtex_text,
        _format_apa_intext,
        _split_author_names,
        _split_math_and_text,
        get_template,
        latex_to_omml_element,
        list_templates,
        parse_bibtex,
    )

    assert PaperBuilder is not None
    assert Reference is not None
    assert DocumentTemplate is not None
    assert CrossReferenceManager is not None
    assert callable(get_template)
    assert callable(list_templates)
    assert callable(parse_bibtex)
    assert callable(latex_to_omml_element)
    assert callable(_clean_bibtex_text)
    assert callable(_split_author_names)
    assert callable(_split_math_and_text)
    assert callable(_format_apa_intext)


def test_docgen_does_not_export_latex_builders() -> None:
    """Ensure deprecated export_latex and removed LaTeX builders are not exported on docgen."""
    assert not hasattr(docgen, "export_latex")
    assert not hasattr(docgen, "LatexPaperBuilder")
    assert not hasattr(docgen, "LatexVenueConfig")
    assert not hasattr(docgen, "resolve_latex_venue")
    assert hasattr(docgen, "CSLFormatter")
    assert hasattr(docgen, "DocxDiffResult")
    assert hasattr(docgen, "diff_docx")
