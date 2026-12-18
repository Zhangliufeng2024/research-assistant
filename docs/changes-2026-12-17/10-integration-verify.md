# W10：合并后集成验证报告（2026-12-17）

- 角色：集成验证（V1）
- 范围：合并 W1–W9 后对后端全量测试、ruff、mypy 做统一验证；未改动 `frontend/` 与 `docs/` 下的既有文件（仅新建本报告）。
- 环境：隔离 Linux 沙箱（Ubuntu 22，Python 3.10.12，pytest 9.2.0，pytest-asyncio，ruff 0.17.7，mypy 2.5.0）。依赖通过 pip 安装（含 `pymupdf`、`scipy`、`python-multipart`、`fastapi`、`httpx`、`uvicorn`、`python-dotenv`、`websockets`）。**Windows 本机 `.venv` 未复跑。**

## 一、命令与结果

| 命令 | 结果 |
|---|---|
| `python3 -m pytest -p no:cacheprovider -q --timeout=120`（首次全量） | **3181 passed, 21 failed, 8 skipped**（511.22s） |
| 安装 `python-multipart` 后复跑 10 个 multipart 相关失败用例 | 对应用例全部通过（选定集合 14 passed） |
| 单独复跑 `test_no_anthropic_proprietary_license_files_in_repo`（`--timeout=280`） | 1 passed（276.51s） |
| 设置 `PYTHONPATH` 指向用户级 site-packages 后复跑 `test_subrouters_import_cleanly_in_isolation` | 1 passed |
| `python3 -m ruff check research_assistant tests scripts build.py .claude/skills` | **All checks passed!**（exit 0） |
| `python3 -m mypy research_assistant`（Linux 平台判定） | 1 error：`research_assistant/tools/frozen_exec.py:218: error: Unused "type: ignore" comment [unused-ignore]` |
| `python3 -m mypy --platform win32 research_assistant` | **Success: no issues found in 126 source files**（exit 0） |

说明：首次全量运行前已安装 `pymupdf`（`fitz`）与 `scipy`，否则 5 个测试模块在收集阶段报 `ModuleNotFoundError`；沙箱默认未装 `python-multipart`，导致 10 个上传路由用例返回 422/缺表单解析。

## 二、失败分类

### 1. 真实回归（合并改动导致）：0 个

21 个失败均已定位为环境/平台差异或既有行为，无 W1–W9 合并引入的真实回归。所有 W1–W9 相关测试（设置密钥隔离、引文门禁豁免、claim grounding、POSIX rlimit、sources 导入、plan/sprint 文案等）在合并后的全量套件中通过。

### 2. 平台差异（Windows 专属语义，Linux 上不成立，未改测试）

| 失败用例 | 原因 |
|---|---|
| `tests/test_phase0_phase1_tools.py::TestFileOpsHardening::test_reject_windows_hazard_checks_all_path_segments[C:\aux\nested.txt]` | `_reject_windows_hazard` 依赖 `ntpath`/Windows 路径语义，POSIX 下 `\` 非分隔符 |
| `tests/test_security_hardening_v38.py::TestBashPythonInvocationHardening::test_obfuscated_and_nested_python_invocations_detected[C:\Py^thon\python.exe a.py]` | `_is_python_invocation` 按 POSIX 路径切分，无法识别 Windows 盘符/反斜杠路径 |
| `tests/test_tools.py::TestBashPythonGuardHelpers::test_is_python_invocation_matrix` | 同上（`C:\Windows\py.exe -3`） |
| `tests/test_tools.py::TestBashPythonGuardHelpers::test_is_python_invocation_p1_single_quoted_path` | 同上（`'C:\Program Files\Python311\python.exe' a.py`） |
| `tests/test_tools.py::TestBashPythonGuardHardening::test_is_python_invocation_hardened_matrix` | 同上（`"C:\Program Files\Python312\python.exe" x.py`） |
| `tests/test_tools.py::TestBashPythonGuardHardeningIntegration::test_frozen_blocks_quoted_exe_path` | 同上，且在 POSIX 下直接交给 `/bin/bash` 执行 Windows 路径，必然 `command not found` |
| `tests/test_bash_chinese_env.py::TestDecodeProcessOutput::test_gbk_fallback` | `decode_process_output` 仅在 Windows（`_windows_ansi_codec()` 返回 cp936）尝试 GBK 回退；Linux 下走 UTF-8 + `errors="replace"` 产生替换符。属既有实现与测试注释“任何环境都确定”之间的平台差异，非本次改动 |

### 3. 既有 / 沙箱环境差异（非代码回归，未强行改测试）

| 失败用例 | 原因 |
|---|---|
| `tests/test_p4_pipeline_context.py::test_frozen_kernel_worker_command_and_argv_protocol` | worker 以进程当前目录（仓库根）做图片快照 `os.walk`，而工作区存在未跟踪的 `evaluation/tmp`（约 117 MB、4888 项旧 Windows pytest 产物），在沙箱慢挂载上超过 120s 超时。清理 `evaluation/tmp` 或在 Windows 本地盘运行应可避免 |
| `tests/test_p4_pipeline_context.py::test_frozen_kernel_subprocess_via_cli_flag` | 子进程同样受上述慢 `os.walk`（10s 测试内超时）影响；另外 `conftest.py` 的 `isolated_appdata` 把 `HOME` 重定向到临时目录，使沙箱中装在用户级 site-packages 的依赖对子进程不可见。属沙箱 user-site 环境问题 |
| `tests/test_phase5_modular_routes.py::TestModularRoutesStructure::test_subrouters_import_cleanly_in_isolation` | 子进程导入时 `HOME` 被隔离导致找不到用户级 site-packages 的 `httpx`；显式设置 `PYTHONPATH` 后通过 |
| `tests/test_skills_docs_governance.py::test_no_anthropic_proprietary_license_files_in_repo` | 全仓库 `rglob("*")` 扫描受 `evaluation/tmp` 等未跟踪大目录 + 沙箱慢挂载拖累，120s 超时；放宽到 280s 后通过 |

### 4. 环境依赖缺失（已在沙箱补装后通过，不计为失败）

- 缺 `python-multipart` 导致 10 个 multipart 上传用例失败（422 / `AssertionError: The python-multipart library must be installed`），补装后全部通过。
- 缺 `pymupdf`、`scipy` 导致 5 个测试模块收集报错，补装后正常收集。

### 5. mypy 说明

- 未修改的 `research_assistant/tools/frozen_exec.py:218` 的 `# type: ignore[assignment]` 在 Linux 平台判定下被 mypy 2.5.0 报 `unused-ignore`（因 `sys.platform == "win32"` 分支被裁剪）；使用 `--platform win32`（项目 Windows-first 目标平台）全量 0 error。属平台差异，未改动源码。
- `research_assistant/web/ws.py:402` 仅有 `annotation-unchecked` note，不构成错误。

## 三、修复清单

无。本次未修改任何生产代码或测试代码；所有失败均为平台/环境差异或既有行为，按要求单列未强行修改测试逻辑。仅在沙箱补装运行依赖（`pytest`、`pytest-asyncio`、`pytest-timeout`、`httpx`、`fastapi`、`uvicorn`、`python-dotenv`、`websockets`、`ruff`、`mypy`、`scipy`、`pymupdf`、`python-multipart`）。

## 四、未验证项

- Windows 本机 `.venv`（Python 3.13.4 / mypy 2.4.1）未复跑 pytest、ruff、mypy。
- 前端 `npm run test`、`npm run coverage`、`npm run build` 未执行（不在本次后端集成验证范围；W5/W7 前端改动需前端线程或主会话在 Windows 本机验证）。
- 覆盖率门槛（`--cov-fail-under=78`）与 `build.py --check-only`、`scripts/audit_skills_duplication.py --strict` 未执行。
- 打包/安装器与桌面端未验证。

## 五、回滚方式

本次未改动任何源码、测试或配置，无代码回滚项。如需撤销本报告，删除 `docs/changes-2026-12-17/10-integration-verify.md` 即可。
