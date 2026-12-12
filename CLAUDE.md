# Research Assistant v3 — Developer Guide

## Overview

Research Assistant v3 is an AI-driven scientific research and manuscript-writing system. Runtime agent behavior for research and writing tasks is governed by [`.claude/WRITER.md`](.claude/WRITER.md) — **do not duplicate runtime writing rules here**.

- **Default deliverable format**: Single-column Word (`.docx`) via `PaperBuilder` in `run_python`; LaTeX is used only when explicitly requested.
- **Primary literature & verification**: Built-in `academic_search` and `verify_citations` tools (with `parallel-web` / `research-lookup` for web synthesis and `citation-management` for BibTeX formatting).

## Repository Layout

```text
.
├── src/research_assistant/   # Core runtime, core.py, docgen (PaperBuilder), tools, CLI, GUI
├── .claude/
│   ├── WRITER.md             # Runtime writer system prompt (single source of truth)
│   ├── settings.json         # Claude runtime settings
│   └── skills/               # Domain & workflow skills (each with SKILL.md, scripts/, references/)
│       ├── _shared/          # Shared helpers (skill_runtime.py, image_gen.py, ooxml/, posters/)
│       ├── citation-management/
│       ├── document-skills/  # docx, pdf, pptx, xlsx
│       ├── figure-generation/
│       ├── generate-image/
│       ├── hypothesis-generation/
│       ├── latex-posters/
│       ├── lca-carbon/
│       ├── literature-review/
│       ├── markitdown/
│       ├── parallel-web/
│       ├── peer-review/      # Consolidated peer review, critical thinking & ScholarEval
│       ├── pptx-posters/
│       ├── research-grants/
│       ├── research-lookup/
│       ├── scientific-schematics/
│       ├── scientific-slides/
│       ├── scientific-writing/
│       └── venue-templates/
├── scripts/                  # Repo maintenance & audit scripts (e.g., audit_skills_duplication.py)
├── tests/                    # Pytest suite (unit, integration, governance locks)
└── docs/                     # User guide & release manuals
```

## Runtime & Skill Contracts

1. **Frozen-safe script execution**: Packaged/frozen builds have no standalone `python` binary in `bash`. All skill docs and runtime calls MUST invoke skill scripts inside `run_python` via:
   ```python
   run_script(f"{WS}/.claude/skills/<skill>/scripts/<script>.py", ["--arg", "value"])
   ```
   Never document bare `python .claude/skills/...` invocations in `.claude/skills/**/*.md`.
2. **Environment & secrets**: Never hardcode private gateway URLs or API keys in docs, skills, or tests. Skills load `.env` via `.claude/skills/_shared/skill_runtime.py`.
3. **Shared helpers**: Keep cross-skill utilities in `.claude/skills/_shared/` (e.g., `skill_runtime.py`, `image_gen.py`) rather than duplicating them across skill folders.

## Development & Verification

Run the audit and test suite from the repository root:

```powershell
# Skills duplication, broken ref, and mangled run_script() audit
python scripts/audit_skills_duplication.py --strict

# Governance & full test suite
pytest tests/test_skills_docs_governance.py
pytest

# Lint
ruff check src tests scripts
```
