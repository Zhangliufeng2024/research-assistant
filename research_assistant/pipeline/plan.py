"""Plan data models, filename sanitization, and planner JSON parsing."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field


def _sanitize_filename(name: str, default: str = "unnamed") -> str:
    """Sanitize an LLM-generated filename to prevent path traversal.

    Strips directory separators and leading/trailing dots/spaces, rejects
    ``""``, ``"."``, ``".."``, and any ``..`` path component, keeping only a
    single safe basename. Falls back to *default* if nothing remains.
    """
    normalized = str(name or "").replace("\\", "/").strip()
    parts = [p for p in normalized.split("/") if p]
    if not parts:
        return default
    basename = parts[-1].strip(". ")
    if not basename or basename in {".", ".."}:
        return default
    basename = re.sub(r"[^\w.\-]", "_", basename)
    basename = re.sub(r"\.{2,}", ".", basename)
    basename = basename.strip(". ")
    if not basename or basename in {".", ".."} or ".." in basename:
        return default
    return basename


@dataclass
class SectionPlan:
    name: str
    title: str
    description: str
    estimated_words: int = 500
    search_queries: list[str] = field(default_factory=list)


@dataclass
class FigurePlan:
    name: str
    description: str
    type: str = "schematic"
    filename: str = ""


@dataclass
class OrchestrationPlan:
    paper_title: str = ""
    paper_type: str = "research_paper"
    venue: str = ""
    sections: list[SectionPlan] = field(default_factory=list)
    figures: list[FigurePlan] = field(default_factory=list)
    total_estimated_words: int = 0
    citation_target: int = 30


def _extract_json_object(text: str) -> str:
    start = text.find("{")
    if start == -1:
        return ""
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if escape:
            escape = False
            continue
        if ch == "\\" and in_string:
            escape = True
            continue
        if ch == '"' and not escape:
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return text[start:]


def _parse_plan(text: str) -> OrchestrationPlan:
    json_str = _extract_json_object(text)
    if not json_str:
        raise ValueError(f"Could not find JSON in planner output:\n{text[:500]}")

    try:
        data = json.loads(json_str)
    except json.JSONDecodeError as e:
        raise ValueError(f"Invalid JSON from planner: {e}\nRaw: {json_str[:500]}") from e

    plan = OrchestrationPlan(
        paper_title=data.get("paper_title", ""),
        paper_type=data.get("paper_type", "research_paper"),
        venue=data.get("venue", ""),
        total_estimated_words=data.get("total_estimated_words", 5000),
        citation_target=data.get("citation_target", 30),
    )

    for s in data.get("sections", []):
        plan.sections.append(SectionPlan(
            name=s.get("name", "unknown"),
            title=s.get("title", ""),
            description=s.get("description", ""),
            estimated_words=s.get("estimated_words", 500),
            search_queries=s.get("search_queries", []),
        ))

    for f in data.get("figures", []):
        plan.figures.append(FigurePlan(
            name=f.get("name", ""),
            description=f.get("description", ""),
            type=f.get("type", "schematic"),
            filename=f.get("filename", ""),
        ))

    return plan
