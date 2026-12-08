"""External per-user local ownership ledger for Repository Mode v2.0.

Ledgers live strictly outside the repository in the OS user-state directory
(``%LOCALAPPDATA%\\RiriSplitter\\ledgers`` on Windows;
``$XDG_STATE_HOME/riri-splitter/ledgers`` or ``~/.local/state/riri-splitter/ledgers``
on POSIX).  They provide single-user accidental-damage protection, transactional
two-phase crash recovery, and fail-closed verification/Clean without writing any
Riri metadata JSON inside the repository in AI-Only mode.
"""
from __future__ import annotations

import errno
import hashlib
import json
import ntpath
import os
import re
import stat
import tempfile
import threading
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional, Union

from .repo_scope import MAX_PARENT_WALK, ScopePathError, _validate_repo_relative_parts

PathLike = Union[str, os.PathLike[str]]

SCHEMA_VERSION = 2
TOOL_ID = "riri_splitter"
MAX_LEDGER_BYTES = 32 * 1024 * 1024
FILE_CHUNK_BYTES = 64 * 1024
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_RUN_ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}$")

_LOCK_GUARD = threading.Lock()
_IN_PROCESS_LOCKS: dict[str, threading.Lock] = {}


class LedgerError(RuntimeError):
    """Base error for external local ownership ledger operations."""

    def __init__(self, message: str, exit_code: int = 2) -> None:
        super().__init__(message)
        self.exit_code = int(exit_code)


class LedgerSafetyError(LedgerError):
    """Raised when ledger paths, permissions, links, or JSON fail validation."""

    def __init__(self, message: str, exit_code: int = 2) -> None:
        super().__init__(message, exit_code)


class LedgerLockError(LedgerError):
    """Raised when the external ledger cross-process lock cannot be acquired."""

    def __init__(self, message: str = "Could not acquire the external ledger lock.") -> None:
        super().__init__(message, 2)


@dataclass(frozen=True)
class LedgerInspection:
    """Result of verifying on-disk handoff and pointer against an external ledger."""

    status: str
    handoff_root: Path
    handoff_rel: str
    message: str = ""
    offending_paths: tuple[str, ...] = ()
    remaining_handoff_exists: bool = False
    remaining_pointer_path: Optional[Path] = None
    owned_artifacts: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    @property
    def exit_code(self) -> int:
        if self.status in {"owned_clean", "absent"}:
            return 0
        if self.status == "modified_or_extra":
            return 3
        return 2


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 or unicodedata.category(ch) == "Cc" for ch in value)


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
    try:
        candidate = Path(os.path.abspath(os.fspath(path)))
    except (TypeError, ValueError, OSError) as exc:
        raise LedgerSafetyError("Invalid filesystem path for ledger inspection.") from exc
    current = Path(candidate.anchor)
    parts = candidate.parts[1:] if candidate.anchor else candidate.parts
    for index, part in enumerate(parts):
        current = current / part
        try:
            info = os.lstat(current)
        except (FileNotFoundError, NotADirectoryError):
            if require_exists:
                raise LedgerSafetyError(f"Required ledger path does not exist: {current}")
            break
        except OSError as exc:
            raise LedgerSafetyError(f"Cannot inspect path component: {current}") from exc
        if _is_reparse(current, info):
            raise LedgerSafetyError(f"Path crosses a symlink, junction, or reparse point: {current}")
        if index < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
            raise LedgerSafetyError(f"Path component is not a directory: {current}")


def _is_within(child: Path, parent: Path) -> bool:
    try:
        c = Path(os.path.realpath(os.fspath(child)))
        p = Path(os.path.realpath(os.fspath(parent)))
        c.relative_to(p)
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def _ensure_posix_mode(path: Path, mode: int) -> None:
    if os.name == "nt":
        return
    try:
        os.chmod(path, mode)
    except OSError as exc:
        raise LedgerSafetyError(f"Could not enforce {oct(mode)} permissions on {path}: {exc}") from exc


def _default_ledger_base() -> Path:
    if os.name == "nt":
        raw_env = os.environ.get("LOCALAPPDATA")
        if raw_env is not None and raw_env.strip():
            raw = raw_env.strip()
            if _has_control_chars(raw):
                raise LedgerSafetyError("LOCALAPPDATA contains control characters.")
            drive, _ = ntpath.splitdrive(raw)
            if not ntpath.isabs(raw) and not drive:
                raise LedgerSafetyError("LOCALAPPDATA must be an absolute path.")
            if not Path(raw).is_absolute():
                raise LedgerSafetyError("LOCALAPPDATA must be an absolute path.")
            return Path(raw) / "RiriSplitter" / "ledgers"
        return Path.home() / "AppData" / "Local" / "RiriSplitter" / "ledgers"

    raw_env = os.environ.get("XDG_STATE_HOME")
    if raw_env is not None and raw_env.strip():
        raw = raw_env.strip()
        if _has_control_chars(raw):
            raise LedgerSafetyError("XDG_STATE_HOME contains control characters.")
        if not Path(raw).is_absolute():
            raise LedgerSafetyError("XDG_STATE_HOME must be an absolute path.")
        return Path(raw) / "riri-splitter" / "ledgers"
    return Path.home() / ".local" / "state" / "riri-splitter" / "ledgers"


def resolve_ledger_dir(
    repository_root: Optional[PathLike] = None,
    *,
    ledger_dir: Optional[PathLike] = None,
    create: bool = False,
) -> Path:
    """Resolve and validate the external local ledger directory."""
    if ledger_dir is not None:
        raw = os.fspath(ledger_dir)
        if not isinstance(raw, str) or not raw.strip() or _has_control_chars(raw):
            raise LedgerSafetyError("Injected ledger_dir is invalid.")
        candidate = Path(raw)
        if not candidate.is_absolute():
            raise LedgerSafetyError("ledger_dir must be an absolute path.")
    else:
        candidate = _default_ledger_base()

    _assert_no_reparse_points(candidate, require_exists=False)
    resolved_dir = Path(os.path.abspath(os.fspath(candidate)))

    if repository_root is not None:
        _assert_no_reparse_points(Path(repository_root), require_exists=False)
        if _is_within(resolved_dir, Path(repository_root)):
            raise LedgerSafetyError("External ledger directory must be strictly outside repository_root.")

    if create:
        # Create directory hierarchy safely; enforce 0700 on ledger_dir (and state parent) on POSIX.
        missing_chain: list[Path] = []
        cursor = resolved_dir
        while cursor != cursor.parent and not os.path.lexists(cursor):
            missing_chain.append(cursor)
            cursor = cursor.parent
        _assert_no_reparse_points(cursor, require_exists=True)
        for item in reversed(missing_chain):
            try:
                os.mkdir(item, 0o700)
            except FileExistsError:
                pass
            _assert_no_reparse_points(item, require_exists=True)
            _ensure_posix_mode(item, 0o700)
        _ensure_posix_mode(resolved_dir, 0o700)

    if os.path.lexists(resolved_dir):
        _assert_no_reparse_points(resolved_dir, require_exists=True)
        info = os.lstat(resolved_dir)
        if _is_reparse(resolved_dir, info) or not stat.S_ISDIR(info.st_mode):
            raise LedgerSafetyError("External ledger path is not a safe non-reparse directory.")
        if os.name != "nt":
            getuid = getattr(os, "getuid", None)
            if callable(getuid) and info.st_uid != getuid():
                raise LedgerSafetyError("External ledger directory is not owned by the current user.")
            if create:
                _ensure_posix_mode(resolved_dir, 0o700)

    return Path(os.path.realpath(os.fspath(resolved_dir)))


def canonical_repo_key(repository_root: PathLike) -> str:
    """Return the canonical repo identity key (realpath + normcase on Windows)."""
    root_path = Path(repository_root)
    _assert_no_reparse_points(root_path, require_exists=True)
    real = os.path.realpath(os.fspath(root_path))
    if not os.path.isdir(real):
        raise LedgerSafetyError("repository_root must be an existing directory.")
    return os.path.normcase(real) if os.name == "nt" else real


def normalize_handoff_rel(handoff_rel: PathLike) -> str:
    try:
        parts = _validate_repo_relative_parts(handoff_rel, label="handoff_rel")
    except ScopePathError as exc:
        raise LedgerSafetyError(str(exc)) from exc
    return "/".join(parts)


def validate_safe_relpath(value: Any, *, label: str = "relative path") -> str:
    """Reject traversal, absolute, drive, UNC, Windows ADS ':', and control chars."""
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        raise LedgerSafetyError(f"{label} is not a safe POSIX-relative path.")
    if ":" in value:
        raise LedgerSafetyError(f"{label} must not contain ':' (drive or Windows ADS).")
    if re.match(r"^[A-Za-z]:", value):
        raise LedgerSafetyError(f"{label} must not contain a drive prefix.")
    if any(part in {"", ".", ".."} for part in value.split("/")):
        raise LedgerSafetyError(f"{label} contains traversal or empty path components.")
    if _has_control_chars(value):
        raise LedgerSafetyError(f"{label} contains control characters.")
    return value


def _ledger_id(repo_key: str, handoff_rel: str) -> str:
    hkey = handoff_rel.casefold() if os.name == "nt" else handoff_rel
    material = f"{repo_key}\0{hkey}".encode("utf-8", errors="surrogatepass")
    return hashlib.sha256(material).hexdigest()[:32]


def _ledger_file_path(ledger_dir: Path, repo_key: str, handoff_rel: str) -> Path:
    return ledger_dir / f"{_ledger_id(repo_key, handoff_rel)}.json"


def ledger_file_path(
    repository_root: PathLike,
    handoff_rel: PathLike,
    *,
    ledger_dir: Optional[PathLike] = None,
) -> Path:
    """Return the external ledger JSON path for (repository_root, handoff_rel)."""
    base_dir = resolve_ledger_dir(repository_root, ledger_dir=ledger_dir, create=False)
    repo_key = canonical_repo_key(repository_root)
    rel = normalize_handoff_rel(handoff_rel)
    return _ledger_file_path(base_dir, repo_key, rel)


def _ledger_lock_path(ledger_dir: Path, repo_key: str, handoff_rel: str) -> Path:
    return ledger_dir / f"{_ledger_id(repo_key, handoff_rel)}.lock"


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"Non-standard JSON constant is not allowed: {token}")


def _strict_json_loads(payload: bytes, label: str = "Ledger") -> dict[str, Any]:
    try:
        text = payload.decode("utf-8", errors="strict")
        obj = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_json_keys,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise LedgerSafetyError(f"{label} is not valid strict UTF-8 JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise LedgerSafetyError(f"{label} must contain a JSON object.")
    return obj


def _read_regular_no_follow(path: Path, limit: int, *, reject_hardlinks: bool = True) -> bytes:
    _assert_no_reparse_points(path, require_exists=True)
    try:
        before = os.lstat(path)
        if _is_reparse(path, before) or not stat.S_ISREG(before.st_mode):
            raise LedgerSafetyError(f"Expected regular non-reparse file: {path}")
        if reject_hardlinks and getattr(before, "st_nlink", 1) > 1:
            raise LedgerSafetyError(f"Refusing hardlinked file (st_nlink={before.st_nlink}): {path}")
        if before.st_size > limit:
            raise LedgerSafetyError(f"File exceeds {limit}-byte safety limit: {path}")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(os.fspath(path), flags)
        try:
            opened = os.fstat(descriptor)
            if (
                not stat.S_ISREG(opened.st_mode)
                or _is_reparse(path, opened)
                or (reject_hardlinks and getattr(opened, "st_nlink", 1) > 1)
                or opened.st_size != before.st_size
                or (before.st_ino != 0 and (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino))
            ):
                raise LedgerSafetyError(f"File identity changed while opening: {path}")
            chunks: list[bytes] = []
            remaining = limit + 1
            while remaining > 0:
                chunk = os.read(descriptor, min(FILE_CHUNK_BYTES, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            data = b"".join(chunks)
            if len(data) > limit or len(data) != opened.st_size:
                raise LedgerSafetyError(f"File size changed or exceeded limit while reading: {path}")
            return data
        finally:
            os.close(descriptor)
    except LedgerError:
        raise
    except OSError as exc:
        raise LedgerSafetyError(f"Could not safely read {path}: {exc}") from exc


def _hash_regular_no_follow(path: Path) -> tuple[str, int]:
    _assert_no_reparse_points(path, require_exists=True)
    before = os.lstat(path)
    if _is_reparse(path, before) or not stat.S_ISREG(before.st_mode):
        raise LedgerSafetyError(f"Expected regular non-reparse file: {path}")
    if getattr(before, "st_nlink", 1) > 1:
        raise LedgerSafetyError(f"Refusing hardlinked file (st_nlink={before.st_nlink}): {path}")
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
            raise LedgerSafetyError(f"File identity changed while opening: {path}")
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(descriptor, FILE_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
        if total != opened.st_size:
            raise LedgerSafetyError(f"File size changed while hashing: {path}")
        return digest.hexdigest(), total
    finally:
        os.close(descriptor)


def _validate_artifact_map(raw_map: Any, *, label: str) -> dict[str, dict[str, Any]]:
    if not isinstance(raw_map, Mapping):
        raise LedgerSafetyError(f"{label} must be an object.")
    normalized: dict[str, dict[str, Any]] = {}
    seen_folded: set[str] = set()
    for raw_rel, record in raw_map.items():
        rel = validate_safe_relpath(raw_rel, label=label)
        folded = rel.casefold()
        if folded in seen_folded:
            raise LedgerSafetyError(f"{label} contains case-insensitive duplicate path: {rel}")
        seen_folded.add(folded)
        if not isinstance(record, Mapping):
            raise LedgerSafetyError(f"{label} record for {rel} must be an object.")
        sha = record.get("sha256")
        size = record.get("byte_size")
        if not isinstance(sha, str) or _HEX64_RE.fullmatch(sha) is None:
            raise LedgerSafetyError(f"{label} has invalid sha256 for {rel}.")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise LedgerSafetyError(f"{label} has invalid byte_size for {rel}.")
        normalized[rel] = {"sha256": sha, "byte_size": size}
    return normalized


def _validate_owned_dirs(raw_dirs: Any, *, label: str = "owned_dirs") -> list[str]:
    if not isinstance(raw_dirs, list):
        raise LedgerSafetyError(f"{label} must be a list.")
    seen_folded: set[str] = set()
    normalized: list[str] = []
    for raw_dir in raw_dirs:
        rel = validate_safe_relpath(raw_dir, label=label)
        folded = rel.casefold()
        if folded in seen_folded:
            raise LedgerSafetyError(f"{label} contains case-insensitive duplicate dir: {rel}")
        seen_folded.add(folded)
        normalized.append(rel)
    return sorted(normalized)


def _validate_root_pointer(raw_pointer: Any, *, label: str = "root_pointer") -> Optional[dict[str, Any]]:
    if raw_pointer is None:
        return None
    if not isinstance(raw_pointer, Mapping):
        raise LedgerSafetyError(f"{label} must be null or an object.")
    rel = validate_safe_relpath(raw_pointer.get("rel_path"), label=f"{label}.rel_path")
    if "/" in rel:
        raise LedgerSafetyError(f"{label}.rel_path must be a direct root filename.")
    sha = raw_pointer.get("sha256")
    size = raw_pointer.get("byte_size")
    if not isinstance(sha, str) or _HEX64_RE.fullmatch(sha) is None:
        raise LedgerSafetyError(f"{label}.sha256 is invalid.")
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        raise LedgerSafetyError(f"{label}.byte_size is invalid.")
    return {"rel_path": rel, "sha256": sha, "byte_size": size}


def validate_ledger_entry(entry: Any) -> dict[str, Any]:
    """Validate strict v2 ledger schema, digests, and path containment rules."""
    if not isinstance(entry, Mapping):
        raise LedgerSafetyError("Ledger entry must be a JSON object.")
    if type(entry.get("schema_version")) is not int or entry["schema_version"] != SCHEMA_VERSION:
        raise LedgerSafetyError(f"Unsupported ledger schema_version: {entry.get('schema_version')!r}")
    if entry.get("tool_id") != TOOL_ID:
        raise LedgerSafetyError("Ledger entry tool_id is invalid.")
    repo_key = entry.get("repo_key")
    repo_root_canonical = entry.get("repo_root_canonical")
    if not isinstance(repo_key, str) or not repo_key or not isinstance(repo_root_canonical, str) or not repo_root_canonical:
        raise LedgerSafetyError("Ledger entry repository identity fields are invalid.")
    handoff_rel = normalize_handoff_rel(entry.get("handoff_rel"))
    requested_rel = normalize_handoff_rel(entry.get("requested_handoff_rel", handoff_rel))
    run_id = entry.get("run_id")
    if run_id is not None and (not isinstance(run_id, str) or _RUN_ID_RE.fullmatch(run_id) is None):
        raise LedgerSafetyError("Ledger entry run_id is invalid.")

    owned_dirs = _validate_owned_dirs(entry.get("owned_dirs", []))
    owned_artifacts = _validate_artifact_map(entry.get("owned_artifacts", {}), label="owned_artifacts")
    root_pointer = _validate_root_pointer(entry.get("root_pointer"))

    split_sources = entry.get("split_sources", [])
    mapped_sources = entry.get("mapped_sources", [])
    if not isinstance(split_sources, list) or not isinstance(mapped_sources, list):
        raise LedgerSafetyError("Ledger split_sources and mapped_sources must be lists.")
    for src in split_sources:
        if not isinstance(src, Mapping):
            raise LedgerSafetyError("Ledger split_sources entry must be an object.")
        validate_safe_relpath(src.get("canonical_path"), label="split_sources.canonical_path")
    for src in mapped_sources:
        if not isinstance(src, Mapping):
            raise LedgerSafetyError("Ledger mapped_sources entry must be an object.")
        validate_safe_relpath(src.get("canonical_path"), label="mapped_sources.canonical_path")

    pending = entry.get("pending_publish")
    if pending is not None:
        if not isinstance(pending, Mapping):
            raise LedgerSafetyError("Ledger pending_publish must be null or an object.")
        p_run_id = pending.get("run_id")
        if not isinstance(p_run_id, str) or _RUN_ID_RE.fullmatch(p_run_id) is None:
            raise LedgerSafetyError("Ledger pending_publish.run_id is invalid.")
        normalize_handoff_rel(pending.get("handoff_rel", handoff_rel))
        _validate_owned_dirs(pending.get("owned_dirs", []), label="pending_publish.owned_dirs")
        _validate_artifact_map(pending.get("owned_artifacts", {}), label="pending_publish.owned_artifacts")
        _validate_root_pointer(pending.get("root_pointer"), label="pending_publish.root_pointer")
        _validate_root_pointer(pending.get("previous_root_pointer"), label="pending_publish.previous_root_pointer")

    layout_version = entry.get("layout_version")
    if layout_version is not None and (type(layout_version) is not int or layout_version not in {2, 3, 4}):
        raise LedgerSafetyError(f"Unsupported ledger layout_version: {layout_version!r}")

    result = dict(entry)
    result["handoff_rel"] = handoff_rel
    result["requested_handoff_rel"] = requested_rel
    result["owned_dirs"] = owned_dirs
    result["owned_artifacts"] = owned_artifacts
    result["root_pointer"] = root_pointer
    result["pending_clean"] = bool(entry.get("pending_clean", False))
    return result


@contextmanager
def ledger_lock(
    repository_root: PathLike,
    handoff_rel: str,
    *,
    ledger_dir: Optional[PathLike] = None,
    timeout: float = 5.0,
) -> Iterator[None]:
    """Acquire in-process + cross-process advisory lock for one repo/handoff ledger."""
    if timeout < 0:
        raise LedgerLockError("Lock timeout must be non-negative.")
    repo_key = canonical_repo_key(repository_root)
    norm_rel = normalize_handoff_rel(handoff_rel)
    lid = _ledger_id(repo_key, norm_rel)
    resolved_dir = resolve_ledger_dir(repository_root, ledger_dir=ledger_dir, create=True)
    lock_path = resolved_dir / f"{lid}.lock"

    with _LOCK_GUARD:
        local_lock = _IN_PROCESS_LOCKS.setdefault(lid, threading.Lock())
    deadline = time.monotonic() + timeout
    if not local_lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
        raise LedgerLockError("Timed out waiting for the in-process ledger lock.")

    descriptor: Optional[int] = None
    locked = False
    try:
        _assert_no_reparse_points(lock_path, require_exists=False)
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(os.fspath(lock_path), flags, 0o600)
        _ensure_posix_mode(lock_path, 0o600)
        fd_info = os.fstat(descriptor)
        path_info = os.lstat(lock_path)
        if (
            not stat.S_ISREG(fd_info.st_mode)
            or _is_reparse(lock_path, path_info)
            or getattr(fd_info, "st_nlink", 1) > 1
            or (fd_info.st_ino and path_info.st_ino and fd_info.st_ino != path_info.st_ino)
        ):
            raise LedgerLockError("The ledger lockfile is not a stable regular file.")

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
                        raise LedgerLockError("Timed out waiting for the cross-process Windows ledger lock.") from exc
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
                        raise LedgerLockError(f"Could not acquire the cross-process POSIX ledger lock: {exc}") from exc
                    if time.monotonic() >= deadline:
                        raise LedgerLockError("Timed out waiting for the cross-process POSIX ledger lock.") from exc
                    time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
        yield
    except LedgerError:
        raise
    except OSError as exc:
        raise LedgerLockError(f"Could not open or lock ledger lockfile: {exc}") from exc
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


def load_ledger_entry(
    repository_root: PathLike,
    handoff_rel: str,
    *,
    ledger_dir: Optional[PathLike] = None,
) -> Optional[dict[str, Any]]:
    """Load and strictly validate the ledger entry for (repository_root, handoff_rel)."""
    repo_key = canonical_repo_key(repository_root)
    norm_rel = normalize_handoff_rel(handoff_rel)
    resolved_dir = resolve_ledger_dir(repository_root, ledger_dir=ledger_dir, create=False)
    path = _ledger_file_path(resolved_dir, repo_key, norm_rel)
    if not os.path.lexists(path):
        return None
    payload = _read_regular_no_follow(path, MAX_LEDGER_BYTES, reject_hardlinks=True)
    raw_obj = _strict_json_loads(payload, label=f"Ledger {path.name}")
    validated = validate_ledger_entry(raw_obj)
    if validated["repo_key"] != repo_key:
        raise LedgerSafetyError("Ledger entry repo_key does not match the target repository.")
    expected_rel = validated["handoff_rel"]
    if (expected_rel.casefold() if os.name == "nt" else expected_rel) != (
        norm_rel.casefold() if os.name == "nt" else norm_rel
    ):
        raise LedgerSafetyError("Ledger entry handoff_rel does not match the requested handoff.")
    return validated


def save_ledger_entry(
    repository_root: PathLike,
    handoff_rel: str,
    entry: Mapping[str, Any],
    *,
    ledger_dir: Optional[PathLike] = None,
) -> Path:
    """Atomically persist a validated v2 ledger entry using mkstemp + fsync + os.replace."""
    repo_key = canonical_repo_key(repository_root)
    norm_rel = normalize_handoff_rel(handoff_rel)
    resolved_dir = resolve_ledger_dir(repository_root, ledger_dir=ledger_dir, create=True)
    validated = validate_ledger_entry(entry)
    if validated["repo_key"] != repo_key:
        raise LedgerSafetyError("Refusing to write ledger entry with mismatched repo_key.")
    serialized = json.dumps(validated, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    encoded = serialized.encode("utf-8")
    if len(encoded) > MAX_LEDGER_BYTES:
        raise LedgerSafetyError("Ledger entry exceeds the 32 MiB safety limit.")

    target = _ledger_file_path(resolved_dir, repo_key, norm_rel)
    if os.path.lexists(target):
        _assert_no_reparse_points(target, require_exists=True)
        info = os.lstat(target)
        if _is_reparse(target, info) or not stat.S_ISREG(info.st_mode) or getattr(info, "st_nlink", 1) > 1:
            raise LedgerSafetyError("Existing ledger file is a reparse point, hardlink, or non-regular file.")

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(resolved_dir),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        _ensure_posix_mode(tmp_path, 0o600)
        os.replace(tmp_path, target)
        _ensure_posix_mode(target, 0o600)
        return target
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def delete_ledger_entry(
    repository_root: PathLike,
    handoff_rel: str,
    *,
    ledger_dir: Optional[PathLike] = None,
) -> bool:
    """Delete the ledger JSON (and lockfile if safe) for (repository_root, handoff_rel)."""
    repo_key = canonical_repo_key(repository_root)
    norm_rel = normalize_handoff_rel(handoff_rel)
    resolved_dir = resolve_ledger_dir(repository_root, ledger_dir=ledger_dir, create=False)
    target = _ledger_file_path(resolved_dir, repo_key, norm_rel)
    if not os.path.lexists(target):
        return False
    _assert_no_reparse_points(target, require_exists=True)
    info = os.lstat(target)
    if _is_reparse(target, info) or not stat.S_ISREG(info.st_mode):
        raise LedgerSafetyError("Refusing to delete unsafe ledger entry.")
    os.unlink(target)
    return True


def list_entries_for_repo(
    repository_root: PathLike,
    *,
    ledger_dir: Optional[PathLike] = None,
) -> list[dict[str, Any]]:
    """Return all valid ledger entries matching repository_root."""
    repo_key = canonical_repo_key(repository_root)
    try:
        resolved_dir = resolve_ledger_dir(repository_root, ledger_dir=ledger_dir, create=False)
    except LedgerSafetyError:
        return []
    if not os.path.lexists(resolved_dir):
        return []
    entries: list[dict[str, Any]] = []
    try:
        children = sorted(resolved_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    for child in children:
        if not child.name.endswith(".json") or child.name.startswith("."):
            continue
        try:
            payload = _read_regular_no_follow(child, MAX_LEDGER_BYTES, reject_hardlinks=True)
            obj = _strict_json_loads(payload, label=child.name)
            if obj.get("repo_key") != repo_key:
                continue
            entries.append(validate_ledger_entry(obj))
        except (LedgerError, OSError, ValueError):
            continue
    return entries


def list_owned_paths_for_repo(
    repository_root: PathLike,
    *,
    ledger_dir: Optional[PathLike] = None,
) -> dict[str, set[str]]:
    """Return all active and pending handoff dirs and root pointers owned for this repo."""
    handoff_dirs: set[str] = set()
    pointers: set[str] = set()
    for entry in list_entries_for_repo(repository_root, ledger_dir=ledger_dir):
        handoff_dirs.add(entry["handoff_rel"])
        if entry.get("root_pointer"):
            pointers.add(entry["root_pointer"]["rel_path"])
        pending = entry.get("pending_publish")
        if isinstance(pending, Mapping):
            p_rel = pending.get("handoff_rel")
            if isinstance(p_rel, str) and p_rel:
                handoff_dirs.add(p_rel)
            for ptr_key in ("root_pointer", "previous_root_pointer"):
                ptr = pending.get(ptr_key)
                if isinstance(ptr, Mapping) and isinstance(ptr.get("rel_path"), str):
                    pointers.add(ptr["rel_path"])
    return {"handoff_dirs": handoff_dirs, "pointers": pointers}


def find_reusable_sibling_entry(
    repository_root: PathLike,
    requested_handoff_rel: str,
    *,
    ledger_dir: Optional[PathLike] = None,
) -> Optional[dict[str, Any]]:
    """Find an existing ledger entry previously allocated for requested_handoff_rel."""
    norm_req = normalize_handoff_rel(requested_handoff_rel)
    req_key = norm_req.casefold() if os.name == "nt" else norm_req
    matches = []
    for entry in list_entries_for_repo(repository_root, ledger_dir=ledger_dir):
        stored_req = entry.get("requested_handoff_rel", entry["handoff_rel"])
        stored_key = stored_req.casefold() if os.name == "nt" else stored_req
        if stored_key == req_key:
            matches.append(entry)
    if not matches:
        return None
    matches.sort(key=lambda item: item["handoff_rel"])
    return matches[0]


def find_ledger_for_handoff_path(
    handoff_root: PathLike,
    *,
    ledger_dir: Optional[PathLike] = None,
) -> Optional[tuple[Path, str, dict[str, Any]]]:
    """Resolve (repository_root, handoff_rel, ledger_entry) for an arbitrary handoff path."""
    candidate = Path(os.path.abspath(os.fspath(Path(handoff_root).expanduser())))
    _assert_no_reparse_points(candidate.parent, require_exists=False)
    if os.path.lexists(candidate):
        _assert_no_reparse_points(candidate, require_exists=True)
        resolved_handoff = Path(os.path.realpath(os.fspath(candidate)))
    else:
        resolved_parent = Path(os.path.realpath(os.fspath(candidate.parent)))
        resolved_handoff = resolved_parent / candidate.name

    current = resolved_handoff.parent
    for _ in range(MAX_PARENT_WALK):
        if current == resolved_handoff:
            break
        try:
            rel = resolved_handoff.relative_to(current).as_posix()
        except ValueError:
            break
        if os.path.isdir(current):
            try:
                entry = load_ledger_entry(current, rel, ledger_dir=ledger_dir)
            except LedgerSafetyError:
                entry = None
            if entry is not None:
                return current, rel, entry
        parent = current.parent
        if parent == current:
            break
        current = parent
    return None


def inspect_handoff_against_ledger(
    repository_root: PathLike,
    handoff_rel: str,
    entry: Mapping[str, Any],
    *,
    include_pointer: bool = True,
    allow_pending_clean: bool = False,
) -> LedgerInspection:
    """Layer A fail-closed verification of on-disk handoff and pointer against ledger."""
    norm_rel = normalize_handoff_rel(handoff_rel)
    try:
        validated = validate_ledger_entry(entry)
        repo_key = canonical_repo_key(repository_root)
    except LedgerSafetyError as exc:
        root_guess = Path(os.path.abspath(os.fspath(repository_root)))
        return LedgerInspection("unowned_or_corrupt", root_guess / norm_rel, norm_rel, str(exc))

    root = Path(os.path.realpath(os.fspath(repository_root)))
    destination = root.joinpath(*norm_rel.split("/"))
    if validated["repo_key"] != repo_key:
        return LedgerInspection(
            "unowned_or_corrupt",
            destination,
            norm_rel,
            "Repository path does not match the ledger's recorded canonical repository identity (moved or copied repo).",
        )

    pending_clean = bool(allow_pending_clean and validated.get("pending_clean"))
    pointer_rec = validated.get("root_pointer") if include_pointer else None
    pointer_path: Optional[Path] = (root / pointer_rec["rel_path"]) if pointer_rec else None

    try:
        _assert_no_reparse_points(destination.parent, require_exists=False)
    except LedgerSafetyError as exc:
        return LedgerInspection("unsafe_reparse_or_unreadable", destination, norm_rel, str(exc))

    handoff_exists = os.path.lexists(destination)
    pointer_exists = bool(pointer_path is not None and os.path.lexists(pointer_path))

    if not handoff_exists and not pointer_exists:
        return LedgerInspection("absent", destination, norm_rel, "Handoff and pointer are absent.")

    offending: list[str] = []
    expected_artifacts = validated["owned_artifacts"]
    expected_dirs = set(validated["owned_dirs"])

    if not handoff_exists:
        if not pending_clean:
            return LedgerInspection(
                "modified_or_extra",
                destination,
                norm_rel,
                f"Handoff directory is missing while root pointer '{pointer_rec['rel_path']}' still exists.",
                (pointer_rec["rel_path"],),
                remaining_handoff_exists=False,
                remaining_pointer_path=pointer_path,
                owned_artifacts=expected_artifacts,
            )
    else:
        try:
            _assert_no_reparse_points(destination, require_exists=True)
            dest_info = os.lstat(destination)
            if _is_reparse(destination, dest_info) or not stat.S_ISDIR(dest_info.st_mode):
                return LedgerInspection(
                    "unsafe_reparse_or_unreadable",
                    destination,
                    norm_rel,
                    f"Handoff root '{norm_rel}' is a reparse point or non-directory.",
                    (norm_rel,),
                )
        except LedgerSafetyError as exc:
            return LedgerInspection("unsafe_reparse_or_unreadable", destination, norm_rel, str(exc), (norm_rel,))
        except OSError as exc:
            return LedgerInspection("unsafe_reparse_or_unreadable", destination, norm_rel, str(exc), (norm_rel,))

        actual_files: dict[str, dict[str, Any]] = {}
        actual_dirs: set[str] = set()

        def walk_err(exc: OSError) -> None:
            raise LedgerSafetyError(f"Unreadable directory in handoff: {exc.filename or exc}")

        try:
            for current, dirnames, filenames in os.walk(destination, topdown=True, onerror=walk_err, followlinks=False):
                cur_path = Path(current)
                for name in sorted(dirnames):
                    child = cur_path / name
                    info = os.lstat(child)
                    if _is_reparse(child, info) or not stat.S_ISDIR(info.st_mode):
                        return LedgerInspection(
                            "unsafe_reparse_or_unreadable",
                            destination,
                            norm_rel,
                            f"Handoff contains unsafe directory or reparse point: {child.relative_to(destination).as_posix()}",
                            (f"{norm_rel}/{child.relative_to(destination).as_posix()}",),
                        )
                    actual_dirs.add(child.relative_to(destination).as_posix())
                for name in sorted(filenames):
                    child = cur_path / name
                    info = os.lstat(child)
                    rel = child.relative_to(destination).as_posix()
                    if _is_reparse(child, info) or not stat.S_ISREG(info.st_mode):
                        return LedgerInspection(
                            "unsafe_reparse_or_unreadable",
                            destination,
                            norm_rel,
                            f"Handoff contains symlink, reparse point, or special file (e.g. FIFO): {rel}",
                            (f"{norm_rel}/{rel}",),
                        )
                    if getattr(info, "st_nlink", 1) > 1:
                        return LedgerInspection(
                            "unsafe_reparse_or_unreadable",
                            destination,
                            norm_rel,
                            f"Handoff contains hardlinked file (st_nlink={info.st_nlink}): {rel}",
                            (f"{norm_rel}/{rel}",),
                        )
                    digest, size = _hash_regular_no_follow(child)
                    actual_files[rel] = {"sha256": digest, "byte_size": size}
        except LedgerSafetyError as exc:
            return LedgerInspection("unsafe_reparse_or_unreadable", destination, norm_rel, str(exc))
        except OSError as exc:
            return LedgerInspection("unsafe_reparse_or_unreadable", destination, norm_rel, f"Cannot inspect handoff: {exc}")

        extra_files = sorted(set(actual_files) - set(expected_artifacts))
        missing_files = sorted(set(expected_artifacts) - set(actual_files))
        modified_files = sorted(
            rel for rel in (set(actual_files) & set(expected_artifacts))
            if actual_files[rel] != expected_artifacts[rel]
        )
        offending.extend(f"{norm_rel}/{rel}" for rel in extra_files)
        offending.extend(f"{norm_rel}/{rel}" for rel in missing_files)
        offending.extend(f"{norm_rel}/{rel}" for rel in modified_files)
        if offending:
            parts_msg: list[str] = []
            if extra_files:
                parts_msg.append("extra: " + ", ".join(extra_files[:5]))
            if missing_files:
                parts_msg.append("missing: " + ", ".join(missing_files[:5]))
            if modified_files:
                parts_msg.append("modified: " + ", ".join(modified_files[:5]))
            return LedgerInspection(
                "modified_or_extra",
                destination,
                norm_rel,
                "Handoff files differ from local ledger (" + "; ".join(parts_msg) + ").",
                tuple(offending),
                remaining_handoff_exists=True,
                remaining_pointer_path=pointer_path if pointer_exists else None,
                owned_artifacts=expected_artifacts,
            )

        if actual_dirs != expected_dirs:
            extra_dirs = sorted(actual_dirs - expected_dirs)
            missing_dirs = sorted(expected_dirs - actual_dirs)
            dir_offending = tuple(f"{norm_rel}/{d}" for d in extra_dirs + missing_dirs)
            return LedgerInspection(
                "modified_or_extra",
                destination,
                norm_rel,
                f"Handoff directories differ from local ledger (extra={extra_dirs[:5]}, missing={missing_dirs[:5]}).",
                dir_offending,
                remaining_handoff_exists=True,
                remaining_pointer_path=pointer_path if pointer_exists else None,
                owned_artifacts=expected_artifacts,
            )

    # Validate root pointer if recorded in ledger.
    if pointer_rec is not None:
        ptr_rel = pointer_rec["rel_path"]
        assert pointer_path is not None
        if not pointer_exists:
            if not pending_clean:
                return LedgerInspection(
                    "modified_or_extra",
                    destination,
                    norm_rel,
                    f"Root pointer '{ptr_rel}' recorded in ledger is missing.",
                    (ptr_rel,),
                    remaining_handoff_exists=handoff_exists,
                    remaining_pointer_path=None,
                    owned_artifacts=expected_artifacts,
                )
        else:
            try:
                _assert_no_reparse_points(pointer_path, require_exists=True)
                p_info = os.lstat(pointer_path)
                if _is_reparse(pointer_path, p_info) or not stat.S_ISREG(p_info.st_mode):
                    return LedgerInspection(
                        "unsafe_reparse_or_unreadable",
                        destination,
                        norm_rel,
                        f"Root pointer '{ptr_rel}' is a symlink, reparse point, or non-regular file.",
                        (ptr_rel,),
                    )
                if getattr(p_info, "st_nlink", 1) > 1:
                    return LedgerInspection(
                        "unsafe_reparse_or_unreadable",
                        destination,
                        norm_rel,
                        f"Root pointer '{ptr_rel}' is hardlinked (st_nlink={p_info.st_nlink}).",
                        (ptr_rel,),
                    )
                p_hash, p_size = _hash_regular_no_follow(pointer_path)
                if p_hash != pointer_rec["sha256"] or p_size != pointer_rec["byte_size"]:
                    return LedgerInspection(
                        "modified_or_extra",
                        destination,
                        norm_rel,
                        f"Root pointer '{ptr_rel}' was modified after generation.",
                        (ptr_rel,),
                        remaining_handoff_exists=handoff_exists,
                        remaining_pointer_path=pointer_path,
                        owned_artifacts=expected_artifacts,
                    )
            except LedgerSafetyError as exc:
                return LedgerInspection("unsafe_reparse_or_unreadable", destination, norm_rel, str(exc), (ptr_rel,))
            except OSError as exc:
                return LedgerInspection("unsafe_reparse_or_unreadable", destination, norm_rel, str(exc), (ptr_rel,))

    return LedgerInspection(
        "owned_clean",
        destination,
        norm_rel,
        "",
        (),
        remaining_handoff_exists=handoff_exists,
        remaining_pointer_path=pointer_path if pointer_exists else None,
        owned_artifacts=expected_artifacts,
    )


__all__ = [
    "LedgerError",
    "LedgerInspection",
    "LedgerLockError",
    "LedgerSafetyError",
    "MAX_LEDGER_BYTES",
    "SCHEMA_VERSION",
    "canonical_repo_key",
    "delete_ledger_entry",
    "find_ledger_for_handoff_path",
    "find_reusable_sibling_entry",
    "inspect_handoff_against_ledger",
    "ledger_file_path",
    "ledger_lock",
    "list_entries_for_repo",
    "list_owned_paths_for_repo",
    "load_ledger_entry",
    "normalize_handoff_rel",
    "resolve_ledger_dir",
    "save_ledger_entry",
    "validate_ledger_entry",
    "validate_safe_relpath",
]
