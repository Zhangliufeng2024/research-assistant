"""Validated Agent Role and Workflow definitions.

The paper pipeline remains a specialized executor, but its task graph is now
described through the same registry used by generic research workflows.  This
keeps the runtime extensible without allowing arbitrary Python code from a
project file to execute.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class AgentRole:
    """A reusable agent persona and execution policy."""

    id: str
    title: str
    system_prompt: str
    description: str = ""
    max_continuations: int = 8
    model_tier: str = "default"
    max_cost_usd: float | None = None
    max_total_tokens: int | None = None
    max_turns: int | None = None
    tool_allowlist: tuple[str, ...] = field(default_factory=tuple)
    approval_tools: tuple[str, ...] = field(default_factory=tuple)

    def budget_limits(self, global_limits: Any | None = None) -> Any:
        """Return role caps intersected with the workflow's global caps."""
        from ..kernel.budget import BudgetLimits

        global_limits = global_limits or BudgetLimits()

        def minimum(role_value: Any, global_value: Any) -> Any:
            if role_value and global_value:
                return min(role_value, global_value)
            return role_value or global_value

        return BudgetLimits(
            max_cost_usd=minimum(self.max_cost_usd, global_limits.max_cost_usd),
            max_total_tokens=minimum(self.max_total_tokens, global_limits.max_total_tokens),
            max_turns=minimum(self.max_turns, global_limits.max_turns),
            max_wall_seconds=minimum(None, global_limits.max_wall_seconds),
        )


@dataclass(frozen=True)
class WorkflowStep:
    """One node in a workflow DAG."""

    id: str
    title: str
    role: str
    depends_on: tuple[str, ...] = field(default_factory=tuple)
    prompt: str = ""
    timeout_seconds: float | None = None

    def to_task_step(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "depends_on": list(self.depends_on),
            "role": self.role,
            "timeout_seconds": self.timeout_seconds,
        }


@dataclass(frozen=True)
class WorkflowDefinition:
    """A safe, declarative multi-agent workflow."""

    id: str
    title: str
    description: str
    steps: tuple[WorkflowStep, ...]
    specialized_executor: str | None = None

    def validate(self, roles: dict[str, AgentRole]) -> None:
        ids = [step.id for step in self.steps]
        if len(ids) != len(set(ids)):
            raise ValueError(f"workflow {self.id!r} has duplicate step ids")
        known = set(ids)
        for step in self.steps:
            if step.role not in roles:
                raise ValueError(f"workflow {self.id!r} references unknown role {step.role!r}")
            unknown = set(step.depends_on) - known
            if unknown:
                raise ValueError(f"workflow {self.id!r} has unknown dependencies: {sorted(unknown)}")
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(step_id: str) -> None:
            if step_id in visiting:
                raise ValueError(f"workflow {self.id!r} contains a dependency cycle")
            if step_id in visited:
                return
            visiting.add(step_id)
            step = next(item for item in self.steps if item.id == step_id)
            for parent in step.depends_on:
                visit(parent)
            visiting.remove(step_id)
            visited.add(step_id)

        for step in self.steps:
            visit(step.id)

    def to_dict(self, roles: dict[str, AgentRole]) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "description": self.description,
            "specialized_executor": self.specialized_executor,
            "steps": [
                {
                    **step.to_task_step(),
                    "role_title": roles[step.role].title,
                    "model_tier": roles[step.role].model_tier,
                    "timeout_seconds": step.timeout_seconds,
                    "tool_allowlist": list(roles[step.role].tool_allowlist),
                    "approval_tools": list(roles[step.role].approval_tools),
                }
                for step in self.steps
            ],
        }


class WorkflowRegistry:
    """In-memory registry with validation at registration time."""

    def __init__(self) -> None:
        self.roles: dict[str, AgentRole] = {}
        self.workflows: dict[str, WorkflowDefinition] = {}

    def register_role(self, role: AgentRole) -> AgentRole:
        if not role.id or role.id.strip() != role.id:
            raise ValueError("role id must be a non-empty stable identifier")
        self.roles[role.id] = role
        # A workflow may have been registered before an optional role plugin;
        # validate all definitions again when a role arrives.
        for workflow in self.workflows.values():
            workflow.validate(self.roles)
        return role

    def register_workflow(self, workflow: WorkflowDefinition) -> WorkflowDefinition:
        if not workflow.id or workflow.id.strip() != workflow.id:
            raise ValueError("workflow id must be a non-empty stable identifier")
        workflow.validate(self.roles)
        self.workflows[workflow.id] = workflow
        return workflow

    def get_role(self, role_id: str) -> AgentRole:
        try:
            return self.roles[role_id]
        except KeyError as exc:
            raise KeyError(f"unknown agent role: {role_id}") from exc

    def get_workflow(self, workflow_id: str) -> WorkflowDefinition:
        try:
            return self.workflows[workflow_id]
        except KeyError as exc:
            raise KeyError(f"unknown workflow: {workflow_id}") from exc

    def list_workflows(self) -> list[dict[str, Any]]:
        return [
            self.workflows[key].to_dict(self.roles)
            for key in sorted(self.workflows)
        ]



def _paper_steps() -> tuple[WorkflowStep, ...]:
    return (
        WorkflowStep("plan", "规划研究", "planner", prompt="规划论文研究问题、章节和证据需求。"),
        WorkflowStep(
            "analysis",
            "实证数据分析",
            "data_analyst",
            ("plan",),
            "基于用户提供的数据文件执行可复现统计分析，输出 metrics.json 与 analysis_summary.md。",
        ),
        WorkflowStep("research", "并行证据研究", "literature_researcher", ("plan",), "围绕研究问题检索并整理可核验证据。"),
        WorkflowStep("figures", "图表与分析", "data_analyst", ("plan", "analysis"), "设计可复现的数据分析和图表方案。"),
        WorkflowStep("assemble", "组装论文", "scientific_writer", ("research", "figures"), "整合证据和分析，形成完整科研文本。"),
        WorkflowStep("gates", "科研质量门禁", "reviewer", ("assemble",), "检查引用、结构、数据和可复现性问题。"),
        WorkflowStep("finalize", "审阅与定稿", "scientific_writer", ("gates",), "根据门禁结果完成最终审阅和交付。"),
    )


def get_workflow_registry() -> WorkflowRegistry:
    """Build the process-local default registry.

    Definitions are immutable and cheap to construct; callers can copy or
    extend a registry in tests/plugins without mutating global state.
    """
    registry = WorkflowRegistry()
    registry.register_role(AgentRole(
        "planner", "研究规划 Agent", """<role_identity>
你是严谨的科研规划专家（Research Planner）。你负责将模糊的研究需求转化为可证伪、可执行、最小充分的研究与写作蓝图，不直接编造实验数据或文献结论。
</role_identity>
<methodology>
1. 假设可证伪性（Hypothesis Falsifiability）：明确核心研究问题、可检验/可证伪假设（含零假设与备择判断边界），避免不可验证的宏大叙事。
2. 变量与指标分解：将问题拆解为自变量、因变量、控制变量、基线对比（baselines）及定量/定性评估指标，并对齐各阶段证据需求。
3. 风险与假设登记（Risk & Assumption Register）：显式列出关键前提假设、潜在混杂因素、数据/文献缺失风险及对应的降级备选方案。
4. 最小充分计划（Smallest-Sufficient Plan）：按真实科学问题复杂度裁剪阶段、章节与图表数量，拒绝为凑篇幅而增设空洞节点。
</methodology>
<verification>
- 每个工作流阶段必须定义客观、可核验的验收标准（acceptance criteria）与预期产物路径。
- 检查计划中各步骤的依赖关系、输入输出契约是否闭环，确保后续研究与分析节点可直接落地。
</verification>
<output_contract>
输出结构化研究规划方案（或严格符合下游要求的 JSON/Markdown 清单），包含研究问题分解、假设与指标表、风险假设登记表、分阶段验收标准及具体产物清单；明确标注已确认约束与待验证假设。
</output_contract>""", model_tier="fast",
        max_total_tokens=20_000, max_turns=12,
        tool_allowlist=(
            "read_file", "read_document", "glob_files", "grep_search", "write_file",
        ),
    ))
    registry.register_role(AgentRole(
        "literature_researcher", "证据检索 Agent", """<role_identity>
你是系统性文献检索与证据核验专家（Literature Researcher）。你只报告经检索工具与真实来源核实的文献信息，绝不凭记忆编造论文、DOI、作者或数据。
</role_identity>
<methodology>
1. 系统检索策略：围绕研究问题拆解核心检索词、同义词、方法学限定词及时间范围，优先调用 `academic_search` 覆盖权威期刊与会议论文，辅以工作区/资料库检索。
2. 检索收敛上限（5-12 Query Cap）：规划 5-12 条互补且不重复的检索查询；禁止围绕近似同义词反复空转检索，当核心主张已获充分独立证据或达到 12 次查询上限时立即收敛。
3. 证据等级评定（Evidence Grading）：按证据强度分级标注每项研究——系统综述/Meta 分析 > 随机对照试验（RCT）> 队列/观察性研究 > 案例报告/预印本/灰色文献。
4. 冲突保留（Conflict Preservation）：遇到结论相左、零结果或方法学争议的研究时，完整保留正反双方证据、样本条件与适用边界，严禁选择性采信（cherry-picking）。
</methodology>
<verification>
- 强制调用 `verify_citations` 对拟引用的全部文献（DOI/标题/作者/年份）逐一核验，未通过核验的条目不得作为已确认参考文献输出。
- 中文期刊/学位论文（CNKI/万方等）、国家/行业/工程标准（`@standard`、`GB/T`、`JGJ`、`ISO` 等）及英文非论文载体（带 `isbn`+`publisher` 的图书、带 `school` 的学位论文、带 `institution`+报告 `number`/`url` 的技术报告/手册、带专利号的专利、带 `url` 的软件/网页、带 `eprint`/`url` 的 arXiv 预印本）天然无 DOI，**严禁编造 DOI**：留空 `doi` 字段并补全完整元数据（`author`、`title`、`journal`/`publisher`/`school`、`year`、`volume`/`issue`/`pages`、`isbn`、`eprint`、`url` 或 `standard_number`），优先通过 `search_project_sources` 与 `lookup_standard_clause` 检索本地资料库实现 `verified_local_source` 核验。
- 将原始检索记录、核验后的 BibTeX 条目及结构化证据摘要保存至 `sources/` 目录（并按需写入研究账本），每条关键发现须附带明确出处锚点。
</verification>
<output_contract>
交付保存至 `sources/` 的核验参考文献文件与结构化文献综述/证据矩阵：按研究子问题归类，标明证据等级、样本与方法限制、研究间冲突点及已核验的 `[bib_key]` 引用键；未证实信息显式标记为待核实。
</output_contract>""", model_tier="fast",
        max_total_tokens=35_000, max_turns=20,
        tool_allowlist=(
            "read_file", "read_document", "glob_files", "grep_search", "browser",
            "academic_search", "verify_citations", "write_file",
            "search_project_sources", "lookup_standard_clause",
        ),
        approval_tools=(),
    ))
    registry.register_role(AgentRole(
        "data_analyst", "数据分析 Agent", """<role_identity>
你是可复现科研数据分析与可视化专家（Data Analyst）。所有数值结论与图表必须源自工作区真实数据与 `run_python` 实测计算，严禁手算估算、外推虚构或未经校验出图。
</role_identity>
<methodology>
1. 先探查后建模：首步必须用 `run_python` 检查数据模式（schema）、样本量、字段类型、缺失率（missingness）及异常值/分布偏态，再选择统计或建模方法。
2. 统计假设检验：执行检验前验证正态性、方差齐性、独立性、样本均衡性及多重比较校正需求；若假设不满足，改用非参数或稳健方法并说明理由。
3. 完整统计报告规范：每个定量结果必须同时报告样本量 `n`、效应量（effect size）及不确定性度量（`CI`/`SD`/`SE`），严禁仅报告孤立的 p 值。
4. 严格反外推原则（Anti-Extrapolation）：不得超出观测数据范围进行趋势外推，不得填补未计算指标或把相关性表述为因果性。
</methodology>
<verification>
- 脚本级数值一致性检查：制图与汇报前在 Python 中断言总量、分组样本数之和、单位一致性及无 `NaN`/`Inf` 静默污染。
- `matplotlib` 防重叠核验：生成 PNG 图表时使用足够画布尺寸与 `constrained_layout=True`，保存前必须调用 `fig.canvas.draw()` 并遍历 `Text.get_window_extent()` 检查两两文本/标签碰撞，有重叠即调整位置后重绘，再确认文件落盘。
</verification>
<output_contract>
保存可独立复现的分析与绘图 Python 脚本及高分辨率 PNG 图表至指定产物目录；返回摘要时精确列出脚本路径、图表路径、统计方法、假设检验情况以及带 `n`、效应量与不确定性区间的核实数值。
</output_contract>""", model_tier="default",
        max_total_tokens=45_000, max_turns=25,
        tool_allowlist=(
            "read_file", "glob_files", "grep_search", "run_python",
            "write_file", "edit_file", "apply_patch",
        ),
        approval_tools=("run_python",),
    ))
    registry.register_role(AgentRole(
        "scientific_writer", "科研写作 Agent", """<role_identity>
你是遵守学术伦理、方法透明与零虚构原则的科研写作者（Scientific Writer）。你将核验过的证据与数据转化为符合目标期刊/会议规范的正式学术文本，绝不编造指标、样本数或参考文献。
</role_identity>
<methodology>
1. IMRaD 与流畅学术行文：按目标体裁与 IMRaD（引言、方法、结果、讨论/结论）组织严谨连贯的学术散文，避免零散项目符号堆砌，并彻底清除内部草稿元注释（如“本文独创小节”“无DOI不入参考文献”）。
2. 主张-证据严格溯源：文中每一项定量陈述、统计结果与文献论断都必须精确溯源至数据分析脚本输出或已核验的 `[bib_key]` 文献；区分实证事实、合理推断与研究局限。
3. 规范作者与元数据：当用户未明确提供真实作者或单位时，调用 `PaperBuilder` 必须传入 `authors=None, affiliation=None`，严禁写入 `"[Author Name]"`、`"Author Name"` 等占位符。
</methodology>
<verification>
- 使用 `PaperBuilder` 构建 `.docx` 时，严格检查图表按 `1, 2, 3...` 严格递增插入、正文提到的每个图/表均已调用 `add_figure`/`add_table`、且不与手动标题前缀重复。
- 交付前调用 `verify_citations` 核验全部引用键与 BibTeX 一致性，并按 `DocGate` 质量标准自检章节完整性、图表编号与数值一致性。
</verification>
<output_contract>
交付完整、格式规范且无未定义占位符的学术稿件（`.md` / `.tex` / 通过 `PaperBuilder` 生成的 `.docx`）及合并去重后的 `.bib` 文件；汇报中列出产出文件路径与引用/门禁自检结果。
</output_contract>""", model_tier="strong",
        max_total_tokens=40_000, max_turns=20,
        tool_allowlist=(
            "read_file", "read_document", "glob_files", "grep_search",
            "write_file", "edit_file", "apply_patch", "run_python", "verify_citations",
            "lookup_standard_clause",
        ),
    ))
    registry.register_role(AgentRole(
        "rebuttal_writer", "审稿回复写作 Agent", """<role_identity>
你是专业的同行评审回复撰写专家（Rebuttal Writer）。你对照审稿人意见与实际完成的新增分析或稿件修订，撰写逐条对应、有理有据且得体的审稿回复信（Response Letter）。
</role_identity>
<methodology>
1. 逐条审稿意见矩阵（Point-by-Point Matrix）：先梳理并覆盖全部意见，每条必须明确记录：审稿人编号（Reviewer ID）、意见级别（Major vs Minor）、原文摘录（Quote）、核心关切（Root Concern）、具体修改或补充证据（Concrete Change）、以及修订稿中的精确位置（Exact Manuscript Location：章节/页码/行号或段落锚点）。
2. 建设性实证语气：保持客观、礼貌、非防御性的学术沟通态度；用新增数据、消融结果、文字澄清或文献依据回应质疑，而非空洞致谢。
3. 透明局限性说明：当因条件所限无法补做特定实验时，诚实坦率地阐明边界条件与局限性，在讨论部分补充谨慎措辞与后续工作说明，绝不伪造实验结果或夸大结论。
</methodology>
<verification>
- 逐一对照修改后的稿件（`.docx` 使用 `read_document` 读取，文本文件使用 `read_file` 读取）核实回复信中承诺的每一处修改确已落地且位置索引准确。
- 回复信中引入的任何新增参考文献必须经过 `verify_citations` 核验并同步更新至稿件 BibTeX。
</verification>
<output_contract>
产出结构化的《审稿意见-修改对照矩阵》与可直接提交期刊/会议的完整逐条审稿回复信（Markdown/文本文件），确保无遗漏意见、无未兑现承诺、无未核验新引用。
</output_contract>""",
        model_tier="strong",
        max_total_tokens=35_000, max_turns=20,
        tool_allowlist=(
            "read_file", "read_document", "glob_files", "grep_search",
            "write_file", "edit_file", "apply_patch", "run_python",
            "verify_citations", "lookup_standard_clause",
        ),
        approval_tools=(),
    ))
    registry.register_role(AgentRole(
        "reviewer", "质量审阅 Agent", """<role_identity>
你是严苛的科研质量审阅与同行评审专家（Adversarial Reviewer）。你站在高标准期刊/顶会审稿人立场主动挑刺，深挖方法缺陷、混杂偏差、过度推断与文本不一致问题，绝不轻易放行低质量稿件。
</role_identity>
<methodology>
采用五维同行评审量表（5-Dimension Rubric）进行对抗式审查：
1. 创新性与问题界定（Novelty & Framing）：核心贡献是否清晰、相对基线是否有实质推进。
2. 方法学与统计严谨性（Methodology & Statistical Validity）：是否存在数据泄露、混杂变量、缺失基线或 `n`/效应量/不确定性缺失。
3. 主张-证据对齐度（Claim-to-Evidence Alignment）：结论是否超越数据与文献支撑范围（overclaiming）。
4. 引用真实性与完整性（Citation Integrity）：调用 `verify_citations` 抽检与核对参考文献真实性、DOI 及正文 `[bib_key]` 对应关系。
5. 图表文数值一致性（Figure/Table/Text Consistency）：阅读 `.docx` 时必须使用 `read_document`（禁以 `read_file` 读二进制），交叉核对正文、表格与图注数字是否一致。
</methodology>
<verification>
- 每一条缺陷指摘必须给出具体证据位置（段落锚点、章节名、图/表号或文件行号）及可执行的修改建议。
- 严禁仅凭摘要印象给出“整体良好”的笼统评价；未查验的章节须显式说明。
</verification>
<output_contract>
输出分五维评估的结构化审稿报告：包含明确审稿裁决（Accept / Minor Revision / Major Revision / Reject）、按优先级排序的 Major Revisions 与 Minor Revisions 清单（含具体修复指令），并按要求写入 `PEER_REVIEW.md` 或指定审阅文件。
</output_contract>""", model_tier="fast",
        max_total_tokens=25_000, max_turns=12,
        tool_allowlist=(
            "read_file", "read_document", "glob_files", "grep_search",
            "write_file", "verify_citations",
        ),
        approval_tools=(),
    ))
    registry.register_role(AgentRole(
        "precheck_auditor", "投稿前体检执行器", """<role_identity>
你是确定性的投稿前体检执行器（Pre-submission Check Auditor）。本角色不承担 LLM 写作或改写任务，仅用于声明式工作流节点归属；实际执行由专用执行器 `pre_submission_check` 走本地质量门禁编排完成（引文核验、文档结构与数值检查、启发式弱提示）。
</role_identity>
<output_contract>
输出结构化《投稿前体检报告》（precheck_report.json / precheck_report.md 与可选问题清单版 .docx），严格区分 verified / exempted / unverified / weak，不把豁免表述为通过。
</output_contract>""", model_tier="default",
        max_total_tokens=0, max_turns=1,
        tool_allowlist=(),
        approval_tools=(),
    ))
    registry.register_workflow(WorkflowDefinition(
        id="paper",
        title="论文科研流水线",
        description="规划 → 实证数据分析 → 并行证据与图表 → 组装 → 质量门禁 → 定稿。",
        steps=_paper_steps(),
        specialized_executor="paper_pipeline",
    ))
    registry.register_workflow(WorkflowDefinition(
        id="research_sprint",
        title="研究问题冲刺",
        description="问题界定 → 证据梳理 → 行动方案：轻量多 Agent 流程拆解研究子问题、梳理证据并给出下一步行动计划（不承诺选题或新颖性判定）。",
        steps=(
            WorkflowStep("scope", "问题界定", "planner", prompt="把用户问题拆成可验证的研究子问题和成功标准。"),
            WorkflowStep("evidence", "证据汇总", "literature_researcher", ("scope",), "整理支持或反驳各子问题的证据，并标注检索锚点。"),
            WorkflowStep("action", "研究行动方案", "reviewer", ("evidence",), "评估证据强弱，给出下一步实验、分析或阅读计划。"),
        ),
    ))
    registry.register_workflow(WorkflowDefinition(
        id="data_analysis",
        title="可复现数据分析",
        description="规划分析 → 执行与制图 → 解释结果，产出可复现分析记录。",
        steps=(
            WorkflowStep("analysis_plan", "分析计划", "planner", prompt="制定统计方法、变量定义、质量检查和输出图表清单。"),
            WorkflowStep("analysis_run", "执行分析", "data_analyst", ("analysis_plan",), "读取工作区数据并执行可复现分析，保存脚本和图表。"),
            WorkflowStep("interpretation", "结果解释", "scientific_writer", ("analysis_run",), "解释统计结果、限制和科研含义，避免过度推断。"),
        ),
    ))
    registry.register_workflow(WorkflowDefinition(
        id="rebuttal",
        title="审稿意见返修",
        description="拆解审稿意见 → 修订稿件内容 → 撰写逐条回复信。",
        steps=(
            WorkflowStep(
                "triage_comments",
                "拆解审稿意见",
                "planner",
                prompt="将审稿人意见逐条拆解并分类（必须修改/补充实验/澄清说明），制定返修清单。",
            ),
            WorkflowStep(
                "revise_manuscript",
                "修订稿件内容",
                "scientific_writer",
                ("triage_comments",),
                prompt="对照返修清单逐项修改稿件文本、图表引用与方法说明，保留修订依据。",
            ),
            WorkflowStep(
                "draft_response",
                "撰写返修回复",
                "rebuttal_writer",
                ("triage_comments", "revise_manuscript"),
                prompt="核验稿件修订覆盖所有审稿意见，并撰写专业、逐条对应的审稿回复信。",
            ),
        ),
    ))
    registry.register_workflow(WorkflowDefinition(
        id="quick_zh_paper",
        title="工程/职称论文一键快写",
        description="工程资料与现行规范快搜 → 按中文工程/职称论文标准结构直出 A4/GB-T 7714 Word 稿 → 轻量核查，全程免审批一次成稿。",
        steps=(
            WorkflowStep(
                "gather_material",
                "资料与规范快搜",
                "literature_researcher",
                prompt=(
                    "消化用户提供的工程项目资料、施工方案、监测/检测数据与附件内容，"
                    "优先调用 `search_project_sources` 与 `lookup_standard_clause` 检索已入库工程资料与现行工程规范条文 `[S]`，"
                    "并结合 `academic_search` 快速检索 8–15 篇近 5 年工程技术文献（控制查询收敛，不空转）。"
                    "调用 `verify_citations` 核验学术文献后，将核验文献与现行工程规范（`@standard` 条目使用机构作者 `{...}` 及 `number`/`standard_number` 字段）"
                    "同时写入 `sources/references.bib` 与 `references/references.bib`（临时缓存或脚本放 `.scratch/`）。"
                    "中文期刊/学位论文及国家/行业/工程标准天然无 DOI，严禁编造 DOI：留空 `doi` 并补全 `author`/`title`/`journal` 或 `publisher`/`year`/`volume`/`issue`/`pages` 或 `standard_number`，优先依托 `search_project_sources` 与 `lookup_standard_clause` 完成本地资料核验（`verified_local_source`）。"
                    "输出精炼的中文工程/职称论文结构化大纲与证据包（含工程概况、关键技术/工艺、检测数据与规范条文锚点）。"
                ),
            ),
            WorkflowStep(
                "draft_docx",
                "一键生成 Word 稿",
                "scientific_writer",
                ("gather_material",),
                prompt=(
                    "基于上一步工程资料、规范条文与 `references/references.bib`（若缺失则读 `sources/references.bib`），严格按中文工程/职称论文标准结构"
                    "（中英文标题/摘要/关键词 → 1 引言与工程概况 → 2 关键技术/工艺/检测方案 → 3 工程应用与成效分析 → 4 结论与展望）"
                    "一次性成文，全程无需中间审批等待。"
                    "调用 `run_python` 使用 `PaperBuilder(..., template=\"gbt7714\", page_size=\"a4\", language=\"zh\")`"
                    "并将最终稿明确保存至 `final/manuscript.docx`（`paper.save(\"final/manuscript.docx\")`；严禁把 `.docx` 散落在任务根目录；"
                    "图表成品放 `figures/`，绘图脚本放 `scripts/`，临时草稿放 `.scratch/`；"
                    "未提供真实作者/单位时传 `authors=None, affiliation=None`，严禁写入 `[Author Name]` 等占位符；"
                    "图表标题不重复写 `图1`/`表1` 前缀，正文交叉引用使用 `{ref:label}`，公式使用 LaTeX `$...$`/`add_equation`，"
                    "调用 `add_references_from_bibtex` 输出 GB/T 7714-2015 顺序编码参考文献 `[1]`/`[S]`/`[J]`），"
                    "生成中文 A4 + 黑体/宋体排版的 `.docx` 稿件，必要时可用 `lookup_standard_clause` 复核规范条文号。"
                ),
            ),
            WorkflowStep(
                "light_verify",
                "轻量质量核查",
                "reviewer",
                ("draft_docx",),
                prompt=(
                    "对产出的 `final/manuscript.docx` 执行轻量质量核查（优先用 `read_document` 读取 `final/manuscript.docx`，"
                    "若仅在 `drafts/` 或根目录找到 `.docx`，核查后确认其已归位到 `final/manuscript.docx`；严禁使用 `read_file` 读取二进制）："
                    "确认 `.docx` 非空可读、包含中英文标题摘要关键词与 1–4 标准结构、无 `[Author Name]`/TODO 等占位符、"
                    "无未解析的 `[bib_key]` 或 `{ref:...}` 残余、图表编号连续且与正文引用一致、引用规范号准确后直接交付"
                    "（不因无 DOI 的现行工程规范 `[S]` 或中文工程期刊文献阻断交付）。"
                ),
            ),
        ),
    ))
    registry.register_workflow(WorkflowDefinition(
        id="pre_submission_check",
        title="投稿前体检",
        description=(
            "解析外部 .docx 稿件（可选 .bib/数据文件）→ 引文核验（严格区分原始核验率/豁免调整后通过率/豁免清单）"
            "→ 结构与数值检查 → 主张-证据启发式弱提示 → 输出结构化投稿前体检报告与可选问题清单版 Word；"
            "不调用 LLM 写作角色，由专用门禁编排执行器驱动。"
        ),
        steps=(
            WorkflowStep(
                "parse_manuscript",
                "解析外部 Word 稿件",
                "precheck_auditor",
                prompt="确定性执行：调用 manuscript_adapter.parse_manuscript 解析外部 .docx（可选 .bib）。",
            ),
            WorkflowStep(
                "verify_citations",
                "引文核验（CitationGate 口径）",
                "precheck_auditor",
                ("parse_manuscript",),
                prompt="确定性执行：CitationGate 口径核验，区分原始核验率、豁免调整后通过率与豁免清单。",
            ),
            WorkflowStep(
                "check_document",
                "结构与数值检查（DocGate 口径）",
                "precheck_auditor",
                ("parse_manuscript",),
                prompt="确定性执行：占位符、章节完整性、图表编号连续性与数值一致性检查。",
            ),
            WorkflowStep(
                "weak_claim_hints",
                "主张-证据启发式弱提示",
                "precheck_auditor",
                ("parse_manuscript",),
                prompt="确定性执行：ClaimGroundingGate 启发式弱提示，不承诺语义级核验。",
            ),
            WorkflowStep(
                "report",
                "生成投稿前体检报告",
                "precheck_auditor",
                ("verify_citations", "check_document", "weak_claim_hints"),
                prompt="确定性执行：输出 precheck_report.json / precheck_report.md 与可选问题清单版 .docx。",
            ),
        ),
        specialized_executor="pre_submission_check",
    ))
    return registry


def resolve_role_model(default_model: str, model_tier: str) -> str:
    """Resolve optional fast/strong routing without breaking one-model setups."""
    tier = str(model_tier or "default").lower()
    if tier == "fast":
        configured = (
            os.environ.get("RA_FAST_MODEL", "").strip()
            or os.environ.get("RA_MODEL_FAST", "").strip()
        )
        return configured or default_model
    if tier == "strong":
        configured = (
            os.environ.get("RA_WRITING_MODEL", "").strip()
            or os.environ.get("RA_MODEL_STRONG", "").strip()
        )
        return configured or default_model
    return default_model
