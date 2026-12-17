"""Central prompt blocks, skill discovery, and role-prompt composition.

Provides shared scientific rigor and tool-routing XML blocks, pure-stdlib
YAML frontmatter parsing for ``.claude/skills/**/SKILL.md``, and a single
composer for subagent/role/chat/task system prompts.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .profiles import WorkspaceProfile


@dataclass(frozen=True)
class SkillEntry:
    """Metadata for a discovered skill under ``.claude/skills``."""

    name: str
    description: str
    rel_path: str


RESEARCH_RIGOR_BLOCK: str = """<research_rigor>
Scientific & Epistemic Rigor:
1. 4-tier epistemic labeling (tag claims explicitly when precision matters):
   - [已验证实证]: directly observed in local data, workspace files, or executed script outputs.
   - [文献转述]: grounded in a verified source or DOI (preserve exact scope & conditions).
   - [模型推断]: analytical inference derived from evidence (state the reasoning).
   - [待验证假设]: unverified hypothesis — NEVER present as established fact.
2. Conflict-preserving synthesis: never smooth over disagreements across studies; state conflicting findings and explain methodological, sample, or scope differences.
3. Quantitative sanity checks: verify n, units, denominators, and missingness; report effect sizes + uncertainty (CI/SD/SE) alongside p-values; reconcile table and prose numbers via script before reporting; never extrapolate beyond data.
4. Zero-fabrication red line: never invent metrics, DOIs, or citations; disclose uncertainty and gaps openly.
</research_rigor>"""


_TOOL_DECISION_TREE_CORE_ITEMS: tuple[str, ...] = (
    "Inspect-first: use built-in `glob_files`, `grep_search`, `read_file`, and `read_document` to inspect workspace files, schemas, column headers, and relevant SKILL.md docs before analyzing or editing. NEVER run POSIX commands (`ls`/`head`/`tail`/`pwd`/`cat`) via `bash` on Windows.",
    "Literature-first routing: for literature search or research survey tasks, call built-in `academic_search` on the first turn rather than probing the environment, reading `.env`, or testing third-party gateways.",
    "Clarify vs. execute: ask concise, targeted questions ONLY when objective, scope, or data is genuinely ambiguous; otherwise state a brief 2-3 step plan and execute end-to-end.",
)

_TOOL_DECISION_TREE_TAIL_ITEMS: tuple[str, ...] = (
    "Security & failure circuit-breaker: NEVER attempt to read `.env` files. Diagnose root causes on errors and switch to documented fallbacks without hiding failures; if the same tool fails twice consecutively with a similar error, switch strategy immediately or report the blocker to the user instead of retrying in a loop.",
    "Pre-delivery <verification>: verify output files exist and are non-empty, table/prose numbers match script outputs, charts have no overlapping labels, and citations pass verify_citations.",
)


def render_tool_decision_tree_block() -> str:
    """Render ``<tool_decision_tree>`` with core tool routing and verification rules."""
    items = [*_TOOL_DECISION_TREE_CORE_ITEMS, *_TOOL_DECISION_TREE_TAIL_ITEMS]

    lines = ["<tool_decision_tree>", "Tool Routing & Execution Discipline:"]
    for idx, item in enumerate(items, start=1):
        lines.append(f"{idx}. {item}")
    lines.append("</tool_decision_tree>")
    return "\n".join(lines)


TOOL_DECISION_TREE_BLOCK: str = render_tool_decision_tree_block()


def _detect_runtime_os(platform: str | None = None) -> str:
    """Return a concise OS label for runtime environment prompt injection."""
    plat = (platform if platform is not None else sys.platform).lower()
    if plat.startswith("win") or plat in {"msys", "cygwin"}:
        return "Windows (cmd.exe)"
    if plat == "darwin":
        return "macOS"
    return "Linux"


def render_runtime_environment_block(platform: str | None = None) -> str:
    """Render ``<runtime_environment>`` with current OS and core tool-routing guardrails."""
    os_label = _detect_runtime_os(platform)
    return "\n".join([
        "<runtime_environment>",
        f"- Operating System: {os_label}",
        "- 文件浏览与读取约束：文件列目录、搜索与读取一律使用内置 `glob_files` / `grep_search` / `read_file` / `read_document`，严禁在 Windows 下用 `bash` 跑 `ls`/`head`/`tail`/`pwd`/`cat`。",
        "- 文献检索首轮约束：文献检索与调研任务首轮必须优先调用内置 `academic_search`（而非先查环境、读 `.env` 或探测第三方网关）。",
        "- 安全与止损约束：严禁尝试读取 `.env` 文件内容；同一工具调用若连续 2 次同类报错，必须立即切换策略或向用户报告阻塞点，禁止空转重试。",
        "</runtime_environment>",
    ])


_BLOCK_SCALAR_RE = re.compile(r"^([>|])([+-]?[0-9]*|[0-9]*[+-]?)\s*(?:#.*)?$")
_KEY_VAL_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$")


def _first_non_heading_line(lines: list[str]) -> str:
    """Return the first non-empty, non-heading, non-delimiter line."""
    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped == "---" or stripped.startswith("#"):
            continue
        return stripped
    return ""


def _unquote_scalar(val: str) -> str:
    """Strip matching outer quotes from a single-line YAML scalar."""
    s = val.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        inner = s[1:-1]
        if s[0] == '"':
            inner = inner.replace('\\"', '"').replace("\\n", " ")
        else:
            inner = inner.replace("''", "'")
        return inner.strip()
    return s


def _dedent_block(block_lines: list[str], folded: bool) -> str:
    """Dedent a YAML block scalar and join lines according to ``>`` vs ``|``."""
    indents = [len(ln) - len(ln.lstrip(" \t")) for ln in block_lines if ln.strip()]
    if not indents:
        return ""
    min_indent = min(indents)
    cleaned = [ln[min_indent:].rstrip() if ln.strip() else "" for ln in block_lines]
    while cleaned and not cleaned[0]:
        cleaned.pop(0)
    while cleaned and not cleaned[-1]:
        cleaned.pop()
    if not cleaned:
        return ""
    if not folded:
        return "\n".join(cleaned)
    paragraphs: list[str] = []
    current: list[str] = []
    for ln in cleaned:
        if not ln:
            if current:
                paragraphs.append(" ".join(current))
                current = []
        else:
            current.append(ln.strip())
    if current:
        paragraphs.append(" ".join(current))
    return "\n\n".join(paragraphs)


def parse_skill_frontmatter(text: str, fallback_name: str = "") -> tuple[str, str]:
    """Parse leading YAML frontmatter from a ``SKILL.md`` document.

    Pure-stdlib parser supporting single-line values, quoted strings, and
    multi-line YAML block scalars (``>``, ``|``, ``>-``, ``|-``). Never raises;
    falls back to ``(fallback_name, first_non_heading_non_empty_line)`` when
    frontmatter is missing or malformed.
    """
    try:
        normalized = (text or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
        lines = normalized.split("\n")

        start_idx = 0
        while start_idx < len(lines) and not lines[start_idx].strip():
            start_idx += 1

        if start_idx >= len(lines) or lines[start_idx].strip() != "---":
            return fallback_name, _first_non_heading_line(lines)

        end_idx = -1
        for i in range(start_idx + 1, len(lines)):
            if lines[i].strip() == "---":
                end_idx = i
                break

        if end_idx == -1:
            return fallback_name, _first_non_heading_line(lines)

        fm_lines = lines[start_idx + 1 : end_idx]
        body_lines = lines[end_idx + 1 :]

        parsed: dict[str, str] = {}
        i = 0
        while i < len(fm_lines):
            raw_line = fm_lines[i]
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                i += 1
                continue
            if raw_line[0] in (" ", "\t"):
                i += 1
                continue
            m = _KEY_VAL_RE.match(raw_line)
            if not m:
                i += 1
                continue
            key = m.group(1).strip()
            raw_val = m.group(2).strip()
            block_m = _BLOCK_SCALAR_RE.match(raw_val)
            if block_m:
                folded = block_m.group(1) == ">"
                block_lines: list[str] = []
                i += 1
                while i < len(fm_lines):
                    nxt = fm_lines[i]
                    if nxt.strip() == "" or nxt[0] in (" ", "\t"):
                        block_lines.append(nxt)
                        i += 1
                    else:
                        break
                parsed[key] = _dedent_block(block_lines, folded=folded)
                continue

            # Collect optional indented continuation lines for unquoted plain scalars
            if raw_val and not (raw_val[0] in ('"', "'") and len(raw_val) >= 2 and raw_val[-1] == raw_val[0]):
                cont_parts = [raw_val]
                i += 1
                while i < len(fm_lines):
                    nxt = fm_lines[i]
                    if nxt.strip() and nxt[0] in (" ", "\t"):
                        cont_parts.append(nxt.strip())
                        i += 1
                    else:
                        break
                val_str = " ".join(cont_parts)
            else:
                val_str = raw_val
                i += 1
            parsed[key] = _unquote_scalar(val_str)

        name = parsed.get("name", "").strip() or fallback_name
        desc = parsed.get("description", "").strip()
        if not desc:
            desc = _first_non_heading_line(body_lines) or _first_non_heading_line(lines)
        return name, desc
    except Exception:
        return fallback_name, ""


def _resolve_skills_root(work_dir: Path | None = None) -> Path | None:
    """Resolve the skills directory from workspace or bundled package fallbacks."""
    if work_dir is not None:
        ws_skills = Path(work_dir) / ".claude" / "skills"
        if ws_skills.is_dir():
            return ws_skills

    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        meipass_skills = Path(sys._MEIPASS) / ".claude" / "skills"
        if meipass_skills.is_dir():
            return meipass_skills

    bundled_skills = Path(__file__).resolve().parent.parent / ".claude" / "skills"
    if bundled_skills.is_dir():
        return bundled_skills

    return None


def discover_skills(
    work_dir: Path | None = None,
    *,
    profile: WorkspaceProfile | None = None,
) -> list[SkillEntry]:
    """Discover ``SKILL.md`` entries in the workspace or bundled skills directory."""
    skills_root = _resolve_skills_root(work_dir)
    if skills_root is None:
        return []

    if profile is None and work_dir is not None:
        from .profiles import load_workspace_profile

        profile = load_workspace_profile(work_dir)
    excluded = profile.excluded_skills if profile is not None else frozenset()

    entries: list[SkillEntry] = []
    for skill_file in sorted(skills_root.rglob("SKILL.md")):
        if not skill_file.is_file():
            continue
        try:
            text = skill_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel_path = f".claude/skills/{skill_file.relative_to(skills_root).as_posix()}"
        name, desc = parse_skill_frontmatter(text, fallback_name=skill_file.parent.name)
        if excluded and (name in excluded or Path(rel_path).parent.name in excluded):
            continue
        entries.append(SkillEntry(name=name, description=desc, rel_path=rel_path))

    entries.sort(key=lambda e: (e.name.lower(), e.rel_path))
    return entries


def _truncate_description(text: str, max_chars: int) -> str:
    """Collapse whitespace and cleanly truncate *text* to at most *max_chars*."""
    collapsed = " ".join(text.split())
    if max_chars <= 0:
        return ""
    if len(collapsed) <= max_chars:
        return collapsed
    if max_chars <= 3:
        return collapsed[:max_chars]
    min_sentence_len = min(28, max_chars // 2)
    sentence_end = collapsed.find(". ", min_sentence_len, max_chars)
    if sentence_end != -1:
        return collapsed[: sentence_end + 1]
    cutoff = max_chars - 3
    head = collapsed[:cutoff]
    last_space = head.rfind(" ")
    if last_space >= cutoff // 2:
        head = head[:last_space]
    return head.rstrip(" ,;:") + "..."


def render_available_skills_block(
    work_dir: Path | None = None,
    *,
    max_desc_chars: int = 110,
    profile: WorkspaceProfile | None = None,
) -> str:
    """Render an ``<available_skills>`` XML catalog block for discovered skills."""
    entries = discover_skills(work_dir, profile=profile)
    if not entries:
        return ""

    lines = [
        "<available_skills>",
        "Progressive skill discovery: when a task matches a skill below, call read_file on its SKILL.md path before executing.",
    ]
    for entry in entries:
        short_desc = _truncate_description(entry.description, max_desc_chars)
        # Guard against ever mentioning frozen-only run_script in prompt blocks
        safe_name = entry.name.replace("run_script", "script")
        safe_desc = short_desc.replace("run_script", "script")
        lines.append(f"- `{safe_name}` (`{entry.rel_path}`): {safe_desc}")
    lines.append("</available_skills>")
    return "\n".join(lines)


def _append_section(base: str, section: str) -> str:
    """Append a non-empty section cleanly while preserving *base* as exact prefix."""
    cleaned = section.strip()
    if not cleaned:
        return base
    if not base:
        return cleaned
    if base.endswith("\n\n"):
        sep = ""
    elif base.endswith("\n"):
        sep = "\n"
    else:
        sep = "\n\n"
    return f"{base}{sep}{cleaned}"


def compose_role_system_prompt(
    role_prompt: str,
    *,
    work_dir: Path,
    output_dir: Path | None = None,
    include_skills: bool = True,
    include_rigor: bool = True,
    include_tool_tree: bool = False,
    include_runtime_env: bool = True,
    include_execution_contract: bool = True,
    extra_sections: Sequence[str] = (),
) -> str:
    """Compose a role system prompt while preserving *role_prompt* as exact prefix."""
    from .profiles import load_workspace_profile, render_workspace_profile_block

    profile = load_workspace_profile(work_dir)
    prompt = role_prompt

    if include_rigor and "<research_rigor>" not in role_prompt:
        prompt = _append_section(prompt, RESEARCH_RIGOR_BLOCK)

    if include_tool_tree and "<tool_decision_tree>" not in role_prompt:
        prompt = _append_section(prompt, render_tool_decision_tree_block())

    if include_skills and "<available_skills>" not in role_prompt:
        skills_block = render_available_skills_block(work_dir, profile=profile)
        if skills_block:
            prompt = _append_section(prompt, skills_block)

    if include_runtime_env and "<runtime_environment>" not in role_prompt:
        prompt = _append_section(prompt, render_runtime_environment_block())

    if "<workspace_context>" not in role_prompt:
        ws_lines = [
            "<workspace_context>",
            f"- Workspace root: {work_dir}",
        ]
        if output_dir is not None:
            ws_lines.append(f"- Output directory: {output_dir}")
        ws_lines.append("</workspace_context>")
        prompt = _append_section(prompt, "\n".join(ws_lines))

    if "<workspace_profile" not in role_prompt:
        profile_block = render_workspace_profile_block(work_dir, profile=profile)
        if profile_block:
            prompt = _append_section(prompt, profile_block)

    for section in extra_sections:
        if section and section.strip():
            prompt = _append_section(prompt, section)

    if include_execution_contract:
        from .core import execution_contract_addendum

        prompt += execution_contract_addendum()

    return prompt
