# W8：/plan 与选题口径明确化（口径 3）

- 日期：2026-12-17
- 范围：修改 `research_assistant/web/chat_protocol.py`、`research_assistant/web/chat_stream.py`、`research_assistant/workflows/registry.py`，新增 `tests/test_plan_and_sprint_wording.py`（补充收尾：按主会话追加要求统一 `chat_stream.py` 的 `/plan` 用法文案）
- 依据：`docs/evaluation-2026-12-17/03-positioning.md` 第 1 行旅程表“选题”阶段与“定位收敛建议”
- 执行逻辑变化：**零**（仅文案/描述字符串与系统提示措辞；`/plan` 解析、Plan Gate 流程、`research_sprint` 步骤、角色、依赖均未改动）

## 改动文件

| 文件 | 改动 |
|---|---|
| `research_assistant/web/chat_protocol.py` | `/plan` 帮助文案改为“执行规划”；`_planner_instructions` 标题与提示明确为执行规划、不做研究价值/创新性评价（保留“计划模式”子串以兼容 `tests/test_chat_api.py` 的 planner 分流断言）；`IDEA_BRIEF_SYSTEM_PROMPT` 的 `research_sprint` 说明与 `suggest_workflow_from_text` 推荐理由改为“问题界定、证据梳理、行动方案”口径 |
| `research_assistant/web/chat_stream.py` | `/plan` 空参数时的错误提示文案统一为“执行规划：先给出可执行步骤规划，确认后再执行”（仅文案，不改逻辑）；核对全文其余 `/plan`/计划相关提示（第 430、584、680-681 行）无选题/立项/新颖性暗示 |
| `research_assistant/workflows/registry.py` | `research_sprint.description` 改为“问题界定 → 证据梳理 → 行动方案 …（不承诺选题或新颖性判定）”；标题、步骤、角色、依赖、执行器均未动 |
| `tests/test_plan_and_sprint_wording.py`（新增） | 锁定上述文案、`/plan` 解析不变、`research_sprint` 步骤定义零变化 |

## 文案对照表

| 位置 | 改前 | 改后 |
|---|---|---|
| `chat_protocol.py` `COMMAND_HELP_TEXT` | `/plan    先出计划，等你确认后再执行` | `/plan    执行规划：先把需求拆成可执行步骤，等你确认后再执行` |
| `chat_protocol.py` `_planner_instructions` 标题 | `## 计划模式（Plan Gate——只读规划阶段）` | `## 执行规划（计划模式——Plan Gate，只读规划阶段）` |
| `chat_protocol.py` `_planner_instructions` 正文 | “用户要求先看到计划、确认后再执行…不能调用任何工具…” | “用户要求先看到执行规划、确认后再执行…本阶段只做执行规划：把需求拆成可执行步骤并等待确认，不做研究价值或创新性评价；不能调用任何工具…” |
| `chat_protocol.py` `IDEA_BRIEF_SYSTEM_PROMPT` | `research_sprint：需要多角度调研、澄清研究问题、汇总文献证据并给行动计划；` | `research_sprint：需要问题界定、证据梳理并形成行动方案（多角度调研、澄清研究子问题、汇总文献证据，不做选题或新颖性判定）；` |
| `chat_protocol.py` `suggest_workflow_from_text` | `适合拆解子问题、汇总多方证据并形成行动方案` | `适合问题界定、证据梳理并形成行动方案` |
| `chat_stream.py:983` `/plan` 用法提示 | `用法：/plan <请求内容>——助手先给出计划，确认后再执行` | `用法：/plan <请求内容>——执行规划：先给出可执行步骤规划，确认后再执行` |
| `registry.py` `research_sprint.description` | `用轻量多 Agent 流程快速澄清问题、汇总证据并形成行动方案。` | `问题界定 → 证据梳理 → 行动方案：轻量多 Agent 流程拆解研究子问题、梳理证据并给出下一步行动计划（不承诺选题或新颖性判定）。` |

## grep 核对结果（仅报告，未修改其他文件）

- `chat_protocol.py`：`选题/立项/新颖性` 仅出现在 `IDEA_BRIEF_SYSTEM_PROMPT` 的否定句“不做选题或新颖性判定”；无“先出计划”；无其他选题/立项/新颖性承诺。
- `registry.py`：`选题/新颖性` 仅出现在 `research_sprint.description` 的否定句“不承诺选题或新颖性判定”；其余角色/工作流描述无此类承诺。
- 其他文件发现的同类/相关文案（**未改动**，供主会话决策）：
  - `frontend/src/components/tasks/TaskLaunchSection.tsx:29`：`hint: "选题论证与多角度文献证据包"` —— 对 `research_sprint` 的界面提示仍暗示选题论证，与本轮后端口径不一致。
  - `docs/USER_GUIDE.md:254,271`、`scripts/build_user_manual_docx.py:443`：仍写“计划确认门/结构化研究计划”，无选题/新颖性承诺，但可同步改为“执行规划”。
  - `frontend/src/components/chat/ChatExecutionPanel.tsx:13`：`research_sprint: "研究冲刺"`，无误导性承诺。
  - `.claude/skills/research-grants/**` 中的“选题/立项依据”属基金申请技能文档，与本项无关。

## 验证结果

| 项 | 结果 |
|---|---|
| `python3 -m py_compile`（chat_protocol.py / registry.py / 新测试） | 通过 |
| 等价断言脚本（stub 依赖后加载两模块，执行新测试中的全部断言） | 通过（`ALL W8 ASSERTIONS PASSED`） |
| `chat_stream.py` 源码断言（新用法文案存在、旧文案不存在、无选题/立项/新颖性字样） | 通过（`STREAM_ASSERTIONS_OK`）；补充收尾后 `py_compile` 再次通过 |
| `ruff check` | 未运行：Linux 沙箱无法执行 Windows `.venv\Scripts\ruff.exe`，且 `pip install` 依赖超时；**Windows 本机未复跑** |
| `mypy research_assistant` | 同上，**Windows 本机未复跑** |
| `pytest tests/test_plan_and_sprint_wording.py tests/test_workflows.py tests/test_chat_api.py` | 同上，**Windows 本机未复跑** |

Windows 本机复跑命令（PowerShell 5.1）：

```powershell
.\.venv\Scripts\ruff.exe check research_assistant tests/test_plan_and_sprint_wording.py
.\.venv\Scripts\mypy.exe research_assistant
.\.venv\Scripts\pytest.exe -q tests/test_plan_and_sprint_wording.py tests/test_workflows.py tests/test_chat_api.py
```

## 未验证项

- Windows 本机 ruff / mypy / pytest 未实际执行。
- 未启动 Web/桌面端查看帮助文案渲染；前端 `TaskLaunchSection.tsx:29` 的“选题论证”提示不在本轮文件范围，界面仍会显示旧提示。
- `tests/test_chat_api.py:1390,1429` 依赖 `_planner_instructions` 含“计划模式”子串，已保留该子串，但未在本机跑该测试确认。

## 回滚方式

- 撤销两处源码改动并删除新增测试文件：
  `git checkout -- research_assistant/web/chat_protocol.py research_assistant/web/chat_stream.py research_assistant/workflows/registry.py`（若工作区存在无关换行差异，请仅还原本报告对照表中的字符串）并删除 `tests/test_plan_and_sprint_wording.py`。
- 本次改动无数据结构/迁移/配置变化，回滚无副作用。
