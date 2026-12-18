# W3：ClaimGroundingGate 启发式收敛（P0-3）与死代码清理（P2-2）

- 日期：2026-12-17
- 对应评估：`docs/evaluation-2026-12-17/01-backend-quality.md` P0-3、P2-2
- 范围：仅修改以下文件
  - `research_assistant/gates/claim_grounding_gate.py`
  - `tests/test_claim_grounding_heuristic.py`（新建）
  - `docs/changes-2026-12-17/03-claim-grounding.md`（本报告，新建）

## 改动文件与关键改动说明

### 1. `research_assistant/gates/claim_grounding_gate.py`

#### 1.1 收紧 `_heuristic_classify`（P0-3）

- 原有纯词面重合判定（`score >= 0.30` 或 `len(shared) >= 2 and score >= 0.20`）继续保留，但新增低召回保护：当 `score < 0.5` 时，必须至少命中以下任一“锚点”才可判为 `supported`，否则降级为 `weak`：
  - 数字命中（`num_match`，沿用既有按单位/类别分组比较的 `_assess_numeric_grounding`）；
  - 专名命中：新增 `_proper_noun_tokens()`，只从 claim 侧提取缩写、含数字/连字符标识符、句中首字母大写词等（如 `ResNet-50`、`ImageNet`、`BERT`），并要求其出现在证据词集合中；刻意不把证据侧 Title Case 标题词当作专名，避免“标题中每个大写词都算专名”的误判；
  - 标题/摘要关键词命中：新增 `_title_abstract_keyword_hit()`，要求 claim 覆盖参考标题/摘要内容词的至少 75% 且至少 2 个重合词；在 `ClaimGroundingGate.run()` 调用 `_heuristic_classify` 时传入 `title=title_for_ev`、`abstract=extra_abs`。
- 所有 `_heuristic_classify` 返回理由统一追加 `[heuristic/启发式]` 标记（`_HEURISTIC_SUFFIX`），降级理由额外写明 `Low lexical recall (<score> < 0.5) without numeric, proper-noun, or title/abstract keyword anchor`。
- 保留原有外部接口语义：`_heuristic_classify` 新增的 `title`/`abstract` 均为关键字可选参数，默认空串，旧调用方（含测试直接调用）不受影响；`supported`/`weak`/`mismatched`/`retracted`/`undefined_key` 分类集合与 blocking/warn 逻辑未变。
- 保留/加强的既有不变量：
  - 极性冲突与数值冲突仍在 `supported` 判定之前返回 `mismatched`（理由保留 `Negation`/`Polarity`/`Numeric contradiction` 原文案以便既有断言）；
  - `refs_text` fallback、未匹配 author-year / 无编号 `[n]` 仅 warning、显式 `\cite{bad}` / `[@bad]` 阻断等解析逻辑未改动；
  - 数值主张仍按单位/类别分组比较，未改变 `_assess_numeric_grounding` 行为。

#### 1.2 删除死函数（P2-2）

全仓 grep（含 `tests/`、`.claude/skills/`）确认仅定义处命中、无任何引用后，删除：

- `_read_document_text`（原约 :249）
- `_has_author_year_marker`（原约 :613）
- `_numeric_tokens`（原约 :685）
- 连带删除仅被 `_numeric_tokens` 使用的模块级正则 `_NUMBER_RE`（替换为新增的 `_ALNUM_TOKEN_RE`）。

### 2. `tests/test_claim_grounding_heuristic.py`（新建）

新增 6 个回归用例：

- 评估报告复现示例（直接调用 `_heuristic_classify`，`ref_year=2020`）：`"Our method achieves state-of-the-art accuracy on image classification benchmarks."` 对 `"Image classification benchmarks: a survey of methods. Table 2 lists dataset sizes."` 断言状态为 `weak`（不再 `supported`）、`score < 0.5`、理由含“启发式/heuristic”。
- Gate 级复现：bib 标题 `"Image classification benchmarks: a survey of methods"`，断言 `supported == 0`、`weak == 1`、`mismatched == 0`。
- 低召回正例（数字锚点）：`"The model achieves 95% accuracy."` 对含 `95%` 的证据，断言 `score < 0.5` 且仍为 `supported`。
- 低召回正例（专名锚点）：`ResNet-50` / `ImageNet` 共享专名，断言 `score < 0.5` 且仍为 `supported`。
- 低召回正例（标题关键词锚点）：claim 覆盖标题关键词 ≥75%，断言仍为 `supported`。
- 极性/数值冲突回归：断言否定反转与数值矛盾仍返回 `mismatched`。

## 验证命令与结果

说明：当前会话 shell 为隔离 Linux 沙箱（Python 3.10.12），无法执行 Windows `.venv\Scripts\*.exe`（cp313 win_amd64）；**Windows 本机未复跑**。以下均为 Linux 沙箱实测（ruff 0.17.7、mypy 2.5.0、pytest 9.2.0）。

1. 新增回归测试：

```bash
python3 -m pytest -p no:cacheprovider -q tests/test_claim_grounding_heuristic.py
```

结果：`6 passed in 0.49s`。

2. 相关既有测试 + 新增测试：

```bash
python3 -m pytest -p no:cacheprovider -q \
  tests/test_claim_grounding_heuristic.py \
  tests/test_p3_grounding_consistency.py \
  tests/test_audit_sci_citations.py \
  tests/test_wave2_citations_gates.py \
  tests/test_w3_citation_graph.py \
  tests/test_fix_pipeline_cjk.py
```

结果：`92 passed, 1 warning in 4.05s`（warning 为 pytest-asyncio 未设置默认 fixture loop scope 的既有弃用告警）。

3. Ruff：

```bash
python3 -m ruff check research_assistant tests/test_claim_grounding_heuristic.py
```

结果：`All checks passed!`（exit 0）。

4. Mypy：

```bash
python3 -m mypy research_assistant
```

结果：`Found 1 error in 1 file (checked 126 source files)`，唯一错误为既有 `research_assistant/tools/frozen_exec.py:218: error: Unused "type: ignore" comment [unused-ignore]`（与评估报告基线一致，非本次改动引入；本次修改文件 0 error）。

5. 死代码引用检查：

```bash
grep -rn "_read_document_text\|_has_author_year_marker\|_numeric_tokens" \
  research_assistant tests .claude/skills
```

结果：无命中（仅评估/报告文档中提及）。

## 未验证项

- **Windows 本机未复跑**：`.\.venv\Scripts\ruff.exe`、`.\.venv\Scripts\mypy.exe`、`.\.venv\Scripts\pytest.exe` 因沙箱为 Linux（Python 3.10.12）无法执行；建议在 Windows 本机按 `CLAUDE.md` 第 2 节命令复跑。
- **全量 pytest 未运行**：沙箱缺少 `scipy`、`playwright` 等可选依赖且完整套件耗时较长（评估基线约 550s，且 Linux 沙箱存在若干平台相关失败）；已运行全部 claim grounding 相关测试文件 92 项全绿。
- 未验证真实 LLM `judge_fn` 路径的语义效果（本次未改动 `judge_fn` 分支）；未做阈值在真实论文语料上的大规模校准。

## 回滚方式

- 仅回滚代码与测试（保留本报告）：`git checkout -- research_assistant/gates/claim_grounding_gate.py`，并删除新建的 `tests/test_claim_grounding_heuristic.py`。
- 或按本报告改动点手工还原：恢复 `_heuristic_classify` 原 `supported` 分支（移除低召回锚点判断与 `[heuristic/启发式]` 后缀）、移除 `title`/`abstract` 传参及 `_proper_noun_tokens`/`_title_abstract_keyword_hit`/`_ALNUM_TOKEN_RE`，并恢复 `_NUMBER_RE` 与三个死函数。
- 回滚后建议重跑上述相关测试命令确认基线恢复。
