# T7：资料库前端导出 + 悬空后端 API 冻结/清理（V2 阶段 4-2）

- 日期：2026-12-18
- 角色：T7 项目工程师
- 前置说明：仓库中未找到 `docs/changes-2026-12-17/03-positioning.md`，已参考 `docs/changes-2026-12-17/06-docs-alignment.md`、`09-docs-final-sync.md`、现有代码与 `PROJECT_STATUS.md`。
- 范围：仅修改下列独占文件；未触碰 `TasksView.tsx`、`TaskLaunchSection.tsx`、`ChatView.tsx`、`CitationWorkbench.tsx`、`docs/USER_GUIDE.md`、`README.md`。

## 一、改动文件

| 文件 | 类型 | 改动摘要 |
|---|---|---|
| `frontend/src/views/SourcesView.tsx` | 未改动（核验已具备） | HEAD 与工作树已存在「导出 .bib」「导出 .ris」按钮、`exportLibrary()` 与带鉴权 `api.download()`（解析 `Content-Disposition` 文件名，失败 toast + 页面提示）；未改动以保留 T4 中文文献导入改动 |
| `frontend/src/views/__tests__/libraryExport.dom.test.tsx` | 新增 | 前端专项测试（2 用例）：一键导出 `.bib`/`.ris` 携带 `X-RA-Token`、解析 `filename` / `filename*=UTF-8''` 文件名、失败路径展示错误 toast 与页面提示且不触发下载 |
| `research_assistant/web/routes_reviews.py` | 修改（仅标记） | 模块 docstring 增加 API 冻结说明；全部 7 个端点 OpenAPI `summary` 加 `[internal]` 前缀与 docstring 标注；自定义 `_InternalAPIRoute` 为成功响应统一附加 `X-RA-API-Status: internal`，不改变端点逻辑与返回体 |
| `research_assistant/web/routes.py` | 修改（仅标记） | 模块常量 `API_STATUS_HEADER` / `API_STATUS_EXPERIMENTAL`；`/tasks/{task_id}/agents`、`/tasks/{task_id}/steps/{step_id}/skip`、`.../takeover` 增加 `[experimental]` summary/docstring 与 `X-RA-API-Status: experimental` 响应头 |
| `research_assistant/web/routes_export.py` | 修改（仅标记） | 模块 docstring 冻结说明；`POST /project/import` 增加 `[experimental]` summary/docstring 与 `X-RA-API-Status: experimental` 响应头（函数签名新增 FastAPI 注入的 `response: Response`，行为不变） |
| `research_assistant/web/routes_rebuttal.py` | 修改（仅标记） | 仅 `GET /research/overview` 增加 `[internal]` summary/docstring 与 `X-RA-API-Status: internal` 响应头；完整保留 T1 新增的审稿意见导入 / Response_Letter.docx / Track Changes 端点与辅助函数 |
| `PROJECT_STATUS.md` | 修改 | 能力摘要补充资料库一键导出 `.bib`/`.ris`；「已知问题 / 边界」列出悬空/冻结 API 清单与后续接线或删除决策；移除「BibTeX/RIS 导出仅后端端点」过时表述；同步路线图（保留版本号 `v3.10.6` 满足治理测试） |
| `tests/test_api_freeze_markers.py` | 新增 | 后端集成测试（4 用例）：审阅中心 7 端点、Agent roster、skip/takeover、project/import、research/overview 的响应头与 OpenAPI summary 标记；同时确认端点原有状态码与返回体行为未变 |
| `docs/changes-2026-12-18/07-library-export-and-api-freeze.md` | 新增 | 本报告 |

## 二、关键改动说明

### 1. 资料库 BibTeX / RIS 一键导出（任务 1）

- 核查结果：`SourcesView.tsx` 在 HEAD 中已实现「已导入资料」标题栏右侧的「导出 .bib」「导出 .ris」按钮，调用 `exportLibrary(fmt)` → `api.download('/api/sources/library.${fmt}', 'library.${fmt}')`；`api.download` 使用 `authedFetch` 自动附带 `X-RA-Token`，通过 `filenameFromDisposition` 解析后端 `Content-Disposition`（支持 `filename*=` UTF-8 与普通 `filename=`）后创建 Blob 链接下载；失败时设置 notice 并弹出错误 toast。后端 `routes_sources.py` 的 `GET /sources/library.bib|ris` 返回 `project_library.bib|ris` 附件。
- 本次补充专项前端测试 `libraryExport.dom.test.tsx`：
  1. 点击两个按钮分别请求 `/api/sources/library.bib` 与 `/api/sources/library.ris`，均携带 `X-RA-Token`，下载文件名分别解析为 `project_library.bib` 与 `project_library.ris`，各触发一次锚点点击；
  2. 后端返回 500 时展示「导出 .bib 失败：…」错误 toast 与页面提示，且不创建下载链接。
- 未修改 `SourcesView.tsx`，避免覆盖 T4 已落地且未提交的中文文献批量导入改动。

### 2. 悬空/实验后端 API 非破坏性冻结（任务 2）

统一约定：不删除任何端点，不改变既有状态码、返回体与权限校验；仅在 OpenAPI `summary`/docstring 与成功响应头标注：

- 响应头：`X-RA-API-Status: internal` 或 `X-RA-API-Status: experimental`。
- 覆盖清单：
  - 审阅中心 7 端点（`GET/POST /api/artifacts/reviews`、`GET /api/artifacts/reviews/{review_id}`、`.../provenance`、`.../preview`、`.../diff`、`POST .../request-changes`）→ `internal`，由 `_InternalAPIRoute` 统一附加响应头，端点函数签名不变；
  - `GET /api/tasks/{task_id}/agents` → `experimental`；
  - `POST /api/tasks/{task_id}/steps/{step_id}/skip` / `takeover` → `experimental`；
  - `POST /api/project/import` → `experimental`；
  - `GET /api/research/overview` → `internal`。
- 注：错误响应（如 404/422/413 由 FastAPI 异常处理器生成）不保证携带该标记头；成功响应均携带。

### 3. `PROJECT_STATUS.md` 边界清单

- 在「已知问题 / 边界（v3.10.6）」中新增悬空/冻结 API 条目，逐项列出端点、标记值与后续决策（接线或删除），并说明未删除是为兼容既有测试与调用方。
- 删除过时的「`/api/sources/library.bib|ris` 仅后端」「BibTeX/RIS 导出仅后端端点」表述，能力摘要与路线图同步更新；保留 `v3.10.6` 版本字符串。

## 三、验证命令与结果

环境说明：当前为隔离 Linux 沙箱（Python 3.10.12，Node v22.24.0），无法执行 Windows `.venv\Scripts\*.exe`（cp313 win_amd64）；**Windows 本机 `.venv` 未复跑**。为运行测试在沙箱用户目录 `~/.local` 安装了 pytest / pytest-asyncio / fastapi / httpx / ruff / mypy / python-docx / pydantic / python-dotenv / pyyaml / requests / pypdf / openpyxl / python-multipart / pymupdf（未写入仓库）。

| 检查 | 命令 | 结果 |
|---|---|---|
| Ruff（改动文件 + 新增测试） | `python3 -m ruff check research_assistant/web/routes.py research_assistant/web/routes_reviews.py research_assistant/web/routes_export.py research_assistant/web/routes_rebuttal.py tests/test_api_freeze_markers.py` | `All checks passed!`（exit 0） |
| Ruff（全 `research_assistant`） | `python3 -m ruff check research_assistant tests/test_api_freeze_markers.py` | 2 个既有错误，均在非本次改动文件：`docgen/pre_submission_report.py` F401 未使用 `re`、`gates/pre_submission_check.py` I001 import 排序（属其他线程未提交改动，未修改） |
| Mypy | `python3 -m mypy --platform win32 research_assistant` | 19 个错误均位于非本次改动文件（`gates/pre_submission_check.py`、`web/routes_precheck.py`），改动文件过滤后 0 错误 |
| 后端新增测试 | `python3 -m pytest -p no:cacheprovider -q tests/test_api_freeze_markers.py` | 4 passed |
| 后端相关回归 | `python3 -m pytest -p no:cacheprovider -q tests/test_api_freeze_markers.py tests/test_workspace_overview.py tests/test_w1_runtime_web.py tests/test_phase0_phase1_routes_llm.py tests/test_wave3_web_links.py tests/test_rebuttal_closure.py tests/test_p4_web_rebuttal_mentions.py tests/test_audit2_web_routes.py` | **109 passed**（12.46s） |
| 治理测试（版本/手册） | `python3 -m pytest -p no:cacheprovider -q --noconftest tests/test_fix_skills_ops.py::test_base02_ops12_versions_and_manual` | 1 passed |
| TypeScript | `cd frontend; ./node_modules/.bin/tsc --noEmit` | exit 0，无类型错误 |
| 前端新增测试 + 既有鉴权回归 | `cd frontend; ./node_modules/.bin/vitest run src/views/__tests__/libraryExport.dom.test.tsx src/views/__tests__/viewsAuthAndActions.dom.test.tsx` | 2 files / **11 passed**（新增 2 + 既有 9，含既有 SourcesView `.bib/.ris` 导出断言） |

## 四、未验证项

- **Windows 本机 `.venv` 未复跑**：`.\.venv\Scripts\ruff.exe`、`mypy.exe`、`pytest.exe`、`npm run test`、`npm run build` 未在 Windows 执行；沙箱无法运行 Windows cp313 可执行文件。
- **全量测试未跑**：仅运行上述 8 个后端相关测试文件与 2 个前端测试文件；未跑全量 `pytest --cov` 与 `npm run coverage`。
- **前端构建未跑**：`research_assistant/web/static/` 未重新构建；本次未改动前端生产源码（仅新增测试文件），不影响静态产物，发布前仍建议在 Windows 本机按常规流程执行 `npm run build` 复核。
- **错误响应头未覆盖**：冻结标记头仅保证成功响应携带；404/422/413 等异常响应由 FastAPI 默认处理器生成，未附加 `X-RA-API-Status`。
- **全仓 ruff/mypy 既有问题**：`docgen/pre_submission_report.py`、`gates/pre_submission_check.py`、`web/routes_precheck.py` 的错误来自其他线程的未提交改动或环境差异，不在本次独占文件范围，未处理。

## 五、回滚方式

注意：本次改动前多个独占文件（`SourcesView.tsx`、`routes_rebuttal.py` 等）已含其他线程未提交改动，**请勿整文件 `git checkout`**，以免丢失 T1/T4 等改动；按以下方式仅撤回本任务改动：

```powershell
Set-Location "D:\vscode files\research-assistant-v3"
Remove-Item tests/test_api_freeze_markers.py, frontend/src/views/__tests__/libraryExport.dom.test.tsx, docs/changes-2026-12-18/07-library-export-and-api-freeze.md -ErrorAction SilentlyContinue
```

- `research_assistant/web/routes_reviews.py`：移除模块 docstring 冻结段落、`Response`/`APIRoute` 导入、`API_STATUS_HEADER`/`_InternalAPIRoute` 定义，恢复 `router = APIRouter()`，并去掉 7 个装饰器的 `summary=` 与新增 docstring 行。
- `research_assistant/web/routes.py`：移除 `Response` 导入、`API_STATUS_HEADER`/`API_STATUS_EXPERIMENTAL` 常量，恢复 `skip_task_step`/`takeover_task_step`/`get_task_agents` 原签名（去掉 `response` 参数、响应头赋值、summary/docstring）。
- `research_assistant/web/routes_export.py`：移除 `Response` 导入与模块 docstring 冻结段落，恢复 `import_project` 原签名与 docstring（去掉 `response` 参数与响应头赋值）。
- `research_assistant/web/routes_rebuttal.py`：仅恢复 `research_overview` 原签名（去掉 `response` 参数与响应头赋值、summary/docstring），保留 T1 其余改动。
- `PROJECT_STATUS.md`：将本次修改的三处条目恢复为 `git show HEAD:PROJECT_STATUS.md` 中对应文本（文件本身改动前无其他未提交修改，可按需 `git checkout -- PROJECT_STATUS.md`）。
