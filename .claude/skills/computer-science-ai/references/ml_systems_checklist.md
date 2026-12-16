# CS, ML & Systems Pre-Submission Audit Checklist

Use this domain-by-domain checklist before finalizing experimental claims, tables, or camera-ready reproducibility sections for **NeurIPS, ICML, ICLR, ACL/EMNLP, CVPR/ICCV, KDD, SIGMOD/VLDB, OSDI/SOSP, ICSE/FSE, and IEEE/ACM Transactions**.

---

## 1. Universal Data, Split & Leakage Audit
- [ ] **Zero Preprocessing Leakage**: Tokenizers, vocabularies, scalers (`StandardScaler`, `MinMaxScaler`), imputers, PCA, target encoders, feature selectors, and oversamplers (`SMOTE`) are fit **exclusively** on the training fold — never on the full dataset prior to splitting.
- [ ] **Entity & Group Isolation**: Samples sharing an underlying entity (same patient, user, GitHub repository, video clip, molecule scaffold, or hardware host) are partitioned via `GroupKFold` so zero entities cross train/test boundaries.
- [ ] **Temporal Causality**: Time-series, financial, log-anomaly, and software-evolution benchmarks use strictly chronological splits (`train_end < val_start < test_start`) with an explicit embargo/purge window where sliding windows overlap.
- [ ] **Validation vs Test Discipline**: Model architecture choices, early-stopping checkpoints, threshold tuning (e.g., F1 threshold), and prompt templates are selected on `validation` only; `test` is evaluated once per final configuration.

---

## 2. Sub-Discipline Technical Requirements

### A. Machine Learning & Deep Learning
- [ ] Hyperparameter search space, tuning algorithm (grid / random / Bayesian), and total trial count reported symmetrically for proposed methods and baselines.
- [ ] Multi-seed runs (`n >= 3`, preferably `n >= 5`) reported as `mean ± SD` or `95% bootstrap CI`; single-seed runs justified only for prohibitive foundation-model pretraining (with downstream eval variance still quantified).
- [ ] Paired statistical tests match the experimental unit:
  - Item-level classification on one fixed test set: **McNemar's exact / mid-$p$ test** or **paired bootstrap**.
  - Multi-seed runs on one benchmark: **paired bootstrap** / **paired $t$-test** + **Cohen's $d_z$**.
  - Comparison across $M$ distinct datasets: **Wilcoxon signed-rank test** or **Friedman + Nemenyi post-hoc test** (Demšar, 2006).
  - Multiple hypothesis comparisons corrected via **Holm-Bonferroni** or **Benjamini-Hochberg FDR**.

### B. NLP & Large Language Models (LLMs)
- [ ] Pretraining/evaluation contamination audited ($n$-gram overlap, release-date cutoff vs model knowledge cutoff).
- [ ] Exact system prompt, few-shot exemplars, chat template, and decoding hyperparameters (`temperature`, `top_p`, `top_k`, `max_tokens`, stop sequences, quantization bit-width) disclosed.
- [ ] Prompt sensitivity evaluated across `>= 3` prompt formulations or few-shot permutations.
- [ ] Metric implementation pinned (`SacreBLEU` signature string, `ROUGE` stemmer/tokenizer, `COMET` checkpoint name, unbiased `Pass@k` with $n$ and $k$ specified).
- [ ] If **LLM-as-a-Judge** is used: bidirectional order swapping (`(A,B)` and `(B,A)`), verbosity/length correlation audit, exact judge model version Snapshot ID, and human agreement ($\kappa$ or Spearman $\rho$) on an audited sample are reported.

### C. Computer Vision & Multimodal
- [ ] Input image resolution, crop ratio (e.g., `224x224` center crop vs `384x384` multi-crop), and Test-Time Augmentation (TTA / flip / multi-scale) harmonized across compared rows or flagged explicitly.
- [ ] Pretraining corpus (`ImageNet-1K`, `ImageNet-21K`, `LAION-2B`, self-supervised epochs) separated in comparison tables.
- [ ] Exact metric protocol stated (`COCO mAP@[.50:.05:.95]` vs `AP50`; `FID` sample size $N = 50{,}000$, reference split, and feature extractor checkpoint).

### D. Distributed Systems, Databases & AI Infrastructure
- [ ] Warmup iterations/duration explicitly excluded before steady-state measurement; GPU kernels synchronized (`torch.cuda.synchronize()`) before reading wall-clock timers (`time.perf_counter()`).
- [ ] Tail latency (`P50`, `P95`, `P99`, `P99.9`) reported alongside throughput — never mean latency alone.
- [ ] Open-loop (Poisson/trace arrival) vs closed-loop load generator distinguished; **throughput under latency SLO** (e.g., goodput at `TTFT < 200 ms, TPOT < 50 ms`) reported for serving systems.
- [ ] Memory footprint broken down into model weights, KV-cache / state, peak activation memory, and allocator reserved memory (`max_memory_allocated` vs `max_memory_reserved`).
- [ ] Scaling curves evaluated across node/GPU counts (`1, 2, 4, 8, ...`) and interpreted against communication overhead (`NVLink` vs `PCIe` vs `InfiniBand`), Amdahl's Law, or Roofline arithmetic intensity.

### E. Software Engineering & Theoretical CS
- [ ] **Software Engineering**: Ground-truth patch/test leakage prevented (e.g., git history truncated strictly before issue timestamp, future commits unreachable); flaky tests isolated; structured **Threats to Validity** (`Internal`, `External`, `Construct`, `Conclusion`) included.
- [ ] **Theoretical CS / Algorithms**: Model of computation (word-RAM, external-memory I/O, streaming, quantum query) stated explicitly; asymptotic bounds ($O, \Omega, \Theta$) accompanied by assumption checks, tight counter-examples/lower bounds, and constant-factor/memory empirical profiling if implementation claims are made.

---

## 3. Reproducibility & Non-DOI Citation Audit
- [ ] Failure-mode taxonomy included (categorizing remaining errors on >= 50–100 mispredicted samples rather than showing cherry-picked qualitative successes).
- [ ] Code/artifact availability, dataset licenses, and total compute (GPU-hours + estimated carbon if required by venue) documented.
- [ ] Peer-reviewed proceedings/journal versions cited whenever an arXiv preprint has already been published at NeurIPS/ICML/ICLR/ACL/CVPR/IEEE.
- [ ] Legitimate non-DOI CS carriers — unpublished arXiv preprints (`10.48550/arXiv.<id>` or `eprint`), open-source repositories (`@software`), IETF RFCs / W3C specs / technical reports (`@techreport`) — carry real URLs/identifiers and **zero fabricated publisher DOIs**.
