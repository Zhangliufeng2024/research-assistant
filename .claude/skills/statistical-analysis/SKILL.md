---
name: statistical-analysis
description: "Rigorous statistical analysis and reporting workflow: power and sample size estimation, assumption diagnostics, multiple-comparison correction, effect sizes with confidence intervals, and causal/mixed-effects modeling."
allowed-tools: [read_file, write_file, edit_file, bash, run_python]
---

# Statistical Analysis and Quantitative Reporting

## Overview

Quantitative claims require more than a bare p-value. Every statistical analysis must specify the estimand, justify sample size or power, verify model assumptions, control family-wise error or false discovery rate under multiple testing, and report effect sizes with uncertainty intervals.

## When to Use This Skill

Use this skill when:
- Designing a study or computing a priori / post-hoc statistical power and sample size
- Selecting parametric vs. non-parametric tests and checking distributional/variance assumptions
- Applying multiple-comparison corrections across outcomes, subgroups, or features
- Fitting linear mixed-effects models (LMM/GLMM), survival models, or causal inference estimators (DID, PSM/IPW, IV, RDD)
- Auditing or formatting statistical results for Methods and Results sections (APA/CONSORT/SAMPL standards)

---

## Analysis Workflow

### 1. Estimand, Design & Power Analysis

Before running hypothesis tests, define:
- **Primary estimand**: Target population, treatment/exposure contrast, outcome metric, and summary measure (mean difference, odds ratio, hazard ratio, standardized mean difference).
- **Sample size & power**: State target power (typically $1 - \beta \ge 0.80$), two-sided $\alpha$ (typically $0.05$), expected minimal clinically/practically important effect size, and assumed variance or attrition rate.
- **Unit of analysis**: Distinguish independent subjects from repeated measures, clusters, or technical replicates to avoid pseudoreplication.

### 2. Assumption Diagnostics & Test Selection

| Comparison / Model | Key Assumptions | Diagnostic Check | Robust / Non-Parametric Alternative |
|---|---|---|---|
| **Two-sample t-test** | Independence, approximate normality (or large $n$), equal variance (Student) | Q-Q plot, Shapiro-Wilk (cautious at large $n$), Levene's test | Welch's t-test (unequal variance); Mann-Whitney U / Brunner-Munzel |
| **One-way / Factorial ANOVA** | Independence, residual normality, homoscedasticity | Residual vs. fitted plot, Levene/Brown-Forsythe | Welch's ANOVA + Games-Howell; Kruskal-Wallis + Dunn |
| **OLS / Linear Regression** | Linearity, independence, homoscedasticity, no severe multicollinearity | Residual plots, Breusch-Pagan, VIF ($< 5$–$10$), Cook's $D$ | HC3/cluster-robust SEs; quantile regression; GAM |
| **Repeated / Clustered Data** | Correct covariance / random-effects structure | ICC, residual autocorrelation, convergence/singularity | Linear Mixed Model (LMM) with random intercepts/slopes; GEE |
| **Survival / Time-to-Event** | Non-informative censoring, proportional hazards (Cox) | Schoenfeld residuals test, log-minus-log plot | Stratified Cox, time-varying coefficients, RMST |

### 3. Multiple-Comparison Correction

Whenever testing $m > 1$ hypotheses without a single pre-specified hierarchical gate:
- **Confirmatory / small $m$ (FWER control)**: Holm-Bonferroni (uniformly more powerful than plain Bonferroni) or Tukey HSD / Games-Howell for pairwise contrasts.
- **Exploratory / high-dimensional $m$ (FDR control)**: Benjamini-Hochberg (BH) under independence/positive dependence, or Benjamini-Yekutieli (BY) under arbitrary dependence.
- Always report **both** unadjusted $p$ (or exact adjusted $p_{\text{adj}}$) and the number of tests $m$ in the family.

### 4. Causal & Mixed-Effects Modeling Standards

- **Mixed-Effects Models (LMM/GLMM)**:
  - Specify fixed effects, random intercepts/slopes, and covariance structure explicitly (e.g., `y ~ treatment * time + (1 + time | subject_id)`).
  - Report marginal $R^2$ (fixed effects) and conditional $R^2$ (fixed + random), ICC, and REML/ML estimation details.
- **Causal Inference (Observational Data)**:
  - **DID**: Verify parallel pre-trends (event-study plot), check staggered-adoption heterogeneity (Callaway-Sant'Anna / Sun-Abraham where applicable), and cluster SEs at the treatment-assignment level.
  - **Propensity Score / IPW**: Report covariate balance before and after weighting/matching (Standardized Mean Difference, $|\text{SMD}| < 0.10$) and overlap/positivity diagnostics.
  - **IV / 2SLS**: Report first-stage $F$-statistic (weak-instrument check, e.g., $F > 10$ / effective $F$), exclusion restriction plausibility, and Anderson-Rubin / robust CIs if instruments are borderline.

---

## Mandatory Reporting Template

Never report a p-value in isolation. Every inferential claim must include:

1. **Test / Model name** and whether two-sided.
2. **Test statistic & degrees of freedom**: e.g., $t(48) = 3.12$, $F(2, 87) = 6.45$, $\chi^2(1) = 8.90$.
3. **Exact p-value** (to 3 decimal places, or $p < 0.001$; never `$p = 0.000$`).
4. **Effect size + 95% Confidence Interval**:
   - Mean difference $\Delta = 4.2\text{ mm}$ (95% CI: $[1.5, 6.9]$), Cohen's $d = 0.64$ (95% CI: $[0.21, 1.07]$)
   - Odds Ratio $\text{OR} = 2.15$ (95% CI: $[1.30, 3.56]$)
   - Hazard Ratio $\text{HR} = 0.72$ (95% CI: $[0.56, 0.93]$)
5. **Sample size ($n$) per group** and handling of missing data (complete-case, multiple imputation, mixed model MAR).

---

## Common Pitfalls to Flag

- **P-hacking / HARKing**: Switching outcomes, covariates, or outlier thresholds after inspecting p-values without pre-registration or sensitivity disclosure.
- **Pseudoreplication**: Treating multiple measurements from the same subject, animal, or sensor as independent observations.
- **Dichotomania**: Interpreting $p = 0.049$ vs. $p = 0.051$ as qualitatively opposite without comparing effect sizes and CIs.
- **Difference in significance**: Concluding two subgroups differ because one is $p < 0.05$ and the other is $p > 0.05$ without testing the formal interaction term.
