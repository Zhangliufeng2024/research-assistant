# Research Assistant

AI-powered research and writing assistant that combines deep research with publication-ready document generation. Uses a custom agentic loop with `httpx` — no SDK dependencies. Supports both **Anthropic Messages API** and **any OpenAI-compatible API** (DeepSeek, Qwen, GPT, local models, etc.).

**Domains:** Civil & Structural Engineering, Environmental & Energy Engineering, AI/ML for Engineering, Computer Science, and interdisciplinary research.

## Features

- **Automated paper generation (Word `.docx`-first)** — full IMRaD manuscript output via `PaperBuilder` (`research_assistant/docgen/`), with native OMML math equations, CSL citation styling (IEEE / APA 7 / GB/T 7714 / Nature / Springer), Word comment anchor extraction (`read_document`), document-layer native OOXML Track Changes (`w:ins` / `w:del`) export (`docx_diff`, wired into the Web changes pane and task files panel), and `fix_bibtex`
- **Code sandbox & persistent Python kernel** — `run_python` tool and `PersistentPythonKernel` (`py_kernel.py`) with multimodal chart inspection, empirical `ANALYSIS` pipeline stage, and OS-level execution isolation
- **Dual LLM provider & fallback support** — Anthropic Messages API, any OpenAI-compatible endpoint, or `magpie` hybrid routing, plus ordered failover via `RA_MODEL_FALLBACK` and custom model pricing (`RA_CUSTOM_MODEL_PRICES`)
- **Custom agentic loop** — no SDK dependencies; lightweight `httpx`-based implementation with tool use, auto-continuation, retry, and heartbeat timeout
- **Real citation lookup & verification** — queries Crossref, OpenAlex, Elsevier, Springer, Semantic Scholar, arXiv, PubMed, and DBLP (8 international sources); supports forward/backward citation snowballing (`snowball_citations`), retraction checks, and explicit citation gate semantics: dead DOI / retracted / network-error / `unverified` entries hard-fail; Chinese no-DOI and standard-pattern entries are exempted only within ratio caps (default total exemption cap 75%, configurable via `max_exemption_ratio`; non-DOI carriers capped at 25%) and every exempted entry is listed in the report and UI. **Chinese-literature boundary:** no CNKI/Wanfang online source — import Chinese literature into the local library (and verify locally), supplemented by international sources
- **Figure generation** — publication-ready matplotlib/seaborn data plots with multimodal visual self-check, plus optional AI schematics/images via NVIDIA NIM or any OpenAI-compatible image API
- **Document & claim quality gates** — `CitationGate`, `ClaimGroundingGate` (verifies cited claims against cited abstracts/sources, flagging contradictions and retractions), `DocGate` (section/figure/table completeness plus data-text numeric consistency verification), and `FigureGate`; final output is Word-only (`.docx`) — no `.docx` → PDF conversion is implemented (optional local-conversion export is evaluated in [`docs/spikes/optional-pdf-export-evaluation.md`](docs/spikes/optional-pdf-export-evaluation.md), recommendation: defer)
- **Pre-submission check (`pre_submission_check`)** — deterministic gate orchestration (no LLM writing role) for an existing external Word `.docx` manuscript plus optional `.bib` and `.json`/`.csv`/`.tsv` data; outputs a structured report (`precheck_report.json` + Markdown summary) and an optional annotated issue-list `.docx` (original file untouched). Citation exemptions are labelled "not independently verified" and never counted as pass (status becomes `needs_review`); `ClaimGroundingGate` findings are heuristic weak hints only. Two-version Track Changes export is only available when a revised `.docx` is supplied later (no single-file auto-revision). In the Web UI, selecting `pre_submission_check` in the task-template dropdown renders a dedicated check form (upload or workspace-path `.docx`, optional `.bib`/data files, expected sections, annotated `.docx` export, advanced thresholds) that calls `POST /api/precheck/run` and hides the generic 「开始执行」 button; the generic task dispatcher is not used.
- **Multi-agent mode** — resumable pipeline state machine: PLAN → ANALYSIS → RESEARCH∥ FIGURES∥ → ASSEMBLE → GATES → REVISION → FINALIZE; the `analysis` stage is a first-class task DAG step whose task detail panel shows input-data SHA-256, core metrics, and Python script snapshots
- **科研工作平台运行时** — SQLite WAL durable tasks、断线事件回放、DAG 节点指标、持久化 Rebuttal 审稿返修矩阵（审稿意见文件导入 `.docx/.pdf/.txt/.md`、`Response_Letter.docx` 导出、原稿 vs 修订稿 Word Track Changes 修订版导出）、进程重启后的精确续跑与项目隔离
- **通用声明式 Agent 工作流** — `AgentRole` / `WorkflowRegistry` 统一提供论文流水线与 **6 个**声明式多 Agent 工作流（`paper`、`quick_zh_paper` 工程/职称论文一键快写（含工程师向导表单）、`research_sprint`、`data_analysis`、`rebuttal`、`pre_submission_check` 投稿前体检）；内置 7 个角色注册（6 个深度科研角色 + 仅用于体检节点归属、不承担 LLM 写作的 `precheck_auditor`）；实验性动态 Python 工作流已归档至 `archive/dynamic-workflow-v3.10.2` 分支
- **项目资料库、Zotero / OA 与工程规范库** — 支持 PDF/DOCX/Markdown/TXT/BibTeX/RIS 导入、中文文献批量导入（知网/万方/NoteExpress 导出的 `.ris`/`.bib` 拖入后自动清洗、去重、写入 `project_library.bib` 与本地资料库并可核验为 `verified_local_source`）、资料库一键导出 `.bib`/`.ris`（前端「导出 .bib / .ris」）、本地 Zotero 只读同步（`zotero.py`）、DOI/arXiv/PMID 一键抓取开放获取（OA）PDF、以及工程标准规范条款检索（`lookup_standard_clause`）；支持 keyword / semantic / hybrid 检索与页码/条款哈希锚点溯源。**中文在线通道边界：** 不提供 CNKI/万方在线检索 API（可行性结论见 [`docs/spikes/cnki-online-channel-feasibility.md`](docs/spikes/cnki-online-channel-feasibility.md)，不承诺抓取/模拟登录）
- **产物审计与恢复** — Agent、脚本和 Python 间接写入均有版本 diff，可在产物审阅视图对比并恢复（`research_assistant/docgen/docx_diff.py` 为文档层原生 OOXML Track Changes 导出模块，已接入 Web 变更页 `WorkspaceChangesPane` 与任务文件面板 `TaskFilesPanel` 的“导出修订版”）；通用工作流节点保存检查点
- **Workspace dual-system isolation (`sci_en` vs `cn_eng`)** — single platform supporting two workspace-isolated systems stored in `<workspace>/.ra/workspace_profile.json` (or `RA_DEFAULT_PROFILE`, with unconfigured workspaces remaining in backward-compatible mode), switchable from the sidebar badge, empty chat quick-selector, or Workspace modal (`PUT /api/workspace/profile`):
  - **国际学术系统 (`sci_en`)**: hides `quick_zh_paper` and `research-grants`, defaults to English IMRaD / IEEE·APA·Nature·Springer CSL, prioritizes the 8 international sources + Zotero/OA, tightens `CitationGate` total exemption cap to **15%** (non-DOI carriers 25%), and supports direct data-file attachments in the `paper` template.
  - **中文工程与学术系统 (`cn_eng`)**: pins `quick_zh_paper` and retains all 13 skills, defaults to Chinese A4 + GB/T 7714-2015, highlights local Chinese literature & engineering standard (`verified_local_source`) import/verification, and sets `CitationGate` total exemption cap to **75%** (non-DOI carriers 25%).
- **Web console（Claude 式现代界面，浅/深双主题）** — React 18 + TypeScript + Vite +
  Tailwind v4 构建的前端（源码 `frontend/`，产物直出 `research_assistant/web/static/`）：
  三工作面导航（对话 `/`、任务 `/runs`、资料 `/library`）；写作/执行入口对外只保留「对话」「任务」两个心智模型：对话中「转为任务」生成任务草稿，任务入口通过「任务模板」下拉框选择 6 个工作流（`paper`、`quick_zh_paper`、`research_sprint`、`data_analysis`、`rebuttal`、`pre_submission_check`）或「单代理快跑」（`quick_zh_paper` 模板内置工程师向导表单：工程信息、核心工艺、检测数据拖拽上传、规范勾选/手填、目标字数与版式）；空白新会话首屏与任务页顶部提供三张快捷卡片（按 `sci_en` / `cn_eng` 体系切换：`sci_en` 为生成科研初稿 / 投稿前体检 / 审稿返修，`cn_eng` 为职称论文快写 / 工程稿件体检 / 数据分析与制图，未设画像默认 `sci_en` 组），点击仅打开对应任务模板表单并预填默认配置，不新增平行入口（「投稿前体检」卡片打开任务页专用体检表单）；旧深链 `/tasks/board`、`/tasks/history`、`/scheduler`、`/papers`、`/changes`、`/threads/*`、`/notifications` 已不再重定向，请改用 `/runs`、`/library`、`/artifacts` 等当前路由；stage timeline、live activity & LLM output stream、real-time budget gauges（支持自定义模型单价）、mid-run steer injection、tool approval cards、Rebuttal 返修矩阵（含审稿意见文件导入、`Response_Letter.docx` 导出与 Track Changes 修订版导出）与 Zotero/OA/规范库管理、run history with one-click resume、events.jsonl audit timeline、research bundle zip export；GFM 表格 + KaTeX 公式 + 代码高亮；归约器等纯函数层由 vitest 覆盖
- **会话工作台 + 桌面壳** — chat-first「会话」视图（`/ws/chat` 直连 agent 循环：流式
  文本、内联工具/文件卡片、`@` 资料引用注入、审批卡与 steer 注入），采用主流 Agent 桌面布局
  （统一单列侧栏整合导航与历史会话、左下角统一「设置」菜单、双行卡片式输入框
  集成工作目录与已配置模型切换、空白新会话居中首屏）+ 产出文件预览；
  `pip install 'research-assistant[desktop]'` 后用 `research-assistant-desktop`
  即可在原生窗口中开工（pywebview，零 node）
- **13 specialized skills** — covering scientific writing, peer review & rebuttal, literature synthesis, citation management, statistical analysis, data figures & schematics, Chinese research grants (NSFC / MOST / provincial / RFIS), LCA/carbon accounting, web research (`parallel-web`), and deep engineering discipline packs (`computer-science-ai`, `civil-structural-engineering`, `environmental-engineering`) with deterministic helper scripts, domain red-lines, counter-examples, and manuscript templates
- **Built-in tools** — 14 core registry tools covering file & Word/PDF ops (`read_file`, `read_document` with Word comment anchors, `write_file`, `edit_file`, `apply_patch`, `glob_files`, `grep_search`), execution (`bash`, `run_python`, `browser`), and academic research (`academic_search`, `snowball_citations`, `verify_citations`, `fix_bibtex`), plus 5 workspace-scoped extension tools for sources/standards (`search_project_sources`, `lookup_standard_clause`) and memory (`save_memory`, `recall_memory`, `forget_memory`) — 19 tools in total
- **Browser automation** — stateful Playwright Chromium/Edge sessions for page navigation, search, form filling, screenshots, text extraction, and workspace-confined downloads
- **Layered memory** — confirmed workspace memory plus cross-workspace user memory, end-of-turn candidates, and optional real embedding retrieval
- **Isolated execution providers** — restricted local processes by default, or an ephemeral network-disabled Docker container for `bash` / `run_python`
- **Programmatic API** — async generator interface with streaming progress updates

## Architecture: The Mechanism Layer

Quality policies are enforced by code, not just prompts:

| Mechanism | Module | What it guarantees |
|---|---|---|
| **State machine** | `pipeline/` + `session/` | Every stage writes sha256-addressed artifacts (`manifest.json`) and state (`run.json`) — a crashed run resumes where it left off via `resume` (CLI) or re-invocation; no mtime guessing |
| **Quality gates** | `gates/` | `CitationGate` (dead DOI / retracted / network-error / unverified citations hard-fail; Chinese no-DOI and standard entries are exempted only within the default 75% total exemption cap — configurable via `max_exemption_ratio` — and the 25% non-DOI carrier cap, with exempted entries listed in the report and UI), `ClaimGroundingGate` (verifies cited claims match cited abstracts/sources and flags polarity contradictions), `DocGate` (sections present, figures/tables exist, no placeholders, word floor, plus data-text numeric consistency verification), and `FigureGate` must pass before `final/manuscript.docx` is written; failures trigger bounded revision rounds (≤3) with the gate report injected |
| **Hook system** | `kernel/events.py` | Lifecycle event bus; `PRE_TOOL_USE` hooks can deny tool calls; budget guard and permission policies are hooks |
| **Context management** | `kernel/context.py` | Oversized tool results are externalized to `.ra/tool_outputs/` with a preview pointer; history is compacted near the window limit with tool-call-pairing-safe cut points |
| **Budget & cancellation** | `kernel/budget.py` + `RunConfig.cancel_event` | Hard caps on cost/tokens/turns/wall-clock (`RA_MAX_COST_USD`, …) stop runs gracefully; web `POST /api/tasks/{id}/stop` cancels mid-run |
| **Structured errors** | `llm/errors.py` | Errors classified by status code/body/`Retry-After` — no substring guessing; silence-based heartbeat never kills healthy slow streams |
| **Eval harness** | `eval/` | Golden tasks (`eval/golden_tasks/*.yaml`) run headless through the pipeline; metrics (citation pass rate, word count, figures, cost) computed offline from artifacts for regression testing |

Key environment variables: `RA_MAX_COST_USD`, `RA_MAX_TOKENS`, `RA_MAX_TURNS`,
`RA_MAX_WALL_SECONDS`, `RA_CUSTOM_MODEL_PRICES` (JSON mapping model names to
`{"input": ..., "output": ...}` USD/1M token rates), `RA_MODEL_FALLBACK` (ordered failover list, e.g.
`openai:gpt-4o,anthropic:claude-sonnet-4-5`), `RA_PIPELINE` (multi-agent implementation switch),
`RA_PERMISSION_MODE` (`deny_dangerous` default, `off` to disable dangerous-command
blocking), `RA_REPEAT_TOOL_LIMIT` (deny the Nth identical tool call; default 3,
0 = off), `RA_APPROVAL_MODE` (`interactive` enables CLI y/N approval for hooks
that escalate with ask; default off), `ANTHROPIC_PROMPT_CACHE` (`0` disables
cache_control breakpoints), `RA_HEARTBEAT_TIMEOUT`, `RA_AUTO_CONTINUE`, `RA_DEFAULT_PROFILE` (`sci_en` / `cn_eng` default workspace system),
`RA_FAST_MODEL` / `RA_WRITING_MODEL` (role-based model routing).
Wire protocol (run.json / events.jsonl / HookVerdict / approval flow) is
specified in [`docs/protocol.md`](docs/protocol.md).

**Security boundary (read before extending tools).** The workspace fence
(`core.safe_resolve`) covers the `file_ops` tools (read/write/edit/glob/grep)
and `apply_patch` — their path arguments are resolved and verified against the
sandbox root, and Windows reserved device names / NTFS alternate data streams
are rejected (`file_ops._reject_windows_hazard`). The fence does **not** cover
`bash` and `run_python`: these validate only the `cwd` landing spot, not the
command/code text — a model-emitted `cmd /c echo x > C:\...` can write outside
the workspace by design, because a research assistant must be able to run real
scripts. Mitigations are layered, not substituted: `RA_PERMISSION_MODE`
blocks catastrophic commands on the executable surface (`bash`/`run_python`
payloads and MCP extension arguments; file *content* is deliberately not
scanned so that papers about shell commands are not false-positived), the local
HTTP API requires a one-time startup token (`/api` and `/ws`; static assets are
exempt), and MCP subprocesses inherit a sanitized environment without API keys.
Execution goes through `ExecProvider`: the default `restricted` provider uses
isolated process groups and OS resource limits; set `RA_EXEC_PROVIDER=docker`
for an ephemeral container with no network, dropped capabilities, a read-only
root filesystem, and only the workspace mounted writable.
`RA_EXEC_PROVIDER=local` is an explicit compatibility escape hatch. Frozen
builds still require Docker for a hard boundary around `run_python`, because
their bundled Python executor necessarily runs in-process.

## Quick Start

### Prerequisites

- Python 3.10+
- Word-only output: no `.docx` → PDF conversion is implemented (LibreOffice is not required or invoked); optional local `.docx` → PDF export is evaluated in [`docs/spikes/optional-pdf-export-evaluation.md`](docs/spikes/optional-pdf-export-evaluation.md) and deferred

### Installation

#### Windows 安装包（普通用户推荐，免 Python 环境）

GitHub Releases 提供两种分发包：
- **安装版（推荐）**：`ResearchAssistant_setup_<版本>.exe`（双击安装，卸载走系统「应用与功能」，用户工作目录数据不受影响）。
- **便携免安装版**：`ResearchAssistant_<版本>_portable.zip`（解压后直接运行 `ResearchAssistant.exe`）。

启动后零打断直入默认工作区（`文档/研究助手`），可在**输入框左下角**随时切换工作目录及最近打开目录；**模型 API Key 在左下角「设置 → 模型与系统设置」图形化配置**（含测试连接与输入框内快捷切模型），无需手写 `.env`。快速上手请参阅 [精简使用指南](docs/使用指南_精简版.md)。

从源码构建安装包：先 `python build.py`（PyInstaller 打包，默认无控制台窗口、
单原生窗体），再运行 `ISCC packaging\installer.iss` 生成 setup.exe。

#### 从源码安装

```bash
# Clone the repository
git clone <repo-url> && cd research-assistant

# Install with uv (recommended)
uv sync

# Or with pip
pip install -e .
```

浏览器工具使用 Playwright。Windows 桌面端默认优先复用系统 Microsoft Edge；
其它源码环境首次安装后运行 `playwright install chromium`。可用
`RA_BROWSER_HEADLESS=0` 显示受控浏览器窗口；默认禁止 localhost/内网地址且开启严格 DNS 解析拦截
（`RA_BROWSER_STRICT_DNS` 默认开启，设为 `0`/`false`/`no` 可关闭），只有显式设置
`RA_BROWSER_ALLOW_PRIVATE=1` 才放开内网访问。

### Configuration

```bash
cp .env.example .env
# Edit .env and add your API keys
```

**Writing model** (core agentic loop — decoupled from skill scripts):

| Key | Purpose | Required |
|-----|---------|----------|
| `LLM_API_KEY` | LLM API key (Anthropic or OpenAI-compatible) | **Yes** |
| `LLM_PROVIDER` | `"anthropic"` or `"openai"` (auto-detected from key if not set) | No |
| `LLM_BASE_URL` | Custom API endpoint (e.g. `https://api.deepseek.com`) | No |
| `LLM_MODEL` | Model name (e.g. `deepseek-chat`, `gpt-4o`) | No |

**Image generation** (skill scripts — decoupled from writing model):

| Key | Purpose | Required |
|-----|---------|----------|
| `IMAGE_API_KEY` | Image generation API key (`nvapi-*` for NVIDIA NIM, else OpenAI-compatible) | Optional |
| `IMAGE_BASE_URL` | Image generation endpoint (OpenAI-compatible endpoint, or NVIDIA NIM when using `nvapi-*`) | Optional |
| `IMAGE_MODEL` | Image generation model (configured per chosen image provider) | Optional |
| `RA_VISION_MODEL` | Visual quality review model for `FigureGate` / schematic review (supports legacy alias `IMAGE_REVIEW_MODEL`; unset disables `FigureGate` vision inspection) | Optional |

**Search & research:**

| Key | Purpose | Required |
|-----|---------|----------|
| `PARALLEL_API_KEY` | Web search and deep research ([parallel.ai](https://www.parallel.ai/)) | Recommended |
| `SEMANTIC_SCHOLAR_API_KEY` | Academic paper metadata | Optional |
| `TAVILY_API_KEY` | Market data and news search | Optional |

**Memory embeddings and execution isolation:**

| Key | Purpose | Default |
|-----|---------|---------|
| `RA_EMBEDDING_MODEL` | OpenAI-compatible embedding model; unset keeps lexical fallback for compatibility | unset |
| `RA_EMBEDDING_BASE_URL` / `RA_EMBEDDING_API_KEY` | Embeddings endpoint credentials; fall back to `LLM_*` when omitted | `LLM_*` |
| `RA_EXEC_PROVIDER` | `restricted`, `docker`, or explicit compatibility mode `local` | `restricted` |
| `RA_EXEC_DOCKER_IMAGE` | Image used by the Docker provider; install scientific packages in a custom image when needed | `python:3.12-slim` |

**Provider auto-detection (`research_assistant/llm/factory.py`):** `detect_provider` resolves the LLM protocol in strict priority order:
1. **Explicit `LLM_PROVIDER`** — `"anthropic"`, `"openai"`, or `"magpie"` (hybrid routing: Claude model names route to Anthropic Messages API, all other models route to OpenAI Chat Completions; defaults to `http://127.0.0.1:3425/v1` when `LLM_BASE_URL` is unset).
2. **`LLM_BASE_URL` match** — URLs containing `"anthropic"` route to Anthropic Messages API (so third-party Anthropic-compatible gateways with custom key prefixes still select the right wire protocol).
3. **API key prefix** — keys starting with `sk-ant-` route to Anthropic Messages API.
4. **Fallback** — defaults to OpenAI-compatible Chat Completions (`"openai"`). Loopback endpoints (`127.0.0.1` / `localhost` / `::1`) and `magpie` allow keyless local calls; `RA_MODEL_FALLBACK` wraps ordered backup models in `FallbackLLMClient`.

Image generation auto-detects from `IMAGE_API_KEY`: `nvapi-*` keys route to NVIDIA NIM, all others use OpenAI-compatible endpoints.

### Usage

#### CLI

```bash
research-assistant
```

```
> Write a research paper on transformer attention mechanisms in Word (.docx)
> Write a literature review on physics-informed neural networks
> Analyze the attached CSV dataset and draft a seismic fragility study
```

#### Python API

```python
import asyncio
from research_assistant import generate_paper

async def main():
    async for update in generate_paper(
        "Create a paper on structural health monitoring with deep learning",
        track_token_usage=True,
    ):
        if update["type"] == "text":
            print(update["content"], end="", flush=True)
        elif update["type"] == "progress":
            print(f"\n[{update['stage']}] {update['message']}")
        elif update["type"] == "result":
            print(f"\nDocument: {update['files'].get('docx_final')}")

asyncio.run(main())
```

**Key parameters:**

| Parameter | Default | Description |
|-----------|---------|-------------|
| `model` | `None` | Override model (e.g. `"deepseek-chat"`, `"gpt-4o"`) |
| `provider` | `None` | Override provider (`"anthropic"` or `"openai"`) |
| `base_url` | `None` | Override API base URL |
| `multi_agent` | `False` | Enable parallel agent orchestration |
| `data_files` | `None` | List of file paths to include as context |
| `track_token_usage` | `False` | Include token usage in the final result |

## Architecture

```
research_assistant/
├── llm/                 # LLM abstraction layer
│   ├── base.py          # Abstract LLMClient, LLMResponse, ToolCall
│   ├── anthropic.py     # Anthropic Messages API (httpx)
│   ├── openai_compat.py # OpenAI Chat Completions (httpx)
│   ├── fallback.py      # Ordered failover client (RA_MODEL_FALLBACK)
│   └── factory.py       # Provider detection (explicit/magpie > URL > key > openai)
├── docgen/              # Word (.docx) generation, math, citations & redline diff
│   ├── builder.py       # PaperBuilder (.docx generation)
│   ├── bibtex.py        # BibTeX parser & reference utilities
│   ├── csl.py           # Pure-Python CSL formatter (IEEE / APA 7 / GB/T 7714 / Nature / Springer)
│   ├── docx_diff.py     # Document-layer paragraph/table diff & native OOXML Track Changes (w:ins / w:del) export (wired into WorkspaceChangesPane & TaskFilesPanel)
│   ├── omml.py          # LaTeX math → native Word OMML converter
│   ├── omml_split.py    # Inline/display math segmentation helpers
│   └── templates.py     # Document typography & Word layout presets
├── gates/               # Mechanical quality gates
│   ├── citation_gate.py       # Citation verification & retraction blocking
│   ├── claim_grounding_gate.py # Claim-to-source grounding & polarity contradiction check
│   ├── doc_gate.py            # Completeness, table/figure checks & data-text numeric consistency
│   └── figure_gate.py         # Figure existence & multimodal visual inspection
├── kernel/              # Agent kernel: hooks, context compaction, budget, model_registry, memory, embeddings, tracing
├── pipeline/            # Resumable multi-agent paper pipeline (runner, plan, prompts, artifacts, context_staging)
├── workflows/           # AgentRole, WorkflowRegistry, declarative DAG runner & AgentSupervisor (dynamic_runner archived on archive/dynamic-workflow-v3.10.2)
├── runtime/             # SQLite WAL PlatformStore, BackgroundTaskHub, DurableScheduler, analysis runs, evidence trace, stage rerun
├── web/                 # FastAPI app, WebSocket chat & task hubs, modular REST routes, settings & built static/ UI
├── context/             # Project source store, hybrid retrieval, engineering standard clause index & Zotero read-only sync
├── artifacts/           # Artifact version snapshots, diff, and one-click restore
├── session/             # Session state & run.json persistence
├── eval/                # Offline golden-task evaluation runner & metrics
├── tools/               # Built-in tool implementations
│   ├── registry.py      # 14 core tool schemas + dispatch (source/standard & memory extensions add 5 more)
│   ├── factory.py       # Workspace-aware tool registry assembly
│   ├── file_ops.py      # read, write, edit, apply_patch, glob, grep (workspace-fenced)
│   ├── doc_reader.py    # PDF/DOCX reading with OMML & Word comment anchor extraction
│   ├── bash.py          # Shell command execution (with frozen-mode guard)
│   ├── exec_provider.py # RestrictedProcess / Docker / local execution providers
│   ├── py_kernel.py     # Persistent Python kernel for iterative empirical analysis
│   ├── frozen_exec.py   # Frozen-safe in-process Python runner (injects WS & run_script)
│   ├── browser_automation.py # Stateful Playwright Chromium/Edge browser tool
│   ├── academic_search.py    # Multi-source academic search & OA PDF lookup
│   ├── citation_verify.py    # Citation & DOI/retraction verification + fix_bibtex
│   ├── citation_import.py    # DOI / arXiv / PMID / RIS / BibTeX import & OA PDF ingest
│   ├── source_tools.py       # search_project_sources & lookup_standard_clause
│   ├── memory_tools.py       # save_memory, recall_memory, forget_memory
│   └── permissions.py / ssrf.py # Command guards & unified SSRF protection
├── agent.py             # Custom agentic loop (tool use cycle, watchdogs, cancellation)
├── api.py               # Async generator API
├── cli.py / desktop.py  # Interactive CLI & pywebview desktop shell
├── config.py            # Layered global/project config, custom pricing & feature toggles
├── core.py              # Workspace path fence, file routing, skill sync
├── mcp_client.py        # Standard MCP stdio client
├── models.py            # Data models (PaperResult, TokenUsage, etc.)
├── retry.py             # Retry, heartbeat, error classification
└── utils.py             # Paper scanning, citation counting
```

工作区级平台状态位于 `.ra/platform.sqlite3` 和 `.ra/sources.sqlite3`；论文产物仍位于
`writing_outputs/`，通用工作流节点检查点位于各任务目录的 `.ra/workflow/`。浏览器关闭或
切换页面不会取消后台任务，任务页可重新观察或精确续跑。在「资料」工作面可管理项目总览、
参考资料（含中文文献 `.ris`/`.bib` 批量导入与 `.bib`/`.ris` 一键导出、Zotero 同步、OA 全文抓取、工程规范条款库）与持久化审稿返修（Rebuttal）矩阵（支持审稿意见文件导入、`Response_Letter.docx` 导出、原稿与修订稿 Track Changes 修订版导出）；
`/api/scheduler/jobs` 提供可恢复的后台队列，适合定时/批量实验。Web 宿主会自动执行内置和已校验的项目工作流，默认最多
并行 2 个队列任务（可用 `RA_SCHEDULER_CONCURRENCY` 调整）；任务产物会写入平台库并保留 SHA-256、版本与质量门禁关联
（`/api/artifacts/reviews` 等审阅中心端点目前仅提供后端 API，前端尚未接入专用审阅中心界面）。

### 资料库、审稿返修与运行追踪

「资料」工作面（`/library`）现已收敛为三个核心标签页：**项目总览**（`/library`）、**参考资料**（`/sources`）与**审稿返修**（`/rebuttal`）。`/runs` 与产出面板提供文本/PDF/图片预览、版本 diff、门禁详情与 Word 修订版导出；`/analysis` 支持运行比较与后台复现；`/api/project/export` 导出不含密钥和内部缓存的完整研究包；`/api/project/import?conflict=skip|overwrite|rename`（后端 API，前端暂无入口）可安全合并回项目并返回文件冲突清单。
项目首页提供 Ctrl/Cmd+K 全局搜索。
Citation/ClaimGrounding/Doc/Figure 门禁失败的产物不能被接受为 final。

常用接口：

- `GET /api/project/home`：项目摘要、活跃任务、风险、通知、资源消耗；
- `GET/PUT /api/workspace/profile`：读取或切换当前工作区的学术体系（`sci_en` 国际学术系统 / `cn_eng` 中文工程与学术系统）；
- `GET /api/sources/library.bib|ris`：资料库一键导出 BibTeX / RIS（前端「导出 .bib / 导出 .ris」已接入）；
- `POST /api/research/rebuttal/import` / `GET /api/research/rebuttal/response-letter.docx` / `POST /api/research/rebuttal/redline`：审稿意见文件导入（`.docx/.pdf/.txt/.md`）、`Response_Letter.docx` 导出、原稿 vs 修订稿 Track Changes 修订版导出（前端「审稿返修」页签已接入）；
- `POST /api/precheck/run` / `GET /api/precheck/runs/{run_id}` / `.../annotated.docx` / `GET /api/precheck/factory-card/{paper_name}`：投稿前体检专用确定性执行器与 paper 任务「论文出厂体检卡」；
- `GET /api/artifacts/reviews/{id}/preview|diff`：产物 Inspector（后端 API，前端暂无入口）；
- `POST /api/analysis/runs/{id}/rerun`：按脚本/输入/参数创建复现运行；
- `POST /api/tasks/{task_id}/steps/{step_id}/skip|takeover`：人工控制工作流节点（后端 API，前端暂无入口）；
- `GET /api/tasks/{task_id}/agents`：任务 Agent roster、角色、状态和耗时（后端 API，前端暂无专用面板）；
- `GET /api/approvals` / `POST /api/approvals/{id}/resolve`：持久化审批收件箱（后端 API；对话内的审批卡另走 WS 审批流）；
- `GET /api/search?q=...`：跨会话、任务和产物的统一检索（Ctrl/Cmd+K 命令面板已接入）；
- `GET /api/notifications`：通知中心（后端 API）。

以上标注“后端 API，前端暂无入口”的端点当前只能通过接口调用，界面中不提供对应按钮或面板。无前端消费者的内部/实验端点已做非破坏性冻结：OpenAPI `summary` 带 `[internal]` / `[experimental]` 前缀，成功响应附带 `X-RA-API-Status: internal|experimental` 响应头（完整清单见 [`PROJECT_STATUS.md`](PROJECT_STATUS.md)）。

**No SDK dependencies.** The agentic loop is implemented directly with `httpx` HTTP calls. The `llm/` layer normalizes Anthropic and OpenAI wire protocols into a unified interface. Tools are executed locally in-process.

## Output Structure

Each run creates a self-contained directory:

```
writing_outputs/YYYYMMDD_HHMMSS_<description>/
├── progress.md          # Real-time progress log
├── SUMMARY.md           # Project summary and file listing
├── PEER_REVIEW.md       # Automated peer review
├── drafts/              # v1_draft.docx, v2_draft.docx, ...
├── final/               # manuscript.docx
├── references/          # references.bib
├── figures/             # Generated figures and schematics
├── data/                # Input data files (CSV, JSON, etc.)
└── sources/             # All research results (audit trail)
```

## Skills

13 curated research skills (discovered progressively via `<available_skills>`):

| Category | Skills |
|----------|--------|
| **Writing & Review** | `scientific-writing`, `peer-review` |
| **Literature & Citations** | `literature-review`, `citation-management`, `parallel-web` |
| **Data & Visuals** | `statistical-analysis`, `figure-generation`, `scientific-schematics` |
| **Engineering & Grants** | `computer-science-ai`, `civil-structural-engineering`, `environmental-engineering`, `lca-carbon`, `research-grants` |

## Multi-Agent Mode

When enabled, the resumable pipeline (`research_assistant/pipeline/runner.py`) runs staged execution with SHA-256 artifact checkpoints:

1. **Plan** — decomposes the request into sections, research queries, empirical analyses, and figures
2. **Analysis** — optional empirical `ANALYSIS` stage (via persistent Python kernel); first-class task DAG step `analysis` whose detail panel shows input-data SHA-256, core metrics, and Python script snapshots; paper task attachments (`.csv/.xlsx/.docx/.pdf` etc.) are copied into the task directory and discovered here
3. **Research + Figures** — concurrent literature synthesis and figure generation with multimodal visual inspection
4. **Assemble** — writes the complete Word `.docx` paper via `PaperBuilder` (with OMML equations and CSL bibliography) from gathered materials
5. **Gates + Revision + Finalize** — runs `CitationGate`, `ClaimGroundingGate`, `DocGate` (including data-text numeric consistency), and `FigureGate` with bounded revision rounds (≤3), then produces `PEER_REVIEW.md` and `final/manuscript.docx`

Enable via CLI (`multi-agent on`), API (`multi_agent=True`), Web UI Tasks view (select a workflow such as `paper` from the 「任务模板」 dropdown, or choose 「单代理快跑」), or environment (`RA_MULTI_AGENT=true`).

## Data File Workflow

Place files in the `data/` folder before running the CLI. They are auto-classified and copied:

| File Type | Destination | Behavior |
|-----------|-------------|----------|
| `.docx`, `.md`, `.pdf` | `sources/` | Used as reference context (Word comments & PDF tables extracted) |
| `.png`, `.jpg`, `.svg` | `figures/` | Available as figures in the paper |
| `.csv`, `.json`, `.xlsx` | `data/` | Analyzed and integrated into results |

## Dependencies

Core runtime dependencies (`pyproject.toml`):
- `httpx>=0.27.0` — async HTTP client for LLM API calls (no LLM SDK dependencies)
- `python-dotenv>=1.0.0` — environment variable loading
- `requests>=2.31.0` — HTTP client for academic APIs and skill scripts
- `pypdf>=4.0` — PDF text extraction
- `openpyxl>=3.1` — Excel spreadsheet reading/writing
- `pandas>=2.0` — tabular data analysis
- `matplotlib>=3.8` — publication-ready figure generation
- `scipy>=1.11` — statistical and scientific computing
- `python-docx>=1.1.0` — Word `.docx` generation (`PaperBuilder`), OMML math, comments & Track Changes
- `pyyaml>=6.0` — YAML configuration and workflow/eval parsing

Optional extras:
- `[web]` — `fastapi>=0.115.0`, `uvicorn[standard]>=0.30.0`
- `[desktop]` — `[web]` + `pywebview>=5.0`, `pystray>=0.19.5`, `pillow>=10.0`, `playwright>=1.55.0`
- `[browser]` — `playwright>=1.55.0` (stateful browser automation)
- `[pdf-images]` — `pymupdf>=1.24.0` (high-fidelity PDF page rendering / extraction)

No LLM SDK dependencies — pure `httpx` HTTP calls.

## Acknowledgments

This project was inspired by and built upon [claude-scientific-writer](https://github.com/K-Dense-AI/claude-scientific-writer) by K-Dense-AI. We sincerely thank the original authors for their pioneering work in AI-assisted scientific writing.

## License

MIT
