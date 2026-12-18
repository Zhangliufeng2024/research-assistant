# T6：任务模板下拉框接入 pre_submission_check + quick_zh_paper 工程师向导表单（2026-12-18）

范围：前端任务入口（V2 阶段 3-2 + 2-2 前端部分）。在任务模板下拉框加入 `pre_submission_check`（投稿前体检），并为 `quick_zh_paper` 增加结构化工程师向导表单（工程信息、核心工艺、检测数据拖拽上传、资料库规范勾选/手动填写、目标字数与版式），提交时生成结构化任务描述并通过既有 `data_files` 链路透传附件。未改动任何后端文件、文档、`SourcesView.tsx`、`ChatView.tsx`、`CitationWorkbench.tsx`、`TaskFilesPanel.tsx`、`TaskQualityAuditPanel.tsx`、`IdeaExecuteModal.tsx`、`workspaceStore.ts`。

## 改动文件

| 文件 | 改动类型 |
|---|---|
| `frontend/src/components/tasks/TaskLaunchSection.tsx` | `STANDARD_WORKFLOW_IDS` 加入 `pre_submission_check`；`TASK_MODE_META` 增加「投稿前体检」标签与提示；画像过滤后在 `sci_en` / `cn_eng` / `null` 下均追加该模板；`pre_submission_check` 开放附件区与路径提示；`quick_zh_paper` 模板下挂载工程师向导 |
| `frontend/src/components/tasks/QuickZhPaperWizard.tsx` | 新增：工程师向导表单组件 + `buildQuickZhPaperBrief` / `isStandardSourceName` 纯函数 |
| `frontend/src/components/tasks/__tests__/taskTemplateSelect.dom.test.tsx` | 模板列表改为从 `STANDARD_WORKFLOW_IDS` 派生（不写死数量）；断言 `pre_submission_check` 选项与提示；对话转任务弹窗预期保持 5 个既有模板 |
| `frontend/src/components/tasks/__tests__/workspaceProfileIsolation.dom.test.tsx` | 更新 `sci_en` / `cn_eng` / `null` 下模板顺序断言，包含 `pre_submission_check` |
| `frontend/src/components/tasks/__tests__/quickZhPaperWizard.dom.test.tsx` | 新增：向导纯函数、规范勾选、拖拽/选择数据上传、提交生成结构化描述、资料库失败降级、自由输入兼容、TasksView 全链路 6 个用例 |
| `docs/changes-2026-12-18/06-task-templates-and-wizard.md` | 本报告 |

说明：`TasksView.tsx` 与 `useTaskWorkspace.ts` 未作修改——`TasksView` 的工作流回退逻辑直接复用 `STANDARD_WORKFLOW_IDS`，加入新 ID 后自动覆盖；`workspaceStore.isWorkflowAllowedForProfile` 对不在其 `ALL_STANDARD_WORKFLOW_IDS` 中的 ID 按自定义工作流放行，因此体系切换时不会误重置 `pre_submission_check`。

## 关键改动

### 1. 任务模板下拉框加入 pre_submission_check

- `STANDARD_WORKFLOW_IDS` 现为 `paper`、`quick_zh_paper`、`research_sprint`、`data_analysis`、`rebuttal`、`pre_submission_check`（顺序与后端标准工作流一致）。
- `TASK_MODE_META.pre_submission_check = { label: "投稿前体检", hint: "对已有 Word 稿件做引文/结构/数值体检" }`。
- 模板列表构建逻辑：先按 `getAllowedWorkflowIdsForProfile(profile)` 顺序列出画像允许的标准工作流，再追加不在画像列表中的标准模板（即 `pre_submission_check`），因此 `sci_en`、`cn_eng`、`null` 均可见；仍保留后端额外工作流与「单代理快跑」。
- `pre_submission_check` 纳入 `showAttachments`，附件区标题为「待体检 Word 稿件（可选）」，路径占位提示「工作区路径，如 manuscript.docx」。
- 未修改 `workspaceStore.ts`（不在本线程独占文件范围），其 `ALL_STANDARD_WORKFLOW_IDS` / `SCI_EN_WORKFLOW_IDS` / `CN_ENG_WORKFLOW_IDS` 尚未包含 `pre_submission_check`；前端下拉框可见性已在 `TaskLaunchSection.tsx` 内本地补齐。

### 2. quick_zh_paper 工程师向导表单（`QuickZhPaperWizard.tsx`）

- 仅在 `multiAgent && workflowId === "quick_zh_paper"` 时渲染在新建任务弹窗内，保留原「研究主题 / 执行目标」自由输入框与原有附件区，不破坏自由输入启动方式。
- 表单字段：
  - 工程名称（input）；
  - 项目概况（textarea）；
  - 核心工艺 / 技术要点（textarea）；
  - 监测 / 检测数据：拖拽区（`role="region"` aria-label「检测数据拖拽区」）+ 文件选择器，仅接受 `.xlsx/.csv/.tsv`，调用 `onUploadDataFiles` 走现有 `/api/sources/upload` → `dataFiles` 状态 → `data_files` 透传；已有附件以标签展示并支持移除；
  - 现行国标 / 行标规范：组件挂载时 `api.get("/api/sources")` 拉取资料库列表，按 `isStandardSourceName`（GB/GB\/T/JGJ/JTG/CJJ/CECS/DB/JT\/T/SH\/T/HG\/T/DL\/T/NB\/T/TB/SL/规范/标准/规程/code）过滤为复选框；请求失败或无可选条目时显示降级提示并始终提供「手动填写规范名称」输入与「添加规范」按钮；
  - 目标字数（默认 `5000`）；
  - 版式（select，默认「中文 A4 + GB/T 7714-2015」，另提供作者-年份制选项）。
- 点击「生成结构化任务描述」时调用 `buildQuickZhPaperBrief` 生成如下结构化文本并写入任务主题（`onQueryChange`），随后由用户点击「开始执行」沿用原有 `start({ query, workflowId, dataFiles, ... })` 链路启动：
  ```text
  【quick_zh_paper 工程师向导任务】
  工程名称：…
  项目概况：…
  核心工艺/技术要点：…
  监测/检测数据文件：…
  参考现行规范：…
  目标字数：约 N 字
  版式要求：中文 A4 + GB/T 7714-2015
  ```
- 附件仍由 `TasksView` 的 `dataFiles` 状态统一管理，`launch()` 已将其作为 `data_files` 发送，无需改动后端或 `taskStore`。

## 验证命令与结果

环境说明：当前沙箱为 Linux，仓库内 `.venv` 为 Windows 安装；前端 `node_modules` 已含 Linux rollup 二进制，可直接运行。**Windows 本机未复跑 `tsc` / `vitest`。**

| 检查 | 命令 | 结果 |
|---|---|---|
| 类型检查 | `cd frontend; node node_modules/typescript/bin/tsc --noEmit` | 通过，exit 0 |
| 针对性用例（11 文件） | `./node_modules/.bin/vitest run`（quickZhPaperWizard、taskTemplateSelect、workspaceProfileIsolation、taskRefinement、analysisDagAndAttachments、wave4QuickZhPaper、phase5UiConvergence、phase6AcademicFeatures、audit2Fixes、tasksWorkflowsAndPlan、phase4TasksAndPreview） | 11 文件 / 58 用例全部通过（沙箱环境慢，单次运行耗时约 485s） |
| 全量前端测试 | `./node_modules/.bin/vitest run` | 受沙箱性能限制，全量运行超过 580s 被外部 timeout 中断，未取得完整汇总；其中 `libraryAndSettings.dom.test.tsx` 的「App 路由支持 /runs、/library、/sources 与保留深链 /artifacts」因 5s 测试超时失败（在未包含本次改动的基线副本中同样失败，判定为沙箱性能导致的既有超时，非本次改动引入），其余 10 个用例单文件运行通过（另一次单文件运行有 2 个 SettingsView 用例受负载影响超时，单独重跑通过） |

新增 `quickZhPaperWizard.dom.test.tsx` 共 6 个用例：

1. 纯函数：规范名称识别与结构化任务描述生成；
2. 显示默认版式，勾选资料库中已入库规范并忽略非规范条目；
3. 填写表单、拖入/选择检测数据并提交后生成结构化任务描述（含字段、规范、附件、字数、版式）；
4. 资料库请求失败时降级为手动填写规范并写入描述；
5. 保留原有自由输入启动方式（向导非必填，直接「开始执行」可用）；
6. `TasksView` 全链路：选择 `quick_zh_paper` → 填写向导 → 上传 `.csv` → 生成描述 → 开始执行，断言 `start` 收到 `workflowId="quick_zh_paper"`、`dataFiles=["uploads/应变监测.csv"]` 与结构化 `query`。

## 未验证项

- **Windows 本机未复跑** `tsc` / `vitest` / `npm run test`：以上结果来自 Linux 沙箱，未在 Windows PowerShell 5.1 下实际执行。
- 未执行 `npm run build` / 未重新生成 `research_assistant/web/static/`（静态资源需由发布流程统一重建）。
- 未做真实浏览器 / 桌面端视觉走查：向导表单在弹窗内的滚动与窄屏布局仅经 jsdom 与静态样式判断。
- 未做真实 LLM 端到端启动验证：向导生成的结构化文本与 `data_files` 透传经前端测试验证，后端 `quick_zh_paper` 对结构化描述的解析效果未在真实任务中运行。
- `libraryAndSettings.dom.test.tsx` 的 App 路由用例在沙箱中 5s 超时（基线副本同样复现），未在 Windows 本机复跑确认。
- 后端 `research_assistant/workflows/registry.py` 当前树中尚未包含 `pre_submission_check`（应由其它线程/阶段提供）；前端仅按约定在模板下拉框中展示并传递 `workflow_id="pre_submission_check"`，未验证后端调度。

## 需要后续文档/文案同步的变更点

1. **「5 个工作流」→「6 个工作流」**：`docs/USER_GUIDE.md`、`docs/使用指南_精简版.md`、`PROJECT_STATUS.md`、`README.md` 以及 `docs/changes-2026-12-17/07-entry-consolidation.md` 中关于「5 个标准工作流」的描述需更新为 6 个（新增 `pre_submission_check`「投稿前体检」）。
2. **任务模板说明**：用户指南需补充「投稿前体检」模板用途（对已有 Word 稿件做引文/结构/数值体检）及 `quick_zh_paper` 工程师向导表单的使用方式（结构化填写 + 检测数据拖拽 + 规范勾选/手填 + 目标字数与版式）。
3. **代码注释/模板同步（不在本线程范围）**：`frontend/src/components/chat/IdeaExecuteModal.tsx` 的 `WORKFLOW_TEMPLATES` 仍为 5 个工作流 + 单代理，未包含 `pre_submission_check`；`frontend/src/stores/workspaceStore.ts` 的 `ALL_STANDARD_WORKFLOW_IDS`、`SCI_EN_WORKFLOW_IDS`、`CN_ENG_WORKFLOW_IDS` 也未包含该 ID，如需对话转任务弹窗与画像判断统一支持，应另行同步（并更新对应 `workspaceStore.test.ts`、`workspaceProfileIsolation.dom.test.tsx` 中 IdeaExecuteModal 断言）。
4. **CLAUDE.md**：第 1 节「6 built-in roles」不变，但关于 declarative workflows（`paper`、`quick_zh_paper` 等）的数量/清单如提及 5 个工作流需同步为 6 个。

## 回滚方式

```powershell
Set-Location "D:\vscode files\research-assistant-v3"
git checkout HEAD -- `
  frontend/src/components/tasks/TaskLaunchSection.tsx `
  frontend/src/components/tasks/__tests__/taskTemplateSelect.dom.test.tsx `
  frontend/src/components/tasks/__tests__/workspaceProfileIsolation.dom.test.tsx
Remove-Item frontend/src/components/tasks/QuickZhPaperWizard.tsx
Remove-Item frontend/src/components/tasks/__tests__/quickZhPaperWizard.dom.test.tsx
Remove-Item docs/changes-2026-12-18/06-task-templates-and-wizard.md
```

注意：工作区中其他线程对 `TasksView.tsx`、`useTaskWorkspace.ts`、`SourcesView.tsx`、`ChatView.tsx`、`CitationWorkbench.tsx`、`TaskFilesPanel.tsx`、`TaskQualityAuditPanel.tsx`、后端文件与文档的改动不属于本次回滚范围，不要整仓 `git checkout`。
