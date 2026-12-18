# W14：同一平台双系统（按工作区隔离 `sci_en` vs `cn_eng`）实施与验收报告（2026-12-17）

- 实施模式：高阶规划模型编排分波次计划 + 低阶 `flash` 子代理并行执行（Wave 1：2 线程；Wave 2：4 线程；Wave 3：1 线程 + Windows 本机全量验收）
- 原则：不拆仓库、不改 SQLite schema、未配置旧工作区保持 `null` 兼容态；不执行 `git commit`。

## 一、双系统架构与隔离契约

| 维度 | `sci_en`（国际学术系统 · SCI） | `cn_eng`（中文工程与学术系统 · CN） | `null`（未配置兼容态） |
|---|---|---|---|
| 持久化 | `<workspace>/.ra/workspace_profile.json`（或 `RA_DEFAULT_PROFILE`） | 同左 | 无配置 |
| 可见工作流 | `paper`, `research_sprint`, `data_analysis`, `rebuttal`（隐藏 `quick_zh_paper`） | `quick_zh_paper`, `paper`, `data_analysis`, `rebuttal`, `research_sprint` | 全部 5 个 |
| 技能过滤 | 排除 `research-grants`（保留 12 个） | 全部 13 个 | 全部 13 个 |
| `CitationGate` 豁免上限 | `max_exemption_ratio=0.15`，`max_non_doi_carrier_ratio=0.25` | `max_exemption_ratio=0.75`，`max_non_doi_carrier_ratio=0.25` | 默认 `0.75` / `0.25` |
| 提示词注入 | `<workspace_profile id="sci_en">`（英文 IMRaD / 国际源 + Zotero·OA / 严守 DOI） | `<workspace_profile id="cn_eng">`（中文 A4 + GB/T 7714 / 本地资料库与工程规范 `[S]`） | 不注入 |
| 前端视图隔离 | 隐藏 `quick_zh_paper`、`paper` 开放数据附件；资料页突出 DOI/arXiv/Zotero/OA | 置顶 `quick_zh_paper`；资料页突出中文 PDF/知网题录与工程规范导入 | 兼容全量视图 + 首屏轻量双系统选择卡 |

## 二、分波次改动清单

- **Wave 1（核心契约）**
  - `W1-BE`：`research_assistant/profiles.py`（新建）、`research_assistant/web/workspace.py`（扩展 `GET /api/workspace`、`POST /api/workspace/root`、`PUT /api/workspace/profile`）、`research_assistant/web/routes.py`（`GET /api/workflows` 过滤、`GET /api/status` 增加工作区系统字段）、`tests/test_workspace_profiles.py`（新建）。
  - `W1-FE`：`frontend/src/lib/types.ts`、`frontend/src/stores/workspaceStore.ts`（新建）、`frontend/src/stores/__tests__/workspaceStore.test.ts`（新建，8 用例）。
- **Wave 2（提示词、门禁、打包参数与前端工作面隔离）**
  - `W2-BE-Prompt`：`research_assistant/prompts.py`、`research_assistant/web/chat_protocol.py`、`research_assistant/web/chat_mentions.py`、`tests/test_profile_chat_and_skills.py`（新建）。
  - `W2-BE-Pipe`：`research_assistant/pipeline/runner.py`、`research_assistant/pipeline/gates_runner.py`、`build.py`（新增 `--profile` 预留参数，未改版本/密钥扫描逻辑）、`tests/test_profile_pipeline_gates.py`（新建）。
  - `W2-FE-Shell`：`frontend/src/components/chat/WorkspaceModal.tsx`、`frontend/src/components/layout/NavRail.tsx`、`frontend/src/hooks/useChatBootstrap.ts`、`frontend/src/views/ChatView.tsx`、`frontend/src/components/chat/MessageList.tsx`、`frontend/src/components/settings/settingsShared.tsx`、`frontend/src/components/settings/StatusSettingsPanel.tsx`、`frontend/src/components/chat/__tests__/workspaceProfileShell.dom.test.tsx`（新建）。
  - `W2-FE-Work`：`frontend/src/components/tasks/TaskLaunchSection.tsx`、`frontend/src/views/TasksView.tsx`、`frontend/src/components/chat/IdeaExecuteModal.tsx`、`frontend/src/views/SourcesView.tsx`、`frontend/src/components/tasks/__tests__/workspaceProfileIsolation.dom.test.tsx`（新建）。
- **Wave 3（文档与手册同步）**
  - `W3-Docs`：`README.md`、`PROJECT_STATUS.md`、`docs/USER_GUIDE.md`、`docs/使用指南_精简版.md`、`scripts/build_user_manual_docx.py`、重新生成 `docs/Research_Assistant_使用说明与功能手册_3.10.6.docx`。

## 三、Windows 本机全量验收结果

| 检查项 | 命令 | 结果 |
|---|---|---|
| Ruff Lint | `.\.venv\Scripts\ruff.exe check research_assistant tests scripts build.py .claude/skills` | **通过**（exit 0，`All checks passed!`） |
| Mypy 类型检查 | `.\.venv\Scripts\mypy.exe research_assistant` | **通过**（exit 0，127 个源文件 0 errors） |
| 技能去重严格审计 | `.\.venv\Scripts\python.exe scripts/audit_skills_duplication.py --strict` | **通过**（exit 0，92 文件，0 重复 / 0 断链） |
| 打包前置检查 | `.\.venv\Scripts\python.exe build.py --check-only` | **8 处版本一致 `3.10.6`**；密钥扫描 exit 1，仅命中既有未跟踪目录 `evaluation/`、`docs/evaluation-2026-12-17/` 与 `docs/changes-2026-12-17/13-windows-verify.md` 中的示例串 |
| 后端全量 `pytest` | `.\.venv\Scripts\pytest.exe -p no:cacheprovider -q --timeout=120` | **通过**（exit 0，**3224 passed, 5 skipped, 2 warnings in 165.61s**） |
| 前端类型检查 | `Push-Location frontend; npx tsc -b; Pop-Location` | **通过**（exit 0） |
| 前端全量测试 + 覆盖率 | `Push-Location frontend; npx vitest run --coverage; Pop-Location` | **通过**（exit 0，**72 文件 / 565 用例全通过**，Statements/Lines 86.16%、Branches 79.82%、Functions 69.75%） |
| 前端生产构建 | `Push-Location frontend; npm run build; Pop-Location` | **通过**（exit 0，`vite v6.4.3`，`research_assistant/web/static/` 已同步更新） |
| 手册重生成与治理测试 | `.\.venv\Scripts\python.exe scripts/build_user_manual_docx.py` + `test_skills_docs_governance.py` | **通过**（exit 0，14 passed） |
