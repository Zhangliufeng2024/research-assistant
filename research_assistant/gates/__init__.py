"""Quality gates for research documents."""

from .base import Gate, GateReport, GateResult, render_gate_report_md
from .citation_gate import CitationGate
from .claim_grounding_gate import ClaimGroundingGate
from .doc_gate import DocGate
from .figure_gate import FigureGate
from .tex_gate import TexGate

__all__ = [
    "Gate",
    "GateReport",
    "GateResult",
    "render_gate_report_md",
    "CitationGate",
    "ClaimGroundingGate",
    "DocGate",
    "FigureGate",
    "TexGate",
]
