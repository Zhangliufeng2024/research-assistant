# T9：v3.11 文档与手册全面同步（2026-12-18）

- 日期：2026-12-18
- 角色：项目文档工程师
- 范围：同步 V2 阶段 4-3 文档部分与前序线程（`docs/changes-2026-12-18/01–07`）遗留的文档/口径更新；新增可选 PDF 导出评估 Spike；按文案变更重新生成 3.10.6 Word 手册。
- 依据：`docs/changes-2026-12-18/01-rebuttal-closure.md`、`02-analysis-dag-and-attachments.md`、`03-manuscript-adapter.md`、`04-cn-lit-import.md`、`05-pre-submission-check.md`、`06-task-templates-and-wizard.md`、`07-library-export-and-api-freeze.md`、`docs/spikes/cnki-online-channel-feasibility.md`、`docs/changes-2026-12-17/09-docs-final-sync.md`，以及当前代码实装核对（`workflows/registry.py`、`profiles.py`、`routes_precheck.py`、`routes_sources.py`、`TaskLaunchSection.tsx`、`RebuttalMatrixTab.tsx`、`SourcesView.tsx`、`TaskQualityAuditPanel.tsx` 等）。
- 说明：`docs/changes-2026-12-18/08-*.md` 尚未生成（T8 报告缺失），首屏快捷卡片按任务说明写入文档并在本报告标注“待核对”；未修改任何源码、前端文件或版本号文件。

## 一、改动文件

| 文件 | 改动类型 | 改动摘要 |
|---|---|---|
| `README.md` | 修改 | 工作流 5→6（新增 `pre_submission_check` 投稿前体检）、角色 7（6 深度角色 + `precheck_auditor`）；补充投稿前体检输入/输出/边界、Rebuttal 闭环、analysis 入 DAG 与附件/快照、中文文献 `.ris`/`.bib` 批量导入与资料库 `.bib`/`.ris` 导出、CNKI 边界与 Spike 引用、首屏快捷卡片说明、冻结 API 标记说明、可选 PDF 导出评估引用 |
| `docs/USER_GUIDE.md` | 修改 | 工作流 5→6 与任务模板说明；新增 6.2 投稿前体检（输入/输出/能力边界/当前入口）、6.3 `quick_zh_paper` 工程师向导；补充 5.3 `precheck_auditor`、analysis 入 DAG 与任务详情快照、paper 附件、Rebuttal 闭环（导入/`Response_Letter.docx`/Track Changes）、中文文献批量导入与导出、冻结 API 清单、首屏快捷卡片、术语与 `/role` 说明 |
| `docs/使用指南_精简版.md` | 修改 | 工作流 5→6；首屏快捷卡片；`quick_zh_paper` 工程师向导；投稿前体检边界与入口；Rebuttal 闭环；中文文献 `.ris`/`.bib` 批量导入与 CNKI 边界、资料库 `.bib`/`.ris` 导出；analysis DAG/分析快照；冻结 API 提示；豁免不等于通过口径 |
| `CLAUDE.md` | 修改 | 第 1 节工作流 6 个 + 角色 7 个（含 `precheck_auditor`）、流水线顺序 `PLAN -> ANALYSIS -> RESEARCH || FIGURES -> ...` 与 analysis DAG/快照、Rebuttal 闭环、可选 PDF 导出评估；新增不变量：投稿前体检豁免口径、冻结 API 标记、中文文献边界 |
| `PROJECT_STATUS.md` | 修改 | 流水线加入 analysis DAG 与快照/附件说明；声明式工作流 6 个 + 7 角色、`quick_zh_paper` 向导、`pre_submission_check` 详情；资料库与返修补充中文 `.ris`/`.bib` 批量导入与 Rebuttal 闭环；技能与前端 6 工作流 + 首屏快捷卡片；更新已知问题/边界（PDF 评估延后、体检/返修/中文文献边界）与路线图；保留版本号 `v3.10.6` |
| `scripts/build_user_manual_docx.py` | 修改 | 封面更新日期；第 1 章能力表、2.3 双体系、3.5 中文文献边界、4 界面总览、5.3 角色表、第 6 章（6 工作流、analysis DAG、`quick_zh_paper` 向导、6.1/6.2 投稿前体检）、第 8 章（Rebuttal 闭环、中文文献导入/导出、边界提示）、第 11/12 章（冻结 API、precheck/rebuttal/sources 端点）、附录 B 术语 |
| `docs/Research_Assistant_使用说明与功能手册_3.10.6.docx` | 重新生成 | 使用 `python-docx` 重新生成（36 张表，含 `pre_submission_check`、`Response_Letter.docx`、工程师向导、豁免不等于通过、`X-RA-API-Status` 等新文案） |
| `docs/spikes/optional-pdf-export-evaluation.md` | 新建 | 可选 `.docx` → PDF 导出评估：现状核实、需求约束、方案对比（Word COM / LibreOffice / 捆绑 / 纯 Python / 在线）、推荐延后与未来最小实现边界、未验证项 |
| `docs/changes-2026-12-18/09-docs-v311-sync.md` | 新建 | 本报告 |

## 二、逐项对照

| 任务项 | 对照结果 |
|---|---|
| 1. 5 个工作流 → 6 个工作流 | README / USER_GUIDE / 精简版 / CLAUDE.md / PROJECT_STATUS / 手册脚本与手册 docx 均已更新为 6 个标准工作流（`paper`、`quick_zh_paper`、`research_sprint`、`data_analysis`、`rebuttal`、`pre_submission_check`）；任务模板下拉框说明已同步（`pre_submission_check` 双体系可见，`sci_en` 隐藏 `quick_zh_paper`、`cn_eng` 置顶）。投稿前体检输入（外部 `.docx` + 可选 `.bib`/`.json`/`.csv`/`.tsv` 数据）、输出（`precheck_report.json` + Markdown 摘要 + 可选问题清单版 `.docx`，不修改原稿；双版本 Track Changes 仅在提供修订版 `.docx` 后可用）、边界（`ClaimGroundingGate` 仅启发式弱提示；豁免条目标注「未独立核验」，豁免不等于通过/已核验，存在豁免时整体状态为 `needs_review`）均已写明；另如实注明专用执行器入口为 `POST /api/precheck/run`，通用任务提交调度不适用于该无 LLM 写作角色工作流 |
| 2. Rebuttal 闭环 | README / USER_GUIDE / 精简版 / PROJECT_STATUS / 手册脚本与 docx 均补充：审稿意见文件导入（`.docx/.pdf/.txt/.md`，warnings 显式展示）、`Response_Letter.docx` 导出（逐条对照表 + 按审稿人分组）、原稿 vs 修订稿 Track Changes 导出（必须同时提供两份 `.docx`，不支持单文件自动修订）；与 `01-rebuttal-closure.md` 一致 |
| 3. analysis DAG/附件、quick_zh_paper 向导、中文文献导入、资料库导出与冻结 API | analysis 阶段入任务 DAG、任务详情分析快照（输入 SHA-256/核心指标/脚本快照）、paper 附件挂接（`.csv/.xlsx/.docx/.pdf` 等经 `data_files` 透传）已同步至 README / USER_GUIDE / 精简版 / PROJECT_STATUS / CLAUDE.md / 手册；`quick_zh_paper` 工程师向导表单字段与交互已同步；中文文献 `.ris`/`.bib` 批量导入（清洗/去重/入库核验/失败提示）与 CNKI 边界（引用 `docs/spikes/cnki-online-channel-feasibility.md` 结论，不承诺在线 CNKI 接口）已同步；资料库 `.bib`/`.ris` 前端导出与冻结 API 清单（`X-RA-API-Status` 与 `[internal]`/`[experimental]`）已同步 |
| 4. 首屏快捷卡片（T8） | 已按任务说明写入：三张卡片按 `sci_en`/`cn_eng` 切换，仅打开对应任务模板，不新增平行入口。**待核对**：`docs/changes-2026-12-18/08-*.md` 尚未生成，且当前工作区 `frontend/src/views/ChatView.tsx` 仍为旧 `SUGGESTIONS` 列表、未发现 T8 卡片实现；如 T8 最终实现/文案与此不一致，需按 T8 报告复核修订 |
| 5. 可选 PDF 导出评估 | 已新建 `docs/spikes/optional-pdf-export-evaluation.md`：核实当前 Word-only、无 `.docx`→PDF 实现且不调用 LibreOffice；对比 Word COM / 本机 LibreOffice / 捆绑引擎 / 纯 Python / 在线服务；推荐**延后**，并给出未来最小实现边界（仅检测本机 Word/LibreOffice、不增加安装包体积、缺失时明确提示、核心交付 Word-first、不改变门禁与权威交付）；未编造实现现状 |
| 6. 手册重新生成与治理测试 | 已用沙箱 `python-docx` 重新生成 `docs/Research_Assistant_使用说明与功能手册_3.10.6.docx`（36 张表，关键主题均命中）；治理测试与版本/手册一致性测试均通过（见下） |
| 7. 仅修改独占文件 | 本次仅修改/新建上文“一、改动文件”所列文件；未触碰源码、前端、版本号文件（`pyproject.toml` / `__init__.py` / `installer.iss` / `package.json`） |

## 三、验证结果

环境说明：当前 shell 为隔离 Linux 沙箱（Python 3.10.12），沙箱用户目录临时 `pip install --user pytest python-dotenv pydantic pyyaml httpx requests` 以运行测试（未写入仓库依赖文件）；**Windows 本机 `.venv` 未复跑**。首次运行治理测试因沙箱缺 `httpx` 导致 `research_assistant` 导入失败，补装后通过，属环境依赖问题而非本次改动。

| 检查 | 命令 | 结果 |
|---|---|---|
| 手册脚本语法 | `python3 -m py_compile scripts/build_user_manual_docx.py` | OK |
| 重新生成手册 | `python3 scripts/build_user_manual_docx.py` | `Generated: .../docs/Research_Assistant_使用说明与功能手册_3.10.6.docx`；复核：36 张表，含 `3.10.6`、`Zotero 同步`、`OA 全文一键入库`、`lookup_standard_clause`、`RA_MCP_SERVERS`、`run_script(`、`computer-science-ai`、`civil-structural-engineering`、`environmental-engineering`、`pre_submission_check`、`投稿前体检`、`Response_Letter.docx`、`豁免不等于通过`、`工程师向导`、`X-RA-API-Status` |
| 治理测试（手册/核心文档/技能审计等） | `python3 -m pytest -p no:cacheprovider -q --noconftest tests/test_skills_docs_governance.py -k "manual or audit_strict or off_mission or core_docs or bare_python or claude_settings or sync_manifest or writer_md or nsfc or lca or ci_enforces or retained_skills"` | **12 passed, 1 deselected**（1 warning 为 pytest 对 `asyncio_mode` 配置项的未知选项提示） |
| 版本/手册一致性 | `python3 -m pytest -p no:cacheprovider -q --noconftest tests/test_fix_skills_ops.py::test_base02_ops12_versions_and_manual` | **1 passed** |
| 残留检查 | `grep -n "5 个工作流\|5 个标准\|5 个声明式\|五个工作流" ...`（目标文档） | 无匹配；仅剩“5 个确定性节点”“5 个扩展工具”等非工作流计数 |
| 改动范围检查 | `git status --short ...` | 仅上述独占文件显示修改/新增 |

## 四、未验证项

- **Windows 本机未复跑**：`.\.venv\Scripts\pytest.exe`、`.\.venv\Scripts\ruff.exe`、`mypy`、`build.py --check-only`、`npm run test/build` 均未在 Windows PowerShell 5.1 下执行（沙箱无法运行 Windows `.venv` 可执行文件）。
- **T8 首屏快捷卡片待核对**：`docs/changes-2026-12-18/08-*.md` 未生成，且当前工作区 `frontend/src/views/ChatView.tsx` 尚未出现三张快捷卡片实现；文档按任务说明写入，需在 T8 落地后按实际实现/报告复核。
- **Word 手册视觉排版未人工检查**：仅用 `python-docx` 读取校验结构与主题关键词，未在真实 Microsoft Word / WPS 中检查新版手册分页、表格宽度与中文排版。
- **未做真实浏览器/桌面端文案走查**：文档同步以代码与 01–07 报告为依据，未在真实 UI 中逐项核对按钮文案。
- **历史报告未改**：`docs/changes-2026-12-17/07-entry-consolidation.md` 等历史报告中的“5 个工作流”描述属于当时记录，未修改；如治理需要另行处理。

## 五、回滚方式

注意：`PROJECT_STATUS.md` 与 `scripts/build_user_manual_docx.py` 在本次改动前已含 T7 / W9 等线程的未提交修改，**不要整文件 `git checkout`**；请按本报告“一、改动文件”逐项还原。仅本次新增文件可直接删除。PowerShell 5.1 示例：

```powershell
Set-Location "D:\vscode files\research-assistant-v3"
# 删除本次新建文件
Remove-Item docs\spikes\optional-pdf-export-evaluation.md
Remove-Item docs\changes-2026-12-18\09-docs-v311-sync.md

# 若需恢复手册为本次重新生成前的版本（仓库已跟踪该 docx）：
git checkout -- "docs/Research_Assistant_使用说明与功能手册_3.10.6.docx"

# 其余已修改文档（README.md、docs/USER_GUIDE.md、docs/使用指南_精简版.md、CLAUDE.md、
# PROJECT_STATUS.md、scripts/build_user_manual_docx.py）若改动前无其他未提交修改可逐个
# git checkout -- <文件>；否则请按本报告“二、逐项对照”手工撤回本次新增段落/条目。
```
