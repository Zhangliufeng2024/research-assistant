# W13：Windows 本机全量验证与收尾报告（2026-12-17）

- 角色：Windows 本机验证与收尾
- 范围：在 Windows 本机复跑 W1–W9 与 V1–V3 全部后端、前端、构建与手册门禁；保留本地 `npm ci` + `npm run build` 重新生成的 `research_assistant/web/static/` 产物；未改动任何业务源码或测试断言，仅新增本报告。
- 环境：
  - OS：Windows（PowerShell 5.1）
  - Python：`.venv\Scripts\python.exe`（Python 3.13.4）
  - 工具版本：`ruff 0.17.7`、`mypy 2.4.1 (compiled: yes)`、`pytest 9.2.0`
  - 前端：`Node v24.14.0`、`npm 11.6.1`、`vite 6.4.3`（来自 `frontend/package-lock.json`）、`vitest 3.2.7`

## 一、验证命令与实测结果

| 检查项 | 命令 | 结果 |
|---|---|---|
| Ruff Lint | `.\.venv\Scripts\ruff.exe check research_assistant tests scripts build.py .claude/skills` | **通过**（exit 0，`All checks passed!`） |
| Mypy 类型检查 | `.\.venv\Scripts\mypy.exe research_assistant` | **通过**（exit 0，`Success: no issues found in 126 source files`，仅 `ws.py:402` 既有 `annotation-unchecked` note） |
| 技能去重严格审计 | `.\.venv\Scripts\python.exe scripts/audit_skills_duplication.py --strict` | **通过**（exit 0，92 文件，0 字节级重复组，0 断链引用，0 畸形 `run_script()`） |
| 打包前置检查 | `.\.venv\Scripts\python.exe build.py --check-only` | **8 处版本一致 `3.10.6`**（`[OK] 四处版本一致: 3.10.6`）；密钥扫描 exit 1，**仅命中两个未跟踪目录的示例/历史假密钥**（见下文说明） |
| 针对性回归测试（18 个模块） | `.\.venv\Scripts\pytest.exe -p no:cacheprovider -q --timeout=120 tests/test_settings_key_isolation.py ... tests/test_phase5_modular_routes.py` | **通过**（exit 0，**454 passed, 2 skipped, 2 warnings in 16.61s**；2 个 skipped 为 `test_bash_posix_rlimits.py` 的 POSIX-only 用例） |
| 后端全量 pytest | `.\.venv\Scripts\pytest.exe -p no:cacheprovider -q --timeout=120` | **通过**（exit 0，**3205 passed, 5 skipped, 2 warnings in 156.24s**） |
| 前端依赖安装 | `Push-Location frontend; npm ci; Pop-Location` | **通过**（exit 0，新增 448 个包；`frontend/node_modules/highlight.js/package.json` 已恢复；`frontend/package-lock.json` 未被二次改写） |
| 前端类型检查 | `Push-Location frontend; npx tsc -b; Pop-Location` | **通过**（exit 0） |
| 前端全量测试 + 覆盖率 | `Push-Location frontend; npx vitest run --coverage; Pop-Location` | **通过**（exit 0，**69 文件 / 542 用例全通过**，耗时 11.98s；Statements 85.83%、Branches 79.5%、Functions 69.3%、Lines 85.83%，四项均高于阈值） |
| 前端生产构建 | `Push-Location frontend; npm run build; Pop-Location` | **通过**（exit 0，`vite v6.4.3`，1041 modules，3.44s） |
| 3.10.6 Word 手册复生成 | `.\.venv\Scripts\python.exe scripts/build_user_manual_docx.py` | **通过**（exit 0，生成 `docs/Research_Assistant_使用说明与功能手册_3.10.6.docx`） |
| 手册治理测试 | `.\.venv\Scripts\pytest.exe -p no:cacheprovider -q tests/test_skills_docs_governance.py::test_user_manual_matches_current_version_and_structure tests/test_fix_skills_ops.py::test_base02_ops12_versions_and_manual` | **通过**（exit 0，**2 passed in 0.83s**） |

## 二、重要定位与发现

### 1. 静态产物 `research_assistant/web/static/` 与 CI 对齐修复
- 对比构建前（Linux V2）与构建后（Windows `npm ci && npm run build`）的 98 个静态文件 SHA256 时，发现 12 个 JS/CSS chunk 与 `index.html` 存在差异。
- 根因定位：`frontend/package-lock.json` 锁定的是 `vite@6.4.3`；此前 Linux V2（`11-frontend-finalize.md`）在 `/tmp/fe` 临时副本中误用了 `vite@6.4.6`（1036 modules）构建，导致产物与 `package-lock.json` 锁定版本不一致。
- 本次在 Windows 本机通过 `npm ci` + `npm run build`（`vite@6.4.3`，1041 modules）重新构建后：
  - 未改动依赖的 `react-vendor-CrkVdn26.js` 与 `markdown-DiRpvVRo.js` 哈希与 `git HEAD` 完全一致；
  - `research_assistant/web/static/index.html` 保持纯 LF 行尾（0 CRLF，25 LF）；
  - 已保留本次 `vite@6.4.3` 构建产物，确保与 CI（`ubuntu-latest` 执行 `npm ci && npm run build` 并校验 `git diff --exit-code research_assistant/web/static/`）完全一致。

### 2. `build.py --check-only` 密钥扫描命中说明
- 跟踪源码树与本次修改文件 **0 命中**。
- 仅命中两个**未跟踪**目录中的测试/示例假密钥：
  - `evaluation/`（历史 `evaluation/tmp/pytest_tmp/` 与 `evaluation/parts/01-工程基线实测.md`）
  - `docs/evaluation-2026-12-17/01-backend-quality.md:127`（评估报告中记录复现步骤的示例串 `sk-EXAMPLE-REDACTED`）

## 三、工作区状态与提交前注意事项

- `git status --short` 未发现意外的构建/覆盖率污染文件（`tsconfig.tsbuildinfo`、`coverage/` 等均已被 `.gitignore` 忽略）。
- 所有修改仍处于未提交的工作区状态（未执行 `git commit`）。
- 提交前建议确认：
  1. 是否清理或 `.gitignore` 未跟踪的 `evaluation/` 与 `docs/evaluation-2026-12-17/`，以免本地运行 `build.py --check-only` 或误暂存触发密钥扫描；
  2. 是否将 `docs/changes-2026-12-17/` 报告目录一并纳入提交或保留在本地。

## 四、回滚方式

- 如需撤销本报告，删除 `docs/changes-2026-12-17/13-windows-verify.md` 即可；本次验证除保留由 `npm ci` + `npm run build` 更新的 `research_assistant/web/static/` 与复生成的 `docs/Research_Assistant_使用说明与功能手册_3.10.6.docx` 外，未修改任何源码或测试。
