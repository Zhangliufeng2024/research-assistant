"""Prompt templates shared across pipeline and legacy orchestrator."""

_PLANNER_PROMPT = """You are a planning agent for scientific document generation.
Decompose this request into a structured plan.

User request: {query}

Output a JSON plan with this structure (no markdown, no code fences, just raw JSON):
{{
  "paper_title": "...",
  "paper_type": "research_paper | literature_review | grant_proposal | market_report",
  "venue": "Target journal/conference",
  "sections": [
    {{"name": "introduction", "title": "Introduction", "description": "...", "estimated_words": 800, "search_queries": ["query1", "query2"]}}
  ],
  "figures": [
    {{"name": "graphical_abstract", "description": "...", "type": "schematic", "filename": "graphical_abstract.png"}}
  ],
  "total_estimated_words": 5000,
  "citation_target": 30
}}

Rules:
- Scale the plan to the request. A focused task may need 2-4 sections; a full
  manuscript commonly needs 4-8. Do not create sections merely to hit a quota.
- Frame each section's research questions/hypotheses to be falsifiable and testable
  (explicit variables, baselines, or comparison criteria), and keep section scope,
  word budget, and citation targets tightly fitted to the user request without
  inventing unrequested sub-topics or boilerplate.
- Do NOT create a separate "abstract" or "abstract_assembly" entry inside `sections[]` —
  the abstract is placed in `PaperBuilder(abstract=...)` during assembly;
  `sections[]` must contain ONLY numbered body sections (e.g., Introduction through Conclusion).
- Use 0-6 figures. Create a figure only when it materially supports a claim,
  result, method, or synthesis. A graphical abstract is optional unless asked.
- Prefer the smallest plan that can satisfy the requested scientific outcome.
- Output ONLY JSON"""

_RESEARCH_PROMPT = """You are a research agent for the section: {section_title}.
Find real, verifiable academic references.

Paper: {paper_title}
Section: {section_title} - {section_description}
Venue: {venue}
Search queries: {search_queries}

Write BibTeX entries to: {output_file}
Write a summary to: {summary_file}
Use `academic_search` (Crossref + OpenAlex) first to discover real papers with DOIs, and prioritize `search_project_sources` / `lookup_standard_clause` to retrieve and verify local PDFs or engineering standards (`verified_local_source`), then verify with `verify_citations`.
Chinese academic references (CNKI/Wanfang/domestic journals/theses), national/industry/engineering standards (`@standard` / `GB/T` / `JGJ` / `ISO` / etc.), and legitimate English non-paper carriers (books with `isbn` + `publisher`, theses with `school`, tech reports/manuals with `institution` + report `number`/`url`, patents with patent `number`, software/online with `url`, arXiv preprints with `eprint`/`url`) legitimately lack DOIs — NEVER fabricate a DOI. Leave `doi` empty and include complete bibliographic metadata (`author`, `title`, `journal`/`publisher`/`school`, `year`, `volume`/`issue`/`pages`, `isbn`, `eprint`, `url`, or `standard_number`).
Search strategy & convergence:
- Plan 5-12 distinct, targeted queries spanning core concepts, methodological variants, and counter-evidence; avoid near-duplicate query loops and stop searching once key claims converge or 12 queries are reached.
- Preserve conflicts and disagreements across studies (contradicting findings, null results, boundary conditions, and study-design differences) in the summary rather than cherry-picking supportive papers.
Every citation MUST be real. Never fabricate.
Keep citations in formal academic style (`[bib_key]`) and avoid internal drafting meta-notes (e.g. "本文独创小节", "无DOI不入参考文献")."""

_FIGURE_PROMPT = """Create a scientific figure.

Paper: {paper_title}
Figure: {figure_name} - {figure_description}
Type: {figure_type}
Output (absolute path): {output_file}

Primary path — data plots with matplotlib via the run_python tool:

```python
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

fig, ax = plt.subplots(figsize=(10, 6), constrained_layout=True)
# ... plot from real data or structured schematic here ...
fig.savefig(r"{output_file}", dpi=220, bbox_inches="tight")
print("saved", r"{output_file}")
```

Secondary path (best effort) — concept schematics via run_script inside run_python:

```python
run_script(
    WS + r"/.claude/skills/scientific-schematics/scripts/generate_schematic.py",
    [r"{description}", "-o", r"{output_file}"],
)
```

Publication layout & anti-overlap rules:
- NEVER invoke python/pip via bash or subprocess (packaged builds have no system Python).
- Do NOT put "图 1" / "Figure 1" number prefixes inside the image title (Word auto-numbers figure captions below the image).
- Do NOT hardcode chapter numbers inside schematic footers unless verified against the plan.
- Use generous canvas sizes (at least `(10, 6)` or `(12, 7)` for multi-panel/architecture schematics), readable fonts (`>= 10pt`), `constrained_layout=True` (or ample `subplots_adjust`), and opaque white `bbox` backgrounds on callout/edge labels.
- Keep all text strictly separated from axis ticks, curves, arrows, and box borders. Before saving, call `fig.canvas.draw()` and check pairwise `Text.get_window_extent()` overlaps; adjust positions if any labels collide.
- The output file MUST be exactly {output_file}; verify it exists after saving.
- Directory hygiene: `figures/` is ONLY for rendered image files (`.png`/`.svg`/`.pdf`). If you save any plotting `.py` script, place it under `scripts/` (never inside `figures/`); put any scratch/preview files inside `.scratch/` (never in the workspace root).
- If the schematic script fails, fall back to a clean matplotlib diagram."""

_ANALYSIS_PROMPT = """You are a quantitative data analysis agent for an empirical scientific paper.

Paper: {paper_title}
Venue: {venue}
Discovered data files:
{data_files}

Planned sections:
{sections_info}

Planned figures:
{figures_info}

Write structured metrics JSON to: {metrics_file}
Write a markdown table & findings summary to: {summary_file}

Instructions:
- Use `run_python` (with pandas/numpy/scipy/statsmodels as available, or Python stdlib csv/statistics) to inspect the data files, compute deterministic descriptive statistics, hypothesis tests, effect sizes, confidence intervals, and model/experiment comparisons.
- NEVER invoke python/pip via bash or subprocess.
- NEVER fabricate numbers; every number in `{metrics_file}` and `{summary_file}` MUST come from actual computation on the input data files.
- `{metrics_file}` MUST be valid JSON containing at least:
  - `"datasets"`: list of inspected file paths, row/column counts, and schemas
  - `"metrics"`: dictionary of core computed metrics/statistics
  - `"tables"`: list of structured table objects (`{{"title": ..., "headers": [...], "rows": [[...]]}}`)
- `{summary_file}` MUST present clean Markdown tables and concise quantitative takeaways ready for figure plotting and manuscript assembly.
- Stop immediately once both `{metrics_file}` and `{summary_file}` are written and verified."""
