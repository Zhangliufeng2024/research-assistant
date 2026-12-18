# T3：外部稿件解析适配层 manuscript_adapter（V2 阶段 2-1）

- 日期：2026-12-18
- 范围：新建 `research_assistant/gates/manuscript_adapter.py`，实现外部 `.docx` 稿件解析为质量门禁可消费的规范化结构；新增 `tests/test_manuscript_adapter.py`。
- 约束：未编造任何测试结果或 DOI；仅改动 T3 独占文件。未修改 `research_assistant/tools/doc_reader.py` 内容（工作区显示其仅有 CRLF 行尾差异，`git diff -w` 为空）。
- 说明：任务要求先阅读的 `docs/evaluation-2026-12-17/03-positioning.md` 在仓库中不存在（已尝试读取失败），实现依据任务说明与 `docs/changes-2026-12-17/02-citation-integrity.md` 及现有 `doc_reader.py`、`bibtex.py`、`citation_gate.py`、`doc_gate.py`。

## 一、改动文件

- 新建 `research_assistant/gates/manuscript_adapter.py`
- 新建 `tests/test_manuscript_adapter.py`（所有 docx/zip 样稿在 `tmp_path` 用 `python-docx` / `zipfile` 动态生成，不落盘大二进制 fixture）
- 新建 `docs/changes-2026-12-18/03-manuscript-adapter.md`（本文件）
- 未改动：`research_assistant/tools/doc_reader.py`（复用其 `_extract_oxml_text` 抽取段落/单元格文本，无需扩展）

## 二、接口说明

### 入口函数

```python
parse_manuscript(
    docx_path: str | Path,
    *,
    bib_path: str | Path | None = None,
    sandbox: str | Path | None = None,
    max_file_bytes: int = MAX_MANUSCRIPT_FILE_BYTES,            # 100 MB
    max_uncompressed_bytes: int = MAX_MANUSCRIPT_UNCOMPRESSED_BYTES,  # 300 MB
    max_compression_ratio: float = MAX_MANUSCRIPT_ZIP_RATIO,    # 100.0
    max_entries: int = MAX_MANUSCRIPT_ZIP_ENTRIES,              # 5000
) -> ManuscriptDocument
```

- `ManuscriptDocument.to_dict()` 返回可直接 `json.dumps` 的字典。
- 异常体系：
  - `ManuscriptFormatError`：文件不存在/为空/扩展名非 `.docx`/ZIP 损坏/缺少 `word/document.xml`/加密条目/非 Word 文档；
  - `ManuscriptSecurityError`：敏感凭据路径或（传入 `sandbox` 时）路径逃出沙箱；
  - `ManuscriptSizeError(ManuscriptSecurityError)`：文件体积超限；
  - `ManuscriptZipBombError(ManuscriptSecurityError)`：ZIP 条目数、单条目/累计解压总量或压缩比超限（同时校验 ZIP 头声明值与流式实际解压字节数，防止伪造头部）；
  - `ManuscriptPathTraversalError(ManuscriptSecurityError)`：ZIP 条目名含 `..`、绝对路径、盘符、反斜杠穿越或 NUL。

### 输出结构（`ManuscriptDocument`）

- `source_path`、`container`（`file_size` / `uncompressed_bytes` / `compressed_bytes` / `entry_count` / `compression_ratio`）
- `sections: list[Section]`：`title`、`level`、`normalized`、`paragraph_indices`。支持 Word `Heading N`/`标题 N`/`Title` 样式，以及无样式稿件的手工编号标题（`1 引言`、`1.1 xxx`、`一、xxx`、`第一章 xxx`、常见中英文节名）。
- `paragraphs: list[ParagraphRecord]`：按文档顺序记录 `index` / `text` / `style` / `kind`（`heading|body|caption|reference`）/ `section` / `block_index`。
- `body_text`：正文与图表标题拼接文本（不含参考文献与标题）。
- `references: list[ParsedReference]`：`index`、`key`、`title`、`authors`、`year`、`raw`、`label`、`parse_format`（`numbered|author-year|unknown`）、`confidence`（0–1）、`parsed`、`unparsed`、`parse_status`（仅 `parsed|partial|unparsed`）、`unparsed_reason`、`bib_key`、`matched_by`（`doi|title|author_year`）、`doi`。
  - 支持 `[1]` / `(1)` / `（1）` / `1.` 编号格式（识别引号题名与 GB/T `[J]` 类型标识）；支持 APA 括号年份与 GB/T 无括号年份的作者-年份格式；
  - 无法识别条目输出 `unparsed=True`、`parse_status="unparsed"`、`confidence=0.0`，并在 `warnings` 中写入 `未能解析参考文献条目 #N（已降级为提示，不阻断）...`；**不会输出 `unverified` 状态，也不会抛错阻断**；
  - 未找到参考文献章节时返回空列表并追加 warning，不阻断。
- `bib`：`path`、`entry_count`、`matched_reference_count`、`unmatched_reference_indices`、`unmatched_bib_keys`；与外部 `.bib` 按 DOI > 题名（规范化后精确/包含）> 第一作者姓+年份 匹配，命中后补全缺失字段并提升置信度、使用 `.bib` key 作为规范 key；`.bib` 缺失/损坏/为空降级为 warning。
- `tables: list[ParsedTable]`：`number`、`caption`、`caption_text`、`caption_paragraph_index`、`block_index`、`rows`、`header`、`numeric_cells`（`row`/`col`/`raw`/`value`/`unit`，0 基索引）。
- `figures: list[ParsedFigure]`：`number`、`caption`、`caption_text`、`paragraph_index`。
- `figure_references` / `table_references: list[NumberRef]`：正文中 `图 N` / `Figure N` / `Fig. N` 与 `表 N` / `Table N` 的引用位置（`number`、`paragraph_index`、`snippet`，支持 `图 1-3` 范围展开）。
- `numbering`：`figures` / `tables` 各自的 `captions`、`referenced`、`uncaptioned_refs`、`uncited_captions`；正文引用缺标题时追加 warning。
- `numeric_values: list[NumericValue]`：正文（先屏蔽 `[n]` 引用与图/表编号）与表格中的关键数值，字段含 `raw`、`value`、`unit`、`source`（`text|table`）、`context`、`paragraph_index`、`table_number`、`row`、`col`；提取上限 `MAX_NUMERIC_VALUES=1000`，截断时追加 warning。
- `warnings: list[str]`、`stats: dict`（段落/章节/表/图/参考文献/未解析条目/数值计数）。

### 安全校验入口

`validate_docx_container(docx_path, *, max_file_bytes, max_uncompressed_bytes, max_compression_ratio, max_entries)` 独立可调用，并在 `parse_manuscript` 入口强制执行（不依赖调用方）；路径解析同时复用 `tools.permissions.reject_sensitive_credential_path` 与 `core.safe_resolve`（当提供 `sandbox` 时）。

## 三、测试覆盖（`tests/test_manuscript_adapter.py`，13 个用例）

1. 英文样稿完整解析：章节标题/正文、编号+作者-年份+未解析参考文献、图 1/2 标题与正文引用映射、2 张表结构与数值单元格、正文/表格关键数值（`23.5%`、`120 °C`、`2.5 h`、`0.87`、`0.03`、`95.2` 等）、JSON 可序列化、输出不含 `unverified`。
2. 中文样稿：Normal 样式手工编号标题（`1 引言`/`2 方法`/`参考文献`）、`图 1`/`表 1` 标题与引用、GB/T 无括号年份与 APA 括号年份作者-年份参考文献、中文正文与表格数值（`30%`、`42.6 MPa`、`20 ℃`、`28 d`、`0.5`、`42.6`）。
3. 外部 `.bib` 合并：题名匹配 `smith2020`/`zhang2021`、补全作者、提升置信度、报告 `unmatched_bib_keys=["unused2022"]` 与未匹配条目索引 `{3, 4}`。
4. `.bib` 文件缺失降级为 warning，仍正常解析 4 条参考文献。
5. 缺参考文献章节：返回空列表 + warning，不报错。
6. 不支持/损坏文件：`.txt`、非 ZIP 字节、缺少 `word/document.xml`、空文件、不存在路径均抛出带清晰中文信息的 `ManuscriptFormatError`。
7. 超大文件：收紧 `max_file_bytes` 抛出 `ManuscriptSizeError`。
8. zip 炸弹：高压缩比（4 MB 零字节）抛 `ManuscriptZipBombError`；收紧单条目/累计解压总量上限（含多条目累计超限）与条目数上限均被拦截。
9. 路径穿越：`../evil.xml`、`word/../../evil.xml`、`/abs/evil.xml`、`..\evil.xml` 四种均抛 `ManuscriptPathTraversalError`。
10. 沙箱越界：`sandbox` 外路径抛 `ManuscriptSecurityError`，沙箱内正常解析。

## 四、验证命令与结果

> 环境说明：本次 shell 为隔离 Linux 沙箱（Python 3.10.12），**Windows 本机 `.venv` 未复跑**。沙箱通过 `pip install` 补齐了 `pytest`、`pytest-asyncio`、`pytest-timeout`、`ruff`、`mypy`、`httpx`、`fastapi`、`python-multipart`、`python-dotenv` 等运行/检查依赖（仅安装到沙箱用户环境，未改仓库依赖文件）。

```bash
# 新增测试
python3 -m pytest -p no:cacheprovider -q tests/test_manuscript_adapter.py
# -> 13 passed in 0.79s

# 相关既有测试回归
python3 -m pytest -p no:cacheprovider -q tests/test_manuscript_adapter.py \
  tests/test_doc_reader.py tests/test_citation_gate_exemptions.py
# -> 33 passed in 2.10s

# ruff
python3 -m ruff check research_assistant/gates/manuscript_adapter.py \
  tests/test_manuscript_adapter.py
# -> All checks passed! (exit 0)

# mypy（针对新文件）
python3 -m mypy research_assistant/gates/manuscript_adapter.py
# -> 新文件 0 error；仅报告既有无关文件 research_assistant/tools/frozen_exec.py:218
#    Unused "type: ignore" comment（沙箱 mypy 2.5.0 与项目版本差异导致，未改动该文件）

# 语法编译
python3 -m py_compile research_assistant/gates/manuscript_adapter.py \
  tests/test_manuscript_adapter.py
# -> OK
```

## 五、未验证项

- **Windows 本机未复跑**：`.\\.venv\\Scripts\\pytest.exe`、`.venv` 的 ruff/mypy、`mypy research_assistant` 全量检查、`build.py --check-only` 均未在 Windows 本机执行。
- 未运行全量后端 pytest（仅运行新增 13 个用例与 `test_doc_reader.py`、`test_citation_gate_exemptions.py` 共 33 个用例）。
- 未接入现有 `DocGate`/`CitationGate` 或管线（任务范围仅适配层，未修改门禁与管线代码）；未做真实 Word 复杂排版（批注、修订、脚注、域代码、合并单元格）样稿的端到端验证。
- 未验证真实大型中文学位论文稿件的解析精度（参考文献续行、多栏作者名等启发式边界）。
- `docs/evaluation-2026-12-17/03-positioning.md` 缺失，未能核对 G2/G3 原文细则。

## 六、回滚方式

本次仅新增源码、测试与文档，无数据库/持久化结构变更。在仓库根目录（PowerShell 5.1）执行：

```powershell
Remove-Item research_assistant\gates\manuscript_adapter.py
Remove-Item tests\test_manuscript_adapter.py
Remove-Item docs\changes-2026-12-18\03-manuscript-adapter.md
# 若 docs\changes-2026-12-18 目录为空可一并删除
```
