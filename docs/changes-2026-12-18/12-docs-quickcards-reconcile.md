# T12：首屏快捷卡片 / 投稿前体检入口 / 模板同步文档核对（2026-12-18）

- 日期：2026-12-18
- 角色：文档核对工程师
- 范围：对照 `docs/changes-2026-12-18/08-precheck-entry-and-quick-cards.md` 与实际代码，核对 `README.md`、`docs/USER_GUIDE.md`、`docs/使用指南_精简版.md`、`PROJECT_STATUS.md`、`scripts/build_user_manual_docx.py` 及 `docs/Research_Assistant_使用说明与功能手册_3.10.6.docx`。
- 依据代码：`QuickTemplateCards.tsx`、`PreSubmissionCheckPanel.tsx`、`TaskLaunchSection.tsx`、`TasksView.tsx`、`ChatView.tsx`、`IdeaExecuteModal.tsx`、`workspaceStore.ts`、`research_assistant/profiles.py`、`research_assistant/workflows/registry.py`。
- 约束：仅修改独占文件；未改任何源码/前端/版本号文件；未编造测试结果。

## 一、核对表

| 项 | 文档原表述（T9 同步后） | 实际实现 | 是否修改 |
|---|---|---|---|
| 快捷卡片出现位置 | 仅写“空白新会话首屏提供三张快捷卡片” | `ChatView` 空白新会话页 `WorkspaceProfileEmptyHint` 下方与 `TasksView` 主内容区顶部（`TaskFilesPanel` 上方）均渲染 `QuickTemplateCards` | **已改**：README / USER_GUIDE / 精简版 / PROJECT_STATUS / 手册脚本均补充“对话页空白首屏 + 任务页顶部” |
| 快捷卡片内容与画像默认 | 仅写“按 `sci_en` / `cn_eng` 体系切换，点击仅打开对应任务模板” | `sci_en`：生成科研初稿（`paper`）/ 投稿前体检（`pre_submission_check`）/ 审稿返修（`rebuttal`）；`cn_eng`：职称论文快写（`quick_zh_paper`）/ 工程稿件体检（`pre_submission_check`）/ 数据分析与制图（`data_analysis`）；未设画像默认 `sci_en` 组；点击打开对应任务模板表单并预填默认标题/目标 | **已改**：补充三张卡片名称、默认 `sci_en` 组与“预填默认配置” |
| 快捷卡片点击去向 | 泛写“仅打开对应任务模板” | `TasksView` 点击打开既有新建任务弹窗并预选模板（`pre_submission_check` 直接显示专用表单）；`ChatView` 非体检卡片打开 `IdeaExecuteModal` 并预填，体检卡片 `navigate("/runs?compose=pre_submission_check")` | **已改**：注明体检卡片跳转任务页专用体检表单，不新增平行入口/路由 |
| 投稿前体检入口（任务模板下拉框） | USER_GUIDE：“任务模板下拉框中的「投稿前体检」模板项用于入口发现；普通任务提交链路的通用多 Agent 调度不适用” | `TaskLaunchSection` 在 `multiAgent && workflowId === "pre_submission_check"` 时隐藏研究主题/通用附件/权限/费用/「开始执行」，渲染 `PreSubmissionCheckPanel` 专用表单 | **已改**：USER_GUIDE 6.2、精简版、手册脚本、README、PROJECT_STATUS 均改为“选择即渲染专用体检表单并调用 `POST /api/precheck/run`” |
| 专用体检表单输入/选项 | 仅列 API 输入与输出 | 支持上传 `.docx` 或填工作区路径；可选 `.bib` 与 `.json/.csv/.tsv` 数据（上传或路径）；期望章节；勾选导出问题清单版 `.docx`；高级门禁阈值；上传模式下 `.bib`/数据仅填路径会本地报错提示改用上传 | **已改**：USER_GUIDE 6.2 输入与当前入口补充表单能力及上传模式限制 |
| 对话转任务弹窗（`IdeaExecuteModal`）模板数量 | 文档未明确模板列表；无“仅 5 个模板”残留 | `WORKFLOW_TEMPLATES` 含 6 个标准工作流 + `single`（共 7 项）；按 `getAllowedWorkflowIdsForProfile(profile)` + `single` 过滤排序，未设画像为 `paper, quick_zh_paper, research_sprint, data_analysis, rebuttal, pre_submission_check, single`；选中 `pre_submission_check` 显示提示、禁用通用「转为任务」并提供「打开投稿前体检表单」跳转 | **已改**：USER_GUIDE 入口收敛说明、精简版快捷卡片说明、PROJECT_STATUS、手册脚本补充“与任务入口共用当前体系可见标准工作流（含 `pre_submission_check`）+ 快速直出（`single`）”及体检选中行为 |
| `workspaceStore` 画像同步 | 仅写“两个体系下任务模板下拉框均可见 `pre_submission_check`” | `SCI_EN_WORKFLOW_IDS`（paper, research_sprint, data_analysis, rebuttal, pre_submission_check）、`CN_ENG_WORKFLOW_IDS`（quick_zh_paper, paper, data_analysis, rebuttal, research_sprint, pre_submission_check）、`ALL_STANDARD_WORKFLOW_IDS`（6 个）均含 `pre_submission_check`，与 `profiles.py` 的 `allowed_workflows` 顺序一致；`IdeaExecuteModal` 已同步 | **核对通过，未额外修改**（既有“均可见/隐藏 quick_zh_paper/置顶 quick_zh_paper”表述准确） |
| 工作流计数 6 个 | 各文档均为“6 个标准工作流” | `registry.py` 6 个工作流 | **核对通过，无过时残留** |
| 角色计数 7 个 | README / USER_GUIDE / PROJECT_STATUS / 手册脚本为“6 个深度科研角色 + 1 个 `precheck_auditor`”；手册 `/role` 表写“6 个内置科研角色” | `registry.py` 7 个角色，其中 `precheck_auditor` 仅用于体检节点归属、不承担 LLM 写作 | **核对通过**（`/role` 面向 6 个深度科研角色，与 `USER_GUIDE` 5.3 标题口径一致，未改） |
| 投稿前体检节点数 5 | USER_GUIDE / 手册写“5 个确定性节点：parse_manuscript → verify_citations / check_document / weak_claim_hints → report” | `registry.py` 恰好 5 个步骤 | **核对通过** |
| 过时表述残留（“5 个工作流”“仅 5 个模板”等） | T9 已清理 | — | **复核无匹配**（目标 5 个文档中 `grep` 无“5 个工作流/5 个标准/五个工作流/5 个模板/5 个角色”等） |

## 二、改动文件

| 文件 | 改动摘要 |
|---|---|
| `README.md` | Pre-submission check 条目补充 Web 专用表单入口与不走通用 dispatcher；前端条目更新快捷卡片位置、三张卡片名称、默认画像与体检卡片去向 |
| `docs/USER_GUIDE.md` | 2.3 提示、入口收敛说明、6.1 模板说明更新快捷卡片与体检入口；6.2 补充表单输入/选项、当前入口（专用表单、`?compose=pre_submission_check`、`IdeaExecuteModal` 提示与禁用） |
| `docs/使用指南_精简版.md` | 双体系说明、投稿前体检、首屏快捷卡片三处同步快捷卡片位置/名称/默认画像、专用体检表单入口与对话转任务模板口径 |
| `PROJECT_STATUS.md` | 声明式工作流条目与已知边界补充专用体检表单与前端入口；技能与前端条目补充快捷卡片位置/名称/默认画像与对话转任务模板口径 |
| `scripts/build_user_manual_docx.py` | 第 1 章能力表、2.3 提示、第 4 章界面总览、第 6 章导语与 6.2「当前入口」文案同步 |
| `docs/Research_Assistant_使用说明与功能手册_3.10.6.docx` | 由脚本重新生成（36 张表） |
| `docs/changes-2026-12-18/12-docs-quickcards-reconcile.md` | 本报告（新建） |

## 三、验证结果

环境说明：隔离 Linux 沙箱（Python 3.10.12，python-docx 1.2.0）；`pip install --user pytest python-dotenv pydantic pyyaml httpx requests` 仅安装于沙箱用户目录，未改仓库依赖文件；**Windows 本机 `.venv` 未复跑**。

| 检查 | 命令 | 结果 |
|---|---|---|
| 手册脚本语法 | `python3 -m py_compile scripts/build_user_manual_docx.py` | 通过（exit 0） |
| 重新生成手册 | `python3 scripts/build_user_manual_docx.py` | 成功输出 `docs/Research_Assistant_使用说明与功能手册_3.10.6.docx`；复核 36 张表，含 `3.10.6`、`pre_submission_check`、`生成科研初稿`、`工程稿件体检`、`/runs?compose=pre_submission_check`、`专用体检表单`、`对话转任务`、`快速直出`、`6 个标准工作流`、`precheck_auditor` |
| 治理测试 | `python3 -m pytest -p no:cacheprovider -q --noconftest tests/test_skills_docs_governance.py -k "manual or audit_strict or off_mission or core_docs or bare_python or claude_settings or sync_manifest or writer_md or nsfc or lca or ci_enforces or retained_skills"` | **12 passed, 1 deselected**（1 warning 为 pytest 未知配置项 `asyncio_mode`） |
| 版本/手册一致性 | `python3 -m pytest -p no:cacheprovider -q --noconftest tests/test_fix_skills_ops.py::test_base02_ops12_versions_and_manual` | **1 passed** |
| 过时计数/旧表述残留 | `grep -nE "5 个工作流\|5 个标准\|5 个声明式\|五个工作流\|仅 5 个\|5 个模板\|五个模板\|5 个角色\|五个角色" ...` 及旧快捷卡片/“入口发现”表述检索 | 无匹配 |
| 文档/代码核对 | 阅读 T8 报告与上述前端/后端代码 | 已逐项核对（见核对表） |

## 四、未验证项

- **Windows 本机未复跑**：`.\.venv\Scripts\pytest.exe`、`ruff`、`mypy`、`build.py --check-only`、`npm run test/build` 均未在 Windows PowerShell 5.1 执行（沙箱无法运行 Windows `.venv` 可执行文件）。
- **Word 手册视觉排版未人工检查**：仅用 `python-docx` 读取结构/关键词，未在真实 Word/WPS 中检查分页、表格宽度与中文排版。
- **未做真实浏览器/桌面端走查**：快捷卡片与专用体检表单的交互按源码与 T8 报告核对，未启动真实前端验证视觉与响应式布局。
- **T8 未验证项仍沿用 T8 报告**：前端全量 vitest、`npm run coverage`、`npm run build`（静态产物未重建）及真实后端 `POST /api/precheck/run` 联调不在本次文档核对范围。
- **历史报告未改**：`docs/changes-2026-12-17` 及 `docs/changes-2026-12-18/01–09` 既有报告未修改。

## 五、回滚方式

注意：这些文件在本次修改前已含 T9 / 其他线程的未提交修改，**不要整文件 `git checkout`**；请按以下手工撤回本次新增/替换文案：

```powershell
Set-Location "D:\vscode files\research-assistant-v3"
# 1. 删除本报告
Remove-Item docs\changes-2026-12-18\12-docs-quickcards-reconcile.md
# 2. 逐文件还原本次替换的句子（搜索以下关键短语改回 T9 版本）：
# - README.md：搜索 "dedicated check form" 与 "空白新会话首屏与任务页顶部提供三张快捷卡片"
# - docs\USER_GUIDE.md：搜索 "对话页空白新会话首屏与任务页主内容区顶部均提供三张快捷卡片"、"弹窗模板下拉与任务入口共用"、"专用体检表单支持上传文件或填写工作区路径"、"在任务页「任务模板」下拉框选择「投稿前体检」即渲染专用体检表单"
# - docs\使用指南_精简版.md：搜索 "对话页空白新会话首屏与任务页主内容区顶部"、"入口：在任务页「任务模板」下拉框选择「投稿前体检」"
# - PROJECT_STATUS.md：搜索 "Web 端在任务模板下拉框选择该工作流时改为渲染专用体检表单"、"对话页空白新会话首屏与任务页顶部三张快捷卡片"
# - scripts\build_user_manual_docx.py：搜索 "对话页空白首屏与任务页顶部三张快捷卡片"、"任务页主内容区顶部与对话页空白首屏均提供三张快捷卡片"、"选择 pre_submission_check 模板时新建任务弹窗改为渲染专用体检表单"
# 3. 还原手册为修改前版本（仓库已跟踪该 docx）：
git checkout -- "docs\Research_Assistant_使用说明与功能手册_3.10.6.docx"
# 若后续已重建静态资源或提交，请按提交记录仅还原上述独占文件对应 hunk。
```
