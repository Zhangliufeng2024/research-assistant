# W1：设置接口密钥隔离修复（P0-1）

- 日期：2026-12-17
- 对应评估：`docs/evaluation-2026-12-17/01-backend-quality.md` P0-1
- 范围：仅修改以下文件
  - `research_assistant/web/settings.py`
  - `tests/test_settings_key_isolation.py`（新建）
  - `docs/changes-2026-12-17/01-settings-key-isolation.md`（本报告，新建）

## 改动文件与关键改动说明

### 1. `research_assistant/web/settings.py`

新增共享解析函数 `_resolve_llm_credentials(payload, current) -> (api_key, effective_base_url)`，由 `/api/settings/test` 与 `/api/settings/models` 共用，消除两处重复且易分叉的 Key/Base URL 解析逻辑：

- 当表单 `llm_base_url` 为空、provider 未变更（未携带 provider，或与持久化 `LLM_PROVIDER` 一致）且持久化 `LLM_BASE_URL` 非空时，以持久化 Base URL 作为有效 Base URL；随后仍走 `_validate_test_base_url` 校验，避免把已保存的自定义网关 Key 发往 `https://api.openai.com/v1` / `https://api.anthropic.com`。
- provider 变更且未显式提供 Key 时返回 400（“更换 Provider 时必须显式提供 API Key，不能沿用已保存的密钥”）。
- provider 未变更但持久化 `LLM_BASE_URL` 为空、且未显式提供 Key 时返回 422（“请先填写 API Key”），不再沿用旧 Key 打默认官方端点。
- 显式 Base URL 与持久化地址不一致且未显式提供 Key 时保持 400 拒绝。
- 保留本地 Magpie / 回环网关免密兜底逻辑；回环分支仅在 provider 未变更且 Base URL 与持久化一致时才复用已保存 Key，否则使用 `MAGPIE_DEFAULT_API_KEY`。
- `/api/settings/test` 与 `/api/settings/models` 均改为调用该函数，`test_settings` 继续把解析出的有效 Base URL 传入 `create_llm_client`，`list_provider_models` 使用有效 Base URL 推导 `/models` 候选端点与 provider 检测。

删除死代码：移除未被任何源码、测试或 `.claude/skills` 引用的 `_extract_model_ids`（全仓 grep 仅定义处命中）。

### 2. `tests/test_settings_key_isolation.py`（新建）

新增 8 个回归用例：

- 保存 `LLM_BASE_URL=https://my-gateway.example/v1` 与 `LLM_API_KEY` 后，POST `/api/settings/models` 传空 `llm_base_url`、空 `llm_api_key`、相同 provider（参数化 openai / anthropic），断言请求目标为持久化网关而非 `api.openai.com` / `api.anthropic.com`，且携带已保存 Key。
- 相同前置条件下 POST `/api/settings/test` 传空 `llm_base_url`、空 `llm_api_key`、相同 provider，断言传给 `create_llm_client` 的 `base_url` 为持久化网关、`api_key` 为已保存 Key。
- `/api/settings/models` 与 `/api/settings/test`：provider 变更且无 Key 时返回 400/422 且不发起请求/不创建 client。
- `/api/settings/models` 与 `/api/settings/test`：持久化 `LLM_BASE_URL` 为空且无显式 Key 时返回 400/422 且不发起请求/不创建 client。
- provider 变更但显式提供新 Key 时允许请求官方端点（确保修复不过度收紧）。

## 验证命令与结果

说明：当前会话 shell 为隔离 Linux 沙箱（Python 3.10.12），无法执行 Windows `.venv\Scripts\*.exe`（cp313 win_amd64）；**Windows 本机未复跑**。以下均为 Linux 沙箱实测（ruff 0.17.7、mypy 2.5.0、pytest 9.2.0）。

1. 修复前运行新增测试（确认能复现缺陷）：

```bash
python -m pytest -p no:cacheprovider -q tests/test_settings_key_isolation.py
```

结果：`7 failed, 1 passed`（仅“provider 变更且显式提供 Key 允许”用例通过；其余 7 个均在修复前复现失败）。

2. 修复后运行新增测试与相关现有测试：

```bash
python -m pytest -p no:cacheprovider -q tests/test_settings_key_isolation.py tests/test_web_settings.py tests/test_p1_web_contracts.py
```

结果：`115 passed, 1 warning`（全部通过）。

3. 额外运行相邻 Web 安全/链接测试：

```bash
python -m pytest -p no:cacheprovider -q tests/test_settings_key_isolation.py tests/test_web_settings.py tests/test_security_hardening_v38.py tests/test_wave3_web_links.py
```

结果：`176 passed, 2 failed`；2 个失败均为与本改动无关的沙箱环境问题：
- `test_security_hardening_v38.py::TestBashPythonInvocationHardening::test_obfuscated_and_nested_python_invocations_detected[C:\Py^thon\python.exe a.py]`（Windows 路径语义差异）
- `test_wave3_web_links.py::test_resolve_mention_context_strips_page_suffix_and_injects_target_page`（沙箱缺少 `fitz`/pymupdf）

4. ruff：

```bash
python -m ruff check research_assistant tests/test_settings_key_isolation.py
```

结果：`All checks passed!`（exit 0）。

5. mypy：

```bash
python -m mypy research_assistant
```

结果：检查 126 个文件，仅 1 个既有错误（与评估报告 mypy 2.5.0 基线一致，非本次改动引入）：
`research_assistant/tools/frozen_exec.py:218: error: Unused "type: ignore" comment [unused-ignore]`。
`research_assistant/web/settings.py` 本身无新增类型错误。

## 未验证项

- Windows 本机 `.venv\Scripts\pytest.exe`、`ruff.exe`、`mypy.exe` 未复跑（当前沙箱无法运行 Windows cp313 可执行文件）。
- 未运行前端测试（本次仅后端接口改动，前端请求体契约未变）。
- 未做真实网关端到端联调（仅用假 `httpx.AsyncClient` 与假 `create_llm_client` 验证请求目标与参数）。

## 回滚方式

PowerShell 5.1（用 `;` 分隔）：

```powershell
git checkout -- research_assistant/web/settings.py; Remove-Item tests/test_settings_key_isolation.py; Remove-Item docs/changes-2026-12-17/01-settings-key-isolation.md
```
