"""PlatformStore 科研对象域：决策、审稿回复（Rebuttal）、科研/分析运行与血缘边。

从 store_research.py 拆分（Phase 5 模块化）。
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

from .store_base import StoreMixinBase


class ResearchRebuttalMixin(StoreMixinBase):
    """决策记录、审稿意见逐条回复（Rebuttal）、科研/分析运行与溯源血缘 CRUD。"""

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
