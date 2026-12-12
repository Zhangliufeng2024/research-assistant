# Research Assistant v3 — Developer Guide

## Overview

Research Assistant v3 is an AI-driven scientific research and manuscript-writing system. Runtime agent behavior for research and writing tasks is governed by [`.claude/WRITER.md`](.claude/WRITER.md) — **do not duplicate runtime writing rules here**.

- **Default deliverable format**: Single-column Word (`.docx`) via `PaperBuilder` (`research_assistant/docgen/`) in `run_python`, with native OMML math equations, Word comment anchor inspection (`read_document`), and OOXML Track Changes (`w:ins` / `w:del`) diff export. (Legacy LaTeX paper output and journal template selectors were retired in Phase 0.)
- **Primary literature & verification**: Built-in `academic_search`, `snowball_citations`, `verify_citations`, and `fix_bibtex` tools (with Zotero local read-only sync, OA PDF ingest, engineering standards clause lookup `lookup_standard_clause`, `parallel-web` for web synthesis, and `citation-management` for BibTeX formatting).
- **Declarative workflows**: Mainline uses `AgentRole` / `WorkflowRegistry` declarative workflows (`paper`, `quick_zh_paper`, `research_sprint`, `data_analysis`, `rebuttal`) for predictability and safety; experimental dynamic Python workflows (`dynamic_runner.py` / `run_workflow`) are archived on branch `archive/dynamic-workflow-v3.10.2`.

## Repository Layout

```text
.
├── research_assistant/       # Core runtime, docgen/, gates/, kernel/, llm/, pipeline/, runtime/, tools/, web/, workflows/, CLI, Desktop
├── frontend/                 # React 18 + TypeScript + Vite + Tailwind v4 Web UI (builds into research_assistant/web/static/)
├── .claude/
│   ├── WRITER.md             # Runtime writer system prompt (single source of truth)
│   ├── settings.json         # Claude runtime settings
│   └── skills/               # 15 domain & workflow skills (each with SKILL.md, scripts/, references/)
│       ├── _shared/          # Shared helpers (skill_runtime.py, image_gen.py)
│       ├── citation-management/
│       ├── figure-generation/
│       ├── generate-image/   # Retained AI visual generation skill
│       ├── hypothesis-generation/
│       ├── lca-carbon/       # Retained ISO 14040/14044 LCA & carbon accounting skill
│       ├── literature-review/
│       ├── nsfc-grants/
│       ├── parallel-web/
│       ├── peer-review/      # Consolidated peer review, critical thinking & ScholarEval
│       ├── prisma-synthesis/
│       ├── rebuttal-response/
│       ├── research-grants/
│       ├── scientific-schematics/
│       ├── scientific-writing/
│       └── statistical-analysis/
├── scripts/                  # Repo maintenance & audit scripts (e.g., audit_skills_duplication.py)
├── tests/                    # Pytest suite (unit, integration, governance locks)
└── docs/                     # User guide & release manuals
```

> Note: Phase 0 pruned off-mission / deprecated skills (`document-skills`, `venue-templates`, `latex-posters`, `scientific-slides`, `pptx-posters`, and `_shared/posters/`) while retaining `lca-carbon` and `generate-image`. Wave 1.3 further removed `research-lookup` (replaced by built-in `academic_search`), `markitdown` (covered by `read_document`), `_shared/ooxml/` (zero-reference dead assets), and obsolete `research-grants` NSFC/script stubs.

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
ruff check research_assistant tests scripts build.py .claude/skills
```
