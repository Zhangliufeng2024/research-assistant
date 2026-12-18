# W7 写作入口收敛（口径 2）改动报告（2026-12-17）

范围：`docs/evaluation-2026-12-17/03-positioning.md` 定位收敛建议第 5 条与 `02-frontend-quality.md` P2-4（兼容路由冗余），对应 `evaluation/项目评估报告.md` §2.4 第 2 条「收敛写作入口：对外只保留“对话”与“任务”两个心智模型，其余收进任务模板下拉」。本工作流只改前端入口与路由，不改后端、不改工作流能力、不改文档。

## 改动文件

| 文件 | 改动类型 |
|---|---|
| `frontend/src/components/tasks/TaskLaunchSection.tsx` | 「执行模式」按钮组改为「任务模板」下拉框；始终列出 5 个标准工作流 + 单代理快跑；导出 `STANDARD_WORKFLOW_IDS` |
| `frontend/src/components/chat/IdeaExecuteModal.tsx` | 一键落地弹窗改为「转为任务」；意图分组卡片改为同一「任务模板」下拉框 |
| `frontend/src/views/TasksView.tsx` | 工作流回退逻辑保留标准 5 个工作流（仅非标准工作流消失时回退） |
| `frontend/src/views/ChatView.tsx` | 空会话引导文案由「一键落地」改为「转为任务」生成任务草稿 |
| `frontend/src/components/chat/Composer.tsx` | 同步按钮 aria-label / 可见文案 / title / 注释为「转为任务 / 生成任务草稿」 |
| `frontend/src/components/chat/MessageList.tsx` | 空会话建议文案改为「转为任务」生成任务草稿 |
| `frontend/src/components/layout/FirstRunWizard.tsx` | 引导标题与说明改为「转为任务 / 生成任务草稿」 |
| `frontend/src/lib/types.ts` | 仅更新「对话转任务」分组注释 |
| `frontend/src/components/layout/navModel.ts` | 仅更新注释：写作/执行入口对外保留「对话」「任务」两个概念 |
| `frontend/src/App.tsx` | 收敛兼容重定向：仅保留 `/artifacts` 深链与 `/tasks` 别名，删除其余旧重定向并集中标注 |
| `frontend/src/components/chat/__tests__/ideaExecution.dom.test.tsx` | 更新弹窗名称与主按钮断言 |
| `frontend/src/views/__tests__/audit2Fixes.dom.test.tsx` | 改为模板下拉框选择 + 「转为任务」断言 |
| `frontend/src/views/__tests__/phase5UiConvergence.dom.test.tsx` | 改为断言下拉框包含全部模板并可切换研究冲刺 |
| `frontend/src/views/__tests__/phase6AcademicFeatures.dom.test.tsx` | 改为下拉框选择 rebuttal |
| `frontend/src/views/__tests__/wave4QuickZhPaper.dom.test.tsx` | 改为下拉框选择 quick_zh_paper；任务入口用例改为下拉框断言 |
| `frontend/src/views/__tests__/phase3CoreViews.dom.test.tsx` | Composer 入口按钮断言由「一键落地」改为「转为任务」 |
| `frontend/src/views/__tests__/libraryAndSettings.dom.test.tsx` | 兼容路由用例改为验证 `/runs`、`/library`、`/sources` 与保留深链 `/artifacts` |
| `frontend/src/components/tasks/__tests__/taskTemplateSelect.dom.test.tsx` | 新增：任务模板下拉框覆盖 5 个工作流 / 单代理 / 元数据缺失兜底 / 额外工作流 / 对话转任务 |
| `docs/changes-2026-12-17/07-entry-consolidation.md` | 本报告 |

## 入口梳理（改动前 → 改动后）

改动前的写作/任务发起入口：

1. 对话页 `/`：输入框下方「一键落地」按钮（`Composer.tsx`）与消息上的入口 → `IdeaExecuteModal`，弹窗内用 4 组意图卡片选择工作流（single / research_sprint / data_analysis / paper / quick_zh_paper / rebuttal）。
2. 任务页 `/runs`：「+ 新建任务」→ `TaskComposerModal`，用 6 个「执行模式」按钮（5 工作流 + 单代理快跑）启动；`TaskFilesPanel` 空态按钮同样打开该弹窗。
3. 任务页左栏筛选、运行列表、分析运行 `/analysis`、资料页 `/library` 等为查看/资源入口，不发起写作。

改动后：

- 对外只保留「对话」与「任务」两个心智模型：对话里「转为任务」生成任务草稿，任务入口用「任务模板」下拉框选择工作流。
- 任务入口的模板下拉框始终列出 `paper`、`quick_zh_paper`、`research_sprint`、`data_analysis`、`rebuttal` 五个标准工作流以及 `single`（单代理快跑）；后端只返回部分工作流或元数据尚未加载时也会补齐标准 5 项，并保留后端返回的额外工作流。
- `IdeaExecuteModal` 不再用意图卡片宣传独立模式，改用同一个「任务模板」下拉框，保留推荐模板标记与推荐理由；提交按钮文案为「转为任务」。
- 未删除任何工作流或单代理能力，启动参数与后端调用链未变。

## 关键改动

### 1. 任务模板下拉框（`TaskLaunchSection.tsx` / `TasksView.tsx`）

- `TASK_MODE_META` 保留 5 个工作流与 `single` 的中文标签/提示；新增导出常量 `STANDARD_WORKFLOW_IDS`（顺序与 `workflows/registry.py` 一致）。
- `TaskComposerModal` 移除 `role="group"` 的「执行模式」按钮组，改为 `<select id="task-template-select" aria-label="任务模板">`；`workflows` 为空或只含子集时仍按标准顺序列出 5 个工作流，再追加后端额外工作流与 `single`。
- 选择逻辑保持原语义：选 `single` → `onMultiAgentChange(false)`；选任一工作流 → 若当前非多代理则 `onMultiAgentChange(true)`，并 `onWorkflowIdChange(id)`。
- 弹窗副标题改为「选择任务模板、输入研究主题与可选附件后启动任务。」
- `TasksView` 原有的「工作流列表变化时校正 workflowId」effect 增加标准工作流判断，避免后端只返回子集时把用户从标准工作流改回列表首项。

### 2. 对话转任务（`IdeaExecuteModal.tsx` / `ChatView.tsx`）

- 弹窗 `aria-label` 与主按钮由「一键落地执行 / 立即启动执行」改为「转为任务」；标题改为「把对话转为任务」；副标题改为「确认或微调任务草稿后转为任务，进度与产出将直接回流到当前对话。」
- 删除 `IntentGroup` / `PRIMARY_INTENTS` 意图分组卡片，改为 `WORKFLOW_TEMPLATES` 驱动的「任务模板」下拉框（5 个工作流 + `single`），选项文本带「（推荐）」，下方显示所选模板说明与「已匹配对话推荐模板」提示。
- `/api/chat/sessions/{id}/brief` 的 `workflow_id` 推荐、`userEditedRef` 防覆盖、handoffMode 计划继承、附件继承、后台排队等行为全部保持。
- `ChatView` 空会话引导文案改为「先自由聊聊想法、拖入数据或文献；思路成熟后，点输入框下方「转为任务」生成任务草稿。」
- 同步其余保留旧文案的生产代码（不改变行为）：`Composer.tsx` 按钮 `aria-label="转为任务"`、可见文案「转为任务」、运行中 title「等待当前回复完成后可转为任务」、正常 title「从当前对话或草稿生成任务草稿并转为任务」；`MessageList.tsx` 空会话建议文案与 `FirstRunWizard.tsx` 引导标题/说明统一为「转为任务 / 生成任务草稿」；`lib/types.ts` 分组注释改为「对话转任务（原「一键落地」）」。
- `TaskLaunchSection.tsx` 中 `research_sprint` 提示改为与后端一致的口径：「问题界定 → 证据梳理 → 行动方案」。

### 3. 兼容重定向收敛（`App.tsx` / `navModel.ts`）

保留：

- `/tasks`：任务工作台别名（`ChatExecutionPanel.tsx` 内部链接仍使用）。
- `/artifacts`：唯一保留的兼容重定向（全局搜索 `workspaceSearchModel.ts` 与通知浮层 `NotificationsPopover.tsx` 的产物深链，打开对话检查器「变更与修订」面板并切回 `/`）。
- 资料工作面的标签直链 `/overview`、`/sources`、`/research`、`/rebuttal` 不属于兼容重定向：`LibraryView` 标签、`useHotkeys`、全局搜索均在使用，原样保留。

删除并集中标注：

- `/tasks/board`、`/tasks/history`、`/scheduler`（原重定向到 `/runs`）
- `/papers`（原重定向到 `/library`）
- `/changes`（原与 `/artifacts` 等价；统一使用 `/artifacts`）
- `/threads/*`（原重定向到 `/runs`）
- `/notifications`（原重定向到 `/`）

未知路径继续由 `path="*"` 回落首页 `/`。`navModel.ts` 仅更新说明注释，未改变 3 工作面导航项（对话 / 任务 / 资料）与激活匹配，避免影响既有导航与壳层测试。

## 测试结果

环境说明：沙箱为 Linux，仓库内 `frontend/node_modules` 为 Windows 安装（原生 rollup/esbuild 二进制不匹配），完整 vitest 在临时副本 `/tmp/fe-run-w7`（复制当前 `frontend/src` 与配置文件，复用已安装的 Linux 依赖）执行；`tsc --noEmit` 在仓库目录与临时副本各跑一次。**Windows 本机未复跑 `tsc` / `vitest`。**

| 检查 | 命令 | 结果 |
|---|---|---|
| 类型检查（仓库目录） | `frontend/node_modules/.bin/tsc --noEmit`（经 `node node_modules/typescript/bin/tsc`） | 通过，exit 0 |
| 类型检查（临时副本 Linux 依赖） | `./node_modules/.bin/tsc --noEmit` | 通过，exit 0 |
| 针对性用例 | `vitest run`（taskTemplateSelect、ideaExecution、audit2Fixes、phase5UiConvergence、phase6AcademicFeatures、wave4QuickZhPaper、libraryAndSettings、taskRefinement、tasksWorkflowsAndPlan、phase3SecondaryViews） | 10 文件 / 58 用例全部通过 |
| 全量前端测试 | 临时副本 `./node_modules/.bin/vitest run` | 68 文件 / 540 用例全部通过（18.15s） |

新增 `taskTemplateSelect.dom.test.tsx` 共 4 个用例：元数据缺失时仍列出 5 个工作流 + 单代理快跑；逐一选择 5 个工作流会启用多代理并更新 workflowId、选择单代理关闭多代理；后端只返回子集时补齐标准模板并保留额外工作流；`IdeaExecuteModal` 下拉框选择 rebuttal 后可「转为任务」提交。

## 未验证项

- **Windows 本机未复跑** `vitest` / `tsc`：沙箱 Linux 平台限制，测试在 Linux 临时副本完成；未在 Windows PowerShell 5.1 下实际运行 `.\.venv\Scripts\pytest.exe` 或 `npm run test`。
- 未执行 `npm run build` / 未重新生成 `research_assistant/web/static/`（本工作流范围外；按 CLAUDE.md 提交前需由发布流程统一重建静态资源）。
- 未启动桌面端 / 真实浏览器做视觉走查：下拉框宽度、窄屏布局与原有按钮组差异仅通过 jsdom 测试与静态样式判断。
- 未改动后端 `workflows/registry.py` 与 API 契约，未做真实 LLM 端到端启动验证。

## 需要后续文档/文案同步的变更点

本工作流按约定未修改任何文档；以下文案/入口说明需要在后续文档同步工作中更新：

1. **用户指南 / 快速上手**：`docs/USER_GUIDE.md`、`docs/使用指南_精简版.md` 中关于「一键落地」「执行模式按钮组」「新建任务 6 模式」的描述，改为「对话中转任务 → 任务模板下拉框选择工作流」。
2. **产品定位/README**：README、`PROJECT_STATUS.md` 中若仍宣传「一键落地」「多种执行模式」，统一为「对话」与「任务」两个概念 + 任务模板（5 个工作流 + 单代理快跑）。
3. **旧文案同步状态**：`Composer.tsx`、`MessageList.tsx`、`FirstRunWizard.tsx`、`lib/types.ts` 的「一键落地」文案已在补充收尾中统一为「转为任务 / 生成任务草稿」；生产代码中仅剩 `IdeaExecuteModal.tsx` 与 `lib/types.ts` 注释里保留「原「一键落地」」的溯源说明。`ChatExecutionPanel.tsx` / `MessageBubbles.tsx` 仍有「落地执行」「按此思路落地」等描述性措辞（非「一键落地」模式宣传），如需进一步统一可另行处理；`frontend/src/lib/commands.ts` 若含旧入口措辞也需后续确认（本工作流未改该文件）。
4. **旧深链下线通知**：`/tasks/board`、`/tasks/history`、`/scheduler`、`/papers`、`/changes`、`/threads/*`、`/notifications` 已不再重定向，文档或外部书签若提及需改为 `/runs`、`/library`、`/artifacts` 等当前路由。
5. **`navModel.ts` 注释外的历史匹配项**：`NAV_ITEMS` / `findGroupLayout` 仍保留 `/scheduler`、`/notifications`、`/papers` 等旧路径匹配串（仅用于高亮兼容与既有壳层测试），文档若描述「兼容旧深链」需注明 App 路由层已不再提供这些重定向。

## 回滚方式

```powershell
Set-Location "D:\vscode files\research-assistant-v3"
git checkout HEAD -- `
  frontend/src/App.tsx `
  frontend/src/components/layout/navModel.ts `
  frontend/src/components/tasks/TaskLaunchSection.tsx `
  frontend/src/components/chat/IdeaExecuteModal.tsx `
  frontend/src/views/ChatView.tsx `
  frontend/src/views/TasksView.tsx `
  frontend/src/components/chat/Composer.tsx `
  frontend/src/components/chat/MessageList.tsx `
  frontend/src/components/layout/FirstRunWizard.tsx `
  frontend/src/lib/types.ts `
  frontend/src/components/chat/__tests__/ideaExecution.dom.test.tsx `
  frontend/src/views/__tests__/audit2Fixes.dom.test.tsx `
  frontend/src/views/__tests__/phase5UiConvergence.dom.test.tsx `
  frontend/src/views/__tests__/phase6AcademicFeatures.dom.test.tsx `
  frontend/src/views/__tests__/wave4QuickZhPaper.dom.test.tsx `
  frontend/src/views/__tests__/phase3CoreViews.dom.test.tsx `
  frontend/src/views/__tests__/libraryAndSettings.dom.test.tsx
Remove-Item frontend/src/components/tasks/__tests__/taskTemplateSelect.dom.test.tsx
Remove-Item docs/changes-2026-12-17/07-entry-consolidation.md
```

注意：工作区中其他工作流（如 `auditFixes.dom.test.tsx`、`CitationWorkbench.tsx`、`usePinnedScroll.ts`、后端门禁文件等）的改动不属于本次回滚范围，不要整仓 `git checkout`；回滚上述测试文件前请确认其他工作流未同时修改它们（本次未触碰 `auditFixes.dom.test.tsx`）。
