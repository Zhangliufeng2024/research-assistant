# T5：投稿前体检 pre_submission_check 后端工作流与报告（V2 阶段 2-2）

- 日期：2026-12-18
- 范围：新增声明式工作流 `pre_submission_check`（`WorkflowRegistry` + `profiles.py` 双画像可见）、确定性门禁编排与结构化《投稿前体检报告》（`precheck_report.json` + Markdown 摘要 + 可选问题清单版 `.docx`）、paper 流水线「论文出厂体检卡」后端接口与前端展示组件。
- 约束：未编造任何测试结果或 DOI；仅改动本线程独占文件；未修改 `TaskLaunchSection.tsx` / `TasksView.tsx` / `SourcesView.tsx` / `routes_reviews.py`；`CitationWorkbench.tsx` 未改动（保持「未识别状态默认 unknown」不变量）。

## 一、改动文件

### 后端（新建）
- `research_assistant/gates/pre_submission_check.py`
- `research_assistant/docgen/pre_submission_report.py`
- `research_assistant/web/routes_precheck.py`
- `tests/test_pre_submission_check.py`

### 后端（修改）
- `research_assistant/workflows/registry.py`：新增角色 `precheck_auditor` 与工作流 `pre_submission_check`
- `research_assistant/profiles.py`：`sci_en` / `cn_eng` 的 `allowed_workflows` 与 `_STANDARD_WORKFLOW_IDS` 加入 `pre_submission_check`
- `research_assistant/web/app.py`：注册 `routes_precheck.router`（`prefix="/api"`，最小改动）
- `tests/test_workspace_profiles.py`：更新受画像工作流列表新增项影响的期望顺序（4 处列表）

### 前端（新建）
- `frontend/src/components/tasks/PreSubmissionReportPanel.tsx`
- `frontend/src/components/tasks/__tests__/preSubmissionReport.dom.test.tsx`

### 前端（最小修改）
- `frontend/src/components/tasks/TaskQualityAuditPanel.tsx`：新增可选 `runName` prop，拉取 `/api/precheck/factory-card/{run_name}` 并渲染「论文出厂体检卡」；404 静默隐藏
- `frontend/src/components/tasks/TaskFilesPanel.tsx`：仅新增传递 `runName={effectiveRunName}`

### 报告
- `docs/changes-2026-12-18/05-pre-submission-check.md`（本文件）

> 说明：工作区中 `TaskFilesPanel.tsx`、`registry.py` 等文件同时存在其他线程（如 T2 实证分析、T6 入口模板）的改动；本次仅叠加本线程所需的最小 hunk，未回退他人改动。

## 二、执行模型（无 LLM 写作角色）

- 工作流定义：`WorkflowDefinition(id="pre_submission_check", specialized_executor="pre_submission_check")`，声明 5 个确定性节点：`parse_manuscript` → `verify_citations` / `check_document` / `weak_claim_hints` → `report`。
- 角色 `precheck_auditor` 仅用于满足 `WorkflowDefinition.validate()` 的节点归属约束，`tool_allowlist=()`、`max_turns=1`，**不承担 LLM 写作或改写**。
- **专用执行器**：`research_assistant/web/routes_precheck.py` 直接调用 `gates.pre_submission_check.run_pre_submission_check`（异步门禁编排），**不经过**通用 `build_task_dispatcher` / `workflows.runner` 的 LLM 代理循环（这两个模块不在本线程独占文件内，未修改）。
- 输入契约：
  - 必选：外部 `.docx` 稿件（JSON 传工作区内 `docx_path`，或 multipart 上传字段 `file`/`docx`/`manuscript`）；
  - 可选：`.bib`（字段 `bib_path` / 上传 `bib`）与数据文件 `.json/.csv/.tsv`（字段 `data_path` / 上传 `data`）、`expected_sections`、`output_dir`、`export_annotated`、引文门禁阈值（`min_pass_rate` / `max_exemption_ratio` / `max_non_doi_carrier_ratio`）。
- 路由：
  - `POST /api/precheck/run`：触发体检并落盘 `precheck_report.json`、`precheck_report.md` 与可选 `*_问题清单版.docx`；返回结构化报告与相对路径。
  - `GET /api/precheck/runs/{run_id}`：回读已保存报告。
  - `GET /api/precheck/runs/{run_id}/annotated.docx`：下载问题清单版 `.docx`。
  - `GET /api/precheck/factory-card/{paper_name}`：从 paper 运行目录的 `gates_report.json` 构建同口径「论文出厂体检卡」。
- 安全与恶意/超大输入：上传流式写盘 + 体积上限（稿件默认 100MB，`.bib`/数据 20MB），`parse_manuscript` 入口强制 ZIP 条目数/解压总量/压缩比/路径穿越/敏感路径校验；路由按异常映射 403/413/415/422/504。

## 三、关键改动

### 1. 投稿前体检编排（`gates/pre_submission_check.py`）
- **解析**：`manuscript_adapter.parse_manuscript` 解析外部 `.docx`（可选 `.bib`）；未提供 `.bib` 但解析出参考文献时，在输出目录生成 `references_from_manuscript.bib`（`bib_source="derived_from_manuscript"`）供 `CitationGate` 核验。
- **引文核验（CitationGate 口径）**：复用 `CitationGate` 的 `verification_rate`（原始 verified/total）、`exemption_adjusted_rate`（verified/(total-exempted)）、`exempted_entries`、`exemption_cap_exceeded` 等字段；每条 entry 附加 `category`（`verified|exempted|unverified|uncertain|network_error|retracted|unknown`）、`independently_verified`、`exempted_not_verified`。豁免条目一律标注「未独立核验」，`exempted_notice` 明示「豁免不等于通过或已核验」；即使门禁 `passed=True` 且存在豁免，整体状态也降为 `needs_review`（需人工复核），不写成通过。
- **文档结构与数值（DocGate 口径）**：调用 `DocGate`（占位符、期望章节、图表/表格编号、raw Markdown/LaTeX、可选 JSON 指标一致性），叠加 `manuscript_adapter` 的章节/图表编号连续性检查（标题编号不连续、正文引用缺标题、重复编号列为风险；未引用标题列为警告）；正文-表格同单位数值比对与 CSV/TSV 数据文件比对仅输出 `weak_hints`，JSON 指标不匹配列为风险。
- **主张-证据（启发式弱提示）**：`ClaimGroundingGate(severity="warn")` 全部归入 `claim_grounding`（`advisory=True`）与 `weak_hints`，明确「启发式弱提示，不承诺语义级核验，`supported` 不计为已核验」；执行异常降级为警告，不阻断体检。
- **结构化报告**：`precheck_report.json` 含 `status/status_label/status_reasons`、`categories`（verified/exempted/unverified/uncertain/network_error/retracted/weak/risks）、`citations`、`document`、`claim_grounding`、`exempted`、`exempted_notice`、`risks`、`weak_hints`、`warnings`、`limitations`、`outputs`。
- **出厂体检卡**：`build_factory_card(gates_report)` 把 `gates_report.json` 映射到同一口径结构（`kind="factory_card"`），保留 `verification_rate` / `exemption_adjusted_rate` / 豁免清单与「未独立核验」提示。

### 2. 报告与可选 docx（`docgen/pre_submission_report.py`）
- `render_precheck_markdown(report)`：中文 Markdown 摘要，分节展示总体计数、引文核验（原始核验率/豁免调整后通过率/含存疑通过率（非核验率）/豁免条目表）、文档结构与数值、主张-证据弱提示、风险项、弱提示、限制说明。
- `export_annotated_docx(source, report, out)`：先 `shutil.copy2` 到新路径再追加「附录：投稿前体检问题清单」，对命中占位符的段落尝试写入 Word 批注（python-docx 1.2 `add_comment`），**禁止 out == source**，不修改原稿。
- `export_revision_diff_docx(before, after, out)`：预留接口，仅在用户后续提供修订版 `.docx` 时懒加载 `docgen.docx_diff.export_tracked_changes_docx`；不做单文件自动修订。

### 3. 工作流与画像
- `registry.py` 注册 `pre_submission_check` 与 `precheck_auditor`；`profiles.py` 在 `sci_en`、`cn_eng` 的 `allowed_workflows` 末尾加入该工作流并纳入 `_STANDARD_WORKFLOW_IDS`，`/api/workflows` 两画像均可见。

### 4. 前端「论文出厂体检卡」
- 新增 `PreSubmissionReportPanel.tsx`：展示状态徽标、五类计数（已核验 / 豁免（未独立核验） / 未核验 / 弱提示 / 风险项）、原始核验率 / 豁免调整后通过率 / 含存疑通过率（非核验率）、豁免提示与豁免条目表、风险项、弱提示。
- `TaskQualityAuditPanel` 在 paper 工作流且提供 `runName` 时拉取 `/api/precheck/factory-card/{runName}` 并展示；`TaskFilesPanel` 仅传入 `runName`。`CitationWorkbench.tsx` 未改动。

## 四、验证命令与结果

> 环境说明：本会话 shell 为隔离 Linux 沙箱（Python 3.10.12 / Node 22.24.0），**Windows 本机未复跑**（Windows 本机 `.venv`、`.\.venv\Scripts\pytest.exe`、`npm run test`、`build.py --check-only` 均未执行）；沙箱临时 `pip install` 了 pytest/pytest-asyncio/httpx/fastapi/python-multipart/python-dotenv/ruff/mypy 以运行测试与检查，未改仓库依赖文件。

```bash
# 新增后端测试 + 画像测试
python3 -m pytest -p no:cacheprovider -q tests/test_pre_submission_check.py tests/test_workspace_profiles.py
# -> 16 passed in 14.37s

# 相关后端回归
python3 -m pytest -p no:cacheprovider -q \
  tests/test_pre_submission_check.py tests/test_workspace_profiles.py \
  tests/test_workflows.py tests/test_gates.py tests/test_citation_gate_exemptions.py \
  tests/test_manuscript_adapter.py tests/test_p1_web_contracts.py \
  tests/test_profile_chat_and_skills.py tests/test_quick_zh_and_redline.py \
  tests/test_plan_and_sprint_wording.py
# -> 94 passed in 52.86s

# 额外 web 路由回归
python3 -m pytest -p no:cacheprovider -q \
  tests/test_origin_guard.py tests/test_audit2_web_routes.py \
  tests/test_fix_web.py tests/test_phase5_modular_routes.py
# -> 80 passed, 1 failed：test_phase5_modular_routes.py::test_subrouters_import_cleanly_in_isolation
#    失败原因为该用例用系统 /usr/bin/python3 子进程导入，沙箱系统解释器未安装 httpx
#    （ModuleNotFoundError: No module named 'httpx'），与本改动无关，未修改该测试。

# ruff
python3 -m ruff check \
  research_assistant/gates/pre_submission_check.py \
  research_assistant/docgen/pre_submission_report.py \
  research_assistant/web/routes_precheck.py \
  research_assistant/workflows/registry.py research_assistant/profiles.py \
  research_assistant/web/app.py \
  tests/test_pre_submission_check.py tests/test_workspace_profiles.py
# -> All checks passed!

# mypy（仅改动文件）
python3 -m mypy \
  research_assistant/gates/pre_submission_check.py \
  research_assistant/docgen/pre_submission_report.py \
  research_assistant/web/routes_precheck.py \
  research_assistant/workflows/registry.py research_assistant/profiles.py
# -> 改动文件 0 error；仅报告既有无关文件 research_assistant/tools/frozen_exec.py:218
#    Unused "type: ignore" comment（沙箱 mypy 版本差异，未改动该文件）

# 前端类型检查
cd frontend; node node_modules/typescript/bin/tsc --noEmit
# -> exit 0

# 新增前端测试
node node_modules/vitest/vitest.mjs run src/components/tasks/__tests__/preSubmissionReport.dom.test.tsx
# -> 1 file / 3 tests passed

# 相关前端回归
node node_modules/vitest/vitest.mjs run \
  src/components/tasks/__tests__/preSubmissionReport.dom.test.tsx \
  src/components/tasks/__tests__/analysisDagAndAttachments.dom.test.tsx \
  src/components/tasks/__tests__/taskRefinement.dom.test.tsx \
  src/components/tasks/__tests__/auditFixes.dom.test.tsx
# -> 4 files / 25 tests passed
```

新增测试覆盖：工作流注册与双画像可见性；豁免口径（8 verified + 2 cjk 豁免：`verification_rate=0.8`、`exemption_adjusted_rate=1.0`、豁免清单 `independently_verified=False`、状态 `needs_review`、Markdown 不把豁免写成通过）；豁免上限超出与未核验风险；占位符/期望章节缺失/图引用缺标题/JSON 指标不一致/正文-表格与 CSV 数值弱提示；主张-证据 `advisory=True`；JSON 触发、multipart 上传、报告落盘、问题清单版 docx（原稿 sha256 不变）、`docx_diff` 预留接口、出厂体检卡；恶意/超大输入（非 docx 扩展名 415、损坏 docx 422、ZIP 路径穿越 403、超大上传 413、直接调用 `ManuscriptSizeError`/`ManuscriptFormatError`/`ManuscriptPathTraversalError`、JSON 路径越界 403）。

## 五、未验证项

- **Windows 本机未复跑**：`.\.venv\Scripts\pytest.exe`、`.venv` 的 ruff/mypy、全量 `mypy research_assistant`、`build.py --check-only`、`npm run test` 均未在 Windows PowerShell 5.1 下执行。
- 未运行全量后端 pytest（仅运行上述 175 个相关用例，其中 1 个为沙箱子进程缺 httpx 的环境性失败）与全量前端 vitest（仅 4 个任务相关测试文件）。
- 未执行 `npm run build` 重新生成 `research_assistant/web/static/` 静态产物。
- 未做真实在线 Crossref/OpenAlex/SourceStore 联调（引文核验在测试中注入 `verify_fn` / monkeypatch `verify_bibtex_file`）。
- 未在真实 Microsoft Word 中打开「问题清单版 .docx」检查批注渲染（仅用 python-docx 验证文件可打开且含附录）；未对真实复杂排版稿件（批注/修订/脚注/合并单元格）做端到端人工走查。
- 未启动桌面端/真实浏览器做「论文出厂体检卡」视觉走查（仅 jsdom 测试）。

## 六、需要 T6 / 后续线程同步的点

1. **任务模板下拉框**：`frontend/src/components/tasks/TaskLaunchSection.tsx`（T6 独占）的 `TASK_MODE_META` / `STANDARD_WORKFLOW_IDS` 需加入 `pre_submission_check`（中文标签如「投稿前体检」），`TasksView.tsx` 的标准工作流回退列表同步；`IdeaExecuteModal.tsx` 的 `WORKFLOW_TEMPLATES` 如展示标准模板也需同步。
2. **体检入口**：普通任务模板提交走 WS/`build_task_dispatcher` 的通用 LLM 工作流执行器，**不适用于** `pre_submission_check`（无 LLM 写作角色）。T6/后续 UI 应把「投稿前体检」指向专用入口（上传/选择 `.docx` + 可选 `.bib`/数据文件，调用 `POST /api/precheck/run`，展示 `report` 与下载 `annotated_docx`），或后续在 dispatcher 中为该 `specialized_executor` 增加专门分支（不在本线程独占文件内）。
3. **文档口径**：仓库文档（`docs/USER_GUIDE.md`、`docs/使用指南_精简版.md`、`README.md`、`PROJECT_STATUS.md` 等）中「5 个工作流 / 任务模板」需改为 6 个（`paper`、`quick_zh_paper`、`research_sprint`、`data_analysis`、`rebuttal`、`pre_submission_check`），并说明投稿前体检的输入输出与豁免口径。
4. **前端静态资源**：发布前需在 `frontend/` 执行 `npm run build` 更新 `research_assistant/web/static/`（本次未构建）。
5. **工作流测试断言**：若后续有测试断言画像过滤后的工作流数量或精确顺序，需包含 `pre_submission_check`（`tests/test_workspace_profiles.py` 已同步）。

## 七、T7 复检修复记录（2026-12-18）

T7 全仓检查反馈的 lint/类型问题已全部处理（不改变行为）：

- `research_assistant/docgen/pre_submission_report.py`：移除未使用的 `import re`（ruff F401）。
- `research_assistant/gates/pre_submission_check.py`：整理 `MAX_MANUSCRIPT_*` 导入顺序（ruff I001）；补充 `_as_dict` 类型收窄辅助函数，消除 `build_factory_card` 中 `details` 联合类型/`None` 访问的 mypy 报错。
- `research_assistant/web/routes_precheck.py`：JSON 分支变量重命名（`json_docx_path` / `json_bib_path` / `json_data_path`，消除 no-redef）；补充 `_as_dict` 收窄 `meta.files`，消除 mypy 报错。

复跑命令与结果（Linux 沙箱，**Windows 本机未复跑**）：

```bash
python3 -m ruff check \
  research_assistant/gates/pre_submission_check.py \
  research_assistant/docgen/pre_submission_report.py \
  research_assistant/web/routes_precheck.py \
  research_assistant/workflows/registry.py research_assistant/profiles.py \
  research_assistant/web/app.py \
  tests/test_pre_submission_check.py tests/test_workspace_profiles.py
# -> All checks passed!

python3 -m mypy --platform win32 research_assistant
# -> Success: no issues found in 132 source files

python3 -m mypy --platform win32 \
  research_assistant/gates/pre_submission_check.py \
  research_assistant/docgen/pre_submission_report.py \
  research_assistant/web/routes_precheck.py
# -> Success: no issues found in 3 source files

python3 -m pytest -p no:cacheprovider -q tests/test_pre_submission_check.py
# -> 11 passed, 2 warnings in 7.66s
```

## 八、回滚方式

本次改动无数据库/持久化结构变更。注意 `registry.py`、`TaskFilesPanel.tsx` 等文件同时含其他线程的改动，**不要整文件 `git checkout`**；请按下列方式定向回滚（PowerShell 5.1）：

```powershell
Set-Location "D:\vscode files\research-assistant-v3"
# 删除新建文件
Remove-Item research_assistant\gates\pre_submission_check.py
Remove-Item research_assistant\docgen\pre_submission_report.py
Remove-Item research_assistant\web\routes_precheck.py
Remove-Item tests\test_pre_submission_check.py
Remove-Item frontend\src\components\tasks\PreSubmissionReportPanel.tsx
Remove-Item frontend\src\components\tasks\__tests__\preSubmissionReport.dom.test.tsx
Remove-Item docs\changes-2026-12-18\05-pre-submission-check.md
# 手工撤销以下文件中属于 T5 的 hunk：
# - research_assistant\workflows\registry.py（precheck_auditor 角色与 pre_submission_check 工作流注册）
# - research_assistant\profiles.py（_STANDARD_WORKFLOW_IDS 与两画像 allowed_workflows 中的 pre_submission_check）
# - research_assistant\web\app.py（precheck_router 导入与 include_router 两行）
# - frontend\src\components\tasks\TaskQualityAuditPanel.tsx（PreSubmissionReportPanel 导入、runName prop、factory-card effect 与渲染块）
# - frontend\src\components\tasks\TaskFilesPanel.tsx（仅 runName={effectiveRunName} 一行）
# - tests\test_workspace_profiles.py（4 处列表中的 "pre_submission_check" 项）
```
