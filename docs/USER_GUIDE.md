# Research Assistant 使用与配置说明书（v3.11.0）

> 适用于 **Research Assistant v3.11.0**（Windows 安装包 `ResearchAssistant_setup_3.11.0.exe` / 绿色版 `ResearchAssistant.exe` / 源码开发与 CLI 模式）。
> 本应用是一款以**工作区为边界**的 AI 科研与写作平台，以 **Word (`.docx`)** 为核心学术交付形态：支持对话探索、可复现数据分析、学术文献检索与核验、多阶段论文流水线、声明式多 Agent 工作流、Zotero/OA 与工程规范库及审稿返修（Rebuttal）矩阵。
>
> - **运行形态**：Windows 单窗口桌面应用（`pywebview` / Edge WebView2），无需单独安装 Python 即可运行内置科学计算沙箱。
> - **本地优先**：后端服务仅绑定 `127.0.0.1` 随机端口，所有会话、文献缓存与研究成果保存在本地工作区；大模型通过你的 API Key 调用云端或本地自建端点（如 Ollama / vLLM）。

---

## 目录

1. [产品定位与 v3.11.0 核心能力](#1-产品定位与-v3110-核心能力)
2. [安装、启动与工作区管理](#2-安装启动与工作区管理)
3. [完整配置指南（从零配通到进阶调优）](#3-完整配置指南从零配通到进阶调优)
4. [界面总览与 10 分钟首轮验收](#4-界面总览与-10-分钟首轮验收)
5. [对话工作台、Slash 命令与多角色/技能协作](#5-对话工作台slash-命令与多角色技能协作)
6. [任务工作台、论文流水线与声明式多 Agent 工作流](#6-任务工作台论文流水线与声明式多-agent-工作流)
7. [资料库、Zotero/OA、工程规范库与审稿返修](#7-资料库zoterooa工程规范库与审稿返修)
8. [浏览器自动化、执行隔离与记忆系统](#8-浏览器自动化执行隔离与记忆系统)
9. [运行目录、常见排障与安全隐私基线](#9-运行目录常见排障与安全隐私基线)
10. [术语速查](#10-术语速查)

---

## 1. 产品定位与 v3.11.0 核心能力

| 能力模块 | 核心功能 | 关键保障机制 |
|---|---|---|
| **对话工作台** | 流式多轮对话、附件分析（CSV/XLSX/PDF/DOCX/图片）、`@` 引用资料上下文、Word 批注读取、工具卡片实时追踪、运行中引导（Steer）、真·重新生成与编辑重发 | 断线 4000 帧环形缓冲补播、后台继续执行落盘、危险操作 120s 审批门 |
| **Word 论文与审修流水线** | 规划 → 实证分析（`analysis` 入任务 DAG，任务详情展示脚本快照/输入哈希/核心指标）→ 并发文献检索与数据/示意图生成 → Word `.docx` 组装（原生 OMML 公式 + CSL 参考文献）→ 审阅与修订定稿（Python `docgen` 库提供 `export_tracked_changes_docx` 原生 Track Changes 导出，Web 变更页提供 Diff 预览与版本恢复）；paper 模板支持直接挂接数据/文档附件 | `CitationGate`（死 DOI/撤稿/网络错误/unverified 硬失败；中文无 DOI 与标准条目按比例豁免并明确列出）、`ClaimGroundingGate` 引文主张核验、`DocGate` 完整性与数据-文本数值一致性门禁（≤3 轮有界自动修订） |
| **多 Agent 科研协作** | 6 个深度专职科研角色（规划、文献检索、数据分析、科研写作、审稿回复、审阅）+ 1 个仅用于投稿前体检节点归属、不承担 LLM 写作的 `precheck_auditor`；6 个声明式工作流（`paper`、`quick_zh_paper` 工程/职称论文一键快写（含工程师向导表单）、`research_sprint`、`data_analysis`、`rebuttal`、`pre_submission_check` 投稿前体检；动态工作流已归档至 `archive/dynamic-workflow-v3.10.2` 分支） | 科研认识论标注、保留文献分歧、持久化 Python 内核与图表视觉自检 |
| **渐进式技能生态** | 内置 13 个核心科研技能（含计算机/土木/环境工程专属技能，`<available_skills>` 自动发现按需加载），覆盖科研写作、同行评审、统计分析、基金申请（NSFC/省市）、工程学科专项与 LCA 碳核算 | 冻结态 `run_script()` 统一执行契约、技能脚本环境变量安全隔离、支持用户工作区自定义扩展 |
| **资料库、Zotero/OA、规范库与 Rebuttal** | 本地 PDF/DOCX/MD/BibTeX/RIS 导入、中文文献 `.ris`/`.bib` 批量导入（知网/万方/NoteExpress 导出，自动清洗去重）与资料库 `.bib`/`.ris` 一键导出、Zotero 只读同步、DOI/arXiv/PMID 一键抓取 OA PDF、工程规范条款查询（`lookup_standard_clause`）、持久化 Rebuttal 审稿返修矩阵（审稿意见文件导入 `.docx/.pdf/.txt/.md`、`Response_Letter.docx` 导出、原稿 vs 修订稿 Track Changes 修订版导出）；版本 Diff 与 Track Changes 审阅闭环 | 路径围栏（`safe_resolve` + `write_anchor`）、自定义模型单价核算、研究包安全导出（自动剔除 `.env`） |

---

## 2. 安装、启动与工作区管理

### 2.1 安装包方式（推荐）

1. 双击运行 `ResearchAssistant_setup_3.11.0.exe`，按向导选择安装路径并可勾选创建桌面快捷方式。
2. 安装完成后从开始菜单或桌面图标启动 **Research Assistant**。
3. **无需安装 Python**：解释器及 `numpy`、`pandas`、`scipy`、`matplotlib`、`python-docx` 等科学计算与文档依赖均已打包内置。
4. **WebView2 运行时**：Windows 11 通常已内置 Edge WebView2；若系统缺失，首次启动会弹出指引链接，安装后重新打开即可。

### 2.2 免安装绿色版与源码启动

| 启动方式 | 操作方法 | 注意事项 |
|---|---|---|
| **免安装绿色版** | 解压后进入 `dist\ResearchAssistant\`，双击 `ResearchAssistant.exe` | 必须保持同目录下的 `_internal\` 文件夹完整，**切勿单独移动 `.exe`** |
| **指定工作区启动** | 命令行执行 `ResearchAssistant.exe "D:\MyResearchProject"` | 适合将不同课题直接绑定到独立桌面快捷方式 |
| **源码 / Web 开发启动** | 安装依赖后执行 `research-assistant-desktop` 或 `uvicorn research_assistant.web.app:create_app --factory` | 开发态可直接使用系统/虚拟环境 Python 与 `pytest` |

### 2.3 工作区（Workspace）机制

- 首次启动会自动初始化默认工作区（通常位于 `文档\研究助手`）。
- 建议按课题划分独立工作区（如 `D:\Projects\Climate_LCA`、`D:\Projects\LLM_Eval`），所有会话历史、资料库、数据与报告均严格限定在当前工作区内。
- **切换工作区**：点击左侧边栏顶部的工作区胶囊，或在「设置 → 运行状态」中切换；桌面端会将最近工作区记忆保存在 `%APPDATA%\ResearchAssistant\desktop.json`。
- **双体系工作区隔离（`sci_en` vs `cn_eng`）**：同一平台支持两套按工作区隔离的学术体系配置，持久化于 `<工作区>\.ra\workspace_profile.json`（也可用 `RA_DEFAULT_PROFILE` 指定默认体系；未配置的工作区保持向后兼容默认模式）。可通过**侧栏体系徽标**、**空白新会话快捷选择器**或**工作区弹窗**（`PUT /api/workspace/profile`）随时切换：

| 体系标识 | 适用场景 | 工作流与技能边界 | 默认版式与引文策略 | `CitationGate` 豁免上限 |
|---|---|---|---|---|
| **国际学术系统（`sci_en`）** | 国际英文期刊/会议论文、跨国科研协作 | 隐藏 `quick_zh_paper` 与国内基金技能（`research-grants`）；`paper` 模板支持直接挂接数据附件 | 默认英文 IMRaD 与 IEEE / APA / Nature / Springer CSL；优先 8 个国际检索源 + Zotero / OA | 总豁免上限收紧至 **15%**（非 DOI 载体 **25%**） |
| **中文工程与学术系统（`cn_eng`）** | 中文核心期刊、工程/职称论文、国标规范与基金申报 | 置顶 `quick_zh_paper` 并保留全部 13 个内置技能 | 默认中文 A4 + GB/T 7714-2015；突出本地中文文献与工程规范库（`verified_local_source`）导入核验 | 总豁免上限 **75%**（非 DOI 载体 **25%**） |

> 两个体系下任务模板下拉框均可见 `pre_submission_check`（投稿前体检）；对话页空白新会话首屏与任务页主内容区顶部均提供三张快捷卡片，随 `sci_en` / `cn_eng` 体系切换（`sci_en`：生成科研初稿 / 投稿前体检 / 审稿返修；`cn_eng`：职称论文快写 / 工程稿件体检 / 数据分析与制图；未设画像默认 `sci_en` 组），点击仅打开对应任务模板表单并预填默认配置，不新增平行入口。

---

## 3. 完整配置指南（从零配通到进阶调优）

### 3.1 配置存储与优先级规则

Research Assistant 采用**「全局共享为主、工作区可选覆盖」**的双层配置架构：

1. **全局配置文件**：`%APPDATA%\ResearchAssistant\.env`
   - 在桌面端「设置」页修改并保存的所有项均写入此处，**跨工作区永久共享**，切换项目无需重复填 Key。
   - 保存后同步刷新当前运行中服务的环境变量，**即时生效、无需重启**。
2. **工作区可选覆盖**：`<工作区>\.env`
   - 仅当某个特殊项目需要覆盖非核心参数（如特定预算、检索邮箱或独立 MCP 配置）时使用。
   - **重要保护机制**：核心模型四键（`LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`、`LLM_PROVIDER`）以**全局 `.env` 为终局裁决**，防止工作区残留旧 Key 覆盖你在设置页刚更新的配置。
3. **密钥安全与清除规则**：
   - 设置页读取接口对所有 `*_API_KEY` 与 Token 一律掩码脱敏展示；密码框留空保存表示「沿用现有密钥」。
   - 若要删除已保存的可选密钥，点击输入框右上角的 **「清除」** 并点击底部保存。

---

### 3.2 桌面端 3 分钟首次配置（设置页四标签页详解）

首次启动后，点击左下角 **「设置」**（`/settings`），界面分为四个标签页：

| 标签页 | 负责内容 | 首次必配项 |
|---|---|---|
| **模型与分级** | 主力对话/写作模型、快/写模型分级、上下文窗口、学术检索 Key、图像生成模型 | 选预设 → 填 `LLM_API_KEY` → 点「测试连接」→ 点底部「保存」 |
| **预算与安全** | 单次成本/Token/轮次/时长上限、自定义模型单价（`RA_CUSTOM_MODEL_PRICES`）、请求间隔、首字节超时、危险操作审批与权限模式 | 保持默认即可；建议长任务设置 `RA_MAX_COST_USD` 防止超支 |
| **项目指令** | 为当前工作区注入长期生效的背景设定、学科规范、目标期刊格式或语言偏好 | 按需填写（相当于工作区级系统补充提示词） |
| **运行状态** | 查看当前工作区路径、生效模型、依赖与服务运行健康状态 | 排障核对时使用 |

**标准操作四步走：**
1. 打开「设置 → 模型与分级」，在 **「服务商预设」** 下拉框选择你的厂商（如 DeepSeek、通义千问百炼、OpenAI、Anthropic 或自定义）。
2. 填入 **API Key**（以及自定义端点时的 Base URL 和 Model ID）。
3. 点击 **「测试连接」**：后端会用表单当前值发起一次最小化探测请求（**不会提前落盘**），确认返回连通成功。
4. 强烈建议顺手在「学术文献检索」区域填入 **OpenAlex 联系邮箱**（免费、无需注册），然后点击页面底部 **「保存设置」**。

---

### 3.3 主流模型服务商配置对照表

| 服务商预设 | `LLM_PROVIDER` | `LLM_BASE_URL` | 推荐 `LLM_MODEL` | 说明 |
|---|---|---|---|---|
| **DeepSeek 深度求索** | `openai` | `https://api.deepseek.com` | `deepseek-chat` / `deepseek-reasoner` | 性价比高，中文科研表达流畅；可搭配 `deepseek-chat` 作快模型 |
| **通义千问（阿里云百炼）** | `openai` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` / `qwen-max` | 国内直连稳定，长上下文支持好 |
| **OpenAI 官方** | `openai` | `https://api.openai.com/v1` | `gpt-4o` / `o3-mini` | 工具调用与结构化 JSON 稳定 |
| **Anthropic 官方** | `anthropic` | 留空（默认官方端点） | `claude-sonnet-4-5` 等 | Key 以 `sk-ant-*` 开头时自动识别为 `anthropic` |
| **本地 Ollama / vLLM / 自建网关** | `openai` | `http://127.0.0.1:11434/v1`（Ollama 示例） | 本地拉取的模型名（如 `qwen2.5:32b`） | 仅需内网/本地访问，`LLM_API_KEY` 可填任意非空占位符如 `ollama` |

> **安全提示**：`/settings/test` 会自动拦截云元数据地址（如 `169.254.169.254`）及内嵌 `@` 凭据的 URL，同时完整保留对 `127.0.0.1` / `localhost` / 局域网私有部署推理服务的支持。

---

### 3.4 模型分级搭配与上下文窗口（省钱提速建议）

在多 Agent 工作流和论文流水线中，不同节点对推理深度要求不同，建议在「模型与分级」中按角色分层配置：

| 变量名 | 适用场景 | 推荐配置策略 |
|---|---|---|
| `LLM_MODEL` | 默认主力对话与通用节点 | 使用综合能力均衡的旗舰或主力模型（如 `deepseek-chat`、`gpt-4o`、`claude-sonnet-4-5`） |
| `RA_FAST_MODEL` | 规划拆解、文献检索摘要、质量审阅、工作流子任务 | 填速度更快、单价更低的模型（如 `deepseek-chat`、`qwen-plus`、`gpt-4o-mini`）；留空则回退 `LLM_MODEL` |
| `RA_WRITING_MODEL` | 论文正文撰写、审稿回复信（Rebuttal）、高难度综合 | 填长文逻辑与文风最好的强模型；留空则回退 `LLM_MODEL` |
| `RA_CONTEXT_WINDOW` | 触发自动上下文压缩（Compaction）的阈值 | 正整数且 `>= 1000`（如 `128000`），避免长对话爆窗 |

---

### 3.5 学术文献检索与联网研究配置

内置 `academic_search` 工具会并发检索 **Crossref + OpenAlex**，并配合 `verify_citations` 做 DOI 与元数据真实性核验，**零配置即可直接开箱使用**。若希望获得更高速率与更全摘要，建议按需补充以下配置：

> **中文文献能力边界**：内置 `academic_search` 仅覆盖 Crossref / OpenAlex / Elsevier / Springer / Semantic Scholar / arXiv / PubMed / DBLP 等国际源，**不提供 CNKI/万方等中文在线检索源或在线 API**（公开渠道未见可自助申请的官方第三方题录检索 API；不建议也不实现网页抓取/模拟登录/复用机构 Cookie，详见 `docs/spikes/cnki-online-channel-feasibility.md`）。中文文献请从本地资料库批量导入：将知网/万方/NoteExpress 导出的 `.ris`/`.bib` 文件拖入「资料」页（自动清洗中文字段、批内/库内去重并写入 `project_library.bib` 与本地资料库），由本地资料库完成核验（`verified_local_source`），国际源仅作补充；也可导入中文 PDF / DOCX / TXT。

| 变量名 | 费用与门槛 | 作用说明 | 获取途径 |
|---|---|---|---|
| `OPENALEX_EMAIL` | **完全免费、无需注册** | 填入你的常用邮箱即可进入 Crossref / OpenAlex / Unpaywall **Polite Pool 快速通道**，大幅降低限流概率 | 填任意合法邮箱即可 |
| `SEMANTIC_SCHOLAR_API_KEY` | 免费申请 | 解锁 Semantic Scholar 学术检索与 TLDR 摘要，避免匿名并发触发 `429` | Semantic Scholar 官网申请 |
| `ELSEVIER_API_KEY` | 免费注册 | 接入 ScienceDirect / Scopus 文献检索与摘要拉取 | `dev.elsevier.com` |
| `ELSEVIER_INSTTOKEN` | 机构授权（可选） | 校外网络访问 Elsevier 全文摘要时的机构令牌 | 所在高校/机构图书馆或 Elsevier 申请 |
| `SPRINGER_API_KEY` | 免费注册 | 接入 Springer Nature Meta API v2 文献元数据 | `dev.springernature.com` |
| `PARALLEL_API_KEY` | 商业 API（可选） | 供 `parallel-web` 深度联网检索技能使用（可配 `PARALLEL_MODEL`，默认 `core`） | `parallel.ai` |
| `TAVILY_API_KEY` | 商业 API（可选） | 面向市场研究、新闻与网页事实检索 | `tavily.com` |

---

### 3.6 图像生成与科学示意图配置（与写作模型完全解耦）

- **数据图表（默认零额外配置）**：柱状图、折线图、散点图、热力图、ROC、森林图等**全部由内置 `run_python` + `matplotlib` / `seaborn` 本地生成**，无需配置图像 Key。
- **AI 科学示意图 / 图文摘要 / 配图（可选）**：仅在使用 `scientific-schematics` 技能时生效，且与写作模型完全解耦（即使同一服务商也需单独填写）：

| 变量名 | 说明 | 默认值 / 识别规则 |
|---|---|---|
| `IMAGE_API_KEY` | 图像生成独立密钥 | `nvapi-` 开头自动路由至 NVIDIA NIM；其余走 OpenAI 兼容端点 |
| `IMAGE_BASE_URL` | 图像接口 Base URL（NVIDIA NIM 时忽略） | 默认 `https://api.openai.com/v1`；自建兼容网关填对应 `/v1` 地址 |
| `IMAGE_MODEL` | 图像生成模型 ID | 默认 `gpt-image-1`（`gpt-image*` 走 `/images/generations`，其余走 `/chat/completions`） |
| `IMAGE_REVIEW_MODEL` | 示意图迭代质检模型（可选） | 默认 `gpt-4o-mini` |
| `IMAGE_REQUEST_INTERVAL` | 图像接口最小调用间隔（秒） | 默认 `4` |

---

### 3.7 预算护栏、请求节奏与安全审批配置

以下参数均可在 **「设置 → 预算与安全」** 中可视化配置（所有数值均在后端先整体校验后落盘）：

| 配置项 | 环境变量 | 合法范围 / 取值 | 默认值与说明 |
|---|---|---|---|
| 单次运行成本上限 | `RA_MAX_COST_USD` | `> 0`（美元） | 留空不限；达到上限后 `BudgetGuard` 优雅停止并保留已完成产物 |
| Token 总量上限 | `RA_MAX_TOKENS` | `>= 1` 整数 | 留空不限；适合控制长程流水线开销 |
| 最大交互轮次 | `RA_MAX_TURNS` | `>= 1` 整数 | 留空用内置默认值 |
| 最大墙钟时长 | `RA_MAX_WALL_SECONDS` | `> 0`（秒） | 留空不限；防止异常任务长时间挂起 |
| 模型请求最小间隔 | `LLM_REQUEST_INTERVAL` | `>= 0`（秒） | 默认 `0.1`，遇到限流频繁的网关可调大至 `3`–`5` |
| 流式首字节超时 | `RA_LLM_FIRST_BYTE_TIMEOUT` | `>= 5`（秒） | 超过阈值无响应触发快速失败与重试 |
| 单次调用墙钟上限 | `RA_LLM_ATTEMPT_WALL_TIMEOUT` | 正数（秒） | 单次请求最长等待时间 |
| 自动重试与心跳超时 | `RA_MAX_RETRIES` / `RA_RETRY_BASE_DELAY` / `RA_HEARTBEAT_TIMEOUT` | 正数 | 默认 `3` 次重试、基数 `5` 秒、心跳 `300` 秒 |
| 自定义模型单价 | `RA_CUSTOM_MODEL_PRICES` | JSON 映射 `{"model": {"input": x, "output": y}}`（美元/百万 Token） | 可选；用于为自建网关或自定义模型配置准确计费单价 |
| 工具权限模式 | `RA_PERMISSION_MODE` | `deny_dangerous` / `off` | 默认 `deny_dangerous`（危险操作需确认或拦截） |
| 命令行交互审批 | `RA_APPROVAL_MODE` | `off` / `interactive` | Web 桌面端默认通过页面审批卡交互；CLI 可设为 `interactive` |

---

### 3.8 进阶扩展配置（MCP、手动 `.env`、Browser、Docker）

#### A. 接入外部 MCP 工具（`RA_MCP_SERVERS`）

Research Assistant 支持标准 **MCP（Model Context Protocol, `2024-11-05` / `2025-03-26`）stdio 子进程**接入。在 `.env` 中配置 `RA_MCP_SERVERS` 为 JSON 数组后，所有远端工具会自动以 `mcp_<服务器名>_<工具名>` 注册进 Agent 工具箱：

```env
RA_MCP_SERVERS=[{"name":"sqlite","command":"uvx","args":["mcp-server-sqlite","--db-path","./data/lab.db"]},{"name":"github","command":"npx","args":["-y","@modelcontextprotocol/server-github"],"env":{"GITHUB_PERSONAL_ACCESS_TOKEN":"ghp_your_token_here"}}]
```

> 说明：仅支持 stdio 传输（暂不支持 SSE/HTTP）；子进程默认使用净化环境（不会继承主程序 `LLM_API_KEY`，MCP 所需密钥须写入自身 `"env"` 字段）；单个 MCP 服务器启动失败会记录警告并跳过，不会阻断主程序启动。设置页可视化 MCP 配置界面将在后续版本接入。

#### B. 完整 `.env` 配置模板（适合 CLI / 批量部署 / 手动微调）

可将以下模板保存为 `%APPDATA%\ResearchAssistant\.env`（或项目根 `.env`）：

```env
# === 1. 主力模型（必填）===
LLM_API_KEY=sk-your-key-here
LLM_PROVIDER=openai
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-chat

# === 2. 模型分级与窗口（可选）===
RA_FAST_MODEL=deepseek-chat
RA_WRITING_MODEL=deepseek-reasoner
RA_CONTEXT_WINDOW=128000

# === 3. 学术文献检索（强烈建议填邮箱）===
OPENALEX_EMAIL=you@example.com
# SEMANTIC_SCHOLAR_API_KEY=
# ELSEVIER_API_KEY=
# SPRINGER_API_KEY=
# PARALLEL_API_KEY=
# TAVILY_API_KEY=

# === 4. 图像生成与示意图（可选，与写作模型解耦）===
# IMAGE_API_KEY=
# IMAGE_BASE_URL=https://api.openai.com/v1
# IMAGE_MODEL=gpt-image-1
# IMAGE_REVIEW_MODEL=gpt-4o-mini

# === 5. 预算、定价与安全（可选）===
RA_MAX_COST_USD=10
LLM_REQUEST_INTERVAL=0.1
RA_PERMISSION_MODE=deny_dangerous
# RA_CUSTOM_MODEL_PRICES={"my-model":{"input":1.0,"output":3.0}}
# RA_EXTRA_ORIGINS=192.168.1.50
```

#### C. 浏览器自动化、Docker 隔离与 Web 来源白名单

- **浏览器自动化（Playwright）**：桌面版默认按需调用内置浏览器工具；首次使用若提示缺少 Chromium 驱动，可在联网环境安装浏览器内核或在命令行执行 Playwright 浏览器安装。
- **Docker 沙箱隔离（可选，默认关闭）**：仅源码/运维环境需要强容器隔离时启用（详见 `docs/DOCKER-DEPLOY.md`）。打包桌面版默认通过内置进程沙箱 `run_python` / `run_script` 安全执行。
- **远程局域网访问白名单（`RA_EXTRA_ORIGINS`）**：默认仅允许本机回环地址（`127.0.0.1`、`localhost`、`::1`）；如在 Docker 或内网映射 Web UI，可设置逗号分隔的允许 Origin 主机/IP，例如 `RA_EXTRA_ORIGINS=192.168.1.50,research.example.com`。

---

## 4. 界面总览与 10 分钟首轮验收

### 4.1 三工作面信息架构

v3.11.0 采用简洁的三工作面侧栏导航与底部工具簇：

| 导航区 | 页面 / 入口 | 核心功能 |
|---|---|---|
| **主工作面 1** | **对话**（`/`） | 日常研究对话、附件上传、工具实时卡片、`/plan` / `/role` / `/skill` 命令、右侧产物预览 Dock |
| **主工作面 2** | **任务**（`/runs`） | 包含「运行工作台」（管理论文/综述/调研/返修多阶段任务、DAG 进度、图表与 Word 实时预览）与二级页签「分析运行」（记录 Python 脚本快照、环境、参数与指标对比，常规写作无需操作） |
| **主工作面 3** | **资料**（`/library`） | 统一项目与资料库：项目总览（`/library`）、参考资料与 Zotero/OA/规范库（`/sources`）、审稿返修 Rebuttal 矩阵（`/rebuttal`） |
| **底部工具簇** | **全局搜索 / 通知 / 主题 / 设置** | `Ctrl+K` 全局命令面板与搜索、系统通知浮层、浅/深色主题切换、四标签页设置中心（`/settings`） |

> **入口收敛说明**：写作/执行入口只保留「对话」与「任务」两个心智模型——在「对话」中点击输入框下方 **「转为任务」** 生成任务草稿（弹窗模板下拉与任务入口共用当前体系可见的标准工作流，含 `pre_submission_check`，并保留「快速直出」`single`；选中「投稿前体检」会提示并禁用通用「转为任务」，可跳转任务页专用体检表单）；在「任务」页通过 **「任务模板」下拉框** 选择 6 个标准工作流（`paper` 论文流水线、`quick_zh_paper` 工程/职称论文一键快写、`research_sprint` 深度调研、`data_analysis` 数据分析、`rebuttal` 审稿返修、`pre_submission_check` 投稿前体检）或 **「单代理快跑」**（选择 `pre_submission_check` 时弹窗改为专用体检表单，见 6.2）。对话页空白新会话首屏与任务页主内容区顶部提供三张快捷卡片，随 `sci_en` / `cn_eng` 体系切换（`sci_en`：生成科研初稿 / 投稿前体检 / 审稿返修；`cn_eng`：职称论文快写 / 工程稿件体检 / 数据分析与制图；未设画像默认 `sci_en` 组），点击仅打开对应任务模板表单并预填默认配置，不新增平行入口（「投稿前体检」卡片打开任务页专用体检表单）。旧深链 `/tasks/board`、`/tasks/history`、`/scheduler`、`/papers`、`/changes`、`/threads/*`、`/notifications` 已不再重定向，请改用 `/runs`、`/library`、`/artifacts` 等当前路由。

### 4.2 10 分钟首轮验收清单

1. **测通模型**：在「设置 → 模型与分级」填入 Key，点 **「测试连接」** 提示成功并保存。
2. **首轮数据实操**：切回「对话」，拖入任意 CSV/Excel 文件，发送：*“请先读取这个数据文件的基本统计分布，再用 Python 画一张带误差线或分布对比的 PNG 图表并给出结论。”*
3. **验证产出预览**：观察右侧产出 Dock 自动弹出生成的 PNG 图表与分析脚本，点击即可预览或定位本地文件。
4. **体验执行规划**：发送 `/plan 基于上述数据趋势撰写一份 800 字实验结果与讨论`，确认助手先输出可执行的执行规划步骤供你审批（只做执行规划，不做研究价值或创新性评价），再点击批准执行。

---

## 5. 对话工作台、Slash 命令与多角色/技能协作

### 5.1 对话核心交互能力

- **附件支持**：点击回形针图标、拖拽或直接粘贴文件/截图（单条消息最多 8 个附件、总量 ≤ 50 MB），图片支持直接多模态视觉理解，数据/文档自动写入会话目录供工具读取。
- **运行中引导（Steer）与立即停止**：模型执行长工具链期间，直接在输入框发送补充指令即可作为引导注入当前回合；点击 **红色「停止（■）」按钮** 或按 `Ctrl + .` 立即安全中断。
- **真·重新生成与编辑重发**：点击「重新生成」或「编辑重发」会在服务端真实回滚该节点之后的旧消息再重跑，不留脏历史。
- **断线重连与后台保活**：回合运行期间即使切换页面或刷新窗口，服务端仍会继续执行并持久化到 `history.json`；重连后通过 4000 帧环形缓冲自动补播遗漏内容。

### 5.2 Slash 命令速查表

| 命令 | 用法示例 | 作用说明 |
|---|---|---|
| `/plan` | `/plan 调研近三年图神经网络分子性质预测进展` | 执行规划（计划模式）：先把需求拆成可执行步骤，等你确认后再执行；不做研究价值或创新性评价 |
| `/role` | `/role reviewer` | 为下一回合注入指定科研角色的专业协议（内置 6 个深度科研角色 + 确定性体检角色 `precheck_auditor`） |
| `/skill` | `/skill scientific-writing` | 显式预加载 `.claude/skills/<name>/SKILL.md` 专业技能规范到下一回合 |
| `/budget` | `/budget cost=5 turns=15` | 实时覆盖当前会话的预算上限（支持 `cost`、`tokens`、`turns`、`wall_seconds`） |
| `/model` | `/model deepseek-reasoner` | 临时切换当前会话下一回合使用的推理/写作模型 |
| `/rerun` | `/rerun figures 请把图 2 改为分组箱线图并放大字体` | 重跑论文流水线的指定阶段并附带修改意见 |
| `/help` | `/help` | 在对话区显示所有可用 Slash 命令与语法 |

### 5.3 内置 6 个深度科研角色 + 1 个确定性体检角色（`/role` 与工作流可用）

| 角色 ID | 角色名称 | 核心专长与内置协议约束 |
|---|---|---|
| `planner` | 研究规划 Agent | 拆解可证伪假设、变量与评价指标、风险登记表与阶段可验收标准 |
| `literature_researcher` | 证据检索 Agent | 制定系统检索词、5–12 次检索后及时收敛、分级评估证据质量、**保留文献分歧而非抹平**、强制 `verify_citations` |
| `data_analyst` | 数据分析 Agent | 先探查 Schema/缺失值/异常值，强制报告样本量 `n`、效应量与不确定性（CI/SD/SE），图表前执行脚本口径与 `Text.get_window_extent()` 防重叠校验 |
| `scientific_writer` | 科研写作 Agent | 遵循 IMRaD 与目标期刊风格、定量结论逐一溯源、未提供作者时保持 `authors=None`（绝不写占位姓名）、`PaperBuilder` + `DocGate` 自检 |
| `rebuttal_writer` | 审稿回复写作 Agent | 构建「审稿人编号 / Major vs Minor / 原文引用 / 核心关切 / 修改方案 / 精确修改位置」逐条回应矩阵 |
| `reviewer` | 质量审阅 Agent | 采用对抗式同行评审视角，从创新性、统计与方法有效性、论据匹配度、引用完整性与图表数值一致性五维给出 Major/Minor 修订意见 |
| `precheck_auditor` | 投稿前体检执行器 | 仅用于 `pre_submission_check` 工作流节点归属（`tool_allowlist=()`、`max_turns=1`），**不承担 LLM 写作或改写**；实际执行由专用确定性执行器走本地质量门禁编排 |

### 5.4 13 项内置技能与自定义 Skill 接入（`<available_skills>`）

助手会在系统提示中自动携带精简的 `<available_skills>` 技能索引，当识别到匹配任务时按需读取对应 `SKILL.md` 执行，避免无关规则挤占上下文。内置 13 项技能包括：
- **科研写作、文献与评审**：`scientific-writing`（以 Word `.docx` 与 `PaperBuilder` 为核心）、`peer-review`（含逐条返修）、`literature-review`、`citation-management`、`parallel-web`
- **统计分析与图表绘制**：`statistical-analysis`、`figure-generation`（matplotlib 出版级数据图）、`scientific-schematics`
- **基金申请与工程学科专项**：`research-grants`（中国科研基金申请）、`lca-carbon`（ISO 14040/14044 生命周期与碳核算），以及三大深度工程学科技能（均内置确定性 `run_script()` 分析脚本、硬性红线、顶刊/顶会拒稿反例与论文表格模板）：
  - `computer-science-ai`：内置 `scripts/ml_benchmark_stats.py`（多种子 Bootstrap/Holm-Bonferroni、McNemar 精确检验、P50/P95/P99 尾延迟、无偏 `Pass@k`）与 `assets/cs_experiment_and_ablation_templates.md`；
  - `civil-structural-engineering`：内置 `scripts/structural_curve_analyzer.py`（单调/滞回骨架曲线、R. Park 与等能量法屈服点、延性系数、$\zeta_{eq}$ 与 FEM 标定误差审计）与 `assets/civil_test_and_fem_templates.md`；
  - `environmental-engineering`：内置 `scripts/env_kinetics_isotherm.py`（非线性 PFO/PSO/Elovich/Langmuir/Sips 回归与 AICc 优选、无量纲 $K^\circ$ 热力学换算、IUPAC $\text{EE/O}$ 能效核算）与 `assets/env_qaqc_and_kinetics_templates.md`。

**接入自定义 Skill**：在 `<当前工作区>/.claude/skills/<你的技能名>/SKILL.md` 创建技能文件（含 YAML `name` 与 `description`，可附 `references/`、`assets/`、`scripts/`）。系统启动同步（`sync_tree`）不会覆盖或删除用户自定义技能；新会话会自动注入 `<available_skills>`，也可通过 `/skill <技能名>` 显式加载。若技能附带 Python 脚本，在 `SKILL.md` 中必须通过 `run_python` 内的 `run_script(f"{WS}/.claude/skills/<技能名>/scripts/<脚本>.py", [...])` 调用（打包版禁裸 `python *.py`）。

---

## 6. 任务工作台、论文流水线与多 Agent 工作流

### 6.1 任务模式与实时 DAG 监控

切换到左侧 **「任务」**（`/runs`），输入研究目标，在 **「任务模板」下拉框** 中选择模板（**6 个标准工作流**：`paper` 论文流水线、`quick_zh_paper` 工程/职称论文一键快写、`research_sprint` 深度调研、`data_analysis` 数据分析、`rebuttal` 审稿返修、`pre_submission_check` 投稿前体检；或 `single` 单代理快跑；`sci_en` 体系下会隐藏 `quick_zh_paper` 并支持在 `paper` 模板直接挂接数据附件，`cn_eng` 体系下会置顶 `quick_zh_paper`；`pre_submission_check` 在两个体系下均可见；选择 `pre_submission_check` 时弹窗改为专用体检表单，提交 `POST /api/precheck/run`，见 6.2）即可启动后台持久化任务（关闭或切换页面不中断）：
- **Word 论文科研流水线**：规划 → 实证分析（`analysis` 阶段，已作为独立步骤进入任务 DAG）→ 并发分节检索与数据/示意图生成（支持多模态视觉自检）→ `PaperBuilder` 组装 Word `.docx`（原生 OMML 公式 + CSL 参考文献）→ `CitationGate` + `ClaimGroundingGate` + `DocGate`（含数据-文本数值一致性检查）质检 → 有界自动修订（≤ 3 轮）→ 同行审阅 `PEER_REVIEW.md` → 输出 `final/manuscript.docx`（Python `docgen` 库及流水线提供 `export_tracked_changes_docx` 原生 Track Changes 修订导出能力）。`paper` 模板弹窗可挂接 `.csv/.tsv/.xlsx/.xls/.parquet/.docx/.pdf/.md/.txt/.bib` 附件，附件经 `data_files` 复制到任务目录 `data/`、`drafts/`、`sources/` 后由 `analysis` 阶段发现；任务详情页展示分析快照面板（输入数据 SHA-256、核心统计指标、可展开的 Python 脚本快照与阶段耗时/tokens，旧运行缺少快照时静默隐藏）。
- **声明式多 Agent 工作流**：由 `WorkflowRegistry` + `AgentSupervisor` 调度多角色节点执行（含 `quick_zh_paper` 工程/职称论文一键快写、`research_sprint` 问题界定→证据梳理→行动方案、`data_analysis` 可复现数据分析、`rebuttal` 审稿意见返修、`pre_submission_check` 投稿前体检），节点状态与检查点持久化于 `.ra/workflow/`。（注：早期实验性动态 Python 工作流已归档至 `archive/dynamic-workflow-v3.10.2` 分支，主线统一使用声明式工作流。）
- **引文门禁口径（CitationGate）**：`verification_rate` 为**原始** `verified / total`；`exemption_adjusted_rate` 为豁免调整后通过率（门禁阈值 `min_pass_rate` 仅比较该值）。中文无 DOI 与标准条目的总豁免比例在 `sci_en` 体系下收紧至 **15%**，在 `cn_eng` 与兼容默认模式下为 **75%**（均可通过 `max_exemption_ratio` 显式覆写），非 DOI 载体上限 **25%**（`max_non_doi_carrier_ratio`）；超过上限即失败。死 DOI、撤稿、网络错误与 `unverified` 一律硬失败；中文无 DOI 与标准条目按比例豁免，并在 `CITATION_VERIFICATION.md` 报告与前端引文工作台明确列出豁免条目清单（Bib Key / Year / Authors / Source / Title）。**豁免不等于通过或已独立核验**。
- **科研认识论红线（`<research_rigor>`）**：系统强制区分 `[已验证实证]`、`[文献转述]`、`[模型推断]`、`[待验证假设]` 四类信息来源，禁止无依据外推或编造数据/DOI。

### 6.2 投稿前体检（`pre_submission_check`）

- **定位**：对**已有的外部 Word 稿件**做确定性投稿前体检，不承担 LLM 写作或改写；工作流声明 5 个确定性节点：`parse_manuscript` → `verify_citations` / `check_document` / `weak_claim_hints` → `report`，角色 `precheck_auditor` 仅用于节点归属。
- **输入**：必选外部 `.docx` 稿件（工作区内 `docx_path` 或上传 `file`/`docx`/`manuscript`）；可选 `.bib` 文献库与 `.json`/`.csv`/`.tsv` 数据文件、期望章节列表、引文门禁阈值等。专用体检表单支持上传文件或填写工作区路径、勾选导出问题清单版 `.docx` 并设置高级门禁阈值；上传模式下可选 `.bib`/数据文件需走上传（仅填写路径会在本地报错提示改用上传）。
- **输出**：结构化体检报告（`precheck_report.json` + 中文 Markdown 摘要）与可选的**问题清单版 `.docx`**（复制原稿后追加附录，不修改原稿；命中占位符的段落尝试写入 Word 批注）；**双版本 Track Changes 仅在后续提供修订版 `.docx` 时可用**（预留 `export_revision_diff_docx`，不支持单文件自动修订）。
- **能力边界（如实口径）**：
  - 引文核验复用 `CitationGate` 口径（原始核验率 / 豁免调整后通过率）；豁免条目一律标注「未独立核验」，报告明示「豁免不等于通过或已核验」——即使门禁 `passed=True` 且存在豁免，整体状态也降为 `needs_review`（需人工复核），**不写成通过**；
  - 主张-证据检查（`ClaimGroundingGate`）仅作**启发式弱提示**，不承诺语义级核验，`supported` 不计为已核验；
  - 正文-表格同单位数值与 CSV/TSV 比对仅输出弱提示，JSON 指标不一致列为风险项。
- **当前入口**：在任务页「任务模板」下拉框选择「投稿前体检」即渲染专用体检表单（上传或填写工作区路径 `.docx`、可选 `.bib` 与 `.json`/`.csv`/`.tsv` 数据、期望章节、导出问题清单版 `.docx` 与高级门禁阈值），提交调用专用确定性执行器接口 `POST /api/precheck/run`（回读 `GET /api/precheck/runs/{run_id}`，下载问题清单版 `GET /api/precheck/runs/{run_id}/annotated.docx`），弹窗不显示通用「开始执行」按钮，不走通用任务 dispatcher；对话页「投稿前体检」快捷卡片跳转 `/runs?compose=pre_submission_check` 打开同一表单，对话转任务弹窗中选中该模板会提示并禁用通用「转为任务」、提供「打开投稿前体检表单」跳转。`paper` 任务详情页会读取 `GET /api/precheck/factory-card/{paper_name}` 展示同口径「论文出厂体检卡」。普通任务提交链路的通用多 Agent 调度**不适用于**该无 LLM 写作角色工作流。

### 6.3 `quick_zh_paper` 工程师向导表单

在 `quick_zh_paper` 模板下，新建任务弹窗提供结构化工程师向导（保留原有「研究主题 / 执行目标」自由输入与附件区，不破坏自由输入启动方式）：
- 表单字段：工程名称、项目概况、核心工艺/技术要点；监测/检测数据拖拽区（仅接受 `.xlsx/.csv/.tsv`，走现有上传与 `data_files` 透传链路）；现行国标/行标规范（自动从资料库按 GB/GB/T/JGJ/JTG/CJJ/CECS/DB 等规范名过滤为复选框，资料库请求失败或无可选条目时降级为手动填写，始终可「添加规范」）；目标字数（默认 5000）；版式（默认「中文 A4 + GB/T 7714-2015」，可选作者-年份制）。
- 点击「生成结构化任务描述」会把工程信息、数据文件、参考规范、字数与版式写入任务主题，随后照常点击「开始执行」。

---

## 7. 资料库、Zotero/OA、工程规范库与审稿返修

在 **「资料」**（`/library`）工作面中提供「项目总览」「参考资料」「审稿返修」三个核心页签，完成文献、规范与返修管理：
- **资料导入、Zotero/OA 与工程规范库（原生内置，无需配置 MCP）**：
  - **中文文献批量导入（知网 / 万方 / NoteExpress）**：在「资料」页「中文文献批量导入」引导区，将知网/万方/NoteExpress 导出的 `.ris`/`.bib` 文件拖入或选择上传（支持 GB18030 / UTF-8 BOM 等编码）；系统自动清洗中文字段与作者、统一卷期页码、校验 DOI/URL、批内与库内去重、同步写入 `references/project_library.bib` 与本地资料库，并返回成功/重复/失败条数与失败原因、字段清洗提示。**边界**：不提供 CNKI/万方在线检索 API 或网页抓取/模拟登录（评估结论见 `docs/spikes/cnki-online-channel-feasibility.md`），仅支持本地导出文件导入；无 DOI 的中文条目可由本地资料库核验为 `verified_local_source`。
  - **资料库一键导出**：在「资料」页「已导入资料」区点击 **「导出 .bib」** 或 **「导出 .ris」**（带鉴权下载 `project_library.bib` / `project_library.ris`，失败时给出错误提示）。
  - **本地 Zotero 同步**：在 **「资料」**（`/library`）页展开 **「Zotero 同步」**，数据目录留空可自动探测 `zotero.sqlite`（也可手动填路径），点 **「列出 Collections」** 选分组后点 **「同步导入 Zotero」**（支持 WAL 快照只读同步，Zotero 开着也能读取最新条目）。
  - **OA 全文一键入库**：在 **「资料」** 页展开 **「OA 全文一键入库」**，输入 DOI / arXiv ID / 开放获取 PDF 或网页 URL，点 **「一键入库 OA 全文」** 即可流式抓取解析入库。
  - **工程规范条款库**：在 **「资料」** 页顶部将「文献类型」下拉框选为 **「工程规范标准」**（`source_type="standard"`）后上传规范 PDF/DOCX/MD；写作或对话时 Agent 会自动调用内置工具 `lookup_standard_clause` 按条文号（如 `4.2.3`、`第5.1.2条`）检索原文与页码，用户也可用 `@` 直接引用；已入库规范与中文/非论文无 DOI 文献在引文核验中可认证为 `verified_local_source`。
- **审稿返修（Rebuttal 返修矩阵）**：在「资料 → 审稿返修」（`/rebuttal`）中持久化管理审稿人编号、严重程度、原文意见、修改摘要与回复草稿，并支持一键触发 `rebuttal` 返修工作流；现已形成闭环：
  - **审稿意见文件导入**：上传 `.docx` / `.pdf` / `.txt` / `.md`（上限 20MB，`docx` 带 ZIP 炸弹校验），自动识别 `Reviewer 1` / `R1` / `审稿人1` / `Editor`（映射为 `AE`）等标识、Major/Minor 标题或行内标记与编号条目，批量写入矩阵；无法识别的片段与前言以 warnings 显式展示，不静默丢弃；
  - **`Response_Letter.docx` 导出**：一键导出原生 Word 回复信（含逐条审稿意见-修改位置对照表、按审稿人分组的详细回复；原 Markdown 回复信导出保留）；
  - **Word 修订版导出**：同时选择原稿 `.docx` 与修订稿 `.docx`，导出带原生 `w:ins` / `w:del` 与 `w:trackRevisions` 的 `{原稿stem}_修订版.docx`（必须两份文件同时提供，不支持单文件自动修订）。
- **可复现分析运行与版本恢复**：「分析运行」（任务页二级页签）自动记录 Agent 或手动执行的每次 Python 脚本快照、环境与输入/输出指标（区别于管理完整写作任务的「运行工作台」，若脚本仅用于组装 `.docx` 或绘图，参数与输出显示 `{}` 属正常现象）；任意文档修改均保留版本历史，可在 Web 变更页对比 Diff 或一键回滚，并在任务文件面板导出修订版（Python `docgen` 库亦提供 `export_tracked_changes_docx` 导出 Word 原生 Track Changes `w:ins`/`w:del` 修订文档）。审阅中心端点（`/api/artifacts/reviews`）、Agent roster、`skip/takeover`、`POST /api/project/import`、`GET /api/research/overview` 等目前仅提供后端 API，前端暂无专用入口；这些无前端消费者的端点已非破坏性冻结（OpenAPI `summary` 带 `[internal]`/`[experimental]` 前缀，成功响应带 `X-RA-API-Status: internal|experimental` 响应头），完整清单见 `PROJECT_STATUS.md`。
- **研究包导出/导入**：支持一键导出整套项目研究图谱、文献与产出为安全研究包（自动剔除 `.env`、`.ra`、缓存与密钥）。

---

## 8. 浏览器自动化、执行隔离与记忆系统

- **浏览器自动化**：内置 `browser` 工具支持网页导航、点击填表、滚动截图与下载，适合检索非开放 API 的动态学术页面或厂商规格页（受域策略与人工确认门保护）。
- **双轨读写与执行隔离**：
  - 当前会话产出默认写入 `<工作区>\outputs\<会话ID>\`；任务/论文模式产出写入 `<工作区>\writing_outputs\<时间戳>_<主题>\`。
  - **打包版重要说明**：打包版 `.exe` 不包含外部独立 `python.exe`，`bash` 工具禁止直接调用裸 `python`/`pip`。所有数据分析、绘图与技能脚本均自动走内置 **`run_python` 进程沙箱**（已集成 `numpy`/`pandas`/`scipy`/`matplotlib`/`python-docx`）及 `run_script()` 契约。
- **跨工作区记忆系统**：支持显式保存研究偏好与方法规范、运行中自动提取候选记忆并经用户确认后入库，后续对话按相关性自动注入。

---

## 9. 运行目录、常见排障与安全隐私基线

### 9.1 重要文件与日志路径

| 项目 | 默认路径 | 用途说明 |
|---|---|---|
| **全局配置** | `%APPDATA%\ResearchAssistant\.env` | 所有模型 Key、检索 Key、图像与预算全局配置 |
| **桌面状态记忆** | `%APPDATA%\ResearchAssistant\desktop.json` | 记住上次打开的工作区目录与窗口状态 |
| **桌面运行日志** | `<工作区>\.ra\logs\desktop.log` | 后端启动、报错与堆栈日志（1MB × 3 滚动） |
| **会话历史** | `<工作区>\.ra\sessions\<会话ID>\history.json` | 会话消息与附件元数据唯一权威存储 |
| **会话产物** | `<工作区>\outputs\<会话ID>\` | 会话生成的脚本、PNG 图表、报告与上传文件 |
| **论文任务产物** | `<工作区>\writing_outputs\<时间戳>_<主题>\` | `drafts/`、`final/`、`references/`、`figures/`、`data/`、`sources/` |

### 9.2 常见故障排查

| 现象 | 常见原因 | 解决方案 |
|---|---|---|
| **双击启动无窗口或提示缺少组件** | 系统未安装 Edge WebView2 运行时，或绿色版移动了单独 `.exe` | 按弹窗提示安装微软 WebView2 Evergreen 运行时；绿色版保持 `.exe` 与 `_internal\` 同目录 |
| **测试连接报 401 / 连接超时** | API Key 填错、Base URL 多了/少了 `/v1`、或未配置代理 | 对照第 3.3 节检查 `Base URL` 与 `Provider`；Anthropic 官方端点请将 Base URL 留空 |
| **频繁报错 429 Too Many Requests** | 免费接口并发过高或匿名检索学术库受限 | 在「设置 → 预算与安全」将 `LLM_REQUEST_INTERVAL` 调大至 `3`–`5`；填入 `OPENALEX_EMAIL` 或 `SEMANTIC_SCHOLAR_API_KEY` |
| **AI 示意图生成失败，但数据图正常** | 未配置独立的 `IMAGE_API_KEY` | `IMAGE_API_KEY` 与 `LLM_API_KEY` 相互独立；仅画统计数据图无需配置，需要 AI 示意图时再在设置页补充 |
| **`bash` 中提示禁止运行 `python`** | 打包版无独立系统 Python（防误启动第二个桌面窗口） | 属正常安全拦截；所有 Python 分析与技能脚本请直接交由助手通过内置 `run_python` 执行 |
| **MCP 外部工具未出现** | `RA_MCP_SERVERS` JSON 格式错误或缺少 `npx`/`uvx` | 核对 JSON 双引号转义与命令行工具是否在系统 `PATH` 中，并查看 `desktop.log` 警告详情 |

### 9.3 安全与隐私基线

- 服务端仅绑定本机回环 `127.0.0.1` 随机端口，并携带每进程动态鉴权 Token 与 Origin 白名单校验。
- 所有工具文件读写受工作区路径围栏（`safe_resolve`）与写入锚点（`write_anchor`）约束，越界及符号链接逃逸一律拒绝。
- 子进程执行环境自动剥离敏感密钥；构建发布前强制执行全仓密钥泄漏扫描。

---

## 10. 术语速查

- **回合（Turn）**：一次完整的「用户消息 → 工具调用与思考 → 助手最终回复」闭环。
- **帧（Frame）**：WebSocket 实时推送的事件单元（文本增量、工具卡片、审批请求、用量快照、最终结果），带递增序号支持断线按游标补播。
- **质量门禁（CitationGate / ClaimGroundingGate / DocGate）**：论文定稿前自动执行的刚性检查——`CitationGate` 对死 DOI/撤稿/网络错误/unverified 硬失败，中文无 DOI 与标准条目按比例豁免（总豁免默认上限 75%，非 DOI 载体 25%）并在报告中明确列出，豁免不等于通过或已独立核验；`ClaimGroundingGate` 拦截与引用来源不符或极性矛盾的主张（投稿前体检中仅作启发式弱提示）；`DocGate` 检查缺失章节/图表/占位符或数据-文本数值不一致。
- **投稿前体检（`pre_submission_check`）**：对已有外部 Word 稿件做确定性引文/结构/数值体检，输出结构化报告与可选问题清单版 `.docx`；不承担 LLM 写作，豁免不等于通过，存在豁免时状态为需人工复核。
- **渐进式技能发现（`<available_skills>`）**：仅向系统提示词注入精简的技能路由清单，仅在任务匹配时按需读取完整 `SKILL.md`，兼顾低 Token 消耗与专业深度。
