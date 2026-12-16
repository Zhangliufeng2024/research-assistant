"""Read-only synchronization from a local Zotero data directory into SourceStore.

To avoid SQLite file-lock conflicts with a running Zotero desktop application,
``zotero.sqlite`` (along with any ``-wal`` / ``-shm`` sidecar files) is copied
to a temporary directory before querying.
"""

from __future__ import annotations

import logging
import re
import shutil
import sqlite3
import tempfile
import uuid
from collections.abc import Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..core import safe_resolve

if TYPE_CHECKING:
    from .sources import SourceStore

logger = logging.getLogger(__name__)

_NON_DOCUMENT_ITEM_TYPES = frozenset({"attachment", "note", "annotation"})
_PDF_MAGIC = b"%PDF-"


def resolve_zotero_data_dir(data_dir: str | Path | None = None) -> Path:
    """Resolve the local Zotero data directory (defaults to ``~/Zotero``)."""
    if data_dir is None or not str(data_dir).strip():
        return Path.home() / "Zotero"
    return Path(str(data_dir).strip()).expanduser()


def _zotero_db_path(data_dir: Path) -> Path:
    db_path = data_dir / "zotero.sqlite"
    if not db_path.is_file():
        raise FileNotFoundError(f"Zotero database not found: {db_path}")
    return db_path


@contextmanager
def _open_zotero_readonly_copy(data_dir: Path):
    """Copy ``zotero.sqlite`` via SQLite online backup API to a temp directory and open it safely."""
    db_path = _zotero_db_path(data_dir)
    with tempfile.TemporaryDirectory(prefix="ra_zotero_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        tmp_db = tmp_root / "zotero.sqlite"
        dst_conn = sqlite3.connect(str(tmp_db), timeout=15.0)
        try:
            src_uri = f"{db_path.resolve().as_uri()}?mode=ro"
            try:
                src_conn = sqlite3.connect(src_uri, uri=True, timeout=5.0)
                try:
                    src_conn.backup(dst_conn)
                finally:
                    src_conn.close()
            except sqlite3.Error as exc:
                logger.debug(
                    "SQLite read-only URI backup failed (%s), falling back to immutable/copy",
                    exc,
                )
                dst_conn.close()
                wal_sidecar = db_path.with_name(db_path.name + "-wal")
                has_nonempty_wal = wal_sidecar.is_file() and wal_sidecar.stat().st_size > 0
                backed_up = False
                if not has_nonempty_wal:
                    try:
                        dst_conn = sqlite3.connect(str(tmp_db), timeout=15.0)
                        imm_uri = f"{db_path.resolve().as_uri()}?immutable=1"
                        src_conn = sqlite3.connect(imm_uri, uri=True, timeout=5.0)
                        try:
                            src_conn.backup(dst_conn)
                            backed_up = True
                        finally:
                            src_conn.close()
                    except sqlite3.Error:
                        dst_conn.close()
                if not backed_up:
                    for fname in ("zotero.sqlite", "zotero.sqlite-wal", "zotero.sqlite-shm"):
                        (tmp_root / fname).unlink(missing_ok=True)
                    shutil.copy2(db_path, tmp_db)
                    for suffix in ("-wal", "-shm"):
                        sidecar = db_path.with_name(db_path.name + suffix)
                        if sidecar.is_file():
                            shutil.copy2(sidecar, tmp_root / sidecar.name)
                    dst_conn = sqlite3.connect(str(tmp_db), timeout=15.0)
            dst_conn.row_factory = sqlite3.Row
            yield dst_conn
        finally:
            dst_conn.close()


def _safe_filename(name: str, fallback: str = "zotero_item") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return (cleaned or fallback)[:120]


def _extract_year(raw_date: str) -> int | None:
    m = re.search(r"\b(1[6-9]\d{2}|20\d{2}|21\d{2})\b", str(raw_date or ""))
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
    return None


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def list_zotero_collections(data_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """List collections in a local Zotero SQLite database (read-only copy)."""
    resolved_dir = resolve_zotero_data_dir(data_dir)
    with _open_zotero_readonly_copy(resolved_dir) as conn:
        if not _table_exists(conn, "collections"):
            return []
        has_deleted_col = _table_exists(conn, "deletedCollections")
        has_deleted_items = _table_exists(conn, "deletedItems")
        has_col_items = _table_exists(conn, "collectionItems")

        deleted_col_clause = (
            "WHERE c.collectionID NOT IN (SELECT collectionID FROM deletedCollections)"
            if has_deleted_col
            else ""
        )
        rows = conn.execute(
            f"""
            SELECT c.collectionID AS id,
                   c.collectionName AS name,
                   c.parentCollectionID AS parent_id
            FROM collections c
            {deleted_col_clause}
            ORDER BY c.collectionName COLLATE NOCASE ASC
            """
        ).fetchall()

        counts: dict[int, int] = {}
        if has_col_items:
            del_item_sql = (
                "WHERE ci.itemID NOT IN (SELECT itemID FROM deletedItems)"
                if has_deleted_items
                else ""
            )
            for crow in conn.execute(
                f"""
                SELECT ci.collectionID AS cid, COUNT(DISTINCT ci.itemID) AS cnt
                FROM collectionItems ci
                {del_item_sql}
                GROUP BY ci.collectionID
                """
            ).fetchall():
                counts[int(crow["cid"])] = int(crow["cnt"])

        return [
            {
                "id": int(row["id"]),
                "name": str(row["name"]),
                "parent_id": int(row["parent_id"]) if row["parent_id"] is not None else None,
                "item_count": counts.get(int(row["id"]), 0),
            }
            for row in rows
        ]


def _has_pdf_magic(path: Path) -> bool:
    """Return True iff *path* is a readable regular file starting with ``%PDF-``."""
    try:
        if not path.is_file():
            return False
        with path.open("rb") as fh:
            return fh.read(len(_PDF_MAGIC)) == _PDF_MAGIC
    except OSError:
        return False


def _is_valid_attachment_key(attachment_key: str) -> bool:
    """Validate a Zotero storage attachment key is a single safe path segment."""
    key = str(attachment_key or "").strip()
    if not key or "\x00" in key:
        return False
    if "/" in key or "\\" in key or ":" in key:
        return False
    if key in {".", ".."} or ".." in Path(key).parts:
        return False
    return True


def _has_parent_traversal(raw: str) -> bool:
    """Return True when *raw* contains NUL bytes or any ``..`` path component."""
    if "\x00" in raw:
        return True
    return ".." in re.split(r"[/\\]", raw)


def _resolve_within_roots(candidate: Path, roots: Sequence[Path]) -> Path | None:
    """Return the resolved path if *candidate* stays inside any directory in *roots*."""
    for root in roots:
        try:
            return safe_resolve(candidate, root)
        except (ValueError, OSError):
            continue
    return None


def _resolve_attachment_pdf(
    data_dir: Path,
    attachment_key: str,
    raw_path: str | None,
    *,
    allowed_linked_dirs: Sequence[str | Path] | None = None,
) -> Path | None:
    """Resolve a Zotero PDF attachment safely under ``storage/`` or allowed linked dirs."""
    path_str = str(raw_path or "").strip()
    data_root = data_dir.resolve()
    storage_root = (data_root / "storage").resolve()

    if path_str.startswith("storage:"):
        if not _is_valid_attachment_key(attachment_key):
            logger.warning("Rejected unsafe Zotero attachment_key: %r", attachment_key)
            return None
        raw_rel = path_str[len("storage:") :]
        if _has_parent_traversal(raw_rel):
            logger.warning("Rejected Zotero storage traversal path: %r", path_str)
            return None
        rel = raw_rel.lstrip("/\\")
        if rel:
            rel_path = Path(rel)
            if rel_path.is_absolute() or rel_path.drive:
                logger.warning("Rejected absolute Zotero storage relative path: %r", path_str)
                return None
            try:
                resolved = safe_resolve(storage_root / attachment_key / rel_path, storage_root)
            except (ValueError, OSError):
                logger.warning("Rejected Zotero storage path escaping storage root: %r", path_str)
                return None
            if not resolved.is_relative_to(storage_root):
                return None
            if resolved.is_file():
                if not _has_pdf_magic(resolved):
                    logger.warning("Rejected non-PDF Zotero attachment (missing %%PDF- header): %s", resolved)
                    return None
                return resolved
        try:
            folder = safe_resolve(storage_root / attachment_key, storage_root)
        except (ValueError, OSError):
            logger.warning("Rejected Zotero storage folder escaping storage root: %r", attachment_key)
            return None
        if folder.is_dir():
            for pdf in sorted(folder.glob("*.pdf")):
                try:
                    resolved_pdf = safe_resolve(pdf, storage_root)
                except (ValueError, OSError):
                    continue
                if resolved_pdf.is_relative_to(storage_root) and _has_pdf_magic(resolved_pdf):
                    return resolved_pdf
        return None

    if path_str:
        if "\x00" in path_str:
            logger.warning("Rejected Zotero linked attachment containing NUL byte")
            return None
        allowed_roots: list[Path] = [data_root]
        for extra in allowed_linked_dirs or ():
            if str(extra).strip():
                allowed_roots.append(Path(str(extra)).expanduser().resolve())
        cand = Path(path_str).expanduser()
        if not cand.is_absolute():
            if _has_parent_traversal(path_str):
                logger.warning("Rejected Zotero linked traversal path: %r", path_str)
                return None
            cand = data_root / cand
        linked_resolved = _resolve_within_roots(cand, allowed_roots)
        if linked_resolved is None:
            logger.warning(
                "Blocked unauthorized Zotero linked attachment outside allowed directories: %r",
                path_str,
            )
            return None
        if linked_resolved.is_file() and linked_resolved.suffix.lower() == ".pdf" and _has_pdf_magic(linked_resolved):
            return linked_resolved
        return None

    if attachment_key:
        if not _is_valid_attachment_key(attachment_key):
            logger.warning("Rejected unsafe Zotero attachment_key: %r", attachment_key)
            return None
        try:
            folder = safe_resolve(storage_root / attachment_key, storage_root)
        except (ValueError, OSError):
            return None
        if folder.is_dir():
            for pdf in sorted(folder.glob("*.pdf")):
                try:
                    resolved_pdf = safe_resolve(pdf, storage_root)
                except (ValueError, OSError):
                    continue
                if resolved_pdf.is_relative_to(storage_root) and _has_pdf_magic(resolved_pdf):
                    return resolved_pdf
    return None


def _fetch_zotero_items(
    conn: sqlite3.Connection,
    data_dir: Path,
    *,
    collection_name: str | None = None,
    limit: int = 50,
    allowed_linked_dirs: Sequence[str | Path] | None = None,
) -> list[dict[str, Any]]:
    """Query bibliographic items, metadata, tags, notes, and PDF attachments."""
    limit = max(1, min(int(limit), 500))
    has_deleted_items = _table_exists(conn, "deletedItems")
    has_item_types = _table_exists(conn, "itemTypes")

    collection_id: int | None = None
    if collection_name is not None and str(collection_name).strip():
        target_name = str(collection_name).strip()
        col_rows = conn.execute(
            "SELECT collectionID, collectionName FROM collections WHERE lower(collectionName) = lower(?)",
            (target_name,),
        ).fetchall()
        if not col_rows:
            raise ValueError(f"Zotero collection not found: {target_name}")
        collection_id = int(col_rows[0]["collectionID"])

    where_clauses: list[str] = []
    params: list[Any] = []
    if has_deleted_items:
        where_clauses.append("i.itemID NOT IN (SELECT itemID FROM deletedItems)")
    if has_item_types:
        where_clauses.append(
            "COALESCE(it.typeName, '') NOT IN ('attachment', 'note', 'annotation')"
        )
    if collection_id is not None:
        where_clauses.append(
            "i.itemID IN (SELECT itemID FROM collectionItems WHERE collectionID = ?)"
        )
        params.append(collection_id)

    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
    join_type = "LEFT JOIN itemTypes it ON it.itemTypeID = i.itemTypeID" if has_item_types else ""
    type_col = "COALESCE(it.typeName, 'document') AS item_type" if has_item_types else "'document' AS item_type"

    item_rows = conn.execute(
        f"""
        SELECT i.itemID AS item_id, i.key AS item_key, {type_col}
        FROM items i
        {join_type}
        {where_sql}
        ORDER BY i.dateModified DESC, i.itemID DESC
        LIMIT ?
        """,
        (*params, limit),
    ).fetchall()

    if not item_rows:
        return []

    item_ids = [int(r["item_id"]) for r in item_rows]
    placeholders = ",".join("?" for _ in item_ids)

    # 1. Field metadata
    fields_by_item: dict[int, dict[str, str]] = {iid: {} for iid in item_ids}
    if _table_exists(conn, "itemData") and _table_exists(conn, "fields") and _table_exists(conn, "itemDataValues"):
        for r in conn.execute(
            f"""
            SELECT idata.itemID AS iid, f.fieldName AS fname, val.value AS fval
            FROM itemData idata
            JOIN fields f ON f.fieldID = idata.fieldID
            JOIN itemDataValues val ON val.valueID = idata.valueID
            WHERE idata.itemID IN ({placeholders})
            """,
            item_ids,
        ).fetchall():
            fields_by_item[int(r["iid"])][str(r["fname"])] = str(r["fval"] or "")

    # 2. Authors / creators
    creators_by_item: dict[int, list[str]] = {iid: [] for iid in item_ids}
    if _table_exists(conn, "itemCreators") and _table_exists(conn, "creators"):
        for r in conn.execute(
            f"""
            SELECT ic.itemID AS iid, c.firstName AS first_name, c.lastName AS last_name, c.fieldMode AS field_mode
            FROM itemCreators ic
            JOIN creators c ON c.creatorID = ic.creatorID
            WHERE ic.itemID IN ({placeholders})
            ORDER BY ic.itemID, ic.orderIndex ASC
            """,
            item_ids,
        ).fetchall():
            first = str(r["first_name"] or "").strip()
            last = str(r["last_name"] or "").strip()
            if r["field_mode"] == 1 or not first:
                full = last or first
            else:
                full = f"{first} {last}".strip()
            if full:
                creators_by_item[int(r["iid"])].append(full)

    # 3. Tags
    tags_by_item: dict[int, list[str]] = {iid: [] for iid in item_ids}
    if _table_exists(conn, "itemTags") and _table_exists(conn, "tags"):
        for r in conn.execute(
            f"""
            SELECT itag.itemID AS iid, t.name AS tag_name
            FROM itemTags itag
            JOIN tags t ON t.tagID = itag.tagID
            WHERE itag.itemID IN ({placeholders})
            ORDER BY t.name ASC
            """,
            item_ids,
        ).fetchall():
            name = str(r["tag_name"] or "").strip()
            if name:
                tags_by_item[int(r["iid"])].append(name)

    # 4. Notes
    notes_by_item: dict[int, list[str]] = {iid: [] for iid in item_ids}
    if _table_exists(conn, "itemNotes"):
        del_note = "AND n.itemID NOT IN (SELECT itemID FROM deletedItems)" if has_deleted_items else ""
        for r in conn.execute(
            f"""
            SELECT n.parentItemID AS pid, n.title AS title, n.note AS note
            FROM itemNotes n
            WHERE n.parentItemID IN ({placeholders}) {del_note}
            """,
            item_ids,
        ).fetchall():
            raw_note = re.sub(r"<[^>]+>", " ", str(r["note"] or ""))
            cleaned_note = re.sub(r"\s+", " ", raw_note).strip()
            if cleaned_note:
                notes_by_item[int(r["pid"])].append(cleaned_note)

    # 5. PDF Attachments
    pdfs_by_item: dict[int, list[Path]] = {iid: [] for iid in item_ids}
    if _table_exists(conn, "itemAttachments"):
        del_att = "AND ia.itemID NOT IN (SELECT itemID FROM deletedItems)" if has_deleted_items else ""
        for r in conn.execute(
            f"""
            SELECT ia.parentItemID AS pid, att.key AS att_key, ia.contentType AS content_type, ia.path AS path
            FROM itemAttachments ia
            JOIN items att ON att.itemID = ia.itemID
            WHERE ia.parentItemID IN ({placeholders}) {del_att}
            """,
            item_ids,
        ).fetchall():
            ctype = str(r["content_type"] or "").lower()
            raw_path = str(r["path"] or "")
            if ctype and ctype != "application/pdf" and not raw_path.lower().endswith(".pdf"):
                continue
            resolved_pdf = _resolve_attachment_pdf(
                data_dir,
                str(r["att_key"] or ""),
                raw_path,
                allowed_linked_dirs=allowed_linked_dirs,
            )
            if resolved_pdf is not None:
                pdfs_by_item[int(r["pid"])].append(resolved_pdf)

    results: list[dict[str, Any]] = []
    for row in item_rows:
        iid = int(row["item_id"])
        f = fields_by_item[iid]
        venue = (
            f.get("publicationTitle")
            or f.get("journalAbbreviation")
            or f.get("proceedingsTitle")
            or f.get("bookTitle")
            or ""
        )
        results.append({
            "item_id": iid,
            "item_key": str(row["item_key"]),
            "item_type": str(row["item_type"]),
            "title": f.get("title") or f"Zotero Item {row['item_key']}",
            "authors": creators_by_item[iid],
            "year": _extract_year(f.get("date", "")),
            "doi": f.get("DOI", "").strip(),
            "journal": venue.strip(),
            "abstract": f.get("abstractNote", "").strip(),
            "url": f.get("url", "").strip(),
            "tags": tags_by_item[iid],
            "notes": notes_by_item[iid],
            "pdf_paths": pdfs_by_item[iid],
        })
    return results


def _build_zotero_note_markdown(item: dict[str, Any]) -> str:
    title = str(item.get("title") or "Untitled").strip()
    authors = ", ".join(item.get("authors") or [])
    year = item.get("year")
    journal = str(item.get("journal") or "").strip()
    doi = str(item.get("doi") or "").strip()
    tags = ", ".join(item.get("tags") or [])
    url = str(item.get("url") or "").strip()
    abstract = str(item.get("abstract") or "").strip()
    notes = item.get("notes") or []

    lines = [f"# {title}", ""]
    meta = [
        ("Authors", authors),
        ("Year", str(year) if year else ""),
        ("Journal", journal),
        ("DOI", doi),
        ("Tags", tags),
        ("URL", url),
        ("Zotero Key", str(item.get("item_key") or "")),
    ]
    for label, val in meta:
        if val:
            lines.append(f"- **{label}**: {val}")
    if abstract:
        lines.extend(["", "## Abstract", "", abstract])
    if notes:
        lines.extend(["", "## Zotero Notes", ""])
        for n in notes:
            lines.append(f"- {n}")
    return "\n".join(lines).strip() + "\n"


def import_zotero_collection(
    data_dir: str | Path | None,
    source_store: SourceStore,
    collection_name: str | None = None,
    limit: int = 50,
    *,
    uploads_dir: str | Path | None = None,
    workspace_root: str | Path | None = None,
    source_type: str = "paper",
    allowed_linked_dirs: Sequence[str | Path] | None = None,
) -> dict[str, Any]:
    """Import items (PDF attachments or metadata notes) from a Zotero library into *source_store*."""
    resolved_dir = resolve_zotero_data_dir(data_dir)
    with _open_zotero_readonly_copy(resolved_dir) as conn:
        items = _fetch_zotero_items(
            conn,
            resolved_dir,
            collection_name=collection_name,
            limit=limit,
            allowed_linked_dirs=allowed_linked_dirs,
        )

    imported: list[dict[str, Any]] = []
    pdf_count = 0
    note_count = 0
    up_dir = Path(uploads_dir) if uploads_dir is not None else None
    ws_root = Path(workspace_root).resolve() if workspace_root is not None else None

    for item in items:
        pdf_paths: list[Path] = [
            p for p in (item.get("pdf_paths") or []) if _has_pdf_magic(p)
        ]
        title = str(item.get("title") or "zotero_item")
        safe_title = _safe_filename(title, fallback=str(item.get("item_key") or "zotero_item"))

        if pdf_paths:
            src_pdf = pdf_paths[0]
            source_id = uuid.uuid4().hex
            target_pdf = src_pdf
            rel_path = ""
            if up_dir is not None:
                up_dir.mkdir(parents=True, exist_ok=True)
                dest_name = f"{source_id}_{_safe_filename(src_pdf.stem, safe_title)}.pdf"
                target_pdf = up_dir / dest_name
                shutil.copy2(src_pdf, target_pdf)
                if ws_root is not None:
                    try:
                        rel_path = target_pdf.resolve().relative_to(ws_root).as_posix()
                    except ValueError:
                        rel_path = ""
            source_row = source_store.ingest_file(
                target_pdf,
                name=src_pdf.name,
                file_rel_path=rel_path,
                source_id=source_id,
                source_type=source_type,
            )
            pdf_count += 1
            imported.append({
                **source_row,
                "zotero_key": item["item_key"],
                "title": title,
                "doi": item["doi"],
                "authors": item["authors"],
                "year": item["year"],
                "journal": item["journal"],
                "tags": item["tags"],
                "has_pdf": True,
            })
        else:
            note_md = _build_zotero_note_markdown(item)
            with tempfile.TemporaryDirectory(prefix="ra_zotero_note_") as tmp_dir:
                tmp_note = Path(tmp_dir) / f"{safe_title}.md"
                tmp_note.write_text(note_md, encoding="utf-8")
                source_row = source_store.ingest_file(
                    tmp_note,
                    name=f"{safe_title}.md",
                    source_type=source_type,
                )
            note_count += 1
            imported.append({
                **source_row,
                "zotero_key": item["item_key"],
                "title": title,
                "doi": item["doi"],
                "authors": item["authors"],
                "year": item["year"],
                "journal": item["journal"],
                "tags": item["tags"],
                "has_pdf": False,
            })

    return {
        "ok": True,
        "data_dir": str(resolved_dir),
        "collection": collection_name,
        "imported_count": len(imported),
        "pdf_count": pdf_count,
        "note_count": note_count,
        "imported": imported,
    }
