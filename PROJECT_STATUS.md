# PROJECT_STATUS — 研究助手 (research-assistant-v3)

> 当前版本 **v3.10.6**（2026-12-17）。历史版本的发布说明与过程流水已归档至 [`docs/archive/PROJECT_STATUS_HISTORY.md`](docs/archive/PROJECT_STATUS_HISTORY.md)。

## 当前版本能力摘要（v3.10.6）

- **主交付形态**：单栏 Word（`.docx`）学术成稿，经 `PaperBuilder`（`research_assistant/docgen/`）生成，支持原生 OMML 数学公式、纯 Python CSL 参考文献格式化（IEEE / APA 7 / GB/T 7714 / Nature / Springer）、Word 批注锚点读取（`read_document`）与原生 OOXML Track Changes（`w:ins` / `w:del`）修订导出（`docx_diff`，已接入 Web 变更页 `WorkspaceChangesPane` 与任务文件面板 `TaskFilesPanel`）。**Word-only：无 `.docx` → PDF 转换实现，也无期刊模板选择器。**
- **论文流水线**：`PLAN → ANALYSIS → RESEARCH ∥ FIGURES → ASSEMBLE → GATES → REVISION（≤3 轮）→ FINALIZE`，可断点续跑；`analysis` 阶段已作为独立步骤进入任务 DAG（`task_steps`/步骤帧/阶段重置均包含 `analysis`），任务详情页展示分析快照（输入数据 SHA-256、核心统计指标、Python 脚本快照与阶段耗时/tokens；旧运行缺少快照时静默隐藏）；`paper` 任务弹窗可挂接 `.csv/.xlsx/.docx/.pdf` 等附件并经 `data_files` 复制到任务目录供 `analysis` 阶段发现。`CitationGate` / `ClaimGroundingGate` / `DocGate` / `FigureGate` 四重门禁失败时阻止发布 `final/manuscript.docx`。
- **引文核验**：`academic_search` 并发检索 8 个国际学术源（Crossref / OpenAlex / Elsevier / Springer / Semantic Scholar / arXiv / PubMed / DBLP），配合 `snowball_citations` 引文滚雪球、`verify_citations` 多状态核验（含 DOI 404、撤稿、ISBN、arXiv→DataCite）与 `fix_bibtex`；`CitationGate` 中 `verification_rate` 为原始 `verified / total`，`exemption_adjusted_rate` 为豁免调整后通过率（阈值仅比较该值）；死 DOI/撤稿/网络错误/unverified 硬失败，中文无 DOI 与标准条目按比例豁免（兼容默认与 `cn_eng` 体系总豁免上限 75%，`sci_en` 体系收紧至 15%，可配置 `max_exemption_ratio`；非 DOI 载体上限 25%），豁免条目在报告与前端明确列出（Bib Key / Year / Authors / Source / Title），且**豁免不等于通过或已独立核验**；中文及非 DOI 文献可经本地资料库认证为 `verified_local_source`。
- **双体系工作区隔离（`sci_en` vs `cn_eng`）**：单平台支持两套按工作区隔离的学术体系配置，持久化于 `<workspace>/.ra/workspace_profile.json`（或通过 `RA_DEFAULT_PROFILE` 指定默认体系；未配置的工作区保持向后兼容默认模式），可通过侧栏徽标、空白新会话快捷选择器或工作区弹窗（`PUT /api/workspace/profile`）随时切换：
  - **国际学术系统（`sci_en`）**：隐藏 `quick_zh_paper` 与国内基金技能（`research-grants`），默认英文 IMRaD / IEEE·APA·Nature·Springer CSL，优先 8 个国际源 + Zotero/OA，`CitationGate` 豁免总上限收紧至 **15%**（非 DOI 载体 25%）；`paper` 模板支持直接挂接数据附件。
  - **中文工程与学术系统（`cn_eng`）**：置顶 `quick_zh_paper` 并保留全部 13 个技能，默认中文 A4 + GB/T 7714-2015，突出本地中文文献与工程规范库（`verified_local_source`）导入核验，`CitationGate` 豁免总上限 **75%**（非 DOI 载体 25%）。
- **声明式工作流**：`workflows/registry.py` 提供 7 个内置角色（6 个深度科研角色 + 仅用于 `pre_submission_check` 节点归属、不承担 LLM 写作的 `precheck_auditor`）与 **6 个**声明式工作流（`paper`、`quick_zh_paper`、`research_sprint`、`data_analysis`、`rebuttal`、`pre_submission_check`）；实验性动态 Python 工作流已归档至 `archive/dynamic-workflow-v3.10.2` 分支。`quick_zh_paper` 模板内置工程师向导表单（工程信息、核心工艺、检测数据拖拽上传、资料库规范勾选/手填、目标字数与版式）。`pre_submission_check`（投稿前体检）为确定性门禁编排（无 LLM 写作角色）：输入外部 `.docx` 稿件 + 可选 `.bib`/数据（`.json/.csv/.tsv`），输出结构化报告（`precheck_report.json` + Markdown 摘要）与可选问题清单版 `.docx`（不修改原稿），双版本 Track Changes 仅在后续提供修订版时可用；`ClaimGroundingGate` 仅作启发式弱提示，引文豁免条目标注「未独立核验」且存在豁免时整体状态降为需人工复核（**不把豁免写成通过**）；专用执行器入口为 `POST /api/precheck/run`，paper 任务详情页展示同口径「论文出厂体检卡」；Web 端在任务模板下拉框选择该工作流时改为渲染专用体检表单（上传/工作区路径 `.docx`、可选 `.bib`/数据、期望章节、导出问题清单版与高级阈值），不显示通用「开始执行」，对话页快捷卡片与对话转任务弹窗均跳转该专用表单。
- **资料库与返修**：PDF/DOCX/MD/TXT/BibTeX/RIS 导入、中文文献 `.ris`/`.bib` 批量导入（知网/万方/NoteExpress 导出，自动清洗中文字段与作者、批内/库内去重、同步写入 `project_library.bib` 与本地资料库，可核验为 `verified_local_source`）、Zotero 只读快照同步、DOI/arXiv/PMID 一键 OA 全文入库、工程规范条款检索（`lookup_standard_clause`）、keyword/semantic/hybrid 检索与页码/条款锚点；资料库「已导入资料」区支持一键导出 BibTeX（`.bib`）与 Zotero 兼容 RIS（`.ris`）（前端经带鉴权 `api.download` 调用 `GET /api/sources/library.bib|ris` 并解析 `Content-Disposition` 文件名）；Rebuttal 审稿返修矩阵持久化，支持审稿意见文件导入（`.docx/.pdf/.txt/.md`，无法识别片段以 warnings 展示）、`Response_Letter.docx` 原生 Word 回复信导出、原稿 vs 修订稿 Word Track Changes 修订版导出（必须同时提供两份 `.docx`，不支持单文件自动修订），原 Markdown 回复信导出保留。
- **运行时与安全**：SQLite WAL 持久化任务/会话/审批/资料库，断线事件回放、产物版本 diff/恢复、`run_python` 持久化 Python 内核、受限进程或 Docker 执行隔离、工作区路径围栏与凭据路径硬拒、本地 Web `127.0.0.1` 绑定 + Origin/Token 守卫。
- **技能与前端**：`.claude/skills/` 内置 13 个领域技能 + `_shared/` 公共运行时；React 18 三工作面（对话 `/`、任务 `/runs`、资料 `/library`）与 pywebview 桌面壳；写作/执行入口收敛为「对话」中转任务 →「任务模板」下拉框（**6 个工作流** + 单代理快跑），对话页空白新会话首屏与任务页顶部三张快捷卡片按 `sci_en` / `cn_eng` 体系切换（`sci_en`：生成科研初稿 / 投稿前体检 / 审稿返修；`cn_eng`：职称论文快写 / 工程稿件体检 / 数据分析与制图；未设画像默认 `sci_en`），仅打开对应任务模板表单并预填默认配置、不新增平行入口；对话转任务弹窗模板下拉与任务入口共用当前体系可见标准工作流（含 `pre_submission_check`）与「快速直出」（`single`）；旧深链 `/tasks/board`、`/tasks/history`、`/scheduler`、`/papers`、`/changes`、`/threads/*`、`/notifications` 已不再重定向（改用 `/runs`、`/library`、`/artifacts` 等）。
- **工具**：14 个核心注册工具 + 5 个资料/规范与记忆扩展工具（共 19 个）。

## 已知问题 / 边界（v3.10.6）

- 中文文献在线检索与核验断链：无 CNKI/万方等中文在线源，中文文献需从本地资料库导入后本地核验，国际源仅作补充。
- 悬空/冻结 API（V2 阶段 4-2 非破坏性冻结）：以下端点前端暂无消费者，未删除以免破坏既有测试与兼容性，按内部/实验接口标记保留——OpenAPI `summary` 带 `[internal]` / `[experimental]` 前缀，成功响应附带 `X-RA-API-Status: internal|experimental` 响应头，后续需决定接线或删除：
  - `GET/POST /api/artifacts/reviews`、`GET /api/artifacts/reviews/{review_id}`、`.../provenance`、`.../preview`、`.../diff`、`POST .../request-changes`（审阅中心 7 端点，`internal`）；
  - `GET /api/tasks/{task_id}/agents`（Agent roster，`experimental`）；
  - `POST /api/tasks/{task_id}/steps/{step_id}/skip|takeover`（节点人工控制，`experimental`）；
  - `POST /api/project/import`（研究包 ZIP 导入，`experimental`）；
  - `GET /api/research/overview`（工作区只读统一视图，`internal`）；
  - 持久化审批收件箱等仅有后端 API，前端暂无对应入口。
- 无 PDF 转换与投稿包导出：核心交付为 Word `.docx`；可选本机 `.docx` → PDF 导出已在 `docs/spikes/optional-pdf-export-evaluation.md` 评估，建议延后（不内置 Word/LibreOffice、不增加安装包体积）。
- 投稿前体检边界：`ClaimGroundingGate` 仅作启发式弱提示（不承诺语义级核验）；引文豁免不等于通过或已独立核验，存在豁免时状态为需人工复核；`pre_submission_check` 专用确定性执行器入口为 `POST /api/precheck/run`，任务模板下拉选择该工作流时前端改为渲染专用体检表单（不显示通用「开始执行」），普通任务提交链路的通用多 Agent 调度不适用于该无 LLM 写作角色工作流；双版本 Track Changes 仅在用户提供修订版 `.docx` 后可用，不做单文件自动修订。
- Rebuttal 边界：Track Changes 修订版导出必须同时提供原稿与修订稿 `.docx`；`Response_Letter.docx` 导出当前覆盖整个返修矩阵（无按导入批次过滤）。
- 中文文献无 CNKI/万方在线检索 API（见 `docs/spikes/cnki-online-channel-feasibility.md`，不实现网页抓取/模拟登录）。
- 阅读层无批注/笔记与 Zotero 回写。

## 路线图

1. 中文文献检索/核验补位：本地 `.ris`/`.bib` 批量导入引导与字段清洗已完成；CNKI/万方在线通道评估结论为暂不做（不承诺在线 API/抓取），后续视机构授权与官方文档再评估独立 provider。
2. 统一论文步骤定义与真实执行阶段（`analysis` 已进入任务 DAG）已完成；继续决定冻结 API（审阅中心 / Agent roster / skip-takeover / project-import / research-overview）的接线或移除。
3. 投稿与返修最后一公里：审稿意见文件导入、`Response_Letter.docx` 导出、原稿 vs 修订稿 Track Changes 导出、投稿前体检已完成；可选 `.docx` → PDF 转换评估后延后，投稿包导出待后续规划。
4. 阅读层笔记/高亮与资料库检索/引用增强（资料库 `.bib`/`.ris` 一键导出已完成）。

## 历史记录

- 完整历史发布说明、交接记录与过程流水（v3.10.5 及更早，含 v3.10.5、v3.10.0、v3.9.0、v3.8.0、v3.7.4 等）见 [`docs/archive/PROJECT_STATUS_HISTORY.md`](docs/archive/PROJECT_STATUS_HISTORY.md)。
