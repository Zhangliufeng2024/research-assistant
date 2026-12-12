---
name: rebuttal-response
description: "Author rigorous point-by-point peer-review rebuttal letters, reviewer comment triage matrices, track-changes anchor mappings, and editor cover letters for major/minor revisions."
allowed-tools: [read_file, write_file, edit_file, bash, run_python, academic_search, verify_citations]
---

# Peer-Review Rebuttal and Revision Response

## Overview

A strong rebuttal transforms peer review into a verifiable audit trail: every reviewer concern is triaged, answered with evidence or new analysis, mapped to exact manuscript locations, and reflected consistently in both the clean and track-changes manuscripts. Never dismiss a comment, never promise unverified edits, and never leave a manuscript change unanchored.

## When to Use This Skill

Use this skill when:
- Preparing a point-by-point response letter for major or minor journal/conference revisions
- Triaging heterogeneous or conflicting reviewer comments across multiple reviewers
- Mapping manuscript revisions to exact section, page, line, table, or figure anchors
- Drafting a formal cover letter to the Action/Handling Editor summarizing key revisions
- Verifying that every promised change in the response letter actually exists in the revised manuscript

---

## Rebuttal Workflow

### Stage 1: Comment Parsing & Triage Matrix

Decompose each reviewer's report into atomic, numbered items (`R1.1`, `R1.2`, ..., `R2.1`, ...). Do not merge distinct sub-questions into one bullet.

Classify every item into one of four triage categories:

| Category | Meaning | Action Strategy |
|---|---|---|
| **A — Must-Fix / Valid Critique** | Methodological gap, missing control, unclear assumption, or reporting error | Execute new experiment/analysis or rewrite; cite exact numbers and manuscript anchors |
| **B — Clarification / Framing** | Reviewer misunderstood a point due to unclear prose or missing signpost | Acknowledge ambiguity, clarify directly in the response, and tighten manuscript text |
| **C — Scope / Feasibility Boundary** | Requested experiment or dataset is outside study scope or unavailable | Explain scientific/practical constraint respectfully; provide sensitivity check, discussion of limitation, or alternative evidence |
| **D — Editorial / Formatting** | Typos, notation, figure legibility, reference formatting | Fix completely and list the exact location |

### Stage 2: Track-Changes Anchor Mapping

Every response that claims a manuscript edit MUST include an explicit **Anchor** block so the editor and reviewers can verify it without searching:

- **Before / After Quote**: Quote the revised text (or summarize table/figure delta) concisely.
- **Exact Location**: Specify `Section > Subsection`, `Page X, Lines Y–Z` (or `Figure N` / `Table M` / `Supplementary Note S1`).
- **Consistency Check**: Verify that the section numbers, figure/table numbers, and sample/metric values quoted in the response letter match the revised manuscript verbatim.

### Stage 3: Point-by-Point Response Structure

Use a uniform, scannable block for every comment:

```markdown
### Reviewer 1 — Comment R1.1
> **[Reviewer Comment]**
> *Verbatim quote of the reviewer's comment.*

**Response:**
1. **Direct answer / stance** (1–2 sentences: thank constructively only when warranted, state clearly what was done).
2. **Evidence / rationale** (quantitative results, statistical values, new ablation/sensitivity check, or citation).
3. **Manuscript revision**:
   - **Location**: Section X.Y (*Title*), Page P, Lines L1–L2 (highlighted in red/blue in the marked-up manuscript).
   - **Revised text**: *"...exact updated wording..."*
```

### Stage 4: Editor Cover Letter

Keep the cover letter under one page and include:
1. **Manuscript metadata**: Title, Manuscript ID, Journal/Venue, Revision round (R1/R2).
2. **Executive summary of major revisions**: 3–5 bullet points highlighting the highest-impact methodological, analytical, and structural improvements.
3. **Cross-reviewer conflict resolution** (if applicable): Explain briefly how conflicting reviewer requests were reconciled on scientific grounds.
4. **Submission package inventory**: Clean manuscript, track-changes manuscript, point-by-point response letter, updated figures/tables, and supplementary files.

---

## Tone & Rigor Guardrails

- **Objective and non-defensive**: Address the scientific argument, never speculate about reviewer motives.
- **No hollow agreement**: Do not write *"We completely agree"* followed by no actual change. If you disagree, state the empirical or theoretical reason politely and add nuance to the Discussion.
- **No fabricated results**: Every p-value, confidence interval, sample size, or ablation metric in the rebuttal must trace back to an executed analysis or verified source.
- **Complete coverage**: Never skip a minor comment or sub-question inside a long paragraph. Split compound comments into `R1.2a`, `R1.2b`.

---

## Pre-Submission Verification Checklist

- [ ] Every reviewer comment and editor note has a unique ID (`E1`, `R1.1`, `R2.1`, ...) and a complete response.
- [ ] All promised manuscript edits are present in the revised clean and track-changes files.
- [ ] All page/line/section/figure/table anchors in the response letter match the final compiled manuscript.
- [ ] All newly added references appear in the revised bibliography and are formatted consistently.
- [ ] No internal notes, placeholder `[TODO]` markers, or unresolved comments remain in any deliverable.
