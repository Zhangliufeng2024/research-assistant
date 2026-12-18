"""Generate ``docs/Research_Assistant_使用说明与功能手册_<version>.docx``.

Rebuilds the comprehensive Chinese desktop user & configuration manual for
Research Assistant (version aligned with ``research_assistant.__version__``)
with structured tables, callouts, and code blocks.
"""

from __future__ import annotations

import re
from pathlib import Path

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor

REPO_ROOT = Path(__file__).resolve().parents[1]


def _resolve_app_version() -> str:
    init_py = (REPO_ROOT / "research_assistant" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'(?m)^__version__\s*=\s*"([^"]+)"', init_py)
    if not match:
        raise RuntimeError("Unable to resolve __version__ from research_assistant/__init__.py")
    return match.group(1)


APP_VERSION = _resolve_app_version()
OUTPUT_DOCX = REPO_ROOT / "docs" / f"Research_Assistant_使用说明与功能手册_{APP_VERSION}.docx"

FONT_CN = "Microsoft YaHei"
FONT_MONO = "Consolas"
NAVY = RGBColor(0x1B, 0x36, 0x5D)
SLATE = RGBColor(0x2F, 0x55, 0x97)
INK = RGBColor(0x22, 0x22, 0x22)
MUTED = RGBColor(0x55, 0x55, 0x55)


def _set_cell_shading(cell, hex_color: str) -> None:
    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{hex_color}"/>')
    cell._tc.get_or_add_tcPr().append(shading)


def _set_cell_margins(cell, top: int = 80, bottom: int = 80, left: int = 120, right: int = 120) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


def _set_table_borders(table, color: str = "D0D7DE") -> None:
    tbl_pr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="6" w:space="0" w:color="{color}"/>'
        f'<w:bottom w:val="single" w:sz="6" w:space="0" w:color="{color}"/>'
        f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="{color}"/>'
        f'<w:left w:val="none"/><w:right w:val="none"/><w:insideV w:val="none"/>'
        f"</w:tblBorders>"
    )
    tbl_pr.append(borders)


def _format_run(run, *, size: int = 10, bold: bool = False, color: RGBColor = INK, font: str = FONT_CN) -> None:
    run.font.name = font
    run.font.size = Pt(size)
    run.bold = bold
    run.font.color.rgb = color
    r_pr = run._element.get_or_add_rPr()
    r_fonts = r_pr.rFonts
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.insert(0, r_fonts)
    r_fonts.set(qn("w:eastAsia"), font)


def _init_styles(doc: Document) -> None:
    sec = doc.sections[0]
    sec.top_margin = Cm(2.2)
    sec.bottom_margin = Cm(2.2)
    sec.left_margin = Cm(2.3)
    sec.right_margin = Cm(2.3)

    normal = doc.styles["Normal"]
    normal.font.name = FONT_CN
    normal.font.size = Pt(10.5)
    normal.font.color.rgb = INK
    normal.paragraph_format.space_after = Pt(5)
    normal.paragraph_format.line_spacing = 1.25

    for lvl, size, col in (("Heading 1", 16, NAVY), ("Heading 2", 13, SLATE), ("Heading 3", 11, NAVY)):
        st = doc.styles[lvl]
        st.font.name = FONT_CN
        st.font.size = Pt(size)
        st.font.bold = True
        st.font.color.rgb = col
        st.paragraph_format.space_before = Pt(12 if lvl == "Heading 1" else 8)
        st.paragraph_format.space_after = Pt(4)


def _h1(doc: Document, text: str) -> None:
    p = doc.add_heading(text, level=1)
    for r in p.runs:
        _format_run(r, size=16, bold=True, color=NAVY)


def _h2(doc: Document, text: str) -> None:
    p = doc.add_heading(text, level=2)
    for r in p.runs:
        _format_run(r, size=13, bold=True, color=SLATE)


def _p(doc: Document, text: str, *, bold_prefix: str = "") -> None:
    p = doc.add_paragraph()
    if bold_prefix:
        r0 = p.add_run(bold_prefix)
        _format_run(r0, size=10, bold=True, color=INK)
    r1 = p.add_run(text)
    _format_run(r1, size=10, bold=False, color=INK)


def _bullets(doc: Document, items: list[tuple[str, str]]) -> None:
    for head, body in items:
        p = doc.add_paragraph(style="List Bullet")
        p.paragraph_format.space_after = Pt(3)
        if head:
            r0 = p.add_run(head)
            _format_run(r0, size=10, bold=True, color=INK)
        r1 = p.add_run(body)
        _format_run(r1, size=10, bold=False, color=INK)


def _callout(doc: Document, title: str, body: str, fill: str = "EEF4FB") -> None:
    tbl = doc.add_table(rows=1, cols=1)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    cell = tbl.cell(0, 0)
    _set_cell_shading(cell, fill)
    _set_cell_margins(cell, top=100, bottom=100, left=160, right=140)
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(2)
    r0 = p.add_run(f"{title}：")
    _format_run(r0, size=10, bold=True, color=NAVY)
    r1 = p.add_run(body)
    _format_run(r1, size=10, bold=False, color=INK)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)


def _code(doc: Document, code_text: str) -> None:
    tbl = doc.add_table(rows=1, cols=1)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    cell = tbl.cell(0, 0)
    _set_cell_shading(cell, "F6F8FA")
    _set_cell_margins(cell, top=90, bottom=90, left=140, right=140)
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.line_spacing = 1.15
    r = p.add_run(code_text.strip())
    _format_run(r, size=9, bold=False, color=INK, font=FONT_MONO)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)


def _table(doc: Document, headers: list[str], rows: list[list[str]]) -> None:
    tbl = doc.add_table(rows=len(rows) + 1, cols=len(headers))
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(tbl)
    for j, h in enumerate(headers):
        cell = tbl.rows[0].cells[j]
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _set_cell_shading(cell, "1B365D")
        _set_cell_margins(cell)
        p = cell.paragraphs[0]
        p.paragraph_format.space_after = Pt(0)
        r = p.add_run(h)
        _format_run(r, size=9, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))
    for i, row in enumerate(rows, start=1):
        bg = "F8FAFC" if i % 2 == 0 else "FFFFFF"
        for j, val in enumerate(row):
            cell = tbl.rows[i].cells[j]
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            _set_cell_shading(cell, bg)
            _set_cell_margins(cell)
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.15
            r = p.add_run(val)
            _format_run(r, size=9, bold=(j == 0), color=INK)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)


def _add_cover(doc: Document) -> None:
    for size, text, color, space in (
        (13, "科研工作平台 · 用户手册与配置指南", SLATE, 6),
        (26, "Research Assistant", NAVY, 4),
        (15, "使用说明与全场景配置手册（Windows 桌面版）", NAVY, 12),
        (
            11,
            f"适用于 {APP_VERSION} 安装包（ResearchAssistant_setup_{APP_VERSION}.exe）与绿色版（ResearchAssistant.exe）",
            MUTED,
            24,
        ),
    ):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p.paragraph_format.space_after = Pt(space)
        r = p.add_run(text)
        _format_run(r, size=size, bold=(size >= 15), color=color)

    _p(
        doc,
        f"本手册面向科研人员、研究生、工程技术人员与实验室管理员，以 Research Assistant {APP_VERSION} 当前实装能力为准，"
        "系统覆盖安装部署、模型与学术检索配置、Word (.docx) 主交付与审修、三工作面操作路径、声明式工作流、投稿前体检、Zotero/OA 与工程规范库、审稿返修（Rebuttal）以及安全排障指南。",
    )
    _p(doc, f"更新日期：2026 年 12 月 18 日    |    适用版本：{APP_VERSION}")
    doc.add_page_break()


def _add_chapters_1_to_4(doc: Document) -> None:
    _h1(doc, "目录与阅读导航")
    _p(doc, "建议首次使用的读者优先阅读第 2–4 章完成安装、模型配置与 10 分钟首轮检查，再按科研场景查阅第 5–14 章。")
    _table(
        doc,
        ["章节范围", "核心内容", "适用人群"],
        [
            ["第 1–2 章", f"产品定位、{APP_VERSION} 核心能力、安装包/绿色版启动与工作区切换", "所有新用户"],
            ["第 3 章（重点）", "GUI 四标签页配置、主流模型预设、自定义模型单价、学术检索与 MCP 扩展", "首次配置与调优必读"],
            ["第 4–6 章", "三工作面界面、10 分钟验收、对话工作台、Slash 命令、Word 论文流水线与多 Agent 工作流", "日常科研与论文写作"],
            ["第 7–11 章", "浏览器自动化、Zotero/OA 与工程规范库、审稿返修（Rebuttal）、记忆系统、执行隔离与 Track Changes 审阅", "深度科研与团队协作"],
            ["第 12–14 章 & 附录", "REST/Python API、日志目录、排障清单、安全合规基线与完整 .env 模板", "开发者与排障维护"],
        ],
    )

    _h1(doc, f"1. 产品定位与 {APP_VERSION} 核心能力")
    _p(
        doc,
        "Research Assistant 是一个以工作区为边界的本地优先 AI 科研与写作平台，以 Word (.docx) 为核心学术交付形态："
        "既能作为交互式科研协作者分析数据、检索核验文献、读取 Word 批注并绘制出版级图表，"
        "也能调度多阶段 Word 论文流水线与声明式多 Agent 工作流（早期实验性动态 Python 工作流已归档至 archive/dynamic-workflow-v3.10.2 分支），"
        "并把参考资料、工程规范条款、Rebuttal 返修矩阵、分析运行与版本变更沉淀为可审计资产。",
    )
    _table(
        doc,
        ["能力模块", "核心特性", "刚性保障机制"],
        [
            ["对话工作台", "流式回复、附件与 Word 批注分析、@ 资料引用、工具卡片、运行中引导（Steer）、真·重发；对话页空白首屏与任务页顶部三张快捷卡片随 sci_en / cn_eng 切换（sci_en：生成科研初稿/投稿前体检/审稿返修；cn_eng：职称论文快写/工程稿件体检/数据分析与制图；未设画像默认 sci_en），仅打开对应任务模板并预填默认配置", "4000 帧环形缓冲断线补播、120s 危险操作审批门"],
            ["Word 论文流水线", "规划 → 实证分析（analysis 入任务 DAG，任务详情展示脚本快照/输入哈希/核心指标）→ 并发文献检索与图表 → Word (.docx)+OMML+CSL 组装 → Track Changes 审修定稿；paper 模板可挂接数据/文档附件", "CitationGate + ClaimGroundingGate + DocGate（含数据-文本数值一致性检查）"],
            ["多 Agent 与技能", "6 个深度科研角色 + 1 个确定性体检角色 precheck_auditor（不承担 LLM 写作）；6 个声明式工作流（含 quick_zh_paper 工程师向导、pre_submission_check 投稿前体检）；13 项渐进式技能（含计算机/土木/环境工程专属技能，<available_skills> 自动发现）；支持自定义 Skill 与 stdio MCP", "四级科研认识论标注、保留文献分歧、持久化 Python 内核与图表视觉自检"],
            ["资料库、Zotero/OA 与 Rebuttal", "中文文献 .ris/.bib 批量导入与资料库 .bib/.ris 一键导出、Zotero 只读同步、OA PDF 抓取、工程规范条款库（lookup_standard_clause）、持久化 Rebuttal 审稿返修矩阵（审稿意见文件导入、Response_Letter.docx 导出、原稿 vs 修订稿 Track Changes 导出）", "safe_resolve 路径围栏 + 自定义模型单价核算 + 研究包安全导出（剔除密钥）"],
        ],
    )

    _h1(doc, "2. 安装、启动与工作区管理")
    _h2(doc, f"2.1 使用 {APP_VERSION} 安装包（推荐）")
    _bullets(
        doc,
        [
            ("运行安装向导：", f"双击 ResearchAssistant_setup_{APP_VERSION}.exe，按提示选择安装目录并可勾选桌面快捷方式。"),
            ("内置完整环境：", "解释器与 numpy、pandas、scipy、matplotlib、python-docx 等科学库均已打包，无需本机单独安装 Python。"),
            ("WebView2 运行时：", "Windows 11 默认内置 Edge WebView2；若缺失，首次启动会弹出微软官方下载指引。"),
        ],
    )
    _h2(doc, "2.2 免安装绿色版与源码启动")
    _table(
        doc,
        ["启动方式", "操作方法", "注意事项"],
        [
            ["免安装绿色版", "进入 dist\\ResearchAssistant\\ 双击 ResearchAssistant.exe", "必须保持同级 _internal\\ 文件夹完整，勿单独移动 .exe"],
            ["指定目录启动", "命令行执行 ResearchAssistant.exe \"D:\\MyProject\"", "适合为不同课题创建独立工作区快捷方式"],
            ["源码 / CLI 启动", "安装依赖后执行 research-assistant-desktop 或 CLI", "开发态可直接运行系统 Python 与 pytest"],
        ],
    )
    _h2(doc, "2.3 工作区（Workspace）规则与双体系隔离（sci_en vs cn_eng）")
    _p(
        doc,
        "首次启动会自动创建默认工作区（通常在「文档\\研究助手」）。建议按科研课题建立独立工作区，互不干扰。"
        "点击左上角工作区胶囊或进入设置页可随时切换；桌面端将历史工作区记忆保存在 %APPDATA%\\ResearchAssistant\\desktop.json。",
    )
    _p(
        doc,
        "同一平台支持两套按工作区隔离的学术体系，配置保存于 <工作区>\\.ra\\workspace_profile.json（也可用环境变量 RA_DEFAULT_PROFILE 指定；"
        "未配置的工作区保持向后兼容默认模式）。用户可通过侧栏体系徽标、空白新会话快捷选择器或工作区弹窗（PUT /api/workspace/profile）随时切换：",
    )
    _table(
        doc,
        ["体系标识", "工作流与技能边界", "默认版式与检索策略", "CitationGate 豁免上限"],
        [
            [
                "国际学术系统（sci_en）",
                "隐藏 quick_zh_paper 与国内基金技能（research-grants）；paper 模板支持直接挂接数据附件",
                "默认英文 IMRaD / IEEE·APA·Nature·Springer CSL；优先 8 个国际源 + Zotero / OA",
                "总豁免上限收紧至 15%（非 DOI 载体 25%）",
            ],
            [
                "中文工程与学术系统（cn_eng）",
                "置顶 quick_zh_paper 并保留全部 13 个内置技能",
                "默认中文 A4 + GB/T 7714-2015；突出本地中文文献与工程规范库（verified_local_source）导入核验",
                "总豁免上限 75%（非 DOI 载体 25%）",
            ],
        ],
    )
    _p(
        doc,
        "两个体系下任务模板下拉框均可见 pre_submission_check（投稿前体检）；对话页空白新会话首屏与任务页主内容区顶部均提供三张快捷卡片，随 sci_en / cn_eng 体系切换（sci_en：生成科研初稿 / 投稿前体检 / 审稿返修；cn_eng：职称论文快写 / 工程稿件体检 / 数据分析与制图；未设画像默认 sci_en），点击仅打开对应任务模板表单并预填默认配置，不新增平行入口。",
    )

    _h1(doc, "3. 完整配置指南（从零配通到进阶调优）")
    _h2(doc, "3.1 配置存储层级与优先级")
    _table(
        doc,
        ["配置文件路径", "作用域", "生效与覆盖规则"],
        [
            ["%APPDATA%\\ResearchAssistant\\.env", "全局共享（跨工作区）", "设置页保存写入此处，修改即时生效免重启；LLM 四键以全局为终局裁决"],
            ["<工作区>\\.env", "单项目覆盖（可选）", "可覆盖非核心参数（如特定预算、检索邮箱或项目级 MCP）；不压过全局 LLM 四键"],
            ["密钥脱敏与清除", "GUI 安全策略", "读取接口对所有密钥掩码展示；留空表示沿用旧值，点「清除」按钮后保存即删除"],
        ],
    )

    _h2(doc, "3.2 桌面端四标签页设置向导（3 分钟配通）")
    _table(
        doc,
        ["设置标签页", "主要配置项", "推荐操作"],
        [
            ["模型与分级", "服务商预设、LLM Key/URL/Model、快/写模型、上下文窗口、检索 Key、图像生成", "选预设 → 填 Key → 点「测试连接」→ 填 OpenAlex 邮箱 → 底部保存"],
            ["预算与安全", "成本/Token/轮次/时长上限、自定义模型单价、请求间隔、首字节超时、审批与权限模式", "按需设置 RA_MAX_COST_USD 与 RA_CUSTOM_MODEL_PRICES"],
            ["项目指令", "当前工作区持久系统补充指令（如学科规范、写作语言、目标期刊风格）", "仅作用于当前工作区，保存后下一回合生效"],
            ["运行状态", "当前工作区、生效模型、核心依赖与系统运行状态只读诊断", "出现异常或核对生效配置时查看"],
        ],
    )

    _h2(doc, "3.3 主流大模型服务商推荐配置")
    _table(
        doc,
        ["服务商预设", "LLM_PROVIDER", "LLM_BASE_URL", "推荐 LLM_MODEL 与说明"],
        [
            ["DeepSeek 深度求索", "openai", "https://api.deepseek.com", "deepseek-chat / deepseek-reasoner（中文与推理性价比高）"],
            ["通义千问（百炼）", "openai", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus / qwen-max（国内直连稳定、长上下文友好）"],
            ["OpenAI 官方", "openai", "https://api.openai.com/v1", "gpt-4o / o3-mini（工具调用与结构化输出稳定）"],
            ["Anthropic 官方", "anthropic", "留空（使用官方默认端点）", "claude-sonnet-4-5（sk-ant-* 密钥自动识别为 anthropic）"],
            ["Ollama / vLLM 本地模型", "openai", "http://127.0.0.1:11434/v1", "本地模型名（如 qwen2.5:32b）；API Key 填任意占位符如 ollama"],
        ],
    )
    _callout(
        doc,
        "连接测试安全说明",
        "点击「测试连接」会使用表单当前值临时发起一次最小探测且不提前落盘；服务端会自动拦截云元数据网段与内嵌 @ 凭据 URL，同时保留对本机 Ollama/vLLM 的完整支持。",
    )

    _h2(doc, "3.4 分级模型配置（成本与速度兼顾）")
    _table(
        doc,
        ["配置项", "环境变量", "适用节点与推荐策略"],
        [
            ["主力模型", "LLM_MODEL", "默认对话与通用步骤；建议选择综合能力稳健的主力模型"],
            ["快模型", "RA_FAST_MODEL", "规划拆解、文献检索整理、质量审阅等高频节点；填速度更快、单价更低的模型"],
            ["写作模型", "RA_WRITING_MODEL", "论文正文撰写与审稿回复信；填逻辑与语言表达最佳的强模型"],
            ["上下文窗口", "RA_CONTEXT_WINDOW", "触发自动上下文压缩的 Token 阈值（须为 >= 1000 整数，如 128000）"],
        ],
    )

    _h2(doc, "3.5 学术文献检索与联网研究配置")
    _p(doc, "内置 academic_search 默认并发检索 Crossref 与 OpenAlex，无需 Key 即可使用；补充以下配置可显著提升稳定性与覆盖率：")
    _callout(
        doc,
        "中文文献能力边界",
        "academic_search 仅覆盖 Crossref / OpenAlex / Elsevier / Springer / Semantic Scholar / arXiv / PubMed / DBLP 等国际源，不提供 CNKI/万方等中文在线检索源或在线 API（公开渠道未见可自助申请的官方第三方题录检索 API；不实现网页抓取/模拟登录/复用机构 Cookie，详见 docs/spikes/cnki-online-channel-feasibility.md）。中文文献请在「资料」页批量导入知网/万方/NoteExpress 导出的 .ris/.bib 文件（自动清洗中文字段、去重并写入 project_library.bib 与本地资料库），由本地资料库完成核验（verified_local_source），国际源作为补充。",
    )
    _table(
        doc,
        ["配置变量", "费用/门槛", "作用与收益"],
        [
            ["OPENALEX_EMAIL", "完全免费、无需注册", "填入常用邮箱即可进入 Crossref / OpenAlex / Unpaywall Polite Pool 高速通道"],
            ["SEMANTIC_SCHOLAR_API_KEY", "免费申请", "提升 Semantic Scholar 检索与 TLDR 摘要配额，避免匿名并发触发 429 限流"],
            ["ELSEVIER_API_KEY / INSTTOKEN", "免费注册 / 机构授权", "检索 ScienceDirect / Scopus 文献元数据；校外摘要可补填机构 INSTTOKEN"],
            ["SPRINGER_API_KEY", "免费注册", "接入 Springer Nature Meta API v2 文献检索"],
            ["PARALLEL_API_KEY / TAVILY_API_KEY", "商业按量（可选）", "供 parallel-web 深度联网调研及市场/网页新闻事实检索使用"],
        ],
    )

    _h2(doc, "3.6 图像生成配置（与写作模型完全解耦）")
    _table(
        doc,
        ["配置变量", "适用场景", "默认值与规则"],
        [
            ["本地数据图表（无需配置）", "柱状图、折线图、散点图、热力图、ROC、森林图", "默认走内置 run_python + matplotlib/seaborn 本地绘制，不消耗图像 Key"],
            ["IMAGE_API_KEY", "AI 科学示意图、图文摘要与科研配图（scientific-schematics）", "nvapi- 开头自动走 NVIDIA NIM；其余走 OpenAI 兼容端点"],
            ["IMAGE_BASE_URL", "OpenAI 兼容图像接口地址", "默认 https://api.openai.com/v1（NVIDIA NIM 模式下自动忽略）"],
            ["IMAGE_MODEL / IMAGE_REVIEW_MODEL", "图像生成与自动质检模型", "默认 gpt-image-1 与 gpt-4o-mini"],
        ],
    )

    _h2(doc, "3.7 预算护栏、请求节奏与安全审批配置")
    _table(
        doc,
        ["配置变量", "合法范围", "默认值与作用"],
        [
            ["RA_MAX_COST_USD", "> 0（美元）", "单次运行费用硬上限；留空不限，超限优雅停止并保留已完成产物"],
            ["RA_MAX_TOKENS / RA_MAX_TURNS", ">= 1 整数", "单次运行 Token 总量与最大工具交互轮次上限"],
            ["RA_MAX_WALL_SECONDS", "> 0（秒）", "单次运行墙钟时长上限，防止异常长任务无限挂起"],
            ["LLM_REQUEST_INTERVAL", ">= 0（秒）", "默认 2 秒；遇到并发限流频繁的网关可调大至 3–5 秒"],
            ["RA_LLM_FIRST_BYTE_TIMEOUT", ">= 5（秒）", "流式首字节静默超时阈值，超时快速失败并触发重试"],
            ["RA_CUSTOM_MODEL_PRICES", "JSON 模型单价映射", "可选；为自建网关或自定义模型配置 input/output 美元/百万 Token 单价"],
            ["RA_PERMISSION_MODE", "deny_dangerous / off", "默认 deny_dangerous，对高风险工具操作启用安全拦截或审批门"],
            ["RA_APPROVAL_MODE", "off / interactive", "Web 端默认使用页面审批卡；CLI 模式下可设为 interactive"],
        ],
    )

    _h2(doc, "3.8 进阶配置：MCP 外部工具接入与 Web 白名单")
    _p(
        doc,
        "Research Assistant 支持通过环境变量 RA_MCP_SERVERS 接入标准 MCP（Model Context Protocol，2024-11-05 / 2025-03-26）"
        "stdio 子进程工具（暂不支持 SSE/HTTP）。在 %APPDATA%\\ResearchAssistant\\.env（全局）或 <工作区>\\.env（单项目）中配置 JSON 数组后，"
        "启动对话与论文流水线时会自动连接并将远端工具注册为 mcp_<服务器名>_<工具名>：",
    )
    _code(
        doc,
        'RA_MCP_SERVERS=[{"name":"sqlite","command":"uvx","args":["mcp-server-sqlite","--db-path","./data/lab.db"]},{"name":"github","command":"npx","args":["-y","@modelcontextprotocol/server-github"],"env":{"GITHUB_TOKEN":"ghp_your_token_here"}}]',
    )
    _callout(
        doc,
        "MCP 安全与配置提醒",
        "1) MCP 子进程默认使用净化环境变量，不会继承主程序的 LLM_API_KEY 等敏感密钥；MCP 自身所需的凭据必须显式写入该条目的 \"env\" 字段。\n"
        "2) 单个 MCP 启动失败只记录告警并跳过，不阻塞主程序。\n"
        "3) 当前版本通过 .env 配置 RA_MCP_SERVERS；设置页可视化 MCP 管理界面将在后续版本接入。",
    )
    _p(doc, "若在局域网或容器映射下访问 Web UI，可通过 RA_EXTRA_ORIGINS=192.168.1.50,research.example.com 追加允许访问的来源主机。")

    _h1(doc, "4. 界面总览与 10 分钟首轮验收")
    _table(
        doc,
        ["导航区域", "主工作面与路由", "覆盖功能"],
        [
            ["主入口 1", "对话（/）", "流式研究对话、附件上传、工具实时卡、Slash 命令、右侧产物 Dock；空白首屏与任务页顶部三张快捷卡片按 sci_en / cn_eng 切换并仅打开对应任务模板表单"],
            ["主入口 2", "任务（/runs）", "「运行工作台」管理论文/工作流 DAG 进度与 Word 实时预览；主内容区顶部三张快捷卡片按画像切换；二级页「分析运行」记录 Python 脚本快照与指标复现"],
            ["主入口 3", "资料（/library）", "项目总览（/library）、参考资料与 Zotero/OA/规范库（/sources）、审稿返修 Rebuttal 矩阵（/rebuttal）"],
            ["底部工具簇", "搜索 / 通知 / 主题 / 设置", "Ctrl+K 全局搜索面板、系统通知中心、浅/深色主题切换、四标签页设置"],
        ],
    )
    _h2(doc, "4.1 10 分钟首轮检查清单")
    _table(
        doc,
        ["步骤", "操作", "预期通过标志"],
        [
            ["1. 测通模型", "在设置页选预设填 Key，点击「测试连接」并保存", "提示连接成功，顶部状态正常"],
            ["2. 数据与画图", "在对话页拖入 CSV，发送「统计各列分布并画 PNG 图表」", "工具卡显示 run_python 执行成功，右侧产物 Dock 可预览 PNG"],
            ["3. 体验 /plan", "发送「/plan 基于该数据写一份 600 字分析简报」", "助手先输出计划卡，点击批准后自动完成撰写并落盘"],
        ],
    )


def _add_chapters_5_to_10(doc: Document) -> None:
    _h1(doc, "5. 对话工作台、Slash 命令与多角色/技能协作")
    _h2(doc, "5.1 对话核心交互与断线恢复")
    _table(
        doc,
        ["功能", "操作方式", "底层保障"],
        [
            ["多模态与文件附件", "点击回形针、拖拽或粘贴（单条 <= 8 个 / <= 50 MB）", "图片支持直接视觉理解，数据与文档自动归入当前会话目录"],
            ["运行中转向（Steer）", "模型执行期间在输入框直接发送补充指令", "作为高优先级引导注入当前运行回合；点停止或按 Ctrl+. 立即中断"],
            ["真·重新生成/编辑重发", "点击消息下方「重新生成」或「编辑重发」", "服务端真实回滚该节点之后的旧消息再重跑，不留脏历史"],
            ["断线重连与审批", "切换页面或刷新浏览器后重新打开会话", "后台继续运行并落盘；按游标补播最近 4000 帧；危险操作 120s 审批超时自动拒绝"],
        ],
    )

    _h2(doc, "5.2 Slash 快捷命令速查")
    _table(
        doc,
        ["命令", "语法示例", "说明"],
        [
            ["/plan", "/plan 调研图神经网络分子预测近三年进展", "执行规划（计划模式）：先把需求拆成可执行步骤，等你确认后再执行；不做研究价值或创新性评价"],
            ["/role", "/role reviewer", "为下一回合注入 6 个内置科研角色之一的专业协议"],
            ["/skill", "/skill scientific-writing", "显式加载指定 SKILL.md 作为前置专业规范"],
            ["/budget", "/budget cost=5 turns=15", "实时覆盖当前会话预算上限（支持 cost/tokens/turns/wall_seconds）"],
            ["/model", "/model deepseek-reasoner", "临时切换下一回合使用的写作/推理模型"],
            ["/rerun", "/rerun figures 请把图 2 改为箱线图", "重跑论文流水线指定阶段并附带修改指令"],
            ["/help", "/help", "显示全部可用 Slash 命令与用法"],
        ],
    )

    _h2(doc, "5.3 内置 6 个深度科研角色 + 1 个确定性体检角色与 13 项渐进式技能")
    _table(
        doc,
        ["角色 ID", "角色名称", "专职协议核心约束"],
        [
            ["planner", "研究规划 Agent", "拆解可证伪假设、变量指标、风险登记与阶段可验收标准"],
            ["literature_researcher", "证据检索 Agent", "5–12 次检索及时收敛、分级评价证据、保留文献分歧而非抹平、强制 verify_citations"],
            ["data_analyst", "数据分析 Agent", "先查 Schema 与缺失值，必报样本量 n/效应量/CI，画图前脚本核对口径与防重叠检查"],
            ["scientific_writer", "科研写作 Agent", "以 Word (.docx) 与 IMRaD 结构为核心、定量结论溯源、未提供作者保持 authors=None、DocGate 自检"],
            ["rebuttal_writer", "审稿回复写作 Agent", "构建持久化逐条回应矩阵（审稿人/严重度/关切/修改方案/精确修改位置）"],
            ["reviewer", "质量审阅 Agent", "对抗式评审：从创新性、统计有效性、论据匹配、引用真实性与图表数值一致性五维出具意见"],
            ["precheck_auditor", "投稿前体检执行器", "仅用于 pre_submission_check 节点归属（tool_allowlist=()、max_turns=1），不承担 LLM 写作或改写；实际由专用确定性执行器编排本地质量门禁"],
        ],
    )
    _p(
        doc,
        "13 项内置核心科研技能通过 <available_skills> 索引按需加载：\n"
        "• 通用科研与写作：scientific-writing、peer-review（含逐条返修）、literature-review、citation-management、parallel-web、statistical-analysis、figure-generation、scientific-schematics、research-grants（中国基金申请）；\n"
        "• 工程与学科专项：computer-science-ai、civil-structural-engineering、environmental-engineering、lca-carbon（ISO 14040/14044 生命周期与碳核算）。",
    )
    _table(
        doc,
        ["工程专项技能", "内置确定性脚本（run_script）", "核心约束、反例与论文模板"],
        [
            [
                "computer-science-ai\n（计算机与 AI）",
                "scripts/ml_benchmark_stats.py\n支持 multi-seed（Holm-Bonferroni）、paired-predictions（McNemar）、latency（P50/P95/P99）、pass-at-k",
                "6 条红线 + 5 组 Bad/Good 反例（防数据泄漏/单种子/吞吐延迟混淆/LLM-as-a-Judge 偏置）+ assets/cs_experiment_and_ablation_templates.md",
            ],
            [
                "civil-structural-engineering\n（土木与结构工程）",
                "scripts/structural_curve_analyzer.py\n支持 monotonic、cyclic（Park/等能量屈服、滞回耗能、ζ_eq）与 --fem-input 误差标定",
                "5 条红线 + 5 组反例（跨规范强度 f_cu,k/f_c' 与双轴压比区分、3 网格收敛、显式能量比 <5%、lookup_standard_clause）+ assets/civil_test_and_fem_templates.md",
            ],
            [
                "environmental-engineering\n（环境工程）",
                "scripts/env_kinetics_isotherm.py\n支持非线性 kinetics（AICc）、isotherm（无量纲 K°）、aop-eeo（IUPAC EE/O）",
                "6 条红线 + 4 组反例（禁 Ho 线性化 t/q_t、禁单淬灭剂 ROS 断言、TOC/溶出核查、移交 lca-carbon）+ assets/env_qaqc_and_kinetics_templates.md",
            ],
        ],
    )

    _h2(doc, "5.4 自定义 Skill 接入与打包态规范")
    _bullets(
        doc,
        [
            ("放置路径：", "在当前工作区下新建目录 <工作区>\\.claude\\skills\\<你的技能名>\\，并在其中编写 SKILL.md（顶部须包含 YAML frontmatter：name 与 description）。"),
            ("可选扩展目录：", "可按需在技能目录下附加 references/（参考文档）、assets/（模板/参数表）与 scripts/（辅助 Python 脚本）。"),
            ("升级安全保障：", "内置技能同步机制（sync_tree）仅维护内置清单内的文件，绝不覆盖或删除用户自行添加的技能目录。"),
            ("触发与调用：", "新会话启动后 discover_skills() 会自动发现并注入 <available_skills>；也可在对话中输入 /skill <技能名> 显式加载。"),
            ("打包版脚本契约：", "桌面打包版无外部 python 命令，SKILL.md 中调用 scripts/ 下的脚本时必须通过 run_python 内的 run_script(f\"{WS}/.claude/skills/<技能名>/scripts/<脚本>.py\", [...]) 执行，严禁写裸 python xxx.py。"),
        ],
    )

    _h1(doc, "6. 任务工作台与 Word 论文生成流水线")
    _p(
        doc,
        "任务页（/runs）的「任务模板」下拉框提供 6 个标准工作流（paper 论文流水线、quick_zh_paper 工程/职称论文一键快写、research_sprint 深度调研、data_analysis 数据分析、rebuttal 审稿返修、pre_submission_check 投稿前体检）与「单代理快跑」；"
        "sci_en 体系隐藏 quick_zh_paper 并支持 paper 模板挂接数据附件，cn_eng 体系置顶 quick_zh_paper，pre_submission_check 在两个体系下均可见。"
        "任务页主内容区顶部与对话页空白首屏均提供三张快捷卡片（sci_en：生成科研初稿 / 投稿前体检 / 审稿返修；cn_eng：职称论文快写 / 工程稿件体检 / 数据分析与制图；未设画像默认 sci_en），点击仅打开对应任务模板并预填默认配置；"
        "对话页「转为任务」弹窗模板下拉与任务入口共用当前体系可见标准工作流（含 pre_submission_check）与「快速直出」（single）。"
        "选择 pre_submission_check 模板时新建任务弹窗改为渲染专用体检表单（上传或工作区路径 .docx、可选 .bib/数据、期望章节、导出问题清单版与高级阈值），提交 POST /api/precheck/run，不显示通用「开始执行」；"
        "对话页「投稿前体检」快捷卡片跳转 /runs?compose=pre_submission_check 打开同一表单，对话转任务弹窗选中该模板会提示并禁用通用「转为任务」、提供「打开投稿前体检表单」跳转。",
    )
    _table(
        doc,
        ["阶段", "执行内容", "核心门禁与输出"],
        [
            ["1. 规划（Planner）", "拆解章节结构、目标字数、检索词、实证分析计划与必要图表清单", "遵循最小够用原则，避免无效凑数"],
            ["2. 实证分析（analysis）", "已作为独立步骤进入任务 DAG；持久化 Python 内核执行可复现分析，paper 任务弹窗挂接的 .csv/.xlsx/.docx/.pdf 等附件复制到任务目录后在此发现；任务详情页展示分析快照（输入数据 SHA-256、核心统计指标、Python 脚本快照与耗时/tokens）", "输出 metrics.json、analysis_summary.md 与 sources/analysis_snapshot.json"],
            ["3. 并发检索与出图", "各节并发 academic_search / snowball_citations 与图表生成（含多模态视觉自检）", "原始文献记录写入 sources/"],
            ["4. 组装（PaperBuilder）", "生成单栏学术 Word (.docx) 文档（sci_en 默认英文 IMRaD + IEEE/APA/Nature/Springer CSL，cn_eng 默认中文 A4 + GB/T 7714-2015），支持原生 OMML 数学公式", "输出 drafts/v1_draft.docx"],
            ["5. 质量门禁与有界修订", "执行 CitationGate（死 DOI/撤稿/网络错误/unverified 硬失败；中文无 DOI 与标准条目按比例豁免：sci_en 总上限 15%、cn_eng 与兼容默认 75%、非 DOI 载体 25%，并列出豁免清单；豁免不等于通过或已独立核验）、ClaimGroundingGate（引文主张一致）与 DocGate（完整性与数据-文本数值一致）", "不通过触发 <= 3 轮有界自动修订"],
            ["6. 同行审阅与定稿", "输出对抗式审阅报告、定稿 Word 文档，并支持导出原生 Track Changes（w:ins / w:del）修订对比版", "生成 PEER_REVIEW.md 与 final/manuscript.docx"],
        ],
    )
    _h2(doc, "6.1 quick_zh_paper 工程师向导表单")
    _p(
        doc,
        "选择 quick_zh_paper 模板后，新建任务弹窗提供结构化工程师向导（保留原「研究主题 / 执行目标」自由输入与附件区）："
        "填写工程名称、项目概况、核心工艺/技术要点；拖拽或选择监测/检测数据（仅接受 .xlsx/.csv/.tsv，经现有上传与 data_files 链路透传）；"
        "从资料库按规范名（GB/GB/T/JGJ/JTG/CJJ/CECS/DB 等）过滤勾选现行国标/行标，资料库请求失败或无可选条目时降级为手动填写，始终可「添加规范」；"
        "设置目标字数（默认 5000）与版式（默认中文 A4 + GB/T 7714-2015，可选作者-年份制）。点击「生成结构化任务描述」写入任务主题后再「开始执行」。",
    )
    _h2(doc, "6.2 投稿前体检（pre_submission_check）")
    _table(
        doc,
        ["项目", "说明"],
        [
            ["定位", "对已有外部 Word 稿件做确定性投稿前体检（无 LLM 写作/改写角色）；工作流声明 5 个确定性节点：parse_manuscript → verify_citations / check_document / weak_claim_hints → report"],
            ["输入", "必选外部 .docx 稿件（工作区内 docx_path 或上传）；可选 .bib 文献库、.json/.csv/.tsv 数据文件、期望章节列表、引文门禁阈值等"],
            ["输出", "结构化体检报告（precheck_report.json + 中文 Markdown 摘要）与可选问题清单版 .docx（复制原稿后追加附录/批注，不修改原稿）；双版本 Track Changes 仅在后续提供修订版 .docx 时可用（不做单文件自动修订）"],
            ["能力边界", "引文核验复用 CitationGate 口径；豁免条目一律标注「未独立核验」，豁免不等于通过或已核验——即使门禁 passed=True 且存在豁免，整体状态也降为 needs_review（需人工复核）；ClaimGroundingGate 仅作启发式弱提示，不承诺语义级核验，supported 不计为已核验；正文-表格数值与 CSV/TSV 比对仅输出弱提示，JSON 指标不一致列为风险"],
            ["当前入口", "任务模板下拉框选择 pre_submission_check 时弹窗渲染专用体检表单并调用 POST /api/precheck/run（回读 GET /api/precheck/runs/{run_id}，下载问题清单版 GET /api/precheck/runs/{run_id}/annotated.docx），不显示通用「开始执行」；对话页快捷卡片跳转 /runs?compose=pre_submission_check，对话转任务弹窗选中该模板提示并禁用通用「转为任务」；paper 任务详情页通过 GET /api/precheck/factory-card/{paper_name} 展示同口径「论文出厂体检卡」；普通任务提交的通用多 Agent 调度不适用于该工作流"],
        ],
    )

    _h1(doc, "7. 浏览器自动化：打开网页、检索与下载")
    _p(doc, "当需要检索非开放 API 的动态学术页面、厂商技术规格或公开数据库时，Agent 可通过内置 browser 工具执行受控浏览操作：")
    _table(
        doc,
        ["动作类型", "适用场景", "安全边界"],
        [
            ["navigate / click / fill", "打开目标页面、输入检索词、翻页筛选", "受域访问策略与人工确认门管控"],
            ["screenshot / extract", "截取动态图表或提取网页正文与表格", "自动保留来源 URL 与时间戳便于追溯"],
            ["download", "下载公开数据集或 PDF 补充材料到会话目录", "受工作区 write_anchor 路径围栏约束"],
        ],
    )

    _h1(doc, "8. 资料库、Zotero/OA、工程规范库与审稿返修")
    _callout(
        doc,
        "原生内置能力说明（无需配置 MCP）",
        "本地 Zotero 同步、OA 全文一键入库与工程规范条款库检索均为系统原生内置功能（前端「资料」页 + 后端内置工具），无需配置外部 MCP 服务器即可直接使用。",
    )
    _table(
        doc,
        ["模块", "支持能力", "审计与可复现保障"],
        [
            ["审稿返修（Rebuttal 矩阵）", "持久化管理审稿人编号、严重度、原文意见、修改摘要与回复草稿，一键触发返修工作流；支持审稿意见文件导入（.docx/.pdf/.txt/.md，无法识别片段以 warnings 提示）、Response_Letter.docx 导出（逐条对照表 + 按审稿人分组详细回复）与原稿 vs 修订稿 Word Track Changes 修订版导出（必须同时提供两份 .docx，不支持单文件自动修订）", "路径与工作区隔离存储于 .ra/platform.sqlite3；上传经安全文件名消毒、大小上限与 docx ZIP 炸弹校验"],
            ["本地资料库、Zotero 与规范库", "导入 PDF/DOCX（含 Word 批注锚点）/MD/BibTeX/RIS；中文文献批量导入（知网/万方/NoteExpress 导出的 .ris/.bib 自动清洗中文字段、去重并写入 project_library.bib 与本地资料库）；资料库一键导出 .bib/.ris；本地 Zotero 只读同步、OA PDF 一键抓取与工程规范条款检索", "支持关键词 / 语义 / 混合检索，定位页码、规范条款（lookup_standard_clause）与哈希锚点；中文无 DOI 条目可由本地资料库核验为 verified_local_source"],
            ["可复现分析", "记录脚本、输入数据、环境版本与输出指标的运行快照（区别于管理写作任务的「运行工作台」，仅组装文档/绘图时参数与输出为 {} 属正常）", "支持对比两次分析运行差异与一键复现重跑"],
            ["研究包导出/导入", "打包导出整套研究图谱、任务、审阅与质量记录", "自动剔除 .env、.ra、VCS 与缓存目录，防止密钥外泄"],
        ],
    )
    _callout(
        doc,
        "中文文献在线通道边界",
        "不提供 CNKI/万方在线检索 API（公开渠道未见可自助申请的官方第三方题录检索 API；不实现网页抓取/模拟登录/复用机构 Cookie，详见 docs/spikes/cnki-online-channel-feasibility.md）；请使用本地 .ris/.bib 批量导入 + 本地资料库核验。",
    )
    _h2(doc, "8.0 中文文献批量导入与资料库导出操作")
    _bullets(
        doc,
        [
            ("批量导入：", "进入「资料」页 →「中文文献批量导入（知网 / 万方 / NoteExpress）」引导区，将知网/万方/NoteExpress 导出的 .ris/.bib 文件拖入或点击选择（支持 GB18030 / UTF-8 BOM 等编码）；系统返回成功/重复/失败条数、失败原因与字段清洗提示。"),
            ("资料库导出：", "在「已导入资料」区点击「导出 .bib」或「导出 .ris」，经带鉴权下载获取 project_library.bib / project_library.ris，失败时给出错误提示。"),
        ],
    )

    _h2(doc, "8.1 本地 Zotero 同步操作指南")
    _bullets(
        doc,
        [
            ("打开入口：", "进入左侧导航「资料」页（/library）→ 文献库区域 → 点击展开「Zotero 同步」。"),
            ("目录探测与分组筛选：", "「Zotero 数据目录」留空可自动探测本机 zotero.sqlite（或手动填入数据目录）；点击「列出 Collections」读取分组标签并点选目标分组（留空则同步全部）。"),
            ("执行同步：", "点击「同步导入 Zotero」，系统通过只读及 WAL 快照方式安全读取（Zotero 桌面端开着也可同步最新未 checkpoint 条目），自动写入工作区 .ra/sources.sqlite3。"),
        ],
    )

    _h2(doc, "8.2 OA 全文一键入库操作指南")
    _bullets(
        doc,
        [
            ("打开入口：", "进入「资料」页 → 点击展开「OA 全文一键入库」。"),
            ("输入标识并抓取：", "填入 DOI、arXiv ID 或开放获取 PDF/网页 URL，点击「一键入库 OA 全文」。"),
            ("入库与阅读：", "系统自动解析开放获取全文并流式下载解析入库（受 SSRF 安全守卫保护），支持点击查看内嵌 PDF 阅读抽屉、在对话中用 @ 引用，并在引文核验中匹配为 verified_local_source。"),
        ],
    )

    _h2(doc, "8.3 工程规范条款库导入与条文检索指南")
    _bullets(
        doc,
        [
            ("第一步：按规范类型上传：", "在「资料」页顶部「导入资料」处，将文献类型下拉框从「常规文献」切换为「工程规范标准」（source_type=\"standard\"），然后点击「选择文件」上传 GB/T、JGJ、JTG、HJ、ISO 等规范 PDF/DOCX/MD。"),
            ("第二步：自动建索引与条文检索：", "入库后系统自动识别规范条文号并建立索引。在对话、论文流水线或「工程/职称论文一键快写」中，助手会自动调用内置工具 lookup_standard_clause 按条文号（如 4.2.3、第5.1.2条）或关键词检索原文与页码。"),
            ("第三步：@ 引用与无 DOI 核验：", "用户在对话输入框输入 @ 也可直接引用已入库规范；引用无 DOI 的中文文献、工程标准或英文非论文载体时，已入库本地资料库的条目将在 CitationGate 中直接认证为 verified_local_source。"),
        ],
    )

    _h1(doc, "9. 记忆系统：显式保存、自动候选与跨工作区")
    _table(
        doc,
        ["记忆类型", "触发方式", "作用域与管理"],
        [
            ["显式记忆", "对话中要求助手记住偏好，或由工具 record 写入", "持久化保存，后续新会话按相关性自动注入"],
            ["候选记忆", "长任务结束时系统自动提取方法规范或项目约束候选", "需用户在界面确认后才正式入库，防止误记忆"],
            ["项目长期指令", "在「设置 → 项目指令」手动编辑保存", "锁定当前工作区，适合写死目标期刊、语言与格式红线"],
        ],
    )

    _h1(doc, "10. 执行隔离：bash、run_python 与 Docker")
    _table(
        doc,
        ["运行形态", "Python 与脚本执行方式", "重要规则"],
        [
            ["打包桌面版（默认）", "内置进程沙箱 run_python（含 numpy/pandas/scipy/matplotlib/python-docx）", "bash 严禁调用裸 python/pip；技能脚本统一经 run_script(WS + ...) 运行"],
            ["源码 / CLI 开发态", "可使用虚拟环境 Python 或 run_python", "同样受工作区路径围栏与超时控制约束"],
            ["Docker 容器隔离（可选）", "在独立 Linux 容器内执行不可信分析代码", "仅运维/服务器部署按 docs/DOCKER-DEPLOY.md 启用"],
        ],
    )


def _add_chapters_11_to_appendix(doc: Document) -> None:
    _h1(doc, "11. 产物审阅、版本恢复与通知")
    _table(
        doc,
        ["功能", "用途说明", "关键细节"],
        [
            ["版本 Diff 与 Track Changes", "每次 Agent 修改文件均记录版本快照，支持 Word 原生修订（w:ins / w:del）导出", "可在资料/变更视图对比前后差异并一键恢复到历史版本"],
            ["审阅与版本恢复", "在 Web 变更页对比 Diff、预览生成文档/图表并一键恢复历史版本", "自动索引路径、SHA-256 校验与质量门摘要；审阅中心端点（/api/artifacts/reviews）目前仅提供后端 API，前端暂无专用审阅界面；无前端消费者的内部/实验端点已非破坏性冻结（OpenAPI summary 带 [internal]/[experimental] 前缀，成功响应带 X-RA-API-Status: internal|experimental 响应头）"],
            ["审批与通知中心", "集中处理待确认的高风险操作与长任务完成提醒", "审批请求带一次性 request_id，防重复消费与过期错配"],
        ],
    )

    _h1(doc, "12. API 与自动化集成")
    _p(doc, "桌面端与 Web 服务共享同一套 FastAPI REST 与 WebSocket 接口（默认绑定 127.0.0.1），支持外部脚本与 CI 自动化集成：")
    _table(
        doc,
        ["接口类别", "代表端点", "用途"],
        [
            ["会话与对话", "POST /api/chat/sessions · WS /ws/chat", "创建会话、实时流式对话与 Slash 命令分派"],
            ["任务与工作流", "POST /api/tasks · GET /api/runs", "提交论文/声明式工作流任务、查询 DAG 节点状态与历史"],
            ["投稿前体检", "POST /api/precheck/run · GET /api/precheck/runs/{run_id} · .../annotated.docx · GET /api/precheck/factory-card/{paper_name}", "专用确定性体检执行器与 paper 任务同口径「论文出厂体检卡」"],
            ["资料库与返修", "GET /api/sources/library.bib|ris · POST /api/research/rebuttal/import · GET /api/research/rebuttal/response-letter.docx · POST /api/research/rebuttal/redline", "资料库一键导出、审稿意见文件导入、Response_Letter.docx 导出与原稿 vs 修订稿 Track Changes 导出"],
            ["设置与状态", "GET/PUT /api/settings · POST /api/settings/test · GET /api/status · GET/PUT /api/workspace/profile", "读写全局配置、无落盘连通性探测、查询服务健康与切换工作区体系（sci_en / cn_eng）"],
            ["科研 OS 与资料", "GET /api/project/home · POST /api/project/export", "获取证据矩阵、导出/导入安全研究包（POST /api/project/import 为 experimental 冻结端点，前端暂无入口）"],
        ],
    )

    _h1(doc, "13. 运行目录、日志与常见排障")
    _table(
        doc,
        ["类别", "默认路径", "说明"],
        [
            ["全局配置文件", "%APPDATA%\\ResearchAssistant\\.env", "所有模型、检索、图像与预算全局设置"],
            ["工作区记忆", "%APPDATA%\\ResearchAssistant\\desktop.json", "记录最近打开的工作区路径与桌面窗口状态"],
            ["桌面运行日志", "<工作区>\\.ra\\logs\\desktop.log", "后端运行与报错日志（1MB × 3 滚动），反馈问题时请附带"],
            ["会话历史与产物", "<工作区>\\.ra\\sessions\\<ID>\\history.json 与 outputs\\<ID>\\", "会话记录唯一权威文件及会话生成的图表、脚本、文档"],
            ["论文任务产物", "<工作区>\\writing_outputs\\<时间戳>_<主题>\\", "包含 drafts/、final/、references/、figures/、data/、sources/"],
        ],
    )
    _h2(doc, "13.1 高频故障排查表")
    _table(
        doc,
        ["故障现象", "排查方向", "处理方法"],
        [
            ["启动无窗口", "WebView2 缺失或绿色版缺少 _internal", "安装微软 WebView2 运行时；绿色版保持 .exe 与 _internal\\ 同目录"],
            ["测试连接报错 401 / 超时", "Key、Base URL 或 Provider 错配", "对照第 3.3 节检查；Anthropic 官方端点请把 Base URL 留空"],
            ["频繁触发 429 限流", "请求间隔过短或匿名访问学术库", "调大 LLM_REQUEST_INTERVAL 至 3–5 秒，并填入 OPENALEX_EMAIL"],
            ["bash 报错提示禁裸 python", "打包版防自启回环保护触发", "属预期安全机制；交由助手走内置 run_python / run_script 执行即可"],
            ["MCP 工具未加载", "JSON 语法错误或命令行工具不在 PATH", "检查 RA_MCP_SERVERS 格式并确认 npx/uvx 可在终端直接运行"],
        ],
    )

    _h1(doc, "14. 安全、隐私与合规建议")
    _table(
        doc,
        ["安全维度", "实现机制"],
        [
            ["网络监听隔离", "仅绑定 127.0.0.1 随机端口，携带每进程鉴权 Token 与 Origin 校验"],
            ["路径与写入围栏", "所有工具读写经过 safe_resolve 与 write_anchor 校验，拒绝越界与符号链接逃逸"],
            ["密钥隔离与扫描", "子进程默认剥离敏感密钥；构建发布前强制执行全仓密钥泄漏扫描；导出自动剔除 .env"],
            ["科研合规红线", "强制四级认识论标注与 CitationGate 核验，严禁编造 DOI、文献或实验数值"],
        ],
    )

    _h1(doc, "附录 A：完整 .env 配置模板（可直接复制修改）")
    _code(
        doc,
        """# 1. 主力模型（必填）
LLM_API_KEY=sk-your-key-here
LLM_PROVIDER=openai
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-chat

# 2. 模型分级与窗口（可选）
RA_FAST_MODEL=deepseek-chat
RA_WRITING_MODEL=deepseek-reasoner
RA_CONTEXT_WINDOW=128000

# 3. 学术文献检索（强烈建议填个人邮箱，完全免费）
OPENALEX_EMAIL=you@example.com
# SEMANTIC_SCHOLAR_API_KEY=
# ELSEVIER_API_KEY=
# SPRINGER_API_KEY=

# 4. 图像生成（可选，与写作模型完全解耦）
# IMAGE_API_KEY=
# IMAGE_BASE_URL=https://api.openai.com/v1
# IMAGE_MODEL=gpt-image-1

# 5. 预算、定价与安全（可选）
RA_MAX_COST_USD=10
LLM_REQUEST_INTERVAL=2
RA_PERMISSION_MODE=deny_dangerous
# RA_CUSTOM_MODEL_PRICES={"my-model":{"input":1.0,"output":3.0}}""",
    )

    _h1(doc, "附录 B：核心术语速查")
    _table(
        doc,
        ["术语", "含义说明"],
        [
            ["回合（Turn）", "一次完整的「用户消息 → 工具调用与思考 → 助手最终回复」闭环"],
            ["帧（Frame）", "WebSocket 实时推送的消息单元（文本增量、工具卡、审批、用量、结果），支持断线按游标补播"],
            ["CitationGate / ClaimGroundingGate / DocGate", "论文定稿前质量门禁：CitationGate 的 verification_rate 为原始 verified/total，exemption_adjusted_rate 为豁免调整后通过率（阈值仅比较该值）；死 DOI/撤稿/网络错误/unverified 硬失败，中文无 DOI 与标准条目按比例豁免（sci_en 总上限 15%，cn_eng 与兼容默认 75%，非 DOI 载体 25%）并列出豁免条目，豁免不等于通过或已独立核验；ClaimGroundingGate 校验引文主张一致性（投稿前体检中仅作启发式弱提示），DocGate 校验章节/图表/数据-文本数值一致性"],
            ["投稿前体检（pre_submission_check）", "对已有外部 Word .docx 稿件做确定性引文/结构/数值体检（可选 .bib 与 .json/.csv/.tsv 数据），输出结构化报告与可选问题清单版 .docx；双版本 Track Changes 仅在提供修订版 .docx 后可用；存在豁免时状态为需人工复核"],
            ["<available_skills>", "渐进式技能索引：仅注入精简技能路由表，匹配任务时按需读取完整 SKILL.md"],
            ["<research_rigor>", "科研严密性协议：区分已验证实证、文献转述、模型推断与待验证假设，禁止抹平分歧"],
        ],
    )


def build_manual() -> Path:
    doc = Document()
    _init_styles(doc)
    _add_cover(doc)
    _add_chapters_1_to_4(doc)
    _add_chapters_5_to_10(doc)
    _add_chapters_11_to_appendix(doc)
    OUTPUT_DOCX.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(OUTPUT_DOCX))
    return OUTPUT_DOCX


if __name__ == "__main__":
    out = build_manual()
    print(f"Generated: {out}")
