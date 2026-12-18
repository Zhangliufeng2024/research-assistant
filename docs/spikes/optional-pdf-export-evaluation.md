# Spike：可选 `.docx` → PDF 导出评估

- 日期：2026-12-18
- 阶段：V2 阶段 4-3（投稿与返修最后一公里相关评估）
- 范围：评估是否为 Research Assistant v3 增加**可选的** `.docx` → PDF 导出能力；不涉及代码实现，不改变当前 Word-first 交付口径。
- 信息边界：本报告基于仓库现状、公开常识与工程实践整理；**未实测任何本机 Word/LibreOffice 转换效果，未实现任何导出代码**。

## 一、结论摘要

1. **现状（已核实）**：核心学术交付为单栏 Word（`.docx`）；`README.md`、`docs/USER_GUIDE.md`、`PROJECT_STATUS.md`、`docs/DOCKER-DEPLOY.md` 与 `pyproject.toml` 注释均明确说明**当前不提供 `.docx` → PDF 转换实现**，且**不要求也不调用 LibreOffice**。
2. **推荐结论：延后实现（Deferred）**。当前版本不新增 PDF 导出代码，继续保持 **Word-first**；用户如需 PDF，可在 Microsoft Word / WPS 中打开 `final/manuscript.docx` 后手动「另存为 / 导出 PDF」，或在投稿系统中直接上传 Word 稿件。
3. **若未来实现，最小边界必须是「只检测本机已有工具、不内置转换器、缺失时明确提示」**：
   - 只检测本机 Microsoft Word（Windows COM 自动化）或本机已安装的 LibreOffice/soffice（外部进程 headless 转换），**不随安装包捆绑 LibreOffice 或任何 PDF 转换引擎**，不增加安装包体积；
   - 两者均缺失（或转换失败）时，在界面/接口返回明确提示（核心交付仍为 Word `.docx`，请用本机 Word/WPS 另存为 PDF），**不静默失败、不回退到在线转换服务、不改变 `final/manuscript.docx` 的权威地位**；
   - 输出仅作为附加导出文件，不替代或绕过 `CitationGate` / `DocGate` / `FigureGate` 与现有 Word 交付流程。

## 二、需求与约束

| 维度 | 约束 |
|---|---|
| 核心交付 | Word `.docx` 为权威交付形态，PDF 只能是可选附加导出 |
| 安装包体积 | 不因 PDF 导出增加安装包体积（排除捆绑 LibreOffice / 大型转换库） |
| 本机依赖 | 不强制用户安装任何外部软件；仅当本机已有 Word 或 LibreOffice 时才可转换 |
| 缺失提示 | 未检测到可用转换器时必须明确告知原因与替代做法（Word/WPS 手动另存为 PDF） |
| 离线与隐私 | 稿件不得上传到任何在线转换服务；转换在本机完成 |
| 跨平台 | 桌面端以 Windows 为主；Web 源码模式可能运行在无 Word 的 Linux/macOS |
| 保真度 | 需尽量保留 OMML 公式、CSL 参考文献、表格、图注与分页；降级方案不得悄悄产出低质量 PDF |

## 三、候选方案对比

| 方案 | 做法 | 安装包体积 | 保真度 | 可用前提 | 主要风险 / 结论 |
|---|---|---|---|---|---|
| A. 本机 Microsoft Word（COM） | 通过本机已安装的 Word 打开 `.docx` 并另存为 PDF（如 Windows COM 自动化 / PowerShell 调用） | 不增加（不捆绑 Word） | 最高（与 Word 排版一致，OMML/表格/分页最接近） | 仅 Windows 且已安装并授权 Microsoft Word；桌面端 | 需要 COM 调用依赖与超时/僵尸进程清理；Word 弹窗、许可证/受保护视图、后台线程 COM 初始化等问题；无 Word 时不可用；须明确提示 |
| B. 本机 LibreOffice / soffice（headless） | 检测 `soffice`（PATH 或常见安装路径），以独立用户配置目录运行 `--headless --convert-to pdf`，带超时与进程清理 | 不增加（不捆绑 LibreOffice） | 中高（OMML 公式与复杂排版偶有差异，需抽样验收） | 本机已安装 LibreOffice；源码/桌面均可 | 转换耗时、首次启动慢、并发需隔离 profile 目录；字体替换可能影响版式；无安装时不可用；须明确提示 |
| C. 安装包捆绑 LibreOffice / 转换引擎 | 随安装包分发 LibreOffice 或同类引擎 | **显著增加**（数百 MB 量级） | 中高 | 无需用户安装 | 违反“不增加安装包体积”约束，构建/升级/签名成本高，不采用 |
| D. 纯 Python 重排生成 PDF（如直接排版生成） | 从结构化内容另生成 PDF | 不增加或较小 | 低–中（难以还原 Word 的 OMML、分页、表格样式；易与 Word 交付不一致） | 任意环境 | 维护两套排版引擎，容易产生“PDF 与 Word 不一致”的学术交付风险，不推荐作为稿件导出 |
| E. 在线转换服务 | 上传 `.docx` 到第三方服务取回 PDF | 不增加 | 不确定 | 需联网 | 稿件外泄与隐私合规风险高，且与本地优先定位冲突，明确不做 |

## 四、推荐的最小实现边界（仅在未来立项时适用）

若后续版本决定实现，建议严格限制在以下范围（**当前均未实现**）：

1. **能力探测**：
   - 新增只读探测（例如在设置/运行状态或导出接口中返回 `word_available` / `libreoffice_available` / `available: bool` 与 `reason`）；
   - Windows 仅检测本机 Word 是否可用；跨平台检测 `soffice`/`libreoffice` 可执行文件（PATH 与常见安装目录）；不安装、不下载、不捆绑。
2. **导出行为**：
   - 提供可选导出动作（例如 `POST /api/.../export-pdf` 或任务/产物面板的「导出 PDF（本机转换）」按钮），输入限定为工作区内已生成的 `.docx`（经 `safe_resolve` 路径围栏与大小上限校验）；
   - 优先使用本机 Word（Windows），否则使用本机 LibreOffice；两者均不可用时返回明确提示（如 HTTP 409/422 或前端提示：“未检测到本机 Microsoft Word 或 LibreOffice，无法导出 PDF；核心交付为 Word 文档，请用本机 Word/WPS 另存为 PDF”）；
   - 转换使用临时目录与超时，失败时清理残留进程与临时文件；不修改原 `.docx`。
3. **界面与文案**：
   - 明确标注「可选，本机转换」「需要本机已安装 Word 或 LibreOffice」「PDF 仅供预览/投稿附件，权威交付仍为 Word `.docx`」；
   - 不把 PDF 导出写进论文流水线必经阶段，不影响门禁与 `final/manuscript.docx`。
4. **验证要求**：
   - 单元测试覆盖探测缺失提示、路径围栏、超时/失败清理；
   - 在装有 Word 与装有 LibreOffice 的 Windows 机器上人工抽样验证 OMML 公式、CSL 参考文献、表格、图注与分页；记录已知版式差异；
   - 更新 `README.md`、`docs/USER_GUIDE.md`、`docs/使用指南_精简版.md`、`PROJECT_STATUS.md` 与手册生成脚本中的“无 PDF 转换”表述。

## 五、为什么不建议当前版本立即实现

- 核心用户价值集中在 Word `.docx` 交付与质量门禁；PDF 属于投稿/阅读的便利性补充，用户可零成本用本机 Word/WPS 手动另存为 PDF；
- 本机 Word COM 与 LibreOffice headless 两条路径都依赖用户环境，需要额外的探测、超时、进程清理、字体/版式差异说明与跨环境测试成本；
- 若仓促实现纯 Python 重排或捆绑引擎，会分别带来“Word/PDF 不一致”与“安装包显著膨胀”的副作用，违背现有约束；
- 因此建议**延后**，待投稿包导出等更完整需求立项时再按第四节最小边界一并设计。

## 六、未验证项与局限

- 未在真实 Microsoft Word 或 LibreOffice 环境中测试转换耗时、OMML/表格/分页保真度与字体差异；
- 未评估具体 COM 自动化依赖（是否引入新依赖、在 PyInstaller 冻结环境中的可用性）与 LibreOffice 常见安装路径覆盖率；
- 未调研用户群体中本机 Word / LibreOffice 的安装比例；
- 未实现任何代码，本报告不构成对当前版本具备 PDF 导出能力的承诺。
