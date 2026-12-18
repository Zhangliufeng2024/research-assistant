# W4：POSIX bash 去 preexec_fn + 后端低风险清理

- 日期：2026-12-17
- 范围：仅修改任务指定文件与对应测试；新建测试 1 个、本报告 1 个
- 运行环境说明：**Windows 本机未复跑**。本次在隔离 Linux 沙箱（Python 3.10.12，ruff 0.17.7，mypy 2.5.0，pytest 9.2.0）中执行等价验证；Windows `.venv`（Python 3.13.4 / mypy 2.4.1）未执行。

## 一、改动文件

生产代码：

- `research_assistant/tools/bash.py`
- `research_assistant/gates/doc_gate.py`（删除死函数 `extract_docx_text` 及其唯一调用者链上的死辅助函数 `_read_docx_stats`）
- `research_assistant/context/sources.py`（仅删除死函数 `_reset_embedder_cache`）
- `research_assistant/kernel/model_registry.py`（仅删除死函数 `get_model_prices`）
- `research_assistant/web/workspace.py`（删除重复 `_content_disposition`，改为从 `routes_papers` 导入）
- `research_assistant/tools/academic_search_snowball.py`（删除重复 `_core`，改为从 `academic_search_providers` 导入）
- `research_assistant/api.py`（移除死参数 `use_pipeline`）

测试：

- `tests/test_bash_posix_rlimits.py`（新建，5 个用例）
- `tests/test_idea_execution.py`（移除 `use_pipeline=True` 关键字实参）
- `tests/test_phase2_source_staging.py`（移除 `use_pipeline=True` 关键字实参）
- `tests/test_w2_tool_factory.py`（移除 `use_pipeline=False` 关键字实参）

未改动 `routes_papers.py` 与 `academic_search_providers.py`：两份重复函数各保留一份在该处（见下）。

## 二、关键改动

### 1. P0-4：`tools/bash.py` POSIX restricted 不再使用 `preexec_fn`

原实现在 `_run_process` 的 POSIX 分支定义 `_restrict_child`（`resource.setrlimit`）并传给 `asyncio.create_subprocess_exec(..., preexec_fn=preexec_fn)`。现改为：

- 新增常量 `_POSIX_RLIMIT_FSIZE_BYTES = 256 * 1024 * 1024`、`_POSIX_RLIMIT_CORE = 0`；
- 新增 `_posix_restricted_env(env, timeout)`：复制环境并通过 `RA_EXEC_RLIMIT_CPU`（`max(1, timeout)`）、`RA_EXEC_RLIMIT_FSIZE`、`RA_EXEC_RLIMIT_CORE` 传递上限（参照 `py_kernel.py` 的环境变量方式）；
- 新增 `_POSIX_RLIMIT_PREAMBLE` 与 `_posix_restricted_argv(args)`：以 `/bin/sh -c '<前导>' ra-restricted <原 argv...>` 包装命令，前导中执行：
  - `ulimit -t "$RA_EXEC_RLIMIT_CPU"`
  - `ulimit -f`（按 shell 的块单位换算：bash 为 1024 字节块，POSIX sh 为 512 字节块）
  - `ulimit -c "$RA_EXEC_RLIMIT_CORE"`
  - 最后 `exec "$@"` 进入真实命令（bash 或 python）；
- 前导中的 `ulimit` 失败时 `|| true` 静默降级，不污染命令输出；
- `start_new_session=restricted`、超时/取消时的 `_kill_process(..., kill_group=restricted)`（`os.killpg`）保持原样；因 `exec` 替换同一 PID，进程组语义不变；
- `restricted=False` 路径完全不受影响（不包装、不注入 rlimit 环境变量）；
- 该包装位于 `_run_process`，因此同时覆盖 `run_bash` 与 `python_exec` 在 POSIX restricted 下的调用，避免 `python_exec` 丢失原 rlimit 保护。

`grep -n "preexec_fn" research_assistant/tools/bash.py` 无匹配（exit 1）。

### 2. 删除 3 个死函数

删除前全仓 grep（含 `research_assistant`、`tests`、`.claude/skills`、`scripts`）均仅命中定义处本身：

| 函数 | 删除前唯一命中 |
|---|---|
| `doc_gate.extract_docx_text` | `research_assistant/gates/doc_gate.py:135`（定义） |
| `sources._reset_embedder_cache` | `research_assistant/context/sources.py:120`（定义） |
| `model_registry.get_model_prices` | `research_assistant/kernel/model_registry.py:276`（定义） |

删除后：

```text
grep -rn -E "extract_docx_text|_reset_embedder_cache|get_model_prices" research_assistant tests .claude/skills scripts
（无输出）
```

补充清理：同文件内的 `_read_docx_stats` 原本仅被 `extract_docx_text` 调用，删除 `extract_docx_text` 后全仓 grep（含 `research_assistant`、`tests`、`.claude/skills`、`scripts`）仅剩定义处，已一并删除：

```text
grep -rn --exclude-dir=__pycache__ "_read_docx_stats" research_assistant tests .claude/skills scripts
（无输出；仅旧 __pycache__/*.pyc 二进制残留命中，源码无引用）
```

删除后复跑：`ruff check` exit 0；`mypy research_assistant` 仍仅既有 `frozen_exec.py:218` 一条错误；`pytest -q tests/test_gates.py tests/test_bash_posix_rlimits.py` → 31 passed。

### 3. 合并 `_content_disposition`

- 保留 `research_assistant/web/routes_papers.py:76` 的实现（`routes.py` 重导出、`routes_export.py` 已从 `routes_papers` 导入，测试 `test_phase5_modular_routes.py` 断言 `routes._content_disposition is routes_papers._content_disposition`）。
- 删除 `research_assistant/web/workspace.py:54` 的副本，并在 `workspace.py` 顶部改为 `from .routes_papers import _content_disposition`（`workspace.py` 不再直接使用 `urllib.parse.quote`，已移除该导入）。
- 为避免超出文件范围，`routes_sources.py` 原有的 `from .workspace import _content_disposition` 未改，仍可通过 `workspace` 的模块命名空间解析到同一函数。
- 依赖方向检查：`routes_papers.py` 不导入 `workspace.py`，无循环导入；已实测隔离导入 `routes_analysis`/`routes_papers`/`workspace` 正常，且 `workspace._content_disposition is routes_papers._content_disposition`。

```text
grep -rn "def _content_disposition" research_assistant tests
research_assistant/web/routes_papers.py:76:def _content_disposition(disposition: str, filename: str) -> str:
```

### 4. 合并 `academic_search_*._core`

- 保留 `research_assistant/tools/academic_search_providers.py:28` 的 `_core`。
- `academic_search_snowball.py` 删除本地副本及不再使用的 `sys`、`ModuleType` 导入，改为从 `academic_search_providers` 导入 `_core`。
- 兼容性：`tests/test_fix_tools_security.py:294` 使用 `patch.object(snowball_mod, "_core", ...)`，补丁仍作用于 `snowball_mod` 的模块属性，`snowball_mod` 内部调用解析到该属性，因此测试不受影响（已通过）。

```text
grep -rn "def _core" research_assistant/tools
research_assistant/tools/academic_search_providers.py:28:def _core() -> ModuleType:
```

### 5. 移除 `api.py` 死参数 `use_pipeline`

- 从 `generate_paper` 签名删除 `use_pipeline: bool | None = None`，并删除 `multi_agent` 分支中的兼容注释与 `_ = use_pipeline`。
- 删除前全仓 grep 确认 `research_assistant/` 内无调用方传参，仅 3 处测试按关键字传参：`tests/test_idea_execution.py:362`、`tests/test_phase2_source_staging.py:75`、`tests/test_w2_tool_factory.py:234`；已同步移除这三处关键字实参。

```text
grep -rn "use_pipeline" research_assistant tests .claude/skills scripts
（无输出）
```

## 三、验证命令与结果

均在仓库根目录、Linux 沙箱执行：

| 命令 | 结果 |
|---|---|
| `python3 -m ruff check research_assistant tests scripts build.py .claude/skills` | `All checks passed!`，exit 0 |
| `python3 -m mypy research_assistant` | exit 1，仅 1 条**既有**错误：`research_assistant/tools/frozen_exec.py:218: error: Unused "type: ignore" comment [unused-ignore]`（评估报告已记录 mypy 2.5.0 下该既有差异；本次改动文件 0 新错误） |
| `python3 -m pytest -p no:cacheprovider -q tests/test_bash_posix_rlimits.py` | 5 passed |
| `python3 -m pytest ... tests/test_bash_posix_rlimits.py tests/test_bash_chinese_env.py tests/test_exec_provider.py tests/test_tools.py tests/test_audit_security_exec.py tests/test_wave1_security_core.py tests/test_phase5_modular_routes.py tests/test_fix_tools_security.py tests/test_w2_tool_factory.py tests/test_idea_execution.py tests/test_phase2_source_staging.py` | 438 passed, 6 skipped, 6 failed（均为 Linux 平台/沙箱环境既有差异，见下） |
| 同上，排除平台差异用例后：`tests/test_exec_provider.py tests/test_audit_security_exec.py tests/test_wave1_security_core.py tests/test_fix_tools_security.py tests/test_w2_tool_factory.py tests/test_idea_execution.py tests/test_phase2_source_staging.py tests/test_bash_posix_rlimits.py` | 301 passed |
| `PYTHONPATH=~/.local/lib/python3.10/site-packages python3 -m pytest -q tests/test_phase5_modular_routes.py` | 5 passed（默认失败原因：沙箱把依赖装在 user-site，conftest 重定向 HOME 后子进程找不到 `httpx`） |
| `python3 -m pytest -q tests/test_academic_search.py tests/test_model_registry.py tests/test_gates.py tests/test_python_exec.py tests/test_phase5_residual_fixes.py tests/test_phase4_backend_cleanup.py tests/test_p2_regressions.py tests/test_p1_web_contracts.py tests/test_audit2_web_routes.py` | 207 passed |

6 个失败用例及原因（均未涉及本次改动逻辑）：

- `tests/test_bash_chinese_env.py::TestDecodeProcessOutput::test_gbk_fallback`：期望 Windows ANSI 代码页回退，Linux 上 `_windows_ansi_codec()` 返回 `None`，属平台差异。
- `tests/test_tools.py` 中 4 个 `TestBashPythonGuard*` 用例：断言 Windows 路径 `C:\Windows\py.exe -3` 被识别，Linux 上 `os.path.basename` 不按反斜杠切分，属平台差异。
- `tests/test_phase5_modular_routes.py::...::test_subrouters_import_cleanly_in_isolation`：如上，沙箱 user-site 环境问题；显式设置 `PYTHONPATH` 后通过，且已手动验证隔离导入与 `_content_disposition` 同一性。

新增测试 `tests/test_bash_posix_rlimits.py` 覆盖：

1. `bash.py` 源码不含 `preexec_fn`；
2. POSIX restricted 调用 `_run_process` 时：不传 `preexec_fn`、`start_new_session=True`、argv 被 `/bin/sh -c <ulimit 前导> ra-restricted ...` 包装、环境变量携带 CPU/FSIZE/CORE 上限；
3. 非 restricted 调用不包装、不传 `preexec_fn`；
4. 真实 POSIX 执行 `run_bash(..., restricted=True)` 时 `ulimit -c` 为 0、`ulimit -t` 与 `ulimit -f` 生效；
5. restricted 超时仍能触发 `asyncio.TimeoutError` 并返回超时提示（清理路径未被破坏）。

## 四、未验证项

- **Windows 本机未复跑**：未运行 `.\.venv\Scripts\pytest.exe`、`.\.venv\Scripts\mypy.exe`、`.\.venv\Scripts\ruff.exe` 与全量 3,175 用例；Windows 下 `bash.py` 走 `win32` 分支（Job Object），本次未改动该分支，但建议在 Windows 复跑上述定向测试。
- 未运行全量后端 pytest（仅运行受影响模块及相邻回归集）。
- 未运行前端检查、`build.py --check-only`、技能重复审计（本次未涉及对应文件）。
- mypy 2.5.0 在 `tools/frozen_exec.py:218` 的 `unused-ignore` 为既有问题，未修改该文件。

## 五、回滚方式

所有改动均在版本控制文件内，无数据库/工作区数据变更，可直接回滚：

```powershell
git checkout -- research_assistant/tools/bash.py research_assistant/gates/doc_gate.py research_assistant/context/sources.py research_assistant/kernel/model_registry.py research_assistant/web/workspace.py research_assistant/tools/academic_search_snowball.py research_assistant/api.py tests/test_idea_execution.py tests/test_phase2_source_staging.py tests/test_w2_tool_factory.py
Remove-Item tests/test_bash_posix_rlimits.py
Remove-Item docs/changes-2026-12-17/04-bash-and-cleanup.md
```

若已提交，则使用 `git revert <sha>` 回退对应提交。注意本仓库工作区原有大量 CRLF 行尾差异，回滚时只对上述文件执行 checkout 即可，勿使用全局 `git checkout .`。
