---
name: citation-management
description: Comprehensive citation management for academic research. Search Google Scholar and PubMed for papers, extract accurate metadata, validate citations, and generate properly formatted BibTeX entries. This skill should be used when you need to find papers, verify citation information, convert DOIs to BibTeX, or ensure reference accuracy in scientific writing.
allowed-tools: [read_file, write_file, edit_file, bash, run_python, academic_search, verify_citations]
---

# Citation Management

## ARGUMENTS (Route Immediately)

**When this skill is invoked with ARGUMENTS, parse and execute immediately. Do NOT output this document.**

| ARGUMENTS pattern | Action |
|---|---|
| `doi_to_bibtex <DOI>` | Run: `run_script(f"{WS}/.claude/skills/citation-management/scripts/doi_to_bibtex.py", ['<DOI>'])` |
| `search_google_scholar <query>` | Prefer built-in `academic_search`; optional fallback (requires third-party `scholarly`): `run_script(f"{WS}/.claude/skills/citation-management/scripts/search_google_scholar.py", ['<query>'])` |
| `search_pubmed <query>` | Use built-in `academic_search` tool (PubMed / Semantic Scholar / OpenAlex) |
| `extract_metadata --doi <DOI>` | Run: `run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ['--doi', '<DOI>'])` |
| `extract_metadata --pmid <PMID>` | Run: `run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ['--pmid', '<PMID>'])` |
| `extract_metadata --arxiv <ID>` | Run: `run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ['--arxiv', '<ID>'])` |
| `validate <file.bib>` | Run: `run_script(f"{WS}/.claude/skills/citation-management/scripts/validate_citations.py", ['<file.bib>'])` |
| `format <file.bib>` | Run: `run_script(f"{WS}/.claude/skills/citation-management/scripts/format_bibtex.py", ['<file.bib>'])` |
| `search <query>` | Use built-in `academic_search` tool (OpenAlex / Semantic Scholar / PubMed / Crossref / arXiv) |

**IMPORTANT**: Always use the full path `.claude/skills/citation-management/scripts/` when running scripts. The `scripts/` relative path will NOT work.

## Overview

Manage citations systematically throughout the research and writing process. This skill provides tools and strategies for searching academic databases (Google Scholar, PubMed), extracting accurate metadata from multiple sources (CrossRef, PubMed, arXiv), validating citation information, and generating properly formatted BibTeX entries.

Critical for maintaining citation accuracy, avoiding reference errors, and ensuring reproducible research. Integrates seamlessly with the literature-review skill for comprehensive research workflows.

## When to Use This Skill

Use this skill when:
- Searching for specific papers on Google Scholar or PubMed
- Converting DOIs, PMIDs, or arXiv IDs to properly formatted BibTeX
- Extracting complete metadata for citations (authors, title, journal, year, etc.)
- Validating existing citations for accuracy
- Cleaning and formatting BibTeX files
- Finding highly cited papers in a specific field
- Verifying that citation information matches the actual publication
- Building a bibliography for a manuscript or thesis
- Checking for duplicate citations
- Ensuring consistent citation formatting

> **Primary Built-in Tools:** Use `academic_search` for scholarly paper discovery (PubMed, Semantic Scholar, OpenAlex, Crossref, arXiv) and `verify_citations` for DOI/citation verification. Use the local scripts below for BibTeX conversion, formatting, and `.bib` validation.

---

## Core Workflow

Citation management follows a systematic process:

### Phase 1: Paper Discovery and Search

**Goal**: Find relevant papers using academic search engines.

#### Google Scholar Search (Optional)

> **Note**: Prefer the built-in `academic_search` tool (no extra dependencies, queries OpenAlex/Semantic Scholar/PubMed/Crossref/arXiv). `search_google_scholar.py` requires the optional third-party `scholarly` package (not installed by default) and is subject to Google Scholar rate limiting / CAPTCHAs.

**Optional CLI (only if `scholarly` is installed)**:
```python
# Search for papers on a topic
run_script(f"{WS}/.claude/skills/citation-management/scripts/search_google_scholar.py", ['CRISPR gene editing', '--limit', '50', '--output', 'results.json'])

# Search with year filter
run_script(f"{WS}/.claude/skills/citation-management/scripts/search_google_scholar.py", ['machine learning protein folding', '--year-start', '2020', '--year-end', '2024', '--limit', '100', '--output', 'ml_proteins.json'])
```

**Advanced Search Strategies** (see `references/google_scholar_search.md`):
- Use quotation marks for exact phrases: `"deep learning"`
- Search by author: `author:LeCun`
- Search in title: `intitle:"neural networks"`
- Exclude terms: `machine learning -survey`
- Find highly cited papers using sort options
- Filter by date ranges to get recent work

**Best Practices**:
- Use specific, targeted search terms
- Include key technical terms and acronyms
- Filter by recent years for fast-moving fields
- Check "Cited by" to find seminal papers
- Export top results for further analysis

#### PubMed Search

PubMed specializes in biomedical and life sciences literature (35+ million citations).

**Primary Search**:
Use the built-in `academic_search` tool to query PubMed, Semantic Scholar, OpenAlex, and Crossref, then extract metadata from retrieved PMIDs/DOIs with `extract_metadata.py`:
```python
# Inside run_python:
run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ["--pmid", "<PMID>", "--output", "refs.bib"])
```

**Query Tips**:
- Use MeSH terms: `"Diabetes Mellitus"[MeSH]`
- Field tags: `"cancer"[Title]`, `"Smith J"[Author]`
- Boolean operators: `AND`, `OR`, `NOT`
- Date filters: `2020:2024[Publication Date]`
- Publication types: `"Review"[Publication Type]`
- Combine with E-utilities API for automation

**Best Practices**:
- Use MeSH Browser to find correct controlled vocabulary
- Construct complex queries in PubMed Advanced Search Builder first
- Include multiple synonyms with OR
- Retrieve PMIDs for easy metadata extraction
- Export to JSON or directly to BibTeX

### Phase 2: Metadata Extraction

**Goal**: Convert paper identifiers (DOI, PMID, arXiv ID) to complete, accurate metadata.

#### Quick DOI to BibTeX Conversion

For single DOIs, use the quick conversion tool:

```bash
# Convert single DOI
run_script(f"{WS}/.claude/skills/citation-management/scripts/doi_to_bibtex.py", ['10.1038/s41586-021-03819-2'])

# Convert multiple DOIs from a file
run_script(f"{WS}/.claude/skills/citation-management/scripts/doi_to_bibtex.py", ['--input', 'dois.txt', '--output', 'references.bib'])

# Different output formats
run_script(f"{WS}/.claude/skills/citation-management/scripts/doi_to_bibtex.py", ['10.1038/nature12345', '--format', 'json'])
```

#### Comprehensive Metadata Extraction

For DOIs, PMIDs, arXiv IDs, or URLs:

```bash
# Extract from DOI
run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ['--doi', '10.1038/s41586-021-03819-2'])

# Extract from PMID
run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ['--pmid', '34265844'])

# Extract from arXiv ID
run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ['--arxiv', '2103.14030'])

# Extract from URL
run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ['--url', 'https://www.nature.com/articles/s41586-021-03819-2'])

# Batch extraction from file (mixed identifiers)
run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ['--input', 'identifiers.txt', '--output', 'citations.bib'])
```

**Metadata Sources** (see `references/metadata_extraction.md`):

1. **CrossRef API**: Primary source for DOIs
   - Comprehensive metadata for journal articles
   - Publisher-provided information
   - Includes authors, title, journal, volume, pages, dates
   - Free, no API key required

2. **PubMed E-utilities**: Biomedical literature
   - Official NCBI metadata
   - Includes MeSH terms, abstracts
   - PMID and PMCID identifiers
   - Free, API key recommended for high volume

3. **arXiv API**: Preprints in physics, math, CS, q-bio
   - Complete metadata for preprints
   - Version tracking
   - Author affiliations
   - Free, open access

4. **DataCite API**: Research datasets, software, other resources
   - Metadata for non-traditional scholarly outputs
   - DOIs for datasets and code
   - Free access

**What Gets Extracted**:
- **Required fields**: author, title, year
- **Journal articles**: journal, volume, number, pages, DOI
- **Books**: publisher, ISBN, edition
- **Conference papers**: booktitle, conference location, pages
- **Preprints**: repository (arXiv, bioRxiv), preprint ID
- **Additional**: abstract, keywords, URL

### Phase 2.5: Metadata Enrichment via Web Search (MANDATORY)

**Goal**: Detect and fill in any missing metadata fields using web search. This phase runs AFTER extraction and BEFORE formatting to ensure every BibTeX entry is complete.

**Why This Is Critical**: Metadata extraction from APIs (CrossRef, PubMed, arXiv) sometimes returns incomplete records — missing volume, pages, issue number, or DOI. These gaps must be filled before the bibliography is considered ready.

#### Step 1: Scan for Incomplete Entries

After extracting metadata, scan the BibTeX file for entries missing key fields:

**Fields to check per entry type:**

| Entry Type | Must Have | Should Have |
|------------|-----------|-------------|
| @article | author, title, journal, year | volume, pages, number, doi |
| @inproceedings | author, title, booktitle, year | pages, doi |
| @book | author/editor, title, publisher, year | isbn, doi |
| @misc | author, title, year | doi or url |

Any `@article` entry missing `volume`, `pages`, or `doi` is considered **incomplete** and must be enriched.

#### Step 2: Web Search for Missing Metadata

For each incomplete entry, search for the missing information:

**Option A — Search by title and author** (best for finding DOI):
```bash
run_script(f"{WS}/.claude/skills/parallel-web/scripts/parallel_web.py", ['search'])
  "FIRST_AUTHOR TITLE JOURNAL_NAME volume pages DOI" \
  -o sources/search_YYYYMMDD_HHMMSS_citation_CITATIONKEY.md
```

**Option B — Extract from DOI page** (best when DOI is known but volume/pages missing):
```bash
run_script(f"{WS}/.claude/skills/parallel-web/scripts/parallel_web.py", ['extract'])
  "https://doi.org/10.XXXX/YYYY" \
  --objective "extract complete citation metadata: volume, issue, pages, publication date" \
  -o sources/extract_YYYYMMDD_HHMMSS_doi_CITATIONKEY.md
```

**Option C — Search CrossRef API directly** (programmatic, fast):
```bash
run_script(f"{WS}/.claude/skills/parallel-web/scripts/parallel_web.py", ['search'])
  "crossref DOI metadata FIRST_AUTHOR TITLE" \
  -o sources/search_YYYYMMDD_HHMMSS_crossref_CITATIONKEY.md
```

**Option D — Search Google Scholar** (fallback for hard-to-find papers):
```bash
run_script(f"{WS}/.claude/skills/parallel-web/scripts/parallel_web.py", ['search'])
  "google scholar FIRST_AUTHOR TITLE YEAR complete citation" \
  -o sources/search_YYYYMMDD_HHMMSS_scholar_CITATIONKEY.md
```

#### Step 3: Update BibTeX Entries

After finding the missing metadata:

1. Open `references.bib`
2. Add the missing fields to the incomplete entry
3. Verify the found metadata is consistent with existing fields (same author, title, year)
4. Log each fix:
   ```
   [HH:MM:SS] METADATA ENRICHED: [CitationKey] - added volume={X}, pages={Y--Z}, doi={10.XXX/YYY} ✅
   ```

#### Step 4: Handle Unfindable Metadata

If metadata genuinely cannot be found after web search (very old paper, obscure conference, etc.):

1. Add a `note` field to the BibTeX entry explaining the gap:
   ```bibtex
   note = {Volume and pages not available — published online only}
   ```
2. Log the exception:
   ```
   [HH:MM:SS] METADATA INCOMPLETE: [CitationKey] - pages unavailable (online-only publication) ⚠️
   ```
3. These exceptions should be rare — most modern papers have complete metadata findable via web search.

#### Quick Reference: Common Missing Fields and Where to Find Them

| Missing Field | Best Search Strategy |
|---------------|---------------------|
| DOI | Search "AUTHOR TITLE DOI" via parallel_web.py |
| Volume | Extract from DOI page or search "JOURNAL YEAR TITLE volume" |
| Pages | Extract from DOI page or search publisher website |
| Issue/Number | Extract from DOI page or CrossRef |
| Publisher | Search "JOURNAL publisher" or check journal website |

---

### Phase 3: BibTeX Formatting

**Goal**: Generate clean, properly formatted BibTeX entries.

#### Understanding BibTeX Entry Types

See `references/bibtex_formatting.md` for complete guide.

**Common Entry Types**:
- `@article`: Journal articles (most common)
- `@book`: Books
- `@inproceedings`: Conference papers
- `@incollection`: Book chapters
- `@phdthesis`: Dissertations
- `@misc`: Preprints, software, datasets

**Required Fields by Type**:

```bibtex
@article{citationkey,
  author  = {Last1, First1 and Last2, First2},
  title   = {Article Title},
  journal = {Journal Name},
  year    = {2024},
  volume  = {10},
  number  = {3},
  pages   = {123--145},
  doi     = {10.1234/example}
}

@inproceedings{citationkey,
  author    = {Last, First},
  title     = {Paper Title},
  booktitle = {Conference Name},
  year      = {2024},
  pages     = {1--10}
}

@book{citationkey,
  author    = {Last, First},
  title     = {Book Title},
  publisher = {Publisher Name},
  year      = {2024}
}
```

#### Formatting and Cleaning

Use the formatter to standardize BibTeX files:

```bash
# Format and clean BibTeX file
run_script(f"{WS}/.claude/skills/citation-management/scripts/format_bibtex.py", ['references.bib', '--output', 'formatted_references.bib'])

# Sort entries by citation key
run_script(f"{WS}/.claude/skills/citation-management/scripts/format_bibtex.py", ['references.bib', '--sort', 'key', '--output', 'sorted_references.bib'])

# Sort by year (newest first)
run_script(f"{WS}/.claude/skills/citation-management/scripts/format_bibtex.py", ['references.bib', '--sort', 'year', '--descending', '--output', 'sorted_references.bib'])

# Remove duplicates
run_script(f"{WS}/.claude/skills/citation-management/scripts/format_bibtex.py", ['references.bib', '--deduplicate', '--output', 'clean_references.bib'])

# Validate and report issues
run_script(f"{WS}/.claude/skills/citation-management/scripts/format_bibtex.py", ['references.bib', '--validate', '--report', 'validation_report.txt'])
```

**Formatting Operations**:
- Standardize field order
- Consistent indentation and spacing
- Proper capitalization in titles (protected with {})
- Standardized author name format
- Consistent citation key format
- Remove unnecessary fields
- Fix common errors (missing commas, braces)

### Phase 4: Citation Validation

**Goal**: Verify all citations are accurate and complete.

#### Comprehensive Validation

```bash
# Validate BibTeX file
run_script(f"{WS}/.claude/skills/citation-management/scripts/validate_citations.py", ['references.bib'])

# Validate and fix common issues
run_script(f"{WS}/.claude/skills/citation-management/scripts/validate_citations.py", ['references.bib', '--auto-fix', '--output', 'validated_references.bib'])

# Generate detailed validation report
run_script(f"{WS}/.claude/skills/citation-management/scripts/validate_citations.py", ['references.bib', '--report', 'validation_report.json', '--verbose'])
```

**Validation Checks** (see `references/citation_validation.md`):

1. **DOI Verification**:
   - DOI resolves correctly via doi.org
   - Metadata matches between BibTeX and CrossRef
   - No broken or invalid DOIs

2. **Required Fields**:
   - All required fields present for entry type
   - No empty or missing critical information
   - Author names properly formatted

3. **Data Consistency**:
   - Year is valid (4 digits, reasonable range)
   - Volume/number are numeric
   - Pages formatted correctly (e.g., 123--145)
   - URLs are accessible

4. **Duplicate Detection**:
   - Same DOI used multiple times
   - Similar titles (possible duplicates)
   - Same author/year/title combinations

5. **Format Compliance**:
   - Valid BibTeX syntax
   - Proper bracing and quoting
   - Citation keys are unique
   - Special characters handled correctly

**Validation Output**:
```json
{
  "total_entries": 150,
  "valid_entries": 145,
  "errors": [
    {
      "citation_key": "Smith2023",
      "error_type": "missing_field",
      "field": "journal",
      "severity": "high"
    },
    {
      "citation_key": "Jones2022",
      "error_type": "invalid_doi",
      "doi": "10.1234/broken",
      "severity": "high"
    }
  ],
  "warnings": [
    {
      "citation_key": "Brown2021",
      "warning_type": "possible_duplicate",
      "duplicate_of": "Brown2021a",
      "severity": "medium"
    }
  ]
}
```

### Phase 5: Integration with Writing Workflow

#### Building References for Manuscripts

Complete workflow for creating a bibliography:

```bash
# 1. Search for papers on your topic using built-in `academic_search`, then save/export results to `crispr_papers.json`

# 2. Extract DOIs from search results and convert to BibTeX
run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ["--input", "crispr_papers.json", "--output", "crispr_refs.bib"])

# 3. Add specific papers by DOI (write to a file with --output, then merge)
run_script(f"{WS}/.claude/skills/citation-management/scripts/doi_to_bibtex.py", ['10.1038/nature12345', '10.1126/science.abcd1234', '--output', 'extra_refs.bib'])
# Append extra_refs.bib to crispr_refs.bib in Python or via shell before formatting

# 4. Format and clean the BibTeX file
run_script(f"{WS}/.claude/skills/citation-management/scripts/format_bibtex.py", ['crispr_refs.bib', '--deduplicate', '--sort', 'year', '--descending', '--output', 'references.bib'])

# 5. Validate all citations
run_script(f"{WS}/.claude/skills/citation-management/scripts/validate_citations.py", ['references.bib', '--auto-fix', '--report', 'validation.json', '--output', 'final_references.bib'])

# 6. Review validation report and fix any remaining issues
cat validation.json

# 7. Use in your LaTeX document
# \bibliography{final_references}
```

#### Integration with Literature Review Skill

This skill complements the `literature-review` skill:

**Literature Review Skill** → Systematic search and synthesis
**Citation Management Skill** → Technical citation handling

**Combined Workflow**:
1. Use `literature-review` for comprehensive multi-database search
2. Use `citation-management` to extract and validate all citations
3. Use `literature-review` to synthesize findings thematically
4. Use `citation-management` to verify final bibliography accuracy

```bash
# After completing literature review
# Verify all citations in the review document
run_script(f"{WS}/.claude/skills/citation-management/scripts/validate_citations.py", ['my_review_references.bib', '--report', 'review_validation.json'])

# Format for specific citation style if needed
run_script(f"{WS}/.claude/skills/citation-management/scripts/format_bibtex.py", ['my_review_references.bib', '--style', 'nature', '--output', 'formatted_refs.bib'])
```

## Search Strategies

### Google Scholar Best Practices

**Finding Seminal and High-Impact Papers** (CRITICAL):

Always prioritize papers based on citation count, venue quality, and author reputation:

**Citation Count Thresholds:**
| Paper Age | Citations | Classification |
|-----------|-----------|----------------|
| 0-3 years | 20+ | Noteworthy |
| 0-3 years | 100+ | Highly Influential |
| 3-7 years | 100+ | Significant |
| 3-7 years | 500+ | Landmark Paper |
| 7+ years | 500+ | Seminal Work |
| 7+ years | 1000+ | Foundational |

**Venue Quality Tiers:**
- **Tier 1 (Prefer):** Nature, Science, Cell, NEJM, Lancet, JAMA, PNAS
- **Tier 2 (High Priority):** Impact Factor >10, top conferences (NeurIPS, ICML, ICLR)
- **Tier 3 (Good):** Specialized journals (IF 5-10)
- **Tier 4 (Sparingly):** Lower-impact peer-reviewed venues

**Engineering Venue Quality Tiers:**
- **Tier 1 (Prefer):** Nature Energy, Nature Structural & Molecular Biology, PNAS (engineering topics)
- **Tier 2 (High Priority):** J. Structural Engineering (ASCE), Applied Energy, Energy & Environmental Science, Engineering Structures, Computer Methods in Applied Mechanics and Engineering (CMAME), Mechanical Systems and Signal Processing (MSSP)
- **Tier 3 (Good):** Energy and Buildings, Building and Environment, Construction and Building Materials, Automation in Construction, J. Bridge Engineering, Structural Health Monitoring
- **Tier 4 (Acceptable):** Advances in Structural Engineering, Journal of Computing in Civil Engineering, Structures, Thin-Walled Structures
- **Top Conferences:** ASCE Structures Congress, ICOSSAR, WCEE, IBPSA Building Simulation, IEEE PES General Meeting, SMiRT

**Author Reputation Indicators:**
- Senior researchers with h-index >40
- Multiple publications in Tier-1 venues
- Leadership at recognized institutions
- Awards and editorial positions

**Search Strategies for High-Impact Papers:**
- Sort by citation count (most cited first)
- Look for review articles from Tier-1 journals for overview
- Check "Cited by" for impact assessment and recent follow-up work
- Use citation alerts for tracking new citations to key papers
- Filter by top venues using `source:Nature` or `source:Science`
- Search for papers by known field leaders using `author:LastName`

**Advanced Operators** (full list in `references/google_scholar_search.md`):
```
"exact phrase"           # Exact phrase matching
author:lastname          # Search by author
intitle:keyword          # Search in title only
source:journal           # Search specific journal
-exclude                 # Exclude terms
OR                       # Alternative terms
2020..2024              # Year range
```

**Example Searches**:
```
# Find recent reviews on a topic
"CRISPR" intitle:review 2023..2024

# Find papers by specific author on topic
author:Church "synthetic biology"

# Find highly cited foundational work
"deep learning" 2012..2015 sort:citations

# Exclude surveys and focus on methods
"protein folding" -survey -review intitle:method
```

### PubMed Best Practices

**Using MeSH Terms**:
MeSH (Medical Subject Headings) provides controlled vocabulary for precise searching.

1. **Find MeSH terms** at https://meshb.nlm.nih.gov/search
2. **Use in queries**: `"Diabetes Mellitus, Type 2"[MeSH]`
3. **Combine with keywords** for comprehensive coverage

**Field Tags**:
```
[Title]              # Search in title only
[Title/Abstract]     # Search in title or abstract
[Author]             # Search by author name
[Journal]            # Search specific journal
[Publication Date]   # Date range
[Publication Type]   # Article type
[MeSH]              # MeSH term
```

**Building Complex Queries**:
```bash
# Clinical trials on diabetes treatment published recently
"Diabetes Mellitus, Type 2"[MeSH] AND "Drug Therapy"[MeSH] 
AND "Clinical Trial"[Publication Type] AND 2020:2024[Publication Date]

# Reviews on CRISPR in specific journal
"CRISPR-Cas Systems"[MeSH] AND "Nature"[Journal] AND "Review"[Publication Type]

# Specific author's recent work
"Smith AB"[Author] AND cancer[Title/Abstract] AND 2022:2024[Publication Date]
```

**E-utilities for Automation**:
The scripts use NCBI E-utilities API for programmatic access:
- **ESearch**: Search and retrieve PMIDs
- **EFetch**: Retrieve full metadata
- **ESummary**: Get summary information
- **ELink**: Find related articles

Use built-in `academic_search` for PubMed queries and `extract_metadata.py --pmid <PMID>` for E-utilities metadata retrieval.

#### Engineering Database Search

Engineering research requires specialized databases beyond Google Scholar and PubMed.

**IEEE Xplore** (for IEEE/IET publications, standards, conference proceedings):
```bash
# Search IEEE Xplore via Google Scholar with source filter
run_script(f"{WS}/.claude/skills/citation-management/scripts/search_google_scholar.py", ['finite element analysis seismic', '--source', 'IEEE', '--limit', '50', '--output', 'ieee_structural.json'])

# Or use direct Google Scholar operator
# site:ieeexplore.ieee.org "structural health monitoring" 2020..2024
```

**ASCE Library** (for ASCE journals: J. Structural Engineering, J. Bridge Engineering, etc.):
```bash
run_script(f"{WS}/.claude/skills/citation-management/scripts/search_google_scholar.py", ['buckling-restrained brace seismic performance', '--source', 'Journal of Structural Engineering', '--limit', '50', '--output', 'asce_structural.json'])
```

**Engineering Village / Compendex** (broadest engineering coverage — access via institution):
- Primary database for ALL engineering disciplines
- Covers: civil, mechanical, electrical, chemical, environmental engineering
- Includes conference proceedings, journals, technical reports
- Use controlled vocabulary: "Finite element method" not just "FEM"
- Access: https://www.engineeringvillage.com/ (institutional subscription)

**Scopus** (multidisciplinary, strong in engineering):
```bash
run_script(f"{WS}/.claude/skills/parallel-web/scripts/parallel_web.py", ['search'])
  "scopus structural health monitoring machine learning 2020 2024" \
  -o sources/search_scopus_shm.md
```

**DOE OSTI** (US Department of Energy — energy, buildings, materials):
- Free, open access: https://www.osti.gov/
- Covers: building energy, renewable energy, materials science, grid technology
- Best for: EnergyPlus documentation, DOE building stock data, NREL reports

**NREL Technical Reports** (National Renewable Energy Laboratory):
- Free: https://www.nrel.gov/research/publications.html
- Covers: solar, wind, energy efficiency, buildings, grid integration

**TRID** (Transportation Research International Documentation):
- Free: https://trid.trb.org/
- Covers: transportation infrastructure, bridges, pavements, traffic engineering

**ISO / ASTM / ASCE Standards** (cite as @misc or @techreport):
```bibtex
@techreport{ASCE7-22,
  author      = {{American Society of Civil Engineers}},
  title       = {Minimum Design Loads and Associated Criteria for Buildings and Other Structures},
  institution = {ASCE},
  year        = {2022},
  number      = {ASCE/SEI 7-22},
  doi         = {10.1061/9780784415788}
}

@techreport{ISO14040,
  author      = {{International Organization for Standardization}},
  title       = {Environmental Management — Life Cycle Assessment — Principles and Framework},
  institution = {ISO},
  year        = {2006},
  number      = {ISO 14040:2006}
}
```

**Engineering Citation Key Conventions**:
- Use: `AuthorYEARkeyword` format — e.g., `Smith2021seismic`, `Jones2022lca`
- For standards: `ASCE7-22`, `ACI318-19`, `ISO14040-2006`
- For reports: `NREL2023buildingstock`, `DOE2022comstock`

## Tools and Scripts

### search_google_scholar.py (Optional — requires `scholarly`)

Optional helper to search Google Scholar and export results. **Not installed by default**; for normal workflows use the built-in `academic_search` tool instead.

**Features**:
- Automated searching with rate limiting
- Pagination support
- Year range filtering
- Export to JSON or BibTeX
- Citation count information

**Usage**:
```bash
# Basic search
run_script(f"{WS}/.claude/skills/citation-management/scripts/search_google_scholar.py", ['quantum computing'])

# Advanced search with filters
run_script(f"{WS}/.claude/skills/citation-management/scripts/search_google_scholar.py", ['quantum computing', '--year-start', '2020', '--year-end', '2024', '--limit', '100', '--sort-by', 'citations', '--output', 'quantum_papers.json'])

# Export directly to BibTeX
run_script(f"{WS}/.claude/skills/citation-management/scripts/search_google_scholar.py", ['machine learning', '--limit', '50', '--format', 'bibtex', '--output', 'ml_papers.bib'])
```

### Built-in Academic Search & Citation Verification

Use the built-in `academic_search` tool for multi-database paper discovery (PubMed, Semantic Scholar, OpenAlex, Crossref, arXiv) and `verify_citations` for DOI/citation verification before using local BibTeX scripts.

### extract_metadata.py

Extract complete metadata from paper identifiers.

**Features**:
- Supports DOI, PMID, arXiv ID, URL
- Queries CrossRef, PubMed, arXiv APIs
- Handles multiple identifier types
- Batch processing
- Multiple output formats

**Usage**:
```bash
# Single DOI
run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ['--doi', '10.1038/s41586-021-03819-2'])

# Single PMID
run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ['--pmid', '34265844'])

# Single arXiv ID
run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ['--arxiv', '2103.14030'])

# From URL
run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ['--url', 'https://www.nature.com/articles/s41586-021-03819-2'])

# Batch processing (file with one identifier per line)
run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ['--input', 'paper_ids.txt', '--output', 'references.bib'])

# Different output formats (json, bibtex, or yaml)
run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ['--doi', '10.1038/nature12345', '--format', 'json'])  # or 'bibtex', 'yaml'
```

### validate_citations.py

Validate BibTeX entries for accuracy and completeness.

**Features**:
- DOI verification via doi.org and CrossRef
- Required field checking
- Duplicate detection
- Format validation
- Auto-fix common issues
- Detailed reporting

**Usage**:
```bash
# Basic validation
run_script(f"{WS}/.claude/skills/citation-management/scripts/validate_citations.py", ['references.bib'])

# With auto-fix
run_script(f"{WS}/.claude/skills/citation-management/scripts/validate_citations.py", ['references.bib', '--auto-fix', '--output', 'fixed_references.bib'])

# Detailed validation report
run_script(f"{WS}/.claude/skills/citation-management/scripts/validate_citations.py", ['references.bib', '--report', 'validation_report.json', '--verbose'])

# Only check DOIs
run_script(f"{WS}/.claude/skills/citation-management/scripts/validate_citations.py", ['references.bib', '--check-dois-only'])
```

### format_bibtex.py

Format and clean BibTeX files.

**Features**:
- Standardize formatting
- Sort entries (by key, year, author)
- Remove duplicates
- Validate syntax
- Fix common errors
- Enforce citation key conventions

**Usage**:
```bash
# Basic formatting
run_script(f"{WS}/.claude/skills/citation-management/scripts/format_bibtex.py", ['references.bib'])

# Sort by year (newest first)
run_script(f"{WS}/.claude/skills/citation-management/scripts/format_bibtex.py", ['references.bib', '--sort', 'year', '--descending', '--output', 'sorted_refs.bib'])

# Remove duplicates
run_script(f"{WS}/.claude/skills/citation-management/scripts/format_bibtex.py", ['references.bib', '--deduplicate', '--output', 'clean_refs.bib'])

# Complete cleanup
run_script(f"{WS}/.claude/skills/citation-management/scripts/format_bibtex.py", ['references.bib', '--deduplicate', '--sort', 'year', '--validate', '--auto-fix', '--output', 'final_refs.bib'])
```

### doi_to_bibtex.py

Quick DOI to BibTeX conversion.

**Features**:
- Fast single DOI conversion
- Batch processing
- Multiple output formats
- Clipboard support

**Usage**:
```bash
# Single DOI
run_script(f"{WS}/.claude/skills/citation-management/scripts/doi_to_bibtex.py", ['10.1038/s41586-021-03819-2'])

# Multiple DOIs
run_script(f"{WS}/.claude/skills/citation-management/scripts/doi_to_bibtex.py", [])
  10.1038/nature12345 \
  10.1126/science.abc1234 \
  10.1016/j.cell.2023.01.001

# From file (one DOI per line)
run_script(f"{WS}/.claude/skills/citation-management/scripts/doi_to_bibtex.py", ['--input', 'dois.txt', '--output', 'references.bib'])

# Copy to clipboard
run_script(f"{WS}/.claude/skills/citation-management/scripts/doi_to_bibtex.py", ['10.1038/nature12345', '--clipboard'])
```

## Best Practices

### Search Strategy

1. **Start broad, then narrow**:
   - Begin with general terms to understand the field
   - Refine with specific keywords and filters
   - Use synonyms and related terms

2. **Use multiple sources**:
   - Google Scholar for comprehensive coverage
   - PubMed for biomedical focus
   - arXiv for preprints
   - Combine results for completeness

3. **Leverage citations**:
   - Check "Cited by" for seminal papers
   - Review references from key papers
   - Use citation networks to discover related work

4. **Document your searches**:
   - Save search queries and dates
   - Record number of results
   - Note any filters or restrictions applied

### Metadata Extraction

1. **Always use DOIs when available**:
   - Most reliable identifier
   - Permanent link to the publication
   - Best metadata source via CrossRef

2. **Verify extracted metadata**:
   - Check author names are correct
   - Verify journal/conference names
   - Confirm publication year
   - Validate page numbers and volume

3. **Handle edge cases**:
   - Preprints: Include repository and ID
   - Preprints later published: Use published version
   - Conference papers: Include conference name and location
   - Book chapters: Include book title and editors

4. **Maintain consistency**:
   - Use consistent author name format
   - Standardize journal abbreviations
   - Use same DOI format (URL preferred)

### BibTeX Quality

1. **Follow conventions**:
   - Use meaningful citation keys (FirstAuthor2024keyword)
   - Protect capitalization in titles with {}
   - Use -- for page ranges (not single dash)
   - Include DOI field for all modern publications

2. **Keep it clean**:
   - Remove unnecessary fields
   - No redundant information
   - Consistent formatting
   - Validate syntax regularly

3. **Organize systematically**:
   - Sort by year or topic
   - Group related papers
   - Use separate files for different projects
   - Merge carefully to avoid duplicates

### Validation

1. **Validate early and often**:
   - Check citations when adding them
   - Validate complete bibliography before submission
   - Re-validate after any manual edits

2. **Fix issues promptly**:
   - Broken DOIs: Find correct identifier
   - Missing fields: Extract from original source
   - Duplicates: Choose best version, remove others
   - Format errors: Use auto-fix when safe

3. **Manual review for critical citations**:
   - Verify key papers cited correctly
   - Check author names match publication
   - Confirm page numbers and volume
   - Ensure URLs are current

## Common Pitfalls to Avoid

1. **Single source bias**: Only using Google Scholar or PubMed
   - **Solution**: Search multiple databases for comprehensive coverage

2. **Accepting metadata blindly**: Not verifying extracted information
   - **Solution**: Spot-check extracted metadata against original sources

3. **Ignoring DOI errors**: Broken or incorrect DOIs in bibliography
   - **Solution**: Run validation before final submission

4. **Inconsistent formatting**: Mixed citation key styles, formatting
   - **Solution**: Use format_bibtex.py to standardize

5. **Duplicate entries**: Same paper cited multiple times with different keys
   - **Solution**: Use duplicate detection in validation

6. **Missing required fields**: Incomplete BibTeX entries (volume, pages, DOI missing)
   - **Solution**: Run Phase 2.5 metadata enrichment — web search for every missing field before proceeding. NEVER leave an @article entry without volume, pages, and DOI.

7. **Outdated preprints**: Citing preprint when published version exists
   - **Solution**: Check if preprints have been published, update to journal version

8. **Special character issues**: Broken LaTeX compilation due to characters
   - **Solution**: Use proper escaping or Unicode in BibTeX

9. **No validation before submission**: Submitting with citation errors
   - **Solution**: Always run validation as final check

10. **Manual BibTeX entry**: Typing entries by hand
    - **Solution**: Always extract from metadata sources using scripts

## Example Workflows

### Example 1: Building a Bibliography for a Paper

```bash
# Step 1: Find key papers on your topic using built-in `academic_search`
# e.g. academic_search('transformer neural networks') and academic_search('deep learning medical imaging')
# Save/export DOIs or search results to `transformers_results.json` and `medical_dl_results.json`

# Step 2: Extract metadata from search results
run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ['--input', 'transformers_results.json', '--output', 'transformers.bib'])

run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ['--input', 'medical_dl_results.json', '--output', 'medical.bib'])

# Step 3: Add specific papers you already know
run_script(f"{WS}/.claude/skills/citation-management/scripts/doi_to_bibtex.py", ['10.1038/s41586-021-03819-2', '10.1126/science.aam9317', '--output', 'specific.bib'])

# Step 4: Combine all BibTeX files
cat transformers.bib medical.bib specific.bib > combined.bib

# Step 5: Format and deduplicate
run_script(f"{WS}/.claude/skills/citation-management/scripts/format_bibtex.py", ['combined.bib', '--deduplicate', '--sort', 'year', '--descending', '--output', 'formatted.bib'])

# Step 6: Validate
run_script(f"{WS}/.claude/skills/citation-management/scripts/validate_citations.py", ['formatted.bib', '--auto-fix', '--report', 'validation.json', '--output', 'final_references.bib'])

# Step 7: Review any issues
cat validation.json | grep -A 3 '"errors"'

# Step 8: Use in LaTeX
# \bibliography{final_references}
```

### Example 2: Converting a List of DOIs

```bash
# You have a text file with DOIs (one per line)
# dois.txt contains:
# 10.1038/s41586-021-03819-2
# 10.1126/science.aam9317
# 10.1016/j.cell.2023.01.001

# Convert all to BibTeX
run_script(f"{WS}/.claude/skills/citation-management/scripts/doi_to_bibtex.py", ['--input', 'dois.txt', '--output', 'references.bib'])

# Validate the result
run_script(f"{WS}/.claude/skills/citation-management/scripts/validate_citations.py", ['references.bib', '--verbose'])
```

### Example 3: Cleaning an Existing BibTeX File

```bash
# You have a messy BibTeX file from various sources
# Clean it up systematically

# Step 1: Format and standardize
run_script(f"{WS}/.claude/skills/citation-management/scripts/format_bibtex.py", ['messy_references.bib', '--output', 'step1_formatted.bib'])

# Step 2: Remove duplicates
run_script(f"{WS}/.claude/skills/citation-management/scripts/format_bibtex.py", ['step1_formatted.bib', '--deduplicate', '--output', 'step2_deduplicated.bib'])

# Step 3: Validate and auto-fix
run_script(f"{WS}/.claude/skills/citation-management/scripts/validate_citations.py", ['step2_deduplicated.bib', '--auto-fix', '--output', 'step3_validated.bib'])

# Step 4: Sort by year
run_script(f"{WS}/.claude/skills/citation-management/scripts/format_bibtex.py", ['step3_validated.bib', '--sort', 'year', '--descending', '--output', 'clean_references.bib'])

# Step 5: Final validation report
run_script(f"{WS}/.claude/skills/citation-management/scripts/validate_citations.py", ['clean_references.bib', '--report', 'final_validation.json', '--verbose'])

# Review report
cat final_validation.json
```

### Example 4: Finding and Citing Seminal Papers

```bash
# Find highly cited papers on a topic
run_script(f"{WS}/.claude/skills/citation-management/scripts/search_google_scholar.py", ['AlphaFold protein structure', '--year-start', '2020', '--year-end', '2024', '--sort-by', 'citations', '--limit', '20', '--output', 'alphafold_seminal.json'])

# Extract the top 10 by citation count
# (script will have included citation counts in JSON)

# Convert to BibTeX
run_script(f"{WS}/.claude/skills/citation-management/scripts/extract_metadata.py", ['--input', 'alphafold_seminal.json', '--output', 'alphafold_refs.bib'])

# The BibTeX file now contains the most influential papers
```

## Integration with Other Skills

### Literature Review Skill

**Citation Management** provides the technical infrastructure for **Literature Review**:

- **Literature Review**: Multi-database systematic search and synthesis
- **Citation Management**: Metadata extraction and validation

**Combined workflow**:
1. Use literature-review for systematic search methodology
2. Use citation-management to extract and validate citations
3. Use literature-review to synthesize findings
4. Use citation-management to ensure bibliography accuracy

### Scientific Writing Skill

**Citation Management** ensures accurate references for **Scientific Writing**:

- Export validated BibTeX for use in LaTeX manuscripts
- Verify citations match publication standards
- Format references according to journal requirements

### Venue Templates Skill

**Citation Management** works with **Venue Templates** for submission-ready manuscripts:

- Different venues require different citation styles
- Generate properly formatted references
- Validate citations meet venue requirements

## Resources

### Bundled Resources

**References** (in `references/`):
- `google_scholar_search.md`: Complete Google Scholar search guide
- `metadata_extraction.md`: Metadata sources and field requirements
- `citation_validation.md`: Validation criteria and quality checks
- `bibtex_formatting.md`: BibTeX entry types and formatting rules

**Scripts** (in `scripts/`):
- `search_google_scholar.py`: Google Scholar search automation
- `extract_metadata.py`: Universal metadata extractor
- `validate_citations.py`: Citation validation and verification
- `format_bibtex.py`: BibTeX formatter and cleaner
- `doi_to_bibtex.py`: Quick DOI to BibTeX converter

**Assets** (in `assets/`):
- `bibtex_template.bib`: Example BibTeX entries for all types
- `citation_checklist.md`: Quality assurance checklist

### External Resources

**Search Engines**:
- Google Scholar: https://scholar.google.com/
- PubMed: https://pubmed.ncbi.nlm.nih.gov/
- PubMed Advanced Search: https://pubmed.ncbi.nlm.nih.gov/advanced/

**Engineering Databases**:
- IEEE Xplore: https://ieeexplore.ieee.org/
- ASCE Library: https://ascelibrary.org/
- Engineering Village (Compendex): https://www.engineeringvillage.com/
- DOE OSTI: https://www.osti.gov/
- NREL Publications: https://www.nrel.gov/research/publications.html
- TRID Transportation: https://trid.trb.org/
- IPCC Reports: https://www.ipcc.ch/reports/
- ISO Standards: https://www.iso.org/standards.html
- ASTM Standards: https://www.astm.org/

**Metadata APIs**:
- CrossRef API: https://api.crossref.org/
- PubMed E-utilities: https://www.ncbi.nlm.nih.gov/books/NBK25501/
- arXiv API: https://arxiv.org/help/api/
- DataCite API: https://api.datacite.org/

**Tools and Validators**:
- MeSH Browser: https://meshb.nlm.nih.gov/search
- DOI Resolver: https://doi.org/
- BibTeX Format: http://www.bibtex.org/Format/

**Citation Styles**:
- BibTeX documentation: http://www.bibtex.org/
- LaTeX bibliography management: https://www.overleaf.com/learn/latex/Bibliography_management

## Dependencies

### Required Python Packages

```bash
# Core dependencies
pip install requests  # HTTP requests for APIs
pip install bibtexparser  # BibTeX parsing and formatting
pip install biopython  # PubMed E-utilities access

# Optional (only needed if using the optional search_google_scholar.py script; not installed by default)
# Prefer built-in academic_search instead of scraping Google Scholar.
# pip install scholarly
```

### Optional Tools

```bash
# For advanced validation
pip install crossref-commons  # Enhanced CrossRef API access
pip install pylatexenc  # LaTeX special character handling
```

## Summary

The citation-management skill provides:

1. **Comprehensive search capabilities** for Google Scholar and PubMed
2. **Automated metadata extraction** from DOI, PMID, arXiv ID, URLs
3. **Citation validation** with DOI verification and completeness checking
4. **BibTeX formatting** with standardization and cleaning tools
5. **Quality assurance** through validation and reporting
6. **Integration** with scientific writing workflow
7. **Reproducibility** through documented search and extraction methods

Use this skill to maintain accurate, complete citations throughout your research and ensure publication-ready bibliographies.

