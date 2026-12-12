"""Document generation helpers for creating Word (.docx) documents.

Provides PaperBuilder — a high-level API for constructing scientific papers
with professional formatting, figure embedding, tables, numbered references,
cross-referencing, and venue-specific templates.
"""

from .bibtex import (
    Reference,
    _apa_author_list,
    _clean_bibtex_text,
    _combine_accent,
    _format_apa_intext,
    _gbt_author_list,
    _initials,
    _is_single_last_first,
    _looks_like_given_name,
    _normalize_page_range,
    _parse_author_name,
    _parse_fields,
    _reference_style_for,
    _scan_bare_value,
    _scan_braced_value,
    _scan_quoted_value,
    _split_author_names,
    parse_bibtex,
)
from .builder import (
    PaperBuilder,
    _apply_three_line_borders,
    _is_cjk,
    _set_east_asia_font,
    _strip_caption_prefix,
)
from .csl import CSLFormatter, compress_numeric_ranges, sort_references
from .docx_diff import DocxDiffResult, diff_docx
from .latex_builder import LatexPaperBuilder, LatexVenueConfig, resolve_latex_venue
from .omml import (
    _append_omml_children,
    _apply_style_to_nodes,
    _build_script_element,
    _coalesce_omml_runs,
    _find_closing_delim,
    _has_unmatched_open_paren,
    _is_currency_span,
    _is_infix_space_delim,
    _LatexOmmlParser,
    _make_m_run,
    _make_omath_para,
    _run_style,
    _split_math_and_text,
    latex_to_omml_element,
)
from .templates import (
    TEMPLATES,
    CrossReferenceManager,
    DocumentTemplate,
    _RefEntry,
    get_template,
    list_templates,
)

__all__ = [
    "CSLFormatter",
    "CrossReferenceManager",
    "DocumentTemplate",
    "DocxDiffResult",
    "LatexPaperBuilder",
    "LatexVenueConfig",
    "PaperBuilder",
    "Reference",
    "TEMPLATES",
    "compress_numeric_ranges",
    "diff_docx",
    "get_template",
    "latex_to_omml_element",
    "list_templates",
    "parse_bibtex",
    "resolve_latex_venue",
    "sort_references",
]
