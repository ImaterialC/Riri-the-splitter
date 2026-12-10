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

from . import repo_doc_banner, repo_ledger
from .repo_inventory import HANDOFF_MANIFEST_FILENAME, HANDOFF_MARKER_FILENAME
from .repo_scope import (
    ROOT_POINTER_FILENAME,
    find_case_insensitive_collision,
    is_verified_macos_root_symlink,
    resolve_handoff_root,
    validate_handoff_parent_and_syntax,
)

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


class PublishCollisionError(PublishError):
    def __init__(
        self,
        message: str,
        *,
        colliding_paths: tuple[str, ...] = (),
        handoff_rel: str = "",
    ) -> None:
        super().__init__(message, 3)
        self.status = "collision_detected"
        self.colliding_paths = tuple(colliding_paths)
        self.handoff_rel = handoff_rel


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
    injected_docs: tuple[str, ...] = ()
    stripped_docs: tuple[str, ...] = ()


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
        is_macos_alias = is_verified_macos_root_symlink(current, info)
        if _is_reparse(current, info) and not is_macos_alias:
            raise PublishSafetyError(f"Path crosses a symlink, junction, or reparse point: {current}")
        if index < len(parts) - 1 and not is_macos_alias and not stat.S_ISDIR(info.st_mode):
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
    directory_input = (
        Path(lock_dir)
        if lock_dir is not None
        else Path(os.path.realpath(tempfile.gettempdir())) / "riri-handoff-locks"
    )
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
            or manifest.get("schema_version") not in {1, 2}
        ):
            return HandoffInspection("unowned_or_corrupt", folder, run_id, "Manifest schema_version is unsupported.")
        if manifest.get("schema_version") == 2 and manifest.get("layout_version") not in {2, 3, 4}:
            return HandoffInspection("unowned_or_corrupt", folder, run_id, "Manifest schema_version 2 requires layout_version 2, 3, or 4.")
        if manifest.get("schema_version", 1) == 1 and manifest.get("layout_version") in {2, 3, 4}:
            return HandoffInspection("unowned_or_corrupt", folder, run_id, "Manifest schema_version 1 cannot declare layout_version 2, 3, or 4.")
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
    """Verify the marker, raw manifest binding (or external ledger for AI-Only), and all owned descendants."""
    try:
        root, destination, relative = _root_and_destination(scope)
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
        if not os.path.lexists(destination / HANDOFF_MARKER_FILENAME):
            try:
                ledger_entry = repo_ledger.load_ledger_entry(root, relative)
            except repo_ledger.LedgerError as exc:
                return HandoffInspection("unsafe_reparse_or_unreadable", destination, message=str(exc))
            if ledger_entry is not None:
                ledger_insp = repo_ledger.inspect_handoff_against_ledger(
                    root, relative, ledger_entry, include_pointer=True,
                )
                return HandoffInspection(
                    ledger_insp.status,
                    destination,
                    run_id=ledger_entry.get("run_id"),
                    message=ledger_insp.message,
                    owned_artifacts=ledger_insp.owned_artifacts,
                )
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



def clear_readonly_for_owned_tree(folder: Path, *, verified_clean: bool = False) -> None:
    """Clear READONLY only on entries in a completely manifest-verified tree."""
    if not verified_clean:
        inspection = _inspect_folder(folder)
        if inspection.status != "owned_clean":
            raise PublishSafetyError(
                "Refusing to change attributes on a handoff that is not manifest-verified and clean.",
                3 if inspection.status == "modified_or_extra" else 2,
            )
    if not verified_clean:
        _assert_no_reparse_points(folder, require_exists=True)
    if os.name != "nt":
        return
    def walk_error(error: OSError) -> None:
        raise PublishSafetyError(f"Could not inspect verified handoff tree: {error}") from error

    try:
        root_info = os.lstat(folder)
    except OSError as exc:
        raise PublishSafetyError(f"Could not inspect verified handoff root {folder}: {exc}") from exc
    if _is_reparse(folder, root_info) or not stat.S_ISDIR(root_info.st_mode):
        raise PublishSafetyError(f"Refusing READONLY pre-clear on an unsafe handoff root: {folder}")
    for current, directories, filenames in os.walk(
        folder, topdown=True, followlinks=False, onerror=walk_error
    ):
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


def recycle_owned_tree_to_trash(folder: Path, *, verified_clean: bool = False) -> Path:
    """Move one fully manifest-verified handoff directory to OS Trash."""
    if not verified_clean:
        before = _inspect_folder(folder)
        if before.status != "owned_clean":
            raise PublishSafetyError(
                "Refusing to recycle a modified, extra, unowned, or corrupt handoff.",
                3 if before.status == "modified_or_extra" else 2,
            )
    clear_readonly_for_owned_tree(folder, verified_clean=verified_clean)
    from . import trash
    try:
        return trash.move_to_trash(folder, readonly_cleared=verified_clean)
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
                if kind == "stage" and inspected.status not in {"owned_clean", "owned_partial_stage"}:
                    try:
                        reservation = repo_ledger.load_stage_reservation(root, path.name)
                    except repo_ledger.LedgerError as exc:
                        entries.append(OrphanEntry(path, kind, suffix, None, "unsafe_or_unowned", str(exc)))
                        continue
                    if (
                        reservation is not None
                        and reservation.get("repo_key") == repo_ledger.canonical_repo_key(root)
                        and reservation.get("stage_dir_name") == path.name
                        and reservation.get("run_id") == suffix
                    ):
                        entries.append(OrphanEntry(path, kind, suffix, suffix, "owned_partial_stage", "Externally reserved AI-Only stage."))
                        continue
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


def _check_v2_dir_collision(root: Path, rel: str) -> bool:
    """Return True if rel (or a Windows case-variant) exists on disk."""
    if find_case_insensitive_collision(root, rel) is not None:
        return True
    target = root.joinpath(*rel.split("/"))
    return os.path.lexists(target)


def _check_v2_pointer_collision(root: Path, rel: str) -> bool:
    if find_case_insensitive_collision(root, rel) is not None:
        return True
    return os.path.lexists(root / rel)


def _is_v2_full_integrity_dir(path: Path) -> tuple[bool, Optional[HandoffInspection]]:
    """Return (is_v2_full_integrity, inspection) if path carries a v2.0 marker+manifest."""
    if not os.path.isdir(path) or _is_reparse(path):
        return False, None
    marker_path = path / HANDOFF_MARKER_FILENAME
    manifest_path = path / HANDOFF_MANIFEST_FILENAME
    if not (os.path.lexists(marker_path) and os.path.lexists(manifest_path)):
        return False, None
    try:
        raw = _read_raw_bounded(manifest_path, MAX_HANDOFF_MANIFEST_BYTES)
        manifest = _json_object(raw, "Handoff manifest")
    except (OSError, PublishError):
        return False, None
    if manifest.get("schema_version") == 2 and manifest.get("layout_version") in {2, 3, 4}:
        return True, _inspect_folder(path)
    return False, None


@dataclass(frozen=True)
class ResolvedV2Target:
    requested_handoff_rel: str
    allocated_handoff_rel: str
    allocated_pointer_rel: Optional[str]
    existing_entry: Optional[dict[str, Any]]
    needs_dir_alloc: bool
    needs_ptr_alloc: bool


def resolve_v2_target(
    repository_root: Path,
    requested_handoff_rel: str,
    *,
    emit_root_pointer: bool = True,
    on_collision: str = "fail",
    full_integrity: bool = False,
    ledger_dir: Optional[Path] = None,
) -> ResolvedV2Target:
    """Resolve destination handoff and pointer paths with collision safety & ledger reuse."""
    try:
        root, norm_req, req_path = validate_handoff_parent_and_syntax(repository_root, requested_handoff_rel)
    except Exception as exc:
        raise PublishSafetyError(f"Repository Mode rejected unsafe scope: {exc}", 2) from exc

    if on_collision not in {"fail", "sibling"}:
        raise PublishSafetyError(f"Unsupported --on-collision policy: {on_collision!r}", 2)

    existing = repo_ledger.load_ledger_entry(root, norm_req, ledger_dir=ledger_dir)
    if existing is not None:
        if existing.get("pending_publish") is not None:
            raise OrphansPendingRecovery("Interrupted v2 handoff publication requires recovery (--recover-orphans).")
        inspection = repo_ledger.inspect_handoff_against_ledger(root, norm_req, existing, include_pointer=True)
        if inspection.status == "modified_or_extra":
            raise PublishSafetyError(inspection.message or "Existing handoff has modified or extra files.", 3)
        if inspection.status not in {"owned_clean", "absent"}:
            raise PublishSafetyError(inspection.message or "Existing handoff is not safely owned.", 2)
        ptr_rel: Optional[str] = None
        needs_ptr_alloc = False
        if emit_root_pointer:
            prev_ptr_rec = existing.get("root_pointer")
            prev_ptr_rel = prev_ptr_rec.get("rel_path") if isinstance(prev_ptr_rec, Mapping) else None
            is_v2_1_ptr = isinstance(prev_ptr_rel, str) and (
                prev_ptr_rel == ROOT_POINTER_FILENAME
                or re.fullmatch(r"AI_CODE_SLICES_[2-9]\.md", prev_ptr_rel) is not None
            )
            if is_v2_1_ptr:
                ptr_rel = prev_ptr_rel
            else:
                if _check_v2_pointer_collision(root, ROOT_POINTER_FILENAME):
                    if on_collision == "fail":
                        raise PublishCollisionError(
                            f"Collision detected at '{ROOT_POINTER_FILENAME}'. Remove it, pass --no-root-pointer, or use --on-collision=sibling.",
                            colliding_paths=(ROOT_POINTER_FILENAME,),
                            handoff_rel=norm_req,
                        )
                    ptr_rel = _pick_free_pointer_slot(root)
                    needs_ptr_alloc = True
                else:
                    ptr_rel = ROOT_POINTER_FILENAME
        return ResolvedV2Target(norm_req, norm_req, ptr_rel, existing, False, needs_ptr_alloc)

    if on_collision == "sibling":
        reusable = repo_ledger.find_reusable_sibling_entry(root, norm_req, ledger_dir=ledger_dir)
        if reusable is not None:
            if reusable.get("pending_publish") is not None:
                raise OrphansPendingRecovery("Interrupted v2 handoff publication requires recovery (--recover-orphans).")
            reused_rel = reusable["handoff_rel"]
            inspection = repo_ledger.inspect_handoff_against_ledger(root, reused_rel, reusable, include_pointer=True)
            if inspection.status == "modified_or_extra":
                raise PublishSafetyError(inspection.message or "Existing sibling handoff has modified or extra files.", 3)
            if inspection.status not in {"owned_clean", "absent"}:
                raise PublishSafetyError(inspection.message or "Existing sibling handoff is not safely owned.", 2)
            ptr_rel = None
            needs_ptr_alloc = False
            if emit_root_pointer:
                prev_ptr_rec = reusable.get("root_pointer")
                prev_ptr_rel = prev_ptr_rec.get("rel_path") if isinstance(prev_ptr_rec, Mapping) else None
                is_v2_1_ptr = isinstance(prev_ptr_rel, str) and (
                    prev_ptr_rel == ROOT_POINTER_FILENAME
                    or re.fullmatch(r"AI_CODE_SLICES_[2-9]\.md", prev_ptr_rel) is not None
                )
                if is_v2_1_ptr:
                    ptr_rel = prev_ptr_rel
                elif _check_v2_pointer_collision(root, ROOT_POINTER_FILENAME):
                    ptr_rel = _pick_free_pointer_slot(root)
                    needs_ptr_alloc = True
                else:
                    ptr_rel = ROOT_POINTER_FILENAME
            return ResolvedV2Target(norm_req, reused_rel, ptr_rel, reusable, False, needs_ptr_alloc)

    # Check if Full Integrity handoff (or corrupt Full Integrity marker) exists on disk without local ledger.
    if full_integrity and find_case_insensitive_collision(root, norm_req) is None and os.path.lexists(req_path):
        has_fi_files = (
            os.path.isdir(req_path)
            and not _is_reparse(req_path)
            and (
                os.path.lexists(req_path / HANDOFF_MARKER_FILENAME)
                or os.path.lexists(req_path / HANDOFF_MANIFEST_FILENAME)
            )
        )
        if has_fi_files:
            fi_insp = _inspect_folder(req_path)
            if fi_insp.status == "modified_or_extra":
                raise PublishSafetyError(fi_insp.message or "Existing handoff has modified or extra files.", 3)
            if fi_insp.status in {"unowned_or_corrupt", "unsafe_reparse_or_unreadable"}:
                raise PublishSafetyError(fi_insp.message or "Existing Full Integrity handoff is corrupt or unowned.", 2)
            if fi_insp.status == "owned_clean":
                ptr_rel = None
                needs_ptr_alloc = False
                if emit_root_pointer:
                    if _check_v2_pointer_collision(root, ROOT_POINTER_FILENAME):
                        if on_collision == "fail":
                            raise PublishCollisionError(
                                f"Collision detected at '{ROOT_POINTER_FILENAME}'. Remove it, pass --no-root-pointer, or use --on-collision=sibling.",
                                colliding_paths=(ROOT_POINTER_FILENAME,),
                                handoff_rel=norm_req,
                            )
                        ptr_rel = _pick_free_pointer_slot(root)
                        needs_ptr_alloc = True
                    else:
                        ptr_rel = ROOT_POINTER_FILENAME
                return ResolvedV2Target(norm_req, norm_req, ptr_rel, None, False, needs_ptr_alloc)

    dir_collides = _check_v2_dir_collision(root, norm_req)
    ptr_collides = emit_root_pointer and _check_v2_pointer_collision(root, ROOT_POINTER_FILENAME)
    if dir_collides or ptr_collides:
        colliding: list[str] = []
        if dir_collides:
            case_hit = find_case_insensitive_collision(root, norm_req)
            colliding.append(case_hit.relative_to(root).as_posix() if case_hit is not None else norm_req)
        if ptr_collides:
            case_hit = find_case_insensitive_collision(root, ROOT_POINTER_FILENAME)
            colliding.append(case_hit.name if case_hit is not None else ROOT_POINTER_FILENAME)
        if on_collision == "fail":
            joined = ", ".join(f"'{p}'" for p in colliding)
            raise PublishCollisionError(
                f"Collision with existing unowned path(s) {joined}. "
                "Use --repo-handoff-dir to pick a different folder, remove the conflicting file(s) manually, "
                "or pass --on-collision=sibling.",
                colliding_paths=tuple(colliding),
                handoff_rel=norm_req,
            )
        alloc_rel = _pick_free_handoff_slot(root, norm_req) if dir_collides else norm_req
        alloc_ptr: Optional[str] = None
        if emit_root_pointer:
            alloc_ptr = _pick_free_pointer_slot(root) if ptr_collides else ROOT_POINTER_FILENAME
        return ResolvedV2Target(norm_req, alloc_rel, alloc_ptr, None, dir_collides, bool(emit_root_pointer and ptr_collides))

    return ResolvedV2Target(
        norm_req,
        norm_req,
        ROOT_POINTER_FILENAME if emit_root_pointer else None,
        None,
        False,
        False,
    )


def _pick_free_handoff_slot(root: Path, base_rel: str) -> str:
    for slot in range(2, 10):
        candidate = f"{base_rel}-{slot}"
        if not _check_v2_dir_collision(root, candidate):
            return candidate
    raise PublishSafetyError(
        f"All sibling handoff slots '{base_rel}-2'..'9' are occupied; remove unused directories or choose --repo-handoff-dir.",
        3,
    )


def _pick_free_pointer_slot(root: Path) -> str:
    for slot in range(2, 10):
        candidate = f"AI_CODE_SLICES_{slot}.md"
        if not _check_v2_pointer_collision(root, candidate):
            return candidate
    raise PublishSafetyError(
        "All sibling pointer slots 'AI_CODE_SLICES_2.md'..'9.md' are occupied; remove unused files or pass --no-root-pointer.",
        3,
    )


def _atomic_reserve_sibling_dir(root: Path, base_rel: str, initial_rel: str) -> tuple[str, Path]:
    """Reserve a free sibling handoff directory atomically via os.mkdir(exist_ok=False)."""
    candidates = [initial_rel] + [
        f"{base_rel}-{slot}" for slot in range(2, 10) if f"{base_rel}-{slot}" != initial_rel
    ]
    for rel in candidates:
        if find_case_insensitive_collision(root, rel) is not None:
            continue
        target = root.joinpath(*rel.split("/"))
        parent_rel = Path(rel).parent.as_posix()
        if parent_rel not in {"", "."}:
            _ensure_nested_parents(root, parent_rel)
        try:
            os.mkdir(target)
            return rel, target
        except FileExistsError:
            continue
    raise PublishSafetyError(
        f"All sibling handoff slots '{base_rel}-2'..'9' are occupied.",
        3,
    )


def _atomic_reserve_sibling_pointer(root: Path, initial_rel: str) -> tuple[str, Path]:
    """Reserve a free sibling root pointer atomically via os.open(O_CREAT|O_EXCL)."""
    candidates = [initial_rel] + [
        f"AI_CODE_SLICES_{slot}.md" for slot in range(2, 10) if f"AI_CODE_SLICES_{slot}.md" != initial_rel
    ]
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    for rel in candidates:
        if find_case_insensitive_collision(root, rel) is not None:
            continue
        target = root / rel
        try:
            fd = os.open(os.fspath(target), flags, 0o600)
            os.close(fd)
            return rel, target
        except FileExistsError:
            continue
    raise PublishSafetyError(
        "All sibling root pointer slots 'AI_CODE_SLICES_2.md'..'9.md' are occupied.",
        3,
    )


def _remove_unverified_stage_tree(path: Path) -> None:
    """Safely remove a Riri-created stage/prev directory (AI-Only or Full Integrity)."""
    if not os.path.lexists(path):
        return
    _assert_no_reparse_points(path, require_exists=True)
    _remove_owned_tree(path, verify_clean=False)


def _write_pointer_atomic(root: Path, pointer_rel: str, payload: bytes, run_id: str) -> dict[str, Any]:
    target = root / pointer_rel
    _assert_no_reparse_points(root, require_exists=True)
    tmp = root / f".{pointer_rel}.{run_id}.tmp"
    _write_new_file(tmp, payload)
    try:
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return {
        "rel_path": pointer_rel,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "byte_size": len(payload),
    }


def _verify_dir_matches_pending(destination: Path, pending: Mapping[str, Any]) -> bool:
    if not os.path.lexists(destination):
        return False
    try:
        _assert_no_reparse_points(destination, require_exists=True)
        info = os.lstat(destination)
        if _is_reparse(destination, info) or not stat.S_ISDIR(info.st_mode):
            return False
        actual_files: dict[str, dict[str, Any]] = {}
        actual_dirs: set[str] = set()
        for current, dirnames, filenames in os.walk(destination, topdown=True, followlinks=False):
            cur = Path(current)
            for d in dirnames:
                child = cur / d
                cinfo = os.lstat(child)
                if _is_reparse(child, cinfo) or not stat.S_ISDIR(cinfo.st_mode):
                    return False
                actual_dirs.add(child.relative_to(destination).as_posix())
            for f in filenames:
                child = cur / f
                cinfo = os.lstat(child)
                if _is_reparse(child, cinfo) or not stat.S_ISREG(cinfo.st_mode) or getattr(cinfo, "st_nlink", 1) > 1:
                    return False
                rel = child.relative_to(destination).as_posix()
                digest, size = hash_source_raw(child)
                actual_files[rel] = {"sha256": digest, "byte_size": size}
        return (
            actual_files == dict(pending.get("owned_artifacts", {}))
            and actual_dirs == set(pending.get("owned_dirs", []))
        )
    except (OSError, PublishError):
        return False


def _verify_pointer_matches_record(root: Path, ptr_rec: Optional[Mapping[str, Any]]) -> bool:
    if ptr_rec is None:
        return True
    ptr_path = root / str(ptr_rec["rel_path"])
    if not os.path.lexists(ptr_path):
        return False
    try:
        _assert_no_reparse_points(ptr_path, require_exists=True)
        info = os.lstat(ptr_path)
        if _is_reparse(ptr_path, info) or not stat.S_ISREG(info.st_mode) or getattr(info, "st_nlink", 1) > 1:
            return False
        digest, size = hash_source_raw(ptr_path)
        return digest == ptr_rec["sha256"] and size == ptr_rec["byte_size"]
    except (OSError, PublishError):
        return False


def inspect_v2_orphans_for_repo(
    repository_root: Path,
    *,
    ledger_dir: Optional[Path] = None,
) -> OrphanInspection:
    """Check both root stage/prev dirs and external ledger pending_publish states."""
    root = Path(os.path.realpath(os.fspath(repository_root)))
    orphans = _orphan_names(root)
    pending_entries = [
        entry for entry in repo_ledger.list_entries_for_repo(root, ledger_dir=ledger_dir)
        if entry.get("pending_publish") is not None
    ]
    if not orphans and not pending_entries:
        return OrphanInspection("clean", (), "absent")
    entries = tuple(
        OrphanEntry(path, kind, suffix, suffix, "owned_partial_stage", "Interrupted publication artifact.")
        for path, kind, suffix in orphans
    )
    return OrphanInspection("orphans_pending_recovery", entries, "absent", "Pending publication recovery required.")


def _prepare_doc_mutations(
    root: Path,
    allocated_rel: str,
    doc_banner_mode: str,
    previous_entry: Optional[Mapping[str, Any]],
) -> tuple[list[repo_doc_banner.DocMutationPlan], list[str], list[str]]:
    """Plan all doc banner injections and deselection strips under locks.

    Returns (plans, skipped_warnings, missing_prev_backups_to_drop).
    """
    norm_mode = repo_doc_banner.normalize_doc_banner_mode(doc_banner_mode)
    requested_docs = repo_doc_banner.target_filenames_for_mode(norm_mode)
    prev_docs: dict[str, Any] = (
        dict(previous_entry.get("doc_injections", {}))
        if isinstance(previous_entry, Mapping) and isinstance(previous_entry.get("doc_injections"), Mapping)
        else {}
    )
    plans: list[repo_doc_banner.DocMutationPlan] = []
    warnings: list[str] = []
    missing_prev_backups: list[str] = []

    try:
        for rel in requested_docs:
            plan, insp = repo_doc_banner.plan_doc_injection(
                root,
                rel,
                allocated_rel,
                previous_record=prev_docs.get(rel),
            )
            if plan is not None:
                plans.append(plan)
            elif insp.status in {"skipped_symlink", "skipped_case_variant"}:
                warnings.append(f"{rel}: {insp.reason}")

        for rel, prev_rec in sorted(prev_docs.items()):
            if rel in requested_docs:
                continue
            plan, insp = repo_doc_banner.plan_doc_strip(root, rel, record=prev_rec)
            if plan is not None:
                plans.append(plan)
            elif insp.status == "missing":
                bak = str(prev_rec.get("backup_filename", ""))
                if bak:
                    missing_prev_backups.append(bak)
    except repo_doc_banner.DocBannerError as exc:
        raise PublishSafetyError(str(exc), exc.exit_code) from exc

    return plans, warnings, missing_prev_backups


def _roll_forward_pending_doc_actions(
    root: Path,
    pending: Mapping[str, Any],
) -> None:
    """Complete any remaining doc inject/strip actions during Roll-Forward-After-Swap."""
    actions = pending.get("doc_actions", [])
    if not isinstance(actions, list) or not actions:
        return
    prev_docs = pending.get("previous_doc_injections", {})
    if not isinstance(prev_docs, Mapping):
        prev_docs = {}
    for act in actions:
        if not isinstance(act, Mapping):
            continue
        action = str(act["action"])
        rel = str(act["rel_path"])
        pre_sha = str(act["pre_sha256"])
        post_sha = str(act["post_sha256"])
        handoff_rel = str(act["handoff_rel"])
        bak = str(act.get("backup_filename") or "") or None
        try:
            insp = repo_doc_banner.inspect_doc_target(
                root,
                rel,
                require_writable=True,
                expected_injected_text=(
                    str(prev_docs[rel]["injected_text"])
                    if isinstance(prev_docs.get(rel), Mapping)
                    and isinstance(prev_docs[rel].get("injected_text"), str)
                    else None
                ),
                backup_filename=bak,
            )
        except repo_doc_banner.DocBannerError as exc:
            raise PublishSafetyError(str(exc), exc.exit_code) from exc
        if insp.status != "ready":
            raise PublishSafetyError(
                f"Cannot roll forward doc banner action for {rel}: {insp.reason or insp.status}",
                3,
            )
        if insp.raw_sha256 == post_sha:
            continue
        if insp.raw_sha256 != pre_sha:
            raise PublishSafetyError(
                f"Refusing to overwrite {rel} during recovery: file changed after interrupted publish.",
                3,
            )
        try:
            if action == "inject":
                prev_rec = prev_docs.get(rel)
                expected_existing = (
                    str(prev_rec["handoff_rel"])
                    if isinstance(prev_rec, Mapping) and isinstance(prev_rec.get("handoff_rel"), str)
                    else None
                )
                target_bytes, _digest12, _had_existing = repo_doc_banner.inject_banner_bytes(
                    insp.raw_bytes,
                    rel_path=rel,
                    target=insp.target,
                    handoff_rel=handoff_rel,
                    expected_existing_handoff_rel=expected_existing,
                    expected_injected_text=(
                        str(prev_rec["injected_text"])
                        if isinstance(prev_rec, Mapping) and isinstance(prev_rec.get("injected_text"), str)
                        else None
                    ),
                    backup_filename=bak,
                )
            else:
                prev_rec = prev_docs.get(rel)
                target_bytes, _stripped = repo_doc_banner.strip_banner_bytes(
                    insp.raw_bytes,
                    rel_path=rel,
                    target=insp.target,
                    expected_handoff_rel=handoff_rel,
                    injected_text=str(act.get("injected_text", "")),
                    post_inject_sha256=(
                        str(prev_rec.get("post_inject_sha256", ""))
                        if isinstance(prev_rec, Mapping) else None
                    ) or None,
                    original_sha256=(
                        str(prev_rec.get("original_sha256", ""))
                        if isinstance(prev_rec, Mapping) else None
                    ) or None,
                    expected_stripped_sha256=(
                        str(prev_rec.get("expected_stripped_sha256", ""))
                        if isinstance(prev_rec, Mapping) else None
                    ) or None,
                    backup_filename=bak,
                )
            if hashlib.sha256(target_bytes).hexdigest() != post_sha:
                raise PublishSafetyError(
                    f"Roll-forward digest mismatch while recovering {rel}; refusing to write.",
                    3,
                )
            repo_doc_banner.atomic_write_doc_with_toctou_guard(
                root,
                rel,
                target_bytes,
                expected_pre_sha256=pre_sha,
                expected_pre_size=int(act["pre_byte_size"]),
                expected_st_mode=insp.st_mode,
                expected_st_dev=insp.st_dev,
                expected_st_ino=insp.st_ino,
                retry_fn=_retry_operation,
            )
        except repo_doc_banner.DocBannerError as exc:
            raise PublishSafetyError(str(exc), exc.exit_code) from exc


def reclaim_v2_orphans(
    repository_root: Path,
    *,
    ledger_dir: Optional[Path] = None,
    lock_dir: Optional[Path] = None,
    lock_timeout: float = 5.0,
) -> OrphanInspection:
    """Recover interrupted v2 two-phase publications cleanly with zero torn ledgers."""
    root = Path(os.path.realpath(os.fspath(repository_root)))
    with _publish_lock(root, lock_dir=lock_dir, timeout=lock_timeout):
        all_entries = repo_ledger.list_entries_for_repo(root, ledger_dir=ledger_dir)
        handled_dirs: set[Path] = set()
        recovered_any = bool(repo_doc_banner.sweep_stale_doc_temp_files(root))

        for entry in all_entries:
            pending = entry.get("pending_publish")
            if not isinstance(pending, Mapping):
                continue
            handoff_rel = str(pending.get("handoff_rel") or entry["handoff_rel"])
            with repo_ledger.ledger_lock(root, handoff_rel, ledger_dir=ledger_dir, timeout=lock_timeout):
                fresh = repo_ledger.load_ledger_entry(root, handoff_rel, ledger_dir=ledger_dir)
                if fresh is None or fresh.get("pending_publish") is None:
                    continue
                pending = fresh["pending_publish"]
                destination = root.joinpath(*handoff_rel.split("/"))
                stage_name = str(pending.get("stage_dir_name") or "")
                prev_name = str(pending.get("prev_dir_name") or "")
                stage_dir = (root / stage_name) if stage_name.startswith(_STAGE_PREFIX) else None
                prev_dir = (root / prev_name) if prev_name.startswith(_PREV_PREFIX) else None

                new_dir_live = _verify_dir_matches_pending(destination, pending)
                new_ptr_live = _verify_pointer_matches_record(root, pending.get("root_pointer"))

                if new_dir_live and new_ptr_live:
                    # Crash happened after swap & pointer write: ALWAYS roll forward remaining
                    # pending doc injects/strips (guarded by pre-action hash), then promote ledger!
                    _roll_forward_pending_doc_actions(root, pending)
                    promoted = dict(fresh)
                    promoted["run_id"] = pending["run_id"]
                    promoted["updated_at_utc"] = pending.get("updated_at_utc", fresh.get("updated_at_utc"))
                    promoted["owned_dirs"] = list(pending["owned_dirs"])
                    promoted["owned_artifacts"] = dict(pending["owned_artifacts"])
                    promoted["split_sources"] = list(pending.get("split_sources", []))
                    promoted["mapped_sources"] = list(pending.get("mapped_sources", []))
                    promoted["root_pointer"] = pending.get("root_pointer")
                    promoted["doc_injections"] = dict(pending.get("doc_injections", {}))
                    for key in ("full_integrity", "layout_version", "pack_manifests_included", "map_hashes", "git_head_sha", "git_ref", "git_dirty"):
                        if key in pending:
                            promoted[key] = pending[key]
                    promoted["pending_publish"] = None
                    promoted["pending_clean"] = False
                    # If pointer was disabled or renamed (e.g. README_riri.md -> AI_CODE_SLICES.md), remove old pointer if intact.
                    prev_ptr = pending.get("previous_root_pointer")
                    new_ptr = pending.get("root_pointer")
                    if isinstance(prev_ptr, Mapping) and (
                        new_ptr is None or str(prev_ptr.get("rel_path")) != str(new_ptr.get("rel_path"))
                    ):
                        old_ptr_path = root / str(prev_ptr["rel_path"])
                        if os.path.lexists(old_ptr_path) and _verify_pointer_matches_record(root, prev_ptr):
                            os.unlink(old_ptr_path)
                    repo_ledger.save_ledger_entry(root, handoff_rel, promoted, ledger_dir=ledger_dir)
                    # Delete backups for any docs stripped during this rolled-forward run.
                    for act in pending.get("doc_actions", []) or []:
                        if isinstance(act, Mapping) and act.get("action") == "strip" and act.get("backup_filename"):
                            try:
                                repo_ledger.delete_doc_backup(root, str(act["backup_filename"]), ledger_dir=ledger_dir)
                            except (OSError, repo_ledger.LedgerError):
                                pass
                    if prev_dir is not None and os.path.lexists(prev_dir):
                        _remove_unverified_stage_tree(prev_dir)
                        handled_dirs.add(prev_dir)
                    if stage_dir is not None and os.path.lexists(stage_dir):
                        _remove_unverified_stage_tree(stage_dir)
                        handled_dirs.add(stage_dir)
                    if stage_name:
                        repo_ledger.delete_stage_reservation(root, stage_name, ledger_dir=ledger_dir)
                    recovered_any = True
                else:
                    # Crash happened before swap (or mid-swap before pointer update): zero repo docs
                    # were touched; roll back standard targets and unlink aborted first-run .bak files.
                    if new_dir_live and (
                        fresh.get("run_id") is None
                        or (prev_dir is not None and os.path.lexists(prev_dir))
                    ):
                        _remove_unverified_stage_tree(destination)
                    if not os.path.lexists(destination) and prev_dir is not None and os.path.lexists(prev_dir):
                        _retry_operation(lambda: os.rename(prev_dir, destination))
                        handled_dirs.add(prev_dir)
                    if stage_dir is not None and os.path.lexists(stage_dir):
                        _remove_unverified_stage_tree(stage_dir)
                        handled_dirs.add(stage_dir)
                    if stage_name:
                        repo_ledger.delete_stage_reservation(root, stage_name, ledger_dir=ledger_dir)
                    for act in pending.get("doc_actions", []) or []:
                        if isinstance(act, Mapping) and act.get("created_new_backup") and act.get("backup_filename"):
                            try:
                                repo_ledger.delete_doc_backup(root, str(act["backup_filename"]), ledger_dir=ledger_dir)
                            except (OSError, repo_ledger.LedgerError):
                                pass
                    # Remove newly reserved empty pointer/dir if this was a brand-new allocation.
                    if fresh.get("run_id") is None:
                        if pending.get("allocated_new_dir") and os.path.isdir(destination):
                            try:
                                if not any(destination.iterdir()):
                                    os.rmdir(destination)
                            except OSError:
                                pass
                        if pending.get("allocated_new_ptr") and isinstance(pending.get("root_pointer"), Mapping):
                            p = root / str(pending["root_pointer"]["rel_path"])
                            try:
                                if os.path.isfile(p) and os.lstat(p).st_size == 0:
                                    os.unlink(p)
                            except OSError:
                                pass
                        repo_ledger.delete_ledger_entry(root, handoff_rel, ledger_dir=ledger_dir)
                    else:
                        restored = dict(fresh)
                        restored["pending_publish"] = None
                        repo_ledger.save_ledger_entry(root, handoff_rel, restored, ledger_dir=ledger_dir)
                    recovered_any = True

        # Clean up any leftover orphan stage/prev directories on disk that weren't in pending_publish.
        for orphan_path, kind, suffix in _orphan_names(root):
            if orphan_path in handled_dirs or not os.path.lexists(orphan_path):
                continue
            if not suffix:
                raise PublishSafetyError(f"Unsafe orphan directory with invalid run_id: {orphan_path.name}")
            _assert_no_reparse_points(orphan_path, require_exists=True)
            info = os.lstat(orphan_path)
            if _is_reparse(orphan_path, info) or not stat.S_ISDIR(info.st_mode):
                raise PublishSafetyError(f"Unsafe orphan entry: {orphan_path.name}")
            if (orphan_path / HANDOFF_MARKER_FILENAME).exists():
                insp = _inspect_folder(orphan_path, allow_provisional_stage=(kind == "stage"))
                if insp.status in {"owned_clean", "owned_partial_stage"}:
                    _remove_owned_tree(orphan_path, verify_clean=(insp.status == "owned_clean"))
                    if kind == "stage":
                        repo_ledger.delete_stage_reservation(root, orphan_path.name, ledger_dir=ledger_dir)
                    recovered_any = True
                    continue
                raise PublishSafetyError(
                    f"Unsafe or unowned orphan directory preserved for manual inspection: {orphan_path.name}. "
                    f"{insp.message or insp.status}"
                )
            # AI-Only stages have no in-repository marker; require exact
            # external reservation proof before removing them.
            if kind == "stage":
                try:
                    reservation = repo_ledger.load_stage_reservation(
                        root, orphan_path.name, ledger_dir=ledger_dir,
                    )
                except repo_ledger.LedgerError as exc:
                    raise PublishSafetyError(
                        f"Invalid stage reservation; stage preserved for manual inspection: {orphan_path.name}."
                    ) from exc
                if reservation is None:
                    raise PublishSafetyError(
                        f"Unowned markerless stage preserved for manual inspection: {orphan_path.name}. "
                        "Inspect its contents and remove it manually only after confirming ownership."
                    )
                if (
                    reservation.get("repo_key") != repo_ledger.canonical_repo_key(root)
                    or reservation.get("run_id") != suffix
                ):
                    raise PublishSafetyError(
                        f"Mismatched stage reservation; stage preserved for manual inspection: {orphan_path.name}."
                    )
                _remove_unverified_stage_tree(orphan_path)
                repo_ledger.delete_stage_reservation(root, orphan_path.name, ledger_dir=ledger_dir)
                recovered_any = True
            else:
                raise PublishSafetyError(f"Orphan backup directory without matching ledger recovery state: {orphan_path.name}")

        return OrphanInspection(
            "recovered" if recovered_any else "clean",
            (),
            "owned_clean" if recovered_any else "absent",
            "Recovered interrupted v2 publication state." if recovered_any else "No orphans present.",
        )


def publish_v2_handoff(
    repository_root: Path,
    requested_handoff_rel: str,
    run_id: str,
    build_stage: Callable[[Path, str, str, Optional[str]], dict[str, Any]],
    *,
    emit_root_pointer: bool = True,
    render_pointer: Optional[Callable[[str], bytes]] = None,
    on_collision: str = "fail",
    full_integrity: bool = False,
    source_snapshots: Sequence[HashSnapshot | StatSnapshot] = (),
    lock_dir: Optional[Path] = None,
    ledger_dir: Optional[Path] = None,
    lock_timeout: float = 5.0,
    fault_hook: Optional[Callable[[str], None]] = None,
    doc_banner_mode: str = "off",
    doc_context: Optional[dict[str, Any]] = None,
) -> PublishResult:
    """Two-phase transactional publish for v2.0 Repository Mode (AI-Only or Full Integrity)."""
    _validate_run_id(run_id)
    root = Path(os.path.realpath(os.fspath(repository_root)))
    with _publish_lock(root, lock_dir=lock_dir, timeout=lock_timeout):
        root_info = os.lstat(root)
        if _is_reparse(root, root_info) or not stat.S_ISDIR(root_info.st_mode):
            raise PublishSafetyError("repository_root changed or became unsafe.")

        orphan_state = inspect_v2_orphans_for_repo(root, ledger_dir=ledger_dir)
        if orphan_state.status == "orphans_pending_recovery":
            raise OrphansPendingRecovery()

        resolved = resolve_v2_target(
            root,
            requested_handoff_rel,
            emit_root_pointer=emit_root_pointer,
            on_collision=on_collision,
            full_integrity=full_integrity,
            ledger_dir=ledger_dir,
        )
        allocated_rel = resolved.allocated_handoff_rel
        allocated_ptr = resolved.allocated_pointer_rel
        effective_emit_root_pointer = bool(emit_root_pointer)

        with repo_ledger.ledger_lock(root, allocated_rel, ledger_dir=ledger_dir, timeout=lock_timeout):
            reserved_dir_path: Optional[Path] = None
            reserved_ptr_path: Optional[Path] = None
            if resolved.needs_dir_alloc:
                allocated_rel, reserved_dir_path = _atomic_reserve_sibling_dir(root, resolved.requested_handoff_rel, allocated_rel)
            if resolved.needs_ptr_alloc and allocated_ptr is not None:
                allocated_ptr, reserved_ptr_path = _atomic_reserve_sibling_pointer(root, allocated_ptr)

            destination = root.joinpath(*allocated_rel.split("/"))
            stage_dir = root / f"{_STAGE_PREFIX}{run_id}"
            prev_dir = root / f"{_PREV_PREFIX}{run_id}"
            if os.path.lexists(stage_dir) or os.path.lexists(prev_dir):
                raise PublishSafetyError("Run-specific stage or previous-generation path already exists.")

            created_parents: list[Path] = []
            stage_created = False
            preserve_stage = False
            stage_reserved = False
            crash_after_directory_swap = False
            created_new_backups: list[str] = []
            try:
                previous_entry = resolved.existing_entry
                doc_plans, doc_warnings, missing_prev_backups = _prepare_doc_mutations(
                    root, allocated_rel, doc_banner_mode, previous_entry,
                )
                planned_injected_docs = tuple(p.rel_path for p in doc_plans if p.action == "inject")
                planned_stripped_docs = tuple(p.rel_path for p in doc_plans if p.action == "strip")
                new_ptr_record: Optional[dict[str, Any]] = None
                if planned_injected_docs:
                    effective_emit_root_pointer = False
                    if reserved_ptr_path is not None:
                        _assert_no_reparse_points(reserved_ptr_path, require_exists=True)
                        reserved_info = os.lstat(reserved_ptr_path)
                        if _is_reparse(reserved_ptr_path, reserved_info) or not stat.S_ISREG(reserved_info.st_mode) or reserved_info.st_size != 0:
                            raise PublishSafetyError("Reserved root pointer changed before doc-banner suppression.")
                        os.unlink(reserved_ptr_path)
                        reserved_ptr_path = None
                    allocated_ptr = None
                    new_ptr_record = None
                if doc_context is not None:
                    doc_context["injected_docs"] = planned_injected_docs
                    doc_context["stripped_docs"] = planned_stripped_docs
                    doc_context["doc_warnings"] = tuple(doc_warnings)

                repo_ledger.save_stage_reservation(
                    root, stage_dir.name, run_id, ledger_dir=ledger_dir,
                )
                stage_reserved = True
                os.mkdir(stage_dir)
                stage_created = True
                if full_integrity:
                    _write_new_file(stage_dir / HANDOFF_MARKER_FILENAME, _provisional_marker(run_id))

                stage_meta = build_stage(stage_dir, run_id, allocated_rel, allocated_ptr)
                ledger_owned_artifacts = dict(stage_meta["owned_artifacts"])
                if full_integrity:
                    if not os.path.lexists(stage_dir / HANDOFF_MANIFEST_FILENAME):
                        raise PublishSafetyError("Full Integrity build_stage did not write handoff-manifest.json.")
                    _finalize_stage(stage_dir, run_id)
                    for meta_name in (HANDOFF_MARKER_FILENAME, HANDOFF_MANIFEST_FILENAME):
                        meta_path = stage_dir / meta_name
                        m_digest, m_size = hash_source_raw(meta_path)
                        ledger_owned_artifacts[meta_name] = {
                            "sha256": m_digest,
                            "byte_size": m_size,
                        }

                _revalidate_snapshots(tuple(source_snapshots))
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
                    parent_rel = Path(allocated_rel).parent.as_posix()
                    created_parents = _ensure_nested_parents(root, "" if parent_rel == "." else parent_rel)
                    parent_info = os.lstat(parent)
                if stage_info.st_dev != parent_info.st_dev:
                    raise PublishSafetyError("Staging directory and handoff parent are not on the same volume.")

                pointer_bytes = b""
                if allocated_ptr is not None:
                    if render_pointer is None:
                        raise PublishSafetyError("render_pointer callback is required when allocated_ptr is set.")
                    pointer_bytes = render_pointer(allocated_rel)
                    new_ptr_record = {
                        "rel_path": allocated_ptr,
                        "sha256": hashlib.sha256(pointer_bytes).hexdigest(),
                        "byte_size": len(pointer_bytes),
                    }

                previous_entry = resolved.existing_entry
                previous_ptr_record = previous_entry.get("root_pointer") if previous_entry else None
                previous_doc_injections: dict[str, dict[str, Any]] = (
                    dict(previous_entry.get("doc_injections", {}))
                    if isinstance(previous_entry, Mapping) and isinstance(previous_entry.get("doc_injections"), Mapping)
                    else {}
                )
                previous_pointer_bytes: Optional[bytes] = None
                if isinstance(previous_ptr_record, Mapping):
                    prev_ptr_path = root / str(previous_ptr_record["rel_path"])
                    if os.path.lexists(prev_ptr_path):
                        try:
                            previous_pointer_bytes = _read_raw_bounded(prev_ptr_path, repo_doc_banner.MAX_DOC_BYTES)
                        except (OSError, PublishError):
                            previous_pointer_bytes = None

                # Pre-Phase 1: Persist initial .bak snapshots ONLY when previous_entry does not
                # already carry an active doc_injections record matching an intact .bak file.
                new_doc_injections: dict[str, dict[str, Any]] = {}
                pending_doc_actions: list[dict[str, Any]] = []
                backups_dir = repo_ledger.resolve_backup_dir(root, ledger_dir=ledger_dir, create=False)
                for plan_item in doc_plans:
                    prev_rec = previous_doc_injections.get(plan_item.rel_path)
                    if plan_item.action == "inject":
                        reuse_existing_bak = False
                        if isinstance(prev_rec, Mapping) and isinstance(prev_rec.get("backup_filename"), str):
                            existing_bak_path = backups_dir / prev_rec["backup_filename"]
                            if os.path.lexists(existing_bak_path):
                                try:
                                    binfo = os.lstat(existing_bak_path)
                                    reuse_existing_bak = (
                                        not _is_reparse(existing_bak_path, binfo)
                                        and stat.S_ISREG(binfo.st_mode)
                                        and getattr(binfo, "st_nlink", 1) <= 1
                                    )
                                except OSError:
                                    reuse_existing_bak = False
                        if reuse_existing_bak and isinstance(prev_rec, Mapping):
                            backup_filename = str(prev_rec["backup_filename"])
                            original_sha256 = str(prev_rec["original_sha256"])
                            original_byte_size = int(prev_rec["original_byte_size"])
                            created_new = False
                        else:
                            backup_bytes = plan_item.pre_bytes
                            if plan_item.had_existing_block:
                                backup_bytes, _ = repo_doc_banner.strip_banner_bytes(
                                    plan_item.pre_bytes,
                                    rel_path=plan_item.rel_path,
                                    target=plan_item.target,
                                    expected_handoff_rel=(str(prev_rec.get("handoff_rel")) if isinstance(prev_rec, Mapping) else None),
                                    backup_filename=(str(prev_rec.get("backup_filename")) if isinstance(prev_rec, Mapping) else None),
                                )
                            backup_filename = repo_ledger.write_doc_backup(
                                root, allocated_rel, plan_item.rel_path, backup_bytes, ledger_dir=ledger_dir,
                            )
                            created_new_backups.append(backup_filename)
                            original_sha256 = str(prev_rec.get("original_sha256")) if isinstance(prev_rec, Mapping) and prev_rec.get("original_sha256") else hashlib.sha256(backup_bytes).hexdigest()
                            original_byte_size = int(prev_rec.get("original_byte_size")) if isinstance(prev_rec, Mapping) and prev_rec.get("original_byte_size") is not None else len(backup_bytes)
                            created_new = True
                        new_doc_injections[plan_item.rel_path] = {
                            "rel_path": plan_item.rel_path,
                            "target": plan_item.target,
                            "handoff_rel": allocated_rel,
                            "injected_text": plan_item.injected_text,
                            "original_sha256": original_sha256,
                            "expected_stripped_sha256": plan_item.expected_stripped_sha256,
                            "original_byte_size": original_byte_size,
                            "post_inject_sha256": plan_item.post_sha256,
                            "post_inject_byte_size": plan_item.post_byte_size,
                            "backup_filename": backup_filename,
                        }
                        pending_doc_actions.append({
                            "action": "inject",
                            "rel_path": plan_item.rel_path,
                            "target": plan_item.target,
                            "handoff_rel": allocated_rel,
                            "pre_sha256": plan_item.pre_sha256,
                            "pre_byte_size": plan_item.pre_byte_size,
                            "post_sha256": plan_item.post_sha256,
                            "post_byte_size": plan_item.post_byte_size,
                            "injected_text": plan_item.injected_text,
                            "backup_filename": backup_filename,
                            "created_new_backup": created_new,
                        })
                    else:
                        strip_bak = str(prev_rec.get("backup_filename", "")) if isinstance(prev_rec, Mapping) else ""
                        pending_doc_actions.append({
                            "action": "strip",
                            "rel_path": plan_item.rel_path,
                            "target": plan_item.target,
                            "handoff_rel": plan_item.handoff_rel,
                            "pre_sha256": plan_item.pre_sha256,
                            "pre_byte_size": plan_item.pre_byte_size,
                            "post_sha256": plan_item.post_sha256,
                            "post_byte_size": plan_item.post_byte_size,
                            "injected_text": plan_item.injected_text,
                            "backup_filename": strip_bak,
                            "created_new_backup": False,
                        })

                repo_key = repo_ledger.canonical_repo_key(root)
                now_utc = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                pending_payload: dict[str, Any] = {
                    "run_id": run_id,
                    "updated_at_utc": now_utc,
                    "stage_dir_name": stage_dir.name,
                    "prev_dir_name": prev_dir.name,
                    "handoff_rel": allocated_rel,
                    "requested_handoff_rel": resolved.requested_handoff_rel,
                    "owned_dirs": list(stage_meta["owned_dirs"]),
                    "owned_artifacts": ledger_owned_artifacts,
                    "split_sources": list(stage_meta["split_sources"]),
                    "mapped_sources": list(stage_meta["mapped_sources"]),
                    "root_pointer": new_ptr_record,
                    "previous_root_pointer": previous_ptr_record,
                    "doc_injections": new_doc_injections,
                    "previous_doc_injections": previous_doc_injections,
                    "doc_actions": pending_doc_actions,
                    "allocated_new_dir": bool(reserved_dir_path is not None),
                    "allocated_new_ptr": bool(reserved_ptr_path is not None),
                    "full_integrity": bool(full_integrity),
                    "layout_version": int(stage_meta.get("layout_version", 3)),
                    "pack_manifests_included": bool(stage_meta.get("pack_manifests_included", False)),
                    "map_hashes": bool(stage_meta.get("map_hashes", False)),
                    "git_head_sha": stage_meta.get("git_head_sha"),
                    "git_ref": stage_meta.get("git_ref"),
                    "git_dirty": stage_meta.get("git_dirty"),
                }

                # Phase 1: Persist pending_publish in external ledger while keeping active intact.
                ledger_record: dict[str, Any] = {
                    "schema_version": repo_ledger.SCHEMA_VERSION,
                    "tool_id": "riri_splitter",
                    "repo_key": repo_key,
                    "repo_root_canonical": str(root),
                    "git_common_dir": stage_meta.get("git_common_dir"),
                    "handoff_rel": allocated_rel,
                    "requested_handoff_rel": resolved.requested_handoff_rel,
                    "run_id": previous_entry.get("run_id") if previous_entry else None,
                    "updated_at_utc": now_utc,
                    "owned_dirs": list(previous_entry.get("owned_dirs", [])) if previous_entry else [],
                    "owned_artifacts": dict(previous_entry.get("owned_artifacts", {})) if previous_entry else {},
                    "split_sources": list(previous_entry.get("split_sources", [])) if previous_entry else [],
                    "mapped_sources": list(previous_entry.get("mapped_sources", [])) if previous_entry else [],
                    "root_pointer": previous_ptr_record,
                    "doc_injections": previous_doc_injections,
                    "full_integrity": bool(previous_entry.get("full_integrity", False)) if previous_entry else bool(full_integrity),
                    "layout_version": int(previous_entry.get("layout_version", stage_meta.get("layout_version", 3))) if previous_entry else int(stage_meta.get("layout_version", 3)),
                    "pack_manifests_included": bool(previous_entry.get("pack_manifests_included", False)) if previous_entry else bool(stage_meta.get("pack_manifests_included", False)),
                    "map_hashes": bool(previous_entry.get("map_hashes", False)) if previous_entry else bool(stage_meta.get("map_hashes", False)),
                    "pending_clean": False,
                    "pending_publish": pending_payload,
                }
                repo_ledger.save_ledger_entry(root, allocated_rel, ledger_record, ledger_dir=ledger_dir)

                if fault_hook is not None:
                    fault_hook("before_swap")

                # Phase 2: Atomic swap of handoff directory + pointer file.
                if reserved_dir_path is not None:
                    _assert_no_reparse_points(reserved_dir_path, require_exists=True)
                    rinfo = os.lstat(reserved_dir_path)
                    if _is_reparse(reserved_dir_path, rinfo) or not stat.S_ISDIR(rinfo.st_mode) or any(reserved_dir_path.iterdir()):
                        raise PublishSafetyError("Reserved sibling handoff directory changed before promotion.")
                    os.rmdir(reserved_dir_path)
                    reserved_dir_path = None
                elif os.path.lexists(destination):
                    _assert_no_reparse_points(destination, require_exists=True)
                    current_info = os.lstat(destination)
                    if _is_reparse(destination, current_info) or not stat.S_ISDIR(current_info.st_mode):
                        raise PublishSafetyError("handoff_root became a reparse point or non-directory.")
                    _retry_operation(lambda: os.rename(destination, prev_dir))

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
                    if fault_hook is not None:
                        try:
                            fault_hook("after_directory_swap")
                        except BaseException:
                            crash_after_directory_swap = True
                            raise
                    if allocated_ptr is not None:
                        _write_pointer_atomic(root, allocated_ptr, pointer_bytes, run_id)
                        reserved_ptr_path = None
                    if previous_ptr_record is not None and (
                        allocated_ptr is None or str(previous_ptr_record["rel_path"]) != allocated_ptr
                    ):
                        old_ptr = root / str(previous_ptr_record["rel_path"])
                        if os.path.lexists(old_ptr) and _verify_pointer_matches_record(root, previous_ptr_record):
                            os.unlink(old_ptr)
                except BaseException as swap_exc:
                    if crash_after_directory_swap:
                        preserve_stage = True
                        raise
                    if os.path.lexists(prev_dir):
                        try:
                            if os.path.lexists(destination) and not os.path.lexists(stage_dir):
                                _retry_operation(lambda: os.rename(destination, stage_dir))
                                stage_created = True
                            if not os.path.lexists(destination):
                                _retry_operation(lambda: os.rename(prev_dir, destination))
                        except OSError:
                            preserve_stage = True
                            raise
                    elif os.path.lexists(destination) and not os.path.lexists(stage_dir):
                        try:
                            _retry_operation(lambda: os.rename(destination, stage_dir))
                            stage_created = True
                        except OSError:
                            preserve_stage = True
                    raise swap_exc

                if fault_hook is not None:
                    fault_hook("after_swap")

                # Phase 2b: Apply doc banner injections/strips with TOCTOU guard and in-process unwind.
                applied_docs: list[repo_doc_banner.DocMutationPlan] = []
                for idx, plan_item in enumerate(doc_plans):
                    if idx == 0 and fault_hook is not None:
                        fault_hook("before_doc_inject")
                    elif idx > 0 and fault_hook is not None:
                        fault_hook("between_docs")
                    try:
                        repo_doc_banner.atomic_write_doc_with_toctou_guard(
                            root,
                            plan_item.rel_path,
                            plan_item.post_bytes,
                            expected_pre_sha256=plan_item.pre_sha256,
                            expected_pre_size=plan_item.pre_byte_size,
                            expected_st_mode=plan_item.st_mode,
                            expected_st_dev=plan_item.st_dev,
                            expected_st_ino=plan_item.st_ino,
                            retry_fn=_retry_operation,
                        )
                        applied_docs.append(plan_item)
                    except (OSError, repo_doc_banner.DocBannerError) as doc_exc:
                        # Clean in-process unwind using exact pre-run in-memory bytes; if unwinding
                        # fails, preserve pending_publish + prev_dir untouched for --recover-orphans.
                        unwind_ok = True
                        for rev in reversed(applied_docs):
                            try:
                                repo_doc_banner.atomic_write_doc_with_toctou_guard(
                                    root,
                                    rev.rel_path,
                                    rev.pre_bytes,
                                    expected_pre_sha256=rev.post_sha256,
                                    expected_pre_size=rev.post_byte_size,
                                    expected_st_mode=rev.st_mode,
                                    retry_fn=_retry_operation,
                                )
                            except Exception:
                                unwind_ok = False
                        if unwind_ok:
                            try:
                                if allocated_ptr is not None and (
                                    previous_ptr_record is None
                                    or str(previous_ptr_record["rel_path"]) != allocated_ptr
                                ):
                                    p_new = root / allocated_ptr
                                    if os.path.lexists(p_new):
                                        os.unlink(p_new)
                                if previous_ptr_record is not None and previous_pointer_bytes is not None:
                                    _write_pointer_atomic(
                                        root, str(previous_ptr_record["rel_path"]), previous_pointer_bytes, run_id,
                                    )
                                if os.path.lexists(prev_dir):
                                    if os.path.lexists(destination) and not os.path.lexists(stage_dir):
                                        _retry_operation(lambda: os.rename(destination, stage_dir))
                                        stage_created = True
                                    if not os.path.lexists(destination):
                                        _retry_operation(lambda: os.rename(prev_dir, destination))
                                elif os.path.lexists(destination) and not os.path.lexists(stage_dir):
                                    _retry_operation(lambda: os.rename(destination, stage_dir))
                                    stage_created = True
                                # Clean up newly created backups and clear pending_publish.
                                for bak_name in created_new_backups:
                                    try:
                                        repo_ledger.delete_doc_backup(root, bak_name, ledger_dir=ledger_dir)
                                    except (OSError, repo_ledger.LedgerError):
                                        pass
                                if previous_entry is None:
                                    repo_ledger.delete_ledger_entry(root, allocated_rel, ledger_dir=ledger_dir)
                                else:
                                    restored_ledger = dict(previous_entry)
                                    restored_ledger["pending_publish"] = None
                                    repo_ledger.save_ledger_entry(root, allocated_rel, restored_ledger, ledger_dir=ledger_dir)
                                preserve_stage = False
                            except Exception:
                                preserve_stage = True
                        else:
                            preserve_stage = True
                        exit_code = doc_exc.exit_code if isinstance(doc_exc, repo_doc_banner.DocBannerError) else 2
                        raise PublishSafetyError(str(doc_exc), exit_code) from doc_exc

                # Phase 3: Promote pending_publish -> active in external ledger.
                active_record = dict(ledger_record)
                active_record["run_id"] = run_id
                active_record["owned_dirs"] = list(pending_payload["owned_dirs"])
                active_record["owned_artifacts"] = dict(pending_payload["owned_artifacts"])
                active_record["split_sources"] = list(pending_payload["split_sources"])
                active_record["mapped_sources"] = list(pending_payload["mapped_sources"])
                active_record["root_pointer"] = new_ptr_record
                active_record["doc_injections"] = new_doc_injections
                active_record["full_integrity"] = bool(full_integrity)
                active_record["layout_version"] = int(pending_payload.get("layout_version", 3))
                active_record["pack_manifests_included"] = bool(pending_payload["pack_manifests_included"])
                active_record["map_hashes"] = bool(pending_payload["map_hashes"])
                active_record["git_head_sha"] = stage_meta.get("git_head_sha")
                active_record["git_ref"] = stage_meta.get("git_ref")
                active_record["git_dirty"] = stage_meta.get("git_dirty")
                active_record["pending_publish"] = None
                active_record["pending_clean"] = False
                repo_ledger.save_ledger_entry(root, allocated_rel, active_record, ledger_dir=ledger_dir)
                repo_ledger.delete_stage_reservation(root, stage_dir.name, ledger_dir=ledger_dir)
                stage_reserved = False

                # Delete backups for any docs stripped/removed in this run AFTER ledger promotion.
                for act in pending_doc_actions:
                    if act["action"] == "strip" and act.get("backup_filename"):
                        try:
                            repo_ledger.delete_doc_backup(root, str(act["backup_filename"]), ledger_dir=ledger_dir)
                        except (OSError, repo_ledger.LedgerError):
                            pass
                for bak_name in missing_prev_backups:
                    try:
                        repo_ledger.delete_doc_backup(root, bak_name, ledger_dir=ledger_dir)
                    except (OSError, repo_ledger.LedgerError):
                        pass

                # Phase 4: Remove previous backup directory.
                warnings: list[str] = list(doc_warnings)
                leftover: Optional[Path] = None
                if os.path.lexists(prev_dir):
                    try:
                        _remove_unverified_stage_tree(prev_dir)
                    except PublishError:
                        warnings.append("Previous handoff could not be safely deleted; backup preserved")
                        leftover = prev_dir
                return PublishResult(
                    destination,
                    run_id,
                    tuple(warnings),
                    leftover,
                    0,
                    injected_docs=planned_injected_docs,
                    stripped_docs=planned_stripped_docs,
                )
            except BaseException:
                if reserved_dir_path is not None and os.path.isdir(reserved_dir_path):
                    try:
                        if not any(reserved_dir_path.iterdir()):
                            os.rmdir(reserved_dir_path)
                    except OSError:
                        pass
                if reserved_ptr_path is not None and os.path.isfile(reserved_ptr_path):
                    try:
                        if os.lstat(reserved_ptr_path).st_size == 0:
                            os.unlink(reserved_ptr_path)
                    except OSError:
                        pass
                if stage_created and not preserve_stage and os.path.lexists(stage_dir):
                    try:
                        _remove_unverified_stage_tree(stage_dir)
                    except (OSError, PublishError):
                        preserve_stage = True
                if stage_reserved and not preserve_stage and not os.path.lexists(stage_dir):
                    try:
                        repo_ledger.delete_stage_reservation(root, stage_dir.name, ledger_dir=ledger_dir)
                    except (OSError, repo_ledger.LedgerError):
                        pass
                if not preserve_stage:
                    _unwind_created_parents(created_parents)
                raise


__all__ = [
    "AmbiguousOrphansError", "FILE_CHUNK_BYTES", "HANDOFF_MANIFEST_FILENAME", "HANDOFF_MARKER_FILENAME",
    "HashSnapshot", "HandoffInspection", "MAX_HANDOFF_MANIFEST_BYTES", "MAX_MARKER_BYTES",
    "OrphanEntry", "OrphanInspection", "OrphansPendingRecovery", "PublishCollisionError", "PublishError",
    "PublishLockError", "PublishResult", "PublishSafetyError", "PublishSwapError", "RUN_ID_RE",
    "ResolvedV2Target", "SourceDriftError", "StatSnapshot", "hash_source_raw",
    "inspect_handoff_destination", "inspect_orphaned_handoff_dirs", "inspect_v2_orphans_for_repo",
    "make_run_id", "marker_identity_sha256", "publish_handoff", "publish_v2_handoff",
    "reclaim_orphaned_handoff_dirs", "reclaim_v2_orphans", "resolve_v2_target",
    "write_handoff_manifest",
]
