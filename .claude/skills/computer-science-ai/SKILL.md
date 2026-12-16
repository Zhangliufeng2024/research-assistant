---
name: computer-science-ai
description: Deep domain methodology for Computer Science, Machine Learning, Deep Learning, NLP/LLMs, Computer Vision, Software Engineering, Theoretical CS, and Distributed/AI Systems research. Enforces split/leakage and benchmark-contamination audits, compute-matched baselines, orthogonal ablations, deterministic multi-seed/McNemar/bootstrap/Pass@k statistics, tail-latency and VRAM profiling, Threats-to-Validity analysis, and arXiv/GitHub/RFC non-DOI citation hygiene.
allowed-tools: [read_file, write_file, edit_file, bash, run_python]
---

# Computer Science & AI Research Methodology

## Overview

Use this skill when designing experiments, computing benchmark statistics, auditing threats to validity, writing manuscripts, or reviewing papers across **Machine Learning, Deep Learning, NLP & Large Language Models (LLMs), Computer Vision, Data Mining, Software Engineering, Distributed/Database/AI Systems, and Algorithms/Theoretical CS** (targeting venues such as NeurIPS, ICML, ICLR, ACL/EMNLP, CVPR/ICCV, KDD, OSDI/SOSP, SIGMOD/VLDB, ICSE/FSE, and IEEE/ACM Transactions).

**Cross-Skill Routing**:
- General statistical modeling beyond CS benchmarks: `statistical-analysis`
- Publication charts (scaling laws, Roofline, PR/ROC, ablation bars): `figure-generation`
- Neural architectures & system pipeline block diagrams: `scientific-schematics`
- Peer-review scoring & point-by-point author rebuttals: `peer-review`

---

## Hard Methodological Constraints (Red Lines)

1. **Zero Train/Val/Test Leakage**: Never fit normalizers, tokenizers, TF-IDF/BM25 vocabularies, imputers, PCA, feature selectors, or oversamplers (`SMOTE`) on the combined dataset before splitting. Never tune thresholds, early stopping, or prompt templates on the held-out `test` split.
2. **Symmetric Compute & Tuning Budgets**: Never compare a heavily tuned proposed model (or one initialized from a larger pretraining corpus such as `ImageNet-21K`) against untuned default baselines without matching budgets or explicitly separating parameter/FLOPs/data regimes.
3. **Orthogonal Factor-by-Factor Ablations**: Every claimed architectural module, loss term, or system optimization must be toggled **one factor at a time** on the identical backbone, seed set, and data split.
4. **No Best-Seed Cherry-Picking or Unpaired Significance Traps**: Never report the maximum seed out of $N$ runs, and never run an unpaired $t$-test across correlated items of a single test set. Report `mean ± SD` and `95% bootstrap CI` over $n \ge 3\text{--}5$ seeds, plus **McNemar's exact/mid-$p$ test** or **paired bootstrap** with **Holm-Bonferroni** correction.
5. **No Throughput-vs-Latency Conflation in Systems Claims**: Never compare offline large-batch throughput (`batch=64`) against an interactive baseline's single-request latency (`batch=1`), and never report GPU kernel times without warmup exclusion and `torch.cuda.synchronize()`.
6. **Zero Fabricated DOIs for CS Non-DOI Carriers**: Never invent `10.1145/...` or `10.1109/...` DOIs for arXiv-only preprints, GitHub repositories (`@software`), IETF RFCs, or technical reports (`@techreport`). Prefer the published conference/journal DOI when a preprint has already appeared in peer-reviewed proceedings; otherwise use `10.48550/arXiv.<id>` / `eprint` or real `url` metadata.

---

## Sub-Discipline Rigor Standards

### 1. Machine Learning, Deep Learning & Foundation Models (NLP / LLM / CV)
- **Split Topology**: Enforce `GroupKFold` whenever observations share an entity (user, patient, repository, video, molecular scaffold) and strict causal chronological splits (`train < val < test` with purge window) for time-series and forecasting.
- **LLM Evaluation Hygiene**: Pin evaluation harness version, exact system/few-shot prompt templates (test `>= 3` prompt phrasings to measure prompt variance), decoding settings (`temperature`, `top_p`, `max_tokens`, stop tokens, quantization format), metric signatures (`SacreBLEU` signature, `ROUGE` tokenizer, unbiased `Pass@k`: $1 - \binom{n-c}{k}/\binom{n}{k}$), and $n$-gram decontamination checks.
- **LLM-as-a-Judge Controls**: Mitigate position and verbosity bias via mandatory bidirectional evaluation (`(A, B)` and `(B, A)` at `temperature = 0`), length-controlled win rates, pinned judge snapshot ID, and human agreement (Cohen's $\kappa$) on a stratified audit sample.
- **CV & Multimodal Parity**: Harmonize input resolution (`224^2` vs `384^2`), crop policy, Test-Time Augmentation (TTA), and generative sample counts (e.g., `FID-50K` reference split and extractor weights).

### 2. Systems, Architecture, Databases & AI Serving
- **Tail Latency & Goodput**: Exclude warmup iterations; report **P50, P95, P99, and P99.9** latency, tail-to-median ratio (`P99/P50`), and **throughput under latency SLO** (e.g., max QPS or `tok/s` satisfying `TTFT <= 200 ms` and `TPOT <= 50 ms`).
- **Resource & Scaling Laws**: Separate algorithmic complexity savings (FLOPs / MACs / KV-cache bytes) from kernel-level speedups (`FlashAttention`, `Triton`, `torch.compile`). Analyze multi-GPU/multi-node scaling via **Amdahl's Law**, **Universal Scalability Law** ($S(N) = \frac{N}{1 + \alpha(N-1) + \beta N(N-1)}$), or **Roofline arithmetic intensity** ($\text{FLOPs/Byte}$).

### 3. Software Engineering & Theoretical CS
- **Software Engineering**: Audit temporal repository leakage (ensure git history and issue comments after bug-fix commit timestamp are stripped); account for test flakiness; include a structured **Threats to Validity** section (`Internal`, `External`, `Construct`, `Conclusion`).
- **Algorithms & Theory**: State the exact computation model (word-RAM, external-memory I/O, streaming, distributed message-passing), prove matching or explicit upper/lower bounds ($O, \Omega, \Theta$), verify boundary assumptions (convexity, Lipschitz continuity, graph sparsity), and separate asymptotic behavior from empirical constant factors.

---

## Deterministic Helper Script (`scripts/ml_benchmark_stats.py`)

Always compute multi-seed summaries, Holm-corrected paired significance, McNemar tests, tail-latency percentiles, and unbiased `Pass@k` deterministically via `run_python` (never estimate p-values or `Pass@k` mentally, and always write `--output` to a distinct file path):

```python
# 1. Multi-seed mean ± SD, 95% bootstrap CI, paired bootstrap/Wilcoxon p-values & Markdown table
run_script(f"{WS}/.claude/skills/computer-science-ai/scripts/ml_benchmark_stats.py", ["--mode", "multi-seed", "--input", f"{WS}/data/seed_runs.csv", "--baseline", "Baseline", "--decimals", "2", "--output", f"{WS}/outputs/seed_stats.json"])

# 2. Item-level paired classification test (exact & mid-p McNemar + paired bootstrap CI)
run_script(f"{WS}/.claude/skills/computer-science-ai/scripts/ml_benchmark_stats.py", ["--mode", "paired-predictions", "--input", f"{WS}/data/test_preds.csv", "--output", f"{WS}/outputs/mcnemar_report.json"])

# 3. Systems steady-state latency percentiles (P50/P95/P99/P99.9) & throughput with warmup excluded
run_script(f"{WS}/.claude/skills/computer-science-ai/scripts/ml_benchmark_stats.py", ["--mode", "latency", "--input", f"{WS}/data/kernel_timings.csv", "--warmup", "50", "--batch-size", "1", "--tokens-per-step", "128", "--output", f"{WS}/outputs/latency_profile.json"])

# 4. Unbiased Pass@k (Chen et al., 2021) for code/reasoning generation with 95% bootstrap CI
run_script(f"{WS}/.claude/skills/computer-science-ai/scripts/ml_benchmark_stats.py", ["--mode", "pass-at-k", "--input", f"{WS}/data/codegen_samples.json", "--k", "1,5,10", "--output", f"{WS}/outputs/pass_at_k.json"])
```

---

## Counter-Examples & Desk-Reject Traps (Bad vs Good)

### Trap 1: Preprocessing / Resampling Data Leakage
- **Bad (Fatal Desk-Reject)**: Applying `StandardScaler().fit_transform(X)` or `SMOTE().fit_resample(X, y)` on the entire dataset before `train_test_split`, leaking test-distribution moments and synthetic neighbors into training.
- **Good**: Encapsulating all stateful transforms inside a fold-isolated pipeline (`Pipeline([("scaler", StandardScaler()), ("clf", Model())])`) fit strictly on `X_train`, while `X_val` and `X_test` remain untouched.

### Trap 2: Confounded Ablation & Unmatched Pretraining/Compute
- **Bad**: Reporting "Base ResNet-50 (`76.1%`) -> Ours with ConvNeXt-B + MixUp + Contrastive Loss (`82.4%`)" and attributing the `+6.3%` jump to the proposed contrastive loss.
- **Good**: Holding backbone (`ConvNeXt-B`), augmentation (`MixUp`), epochs (`300`), and tuning trials constant while toggling **one** component per row (`Base`, `+Module A`, `+Module B`, `w/o Loss C`, `Full`).

### Trap 3: Single-Seed / Best-of-N SOTA Overclaiming
- **Bad**: "Our model achieves `84.3%` vs baseline `84.0%`, establishing a new state of the art" (from the best of 5 seeds, with baseline copied from a different split/framework without error bars).
- **Good**: "Across 5 seeds (`42–46`) on the identical split, our method achieves `84.12 ± 0.14%` vs reproduced baseline `83.65 ± 0.18%` ($\Delta = +0.47\%$, 95% paired bootstrap CI `[+0.28, +0.66]`, $p_{\text{Holm}} = 0.004$)."

### Trap 4: Offline Throughput vs Online Tail-Latency Conflation
- **Bad**: Claiming a `4.8x inference speedup` by comparing proposed `batch=32, int8` throughput against baseline `batch=1, fp16` average latency without CUDA synchronization or warmup exclusion.
- **Good**: Comparing iso-precision, iso-batch configurations after 50 warmup iterations with `torch.cuda.synchronize()`, reporting `P50 / P95 / P99` latency, `tok/s`, and peak allocated/reserved VRAM.

### Trap 5: Uncontrolled LLM-as-a-Judge Bias
- **Bad**: Asking `gpt-4` in a single prompt order `"Which answer is better, A (Ours) or B (Baseline)?"` at `temperature=0.7`, inflating win rate via first-position and verbosity bias.
- **Good**: Running deterministic (`temperature=0`) bidirectional judgments `(A, B)` and `(B, A)`, counting order flips as ties, controlling for output token length, and reporting human annotator agreement ($\kappa$).

---

## Templates & Pre-Submission Audit

- Copy standardized comparison, orthogonal ablation, systems profiling, Threats-to-Validity, and non-DOI BibTeX templates from [assets/cs_experiment_and_ablation_templates.md](assets/cs_experiment_and_ablation_templates.md).
- Complete the full domain audit in [references/ml_systems_checklist.md](references/ml_systems_checklist.md) before finalizing any CS/AI manuscript or peer review.
