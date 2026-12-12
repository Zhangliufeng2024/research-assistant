"""PlatformStore 科研对象域：线程/回合/主张/证据/决策/provenance、
分析运行、产物审阅与项目导出。

工程债拆分（2026-08-31）：从 platform_store.py 抽出。
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

from .platform_schema import PROJECT_OS_VERSION, SCHEMA_VERSION
from .store_base import StoreMixinBase
from .store_tasks import _escape_like


class ResearchMixin(StoreMixinBase):
    def resource_usage(self, project_id: str) -> dict[str, Any]:
        """Aggregate durable usage without exposing provider credentials."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, task_id, workflow_id, status, outputs_json, started_at, finished_at "
                "FROM research_runs WHERE project_id = ? ORDER BY started_at DESC LIMIT 1000",
                (project_id,),
            ).fetchall()
            agent_rows = conn.execute(
                "SELECT role, budget_json, started_at, finished_at FROM agent_runs WHERE project_id=? ORDER BY updated_at DESC LIMIT 2000",
                (project_id,),
            ).fetchall()
            chat_rows = conn.execute(
                "SELECT usage_json FROM session_meta WHERE project_id = ? AND usage_json != '{}'",
                (project_id,),
            ).fetchall()
        total = {"cost_usd": 0.0, "total_tokens": 0, "turns": 0, "runs": 0, "failed_runs": 0, "seconds": 0.0}
        by_workflow: dict[str, dict[str, Any]] = {}
        by_role: dict[str, dict[str, Any]] = {}
        for row in rows:
            outputs = self._json_value(row["outputs_json"])
            usage = outputs.get("usage") if isinstance(outputs, dict) else {}
            usage = usage if isinstance(usage, dict) else {}
            cost = float(usage.get("cost_usd") or 0.0)
            tokens = int(usage.get("total_tokens") or 0)
            turns = int(usage.get("turns") or 0)
            seconds = float(usage.get("elapsed_seconds") or 0.0)
            total["cost_usd"] += cost
            total["total_tokens"] += tokens
            total["turns"] += turns
            total["seconds"] += seconds
            total["runs"] += 1
            if row["status"] in {"failed", "interrupted"}:
                total["failed_runs"] += 1
            key = str(row["workflow_id"] or "unknown")
            bucket = by_workflow.setdefault(key, {"workflow_id": key, "runs": 0, "cost_usd": 0.0, "total_tokens": 0, "seconds": 0.0})
            bucket["runs"] += 1
            bucket["cost_usd"] += cost
            bucket["total_tokens"] += tokens
            bucket["seconds"] += seconds
        for row in agent_rows:
            role = str(row["role"] or "unknown")
            usage = self._json_value(row["budget_json"])
            bucket = by_role.setdefault(role, {"role": role, "runs": 0, "cost_usd": 0.0, "total_tokens": 0, "seconds": 0.0})
            bucket["runs"] += 1
            bucket["cost_usd"] += float(usage.get("cost_usd") or 0.0)
            bucket["total_tokens"] += int(usage.get("total_tokens") or 0)
            if row["started_at"] is not None:
                bucket["seconds"] += max(0.0, float(row["finished_at"] or time.time()) - float(row["started_at"]))
        chat_turns = 0
        for row in chat_rows:
            usage = self._json_value(row["usage_json"])
            if not isinstance(usage, dict) or not usage:
                continue
            bucket = by_role.setdefault("chat", {"role": "chat", "runs": 0, "cost_usd": 0.0, "total_tokens": 0, "seconds": 0.0})
            bucket["runs"] += 1
            bucket["cost_usd"] += float(usage.get("cost_usd") or 0.0)
            bucket["total_tokens"] += int(usage.get("total_tokens") or 0)
            bucket["seconds"] += float(usage.get("seconds") or 0.0)
            chat_turns += int(usage.get("turns") or 0)
        if total["runs"] == 0 and by_role:
            # 主执行链路目前不写 research_runs，导致项目总览费用恒为 $0.000；
            # 无 research_runs 记录时回退聚合 agent_runs + chat session_meta。
            total["cost_usd"] = sum(float(b["cost_usd"]) for b in by_role.values())
            total["total_tokens"] = sum(int(b["total_tokens"]) for b in by_role.values())
            total["seconds"] = sum(float(b["seconds"]) for b in by_role.values())
            total["runs"] = sum(int(b["runs"]) for b in by_role.values())
            total["turns"] += chat_turns
        elif "chat" in by_role:
            chat_b = by_role["chat"]
            total["cost_usd"] += float(chat_b["cost_usd"])
            total["total_tokens"] += int(chat_b["total_tokens"])
            total["seconds"] += float(chat_b["seconds"])
            total["turns"] += chat_turns
        total["cost_usd"] = round(total["cost_usd"], 4)
        total["seconds"] = round(total["seconds"], 3)
        for bucket in by_workflow.values():
            bucket["cost_usd"] = round(bucket["cost_usd"], 4)
            bucket["seconds"] = round(bucket["seconds"], 3)
        for bucket in by_role.values():
            bucket["cost_usd"] = round(bucket["cost_usd"], 4)
            bucket["seconds"] = round(bucket["seconds"], 3)
        return {"summary": total, "by_workflow": sorted(by_workflow.values(), key=lambda item: item["cost_usd"], reverse=True), "by_role": sorted(by_role.values(), key=lambda item: item["cost_usd"], reverse=True)}

    def create_thread(self, *, project_id: str, title: str = "", kind: str = "agent",
                      parent_thread_id: str | None = None, source_task_id: str | None = None,
                      context_summary: str = "", metadata: dict[str, Any] | None = None,
                      thread_id: str | None = None) -> dict[str, Any]:
        now, thread_id = time.time(), thread_id or uuid.uuid4().hex
        with self._lock, self._connect() as conn:
            if parent_thread_id:
                parent = conn.execute("SELECT project_id FROM threads WHERE id = ?", (parent_thread_id,)).fetchone()
                if parent is None or parent["project_id"] != project_id:
                    raise ValueError("父线程不属于当前项目")
            conn.execute(
                "INSERT INTO threads(id, project_id, title, kind, parent_thread_id, source_task_id, context_summary, metadata_json, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (thread_id, project_id, title.strip(), kind, parent_thread_id, source_task_id, context_summary, json.dumps(metadata or {}, ensure_ascii=False), now, now),
            )
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
        item = self._decode_research_row(row) or {}
        return item

    def get_thread(self, thread_id: str, project_id: str | None = None) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            query = "SELECT * FROM threads WHERE id = ?"
            args: list[Any] = [thread_id]
            if project_id:
                query += " AND project_id = ?"
                args.append(project_id)
            row = conn.execute(query, args).fetchone()
        return self._decode_research_row(row)

    def list_threads(self, project_id: str, *, limit: int = 100, include_archived: bool = False) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        query = "SELECT * FROM threads WHERE project_id = ?"
        args: list[Any] = [project_id]
        if not include_archived:
            query += " AND archived_at IS NULL"
        query += " ORDER BY updated_at DESC LIMIT ?"
        args.append(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(query, args).fetchall()
        return [self._decode_research_row(row) or {} for row in rows]

    def fork_thread(self, thread_id: str, *, project_id: str, title: str = "") -> dict[str, Any]:
        source = self.get_thread(thread_id, project_id)
        if source is None:
            raise ValueError("线程不存在")
        summary = str(source.get("context_summary") or source.get("title") or "")
        return self.create_thread(
            project_id=project_id, title=title or f"{source.get('title') or '研究线程'} · 分支",
            kind=str(source.get("kind") or "agent"), parent_thread_id=thread_id,
            context_summary=summary, metadata={"forked_from": thread_id},
        )

    def archive_thread(self, thread_id: str, *, project_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cursor = conn.execute("UPDATE threads SET archived_at = ?, updated_at = ?, status = 'archived' WHERE id = ? AND project_id = ?", (time.time(), time.time(), thread_id, project_id))
            return cursor.rowcount > 0

    def create_turn(self, *, thread_id: str, project_id: str, user_input: str = "",
                    metadata: dict[str, Any] | None = None, turn_id: str | None = None) -> dict[str, Any]:
        thread = self.get_thread(thread_id, project_id)
        if thread is None:
            raise ValueError("线程不存在")
        now, turn_id = time.time(), turn_id or uuid.uuid4().hex
        with self._lock, self._connect() as conn:
            conn.execute("INSERT INTO turns(id, thread_id, user_input, metadata_json, created_at) VALUES(?, ?, ?, ?, ?)", (turn_id, thread_id, user_input, json.dumps(metadata or {}, ensure_ascii=False), now))
            conn.execute("UPDATE threads SET status='running', updated_at=? WHERE id = ?", (now, thread_id))
            row = conn.execute("SELECT * FROM turns WHERE id = ?", (turn_id,)).fetchone()
        return self._decode_research_row(row) or {}

    def finish_turn(self, turn_id: str, *, status: str, error: str = "") -> dict[str, Any] | None:
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT thread_id FROM turns WHERE id = ?", (turn_id,)).fetchone()
            if row is None:
                return None
            conn.execute("UPDATE turns SET status=?, error=?, started_at=COALESCE(started_at, ?), finished_at=? WHERE id = ?", (status, error, now, now, turn_id))
            conn.execute("UPDATE threads SET status=?, updated_at=? WHERE id = ?", ("idle" if status == "complete" else status, now, row["thread_id"]))
            result = conn.execute("SELECT * FROM turns WHERE id = ?", (turn_id,)).fetchone()
        return self._decode_research_row(result)

    def append_agent_item(self, *, thread_id: str, project_id: str, item_type: str,
                          content: dict[str, Any] | None = None, turn_id: str | None = None,
                          role: str | None = None, title: str = "", status: str = "complete",
                          item_id: str | None = None) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            resolved_id = self._append_agent_item_conn(
                conn, thread_id=thread_id, project_id=project_id,
                item_type=item_type, content=content, turn_id=turn_id,
                role=role, title=title, status=status, item_id=item_id,
            )
            result = conn.execute(
                "SELECT * FROM agent_items WHERE id = ?",
                (resolved_id,),
            ).fetchone()
        item = self._decode_research_row(result) or {}
        if "content_json" in item:
            item["content"] = self._json_value(item.pop("content_json"))
        return item

    def _append_agent_item_conn(
        self, conn: sqlite3.Connection, *, thread_id: str, project_id: str,
        item_type: str, content: dict[str, Any] | None = None,
        turn_id: str | None = None, role: str | None = None, title: str = "",
        status: str = "complete", item_id: str | None = None,
    ) -> str:
        """连接级 append_agent_item：事务归属调用方（task_hub 帧级合并用）。

        Returns:
            新 item_id。
        """
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        if conn.execute(
            "SELECT 1 FROM threads WHERE id = ? AND project_id = ?",
            (thread_id, project_id),
        ).fetchone() is None:
            raise ValueError("线程不存在")
        now, item_id = time.time(), item_id or uuid.uuid4().hex
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM agent_items WHERE thread_id = ?",
            (thread_id,),
        ).fetchone()
        seq = int(row[0])
        conn.execute(
            "INSERT INTO agent_items(id, thread_id, turn_id, seq, type, status, role, title, content_json, created_at, updated_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                item_id, thread_id, turn_id, seq, item_type, status, role, title,
                json.dumps(content or {}, ensure_ascii=False), now, now,
            ),
        )
        conn.execute("UPDATE threads SET updated_at=? WHERE id = ?", (now, thread_id))
        return item_id

    def list_thread_items(self, thread_id: str, *, after: int = 0, limit: int = 1000) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 5000))
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM agent_items WHERE thread_id = ? AND seq > ? ORDER BY seq LIMIT ?", (thread_id, max(0, int(after)), limit)).fetchall()
        result = []
        for row in rows:
            item = self._decode_research_row(row) or {}
            item["content"] = self._json_value(item.pop("content_json", "{}"))
            result.append(item)
        return result

    def create_quality_item(self, *, project_id: str, object_type: str, object_id: str,
                            gate: str, message: str, severity: str = "info",
                            status: str = "open", details: dict[str, Any] | None = None,
                            quality_id: str | None = None) -> dict[str, Any]:
        now, quality_id = time.time(), quality_id or uuid.uuid4().hex
        with self._lock, self._connect() as conn:
            conn.execute("INSERT INTO quality_items(id, project_id, object_type, object_id, gate, severity, status, message, details_json, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (quality_id, project_id, object_type, object_id, gate, severity, status, message, json.dumps(details or {}, ensure_ascii=False), now, now))
            row = conn.execute("SELECT * FROM quality_items WHERE id = ?", (quality_id,)).fetchone()
        return self._decode_research_row(row) or {}

    def list_quality_items(self, project_id: str, *, status: str | None = None,
                           object_type: str | None = None, object_id: str | None = None,
                           limit: int = 200) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        query = "SELECT * FROM quality_items WHERE project_id = ?"
        args: list[Any] = [project_id]
        if status:
            query += " AND status = ?"
            args.append(status)
        if object_type:
            query += " AND object_type = ?"
            args.append(object_type)
        if object_id:
            query += " AND object_id = ?"
            args.append(object_id)
        query += " ORDER BY updated_at DESC LIMIT ?"
        args.append(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(query, args).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["details"] = self._json_value(item.pop("details_json"))
            result.append(item)
        return result

    def review_artifact(self, *, project_id: str, artifact_path: str, status: str,
                        comment: str = "", task_id: str | None = None, run_id: str | None = None,
                        thread_id: str | None = None, version: int = 1,
                        metadata: dict[str, Any] | None = None,
                        review_id: str | None = None) -> dict[str, Any]:
        if status not in {"pending", "accepted", "rejected", "needs_changes", "restored"}:
            raise ValueError("无效的产物审阅状态")
        now, review_id = time.time(), review_id or uuid.uuid4().hex
        with self._lock, self._connect() as conn:
            previous = conn.execute(
                "SELECT metadata_json FROM artifact_reviews WHERE project_id = ? AND artifact_path = ? AND version = ?",
                (project_id, artifact_path, int(version)),
            ).fetchone()
            prior_metadata = self._json_value(previous[0]) if previous is not None else {}
            merged_metadata = {**prior_metadata, **(metadata or {})}
            gates = merged_metadata.get("quality_gates")
            gate_failed = merged_metadata.get("quality_gate_status") == "failed" or (
                isinstance(gates, list) and any(isinstance(g, dict) and g.get("passed") is False for g in gates)
            )
            if status == "accepted" and gate_failed:
                raise ValueError("Citation/Doc/复现门禁未通过，产物不能标记为 accepted")
            conn.execute("INSERT INTO artifact_reviews(id, project_id, artifact_path, task_id, run_id, thread_id, status, version, comment, metadata_json, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(project_id, artifact_path, version) DO UPDATE SET status=excluded.status, comment=excluded.comment, metadata_json=excluded.metadata_json, updated_at=excluded.updated_at", (review_id, project_id, artifact_path, task_id, run_id, thread_id, status, int(version), comment, json.dumps(merged_metadata, ensure_ascii=False), now, now))
            row = conn.execute("SELECT * FROM artifact_reviews WHERE project_id = ? AND artifact_path = ? AND version = ?", (project_id, artifact_path, int(version))).fetchone()
        return self._decode_research_row(row) or {}

    def list_artifact_reviews(self, project_id: str, *, status: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        query = "SELECT * FROM artifact_reviews WHERE project_id = ?"
        args: list[Any] = [project_id]
        if status:
            query += " AND status = ?"
            args.append(status)
        query += " ORDER BY updated_at DESC LIMIT ?"
        args.append(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(query, args).fetchall()
        return [self._decode_research_row(row) or {} for row in rows]

    def get_artifact_review(self, review_id: str, project_id: str) -> dict[str, Any] | None:
        """Return one review while enforcing project isolation at the query boundary."""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM artifact_reviews WHERE id = ? AND project_id = ?",
                (str(review_id), str(project_id)),
            ).fetchone()
        return self._decode_research_row(row)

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
                        decoded = self._json_value(item.pop(key))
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
        target = Path(output_dir).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            return []
        if not target.is_dir():
            return []
        gate_report: dict[str, Any] = {}
        report_path = target / "gates_report.json"
        if report_path.is_file():
            try:
                decoded = json.loads(report_path.read_text(encoding="utf-8"))
                if isinstance(decoded, dict):
                    gate_report = decoded
            except (OSError, json.JSONDecodeError):
                gate_report = {}
        candidates: list[tuple[str, dict[str, Any]]] = []
        ignored = {".ra", ".git", "__pycache__"}
        capped = max(1, min(int(max_files), 1000))
        # 工程债：有界惰性遍历替代 sorted(rglob) 全量物化；文件哈希在事务外完成。
        for path in target.rglob("*"):
            if len(candidates) >= capped:
                break
            if not path.is_file() or any(part in ignored or part.startswith(".") for part in path.relative_to(root).parts):
                continue
            rel = path.relative_to(root).as_posix()
            digest = self.file_sha256(path)
            if digest is None:
                continue
            metadata: dict[str, Any] = {
                "sha256": digest,
                "size": path.stat().st_size,
                "artifact_type": path.suffix.lower().lstrip(".") or "file",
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
        with self.transaction() as conn:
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

    def create_research_item(
        self, *, project_id: str, kind: str, title: str, body: str = "",
        status: str = "open", metadata: dict[str, Any] | None = None,
        item_id: str | None = None,
    ) -> dict[str, Any]:
        if kind not in {"question", "hypothesis", "objective", "note"}:
            raise ValueError("kind must be question, hypothesis, objective, or note")
        now, item_id = time.time(), item_id or uuid.uuid4().hex
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO research_items(id, project_id, kind, title, body, status, metadata_json, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (item_id, project_id, kind, title.strip(), body, status,
                 json.dumps(metadata or {}, ensure_ascii=False), now, now),
            )
            row = conn.execute("SELECT * FROM research_items WHERE id = ?", (item_id,)).fetchone()
        return self._decode_research_row(row) or {}

    def list_research_items(self, project_id: str, *, kind: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        query = "SELECT * FROM research_items WHERE project_id = ?"
        args: list[Any] = [project_id]
        if kind:
            query += " AND kind = ?"
            args.append(kind)
        query += " ORDER BY updated_at DESC LIMIT ?"
        args.append(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(query, args).fetchall()
        return [self._decode_research_row(row) or {} for row in rows]

    def update_research_item(
        self,
        item_id: str,
        *,
        project_id: str | None = None,
        title: str | None = None,
        body: str | None = None,
        status: str | None = None,
        kind: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if kind is not None and kind not in {"question", "hypothesis", "objective", "note"}:
            raise ValueError("kind must be question, hypothesis, objective, or note")
        if title is not None and not str(title).strip():
            raise ValueError("title 不能为空")
        fields = ["updated_at = ?", "version = version + 1"]
        values: list[Any] = [time.time()]
        if title is not None:
            fields.append("title = ?")
            values.append(str(title).strip())
        for field, value in (("body", body), ("status", status), ("kind", kind)):
            if value is not None:
                fields.append(f"{field} = ?")
                values.append(value)
        if metadata is not None:
            fields.append("metadata_json = ?")
            values.append(json.dumps(metadata, ensure_ascii=False))
        where = "id = ?"
        values.append(item_id)
        if project_id is not None:
            where += " AND project_id = ?"
            values.append(project_id)
        with self._lock, self._connect() as conn:
            cursor = conn.execute(f"UPDATE research_items SET {', '.join(fields)} WHERE {where}", values)
            if cursor.rowcount == 0:
                return None
            row = conn.execute(f"SELECT * FROM research_items WHERE {where}", values[-2:] if project_id is not None else [item_id]).fetchone()
        return self._decode_research_row(row)

    def delete_research_item(self, item_id: str, *, project_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM research_items WHERE id = ? AND project_id = ?",
                (item_id, project_id),
            )
            return cursor.rowcount > 0

    def create_claim(self, *, project_id: str, text: str, status: str = "proposed",
                     confidence: float | None = None, metadata: dict[str, Any] | None = None,
                     claim_id: str | None = None) -> dict[str, Any]:
        now, claim_id = time.time(), claim_id or uuid.uuid4().hex
        if confidence is not None and not 0 <= float(confidence) <= 1:
            raise ValueError("confidence must be between 0 and 1")
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO claims(id, project_id, text, status, confidence, metadata_json, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                (claim_id, project_id, text.strip(), status, confidence, json.dumps(metadata or {}, ensure_ascii=False), now, now),
            )
            row = conn.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone()
        return self._decode_research_row(row) or {}

    def list_claims(self, project_id: str, *, limit: int = 200) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM claims WHERE project_id = ? ORDER BY updated_at DESC LIMIT ?", (project_id, limit)).fetchall()
            links = conn.execute(
                "SELECT el.claim_id, el.evidence_id, el.relation, el.strength FROM evidence_links el "
                "JOIN claims c ON c.id = el.claim_id WHERE c.project_id = ? ORDER BY el.created_at", (project_id,),
            ).fetchall()
        grouped: dict[str, list[dict[str, Any]]] = {}
        for link in links:
            grouped.setdefault(str(link["claim_id"]), []).append({"evidence_id": link["evidence_id"], "relation": link["relation"], "strength": link["strength"]})
        result = []
        for row in rows:
            item = self._decode_research_row(row) or {}
            item["evidence_links"] = grouped.get(str(item.get("id") or ""), [])
            result.append(item)
        return result

    def create_evidence(self, *, project_id: str, source_id: str | None = None,
                        source_anchor: str = "", excerpt: str = "", artifact_path: str | None = None,
                        kind: str = "source", metadata: dict[str, Any] | None = None,
                        evidence_id: str | None = None) -> dict[str, Any]:
        now, evidence_id = time.time(), evidence_id or uuid.uuid4().hex
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO evidence(id, project_id, source_id, source_anchor, excerpt, artifact_path, kind, metadata_json, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (evidence_id, project_id, source_id, source_anchor, excerpt, artifact_path, kind, json.dumps(metadata or {}, ensure_ascii=False), now, now),
            )
            row = conn.execute("SELECT * FROM evidence WHERE id = ?", (evidence_id,)).fetchone()
        return self._decode_research_row(row) or {}

    def list_evidence(self, project_id: str, *, claim_id: str | None = None, limit: int = 300) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        query = "SELECT e.* FROM evidence e WHERE e.project_id = ?"
        args: list[Any] = [project_id]
        if claim_id:
            query += " AND EXISTS (SELECT 1 FROM evidence_links l WHERE l.evidence_id = e.id AND l.claim_id = ?)"
            args.append(claim_id)
        query += " ORDER BY e.updated_at DESC LIMIT ?"
        args.append(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(query, args).fetchall()
        return [self._decode_research_row(row) or {} for row in rows]

    def update_evidence(
        self,
        evidence_id: str,
        *,
        project_id: str,
        source_id: str | None = None,
        source_anchor: str | None = None,
        excerpt: str | None = None,
        artifact_path: str | None = None,
        kind: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        fields = ["updated_at = ?"]
        values: list[Any] = [time.time()]
        for field, value in (
            ("source_id", source_id),
            ("source_anchor", source_anchor),
            ("excerpt", excerpt),
            ("artifact_path", artifact_path),
            ("kind", kind),
        ):
            if value is not None:
                fields.append(f"{field} = ?")
                values.append(value)
        if metadata is not None:
            fields.append("metadata_json = ?")
            values.append(json.dumps(metadata, ensure_ascii=False))
        values.extend([evidence_id, project_id])
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                f"UPDATE evidence SET {', '.join(fields)} WHERE id = ? AND project_id = ?",
                values,
            )
            if cursor.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT * FROM evidence WHERE id = ? AND project_id = ?",
                (evidence_id, project_id),
            ).fetchone()
        return self._decode_research_row(row)

    def delete_evidence(self, evidence_id: str, *, project_id: str) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM evidence WHERE id = ? AND project_id = ?",
                (evidence_id, project_id),
            ).fetchone()
            if row is None:
                return False
            conn.execute("DELETE FROM evidence_links WHERE evidence_id = ?", (evidence_id,))
            cursor = conn.execute(
                "DELETE FROM evidence WHERE id = ? AND project_id = ?",
                (evidence_id, project_id),
            )
            return cursor.rowcount > 0

    def mark_source_stale(self, *, project_id: str, source_id: str, reason: str = "资料已删除或发生变化") -> dict[str, int]:
        """Invalidate claims backed by a changed source and leave an auditable quality trail."""
        with self._lock, self._connect() as conn:
            claim_rows = conn.execute(
                "SELECT DISTINCT c.id FROM claims c JOIN evidence_links l ON l.claim_id = c.id "
                "JOIN evidence e ON e.id = l.evidence_id WHERE c.project_id = ? AND e.source_id = ?",
                (project_id, source_id),
            ).fetchall()
            evidence_count = int(conn.execute(
                "SELECT COUNT(*) FROM evidence WHERE project_id = ? AND source_id = ?",
                (project_id, source_id),
            ).fetchone()[0])
        for row in claim_rows:
            self.create_quality_item(
                project_id=project_id, object_type="claim", object_id=str(row[0]),
                gate="source_integrity", severity="warning", status="open",
                message=reason, details={"source_id": source_id},
            )
        return {"claims": len(claim_rows), "evidence": evidence_count}

    def link_evidence(self, *, project_id: str, claim_id: str, evidence_id: str,
                      relation: str = "supports", strength: float | None = None) -> dict[str, Any]:
        now = time.time()
        with self._lock, self._connect() as conn:
            valid = conn.execute(
                "SELECT (SELECT project_id FROM claims WHERE id = ?) AS claim_project, (SELECT project_id FROM evidence WHERE id = ?) AS evidence_project",
                (claim_id, evidence_id),
            ).fetchone()
            if valid is None or valid["claim_project"] != project_id or valid["evidence_project"] != project_id:
                raise ValueError("claim/evidence 不属于当前项目")
            conn.execute(
                "INSERT OR REPLACE INTO evidence_links(claim_id, evidence_id, relation, strength, created_at) VALUES(?, ?, ?, ?, ?)",
                (claim_id, evidence_id, relation, strength, now),
            )
        return {"claim_id": claim_id, "evidence_id": evidence_id, "relation": relation, "strength": strength, "created_at": now}

    def unlink_evidence(
        self,
        *,
        project_id: str,
        claim_id: str,
        evidence_id: str,
        relation: str | None = None,
    ) -> bool:
        with self._lock, self._connect() as conn:
            valid = conn.execute(
                "SELECT (SELECT project_id FROM claims WHERE id = ?) AS claim_project, "
                "(SELECT project_id FROM evidence WHERE id = ?) AS evidence_project",
                (claim_id, evidence_id),
            ).fetchone()
            if valid is None or valid["claim_project"] != project_id or valid["evidence_project"] != project_id:
                return False
            if relation is not None:
                cursor = conn.execute(
                    "DELETE FROM evidence_links WHERE claim_id = ? AND evidence_id = ? AND relation = ?",
                    (claim_id, evidence_id, relation),
                )
            else:
                cursor = conn.execute(
                    "DELETE FROM evidence_links WHERE claim_id = ? AND evidence_id = ?",
                    (claim_id, evidence_id),
                )
            return cursor.rowcount > 0

    def create_decision(self, *, project_id: str, title: str, rationale: str = "", status: str = "active",
                        metadata: dict[str, Any] | None = None, decision_id: str | None = None) -> dict[str, Any]:
        now, decision_id = time.time(), decision_id or uuid.uuid4().hex
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO decisions(id, project_id, title, rationale, status, metadata_json, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                (decision_id, project_id, title.strip(), rationale, status, json.dumps(metadata or {}, ensure_ascii=False), now, now),
            )
            row = conn.execute("SELECT * FROM decisions WHERE id = ?", (decision_id,)).fetchone()
        return self._decode_research_row(row) or {}

    def list_decisions(self, project_id: str, *, limit: int = 200) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM decisions WHERE project_id = ? ORDER BY updated_at DESC LIMIT ?", (project_id, limit)).fetchall()
        return [self._decode_research_row(row) or {} for row in rows]

    def update_decision(
        self,
        decision_id: str,
        *,
        project_id: str,
        title: str | None = None,
        rationale: str | None = None,
        status: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if title is not None and not str(title).strip():
            raise ValueError("title 不能为空")
        fields = ["updated_at = ?"]
        values: list[Any] = [time.time()]
        if title is not None:
            fields.append("title = ?")
            values.append(str(title).strip())
        for field, value in (("rationale", rationale), ("status", status)):
            if value is not None:
                fields.append(f"{field} = ?")
                values.append(value)
        if metadata is not None:
            fields.append("metadata_json = ?")
            values.append(json.dumps(metadata, ensure_ascii=False))
        values.extend([decision_id, project_id])
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                f"UPDATE decisions SET {', '.join(fields)} WHERE id = ? AND project_id = ?",
                values,
            )
            if cursor.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT * FROM decisions WHERE id = ? AND project_id = ?",
                (decision_id, project_id),
            ).fetchone()
        return self._decode_research_row(row)

    def delete_decision(self, decision_id: str, *, project_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM decisions WHERE id = ? AND project_id = ?",
                (decision_id, project_id),
            )
            return cursor.rowcount > 0

    def create_rebuttal_comment(
        self,
        *,
        project_id: str,
        comment: str,
        reviewer: str = "R1",
        severity: str = "Major",
        status: str = "open",
        linked_claim_id: str = "",
        change_summary: str = "",
        response: str = "",
        metadata: dict[str, Any] | None = None,
        comment_id: str | None = None,
    ) -> dict[str, Any]:
        """Create a point-by-point rebuttal comment persisted in SQLite."""
        cleaned_comment = str(comment or "").strip()
        if not cleaned_comment:
            raise ValueError("comment 不能为空")
        if severity not in {"Major", "Minor"}:
            raise ValueError("severity 必须是 Major 或 Minor")
        if status not in {"open", "addressed", "verified"}:
            raise ValueError("status 必须是 open、addressed 或 verified")
        now, comment_id = time.time(), comment_id or uuid.uuid4().hex
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO rebuttal_comments("
                "id, project_id, reviewer, severity, status, comment, linked_claim_id, "
                "change_summary, response, metadata_json, created_at, updated_at"
                ") VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    comment_id,
                    project_id,
                    str(reviewer or "R1").strip() or "R1",
                    severity,
                    status,
                    cleaned_comment,
                    str(linked_claim_id or "").strip(),
                    str(change_summary or ""),
                    str(response or ""),
                    json.dumps(metadata or {}, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM rebuttal_comments WHERE id = ?",
                (comment_id,),
            ).fetchone()
        return self._decode_research_row(row) or {}

    def list_rebuttal_comments(self, project_id: str, *, limit: int = 200) -> list[dict[str, Any]]:
        """List rebuttal comments for a project ordered by most recently updated."""
        limit = max(1, min(int(limit), 1000))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM rebuttal_comments WHERE project_id = ? ORDER BY updated_at DESC LIMIT ?",
                (project_id, limit),
            ).fetchall()
        return [self._decode_research_row(row) or {} for row in rows]

    def update_rebuttal_comment(
        self,
        comment_id: str,
        *,
        project_id: str,
        reviewer: str | None = None,
        severity: str | None = None,
        status: str | None = None,
        comment: str | None = None,
        linked_claim_id: str | None = None,
        change_summary: str | None = None,
        response: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Update fields on an existing rebuttal comment."""
        if comment is not None and not str(comment).strip():
            raise ValueError("comment 不能为空")
        if severity is not None and severity not in {"Major", "Minor"}:
            raise ValueError("severity 必须是 Major 或 Minor")
        if status is not None and status not in {"open", "addressed", "verified"}:
            raise ValueError("status 必须是 open、addressed 或 verified")
        fields = ["updated_at = ?"]
        values: list[Any] = [time.time()]
        if reviewer is not None:
            fields.append("reviewer = ?")
            values.append(str(reviewer).strip() or "R1")
        if comment is not None:
            fields.append("comment = ?")
            values.append(str(comment).strip())
        if linked_claim_id is not None:
            fields.append("linked_claim_id = ?")
            values.append(str(linked_claim_id).strip())
        for field, value in (
            ("severity", severity),
            ("status", status),
            ("change_summary", change_summary),
            ("response", response),
        ):
            if value is not None:
                fields.append(f"{field} = ?")
                values.append(value)
        if metadata is not None:
            fields.append("metadata_json = ?")
            values.append(json.dumps(metadata, ensure_ascii=False))
        values.extend([comment_id, project_id])
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                f"UPDATE rebuttal_comments SET {', '.join(fields)} WHERE id = ? AND project_id = ?",
                values,
            )
            if cursor.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT * FROM rebuttal_comments WHERE id = ? AND project_id = ?",
                (comment_id, project_id),
            ).fetchone()
        return self._decode_research_row(row)

    def delete_rebuttal_comment(self, comment_id: str, *, project_id: str) -> bool:
        """Delete a rebuttal comment by id within a project."""
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM rebuttal_comments WHERE id = ? AND project_id = ?",
                (comment_id, project_id),
            )
            return cursor.rowcount > 0

    def create_research_run(self, *, project_id: str, task_id: str | None = None, workflow_id: str | None = None,
                            inputs: dict[str, Any] | None = None, environment: dict[str, Any] | None = None,
                            run_id: str | None = None) -> dict[str, Any]:
        now, run_id = time.time(), run_id or uuid.uuid4().hex
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO research_runs(id, project_id, task_id, workflow_id, status, inputs_json, environment_json, started_at, created_at) VALUES(?, ?, ?, ?, 'running', ?, ?, ?, ?)",
                (run_id, project_id, task_id, workflow_id, json.dumps(inputs or {}, ensure_ascii=False), json.dumps(environment or {}, ensure_ascii=False), now, now),
            )
            row = conn.execute("SELECT * FROM research_runs WHERE id = ?", (run_id,)).fetchone()
        return self._decode_research_row(row) or {}

    def finish_research_run(self, run_id: str, *, status: str, outputs: dict[str, Any] | None = None) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE research_runs SET status = ?, outputs_json = ?, finished_at = ? WHERE id = ?", (status, json.dumps(outputs or {}, ensure_ascii=False), time.time(), run_id))
            row = conn.execute("SELECT * FROM research_runs WHERE id = ?", (run_id,)).fetchone()
        return self._decode_research_row(row)

    def list_research_runs(self, project_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM research_runs WHERE project_id = ? ORDER BY started_at DESC LIMIT ?", (project_id, limit)).fetchall()
        return [self._decode_research_row(row) or {} for row in rows]

    def create_analysis_run(self, *, project_id: str, script_path: str | None = None,
                            inputs: dict[str, Any] | None = None, parameters: dict[str, Any] | None = None,
                            environment: dict[str, Any] | None = None, research_run_id: str | None = None,
                            task_id: str | None = None, run_id: str | None = None) -> dict[str, Any]:
        now, run_id = time.time(), run_id or uuid.uuid4().hex
        script_hash = self.file_sha256(script_path) if script_path else None
        with self._lock, self._connect() as conn:
            conn.execute("INSERT INTO analysis_runs(id, project_id, research_run_id, task_id, script_path, script_sha256, inputs_json, parameters_json, environment_json, started_at, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (run_id, project_id, research_run_id, task_id, script_path, script_hash, json.dumps(inputs or {}, ensure_ascii=False), json.dumps(parameters or {}, ensure_ascii=False), json.dumps(environment or {}, ensure_ascii=False), now, now))
            row = conn.execute("SELECT * FROM analysis_runs WHERE id = ?", (run_id,)).fetchone()
        return self._decode_research_row(row) or {}

    def finish_analysis_run(self, run_id: str, *, status: str, outputs: dict[str, Any] | None = None,
                            stdout: str = "", stderr: str = "", exit_code: int | None = None) -> dict[str, Any] | None:
        if status not in {"complete", "failed", "cancelled", "interrupted"}:
            raise ValueError("无效的分析运行状态")
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE analysis_runs SET status=?, outputs_json=?, stdout_preview=?, stderr_preview=?, exit_code=?, finished_at=? WHERE id = ?", (status, json.dumps(outputs or {}, ensure_ascii=False), stdout[-8000:], stderr[-8000:], exit_code, time.time(), run_id))
            row = conn.execute("SELECT * FROM analysis_runs WHERE id = ?", (run_id,)).fetchone()
        return self._decode_research_row(row)

    def list_analysis_runs(self, project_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM analysis_runs WHERE project_id = ? ORDER BY started_at DESC LIMIT ?", (project_id, limit)).fetchall()
        result = []
        for row in rows:
            result.append(self._decode_research_row(row) or {})
        return result

    def add_provenance_edge(self, *, project_id: str, from_type: str, from_id: str, to_type: str, to_id: str,
                            relation: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        edge_id = uuid.uuid4().hex
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO provenance_edges(id, project_id, from_type, from_id, to_type, to_id, relation, metadata_json, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(project_id, from_type, from_id, to_type, to_id, relation) DO UPDATE SET metadata_json = excluded.metadata_json",
                (edge_id, project_id, from_type, from_id, to_type, to_id, relation, json.dumps(metadata or {}, ensure_ascii=False), now),
            )
            row = conn.execute("SELECT * FROM provenance_edges WHERE project_id = ? AND from_type = ? AND from_id = ? AND to_type = ? AND to_id = ? AND relation = ?", (project_id, from_type, from_id, to_type, to_id, relation)).fetchone()
        return self._decode_research_row(row) or {}

    def list_provenance(self, project_id: str, *, object_type: str | None = None, object_id: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 2000))
        query = "SELECT * FROM provenance_edges WHERE project_id = ?"
        args: list[Any] = [project_id]
        if object_type and object_id:
            query += " AND ((from_type = ? AND from_id = ?) OR (to_type = ? AND to_id = ?))"
            args.extend([object_type, object_id, object_type, object_id])
        query += " ORDER BY created_at DESC LIMIT ?"
        args.append(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(query, args).fetchall()
        return [self._decode_research_row(row) or {} for row in rows]

    def research_overview(self, project_id: str) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            counts = {}
            for table in ("research_items", "claims", "evidence", "decisions", "research_runs", "provenance_edges"):
                counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table} WHERE project_id = ?", (project_id,)).fetchone()[0])
            uncovered = int(conn.execute(
                "SELECT COUNT(*) FROM claims c WHERE c.project_id = ? AND NOT EXISTS (SELECT 1 FROM evidence_links l WHERE l.claim_id = c.id AND l.relation = 'supports')",
                (project_id,),
            ).fetchone()[0])
        return {"counts": counts, "uncovered_claims": uncovered}

    def research_quality_report(self, project_id: str) -> dict[str, Any]:
        """Cheap, deterministic quality gate for incremental research work."""
        with self._lock, self._connect() as conn:
            claims = int(conn.execute("SELECT COUNT(*) FROM claims WHERE project_id = ?", (project_id,)).fetchone()[0])
            supported = int(conn.execute("SELECT COUNT(DISTINCT c.id) FROM claims c JOIN evidence_links l ON l.claim_id = c.id AND l.relation = 'supports' WHERE c.project_id = ?", (project_id,)).fetchone()[0])
            contradicted = int(conn.execute("SELECT COUNT(DISTINCT c.id) FROM claims c JOIN evidence_links l ON l.claim_id = c.id AND l.relation = 'contradicts' WHERE c.project_id = ?", (project_id,)).fetchone()[0])
            conflicted = int(conn.execute(
                "SELECT COUNT(*) FROM (SELECT c.id FROM claims c JOIN evidence_links l ON l.claim_id=c.id "
                "WHERE c.project_id=? GROUP BY c.id HAVING SUM(CASE WHEN l.relation='supports' THEN 1 ELSE 0 END)>0 "
                "AND SUM(CASE WHEN l.relation='contradicts' THEN 1 ELSE 0 END)>0)", (project_id,),
            ).fetchone()[0])
            orphan_evidence = int(conn.execute("SELECT COUNT(*) FROM evidence e WHERE e.project_id = ? AND NOT EXISTS (SELECT 1 FROM evidence_links l WHERE l.evidence_id = e.id)", (project_id,)).fetchone()[0])
            # 只统计「最近一次成功运行之后」的失败：历史任意一次网络抖动/用户取消
            # 不应让综合写作门禁永久为 False（RA-CORE-14 毒化缺陷）。
            # 主执行链路目前不写 research_runs；无 research_runs 记录时回退聚合
            # tasks / agent_runs 真实状态，避免 failed_runs 与 ready_for_synthesis 失真。
            failed_runs = 0
            for table_name, time_expr in (
                ("research_runs", "started_at"),
                ("tasks", "COALESCE(started_at, created_at)"),
                ("agent_runs", "COALESCE(started_at, created_at)"),
            ):
                row_count = int(conn.execute(
                    f"SELECT COUNT(*) FROM {table_name} WHERE project_id = ?",
                    (project_id,),
                ).fetchone()[0])
                if row_count == 0:
                    continue
                last_ok = conn.execute(
                    f"SELECT MAX({time_expr}) FROM {table_name} "
                    "WHERE project_id = ? AND status = 'complete'",
                    (project_id,),
                ).fetchone()[0]
                if last_ok is None:
                    failed_runs = int(conn.execute(
                        f"SELECT COUNT(*) FROM {table_name} WHERE project_id = ? "
                        "AND status IN ('failed', 'interrupted')",
                        (project_id,),
                    ).fetchone()[0])
                else:
                    failed_runs = int(conn.execute(
                        f"SELECT COUNT(*) FROM {table_name} WHERE project_id = ? "
                        f"AND status IN ('failed', 'interrupted') AND {time_expr} > ?",
                        (project_id, float(last_ok)),
                    ).fetchone()[0])
                break
            stale_evidence = int(conn.execute(
                "SELECT COUNT(*) FROM evidence e WHERE e.project_id=? AND (json_extract(e.metadata_json, '$.stale') = 1 "
                "OR EXISTS (SELECT 1 FROM quality_items q WHERE q.project_id=? AND q.object_type='claim' "
                "AND q.gate='source_integrity' AND q.status='open' AND EXISTS (SELECT 1 FROM evidence_links l WHERE l.claim_id=q.object_id AND l.evidence_id=e.id)))",
                (project_id, project_id),
            ).fetchone()[0])
        uncovered = max(0, claims - supported)
        return {
            "claims": {"total": claims, "supported": supported, "contradicted": contradicted, "conflicted": conflicted, "uncovered": uncovered},
            "orphan_evidence": orphan_evidence,
            "stale_evidence": stale_evidence,
            "failed_runs": failed_runs,
            "ready_for_synthesis": claims > 0 and uncovered == 0 and conflicted == 0 and stale_evidence == 0 and failed_runs == 0,
        }

    def evidence_matrix(self, project_id: str, *, limit: int = 300) -> dict[str, Any]:
        """Return claims and evidence as a UI-friendly auditable matrix."""
        claims = self.list_claims(project_id, limit=limit)
        evidence = self.list_evidence(project_id, limit=limit)
        evidence_by_id = {item["id"]: item for item in evidence}
        rows: list[dict[str, Any]] = []
        for claim in claims:
            cells: list[dict[str, Any]] = []
            for link in claim.get("evidence_links", []):
                source = evidence_by_id.get(link["evidence_id"])
                if source is not None:
                    cells.append({**link, "evidence": source})
            rows.append({"claim": {k: v for k, v in claim.items() if k != "evidence_links"}, "cells": cells})
        return {
            "rows": rows,
            "unlinked_evidence": [item for item in evidence if not any(item["id"] == cell["evidence_id"] for row in rows for cell in row["cells"])],
            "summary": self.research_quality_report(project_id),
        }

    def update_claim(
        self,
        claim_id: str,
        *,
        project_id: str,
        status: str | None = None,
        confidence: float | None = None,
        text: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        fields = ["updated_at = ?"]
        values: list[Any] = [time.time()]
        if status is not None:
            fields.append("status = ?")
            values.append(status)
        if confidence is not None:
            if not 0 <= float(confidence) <= 1:
                raise ValueError("confidence must be between 0 and 1")
            fields.append("confidence = ?")
            values.append(float(confidence))
        if text is not None:
            if not str(text).strip():
                raise ValueError("text 不能为空")
            fields.append("text = ?")
            values.append(str(text).strip())
        if metadata is not None:
            fields.append("metadata_json = ?")
            values.append(json.dumps(metadata, ensure_ascii=False))
        values.extend([claim_id, project_id])
        with self._lock, self._connect() as conn:
            cursor = conn.execute(f"UPDATE claims SET {', '.join(fields)} WHERE id = ? AND project_id = ?", values)
            if cursor.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM claims WHERE id = ? AND project_id = ?", (claim_id, project_id)).fetchone()
        return self._decode_research_row(row)

    def delete_claim(self, claim_id: str, *, project_id: str) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM claims WHERE id = ? AND project_id = ?",
                (claim_id, project_id),
            ).fetchone()
            if row is None:
                return False
            conn.execute("DELETE FROM evidence_links WHERE claim_id = ?", (claim_id,))
            cursor = conn.execute(
                "DELETE FROM claims WHERE id = ? AND project_id = ?",
                (claim_id, project_id),
            )
            return cursor.rowcount > 0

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
