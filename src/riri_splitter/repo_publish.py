"""Fail-closed, same-volume publication and crash recovery for Repository Mode.

A marker binds the exact manifest bytes; the manifest binds every owned
artifact. The publication lock is deliberately outside the repository.

Residual limits: coordinated local edits to both marker and manifest cannot be
detected without an external anchor (for example, Git history); Windows
Alternate Data Streams are not enumerated by ordinary directory walks; and an
external process whose current working directory is inside handoff_root may
keep that directory busy (including WinError 32) beyond the bounded retries.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterator, Mapping, Optional, Sequence

from .repo_inventory import HANDOFF_MANIFEST_FILENAME, HANDOFF_MARKER_FILENAME
from .repo_scope import find_case_insensitive_collision, resolve_handoff_root

MAX_HANDOFF_MANIFEST_BYTES = 32 * 1024 * 1024
MAX_MARKER_BYTES = 64 * 1024
FILE_CHUNK_BYTES = 64 * 1024
RUN_ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}$")
_STAGE_PREFIX = ".riri-handoff-stage-"
_PREV_PREFIX = ".riri-handoff-prev-"
_MARKER_FIELDS = {"manifest_bytes", "manifest_sha256", "output_kind", "run_id", "schema_version", "tool_id"}
_PROVISIONAL_MARKER_FIELDS = {"output_kind", "run_id", "schema_version", "stage_in_progress", "tool_id"}
_TRANSIENT_WINERRORS = {5, 32}
_TRANSIENT_ERRNOS = {errno.EACCES, errno.EBUSY}
_DELETE_TRANSIENT_WINERRORS = {5, 32, 145}
_DELETE_TRANSIENT_ERRNOS = {errno.EACCES, errno.EBUSY, errno.ENOTEMPTY}
_MAX_RETRIES = 5
_RETRY_TOTAL_SECONDS = 0.8

_LOCKS_GUARD = threading.Lock()
_ROOT_LOCKS: dict[str, threading.Lock] = {}


class PublishError(RuntimeError):
    """Base publication error carrying the Gate 5 exit-code mapping."""

    def __init__(self, message: str, exit_code: int = 2) -> None:
        super().__init__(message)
        self.exit_code = int(exit_code)


class PublishLockError(PublishError):
    def __init__(self, message: str = "Could not acquire the repository publication lock.") -> None:
        super().__init__(message, 2)


class PublishSafetyError(PublishError):
    def __init__(self, message: str, exit_code: int = 2) -> None:
        super().__init__(message, exit_code)


class SourceDriftError(PublishError):
    def __init__(self, message: str = "A selected source changed during publication.") -> None:
        super().__init__(message, 1)


class PublishSwapError(PublishError):
    def __init__(
        self,
        message: str,
        *,
        rolled_back: bool,
        prev_dir: Optional[Path] = None,
        stage_dir: Optional[Path] = None,
    ) -> None:
        super().__init__(message, 2)
        self.rolled_back = bool(rolled_back)
        self.prev_dir = prev_dir
        self.stage_dir = stage_dir


class AmbiguousOrphansError(PublishSafetyError):
    def __init__(self, message: str = "Multiple previous handoff directories make recovery ambiguous.") -> None:
        super().__init__(message, 2)
        self.status = "ambiguous_orphans"


class OrphansPendingRecovery(PublishError):
    def __init__(self, message: str = "Interrupted publication directories require recovery.") -> None:
        super().__init__(message, 3)
        self.status = "orphans_pending_recovery"


@dataclass(frozen=True)
class HashSnapshot:
    canonical_path: Path | str
    sha256: str
    byte_size: int


@dataclass(frozen=True)
class StatSnapshot:
    canonical_path: Path | str
    byte_size: int
    mtime_ns: int
    ctime_ns: int
    st_ino: int


@dataclass(frozen=True)
class HandoffInspection:
    status: str
    path: Path
    run_id: Optional[str] = None
    message: str = ""
    owned_artifacts: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    @property
    def exit_code(self) -> int:
        if self.status in {"absent", "owned_clean", "clean"}:
            return 0
        return 3 if self.status == "modified_or_extra" else 2


@dataclass(frozen=True)
class OrphanEntry:
    path: Path
    kind: str
    folder_run_id: str
    content_run_id: Optional[str]
    status: str
    message: str = ""

    @property
    def run_id(self) -> str:
        """Compatibility alias for the transaction encoded in the folder name."""
        return self.folder_run_id


@dataclass(frozen=True)
class OrphanInspection:
    status: str
    entries: tuple[OrphanEntry, ...] = ()
    live_status: str = "absent"
    message: str = ""

    @property
    def exit_code(self) -> int:
        return 0 if self.status == "clean" else (3 if self.status in {"orphans_pending_recovery", "modified_or_extra"} else 2)


@dataclass(frozen=True)
class PublishResult:
    handoff_root: Path
    run_id: str
    warnings: tuple[str, ...] = ()
    leftover_prev_dir: Optional[Path] = None
    exit_code: int = 0


def make_run_id(now: Optional[datetime] = None) -> str:
    """Create a UTC timestamp and 48-bit random suffix in the locked format."""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(6)


def _canonical_json(value: Any, *, newline: bool = False) -> bytes:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return (text + ("\n" if newline else "")).encode("utf-8")


def _validate_run_id(run_id: str) -> None:
    if not isinstance(run_id, str) or RUN_ID_RE.fullmatch(run_id) is None:
        raise PublishSafetyError("run_id must match YYYYMMDDTHHMMSSZ- followed by 12 lowercase hex digits.")


def marker_identity_sha256(run_id: str) -> str:
    _validate_run_id(run_id)
    identity = {
        "output_kind": "repository_handoff",
        "run_id": run_id,
        "schema_version": 1,
        "tool_id": "riri_splitter",
    }
    return hashlib.sha256(_canonical_json(identity)).hexdigest()


def _is_reparse(path: Path, info: Optional[os.stat_result] = None) -> bool:
    try:
        current = info if info is not None else os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if stat.S_ISLNK(current.st_mode):
        return True
    if os.name == "nt":
        flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
        if getattr(current, "st_file_attributes", 0) & flag:
            return True
    checker = getattr(os.path, "isjunction", None)
    if checker is not None:
        try:
            if checker(path):
                return True
        except (OSError, ValueError):
            return True
    return False


def _assert_no_reparse_points(path: Path, *, require_exists: bool = False) -> None:
    """Check the original absolute spelling one component at a time."""
    try:
        candidate = Path(os.path.abspath(os.fspath(path)))
    except (TypeError, ValueError, OSError) as exc:
        raise PublishSafetyError("Invalid filesystem path.") from exc
    current = Path(candidate.anchor)
    parts = candidate.parts[1:] if candidate.anchor else candidate.parts
    for index, part in enumerate(parts):
        current = current / part
        try:
            info = os.lstat(current)
        except (FileNotFoundError, NotADirectoryError):
            if require_exists:
                raise PublishSafetyError(f"Required path does not exist: {current}")
            break
        except OSError as exc:
            raise PublishSafetyError(f"Cannot inspect path component: {current}") from exc
        if _is_reparse(current, info):
            raise PublishSafetyError(f"Path crosses a symlink, junction, or reparse point: {current}")
        if index < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
            raise PublishSafetyError(f"Path component is not a directory: {current}")


def _root_and_destination(scope: Any) -> tuple[Path, Path, str]:
    try:
        root_input = Path(scope.repository_root)
        dest_input = Path(scope.handoff_root)
        _assert_no_reparse_points(root_input, require_exists=True)
        root = root_input.resolve(strict=True)
        root_info = os.lstat(root)
        if _is_reparse(root, root_info) or not stat.S_ISDIR(root_info.st_mode):
            raise PublishSafetyError("repository_root must be a non-reparse directory.")
        _assert_no_reparse_points(dest_input)
        destination = dest_input.resolve(strict=False)
        relative = destination.relative_to(root)
        if not relative.parts or destination == root:
            raise PublishSafetyError("handoff_root must be a strict descendant of repository_root.")
        if any(part in {"", ".", ".."} for part in relative.parts):
            raise PublishSafetyError("handoff_root contains an unsafe relative component.")
        return root, destination, relative.as_posix()
    except PublishError:
        raise
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as exc:
        raise PublishSafetyError("The supplied repository scope is invalid or escaped its root.") from exc


def _canonical_root_key(root: Path) -> str:
    value = os.path.normpath(os.path.abspath(os.fspath(root)))
    return value.casefold() if os.name == "nt" else value


def _lock_path(root: Path, lock_dir: Optional[Path]) -> Path:
    key = _canonical_root_key(root)
    digest = hashlib.sha256(key.encode("utf-8", errors="surrogatepass")).hexdigest()[:24]
    directory_input = Path(lock_dir) if lock_dir is not None else Path(tempfile.gettempdir()) / "riri-handoff-locks"
    _assert_no_reparse_points(directory_input)
    directory = directory_input.resolve(strict=False)
    try:
        directory.relative_to(root)
    except ValueError:
        pass
    else:
        raise PublishLockError("The publish lock directory must be outside repository_root.")
    directory.mkdir(parents=True, exist_ok=True)
    _assert_no_reparse_points(directory, require_exists=True)
    directory = directory.resolve(strict=False)
    info = os.lstat(directory)
    if _is_reparse(directory, info) or not stat.S_ISDIR(info.st_mode):
        raise PublishLockError("The publish lock directory is not a safe directory.")
    return directory / f"{digest}.lock"



@contextmanager
def _publish_lock(root: Path, *, lock_dir: Optional[Path] = None, timeout: float = 5.0) -> Iterator[None]:
    if timeout < 0:
        raise PublishLockError("Lock timeout must be non-negative.")
    key = _canonical_root_key(root)
    with _LOCKS_GUARD:
        local_lock = _ROOT_LOCKS.setdefault(key, threading.Lock())
    deadline = time.monotonic() + timeout
    if not local_lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
        raise PublishLockError("Timed out waiting for the in-process publication lock.")
    descriptor: Optional[int] = None
    locked = False
    try:
        lock_path = _lock_path(root, lock_dir)
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(os.fspath(lock_path), flags, 0o600)
            fd_info = os.fstat(descriptor)
            path_info = os.lstat(lock_path)
            if (
                not stat.S_ISREG(fd_info.st_mode)
                or _is_reparse(lock_path, path_info)
                or (fd_info.st_ino and path_info.st_ino and fd_info.st_ino != path_info.st_ino)
            ):
                raise PublishLockError("The publish lockfile is not a stable regular file.")
            if os.name == "nt":
                import msvcrt
                if fd_info.st_size == 0:
                    os.write(descriptor, b"\0")
                while True:
                    try:
                        os.lseek(descriptor, 0, os.SEEK_SET)
                        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    except OSError as exc:
                        if time.monotonic() >= deadline:
                            raise PublishLockError("Timed out waiting for the cross-process Windows lock.") from exc
                        time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
            else:
                import fcntl
                while True:
                    try:
                        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        locked = True
                        break
                    except OSError as exc:
                        if exc.errno not in {errno.EACCES, errno.EAGAIN}:
                            raise PublishLockError("Could not acquire the cross-process POSIX lock.") from exc
                        if time.monotonic() >= deadline:
                            raise PublishLockError("Timed out waiting for the cross-process POSIX lock.") from exc
                        time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
            yield
        except PublishError:
            raise
        except OSError as exc:
            raise PublishLockError(f"Could not open or lock the publish lockfile: {exc}") from exc
    finally:
        if descriptor is not None:
            if locked:
                try:
                    if os.name == "nt":
                        import msvcrt
                        os.lseek(descriptor, 0, os.SEEK_SET)
                        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(descriptor, fcntl.LOCK_UN)
                except OSError:
                    pass
            os.close(descriptor)
        local_lock.release()


def _read_raw_bounded(path: Path, limit: int) -> bytes:
    _assert_no_reparse_points(path, require_exists=True)
    try:
        before = os.lstat(path)
        if _is_reparse(path, before) or not stat.S_ISREG(before.st_mode):
            raise PublishSafetyError(f"Expected a regular non-reparse file: {path}")
        if getattr(before, "st_nlink", 1) > 1:
            raise PublishSafetyError(f"Refusing hardlinked file in owned tree: {path}")
        if before.st_size > limit:
            raise PublishSafetyError(f"File exceeds the {limit}-byte safety limit: {path}")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(os.fspath(path), flags)
        try:
            opened = os.fstat(descriptor)
            if (
                not stat.S_ISREG(opened.st_mode)
                or _is_reparse(path, opened)
                or getattr(opened, "st_nlink", 1) > 1
                or opened.st_size != before.st_size
                or (before.st_ino != 0 and (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino))
            ):
                raise PublishSafetyError(f"File changed or became hardlinked while it was being opened: {path}")
            chunks: list[bytes] = []
            remaining = limit + 1
            while remaining:
                chunk = os.read(descriptor, min(FILE_CHUNK_BYTES, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            payload = b"".join(chunks)
            if len(payload) > limit or len(payload) != opened.st_size:
                raise PublishSafetyError(f"File changed or exceeded its bound while reading: {path}")
            return payload
        finally:
            os.close(descriptor)
    except PublishError:
        raise
    except OSError as exc:
        raise PublishSafetyError(f"Could not safely read {path}: {exc}") from exc


def hash_source_raw(path: Path | str) -> tuple[str, int]:
    """Hash a regular file from one identity-checked, no-follow open descriptor."""
    candidate = Path(path)
    try:
        _assert_no_reparse_points(candidate, require_exists=True)
        before = os.lstat(candidate)
        if _is_reparse(candidate, before) or not stat.S_ISREG(before.st_mode):
            raise SourceDriftError(f"Source is not a regular non-reparse file: {candidate}")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(os.fspath(candidate), flags)
        try:
            opened = os.fstat(descriptor)
            if (
                not stat.S_ISREG(opened.st_mode)
                or _is_reparse(candidate, opened)
                or opened.st_size != before.st_size
                or (before.st_ino != 0 and (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino))
            ):
                raise SourceDriftError(f"Source identity changed while opening: {candidate}")
            digest = hashlib.sha256()
            size = 0
            while True:
                chunk = os.read(descriptor, FILE_CHUNK_BYTES)
                if not chunk:
                    break
                digest.update(chunk)
                size += len(chunk)
            if size != opened.st_size:
                raise SourceDriftError(f"Source size changed while hashing: {candidate}")
            return digest.hexdigest(), size
        finally:
            os.close(descriptor)
    except SourceDriftError:
        raise
    except (OSError, ValueError, PublishError) as exc:
        raise SourceDriftError(f"Could not safely hash source {candidate}: {exc}") from exc


def _validate_rel_artifact(value: Any) -> str:
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        raise PublishSafetyError("An owned_artifacts key is not a safe POSIX-relative path.")
    if ":" in value:
        raise PublishSafetyError("An owned_artifacts key must not contain ':' (drive prefix or alternate data stream).")
    if any(part in {"", ".", ".."} for part in value.split("/")):
        raise PublishSafetyError("An owned_artifacts key contains traversal or an empty component.")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise PublishSafetyError("An owned_artifacts key contains control characters.")
    if value.split("/")[-1] in {HANDOFF_MARKER_FILENAME, HANDOFF_MANIFEST_FILENAME}:
        raise PublishSafetyError("Marker and manifest paths are reserved and cannot be owned artifacts.")
    if re.match(r"^[A-Za-z]:", value):
        raise PublishSafetyError("An owned_artifacts key must not be drive-prefixed.")
    return value


def _identity_for_run(run_id: str) -> dict[str, Any]:
    _validate_run_id(run_id)
    return {"output_kind": "repository_handoff", "run_id": run_id, "schema_version": 1, "tool_id": "riri_splitter"}


def _walk_error(error: OSError) -> None:
    raise PublishSafetyError(f"Owned tree contains an unreadable directory: {error.filename or error}")


def _iter_regular_files(root: Path, *, excluded: Optional[set[str]] = None) -> Iterator[tuple[Path, str]]:
    excluded_names = excluded or set()
    _assert_no_reparse_points(root, require_exists=True)
    for current, dirnames, filenames in os.walk(root, topdown=True, onerror=_walk_error, followlinks=False):
        current_path = Path(current)
        checked_dirs: list[str] = []
        for name in sorted(dirnames):
            child = current_path / name
            try:
                info = os.lstat(child)
            except OSError as exc:
                raise PublishSafetyError(f"Cannot inspect owned directory {child}.") from exc
            if _is_reparse(child, info) or not stat.S_ISDIR(info.st_mode):
                raise PublishSafetyError(f"Owned tree contains a reparse or non-directory entry: {child}")
            checked_dirs.append(name)
        dirnames[:] = checked_dirs
        for name in sorted(filenames):
            child = current_path / name
            try:
                info = os.lstat(child)
            except OSError as exc:
                raise PublishSafetyError(f"Cannot inspect owned file {child}.") from exc
            if _is_reparse(child, info) or not stat.S_ISREG(info.st_mode):
                raise PublishSafetyError(f"Owned tree contains a reparse or non-regular entry: {child}")
            if getattr(info, "st_nlink", 1) > 1:
                raise PublishSafetyError(f"Owned tree contains a hardlinked file (st_nlink={info.st_nlink}): {child}")
            relative = child.relative_to(root).as_posix()
            if relative not in excluded_names:
                yield child, relative


def _write_new_file(path: Path, payload: bytes) -> None:
    _assert_no_reparse_points(path.parent, require_exists=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(os.fspath(path), flags, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError as exc:
        raise PublishSafetyError(f"Could not create owned file {path}: {exc}") from exc


def write_handoff_manifest(
    stage_dir: Path | str,
    run_id: str,
    owned_artifacts: Optional[Mapping[str, Mapping[str, Any]]] = None,
    *,
    extra_fields: Optional[Mapping[str, Any]] = None,
) -> Path:
    """Write the bounded manifest, deriving raw hashes for stage files by default."""
    _validate_run_id(run_id)
    root = Path(stage_dir)
    _assert_no_reparse_points(root, require_exists=True)
    root_info = os.lstat(root)
    if _is_reparse(root, root_info) or not stat.S_ISDIR(root_info.st_mode):
        raise PublishSafetyError("Stage root must be a non-reparse directory.")
    if owned_artifacts is None:
        found: dict[str, dict[str, Any]] = {}
        for path, relative in _iter_regular_files(root, excluded={HANDOFF_MARKER_FILENAME, HANDOFF_MANIFEST_FILENAME}):
            digest, size = hash_source_raw(path)
            found[relative] = {"sha256": digest, "byte_size": size}
        artifacts: Mapping[str, Mapping[str, Any]] = found
    else:
        artifacts = owned_artifacts
    normalized: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    for raw_path, record in artifacts.items():
        relative = _validate_rel_artifact(raw_path)
        if relative.casefold() in seen:
            raise PublishSafetyError("owned_artifacts contains case-insensitive duplicate paths.")
        seen.add(relative.casefold())
        if not isinstance(record, Mapping):
            raise PublishSafetyError(f"Invalid artifact record for {relative}.")
        digest, size = record.get("sha256"), record.get("byte_size")
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise PublishSafetyError(f"Invalid SHA-256 for owned artifact {relative}.")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise PublishSafetyError(f"Invalid byte_size for owned artifact {relative}.")
        normalized[relative] = {"byte_size": size, "sha256": digest}
    manifest: dict[str, Any] = {
        "marker_identity_sha256": hashlib.sha256(_canonical_json(_identity_for_run(run_id))).hexdigest(),
        "mode": "repository_handoff",
        "owned_artifacts": normalized,
        "run_id": run_id,
        "tool_id": "riri_splitter",
    }
    if extra_fields:
        for key, value in extra_fields.items():
            if key not in manifest and key not in {"marker", "marker_identity_sha256"}:
                manifest[str(key)] = value
    path = root / HANDOFF_MANIFEST_FILENAME
    payload = _canonical_json(manifest, newline=True)
    if len(payload) > MAX_HANDOFF_MANIFEST_BYTES:
        raise PublishSafetyError("Handoff manifest exceeds its 32 MiB limit.")
    _write_new_file(path, payload)
    return path


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"Non-standard JSON constant is not allowed: {token}")


def _json_object(payload: bytes, label: str) -> dict[str, Any]:
    try:
        value = json.loads(
            payload.decode("utf-8", errors="strict"),
            object_pairs_hook=_reject_duplicate_json_keys,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise PublishSafetyError(f"{label} is not valid UTF-8 JSON.") from exc
    if not isinstance(value, dict):
        raise PublishSafetyError(f"{label} must contain a JSON object.")
    return value


def _inspect_folder(folder: Path, *, allow_provisional_stage: bool = False) -> HandoffInspection:
    """Validate a finalized handoff, or a provisional marker on an orphan stage."""
    try:
        _assert_no_reparse_points(folder, require_exists=True)
        folder_info = os.lstat(folder)
        if _is_reparse(folder, folder_info) or not stat.S_ISDIR(folder_info.st_mode):
            return HandoffInspection("unsafe_reparse_or_unreadable", folder, message="Handoff root is not a safe directory.")
        marker_raw = _read_raw_bounded(folder / HANDOFF_MARKER_FILENAME, MAX_MARKER_BYTES)
        marker = _json_object(marker_raw, "Handoff marker")
        if marker.get("stage_in_progress") is True:
            try:
                _validate_run_id(marker.get("run_id"))
            except PublishError:
                return HandoffInspection("unowned_or_corrupt", folder, message="Provisional marker has an invalid run_id.")
            expected = {
                "output_kind": "repository_handoff",
                "run_id": marker["run_id"],
                "schema_version": 1,
                "stage_in_progress": True,
                "tool_id": "riri_splitter",
            }
            if (
                not allow_provisional_stage
                or set(marker) != _PROVISIONAL_MARKER_FIELDS
                or marker_raw != _canonical_json(expected, newline=True)
                or marker.get("tool_id") != "riri_splitter"
                or marker.get("output_kind") != "repository_handoff"
                or type(marker.get("schema_version")) is not int
                or marker.get("schema_version") != 1
            ):
                return HandoffInspection("unowned_or_corrupt", folder, message="Provisional marker is invalid in this context.")
            tuple(_iter_regular_files(folder, excluded={HANDOFF_MARKER_FILENAME}))
            return HandoffInspection("owned_partial_stage", folder, marker["run_id"], "Recognized interrupted stage.")
        if set(marker) != _MARKER_FIELDS:
            return HandoffInspection("unowned_or_corrupt", folder, message="Final marker has missing or unexpected fields.")
        run_id = marker.get("run_id")
        try:
            _validate_run_id(run_id)
        except PublishError:
            return HandoffInspection("unowned_or_corrupt", folder, message="Final marker run_id is invalid.")
        if (
            marker.get("tool_id") != "riri_splitter"
            or marker.get("output_kind") != "repository_handoff"
            or type(marker.get("schema_version")) is not int
            or marker.get("schema_version") != 1
            or isinstance(marker.get("manifest_bytes"), bool)
            or not isinstance(marker.get("manifest_bytes"), int)
            or marker["manifest_bytes"] < 0
            or not isinstance(marker.get("manifest_sha256"), str)
            or re.fullmatch(r"[0-9a-f]{64}", marker["manifest_sha256"]) is None
        ):
            return HandoffInspection("unowned_or_corrupt", folder, run_id, "Final marker identity or digest fields are invalid.")
        if marker_raw != _canonical_json(marker, newline=True):
            return HandoffInspection("unowned_or_corrupt", folder, run_id, "Final marker is not exact canonical JSON.")
        manifest_raw = _read_raw_bounded(folder / HANDOFF_MANIFEST_FILENAME, MAX_HANDOFF_MANIFEST_BYTES)
        if (
            len(manifest_raw) != marker["manifest_bytes"]
            or hashlib.sha256(manifest_raw).hexdigest() != marker["manifest_sha256"]
        ):
            return HandoffInspection("unowned_or_corrupt", folder, run_id, "Manifest bytes do not match the finalized marker.")
        manifest = _json_object(manifest_raw, "Handoff manifest")
        if "schema_version" in manifest and (
            type(manifest.get("schema_version")) is not int
            or manifest.get("schema_version") != 1
        ):
            return HandoffInspection("unowned_or_corrupt", folder, run_id, "Manifest schema_version is unsupported.")
        artifacts = manifest.get("owned_artifacts")
        if (
            manifest.get("tool_id") != "riri_splitter"
            or manifest.get("mode") != "repository_handoff"
            or manifest.get("run_id") != run_id
            or manifest.get("marker_identity_sha256") != marker_identity_sha256(run_id)
            or not isinstance(artifacts, dict)
        ):
            return HandoffInspection("unowned_or_corrupt", folder, run_id, "Manifest identity or owned_artifacts mapping is invalid.")
        expected: dict[str, dict[str, Any]] = {}
        seen: set[str] = set()
        for raw_path, record in artifacts.items():
            try:
                relative = _validate_rel_artifact(raw_path)
            except PublishError as exc:
                return HandoffInspection("unowned_or_corrupt", folder, run_id, str(exc))
            if relative.casefold() in seen or not isinstance(record, dict):
                return HandoffInspection("unowned_or_corrupt", folder, run_id, "Manifest contains duplicate or malformed artifact records.")
            seen.add(relative.casefold())
            digest, size = record.get("sha256"), record.get("byte_size")
            if (
                not isinstance(digest, str)
                or re.fullmatch(r"[0-9a-f]{64}", digest) is None
                or isinstance(size, bool)
                or not isinstance(size, int)
                or size < 0
            ):
                return HandoffInspection("unowned_or_corrupt", folder, run_id, f"Invalid artifact metadata for {relative}.")
            expected[relative] = {"sha256": digest, "byte_size": size}
        actual: dict[str, dict[str, Any]] = {}
        for path, relative in _iter_regular_files(folder, excluded={HANDOFF_MARKER_FILENAME, HANDOFF_MANIFEST_FILENAME}):
            digest, size = hash_source_raw(path)
            actual[relative] = {"sha256": digest, "byte_size": size}
        if set(actual) != set(expected):
            extra_paths = sorted(set(actual) - set(expected))
            missing_paths = sorted(set(expected) - set(actual))
            details: list[str] = []
            if extra_paths:
                preview = ", ".join(extra_paths[:10])
                more = f" (+{len(extra_paths) - 10} more)" if len(extra_paths) > 10 else ""
                details.append(f"extra: {preview}{more}")
            if missing_paths:
                preview = ", ".join(missing_paths[:10])
                more = f" (+{len(missing_paths) - 10} more)" if len(missing_paths) > 10 else ""
                details.append(f"missing: {preview}{more}")
            detail_text = "; ".join(details)
            return HandoffInspection(
                "modified_or_extra",
                folder,
                run_id,
                f"Owned artifact paths differ from the manifest ({detail_text}).",
                expected,
            )
        for relative, record in expected.items():
            if actual[relative] != record:
                return HandoffInspection("modified_or_extra", folder, run_id, f"Owned artifact changed: {relative}", expected)
        expected_dirs: set[str] = set()
        for relative in expected:
            parts = relative.split("/")[:-1]
            for index in range(1, len(parts) + 1):
                expected_dirs.add("/".join(parts[:index]))
        actual_dirs: set[str] = set()
        for current, dirnames, _ in os.walk(folder, topdown=True, onerror=_walk_error, followlinks=False):
            base = Path(current)
            for name in dirnames:
                child = base / name
                info = os.lstat(child)
                if _is_reparse(child, info) or not stat.S_ISDIR(info.st_mode):
                    return HandoffInspection("unsafe_reparse_or_unreadable", folder, run_id, f"Unsafe directory: {child}")
                actual_dirs.add(child.relative_to(folder).as_posix())
        if actual_dirs != expected_dirs:
            extra_dirs = sorted(actual_dirs - expected_dirs)
            missing_dirs = sorted(expected_dirs - actual_dirs)
            dir_details = []
            if extra_dirs:
                dir_details.append("extra dirs: " + ", ".join(extra_dirs[:10]))
            if missing_dirs:
                dir_details.append("missing dirs: " + ", ".join(missing_dirs[:10]))
            return HandoffInspection(
                "unowned_or_corrupt",
                folder,
                run_id,
                "The handoff contains an unowned or missing directory"
                + (f" ({'; '.join(dir_details)})." if dir_details else "."),
            )
        return HandoffInspection("owned_clean", folder, run_id, "", expected)
    except PublishError as exc:
        lowered = str(exc).lower()
        status = (
            "unsafe_reparse_or_unreadable"
            if (
                "reparse" in lowered
                or "inspect" in lowered
                or "unreadable" in lowered
                or "hardlink" in lowered
                or "non-regular" in lowered
            )
            else "unowned_or_corrupt"
        )
        return HandoffInspection(status, folder, message=str(exc))
    except (OSError, UnicodeError, ValueError, RuntimeError) as exc:
        return HandoffInspection("unsafe_reparse_or_unreadable", folder, message=f"Cannot inspect handoff safely: {exc}")


def inspect_handoff_destination(scope: Any) -> HandoffInspection:
    """Verify the marker, raw manifest binding, and all owned descendants."""
    try:
        _root, destination, _relative = _root_and_destination(scope)
        _assert_no_reparse_points(destination)
        try:
            info = os.lstat(destination)
        except FileNotFoundError:
            return HandoffInspection("absent", destination)
        except OSError as exc:
            return HandoffInspection("unsafe_reparse_or_unreadable", destination, message=str(exc))
        if _is_reparse(destination, info):
            return HandoffInspection("unsafe_reparse_or_unreadable", destination, message="handoff_root is a reparse point.")
        if not stat.S_ISDIR(info.st_mode):
            return HandoffInspection("unowned_or_corrupt", destination, message="handoff_root is not a directory.")
        return _inspect_folder(destination)
    except PublishError as exc:
        return HandoffInspection("unsafe_reparse_or_unreadable", Path(getattr(scope, "handoff_root", ".")), message=str(exc))


def _provisional_marker(run_id: str) -> bytes:
    return _canonical_json({
        "output_kind": "repository_handoff",
        "run_id": run_id,
        "schema_version": 1,
        "stage_in_progress": True,
        "tool_id": "riri_splitter",
    }, newline=True)


def _finalize_stage(stage_dir: Path, run_id: str) -> HandoffInspection:
    manifest_path = stage_dir / HANDOFF_MANIFEST_FILENAME
    try:
        digest, size = hash_source_raw(manifest_path)
        if size > MAX_HANDOFF_MANIFEST_BYTES:
            raise PublishSafetyError("Handoff manifest exceeds its 32 MiB limit.")
        marker = {
            "manifest_bytes": size,
            "manifest_sha256": digest,
            "output_kind": "repository_handoff",
            "run_id": run_id,
            "schema_version": 1,
            "tool_id": "riri_splitter",
        }
        marker_path = stage_dir / HANDOFF_MARKER_FILENAME
        temporary = stage_dir / f".{HANDOFF_MARKER_FILENAME}.{run_id}.tmp"
        _write_new_file(temporary, _canonical_json(marker, newline=True))
        os.replace(temporary, marker_path)
        verified = _inspect_folder(stage_dir)
        if verified.status != "owned_clean" or verified.run_id != run_id:
            raise PublishSafetyError(f"Finalized stage failed integrity verification: {verified.status}: {verified.message}")
        return verified
    except PublishError:
        raise
    except OSError as exc:
        raise PublishSafetyError(f"Could not finalize the stage marker: {exc}") from exc


def _revalidate_snapshots(snapshots: Sequence[HashSnapshot | StatSnapshot]) -> None:
    for snapshot in snapshots:
        path = Path(snapshot.canonical_path)
        try:
            _assert_no_reparse_points(path, require_exists=True)
            info = os.lstat(path)
            if _is_reparse(path, info) or not stat.S_ISREG(info.st_mode):
                raise SourceDriftError(f"Selected source is no longer a regular non-reparse file: {path}")
            if isinstance(snapshot, HashSnapshot):
                digest, size = hash_source_raw(path)
                if digest != snapshot.sha256 or size != snapshot.byte_size:
                    raise SourceDriftError(f"Selected source content changed: {path}")
            elif isinstance(snapshot, StatSnapshot):
                actual = (info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino)
                expected = (snapshot.byte_size, snapshot.mtime_ns, snapshot.ctime_ns, snapshot.st_ino)
                if actual != expected:
                    raise SourceDriftError(f"Selected source metadata changed: {path}")
            else:
                raise TypeError("source_snapshots must contain HashSnapshot or StatSnapshot values.")
        except SourceDriftError:
            raise
        except (OSError, PublishError, TypeError, ValueError) as exc:
            raise SourceDriftError(f"Selected source disappeared or became unsafe: {path}") from exc


def _unwind_created_parents(created: Sequence[Path]) -> None:
    for path in reversed(tuple(created)):
        try:
            info = os.lstat(path)
            if _is_reparse(path, info) or not stat.S_ISDIR(info.st_mode):
                continue
            if any(path.iterdir()):
                continue
            os.rmdir(path)
        except (FileNotFoundError, OSError):
            continue


def _ensure_nested_parents(root: Path, relative_parent: str) -> list[Path]:
    """Create missing intermediate parents with bare mkdir and verify each one."""
    created: list[Path] = []
    root_device = os.lstat(root).st_dev
    current = root
    parts = [] if relative_parent in {"", "."} else relative_parent.split("/")
    try:
        for index, part in enumerate(parts):
            prefix = "/".join(parts[:index + 1])
            collision = find_case_insensitive_collision(root, prefix)
            if collision is not None:
                raise PublishSafetyError(f"Case-insensitive handoff parent collision: {collision}")
            child = current / part
            try:
                info = os.lstat(child)
            except FileNotFoundError:
                try:
                    os.mkdir(child)
                    created.append(child)
                except FileExistsError:
                    pass
                info = os.lstat(child)
            if _is_reparse(child, info) or not stat.S_ISDIR(info.st_mode) or info.st_dev != root_device:
                raise PublishSafetyError(f"Handoff parent is not a same-volume non-reparse directory: {child}")
            current = child
        return created
    except BaseException:
        _unwind_created_parents(created)
        raise


def _is_exdev(exc: OSError) -> bool:
    return exc.errno == errno.EXDEV or getattr(exc, "winerror", None) == 17


def _retryable(exc: OSError, *, deletion: bool = False) -> bool:
    if deletion:
        return getattr(exc, "winerror", None) in _DELETE_TRANSIENT_WINERRORS or exc.errno in _DELETE_TRANSIENT_ERRNOS
    return getattr(exc, "winerror", None) in _TRANSIENT_WINERRORS or exc.errno in _TRANSIENT_ERRNOS


def _retry_operation(operation: Callable[[], Any], *, deletion: bool = False) -> Any:
    delays = (0.04, 0.08, 0.16, 0.24)
    started = time.monotonic()
    for attempt in range(_MAX_RETRIES):
        try:
            return operation()
        except OSError as exc:
            if _is_exdev(exc):
                raise PublishSafetyError("Cross-volume operation refused (EXDEV / WinError 17).") from exc
            if not _retryable(exc, deletion=deletion) or attempt == _MAX_RETRIES - 1:
                raise
            delay = delays[attempt]
            if time.monotonic() - started + delay > _RETRY_TOTAL_SECONDS:
                raise
            time.sleep(delay)
    raise RuntimeError("Retry loop terminated unexpectedly.")


def _remove_owned_tree(path: Path, *, verify_clean: bool) -> None:
    """Remove a verified owned tree, clearing READONLY only on individual owned entries."""
    if verify_clean:
        before = _inspect_folder(path)
        if before.status != "owned_clean":
            raise PublishSafetyError(f"Refusing to delete a modified or unowned directory: {path}")

    def delete_file(target: Path) -> None:
        info = os.lstat(target)
        if _is_reparse(target, info) or not stat.S_ISREG(info.st_mode):
            raise PublishSafetyError(f"Refusing to delete a reparse or non-regular file: {target}")
        if getattr(info, "st_nlink", 1) > 1:
            raise PublishSafetyError(f"Refusing to delete a hardlinked file: {target}")
        try:
            os.unlink(target)
        except OSError:
            current = os.lstat(target)
            if not _is_reparse(target, current) and stat.S_ISREG(current.st_mode):
                if os.chmod in os.supports_follow_symlinks:
                    os.chmod(target, stat.S_IMODE(current.st_mode) | stat.S_IWRITE, follow_symlinks=False)
                else:
                    os.chmod(target, stat.S_IMODE(current.st_mode) | stat.S_IWRITE)
            os.unlink(target)

    def delete_dir(target: Path) -> None:
        info = os.lstat(target)
        if _is_reparse(target, info) or not stat.S_ISDIR(info.st_mode):
            raise PublishSafetyError(f"Refusing to delete a reparse or non-directory entry: {target}")
        with os.scandir(target) as entries:
            names = [entry.name for entry in entries]
        # Remove the finalized marker last so an interrupted deletion cannot
        # leave behind an unowned markerless handoff tree (X3).
        names.sort(key=lambda name: (name == HANDOFF_MARKER_FILENAME, name))
        for name in names:
            child = target / name
            child_info = os.lstat(child)
            if _is_reparse(child, child_info):
                raise PublishSafetyError(f"Refusing to recurse through a reparse point: {child}")
            if stat.S_ISDIR(child_info.st_mode):
                delete_dir(child)
            elif stat.S_ISREG(child_info.st_mode):
                delete_file(child)
            else:
                raise PublishSafetyError(f"Refusing to delete a special filesystem entry: {child}")
        try:
            os.rmdir(target)
        except OSError:
            current = os.lstat(target)
            if not _is_reparse(target, current) and stat.S_ISDIR(current.st_mode):
                if os.chmod in os.supports_follow_symlinks:
                    os.chmod(target, stat.S_IMODE(current.st_mode) | stat.S_IWRITE, follow_symlinks=False)
                else:
                    os.chmod(target, stat.S_IMODE(current.st_mode) | stat.S_IWRITE)
            os.rmdir(target)

    def delete_once() -> None:
        if verify_clean:
            current = _inspect_folder(path)
            if current.status != "owned_clean":
                raise PublishSafetyError(f"Owned directory changed before deletion: {path}")
        delete_dir(path)

    try:
        _retry_operation(delete_once, deletion=True)
    except PublishError:
        raise
    except OSError as exc:
        raise PublishSafetyError(f"Could not reclaim owned directory {path}: {exc}") from exc



def clear_readonly_for_owned_tree(folder: Path) -> None:
    """Clear READONLY only on entries in a completely manifest-verified tree."""
    inspection = _inspect_folder(folder)
    if inspection.status != "owned_clean":
        raise PublishSafetyError(
            "Refusing to change attributes on a handoff that is not manifest-verified and clean.",
            3 if inspection.status == "modified_or_extra" else 2,
        )
    _assert_no_reparse_points(folder, require_exists=True)
    if os.name != "nt":
        return
    for current, directories, filenames in os.walk(folder, topdown=True, followlinks=False):
        parent = Path(current)
        for name in [*directories, *filenames]:
            item = parent / name
            try:
                info = os.lstat(item)
            except OSError as exc:
                raise PublishSafetyError(
                    f"Could not inspect verified handoff entry {item}: {exc}"
                ) from exc
            if _is_reparse(item, info) or not (
                stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)
            ):
                raise PublishSafetyError(
                    f"Refusing READONLY pre-clear on an unsafe handoff entry: {item}"
                )
            if getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_READONLY", 1):
                try:
                    os.chmod(item, stat.S_IREAD | stat.S_IWRITE)
                except OSError as exc:
                    raise PublishSafetyError(
                        f"Could not clear READONLY on verified handoff entry {item}: {exc}"
                    ) from exc


def recycle_owned_tree_to_trash(folder: Path) -> Path:
    """Move one fully manifest-verified handoff directory to OS Trash."""
    before = _inspect_folder(folder)
    if before.status != "owned_clean":
        raise PublishSafetyError(
            "Refusing to recycle a modified, extra, unowned, or corrupt handoff.",
            3 if before.status == "modified_or_extra" else 2,
        )
    clear_readonly_for_owned_tree(folder)
    after = _inspect_folder(folder)
    if after.status != "owned_clean":
        raise PublishSafetyError(
            "Handoff changed while preparing its Recycle Bin move.",
            3 if after.status == "modified_or_extra" else 2,
        )
    from . import trash
    try:
        return trash.move_to_trash(folder)
    except trash.TrashError as exc:
        raise PublishSafetyError(
            f"Recycle Bin unavailable; handoff was not permanently deleted: {exc}"
        ) from exc


def _make_scope(root: Path, destination: Path, original: Any = None) -> Any:
    class _Scope:
        repository_root = root
        handoff_root = destination
        scan_scope = getattr(original, "scan_scope", root)
        is_git_repo = getattr(original, "is_git_repo", False)
    return _Scope()


def _orphan_names(root: Path) -> list[tuple[Path, str, str]]:
    found: list[tuple[Path, str, str]] = []
    try:
        children = tuple(root.iterdir())
    except OSError as exc:
        raise PublishSafetyError("Cannot enumerate repository root for interrupted publications.") from exc
    for child in children:
        if child.name.startswith(_STAGE_PREFIX):
            kind, suffix = "stage", child.name[len(_STAGE_PREFIX):]
        elif child.name.startswith(_PREV_PREFIX):
            kind, suffix = "prev", child.name[len(_PREV_PREFIX):]
        else:
            continue
        found.append((child, kind, suffix if RUN_ID_RE.fullmatch(suffix) else ""))
    return sorted(found, key=lambda item: (item[1], item[2], item[0].name))


def _inspect_orphans_unlocked(scope: Any, root: Path, destination: Path) -> OrphanInspection:
    live = inspect_handoff_destination(_make_scope(root, destination, scope))
    if live.status not in {"absent", "owned_clean"}:
        return OrphanInspection(live.status, (), live.status, live.message)
    entries: list[OrphanEntry] = []
    for path, kind, suffix in _orphan_names(root):
        if not suffix:
            entries.append(OrphanEntry(path, kind, "", None, "unsafe_or_unowned", "Orphan folder name has an invalid run_id."))
            continue
        try:
            _assert_no_reparse_points(path, require_exists=True)
            info = os.lstat(path)
            if _is_reparse(path, info) or not stat.S_ISDIR(info.st_mode):
                entries.append(OrphanEntry(path, kind, suffix, None, "unsafe_or_unowned", "Orphan is not a safe directory."))
                continue
            inspected = _inspect_folder(path, allow_provisional_stage=(kind == "stage"))
            if kind == "stage":
                allowed = {"owned_clean", "owned_partial_stage"}
                valid = inspected.status in allowed and inspected.run_id == suffix
            else:
                valid = (
                    inspected.status == "owned_clean"
                    and isinstance(inspected.run_id, str)
                    and RUN_ID_RE.fullmatch(inspected.run_id) is not None
                )
            if not valid:
                entries.append(
                    OrphanEntry(path, kind, suffix, None, "unsafe_or_unowned", inspected.message or inspected.status)
                )
            else:
                entries.append(OrphanEntry(path, kind, suffix, inspected.run_id, inspected.status, inspected.message))
        except (OSError, PublishError) as exc:
            entries.append(OrphanEntry(path, kind, suffix, None, "unsafe_or_unowned", str(exc)))
    if any(item.status == "unsafe_or_unowned" for item in entries):
        return OrphanInspection("unsafe_or_unowned", tuple(entries), live.status, "At least one orphan is unsafe or unowned.")
    if not entries:
        return OrphanInspection("clean", (), live.status)
    return OrphanInspection("orphans_pending_recovery", tuple(entries), live.status)


def inspect_orphaned_handoff_dirs(
    scope: Any,
    *,
    lock_dir: Optional[Path] = None,
    lock_timeout: float = 5.0,
) -> OrphanInspection:
    """Inspect direct-child orphan stage/prev directories while holding the lock."""
    root, destination, _relative = _root_and_destination(scope)
    with _publish_lock(root, lock_dir=lock_dir, timeout=lock_timeout):
        return _inspect_orphans_unlocked(scope, root, destination)


def reclaim_orphaned_handoff_dirs(
    scope: Any,
    *,
    allow_restore: bool = True,
    lock_dir: Optional[Path] = None,
    lock_timeout: float = 5.0,
) -> OrphanInspection:
    """Apply the ordered recovery table. A stage is never promoted to live output."""
    root, destination, handoff_rel = _root_and_destination(scope)
    with _publish_lock(root, lock_dir=lock_dir, timeout=lock_timeout):
        state = _inspect_orphans_unlocked(scope, root, destination)
        if state.status == "clean":
            return state
        if state.status == "unsafe_or_unowned":
            raise PublishSafetyError(state.message or "Unsafe or unowned orphan blocks recovery.")
        if state.live_status == "modified_or_extra":
            raise PublishSafetyError("The live handoff has user modifications; recovery is blocked.", 3)
        if state.live_status not in {"absent", "owned_clean"}:
            raise PublishSafetyError("The live handoff is not safely owned; recovery is blocked.")
        previous = [entry for entry in state.entries if entry.kind == "prev"]
        stages = [entry for entry in state.entries if entry.kind == "stage"]
        if state.live_status == "absent" and len(previous) >= 2:
            raise AmbiguousOrphansError()
        if not allow_restore:
            raise OrphansPendingRecovery()

        if state.live_status == "absent" and previous:
            prior = previous[0]
            prior_before = _inspect_folder(prior.path)
            if prior_before.status != "owned_clean" or prior_before.run_id != prior.content_run_id:
                raise PublishSafetyError("Previous handoff changed before restoration; refusing to restore it.")
            created: list[Path] = []
            try:
                parent_rel = Path(handoff_rel).parent.as_posix()
                created = _ensure_nested_parents(root, "" if parent_rel == "." else parent_rel)
                if os.path.lexists(destination):
                    raise PublishSafetyError("Destination appeared during orphan restoration.")
                _retry_operation(lambda: os.rename(prior.path, destination))
                restored = inspect_handoff_destination(_make_scope(root, destination, scope))
                if restored.status != "owned_clean" or restored.run_id != prior.content_run_id:
                    raise PublishSafetyError("Restored previous handoff failed integrity verification.")
            except BaseException:
                if os.path.lexists(destination) and not os.path.lexists(prior.path):
                    try:
                        _retry_operation(lambda: os.rename(destination, prior.path))
                    except OSError:
                        pass
                _unwind_created_parents(created)
                raise
            for stage in stages:
                _remove_owned_tree(stage.path, verify_clean=(stage.status == "owned_clean"))
            return OrphanInspection("recovered", tuple(state.entries), "owned_clean", "Restored previous handoff; removed interrupted stages.")

        if state.live_status == "owned_clean":
            live = inspect_handoff_destination(_make_scope(root, destination, scope))
            if live.status != "owned_clean" or not live.run_id:
                raise PublishSafetyError("The live handoff changed before orphan recovery.")
            live_run_id = live.run_id
            for prior in previous:
                if prior.folder_run_id != live_run_id:
                    raise AmbiguousOrphansError("A previous directory transaction suffix does not match the live handoff run_id.")
                prior_again = _inspect_folder(prior.path)
                if prior_again.status != "owned_clean" or prior_again.run_id != prior.content_run_id:
                    raise PublishSafetyError("A previous handoff changed during orphan recovery.")
            live_again = inspect_handoff_destination(_make_scope(root, destination, scope))
            if live_again.status != "owned_clean" or live_again.run_id != live_run_id:
                raise PublishSafetyError("The live handoff changed during orphan recovery.")
            for prior in previous:
                _remove_owned_tree(prior.path, verify_clean=True)
            for stage in stages:
                _remove_owned_tree(stage.path, verify_clean=(stage.status == "owned_clean"))
            return OrphanInspection("recovered", tuple(state.entries), "owned_clean", "Reclaimed matching previous and interrupted stages.")

        for stage in stages:
            _remove_owned_tree(stage.path, verify_clean=(stage.status == "owned_clean"))
        return OrphanInspection("recovered", tuple(state.entries), "absent", "Removed interrupted stages; no stage was rolled forward.")


def _check_path_for_swap(root: Path, destination: Path, handoff_rel: str) -> None:
    _assert_no_reparse_points(root, require_exists=True)
    _assert_no_reparse_points(destination.parent)
    resolved = resolve_handoff_root(root, handoff_rel)
    if resolved != destination:
        raise PublishSafetyError("handoff_root changed while preparing publication.")
    collision = find_case_insensitive_collision(root, handoff_rel)
    if collision is not None and collision != destination:
        raise PublishSafetyError(f"Case-insensitive destination collision: {collision}")


def publish_handoff(
    scope: Any,
    run_id: str,
    build_stage: Callable[[Path, str], Any],
    *,
    source_snapshots: Sequence[HashSnapshot | StatSnapshot] = (),
    lock_dir: Optional[Path] = None,
    lock_timeout: float = 5.0,
) -> PublishResult:
    """Build, validate, and atomically promote an owned stage under one lock.

    The callback receives (stage_dir, run_id) and must write the owned files and
    handoff-manifest.json. write_handoff_manifest() is provided for this purpose.
    """
    _validate_run_id(run_id)
    if not callable(build_stage):
        raise TypeError("build_stage must be callable.")
    root, destination, handoff_rel = _root_and_destination(scope)
    with _publish_lock(root, lock_dir=lock_dir, timeout=lock_timeout):
        root_info = os.lstat(root)
        if _is_reparse(root, root_info) or not stat.S_ISDIR(root_info.st_mode):
            raise PublishSafetyError("repository_root changed or became unsafe.")
        orphan_state = _inspect_orphans_unlocked(scope, root, destination)
        if orphan_state.status == "orphans_pending_recovery":
            raise OrphansPendingRecovery()
        if orphan_state.status == "modified_or_extra":
            raise PublishSafetyError("The live handoff has modifications requiring review.", 3)
        if orphan_state.status != "clean":
            raise PublishSafetyError(
                orphan_state.message or f"The existing handoff is not safely owned: {orphan_state.status}",
                2,
            )
        initial = inspect_handoff_destination(_make_scope(root, destination, scope))
        if initial.status == "modified_or_extra":
            raise PublishSafetyError("The existing handoff has modified or extra files; explicit review is required.", 3)
        if initial.status not in {"absent", "owned_clean"}:
            raise PublishSafetyError(f"The existing handoff is not safely owned: {initial.status} ({initial.message})")

        stage_dir = root / f"{_STAGE_PREFIX}{run_id}"
        prev_dir = root / f"{_PREV_PREFIX}{run_id}"
        if os.path.lexists(stage_dir) or os.path.lexists(prev_dir):
            raise PublishSafetyError("Run-specific stage or previous-generation path already exists.")
        created_parents: list[Path] = []
        stage_created = False
        preserve_stage = False
        try:
            os.mkdir(stage_dir)
            stage_created = True
            _write_new_file(stage_dir / HANDOFF_MARKER_FILENAME, _provisional_marker(run_id))
            build_stage(stage_dir, run_id)
            if not os.path.lexists(stage_dir / HANDOFF_MANIFEST_FILENAME):
                raise PublishSafetyError("build_stage did not write handoff-manifest.json.")
            _finalize_stage(stage_dir, run_id)

            _revalidate_snapshots(tuple(source_snapshots))
            _check_path_for_swap(root, destination, handoff_rel)
            _assert_no_reparse_points(stage_dir, require_exists=True)
            stage_info = os.lstat(stage_dir)
            if _is_reparse(stage_dir, stage_info) or not stat.S_ISDIR(stage_info.st_mode):
                raise PublishSafetyError("Staging directory changed into an unsafe object.")
            parent = destination.parent
            if os.path.lexists(parent):
                _assert_no_reparse_points(parent, require_exists=True)
                parent_info = os.lstat(parent)
                if _is_reparse(parent, parent_info) or not stat.S_ISDIR(parent_info.st_mode):
                    raise PublishSafetyError("Handoff parent is not a safe directory.")
            else:
                parent_rel = Path(handoff_rel).parent.as_posix()
                created_parents = _ensure_nested_parents(root, "" if parent_rel == "." else parent_rel)
                parent_info = os.lstat(parent)
            if stage_info.st_dev != parent_info.st_dev:
                raise PublishSafetyError("Staging directory and handoff parent are not on the same volume.")
            if os.path.lexists(prev_dir):
                raise PublishSafetyError("Previous-generation path already exists.")

            # Step 7a: rename existing handoff to its direct-child backup.
            if os.path.lexists(destination):
                _assert_no_reparse_points(destination, require_exists=True)
                current_info = os.lstat(destination)
                if _is_reparse(destination, current_info) or not stat.S_ISDIR(current_info.st_mode):
                    raise PublishSafetyError("handoff_root became a reparse point or non-directory.")
                try:
                    _retry_operation(lambda: os.rename(destination, prev_dir))
                except OSError as exc:
                    _remove_owned_tree(stage_dir, verify_clean=True)
                    stage_created = False
                    _unwind_created_parents(created_parents)
                    raise PublishSwapError(f"Could not move the previous handoff aside: {exc}", rolled_back=True, stage_dir=stage_dir) from exc

            # Step 7b: explicitly assert absence; POSIX rename may replace an empty dir.
            if os.path.lexists(destination):
                preserve_stage = os.path.lexists(prev_dir)
                raise PublishSwapError(
                    "Destination appeared before stage promotion; refusing to overwrite it.",
                    rolled_back=not preserve_stage,
                    prev_dir=prev_dir if preserve_stage else None,
                    stage_dir=stage_dir,
                )
            try:
                _retry_operation(lambda: os.rename(stage_dir, destination))
                stage_created = False
            except (OSError, PublishSafetyError) as exc:
                if os.path.lexists(prev_dir):
                    try:
                        if os.path.lexists(destination):
                            raise OSError(errno.EEXIST, "destination appeared before rollback")
                        _retry_operation(lambda: os.rename(prev_dir, destination))
                        _remove_owned_tree(stage_dir, verify_clean=True)
                        stage_created = False
                        _unwind_created_parents(created_parents)
                    except (OSError, PublishSafetyError) as rollback_exc:
                        preserve_stage = True
                        raise PublishSwapError(
                            f"Stage promotion failed ({exc}); rollback also failed ({rollback_exc}).",
                            rolled_back=False,
                            prev_dir=prev_dir if os.path.lexists(prev_dir) else None,
                            stage_dir=stage_dir,
                        ) from rollback_exc
                    if isinstance(exc, PublishSafetyError):
                        raise
                    raise PublishSwapError(
                        f"Stage promotion failed; previous handoff was restored: {exc}",
                        rolled_back=True,
                        stage_dir=stage_dir,
                    ) from exc
                if isinstance(exc, PublishSafetyError):
                    raise
                _remove_owned_tree(stage_dir, verify_clean=True)
                stage_created = False
                _unwind_created_parents(created_parents)
                raise PublishSwapError(
                    f"Stage promotion failed with no previous handoff to restore: {exc}",
                    rolled_back=True,
                    stage_dir=stage_dir,
                ) from exc

            warnings: list[str] = []
            leftover: Optional[Path] = None
            if os.path.lexists(prev_dir):
                previous = _inspect_folder(prev_dir)
                if previous.status != "owned_clean":
                    warnings.append("Previous handoff changed during build; backup preserved")
                    leftover = prev_dir
                else:
                    try:
                        _remove_owned_tree(prev_dir, verify_clean=True)
                    except PublishError:
                        warnings.append("Previous handoff could not be safely deleted; backup preserved")
                        leftover = prev_dir
            return PublishResult(destination, run_id, tuple(warnings), leftover, 0)
        except BaseException:
            if stage_created and not preserve_stage and os.path.lexists(stage_dir):
                try:
                    stage_state = _inspect_folder(stage_dir, allow_provisional_stage=True)
                    if stage_state.status in {"owned_partial_stage", "owned_clean"}:
                        _remove_owned_tree(stage_dir, verify_clean=(stage_state.status == "owned_clean"))
                except (OSError, PublishError):
                    pass
            if not preserve_stage:
                _unwind_created_parents(created_parents)
            raise


__all__ = [
    "AmbiguousOrphansError", "FILE_CHUNK_BYTES", "HANDOFF_MANIFEST_FILENAME", "HANDOFF_MARKER_FILENAME",
    "HashSnapshot", "HandoffInspection", "MAX_HANDOFF_MANIFEST_BYTES", "MAX_MARKER_BYTES",
    "OrphanEntry", "OrphanInspection", "OrphansPendingRecovery", "PublishError", "PublishLockError",
    "PublishResult", "PublishSafetyError", "PublishSwapError", "RUN_ID_RE", "SourceDriftError",
    "StatSnapshot", "hash_source_raw", "inspect_handoff_destination", "inspect_orphaned_handoff_dirs",
    "make_run_id", "marker_identity_sha256", "publish_handoff", "reclaim_orphaned_handoff_dirs",
    "write_handoff_manifest",
]
