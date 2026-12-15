"""Platform schema：建表 DDL 与迁移（P2-4 从 platform_store._initialize 拆出）。

**只做机械搬移**：SQL 与迁移语句逐行原样保留（含注释里的版本背景），只是
从 409 行的 `_initialize` 方法体里搬出来，让 platform_store 退回「仓储门面」，
schema 演进有独立落点。版本常量一并迁到这里，由 platform_store 再导出——
`from ...platform_store import SCHEMA_VERSION` 的既有导入不受影响。
"""
from __future__ import annotations

import sqlite3

SCHEMA_VERSION = 14
PROJECT_OS_VERSION = 1


def initialize_schema(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                root TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                instructions TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id),
                query TEXT NOT NULL,
                mode TEXT NOT NULL,
                status TEXT NOT NULL,
                output_dir TEXT,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                error TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                started_at REAL,
                finished_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_tasks_project_updated
                ON tasks(project_id, updated_at DESC);
            CREATE TABLE IF NOT EXISTS task_events (
                task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                seq INTEGER NOT NULL,
                ts REAL NOT NULL,
                type TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                PRIMARY KEY(task_id, seq)
            );
            CREATE TABLE IF NOT EXISTS task_steps (
                task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                id TEXT NOT NULL,
                title TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT '',
                depends_on_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'pending',
                started_at REAL,
                finished_at REAL,
                error TEXT NOT NULL DEFAULT '',
                PRIMARY KEY(task_id, id)
            );
            CREATE TABLE IF NOT EXISTS research_runs (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                task_id TEXT REFERENCES tasks(id) ON DELETE SET NULL,
                workflow_id TEXT,
                status TEXT NOT NULL DEFAULT 'running',
                inputs_json TEXT NOT NULL DEFAULT '{}',
                outputs_json TEXT NOT NULL DEFAULT '{}',
                environment_json TEXT NOT NULL DEFAULT '{}',
                started_at REAL NOT NULL,
                finished_at REAL,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_research_runs_project_started
                ON research_runs(project_id, started_at DESC);
            CREATE TABLE IF NOT EXISTS notifications (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                kind TEXT NOT NULL,
                title TEXT NOT NULL,
                message TEXT NOT NULL DEFAULT '',
                object_type TEXT,
                object_id TEXT,
                read_at REAL,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_notifications_project
                ON notifications(project_id, read_at, created_at DESC);
            CREATE TABLE IF NOT EXISTS agent_approvals (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                task_id TEXT REFERENCES tasks(id) ON DELETE SET NULL,
                thread_id TEXT,
                turn_id TEXT,
                agent_id TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL DEFAULT '',
                tool_name TEXT NOT NULL,
                arguments_json TEXT NOT NULL DEFAULT '{}',
                summary TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                note TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                resolved_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_agent_approvals_project
                ON agent_approvals(project_id, status, created_at DESC);
            CREATE TABLE IF NOT EXISTS agent_runs (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                thread_id TEXT,
                turn_id TEXT,
                agent_id TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT '',
                model TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                budget_json TEXT NOT NULL DEFAULT '{}',
                inputs_json TEXT NOT NULL DEFAULT '{}',
                outputs_json TEXT NOT NULL DEFAULT '{}',
                error TEXT NOT NULL DEFAULT '',
                started_at REAL,
                finished_at REAL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                UNIQUE(task_id, agent_id)
            );
            CREATE INDEX IF NOT EXISTS idx_agent_runs_project_updated
                ON agent_runs(project_id, updated_at DESC);
            CREATE TABLE IF NOT EXISTS quality_items (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                object_type TEXT NOT NULL,
                object_id TEXT NOT NULL,
                gate TEXT NOT NULL,
                severity TEXT NOT NULL DEFAULT 'info',
                status TEXT NOT NULL DEFAULT 'open',
                message TEXT NOT NULL,
                details_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_quality_project_status
                ON quality_items(project_id, status, severity, updated_at DESC);
            CREATE TABLE IF NOT EXISTS artifact_reviews (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                artifact_path TEXT NOT NULL,
                task_id TEXT REFERENCES tasks(id) ON DELETE SET NULL,
                run_id TEXT REFERENCES research_runs(id) ON DELETE SET NULL,
                thread_id TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                version INTEGER NOT NULL DEFAULT 1,
                comment TEXT NOT NULL DEFAULT '',
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                UNIQUE(project_id, artifact_path, version)
            );
            CREATE INDEX IF NOT EXISTS idx_artifact_reviews_project
                ON artifact_reviews(project_id, status, updated_at DESC);
            CREATE TABLE IF NOT EXISTS analysis_runs (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                research_run_id TEXT REFERENCES research_runs(id) ON DELETE SET NULL,
                task_id TEXT REFERENCES tasks(id) ON DELETE SET NULL,
                status TEXT NOT NULL DEFAULT 'running',
                script_path TEXT,
                script_sha256 TEXT,
                inputs_json TEXT NOT NULL DEFAULT '{}',
                parameters_json TEXT NOT NULL DEFAULT '{}',
                environment_json TEXT NOT NULL DEFAULT '{}',
                outputs_json TEXT NOT NULL DEFAULT '{}',
                stdout_preview TEXT NOT NULL DEFAULT '',
                stderr_preview TEXT NOT NULL DEFAULT '',
                exit_code INTEGER,
                started_at REAL NOT NULL,
                finished_at REAL,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_analysis_runs_project_started
                ON analysis_runs(project_id, started_at DESC);
            -- R17：会话级 UI 状态（置顶/归档）。会话事实源仍是
            -- .ra/sessions/<id>/ 目录，本表只存跨端持久的标志位——
            -- 替代原先 localStorage 归档（换浏览器即丢）。
            CREATE TABLE IF NOT EXISTS session_meta (
                session_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL DEFAULT '',
                pinned INTEGER NOT NULL DEFAULT 0,
                archived INTEGER NOT NULL DEFAULT 0,
                usage_json TEXT NOT NULL DEFAULT '{}',
                updated_at REAL NOT NULL
            );
            -- 迭代2：产物清单索引（manifest 端点回填，artifacts 检索 scope 用）。
            CREATE TABLE IF NOT EXISTS artifacts (
                session_id TEXT NOT NULL,
                project_id TEXT NOT NULL DEFAULT '',
                path TEXT NOT NULL,
                name TEXT NOT NULL,
                ext TEXT NOT NULL DEFAULT '',
                size INTEGER NOT NULL DEFAULT 0,
                mtime REAL NOT NULL DEFAULT 0,
                PRIMARY KEY(session_id, path)
            );
            CREATE INDEX IF NOT EXISTS idx_artifacts_name
                ON artifacts(name);
            CREATE TABLE IF NOT EXISTS rebuttal_comments (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                reviewer TEXT NOT NULL DEFAULT 'R1',
                severity TEXT NOT NULL DEFAULT 'Major',
                status TEXT NOT NULL DEFAULT 'open',
                comment TEXT NOT NULL,
                linked_claim_id TEXT NOT NULL DEFAULT '',
                change_summary TEXT NOT NULL DEFAULT '',
                response TEXT NOT NULL DEFAULT '',
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_rebuttal_comments_project
                ON rebuttal_comments(project_id, updated_at DESC);
            """
        )
        # ``CREATE TABLE IF NOT EXISTS`` does not evolve an existing
        # workspace database.  Keep upgrades deliberately small and
        # idempotent so users can open projects created by v3.4 without
        # losing their task history.
        project_columns = {
            str(row[1]) for row in conn.execute("PRAGMA table_info(projects)")
        }
        if "instructions" not in project_columns:
            conn.execute(
                "ALTER TABLE projects ADD COLUMN instructions TEXT NOT NULL DEFAULT ''"
            )
        task_step_columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(task_steps)")}
        if "role" not in task_step_columns:
            conn.execute("ALTER TABLE task_steps ADD COLUMN role TEXT NOT NULL DEFAULT ''")
        # R17 v11：任务记录来源会话（对话↔任务互链的锚点）。
        task_columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(tasks)")}
        if "source_session_id" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN source_session_id TEXT")
        # v13: index tasks(source_session_id) & add project_id to session_meta/artifacts.
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_tasks_source_session "
            "ON tasks(source_session_id)"
        )
        session_meta_columns = {
            str(row[1]) for row in conn.execute("PRAGMA table_info(session_meta)")
        }
        if "project_id" not in session_meta_columns:
            conn.execute(
                "ALTER TABLE session_meta ADD COLUMN project_id TEXT NOT NULL DEFAULT ''"
            )
        if "usage_json" not in session_meta_columns:
            conn.execute(
                "ALTER TABLE session_meta ADD COLUMN usage_json TEXT NOT NULL DEFAULT '{}'"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_session_meta_project "
            "ON session_meta(project_id)"
        )
        artifacts_columns = {
            str(row[1]) for row in conn.execute("PRAGMA table_info(artifacts)")
        }
        if "project_id" not in artifacts_columns:
            conn.execute(
                "ALTER TABLE artifacts ADD COLUMN project_id TEXT NOT NULL DEFAULT ''"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_artifacts_project "
            "ON artifacts(project_id)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('project_os_version', ?)",
            (str(PROJECT_OS_VERSION),),
        )
