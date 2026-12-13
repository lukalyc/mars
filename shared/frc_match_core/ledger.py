"""Async SQLite ledger tracking ingested source files and per-target sync states."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite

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


class TransferLedger:
    """SQLite persistence preventing duplicate pulls and tracking per-target delivery."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    async def init(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.db_path) as db:
            await db.executescript(_SCHEMA_SQL)
            await db.commit()

    async def is_ingested(self, source_id: str, original_name: str, size_bytes: int) -> bool:
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                """
                SELECT 1 FROM ingested_files
                WHERE source_id = ? AND original_name = ? AND size_bytes = ?
                LIMIT 1
                """,
                (source_id, original_name, size_bytes),
            ) as cursor:
                row = await cursor.fetchone()
                return row is not None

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
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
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
            await db.commit()

    async def is_synced(
        self,
        bundle_id: str,
        relative_path: str,
        target: str,
        sha256: str,
    ) -> bool:
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                """
                SELECT status, sha256 FROM sync_records
                WHERE bundle_id = ? AND relative_path = ? AND target = ?
                LIMIT 1
                """,
                (bundle_id, relative_path, target),
            ) as cursor:
                row = await cursor.fetchone()
                if row is None:
                    return False
                status, recorded_hash = row
                return status == "complete" and recorded_hash == sha256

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
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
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
            await db.commit()

    async def get_sync_status(
        self, bundle_id: str, relative_path: str, target: str
    ) -> SyncStatus | None:
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                """
                SELECT status FROM sync_records
                WHERE bundle_id = ? AND relative_path = ? AND target = ?
                LIMIT 1
                """,
                (bundle_id, relative_path, target),
            ) as cursor:
                row = await cursor.fetchone()
                return row[0] if row else None

    async def reassign_bundle_records(self, old_bundle_id: str, new_bundle_id: str) -> None:
        """Update ledger references when a provisional bundle merges into an FMS match bundle."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "UPDATE ingested_files SET bundle_id = ? WHERE bundle_id = ?",
                (new_bundle_id, old_bundle_id),
            )
            await db.execute(
                "UPDATE OR IGNORE sync_records SET bundle_id = ? WHERE bundle_id = ?",
                (new_bundle_id, old_bundle_id),
            )
            await db.commit()

    async def move_file_records(
        self,
        src_bundle_id: str,
        src_relative_path: str,
        dst_bundle_id: str,
        dst_relative_path: str,
    ) -> None:
        """Update ledger references when a single file is moved between bundles."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                UPDATE ingested_files
                SET bundle_id = ?, relative_path = ?
                WHERE bundle_id = ? AND relative_path = ?
                """,
                (dst_bundle_id, dst_relative_path, src_bundle_id, src_relative_path),
            )
            await db.execute(
                """
                DELETE FROM sync_records
                WHERE bundle_id = ? AND relative_path = ?
                """,
                (src_bundle_id, src_relative_path),
            )
            await db.commit()

    async def delete_bundle_records(self, bundle_id: str) -> None:
        """Remove sync_records for a deleted bundle."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("DELETE FROM sync_records WHERE bundle_id = ?", (bundle_id,))
            await db.commit()

    async def record_edit(self, op: BundleEditOp) -> bool:
        """Insert a BundleEditOp into edit_log if not already present. Returns True if inserted."""
        op_json = op.model_dump_json()
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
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
            await db.commit()
            return cursor.rowcount > 0

    async def has_edit(self, op_id: str) -> bool:
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                "SELECT 1 FROM edit_log WHERE op_id = ? LIMIT 1", (op_id,)
            ) as cursor:
                return (await cursor.fetchone()) is not None

    async def list_edits(self, limit: int = 500) -> list[BundleEditOp]:
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                "SELECT op_json FROM edit_log ORDER BY created_at ASC LIMIT ?",
                (limit,),
            ) as cursor:
                rows = await cursor.fetchall()
        ops: list[BundleEditOp] = []
        for (raw_json,) in rows:
            try:
                ops.append(BundleEditOp.model_validate_json(raw_json))
            except Exception:
                continue
        return ops

    async def is_bundle_superseded(self, bundle_id: str) -> bool:
        """Return True if a bundle was reassigned or deleted in edit_log."""
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                """
                SELECT 1 FROM edit_log
                WHERE src_bundle_id = ? AND op_type IN ('reassign_bundle', 'delete_bundle')
                LIMIT 1
                """,
                (bundle_id,),
            ) as cursor:
                return (await cursor.fetchone()) is not None

    async def is_file_moved_or_deleted(
        self, bundle_id: str, relative_path: str, sha256: str
    ) -> bool:
        """Return True if a specific file in a bundle was moved or deleted."""
        norm_rel = relative_path.replace("\\", "/")
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                """
                SELECT 1 FROM edit_log
                WHERE src_bundle_id = ?
                  AND op_type IN ('move_file', 'delete_file', 'reassign_bundle', 'delete_bundle')
                  AND (
                    op_type IN ('reassign_bundle', 'delete_bundle')
                    OR src_relative_path = ?
                    OR (file_sha256 IS NOT NULL AND file_sha256 = ?)
                  )
                LIMIT 1
                """,
                (bundle_id, norm_rel, sha256),
            ) as cursor:
                return (await cursor.fetchone()) is not None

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
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute("SELECT COUNT(*) FROM ingested_files") as cursor:
                row = await cursor.fetchone()
                ingested_count = int(row[0]) if row else 0

            sync_counts: dict[str, dict[str, int]] = {}
            async with db.execute(
                "SELECT target, status, COUNT(*) FROM sync_records GROUP BY target, status"
            ) as cursor:
                async for target, status, count in cursor:
                    sync_counts.setdefault(str(target), {})[str(status)] = int(count)

            recent_errors: list[dict[str, Any]] = []
            async with db.execute(
                """
                SELECT bundle_id, relative_path, target, attempts, last_error, updated_at
                FROM sync_records
                WHERE status = 'failed'
                ORDER BY updated_at DESC
                LIMIT 20
                """
            ) as cursor:
                async for bid, rel, target, attempts, last_err, updated_at in cursor:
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
