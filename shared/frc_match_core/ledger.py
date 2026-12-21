"""Async SQLite ledger tracking ingested source files and per-target sync states."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import weakref
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import BundleEditOp, MatchManifest, SyncStatus

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ingested_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL,
    original_name TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    mtime_epoch REAL NOT NULL,
    sha256 TEXT NOT NULL,
    bundle_id TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    UNIQUE(source_id, original_name, size_bytes)
);

CREATE TABLE IF NOT EXISTS sync_records (
    bundle_id TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    target TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (bundle_id, relative_path, target)
);

CREATE TABLE IF NOT EXISTS edit_log (
    op_id TEXT PRIMARY KEY,
    origin TEXT NOT NULL,
    created_at TEXT NOT NULL,
    op_type TEXT NOT NULL,
    src_bundle_id TEXT NOT NULL,
    src_relative_path TEXT,
    file_sha256 TEXT,
    op_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_edit_log_src ON edit_log (src_bundle_id);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_utc_dt(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            return None
    else:
        dt = value
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _close_conn_quietly(conn: sqlite3.Connection) -> None:
    try:
        conn.close()
    except Exception:
        pass


class TransferLedger:
    """SQLite persistence preventing duplicate pulls and tracking per-target delivery."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.Lock()
        self._finalizer: weakref.finalize | None = None

    def _get_conn_sync(self) -> sqlite3.Connection:
        if self._conn is None:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.executescript(_SCHEMA_SQL)
            conn.commit()
            self._conn = conn
            self._finalizer = weakref.finalize(self, _close_conn_quietly, conn)
        return self._conn

    def _close_sync(self) -> None:
        with self._lock:
            if self._conn is not None:
                if self._finalizer is not None:
                    self._finalizer.detach()
                    self._finalizer = None
                _close_conn_quietly(self._conn)
                self._conn = None

    async def close(self) -> None:
        await asyncio.to_thread(self._close_sync)

    async def init(self) -> None:
        def _init() -> None:
            with self._lock:
                self._get_conn_sync()

        await asyncio.to_thread(_init)

    async def is_ingested(self, source_id: str, original_name: str, size_bytes: int) -> bool:
        def _query() -> bool:
            with self._lock:
                db = self._get_conn_sync()
                row = db.execute(
                    """
                    SELECT 1 FROM ingested_files
                    WHERE source_id = ? AND original_name = ? AND size_bytes = ?
                    LIMIT 1
                    """,
                    (source_id, original_name, size_bytes),
                ).fetchone()
                return row is not None

        return await asyncio.to_thread(_query)

    async def is_ingested_by_name(self, source_id: str, original_name: str) -> bool:
        def _query() -> bool:
            with self._lock:
                db = self._get_conn_sync()
                row = db.execute(
                    """
                    SELECT 1 FROM ingested_files
                    WHERE source_id = ? AND original_name = ?
                    LIMIT 1
                    """,
                    (source_id, original_name),
                ).fetchone()
                return row is not None

        return await asyncio.to_thread(_query)

    async def get_ingested_record(
        self, source_id: str, original_name: str, size_bytes: int
    ) -> dict[str, Any] | None:
        def _query() -> dict[str, Any] | None:
            with self._lock:
                db = self._get_conn_sync()
                row = db.execute(
                    """
                    SELECT source_id, original_name, size_bytes, sha256, bundle_id, relative_path
                    FROM ingested_files
                    WHERE source_id = ? AND original_name = ? AND size_bytes = ?
                    LIMIT 1
                    """,
                    (source_id, original_name, size_bytes),
                ).fetchone()
                if row is None:
                    return None
                return {
                    "source_id": row[0],
                    "original_name": row[1],
                    "size_bytes": row[2],
                    "sha256": row[3],
                    "bundle_id": row[4],
                    "relative_path": row[5],
                }

        return await asyncio.to_thread(_query)

    async def get_ingested_by_sha256(self, sha256: str) -> dict[str, Any] | None:
        normalized = (sha256 or "").strip().lower()
        if not normalized:
            return None

        def _query() -> dict[str, Any] | None:
            with self._lock:
                db = self._get_conn_sync()
                row = db.execute(
                    """
                    SELECT source_id, original_name, size_bytes, sha256, bundle_id, relative_path
                    FROM ingested_files
                    WHERE lower(sha256) = ?
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (normalized,),
                ).fetchone()
                if row is None:
                    return None
                return {
                    "source_id": row[0],
                    "original_name": row[1],
                    "size_bytes": row[2],
                    "sha256": row[3],
                    "bundle_id": row[4],
                    "relative_path": row[5],
                }

        return await asyncio.to_thread(_query)

    async def mark_ingested(
        self,
        *,
        source_id: str,
        original_name: str,
        size_bytes: int,
        mtime_epoch: float,
        sha256: str,
        bundle_id: str,
        relative_path: str,
    ) -> None:
        def _write() -> None:
            with self._lock:
                db = self._get_conn_sync()
                db.execute(
                    """
                    INSERT INTO ingested_files (
                        source_id, original_name, size_bytes, mtime_epoch,
                        sha256, bundle_id, relative_path, ingested_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source_id, original_name, size_bytes) DO UPDATE SET
                        mtime_epoch = excluded.mtime_epoch,
                        sha256 = excluded.sha256,
                        bundle_id = excluded.bundle_id,
                        relative_path = excluded.relative_path,
                        ingested_at = excluded.ingested_at
                    """,
                    (
                        source_id,
                        original_name,
                        size_bytes,
                        mtime_epoch,
                        sha256,
                        bundle_id,
                        relative_path,
                        _now_iso(),
                    ),
                )
                db.commit()

        await asyncio.to_thread(_write)

    async def is_synced(
        self,
        bundle_id: str,
        relative_path: str,
        target: str,
        sha256: str,
    ) -> bool:
        def _query() -> bool:
            with self._lock:
                db = self._get_conn_sync()
                row = db.execute(
                    """
                    SELECT status, sha256 FROM sync_records
                    WHERE bundle_id = ? AND relative_path = ? AND target = ?
                    LIMIT 1
                    """,
                    (bundle_id, relative_path, target),
                ).fetchone()
                if row is None:
                    return False
                status, recorded_hash = row
                return status == "complete" and recorded_hash == sha256

        return await asyncio.to_thread(_query)

    async def mark_sync_status(
        self,
        *,
        bundle_id: str,
        relative_path: str,
        target: str,
        sha256: str,
        status: SyncStatus,
        last_error: str | None = None,
        increment_attempts: bool = False,
    ) -> None:
        attempt_delta = 1 if increment_attempts else 0

        def _write() -> None:
            with self._lock:
                db = self._get_conn_sync()
                db.execute(
                    """
                    INSERT INTO sync_records (
                        bundle_id, relative_path, target, sha256, status,
                        attempts, last_error, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(bundle_id, relative_path, target) DO UPDATE SET
                        sha256 = excluded.sha256,
                        status = excluded.status,
                        attempts = sync_records.attempts + ?,
                        last_error = excluded.last_error,
                        updated_at = excluded.updated_at
                    """,
                    (
                        bundle_id,
                        relative_path,
                        target,
                        sha256,
                        status,
                        attempt_delta,
                        last_error,
                        _now_iso(),
                        attempt_delta,
                    ),
                )
                db.commit()

        await asyncio.to_thread(_write)

    async def get_sync_status(
        self, bundle_id: str, relative_path: str, target: str
    ) -> SyncStatus | None:
        def _query() -> SyncStatus | None:
            with self._lock:
                db = self._get_conn_sync()
                row = db.execute(
                    """
                    SELECT status FROM sync_records
                    WHERE bundle_id = ? AND relative_path = ? AND target = ?
                    LIMIT 1
                    """,
                    (bundle_id, relative_path, target),
                ).fetchone()
                return row[0] if row else None

        return await asyncio.to_thread(_query)

    async def reassign_bundle_records(self, old_bundle_id: str, new_bundle_id: str) -> None:
        """Update ledger references when a provisional bundle merges into an FMS match bundle."""

        def _write() -> None:
            with self._lock:
                db = self._get_conn_sync()
                db.execute(
                    "UPDATE ingested_files SET bundle_id = ? WHERE bundle_id = ?",
                    (new_bundle_id, old_bundle_id),
                )
                db.execute(
                    "UPDATE OR IGNORE sync_records SET bundle_id = ? WHERE bundle_id = ?",
                    (new_bundle_id, old_bundle_id),
                )
                if old_bundle_id != new_bundle_id:
                    db.execute(
                        "DELETE FROM sync_records WHERE bundle_id = ?",
                        (old_bundle_id,),
                    )
                db.commit()

        await asyncio.to_thread(_write)

    async def move_file_records(
        self,
        src_bundle_id: str,
        src_relative_path: str,
        dst_bundle_id: str,
        dst_relative_path: str,
    ) -> None:
        """Update ledger references when a single file is moved between bundles."""

        def _write() -> None:
            with self._lock:
                db = self._get_conn_sync()
                db.execute(
                    """
                    UPDATE ingested_files
                    SET bundle_id = ?, relative_path = ?
                    WHERE bundle_id = ? AND relative_path = ?
                    """,
                    (dst_bundle_id, dst_relative_path, src_bundle_id, src_relative_path),
                )
                db.execute(
                    """
                    DELETE FROM sync_records
                    WHERE bundle_id = ? AND relative_path = ?
                    """,
                    (src_bundle_id, src_relative_path),
                )
                db.commit()

        await asyncio.to_thread(_write)

    async def delete_bundle_records(self, bundle_id: str) -> None:
        """Remove sync_records for a deleted bundle."""

        def _write() -> None:
            with self._lock:
                db = self._get_conn_sync()
                db.execute("DELETE FROM sync_records WHERE bundle_id = ?", (bundle_id,))
                db.commit()

        await asyncio.to_thread(_write)

    async def delete_file_records(
        self,
        bundle_id: str,
        relative_path: str,
        *,
        target: str | None = None,
    ) -> None:
        """Remove sync_records for a deleted file while preserving ingested_files dedup."""
        norm_rel = relative_path.replace("\\", "/")

        def _write() -> None:
            with self._lock:
                db = self._get_conn_sync()
                if target is not None:
                    db.execute(
                        """
                        DELETE FROM sync_records
                        WHERE bundle_id = ? AND relative_path = ? AND target = ?
                        """,
                        (bundle_id, norm_rel, target),
                    )
                else:
                    db.execute(
                        """
                        DELETE FROM sync_records
                        WHERE bundle_id = ? AND relative_path = ?
                        """,
                        (bundle_id, norm_rel),
                    )
                db.commit()

        await asyncio.to_thread(_write)

    async def has_any_synced(self, bundle_id: str, target: str) -> bool:
        """Return True iff at least one record for bundle_id and target reached 'complete'."""

        def _query() -> bool:
            with self._lock:
                db = self._get_conn_sync()
                row = db.execute(
                    """
                    SELECT 1 FROM sync_records
                    WHERE bundle_id = ? AND target = ? AND status = 'complete'
                    LIMIT 1
                    """,
                    (bundle_id, target),
                ).fetchone()
                return row is not None

        return await asyncio.to_thread(_query)

    async def record_edit(self, op: BundleEditOp) -> bool:
        """Insert a BundleEditOp into edit_log if not already present. Returns True if inserted."""
        op_json = op.model_dump_json()

        def _write() -> bool:
            with self._lock:
                db = self._get_conn_sync()
                cursor = db.execute(
                    """
                    INSERT OR IGNORE INTO edit_log (
                        op_id, origin, created_at, op_type,
                        src_bundle_id, src_relative_path, file_sha256, op_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        op.op_id,
                        op.origin,
                        op.created_at.isoformat(),
                        op.op_type,
                        op.src_bundle_id,
                        op.src_relative_path,
                        op.file_sha256,
                        op_json,
                    ),
                )
                db.commit()
                return cursor.rowcount > 0

        return await asyncio.to_thread(_write)

    async def has_edit(self, op_id: str) -> bool:
        def _query() -> bool:
            with self._lock:
                db = self._get_conn_sync()
                row = db.execute(
                    "SELECT 1 FROM edit_log WHERE op_id = ? LIMIT 1", (op_id,)
                ).fetchone()
                return row is not None

        return await asyncio.to_thread(_query)

    async def list_edits(
        self,
        limit: int | None = None,
        *,
        origin: str | None = None,
        since: datetime | str | None = None,
    ) -> list[BundleEditOp]:
        since_dt = _parse_utc_dt(since)

        def _query() -> list[tuple[str]]:
            with self._lock:
                db = self._get_conn_sync()
                clauses: list[str] = []
                params: list[Any] = []
                if origin is not None:
                    clauses.append("origin = ?")
                    params.append(origin)
                where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
                sql = f"SELECT op_json FROM edit_log {where} ORDER BY created_at ASC"
                return db.execute(sql, tuple(params)).fetchall()

        rows = await asyncio.to_thread(_query)
        ops: list[BundleEditOp] = []
        for (raw_json,) in rows:
            try:
                op = BundleEditOp.model_validate_json(raw_json)
            except Exception:
                continue
            if since_dt is not None:
                op_dt = _parse_utc_dt(op.created_at)
                if op_dt is None or op_dt <= since_dt:
                    continue
            ops.append(op)
        ops.sort(
            key=lambda o: _parse_utc_dt(o.created_at)
            or datetime.min.replace(tzinfo=timezone.utc)
        )
        if limit is not None:
            if limit <= 0:
                return []
            if len(ops) > limit:
                ops = ops[-limit:]
        return ops

    async def is_bundle_superseded(
        self,
        bundle_id: str,
        *,
        bundle_updated_at: datetime | str | None = None,
    ) -> bool:
        """Return True if a bundle was reassigned or deleted at/after ``bundle_updated_at``."""
        target_dt = _parse_utc_dt(bundle_updated_at)

        def _query() -> list[tuple[str]]:
            with self._lock:
                db = self._get_conn_sync()
                return db.execute(
                    """
                    SELECT created_at FROM edit_log
                    WHERE src_bundle_id = ? AND op_type IN ('reassign_bundle', 'delete_bundle')
                    """,
                    (bundle_id,),
                ).fetchall()

        rows = await asyncio.to_thread(_query)
        if not rows:
            return False
        if target_dt is None:
            return True
        for (created_at_raw,) in rows:
            edit_dt = _parse_utc_dt(created_at_raw)
            if edit_dt is None or edit_dt >= target_dt:
                return True
        return False

    async def is_file_moved_or_deleted(
        self,
        bundle_id: str,
        relative_path: str,
        sha256: str,
        *,
        ingested_at: datetime | str | None = None,
        bundle_updated_at: datetime | str | None = None,
    ) -> bool:
        """Return True if a specific file in a bundle was moved or deleted at/after its timestamp."""
        norm_rel = relative_path.replace("\\", "/")
        ingested_dt = _parse_utc_dt(ingested_at)
        bundle_dt = _parse_utc_dt(bundle_updated_at)

        def _query() -> list[tuple[str, str]]:
            with self._lock:
                db = self._get_conn_sync()
                return db.execute(
                    """
                    SELECT op_type, created_at FROM edit_log
                    WHERE src_bundle_id = ?
                      AND op_type IN ('move_file', 'delete_file', 'reassign_bundle', 'delete_bundle')
                      AND (
                        op_type IN ('reassign_bundle', 'delete_bundle')
                        OR src_relative_path = ?
                        OR (file_sha256 IS NOT NULL AND file_sha256 = ?)
                      )
                    """,
                    (bundle_id, norm_rel, sha256),
                ).fetchall()

        rows = await asyncio.to_thread(_query)
        if not rows:
            return False
        if ingested_dt is not None and bundle_dt is not None:
            bundle_ref_dt: datetime | None = max(ingested_dt, bundle_dt)
        else:
            bundle_ref_dt = bundle_dt if bundle_dt is not None else ingested_dt
        for op_type, created_at_raw in rows:
            edit_dt = _parse_utc_dt(created_at_raw)
            ref_dt = (
                bundle_ref_dt
                if op_type in ("reassign_bundle", "delete_bundle")
                else ingested_dt
            )
            if ref_dt is None:
                return True
            if edit_dt is None or edit_dt >= ref_dt:
                return True
        return False

    async def list_unsynced_for_target(
        self, target: str, manifests: list[MatchManifest]
    ) -> list[tuple[MatchManifest, str]]:
        """Return `(manifest, relative_path)` pairs not yet marked complete with matching sha256."""
        pending: list[tuple[MatchManifest, str]] = []
        for manifest in manifests:
            for entry in manifest.files:
                synced = await self.is_synced(
                    manifest.bundle_id, entry.relative_path, target, entry.sha256
                )
                if not synced:
                    pending.append((manifest, entry.relative_path))
        return pending

    async def summary(self) -> dict[str, Any]:
        """Return counts and recent sync errors for diagnostics bundles."""
        if not self.db_path.is_file():
            return {"ingested_count": 0, "sync_counts": {}, "recent_errors": []}

        def _query() -> dict[str, Any]:
            with self._lock:
                db = self._get_conn_sync()
                row = db.execute("SELECT COUNT(*) FROM ingested_files").fetchone()
                ingested_count = int(row[0]) if row else 0

                sync_counts: dict[str, dict[str, int]] = {}
                for target, status, count in db.execute(
                    "SELECT target, status, COUNT(*) FROM sync_records GROUP BY target, status"
                ):
                    sync_counts.setdefault(str(target), {})[str(status)] = int(count)

                recent_errors: list[dict[str, Any]] = []
                for bid, rel, target, attempts, last_err, updated_at in db.execute(
                    """
                    SELECT bundle_id, relative_path, target, attempts, last_error, updated_at
                    FROM sync_records
                    WHERE status = 'failed'
                    ORDER BY updated_at DESC
                    LIMIT 20
                    """
                ):
                    recent_errors.append(
                        {
                            "bundle_id": bid,
                            "relative_path": rel,
                            "target": target,
                            "attempts": int(attempts),
                            "last_error": last_err,
                            "updated_at": updated_at,
                        }
                    )

                return {
                    "ingested_count": ingested_count,
                    "sync_counts": sync_counts,
                    "recent_errors": recent_errors,
                }

        return await asyncio.to_thread(_query)
