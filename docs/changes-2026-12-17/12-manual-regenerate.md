# V3：Word 用户手册重新生成（3.10.6）

- 日期：2026-12-17
- 范围：仅重新生成 `docs/Research_Assistant_使用说明与功能手册_3.10.6.docx`，并新增本报告
- 依据：W9 已修改 `scripts/build_user_manual_docx.py` 文案（`/plan` 执行规划、中文文献边界、CitationGate 豁免口径等），但仓库内手册仍为旧内容

## 生成方式

`scripts/build_user_manual_docx.py` 从 `research_assistant/__init__.py` 读取 `__version__`（3.10.6），输出路径为 `docs/Research_Assistant_使用说明与功能手册_<version>.docx`，依赖 `python-docx`（沙箱版本 1.2.0）。

在 Linux 沙箱内执行（已安装 python-docx）：

```bash
python3 scripts/build_user_manual_docx.py
```

输出：`Generated: .../docs/Research_Assistant_使用说明与功能手册_3.10.6.docx`，退出码 0。文件名格式 `_3.10.6.docx` 与旧手册命名规则一致，`docs/` 下无其他版本手册残留（3.10.5 旧手册已删除）。

## 文件摘要

| 项 | 改前（旧 docx） | 改后（新 docx） |
|---|---|---|
| 大小 | 59,158 字节 | 59,727 字节 |
| 段落数 | 102 | 103 |
| 表格数 | 32 | 33 |

## 测试结果（Linux 沙箱）

沙箱缺失项目依赖，临时 `pip install` 了 pytest、httpx、python-dotenv 等最小依赖后运行：

```bash
python3 -m pytest -p no:cacheprovider -q \
  tests/test_skills_docs_governance.py::test_user_manual_matches_current_version_and_structure \
  tests/test_fix_skills_ops.py::test_base02_ops12_versions_and_manual
```

结果：`2 passed, 1 warning in 2.59s`（warning 为沙箱缺少 pytest-asyncio 导致 `asyncio_mode` 配置项未识别，与本改动无关）。

- `test_user_manual_matches_current_version_and_structure`：通过（版本号匹配 3.10.6、无 3.7.4 旧手册、表格数 >= 29、必需主题 Zotero 同步 / OA 全文一键入库 / lookup_standard_clause / RA_MCP_SERVERS / run_script( / 三个领域技能均存在）。
- `test_base02_ops12_versions_and_manual`：通过（8 处版本一致为 3.10.6、无 3.10.4 旧手册、当前手册存在、PROJECT_STATUS 含版本号）。

## 文案抽查结果（python-docx 读取段落+表格）

| 抽查项 | 是否包含 |
|---|---|
| 版本字符串 `3.10.6` | 是 |
| `/plan` | 是（“3. 体验 /plan … 助手先输出计划卡，点击批准后自动完成撰写并落盘”） |
| “执行规划”“计划模式” | 是（命令表：“执行规划（计划模式）：先把需求拆成可执行步骤，等你确认后再执行；不做研究价值或创新性评价”） |
| “中文文献能力边界” | 是（“academic_search 仅覆盖 … 国际源，不提供 CNKI/万方等中文在线检索源；中文文献请先从本地资料库导入 … verified_local_source”） |
| “verified_local_source” | 是 |
| “豁免”“exemption_adjusted_rate” | 是（“verification_rate 为原始 verified/total，exemption_adjusted_rate 为豁免调整后通过率（阈值仅比较该值）；… 中文无 DOI 与标准条目按比例豁免（总豁免默认上限 75%，非 DOI 载体 25%）并列出豁免条目”） |
| “CitationGate” | 是 |

改前旧 docx 抽查上述“执行规划 / 中文文献能力边界 / 豁免 / exemption_adjusted_rate / 计划模式”均为 False，确认本次重新生成生效。

## 未验证项

- **Windows 本机未复跑**：未在 Windows PowerShell 5.1 下用 `.venv\Scripts\python.exe scripts/build_user_manual_docx.py` 重新生成，也未在 Windows 本机运行 pytest；沙箱生成结果已写入仓库文件，Windows 可复跑验证。
- 未在 Word 中打开人工目视检查排版（仅程序化读取文本/表格结构）。

Windows 本机复跑命令（PowerShell 5.1）：

```powershell
.\.venv\Scripts\python.exe scripts/build_user_manual_docx.py
.\.venv\Scripts\pytest.exe -q tests/test_skills_docs_governance.py::test_user_manual_matches_current_version_and_structure tests/test_fix_skills_ops.py::test_base02_ops12_versions_and_manual
```

## 回滚方式

旧手册已由 git 跟踪，可直接还原：

```powershell
git checkout -- "docs/Research_Assistant_使用说明与功能手册_3.10.6.docx"
```

（沙箱内另存有旧文件备份，但仅在沙箱临时目录，长期回滚以 git 为准。）
