# CLAUDE.md — Research Assistant v3 Project Memory

Project-level engineering memory for AI coding agents working in this repository (v3.11.0, Windows-first, Python >=3.10, FastAPI + React 18).
Runtime writing & research rules live in [`.claude/WRITER.md`](.claude/WRITER.md) — **never duplicate runtime writing prompts here**.

## 1. Product & Architecture Snapshot

- **Primary deliverable**: Single-column Word (`.docx`) built via `PaperBuilder` (`research_assistant/docgen/`) inside `run_python`, with native OMML equations (`omml.py`), pure-Python CSL formatting (`csl.py`), Word comment anchor inspection (`read_document`), and OOXML Track Changes (`w:ins` / `w:del`) export (`docx_diff.py`). Legacy LaTeX paper output and journal template selectors are retired. Word-only: no `.docx` → PDF conversion is implemented (optional local Word/LibreOffice export evaluated and deferred in `docs/spikes/optional-pdf-export-evaluation.md`). Rebuttal closure (`routes_rebuttal.py` + `docgen/rebuttal_letter.py`): review-file import (`.docx/.pdf/.txt/.md`), `Response_Letter.docx` export, and two-file (`original` + `revised`) Track Changes redline export.
- **Declarative workflows**: `workflows/registry.py` defines **7** built-in roles (`planner`, `literature_researcher`, `data_analyst`, `scientific_writer`, `rebuttal_writer`, `reviewer`, plus `precheck_auditor` — a non-LLM deterministic node-ownership role for `pre_submission_check`, `tool_allowlist=()`, `max_turns=1`) and **6** declarative workflows (`paper`, `quick_zh_paper` with engineer wizard, `research_sprint`, `data_analysis`, `rebuttal`, `pre_submission_check`). `pre_submission_check` is executed only by its dedicated deterministic executor (`web/routes_precheck.py`, `POST /api/precheck/run`; generic `build_task_dispatcher` does not apply). Experimental dynamic Python workflows (`dynamic_runner.py` / `run_workflow`) are archived on `archive/dynamic-workflow-v3.10.2` — do not reintroduce them.
- **Unidirectional layering**: Host/Entry (`cli.py`, `web/`, `desktop.py`) → `pipeline/` (`PLAN -> ANALYSIS -> RESEARCH || FIGURES -> ASSEMBLE -> GATES -> REVISION (<=3) -> FINALIZE`; `analysis` is also a first-class task DAG step with `sources/analysis_snapshot.json` shown in the task detail panel) + `gates/` + `docgen/` → `kernel/` (`events.py`, `context.py`, `budget.py`, `memory.py`, `approval.py`) & `llm/` (custom `httpx` client, no vendor SDKs).
- **Persistence**: SQLite WAL stores split across `runtime/store_base.py`, `store_tasks.py`, `store_research.py`, `store_research_manifest.py`, `store_research_rebuttal.py`, `store_queue.py` (`BEGIN IMMEDIATE` + bounded crash recovery); `context/sources.py` for literature/chunks; `artifacts/versioning.py` for `events.jsonl` artifact history.
- **Web & Desktop**: `web/app.py:create_app` serves REST + WebSocket hubs and mounts the built React SPA from `research_assistant/web/static/`. `desktop.py` embeds the same app in-process via `pywebview`.
- **Skills (`.claude/skills/`)**: **13** core domain skills (`scientific-writing`, `literature-review`, `citation-management`, `statistical-analysis`, `figure-generation`, `scientific-schematics`, `peer-review`, `research-grants`, `lca-carbon`, `parallel-web`, `computer-science-ai`, `civil-structural-engineering`, `environmental-engineering`) + `_shared/` (`skill_runtime.py`, `image_gen.py`). Repo `.claude/skills/` is the single source of truth; Hatch includes it in wheels and `core.setup_claude_skills` syncs it into active workspaces at runtime.

## 2. Local Toolchain & Commands (Windows PowerShell 5.1)

Use `;` (not `&&`) in Windows PowerShell 5.1. Prefer `.venv\Scripts\` executables (`mypy` is installed only in `.venv`, not global PATH).

```powershell
# Setup
uv sync                              # recommended: creates .venv with dev deps
Copy-Item .env.example .env          # configure LLM_API_KEY (never commit .env)

# Run entrypoints (declared in pyproject.toml)
.\.venv\Scripts\research-assistant.exe
.\.venv\Scripts\research-assistant-web.exe
.\.venv\Scripts\research-assistant-desktop.exe

# Backend tests (coverage is intentionally NOT in pyproject addopts)
.\.venv\Scripts\pytest.exe -p no:cacheprovider -q
.\.venv\Scripts\pytest.exe -q --timeout=120 --cov=research_assistant --cov-fail-under=78

# Lint, typecheck, skills & packaging audits
.\.venv\Scripts\ruff.exe check research_assistant tests scripts build.py .claude/skills
.\.venv\Scripts\mypy.exe research_assistant
.\.venv\Scripts\python.exe scripts/audit_skills_duplication.py --strict
.\.venv\Scripts\python.exe build.py --check-only

# Frontend (frontend/)
Set-Location frontend
npm ci
npm run dev       # Vite :5173 -> proxies /api and /ws to 127.0.0.1:8000
npm run test      # vitest run
npm run coverage  # thresholds: lines/statements 81, branches 76, functions 63
npm run build     # tsc -b && vite build -> writes research_assistant/web/static/

# Windows desktop build & installer
.\.venv\Scripts\python.exe build.py                  # -> dist/ResearchAssistant/ResearchAssistant.exe
.\.venv\Scripts\python.exe build.py --debug-console  # debug console build
# Inno Setup (ISCC.exe) -> dist/ResearchAssistant_setup_<ver>.exe
ISCC packaging\installer.iss
```

## 3. Hard Engineering & Scientific Invariants (Do Not Regress)

### Scientific Correctness
- **No fabricated citations or inflated verification**: In `tools/citation_verify.py`, `doi_404` MUST override standard-pattern heuristics and return `unverified`. Regex-only engineering standard matches without a real verified source/whitelist MUST return `uncertain` (never `verified_standard` / 0.95).
- **BibTeX integrity**: Never LaTeX-escape verbatim identifier fields (`doi`, `url`, `isbn`, `issn`, `eprint`) in `citation_verify.py`; `fix_bibtex` MUST apply updates by entry span index (not citation key) to avoid corrupting duplicate keys; `gates_runner.py` MUST deduplicate keys when merging `.bib` files.
- **Claim grounding**: In `gates/claim_grounding_gate.py`, preserve `refs_text` fallback even when `bib_map` is non-empty, treat unmatched author-year / unnumbered `[n]` patterns as non-blocking warnings (keep explicit `\cite{bad}` / `[@bad]` blocking), and compare numeric claims grouped by unit/category so shared integers do not mask metric contradictions.
- **Citation UI honesty**: `frontend/src/components/tasks/CitationWorkbench.tsx` MUST parse backend `### [TAG]` blocks, ignore `## Summary` / `| Metric | Value |` tables, and default unrecognized statuses to `"unknown"` (NEVER `"verified"`).
- **Execution capture**: `tools/analysis_capture.py:execution_succeeded` must detect non-leading `Exit code: N` and executor error prefixes (timeout, missing interpreter, temp-file write failure) unless an explicit `exit_code=0` is supplied.
- **DOCX Track Changes fidelity**: `docgen/docx_diff.py` must preserve OMML equations, drawings/media, hyperlinks, bookmarks, and fields in-place; wrap deleted OMML/media inside `w:del`; deep-copy inserted paragraphs; and handle table insert/delete hunks plus multi-paragraph cells.
- **Skill script safety**: Scripts must never overwrite user input files (e.g., `verify_citations.py` computes `Path(filepath).with_name(f"{stem}_citation_report.json")` and guards `resolve()` inequality).
- **Pre-submission check honesty**: In `gates/pre_submission_check.py`, citation exemptions are always labelled "not independently verified"; `exempted_notice` must state exemptions are not a pass, and any run with exemptions is downgraded to `needs_review` even when `CitationGate.passed` is true. `ClaimGroundingGate` results are heuristic `weak_hints` only (`advisory=True`), never counted as verified. Annotated `.docx` export must copy the source and never modify it in place; no single-file auto-revision.
- **Frozen API markers**: Internal/experimental endpoints with no frontend consumer keep their behavior and status codes, and carry `X-RA-API-Status: internal|experimental` on success responses plus `[internal]` / `[experimental]` OpenAPI summary prefixes (`routes_reviews.py`, `routes.py` agents/skip/takeover, `routes_export.py` project import, `routes_rebuttal.py` research overview). Full list in `PROJECT_STATUS.md`.

### Security & Runtime Reliability
- **Credential isolation**: `file_ops.py` enforces `safe_resolve` + `reject_sensitive_credential_path`. `tools/permissions.py` (`_find_sensitive_tool_target`) hard-denies sensitive credential paths (`.env*`, `.pem`/`.key`, `id_rsa*`, `.ssh/`, `.aws/`, `.gnupg/`, `.netrc`, `.git-credentials`) across built-in file tools, `bash`, `run_python` (including AST string folding), and `mcp_*` extension tools; `tools/bash.py` reinforces this at execution time. In frozen builds, only `DockerExecProvider` provides a full OS filesystem sandbox.
- **Local web security**: `web/app.py` (`OriginGuardMiddleware` & `TokenInjectingStatic`) validates `Host` (loopback + `testserver` for FastAPI `TestClient` + `RA_EXTRA_ORIGINS`) and rejects `Sec-Fetch-Site: cross-site` before serving APIs or injecting `window.__RA_API_TOKEN__`.
- **No `preexec_fn` on POSIX**: `tools/py_kernel.py` must pass rlimits via env vars and apply `resource.setrlimit` inside the child worker, never via `preexec_fn` in a multithreaded server.
- **Streaming & SSRF-safe downloads**: `tools/browser_automation.py` (IP-pinned `httpx` stream) and `tools/citation_import.py` must stream chunks with incremental size caps rather than buffering 50 MB+ in RAM.
- **Durability & concurrency**: `artifacts/versioning.py` flushes + `fsync`s `events.jsonl` and tolerates/archives corrupt lines; `kernel/memory.py` uses a process-wide canonical-path lock registry; `web/routes_export.py` stages files to disk before committing DB manifests; `web/routes_sources.py` shares `_BIB_WRITE_LOCK` with `tools/citation_import.py`; `web/chat_stream.py` advances `_last_persisted_snap` only after DB write succeeds.
- **Frontend reactivity traps**: `frontend/src/lib/protocolChat.ts` `case "usage"` MUST preserve `prev.items` and `prev.cards` references (never call `clone(prev)` on 1s usage ticks), otherwise `useChatWaitWatchdog` resets every second and never fires.

### Frozen Packaging & Governance Contracts
- **Frozen-safe skills**: Packaged builds have no standalone `python` binary in `bash`. All `.claude/skills/**/*.md` MUST invoke scripts via `run_script(f"{WS}/.claude/skills/<skill>/scripts/<script>.py", [...])` inside `run_python`. Never document bare `python ... .py` calls (`test_skills_docs_governance.py` enforces this).
- **Static SPA in git**: `npm run build` outputs directly to `research_assistant/web/static/`, which is committed; CI fails if built assets diverge from `frontend/src/`.
- **Test isolation**: `tests/conftest.py` snapshots `os.environ`, clears academic caches/cooldowns, and redirects `%APPDATA%` / `HOME` per test. Keep new tests isolated and avoid unguarded `ws.receive_json()` loops or wall-clock sleep races.
- **Chinese-literature boundary**: No CNKI/Wanfang online search API is implemented or promised (feasibility spike: `docs/spikes/cnki-online-channel-feasibility.md` — no scraping/simulated login). Chinese metadata enters via local `.ris`/`.bib` batch import (`tools/citation_import.py`, `web/routes_sources.py`) and is verified locally as `verified_local_source`; the library UI also exports `.bib`/`.ris`.
- **Secrets hygiene**: Never hardcode private gateway URLs or API keys anywhere (enforced by `test_skills_docs_governance.py` and `build.py`). `build.py --check-only` warns on root `.env` (never bundled) and aborts on leaked keys anywhere else in the tree or `dist/`.

## 4. Release & Version Bump Checklist

When bumping version `<X.Y.Z>`:
1. Update the **4 core sources** checked by `build.py`: `pyproject.toml`, `research_assistant/__init__.py`, `packaging/installer.iss`, `frontend/package.json`.
2. Sync lockfiles & docs: `frontend/package-lock.json`, `uv.lock`, `PROJECT_STATUS.md`, `.deploy/{Dockerfile.offline,deploy-tumu.sh,README-部署说明.md}`, `docs/{USER_GUIDE.md,DOCKER-DEPLOY.md,使用指南_精简版.md,quality/skills-duplication-audit.md}`.
3. Regenerate the Word manual and remove the prior version's `.docx` (enforced by `test_skills_docs_governance.py`):
   `.\.venv\Scripts\python.exe scripts/build_user_manual_docx.py`
4. Rebuild frontend static assets (`cd frontend; npm run build`) so `__APP_VERSION__` updates in `research_assistant/web/static/`.
5. Verify: `build.py --check-only`, `ruff`, `mypy`, `audit_skills_duplication.py --strict`, `vitest`, and `pytest`.

## 5. Repository Layout

```text
research_assistant/   # Core runtime: agent.py, api.py, cli.py, desktop.py, core.py,
                      #   artifacts/, context/, docgen/, eval/, gates/, kernel/, llm/,
                      #   pipeline/, runtime/, session/, tools/, web/ (+ static/), workflows/
frontend/             # React 18 + TS + Vite + Tailwind v4 SPA
.claude/              # WRITER.md (runtime prompt), settings.json, skills/ (13 + _shared)
scripts/              # audit_skills_duplication.py, build_user_manual_docx.py, e2e_*.py, smoke_live.py
tests/                # Pytest suite (unit, integration, audit regressions, governance locks)
packaging/            # installer.iss, app_icon.ico
docs/                 # USER_GUIDE.md, protocol.md, DOCKER-DEPLOY.md, manual .docx, audits
.deploy/              # Offline Docker build & deployment scripts
build.py              # PyInstaller desktop bundler + version/secret pre-flight
```

Runtime outputs live in the active workspace, not tracked in git: `writing_outputs/`, `.ra/` (SQLite/tool outputs), `outputs/`, `dist/`.
