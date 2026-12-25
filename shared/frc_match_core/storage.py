"""Atomic file writers, SHA-256 verification, and canonical Match Bundle disk store."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import (
    BundleEditOp,
    BundleFileEntry,
    BundleKind,
    DriveApprovalState,
    MatchManifest,
    SortConfidence,
    SyncState,
    compute_drive_approval,
    utc_now,
)

_MATCH_TYPE_ORDER: dict[str | None, int] = {"P": 0, "Q": 1, "E": 2, None: 3}

MIN_FREE_LOG_BYTES = 1 * 1024 * 1024 * 1024
MIN_FREE_VIDEO_BYTES = 5 * 1024 * 1024 * 1024
WARN_FREE_CART_GB = 15.0
WARN_FREE_PIT_GB = 20.0
WARN_FREE_RECORDER_GB = 10.0


class DiskSpaceError(OSError):
    """Raised when a target volume lacks required free space (errno=ENOSPC)."""

    def __init__(
        self,
        message: str,
        *,
        path: Path | None = None,
        free_bytes: int = 0,
        required_bytes: int = 0,
    ) -> None:
        super().__init__(errno.ENOSPC, message, str(path) if path is not None else None)
        self.path = path
        self.free_bytes = free_bytes
        self.required_bytes = required_bytes


@dataclass(frozen=True, slots=True)
class DiskSpaceCheck:
    """Result of probing free space on the volume hosting a destination path."""

    ok: bool
    free_bytes: int
    total_bytes: int
    required_bytes: int
    min_reserve_bytes: int
    low_warning: bool


def _existing_ancestor(path: Path) -> Path:
    try:
        probe = path.resolve(strict=False)
    except OSError:
        probe = path
    while True:
        try:
            if probe.exists():
                return probe
        except OSError:
            pass
        parent = probe.parent
        if parent == probe:
            return probe
        probe = parent


def check_disk_space(
    path: Path,
    *,
    needed_bytes: int = 0,
    min_free_bytes: int = MIN_FREE_LOG_BYTES,
    warn_free_bytes: int | None = None,
) -> DiskSpaceCheck:
    """Check whether the volume hosting ``path`` meets ``needed_bytes + min_free_bytes``."""
    target = _existing_ancestor(path)
    usage = shutil.disk_usage(target)
    reserve = max(0, int(min_free_bytes))
    required = max(0, int(needed_bytes)) + reserve
    low_warning = (
        warn_free_bytes is not None
        and usage.total > 0
        and usage.free < int(warn_free_bytes)
    )
    return DiskSpaceCheck(
        ok=usage.free >= required,
        free_bytes=int(usage.free),
        total_bytes=int(usage.total),
        required_bytes=required,
        min_reserve_bytes=reserve,
        low_warning=low_warning,
    )


def ensure_disk_space(
    path: Path,
    *,
    needed_bytes: int = 0,
    min_free_bytes: int = MIN_FREE_LOG_BYTES,
    label: str = "disk",
) -> DiskSpaceCheck:
    """Verify free space on ``path``'s volume or raise :class:`DiskSpaceError`."""
    check = check_disk_space(path, needed_bytes=needed_bytes, min_free_bytes=min_free_bytes)
    if not check.ok:
        free_gb = check.free_bytes / (1024**3)
        req_gb = check.required_bytes / (1024**3)
        raise DiskSpaceError(
            f"Not enough free space on {label} ({free_gb:.1f} GB free, need at least {req_gb:.1f} GB).",
            path=path,
            free_bytes=check.free_bytes,
            required_bytes=check.required_bytes,
        )
    return check

# FRC event codes/names are short alphanumerics/underscores/hyphens (e.g. TXHOU, Manor, _UNSORTED).
_EVENT_CODE_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,23}$")
_FORBIDDEN_SEGMENT_CHARS = set('/\\:*?"<>|\x00')
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


_SPECIAL_EVENT_DIRS = frozenset({"UNMATCHED", "_UNSORTED", "_STAGING"})


class UnsafePathError(ValueError):
    """Raised when an untrusted name would resolve outside its intended directory."""


def validate_event_code(code: str) -> str:
    """Return ``code`` if it is a valid FRC event code/name, else raise ``UnsafePathError``."""
    if not isinstance(code, str) or not _EVENT_CODE_RE.match(code):
        raise UnsafePathError(f"Invalid event code: {code!r}")
    return code


def normalize_event_name(raw: str, *, season_year: int | None = None) -> str:
    """Normalize a user-entered event name (e.g. 'Manor' or 'Houston District' -> 'Houston_District')."""
    cleaned = re.sub(r"\s+", "_", (raw or "").strip())
    if season_year is not None:
        prefix = f"{season_year}_"
        if cleaned.startswith(prefix) and len(cleaned) > len(prefix):
            cleaned = cleaned[len(prefix) :]
    return validate_event_code(cleaned)


def safe_path_segment(name: str) -> str:
    """Validate a single untrusted path component (no separators, drive letters, dot-segments,
    trailing spaces/dots, or Windows reserved device names)."""
    if (
        not isinstance(name, str)
        or not name.strip()
        or name != name.rstrip(" .")
        or name in (".", "..")
        or any(ch in _FORBIDDEN_SEGMENT_CHARS for ch in name)
        or any(ord(ch) < 32 for ch in name)
    ):
        raise UnsafePathError(f"Unsafe path component: {name!r}")
    stem = name.split(".", 1)[0].upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        raise UnsafePathError(f"Reserved Windows device name not allowed: {name!r}")
    return name


def safe_join(base: Path, relative: str) -> Path:
    """Join an untrusted ``/``- or ``\\``-separated relative path under ``base``.

    Every component is validated with :func:`safe_path_segment` and the resolved result
    must stay inside ``base``; otherwise ``UnsafePathError`` is raised.
    """
    normalized = str(relative).replace("\\", "/")
    if normalized.startswith("/"):
        raise UnsafePathError(f"Absolute path not allowed: {relative!r}")
    parts = [p for p in normalized.split("/") if p != ""]
    if not parts:
        raise UnsafePathError(f"Empty relative path: {relative!r}")
    for part in parts:
        safe_path_segment(part)
    target = base.joinpath(*parts)
    base_resolved = base.resolve()
    if not target.resolve().is_relative_to(base_resolved):
        raise UnsafePathError(f"Path escapes {base}: {relative!r}")
    return target


def _legacy_safe_match_dir_from_display(display_name: str) -> str:
    """Derive a safe directory segment from a legacy display name (e.g. 'Test 03-29 14:30').

    Traversal sequences and path separators are NOT sanitized so ``safe_path_segment``
    continues to reject malicious paths with ``UnsafePathError``.
    """
    try:
        return safe_path_segment(display_name)
    except UnsafePathError:
        pass
    if (
        not isinstance(display_name, str)
        or not display_name.strip()
        or display_name.strip() in (".", "..")
        or any(ch in "/\\\x00" for ch in display_name)
        or any(ord(ch) < 32 for ch in display_name)
    ):
        return safe_path_segment(display_name)
    cleaned = display_name.strip().replace(":", "-")
    cleaned = re.sub(r"\s+", "_", cleaned)
    cleaned = re.sub(r'[*?"<>|]+', "_", cleaned)
    cleaned = cleaned.rstrip(" .")
    return safe_path_segment(cleaned)


def resolve_edit_op_target_dirs(
    op: BundleEditOp,
    *,
    fallback_season_year: int,
    store: BundleStore | None = None,
) -> tuple[int, str, str, BundleKind]:
    """Resolve safe ``(season_year, event_dir, match_dir, bundle_kind)`` for a ``BundleEditOp``.

    Prefers explicit ``op.target_event_dir`` / ``op.target_match_dir`` when present, preserves
    existing target bundle paths when ``op.target_bundle_id`` already exists locally, handles
    special top-level dirs (``_UNSORTED``, ``_STAGING``, ``UNMATCHED``) without year prefixing,
    and safely falls back for older edit ops that omitted directory fields.
    """
    yr = op.target_season_year or fallback_season_year
    existing_manifest: MatchManifest | None = None
    if store is not None and op.target_bundle_id:
        existing = store.get_bundle(op.target_bundle_id)
        if existing is not None:
            existing_manifest = existing[1]

    if op.target_event_code and op.target_event_code not in _SPECIAL_EVENT_DIRS:
        validate_event_code(op.target_event_code)

    if op.target_event_dir:
        ev_dir = op.target_event_dir
    elif existing_manifest is not None:
        ev_dir = existing_manifest.event_dir
    elif op.target_event_code in _SPECIAL_EVENT_DIRS:
        ev_dir = op.target_event_code
    else:
        ev_dir = f"{yr}_{op.target_event_code}"

    if op.target_match_dir:
        m_dir = op.target_match_dir
    elif existing_manifest is not None:
        m_dir = existing_manifest.match_dir
    elif op.target_match_type and op.target_match_number is not None:
        m_dir = f"{op.target_match_type}{op.target_match_number}"
    else:
        derived_from_id: str | None = None
        prefix = f"{ev_dir}_"
        if op.target_bundle_id and op.target_bundle_id.startswith(prefix):
            candidate = op.target_bundle_id[len(prefix) :]
            try:
                derived_from_id = safe_path_segment(candidate)
            except UnsafePathError:
                derived_from_id = None
        if derived_from_id is not None:
            m_dir = derived_from_id
        else:
            m_dir = _legacy_safe_match_dir_from_display(op.target_display_name or "")

    if op.target_bundle_kind is not None:
        t_kind: BundleKind = op.target_bundle_kind
    elif existing_manifest is not None:
        t_kind = existing_manifest.bundle_kind
    elif op.target_event_code == "_UNSORTED":
        t_kind = "unsorted"
    elif op.target_event_code == "_STAGING":
        t_kind = "staged"
    elif op.target_event_code == "UNMATCHED":
        t_kind = "test"
    else:
        t_kind = "match"

    ev_dir = safe_path_segment(ev_dir)
    m_dir = safe_path_segment(m_dir)
    return yr, ev_dir, m_dir, t_kind


def _replace_with_retry(src: Path, dst: Path, *, attempts: int = 5, delay_s: float = 0.05) -> None:
    """Replace `dst` with `src`, retrying brief Windows AV/indexer PermissionError locks."""
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay_s * (attempt + 1))


def _unique_dest_path(dest_file: Path) -> Path:
    """Return a non-colliding sibling path while keeping compound suffixes (`.txt.gz`) intact."""
    if not dest_file.exists():
        return dest_file
    lower_name = dest_file.name.lower()
    if lower_name.endswith(".txt.gz"):
        base = dest_file.name[:-len(".txt.gz")]
        ext = dest_file.name[-len(".txt.gz"):]
    else:
        base = dest_file.stem
        ext = dest_file.suffix
    counter = 1
    candidate = dest_file.with_name(f"{base}_{counter}{ext}")
    while candidate.exists():
        counter += 1
        candidate = dest_file.with_name(f"{base}_{counter}{ext}")
    return candidate


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Write JSON atomically using a unique temp file, fsync, close, and retry replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{uuid.uuid4().hex[:8]}.tmp"
    serialized = json.dumps(payload, indent=2, default=str)
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(serialized)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        _replace_with_retry(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def compute_file_sha256(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Compute hex SHA-256 of a file on disk."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def cleanup_part_files(root: Path) -> int:
    """Delete stale `.part` and `.tmp` staging files under root."""
    if not root.exists():
        return 0
    removed = 0
    for candidate in root.rglob("*"):
        if candidate.is_file() and (
            candidate.name.startswith(".") and (candidate.name.endswith(".part") or candidate.name.endswith(".tmp"))
        ):
            candidate.unlink(missing_ok=True)
            removed += 1
    return removed


class StreamingAtomicWriter:
    """Stream chunks into a hidden `.part` file with live SHA-256 hashing and atomic promote.

    Supports both `with StreamingAtomicWriter(...) as w:` and `async with ... as w:`.
    """

    def __init__(
        self,
        dest: Path,
        expected_size: int | None = None,
        expected_sha256: str | None = None,
        *,
        allow_larger: bool = False,
    ) -> None:
        self.dest = dest
        self.part_path = dest.parent / f".{dest.name}.{uuid.uuid4().hex[:8]}.part"
        self.expected_size = expected_size
        self.expected_sha256 = expected_sha256
        self.allow_larger = allow_larger
        self._hasher = hashlib.sha256()
        self._bytes_written = 0
        self._handle: Any = None
        self._committed = False
        self.sha256: str = ""

    @property
    def bytes_written(self) -> int:
        return self._bytes_written

    def open(self) -> StreamingAtomicWriter:
        self.dest.parent.mkdir(parents=True, exist_ok=True)
        if self.part_path.exists():
            self.part_path.unlink(missing_ok=True)
        self._handle = open(self.part_path, "wb")
        return self

    def write(self, data: bytes) -> int:
        if self._handle is None:
            raise RuntimeError("StreamingAtomicWriter is not open")
        written = self._handle.write(data)
        self._hasher.update(data)
        self._bytes_written += len(data)
        return written

    def commit(self) -> str:
        if self._handle is None:
            raise RuntimeError("StreamingAtomicWriter is not open")
        self._handle.flush()
        os.fsync(self._handle.fileno())
        self._handle.close()
        self._handle = None

        if self.expected_size is not None:
            size_bad = (
                self._bytes_written < self.expected_size
                if self.allow_larger
                else self._bytes_written != self.expected_size
            )
            if size_bad:
                raise ValueError(
                    f"Size mismatch for {self.dest.name}: wrote {self._bytes_written} bytes, "
                    f"expected {'>= ' if self.allow_larger else ''}{self.expected_size}"
                )

        digest = self._hasher.hexdigest()
        if self.expected_sha256 is not None and digest.lower() != self.expected_sha256.lower():
            raise ValueError(
                f"SHA-256 mismatch for {self.dest.name}: got {digest}, expected {self.expected_sha256}"
            )

        _replace_with_retry(self.part_path, self.dest)
        self.sha256 = digest
        self._committed = True
        return digest

    def abort(self) -> None:
        if self._handle is not None:
            try:
                self._handle.close()
            finally:
                self._handle = None
        if self.part_path.exists():
            self.part_path.unlink(missing_ok=True)

    def __enter__(self) -> StreamingAtomicWriter:
        return self.open()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if exc_type is not None:
            self.abort()
            return
        try:
            if not self._committed:
                self.commit()
        except Exception:
            self.abort()
            raise

    async def __aenter__(self) -> StreamingAtomicWriter:
        return self.open()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.__exit__(exc_type, exc, tb)


class BundleStore:
    """Manages canonical `<root>/<event_dir>/<match_dir>/manifest.json` bundles on disk."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._manifest_cache: dict[Path, tuple[int, int, MatchManifest]] = {}

    def _invalidate_bundle_cache(self, bundle_dir: Path) -> None:
        self._manifest_cache.pop(bundle_dir / "manifest.json", None)

    def bundle_path(self, event_dir: str, match_dir: str) -> Path:
        """Return ``<root>/<event_dir>/<match_dir>``, rejecting names that escape the archive."""
        safe_path_segment(event_dir)
        safe_path_segment(match_dir)
        return safe_join(self.root, f"{event_dir}/{match_dir}")

    def file_path(self, bundle_dir: Path, relative_path: str) -> Path:
        """Resolve a manifest ``relative_path`` inside ``bundle_dir`` (raises ``UnsafePathError``)."""
        return safe_join(bundle_dir, relative_path)

    def load_manifest(self, bundle_dir: Path) -> MatchManifest | None:
        with self._lock:
            manifest_path = bundle_dir / "manifest.json"
            try:
                st = manifest_path.stat()
            except OSError:
                self._manifest_cache.pop(manifest_path, None)
                return None
            cached = self._manifest_cache.get(manifest_path)
            if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                return cached[2].model_copy(deep=True)
            try:
                raw = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
                manifest = MatchManifest.model_validate(raw)
            except Exception:
                self._manifest_cache.pop(manifest_path, None)
                return None
            self._manifest_cache[manifest_path] = (st.st_mtime_ns, st.st_size, manifest)
            return manifest.model_copy(deep=True)

    def save_manifest(self, bundle_dir: Path, manifest: MatchManifest) -> None:
        with self._lock:
            manifest.updated_at = utc_now()
            manifest_path = bundle_dir / "manifest.json"
            atomic_write_json(manifest_path, manifest.model_dump(mode="json"))
            try:
                st = manifest_path.stat()
                self._manifest_cache[manifest_path] = (
                    st.st_mtime_ns,
                    st.st_size,
                    manifest.model_copy(deep=True),
                )
            except OSError:
                self._manifest_cache.pop(manifest_path, None)

    def _iter_bundle_dirs(self) -> list[Path]:
        if not self.root.exists():
            return []
        dirs: list[Path] = []
        try:
            with os.scandir(self.root) as event_it:
                for event_entry in event_it:
                    if not event_entry.is_dir():
                        continue
                    with os.scandir(event_entry.path) as match_it:
                        for match_entry in match_it:
                            if match_entry.is_dir():
                                dirs.append(Path(match_entry.path))
        except OSError:
            return []
        return dirs

    def list_bundles(self) -> list[MatchManifest]:
        """List all valid match bundles under root, sorted newest/numerically."""
        with self._lock:
            manifests: list[MatchManifest] = []
            seen: set[Path] = set()
            for bdir in self._iter_bundle_dirs():
                manifest = self.load_manifest(bdir)
                if manifest is not None:
                    manifests.append(manifest)
                    seen.add(bdir / "manifest.json")
            if self._manifest_cache:
                for stale in [p for p in self._manifest_cache if p not in seen]:
                    self._manifest_cache.pop(stale, None)

            manifests.sort(
                key=lambda m: (
                    m.updated_at.timestamp(),
                    m.season_year,
                    _MATCH_TYPE_ORDER.get(m.match_type, 3),
                    m.match_number or 0,
                ),
                reverse=True,
            )
            return manifests

    def get_bundle(self, bundle_id: str) -> tuple[Path, MatchManifest] | None:
        """Find a bundle by its bundle_id."""
        with self._lock:
            for bdir in self._iter_bundle_dirs():
                manifest = self.load_manifest(bdir)
                if manifest is not None and manifest.bundle_id == bundle_id:
                    return bdir, manifest
            return None

    def ensure_bundle(
        self,
        *,
        event_code: str,
        season_year: int,
        match_type: str | None,
        match_number: int | None,
        display_name: str,
        event_dir: str | None = None,
        match_dir: str | None = None,
        bundle_id: str | None = None,
        bundle_kind: BundleKind | None = None,
        drive_approval: DriveApprovalState | None = None,
        custom_label: str | None = None,
    ) -> tuple[Path, MatchManifest]:
        """Load an existing bundle or initialize a new bundle directory + manifest.json."""
        with self._lock:
            validate_event_code(event_code)
            if event_dir:
                resolved_event_dir = event_dir
            elif event_code in ("UNMATCHED", "_UNSORTED", "_STAGING"):
                resolved_event_dir = event_code
            else:
                resolved_event_dir = f"{season_year}_{event_code}"
            if match_dir:
                resolved_match_dir = match_dir
            elif match_type and match_number is not None:
                resolved_match_dir = f"{match_type}{match_number}"
            else:
                resolved_match_dir = display_name

            resolved_bundle_id = bundle_id or f"{resolved_event_dir}_{resolved_match_dir}"
            bdir = self.bundle_path(resolved_event_dir, resolved_match_dir)
            bdir.mkdir(parents=True, exist_ok=True)

            existing = self.load_manifest(bdir)
            if existing is not None:
                return bdir, existing

            if bundle_kind is not None:
                resolved_kind: BundleKind = bundle_kind
            elif event_code == "_UNSORTED":
                resolved_kind = "unsorted"
            elif event_code == "_STAGING":
                resolved_kind = "staged"
            elif event_code == "UNMATCHED" and resolved_match_dir.startswith(("PROV_", "REVIEW_")):
                resolved_kind = "pending"
            elif event_code == "UNMATCHED":
                resolved_kind = "test"
            else:
                resolved_kind = "match"
            manifest = MatchManifest(
                bundle_id=resolved_bundle_id,
                event_code=event_code,
                season_year=season_year,
                match_type=match_type if match_type in ("P", "Q", "E") else None,  # type: ignore[arg-type]
                match_number=match_number,
                display_name=display_name,
                event_dir=resolved_event_dir,
                match_dir=resolved_match_dir,
                sync_state=SyncState(cart_nvme="complete"),
                bundle_kind=resolved_kind,
                custom_label=custom_label,
            )
            manifest.drive_approval = drive_approval or compute_drive_approval(manifest)
            self.save_manifest(bdir, manifest)
            return bdir, manifest

    def record_file(
        self,
        bundle_dir: Path,
        entry: BundleFileEntry,
        *,
        reset_downstream_sync: bool = True,
        preserve_local_only: bool = True,
        preserve_approval: bool = False,
    ) -> MatchManifest:
        """Append or update a file entry by relative_path without overwriting other files."""
        with self._lock:
            manifest = self.load_manifest(bundle_dir)
            if manifest is None:
                raise FileNotFoundError(f"Missing manifest.json in {bundle_dir}")

            normalized = entry.model_copy(update={"relative_path": entry.relative_path.replace("\\", "/")})
            safe_join(bundle_dir, normalized.relative_path)
            updated = False
            changed = False
            for idx, existing in enumerate(manifest.files):
                if existing.relative_path == normalized.relative_path:
                    if (
                        existing.sha256 != normalized.sha256
                        or existing.size_bytes != normalized.size_bytes
                    ):
                        changed = True
                    manifest.files[idx] = normalized
                    updated = True
                    break
            if not updated:
                manifest.files.append(normalized)
                changed = True

            manifest.sync_state.cart_nvme = "complete"
            prev_approval = manifest.drive_approval
            computed_approval = compute_drive_approval(manifest)
            if manifest.bundle_kind == "staged" or manifest.event_code == "_STAGING":
                manifest.drive_approval = computed_approval
            elif preserve_local_only and prev_approval == "local_only":
                manifest.drive_approval = "local_only"
            elif preserve_approval and prev_approval == "pending_review":
                manifest.drive_approval = "pending_review"
            else:
                manifest.drive_approval = computed_approval
            if reset_downstream_sync and changed:
                if manifest.sync_state.debrief_devices == "complete":
                    manifest.sync_state.debrief_devices = "pending"
                if manifest.sync_state.shuttle_ssd == "complete":
                    manifest.sync_state.shuttle_ssd = "pending"
                if manifest.sync_state.pit_pc == "complete":
                    manifest.sync_state.pit_pc = "pending"
                if manifest.sync_state.google_drive == "complete":
                    manifest.sync_state.google_drive = "pending"
            self.save_manifest(bundle_dir, manifest)
            return manifest

    def update_sync_state(self, bundle_id: str, **updates: str) -> MatchManifest | None:
        with self._lock:
            found = self.get_bundle(bundle_id)
            if found is None:
                return None
            bdir, manifest = found
            manifest.sync_state = manifest.sync_state.model_copy(update=updates)
            self.save_manifest(bdir, manifest)
            return manifest

    def merge_bundle(
        self,
        src_bundle_id: str,
        *,
        target_event_code: str,
        target_season_year: int,
        target_match_type: str | None,
        target_match_number: int | None,
        target_display_name: str,
        target_event_dir: str | None = None,
        target_match_dir: str | None = None,
        target_bundle_kind: BundleKind | None = None,
        target_drive_approval: DriveApprovalState | None = None,
        custom_label: str | None = None,
        upgrade_confidence: SortConfidence | None = None,
    ) -> tuple[Path, MatchManifest]:
        """Move all files from a provisional/unmatched bundle into a target bundle atomically."""
        with self._lock:
            found = self.get_bundle(src_bundle_id)
            if found is None:
                raise FileNotFoundError(f"Source bundle not found: {src_bundle_id}")
            src_dir, src_manifest = found

            target_dir, target_manifest = self.ensure_bundle(
                event_code=target_event_code,
                season_year=target_season_year,
                match_type=target_match_type,
                match_number=target_match_number,
                display_name=target_display_name,
                event_dir=target_event_dir,
                match_dir=target_match_dir,
                bundle_kind=target_bundle_kind,
                drive_approval=target_drive_approval,
                custom_label=custom_label,
            )
            target_prev_kind = target_manifest.bundle_kind
            target_prev_approval = target_manifest.drive_approval

            if src_dir.resolve() == target_dir.resolve():
                return target_dir, target_manifest

            for entry in src_manifest.files:
                try:
                    src_file = safe_join(src_dir, entry.relative_path)
                    dest_rel = entry.relative_path.replace("\\", "/")
                    dest_file = safe_join(target_dir, dest_rel)
                except UnsafePathError:
                    continue
                if not src_file.is_file():
                    continue
                dest_file.parent.mkdir(parents=True, exist_ok=True)
                dest_file = _unique_dest_path(dest_file)
                dest_rel = dest_file.relative_to(target_dir).as_posix()

                shutil.move(str(src_file), str(dest_file))
                updates: dict[str, Any] = {"relative_path": dest_rel, "ingested_at": utc_now()}
                if upgrade_confidence is not None:
                    updates["sort_confidence"] = upgrade_confidence
                    updates["suggested_match_label"] = None
                    updates["suggested_event_code"] = None
                    updates["sort_reason"] = "Assigned to match"
                moved_entry = entry.model_copy(update=updates)
                target_manifest = self.record_file(target_dir, moved_entry)

            if target_bundle_kind is not None:
                target_manifest.bundle_kind = target_bundle_kind
            if custom_label is not None:
                target_manifest.custom_label = custom_label
            if target_drive_approval is not None:
                target_manifest.drive_approval = target_drive_approval
            elif (
                target_prev_approval == "local_only"
                and target_manifest.bundle_kind == target_prev_kind
                and target_manifest.bundle_kind != "staged"
                and target_manifest.event_code != "_STAGING"
            ):
                target_manifest.drive_approval = "local_only"
            else:
                target_manifest.drive_approval = compute_drive_approval(target_manifest)
            self.save_manifest(target_dir, target_manifest)

            self._invalidate_bundle_cache(src_dir)
            shutil.rmtree(src_dir, ignore_errors=True)
            if src_dir.parent.exists() and not any(src_dir.parent.iterdir()):
                src_dir.parent.rmdir()

            return target_dir, target_manifest

    def move_file(
        self,
        src_bundle_id: str,
        relative_path: str,
        *,
        target_event_code: str,
        target_season_year: int,
        target_match_type: str | None,
        target_match_number: int | None,
        target_display_name: str,
        target_bundle_kind: BundleKind = "match",
        target_event_dir: str | None = None,
        target_match_dir: str | None = None,
        sort_confidence: SortConfidence = "verified",
        sort_reason: str = "Moved by operator",
        include_limelight_siblings: bool = True,
    ) -> tuple[Path, MatchManifest, list[tuple[str, str]]]:
        """Move a single file (and optional Limelight siblings) to a target bundle."""
        with self._lock:
            found = self.get_bundle(src_bundle_id)
            if found is None:
                raise FileNotFoundError(f"Source bundle not found: {src_bundle_id}")
            src_dir, src_manifest = found
            norm_rel = relative_path.replace("\\", "/")

            primary = next((e for e in src_manifest.files if e.relative_path == norm_rel), None)
            if primary is None:
                raise FileNotFoundError(f"File not found in bundle {src_bundle_id}: {norm_rel}")

            to_move: list[BundleFileEntry] = [primary]
            if include_limelight_siblings and primary.category == "limelight_video":
                p_path = Path(norm_rel)
                stem = p_path.stem
                parent = p_path.parent.as_posix()
                sibling_names = {
                    f"{parent}/{stem}.avi",
                    f"{parent}/{stem}.mp4",
                    f"{parent}/{stem}_manifest.jsonl",
                    f"{parent}/{stem}_bootlog.txt.gz",
                }
                for e in src_manifest.files:
                    if e.relative_path != norm_rel and e.relative_path in sibling_names:
                        to_move.append(e)

            target_dir, target_manifest = self.ensure_bundle(
                event_code=target_event_code,
                season_year=target_season_year,
                match_type=target_match_type,
                match_number=target_match_number,
                display_name=target_display_name,
                event_dir=target_event_dir,
                match_dir=target_match_dir,
                bundle_kind=target_bundle_kind,
            )
            target_prev_kind = target_manifest.bundle_kind
            target_prev_approval = target_manifest.drive_approval

            if src_dir.resolve() == target_dir.resolve():
                return target_dir, target_manifest, []

            moved_pairs: list[tuple[str, str]] = []
            moved_rels: set[str] = set()
            for entry in to_move:
                src_file = safe_join(src_dir, entry.relative_path)
                dest_rel = entry.relative_path.replace("\\", "/")
                dest_file = safe_join(target_dir, dest_rel)
                if not src_file.is_file():
                    continue
                dest_file.parent.mkdir(parents=True, exist_ok=True)
                dest_file = _unique_dest_path(dest_file)
                dest_rel = dest_file.relative_to(target_dir).as_posix()

                shutil.move(str(src_file), str(dest_file))
                moved_entry = entry.model_copy(
                    update={
                        "relative_path": dest_rel,
                        "ingested_at": utc_now(),
                        "sort_confidence": sort_confidence,
                        "sort_reason": sort_reason,
                        "suggested_match_label": None,
                        "suggested_event_code": None,
                    }
                )
                target_manifest = self.record_file(target_dir, moved_entry)
                moved_pairs.append((entry.relative_path, dest_rel))
                moved_rels.add(entry.relative_path)

            src_manifest.files = [f for f in src_manifest.files if f.relative_path not in moved_rels]
            if not src_manifest.files:
                self._invalidate_bundle_cache(src_dir)
                shutil.rmtree(src_dir, ignore_errors=True)
                if src_dir.parent.exists() and not any(src_dir.parent.iterdir()):
                    src_dir.parent.rmdir()
            else:
                if (
                    src_manifest.drive_approval == "local_only"
                    and src_manifest.bundle_kind != "staged"
                    and src_manifest.event_code != "_STAGING"
                ):
                    src_manifest.drive_approval = "local_only"
                else:
                    src_manifest.drive_approval = compute_drive_approval(src_manifest)
                self.save_manifest(src_dir, src_manifest)

            target_manifest.bundle_kind = target_bundle_kind
            if (
                target_prev_approval == "local_only"
                and target_prev_kind == target_bundle_kind
                and target_bundle_kind != "staged"
                and target_manifest.event_code != "_STAGING"
            ):
                target_manifest.drive_approval = "local_only"
            else:
                target_manifest.drive_approval = compute_drive_approval(target_manifest)
            self.save_manifest(target_dir, target_manifest)
            return target_dir, target_manifest, moved_pairs

    def move_files_batch(
        self,
        src_bundle_id: str,
        relative_paths: list[str],
        *,
        target_event_code: str,
        target_season_year: int,
        target_match_type: str | None,
        target_match_number: int | None,
        target_display_name: str,
        target_bundle_kind: BundleKind = "match",
        target_event_dir: str | None = None,
        target_match_dir: str | None = None,
        sort_confidence: SortConfidence = "verified",
        sort_reason: str = "Moved by operator",
        include_limelight_siblings: bool = True,
    ) -> tuple[Path, MatchManifest, list[tuple[str, str]]]:
        """Move multiple files from `src_bundle_id` into a target bundle atomically."""
        with self._lock:
            all_moved: list[tuple[str, str]] = []
            seen_src: set[str] = set()
            target_dir: Path | None = None
            target_manifest: MatchManifest | None = None

            for raw_rel in relative_paths:
                norm_rel = raw_rel.replace("\\", "/")
                if norm_rel in seen_src:
                    continue
                found = self.get_bundle(src_bundle_id)
                if found is None:
                    break
                if not any(f.relative_path == norm_rel for f in found[1].files):
                    continue
                target_dir, target_manifest, moved_pairs = self.move_file(
                    src_bundle_id,
                    norm_rel,
                    target_event_code=target_event_code,
                    target_season_year=target_season_year,
                    target_match_type=target_match_type,
                    target_match_number=target_match_number,
                    target_display_name=target_display_name,
                    target_bundle_kind=target_bundle_kind,
                    target_event_dir=target_event_dir,
                    target_match_dir=target_match_dir,
                    sort_confidence=sort_confidence,
                    sort_reason=sort_reason,
                    include_limelight_siblings=include_limelight_siblings,
                )
                for s_rel, d_rel in moved_pairs:
                    seen_src.add(s_rel)
                    all_moved.append((s_rel, d_rel))

            if target_dir is None or target_manifest is None:
                target_dir, target_manifest = self.ensure_bundle(
                    event_code=target_event_code,
                    season_year=target_season_year,
                    match_type=target_match_type,
                    match_number=target_match_number,
                    display_name=target_display_name,
                    event_dir=target_event_dir,
                    match_dir=target_match_dir,
                    bundle_kind=target_bundle_kind,
                )
            return target_dir, target_manifest, all_moved

    def delete_file(self, bundle_id: str, relative_path: str) -> bool:
        """Delete a single file from a bundle; removes the bundle if it becomes empty."""
        with self._lock:
            found = self.get_bundle(bundle_id)
            if found is None:
                return False
            bdir, manifest = found
            norm_rel = relative_path.replace("\\", "/")
            remaining = [f for f in manifest.files if f.relative_path != norm_rel]
            if len(remaining) == len(manifest.files):
                return False
            target = safe_join(bdir, norm_rel)
            if target.is_file():
                target.unlink(missing_ok=True)
            manifest.files = remaining
            if not manifest.files:
                self._invalidate_bundle_cache(bdir)
                shutil.rmtree(bdir, ignore_errors=True)
                if bdir.parent.exists() and not any(bdir.parent.iterdir()):
                    bdir.parent.rmdir()
            else:
                if (
                    manifest.drive_approval == "local_only"
                    and manifest.bundle_kind != "staged"
                    and manifest.event_code != "_STAGING"
                ):
                    manifest.drive_approval = "local_only"
                else:
                    manifest.drive_approval = compute_drive_approval(manifest)
                self.save_manifest(bdir, manifest)
            return True

    def delete_bundle(self, bundle_id: str) -> bool:
        """Delete an entire bundle directory from disk."""
        with self._lock:
            found = self.get_bundle(bundle_id)
            if found is None:
                return False
            bdir, _ = found
            self._invalidate_bundle_cache(bdir)
            shutil.rmtree(bdir, ignore_errors=True)
            if bdir.parent.exists() and not any(bdir.parent.iterdir()):
                bdir.parent.rmdir()
            return True

    def prune_empty_bundles(self) -> list[str]:
        """Remove any bundle directories that contain zero files (preserving `_STAGING`)."""
        with self._lock:
            removed: list[str] = []
            if not self.root.exists():
                return removed
            for manifest_path in list(self.root.glob("*/*/manifest.json")):
                bdir = manifest_path.parent
                manifest = self.load_manifest(bdir)
                if manifest is None or manifest.files:
                    continue
                if manifest.event_dir == "_STAGING" or manifest.bundle_kind == "staged":
                    continue
                removed.append(manifest.bundle_id)
                self._invalidate_bundle_cache(bdir)
                shutil.rmtree(bdir, ignore_errors=True)
                if bdir.parent.exists() and not any(bdir.parent.iterdir()):
                    bdir.parent.rmdir()
            return removed
