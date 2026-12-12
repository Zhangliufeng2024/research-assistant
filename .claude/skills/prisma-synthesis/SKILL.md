---
name: prisma-synthesis
description: "PRISMA 2020 systematic review and meta-analysis workflow: PICO/PECO search strategy, PRISMA flow accounting, RoB 2 / Newcastle-Ottawa Scale / GRADE certainty assessment, and forest/funnel/I-squared heterogeneity templates."
allowed-tools: [read_file, write_file, edit_file, bash, run_python, academic_search, verify_citations]
---

# PRISMA 2020 Systematic Review and Meta-Analysis

## Overview

A systematic review and meta-analysis must be transparent, reproducible, and auditable from protocol registration through quantitative synthesis. Every included and excluded record must be accounted for in the PRISMA 2020 flow, every study must undergo standardized risk-of-bias appraisal, and every pooled estimate must report heterogeneity, sensitivity analyses, and GRADE certainty.

## When to Use This Skill

Use this skill when:
- Designing or writing a systematic review or meta-analysis following **PRISMA 2020**
- Constructing PICO/PECO eligibility criteria and multi-database Boolean search strings
- Accounting for record screening counts in a **PRISMA 2020 flow diagram**
- Assessing study-level risk of bias with **Cochrane RoB 2** (RCTs), **ROBINS-I** (non-randomized interventions), or **Newcastle-Ottawa Scale (NOS)** (observational cohorts/case-control)
- Rating body-of-evidence certainty with **GRADE** and reporting **forest plots, funnel plots, $I^2$, $\tau^2$, and Egger's test**

---

## Workflow

### Stage 1: Protocol, Eligibility & Search Strategy

1. **Structured Question (PICO / PECO)**:
   - **P**opulation / Participants
   - **I**ntervention / **E**xposure
   - **C**omparator / Control
   - **O**utcomes (primary and secondary, with timepoints)
   - **S**tudy designs, date range, language restrictions, and protocol registration (e.g., PROSPERO ID).
2. **Multi-Database Search**:
   - Search at least 3 complementary databases (e.g., PubMed/MEDLINE, Embase, Cochrane CENTRAL, Web of Science, Scopus) plus reference-list snowballing.
   - Document exact search strings, database interfaces, and search dates.

### Stage 2: PRISMA 2020 Flow Accounting

Maintain exact arithmetic consistency across all stages (every count must reconcile):

```text
Identification:
  Records identified from databases (n = N_db) + registers (n = N_reg)
  -> Removed before screening: duplicates (n = N_dup), automation/other (n = N_auto)

Screening:
  Records screened by title/abstract (n = N_screen = N_db + N_reg - N_dup - N_auto)
  -> Records excluded (n = N_excl_tiab)
  Reports sought for retrieval (n = N_sought = N_screen - N_excl_tiab)
  -> Reports not retrieved (n = N_unret)
  Reports assessed for eligibility (n = N_full = N_sought - N_unret)
  -> Reports excluded with explicit reasons (n = N_excl_full: Reason 1 = ..., Reason 2 = ...)

Included:
  Studies included in qualitative synthesis (n = N_qual = N_full - N_excl_full)
  Reports of included studies (n = N_rep)
  Studies included in quantitative meta-analysis (n = N_meta)
```

### Stage 3: Risk of Bias Appraisal

Select the validated tool matching the study design (two independent reviewers + consensus/arbitration):

- **Cochrane RoB 2 (Randomized Controlled Trials)** — 5 domains:
  1. Randomization process
  2. Deviations from intended interventions
  3. Missing outcome data
  4. Measurement of the outcome
  5. Selection of the reported result
  - Domain & overall judgments: `Low risk`, `Some concerns`, `High risk`.
- **Newcastle-Ottawa Scale (NOS, Cohort / Case-Control)** — max 9 stars:
  - Selection (max 4 stars), Comparability (max 2 stars), Outcome/Exposure (max 3 stars).
  - Document exact scoring rubric and threshold (e.g., $\ge 7$ stars = high quality / low risk).

### Stage 4: Quantitative Meta-Analysis & Heterogeneity

1. **Effect Metric & Pooling Model**:
   - Binary outcomes: Odds Ratio (OR), Risk Ratio (RR), or Risk Difference (RD).
   - Continuous outcomes: Mean Difference (MD) or Standardized Mean Difference (SMD, Hedges' $g$).
   - Prefer **Random-Effects** (REML or DerSimonian-Laird with Hartung-Knapp-Sidik-Jonkman adjustment) when clinical/methodological heterogeneity is expected; report Fixed-Effect (Mantel-Haenszel / inverse-variance) as sensitivity check if appropriate.
2. **Heterogeneity Metrics (Mandatory)**:
   - Cochran's $Q$ ($p$-value), **$I^2$** (% of variance due to heterogeneity), **$\tau^2$** (between-study variance), and **95% Prediction Interval** when $k \ge 3$–$5$ studies.
   - Explore $I^2 > 50\%$ via pre-specified **subgroup analyses** or **meta-regression**, plus **leave-one-out sensitivity analysis**.
3. **Publication Bias**:
   - **Funnel plot** visual inspection + **Egger's regression test** / **Begg's rank test** (only recommended when $k \ge 10$ studies).
   - Trim-and-fill sensitivity estimate when asymmetry is detected.

### Stage 5: GRADE Certainty Assessment

Rate certainty per outcome (`High`, `Moderate`, `Low`, `Very Low`):
- **Starting level**: RCTs start `High`; observational studies start `Low`.
- **Downgrade factors** (-1 serious, -2 very serious): Risk of bias, Inconsistency ($I^2$, non-overlapping CIs), Indirectness (PICO mismatch), Imprecision (wide CI crossing null/decision threshold, small OIS), Publication bias.
- **Upgrade factors** (observational only, +1/+2): Large magnitude of effect, dose-response gradient, plausible confounding reducing demonstrated effect.

---

## Results Reporting Template

For every pooled outcome, report in prose and summary table:
- Number of studies ($k$) and total participants ($N$)
- Pooled effect size + 95% CI (e.g., $\text{SMD} = -0.48$, 95% CI: $[-0.69, -0.27]$, $p < 0.001$)
- Heterogeneity ($I^2 = 42\%$, $\tau^2 = 0.03$, $Q = 15.5$, $df = 9$, $p = 0.08$, 95% PI: $[-0.92, -0.04]$)
- GRADE certainty rating with explicit footnote explaining any downgrades.
