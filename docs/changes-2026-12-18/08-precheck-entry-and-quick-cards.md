# T8：投稿前体检专用入口接线 + 首屏任务模板快捷卡片（V2 4-1 + T5/T6 收尾）

- 日期：2026-12-18
- 范围：前端独占文件。将 `pre_submission_check` 接入专用提交链路（`POST /api/precheck/run`，不经通用 LLM 任务 dispatcher）；同步 `workspaceStore.ts` 与 `IdeaExecuteModal.tsx` 的标准工作流；在空白新会话页（`ChatView`）与任务页（`TasksView`）顶部新增按工作区体系切换的 3 张快捷卡片（归口任务模板表单，不新增路由/平行模式）。
- 约束：未改动任何后端文件、`docs/` 既有文件、`SourcesView.tsx`、`CitationWorkbench.tsx`、`TaskFilesPanel.tsx`、`TaskQualityAuditPanel.tsx`、`QuickZhPaperWizard.tsx`（未触碰）、`types.ts`（未触碰）。未编造任何测试结果。

## 一、改动文件

| 文件 | 类型 | 改动摘要 |
|---|---|---|
| `frontend/src/components/tasks/PreSubmissionCheckPanel.tsx` | 新建 | 投稿前体检专用表单：上传 `.docx`（或填工作区路径）、可选 `.bib` 与数据文件（`.json/.csv/.tsv`，上传或路径）、期望章节、导出问题清单版 docx、高级门禁阈值；提交调用 `POST /api/precheck/run`（有上传文件走 multipart，否则 JSON）；展示 `PreSubmissionReportPanel` 报告并支持 `api.download` 下载问题清单版 `.docx` |
| `frontend/src/components/tasks/QuickTemplateCards.tsx` | 新建 | 首屏快捷卡片定义与组件：`sci_en` = 生成科研初稿（paper）/ 投稿前体检（pre_submission_check）/ 审稿返修（rebuttal）；`cn_eng` = 职称论文快写（quick_zh_paper）/ 工程稿件体检（pre_submission_check）/ 数据分析与制图（data_analysis）；未设定画像（null）默认展示 `sci_en` 组；每张卡片携带预填默认标题/目标与附件引导文案 |
| `frontend/src/components/tasks/TaskLaunchSection.tsx` | 修改 | `TaskComposerModal` 在 `multiAgent && workflowId === "pre_submission_check"` 时：隐藏通用「研究主题」输入、通用附件区、权限模式与费用上限，改为渲染 `PreSubmissionCheckPanel`，并隐藏通用「开始执行」按钮（避免误走通用 dispatcher）；模板下拉框的 `pre_submission_check` 仍始终可见（画像列表已含该 ID，保留兜底追加）；移除已不可达的 precheck 通用附件分支 |
| `frontend/src/views/TasksView.tsx` | 修改 | 主内容区顶部渲染 `QuickTemplateCards`；点击卡片设置 `multiAgent=true`、`workflowId`、打开新建任务弹窗并按需预填默认目标（投稿前体检不预填 query）；支持 `?compose=<workflowId>` 自动打开对应任务模板表单并清理查询参数（供 ChatView 体检卡片跳转） |
| `frontend/src/views/ChatView.tsx` | 修改 | 空白新会话页在 `WorkspaceProfileEmptyHint` 下方渲染 `QuickTemplateCards`（按当前工作区画像）；点击非体检卡片打开 `IdeaExecuteModal` 并传入 `preset`（预选模板 + 默认标题/目标）；点击投稿前体检卡片导航至 `/runs?compose=pre_submission_check` 打开专用体检表单 |
| `frontend/src/components/chat/IdeaExecuteModal.tsx` | 修改 | `WORKFLOW_TEMPLATES` 新增 `pre_submission_check`（「投稿前体检」）并保留 `single`；模板类型扩展为 `IdeaWorkflowId \| "pre_submission_check"`（不改 `types.ts`）；新增 `preset` prop 支持快捷卡片预填且不被 `/brief` 覆盖；选中 `pre_submission_check` 时展示专用入口提示、禁用通用「转为任务」并阻止 `onLaunch`，提供「打开投稿前体检表单」跳转 |
| `frontend/src/stores/workspaceStore.ts` | 修改 | `SCI_EN_WORKFLOW_IDS` / `CN_ENG_WORKFLOW_IDS` / `ALL_STANDARD_WORKFLOW_IDS` 末尾加入 `pre_submission_check`，与后端 `profiles.py` 的 `allowed_workflows` 顺序一致 |
| `frontend/src/components/tasks/__tests__/precheckEntryAndQuickCards.dom.test.tsx` | 新建 | 9 个用例：multipart 提交与报告/下载、JSON 路径提交、本地校验与接口错误、快捷卡片按画像切换、TasksView 点击卡片与 `?compose` 深链、ChatView 卡片与跳转、IdeaExecuteModal 同步与防误走通用执行器 |
| `frontend/src/components/tasks/__tests__/taskTemplateSelect.dom.test.tsx` | 修改 | 对话转任务弹窗模板预期改为全部标准工作流（含 `pre_submission_check`） |
| `frontend/src/components/tasks/__tests__/workspaceProfileIsolation.dom.test.tsx` | 修改 | `IdeaExecuteModal` 在 `sci_en` / `cn_eng` 下的模板顺序断言加入 `pre_submission_check` |
| `frontend/src/stores/__tests__/workspaceStore.test.ts` | 修改 | 断言三个工作流 ID 列表与 `isWorkflowAllowedForProfile` 均包含/允许 `pre_submission_check` |
| `docs/changes-2026-12-18/08-precheck-entry-and-quick-cards.md` | 新建 | 本报告 |

## 二、关键改动说明

### 1. 投稿前体检专用入口（不走通用 dispatcher）

- 入口归口在既有「新建任务」弹窗的任务模板下拉框：选择「投稿前体检」后不再显示通用的研究主题/附件/权限/费用/「开始执行」，而是渲染 `PreSubmissionCheckPanel`（标题「投稿前体检专用入口」）。
- 提交契约与 `routes_precheck.py` 对齐：
  - 选择 `.docx` 文件时走 `multipart/form-data`（字段 `file`、可选 `bib`/`data`、`expected_sections`、`export_annotated`、阈值），使用 `api.upload(..., 300_000)`；
  - 未选文件时走 JSON（`docx_path`、可选 `bib_path`/`data_path`、`expected_sections` 数组、`export_annotated`、阈值），使用 `api.post(..., 300_000)`；
  - 上传模式下若只填了 `.bib`/数据的工作区路径会本地报错提示改用文件上传（后端 multipart 分支不接收路径字段）。
- 成功后展示 `PreSubmissionReportPanel`（沿用 T5 严格口径：豁免标注「未独立核验」）与输出目录，并在 `files.annotated_docx` 存在时提供「下载问题清单版 .docx」（`api.download('/api/precheck/runs/{run_id}/annotated.docx', '问题清单版.docx')`）。
- `ChatView` 的快捷卡片与 `IdeaExecuteModal` 中选中该模板均不调用通用 `startTask`/`onLaunch`，而是跳转 `/runs?compose=pre_submission_check` 打开同一专用表单。

### 2. workspaceStore / IdeaExecuteModal 同步

- 前端三组工作流 ID 与后端 `profiles.py` 对齐：`sci_en` 追加 `pre_submission_check`，`cn_eng` 追加 `pre_submission_check`，全量标准工作流追加 `pre_submission_check`。
- `TaskLaunchSection` 下拉框原有「始终追加 `pre_submission_check`」逻辑仍保留为兜底，但排序已与后端画像顺序完全一致。
- `IdeaExecuteModal` 的模板列表按 `getAllowedWorkflowIdsForProfile(profile)` + `single` 生成，未设画像时展示 `paper, quick_zh_paper, research_sprint, data_analysis, rebuttal, pre_submission_check, single`；不新增平行模式，仍只保留「对话（转任务）/ 任务」两个心智。

### 3. 首屏快捷卡片（V2 4-1）

- 新建 `QuickTemplateCards`（`data-testid="quick-template-cards"`，卡片 `data-testid="quick-card-<workflowId>"`），由 `getQuickTemplateCards(profile)` 决定 3 张卡片；未设画像时默认 `sci_en` 组。
- `TasksView`：卡片位于主内容区顶部（`TaskFilesPanel` 上方）；点击只打开既有 `TaskComposerModal` 并预选模板/默认目标（`pre_submission_check` 直接显示专用表单），不新增路由。
- `ChatView`：卡片位于空白新会话页 `WorkspaceProfileEmptyHint` 下方；点击非体检卡片打开既有 `IdeaExecuteModal` 并预填标题/目标与模板；点击体检卡片通过 `navigate("/runs?compose=pre_submission_check")` 归口任务页专用表单（`TasksView` 消费后移除查询参数）。
- 未改动 `QuickZhPaperWizard.tsx`（`quick_zh_paper` 卡片打开既有工程师向导）。

## 三、验证命令与结果

环境说明：本会话 shell 为隔离 Linux 沙箱（Node v22.24.0），使用仓库内已有 `frontend/node_modules` 运行；**Windows 本机未复跑 `tsc` / `vitest` / `npm run test` / `npm run build`**（Windows PowerShell 5.1 下请用 `.\.venv\Scripts\...` 与 `cd frontend; npm run test` 复跑）。

| 检查 | 命令（在 `frontend/` 下） | 结果 |
|---|---|---|
| 类型检查 | `node node_modules/typescript/bin/tsc --noEmit` | exit 0 |
| 新增用例 + 同步更新的用例 | `node node_modules/vitest/vitest.mjs run src/components/tasks/__tests__/precheckEntryAndQuickCards.dom.test.tsx src/components/tasks/__tests__/taskTemplateSelect.dom.test.tsx src/components/tasks/__tests__/workspaceProfileIsolation.dom.test.tsx src/stores/__tests__/workspaceStore.test.ts` | 4 files / 30 passed（首轮 1 个断言用了未关联 label 的 `getByLabelText`，修正为 `getByPlaceholderText` 后重跑新增文件 1 file / 9 passed） |
| 新增用例单独复跑 | `node node_modules/vitest/vitest.mjs run src/components/tasks/__tests__/precheckEntryAndQuickCards.dom.test.tsx` | 1 file / 9 passed |
| 相关回归批 1 | `node node_modules/vitest/vitest.mjs run src/components/chat/__tests__/ideaExecution.dom.test.tsx src/views/__tests__/audit2Fixes.dom.test.tsx src/views/__tests__/phase5UiConvergence.dom.test.tsx src/views/__tests__/phase6AcademicFeatures.dom.test.tsx src/views/__tests__/wave4QuickZhPaper.dom.test.tsx src/components/tasks/__tests__/quickZhPaperWizard.dom.test.tsx` | 6 files / 37 passed |
| 相关回归批 2 | `node node_modules/vitest/vitest.mjs run src/views/__tests__/phase3CoreViews.dom.test.tsx src/views/__tests__/audit3FrontendFixes.dom.test.tsx src/views/__tests__/tasksWorkflowsAndPlan.dom.test.tsx src/views/__tests__/phase4TasksAndPreview.dom.test.tsx src/components/tasks/__tests__/preSubmissionReport.dom.test.tsx` | 5 files / 29 passed |

新增测试覆盖：
1. 上传 `.docx` 经 multipart 调用 `/api/precheck/run`（`file`、`export_annotated`、超时 300s），不触发通用 `onLaunch`；渲染报告状态徽标与豁免提示；点击下载调用 `/api/precheck/runs/{run_id}/annotated.docx`；
2. 工作区路径 JSON 提交（`docx_path`/`bib_path`/`data_path`/`expected_sections`/`export_annotated`）；
3. 缺少稿件本地报错且不提交；接口失败展示错误且不渲染报告；
4. `getQuickTemplateCards` 三画像映射与点击回调；
5. `TasksView` 点击 `quick_zh_paper` 卡片打开向导并预填目标，点击 `pre_submission_check` 卡片打开专用表单且无「开始执行」；
6. `TasksView` 的 `?compose=pre_submission_check` 深链直接打开专用表单；
7. `ChatView` 空白页按画像展示 3 张卡片、点击 `rebuttal` 打开预填的 `IdeaExecuteModal`、点击体检卡片跳转 `/runs?compose=pre_submission_check`；
8. `ChatView` 在 `cn_eng` 画像展示中文工程卡片并可打开 `quick_zh_paper` 预选模板；
9. `IdeaExecuteModal` 模板下拉含 `pre_submission_check`，选中后显示专用入口提示并禁用通用「转为任务」。

## 四、未验证项

- **Windows 本机未复跑**：`tsc --noEmit`、`vitest`、`npm run test`、`npm run build` 未在 Windows PowerShell 5.1 下执行。
- 未运行全量前端 vitest 与 `npm run coverage`（仅运行上述 12 个相关测试文件）。
- 未执行 `npm run build`，`research_assistant/web/static/` 静态产物未重建。
- 未做真实浏览器 / 桌面端视觉走查：快捷卡片与专用体检表单在窄屏弹窗内的滚动布局仅经 jsdom 与样式推断。
- 未与真实后端联调 `POST /api/precheck/run`（前端测试 mock 了 `api.upload` / `api.post` / `api.download`）；未验证大文件（100MB 稿件 / 20MB 附件）上传时的浏览器超时表现。
- 未验证 `IdeaExecuteModal` 通过 `window.location.hash = "#/runs?compose=pre_submission_check"` 按钮在 HashRouter 真实浏览器中的跳转（ChatView 快捷卡片路径使用 `useNavigate` 已测试）。

## 五、需要文档同步的点

1. **快捷卡片说明**：`docs/USER_GUIDE.md`、`docs/使用指南_精简版.md`、`README.md` 需补充首屏 3 张快捷卡片：`sci_en`（生成科研初稿 / 投稿前体检 / 审稿返修）与 `cn_eng`（职称论文快写 / 工程稿件体检 / 数据分析与制图），说明点击仅打开对应任务模板表单并预填默认配置，未设画像时默认展示 `sci_en` 组。
2. **投稿前体检入口说明**：需说明「投稿前体检」在任务模板下拉框中可见，但使用专用表单（上传/选择 `.docx` 稿件、可选 `.bib` 与数据文件、可勾选生成问题清单版 `.docx`），不经通用任务 dispatcher；对话转任务弹窗中选中该模板会提示并跳转专用表单。
3. **工作流画像口径**：T6 报告第 3 条中「`workspaceStore.ts` 未包含 `pre_submission_check`」已过时——本次已同步 `ALL_STANDARD_WORKFLOW_IDS` / `SCI_EN_WORKFLOW_IDS` / `CN_ENG_WORKFLOW_IDS` 与 `IdeaExecuteModal`；如文档中提及对话转任务仅 5 个模板需改为 6 个（含 `pre_submission_check`）。
4. **CLAUDE.md / PROJECT_STATUS.md**：「5 个工作流 → 6 个」的既有 T5/T6 同步项仍需更新；本次未改 `docs/` 既有文件。
5. **静态资源**：发布前需在 `frontend/` 执行 `npm run build` 重建 `research_assistant/web/static/`。

## 六、回滚方式

工作区中其他线程已改动多个前端文件，**请勿整仓或整文件 `git checkout`**；按下列方式仅回滚本次改动（PowerShell 5.1）：

```powershell
Set-Location "D:\vscode files\research-assistant-v3"
Remove-Item frontend\src\components\tasks\PreSubmissionCheckPanel.tsx
Remove-Item frontend\src\components\tasks\QuickTemplateCards.tsx
Remove-Item frontend\src\components\tasks\__tests__\precheckEntryAndQuickCards.dom.test.tsx
Remove-Item docs\changes-2026-12-18\08-precheck-entry-and-quick-cards.md
# 手工撤销以下文件中的 T8 hunk（保留 T6 的 QuickZhPaperWizard 与 pre_submission_check 模板下拉改动）：
# - frontend\src\components\tasks\TaskLaunchSection.tsx（PreSubmissionCheckPanel 导入、precheckActive 分支、恢复通用附件区中 precheck 文案）
# - frontend\src\views\TasksView.tsx（QuickTemplateCards 导入/渲染、handleQuickCardPick、compose 参数 effect、setSearchParams）
# - frontend\src\views\ChatView.tsx（QuickTemplateCards 导入/渲染、quickPreset 状态、handleQuickCardPick、preset prop）
# - frontend\src\components\chat\IdeaExecuteModal.tsx（pre_submission_check 模板项、preset prop、专用入口提示与禁用逻辑）
# - frontend\src\stores\workspaceStore.ts（三组工作流 ID 中的 "pre_submission_check"）
# - frontend\src\components\tasks\__tests__\taskTemplateSelect.dom.test.tsx（IDEA_MODAL_WORKFLOWS 过滤恢复）
# - frontend\src\components\tasks\__tests__\workspaceProfileIsolation.dom.test.tsx（IdeaExecuteModal 两处预期数组去掉 "pre_submission_check"）
# - frontend\src\stores\__tests__\workspaceStore.test.ts（新增的 pre_submission_check 断言）
```
