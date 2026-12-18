# T2：analysis 阶段入任务 DAG + paper 弹窗附件挂接修复（2026-12-18）

范围：修复 paper 流水线实证分析（`analysis`）阶段未进入任务 DAG、步骤状态被 `known_steps` 丢弃的问题；在任务详情页关联展示 analysis 阶段的 Python 脚本快照、输入数据哈希与核心统计指标；修复 paper 任务弹窗不能挂附件，使 `.csv/.xlsx/.docx/.pdf` 等附件经 `data_files` 透传到任务目录并触发实证分析。未改动 `web/routes_rebuttal.py`、`docgen/*`、`frontend/src/components/research/*`、`LibraryView.tsx`、`SourcesView.tsx` 等其它线程独占文件。

## 改动文件

| 文件 | 改动类型 |
|---|---|
| `research_assistant/workflows/registry.py` | `_paper_steps()` 新增 `analysis` 节点（`data_analyst`，依赖 `plan`）；`figures` 增加对 `analysis` 的依赖；paper 描述同步 |
| `research_assistant/runtime/task_hub.py` | `_PIPELINE_STEP_ORDER`、`_DOWNSTREAM_STEPS`、`_STAGE_TO_RESET_STEPS` 纳入 `analysis`；`_step_for_frame` 支持 `stage="analysis"`；`_advance_steps` 补齐 analysis/research/figures 的并行关闭边界 |
| `research_assistant/pipeline/artifacts.py` | `PIPELINE_STAGE_ORDER` 在 `plan` 后加入 `analysis`；`_STAGE_ALIASES` 支持 `analysis`；`_remove_stage_files` 清理 analysis 产物（`sources/metrics.json`、`analysis_summary.md`、`analysis_snapshot.json`） |
| `research_assistant/pipeline/runner.py` | analysis 阶段向 `_run_stage_agent` 注入 `artifact_store` / `analysis_project_id`，使 `run_python` 代码快照留存到任务 `scripts/`；`_run_stage_agent` / `_tools_for` 贯通参数 |
| `research_assistant/pipeline/stages.py` | `_tools_for` 透传 analysis 捕获参数；`_discover_data_files` 优先扫描任务 `output_dir/data`（修复 paper 附件复制进任务目录后 analysis 发现不到的问题）；新增分析快照生成（脚本快照、输入文件 SHA-256、核心指标）；analysis 产物改为 `stage="analysis"`，并显式发出 `step_id="analysis"` 的 running/done/failed/skipped 进度帧 |
| `frontend/src/components/tasks/TaskLaunchSection.tsx` | paper 模板不再仅在 `sci_en` 画像下显示附件区；上传 input 增加 `accept` 类型约束；paper 路径输入提示补充 csv/xlsx/docx/pdf 示例 |
| `frontend/src/components/tasks/TaskFilesPanel.tsx` | 在论文任务详情中挂载 `TaskAnalysisPanel`（位于质量门控面板之前） |
| `frontend/src/components/tasks/TaskAnalysisPanel.tsx` | 新增：读取 `sources/analysis_snapshot.json`，展示输入数据 SHA-256、核心统计指标、可展开 Python 脚本快照及 `stage_analysis` 事件耗时/tokens；404/缺失时静默降级 |
| `tests/test_analysis_dag_and_attachments.py` | 新增：DAG/制品阶段/分析快照/附件发现/附件落任务目录/paper 调度透传 9 个用例 |
| `tests/test_task_hub_persist_frame.py` | 更新：PAPER_WORKFLOW 步骤状态断言纳入 `analysis` |
| `frontend/src/components/tasks/__tests__/workspaceProfileIsolation.dom.test.tsx` | 更新：未设定画像时 paper 模板也显示附件区与类型约束 |
| `frontend/src/components/tasks/__tests__/analysisDagAndAttachments.dom.test.tsx` | 新增：paper 附件 UI 与任务详情分析快照展示/降级 3 个用例 |
| `docs/changes-2026-12-18/02-analysis-dag-and-attachments.md` | 本报告 |

## 关键改动

### 1. analysis 阶段入 DAG

- `_paper_steps()` 现为 `plan → analysis → research/figures → assemble → gates → finalize`（`research` 仍只依赖 `plan`，`figures` 依赖 `plan` 与 `analysis`；流水线执行顺序仍为 analysis 在 research/figures 之前）。
- `task_hub.py` 的步骤顺序/下游映射/阶段重置映射全部包含 `analysis`；`PAPER_WORKFLOW` 由 registry 动态生成，创建任务时 `task_steps` 自动包含 `analysis`，`known_steps` 守卫不再丢弃 `step_id="analysis"` 的帧。
- `artifacts.py` 将 `analysis` 作为独立阶段插入 `plan` 与 `research_figures` 之间：`normalize_pipeline_stage("analysis")` 可用，`invalidate_from_stage("analysis")` 会清理 analysis 与下游产物，`invalidate_from_stage("research_figures", targets=...)` 定向重跑不误删 analysis。
- `stages.py` 的 analysis 进度帧：
  - 有数据：先发 `{"step_id": "analysis"}`，完成后发 `{"step_id": "analysis", "status": "done"}`，失败发 `status="failed"`；
  - 无数据：发 `{"step_id": "analysis", "status": "skipped"}`；
  - 复用已有产物：发 `status="resumed"`。
- `runner.py` 仍把 analysis 的 `usage` 事件映射为 `agent_id="analysis"`，重试提示进度阶段仍映射为 `research`，并补充 analysis 阶段的脚本捕获参数贯通。

### 2. 任务详情页展示分析快照

- `run_analysis_stage` 成功/复用后生成 `sources/analysis_snapshot.json` 并注册为 `analysis_snapshot` 制品（`stage="analysis"`，`inputs_hash` 为各输入文件 `path:sha256` 的聚合摘要，`depends_on` 指向 `analysis_metrics`/`analysis_summary`）。快照内容：
  - `inputs`: 输入数据文件相对路径、字节数、SHA-256；`inputs_hash` 聚合哈希；
  - `scripts`: 分析阶段 `scripts/*.py` 脚本快照（路径、SHA-256、大小、内容，单文件上限 20000 字符、最多 6 个）；
  - `metrics`: 解析后的 `metrics.json`（datasets/metrics/tables）；`summary_excerpt`: `analysis_summary.md` 摘要；
  - `status`: `complete` / `resumed`。
- 前端 `TaskAnalysisPanel` 复用现有 `/api/workspace/file?path=.../sources/analysis_snapshot.json` 接口读取，不新增后端路由；展示输入数据哈希、核心统计指标表、可展开脚本内容，并结合 `runEvents` 中的 `stage_analysis` 事件展示耗时/tokens。旧运行缺少快照文件时静默不渲染，不影响既有面板。

### 3. paper 任务附件挂接

- 前端 `TaskComposerModal` 的 `showAttachments` 对所有画像下的 `paper` 模板开放附件区；上传 input 增加 `accept=".csv,.tsv,.xlsx,.xls,.parquet,.docx,.pdf,.md,.txt,.bib"`；附件路径与上传仍走现有 `dataFiles` → `data_files` 透传链路。
- 后端附件链路：`ws.py`/调度器将 `data_files` 交给 `generate_paper`，`process_data_files` 将 `.csv/.xlsx` 复制到任务目录 `data/`、`.docx` 复制到 `drafts/`、`.pdf` 复制到 `sources/`。本次修复 `stages._discover_data_files` 增加 `output_dir/data` 扫描并优先采用任务目录副本（按文件名去重，避免与工作区 `data/` 重复），因此 `generate_paper` 未向 `run_pipeline` 显式转发 `data_files` 时，paper 任务附件仍会被 analysis 阶段发现并进入快照/指标流程。
- `web/routes.py` 经核查附件透传相关逻辑（`_safe_scheduler_payload` 的 `data_files` 围栏、节点重跑载荷）已满足需要，本次未作改动。

## 验证命令与结果

环境说明：当前沙箱为 Linux，仓库内 `.venv` 为 Windows 安装且 `frontend/node_modules` 为 win32 二进制，无法直接运行。**Windows 本机未复跑**。后端在临时 Linux venv（`/tmp/ra-venv`，`UV_PROJECT_ENVIRONMENT=/tmp/ra-venv uv sync --no-install-project --extra web`）中运行；前端在临时副本 `/tmp/fe-run-t2`（复制 `frontend/src` 与配置文件后 `npm ci`）中运行。未修改仓库 `.venv` 与 `frontend/node_modules`。

| 检查 | 命令 | 结果 |
|---|---|---|
| 新增后端用例 | `PYTHONPATH=. /tmp/ra-venv/bin/python -m pytest -p no:cacheprovider -q tests/test_analysis_dag_and_attachments.py` | 9 passed |
| 任务步骤持久化用例 | `... tests/test_analysis_dag_and_attachments.py tests/test_task_hub_persist_frame.py` | 18 passed |
| 流水线/工作流相关用例 | `... tests/test_workflows.py tests/test_p4_pipeline_context.py tests/test_phase0_phase1_runtime.py tests/test_pipeline_source_tools.py tests/test_pipeline.py tests/test_phase0_phase1_engine.py tests/test_w1_pipeline_wf.py` | 86 passed |
| 扩展相关用例 | `... tests/test_analysis_dag_and_attachments.py tests/test_task_hub_persist_frame.py tests/test_p4_pipeline_context.py tests/test_workflows.py tests/test_workspace_profiles.py tests/test_phase6_oa_rebuttal.py tests/test_wave4_quick_zh_paper.py tests/test_web_api.py tests/test_chat_api.py` | 145 passed，1 failed（`tests/test_chat_api.py::test_current_turn_non_image_attachment_injected_into_prompt`，`/api/chat/sessions/{sid}/attachments` 在临时 Linux/FastAPI 环境返回 422；该端点及 chat 模块本次未改动，属环境/既有问题） |
| Ruff（改动文件） | `/tmp/ra-venv/bin/ruff check research_assistant/workflows/registry.py research_assistant/runtime/task_hub.py research_assistant/pipeline/artifacts.py research_assistant/pipeline/runner.py research_assistant/pipeline/stages.py tests/test_analysis_dag_and_attachments.py tests/test_task_hub_persist_frame.py` | All checks passed |
| Ruff（全仓） | `/tmp/ra-venv/bin/ruff check research_assistant tests scripts build.py .claude/skills` | 仅剩 1 个既有无关告警：`tests/test_rebuttal_closure.py:284` UP012（本次未改该文件；本次引入的 `stages.py` UP012 已修复） |
| Mypy（改动文件） | `/tmp/ra-venv/bin/mypy research_assistant/workflows/registry.py research_assistant/runtime/task_hub.py research_assistant/pipeline/artifacts.py research_assistant/pipeline/runner.py research_assistant/pipeline/stages.py` | 仅报既有无关 `research_assistant/tools/frozen_exec.py:218 unused-ignore`，改动文件无类型错误 |
| 前端类型检查 | 临时副本 `./node_modules/.bin/tsc --noEmit` | exit 0 |
| 前端针对性用例 | 临时副本 `vitest run`（analysisDagAndAttachments、workspaceProfileIsolation、taskTemplateSelect、stageControls、taskRefinement、tasksWorkflowsAndPlan、phase4TasksAndPreview、wave4QuickZhPaper） | 8 文件 / 36 用例全部通过 |
| 前端全量用例 | 临时副本 `./node_modules/.bin/vitest run` | 75 文件 / 573 用例全部通过 |

## 未验证项

- **Windows 本机未复跑**：未在 Windows PowerShell 5.1 下实际运行 `.\.venv\Scripts\pytest.exe`、`.\.venv\Scripts\ruff.exe`、`.\.venv\Scripts\mypy.exe`、`npm run test`、`npm run lint`；以上结果均来自 Linux 临时环境。
- 未执行 `npm run build` / 未重新生成 `research_assistant/web/static/`（静态资源需由发布流程统一重建）。
- 未做真实 LLM 端到端 paper 任务启动验证：`analysis` 阶段由 mock agent 写入 `metrics.json`/脚本并验证快照与状态流转，未真实调用 LLM 生成分析脚本与指标。
- 未在真实浏览器/桌面端做视觉走查：`TaskAnalysisPanel` 布局与折叠交互仅经 jsdom 测试验证。
- 扩展相关用例中 `test_chat_api.py::test_current_turn_non_image_attachment_injected_into_prompt` 在 Linux 临时环境失败（422），因未改动 chat 附件上传链路，未进一步定位，需在 Windows 本机复跑确认是否为环境差异。

## 回滚方式

```powershell
Set-Location "D:\vscode files\research-assistant-v3"
git checkout HEAD -- `
  research_assistant/workflows/registry.py `
  research_assistant/runtime/task_hub.py `
  research_assistant/pipeline/artifacts.py `
  research_assistant/pipeline/runner.py `
  research_assistant/pipeline/stages.py `
  frontend/src/components/tasks/TaskLaunchSection.tsx `
  frontend/src/components/tasks/TaskFilesPanel.tsx `
  tests/test_task_hub_persist_frame.py `
  frontend/src/components/tasks/__tests__/workspaceProfileIsolation.dom.test.tsx
Remove-Item frontend/src/components/tasks/TaskAnalysisPanel.tsx
Remove-Item frontend/src/components/tasks/__tests__/analysisDagAndAttachments.dom.test.tsx
Remove-Item tests/test_analysis_dag_and_attachments.py
Remove-Item docs/changes-2026-12-18/02-analysis-dag-and-attachments.md
```

注意：工作区中其它线程对 `TasksView.tsx`、`useTaskWorkspace.ts`、`web/routes.py` 以及 `.claude/`、skills、文档等文件的改动不属于本次回滚范围，不要整仓 `git checkout`。
