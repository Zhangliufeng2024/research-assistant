---
name: literature-review
description: Conduct comprehensive, systematic literature reviews using multiple academic databases (PubMed, arXiv, bioRxiv, Semantic Scholar, Scopus, Web of Science, IEEE Xplore, ASCE Library, Compendex, ACM DL, DBLP, etc.). This skill should be used when conducting systematic literature reviews, meta-analyses, research synthesis, or comprehensive literature searches across biomedical, engineering, computer science, environmental science, and technical domains. Creates professionally formatted markdown documents and docx (PaperBuilder)s with verified citations in multiple citation styles (APA, Nature, Vancouver, IEEE, etc.).
allowed-tools: [Read, Write, Edit, Bash]
---

# Literature Review

## Overview

Conduct systematic, comprehensive literature reviews following rigorous academic methodology. Search multiple literature databases, synthesize findings thematically, verify all citations for accuracy, and generate professional output documents in markdown and docx (PaperBuilder) formats.

This skill integrates with multiple scientific skills for database access (gget, bioservices, datacommons-client) and provides specialized tools for citation verification, result aggregation, and document generation.

## When to Use This Skill

Use this skill when:
- Conducting a systematic literature review for research or publication
- Synthesizing current knowledge on a specific topic across multiple sources
- Performing meta-analysis or scoping reviews
- Writing the literature review section of a research paper or thesis
- Investigating the state of the art in a research domain
- Identifying research gaps and future directions
- Requiring verified citations and professional formatting

## Visual Enhancement with Scientific Schematics

**⚠️ MANDATORY: Every literature review MUST include at least 1-2 AI-generated figures using the scientific-schematics skill.**

This is not optional. Literature reviews without visual elements are incomplete. Before finalizing any document:
1. Generate at minimum ONE schematic or diagram (e.g., PRISMA flow diagram for systematic reviews)
2. Prefer 2-3 figures for comprehensive reviews (search strategy flowchart, thematic synthesis diagram, conceptual framework)

**How to generate figures:**
- Use the **scientific-schematics** skill to generate AI-powered publication-quality diagrams
- Simply describe your desired diagram in natural language
- Nano Banana Pro will automatically generate, review, and refine the schematic

**How to generate schematics:**
```bash
run_script(f"{WS}/.claude/skills/literature-review/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ["your diagram description", "-o", "figures/output.png"])
```

The AI will automatically:
- Create publication-quality images with proper formatting
- Review and refine through multiple iterations
- Ensure accessibility (colorblind-friendly, high contrast)
- Save outputs in the figures/ directory

**When to add schematics:**
- PRISMA flow diagrams for systematic reviews
- Literature search strategy flowcharts
- Thematic synthesis diagrams
- Research gap visualization maps
- Citation network diagrams
- Conceptual framework illustrations
- Any complex concept that benefits from visualization

For detailed guidance on creating schematics, refer to the scientific-schematics skill documentation.

---

## Core Workflow

Literature reviews follow a structured, multi-phase workflow:

### Phase 1: Planning and Scoping

1. **Define Research Question**: Use appropriate framework for the domain:
   - **PICO** (clinical/biomedical): Population, Intervention, Comparison, Outcome
     - Example: "What is the efficacy of CRISPR-Cas9 (I) for treating sickle cell disease (P) compared to standard care (C)?"
   - **PEO** (engineering): Population/Problem, Exposure/Intervention, Outcome
     - Example: "What is the effectiveness of FRP wrapping (E) for strengthening concrete columns (P) in improving load capacity (O)?"
   - **PICO variant** (computer science): Problem, Intervention, Comparison, Outcome
     - Example: "Can transformer models (I) improve code vulnerability detection (P) compared to static analysis (C) in precision/recall (O)?"
   - **PCC** (environmental): Population, Concept, Context
     - Example: "How do constructed wetlands (C) affect heavy metal removal (C) in urban stormwater (P) under temperate climates (C)?"

2. **Establish Scope and Objectives**:
   - Define clear, specific research questions
   - Determine review type (narrative, systematic, scoping, meta-analysis)
   - Set boundaries (time period, geographic scope, study types)

3. **Develop Search Strategy**:
   - Identify 2-4 main concepts from research question
   - List synonyms, abbreviations, and related terms for each concept
   - Plan Boolean operators (AND, OR, NOT) to combine terms
   - Select minimum 3 complementary databases

4. **Set Inclusion/Exclusion Criteria**:
   - Date range (e.g., last 10 years: 2015-2024)
   - Language (typically English, or specify multilingual; for Chinese-language searches, use CNKI/Wanfang with Chinese terms and Baidu Scholar for cross-language discovery)
   - Publication types (peer-reviewed, preprints, reviews)
   - Study designs (RCTs, observational, in vitro, etc.)
   - Document all criteria clearly

### Phase 2: Systematic Literature Search

1. **Multi-Database Search**:

   Select databases appropriate for the domain:

   **Biomedical & Life Sciences:**
   - Use `gget` skill: `gget search pubmed "search terms"` for PubMed/PMC
   - Use `gget` skill: `gget search biorxiv "search terms"` for preprints
   - Use `bioservices` skill for ChEMBL, KEGG, UniProt, etc.

   **General Scientific Literature:**
   - Search arXiv via direct API (preprints in physics, math, CS, q-bio)
   - Search Semantic Scholar via API (200M+ papers, cross-disciplinary)
   - Use Google Scholar for comprehensive coverage (manual or careful scraping)

   **Engineering (Civil, Structural, Geotechnical):**
   - Search Scopus or Web of Science via institutional API (broad engineering)
   - Search ASCE Library for civil engineering journals and standards
   - Search Compendex / Engineering Village for comprehensive engineering
   - Use Google Scholar for conference proceedings and grey literature

   **Computer Science & Machine Learning:**
   - Search DBLP via free API (CS bibliography, 6M+ publications)
   - Search ACM Digital Library for full-text CS publications
   - Search IEEE Xplore for applications, signal processing, robotics
   - Search arXiv cs.* and stat.ML categories for preprints

   **Environmental Engineering:**
   - Search Scopus or Web of Science (Environmental Sciences category)
   - Search EPA Publications (NSCEP) for regulatory and technical documents
   - Search GeoRef for geological and hydrogeological literature
   - Search Compendex for applied environmental engineering
   - For Chinese-language environmental literature: search CNKI and Wanfang Data (use `主题`/`关键词` fields with Chinese terms)

   **Specialized Databases:**
   - Use `gget alphafold` for protein structures
   - Use `gget cosmic` for cancer genomics
   - Use `datacommons-client` for demographic/statistical data
   - Use specialized databases as appropriate for the domain

2. **Document Search Parameters**:
   ```markdown
   ## Search Strategy

   ### Database: PubMed
   - **Date searched**: 2024-10-25
   - **Date range**: 2015-01-01 to 2024-10-25
   - **Search string**:
     ```
     ("CRISPR"[Title] OR "Cas9"[Title])
     AND ("sickle cell"[MeSH] OR "SCD"[Title/Abstract])
     AND 2015:2024[Publication Date]
     ```
   - **Results**: 247 articles
   ```

   Repeat for each database searched.

3. **Export and Aggregate Results**:
   - Export results in JSON format from each database
   - Combine all results into a single file
   - Use `scripts/search_databases.py` for post-processing:
     ```bash
     run_script(f"{WS}/.claude/skills/literature-review/scripts/search_databases.py", ["combined_results.json"])
       --deduplicate \
       --format markdown \
       --output aggregated_results.md
     ```

### Phase 3: Screening and Selection

1. **Deduplication**:
   ```bash
   run_script(f"{WS}/.claude/skills/literature-review/scripts/search_databases.py", ["results.json", "--deduplicate", "--output", "unique_results.json"])
   ```
   - Removes duplicates by DOI (primary) or title (fallback)
   - Document number of duplicates removed

2. **Title Screening**:
   - Review all titles against inclusion/exclusion criteria
   - Exclude obviously irrelevant studies
   - Document number excluded at this stage

3. **Abstract Screening**:
   - Read abstracts of remaining studies
   - Apply inclusion/exclusion criteria rigorously
   - Document reasons for exclusion

4. **Full-Text Screening**:
   - Obtain full texts of remaining studies
   - Conduct detailed review against all criteria
   - Document specific reasons for exclusion
   - Record final number of included studies

5. **Create PRISMA Flow Diagram**:
   ```
   Initial search: n = X
   ├─ After deduplication: n = Y
   ├─ After title screening: n = Z
   ├─ After abstract screening: n = A
   └─ Included in review: n = B
   ```

### Phase 4: Data Extraction and Quality Assessment

1. **Extract Key Data** from each included study:
   - Study metadata (authors, year, journal, DOI)
   - Study design and methods
   - Sample size and population characteristics
   - Key findings and results
   - Limitations noted by authors
   - Funding sources and conflicts of interest

2. **Assess Study Quality**:
   - **For RCTs**: Use Cochrane Risk of Bias tool
   - **For observational studies**: Use Newcastle-Ottawa Scale
   - **For systematic reviews**: Use AMSTAR 2
   - **For animal studies**: Use SYRCLE's Risk of Bias tool
   - **For engineering experiments**: Assess material characterization, code/standard comparison, repeatability, safety factors
   - **For computational/ML studies**: Check reproducibility (code/data availability, seeds, baselines, ablation)
   - **For environmental studies**: Verify QA/QC procedures, LCA completeness, sampling design
   - Rate each study: High, Moderate, Low, or Very Low quality
   - Consider excluding very low-quality studies

3. **Organize by Themes**:
   - Identify 3-5 major themes across studies
   - Group studies by theme (studies may appear in multiple themes)
   - Note patterns, consensus, and controversies

### Phase 5: Synthesis and Analysis

1. **Create Review Document** from template:
   ```bash
   cp assets/review_template.md my_literature_review.md
   ```

2. **Write Thematic Synthesis** (NOT study-by-study summaries):
   - Organize Results section by themes or research questions
   - Synthesize findings across multiple studies within each theme
   - Compare and contrast different approaches and results
   - Identify consensus areas and points of controversy
   - Highlight the strongest evidence

   Example structure:
   ```markdown
   #### 3.3.1 Theme: CRISPR Delivery Methods

   Multiple delivery approaches have been investigated for therapeutic
   gene editing. Viral vectors (AAV) were used in 15 studies^1-15^ and
   showed high transduction efficiency (65-85%) but raised immunogenicity
   concerns^3,7,12^. In contrast, lipid nanoparticles demonstrated lower
   efficiency (40-60%) but improved safety profiles^16-23^.
   ```

3. **Critical Analysis**:
   - Evaluate methodological strengths and limitations across studies
   - Assess quality and consistency of evidence
   - Identify knowledge gaps and methodological gaps
   - Note areas requiring future research

4. **Write Discussion**:
   - Interpret findings in broader context
   - Discuss clinical, practical, or research implications
   - Acknowledge limitations of the review itself
   - Compare with previous reviews if applicable
   - Propose specific future research directions

### Phase 6: Citation Verification

**CRITICAL**: All citations must be verified for accuracy before final submission.

1. **Verify All DOIs**:
   ```bash
   run_script(f"{WS}/.claude/skills/literature-review/scripts/verify_citations.py", ["my_literature_review.md"])
   ```

   This script:
   - Extracts all DOIs from the document
   - Verifies each DOI resolves correctly
   - Retrieves metadata from CrossRef
   - Generates verification report
   - Outputs properly formatted citations

2. **Review Verification Report**:
   - Check for any failed DOIs
   - Verify author names, titles, and publication details match
   - Correct any errors in the original document
   - Re-run verification until all citations pass

3. **Format Citations Consistently**:
   - Choose one citation style and use throughout (see `references/citation_styles.md`)
   - Common styles: APA, Nature, Vancouver, Chicago, IEEE
   - Use verification script output to format citations correctly
   - Ensure in-text citations match reference list format

### Phase 7: Document Generation

1. **Generate docx (PaperBuilder)**:
   ```bash
   run_script(f"{WS}/.claude/skills/literature-review/scripts/generate_pdf.py", ["my_literature_review.md"])
     --citation-style apa \
     --output my_review.pdf
   ```

   Options:
   - `--citation-style`: apa, nature, chicago, vancouver, ieee
   - `--no-toc`: Disable table of contents
   - `--no-numbers`: Disable section numbering
   - `--check-deps`: Check if pandoc/xelatex are installed

2. **Review Final Output**:
   - Check docx (PaperBuilder) formatting and layout
   - Verify all sections are present
   - Ensure citations render correctly
   - Check that figures/tables appear properly
   - Verify table of contents is accurate

3. **Quality Checklist**:
   - [ ] All DOIs verified with verify_citations.py
   - [ ] Citations formatted consistently
   - [ ] PRISMA flow diagram included (for systematic reviews)
   - [ ] Search methodology fully documented
   - [ ] Inclusion/exclusion criteria clearly stated
   - [ ] Results organized thematically (not study-by-study)
   - [ ] Quality assessment completed
   - [ ] Limitations acknowledged
   - [ ] References complete and accurate
   - [ ] docx (PaperBuilder) generates without errors

## Database-Specific Search Guidance

### PubMed / PubMed Central

Access via `gget` skill:
```bash
# Search PubMed
gget search pubmed "CRISPR gene editing" -l 100

# Search with filters
# Use PubMed Advanced Search Builder to construct complex queries
# Then execute via gget or direct Entrez API
```

**Search tips**:
- Use MeSH terms: `"sickle cell disease"[MeSH]`
- Field tags: `[Title]`, `[Title/Abstract]`, `[Author]`
- Date filters: `2020:2024[Publication Date]`
- Boolean operators: AND, OR, NOT
- See MeSH browser: https://meshb.nlm.nih.gov/search

### bioRxiv / medRxiv

Access via `gget` skill:
```bash
gget search biorxiv "CRISPR sickle cell" -l 50
```

**Important considerations**:
- Preprints are not peer-reviewed
- Verify findings with caution
- Check if preprint has been published (CrossRef)
- Note preprint version and date

### arXiv

Access via direct API or WebFetch:
```python
# Example search categories:
# q-bio.QM (Quantitative Methods)
# q-bio.GN (Genomics)
# q-bio.MN (Molecular Networks)
# cs.LG (Machine Learning)
# stat.ML (Machine Learning Statistics)

# Search format: category AND terms
search_query = "cat:q-bio.QM AND ti:\"single cell sequencing\""
```

### Semantic Scholar

Access via direct API (requires API key, or use free tier):
- 200M+ papers across all fields
- Excellent for cross-disciplinary searches
- Provides citation graphs and paper recommendations
- Use for finding highly influential papers

### Specialized Biomedical Databases

Use appropriate skills:
- **ChEMBL**: `bioservices` skill for chemical bioactivity
- **UniProt**: `gget` or `bioservices` skill for protein information
- **KEGG**: `bioservices` skill for pathways and genes
- **COSMIC**: `gget` skill for cancer mutations
- **AlphaFold**: `gget alphafold` for protein structures
- **PDB**: `gget` or direct API for experimental structures

### Scopus (Elsevier)

Access via institutional subscription or Scopus API:
```python
# Scopus Search API
# Example: structural health monitoring papers from 2020+
search_query = 'TITLE-ABS-KEY("structural health monitoring") AND PUBYEAR > 2019 AND DOCTYPE(ar)'
```

**Search tips**:
- Use TITLE-ABS-KEY() for title/abstract/keyword search
- Use PUBYEAR for date filtering
- Use DOCTYPE(ar) for articles, DOCTYPE(cp) for conference papers
- Excellent citation analysis and h-index tracking

### Web of Science (Clarivate)

Access via institutional subscription or API:
```python
# Web of Science query syntax
search_query = 'TS=("seismic retrofit" AND "reinforced concrete") AND PY=(2020-2024)'
```

**Search tips**:
- Use TS=(topic), TI=(title), AU=(author), PY=(publication year)
- Journal Impact Factor available for venue assessment
- Essential Science Indicators for identifying top papers

### IEEE Xplore

Access via IEEE Xplore API or direct search:
```python
# IEEE Xplore search
search_query = '"Document Title":"deep learning" AND "Abstract":"structural damage detection"'
```

**Best for**: Signal processing, communications, power systems, computer vision, robotics, and CS applications in engineering.

### ASCE Library

Access via institutional subscription:
- Search civil engineering journals (Journal of Structural Engineering, Journal of Geotechnical Engineering, etc.)
- Access ASCE standards and manuals of practice
- Filter by journal, conference proceeding, or standard

### Compendex / Engineering Village

Access via institutional subscription:
```python
# Compendex controlled vocabulary search
search_query = '{seismic retrofitting} WN KY AND {reinforced concrete} WN KY'
```

**Search tips**:
- Use Ei Thesaurus controlled terms (WN KY) for precise retrieval
- Covers all engineering disciplines (26M+ records)
- Faceted search by year, document type, treatment type

### ACM Digital Library

Access via institutional subscription or ACM API:
- Full-text of ACM publications spanning 50+ years
- Use ACM Computing Classification System (CCS) for topic hierarchy
- Best for: software engineering, HCI, AI/ML, systems, theory

### DBLP

Access via free API (no authentication):
```python
# DBLP API - search by author or venue
# Example: https://dblp.org/search/publ/api?q=transformer+attention&format=json
```

**Note**: Bibliographic metadata only (titles, authors, venues). Use alongside ACM/IEEE for full-text access.

### CNKI (中国知网)

Access via institutional subscription (https://www.cnki.net):
- Use `主题` (Topic) field for broad subject searches
- Use `篇名` (Title) and `关键词` (Keywords) for precise retrieval
- Filter by source type: 核心期刊 (core journals), CSSCI, CSCD, EI, SCI
- Supports BibTeX export via CNKI E-Study
- Best for: Chinese-language journal articles, dissertations, GB standards, conference proceedings

### Wanfang Data (万方数据)

Access via institutional subscription (https://www.wanfangdata.com.cn):
- Use `主题` and `关键词` fields for topic searches
- Strong for Chinese doctoral/master's dissertations (博士/硕士论文)
- Covers Chinese conference proceedings and technical standards
- Some open-access content available

### Baidu Scholar (百度学术)

Access free at https://xueshu.baidu.com:
- Cross-database discovery tool aggregating CNKI, Wanfang, CQVIP, PubMed, IEEE, Springer
- Useful for cross-language literature discovery (indexes both Chinese and English sources)
- Provides citation count overview across databases
- Links to publisher pages for full text

### Citation Chaining

Expand search via citation networks:

1. **Forward citations** (papers citing key papers):
   - Use Google Scholar "Cited by"
   - Use Semantic Scholar or OpenAlex APIs
   - Identifies newer research building on seminal work

2. **Backward citations** (references from key papers):
   - Extract references from included papers
   - Identify highly cited foundational work
   - Find papers cited by multiple included studies

### CS/AI Literature Databases

| Database | Coverage | Access Method |
|----------|----------|---------------|
| ACM Digital Library | CS conferences and journals | Web search / API |
| IEEE Xplore | Electrical engineering, CS | Web search / API |
| DBLP | CS bibliography (metadata) | https://dblp.org/search |
| arXiv (cs.*) | Preprints in CS/AI | Web search / API |
| Semantic Scholar | AI-powered paper search | https://api.semanticscholar.org |
| Google Scholar | Broad coverage all fields | Web search |
| Papers With Code | ML papers with implementations | https://paperswithcode.com |

### Engineering Literature Databases

| Database | Coverage | Access Method |
|----------|----------|---------------|
| ASCE Library | Civil engineering | Web search |
| ASME Digital Collection | Mechanical engineering | Web search |
| Scopus | Multidisciplinary (engineering focus) | Web search / API |
| Web of Science | Multidisciplinary (high-impact) | Web search |
| Compendex (Ei) | Engineering index | Web search |
| CNKI (中国知网) | Chinese academic papers | Web search |
| 万方数据 | Chinese academic papers | Web search |

### Carbon/Energy/HVAC Literature Databases

| Database | Coverage | Access Method |
|----------|----------|---------------|
| ASHRAE Technology Portal | HVAC and building energy | Web search |
| ScienceDirect - Energy | Energy systems | Web search |
| Google Scholar | Broad coverage | Web search |
| Web of Science | High-impact energy journals | Web search |

## Citation Style Guide

Detailed formatting guidelines are in `references/citation_styles.md`. Quick reference:

### APA (7th Edition)
- In-text: (Smith et al., 2023)
- Reference: Smith, J. D., Johnson, M. L., & Williams, K. R. (2023). Title. *Journal*, *22*(4), 301-318. https://doi.org/10.xxx/yyy

### Nature
- In-text: Superscript numbers^1,2^
- Reference: Smith, J. D., Johnson, M. L. & Williams, K. R. Title. *Nat. Rev. Drug Discov.* **22**, 301-318 (2023).

### Vancouver
- In-text: Superscript numbers^1,2^
- Reference: Smith JD, Johnson ML, Williams KR. Title. Nat Rev Drug Discov. 2023;22(4):301-18.

**Always verify_citations** with verify_citations.py before finalizing.

## Best Practices

### Prioritizing High-Impact Papers (CRITICAL)

**Always prioritize influential, highly-cited papers from reputable authors and top venues.** Quality matters more than quantity in literature reviews.

#### Citation Count Thresholds

Use citation counts to identify the most impactful papers:

| Paper Age | Citation Threshold | Classification |
|-----------|-------------------|----------------|
| 0-3 years | 20+ citations | Noteworthy |
| 0-3 years | 100+ citations | Highly Influential |
| 3-7 years | 100+ citations | Significant |
| 3-7 years | 500+ citations | Landmark Paper |
| 7+ years | 500+ citations | Seminal Work |
| 7+ years | 1000+ citations | Foundational |

#### Journal and Venue Tiers

Prioritize papers from higher-tier venues. Tier lists vary by domain:

**Biomedical / Clinical:**
- **Tier 1:** Nature, Science, Cell, NEJM, Lancet, JAMA, PNAS, Nature Medicine, Nature Biotechnology
- **Tier 2:** High-impact specialized journals (IF>10), Nature sub-journals (Nat. Chem., Nat. Mater., etc.)
- **Tier 3:** Respected specialized journals (IF 5-10)
- **Tier 4:** Lower-impact peer-reviewed venues

**Civil / Structural / Environmental Engineering:**
- **Tier 1:** Nature, Science, PNAS (if published there), Nature Sustainability, Nature Climate Change
- **Tier 2:** Engineering Structures (IF~5.5), Cement and Concrete Research (IF~11.3), J. Structural Eng. (ASCE), Water Research (IF~12.8), Environ. Sci. & Technol. (IF~11.4), J. Cleaner Production (IF~11.1)
- **Tier 3:** Construction and Building Materials, Computers & Structures, Soil Dynamics & Earthquake Eng., J. Environ. Eng. (ASCE), Chemosphere, Resources Conservation & Recycling
- **Tier 4:** Practice Periodical of Structural Design (ASCE), other ASCE practice journals

**Computer Science / Machine Learning:**
- **Tier 1 (Top Conferences):** NeurIPS, ICML, ICLR, CVPR, ICCV, ECCV, ACL, EMNLP, SIGCOMM, OSDI, SOSP, SIGMOD, VLDB, STOC, FOCS
- **Tier 2 (Strong Conferences/Journals):** AAAI, IJCAI, KDD, WWW, SIGIR, CHI, ICSE, FSE, ASE, ISCA, MICRO, NSDI, IEEE TPAMI, JMLR, Artificial Intelligence (AIJ)
- **Tier 3 (Respected):** WSDM, UbiComp, MobiSys, SenSys, ACM TOSEM, IEEE TSE, IEEE TKDE, ACM Computing Surveys
- **Tier 4 (Solid):** Regional conferences, workshop papers at top venues, specialized journals

**Environmental Science / Sustainability:**
- **Tier 1:** Nature, Science, Nature Climate Change, Nature Sustainability, PNAS
- **Tier 2:** Environ. Sci. & Technol. (IF~11.4), Water Research (IF~12.8), Global Change Biology (IF~13.2), J. Cleaner Production (IF~11.1)
- **Tier 3:** Chemosphere (IF~8.9), Environmental Pollution (IF~9.9), Science of the Total Environment (IF~9.8), Resources Conservation & Recycling (IF~13.7)
- **Tier 4:** Specialty journals, regional environmental journals

#### Author Reputation Assessment

Prefer papers from:
- **Senior researchers** with high h-index (>40 in established fields)
- **Leading research groups** at recognized institutions (Harvard, Stanford, MIT, Oxford, etc.)
- **Authors with multiple Tier-1 publications** in the relevant field
- **Researchers with recognized expertise** (awards, editorial positions, society fellows)

#### Identifying Seminal Papers

For any topic, identify foundational work by:
1. **High citation count** (typically 500+ for papers 5+ years old)
2. **Frequently cited by other included studies** (appears in many reference lists)
3. **Published in Tier-1 venues** (Nature, Science, Cell family)
4. **Written by field pioneers** (often cited as establishing concepts)

### Search Strategy
1. **Use multiple databases** (minimum 3): Ensures comprehensive coverage
2. **Include preprint servers**: Captures latest unpublished findings
3. **Document everything**: Search strings, dates, result counts for reproducibility
4. **Test and refine**: Run pilot searches, review results, adjust search terms
5. **Sort by citations**: When available, sort search results by citation count to surface influential work first

### Screening and Selection
1. **Use clear criteria**: Document inclusion/exclusion criteria before screening
2. **Screen systematically**: Title → Abstract → Full text
3. **Document exclusions**: Record reasons for excluding studies
4. **Consider dual screening**: For systematic reviews, have two reviewers screen independently
5. **Prioritize Tier-1 venues**: Include all relevant papers from top venues before considering lower-tier sources

### Synthesis
1. **Organize thematically**: Group by themes, NOT by individual studies
2. **Synthesize across studies**: Compare, contrast, identify patterns
3. **Be critical**: Evaluate quality and consistency of evidence
4. **Identify gaps**: Note what's missing or understudied
5. **Lead with high-impact work**: Start each theme with the most influential/cited papers

### Quality and Reproducibility
1. **Assess study quality**: Use appropriate quality assessment tools
2. **Verify all citations**: Run verify_citations.py script
3. **Document methodology**: Provide enough detail for others to reproduce
4. **Follow guidelines**: Use PRISMA for systematic reviews

### Writing
1. **Be objective**: Present evidence fairly, acknowledge limitations
2. **Be systematic**: Follow structured template
3. **Be specific**: Include numbers, statistics, effect sizes where available
4. **Be clear**: Use clear headings, logical flow, thematic organization
5. **Cite impact indicators**: When relevant, mention citation counts and venue prestige

## Common Pitfalls to Avoid

1. **Single database search**: Misses relevant papers; always search multiple databases
2. **No search documentation**: Makes review irreproducible; document all searches
3. **Study-by-study summary**: Lacks synthesis; organize thematically instead
4. **Unverified citations**: Leads to errors; always run verify_citations.py
5. **Too broad search**: Yields thousands of irrelevant results; refine with specific terms
6. **Too narrow search**: Misses relevant papers; include synonyms and related terms
7. **Ignoring preprints**: Misses latest findings; include bioRxiv, medRxiv, arXiv
8. **No quality assessment**: Treats all evidence equally; assess and report quality
9. **Publication bias**: Only positive results published; note potential bias
10. **Outdated search**: Field evolves rapidly; clearly state search date

## Example Workflow

Complete workflow for a biomedical literature review:

```bash
# 1. Create review document from template
cp assets/review_template.md crispr_sickle_cell_review.md

# 2. Search multiple databases using appropriate skills
# - Use gget skill for PubMed, bioRxiv
# - Use direct API access for arXiv, Semantic Scholar
# - Export results in JSON format

# 3. Aggregate and process results
run_script(f"{WS}/.claude/skills/literature-review/scripts/search_databases.py", ["combined_results.json"])
  --deduplicate \
  --rank citations \
  --year-start 2015 \
  --year-end 2024 \
  --format markdown \
  --output search_results.md \
  --summary

# 4. Screen results and extract data
# - Manually screen titles, abstracts, full texts
# - Extract key data into the review document
# - Organize by themes

# 5. Write the review following template structure
# - Introduction with clear objectives
# - Detailed methodology section
# - Results organized thematically
# - Critical discussion
# - Clear conclusions

# 6. Verify all citations
run_script(f"{WS}/.claude/skills/literature-review/scripts/verify_citations.py", ["crispr_sickle_cell_review.md"])

# Review the citation report
cat crispr_sickle_cell_review_citation_report.json

# Fix any failed citations and re-verify
run_script(f"{WS}/.claude/skills/literature-review/scripts/verify_citations.py", ["crispr_sickle_cell_review.md"])

# 7. Generate professional docx (PaperBuilder)
run_script(f"{WS}/.claude/skills/literature-review/scripts/generate_pdf.py", ["crispr_sickle_cell_review.md"])
  --citation-style nature \
  --output crispr_sickle_cell_review.pdf

# 8. Review final docx (PaperBuilder) and markdown outputs
```

### Example: Steel Seismic Performance Literature Review

**Research Question**: "What are the recent advances in replaceable energy-dissipating links for steel moment connections?"

**Step 1: Define Search Strategy**
- Keywords: "replaceable link" OR "replaceable fuse" OR "energy-dissipating link"
- AND: "steel moment connection" OR "beam-to-column connection"
- AND: "seismic" OR "earthquake" OR "cyclic loading"
- Databases: Scopus, Web of Science, ASCE Library, Compendex
- Ei Thesaurus terms: {SEISMIC DESIGN} AND {STEEL STRUCTURES} AND {ENERGY DISSIPATION}
- Time range: 2015-2026

**Step 2: Screening**
- Total hits: ~150-200
- Title/abstract screening -> ~60 relevant
- Full-text review -> ~35 included
- Backward snowball (reference mining) -> +15 papers
- Forward snowball (citing papers) -> +8 papers
- **Final set: ~58 papers**

**Step 3: Data Extraction**
For each paper, extract:
- Connection type (bolted, welded, hybrid)
- Link material (steel, aluminum, SMA)
- Link geometry (length, cross-section)
- Test type (monotonic, cyclic, dynamic)
- Key results (strength, ductility, energy dissipation, replaceability)
- Numerical model details (if applicable)
- Code compliance (AISC 341, GB 50011)

**Step 4: Synthesis**
- Group by connection type
- Compare performance metrics across studies
- Identify research gaps (e.g., limited dynamic testing, limited SMA links under fire)
- Map to code provisions (what's code-permitted vs. research-only)

**Step 5: Write**
- Structure: Introduction -> Search Method -> Connection Types -> Performance Comparison -> Numerical Methods -> Code Provisions -> Research Gaps -> Conclusions
- Generate PRISMA diagram using scientific-schematics
- Create comparison tables for performance metrics
- Generate schematic diagrams of connection types

### Engineering Analysis Integration Tools

**OpenSeesPy** -- Structural/Earthquake Engineering
```bash
pip install openseespy
```
- Use for: FEM analysis to verify literature findings, parametric studies
- Integration: Run OpenSees models alongside literature review to validate reported behaviors
- Example: Model a connection from literature, compare load-displacement with reported experimental data

**SWMM-python** -- Stormwater/Environmental Engineering
```bash
pip install swmm-python
```
- Use for: Urban drainage modeling, water quality simulation
- Integration: Model scenarios described in literature to verify reported performance

**Brightway2** -- Life Cycle Assessment
```bash
pip install brightway2
```
- Use for: LCA calculations, carbon footprint analysis
- Integration: Reproduce LCA results from literature, sensitivity analysis on emission factors

**PyFEA** -- Finite Element Analysis
```bash
# Various packages available
pip install fenics  # or: conda install -c conda-forge fenics
```
- Use for: Custom FEM analysis to supplement literature findings
- Integration: Run simplified models to verify trends reported in literature

**Hydrological Modeling:**
```bash
pip install hydromodel  # Rainfall-runoff modeling
pip install flopy       # MODFLOW groundwater modeling
```

**Machine Learning for Engineering:**
```bash
pip install scikit-learn  # Traditional ML
pip install torch         # Deep learning
pip install torch_geometric  # Graph neural networks for structural analysis
```

### Engineering External Resources

**Databases:**
- ASCE Library: ascelibrary.org (civil engineering journals and proceedings)
- Engineering Village: engineeringvillage.com (Compendex + Inspec)
- ICE Virtual Library: icevirtuallibrary.com (UK civil engineering)
- MDPI Open Access: mdpi.com (broad scope, fast review)

**Standards Organizations:**
- ASCE: asce.org (structural, environmental, construction)
- ASME: asme.org (mechanical, pressure vessels)
- IEEE: ieee.org (electrical, computing, communications)
- ACI: concrete.org (concrete)
- AISC: aisc.org (steel)
- ISO: iso.org (international standards)
- 中国标准: openstd.samr.gov.cn (GB, JGJ, CJJ)

**Preprint Servers:**
- engrXiv: engrxiv.org (engineering preprints)
- arXiv: arxiv.org (CS, physics, math -- sections cs.AI, cs.LG, cs.CV, physics.geo-ph)
- EarthArXiv: eartharxiv.org (earth sciences)
- ESSOAr: essoir.org (earth and space science)

**Professional Societies with Free Resources:**
- FEMA Library: fema.gov/technical-guidance (seismic, wind, flood)
- USGS Publications: pubs.usgs.gov (geology, water, hazards)
- EPA Publications: epa.gov (environmental regulations, guidance)
- NIST Technical Series: nist.gov/series (building technology, materials)

**Data Repositories:**
- DesignSafe-CI: designsafe-ci.org (natural hazards experimental data)
- OpenEI: opendi.gov (energy data)
- HydroShare: hydroshare.org (water resources data and models)
- Mendeley Data: data.mendeley.com (general research data)

## Integration with Other Skills

This skill works seamlessly with other scientific skills:

### Database Access Skills
- **gget**: PubMed, bioRxiv, COSMIC, AlphaFold, Ensembl, UniProt
- **bioservices**: ChEMBL, KEGG, Reactome, UniProt, PubChem
- **datacommons-client**: Demographics, economics, health statistics

### Analysis Skills
- **pydeseq2**: RNA-seq differential expression (for methods sections)
- **scanpy**: Single-cell analysis (for methods sections)
- **anndata**: Single-cell data (for methods sections)
- **biopython**: Sequence analysis (for background sections)

### Visualization Skills
- **matplotlib**: Generate figures and plots for review
- **seaborn**: Statistical visualizations

### Writing Skills
- **brand-guidelines**: Apply institutional branding to docx (PaperBuilder)
- **internal-comms**: Adapt review for different audiences
- **venue-templates**: Access venue-specific writing style guides when preparing reviews for publication

### Venue-Specific Writing Styles

When preparing a literature review for a specific journal, consult the **venue-templates** skill for writing style guidance:
- `venue_writing_styles.md`: Master style comparison across venues
- `nature_science_style.md`: Nature/Science flowing abstract style, story-driven structure
- `cell_press_style.md`: Cell Press graphical abstracts, Highlights format
- `medical_journal_styles.md`: NEJM/Lancet/JAMA structured abstracts, PRISMA compliance

These guides help adapt your review's tone, abstract format, and structure to match the target venue's expectations.

## Resources

### Bundled Resources

**Scripts:**
- `scripts/verify_citations.py`: Verify DOIs and generate formatted citations
- `scripts/generate_pdf.py`: Convert markdown to professional docx (PaperBuilder)
- `scripts/search_databases.py`: Process, deduplicate, and format search results

**References:**
- `references/citation_styles.md`: Detailed citation formatting guide (APA, Nature, Vancouver, Chicago, IEEE)
- `references/database_strategies.md`: Comprehensive database search strategies

**Assets:**
- `assets/review_template.md`: Complete literature review template with all sections

### External Resources

**Guidelines:**
- PRISMA (Systematic Reviews): http://www.prisma-statement.org/
- Cochrane Handbook: https://training.cochrane.org/handbook
- AMSTAR 2 (Review Quality): https://amstar.ca/

**Tools:**
- MeSH Browser: https://meshb.nlm.nih.gov/search
- PubMed Advanced Search: https://pubmed.ncbi.nlm.nih.gov/advanced/
- Boolean Search Guide: https://www.ncbi.nlm.nih.gov/books/NBK3827/

**Citation Styles:**
- APA Style: https://apastyle.apa.org/
- Nature Portfolio: https://www.nature.com/nature-portfolio/editorial-policies/reporting-standards
- NLM/Vancouver: https://www.nlm.nih.gov/bsd/uniform_requirements.html

## Dependencies

### Required Python Packages
```bash
pip install requests  # For citation verification
```

### Required System Tools
```bash
# For docx (PaperBuilder) generation
brew install pandoc  # macOS
apt-get install pandoc  # Linux

# For LaTeX (docx (PaperBuilder) generation)
brew install --cask mactex  # macOS
apt-get install texlive-xetex  # Linux
```

Check dependencies:
```bash
run_script(f"{WS}/.claude/skills/literature-review/scripts/generate_pdf.py", ["--check-deps"])
```

## Summary

This literature-review skill provides:

1. **Systematic methodology** following academic best practices
2. **Multi-database integration** via existing scientific skills
3. **Citation verification** ensuring accuracy and credibility
4. **Professional output** in markdown and docx (PaperBuilder) formats
5. **Comprehensive guidance** covering the entire review process
6. **Quality assurance** with verification and validation tools
7. **Reproducibility** through detailed documentation requirements

Conduct thorough, rigorous literature reviews that meet academic standards and provide comprehensive synthesis of current knowledge in any domain.