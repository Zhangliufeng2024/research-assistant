# Research Assistant v3 多维度质量评估报告

- **评估对象**：`research-assistant-v3` v3.10.2（`main` @ `6497296`，工作区干净）
- **评估日期**：2026-12-13
- **方法**：动态工作流全量阅读（30 个代码切片）+ 逐条对抗核实 + 工具链实测 + 历史报告对照
- **总评**：**78 / 100（B）**——工程化与架构成熟度高，**科研可信度是当前最薄弱的一环**

> 本报告所有 `文件:行号` 均来自本次代码阅读与核实；所有量化指标来自本机实测，未做推测。
> 未经验证的条目在正文中显式标注「未核实」，不与已确认结论混列。

---

## 0. 结论摘要

| 结论 | 说明 |
|---|---|
| 工程底座扎实 | `ruff` 全绿、`mypy` 130 文件零问题、pytest 2875 通过、前端 497 通过、CI 矩阵完整、构建校验通过 |
| 分层与契约清晰 | 宿主层 → Pipeline → Kernel 单向依赖；`AgentRole`/`WorkflowRegistry` 声明式工作流；门禁（gates）独立成层 |
| 测试"量"充足，"质"不均 | 后端行覆盖 81%、前端 82.65%，但存在零断言测试、源码字符串断言、固定 sleep 等空转保护 |
| **科研正确性是短板** | 标准引用可被"自动核验"、作者-年份引用被合成伪 key 判失败、提及匹配可能挂错 DOI、失败分析被记为成功、引用工作台把汇总表当引文展示 |
| 安全边界有一处明显缺口 | `bash`/`run_python` 与 MCP 工具可读取 `.env`/私钥，绕过文件工具的凭据隔离（P0） |
| 交付文档漂移 | 用户手册中默认值、角色数、技能数、已删技能、Track Changes 导出描述均有过时或错误 |
| 历史严重项大多已修复 | 2026-08-31 报告的 S1–S4、S7–S10 已修复；S5 部分修复；**S6（bash 工作区围栏）未修复** |

**一句话判断**：这是一个"工程规范接近 A、科研领域语义保证约 C+"的系统。它已经具备长期维护的结构，但在"绝不误导用户、绝不放行不可信引用"这条主线上仍有若干必须优先封堵的缺口。

---

## 1. 评估计划、合理性自评与执行记录

### 1.1 计划（实际执行版本）

原计划为 12 个维度，执行中合并为 9 个互不重叠的维度，分四阶段：

| 阶段 | 内容 | 产出 |
|---|---|---|
| P1 摸底 | 仓库结构、行数、git 历史、CI、构建配置 | 规模基线与切片清单 |
| P2 全量阅读 | 按约 6,200 行/切片切成 30 片（后端 10、前端源码 5、前端测试 2、Python 测试 8、技能/脚本 3、契约 1、文档 1），每片由独立只读代理通读并输出结构化发现 | 每片 `summary`/`strengths`/`findings` |
| P3 对抗核实 | 每个切片一名核实代理，逐条尝试**否证**，给出 `confirmed / refuted / uncertain` 与证据 | 186 确认 / 14 否证 / 72 未核实 |
| P4 维度评级 | 9 维度评审 + 1 名批评者 | **因上游额度耗尽未完成**，本报告维度评级由主代理综合完成 |
| P5 工具实测 | ruff / mypy / pytest+coverage / tsc / vitest+coverage / 技能审计 / 构建校验 / 密钥扫描 | 全部量化指标 |

### 1.2 计划合理性自评

**成立之处**

1. **按行数切片而非按目录**：避免了 `tools/`（13,433 行）单目录过大、`eval/`（644 行）过小造成的覆盖偏差；30 片 × 约 6.2k 行与模型单次可靠阅读量匹配。
2. **"发现—否证"两阶段**：实测否证率 14/272 ≈ 5.1%，且否证项中包含"看似严重但调用方保证成立"的典型误报（如 `gates_runner.py:465`、`registry.py:39`），证明核实阶段必要。
3. **与工具实测交叉验证**：代理的静态阅读结论与 ruff/mypy/覆盖率/构建结果相互校验，避免"读起来像问题"被当成"运行时会出问题"。
4. **与历史报告对照**：用 2026-08-31 的 S1–S10 清单检查"问题是否复发"，比单次快照更有判断力。

**局限与偏差（已在第 8 节展开）**

1. LLM 阅读不是符号执行：跨模块的动态行为（并发时序、真实网络、Word 打开后的渲染）只能推断。
2. 核实代理与被核实代理同源同模型，存在共同盲区；否证结论本身也可能过度保守。
3. 9 个维度评审与批评者阶段因 429 未运行，维度分数缺少"独立评审面板"的第二意见。
4. 8 个切片的发现未进入核实（72 条中的 70 条），本报告对这 8 片仅采用主代理亲自复核过的 critical/high。
5. 未做性能压测、未在真实 WebView2 桌面环境做端到端验收、未验证第三方 API 的当前可用性。

### 1.3 执行记录（如实披露）

| 运行 | 结果 |
|---|---|
| 第 1 次 | 3 个阅读代理因结构化输出 schema 校验失败；26 个因上游 401（"智点额度已用完"）失败 |
| 第 2 次 | 40/42 代理 429（"WorkBuddy 额度已用尽"），仅 2 个成功 |
| 第 3 次（resume） | **52/70 代理完成**：30/30 阅读、22/30 核实；**8 个核实 + 9 个维度 + 批评者因 429 失败**（额度于 2026-12-14 15:08 UTC+8 重置） |

**覆盖**：526 个文件阅读记录（含跨切片重复），8 个文件为"仅交叉核对/仅契约核对"的部分读取；仓库共 731 个跟踪文件。30/30 切片均有阅读产出，**无未读切片**。

---

## 2. 工程基线（本机实测）

### 2.1 规模

| 范围 | 文件数 | 行数 |
|---|---:|---:|
| 后端 `research_assistant/` | 228 | 58,897 |
| 前端 `frontend/`（含测试） | 186 | 46,207 |
| 其中 `frontend/src` | — | 39,164 |
| Python 测试 `tests/` | 139 | 52,410（2,266 个 `def test_`） |
| `.claude/`（技能与运行契约） | 117 | 45,458 |
| `scripts/` | 10 | 2,589 |
| `docs/` | 24 | 5,015 |
| 仓库跟踪文件合计 | 731 | — |

git：174 次提交，2026-06-07 首次提交，2026-12-12 最近提交。

后端最大模块：`tools/` 22 文件 13,433 行、`web/` 19 文件 12,410 行、`runtime/` 18 文件 6,522 行、`docgen/` 8 文件 4,856 行。
最大单文件：`tools/citation_verify.py` 3,003 行、`web/settings.py` 1,222 行、`tools/registry.py` 1,211 行、`web/routes_analysis.py` 1,049 行、`web/chat_protocol.py` 1,040 行、`docgen/builder.py` 1,026 行。

### 2.2 工具链实测（全部本机执行）

| 检查 | 结果 |
|---|---|
| `ruff check research_assistant tests scripts build.py .claude/skills` | **All checks passed!** |
| `mypy research_assistant` | **Success: no issues found in 130 source files** |
| `pytest`（全量 + 覆盖率） | **2875 passed, 3 skipped**，168.46s，exit 0；行覆盖 **81%**（31,381 语句 / 5,005 未覆盖） |
| `npx tsc -b` | exit 0 |
| `npx vitest run --coverage` | **63 文件 / 497 用例通过**，10.66s；语句 82.65%、分支 78.13%、函数 64.24% |
| `python scripts/audit_skills_duplication.py --strict` | 114 文件；字节级重复 0、冗余文件 0、断链引用 0、畸形 `run_script()` 0，exit 0 |
| `python build.py --check-only` | 四处版本一致 3.10.2；密钥扫描通过；警告 `.env` 含真实 `LLM_API_KEY`（不会打包） |
| 密钥跟踪检查 | `git ls-files` 中仅 `.env.example` 命中敏感文件名模式 |
| `subprocess` 审计 | 5 处调用点，**无 `shell=True`、无 `os.system`** |
| 前端 XSS 面 | `frontend/src` 无 `dangerouslySetInnerHTML` / `innerHTML =` / `eval(` / `new Function(` |
| 静默吞异常 | 后端 **64 处 / 31 文件**（`py_kernel.py` 9、`desktop.py` 4、`bash.py` 4 等） |

### 2.3 覆盖薄弱点（实测，非推测）

后端低覆盖：`web/__init__.py` 22%、`tools/frozen_exec.py` 56%、`tools/academic_search_snowball.py` 67%、`tools/py_kernel.py` 69%、`web/routes_papers.py` 70%、`web/routes_analysis.py` 71%、`tools/browser_automation.py` 71%、`web/chat_mentions.py` 72%、`tools/bash.py` 73%、`tools/doc_reader.py` 73%、`web/routes.py` 73%、`tools/citation_verify.py` 75%（1,578 语句）。

前端低覆盖：`components/tasks/taskPieces.tsx` 14.28%、`views/ArtifactReviewView.tsx` 55.99%、`hooks/useChatMessageActions.ts` 58.53%、`lib/desktopNotifications.ts` 57.89%、`stores/prefsStore.ts` 64%、`lib/api.ts` 69.44%、`views/ChatView.tsx` 73.15%（分支 20%）、`views/TasksView.tsx` 72.17%（分支 22.22%）。

> 注意：低覆盖文件恰好是本次缺陷高发区（`citation_verify`、`chat_mentions`、`routes_analysis`、`bash`、`ArtifactReviewView`、`TasksView`），说明覆盖缺口与风险分布高度重合。

---

## 3. 维度评级总表

| # | 维度 | 评级 | 分数 | 一句话依据 |
|---|---|---|---:|---|
| 1 | 架构与模块化 | **A-** | 86 | 分层与依赖方向清晰，声明式工作流与门禁分离；仍有 3,000 行级巨型模块 |
| 2 | 后端代码质量 | **B+** | 80 | ruff/mypy 零告警、注释严谨；64 处静默吞异常与并发/事务细节缺陷 |
| 3 | 前端代码质量 | **B-** | 73 | 类型与构建可靠，但存在严重的状态展示误导与多处陈旧状态竞态 |
| 4 | 安全 | **B** | 76 | 围栏/SSRF/token/凭据隔离成体系；bash 与 MCP 两条越权读取路径未封堵 |
| 5 | 可靠性/容错 | **B** | 75 | 事务、毒丸封顶、退避重连良好；单点损坏可砖化历史、失败被记成功 |
| 6 | 性能与资源 | **B+** | 82 | 连接复用、背压、保留策略到位；事件循环阻塞与大对象缓冲仍有 |
| 7 | 测试 | **B+** | 80 | 2,875 后端 + 497 前端、CI 矩阵完整；空转测试与脆弱断言削弱保护力 |
| 8 | **科研领域正确性** | **C+** | **68** | 引用核验、标准判定、溯源记录、修订保真均存在可误导用户的缺陷 |
| 9 | 交付与工程化 | **A-** | 87 | 构建校验、版本一致性、静态产物校验、审计脚本齐全；文档漂移明显 |
| — | **加权总分** | **B** | **78** | 权重：架构 15%、后端 15%、前端 10%、安全 15%、可靠 10%、性能 5%、测试 12%、领域 13%、交付 5% |

---

## 4. 分维度评述

### 4.1 架构与模块化 — A-（86）

**优点**

- 宿主层（IO/工具）→ `pipeline/`（PLAN → RESEARCH ∥ FIGURES → ASSEMBLE → GATES → REVISION → FINALIZE）→ `kernel/` 的单向依赖在代码中成立，`gates/`、`docgen/`、`workflows/` 各自封闭。
- 声明式工作流（`AgentRole` / `WorkflowRegistry`）替代动态 Python 编排，预算、角色、阶段都可静态检查；动态执行器已归档，主线不含 `dynamic_runner`。
- 运行时层拆分到位：`platform_store.py` 已从 2,356 行缩到 24 行，拆为 `store_tasks.py`（810）、`store_research.py`（737）、`store_research_manifest.py`（611）、`store_queue.py`（479）、`store_base.py`（332）。
- 工具注册表对模型可控参数做无条件覆写（`registry.py:1088` 覆写 `sandbox`/`write_anchor`），并在 `get_schemas` 返回前复制定义列表（`registry.py:801`），从结构上消除路径逃逸与模块级状态污染。

**问题**

- 巨型模块仍集中：`tools/citation_verify.py` 3,003 行承担 DOI 查询、标准判定、元数据比对、BibTeX 修复四类职责；`web/settings.py` 1,222 行、`docgen/builder.py` 1,026 行同理。这类模块的单元测试难以隔离，也是缺陷密度最高处。
- `tools/` 单目录 22 文件 13,433 行，缺少按领域（citation / search / exec / document）再分层的边界，新工具容易继续堆叠。
- 26 条已确认发现无 `category` 字段（阅读代理未分类），说明部分切片的语义边界本身不够清晰。

**建议**：优先拆 `citation_verify.py`（DOI 解析 / 标准判定 / 元数据比对 / BibTeX 修复四个子模块），并把"标准判定"提升为独立策略对象，便于替换与测试。

---

### 4.2 后端代码质量 — B+（80）

**优点**

- 静态质量在本规模下罕见地干净：ruff、mypy 全绿；`pyproject.toml` 的 ruff 规则集（E,F,W,I,UP,B）与 CI 一致。
- 注释质量高，且**记录的是"为什么"而不是"是什么"**：大量 `P1-x`/`P2-x` 编号直接对应历史评审项，例如 `tools/permissions.py:1-70` 的检查面说明、`utils.py:237` 对"假 citation_style"的如实声明（`extract_citation_style()` 恒返回 `"BibTeX"`，docstring 明确指出修文档不改行为是刻意的）。
- 写路径普遍原子化：`.env`、`.bib` 写入带备份；`store_queue.py` 的 `claim_job` 使用 `BEGIN IMMEDIATE` 并为崩溃毒丸设置逐行推进的终态封顶（最多 50 次）。
- WebSocket 连接注册改为按 `(ws_key, sid)` 键控并比对 `sink_fn` 身份（`web/chat.py:722/759/817`、`web/chat_stream.py:118/143/212`），修复了历史的重连串台问题。

**问题（已确认）**

- **静默吞异常 64 处 / 31 文件**，其中 `tools/py_kernel.py`（9）与 `web/chat.py`、`web/chat_stream.py`、`web/ws.py` 各 3 处位于关键路径；部分 `except: pass` 会掩盖状态不一致。
- 并发细节：`routes_sources.py:392` 三个 BibTeX 写入口使用两把不同的锁；`tools/py_kernel.py:437` 在线程化服务中使用 `preexec_fn`（POSIX 下可能死锁）；`kernel/memory.py:102` 每实例 RLock 保护共享 `memory.json`，跨实例仍会丢更新；`web/chat_history.py:66` 的写冲突检查在 `await request.json()` 之前（TOCTOU）。
- 事务顺序：`web/routes_export.py:295` 先提交数据库清单再写文件，失败留下不一致状态；`web/chat_stream.py:528` 先推进用量基线再写库，遥测失败会永久丢掉增量。
- 资源生命周期：`mcp_client.py:147` 取消 `connect()` 会泄漏子进程与 reader 任务；`api.py:265` 在 `try` 之外完成初始化，异常时泄漏 LLM client 与工具注册表。

**建议**：把"静默吞异常"收敛为显式 `logger.warning(..., exc_info=True)` 或带类型的 `Result`；对三个 BibTeX 写入口统一到单一写锁。

---

### 4.3 前端代码质量 — B-（73）

**优点**

- TypeScript 构建零错误；协议层（`lib/protocolChat.ts`、`lib/protocolTask.ts`）对帧类型有完整建模，WebSocket 重连使用指数退避并在放弃时把相位回落 `idle`（`stores/chatStore.ts:154-160`）。
- `taskStore.ts:118-164` 的重连状态机完整：`reconnectAttempts`、`cancelReconnect()`、`giveUpReconnect()`、`scheduleReconnect()`（`min(800 * 2^n, 8s)`），成功后复位。
- 前端测试 497 条、63 文件，包含 DOM 级测试（如 `views/__tests__/audit2Fixes.dom.test.tsx` 782 行），对历史修复有回归保护。

**问题（关键两条为 critical/high，均已亲自复核）**

1. **引用工作台的展示逻辑会把"未核验"显示成"已核验"（critical）** — `frontend/src/components/tasks/CitationWorkbench.tsx`
   - `normalizeStatus`（25-36 行）只识别 `retract/unverified/uncertain/uncited`，**其余一律 `return "verified"`（35 行）**，包括后端真实的 `network_error`。
   - `parseCitationVerificationReport`（38-93 行）把 `## Summary` 表格的每一行当作一条引文（`key="Total citations"`、`statusCell="**12**"` → verified），真正的 `### [TAG]` 条目完全不解析。
   - 只要解析出任意一行（`entries.length === 0` 才返回 null，130 行），界面就渲染出 9 条"已核验"的假引文。
   - 影响：这是**用户直接看到的结论层**，会把核验失败/未执行呈现为通过，直接违背系统"不编造、不误导"的核心承诺。
2. **等待看门狗永不触发（high）** — `frontend/src/hooks/useChatWaitWatchdog.ts:17`
   - effect 依赖包含 `chat.budget`，每次变化都 `setTimedOut(false)` 并重建 20s 定时器；后端 `web/api.py:43` 的 `USAGE_TICK_INTERVAL = 1.0` 每秒发一帧用量，`protocolChat.ts:215-220` 每帧替换 `c.budget` → 定时器每秒重置，等待超时提示永远不出现。
3. **陈旧状态竞态（medium，6 处）**：`ArtifactReviewView.tsx:168`（切换评审时旧详情/预览/diff 先渲染）、`useTaskWorkspace.ts:279`（切换运行时旧数据进入 pipeline 阶段）、`PdfReaderDrawer.tsx:68`（未排序的页面响应覆盖当前页）、`ArtifactsPanel.tsx:59`（切换根节点不取消/不校验代次）、`useChatSessionRouting.ts:31`（路由 effect 与 NavRail 重复打开同一会话）、`Composer.tsx:272`（增强结果覆盖用户 await 期间的输入）。
4. **数据丢失（high）**：`ResearchView.tsx:93` 的旧版 rebuttal 迁移在全失败后仍无条件 `localStorage.removeItem`。
5. **交互一致性**：`TaskDrawers.tsx:228` 日志抽屉每次新条目强制滚到底，历史不可读；`ResearchGraphColumns.tsx:170` 静默截断 12 条无提示；`FilePreviewModal.tsx:32` 无焦点管理/焦点陷阱。

**建议**：把 `CitationWorkbench` 的解析改为与后端 `CITATION_VERIFICATION.md` 的 `### [TAG]` 结构对齐，未知状态默认 `unknown` 而非 `verified`，并加一条"状态必须来自条目而非汇总表"的契约测试。

---

### 4.4 安全 — B（76）

**优点（成体系的防线）**

- 工作区围栏 `safe_resolve()` 覆盖附件与数据文件（`web/chat_protocol.py:413` 对 `outputs/<sid>/uploads` 做 Windows 锚点处理）。
- 工具注册表无条件覆写模型可控的 `sandbox`/`write_anchor`（`registry.py:1088`）。
- 子进程环境净化：`tools/exec_provider.py` 的 `sanitized_exec_env()` 被 `tools/bash.py:742`、`tools/frozen_exec.py:109`、`mcp_client.py:100-102` 统一使用。
- 本地 API 启动 token（`web/app.py:82-113`）：`secrets.token_urlsafe(32)`、`x-ra-token` 头/查询参数、`TokenInjectingStatic` 仅向回环注入、可显式关闭。
- 导入压缩包具备流式累计上限与逐条路径校验（`web/routes_export.py:230-420`：`MAX_IMPORT_ARCHIVE_BYTES`、`MAX_IMPORT_SINGLE_FILE_BYTES`、`MAX_IMPORT_UNCOMPRESSED_BYTES`、`_verify_zip_entry_stream`、`_validate_import_rel_path`）。

**问题（2 条 high 已确认）**

1. **内建 `bash` 可读取 `.env`/私钥（high）** — `tools/permissions.py:352` 的 `_scan_text` 对 bash/`run_python` 只跑危险命令正则与 `_dangerous_rm`，不调用 `is_sensitive_credential_path`；而 `read_file` 在 `file_ops.py:119/127` 被硬拒。实测 `grep safe_resolve|workspace tools/bash.py` **无任何输出**——历史 S6 未修复。模型只需执行 `type .env` / `cat ~/.ssh/id_rsa` 即可回传凭据。
2. **MCP 工具绕过凭据路径拦截（high）** — `permissions.py:517` 的 `_find_sensitive_tool_target` 只识别 7 个内置文件工具，`mcp_<server>_<tool>` 一律返回 `None`；`agent_supervision.py:444-449/502-507` 对所有工具（含 MCP）触发 `PRE_TOOL_USE`，但 `_scan_text` 对未知工具从不检查敏感路径。`file_ops.py` 的逐函数兜底只覆盖内置工具，因此 MCP 读取 `.env` 可通行。
3. **中危**：`tools/browser_automation.py:139` 下载前重新解析主机名，存在 DNS rebinding SSRF；`web/app.py:525` 对任意回环对端注入 token 而不校验 `Host`/`Origin`（恶意本地页面可借浏览器读 API）；`pipeline/plan.py:17` 的 `_sanitize_filename` 未剥离 `..` 与 `.`，可越出 `figures/`；`build.py:125` 密钥预扫描按 `path.suffix` 过滤，恰好漏掉文件名就是 `.env` 的文件。

**建议**：把"敏感路径判定"下沉到执行层（bash 参数解析 + MCP 工具目标解析），而不是依赖工具名白名单；对回环 token 注入增加 `Host`/`Origin`/`Sec-Fetch-Site` 校验。

---

### 4.5 可靠性/容错 — B（75）

**优点**

- SQLite 使用 WAL 与显式事务；`store_queue.py` 的崩溃恢复有界（毒丸最多 50 次并逐行推进终态），不会无限重试。
- `.env`/`.bib` 写入原子化并保留备份；`tools/file_ops.py` 的 `apply_patch` 具备批次回滚意图。
- 任务中心改为**每帧复用同一连接**（`runtime/task_hub.py:342` 注释明确记录旧实现每帧 4-5 次建连），一帧内 4-5 次写操作合并提交。
- WebSocket outbox 背压策略为"丢最旧帧"且不修改共享状态；分析子进程支持先 terminate 后 kill 的协作取消。
- 后端全量测试 2,875 条、前端 497 条，为回归提供了基本盘。

**问题（均为已确认，medium 居多但后果重）**

- **单行损坏砖化全部历史**：`artifacts/versioning.py:159` 的 `_load` 遇到 `events.jsonl` 任一坏行即抛 `VersionIndexError`，而它被所有版本操作调用；`_append_event` 用 `open("a")` 无 fsync，断电即可产生坏行。结果是"一次崩溃 = 该产物版本历史永久不可用"。
- **失败被记为成功**：`tools/analysis_capture.py:270` 的 `_EXIT_CODE_RE` 用 `.match` 只匹配串首，超时（`Error: Python code timed out...`）、解释器缺失、临时文件写入失败等文案都不匹配 → 失败运行以 `exit_code 0` 写入可复现性账本。
- **半成品状态**：`routes_export.py:295`（先库后文件）、`chat_stream.py:528`（先基线后写库）、`pipeline/artifacts.py:147`（单条坏记录清空全部缓存）。
- **资源与快照**：`context/zotero.py:53` 对 WAL 模式的活动 Zotero 库做非原子复制，产生撕裂快照；`browser_automation.py:256/270` 与 `citation_import.py:702` 先把响应体完整缓冲再检查 50 MB 上限，内存可被打爆。
- **发射后不管**：`runtime/approval_push.py:48` 的 `create_task` 无引用、异常被吞，任务可能被事件循环回收。
- **取消语义**：`llm/fallback.py:17/104-114` 已明确 `CancelledError/KeyboardInterrupt` 不参与降级，并用 `published` 标记阻止"已吐字后换模型"；但外层调用方仍有多处把取消当作普通失败处理（`routes_analysis.py:507` 会遗留子进程）。

**建议**：为 `events.jsonl` 增加"跳过坏行 + 归档原始文件"的容错读取，并在写入后 `flush()+os.fsync()`；把执行结果改为结构化 `(returncode, stdout, stderr)`，禁止用文案解析判成功。

---

### 4.6 性能与资源 — B+（82）

**优点**

- `httpx.AsyncClient` 与 `Semaphore` 按事件循环用 `WeakKeyDictionary` 隔离并通过 `close_shared_clients` 释放（`tools/citation_verify.py:96`），避免跨循环复用与连接上限泄漏。
- WebSocket 背压、任务中心的单连接复用、janitor 的保留策略（草稿/工具输出/tmp 按天数清理）都在位。
- 前端静态产物由 Vite 构建并纳入 CI diff 校验，不存在"源码改了产物没更新"的隐性偏差。

**问题（已确认）**

- `web/workspace.py:438` 的"异步"工作区切换在事件循环上执行数秒的文件系统/SQLite 工作；`web/chat.py:528` 的 `delete_session` 同步删除目录，二者会卡住所有并发请求。
- `context/sources.py:664` 的语义检索在 Python 中逐条 `json.loads` 最多 8,000 个 embedding blob，单查询 CPU 峰值高。
- 下载类路径（`browser_automation.py:256/270`、`citation_import.py:702`）先全量缓冲后检查上限，既是内存风险也是尾延迟风险。
- `web/routes_export.py:115` 请求 `limit=1000`，底层存储最多返回 500 条，静默截断。

**建议**：工作区切换改为 `run_in_executor`/线程池；语义检索下沉为 SQLite `json_extract` 或预计算向量列；下载改为流式计数并在超限时中止。

---

### 4.7 测试 — B+（80）

**优点**

- 后端 2,875 通过 / 3 跳过，行覆盖 81%；CI 在 Ubuntu + Windows × Python 3.10–3.13 上跑，覆盖率门槛 78%（Ubuntu 3.12）。
- 前端 497 通过、63 文件、语句 82.65%，含 DOM 测试与协议级测试。
- 治理类测试存在：`tests/test_skills_docs_governance.py` + `scripts/audit_skills_duplication.py --strict`（114 文件、0 重复、0 断链、0 畸形 `run_script()`）。
- 历史回归有专门用例（如 `audit2Fixes.dom.test.tsx`、`test_routes_hardening.py`、`test_ws_lifecycle_hardening.py`）。

**问题（已确认/未核实分开列出）**

- **零断言测试（已确认，low）**：`tests/test_round3.py:220` 的 `test_counts_consecutive_identical_calls` 定义了内部 `async def drive()` 但从未调用、无断言，永远通过。
- **无法失败的测试（已确认，low）**：`tests/test_mcp_client.py:136` 只断言 `conns == []`，捕不到它声称保护的回归；同文件 138 行的另一用例已覆盖，故不按 high 计。
- **源码字符串断言（已确认，medium）**：`tests/test_concurrency_stage1.py:319` 用源码字符串匹配替代行为断言，注释或格式重排即可绕过。
- **会挂起套件的测试（已确认，medium）**：`tests/test_ws_lifecycle_hardening.py:106` 的读取循环无超时，回归时挂起整个套件；本地未安装 `pytest-timeout`（CI 用 `pytest -q --timeout=120`）。
- **脆弱时序（已确认，medium）**：`tests/test_agent_kernel.py:470` 使用墙钟 sleep 与紧阈值；`:864` 名为 "Concurrent" 的预算竞态测试实际同步顺序执行。
- **假代理（已确认，medium）**：`tests/test_pipeline.py:203` 的假阶段代理靠正则匹配 prompt 散文来定位输出，流水线文案改动即失效。
- **前端空转（已确认，medium）**：`lib/__tests__/phase3Protocol.test.ts:66` 只验证 `signal` 存在、从不触发定时器；`lib/__tests__/ws.test.ts:86` 的查询串 token 完全无覆盖。
- **覆盖与风险错位**：见 2.3，缺陷最密集的 `citation_verify.py`（75%）、`chat_mentions.py`（72%）、`routes_analysis.py`（71%）、`bash.py`（73%）覆盖均低于均值。

**建议**：为"零断言/无法失败"的用例加治理检查（如 AST 级检测"无 assert"测试并列入 CI 警告）；给 WS 读取循环统一加超时；本地开发依赖补 `pytest-timeout`。

---

### 4.8 科研领域正确性 — C+（68）

这是本项目最应关注、也是本次评估中问题最密集的维度。

**优点**

- 引用核验不是"假装核验"：真实调用 Crossref/DataCite/OpenAlex/PubMed，具备 DOI 404 探测、元数据比对、撤稿检查与审稿友好报告。
- 门禁体系完整：ClaimGroundingGate、CitationGate、DocGate、FigureGate，覆盖"主张—证据—引用—文档—图"五类交付语义。
- 文档生成具备真 OMML 公式、真 OOXML Track Changes（`docgen/docx_diff.py`）、纯 Python CSL 格式化，不依赖 Word/LibreOffice。
- 可复现性账本（`tools/analysis_capture.py`）与证据矩阵（`runtime/evidence_trace.py`）的设计意图正确。
- 标准条款查询（`lookup_standard_clause`）与工程标准识别有独立实现。

**问题（按后果排序）**

1. **标准引用可被"自动核验"（high，确认）**
   - `tools/citation_verify.py:2081`：`is_standard` 分支直接返回 `verified_standard` / 0.95，**无视** `doi_404`（2075-2079 已生成"likely fabricated"备注），把死 DOI 升级为 95% 可信。
   - `:1809`：任意非空 `standard_number` 即判为标准；`:1812-1820` 正则命中标题/期刊/出版商也算。仓库内**没有任何标准白名单数据**，但 `source="standard_whitelist"` 的标签会误导用户与下游门禁。
   - `citation_gate.py:106-112` 与 `_VERIFIED_STATUSES`（205-209）把它计入"已核验"，通过率被系统性抬高。
2. **合法作者-年份引用被判 `undefined_key`（high，确认）**
   - `gates/claim_grounding_gate.py:458`（及 470-477）：`_match_author_year_to_bib` 失败且存在 `bib_map` 时，构造合成 key `"{author} ({year})"`，`apa_ref_line` 被丢弃，最终在 `:884` 标 `undefined_key`、`:980-985` 令 `passed=False`。多作者、`et al.`、CJK 姓名、变音符号都会触发；这是**确定性误报**，会阻断正确引用的稿件。
3. **提及匹配可挂错 DOI（high，确认）**
   - `web/chat_mentions.py:271`：用 `ref_stem in e_title.lower()` 或反向子串匹配，文件名如 `2021`、`review` 会命中第一条无关文献并覆盖 title/doi/bib_key，随后 `:290-294` 输出错误 DOI。`:282` 还用贪婪正则从任意片段抓 DOI。
4. **失败分析被记为成功（high，确认）** — `tools/analysis_capture.py:270`，见 4.5。这直接污染"科研溯源"。
5. **修订保真不足（2 条 high，确认）**
   - `docgen/docx_diff.py:506`：保留的特殊 run（OMML 公式、含媒体 run）被无条件追加到段尾；整段删除时公式/图片仍原样保留（`:510-536` 只给 `pPr` 加 `w:del`）。
   - `:552`：新增段落按纯文本重建，丢失 OMML/图片/超链接/`rPr`——含公式的新增段落会退化为纯文本。
   - 另有 `:675`（单元格仅第一段做行内 diff）、`:670`（表格新增/删除 hunk 被忽略）、`:443`（行内 diff 删除超链接/书签/域代码/批注范围/既有修订）。
6. **引用工作台展示误导（critical，未核实切片，主代理已亲自复核）** — 见 4.3。`nodes` 解析错误 + 默认 `verified`，把汇总表 9 行渲染成"已核验引文"。
7. **技能脚本可覆盖用户输入（critical，未核实切片，主代理已亲自复核）**
   - `.claude/skills/literature-review/scripts/verify_citations.py:221-226`：`output_file = filepath.replace('.md', '_citation_report.json')`；输入不含 `.md` 时返回原路径，`open(output_file,'w')` **覆盖用户输入文件**。
8. **其余领域缺陷（中危，确认）**
   - `tools/citation_verify.py:1993`：空 `authors` 字符串绕过 `None` 跳过逻辑，无作者字段的条目永远无法核验（即使 DOI 精确命中）。
   - `:2942`：`fix_bibtex` 以 citation key 为键更新字段，重复 key 会互相写入 DOI/期刊。
   - `:2830`：BibTeX 转义施加到 `doi` 字段，含下划线的 DOI 被破坏。
   - `gates/claim_grounding_gate.py:405`（数字 `[n]` 引用在无编号 refs 时不产锚点）、`:630`（共享数字抑制数值矛盾检测）。
   - `docgen/builder.py:670`（表格超出表头数的单元格被静默丢弃）、`docgen/templates.py:249`（未解析 `{ref:label}` 以 `[??label]` 进入 .docx）、`docgen/bibtex.py:243`（`and others` 产生悬空连接词并伪造 "A." 首字母）。
   - `gates/figure_gate.py:426`（SVG 绕过尺寸/空白/视觉检查）、`runtime/evidence_trace.py:38`（未打标签的证据全部计入并按 1000 截断）。
   - 技能脚本：`extract_metadata.py:312`（arXiv 有 DOI 时缺 journal）、`:466`（识别 `url`/`pmcid` 但 `extract()` 无分支）、`plot_data.py:390`（`tick_labels=` 需 matplotlib>=3.9 而声明 >=3.8）、`:460`（零方差 KDE 崩溃）。

**建议**：这个维度的修复优先级应高于任何性能或体验项。最小闭环是：① 标准判定改为"白名单命中才算 verified，否则 uncertain"；② 作者-年份未匹配改为非阻断 warning；③ 提及匹配改为按 `source_id`/规范化标题精确匹配；④ 引用工作台改为解析真实条目结构并以 `unknown` 为默认；⑤ 技能脚本输出路径改为同目录固定后缀并拒绝覆盖输入。

---

### 4.9 交付与工程化 — A-（87）

**优点**

- `build.py --check-only` 校验四处版本一致、密钥扫描、打包清单；PyInstaller 冻结态契约（`run_script(f"{WS}/.claude/skills/...")`）在技能文档中统一执行，审计脚本对畸形调用零容忍。
- CI 完整：后端矩阵 8 组合、覆盖率门槛、技能审计、构建检查、前端 `tsc -b` + vitest + build + `research_assistant/web/static/` 无 diff 校验。
- `docs/` 24 文件覆盖用户指南、协议、Docker 部署、质量与审计规范；仓库有 174 次提交的连续历史。

**问题（文档漂移，已确认/抽查）**

- `docs/USER_GUIDE.md:168` 写 `LLM_REQUEST_INTERVAL` 默认 2s，实测 `research_assistant/constants.py:14` 为 **0.1**。
- `docs/USER_GUIDE.md:316` 宣称 Web 变更页支持导出 Word Track Changes，功能未接线。
- `docs/USER_GUIDE.md:294` 技能清单仍列已删除的 `research-lookup` 与 `markitdown`。
- `docs/USER_GUIDE.md:272` 写"/role 7 个内置角色"，实际 6 个且同文自相矛盾；`:33` 写核心技能 17 个，实际 15 个。
- `docs/DOCKER-DEPLOY.md:87` 三条 `/api/status` 断言缺少 API token 必 401 的说明（当前 token 机制下会直接失败）。
- `docs/quality/skills-duplication-audit.md:184` 无日期/版本，审计结论整体失效。
- `docs/protocol.md:302` 把 `RA_PIPELINE` 描述为可回退开关，实际仅状态展示。
- `.deploy/deploy-tumu.sh:106`（high，确认）：Docker 配置卷挂载到应用从不读写的路径，部署后配置不生效。
- `scripts/e2e_research_os.py:76`：硬编码 18765 端口且无占用预检，可能连到残留进程造成"假绿"。

**建议**：把文档中的"默认值/数量/能力"改为从代码或单一事实源生成（至少加 CI 断言），并把 Docker 卷路径纳入部署冒烟测试。

---

## 5. 缺陷分级清单

### 5.1 P0（应在下一版本前修复）

| # | 位置 | 级别 | 问题 | 修复要点 |
|---|---|---|---|---|
| 1 | `.claude/skills/literature-review/scripts/verify_citations.py:221-226` | critical | 输入文件名不含 `.md` 时报告路径等于输入路径，`open(...,'w')` 覆盖用户文件 | 固定同目录 `_citation_report.json` 后缀；写入前拒绝 `output_file == filepath` |
| 2 | `frontend/src/components/tasks/CitationWorkbench.tsx:25-130` | critical | 汇总表被当引文解析，未知状态默认 `verified`，界面展示 9 条假"已核验" | 解析 `### [TAG]` 条目；默认 `unknown`；加契约测试 |
| 3 | `research_assistant/tools/permissions.py:352`（+ `tools/bash.py`） | high | `bash`/`run_python` 可读 `.env`/私钥，绕过 `read_file` 的硬拒 | 执行层解析命令目标并调用 `is_sensitive_credential_path`；`run_python` 的软 ask 升为硬拦 |
| 4 | `research_assistant/tools/permissions.py:517` | high | MCP 工具绕过敏感路径拦截 | 对 `mcp_*` 解析字符串参数中的路径并统一判定 |
| 5 | `research_assistant/tools/citation_verify.py:2081` / `:1809` | high | 死 DOI 被升级为 95% 已核验；无标准白名单却标 `standard_whitelist` | `doi_404` 优先；标准未命中白名单返回 `uncertain` |
| 6 | `research_assistant/gates/claim_grounding_gate.py:458/470-477` | high | 作者-年份未匹配 → 合成 key → `undefined_key` 阻断合法稿件 | 改用 `rendered_evidence`，未匹配改为非阻断 warning |
| 7 | `research_assistant/web/chat_mentions.py:271/282` | high | 子串匹配可把另一篇论文的标题/DOI/key 挂到提及上 | 按 `source_id`/规范化标题精确匹配；DOI 只从受控字段取 |
| 8 | `research_assistant/tools/analysis_capture.py:270` | high | 超时/解释器缺失/写临时文件失败被判成功并记入溯源账本 | 结构化 `(returncode, output)` 判定 |
| 9 | `research_assistant/docgen/docx_diff.py:506/552` | high | 修订输出把公式/图片移到段尾；新增段落丢公式/图片/超链接 | 保留特殊节点原位；新增段落 deepcopy 原 run |
| 10 | `frontend/src/views/ResearchView.tsx:93` | high | 迁移全部失败仍删除 `localStorage` 键 | 仅在全成功或用户确认后删除 |
| 11 | `frontend/src/components/research/RebuttalMatrixTab.tsx:260` | high | 状态与文本各自发单字段 PUT，服务端整行替换，交错响应覆盖输入 | 合并为一次 PATCH 或用版本号/ETag |
| 12 | `frontend/src/hooks/useChatWaitWatchdog.ts:17` | high | 每秒用量帧重置 20s 定时器，等待提示永不触发 | 依赖仅保留 `phase`/消息数，budget 变化不重置 |
| 13 | `.deploy/deploy-tumu.sh:106` | high | Docker 配置卷挂到应用不读写的路径 | 对齐实际配置目录并加部署冒烟 |

### 5.2 P1（本迭代内修复，均为已确认 medium）

- **事务/一致性**：`web/routes_export.py:295`、`web/chat_stream.py:528`、`pipeline/artifacts.py:147`、`artifacts/versioning.py:159`（坏行容错 + fsync）。
- **并发**：`web/routes_sources.py:392`（统一 BibTeX 写锁）、`tools/py_kernel.py:437`（去掉 `preexec_fn`）、`kernel/memory.py:102`、`web/chat_history.py:66`、`web/chat.py:691`（重连清墓碑与删除竞态）。
- **资源**：`modules/mcp_client.py:147`（取消清理）、`api.py:265`（初始化置于 try 内）、`browser_automation.py:256/270`、`citation_import.py:702`、`context/zotero.py:53`。
- **事件循环**：`web/workspace.py:438`、`web/chat.py:528`。
- **领域**：`citation_verify.py:1993/2830/2942`、`claim_grounding_gate.py:405/630`、`gates_runner.py:686`（缺 key 时整库追加导致重复）、`docgen/docx_diff.py:443/670/675`、`docgen/builder.py:670`、`docgen/templates.py:249`、`docgen/bibtex.py:243`、`gates/figure_gate.py:426`、`runtime/evidence_trace.py:38`、`runtime/store_research.py:545`。
- **安全**：`browser_automation.py:139`（DNS rebinding）、`web/app.py:525`（token 注入校验）、`pipeline/plan.py:17`（文件名剥离 `..`）、`build.py:125`（`.env` 无后缀）。
- **前端体验**：`ArtifactReviewView.tsx:168`、`useTaskWorkspace.ts:279`、`PdfReaderDrawer.tsx:68`、`ArtifactsPanel.tsx:59`、`Composer.tsx:272`、`FilePreviewModal.tsx:32`、`ResearchGraphColumns.tsx:170`、`TaskDrawers.tsx:228`。
- **测试治理**：`tests/test_concurrency_stage1.py:319`、`tests/test_ws_lifecycle_hardening.py:106`、`tests/test_agent_kernel.py:470/864`、`tests/test_pipeline.py:203`、`frontend/src/lib/__tests__/phase3Protocol.test.ts:66`、`ws.test.ts:86`。

### 5.3 P2（低危，择机处理）

87 条 low 集中在：注释与实现漂移、错误文案不精确、缓存分支死代码、无引用的审计脚本、技能脚本参数边界（`plot_data.py` 零方差/DPI 回退、`extract_metadata.py` 的 CJK citation key 塌缩）、文档小错。完整清单见评估原始数据（见第 8 节说明）。

---

## 6. 与历史评估的对照（问题是否复发）

对照 `docs/CODE_REVIEW_2026-08-31.md`（v3.6.0，941 Python + 213 Vitest）与 `docs/quality-assessment-2026-08-31.md`（v3.7.2）：

| 历史项 | 现状 | 证据 |
|---|---|---|
| S1 工具注册表模块级状态被永久修改 | **已修复** | `tools/registry.py:521/801/1088` |
| S2 WebSocket sink 注册串台 | **已修复** | `web/chat.py:722/759/817`、`chat_stream.py:118/143/212` |
| S3 放弃重连后相位卡住 | **已修复** | `chatStore.ts:154-160` |
| S4 项目导入 zip 无上限/路径逃逸 | **已修复** | `web/routes_export.py:230-420` |
| S5 权限黑名单可绕过 | **部分修复** | `tools/permissions.py:1-70` 已记录旧绕过点并改为拼接全部字符串参数；但路径拦截仍只覆盖内置文件工具 |
| S6 bash/run_python 未受工作区围栏约束 | **未修复** | `grep safe_resolve\|workspace tools/bash.py` 无输出 |
| S7 MCP 子进程环境未净化 | **已修复** | `mcp_client.py:100-102`、`bash.py:742`、`frozen_exec.py:109` |
| S8 降级链吞掉取消语义 | **已修复** | `llm/fallback.py:17/104-114`（含 `published` 追踪） |
| S9 本地 API 无启动 token | **已修复** | `web/app.py:82-113` |
| S10 任务重连无退避/放弃 | **已修复** | `taskStore.ts:118-164` |
| `task_hub` 每帧多次建连 | **已修复** | `runtime/task_hub.py:342-403` |
| `platform_store.py` 2,356 行巨型文件 | **已修复** | 现 24 行，拆为 5 个 store 模块 |
| `utils.py:237` 假 citation_style | **仍存在但已如实文档化** | docstring 标注 P2-10，行为未变 |
| 工程质量基线 | **显著提升**：pytest 941 → **2,875**；Vitest 213 → **497**；行覆盖 81%（后端）/82.65%（前端） | 本次实测 |
| 历史总评 A/A/B+/A/A/B（架构/代码/测试/安全/可靠/体验） | **本报告更严格**：安全 B、可靠 B、领域 C+ | 本次评审新增了领域语义与"误导性展示"维度 |

**判断**：历史 S 级问题修复率高（8/10 完全修复、1 部分、1 未修），说明团队对评审项的执行力强。但**当年的评估框架没有覆盖"用户界面是否如实呈现核验结果"与"技能脚本的数据破坏边界"**，这正是本次两条 critical 的所在——不是旧问题复发，而是评估盲区被补上。

---

## 7. 建议的修复路线

**第 1 周（P0 封堵）**
1. `verify_citations.py` 覆盖输入 → 一行修复 + 回归测试。
2. `CitationWorkbench` 解析与默认状态 → 与后端报告格式对齐。
3. bash/`run_python`/MCP 的敏感路径拦截 → 执行层统一判定。
4. `citation_verify.py` 标准短路与伪白名单 → 先返回 `uncertain`，白名单后补。
5. `claim_grounding_gate` 合成 key → 非阻断 warning。

**第 2–3 周（P1 正确性）**
6. `docx_diff` 特殊节点保真（公式/图片/超链接/批注）。
7. `analysis_capture` 结构化退出判定。
8. `chat_mentions` 精确匹配。
9. `events.jsonl` 容错 + fsync；`routes_export` 先文件后库。
10. 前端陈旧状态竞态与迁移删除条件。

**第 4 周（工程固化）**
11. 把 P0 场景写成契约测试（引用状态、标准判定、敏感路径、修订保真）。
12. 文档数值改为单一事实源生成；补 Docker 卷冒烟。
13. 测试治理：零断言检测、WS 读取超时、`pytest-timeout` 进开发依赖。

---

## 8. 评估局限与未完成项

1. **维度评审面板未运行**：9 个维度代理与批评者因上游 429 失败；本报告的维度分数由主代理基于切片摘要、186 条确认发现、工具链实测与历史对照综合给出，**不是独立评审面板的共识分**。
2. **8 个切片的发现未经对抗核实**（`frontend_src-4`、`frontend_tests-2`、`py_tests-2`、`py_tests-5`、`py_tests-7`、`skills_scripts-2`、`skills-contracts`、`docs`，共 70 条）。其中 2 条 critical 与 1 条 high 已由主代理亲自复核并列入 P0；其余按"未核实"处理，未进入结论统计。
3. **否证 14 条已排除**（见附录 B），包括 `gates_runner.py:465`、`sources.py:468`、`registry.py:39`、`platform_schema.py:17`、`test_routes_hardening.py` 超时测试等——它们看似严重，但调用方或实现语义保证了不成立。
4. **静态阅读的固有边界**：未做符号执行、未做并发压测、未在真实 WebView2 桌面壳与 Word 中打开产物验收；网络类缺陷（Crossref/DataCite 当前行为、DNS rebinding 可利用性）未在真实环境复现。
5. **未覆盖的运行面**：Docker 镜像实际启动、SSH 部署、Zotero 真实库同步、OA PDF 大批量下载均未执行。
6. **原始评估数据**：272 条结构化发现（含证据与修复建议）保存在本次工作流输出中；本报告只展开了 high/critical 与代表性 medium，未逐条罗列 87 条 low。

---

## 附录 A：30 个切片与发现统计

| 切片 | 阅读文件 | 确认 | 未核实 | 否证 |
|---|---:|---:|---:|---:|
| backend-1 | 8 | 9 | — | — |
| backend-2 | 7 | 9 | — | 1 |
| backend-3 | 8 | 9 | — | — |
| backend-4 | 8 | 13 | — | — |
| backend-5 | 9 | 11 | — | 1 |
| backend-6 | 11 | 10 | — | — |
| backend-7 | 14 | 7 | — | — |
| backend-8 | 15 | 8 | — | 2 |
| backend-9 | 24 | 9 | — | — |
| backend-10 | 37 | 8 | — | — |
| frontend_src-1 | 9 | 5 | — | 2 |
| frontend_src-2 | 12 | 11 | — | — |
| frontend_src-3 | 20 | 6 | 2 | 1 |
| frontend_src-4 | 40 | — | 9 | — |
| frontend_src-5 | 37 | 9 | — | — |
| frontend_tests-1 | 17 | 8 | — | — |
| frontend_tests-2 | 46 | — | 10 | — |
| py_tests-1 | 7 | 9 | — | 1 |
| py_tests-2 | 12 | — | 10 | — |
| py_tests-3 | 13 | 8 | — | 1 |
| py_tests-4 | 15 | 6 | — | 1 |
| py_tests-5 | 17 | — | 7 | — |
| py_tests-6 | 19 | 8 | — | 1 |
| py_tests-7 | 30 | — | 7 | — |
| py_tests-8 | 29 | 7 | — | 3 |
| skills_scripts-1 | 8 | 10 | — | — |
| skills_scripts-2 | 12 | — | 10 | — |
| repo_scripts-1 | 11 | 6 | — | — |
| skills-contracts | 18 | — | 9 | — |
| docs | 13 | — | 8 | — |
| **合计** | **526** | **186** | **72** | **14** |

确认发现严重度：**high 13 / medium 87 / low 86**；另有 2 条 critical 位于未核实切片（已由主代理复核）。

## 附录 B：被否证的 14 条（不纳入结论）

1. `context/sources.py` — `ingest_file(replace=True)` 按名删除忽略 `source_id`：仓库内调用方均传新 UUID。
2. `pipeline/gates_runner.py` — finalize 覆盖写入后跳过重生成：`copy2` 失败即抛异常，每次重跑。
3. `workflows/registry.py` — 角色预算 0 回落全局：`kernel/budget.py:54-60` 明确 `<=0` 表示不设限。
4. `runtime/platform_schema.py` — 迁移非事务：每步幂等、无数据回填。
5. `tests/test_routes_hardening.py` — 超时测试无效：`frozen_exec.py:205-234` 超时不抛异常而是杀子进程返回字符串，测试有效。
6. `frontend/src/components/tasks/TaskQualityAuditPanel.tsx` — gate key 不唯一：唯一生产者 `gates_runner.py:219-259` 保证唯一。
7. `frontend/src/views/SourcesView.tsx` — 未触发 `ra:sources-updated`：唯一订阅者依赖 `[mentionActive]` 会重新拉取。
8. `frontend/src/components/chat/SessionList.tsx` — 搜索后索引越界：onChange/Escape/清除均重置高亮。
9. `tests/test_chat_api.py` — 共享模块级会话存储：实际是 `_ScopedSessionDict` 按 `(normcase(resolved_cwd), sid)` 键控（`chat_state.py:88-110`）。
10. `tests/test_academic_search.py` — offset/Unicode 覆盖盲区：核实认为现有 schema 测试与实现一致。
11. `tests/test_eval.py` — golden 任务固定 fixture 数：核实认为不构成缺陷。
12. `tests/test_workspace_file_guard.py` — 缺 traversal 负例：核实认为现有覆盖足够。
13. `tests/test_research_store.py` — 假设创建响应未断言：核实认为不构成缺陷。
14. `tests/test_w3_skills_eval_crud.py` — golden 任务数硬编码 8：核实认为与 fixture 一致。

---

*报告生成：2026-12-13。所有 findings 均来自本次动态工作流的阅读/核实输出与本机工具实测；未使用任何外部文献或未经验证的引用。*
