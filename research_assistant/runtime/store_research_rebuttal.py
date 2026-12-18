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
    """审稿意见逐条回复（Rebuttal）与科研/分析运行 CRUD。"""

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

    def create_rebuttal_comments_batch(
        self,
        *,
        project_id: str,
        comments: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Batch-insert rebuttal comments in one transaction (used by review-file import).

        All entries are validated before any write so an invalid row cannot leave a
        partially imported matrix. Returned rows preserve the input order.
        """
        if not comments:
            return []
        now = time.time()
        prepared: list[tuple[Any, ...]] = []
        for raw in comments:
            if not isinstance(raw, dict):
                raise ValueError("comment 不能为空")
            cleaned_comment = str(raw.get("comment") or "").strip()
            if not cleaned_comment:
                raise ValueError("comment 不能为空")
            severity = str(raw.get("severity") or "Major")
            if severity not in {"Major", "Minor"}:
                raise ValueError("severity 必须是 Major 或 Minor")
            status = str(raw.get("status") or "open")
            if status not in {"open", "addressed", "verified"}:
                raise ValueError("status 必须是 open、addressed 或 verified")
            metadata = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
            prepared.append(
                (
                    str(raw.get("id") or uuid.uuid4().hex),
                    project_id,
                    str(raw.get("reviewer") or "R1").strip() or "R1",
                    severity,
                    status,
                    cleaned_comment,
                    str(raw.get("linked_claim_id") or "").strip(),
                    str(raw.get("change_summary") or ""),
                    str(raw.get("response") or ""),
                    json.dumps(metadata, ensure_ascii=False),
                    now,
                    now,
                )
            )
        with self._lock, self._connect() as conn:
            conn.executemany(
                "INSERT INTO rebuttal_comments("
                "id, project_id, reviewer, severity, status, comment, linked_claim_id, "
                "change_summary, response, metadata_json, created_at, updated_at"
                ") VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                prepared,
            )
            placeholders = ",".join("?" for _ in prepared)
            ids = [row[0] for row in prepared]
            rows = conn.execute(
                f"SELECT * FROM rebuttal_comments WHERE id IN ({placeholders})",
                ids,
            ).fetchall()
        decoded: dict[str, dict[str, Any]] = {}
        for row in rows:
            item = self._decode_research_row(row) or {}
            if item.get("id"):
                decoded[str(item["id"])] = item
        return [decoded[comment_id] for comment_id in ids if comment_id in decoded]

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
