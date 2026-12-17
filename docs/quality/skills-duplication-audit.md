# `.claude/skills` 重复与分叉审计（只读）

> 审计日期：`2026-12-17` ｜ 适用版本：`v3.10.6` ｜ 复现命令：`python scripts/audit_skills_duplication.py --strict`

- 核心技能目录数：13（另含 `_shared/` 公共脚本层）
- 文件总数：92（1.42 MB / 1,486,503 bytes）
- 字节级重复组：**0**
- 冗余文件数：0
- 可省空间：**0.0 KB**
- 断链文件引用：**0**
- 畸形 `run_script()` 调用：**0**

无字节级重复。

## 治理状态说明

1. 已合并/移除所有分叉副本与偏离主线技能，保留 13 个核心科研技能与 `.claude/skills/_shared/` 统一运行时层。
2. `tests/test_skills_docs_governance.py::test_skills_audit_strict_passes` 在 CI 中持续执行 `scripts/audit_skills_duplication.py --strict --json`，锁死 **0 重复组 / 0 断链引用 / 0 畸形 `run_script()` 调用**；`test_off_mission_and_consolidated_skills_removed` 同时锁定技能目录数为 13。
