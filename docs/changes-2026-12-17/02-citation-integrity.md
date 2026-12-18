# W2：引文门禁可信性与豁免展示（P0-2 + P2-12）

- 日期：2026-12-17
- 范围：`CitationGate` 豁免分母/上限与豁免清单、`VerificationReport.pass_rate` 命名与报告文案、`CitationWorkbench` 展示原始核验率/豁免调整后通过率/豁免条目
- 约束：未编造任何 DOI 或引用；未修改 W2 独占文件之外的源码（仅测试与本文档为允许范围内新增/修改）

## 一、改动文件

后端：
- `research_assistant/gates/citation_gate.py`
- `research_assistant/tools/citation_verify.py`（仅报告字段/文案与 `VerificationReport` 命名相关）

前端：
- `frontend/src/components/tasks/CitationWorkbench.tsx`
- `frontend/src/components/tasks/__tests__/auditFixes.dom.test.tsx`

测试：
- `tests/test_citation_gate_exemptions.py`（新建）
- `tests/test_non_doi_english_carriers.py`（更新 1 处断言）
- `tests/test_p3_grounding_consistency.py`（更新 1 处断言）

报告：
- `docs/changes-2026-12-17/02-citation-integrity.md`（本文件）

## 二、关键改动

### 1. 原始核验率与豁免调整后通过率分离（P0-2）

`CitationGate.run` 的 `details` 现在同时输出：
- `verification_rate`：**原始** `verified / total`（`verified` 仅统计真正通过核验的条目，含 `verified_standard`（可信来源）/`verified_local_source`）。
- `exemption_adjusted_rate`：`verified / (total - exempted)`，门禁阈值 `min_pass_rate` 仅比较该值。
- `pass_rate`（兼容保留，供 `eval/metrics.py` 读取）与 `pass_rate_including_uncertain`：`(verified + uncertain) / total`，仅用于展示。
- 判定失败时的文案改为：`verification rate {raw} (exemption-adjusted {adjusted}) below required {min_pass_rate}`，同时给出两个口径，避免误读。

复现场景（1 条 verified + 9 条 `cjk_no_doi_unindexed`，`min_pass_rate=0.90`）现在输出：
- `passed=False`
- `details["verification_rate"] == 0.1`
- `details["exemption_adjusted_rate"] == 0.1`
- `details["exemption_cap_exceeded"] is True`
- `failures` 包含 `Chinese/standard exemption ratio 90% (9/10) exceeds the 75% exemption cap...` 与 `verification rate 10% (exemption-adjusted 10%) below required 90%`。

### 2. 中文/标准条目豁免总比例上限（P0-2）

- 新增可配置参数 `max_exemption_ratio`（默认 `0.75`），并接受别名 `max_cjk_standard_exemption_ratio`。
- 针对 `standard_pattern_unverified` + `cjk_no_doi_unindexed` 的总数计算占 `total` 的比例；超过上限时不再授予这两类豁免（`standard_pattern_exempted=0`、`cjk_no_doi_exempted=0`），并直接追加明确的 `failures` 原因（即使调整后比率因低 `min_pass_rate` 仍达标也会失败）。
- 默认值 `0.75` 的取舍：使“1 verified + 9 cjk（90%）”必然失败；同时保留既有 `tests/test_fix_pipeline_cjk.py` 中“1 verified + 1 cjk + 1 standard（66.7%）”的既有通过语义，减少无谓行为回归。
- `max_non_doi_carrier_ratio`（默认 0.25）既有语义保持不变：仅对 `non_doi_carrier_unindexed` 生效，超过则不予豁免并给出原“exemption cap”失败说明。
- `details` 增加 `exemption_ratio`、`cjk_standard_exemption_ratio`、`max_exemption_ratio`、`max_non_doi_carrier_ratio`、`exemption_cap_exceeded`、`exempted_total`。

### 3. 豁免条目清单（details 与 Markdown 报告）

- `details["entries"]` 每条增加 `authors`、`source`、`exempted` 字段。
- `details["exempted_entries"]` 列出**实际被豁免**的条目，字段含 `key`、`title`、`year`、`authors`、`source`、`status`。
- `_format_report(report, gate_summary=None)` 新增可选 `gate_summary` 参数（向后兼容旧调用）；门禁写出的 `CITATION_VERIFICATION.md` 增加：
  - 摘要表：`Verification rate (verified / total)`、`Pass rate (verified + uncertain; not a verification rate)`、`Exemption-adjusted pass rate`、`Exempted entries (not independently verified)`。
  - `## Exempted Entries (Not Independently Verified)` 表格，列 `Bib Key | Year | Authors | Source | Title`。

### 4. P2-12 `pass_rate` 命名与文案

- `VerificationReport` 新增 `pass_rate_including_uncertain` 属性；保留 `pass_rate` 作为已弃用别名（进程内旧调用兼容）。
- `VerificationReport.to_dict()` JSON 中移除易误读的 `pass_rate`，改为 `pass_rate_including_uncertain`。
- Markdown 报告与 `verify_citations` 工具摘要文案均明确标注 “not a verification rate”。
- `CitationGate.details` 保留 `pass_rate` 兼容 `research_assistant/eval/metrics.py`（不在 W2 独占文件内，未改动），并同时输出 `pass_rate_including_uncertain`。

### 5. 前端 `CitationWorkbench`

保持既有解析不变量（解析后端 `### [TAG]` 块、忽略 `## Summary` 与 `| Metric | Value |` 摘要表、未识别状态默认 `"unknown"`），新增：
- `parseCitationSummary()`：从摘要表解析原始核验率、豁免调整后通过率、含存疑通过率与豁免数量。
- `parseExemptedCitationEntries()`：解析 `## Exempted Entries` 表格（`key/year/authors/source/title`），主条目解析跳过该小节，不混入主表。
- `parseCitationVerificationReport()` 支持从元数据 bullet 读取 `Year`/`Authors`/`Source`（仅在存在时写入可选字段，不影响既有 `toEqual` 断言）。
- 组件顶部展示「原始核验率（verified / total）」「豁免调整后通过率」「含存疑通过率（非核验率）」；底部展示「豁免条目 (N) — 未独立核验」表（Bib Key / Year / Authors / Source / Title）。

## 三、测试变更清单

新增 `tests/test_citation_gate_exemptions.py`（8 个用例）：
- 1 verified + 9 cjk：`passed=False`、`verification_rate=0.1`、`exemption_adjusted_rate=0.1`、`cjk_no_doi_exempted=0`、`exempted_entries=[]`、failures 含上限与低于阈值原因。
- 8 verified + 2 cjk/standard（20%）：通过，原始率 0.8、调整率 1.0，`exempted_entries` 含 key/title/year/authors/source/status，`entries` 的 `exempted` 标记正确。
- 可配置上限：默认 75% 下 1+9 失败；`max_exemption_ratio=0.90` 及别名 `max_cjk_standard_exemption_ratio=0.90` 下通过。
- 非 DOI 载体 25% 上限语义保留（3+1 通过且原始率 0.75/调整率 1.0；2+2 失败且 `non_doi_carrier_exempted=0`）。
- 报告落盘包含两种比率、`not a verification rate` 文案、`## Exempted Entries` 表格与 Year/Authors/Source。
- `VerificationReport.to_dict()` 含 `pass_rate_including_uncertain` 且不含 `pass_rate`。

既有测试断言修改：
1. `tests/test_non_doi_english_carriers.py::test_citation_gate_non_doi_carrier_within_25_pct_cap_passes`
   - 原断言：`res.details["verification_rate"] == 1.0`。
   - 改为：`verification_rate == 0.75`（3/4 原始核验率）+ `exemption_adjusted_rate == 1.0` + `exempted_entries` 长度与 key 断言。
   - 理由：`verification_rate` 现按 P0-2 要求严格表示 `verified/total`，调整后比率单列，不能再用调整后比率冒充原始核验率。
2. `tests/test_p3_grounding_consistency.py::test_citation_gate_exempts_standard_pattern_when_academic_refs_verified`
   - 原断言：`res.details["verification_rate"] == 1.0`。
   - 改为：`verification_rate == round(9/11, 4)` + `exemption_adjusted_rate == 1.0` + `exempted_entries` 键集合 `{"gb51129", "jgj1"}`。
   - 理由同上。

前端测试（`frontend/src/components/tasks/__tests__/auditFixes.dom.test.tsx`）：
- 新增用例：构造含 10% 原始核验率、100% 豁免调整后通过率与 2 条 `## Exempted Entries` 的报告，断言 `parseCitationSummary`、`parseExemptedCitationEntries`、`parseCitationVerificationReport` 的解析结果，并渲染 `CitationWorkbench` 断言展示原始核验率/豁免调整后通过率/含存疑通过率/豁免条目 Year/Authors/Source，且豁免表条目不进入主条目列表。
- W5 反馈的重复文本匹配修复：豁免表（2 行）与主表可能渲染相同 key/source，断言改用 `within(screen.getByTestId("citation-exempted"))` 限定到豁免条目区块，并用 `getAllByText("cjk_no_doi_unindexed")` 断言长度为 2，同时断言 `parseCitationVerificationReport` 中 `zh1` 仅出现一次。修复后 `npx vitest run src/components/tasks/__tests__/auditFixes.dom.test.tsx` -> 14 passed（2026-12-17 复跑，Linux 沙箱）。

未修改但已复跑验证的既有相关测试：`test_fix_pipeline_cjk.py`（1 verified + 2 豁免，66.7% ≤ 75% 仍通过）、`test_gates.py`、`test_p2_regressions.py`、`test_w3_citation_graph.py`、`test_wave2_citations_gates.py`、`test_audit_sci_citations.py`、`test_pipeline.py`、`test_w1_search_gates.py`、`test_eval.py`、`test_phase0_phase1_engine.py`、`test_p4_word_bibtex.py`。

## 四、验证命令与结果

> 环境说明：本会话 shell 为隔离 Linux 沙箱（Python 3.10.12 / Node 22.23.5），**Windows 本机 `.venv` 未复跑**（“Windows 本机未复跑”）；沙箱为补齐依赖临时 `pip install` 了 pytest/httpx/fastapi 等，并在 `frontend/node_modules` 以 `--no-save --no-package-lock` 安装了 Linux 原生 rollup/esbuild 二进制（仅未跟踪依赖目录，未改 `package.json`/lockfile）。

后端相关 pytest（Linux 沙箱）：
```
python3 -m pytest -p no:cacheprovider -q \
  tests/test_citation_gate_exemptions.py \
  tests/test_non_doi_english_carriers.py \
  tests/test_fix_pipeline_cjk.py \
  tests/test_gates.py tests/test_p2_regressions.py \
  tests/test_p3_grounding_consistency.py tests/test_w3_citation_graph.py \
  tests/test_wave2_citations_gates.py tests/test_audit_sci_citations.py
# -> 200 passed in 5.39s
```
```
python3 -m pytest -p no:cacheprovider -q \
  tests/test_pipeline.py tests/test_w1_search_gates.py tests/test_eval.py \
  tests/test_phase0_phase1_engine.py tests/test_p4_word_bibtex.py
# -> 85 passed in 7.87s
```

ruff（沙箱 ruff 0.17.7）：
```
python3 -m ruff check \
  research_assistant/gates/citation_gate.py \
  research_assistant/tools/citation_verify.py \
  tests/test_citation_gate_exemptions.py \
  tests/test_non_doi_english_carriers.py \
  tests/test_p3_grounding_consistency.py
# -> All checks passed! (exit 0)
```

前端 vitest / tsc（Linux 沙箱）：
```
cd frontend
npx vitest run src/components/tasks/__tests__/auditFixes.dom.test.tsx
# -> 1 file / 14 tests passed
npx vitest run src/components/tasks/__tests__/auditFixes.dom.test.tsx \
  src/views/__tests__/audit3FrontendFixes.dom.test.tsx \
  src/views/__tests__/w3ResearchFeatures.dom.test.tsx
# -> 3 files / 31 tests passed（最终改动后复跑 auditFixes 为 14 passed）
npx tsc --noEmit
# -> exit 0
```

Python 语法编译检查：`python3 -m py_compile research_assistant/gates/citation_gate.py research_assistant/tools/citation_verify.py tests/test_citation_gate_exemptions.py` -> OK。

## 五、未验证项

- **Windows 本机未复跑**：`.\\.venv\\Scripts\\pytest.exe`、`.venv` 的 ruff/mypy、`npm run build`、桌面端相关流程均未在 Windows 本机执行。
- **mypy 未运行**：沙箱网络安装 `mypy` 多次超时，未能执行 `python3 -m mypy research_assistant`；改动处均保持既有类型注解，待 Windows 本机或 CI 复跑。
- 未运行全量后端 pytest（仅运行与引文/门禁/管线/eval 相关的 285 个用例）与全量前端 vitest（仅运行受影响的 3 个测试文件）。
- 未执行 `npm run build` 重新生成 `research_assistant/web/static/` 静态产物（本次仅改源码与测试，构建产物由后续发布流程统一更新）。
- 未做真实在线 Crossref/OpenAlex/SourceStore 联调；未验证真实运行目录中 `gates_report.json` 与 `CITATION_VERIFICATION.md` 的端到端展示。

## 六、回滚方式

本次改动仅涉及源码、测试与文档，无数据库/持久化结构变更。回滚命令（在仓库根目录）：
```powershell
git checkout -- research_assistant/gates/citation_gate.py research_assistant/tools/citation_verify.py frontend/src/components/tasks/CitationWorkbench.tsx frontend/src/components/tasks/__tests__/auditFixes.dom.test.tsx tests/test_non_doi_english_carriers.py tests/test_p3_grounding_consistency.py
Remove-Item tests/test_citation_gate_exemptions.py, docs/changes-2026-12-17/02-citation-integrity.md
```
（如前端未跟踪的 `node_modules/@rollup/rollup-linux-x64-gnu` 与 `@esbuild/linux-x64` 为本次沙箱安装，可删除对应目录恢复原依赖树。）
