# W9：文档与口径收尾（2026-12-17）

- 日期：2026-12-17
- 范围：仅修改独占清单内文件 + 本报告
- 依据：`docs/changes-2026-12-17/01–08`、`docs/evaluation-2026-12-17/03-positioning.md`、`01-backend-quality.md` P0-2/P2-12

## 一、改动文件

| 文件 | 改动摘要 |
|---|---|
| `README.md` | 引文门禁新语义（原始 `verification_rate` / `exemption_adjusted_rate` / 75% 总豁免上限 / 25% 非 DOI 上限 / 豁免清单）与中文文献能力边界；入口收敛与旧深链下线说明；Tasks 入口改为「任务模板」下拉框 |
| `docs/USER_GUIDE.md` | 入口收敛说明（对话「转为任务」→ 任务模板下拉框 5 工作流 + 单代理快跑；旧深链不再重定向）；CitationGate 新语义与豁免清单；中文文献边界（3.5 节）；`/plan` 改为“执行规划”口径；移除未接线的「要求修改」审阅宣称并标注审阅中心仅后端 API |
| `docs/使用指南_精简版.md` | 「一键落地」→「转为任务」；新建任务「6 种执行模式」→「任务模板」下拉框；`quick_zh_paper` 不再写“不因无 DOI/规范拦截交付”，改为按比例豁免（默认 75% 上限、非 DOI 25%）并列出清单；补引文门禁口径、路由说明与中文文献边界；`/plan` 改为执行规划 |
| `PROJECT_STATUS.md` | 引文核验能力摘要同步新语义与豁免上限；前端入口收敛与旧深链下线；中文文献边界补充“国际源仅作补充” |
| `docs/DOCKER-DEPLOY.md` | 归档分支名 `archive/dynamic-workflow-v3.10.4` → `v3.10.2`；LibreOffice 说明改为 Word-only 无 PDF 转换实现；构建/导出示例版本号 3.10.4 → 3.10.6 与文首版本一致 |
| `pyproject.toml` | 第 35–40 行注释：删除 LibreOffice 安装指引，改为 “Word-only output: no .docx to PDF conversion is implemented. LibreOffice is not required or invoked.” |
| `scripts/build_user_manual_docx.py` | `/plan` 行改为“执行规划（计划模式）”；新增“中文文献能力边界”提示框；同步 CitationGate 文案与术语表；顺带清理“动态工作流开关/默认关闭”等过时文案及“提交「要求修改」意见”等未接线宣称 |
| `docs/changes-2026-12-17/09-docs-final-sync.md` | 本报告（新建） |

## 二、逐项对照

| 任务项 | 对照结果 |
|---|---|
| 1. 入口收敛文案同步 | README / USER_GUIDE / 精简版 / PROJECT_STATUS 已统一为“对话中转任务 → 任务模板下拉框（5 个工作流 + 单代理快跑）”；已说明 `/tasks/board`、`/tasks/history`、`/scheduler`、`/papers`、`/changes`、`/threads/*`、`/notifications` 不再重定向，改用 `/runs`、`/library`、`/artifacts` 等；核对四份文档均无“一键落地”“执行模式按钮组”“新建任务 6 模式”残留（“默认关闭”仅剩 Docker 沙箱可选说明） |
| 2. 引文门禁新语义同步 | 已统一为：`verification_rate` = 原始 `verified/total`；`exemption_adjusted_rate` = 豁免调整后通过率（阈值只比较该值）；中文/标准条目总豁免默认上限 75%（可配 `max_exemption_ratio`），非 DOI 载体上限 25%；报告与前端展示豁免清单（Year/Authors/Source，另有 Bib Key/Title）；对外承诺改为“死 DOI/撤稿/网络错误/unverified 硬失败；中文无 DOI 与标准条目按比例豁免并明确列出”，已移除“零造假/zero tolerance”表述 |
| 3. 中文文献能力边界 | README / USER_GUIDE 3.5 / 精简版 / PROJECT_STATUS 均如实写明：无 CNKI/万方等中文在线源，中文文献走本地资料库导入 + 本地核验（`verified_local_source`），国际源仅作补充 |
| 4. 清理 06 遗留项 | `pyproject.toml` LibreOffice 注释已改 Word-only；`DOCKER-DEPLOY.md:143` 已统一 `v3.10.2`；`/plan` 相关（USER_GUIDE 2 处、精简版 1 处、手册脚本 1 处）改为“执行规划”口径；DOCKER-DEPLOY LibreOffice 说明一并改为无 PDF 实现 |
| 5. 仅后端/无前端入口表述 | 核对 README / PROJECT_STATUS 与 06 报告一致（审阅中心、Agent roster、skip/takeover、project/import、审批收件箱均标注后端 API / 前端暂无入口）；USER_GUIDE 与手册脚本中发现的“发起「要求修改」等审阅操作”未接线宣称已删除并补“仅后端 API”说明；未新增未接线功能宣称 |

## 三、验证结果

环境说明：当前 shell 为隔离 Linux 沙箱（Python 3.10.12），为运行测试在沙箱临时安装了 pytest/httpx/fastapi/python-dotenv/pydantic（未写入仓库）；**Windows 本机 `.venv` 未复跑**。

| 检查 | 命令 | 结果 |
|---|---|---|
| 技能重复审计 | `python3 scripts/audit_skills_duplication.py --strict` | exit 0（重复组 0、断链 0、畸形 `run_script()` 0） |
| 治理测试 | `python3 -m pytest -p no:cacheprovider -q --noconftest tests/test_skills_docs_governance.py -k "manual or audit_strict or off_mission or core_docs or bare_python or claude_settings or sync_manifest or writer_md or nsfc or lca or ci_enforces or retained_skills"` | 12 passed, 1 deselected（未选中的为全仓 rglob 的 `test_no_anthropic_proprietary_license_files_in_repo`，本次未新增此类文件） |
| 版本/手册一致性 | `python3 -m pytest -p no:cacheprovider -q --noconftest tests/test_fix_skills_ops.py::test_base02_ops12_versions_and_manual` | 1 passed |
| 手册脚本语法 | `python3 -m py_compile scripts/build_user_manual_docx.py` | OK |

## 四、未验证项

- **Windows 本机未复跑**：`.\.venv\Scripts\pytest.exe`、`ruff`、`mypy`、`build.py --check-only` 未在 Windows 执行（沙箱无法运行 Windows cp313 可执行文件）。
- **Word 手册未重新生成**：`scripts/build_user_manual_docx.py` 文案已改，但按任务要求未执行脚本；仓库现有 `docs/Research_Assistant_使用说明与功能手册_3.10.6.docx` 仍为旧文案（版本/结构治理测试通过）。需在 Windows 本机按发布清单运行 `.\.venv\Scripts\python.exe scripts/build_user_manual_docx.py` 重新生成手册。
- 未做真实浏览器/桌面端文案走查；`docs/changes-2026-12-17/` 与 `docs/evaluation-2026-12-17/` 历史报告未改。
- 工作区原有 CRLF 行尾差异未调整（`docs/DOCKER-DEPLOY.md`、`pyproject.toml`、`scripts/build_user_manual_docx.py` 保持 CRLF）。

## 五、回滚方式

```powershell
Set-Location "D:\vscode files\research-assistant-v3"
git checkout -- README.md docs/USER_GUIDE.md docs/使用指南_精简版.md PROJECT_STATUS.md docs/DOCKER-DEPLOY.md pyproject.toml scripts/build_user_manual_docx.py
Remove-Item docs/changes-2026-12-17/09-docs-final-sync.md
```

注意：`PROJECT_STATUS.md`、`USER_GUIDE.md` 等文件工作区中同时含有 W6（06 报告）已做的改动，若只回滚本工作流改动请按本报告“一、改动文件”中的条目手工还原，勿整仓 `git checkout`。
