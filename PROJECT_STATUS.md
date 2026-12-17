# PROJECT_STATUS — 研究助手 (research-assistant-v3)

> 当前版本 **v3.10.6**（2026-12-17）。历史版本的发布说明与过程流水已归档至 [`docs/archive/PROJECT_STATUS_HISTORY.md`](docs/archive/PROJECT_STATUS_HISTORY.md)。

## 当前版本能力摘要（v3.10.6）

- **主交付形态**：单栏 Word（`.docx`）学术成稿，经 `PaperBuilder`（`research_assistant/docgen/`）生成，支持原生 OMML 数学公式、纯 Python CSL 参考文献格式化（IEEE / APA 7 / GB/T 7714 / Nature / Springer）、Word 批注锚点读取（`read_document`）与原生 OOXML Track Changes（`w:ins` / `w:del`）修订导出（`docx_diff`，已接入 Web 变更页 `WorkspaceChangesPane` 与任务文件面板 `TaskFilesPanel`）。**Word-only：无 `.docx` → PDF 转换实现，也无期刊模板选择器。**
- **论文流水线**：`PLAN → RESEARCH ∥ ANALYSIS / FIGURES → ASSEMBLE → GATES → REVISION（≤3 轮）→ FINALIZE`，可断点续跑；`CitationGate` / `ClaimGroundingGate` / `DocGate` / `FigureGate` 四重门禁失败时阻止发布 `final/manuscript.docx`。
- **引文核验**：`academic_search` 并发检索 8 个国际学术源（Crossref / OpenAlex / Elsevier / Springer / Semantic Scholar / arXiv / PubMed / DBLP），配合 `snowball_citations` 引文滚雪球、`verify_citations` 多状态核验（含 DOI 404、撤稿、ISBN、arXiv→DataCite）与 `fix_bibtex`；`CitationGate` 中 `verification_rate` 为原始 `verified / total`，`exemption_adjusted_rate` 为豁免调整后通过率（阈值仅比较该值）；死 DOI/撤稿/网络错误/unverified 硬失败，中文无 DOI 与标准条目按比例豁免（兼容默认与 `cn_eng` 体系总豁免上限 75%，`sci_en` 体系收紧至 15%，可配置 `max_exemption_ratio`；非 DOI 载体上限 25%），豁免条目在报告与前端明确列出（Bib Key / Year / Authors / Source / Title）；中文及非 DOI 文献可经本地资料库认证为 `verified_local_source`。
- **双体系工作区隔离（`sci_en` vs `cn_eng`）**：单平台支持两套按工作区隔离的学术体系配置，持久化于 `<workspace>/.ra/workspace_profile.json`（或通过 `RA_DEFAULT_PROFILE` 指定默认体系；未配置的工作区保持向后兼容默认模式），可通过侧栏徽标、空白新会话快捷选择器或工作区弹窗（`PUT /api/workspace/profile`）随时切换：
  - **国际学术系统（`sci_en`）**：隐藏 `quick_zh_paper` 与国内基金技能（`research-grants`），默认英文 IMRaD / IEEE·APA·Nature·Springer CSL，优先 8 个国际源 + Zotero/OA，`CitationGate` 豁免总上限收紧至 **15%**（非 DOI 载体 25%）；`paper` 模板支持直接挂接数据附件。
  - **中文工程与学术系统（`cn_eng`）**：置顶 `quick_zh_paper` 并保留全部 13 个技能，默认中文 A4 + GB/T 7714-2015，突出本地中文文献与工程规范库（`verified_local_source`）导入核验，`CitationGate` 豁免总上限 **75%**（非 DOI 载体 25%）。
- **声明式工作流**：`workflows/registry.py` 提供 6 个内置角色与 5 个声明式工作流（`paper`、`quick_zh_paper`、`research_sprint`、`data_analysis`、`rebuttal`）；实验性动态 Python 工作流已归档至 `archive/dynamic-workflow-v3.10.2` 分支。
- **资料库与返修**：PDF/DOCX/MD/TXT/BibTeX 导入、Zotero 只读快照同步、DOI/arXiv/PMID 一键 OA 全文入库、工程规范条款检索（`lookup_standard_clause`）、keyword/semantic/hybrid 检索与页码/条款锚点；Rebuttal 审稿返修矩阵持久化并可导出 Markdown 回复信。
- **运行时与安全**：SQLite WAL 持久化任务/会话/审批/资料库，断线事件回放、产物版本 diff/恢复、`run_python` 持久化 Python 内核、受限进程或 Docker 执行隔离、工作区路径围栏与凭据路径硬拒、本地 Web `127.0.0.1` 绑定 + Origin/Token 守卫。
- **技能与前端**：`.claude/skills/` 内置 13 个领域技能 + `_shared/` 公共运行时；React 18 三工作面（对话 `/`、任务 `/runs`、资料 `/library`）与 pywebview 桌面壳；写作/执行入口收敛为「对话」中转任务 →「任务模板」下拉框（5 个工作流 + 单代理快跑），旧深链 `/tasks/board`、`/tasks/history`、`/scheduler`、`/papers`、`/changes`、`/threads/*`、`/notifications` 已不再重定向（改用 `/runs`、`/library`、`/artifacts` 等）。
- **工具**：14 个核心注册工具 + 5 个资料/规范与记忆扩展工具（共 19 个）。

## 已知问题 / 边界（v3.10.6）

- 中文文献在线检索与核验断链：无 CNKI/万方等中文在线源，中文文献需从本地资料库导入后本地核验，国际源仅作补充。
- 审阅中心（`/api/artifacts/reviews`）、任务 Agent roster（`/api/tasks/{id}/agents`）、节点 `skip`/`takeover`、`/api/project/import`、`/api/sources/library.bib|ris` 与持久化审批收件箱等仅有后端 API，前端暂无对应入口。
- 无 PDF 转换与投稿包导出；Rebuttal 回复信仅支持 Markdown 导出，无审稿意见文件导入。
- `analysis` 阶段未出现在任务 DAG 步骤定义中（`paper` 模板已支持直接挂接数据附件）。
- 阅读层无批注/笔记与 Zotero 回写；资料库 BibTeX/RIS 导出仅后端端点。

## 路线图

1. 中文文献检索/核验补位：导入引导与中文元数据通道，强化本地资料库核验的一等路径。
2. 统一论文步骤定义与真实执行阶段（补齐 `analysis` 步骤），并决定审阅中心/Agent roster/skip-takeover 的接线或移除。
3. 投稿与返修最后一公里：可选 `.docx` → PDF 转换、投稿包、审稿意见导入与回复信 `.docx` 导出。
4. 阅读层笔记/高亮与资料库导出 UI。

## 历史记录

- 完整历史发布说明、交接记录与过程流水（v3.10.5 及更早，含 v3.10.5、v3.10.0、v3.9.0、v3.8.0、v3.7.4 等）见 [`docs/archive/PROJECT_STATUS_HISTORY.md`](docs/archive/PROJECT_STATUS_HISTORY.md)。
