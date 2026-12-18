# W6：文档一次性对齐（第一批）

- 日期：2026-12-17
- 对应评估：`docs/evaluation-2026-12-17/03-positioning.md`（G7、应精简项）、`01-backend-quality.md`（P2-2）
- 范围：仅修改下列独占文件；未改动任何其他源码

## 改动文件

| 文件 | 改动 |
|---|---|
| `README.md` | 修正 `docx_diff` 已接入 Web 变更页/任务文件面板；`academic_search` 数据源改为实际 8 源（去掉 Parallel Web）；工具数改为 14 核心 + 5 扩展 = 19 且删除不存在的 ledger 工具；移除 LibreOffice/PDF 转换承诺与 `final/manuscript.pdf`，明确 Word-only、无 PDF 实现；Python API 示例去掉 `pdf_final` 回退；审阅中心/Agent roster/skip-takeover/审批收件箱/项目导入等仅后端端点明确标注“后端 API，前端暂无入口”，删除“要求 Agent 修改”等未接线 UI 宣称 |
| `CLAUDE.md` | 版本号 `v3.10.3` → `v3.10.6`；仓库布局技能数 `(10 + _shared)` → `(13 + _shared)`；未改动工程不变量章节规则 |
| `docs/USER_GUIDE.md` | 移除已删除的 `generate-image` 技能提及；归档分支名 `archive/dynamic-workflow-v3.10.4` 两处统一为 `archive/dynamic-workflow-v3.10.2` |
| `docs/使用指南_精简版.md` | 核对后未发现需修改的事实性错误（版本 3.10.6、13 技能、8 Agent 并发与代码一致），保持原样 |
| `docs/quality/skills-duplication-audit.md` | 更新审计日期/版本为 2026-12-17 / v3.10.6；技能数 15 → 13（另含 `_shared/`）；按当前脚本实测结果更新文件总数 92（1.42 MB / 1,486,503 bytes） |
| `docs/protocol.md` | 将重复的 `### 12.5 外部核验连接复用` 移至文末并改为 `### 12.6`，`### 12.5 性能验收` 保留，§12 编号连续 |
| `PROJECT_STATUS.md` | 压缩为当前版本 v3.10.6 能力摘要、已知问题/边界、路线图三节；保留版本号字符串以满足版本一致性测试；链接到历史归档 |
| `docs/archive/PROJECT_STATUS_HISTORY.md`（新建） | 原 `PROJECT_STATUS.md` 中 v3.10.5 及更早历史发布说明、交接记录与过程流水原样迁入，未丢失历史信息 |
| `frontend/src/lib/commands.ts` | `/skill` 描述去掉写死的“26 个专业技能”，改为不写数量 |
| `docs/Research_Assistant_使用说明_3.10.5.docx` | 已删除（确认当前手册 `Research_Assistant_使用说明与功能手册_3.10.6.docx` 存在且治理测试不依赖旧文件） |
| `tests/test_skills_docs_governance.py` | 未修改（现有测试已覆盖手册版本/技能数/审计；无需放宽或新增检查） |
| `docs/changes-2026-12-17/06-docs-alignment.md`（新建） | 本报告 |

## 逐项对照表

| 验收点 | 实际核对 | 结果 |
|---|---|---|
| README 修正 `docx_diff` 未接入 Web review UI | 代码证据：`web/routes_papers.py:593-601`、`web/workspace.py:108-112`、`WorkspaceChangesPane.tsx:155,193`、`TaskFilesPanel.tsx:203-213`；README 3 处表述已改 | 已完成 |
| README 修正 `academic_search` 使用 Parallel Web | `tools/academic_search_providers.py` 头部与实现为 Crossref/OpenAlex/Elsevier/Springer/Semantic Scholar/arXiv/PubMed/DBLP 8 源，无 Parallel Web；README 已改 | 已完成 |
| README 工具数/技能数与实际一致 | `tools/registry.py` `TOOL_DEFINITIONS` 14 个；`source_tools` 2 + `memory_tools` 3 扩展；`.claude/skills` 13 个技能目录 + `_shared`；README 已改为 14+5=19、13 skills | 已完成 |
| README 与 pyproject 的 LibreOffice/PDF 表述 | README 已删除 LibreOffice 前置依赖与 PDF 承诺，明确无 PDF 实现；**`pyproject.toml:37-40` 仍保留“LibreOffice (optional, for .docx to PDF conversion)”注释，但该文件不在独占清单内，未直接修改，需后续处理** | README 已完成；pyproject 待改 |
| USER_GUIDE 移除 generate-image | `docs/USER_GUIDE.md` 全文已无 `generate-image`；版本 3.10.6、13 技能、6 角色描述与实际一致 | 已完成 |
| commands.ts 第 70 行技能数 | 已改为不写死数量 | 已完成 |
| CLAUDE.md 版本与技能数 | v3.10.6；13 + `_shared`；不变量章节未动 | 已完成 |
| 归档分支名统一 v3.10.2 | README/CLAUDE.md/PROJECT_STATUS.md/USER_GUIDE.md 均为 `archive/dynamic-workflow-v3.10.2`；**`docs/DOCKER-DEPLOY.md:143` 仍写 v3.10.4，该文件不在独占清单内，未修改，需后续处理** | 已完成（独占文件）；DOCKER-DEPLOY 待改 |
| protocol.md 重复 §12.5 | 现为 12.1–12.6 连续编号 | 已完成 |
| skills-duplication-audit.md 技能数 | 13 + `_shared`，实测审计输出一致 | 已完成 |
| 删除旧手册 docx | 已删除 `docs/Research_Assistant_使用说明_3.10.5.docx`，仅保留 3.10.6 手册 | 已完成 |
| PROJECT_STATUS 压缩 + 历史归档 | 新 `PROJECT_STATUS.md` 33 行；历史 437 行原文迁入 `docs/archive/PROJECT_STATUS_HISTORY.md` | 已完成 |

## 验证命令与结果

说明：当前会话 shell 为隔离 Linux 沙箱（Python 3.10.12），无法执行 Windows `.venv\Scripts\*.exe`（cp313 win_amd64）；**Windows 本机未复跑**。以下为 Linux 沙箱实测（为运行测试临时安装 pytest/python-docx 与最小运行依赖）。

1. 技能重复审计：

```bash
python3 scripts/audit_skills_duplication.py --strict
```

结果：exit 0；文件总数 92（1.42 MB），重复组 0、冗余 0、断链引用 0、畸形 `run_script()` 0。

2. 治理测试（`--noconftest`，跳过需完整环境的重型 conftest）：

```bash
python3 -m pytest -p no:cacheprovider -q --noconftest tests/test_skills_docs_governance.py   -k "manual or audit_strict or off_mission or core_docs or bare_python or claude_settings or sync_manifest or writer_md or nsfc or lca"
# 结果：10 passed, 3 deselected

python3 -m pytest -p no:cacheprovider -q --noconftest tests/test_skills_docs_governance.py   -k "ci_enforces or retained_skills"
# 结果：2 passed, 11 deselected
```

3. 版本与手册一致性测试：

```bash
python3 -m pytest -p no:cacheprovider -q --noconftest tests/test_fix_skills_ops.py::test_base02_ops12_versions_and_manual
# 结果：1 passed
```

4. 未完成项：`tests/test_skills_docs_governance.py::test_no_anthropic_proprietary_license_files_in_repo` 需全仓 `rglob` 扫描，在挂载文件夹上超过 180s 超时未跑完（本改动未新增任何此类文件）；Windows 本机 `.venv` 全套 `pytest`、`ruff`、`mypy`、`build.py --check-only` 未复跑。

## 未验证项 / 后续建议

- `pyproject.toml:37-40` 的 LibreOffice/PDF 注释不在独占清单内，未修改，建议后续改为“Word-only，无 PDF 转换实现”。
- `docs/DOCKER-DEPLOY.md:143` 的 `archive/dynamic-workflow-v3.10.4` 不在独占清单内，建议统一为 `v3.10.2`。
- `docs/protocol.md` 中 §12 编号已修复，但 `docs/evaluation-2026-12-17/` 等评估文档不在本次范围。
- 前端 `commands.ts` 改动未运行 vitest / `npm run build`（沙箱未执行前端工具链；`frontend/src` 文案改动不影响静态产物构建逻辑，但发布前需重建 `web/static`）。

## 回滚方式

- 所有文档/文案改动均为工作树修改，未提交：可用 `git checkout -- README.md CLAUDE.md PROJECT_STATUS.md docs/USER_GUIDE.md docs/quality/skills-duplication-audit.md docs/protocol.md frontend/src/lib/commands.ts` 恢复；
- 新建文件 `docs/archive/PROJECT_STATUS_HISTORY.md` 与 `docs/changes-2026-12-17/06-docs-alignment.md` 可删除；
- 被删旧手册可从 git 恢复：`git checkout -- "docs/Research_Assistant_使用说明_3.10.5.docx"`（若已在旧提交中）。
