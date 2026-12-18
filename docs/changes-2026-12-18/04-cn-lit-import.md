# T4：中文文献批量本地核验引导 + CNKI 在线通道可行性 Spike

- 日期：2026-12-18
- 角色：T4 项目工程师
- 范围：中文文献批量导入（.ris/.bib）解析、字段清洗、去重、入库与本地核验；SourcesView 中文文献导入引导与结果反馈；CNKI/万方在线通道可行性 Spike 文档。
- 独占文件约束：仅修改下列文件；未触碰 `frontend/src/views/LibraryView.tsx`、`frontend/src/components/research/*`、`web/routes_rebuttal.py`、`workflows/registry.py`。`research_assistant/context/sources.py` 经评估无需扩展，未改动。

## 一、改动文件

| 文件 | 类型 | 改动摘要 |
|---|---|---|
| `research_assistant/tools/citation_import.py` | 修改 | 增强 RIS/BibTeX 解析与字段清洗（知网/万方/NoteExpress 常见字段、中文作者/标题、GB/T 文献类型标记、卷期页码、DOI/URL/ISSN/ISBN/关键词）；新增 `normalize_citation_entry`、`detect_citation_format`、`parse_citation_text`；`_format_entry_bibtex` 写出扩展字段；保持 `parse_ris_text` / `parse_bibtex_text` 既有签名与行为兼容 |
| `research_assistant/web/routes_sources.py` | 修改 | `/sources/upload` 支持 `.ris`（连同既有 `.bib`）批量上传：解析题录、清洗校验、批内与库内去重、同步 `references/project_library.bib`、写入 `SourceStore` 题录笔记（源名使用中文标题，便于本地核验命中），返回 `citation_import` 汇总（total/imported/duplicates/failed/entries/failed_entries/warnings/files）；缺标题等失败条目明确返回原因，不静默丢弃；解析失败/编码错误/不支持格式/超限返回明确 415/422/413；`/sources/import-identifier` 复用清洗逻辑并返回 `failed_count` / `failed_entries` / `warnings` |
| `frontend/src/views/SourcesView.tsx` | 修改 | 新增「中文文献批量导入（知网 / 万方 / NoteExpress）」引导区：导出步骤说明、拖入区域（拖拽触发上传）、`.ris` 文件选择器支持、导入结果反馈（成功/重复/失败条数、失败原因列表、字段清洗提示折叠列表） |
| `tests/test_t4_cn_lit_import.py` | 新增 | 后端单测与 FastAPI 集成测试（7 个用例）：CNKI RIS GB18030 批量上传与 `verified_local_source` 核验、万方 BibTeX 批内/跨次去重与缺字段提示及字段清洗、非法格式/不可解析/不可解码/超限提示、工作区路径上传与路径穿越拦截、`import-identifier` 文本清洗与失败条目、格式检测与规范化单测 |
| `frontend/src/views/__tests__/cnLiteratureImport.dom.test.tsx` | 新增 | 前端测试（3 个用例）：引导文案/拖入区/accept 属性、拖入 `.ris` 上传并展示成功/重复/失败条数与失败原因及清洗提示、422 解析失败错误提示 |
| `docs/spikes/cnki-online-channel-feasibility.md` | 新增 | CNKI/万方公开第三方检索 API 现状、合规与 ToS 风险、机构通道可能性、备选方案对比与明确结论/建议 |
| `docs/changes-2026-12-18/04-cn-lit-import.md` | 新增 | 本报告 |

## 二、关键改动说明

### 1. 解析与字段清洗（`citation_import.py`）

- **RIS**：支持 `TY/TI/T1/AU/A1/PY/Y1/DA/Y2/JO/JF/T2/JA/J2/VL/IS/SP/EP/DO/DI/AB/N2/UR/L1/L2/PB/ID/SN/KW/LA/ER`；`SN` 自动区分 ISSN/ISBN；`KW` 多条合并；续行支持摘要/标题/关键词；支持 BOM；新增会议、书籍、学位论文等 RIS 类型映射。
- **BibTeX**：支持 `@string` 宏与 `#` 拼接（复用 `_parse_fields`）；清洗 LaTeX 保护括号与 `\textit{}`/`\&`/`\%` 等标记；`pages` 的 `--`/`–`/`—` 统一为 `-`；作者支持 `and`（大小写不敏感）、`;`/`；`、中文逗号分隔（保留 `Zhang, Wei` 西文形式）；`venue` 回退 `journal → booktitle → school → institution`；提取 `issn`/`isbn`/`keywords`/`language`。
- **字段清洗 `normalize_citation_entry`**：去除标题末尾 GB/T 文献类型标记（如 `[J]`、`[D]`、`[EB/OL]`）；年份从 `2023-05-15`/`2023年` 等提取；卷期去除 `第…卷`/`第…期`/括号；页码范围规范化；DOI 统一剥离 `https://doi.org/` 前缀并校验 `10.xxxx/...`，无效 DOI 清空并给出 warning（不编造 DOI）；非 http/https URL 清空并 warning；缺标题为 error（计入失败并返回原因），缺作者/年份/期刊给出 warning。
- **格式检测 `detect_citation_format` / `parse_citation_text`**：按扩展名或内容（`@type{`、`TY  -` 等）自动识别 RIS/BibTeX；无法识别返回空。
- **BibTeX 输出**：`_format_entry_bibtex` 在原有 `format_result_as_bibtex` 基础上补充 `issn`/`isbn`/`keywords`/`school`/`language` 字段，避免中文题录扩展信息丢失。

### 2. 批量入库与去重（`routes_sources.py`）

- `/api/sources/upload` 允许扩展名新增 `.ris`；multipart 与工作区 JSON `path` 两种入口均支持。
- 上传 `.ris`/`.bib` 时：
  1. 读取文本使用 `_read_text_preserving`（UTF-8-SIG / UTF-16 BOM / UTF-8 / GB18030），失败返回 422「无法识别文件编码」；沿用 `_stream_upload_to_file` 的 50MB 流式上限与 `safe_resolve` 路径围栏。
  2. 解析不到任何题录返回 422，并提示从知网/万方/NoteExpress 导出 RIS/BibTeX；已落盘临时目标会清理。
  3. 保留原行为：原始 `.ris`/`.bib` 文件仍持久化到 `sources/uploads/` 并作为文本资料入库（兼容既有测试与检索）。
  4. 逐条清洗校验；失败条目进入 `failed_entries`（含 index/title/reason），不静默丢弃。
  5. 通过 `sync_entries_to_bib` 同步 `references/project_library.bib`（DOI 或规范化标题+年份去重）。
  6. 批内去重键：有 DOI 用 DOI，否则用「规范化标题 + 年份」；对 `SourceStore` 已有资料按 DOI 或规范化标题（中文 ≥4 字、其他 ≥6 字做包含匹配）判断是否已存在题录笔记/全文。
  7. 状态判定：批内重复，或「bib 已存在且本地资料库已存在」→ `duplicate`（不新增笔记）；其余 → `imported`（缺失笔记时写入 `SourceStore`，题录笔记源名取中文标题 `<标题>.md`，正文含标题/作者/年份/期刊/卷期页码/DOI/URL/ISSN/ISBN/关键词/BibTeX Key/导入来源与摘要）。
  8. 返回 `citation_import` 汇总：`total/imported/duplicates/failed/files/entries/failed_entries/warnings/bib_path`。
- `/api/sources/import-identifier`：RIS/BibTeX 文本解析改用 `parse_citation_text` + `normalize_citation_entry`，跳过失败条目并在响应中返回 `failed_count`/`failed_entries`/`warnings`；全部失败返回 422 并说明原因；题录笔记命名改为中文标题（与批量导入一致，提升 `verified_local_source` 命中稳定性）。

### 3. 前端（`SourcesView.tsx`）

- 新增 `data-testid="cn-lit-import-guide"` 引导区：说明知网（CNKI）检索结果页勾选文献 → 导出与分析/导出文献 → EndNote/RIS 或 BibTeX；万方选中文献 → 导出 → RIS/BibTeX；NoteExpress 导出 RIS/BibTeX（UTF-8/GB18030 均可）。
- 新增 `data-testid="cn-lit-dropzone"` 拖入区域（`onDragOver`/`onDragLeave`/`onDrop`，拖入即调用既有上传流程，支持多文件）。
- 文件选择器 `accept` 增加 `.ris`；导入说明文案补充 RIS。
- 新增 `data-testid="cn-lit-import-result"` 结果面板：展示「成功 X 条，重复 Y 条，失败 Z 条」、失败条目原因列表、可折叠的字段清洗提示；notice 与 toast 同步反馈。非文献批量上传保持原有「已导入 N 份资料」提示不变。

### 4. Spike 文档结论（`docs/spikes/cnki-online-channel-feasibility.md`）

- 结论：公开渠道未见 CNKI/万方面向个人开发者、可自助申请的第三方题录检索 API；不建议网页抓取/模拟登录/复用机构 Cookie；维持本地导出导入 + `SourceStore` 本地核验为主，Crossref/OpenAlex 仅补充带 DOI 中文条目；机构授权 API 仅在合同确认后以独立 provider 方式评估。文档未编造不存在的 API 或条款编号。

## 三、验证命令与结果

环境说明：当前为隔离 Linux 沙箱（Python 3.10.12，Node v22.24.0）。为运行测试在沙箱用户目录安装了 pytest/fastapi/httpx/pymupdf 等依赖（未写入仓库）；在 `frontend/node_modules` 中以 `npm install --no-save --ignore-scripts @rollup/rollup-linux-x64-gnu` 补装 Linux Rollup 原生二进制（未改 `package.json`/`package-lock.json` 内容）。**Windows 本机 `.venv` 未复跑**。

| 检查 | 命令 | 结果 |
|---|---|---|
| Ruff | `python3 -m ruff check research_assistant tests/test_t4_cn_lit_import.py` | `All checks passed!`（exit 0） |
| Mypy（项目目标平台） | `python3 -m mypy --platform win32 research_assistant` | `Success: no issues found in 129 source files` |
| Mypy（Linux 平台判定） | `python3 -m mypy research_assistant` | 1 error：既有 `research_assistant/tools/frozen_exec.py:218: error: Unused "type: ignore" comment [unused-ignore]`（平台差异，非本次改动；另 `web/ws.py:402` 为 note） |
| 后端相关测试 | `python3 -m pytest -p no:cacheprovider -q tests/test_t4_cn_lit_import.py tests/test_w3_sources_import.py tests/test_w1_runtime_web.py tests/test_p4_zotero_oa_standards.py tests/test_phase6_oa_rebuttal.py tests/test_wave2_citations_gates.py tests/test_non_doi_english_carriers.py tests/test_audit2_web_routes.py tests/test_phase0_phase1_routes_llm.py tests/test_p1_web_contracts.py` | **199 passed**（实测耗时 29.57s） |
| 新增后端测试单跑 | `python3 -m pytest -p no:cacheprovider -q tests/test_t4_cn_lit_import.py`（此前沙箱无 conftest 运行） | 7 passed（约 2.25s） |
| TypeScript | `cd frontend; npx tsc --noEmit` | exit 0，无类型错误 |
| 前端新增测试 | `cd frontend; npx vitest run src/views/__tests__/cnLiteratureImport.dom.test.tsx` | 3 passed（沙箱首次运行含收集/环境初始化约 63.90s） |
| 前端相关回归 | `cd frontend; npx vitest run src/views/__tests__/w3ResearchFeatures.dom.test.tsx src/views/__tests__/p4WebRebuttalUi.dom.test.tsx src/views/__tests__/phase6AcademicFeatures.dom.test.tsx src/views/__tests__/audit2Fixes.dom.test.tsx src/views/__tests__/viewsAuthAndActions.dom.test.tsx src/components/tasks/__tests__/workspaceProfileIsolation.dom.test.tsx` | 6 files / 45 passed（沙箱慢挂载实测约 291.52s） |

验收对照：
- 拖入知网/万方导出的 `.ris`/`.bib` 能解析、去重入库并识别为 `verified_local_source`：由 `tests/test_t4_cn_lit_import.py` 的 CNKI RIS（GB18030）与万方 BibTeX 用例覆盖（含 `_match_local_source_store` 返回 `verified_local_source`，覆盖带 DOI 与无 DOI 中文条目；重复上传全部判重且不重复写 bib/笔记）。
- 前端有导入引导与结果反馈：由 `cnLiteratureImport.dom.test.tsx` 覆盖。
- Spike 文档给出明确结论：见 `docs/spikes/cnki-online-channel-feasibility.md`。
- 只改独占文件：见“一、改动文件”。

## 四、未验证项

- **Windows 本机 `.venv` 未复跑**：`.\.venv\Scripts\pytest.exe`、`ruff.exe`、`mypy.exe`、`npm run test`、`npm run build` 未在 Windows 执行；沙箱无法运行 Windows cp313 可执行文件。
- **全量后端测试未跑**：本次仅运行与资料库/引文导入/引文核验/路由相关的 10 个测试文件（199 passed）；未跑全量 `pytest --cov`。
- **前端全量测试与构建未跑**：仅跑新增用例与 6 个 SourcesView 相关测试文件；未跑 `npm run coverage` / `npm run build`，因此 `research_assistant/web/static/` 未重新构建（前端静态资源仍为旧构建，部署前需在 Windows 本机执行 `npm run build`）。
- **真实导出文件未全量抽样**：测试样例按常见 RIS/BibTeX 字段构造（含 GB18030 编码、UTF-8 BOM、中文作者分隔、卷期页码/DOI 清洗、NoteExpress 风格字段），未收集真实知网/万方导出的全部变体（如学位论文、报纸、专利等特殊类型）。
- **真实浏览器拖拽未验证**：仅 jsdom 模拟 drop 事件；未在真实浏览器/桌面端走查拖拽与样式。
- **Spike 未做登录后/付费渠道核查**：未登录机构账号、未联系数据库商、未实测任何非公开接口，结论基于公开信息，具体以官方合同与条款为准。
- **沙箱副产物说明**：沙箱内 `git checkout -- frontend/package.json` 等操作失败后在挂载目录留下 0 字节 `.git/index.lock`（沙箱挂载权限无法删除），且 `frontend/package.json` 虽已按 HEAD 字节内容还原，但 `git status` 可能因索引未刷新仍显示 `M`。请在 Windows 本机确认并删除 `.git/index.lock`（若存在），再执行 `git status` 核对 `frontend/package.json` 无实际差异。`frontend/node_modules/@rollup/rollup-linux-x64-gnu` 为沙箱补装（node_modules 通常不入库，未改 `package.json`/`package-lock.json`）。

## 五、回滚方式

```powershell
Set-Location "D:\vscode files\research-assistant-v3"
git checkout -- research_assistant/tools/citation_import.py research_assistant/web/routes_sources.py frontend/src/views/SourcesView.tsx
Remove-Item tests/test_t4_cn_lit_import.py, frontend/src/views/__tests__/cnLiteratureImport.dom.test.tsx, docs/spikes/cnki-online-channel-feasibility.md, docs/changes-2026-12-18/04-cn-lit-import.md
```

注意：上述三个已跟踪文件若在本次改动前已含其他未提交修改，请按本报告“一、改动文件”条目手工还原，勿整文件 `git checkout`；`research_assistant/context/sources.py` 本次未改动，无需回滚。
