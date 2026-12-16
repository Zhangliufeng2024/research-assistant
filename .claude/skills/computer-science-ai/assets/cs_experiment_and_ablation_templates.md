# Computer Science & AI Manuscript Templates

Ready-to-use Markdown and BibTeX templates for empirical ML/DL, NLP/LLM, Computer Vision, Systems, and Software Engineering papers. Populate every bracketed field from verified run artifacts — never invent unobserved numbers.

---

## 1. Compute-Matched Main Comparison Table

Always disclose parameter count, pretraining corpus, compute budget (FLOPs or GPU-hours), and multi-seed aggregation (`mean ± SD` over $n \ge 3$ seeds).

| Method | Venue / Year | Backbone & Pretraining | Params (M) | Train Compute (GPU-h / FLOPs) | Dataset A (Mean ± SD) | Dataset B (Mean ± SD) | $p_{\text{Holm}}$ vs Best Baseline |
| --- | :---: | --- | :---: | :---: | :---: | :---: | :---: |
| Baseline-1 (Reproduced) | [ICML 2024] | [ResNet-50 / IN-1K] | [25.6] | [18.0 A100-h] | [78.42 ± 0.21] | [64.15 ± 0.34] | [0.0012] |
| Baseline-2 (Official Ckpt) | [NeurIPS 2025] | [ViT-B/16 / IN-1K] | [86.6] | [42.0 A100-h] | [81.10 ± 0.18] | [67.08 ± 0.29] | [0.0084] |
| **Ours (Matched Budget)** | — | [ViT-B/16 / IN-1K] | [87.1] | [41.5 A100-h] | **[82.64 ± 0.16]** | **[68.92 ± 0.22]** | — |

> **Table Note**: Results are reported as mean ± SD across $n = [5]$ independent random seeds (`{42, 43, 44, 45, 46}`) under identical data splits and hyperparameter search budgets ([N] trials per method). Statistical significance is evaluated via two-sided paired bootstrap ($10{,}000$ resamples) with Holm-Bonferroni correction.

---

## 2. Orthogonal Factor-by-Factor Ablation Table

Toggle **one** component per row on the exact same backbone, optimizer schedule, and data split.

| Variant | Module A ([Name]) | Module B ([Name]) | Loss Term C ([Name]) | Params (M) | Step Time (ms) | Primary Metric (Mean ± SD) | $\Delta$ vs Full |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Row 0: Base Backbone | $\times$ | $\times$ | $\times$ | [86.6] | [41.2] | [79.10 ± 0.24] | [-3.54] |
| Row 1: + Module A only | $\checkmark$ | $\times$ | $\times$ | [86.9] | [42.0] | [80.85 ± 0.20] | [-1.79] |
| Row 2: + Module B only | $\times$ | $\checkmark$ | $\times$ | [86.8] | [41.8] | [80.32 ± 0.22] | [-2.32] |
| Row 3: w/o Module A | $\times$ | $\checkmark$ | $\checkmark$ | [86.8] | [42.3] | [81.04 ± 0.19] | [-1.60] |
| Row 4: w/o Module B | $\checkmark$ | $\times$ | $\checkmark$ | [86.9] | [42.5] | [81.48 ± 0.18] | [-1.16] |
| Row 5: w/o Loss Term C | $\checkmark$ | $\checkmark$ | $\times$ | [87.1] | [43.1] | [81.95 ± 0.17] | [-0.69] |
| **Row 6: Full Model (Ours)** | $\checkmark$ | $\checkmark$ | $\checkmark$ | **[87.1]** | **[43.4]** | **[82.64 ± 0.16]** | **0.00** |

---

## 3. Systems Latency, Tail QoS & Memory Footprint Table

Never mix offline batch throughput with online `batch=1` tail latency. State warmup exclusions and precision explicitly.

| System / Kernel | Precision | Batch Size | Seq / Input Shape | P50 Latency (ms) | P95 Latency (ms) | P99 Latency (ms) | Steady Throughput | Peak VRAM Alloc / Res (GB) |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Baseline (PyTorch Eager) | `bf16` | 1 | `[1, 4096]` | [38.4] | [42.1] | [47.9] | [106.7 tok/s] | [15.4 / 16.8] |
| Baseline (`torch.compile`) | `bf16` | 1 | `[1, 4096]` | [29.2] | [31.5] | [35.0] | [140.3 tok/s] | [15.1 / 16.2] |
| **Ours** | `bf16` | 1 | `[1, 4096]` | **[21.6]** | **[23.0]** | **[24.8]** | **[189.6 tok/s]** | **[12.3 / 13.0]** |
| Baseline (`torch.compile`) | `bf16` | 32 | `[32, 4096]` | [218.5] | [231.0] | [246.4] | [600.0 tok/s] | [44.2 / 46.5] |
| **Ours** | `bf16` | 32 | `[32, 4096]` | **[149.0]** | **[156.2]** | **[164.1]** | **[879.9 tok/s]** | **[31.8 / 33.0]** |

> **Hardware & Stack**: Measured on `[1x NVIDIA A100-SXM4-80GB]`, driver `[550.54]`, CUDA `[12.4]`, PyTorch `[2.5.1]`, CPU `[AMD EPYC 7763]`, with `[50]` warmup iterations excluded prior to `[500]` timed iterations synchronized via `torch.cuda.synchronize()`.

---

## 4. LLM Evaluation & Judge Audit Block

```markdown
### Evaluation Protocol & Contamination Controls
- **Harness & Metric Signatures**: Evaluated with `[lm-evaluation-harness v0.4.x]`; machine translation scored with `SacreBLEU` signature `[nrefs:1|case:mixed|eff:no|tok:13a|smooth:exp|version:2.4.2]`; code generation evaluated with unbiased `Pass@k` ($n = [20]$ samples per problem, temperature $[0.8]$, `top_p = [0.95]`).
- **Prompt Sensitivity**: Reported across `[3]` semantically equivalent prompt templates (`mean ± SD` across prompts) to decouple capability gains from prompt formatting brittle artifacts.
- **LLM-as-a-Judge Mitigation** *(if used)*: Every pair `(A, B)` was evaluated twice in swapped positions `(A, B)` and `(B, A)` at `temperature = 0.0`; inconsistent verdicts were recorded as ties. Judge reliability was audited on a stratified `[200]`-sample subset against `[2]` human annotators (Cohen's $\kappa = [0.78]$).
- **Decontamination Check**: Audited `[n]`-gram ($n = 13$) overlap between training data and evaluation benchmarks; `[X]%` flagged items were excluded or reported in a clean-subset column.
```

---

## 5. Software Engineering / Empirical CS Threats to Validity Template

```markdown
### Threats to Validity
- **Internal Validity**: Potential confounding from Nondeterminism, flaky tests, hyperparameter imbalance, or implementation bugs. We mitigated this by pinning container digests, fixing seeds across `[5]` runs, verifying zero train/test repository overlap, and granting identical tuning budgets (`[N]` trials) to all baselines.
- **External Validity**: Findings on `[SWE-bench Verified / ImageNet / TPC-H]` may not generalize to closed-source industrial monorepos, low-resource languages, or edge hardware.
- **Construct Validity**: Proxy metrics (`[BLEU / Pass@1 / synthetic Poisson QPS]`) imperfectly capture real user utility or bursty production traffic; we therefore pair automated metrics with `[real trace replay / human error taxonomy]`.
- **Conclusion Validity**: To avoid Type I errors from multiple comparisons and correlated test instances, all claims rely on `[McNemar exact test / paired bootstrap + Holm-Bonferroni correction]` with effect sizes (`[Cohen's dz / Cliff's delta]`).
```

---

## 6. Valid Non-DOI BibTeX Entries (arXiv, Software, RFC / Technical Report)

Never fabricate a cross-publisher DOI (`10.1145/...`, `10.1109/...`) for preprints, open-source repositories, or technical reports.

```bibtex
@misc{chen2021codex,
  title         = {Evaluating Large Language Models Trained on Code},
  author        = {Chen, Mark and Tworek, Jerry and Jun, Heewoo and others},
  year          = {2021},
  eprint        = {2107.03374},
  archivePrefix = {arXiv},
  primaryClass  = {cs.LG},
  doi           = {10.48550/arXiv.2107.03374}
}

@software{vllm2024repo,
  title   = {vLLM: Easy, Fast, and Cheap LLM Serving with PagedAttention},
  author  = {{vLLM Contributors}},
  year    = {2024},
  version = {0.6.3},
  url     = {https://github.com/vllm-project/vllm}
}

@techreport{rfc9114,
  title       = {HTTP/3},
  author      = {Bishop, Mike},
  institution = {Internet Engineering Task Force (IETF)},
  type        = {RFC},
  number      = {9114},
  year        = {2022},
  url         = {https://www.rfc-editor.org/rfc/rfc9114}
}
```
