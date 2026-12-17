"""W8：/plan 与 research_sprint 口径文案锁定（仅文案，不改执行逻辑）。"""

from __future__ import annotations

from pathlib import Path

from research_assistant.web import chat_protocol
from research_assistant.workflows import get_workflow_registry


def test_command_help_plan_wording_is_execution_planning():
    help_text = chat_protocol.COMMAND_HELP_TEXT
    assert "/plan" in help_text
    assert "执行规划" in help_text
    assert "可执行步骤" in help_text
    assert "先出计划" not in help_text
    for misleading in ("选题", "立项", "新颖性"):
        assert misleading not in help_text


def test_planner_instructions_describe_execution_planning_only():
    prompt = chat_protocol._planner_instructions("BASE")
    assert "执行规划" in prompt
    # 既有测试（tests/test_chat_api.py）按「计划模式」分流 planner 回合，必须保留该子串
    assert "计划模式" in prompt
    for misleading in ("选题", "立项", "新颖性"):
        assert misleading not in prompt


def test_chat_stream_plan_usage_message_uses_execution_planning_wording():
    source = (
        Path(__file__).resolve().parents[1]
        / "research_assistant" / "web" / "chat_stream.py"
    ).read_text(encoding="utf-8")
    assert "用法：/plan <请求内容>——执行规划：先给出可执行步骤规划，确认后再执行" in source
    assert "助手先给出计划" not in source
    for misleading in ("选题", "立项", "新颖性"):
        assert misleading not in source


def test_slash_plan_parsing_unchanged():
    assert chat_protocol._split_slash("/plan 做X") == ("plan", "做X")
    assert chat_protocol._split_slash("/plan") == ("plan", "")


def test_idea_brief_research_sprint_line_has_honest_scope():
    prompt = chat_protocol.IDEA_BRIEF_SYSTEM_PROMPT
    sprint_line = next(line for line in prompt.splitlines() if "research_sprint：" in line)
    assert "问题界定" in sprint_line
    assert "证据梳理" in sprint_line
    assert "行动方案" in sprint_line
    assert "不做选题或新颖性判定" in sprint_line


def test_suggest_workflow_reason_matches_sprint_scope():
    workflow_id, reason = chat_protocol.suggest_workflow_from_text("帮我调研这个研究问题")
    assert workflow_id == "research_sprint"
    assert "问题界定" in reason
    assert "证据梳理" in reason
    assert "行动方案" in reason


def test_research_sprint_description_and_steps_unchanged():
    workflow = get_workflow_registry().get_workflow("research_sprint")
    assert workflow.title == "研究问题冲刺"
    assert workflow.description == (
        "问题界定 → 证据梳理 → 行动方案：轻量多 Agent 流程拆解研究子问题、"
        "梳理证据并给出下一步行动计划（不承诺选题或新颖性判定）。"
    )
    assert "不承诺选题或新颖性判定" in workflow.description
    # 步骤定义与依赖关系必须零变化
    assert [s.id for s in workflow.steps] == ["scope", "evidence", "action"]
    assert [s.role for s in workflow.steps] == ["planner", "literature_researcher", "reviewer"]
    assert workflow.steps[0].depends_on == ()
    assert workflow.steps[1].depends_on == ("scope",)
    assert workflow.steps[2].depends_on == ("evidence",)
