# T1：Rebuttal 工作台最后一公里闭环

- 日期：2026-12-18
- 对应任务：Rebuttal 工作台最后一公里闭环（审稿意见文件导入 / Response_Letter.docx 导出 / Track Changes 修订版导出）
- 前置说明：仓库中未找到 `docs/evaluation-2026-12-17/03-positioning.md`（`docs/` 下不存在 `evaluation-2026-12-17/` 目录），已改为参考现有 `docs/changes-2026-12-17/` 报告、`docs/USER_GUIDE.md` 及现有代码约定。
- 范围：仅修改以下文件
  - `research_assistant/web/routes_rebuttal.py`
  - `research_assistant/runtime/store_research_rebuttal.py`
  - `research_assistant/docgen/rebuttal_letter.py`（新建）
  - `frontend/src/components/research/RebuttalMatrixTab.tsx`
  - `tests/test_rebuttal_closure.py`（新建）
  - `frontend/src/views/__tests__/rebuttalClosure.dom.test.tsx`（新建）
  - `docs/changes-2026-12-18/01-rebuttal-closure.md`（本报告，新建）
- 未改动文件：`research_assistant/docgen/builder.py`、`research_assistant/docgen/docx_diff.py`（现有 `export_tracked_changes_docx` 已满足原生 `w:ins`/`w:del` 能力）、`frontend/src/views/LibraryView.tsx`（现有「审稿返修」标签页已承载返修界面，无需变更）、`research_assistant/workflows/registry.py`（由 T2 独占）。

## 改动文件与关键改动说明

### 1. `research_assistant/web/routes_rebuttal.py`

新增 3 个端点及配套解析/安全辅助函数（保留原有矩阵 CRUD 与工作流触发端点）：

1. **`POST /api/research/rebuttal/import`：审稿意见文件导入**
   - 接受 `multipart/form-data` 上传 `.docx` / `.pdf` / `.txt` / `.md`（任意上传字段名，优先 `file` / `files` / `upload`）；非 multipart 或非白名单扩展名分别返回 415。
   - 复用现有上传安全做法：
     - 文件名经 `chat_protocol._safe_upload_name` 消毒（剥离目录/盘符、非法字符、Windows 保留名、限长），并通过 `safe_resolve` 限制在 `<workspace>/reviews/uploads/` 内落盘；
     - 流式分块写入临时文件后原子 `os.replace`，默认上限 `MAX_REBUTTAL_UPLOAD_BYTES = 20MB`，超限返回 413 并清理临时文件；
     - `.docx` 解析前执行 `_validate_docx_archive`：校验 ZIP 结构、`[Content_Types].xml` 与 `word/document.xml` 存在、条目数 ≤2000，并逐条目流式解压计数，限制单条目 ≤20MB、解压总量 ≤50MB（`MAX_REBUTTAL_DOCX_UNCOMPRESSED_BYTES` / `MAX_REBUTTAL_DOCX_SINGLE_ENTRY_BYTES`），拦截 zip 炸弹与损坏文件；
     - 解析文本限制 ≤2,000,000 字符，拒绝含 NUL 的二进制内容与空文本；任何失败都会删除已落盘的上传文件。
   - 解析逻辑 `parse_review_entries` 支持：`Reviewer 1` / `Reviewer #2` / `R1` / `审稿人1` / `Editor`（映射为 `AE`）等审稿人标识；`Major` / `Minor` / `主要问题` / `次要问题` 标题与 `(Minor)` / `Minor:` 行内标记；`1.` / `1)` / `(1)` / `[1]` / `Comment 1:` / `-` / `•` 条目；无编号文本按空行分块兜底解析。
   - 无法识别的内容不会静默丢弃：空条目标记、过短片段、未归入条目的前言文本都会写入响应 `warnings`（带行号/片段）；完全没有可识别条目时返回 422 并在 `detail` 中附带首条 warning。
   - 解析结果通过 `PlatformStore.create_rebuttal_comments_batch` 在单个事务中批量写入，`reviewer` / `severity` / `comment`（原文摘录）写入现有字段，`metadata` 记录 `source_file`、`source_line`、`import_batch` 与 `core_concern`（规范化核心关切摘要，≤200 字）；响应返回 `entries`、`warnings`、`counts` 与上传文件相对路径。

2. **`GET /api/research/rebuttal/response-letter.docx`：Response_Letter.docx 导出**
   - 读取项目 Rebuttal 矩阵（空矩阵返回 404），调用新模块 `docgen.rebuttal_letter.export_response_letter_docx` 在临时目录生成原生 Word 回复信，以 `Content-Disposition: attachment; filename="Response_Letter.docx"` 返回（RFC 5987 安全头）。
   - 支持查询参数 `manuscript_title`、`journal` 写入抬头信息；现有前端 Markdown 导出保持不变。

3. **`POST /api/research/rebuttal/redline`：Word Track Changes 修订版导出**
   - 仅接受 multipart 同时上传 `original`（别名 `old`/`before`/`base`）与 `revised`（别名 `new`/`after`/`revision`）两个 `.docx` 文件；缺任一份返回 422 并明确提示“必须同时提供原稿与修订稿两个 .docx 文件，不支持单文件自动修订”。
   - 两份文件均执行扩展名校验（415）、大小上限与 `_validate_docx_archive` zip 炸弹校验，随后调用现有 `docgen.docx_diff.export_tracked_changes_docx` 生成带原生 `w:ins` / `w:del` 与 `w:trackRevisions` 的文档，返回文件名 `{原稿stem}_修订版.docx`。

### 2. `research_assistant/runtime/store_research_rebuttal.py`

新增 `create_rebuttal_comments_batch(*, project_id, comments)`：
- 写入前先完整校验所有条目（`comment` 非空、`severity ∈ {Major, Minor}`、`status ∈ {open, addressed, verified}`），任一非法则抛 `ValueError` 且不产生部分写入；
- 单次 `executemany` 事务插入，返回结果保持输入顺序并包含解码后的 `metadata`。

### 3. `research_assistant/docgen/rebuttal_letter.py`（新建）

独立于 `PaperBuilder`，直接使用 `python-docx` 构造 `Response_Letter.docx`：
- 设置中英文字体（Times New Roman / 宋体 / 黑体）与标题、正文样式；
- 正式回复信抬头：标题、稿件标题、期刊、日期、致编辑与审稿人引言（按内容自动选择中/英文模板）；
- **逐条审稿意见-修改位置对照表**：列 `序号 / 审稿人 / 级别 / 审稿意见 / 修改位置 / 作者回复`，表头加粗并底纹，使用 `Table Grid`；
- 按审稿人分组（`R1`、`R2`…、`AE` 自然排序）的详细逐条回复（审稿意见斜体引用 + 作者回复 + 稿件修改位置）；
- 结尾落款；所有文本经 `sanitize_xml_text` 清洗，空回复使用“（待补充）/ (To be completed)”占位。

### 4. `frontend/src/components/research/RebuttalMatrixTab.tsx`

- 新增审稿意见文件上传入口（`accept=".docx,.pdf,.txt,.md"`）与“导入审稿意见文件”按钮：调用 `api.upload` 上传，成功后将返回条目并入矩阵，展示导入摘要；`warnings` 以面板列表显式展示，不静默丢弃。
- 新增“导出 Response_Letter.docx”按钮：通过 `api.download` 带鉴权下载原生 Word 回复信；保留原“导出点对点回复信 (.md)”按钮。
- 新增 Word 修订版对比导出区：提供“原稿 .docx”“修订稿 .docx”两个文件选择框与“导出 Word 修订版 (.docx)”按钮（两个文件未同时选择时禁用），通过 `authedFetch` 以 FormData 提交，解析 `Content-Disposition` 文件名并触发浏览器下载。
- 抽出 `triggerBlobDownload` / `parseDispositionFilename` 本地辅助函数（未改 `api.ts`）。

### 5. 测试文件

- `tests/test_rebuttal_closure.py`（13 个用例）：
  - 批量写入原子性与顺序；
  - `.txt` / `.md`（中文）/ `.docx` / `.pdf` 导入解析，Reviewer / Major-Minor 映射，`metadata.source_line` / `core_concern`，未识别前言与空条目标记进入 `warnings`；
  - 安全异常：非白名单扩展名、非 multipart、超 20MB（monkeypatch 上限）、docx zip 炸弹（流式解压上限，断言 413 且无残留文件）、损坏 docx、空内容、路径穿越文件名 `../../evil_review.txt` 被限制在 `reviews/uploads/` 内；
  - `Response_Letter.docx` 导出（Content-Disposition、表格表头/行内容、详细回复段落、空矩阵 404）；
  - Track Changes 修订版导出（缺文件 422 且含“不支持单文件自动修订”、非 docx 415、损坏 docx 422、zip 炸弹 413、成功响应含 `_修订版.docx` 且 XML 含 `w:ins` / `w:del` / `w:trackRevisions`）。
- `frontend/src/views/__tests__/rebuttalClosure.dom.test.tsx`（2 个用例）：
  - 导入审稿意见文件 → 条目进入矩阵、摘要与 warnings 显示、导出 `Response_Letter.docx` 发起下载；
  - 修订版导出按钮需同时选择原稿与修订稿才可用，提交 FormData 含 `original` / `revised`，并解析 UTF-8 文件名 `draft_修订版.docx`。

### 6. 工作流钩子建议（未修改 `workflows/registry.py`，仅列出供 T2 参考）

- 可在 `rebuttal` 工作流的 `triage_comments` 步骤前增加“审稿意见文件导入”输入项：调用 `POST /api/research/rebuttal/import` 后，将返回的 `entries` 与 `warnings` 一并注入 `triage_comments` 提示词，要求模型优先核对 `warnings` 中未识别文本。
- 或在导入成功响应中返回的 `import_batch` 作为工作流输入元数据，便于 `draft_response` 阶段只针对本次导入批次生成回复，并在导出 `Response_Letter.docx` 时按批次过滤（当前导出为全矩阵）。

## 验证命令与结果

说明：当前会话 shell 为隔离 Linux 沙箱（Python 3.10.12），无法执行 Windows `.venv\Scripts\*.exe`（cp313 win_amd64）；**Windows 本机未复跑**。以下均为 Linux 沙箱实测（通过 pip 安装 fastapi 0.115.14、python-docx、httpx、pytest、pytest-asyncio、python-multipart、ruff、mypy）。

1. 新增后端测试：

```bash
python3 -m pytest -p no:cacheprovider -q tests/test_rebuttal_closure.py
```

结果：`13 passed, 1 warning`（warning 为 starlette TestClient 的 anyio 弃用提示）。

2. 相关后端回归测试：

```bash
python3 -m pytest -p no:cacheprovider -q \
  tests/test_rebuttal_closure.py tests/test_p4_web_rebuttal_mentions.py \
  tests/test_phase6_oa_rebuttal.py tests/test_docx_redline_api.py \
  tests/test_workspace_overview.py tests/test_audit2_web_routes.py
```

结果：`46 passed, 1 warning`。

3. ruff：

```bash
python3 -m ruff check research_assistant/web/routes_rebuttal.py \
  research_assistant/runtime/store_research_rebuttal.py \
  research_assistant/docgen/rebuttal_letter.py tests/test_rebuttal_closure.py
```

结果：`All checks passed!`（exit 0）。

4. mypy：

```bash
python3 -m mypy research_assistant/web/routes_rebuttal.py \
  research_assistant/runtime/store_research_rebuttal.py \
  research_assistant/docgen/rebuttal_letter.py
```

结果：本次改动 3 个文件无报错；仅报出 2 个既有基线错误（非本次引入）：
- `research_assistant/tools/frozen_exec.py:218: error: Unused "type: ignore" comment [unused-ignore]`
- `research_assistant/web/routes_sources.py:625: error: Name "citation_entries" already defined on line 534 [no-redef]`

5. 新增前端测试：

```bash
cd frontend
npx vitest run src/views/__tests__/rebuttalClosure.dom.test.tsx
```

结果：`2 passed`。

6. 相关前端回归测试：

```bash
npx vitest run src/views/__tests__/rebuttalClosure.dom.test.tsx \
  src/views/__tests__/p4WebRebuttalUi.dom.test.tsx
```

结果：`5 passed`（3 个既有 P4 Rebuttal UI 用例 + 2 个新增用例）。

另尝试扩展运行 `phase6AcademicFeatures.dom.test.tsx` 与 `libraryAndSettings.dom.test.tsx`：前者通过；后者中 `App 路由支持 /runs、/library、/sources 与保留深链 /artifacts` 在 Linux 沙箱 jsdom 下 5 秒内未找到“运行与队列”（页面停留在默认对话视图，超时与本次改动无关，单独重跑及调大 `--testTimeout` 仍复现；该用例内部 `findByText` 固定 5000ms 超时）。

7. TypeScript 类型检查：

```bash
cd frontend
npx tsc --noEmit
```

结果：通过（无输出，exit 0）。

## 未验证项与注意事项

- **Windows 本机未复跑**：未在 Windows PowerShell 5.1 + `.venv` 下运行 `pytest`、`ruff`、`mypy`、`vitest`、`tsc`；请在 Windows 本机按 `CLAUDE.md` 命令复跑确认。
- **前端静态资源未重建**：`research_assistant/web/static/` 不在本次允许修改的文件列表内，未执行 `npm run build`；合入后需在 `frontend/` 执行 `npm run build` 同步提交静态 SPA，否则运行中的桌面/Web 入口仍显示旧前端。
- **Word/WPS 实际打开效果**：仅通过 `python-docx` 读取与解压 XML 断言验证 `Response_Letter.docx` 与修订版 `.docx` 的结构（表格、段落、`w:ins`/`w:del`/`w:trackRevisions`），未在真实 Microsoft Word / WPS 中人工检查排版。
- **PDF 解析路径**：沙箱无 `pymupdf`/`fitz`，PDF 导入测试走 `pypdf` 分支；装有 `fitz` 的 Windows 环境走 `fitz` 分支未在本次沙箱覆盖。
- **既有前端用例超时**：`libraryAndSettings.dom.test.tsx` 的 App 路由用例在 Linux 沙箱超时，未在 Windows 本机验证是否为沙箱 jsdom 性能问题。

## 回滚方式

本次改动全部为新增文件与局部编辑，可按以下方式回滚：

1. 删除新增文件：
   - `research_assistant/docgen/rebuttal_letter.py`
   - `tests/test_rebuttal_closure.py`
   - `frontend/src/views/__tests__/rebuttalClosure.dom.test.tsx`
   - `docs/changes-2026-12-18/01-rebuttal-closure.md`
2. 还原已修改文件（若仓库在 git 管理下）：

```powershell
git checkout -- research_assistant/web/routes_rebuttal.py `
  research_assistant/runtime/store_research_rebuttal.py `
  frontend/src/components/research/RebuttalMatrixTab.tsx
```

若无 git 历史，可按本报告“改动文件与关键改动说明”手动移除：
- `routes_rebuttal.py` 中新增的 3 个端点与 `_REVIEWER_HEADER_RE` 之后的所有辅助函数/常量；
- `store_research_rebuttal.py` 中的 `create_rebuttal_comments_batch` 方法；
- `RebuttalMatrixTab.tsx` 中新增的 import 类型/辅助函数、5 个 state、4 个处理函数与两块 UI（导入区、修订版导出区）及“导出 Response_Letter.docx”按钮。
3. 运行期上传的审稿意见文件位于工作区 `reviews/uploads/` 下，如需清理可手动删除该目录；数据库 `rebuttal_comments` 表中已导入条目可通过现有 `DELETE /api/research/rebuttal/{id}` 或直接删除项目记录回滚。

## 后续复核（2026-12-18）

- 针对 T2 全仓 ruff 报告的 `tests/test_rebuttal_closure.py:284 UP012`：复核确认该处已使用 bytes 字面量 `b"Dear Editor,\n\nThanks."`（不存在多余的 `.encode()`），保持测试语义不变，未再改动测试文件。
- 复核命令与结果：
  - `python3 -m ruff check tests/test_rebuttal_closure.py` → `All checks passed!`
  - `python3 -m ruff check --config pyproject.toml tests/test_rebuttal_closure.py` → `All checks passed!`
  - `python3 -m ruff check .` → 全仓无 `UP012` 或 `rebuttal_closure` 相关告警
  - `python3 -m pytest -p no:cacheprovider -q tests/test_rebuttal_closure.py` → `13 passed, 1 warning`
- 结论：该告警在复核时已不存在（可能为修复前缓存/旧快照所致），测试语义与结果保持不变。
