"""Wave 4.2 tests for the declarative ``quick_zh_paper`` workflow and standard lookup permissions."""

from __future__ import annotations

import asyncio
import json
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from docx import Document

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from research_assistant.agent import AgentResult  # noqa: E402
from research_assistant.docgen import PaperBuilder  # noqa: E402
from research_assistant.docgen.templates import A4_HEIGHT_INCHES, A4_WIDTH_INCHES  # noqa: E402
from research_assistant.web.routes import router as api_router  # noqa: E402
from research_assistant.workflows import get_workflow_registry  # noqa: E402
from research_assistant.workflows import runner as wf_runner  # noqa: E402

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
THEME_ATTRS = (
    f"{{{W_NS}}}asciiTheme",
    f"{{{W_NS}}}eastAsiaTheme",
    f"{{{W_NS}}}hAnsiTheme",
    f"{{{W_NS}}}csTheme",
    f"{{{W_NS}}}cstheme",
)


def _make_api_app(tmp_path: Path) -> FastAPI:
    app = FastAPI()
    app.include_router(api_router, prefix="/api")
    app.state.cwd = tmp_path
    app.state.project = {"id": "proj-wave4", "root": str(tmp_path)}
    app.state.source_store = None
    return app


def test_standard_lookup_tool_allowlist_for_research_writing_and_rebuttal() -> None:
    registry = get_workflow_registry()
    for role_id in ("literature_researcher", "scientific_writer", "rebuttal_writer"):
        role = registry.get_role(role_id)
        assert "lookup_standard_clause" in role.tool_allowlist, (
            f"{role_id} should include lookup_standard_clause in tool_allowlist"
        )


def test_quick_zh_paper_workflow_registered_and_exposed_via_api(tmp_path: Path) -> None:
    registry = get_workflow_registry()
    wf = registry.get_workflow("quick_zh_paper")
    wf.validate(registry.roles)

    assert wf.id == "quick_zh_paper"
    assert wf.title == "工程/职称论文一键快写"
    assert "GB-T 7714" in wf.description
    assert wf.specialized_executor is None
    assert [(s.id, s.title, s.role, s.depends_on) for s in wf.steps] == [
        ("gather_material", "资料与规范快搜", "literature_researcher", ()),
        ("draft_docx", "一键生成 Word 稿", "scientific_writer", ("gather_material",)),
        ("light_verify", "轻量质量核查", "reviewer", ("draft_docx",)),
    ]

    for step in wf.steps:
        role = registry.get_role(step.role)
        assert role.approval_tools == (), (
            f"quick_zh_paper step {step.id!r} role {step.role!r} must have no approval blocking"
        )

    client = TestClient(_make_api_app(tmp_path))
    resp = client.get("/api/workflows")
    assert resp.status_code == 200
    by_id = {item["id"]: item for item in resp.json()}
    assert "quick_zh_paper" in by_id
    api_wf = by_id["quick_zh_paper"]
    assert api_wf["title"] == "工程/职称论文一键快写"
    assert api_wf["specialized_executor"] is None
    assert [(s["id"], s["role"], s["depends_on"]) for s in api_wf["steps"]] == [
        ("gather_material", "literature_researcher", []),
        ("draft_docx", "scientific_writer", ["gather_material"]),
        ("light_verify", "reviewer", ["draft_docx"]),
    ]


def test_quick_zh_paper_e2e_civil_title_paper_docx_xml_smoke(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = get_workflow_registry()
    wf = registry.get_workflow("quick_zh_paper")
    out_dir = tmp_path / "outputs" / "quick_zh"
    out_dir.mkdir(parents=True)
    docx_target = out_dir / "civil_title_paper.docx"
    bib_target = out_dir / "sources" / "references.bib"

    class FakeClient:
        async def close(self) -> None:
            return None

    observed_steps: list[tuple[str, set[str]]] = []

    async def fake_run_agent(*, prompt: str, system_prompt: str, llm_client, tools, config, steer_queue=None):
        allowed = set(tools.allowed_tools or ())
        step_id = getattr(config, "agent_id", "")
        if step_id == "gather_material":
            observed_steps.append(("gather_material", allowed))
            bib_target.parent.mkdir(parents=True, exist_ok=True)
            bib_target.write_text(
                "@standard{gb50010,\n"
                "  author = {{中华人民共和国住房和城乡建设部}},\n"
                "  title = {混凝土结构设计规范},\n"
                "  number = {GB 50010-2010},\n"
                "  address = {北京},\n"
                "  publisher = {中国建筑工业出版社},\n"
                "  year = {2010},\n"
                "}\n"
                "@standard{jtg_d60,\n"
                "  author = {{中华人民共和国交通运输部}},\n"
                "  title = {公路桥涵设计通用规范},\n"
                "  standard_number = {JTG D60-2015},\n"
                "  address = {北京},\n"
                "  publisher = {人民交通出版社},\n"
                "  year = {2015},\n"
                "}\n"
                "@article{li2024bridge,\n"
                "  author = {李伟 and 张敏},\n"
                "  title = {大跨度预应力混凝土连续梁桥悬臂施工线形控制},\n"
                "  journal = {桥梁建设},\n"
                "  volume = {54},\n"
                "  number = {2},\n"
                "  pages = {112-118},\n"
                "  year = {2024},\n"
                "}\n",
                encoding="utf-8",
            )
            return AgentResult(success=True, text_output="已整理工程资料、现行规范及 references.bib。")

        if step_id == "draft_docx":
            observed_steps.append(("draft_docx", allowed))
            svg_file = out_dir / "cantilever_scheme.svg"
            svg_file.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="240" height="100">'
                '<rect width="240" height="100" fill="#eef2f6"/>'
                '<line x1="15" y1="70" x2="225" y2="70" stroke="#1e293b" stroke-width="3"/>'
                "</svg>",
                encoding="utf-8",
            )
            paper = PaperBuilder(
                "大跨度连续刚构桥悬臂浇筑施工线形控制与监测技术",
                authors=None,
                affiliation=None,
                abstract=(
                    "针对某特大桥主跨悬臂浇筑施工线形偏差控制难题，依据现行设计规范与"
                    "实测应力应变数据，构建考虑混凝土徐变与温度梯度$\\Delta T$的线形预测方法。"
                ),
                keywords=["悬臂浇筑", "线形控制", "施工监测", "预应力混凝土"],
                template="gbt7714",
                page_size="a4",
                language="zh",
            )
            paper.add_section(
                "1 引言与工程概况",
                "某跨江特大桥主桥采用 $(75+135+75)\\,\\mathrm{m}$ 预应力混凝土连续刚构体系。"
                "设计荷载与材料参数执行[gb50010]和[jtg_d60]，施工线形预测参考[li2024bridge]。",
                label="sec:intro",
            )
            paper.add_section(
                "2 关键技术与检测方案",
                "挂篮预压与立模标高控制按{ref:sec:intro}所述工况开展，监测布置见{ref:fig:scheme}。",
                label="sec:method",
            )
            paper.add_figure(str(svg_file), "悬臂施工监测测点布置示意", label="fig:scheme")
            paper.add_equation(
                r"H_{\mathrm{set}} = H_{\mathrm{design}} + f_{\mathrm{pre}} + \Delta_{\mathrm{creep}}",
                label="eq:camber",
            )
            paper.add_section(
                "3 工程应用与成效分析",
                "依据{ref:eq:camber}调整各节段预拱度，实测合龙偏差汇总于{ref:tab:closure}。",
                label="sec:app",
            )
            paper.add_table(
                ["监测断面", "设计标高 (m)", "实测偏差 (mm)", "规范限值 (mm)"],
                [
                    ["中跨合龙段", "48.620", "+4.2", "±15.0"],
                    ["边跨现浇段", "45.180", "-2.8", "±15.0"],
                ],
                caption="主桥合龙段标高实测与规范限值对比",
                label="tab:closure",
            )
            paper.add_section(
                "4 结论与展望",
                "工程应用表明，本施工监控方案使全桥线形平顺、内力满足[gb50010]要求。",
                label="sec:conc",
            )
            paper.add_references_from_bibtex(str(bib_target))
            paper.save(str(docx_target))
            return AgentResult(success=True, text_output=f"已生成最终 Word 稿：{docx_target}")

        observed_steps.append(("light_verify", allowed))
        assert docx_target.is_file() and docx_target.stat().st_size > 0
        return AgentResult(success=True, text_output="轻量质量核查通过，准予交付。")

    monkeypatch.setattr(wf_runner, "create_llm_client", lambda **kwargs: FakeClient())
    monkeypatch.setattr(wf_runner, "run_agent", fake_run_agent)

    async def _collect():
        return [
            frame
            async for frame in wf_runner.run_registered_workflow(
                wf,
                "根据工程施工方案与监测数据快速撰写中文工程职称论文",
                "test-model",
                tmp_path,
                out_dir,
            )
        ]

    frames = asyncio.run(_collect())
    assert frames[-1]["status"] == "success"
    assert [name for name, _ in observed_steps] == [
        "gather_material",
        "draft_docx",
        "light_verify",
    ]
    assert "lookup_standard_clause" in observed_steps[0][1]
    assert "lookup_standard_clause" in observed_steps[1][1]
    for step_id in ("gather_material", "draft_docx", "light_verify"):
        ckpt = json.loads((out_dir / ".ra" / "workflow" / f"{step_id}.json").read_text(encoding="utf-8"))
        assert ckpt["status"] == "complete"

    assert docx_target.is_file()
    with zipfile.ZipFile(docx_target, "r") as zf:
        styles_root = ET.fromstring(zf.read("word/styles.xml"))
        doc_root = ET.fromstring(zf.read("word/document.xml"))

    # 1) A4 page dimensions
    pg_sz = doc_root.find(f".//{{{W_NS}}}pgSz")
    assert pg_sz is not None
    assert int(pg_sz.get(f"{{{W_NS}}}w", "0")) == pytest.approx(int(round(A4_WIDTH_INCHES * 1440)), abs=15)
    assert int(pg_sz.get(f"{{{W_NS}}}h", "0")) == pytest.approx(int(round(A4_HEIGHT_INCHES * 1440)), abs=15)

    # 2) No *Theme font attributes; explicit Chinese fonts (黑体/宋体) applied
    east_asia_fonts: set[str] = set()
    for rfonts in list(styles_root.iter(f"{{{W_NS}}}rFonts")) + list(doc_root.iter(f"{{{W_NS}}}rFonts")):
        for attr in THEME_ATTRS:
            assert attr not in rfonts.attrib, f"Unexpected {attr} in rFonts"
        ea = rfonts.get(f"{{{W_NS}}}eastAsia")
        if ea:
            east_asia_fonts.add(ea)
    assert {"黑体", "宋体"} <= east_asia_fonts

    # 3) No unresolved [key] / {ref:...} / placeholder; Chinese cross-refs & GB/T 7714 [S] intact
    doc_text = "".join(t.text or "" for t in doc_root.iter(f"{{{W_NS}}}t"))
    for leaked in ("[gb50010]", "[jtg_d60]", "[li2024bridge]", "{ref:", "[Author Name]"):
        assert leaked not in doc_text
    assert "图 1" in doc_text
    assert "表 1" in doc_text
    assert "式 (1)" in doc_text
    assert "第 1 节" in doc_text
    assert "中华人民共和国住房和城乡建设部. 混凝土结构设计规范: GB 50010-2010[S]." in doc_text
    assert "中华人民共和国交通运输部. 公路桥涵设计通用规范: JTG D60-2015[S]." in doc_text

    # 4) OMML math elements present & readable via python-docx
    assert list(doc_root.iter(f"{{{M_NS}}}oMath"))
    paragraphs = [p.text for p in Document(str(docx_target)).paragraphs if p.text.strip()]
    assert any("1 引言与工程概况" in p for p in paragraphs)
    assert any("4 结论与展望" in p for p in paragraphs)
