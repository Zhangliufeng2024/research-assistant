# W5 前端 P0 修复报告（2026-12-17）

范围：评估报告 `docs/evaluation-2026-12-17/02-frontend-quality.md` 中的 P0-1 与 P0-2。

## 改动文件

| 文件 | 改动类型 |
|---|---|
| `frontend/src/hooks/usePinnedScroll.ts` | 修复延迟挂载时滚动监听永不绑定；核心状态机小修 |
| `frontend/src/hooks/__tests__/usePinnedScrollMount.dom.test.tsx` | 新增延迟挂载回归测试（2 个用例） |
| `frontend/package-lock.json` | 重新生成同步 lock（仅 56 行有效差异） |
| `docs/changes-2026-12-17/05-frontend-p0.md` | 本报告 |

未改动 `frontend/src/views/ChatView.tsx`：通过 callback ref 感知容器出现即可修复，无需调整 ChatView 结构。`frontend/package.json` 未改动（工作区中已有的 CRLF 行尾差异非本次产生）。未触碰 `research_assistant/web/static/`。

## 关键改动

### P0-1 `usePinnedScroll` 容器延迟挂载

- `containerRef` 改为「callback ref + `.current` getter」混合引用（`PinnedContainerRef = RefObject<HTMLDivElement> & ((el) => void)`）：React 运行时按 callback ref 调用，元素挂载/卸载时更新内部 `containerEl` state，同时 `containerRef.current` 保持可用，不破坏 `MessageList`、`useChatScrollAnchors` 等既有读取方与类型。
- 滚动监听 effect 的依赖加入 `containerEl`：容器延迟出现后重新执行并绑定 passive scroll 监听，rAF 节流与清理逻辑原样保留；容器卸载时解绑并删除 `restoreRegistry` 条目。
- 内容增长 effect、会话切换 effect 改用 `containerElRef.current`，确保在容器出现当帧的 passive effect 中能读到元素。
- 状态机新增 `resetState()`（无容器时重置为跟随态、清零未读、清除方向基准），供容器不存在时的会话切换使用，避免 `pinned` 卡在 `false`。
- `handleContentGrew` 在贴底跳底后把 `prevTop` 置为 `NaN`：跳底后下一次滚动事件按「距离/方向」重新判定，修复跳底后首次上翻被旧基准误判为向下、导致单次 scroll 事件不解除跟随的问题。原有 `pinToBottom` / 方向守卫 / rAF 节流语义保持不变。
- 回归测试 `usePinnedScrollMount.dom.test.tsx`：① 首帧无容器 → 容器延迟挂载 → 派发 scroll 事件 → `pinned` 变为 `false`，未跟随期间内容增长累计未读且不拉底，手动回底后恢复 `true` 并清零；② 容器卸载后重新挂载，新容器同样绑定监听。

### P0-2 `package-lock.json` 同步

在临时目录用 `npm install --package-lock-only --ignore-scripts --no-audit --no-fund`（npm 10.9.9）重新生成后覆盖仓库 lock，并统一为 LF 行尾（与 HEAD 一致）：

- 根 `packages[""].dependencies` 与 `node_modules/@fontsource-variable/inter` 条目已移除（对应 package.json 中已删除的依赖）。
- 补齐 `@tailwindcss/oxide-wasm32-wasi` 的 bundled 依赖条目：`node_modules/@tailwindcss/oxide-wasm32-wasi/node_modules/@emnapi/core@1.11.1`、`@emnapi/runtime@1.11.1`（`@emnapi/wasi-threads@1.2.2` 原已存在），解决 `npm ci` 的 EUSAGE。
- 无任何已存在包版本变化（逐包比对 `version` 零变更）；其余差异为 npm 版本导致的 `"peer": true` 标记增减。
- win32 可选依赖全部保留：`@esbuild/win32-{arm64,ia32,x64}`、`@rollup/rollup-win32-{arm64,ia32,x64}-{msvc,gnu}`、`@tailwindcss/oxide-win32-{arm64,x64}-msvc`、`lightningcss-win32-{arm64,x64}-msvc`。

## 验证命令与结果

说明：沙箱为 Linux，仓库内 `frontend/node_modules` 是 Windows 平台安装；为避免破坏本机 `node_modules`，未在仓库目录执行会清空 `node_modules` 的 `npm ci`。完整前端验证在临时副本 `/tmp/fe-run-w5`（复制 `src/`、`index.html`、`package.json`、`package-lock.json`、`tsconfig.json`、`vite.config.ts`）中执行。**Windows 本机未复跑 `npm ci` / `vitest`。**

| 检查 | 命令 | 结果 |
|---|---|---|
| lock 同步生成 | `npm install --package-lock-only --ignore-scripts --no-audit --no-fund`（临时目录） | 成功，exit 0 |
| `npm ci` | 临时副本 `npm ci --ignore-scripts --no-audit --no-fund` | 成功，added 380 packages，exit 0 |
| `npm ci`（npm 11 兼容） | `npx -y npm@11 ci --dry-run --ignore-scripts` | 成功，exit 0 |
| 新增回归测试 | `npx vitest run src/hooks/__tests__/usePinnedScrollMount.dom.test.tsx src/hooks/__tests__/usePinnedScroll.test.ts` | 2 文件 15 用例全部通过（新增 2 + 原有 13） |
| 类型检查（仓库目录，Windows 安装的 node_modules） | `frontend/node_modules/.bin/tsc --noEmit` | 通过，exit 0 |
| 类型检查（临时副本 Linux 依赖） | `./node_modules/.bin/tsc --noEmit` | 通过，exit 0 |
| 全量 vitest | 临时副本 `npx vitest run` | 67 文件：66 通过 / 1 失败；用例 535 通过 / 1 失败 |

全量 vitest 的唯一失败位于 `src/components/tasks/__tests__/auditFixes.dom.test.tsx:225`（`getByText("cjk_no_doi_unindexed")` 匹配到多个元素），单独运行该文件同样失败。该测试及其对应组件 `CitationWorkbench.tsx` 在工作区中已被其他工作流修改，与本 W5 改动的文件无关，本次未修改这些文件。

## 未验证项

- Windows 本机未复跑 `npm ci`、`vitest`、`tsc`（沙箱 Linux 平台限制）；仅确认 lock 中 win32 可选依赖完整保留。
- 未执行 `npm run build` / 未重新生成 `research_assistant/web/static/`（本次无需）。
- 同源隐患提示：`frontend/src/hooks/useChatScrollAnchors.ts` 的滚动监听 effect 依赖 `[sidForAnchor, containerRef]`，在「sessionId 已存在但容器延迟挂载」的场景下同样可能不重新绑定；该文件不在 W5 独占范围，建议后续工作流用本次的 callback ref 感知方式跟进（`chat.items` 变化时其恢复锚点 effect 仍会执行，影响小于 P0-1）。
- 全量 vitest 存在 1 个由其他工作区改动导致的既有失败（见上），未在本工作流内处理。

## 回滚方式

```powershell
Set-Location "D:\vscode files\research-assistant-v3"
git checkout HEAD -- frontend/package-lock.json frontend/src/hooks/usePinnedScroll.ts
Remove-Item frontend/src/hooks/__tests__/usePinnedScrollMount.dom.test.tsx
Remove-Item docs/changes-2026-12-17/05-frontend-p0.md
```

注意：`frontend/package.json` 的工作区改动不是本次产生，回滚时不要一并 `git checkout` 掉其他工作流的文件。
