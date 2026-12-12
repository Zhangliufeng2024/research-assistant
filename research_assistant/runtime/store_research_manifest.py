"""PlatformStore 科研对象域：项目清单导出/导入、产物索引、活动流与项目检索。

从 store_research.py 拆分（Phase 5 模块化）。
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..core import safe_resolve
from .platform_schema import PROJECT_OS_VERSION, SCHEMA_VERSION
from .store_base import StoreMixinBase
from .store_tasks import _escape_like


def _is_link_or_junction(path: Path) -> bool:
    """Return True if *path* is a symlink or Windows directory junction."""
    if path.is_symlink():
        return True
    is_junc = getattr(path, "is_junction", None)
    return bool(callable(is_junc) and is_junc())


def _decode_manifest_json(raw: Any, *, default_list: bool = False) -> Any:
    """Decode ``*_json`` columns without coercing JSON arrays into ``{}``."""
    fallback: Any = [] if default_list else {}
    if raw is None:
        return fallback
    if not isinstance(raw, str):
        return raw
    text = raw.strip()
    if not text:
        return fallback
    try:
        value = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return fallback
    if value is None:
        return fallback
    return value

if TYPE_CHECKING:
    class _ManifestStoreBase(StoreMixinBase):
        def review_artifact(
            self, *, project_id: str, artifact_path: str, status: str,
            comment: str = "", task_id: str | None = None, run_id: str | None = None,
            thread_id: str | None = None, version: int = 1,
            metadata: dict[str, Any] | None = None,
            review_id: str | None = None,
        ) -> dict[str, Any]: ...

        def create_quality_item(
            self, *, project_id: str, object_type: str, object_id: str,
            gate: str, message: str, severity: str = "info",
            status: str = "open", details: dict[str, Any] | None = None,
            quality_id: str | None = None,
        ) -> dict[str, Any]: ...

        def research_overview(self, project_id: str) -> dict[str, Any]: ...
        def research_quality_report(self, project_id: str) -> dict[str, Any]: ...
        def list_threads(
            self, project_id: str, *, include_archived: bool = False, limit: int = 100,
        ) -> list[dict[str, Any]]: ...
        def list_quality_items(
            self, project_id: str, *, status: str | None = None,
            object_type: str | None = None, object_id: str | None = None,
            limit: int = 200,
        ) -> list[dict[str, Any]]: ...
        def list_artifact_reviews(
            self, project_id: str, *, status: str | None = None, limit: int = 200,
        ) -> list[dict[str, Any]]: ...
        def list_decisions(
            self, project_id: str, *, limit: int = 200,
        ) -> list[dict[str, Any]]: ...
        def resource_usage(self, project_id: str) -> dict[str, Any]: ...
else:
    _ManifestStoreBase = StoreMixinBase


class ResearchManifestMixin(_ManifestStoreBase):
    """项目导出/导入清单、产物评审索引、活动时间线与项目级全文检索。"""

    def export_project_manifest(self, project_id: str) -> dict[str, Any]:
        """Export the auditable relational part of a project without secrets.

        The filesystem is exported by the HTTP layer; this method deliberately
        returns JSON-safe rows so imports/archives remain portable and do not
        require shipping a live SQLite database or its WAL files.
        """
        tables = (
            "projects", "threads", "turns", "agent_items", "agent_runs", "tasks", "task_steps",
            "research_items", "claims", "evidence", "evidence_links", "decisions", "rebuttal_comments",
            "research_runs", "analysis_runs", "provenance_edges", "quality_items",
            "artifact_reviews", "job_queue", "workflow_definitions", "workflow_triggers",
            "notifications", "agent_approvals",
        )
        result: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "project_os_version": PROJECT_OS_VERSION}
        with self._lock, self._connect() as conn:
            project = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
            if project is None:
                return {}
            result["project"] = dict(project)
            for table in tables:
                if table == "projects":
                    continue
                columns = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
                if "project_id" in columns:
                    rows = conn.execute(f"SELECT * FROM {table} WHERE project_id = ?", (project_id,)).fetchall()
                elif table in {"turns", "agent_items", "agent_runs", "evidence_links", "task_steps"}:
                    # These tables are reached through project-owned parents.
                    if table == "turns":
                        rows = conn.execute("SELECT t.* FROM turns t JOIN threads p ON p.id=t.thread_id WHERE p.project_id=?", (project_id,)).fetchall()
                    elif table == "agent_items":
                        rows = conn.execute("SELECT a.* FROM agent_items a JOIN threads p ON p.id=a.thread_id WHERE p.project_id=?", (project_id,)).fetchall()
                    elif table == "agent_runs":
                        rows = conn.execute("SELECT a.* FROM agent_runs a WHERE a.project_id=?", (project_id,)).fetchall()
                    elif table == "evidence_links":
                        rows = conn.execute("SELECT l.* FROM evidence_links l JOIN claims c ON c.id=l.claim_id WHERE c.project_id=?", (project_id,)).fetchall()
                    else:
                        rows = conn.execute("SELECT s.* FROM task_steps s JOIN tasks t ON t.id=s.task_id WHERE t.project_id=?", (project_id,)).fetchall()
                else:
                    continue
                result[table] = [dict(row) for row in rows]
        # Decode JSON columns for consumers and scrub queue worker internals.
        json_suffix = ("_json",)
        for rows in result.values():
            if not isinstance(rows, list):
                continue
            for item in rows:
                if not isinstance(item, dict):
                    continue
                for key in list(item):
                    if key.endswith(json_suffix):
                        decoded = _decode_manifest_json(
                            item.pop(key),
                            default_list=(key == "depends_on_json"),
                        )
                        item[key.removesuffix("_json")] = decoded
                payload = item.get("payload")
                if isinstance(payload, dict):
                    payload.pop("_worker_id", None)
        return result

    def import_project_manifest(self, project_id: str, manifest: dict[str, Any]) -> dict[str, int]:
        """Merge a decoded manifest into an existing project, remapping ownership."""
        if not isinstance(manifest, dict):
            return {}
        order = (
            "tasks", "threads", "task_steps", "turns", "agent_items", "agent_runs", "research_items",
            "claims", "evidence", "evidence_links", "decisions", "rebuttal_comments", "research_runs",
            "analysis_runs", "artifact_reviews", "job_queue", "workflow_definitions",
            "workflow_triggers", "provenance_edges", "quality_items", "notifications", "agent_approvals",
        )
        composite_pk_tables = {"task_steps", "evidence_links", "workflow_definitions"}
        fk_table_map = {
            "task_id": "tasks",
            "source_task_id": "tasks",
            "thread_id": "threads",
            "parent_thread_id": "threads",
            "turn_id": "turns",
            "claim_id": "claims",
            "linked_claim_id": "claims",
            "evidence_id": "evidence",
            "run_id": "research_runs",
            "research_run_id": "research_runs",
        }
        non_null_fks: dict[str, set[str]] = {
            "task_steps": {"task_id"},
            "turns": {"thread_id"},
            "agent_items": {"thread_id"},
            "agent_runs": {"task_id"},
            "evidence_links": {"claim_id", "evidence_id"},
        }
        fk_empty_fallbacks: dict[tuple[str, str], str] = {
            ("rebuttal_comments", "linked_claim_id"): "",
        }
        poly_type_map = {
            "task": "tasks",
            "tasks": "tasks",
            "thread": "threads",
            "threads": "threads",
            "turn": "turns",
            "turns": "turns",
            "agent_item": "agent_items",
            "agent_items": "agent_items",
            "agent_run": "agent_runs",
            "agent_runs": "agent_runs",
            "research_item": "research_items",
            "research_items": "research_items",
            "claim": "claims",
            "claims": "claims",
            "evidence": "evidence",
            "decision": "decisions",
            "decisions": "decisions",
            "rebuttal_comment": "rebuttal_comments",
            "rebuttal_comments": "rebuttal_comments",
            "research_run": "research_runs",
            "research_runs": "research_runs",
            "analysis_run": "analysis_runs",
            "analysis_runs": "analysis_runs",
            "artifact_review": "artifact_reviews",
            "artifact_reviews": "artifact_reviews",
            "artifact": "artifact_reviews",
            "job": "job_queue",
            "job_queue": "job_queue",
            "workflow_trigger": "workflow_triggers",
            "workflow_triggers": "workflow_triggers",
            "notification": "notifications",
            "notifications": "notifications",
            "quality_item": "quality_items",
            "quality_items": "quality_items",
            "provenance_edge": "provenance_edges",
            "provenance_edges": "provenance_edges",
            "agent_approval": "agent_approvals",
            "agent_approvals": "agent_approvals",
        }

        def _row_owner_project(conn: sqlite3.Connection, target_table: str, ref_id: str) -> str | None:
            if target_table == "turns":
                owner = conn.execute(
                    "SELECT th.project_id FROM turns t JOIN threads th ON th.id = t.thread_id WHERE t.id = ?",
                    (ref_id,),
                ).fetchone()
            elif target_table in {"tasks", "threads", "claims", "evidence", "research_runs"}:
                owner = conn.execute(
                    f"SELECT project_id FROM {target_table} WHERE id = ?",
                    (ref_id,),
                ).fetchone()
            else:
                return None
            return str(owner[0]) if owner is not None else None

        inserted: dict[str, int] = {}
        remapped_by_table: dict[str, dict[str, str]] = {}
        flat_id_map: dict[str, str] = {}
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA defer_foreign_keys = ON")
            manifest_project = manifest.get("project")
            source_project_id = (
                str(manifest_project.get("id") or "")
                if isinstance(manifest_project, dict)
                else ""
            )
            cross_project_in_db = bool(
                source_project_id
                and source_project_id != str(project_id)
                and self._project_exists(conn, source_project_id)
            )
            for table in order:
                rows = manifest.get(table)
                if not isinstance(rows, list) or not rows:
                    continue
                if table == "threads":
                    # Topologically sort forked threads so parent rows precede children.
                    pending_rows = [r for r in rows if isinstance(r, dict)]
                    ordered_rows: list[dict[str, Any]] = []
                    seen_ids: set[str] = set()
                    while pending_rows:
                        progressed = False
                        next_pending: list[dict[str, Any]] = []
                        for row in pending_rows:
                            parent = row.get("parent_thread_id")
                            if not parent or str(parent) in seen_ids:
                                ordered_rows.append(row)
                                if row.get("id"):
                                    seen_ids.add(str(row["id"]))
                                progressed = True
                            else:
                                next_pending.append(row)
                        if not progressed:
                            ordered_rows.extend(next_pending)
                            break
                        pending_rows = next_pending
                    rows = ordered_rows
                columns = [str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")]
                table_remap = remapped_by_table.setdefault(table, {})
                for source in rows:
                    if not isinstance(source, dict):
                        continue
                    item = dict(source)
                    skip_row = False
                    for fk_col, target_table in fk_table_map.items():
                        if fk_col not in columns or fk_col not in item:
                            continue
                        raw_ref = item.get(fk_col)
                        if not raw_ref:
                            continue
                        ref_str = str(raw_ref)
                        mapped_ref = remapped_by_table.get(target_table, {}).get(ref_str)
                        if mapped_ref is not None:
                            item[fk_col] = mapped_ref
                        else:
                            owner = _row_owner_project(conn, target_table, ref_str)
                            if owner is not None and owner != str(project_id):
                                if fk_col in non_null_fks.get(table, set()):
                                    skip_row = True
                                    break
                                if (table, fk_col) in fk_empty_fallbacks:
                                    item[fk_col] = fk_empty_fallbacks[(table, fk_col)]
                                else:
                                    item[fk_col] = None
                    if skip_row:
                        continue

                    for poly_col, type_col in (("from_id", "from_type"), ("to_id", "to_type"), ("object_id", "object_type")):
                        if poly_col not in columns or poly_col not in item:
                            continue
                        raw_ref = item.get(poly_col)
                        if not raw_ref:
                            continue
                        ref_str = str(raw_ref)
                        poly_target_table = poly_type_map.get(str(item.get(type_col) or "").strip().lower())
                        mapped_ref = (
                            remapped_by_table.get(poly_target_table, {}).get(ref_str)
                            if poly_target_table
                            else None
                        )
                        if mapped_ref is None:
                            mapped_ref = flat_id_map.get(ref_str)
                        if mapped_ref is not None:
                            item[poly_col] = mapped_ref

                    old_id: str | None = None
                    new_id: str | None = None
                    if table not in composite_pk_tables and "id" in columns:
                        raw_id = item.get("id")
                        if not raw_id:
                            new_id = uuid.uuid4().hex
                            item["id"] = new_id
                        else:
                            old_id = str(raw_id)
                            collides = (
                                conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (old_id,)).fetchone()
                                is not None
                            )
                            if collides or cross_project_in_db:
                                new_id = uuid.uuid4().hex
                                item["id"] = new_id

                    if table == "job_queue":
                        # 导入包内的排队/运行中作业不得在本地自动继续执行。
                        if str(item.get("status") or "") in {"queued", "running", "stopping"}:
                            item["status"] = "cancelled"
                    elif table == "workflow_triggers":
                        item["enabled"] = 0
                    elif table == "rebuttal_comments":
                        if "linked_claim_id" in item and item["linked_claim_id"] is None:
                            item["linked_claim_id"] = ""
                    for column in columns:
                        if not column.endswith("_json"):
                            continue
                        base = column.removesuffix("_json")
                        if base in item and column not in item:
                            value = item.pop(base)
                            item[column] = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
                    if "project_id" in columns:
                        item["project_id"] = project_id
                    # 只插入 payload 中真实存在的列，避免用 None 覆写 NOT NULL
                    # 列的 DEFAULT 而抛 IntegrityError（半导入 500）。
                    row_columns = [c for c in columns if c in item or c == "project_id"]
                    values = [item.get(column) for column in row_columns]
                    placeholders = ",".join("?" for _ in row_columns)
                    cursor = conn.execute(
                        f"INSERT OR IGNORE INTO {table} ({','.join(row_columns)}) VALUES ({placeholders})",
                        values,
                    )
                    if cursor.rowcount > 0:
                        inserted[table] = inserted.get(table, 0) + 1
                        if old_id is not None and new_id is not None:
                            table_remap[old_id] = new_id
                            flat_id_map.setdefault(old_id, new_id)
        return inserted

    def index_task_artifacts(self, *, project_id: str, output_dir: str | Path,
                             task_id: str | None = None, run_id: str | None = None,
                             thread_id: str | None = None, max_files: int = 200) -> list[dict[str, Any]]:
        """Create/update pending review records for files produced by a task.

        Files remain the source of truth; the relational row stores a hash and
        stable relative path so reviewers can detect a new version without
        copying or moving user artifacts.  Internal `.ra` state and secrets
        are intentionally excluded from the review surface.
        """
        with self._lock, self._connect() as conn:
            project = conn.execute("SELECT root FROM projects WHERE id = ?", (project_id,)).fetchone()
        if project is None:
            return []
        root = Path(str(project["root"])).resolve()
        raw_target = Path(output_dir)
        if _is_link_or_junction(raw_target):
            return []
        try:
            target = safe_resolve(raw_target, root)
        except (ValueError, OSError):
            return []
        if not target.is_dir():
            return []
        ignored = {".ra", ".git", "__pycache__"}
        gate_report: dict[str, Any] = {}
        report_path = target / "gates_report.json"
        if report_path.exists() and not _is_link_or_junction(report_path):
            try:
                resolved_report = safe_resolve(report_path, root)
                report_parts = resolved_report.relative_to(root).parts
                if resolved_report.is_file() and not any(
                    part in ignored or part.startswith(".") for part in report_parts
                ):
                    decoded = json.loads(resolved_report.read_text(encoding="utf-8"))
                    if isinstance(decoded, dict):
                        gate_report = decoded
            except (ValueError, OSError, json.JSONDecodeError):
                gate_report = {}
        candidates: list[tuple[str, dict[str, Any]]] = []
        capped = max(1, min(int(max_files), 1000))
        # 工程债：有界惰性遍历替代 sorted(rglob) 全量物化；文件哈希在事务外完成。
        for path in target.rglob("*"):
            if len(candidates) >= capped:
                break
            if _is_link_or_junction(path):
                continue
            try:
                resolved = safe_resolve(path, root)
                lexical_parts = path.relative_to(root).parts
                resolved_parts = resolved.relative_to(root).parts
            except (ValueError, OSError):
                continue
            if (
                not resolved.is_file()
                or any(part in ignored or part.startswith(".") for part in lexical_parts)
                or any(part in ignored or part.startswith(".") for part in resolved_parts)
            ):
                continue
            rel = resolved.relative_to(root).as_posix()
            digest = self.file_sha256(resolved)
            if digest is None:
                continue
            metadata: dict[str, Any] = {
                "sha256": digest,
                "size": resolved.stat().st_size,
                "artifact_type": resolved.suffix.lower().lstrip(".") or "file",
                "quality_gate_status": (
                    "passed" if gate_report.get("passed") is True
                    else "failed" if gate_report.get("passed") is False else "pending"
                ),
            }
            if isinstance(gate_report.get("results"), list):
                metadata["quality_gates"] = [
                    {"name": result.get("name"), "passed": bool(result.get("passed")),
                     "severity": result.get("severity"), "failures": result.get("failures") or []}
                    for result in gate_report["results"] if isinstance(result, dict)
                ]
            candidates.append((rel, metadata))
        if not candidates:
            return []
        records: list[dict[str, Any]] = []
        with self.transaction() as conn:
            for rel, metadata in candidates:
                previous = conn.execute(
                    "SELECT * FROM artifact_reviews WHERE project_id = ? AND artifact_path = ? ORDER BY version DESC LIMIT 1",
                    (project_id, rel),
                ).fetchone()
                if previous is not None:
                    prior_metadata = self._json_value(previous["metadata_json"])
                    if isinstance(prior_metadata, dict) and prior_metadata.get("sha256") == metadata["sha256"]:
                        continue
                    version = int(previous["version"] or 0) + 1
                else:
                    version = 1
                record = self.review_artifact(
                    project_id=project_id, artifact_path=rel, status="pending",
                    task_id=task_id, run_id=run_id, thread_id=thread_id,
                    version=version, metadata=metadata,
                )
                records.append(record)
                if task_id and record.get("id"):
                    self.add_provenance_edge(
                        project_id=project_id, from_type="task", from_id=task_id,
                        to_type="artifact_review", to_id=str(record["id"]), relation="produced",
                        metadata={"artifact_path": record.get("artifact_path"), "version": record.get("version")},
                    )
                for gate in (record.get("metadata") or {}).get("quality_gates", []):
                    if gate.get("passed") is False and record.get("id"):
                        self.create_quality_item(
                            project_id=project_id, object_type="artifact", object_id=str(record["id"]),
                            gate=str(gate.get("name") or "quality"), severity="error" if gate.get("severity") == "blocking" else "warning",
                            message="；".join(str(item) for item in (gate.get("failures") or [])) or "质量门禁未通过",
                            details={"artifact_path": record.get("artifact_path"), "version": record.get("version")},
                        )
        return records

    def project_activity(self, project_id: str, *, after: float = 0.0,
                         cursor: str | None = None, limit: int = 100) -> dict[str, Any]:
        """Return a stable project activity cursor across all OS objects.

        ``after`` remains as a backwards-compatible timestamp filter. New
        callers should pass the opaque ``ts|id`` cursor returned here; the ID
        tie-breaker prevents same-timestamp events from being skipped.
        """
        limit = max(1, min(int(limit), 500))
        cursor_ts: float | None = None
        cursor_id = ""
        if cursor:
            raw_ts, sep, raw_id = str(cursor).partition("|")
            if sep:
                try:
                    cursor_ts = float(raw_ts)
                    cursor_id = raw_id
                except ValueError:
                    cursor_ts = None
        threshold = cursor_ts if cursor_ts is not None else float(after)
        sql_operator = "<=" if cursor_ts is not None else ">"
        fetch_limit = min(500, limit * 2)
        items: list[dict[str, Any]] = []
        with self._lock, self._connect() as conn:
            task_rows = conn.execute(
                "SELECT e.task_id, e.seq, e.ts, e.type, e.payload_json, t.query "
                "FROM task_events e JOIN tasks t ON t.id=e.task_id "
                f"WHERE t.project_id=? AND e.ts{sql_operator}? ORDER BY e.ts DESC LIMIT ?",
                (project_id, threshold, fetch_limit),
            ).fetchall()
            agent_rows = conn.execute(
                "SELECT a.id, a.seq, a.created_at, a.type, a.status, a.role, a.title, a.content_json, a.thread_id "
                f"FROM agent_items a JOIN threads t ON t.id=a.thread_id WHERE t.project_id=? AND a.created_at{sql_operator}? ORDER BY a.created_at DESC LIMIT ?",
                (project_id, threshold, fetch_limit),
            ).fetchall()
            notification_rows = conn.execute(
                "SELECT id, created_at, kind, title, message, object_type, object_id "
                f"FROM notifications WHERE project_id=? AND created_at{sql_operator}? ORDER BY created_at DESC LIMIT ?",
                (project_id, threshold, fetch_limit),
            ).fetchall()
            quality_rows = conn.execute(
                "SELECT id, updated_at, gate, severity, status, message, object_type, object_id "
                f"FROM quality_items WHERE project_id=? AND updated_at{sql_operator}? ORDER BY updated_at DESC LIMIT ?",
                (project_id, threshold, fetch_limit),
            ).fetchall()
            artifact_rows = conn.execute(
                "SELECT id, updated_at, artifact_path, status, version "
                f"FROM artifact_reviews WHERE project_id=? AND updated_at{sql_operator}? ORDER BY updated_at DESC LIMIT ?",
                (project_id, threshold, fetch_limit),
            ).fetchall()
        for row in task_rows:
            payload = self._json_value(row["payload_json"])
            items.append({"id": f"task-event:{row['task_id']}:{row['seq']}", "kind": "task", "ts": row["ts"], "title": str(payload.get("type") or row["type"]), "message": str(payload.get("message") or row["query"]), "object_type": "task", "object_id": row["task_id"], "status": payload.get("status")})
        for row in agent_rows:
            content = self._json_value(row["content_json"])
            items.append({"id": f"agent-item:{row['id']}", "kind": "agent", "ts": row["created_at"], "title": row["title"] or row["type"], "message": str(content.get("message") or content.get("text") or row["role"] or "Agent activity"), "object_type": "thread", "object_id": row["thread_id"], "status": row["status"]})
        for row in notification_rows:
            items.append({"id": f"notification:{row['id']}", "kind": "notification", "ts": row["created_at"], "title": row["title"], "message": row["message"], "object_type": row["object_type"], "object_id": row["object_id"]})
        for row in quality_rows:
            items.append({"id": f"quality:{row['id']}", "kind": "quality", "ts": row["updated_at"], "title": row["gate"], "message": row["message"], "object_type": row["object_type"], "object_id": row["object_id"], "status": row["status"], "severity": row["severity"]})
        for row in artifact_rows:
            items.append({"id": f"artifact:{row['id']}", "kind": "artifact", "ts": row["updated_at"], "title": row["artifact_path"], "message": f"v{row['version']} · {row['status']}", "object_type": "artifact_review", "object_id": row["id"], "status": row["status"]})
        items.sort(key=lambda item: (float(item.get("ts") or 0), str(item.get("id"))), reverse=True)
        if cursor_ts is not None:
            items = [
                item for item in items
                if (float(item.get("ts") or 0), str(item.get("id"))) < (cursor_ts, cursor_id)
            ]
        items = items[:limit]
        next_cursor = cursor or str(after)
        if items:
            next_cursor = f"{float(items[-1]['ts']):.17g}|{items[-1]['id']}"
        return {"items": items, "next_cursor": next_cursor}

    def project_home(self, project_id: str) -> dict[str, Any]:
        with self.read_transaction() as conn:
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
            if row is None:
                return {}
            project = dict(row)
            return {
                "project": project,
                "overview": self.research_overview(project_id),
                "quality": self.research_quality_report(project_id),
                "threads": self.list_threads(project_id, limit=8),
                "tasks": self.list_tasks(project_id, limit=8),
                "quality_items": self.list_quality_items(project_id, status="open", limit=8),
                "artifacts": self.list_artifact_reviews(project_id, status="pending", limit=8),
                "decisions": self.list_decisions(project_id, limit=8),
                "usage": self.resource_usage(project_id),
                "notifications": self.list_notifications(project_id, unread_only=True, limit=8),
                "activity": self.project_activity(project_id, limit=20)["items"],
            }

    def search_project(self, project_id: str, query: str, *, limit: int = 30) -> list[dict[str, Any]]:
        """Search core project objects without requiring an external index."""
        escaped = _escape_like(query.strip())
        if not escaped:
            return []
        term = f"%{escaped}%"
        per_type = max(1, min(int(limit), 100))
        specs = (
            ("thread", "threads", "id", "title", "context_summary", "updated_at"),
            ("task", "tasks", "id", "query", "error", "updated_at"),
            ("research_item", "research_items", "id", "title", "body", "updated_at"),
            ("claim", "claims", "id", "text", "status", "updated_at"),
            ("decision", "decisions", "id", "title", "rationale", "updated_at"),
            ("artifact", "artifact_reviews", "id", "artifact_path", "comment", "updated_at"),
        )
        results: list[dict[str, Any]] = []
        with self._lock, self._connect() as conn:
            for kind, table, id_col, title_col, detail_col, ts_col in specs:
                rows = conn.execute(
                    f"SELECT {id_col} AS id, {title_col} AS title, {detail_col} AS detail, {ts_col} AS updated_at FROM {table} WHERE project_id = ? AND ({title_col} LIKE ? ESCAPE '\\' OR {detail_col} LIKE ? ESCAPE '\\') ORDER BY {ts_col} DESC LIMIT ?",
                    (project_id, term, term, per_type),
                ).fetchall()
                results.extend({"kind": kind, **dict(row)} for row in rows)
        return sorted(results, key=lambda item: float(item.get("updated_at") or 0), reverse=True)[:per_type]
