# T10b：前端集成收尾（类型检查、静态产物重建、定向测试）

- 日期：2026-12-18
- 角色：前端收尾工程师（接替被停止的 T10）
- 范围：只做前端必要的收尾工作——只读类型检查、重建提交的静态产物 `research_assistant/web/static/`、运行 5 个与 T1/T4/T5/T6/T8 改动最相关的定向测试，并记录未验证项与回滚方式。**未改动任何 `frontend/src` 源码**，未运行全量 vitest/coverage。
- 环境说明：全部命令在隔离 Linux 沙箱（Node v22.24.0、npm 10.9.9）执行，**Windows 本机未复跑**；所有结果均来自本次实际命令输出，未编造。

## 一、类型检查（tsc）

| 检查 | 命令 | 结果 |
|---|---|---|
| 只读类型检查（仓库 `frontend` 目录） | `cd frontend; node node_modules/typescript/bin/tsc --noEmit` | exit 0，无输出（约 15.7s；typescript 5.9.3） |

## 二、静态产物重建与同步

### 构建方式

沙箱为 Linux 平台。仓库 `frontend/node_modules` 经核验可在 Linux 下运行（含 `vite 6.4.3`、`@rollup/rollup-linux-x64-gnu`、`@esbuild/linux-x64`、完整的 `highlight.js 11.12.0`），为不改动仓库 `node_modules` 与 `tsconfig.tsbuildinfo`，采用临时副本构建：

1. 将 `frontend/` 下的 `src/`、`index.html`、`package.json`、`package-lock.json`、`tsconfig.json`、`vite.config.ts` 复制到 `/tmp/fe_t10b/`，并以符号链接复用仓库 `frontend/node_modules`；临时副本 `src/` 与仓库 `frontend/src` 来源一致（`cp -a`）。
2. 在 `/tmp/fe_t10b` 执行 `node node_modules/vite/bin/vite.js build --outDir /tmp/fe_t10b/dist`（等价 `npm run build` 的 vite 阶段，显式覆盖 outDir，避免写入仓库静态目录）。

| 步骤 | 结果 |
|---|---|
| Vite 生产构建 | 成功，exit 0；`vite v6.4.3 building for production... ✓ 1047 modules transformed`，耗时 15.12s（墙钟 17.8s） |
| 产物数量 | 98 个文件：`index.html` + `assets/` 97 个（与旧产物数量一致） |

### 同步到 `research_assistant/web/static/`

| 项 | 内容 |
|---|---|
| 修改 | `index.html`（入口引用更新为 `index-Bu4jBIDf.js` / `index-DBfrAyMS.css`，modulepreload 仍为 `motion-Bt7V8G3b.js` / `react-vendor-CrkVdn26.js`） |
| 新增（新 hash 产物） | `assets/index-Bu4jBIDf.js`（144.37 kB）、`assets/index-DBfrAyMS.css`（130.33 kB）、`assets/QuickTemplateCards-CzuWk44n.js`（31.04 kB，新拆分 chunk）、`assets/ChatView-DcXBX1yy.js`（103.45 kB）、`assets/TasksView-mT3vOVFu.js`（124.71 kB）、`assets/LibraryView-CnxOQPLe.js`（59.19 kB）、`assets/SettingsView-BmSBCq7Z.js`（44.03 kB）、`assets/AnalysisRunsView-B4Ei2SQG.js`（19.01 kB）、`assets/PermissionModePicker-CMe9-n7-.js`（5.56 kB）、`assets/useAuthedBlobUrl-BXiREbd1.js`（2.41 kB） |
| 未变化的公共产物 | 其余 88 个文件（KaTeX / JetBrains Mono / Plus Jakarta Sans 字体，`react-vendor-CrkVdn26.js`、`motion-Bt7V8G3b.js`、`markdown-DiRpvVRo.js`、`katex-Dc8nsIP1.js`、`clipboard-2OPxT8Ns.js`、`workspaceHistory-Be1vz2Ef.js`、`modelHistory-BvoJmVm0.js` 等）逐字节一致 |
| 新构建中不再产生的旧 chunk | 旧产物中的 `FilePreviewModal-4LJ5iNr8.js` 不再单独输出 |

### 删除权限阻塞情况

沙箱挂载卷允许写入/覆盖、但**禁止删除**（`rm`/`mv`/`os.remove` 均返回 `Operation not permitted`）。因此：

- 已用新构建覆盖 `index.html` 及公共文件，并写入全部 10 个新增 hash 文件（逐文件 `cmp` 校验与构建目录一致）。
- 以下 10 个旧 hash 文件**仍残留在 `research_assistant/web/static/assets/`，未被删除**（已不再被 `index.html` 或新 chunk 引用，属无害孤立文件，但会导致静态目录文件集合比新构建多出 10 个）：
  - `AnalysisRunsView-CzAFnYsg.js`
  - `ChatView-AToM-Fl7.js`
  - `FilePreviewModal-4LJ5iNr8.js`
  - `LibraryView-FEYrJG_H.js`
  - `PermissionModePicker-CE86f_Wa.js`
  - `SettingsView-mlVqTYB4.js`
  - `TasksView-tHzsKkQb.js`
  - `index-DEB0QFZc.css`
  - `index-DdC4FSTK.js`
  - `useAuthedBlobUrl-K9ZISNB-.js`
- 另：权限测试 `touch assets/.__permtest` 产生的 0 字节文件 `research_assistant/web/static/assets/.__permtest` 同样无法在沙箱内删除，需一并清理。

**请在 Windows 本机执行清理**（PowerShell 5.1）：

```powershell
Remove-Item "research_assistant\web\static\assets\AnalysisRunsView-CzAFnYsg.js","research_assistant\web\static\assets\ChatView-AToM-Fl7.js","research_assistant\web\static\assets\FilePreviewModal-4LJ5iNr8.js","research_assistant\web\static\assets\LibraryView-FEYrJG_H.js","research_assistant\web\static\assets\PermissionModePicker-CE86f_Wa.js","research_assistant\web\static\assets\SettingsView-mlVqTYB4.js","research_assistant\web\static\assets\TasksView-tHzsKkQb.js","research_assistant\web\static\assets\index-DEB0QFZc.css","research_assistant\web\static\assets\index-DdC4FSTK.js","research_assistant\web\static\assets\useAuthedBlobUrl-K9ZISNB-.js","research_assistant\web\static\assets\.__permtest" -Force
```

清理后 `research_assistant/web/static/` 文件集合即与本次构建目录完全一致（98 个文件）；也可在 Windows 上直接 `cd frontend; npm run build`（`tsc -b && vite build`，`emptyOutDir: true`）自动清空旧文件并生成同一产物。

## 三、定向前端测试

在临时副本 `/tmp/fe_t10b`（同一份 `src/` 与配置，复用仓库 `node_modules`）运行：

```text
node node_modules/vitest/vitest.mjs run \
  src/components/tasks/__tests__/precheckEntryAndQuickCards.dom.test.tsx \
  src/components/tasks/__tests__/taskTemplateSelect.dom.test.tsx \
  src/components/tasks/__tests__/quickZhPaperWizard.dom.test.tsx \
  src/components/tasks/__tests__/preSubmissionReport.dom.test.tsx \
  src/views/__tests__/cnLiteratureImport.dom.test.tsx
```

| 测试文件 | 用例数 | 结果 |
|---|---|---|
| `components/tasks/__tests__/precheckEntryAndQuickCards.dom.test.tsx` | 9 | 通过 |
| `components/tasks/__tests__/taskTemplateSelect.dom.test.tsx` | 4 | 通过 |
| `components/tasks/__tests__/quickZhPaperWizard.dom.test.tsx` | 6 | 通过 |
| `components/tasks/__tests__/preSubmissionReport.dom.test.tsx` | 3 | 通过 |
| `views/__tests__/cnLiteratureImport.dom.test.tsx` | 3 | 通过 |
| **合计** | **25** | **5 文件 / 25 用例全部通过，exit 0**（vitest 3.2.7，耗时 234.50s，主要为慢挂载下的收集 I/O；用例本身 1.91s） |

## 四、未验证项

- **未运行全量 vitest 与覆盖率**（按要求留给 Windows 本机）：`cd frontend; npm run test`、`npm run coverage`（阈值 lines/statements 81、branches 76、functions 63）。
- **未运行其余相关测试文件**：`rebuttalClosure.dom.test.tsx`、`libraryExport.dom.test.tsx`、`analysisDagAndAttachments.dom.test.tsx`、`workspaceProfileIsolation.dom.test.tsx`、`workspaceStore.test.ts` 等留待全量测试覆盖。
- **未在 Windows 本机复跑** `tsc --noEmit`、`vite build`、`npm run build`、`vitest`。
- 构建使用 `tsc --noEmit` + `vite build`，未执行 `tsc -b`，未更新 `frontend/tsconfig.tsbuildinfo`。
- 静态产物为工作区改动（`index.html` 修改 + 新增 10 个 hash 文件；旧的 10 个 hash 文件待删除），尚未 `git commit`；CI 的新鲜度检查要求旧文件清理后 `git status --porcelain research_assistant/web/static/` 只包含预期改动且提交后为空。
- 线索（非本次运行结果，未复跑）：沙箱 `/tmp/v_all_fast.log` 中遗留的一份全量 vitest 日志（80 文件 / 595 用例）显示 `src/views/__tests__/phase3SecondaryViews.dom.test.tsx` 有 1 例失败（`选择比较运行` 的 `compareSelect.value` 期望 `run-22222222` 未生效）；该日志非本次命令产生，本次未复跑该文件，建议 Windows 全量运行时重点确认是否真实回归。

## 五、回滚方式

- 恢复旧静态入口（旧 hash 文件因沙箱不能删除而仍完整保留在磁盘）：`git checkout -- research_assistant/web/static/index.html`。
- 删除本次新增的 10 个未跟踪 hash 文件（PowerShell 5.1）：

```powershell
Remove-Item "research_assistant\web\static\assets\AnalysisRunsView-B4Ei2SQG.js","research_assistant\web\static\assets\ChatView-DcXBX1yy.js","research_assistant\web\static\assets\LibraryView-CnxOQPLe.js","research_assistant\web\static\assets\PermissionModePicker-CMe9-n7-.js","research_assistant\web\static\assets\QuickTemplateCards-CzuWk44n.js","research_assistant\web\static\assets\SettingsView-BmSBCq7Z.js","research_assistant\web\static\assets\TasksView-mT3vOVFu.js","research_assistant\web\static\assets\index-Bu4jBIDf.js","research_assistant\web\static\assets\index-DBfrAyMS.css","research_assistant\web\static\assets\useAuthedBlobUrl-BXiREbd1.js" -Force
```

  或使用 `git clean -fd research_assistant/web/static/`（会同时清理 `assets/.__permtest`）。
- 删除本报告：`docs/changes-2026-12-18/10-frontend-integration.md`。
- 本次未改动 `frontend/src`、`frontend/package.json`、`frontend/package-lock.json`、`frontend/vite.config.ts` 的内容，无需回滚源码。
