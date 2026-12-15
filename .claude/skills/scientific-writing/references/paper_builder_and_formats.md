# PaperBuilder Workflows, Output Structure & Format Conventions

Reference guide for building `.docx` manuscripts with `PaperBuilder` inside `run_python`, managing project folders and `sources/`, verifying BibTeX citations, and generating evidence-driven figures via frozen-safe `run_script()` calls.

---

## 1. Project Folder Structure & Editing Mode

All autonomous writing projects live under a timestamped directory:

```
writing_outputs/
└── YYYYMMDD_HHMMSS_<description>/
    ├── progress.md, SUMMARY.md, PEER_REVIEW.md
    ├── drafts/           # v1_draft.docx, v2_draft.docx, revision_notes.md
    ├── references/       # references.bib
    ├── figures/          # figure_01.png, figure_02.png
    ├── data/             # csv, json, xlsx
    ├── sources/          # ALL research outputs & CITATION_VERIFICATION.md
    └── final/            # manuscript.docx (and optional manuscript.pdf)
```

### Manuscript Editing Mode & Version Management

When existing input files are supplied in `data/`:
- `.docx` files → copy/work in `drafts/` (enter **editing mode** on the existing manuscript)
- Images (`.png`, `.jpg`, `.svg`) → `figures/`
- Data files (`.csv`, `.json`, `.xlsx`) → `data/`
- Other files (`.md`, `.pdf`) → `sources/`

**Version rules**:
- Start at `drafts/v1_draft.docx`; increment (`v2_draft.docx`, `v3_draft.docx`, ...) on every revision.
- Never overwrite earlier draft versions; record edits in `drafts/revision_notes.md`.

---

## 2. `sources/` Filename & Audit Conventions

Save every literature search, URL extract, deep research summary, and citation verification report to `sources/`. Check `sources/` before issuing new queries to avoid duplicate lookups and enable recovery after context compaction.

| Operation | Filename Pattern | Example |
|-----------|-----------------|---------|
| Web Search | `search_YYYYMMDD_HHMMSS_<topic>.md` | `sources/search_20250217_143000_quantum_computing.md` |
| URL Extract | `extract_YYYYMMDD_HHMMSS_<source>.md` | `sources/extract_20250217_143500_nature_article.md` |
| Deep Research | `research_YYYYMMDD_HHMMSS_<topic>.md` | `sources/research_20250217_144000_ev_battery_market.md` |
| Academic Paper Search | `papers_YYYYMMDD_HHMMSS_<topic>.md` | `sources/papers_20250217_144500_crispr_offtarget.md` |
| Citation Verification | `CITATION_VERIFICATION.md` | `sources/CITATION_VERIFICATION.md` |

- Always preserve full DOIs, URLs, and citation metadata (use `-o` when invoking script outputs, or `--json` when maximum metadata is needed for BibTeX construction).
- Log saved outputs in `progress.md`: `[HH:MM:SS] SAVED: [type] to sources/[filename] ([N] results)`.

---

## 3. `PaperBuilder` API & Multi-Pass `.docx` Workflow

Single-column Word (`.docx`) via `research_assistant.docgen.PaperBuilder` inside `run_python` is the default output format.

### Exact API Summary

- `PaperBuilder(title: str, authors: list[str] | None = None, abstract: str | None = None, affiliation: str | None = None, template: str = "default", keywords: list[str] | None = None, language: str = "auto")`
- `.add_section(title: str, content: str, level: int = 1, label: str | None = None)` — supports inline `**bold**`, `*italic*`, `` `code` ``, and `{ref:label}` cross-references.
- `.add_figure(image_path: str, caption: str, label: str | None = None, width_inches: float | None = None)`
- `.add_table(headers: list[str], rows: list[list[str]], caption: str | None = None, label: str | None = None)`
- `.add_references_from_bibtex(bib_path: str, deduplicate: bool = True)` — deduplicates entries and resolves `[bib_key]` markers in prose into numbered/formatted citations.
- `.save(path: str) -> str`

**Author/Caption Rules**:
- Never invent placeholder authors or affiliations (`"[Author Name]"`, `"[Institution]"` are rejected by DocGate). Pass `authors=None, affiliation=None` unless the user supplied real names.
- Pass descriptive figure/table captions **without** manual `"Figure 1."` / `"Table 1."` / `"图1 "` / `"表1 "` prefixes (auto-numbered and localized by `PaperBuilder`).
- Supply 4–6 concise `keywords=[...]` alongside `abstract=...`.

### Pass 1: Create Document Skeleton

```python
from research_assistant.docgen import PaperBuilder

paper = PaperBuilder(
    "Paper Title",
    authors=None,
    affiliation=None,
    abstract="TBD",
    keywords=["keyword1", "keyword2", "keyword3", "keyword4"],
)
paper.add_section("Introduction", "TODO")
paper.add_section("Methods", "TODO")
paper.add_section("Results", "TODO")
paper.add_section("Discussion", "TODO")
paper.add_section("Conclusion", "TODO")
paper.save("drafts/v1_draft.docx")
```

Create an empty `references/references.bib` alongside the skeleton.

### Pass 2+: Section-by-Section Research & Writing

For each section:
1. Call `academic_search` (queries Crossref + OpenAlex concurrently) to gather 5–10 real papers and save summaries to `sources/`.
2. Draft flowing academic prose integrating `[bib_key]` markers (never bullet-point manuscripts).
3. Append corresponding BibTeX entries to `references/references.bib`.
4. Rebuild the `.docx` in `run_python` and log `[HH:MM:SS] COMPLETED: [Section] - [words] words, [N] citations`.

### Final Pass: Polish, Build & Review

1. Write the **Abstract** last as cohesive flowing prose (unless the target venue mandates a structured abstract).
2. Verify every citation in `references/references.bib` (see Section 4).
3. Build the final manuscript and copy to `final/manuscript.docx`:

```python
import shutil
from research_assistant.docgen import PaperBuilder

paper = PaperBuilder(
    "Paper Title",
    authors=None,
    affiliation=None,
    abstract="...",
    keywords=["keyword1", "keyword2", "keyword3", "keyword4"],
)
paper.add_section("Introduction", "Full prose with [vaswani2017] citations...")
paper.add_figure(
    "figures/results_overview.png",
    "Comparison of primary performance metrics across experimental conditions.",
    label="fig:results",
)
paper.add_section("Methods", "Full prose referencing {ref:fig:results}...")
paper.add_table(
    ["Model", "Accuracy (%)", "F1 (%)"],
    [["Baseline", "89.4", "88.9"], ["Proposed", "94.2", "93.8"]],
    caption="Quantitative evaluation on the held-out benchmark.",
    label="tab:perf",
)
paper.add_references_from_bibtex("references/references.bib")
paper.save("drafts/v2_draft.docx")
shutil.copy2("drafts/v2_draft.docx", "final/manuscript.docx")
```

4. **Mandatory Document Review** (max 3 rebuild iterations):
   - Read/inspect the generated `.docx` to confirm no `TODO` or placeholder text remains.
   - Verify every figure/table mentioned in text exists in `figures/` and was added in ascending order.
   - Confirm sequential citations match `references.bib` and word counts meet targets.
   - Log `[HH:MM:SS] REVIEW: [OK / issue description]`.

### Optional PDF Conversion (if LibreOffice is installed)

```bash
soffice --headless --convert-to pdf final/manuscript.docx --outdir final/
```

---

## 4. BibTeX Metadata & Citation Verification

**Required BibTeX fields**:
- `@article`: `author`, `title`, `journal`, `year`, `volume` (+ `pages`, `doi`)
- `@inproceedings`: `author`, `title`, `booktitle`, `year`
- `@book`: `author` or `editor`, `title`, `publisher`, `year`

**Mandatory verification before finalizing**:
```text
verify_citations(
    bib_file="<paper_dir>/references/references.bib",
    output_file="<paper_dir>/sources/CITATION_VERIFICATION.md"
)
```
- Replace every `UNVERIFIED` entry with a real paper found via `academic_search`.
- Manually inspect and confirm every `UNCERTAIN` entry before delivery.

---

## 5. Evidence-Driven Figure Policy & Frozen-Safe Scripts

Add a figure only when it presents quantitative evidence or clarifies a complex workflow/architecture. **When in doubt, do not pad** — prefer a concise table or prose over decorative imagery.

### Typical Figure Ranges by Document Type (Guidance, Not a Quota)

| Document Type | Typical Figures | Primary Tools |
|--------------|-----------------|---------------|
| Research papers | 0–6 | `run_python` matplotlib/seaborn charts first; schematics when needed |
| Literature reviews | 1–5 | PRISMA / conceptual framework diagram when applicable |
| Market research | 4–12 | Data charts first |
| Presentations | 1 per slide | Data charts + schematics |
| Posters | 3–8 | Data charts + schematics |
| Grants | 1–7 | `scientific-schematics` (specific aims, study design) |
| Technical reports | 0–6 | Data charts + workflow diagrams |

**Graphical Abstract Policy**: Generate a graphical abstract **only when explicitly requested by the user or required by the target venue** (never by default). When requested, use landscape orientation (~1200×600 px) and place it as Figure 1 or immediately before the abstract.

### Frozen-Safe `run_script()` Contract (Inside `run_python`)

In packaged/frozen builds (and recommended everywhere), invoke skill scripts inside `run_python` using `run_script(WS + "/.claude/skills/<skill>/scripts/<script>.py", [...])` rather than shelling out to bare interpreter commands.

**Technical diagram (`scientific-schematics`)**:
```python
run_script(
    WS + "/.claude/skills/scientific-schematics/scripts/generate_schematic.py",
    ["System architecture diagram showing input encoding, attention fusion, and output head", "-o", "figures/fig_architecture.png"],
)
```

**Requested graphical abstract (`scientific-schematics`)**:
```python
run_script(
    WS + "/.claude/skills/scientific-schematics/scripts/generate_schematic.py",
    ["Graphical abstract for [paper title]: [workflow from input to key finding]", "-o", "figures/graphical_abstract.png"],
)
```

**Selective scientific illustration (`scientific-schematics`)** — use only when data charts do not fit (e.g., lab apparatus, architecture diagrams, prototype mockups):
```python
run_script(
    WS + "/.claude/skills/scientific-schematics/scripts/generate_schematic.py",
    ["Clean schematic illustration of experimental test rig setup", "-o", "figures/fig_setup.png"],
)
```

**Optional deep web search (`parallel-web`, only if `PARALLEL_API_KEY` is configured)**:
```python
run_script(
    WS + "/.claude/skills/parallel-web/scripts/parallel_web.py",
    ["search", "query string", "-o", "sources/search_20250217_143000_topic.md"],
)
```

### Image Generation Environment Variables

Image and schematic scripts are decoupled from the writing LLM and configured via:
- `IMAGE_API_KEY` — Required for AI schematic/image generation (`nvapi-` prefix selects NVIDIA NIM; otherwise OpenAI-compatible endpoint).
- `IMAGE_BASE_URL` — Base URL for the image API endpoint (defaults to `https://api.openai.com/v1`, or NVIDIA NIM when using `nvapi-`).
- `IMAGE_MODEL` — Image generation model ID (default: `gpt-image-1` for OpenAI-compatible endpoints, or a supported NVIDIA NIM model ID).
- `IMAGE_REVIEW_MODEL` — Optional vision/text review model for schematic refinement (default: `gpt-4o-mini` or configured OpenAI-compatible model).

---

## 6. Special Document Type Routing

| Document Type | Dedicated Skill | Notes |
|--------------|-----------------|-------|
| Chinese research grants (NSFC / MOST / Provincial / RFIS) | `research-grants` | NSFC 面上/青年/重点/外国学者基金、省市基金与三类直接经费预算 |
| Literature reviews | `literature-review` | Search strategy & thematic synthesis |
| Peer review & rebuttal | `peer-review` | Rigorous review & point-by-point rebuttal (`references/rebuttal_response.md`) |
| Statistical analysis | `statistical-analysis` | Hypothesis tests, effect sizes & assumption checks |
| Data visualization | `figure-generation` | Publication-ready matplotlib/seaborn plots |
| Technical schematics | `scientific-schematics` | Vector diagrams & selective AI schematics |
| LCA & carbon footprint | `lca-carbon` | ISO 14040/14044, GHG Protocol, carbon calculator |
