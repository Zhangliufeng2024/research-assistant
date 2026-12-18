# T11：后端合并后全量集成验证

- 日期：2026-12-18
- 范围：T1–T9 合并后的后端全量 pytest、ruff、mypy 验证，以及工作流/角色、画像、投稿前体检、analysis 步骤、引文豁免口径、外部上传安全、冻结 API 标记的专项核对。
- 环境说明：**本次验证在 Linux 沙箱（Python 3.10.12，/tmp/ra-venv + /tmp/ra-pydeps）执行，Windows 本机未复跑**。所有结果均来自本次实际命令输出，未编造。

## 一、命令与结果

| 命令 | 结果 |
| --- | --- |
| `python -m pytest -p no:cacheprovider -q --timeout=120`（全量，首次） | 33 failed, 3247 passed, 8 skipped（560.11s）。其中 24 项因沙箱缺少 `python-multipart` 导致 multipart 上传测试失败 |
| 沙箱补齐 `pymupdf`、`python-multipart` 后复跑 33 项失败用例 | 9 failed, 24 passed（130.89s） |
| 修复 `tests/test_prompt_architecture.py` 后复跑该文件 | 13 passed |
| 专项回归集（`test_pre_submission_check`、`test_workspace_profiles`、`test_workflows`、`test_rebuttal_closure`、`test_t4_cn_lit_import`、`test_api_freeze_markers`、`test_citation_gate_exemptions`、`test_stage_rerun_mutex`、`test_task_hub_persist_frame`、`test_analysis_dag_and_attachments`、`test_phase2_analysis_packaging`、`test_prompt_architecture`） | 93 passed（27.92s） |
| `ruff check research_assistant tests scripts build.py .claude/skills` | exit 0，All checks passed! |
| `mypy --platform win32 research_assistant` | exit 0，Success: no issues found in 132 source files |
| `mypy research_assistant`（Linux 平台） | exit 1，1 error：`research_assistant/tools/frozen_exec.py:218: error: Unused "type: ignore" comment [unused-ignore]` |

> 沙箱准备：仓库内 `.venv` 为 Windows 虚拟环境不可复用；在 `/tmp/ra-venv` 安装项目依赖（`[web]`、pytest 套件、ruff、mypy、websockets、pyyaml），`/tmp/ra-pydeps` 补充 `pymupdf`、`pillow`、`python-multipart`。`frozen_exec.py` 的 mypy 告警仅因 `--platform win32` 下 `close_windows_job` 分支存在，Linux 平台判定该 `type: ignore[assignment]` 未使用；按 Windows 门禁口径不改源码（否则 win32 下会产生 unused-ignore）。

## 二、失败分类

### 1. 沙箱环境差异（24 项，已通过补依赖消除，非回归）

缺少 `python-multipart` 导致的 multipart 上传/表单解析失败（`routes_sources.py:492`、`routes_rebuttal.py`、`routes_precheck.py` 等），补齐依赖后 24 项全部通过：

- `test_audit2_web_routes.py`（2）
- `test_chat_api.py`（1）、`test_chat_durability.py`（2）
- `test_e2e_research_journeys.py`（1）、`test_p4_zotero_oa_standards.py`（1）
- `test_pre_submission_check.py::test_route_upload_and_malicious_inputs`
- `test_rebuttal_closure.py`（9）
- `test_research_os.py`（1）、`test_w1_runtime_web.py`（1）
- `test_t4_cn_lit_import.py`（3）、`test_w3_sources_import.py`（1）

### 2. 真实回归（1 项，已最小修复）

- `tests/test_prompt_architecture.py::test_workflow_registry_roles_prompts_and_domain_requirements`：断言角色集合仍为旧版 6 角色，未包含 T5 新增的 `precheck_auditor`；且对所有角色统一要求 prompt ≥400 字并含 `<methodology>`/`<verification>`，与「确定性执行器角色（`tool_allowlist=()`、`max_turns=1`、无 LLM 写作提示词）」契约冲突。
  - 修复：`expected_roles` 加入 `precheck_auditor`；对 `precheck_auditor` 单独断言 `tool_allowlist == ()`、`max_turns == 1`、含 `<role_identity>` 且不含 `run_script`，不再套用 LLM 角色 prompt 长度/标签要求。复跑 13 passed。

### 3. Windows 平台差异（7 项，未强行改测试/实现）

- `test_bash_chinese_env.py::TestDecodeProcessOutput::test_gbk_fallback`：`decode_process_output` 仅在 Windows 使用 ANSI 代码页（cp936）兜底，Linux 走 `locale.getpreferredencoding`（UTF-8）→ replace；`tools/bash.py` 相对 HEAD 无内容改动（仅 CRLF 行尾差异）。
- `test_phase0_phase1_tools.py::...test_reject_windows_hazard_checks_all_path_segments[C:\\aux\\nested.txt]`：`file_ops._reject_windows_hazard` 用 `Path(clean).parts`，Linux 下 `\` 不是分隔符，未切出 `aux` 段。
- `test_security_hardening_v38.py::...test_obfuscated_and_nested_python_invocations_detected[C:\\Py^thon\\python.exe a.py]`、`test_tools.py` 4 项（`test_is_python_invocation_matrix`、`test_is_python_invocation_p1_single_quoted_path`、`test_is_python_invocation_hardened_matrix`、`test_frozen_blocks_quoted_exe_path`）：`_exe_basename` 使用 `os.path.basename`，Linux 不识别反斜杠路径；最后一项在沙箱中落到 `/bin/bash` 执行 `C:\Program Files\...` 返回 127 而非「打包环境」。`tools/bash.py` 相对 HEAD 无内容改动。

### 4. 沙箱环境差异（1 项，非回归）

- `test_skills_docs_governance.py::test_no_anthropic_proprietary_license_files_in_repo`：遍历仓库时先 `path.is_file()` 再判断 `skip_dirs`，在慢挂载/Windows `.venv` 残留路径上 `stat` 超过 120s 被 pytest-timeout 中止；与 T1–T9 改动无关。

## 三、修复清单

- `tests/test_prompt_architecture.py`：更新角色集合为 7 角色并为 `precheck_auditor` 设置确定性角色断言（见上）。
- 后端源码：**无修改**（未发现 T1–T9 引入的后端源码真实回归）。

## 四、专项核对

- **工作流/角色**：`WorkflowRegistry` 实际 7 角色（`planner`、`literature_researcher`、`data_analyst`、`scientific_writer`、`rebuttal_writer`、`reviewer`、`precheck_auditor`）、6 工作流（`paper`、`quick_zh_paper`、`research_sprint`、`data_analysis`、`rebuttal`、`pre_submission_check`），与 CLAUDE.md 契约一致。
- **profiles allowed_workflows**：`sci_en` = `("paper","research_sprint","data_analysis","rebuttal","pre_submission_check")`；`cn_eng` = `("quick_zh_paper","paper","data_analysis","rebuttal","research_sprint","pre_submission_check")`；`test_workspace_profiles.py`、`test_pre_submission_check.py` 画像过滤断言通过。
- **pre_submission_check 注册与路由**：工作流 `specialized_executor="pre_submission_check"`，`precheck_auditor` 为 `tool_allowlist=()`/`max_turns=1`；`web/app.py` 已 `include_router(routes_precheck.router, prefix="/api")`；`test_pre_submission_check.py` 路由/报告/恶意输入用例全部通过。
- **analysis 步骤流转**：`PIPELINE_STAGE_ORDER` 为 `plan → analysis → research_figures → assemble → gates → finalize`；`_STAGE_ALIASES`、`task_hub._PIPELINE_STEP_ORDER/_DOWNSTREAM_STEPS/_STAGE_TO_RESET_STEPS/_step_for_frame/_advance_steps` 均纳入 `analysis`；`ArtifactStore._remove_stage_files` 清理 `sources/{metrics.json,analysis_summary.md,analysis_snapshot.json}`；`runner.py` 为 analysis 注入 `artifact_store` 与 `analysis_project_id`。`test_stage_rerun_mutex.py`、`test_task_hub_persist_frame.py`、`test_analysis_dag_and_attachments.py` 等通过。
- **引文豁免口径与 CitationWorkbench 契约**：`gates/pre_submission_check.py` 两处 `exempted_notice` 均为「豁免条目（exempted）未独立核验……豁免不等于通过或已核验」；`citation_verify.py` 仍输出 `### [TAG]` 块；`CitationWorkbench.tsx` 未被本次改动，`parseCitationStatus` 未识别状态默认 `"unknown"`、跳过 `## Summary` 与表格行。`test_pre_submission_check.py`、`test_citation_gate_exemptions.py` 通过。
- **外部上传安全校验**：`test_pre_submission_check.py::test_route_upload_and_malicious_inputs`、`test_rebuttal_closure.py::TestReviewFileImport`、`test_t4_cn_lit_import.py`（含 zip bomb、路径穿越、超限、非法扩展名）全部通过。
- **冻结 API 标记**：`tests/test_api_freeze_markers.py` 全通过，`routes_precheck.py` 新路由未与既有 `X-RA-API-Status` / OpenAPI summary 标记冲突。

## 五、未验证项

- Windows 本机全量 pytest / ruff / mypy 未复跑（本次均在 Linux 沙箱执行）。
- 上述 8 项平台/环境差异用例在 Windows 本机的真实通过情况未复测。
- 前端 `npm run test` / `npm run build` 不在本线程范围，未执行。

## 六、回滚方式

- 本次仅修改 `tests/test_prompt_architecture.py` 并新建本报告，可直接回滚：
  - `git checkout -- tests/test_prompt_architecture.py`
  - 删除 `docs/changes-2026-12-18/11-backend-integration.md`
- 未修改任何后端源码，无需回滚后端实现。
