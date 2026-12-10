"""Read-only repository inventory and deterministic Repository Mode planning.

Gate 3 never writes handoff artifacts and never hashes source files.
"""
from __future__ import annotations

import codecs
import fnmatch
import io
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
import tokenize
from dataclasses import dataclass
from typing import Any, Iterable, Optional

from . import repo_ledger
from .repo_scope import (
    MANUAL_NON_GIT_NOTICE,
    ROOT_POINTER_FILENAME,
    UNSPLIT_SYMBOLS_FILENAME,
    V2_1_MAP_SENTINEL,
    V2_1_POINTER_SENTINEL,
    V2_2_MAP_SENTINEL,
    V2_2_POINTER_SENTINEL,
    V2_POINTER_SENTINEL,
    V2_README_SENTINEL,
    is_nested_repo_boundary,
    is_verified_macos_root_symlink,
)

SCAN_TIMEOUT_SECONDS = 30.0
MAX_DEPTH = 16
MAX_DISCOVERED_ENTRIES = 25_000
MAX_SELECTED_FILES = 500
MAX_TOTAL_INPUT_BYTES = 64 * 1024 * 1024
MAX_TOTAL_OUTPUT_BYTES = 64 * 1024 * 1024
MAX_TOTAL_PARTS = 1_000
MAX_IGNORE_FILE_BYTES = 1024 * 1024
MAX_MARKER_BYTES = 64 * 1024
GIT_BATCH_PATHS = 256
GIT_BATCH_BYTES = 256 * 1024
FILE_CHUNK_BYTES = 64 * 1024
SECRET_OVERLAP_CHARS = 512
MAX_SECRET_PER_FILE = 20
MAX_SECRET_PER_RUN = 200
HANDOFF_MARKER_FILENAME = ".riri-handoff-marker.json"
HANDOFF_MANIFEST_FILENAME = "handoff-manifest.json"
_LINE_BREAK_RE = re.compile(r"\r\n|\r|\n")


class RepositoryInventoryError(RuntimeError):
    """A blocking, fail-closed Repository Mode inventory error."""

    def __init__(self, message: str, exit_code: int = 2) -> None:
        super().__init__(message)
        self.exit_code = int(exit_code)


class _GitOperationalError(RuntimeError):
    pass


class _DubiousOwnershipError(RuntimeError):
    pass


class _IgnoreParseError(ValueError):
    pass


@dataclass(frozen=True)
class IgnoreRule:
    pattern: str
    base_rel: str
    negated: bool
    directory_only: bool
    has_slash: bool
    regex: str
    source: str
    line_number: int


@dataclass(frozen=True)
class _GitContext:
    executable: Path
    repository_root: Path
    git_dir: Path
    env: dict[str, str]
    trusted_excludes: str


@dataclass(frozen=True)
class _FileEntry:
    path: Path
    canonical_path: str
    parent: Path
    size: int


class _Deadline:
    def __init__(self, seconds: float = SCAN_TIMEOUT_SECONDS) -> None:
        self.ends_at = time.monotonic() + float(seconds)

    def remaining(self) -> float:
        value = self.ends_at - time.monotonic()
        if value <= 0:
            raise RepositoryInventoryError(
                f"Repository inventory exceeded the shared {SCAN_TIMEOUT_SECONDS:.1f}s deadline.",
                2,
            )
        return value

    def check(self) -> None:
        self.remaining()


def _canonical(path: Path) -> Path:
    try:
        return Path(os.path.abspath(os.fspath(path))).resolve(strict=False)
    except (OSError, RuntimeError, ValueError) as exc:
        raise RepositoryInventoryError("A repository path could not be canonicalized safely.", 2) from exc


def _within(path: Path, root: Path) -> bool:
    try:
        _canonical(path).relative_to(_canonical(root))
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def _is_reparse(path: Path, info: Optional[os.stat_result] = None) -> bool:
    try:
        result = info if info is not None else os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        if path.is_symlink():
            return True
    except (OSError, ValueError):
        return True
    if stat.S_ISLNK(result.st_mode):
        return True
    checker = getattr(os.path, "isjunction", None)
    if checker is not None:
        try:
            if checker(path):
                return True
        except (OSError, ValueError):
            return True
    if os.name == "nt":
        flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
        return bool(getattr(result, "st_file_attributes", 0) & flag)
    return False


def _assert_no_reparse_points(path: Path, *, require_exists: bool = False) -> None:
    """Inspect each existing component without following links or reparse points."""
    candidate = Path(os.path.abspath(os.fspath(path)))
    current = Path(candidate.anchor)
    parts = candidate.parts[1:] if candidate.anchor else candidate.parts
    for index, part in enumerate(parts):
        current = current / part
        try:
            info = os.lstat(current)
        except (FileNotFoundError, NotADirectoryError):
            if require_exists:
                raise _GitOperationalError(f"Required path does not exist: {current}")
            break
        except OSError as exc:
            raise _GitOperationalError(f"Cannot inspect path component: {current}") from exc
        is_macos_alias = is_verified_macos_root_symlink(current, info)
        if _is_reparse(current, info) and not is_macos_alias:
            raise _GitOperationalError(f"Path crosses a symlink, junction, or reparse point: {current}")
        if index < len(parts) - 1 and not is_macos_alias and not stat.S_ISDIR(info.st_mode):
            raise _GitOperationalError(f"Path component is not a directory: {current}")


def _repo_rel(path: Path, root: Path) -> str:
    try:
        relative = _canonical(path).relative_to(_canonical(root))
        value = relative.as_posix()
        if not value or value == ".":
            return ""
        value.encode("utf-8", errors="strict")
        if (
            value.startswith("/")
            or "\\" in value
            or any(part in {"", ".", ".."} for part in value.split("/"))
        ):
            raise ValueError("unsafe relative path")
        return value
    except UnicodeEncodeError as exc:
        raise RepositoryInventoryError(
            "A repository path is not valid UTF-8 and was excluded from inventory.",
            2,
        ) from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise RepositoryInventoryError(
            "A discovered path escaped the canonical repository root.",
            2,
        ) from exc


def _display_rel(path: Path, root: Path) -> str:
    """Display the lexical in-repository entry path without following symlinks."""
    try:
        candidate = Path(os.path.abspath(os.fspath(path)))
        root_path = Path(os.path.abspath(os.fspath(root)))
        relative = candidate.relative_to(root_path)
        value = relative.as_posix()
        value.encode("utf-8", errors="strict")
        if any(part in {"", ".", ".."} for part in value.split("/")):
            raise ValueError("unsafe display path")
        return value
    except (OSError, RuntimeError, ValueError, UnicodeError):
        return "<invalid-path>"


def _resolve_git_executable(
    repository_root: Path,
    path_value: Optional[str] = None,
) -> Optional[Path]:
    """Resolve a trusted absolute Git executable without searching CWD."""
    search_path = os.environ.get("PATH", "") if path_value is None else path_value
    entries = search_path.split(os.pathsep)
    if os.name == "nt":
        extensions = [".exe", ".com"]
        names = ["git" + extension for extension in extensions]
    else:
        names = ["git"]
    seen: set[str] = set()
    for entry in entries:
        if not entry or entry.strip() in {".", os.curdir}:
            continue
        directory = Path(entry)
        # Relative PATH entries are CWD-relative and therefore not trusted:
        # the working directory may itself be attacker-controlled.
        if not directory.is_absolute():
            continue
        for name in names:
            try:
                candidate = Path(os.path.abspath(os.fspath(directory / name)))
                key = os.path.normcase(str(candidate))
                if key in seen:
                    continue
                seen.add(key)
                _assert_no_reparse_points(candidate, require_exists=True)
                resolved = candidate.resolve(strict=True)
                _assert_no_reparse_points(resolved, require_exists=True)
                info = os.stat(resolved, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or _within(resolved, repository_root):
                    continue
                if os.name != "nt" and not os.access(resolved, os.X_OK):
                    continue
                return resolved
            except (OSError, RuntimeError, ValueError, _GitOperationalError):
                continue
    return None


def _git_environment() -> dict[str, str]:
    """Keep ordinary OS/user config variables; remove every inherited GIT_*."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith("GIT_")
    }
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_PAGER"] = "cat"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return env


def _validated_git_dir(scope: Any) -> Path:
    root = Path(scope.repository_root)
    marker = root / ".git"
    try:
        info = os.lstat(marker)
    except OSError as exc:
        raise _GitOperationalError("The validated .git marker is no longer readable.") from exc
    if _is_reparse(marker, info):
        raise _GitOperationalError("The .git marker became a symlink or reparse point.")
    if stat.S_ISDIR(info.st_mode):
        _assert_no_reparse_points(marker, require_exists=True)
        git_dir = marker.resolve(strict=True)
    elif stat.S_ISREG(info.st_mode):
        if info.st_size > 4096:
            raise _GitOperationalError("The .git pointer file exceeds 4096 bytes.")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(marker, flags)
            with os.fdopen(descriptor, "rb") as stream:
                payload = stream.read(4097)
        except OSError as exc:
            raise _GitOperationalError("The .git pointer file cannot be read safely.") from exc
        if len(payload) > 4096:
            raise _GitOperationalError("The .git pointer file exceeds 4096 bytes.")
        try:
            pointer = payload.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise _GitOperationalError("The .git pointer file is not UTF-8.") from exc
        pointer = pointer.rstrip("\r\n")
        if "\n" in pointer or "\r" in pointer or not pointer.startswith("gitdir: "):
            raise _GitOperationalError("The .git pointer file is malformed.")
        value = pointer[len("gitdir: "):]
        if not value or value != value.strip() or value.startswith(("\\\\", "//")):
            raise _GitOperationalError("UNC, empty, and padded gitdir targets are not allowed.")
        target = Path(value)
        if not target.is_absolute():
            target = root / target
        _assert_no_reparse_points(target, require_exists=True)
        git_dir = target.resolve(strict=True)
        if not git_dir.is_dir():
            raise _GitOperationalError("The gitdir pointer does not target a directory.")
    else:
        raise _GitOperationalError("The .git marker is not a directory or regular pointer file.")

    if not git_dir.is_dir():
        raise _GitOperationalError("The resolved Git metadata directory is invalid.")

    common_file = git_dir / "commondir"
    try:
        common_info = os.lstat(common_file)
    except FileNotFoundError:
        common_info = None
    except OSError as exc:
        raise _GitOperationalError("Cannot inspect the Git commondir pointer.") from exc
    if common_info is not None:
        if (
            _is_reparse(common_file, common_info)
            or not stat.S_ISREG(common_info.st_mode)
            or common_info.st_size > 4096
        ):
            raise _GitOperationalError("The Git commondir pointer is unsafe.")
        try:
            value = common_file.read_bytes().decode("utf-8", errors="strict").strip()
        except (OSError, UnicodeError) as exc:
            raise _GitOperationalError("The Git commondir pointer is unreadable or not UTF-8.") from exc
        if not value or value.startswith(("\\\\", "//")) or "\x00" in value:
            raise _GitOperationalError("UNC or malformed commondir targets are not allowed.")
        target = Path(value)
        if not target.is_absolute():
            target = git_dir / target
        _assert_no_reparse_points(target, require_exists=True)
        if not target.resolve(strict=True).is_dir():
            raise _GitOperationalError("The Git commondir target is not a directory.")
    return git_dir


def _run_process(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    deadline: _Deadline,
    input_bytes: Optional[bytes] = None,
) -> subprocess.CompletedProcess[bytes]:
    try:
        result = subprocess.run(
            argv,
            cwd=str(cwd),
            env=env,
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=deadline.remaining(),
            check=False,
            shell=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RepositoryInventoryError(
            f"Git or inventory traversal exceeded the shared {SCAN_TIMEOUT_SECONDS:.1f}s deadline.",
            2,
        ) from exc
    except (FileNotFoundError, PermissionError, OSError) as exc:
        raise _GitOperationalError(f"Git could not be started: {exc}") from exc
    if (
        result.returncode == 128
        and b"dubious ownership" in (result.stderr or b"").lower()
    ):
        raise _DubiousOwnershipError(
            "Git refused this repository because of dubious ownership; Repository Mode fails closed."
        )
    return result


def _global_excludes_path(
    executable: Path,
    env: dict[str, str],
    repository_root: Path,
    deadline: _Deadline,
) -> str:
    cwd = Path(tempfile.gettempdir()).resolve()
    if _within(cwd, repository_root):
        cwd = Path.home().resolve()
    if _within(cwd, repository_root):
        raise _GitOperationalError("No Git config working directory is available outside the repository.")
    command = [
        str(executable), "--no-optional-locks", "--no-pager",
        "-c", "core.fsmonitor=false",
        "-c", "core.untrackedCache=false",
        "config", "--global", "--path", "--get", "core.excludesFile",
    ]
    result = _run_process(command, cwd=cwd, env=env, deadline=deadline)
    if result.returncode == 1:
        return ""
    if result.returncode != 0:
        raise _GitOperationalError("Could not resolve the trusted user-global core.excludesFile.")
    try:
        value = result.stdout.decode("utf-8", errors="strict").strip()
    except UnicodeDecodeError as exc:
        raise _GitOperationalError("The user-global excludes path is not UTF-8.") from exc
    if not value:
        return ""
    if "\x00" in value or any(ord(char) < 32 for char in value):
        raise _GitOperationalError("The user-global excludes path contains control characters.")
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = Path.home() / candidate
    try:
        # Inspect the configured spelling before resolving it: resolve() alone
        # would hide a symlink that redirects outside the trusted config path.
        _assert_no_reparse_points(candidate)
    except _GitOperationalError as exc:
        raise _GitOperationalError("The user-global excludes path crosses a reparse point.") from exc
    candidate = _canonical(candidate)
    if _within(candidate, repository_root):
        raise _GitOperationalError("The user-global excludes file resolves inside the untrusted repository.")
    try:
        _assert_no_reparse_points(candidate)
        if candidate.exists():
            info = os.lstat(candidate)
            if _is_reparse(candidate, info) or not stat.S_ISREG(info.st_mode):
                raise _GitOperationalError("The user-global excludes path is not a regular local file.")
    except OSError as exc:
        raise _GitOperationalError("Cannot inspect the user-global excludes file safely.") from exc
    return str(candidate)


def _prepare_git_context(
    scope: Any,
    deadline: _Deadline,
    validated_git_dir: Path,
) -> Optional[_GitContext]:
    deadline.check()
    root = Path(scope.repository_root)
    executable = _resolve_git_executable(root)
    deadline.check()
    if executable is None:
        return None
    env = _git_environment()
    trusted_excludes = _global_excludes_path(executable, env, root, deadline)
    return _GitContext(executable, root, validated_git_dir, env, trusted_excludes)


def _git_base(context: _GitContext) -> list[str]:
    return [
        str(context.executable),
        "--no-optional-locks",
        "--no-pager",
        f"--git-dir={context.git_dir}",
        f"--work-tree={context.repository_root}",
        "-c", "core.fsmonitor=false",
        "-c", "core.untrackedCache=false",
        "-c", f"core.excludesFile={context.trusted_excludes}",
    ]


def _git_call(
    context: _GitContext,
    arguments: list[str],
    deadline: _Deadline,
    input_bytes: Optional[bytes] = None,
) -> subprocess.CompletedProcess[bytes]:
    return _run_process(
        _git_base(context) + arguments,
        cwd=context.repository_root,
        env=context.env,
        deadline=deadline,
        input_bytes=input_bytes,
    )


def _parse_check_ignore_records(
    payload: bytes,
) -> tuple[list[tuple[Optional[str], Optional[str], Optional[str], Optional[str]]], int]:
    if payload and not payload.endswith(b"\x00"):
        raise _GitOperationalError("Git check-ignore output is not NUL terminated.")
    fields = payload.split(b"\x00")
    if fields and fields[-1] == b"":
        fields.pop()
    if len(fields) % 4:
        raise _GitOperationalError("Git check-ignore returned malformed NUL-delimited output.")
    records: list[tuple[Optional[str], Optional[str], Optional[str], Optional[str]]] = []
    invalid = 0
    for offset in range(0, len(fields), 4):
        decoded: list[Optional[str]] = []
        bad = False
        for value in fields[offset:offset + 4]:
            try:
                decoded.append(value.decode("utf-8", errors="strict"))
            except UnicodeDecodeError:
                decoded.append(None)
                bad = True
        invalid += int(bad)
        records.append((decoded[0], decoded[1], decoded[2], decoded[3]))
    return records, invalid


def _parse_ls_files(payload: bytes) -> tuple[set[str], int]:
    if payload and not payload.endswith(b"\x00"):
        raise _GitOperationalError("Git ls-files output is not NUL terminated.")
    fields = payload.split(b"\x00")
    if fields and fields[-1] == b"":
        fields.pop()
    paths: set[str] = set()
    invalid = 0
    for raw in fields:
        try:
            path = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            invalid += 1
            continue
        if (
            not path
            or path.startswith(("/", "\\"))
            or "\x00" in path
            or any(part in {"", ".", ".."} for part in path.replace("\\", "/").split("/"))
        ):
            invalid += 1
            continue
        paths.add(path)
    return paths, invalid


def _git_handoff_visibility(
    context: _GitContext,
    scope: Any,
    deadline: _Deadline,
    *,
    pointer_rel: Optional[str] = None,
) -> list[str]:
    root = Path(scope.repository_root)
    handoff_rel = _repo_rel(Path(scope.handoff_root), root)
    child_rel = handoff_rel.rstrip("/") + "/" + HANDOFF_MANIFEST_FILENAME
    map_rel = handoff_rel.rstrip("/") + "/00_MAP.md"
    unsplit_rel = handoff_rel.rstrip("/") + "/" + UNSPLIT_SYMBOLS_FILENAME
    paths = [handoff_rel, handoff_rel.rstrip("/") + "/", child_rel, map_rel, unsplit_rel]
    if pointer_rel:
        paths.append(pointer_rel)
    input_bytes = ("\x00".join(paths) + "\x00").encode("utf-8")
    result = _git_call(
        context,
        ["check-ignore", "--no-index", "--stdin", "-v", "-z"],
        deadline,
        input_bytes=input_bytes,
    )
    if result.returncode not in {0, 1}:
        detail = (result.stderr or b"").decode("utf-8", errors="replace")[:240]
        raise _GitOperationalError(f"Git handoff visibility check failed: {detail}")
    records, invalid = _parse_check_ignore_records(result.stdout or b"")
    if invalid:
        raise _GitOperationalError("Git returned a non-UTF-8 handoff visibility record.")
    if result.returncode == 0 and not records:
        raise _GitOperationalError("Git returned success without check-ignore records.")
    ignored: list[str] = []
    for source, line, pattern, pathname in records:
        if pattern and not pattern.startswith("!"):
            ignored.append(
                f"{source or '<unknown>'}:{line or '?'}:{pattern} ({pathname or 'handoff'})"
            )
    return ignored


def _git_tracked_paths(
    context: _GitContext,
    scope: Any,
    deadline: _Deadline,
) -> tuple[set[str], int]:
    root = Path(scope.repository_root)
    scan_rel = _repo_rel(Path(scope.scan_scope), root)
    command = ["ls-files", "-z"]
    if scan_rel:
        command.extend(["--", f":(literal,top){scan_rel}"])
    result = _git_call(context, command, deadline)
    if result.returncode != 0:
        detail = (result.stderr or b"").decode("utf-8", errors="replace")[:240]
        raise _GitOperationalError(f"Git tracked-file inventory failed: {detail}")
    return _parse_ls_files(result.stdout or b"")


def _git_ignore_candidates(
    context: _GitContext,
    files: list[_FileEntry],
    directories: list[Path],
    tracked: set[str],
    scope: Any,
    deadline: _Deadline,
) -> tuple[dict[str, str], dict[str, str], int]:
    root = Path(scope.repository_root)
    queries: list[tuple[str, str, bool]] = []
    for directory in directories:
        if directory == Path(scope.scan_scope):
            continue
        rel = _repo_rel(directory, root)
        if rel:
            queries.append((rel + "/", rel, True))
    for item in files:
        if item.canonical_path not in tracked:
            queries.append((item.canonical_path, item.canonical_path, False))

    ignored_files: dict[str, str] = {}
    ignored_directories: dict[str, str] = {}
    invalid_count = 0
    cursor = 0
    while cursor < len(queries):
        deadline.check()
        chunk: list[tuple[str, str, bool]] = []
        byte_count = 0
        while cursor < len(queries) and len(chunk) < GIT_BATCH_PATHS:
            query = queries[cursor][0].encode("utf-8", errors="strict") + b"\x00"
            if chunk and byte_count + len(query) > GIT_BATCH_BYTES:
                break
            chunk.append(queries[cursor])
            byte_count += len(query)
            cursor += 1
        payload = b"".join(query.encode("utf-8") + b"\x00" for query, _, _ in chunk)
        result = _git_call(
            context,
            ["check-ignore", "--stdin", "-v", "-z", "--non-matching"],
            deadline,
            payload,
        )
        if result.returncode not in {0, 1}:
            detail = (result.stderr or b"").decode("utf-8", errors="replace")[:240]
            raise _GitOperationalError(f"Git source ignore check failed: {detail}")
        records, invalid = _parse_check_ignore_records(result.stdout or b"")
        invalid_count += invalid
        if len(records) != len(chunk):
            raise _GitOperationalError("Git check-ignore returned a different record count from its input.")
        for (query, original, is_dir), record in zip(chunk, records):
            source, line, pattern, output_path = record
            if any(value is None for value in record):
                reason = "invalid_utf8_git_path"
                if is_dir:
                    ignored_directories[original] = reason
                else:
                    ignored_files[original] = reason
                continue
            if output_path and output_path.rstrip("/") != original:
                raise _GitOperationalError("Git check-ignore output path did not match its input.")
            if pattern and not pattern.startswith("!"):
                detail = f"{source or '<unknown>'}:{line or '?'}:{pattern}"
                if is_dir:
                    ignored_directories[original] = detail
                else:
                    ignored_files[original] = detail
    return ignored_files, ignored_directories, invalid_count


def _strip_escaped_trailing_spaces(line: str) -> str:
    end = len(line)
    while end and line[end - 1] == " ":
        slashes = 0
        index = end - 2
        while index >= 0 and line[index] == "\\":
            slashes += 1
            index -= 1
        if slashes % 2:
            break
        end -= 1
    return line[:end]


def _glob_regex(pattern: str) -> str:
    """Translate the supported gitignore glob syntax into a slash-aware regex."""
    result: list[str] = []
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "\\":
            index += 1
            if index >= len(pattern):
                raise _IgnoreParseError("trailing escape")
            result.append(re.escape(pattern[index]))
            index += 1
            continue
        if char == "*":
            if index + 1 < len(pattern) and pattern[index + 1] == "*":
                before = index == 0 or pattern[index - 1] == "/"
                after = index + 2
                after_slash = after < len(pattern) and pattern[after] == "/"
                if before and after_slash:
                    result.append("(?:.*/)?")
                    index += 3
                    continue
                if before and after == len(pattern):
                    result.append(".*")
                    index += 2
                    continue
                result.append("[^/]*")
                index += 2
                continue
            result.append("[^/]*")
            index += 1
            continue
        if char == "?":
            result.append("[^/]")
            index += 1
            continue
        if char == "[":
            end = index + 1
            if end < len(pattern) and pattern[end] in "!^":
                end += 1
            if end < len(pattern) and pattern[end] == "]":
                end += 1
            while end < len(pattern) and pattern[end] != "]":
                end += 1
            if end >= len(pattern):
                raise _IgnoreParseError("unclosed bracket character class")
            body = pattern[index + 1:end]
            if "/" in body:
                raise _IgnoreParseError("slash in bracket character class")
            if body.startswith("!"):
                body = "^" + body[1:]
            body = body.replace("\\", "\\\\")
            result.append("[" + body + "]")
            index = end + 1
            continue
        result.append(re.escape(char))
        index += 1
    return "".join(result)


def _parse_ignore_lines(
    text: str,
    *,
    base_rel: str = "",
    source: str = "<memory>",
) -> list[IgnoreRule]:
    rules: list[IgnoreRule] = []
    for line_number, original in enumerate(text.split("\n"), 1):
        line = original[:-1] if original.endswith("\r") else original
        line = _strip_escaped_trailing_spaces(line)
        if not line:
            continue
        if line.startswith("#"):
            continue
        if line.startswith("\\#"):
            line = line[1:]
        negated = False
        if line.startswith("!"):
            negated = True
            line = line[1:]
        elif line.startswith("\\!"):
            line = line[1:]
        if not line:
            raise _IgnoreParseError(f"{source}:{line_number}: empty pattern")
        anchored = line.startswith("/")
        if anchored:
            line = line[1:]
        directory_only = line.endswith("/")
        if directory_only:
            line = line[:-1]
        if not line:
            raise _IgnoreParseError(f"{source}:{line_number}: empty pattern")
        try:
            regex = _glob_regex(line)
            re.compile(regex)
        except re.error as exc:
            raise _IgnoreParseError(f"{source}:{line_number}: invalid glob character class") from exc
        except _IgnoreParseError as exc:
            raise _IgnoreParseError(f"{source}:{line_number}: {exc}") from exc
        rules.append(
            IgnoreRule(
                pattern=line,
                base_rel=base_rel,
                negated=negated,
                directory_only=directory_only,
                has_slash=anchored or "/" in line,
                regex=regex,
                source=source,
                line_number=line_number,
            )
        )
    return rules


def _read_ignore_file(path: Path, base_rel: str, deadline: _Deadline) -> list[IgnoreRule]:
    deadline.check()
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise _IgnoreParseError(f"{path.name} cannot be inspected: {exc}") from exc
    try:
        _assert_no_reparse_points(path, require_exists=True)
    except _GitOperationalError as exc:
        raise _IgnoreParseError(f"{path.name} crosses a reparse point") from exc
    if _is_reparse(path, info) or not stat.S_ISREG(info.st_mode):
        raise _IgnoreParseError(f"{path.name} is a symlink, junction, reparse point, or non-file")
    if info.st_size > MAX_IGNORE_FILE_BYTES:
        raise _IgnoreParseError(f"{path.name} exceeds the 1 MiB limit")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as stream:
            payload = stream.read(MAX_IGNORE_FILE_BYTES + 1)
    except OSError as exc:
        raise _IgnoreParseError(f"{path.name} cannot be read safely: {exc}") from exc
    if len(payload) > MAX_IGNORE_FILE_BYTES:
        raise _IgnoreParseError(f"{path.name} exceeds the 1 MiB limit")
    try:
        text = payload.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise _IgnoreParseError(f"{path.name} is not valid UTF-8") from exc
    return _parse_ignore_lines(text, base_rel=base_rel, source=path.name)


def _git_config_case_sensitivity(git_dir: Optional[Path]) -> Optional[bool]:
    """Read core.ignoreCase as plain data only; never invoke config includes."""
    if git_dir is None:
        return None
    candidates = [git_dir / "config"]
    common = git_dir / "commondir"
    try:
        common_info = os.lstat(common)
        if not _is_reparse(common, common_info) and stat.S_ISREG(common_info.st_mode) and common_info.st_size <= 4096:
            value = common.read_text(encoding="utf-8").strip()
            common_dir = Path(value)
            if not common_dir.is_absolute():
                common_dir = git_dir / common_dir
            candidates.append(common_dir / "config")
    except (OSError, UnicodeError, ValueError):
        pass
    for path in candidates:
        try:
            info = os.lstat(path)
        except (FileNotFoundError, OSError):
            continue
        if _is_reparse(path, info) or not stat.S_ISREG(info.st_mode) or info.st_size > MAX_IGNORE_FILE_BYTES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        section = ""
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith(("#", ";")):
                continue
            if line.startswith("[") and line.endswith("]"):
                section_parts = line[1:-1].strip().split(None, 1)
                section = section_parts[0].casefold() if section_parts else ""
                continue
            if section == "core" and "=" in line:
                key, value = line.split("=", 1)
                if key.strip().casefold() == "ignorecase":
                    folded = value.strip().strip('"').casefold()
                    if folded in {"true", "yes", "on", "1"}:
                        return False
                    if folded in {"false", "no", "off", "0"}:
                        return True
                    return None
    return None


def _probe_case_sensitive(root: Path) -> Optional[bool]:
    """Probe an existing name without creating probe files or modifying the repository."""
    try:
        for entry in root.iterdir():
            name = entry.name
            for index, char in enumerate(name):
                if not char.isalpha() or char.swapcase() == char:
                    continue
                alternate = entry.with_name(name[:index] + char.swapcase() + name[index + 1:])
                if os.path.lexists(alternate):
                    try:
                        return not os.path.samefile(entry, alternate)
                    except OSError:
                        return None
                return True
    except OSError:
        return None
    return None


def _case_sensitive(root: Path, git_dir: Optional[Path], has_rules: bool) -> Optional[bool]:
    if not has_rules:
        return True
    configured = _git_config_case_sensitivity(git_dir)
    return configured if configured is not None else _probe_case_sensitive(root)


def _rule_matches(
    rule: IgnoreRule,
    relative_path: str,
    is_dir: bool,
    case_sensitive: bool,
) -> bool:
    if rule.base_rel:
        prefix = rule.base_rel.rstrip("/") + "/"
        if relative_path == rule.base_rel:
            relative = ""
        elif relative_path.startswith(prefix):
            relative = relative_path[len(prefix):]
        else:
            return False
    else:
        relative = relative_path
    if not relative:
        return False
    components = relative.split("/")
    candidates: list[tuple[str, bool]] = []
    for index in range(1, len(components) + 1):
        candidates.append((
            "/".join(components[:index]),
            index < len(components) or is_dir,
        ))
    flags = 0 if case_sensitive else re.IGNORECASE
    for candidate_path, candidate_is_dir in candidates:
        if rule.directory_only and not candidate_is_dir:
            continue
        candidate = candidate_path if rule.has_slash else candidate_path.rsplit("/", 1)[-1]
        if re.fullmatch(rule.regex, candidate, flags=flags):
            return True
    return False


def _is_ignored(
    relative_path: str,
    is_dir: bool,
    rules: Iterable[IgnoreRule],
    case_sensitive: bool,
) -> tuple[bool, Optional[str]]:
    ordered_rules = list(rules)

    def ignored_at(path: str, path_is_dir: bool) -> tuple[bool, Optional[str]]:
        ignored = False
        provenance: Optional[str] = None
        for rule in ordered_rules:
            if _rule_matches(rule, path, path_is_dir, case_sensitive):
                ignored = not rule.negated
                provenance = f"{rule.source}:{rule.line_number}:{'!' if rule.negated else ''}{rule.pattern}"
        return ignored, provenance

    # Git cannot re-include a descendant while any parent directory remains
    # excluded. Check each parent independently so a later !child rule cannot
    # incorrectly undo an earlier directory exclusion.
    components = relative_path.split("/")
    for index in range(1, len(components)):
        parent = "/".join(components[:index])
        ignored, provenance = ignored_at(parent, True)
        if ignored:
            return True, provenance

    return ignored_at(relative_path, is_dir)


def _safe_json(path: Path, maximum: int = MAX_MARKER_BYTES) -> Optional[dict[str, Any]]:
    try:
        info = os.lstat(path)
    except (FileNotFoundError, OSError):
        return None
    if _is_reparse(path, info) or not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
        return None
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as stream:
            payload = stream.read(maximum + 1)
        if len(payload) > maximum:
            return None
        obj = json.loads(payload.decode("utf-8", errors="strict"))
        return obj if isinstance(obj, dict) else None
    except (OSError, UnicodeError, ValueError, TypeError):
        return None


def _valid_handoff_marker(directory: Path) -> bool:
    marker = _safe_json(directory / HANDOFF_MARKER_FILENAME)
    if marker is None:
        return False
    version = marker.get("schema_version")
    return (
        marker.get("tool_id") == "riri_splitter"
        and marker.get("output_kind") == "repository_handoff"
        and isinstance(version, int)
        and not isinstance(version, bool)
        and version >= 1
    )


def _valid_handoff_manifest(directory: Path) -> bool:
    manifest = _safe_json(directory / HANDOFF_MANIFEST_FILENAME)
    return bool(
        manifest
        and manifest.get("tool_id") == "riri_splitter"
        and manifest.get("mode") == "repository_handoff"
    )


def _is_interrupted_directory(name: str, engine_module: Any) -> bool:
    folded = name.casefold()
    if folded.startswith(".riri-handoff-stage-") or folded.startswith(".riri-handoff-prev-"):
        return len(name) > len(".riri-handoff-stage-")
    if folded.startswith(".riri-purge-stage-") or folded.startswith(".backup-"):
        return len(name) > len(".backup-")
    helper = getattr(engine_module, "_is_interrupted_part_stage", None)
    if callable(helper):
        try:
            if helper(name):
                return True
        except Exception:
            pass
    return bool(re.search(r"(?:_part|\.parts)\.tmp-.+", name, flags=re.IGNORECASE))


def _read_first_line_safe(path: Path, max_bytes: int = 256) -> Optional[str]:
    try:
        info = os.lstat(path)
    except (FileNotFoundError, OSError):
        return None
    if _is_reparse(path, info) or not stat.S_ISREG(info.st_mode):
        return None
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as stream:
            raw = stream.read(max_bytes)
        text = raw.decode("utf-8", errors="replace")
        return text.split("\n", 1)[0].rstrip("\r")
    except (OSError, ValueError):
        return None


def _is_v2_handoff_sentinel_dir(directory: Path) -> bool:
    """Detect a v2.0, v2.1, or v2.2 handoff directory by its sentinel (for scan exclusion only)."""
    v2_1_map = directory / "00_MAP.md"
    try:
        v2_1_info = os.lstat(v2_1_map)
    except (FileNotFoundError, OSError):
        v2_1_info = None
    if v2_1_info is not None and not _is_reparse(v2_1_map, v2_1_info) and stat.S_ISREG(v2_1_info.st_mode):
        if _read_first_line_safe(v2_1_map) in {
            V2_2_MAP_SENTINEL,
            V2_1_MAP_SENTINEL,
            "# AI Code Slices Map — Riri v2.2",
        }:
            return True

    map_path = directory / "MAP.md"
    try:
        map_info = os.lstat(map_path)
    except (FileNotFoundError, OSError):
        return False
    if _is_reparse(map_path, map_info) or not stat.S_ISREG(map_info.st_mode):
        return False
    first_line = _read_first_line_safe(directory / "README.md")
    return first_line == V2_README_SENTINEL


def _is_v2_pointer_file(path: Path) -> bool:
    """Detect a Riri root pointer file by filename pattern + line-1 sentinel (for scan exclusion only)."""
    name = path.name
    is_v2_1_name = name == ROOT_POINTER_FILENAME or re.fullmatch(r"AI_CODE_SLICES_[2-9]\.md", name) is not None
    is_v2_0_name = name == "README_riri.md" or re.fullmatch(r"README_riri_[2-9]\.md", name) is not None
    if not (is_v2_1_name or is_v2_0_name):
        return False
    first_line = _read_first_line_safe(path)
    return first_line in {
        V2_2_POINTER_SENTINEL,
        V2_1_POINTER_SENTINEL,
        "# AI Code Slices — Riri v2.2",
        V2_POINTER_SENTINEL,
    }


def _directory_ownership_reason(directory: Path, engine_module: Any) -> Optional[str]:
    if _valid_handoff_marker(directory) or _valid_handoff_manifest(directory) or _is_v2_handoff_sentinel_dir(directory):
        return "prior_repository_handoff"

    root_marker = directory / ".ai-code-splitter-root.json"
    marker = _safe_json(root_marker)
    root_owned = getattr(engine_module, "_is_root_owned", None)
    if marker and callable(root_owned):
        try:
            if root_owned(directory):
                return "legacy_riri_output_root"
        except Exception:
            pass

    if directory.name.casefold().endswith("_part"):
        manifests = (directory / "1_MANIFEST.json", directory / "manifest.json")
        safe_manifest_exists = any(
            path.is_file() and not _is_reparse(path)
            for path in manifests
        )
        owned = getattr(engine_module, "_owned_part_dir", None)
        if safe_manifest_exists and callable(owned):
            try:
                if owned(directory):
                    return "legacy_riri_part_directory"
            except Exception:
                pass
    return None


def _load_info_exclude(git_dir: Optional[Path], deadline: _Deadline) -> list[IgnoreRule]:
    if git_dir is None:
        return []
    try:
        return _read_ignore_file(git_dir / "info" / "exclude", "", deadline)
    except _IgnoreParseError as exc:
        raise RepositoryInventoryError(
            f"Root .git/info/exclude fail-closed: {exc}",
            2,
        ) from exc


def _load_scope_ignore_rules(
    scope: Any,
    deadline: _Deadline,
    git_dir: Optional[Path],
    *,
    end_directory: Optional[Path] = None,
) -> tuple[list[IgnoreRule], Optional[bool]]:
    root = Path(scope.repository_root)
    target = Path(end_directory or scope.scan_scope)
    try:
        relative = target.relative_to(root)
    except ValueError as exc:
        raise RepositoryInventoryError("Ignore-rule scope escaped repository_root.", 2) from exc

    rules = _load_info_exclude(git_dir, deadline)
    chain = [root]
    current = root
    for component in relative.parts:
        current = current / component
        chain.append(current)
    for directory in chain:
        deadline.check()
        base_rel = "" if directory == root else directory.relative_to(root).as_posix()
        path = directory / ".gitignore"
        try:
            rules.extend(_read_ignore_file(path, base_rel, deadline))
        except _IgnoreParseError as exc:
            raise RepositoryInventoryError(
                f"Root/ancestor .gitignore fail-closed at {base_rel or '.'}: {exc}",
                2,
            ) from exc

    case = _case_sensitive(root, git_dir, bool(rules))
    if case is None:
        raise RepositoryInventoryError(
            "Cannot determine repository/filesystem case sensitivity for fail-closed ignore evaluation.",
            2,
        )
    return rules, case


def _check_fallback_handoff_visibility(
    scope: Any,
    deadline: _Deadline,
    git_dir: Optional[Path],
    *,
    pointer_rel: Optional[str] = None,
) -> None:
    root = Path(scope.repository_root)
    handoff = Path(scope.handoff_root)
    rules, case = _load_scope_ignore_rules(
        scope,
        deadline,
        git_dir,
        end_directory=handoff.parent,
    )
    handoff_rel = _repo_rel(handoff, root)
    ignored, provenance = _is_ignored(handoff_rel, True, rules, case)
    if ignored:
        raise RepositoryInventoryError(
            f"The repository handoff path is ignored by fallback rule {provenance or '<unknown>'}.",
            2,
        )
    if pointer_rel:
        ptr_ignored, ptr_prov = _is_ignored(pointer_rel, False, rules, case)
        if ptr_ignored:
            raise RepositoryInventoryError(
                f"The repository root pointer '{pointer_rel}' is ignored by fallback rule {ptr_prov or '<unknown>'}.",
                2,
            )

    nested_ignore = handoff / ".gitignore"
    try:
        nested_rules = _read_ignore_file(nested_ignore, handoff_rel, deadline)
    except _IgnoreParseError as exc:
        raise RepositoryInventoryError(f"Handoff .gitignore fail-closed: {exc}", 2) from exc
    child_rules = rules + nested_rules
    for child_name in (HANDOFF_MANIFEST_FILENAME, "00_MAP.md", UNSPLIT_SYMBOLS_FILENAME):
        child_rel = handoff_rel.rstrip("/") + "/" + child_name
        child_ignored, child_provenance = _is_ignored(child_rel, False, child_rules, case)
        if child_ignored:
            kind = "manifest" if child_name == HANDOFF_MANIFEST_FILENAME else child_name
            raise RepositoryInventoryError(
                f"The repository handoff {kind} is ignored by fallback rule {child_provenance or '<unknown>'}.",
                2,
            )


def _user_ignore(path_rel: str, filename: str, patterns: list[str]) -> bool:
    def matches(value: str, pattern: str) -> bool:
        normalized_value = str(value).replace("\\", "/").rstrip("/")
        normalized_pattern = str(pattern).replace("\\", "/").rstrip("/")
        if not normalized_pattern:
            return False
        return fnmatch.fnmatchcase(
            normalized_value.casefold(), normalized_pattern.casefold()
        )

    return any(
        matches(filename, pattern) or matches(path_rel, pattern)
        for pattern in patterns
        if pattern
    )


def _sensitive_category(path: Path, scan_scope: Path, engine_module: Any) -> str:
    name = path.name.casefold()
    if name in getattr(engine_module, "SENSITIVE_NAMES", set()) or name.startswith(".env."):
        return "sensitive_filename"
    if path.suffix.casefold() in getattr(engine_module, "SENSITIVE_SUFFIXES", set()):
        return "sensitive_extension"
    try:
        parts = tuple(part.casefold() for part in path.relative_to(scan_scope).parts)
    except ValueError:
        parts = (name,)
    if set(parts).intersection(getattr(engine_module, "SENSITIVE_DIR_NAMES", set())):
        return "sensitive_directory"
    sequences = getattr(engine_module, "SENSITIVE_PATH_SEQUENCES", set())
    if any(
        parts[index:index + len(sequence)] == sequence
        for sequence in sequences
        for index in range(max(0, len(parts) - len(sequence) + 1))
    ):
        return "sensitive_credential_store"
    return "sensitive_path"


def _sensitive_directory(path: Path, scan_scope: Path, engine_module: Any) -> bool:
    checker = getattr(engine_module, "_looks_sensitive", None)
    if not callable(checker):
        return False
    try:
        return bool(checker(path / "__riri_inventory_probe__", scan_scope))
    except Exception:
        return False


def _is_nested_repository(path: Path, repository_root: Path) -> bool:
    try:
        # A present .git entry is a boundary even when malformed; do not mix it
        # into the parent inventory.
        os.lstat(path / ".git")
        return path.resolve(strict=True) != repository_root.resolve(strict=True) and is_nested_repo_boundary(
            path, repository_root
        )
    except FileNotFoundError:
        return False
    except OSError:
        # An unreadable nested marker is treated conservatively as a boundary.
        return True


def _load_initial_fallback_rules(
    scope: Any,
    deadline: _Deadline,
    git_dir: Optional[Path],
) -> tuple[list[IgnoreRule], bool]:
    rules, case = _load_scope_ignore_rules(scope, deadline, git_dir)
    return rules, bool(case)


def _walk_inventory(
    scope: Any,
    args: Any,
    engine_module: Any,
    deadline: _Deadline,
    *,
    fallback: bool,
    initial_rules: Optional[list[IgnoreRule]] = None,
    fallback_case_sensitive: bool = True,
    git_context: Optional[_GitContext] = None,
    tracked_paths: Optional[set[str]] = None,
) -> dict[str, Any]:
    root = Path(scope.repository_root)
    scan_scope = Path(scope.scan_scope)
    handoff_key = _canonical(Path(scope.handoff_root)).as_posix().casefold()
    owned_dir_keys = {handoff_key}
    owned_pointer_keys: set[str] = set()
    try:
        ledger_owned = repo_ledger.list_owned_paths_for_repo(
            root, ledger_dir=getattr(args, "_ledger_dir", None),
        )
        for rel in ledger_owned.get("handoff_dirs", ()):
            owned_dir_keys.add(_canonical(root.joinpath(*rel.split("/"))).as_posix().casefold())
        for rel in ledger_owned.get("pointers", ()):
            owned_pointer_keys.add(_canonical(root.joinpath(*rel.split("/"))).as_posix().casefold())
    except repo_ledger.LedgerError:
        pass
    allocated_pointer_rel = getattr(args, "_allocated_pointer_rel", None)
    if isinstance(allocated_pointer_rel, str) and allocated_pointer_rel:
        owned_pointer_keys.add(
            _canonical(root.joinpath(*allocated_pointer_rel.split("/"))).as_posix().casefold()
        )
    ignored_names = {
        str(value).casefold()
        for value in getattr(engine_module, "DEFAULT_IGNORED_DIRS", set())
    }
    no_gitignore = getattr(args, "no_gitignore", False) is True
    rules_for_dir: dict[Path, list[IgnoreRule]] = {}
    if fallback and not no_gitignore:
        rules_for_dir[scan_scope] = list(initial_rules or [])

    directories: list[Path] = [scan_scope]
    files: list[_FileEntry] = []
    file_exclusions: list[dict[str, Any]] = []
    git_ignored_directories: dict[str, str] = {}
    git_invalid_paths = 0
    rollups: list[dict[str, Any]] = []
    scan_errors: list[dict[str, str]] = []
    inventory_complete = True
    truncation_reasons: list[str] = []
    discovered = 0
    user_patterns = [str(value) for value in (getattr(args, "ignore", None) or []) if str(value)]
    stop = False

    def add_rollup(path: Path, reason: str, private: bool = False) -> None:
        item: dict[str, Any] = {"reason": reason, "count": 1}
        if not private:
            item["path"] = _display_rel(path, root)
        rollups.append(item)

    def onerror(exc: OSError) -> None:
        nonlocal inventory_complete
        inventory_complete = False
        error_path = Path(exc.filename) if getattr(exc, "filename", None) else scan_scope
        scan_errors.append({
            "path": _display_rel(error_path, root) or ".",
            "error": type(exc).__name__,
            "message": str(exc)[:240],
        })

    for current, dirnames, filenames in os.walk(
        scan_scope,
        topdown=True,
        followlinks=False,
        onerror=onerror,
    ):
        deadline.check()
        current_path = Path(current)
        current_rules = rules_for_dir.get(current_path) if fallback and not no_gitignore else []
        if fallback and not no_gitignore and current_rules is None:
            dirnames[:] = []
            continue
        depth = len(current_path.relative_to(scan_scope).parts)
        dirnames.sort(key=lambda name: (name.casefold(), name))
        filenames.sort(key=lambda name: (name.casefold(), name))
        kept: list[str] = []
        ignored_dirs_for_parent: dict[str, str] = {}
        if git_context is not None and not no_gitignore and dirnames:
            # Ask Git about this directory's immediate children before os.walk
            # descends. This keeps ignored trees out of the discovery budget
            # while still allowing ignored parents that contain tracked files.
            candidates: list[Path] = []
            for dirname in dirnames:
                if dirname.casefold() in ignored_names:
                    continue
                candidate = current_path / dirname
                try:
                    candidate_info = os.lstat(candidate)
                except OSError:
                    continue
                if _is_reparse(candidate, candidate_info) or not stat.S_ISDIR(candidate_info.st_mode):
                    continue
                try:
                    _repo_rel(candidate, root)
                except RepositoryInventoryError:
                    continue
                candidates.append(candidate)
            if candidates:
                _unused_files, ignored_dirs_for_parent, invalid_count = _git_ignore_candidates(
                    git_context,
                    [],
                    candidates,
                    tracked_paths or set(),
                    scope,
                    deadline,
                )
                git_invalid_paths += invalid_count

        for dirname in dirnames:
            deadline.check()
            child = current_path / dirname
            discovered += 1
            if discovered > MAX_DISCOVERED_ENTRIES:
                inventory_complete = False
                truncation_reasons.append("max_discovered_entries")
                add_rollup(current_path, "budget_truncated")
                stop = True
                break
            try:
                info = os.lstat(child)
            except OSError as exc:
                inventory_complete = False
                scan_errors.append({
                    "path": _display_rel(child, root),
                    "error": type(exc).__name__,
                    "message": str(exc)[:240],
                })
                continue
            if _is_reparse(child, info):
                add_rollup(child, "reparse_point")
                continue
            if not stat.S_ISDIR(info.st_mode):
                add_rollup(child, "not_a_directory")
                continue

            child_key = _canonical(child).as_posix().casefold()
            if child_key in owned_dir_keys:
                add_rollup(child, "active_handoff")
                continue
            folded = dirname.casefold()
            if folded in ignored_names:
                add_rollup(child, "builtin_ignored_directory")
                continue
            if _sensitive_directory(child, scan_scope, engine_module):
                add_rollup(child, "sensitive_directory", private=True)
                continue
            if _is_interrupted_directory(dirname, engine_module):
                add_rollup(child, "interrupted_stage_or_backup")
                continue
            ownership = _directory_ownership_reason(child, engine_module)
            if ownership:
                add_rollup(child, ownership)
                continue
            if _is_nested_repository(child, root):
                add_rollup(child, "nested_repository_boundary")
                continue
            try:
                child_rel = _repo_rel(child, root)
            except RepositoryInventoryError:
                inventory_complete = False
                add_rollup(child, "invalid_utf8_path")
                continue

            child_rel_to_scan = child.relative_to(scan_scope).as_posix()
            if _user_ignore(child_rel_to_scan, dirname, user_patterns):
                add_rollup(child, "user_ignore_directory")
                continue

            child_depth = depth + 1
            if child_depth > MAX_DEPTH:
                inventory_complete = False
                if "max_depth" not in truncation_reasons:
                    truncation_reasons.append("max_depth")
                add_rollup(child, "max_depth")
                continue
            if getattr(args, "no_recursive", False) and current_path == scan_scope:
                add_rollup(child, "recursive_scan_disabled")
                continue

            if git_context is not None and not no_gitignore:
                provenance = ignored_dirs_for_parent.get(child_rel)
                if provenance:
                    tracked_prefix = child_rel.rstrip("/") + "/"
                    has_tracked_descendant = any(
                        value.casefold().startswith(tracked_prefix.casefold())
                        for value in (tracked_paths or set())
                    )
                    if not has_tracked_descendant:
                        add_rollup(child, "git_ignore_directory")
                        continue
                    git_ignored_directories[child_rel] = provenance

            child_rules = list(current_rules or [])
            if fallback and not no_gitignore:
                ignored, _provenance = _is_ignored(
                    child_rel, True, child_rules, fallback_case_sensitive
                )
                if ignored:
                    add_rollup(child, "gitignore_directory")
                    continue
                try:
                    child_rules.extend(
                        _read_ignore_file(
                            child / ".gitignore",
                            child_rel,
                            deadline,
                        )
                    )
                except _IgnoreParseError:
                    inventory_complete = False
                    if "nested_ignore_parse_error" not in truncation_reasons:
                        truncation_reasons.append("nested_ignore_parse_error")
                    add_rollup(child, "ignore_parse_error")
                    continue
                rules_for_dir[child] = child_rules

            directories.append(child)
            kept.append(dirname)

        dirnames[:] = kept
        if stop:
            dirnames[:] = []
            break

        for filename in filenames:
            deadline.check()
            path = current_path / filename
            discovered += 1
            if discovered > MAX_DISCOVERED_ENTRIES:
                inventory_complete = False
                truncation_reasons.append("max_discovered_entries")
                add_rollup(current_path, "budget_truncated")
                stop = True
                break
            try:
                info = os.lstat(path)
            except OSError as exc:
                inventory_complete = False
                scan_errors.append({
                    "path": _display_rel(path, root),
                    "error": type(exc).__name__,
                    "message": str(exc)[:240],
                })
                continue
            if _is_reparse(path, info):
                add_rollup(path, "reparse_point")
                continue
            if not stat.S_ISREG(info.st_mode):
                add_rollup(path, "binary_or_unsupported")
                continue
            file_key = _canonical(path).as_posix().casefold()
            if file_key in owned_pointer_keys or _is_v2_pointer_file(path):
                add_rollup(path, "active_handoff")
                continue
            try:
                relative = _repo_rel(path, root)
            except RepositoryInventoryError:
                inventory_complete = False
                add_rollup(path, "invalid_utf8_path")
                continue
            scan_rel = _repo_rel(scan_scope, root)
            relative_to_scan = (
                relative[len(scan_rel.rstrip("/") + "/"):]
                if scan_rel and relative.startswith(scan_rel.rstrip("/") + "/")
                else relative
            )
            if fallback and not no_gitignore:
                ignored, provenance = _is_ignored(
                    relative, False, current_rules or [], fallback_case_sensitive
                )
                if ignored:
                    file_exclusions.append({
                        "path": relative,
                        "reason": "git_ignored",
                        "rule": provenance or "",
                    })
                    continue
            if _user_ignore(relative_to_scan, path.name, user_patterns):
                file_exclusions.append({
                    "path": relative,
                    "reason": "user_ignore_pattern",
                })
                continue
            files.append(
                _FileEntry(
                    path=path,
                    canonical_path=relative,
                    parent=current_path,
                    size=int(info.st_size),
                )
            )
        if stop:
            break

    directories.sort(
        key=lambda path: (
            len(path.relative_to(scan_scope).parts),
            _display_rel(path, root).casefold(),
            _display_rel(path, root),
        )
    )
    files.sort(key=lambda item: (item.canonical_path.casefold(), item.canonical_path))
    return {
        "directories": directories,
        "files": files,
        "file_exclusions": file_exclusions,
        "git_ignored_directories": git_ignored_directories,
        "git_invalid_paths": git_invalid_paths,
        "rollups": rollups,
        "scan_errors": scan_errors,
        "inventory_complete": inventory_complete,
        "truncation_reasons": list(dict.fromkeys(truncation_reasons)),
        "discovered_entries": discovered,
    }


def _measure_case_sensitive_fallback(
    scope: Any,
    git_dir: Optional[Path],
    deadline: _Deadline,
) -> tuple[list[IgnoreRule], bool]:
    try:
        rules, case = _load_initial_fallback_rules(scope, deadline, git_dir)
    except _IgnoreParseError as exc:
        raise RepositoryInventoryError(f"Ignore-file parse failed closed: {exc}", 2) from exc
    return rules, case


def _handoff_visibility_git(
    context: _GitContext,
    scope: Any,
    deadline: _Deadline,
    *,
    pointer_rel: Optional[str] = None,
) -> None:
    rules = _git_handoff_visibility(context, scope, deadline, pointer_rel=pointer_rel)
    if rules:
        raise RepositoryInventoryError(
            "The handoff path is ignored by Git: " + "; ".join(rules[:5]),
            2,
        )


def _encoding_for_sample(sample: bytes, path: Path, requested: str) -> tuple[str, bytes]:
    value = str(requested or "auto")
    if value.casefold() == "auto":
        if sample.startswith(b"\xff\xfe\x00\x00"):
            return "utf-32-le", b"\xff\xfe\x00\x00"
        if sample.startswith(b"\x00\x00\xfe\xff"):
            return "utf-32-be", b"\x00\x00\xfe\xff"
        if sample.startswith(b"\xef\xbb\xbf"):
            return "utf-8", b"\xef\xbb\xbf"
        if sample.startswith(b"\xff\xfe"):
            return "utf-16-le", b"\xff\xfe"
        if sample.startswith(b"\xfe\xff"):
            return "utf-16-be", b"\xfe\xff"
        if path.suffix.casefold() in {".py", ".pyi"}:
            try:
                codec, _ = tokenize.detect_encoding(io.BytesIO(sample).readline)
                return ("utf-8" if codec.casefold().replace("_", "-") == "utf-8-sig" else codec), b""
            except (SyntaxError, UnicodeDecodeError):
                return "utf-8", b""
        return "utf-8", b""
    normalized = value.casefold().replace("_", "-")
    if normalized in {"utf-8-sig", "utf8-sig"}:
        return "utf-8", (b"\xef\xbb\xbf" if sample.startswith(b"\xef\xbb\xbf") else b"")
    if normalized == "utf-16":
        if sample.startswith(b"\xff\xfe"):
            return "utf-16-le", b"\xff\xfe"
        if sample.startswith(b"\xfe\xff"):
            return "utf-16-be", b"\xfe\xff"
    if normalized == "utf-32":
        if sample.startswith(b"\xff\xfe\x00\x00"):
            return "utf-32-le", b"\xff\xfe\x00\x00"
        if sample.startswith(b"\x00\x00\xfe\xff"):
            return "utf-32-be", b"\x00\x00\xfe\xff"
    return value, b""


class _TextCounter:
    """Exact streaming physical line and EOL counter matching engine.physical_lines."""

    def __init__(self) -> None:
        self.terminators = 0
        self.crlf = 0
        self.lf = 0
        self.lone_cr = 0
        self.pending_cr = False
        self.trailing_data = False
        self.text_present = False

    def feed(self, text: str) -> None:
        if text:
            self.text_present = True
        for char in text:
            if self.pending_cr:
                if char == "\n":
                    self.terminators += 1
                    self.crlf += 1
                    self.pending_cr = False
                    self.trailing_data = False
                    continue
                self.terminators += 1
                self.lone_cr += 1
                self.pending_cr = False
                self.trailing_data = False
            if char == "\r":
                self.pending_cr = True
            elif char == "\n":
                self.terminators += 1
                self.lf += 1
                self.trailing_data = False
            else:
                self.trailing_data = True

    def line_count(self) -> int:
        if self.pending_cr:
            self.terminators += 1
            self.lone_cr += 1
            self.pending_cr = False
            self.trailing_data = False
        return self.terminators + (1 if self.trailing_data else 0)

    def detected_eol(self) -> str:
        if self.crlf == 0 and self.lf == 0 and self.lone_cr == 0:
            return "none"
        if self.crlf and not self.lf and not self.lone_cr:
            return "crlf"
        if self.lf and not self.crlf and not self.lone_cr:
            return "lf"
        return "mixed"


class _RoughTokenCounter:
    """Streaming implementation of engine.rough_tokens without retaining file text."""

    def __init__(self) -> None:
        self.total = 0
        self.kind = ""
        self.length = 0

    @staticmethod
    def _word(char: str) -> bool:
        return char == "_" or char.isalnum()

    def _flush(self) -> None:
        if self.kind in {"ascii_word", "digits"}:
            self.total += max(1, (self.length + 3) // 4)
        elif self.kind == "unicode_word":
            self.total += max(1, self.length)
        self.kind = ""
        self.length = 0

    def feed(self, text: str) -> None:
        for char in text:
            while True:
                if self.kind == "ascii_word":
                    if char.isascii() and self._word(char):
                        self.length += 1
                        break
                    self._flush()
                    continue
                if self.kind == "digits":
                    if "0" <= char <= "9":
                        self.length += 1
                        break
                    self._flush()
                    continue
                if self.kind == "unicode_word":
                    if self._word(char):
                        self.length += 1
                        break
                    self._flush()
                    continue
                if char.isspace():
                    break
                if char.isascii() and (char.isalpha() or char == "_"):
                    self.kind, self.length = "ascii_word", 1
                    break
                if "0" <= char <= "9":
                    self.kind, self.length = "digits", 1
                    break
                if self._word(char):
                    self.kind, self.length = "unicode_word", 1
                    break
                self.total += 1
                break

    def finish(self, has_text: bool) -> int:
        self._flush()
        return max(1, self.total) if has_text else 0


def _measure_file(
    item: _FileEntry,
    args: Any,
    engine_module: Any,
    deadline: _Deadline,
) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    path = item.path
    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        before = os.lstat(path)
        if _is_reparse(path, before) or not stat.S_ISREG(before.st_mode):
            return None, "reparse_point"
        if before.st_size != item.size:
            return None, "source_changed_during_inventory"
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or opened.st_size != item.size:
                return None, "source_changed_during_inventory"
            sample = stream.read(8192)
            if engine_module._is_binary(sample, getattr(args, "encoding", "auto")):
                return None, "binary_or_unsupported"
            codec, bom = _encoding_for_sample(
                sample, path, getattr(args, "encoding", "auto")
            )
            try:
                decoder = codecs.getincrementaldecoder(codec)(errors="strict")
            except LookupError:
                return None, "binary_or_unsupported"
            stream.seek(0)
            if bom:
                stream.read(len(bom))
            lines = _TextCounter()
            tokens = _RoughTokenCounter()
            byte_size = len(bom)
            while True:
                deadline.check()
                chunk = stream.read(FILE_CHUNK_BYTES)
                if not chunk:
                    break
                byte_size += len(chunk)
                decoded = decoder.decode(chunk, final=False)
                lines.feed(decoded)
                tokens.feed(decoded)
            tail = decoder.decode(b"", final=True)
            lines.feed(tail)
            tokens.feed(tail)
            if byte_size != item.size:
                return None, "source_changed_during_inventory"
            line_count = lines.line_count()
            detected_eol = lines.detected_eol()
            token_estimate = tokens.finish(lines.text_present)
            return {
                "byte_size": byte_size,
                "line_count": line_count,
                "detected_eol": detected_eol,
                "rough_token_estimate": token_estimate,
                "encoding": codec,
                "bom": bom,
            }, None
    except (OSError, UnicodeError, LookupError, ValueError):
        return None, "binary_or_unsupported"


def _secret_findings(
    item: _FileEntry,
    encoding: str,
    bom: bytes,
    patterns: list[Any],
    deadline: _Deadline,
    run_remaining: int,
) -> list[dict[str, Any]]:
    if not patterns or run_remaining <= 0:
        return []
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    findings: list[dict[str, Any]] = []
    seen: set[tuple[int, int]] = set()
    carry = ""
    chars_before_carry = 0
    line_breaks_before_carry = 0
    try:
        descriptor = os.open(item.path, flags)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                return []
            if bom:
                stream.read(len(bom))
            decoder = codecs.getincrementaldecoder(encoding)(errors="strict")

            def inspect(decoded: str) -> None:
                nonlocal carry, chars_before_carry, line_breaks_before_carry
                combined = carry + decoded
                old_length = len(carry)
                for index, pattern in enumerate(patterns, 1):
                    for match in pattern.finditer(combined):
                        if match.end() <= old_length:
                            continue
                        identity = (index, chars_before_carry + match.start())
                        if identity in seen:
                            continue
                        seen.add(identity)
                        line = (
                            line_breaks_before_carry
                            + len(_LINE_BREAK_RE.findall(combined[:match.start()]))
                            + 1
                        )
                        findings.append({
                            "canonical_path": item.canonical_path,
                            "line": int(line),
                            "pattern_name": f"secret_pattern_{index}",
                        })
                        if len(findings) >= MAX_SECRET_PER_FILE or len(findings) >= run_remaining:
                            return
                cut = max(0, len(combined) - SECRET_OVERLAP_CHARS)
                # Never split a CRLF pair between the accumulated prefix and carry.
                if cut and combined[cut - 1:cut + 1] == "\r\n":
                    cut -= 1
                line_breaks_before_carry += len(_LINE_BREAK_RE.findall(combined[:cut]))
                chars_before_carry += cut
                carry = combined[cut:]

            while True:
                deadline.check()
                chunk = stream.read(FILE_CHUNK_BYTES)
                if not chunk:
                    break
                inspect(decoder.decode(chunk, final=False))
                if len(findings) >= MAX_SECRET_PER_FILE or len(findings) >= run_remaining:
                    break
            if len(findings) < MAX_SECRET_PER_FILE and len(findings) < run_remaining:
                inspect(decoder.decode(b"", final=True))
    except (OSError, UnicodeError, LookupError):
        return findings
    return findings


def _estimate_parts(
    line_count: int,
    byte_size: int,
    tokens: int,
    args: Any,
) -> tuple[bool, int, int, bool]:
    threshold_lines = max(0, int(getattr(args, "threshold_lines", 300)))
    threshold_bytes = max(0, int(getattr(args, "threshold_bytes", 32 * 1024)))
    max_lines = max(1, int(getattr(args, "max_lines", 600)))
    max_bytes = max(1, int(getattr(args, "max_bytes", 64 * 1024)))
    max_tokens = max(1, int(getattr(args, "max_tokens", 9000)))
    triggered = (
        line_count >= threshold_lines
        or byte_size >= threshold_bytes
        or tokens > max_tokens
    )
    if not triggered:
        return False, 0, 0, False

    target_parts = getattr(args, "target_parts", None)
    if target_parts is None:
        line_budget = max_lines + max_lines * 10 // 100
        minimum = max(
            1,
            math.ceil(line_count / max(1, line_budget)),
            math.ceil(byte_size / max_bytes),
            math.ceil(tokens / max_tokens),
        )
        if minimum < 2:
            return False, 0, 0, False
        parts = minimum
        infeasible = False
    else:
        requested = max(2, int(target_parts))
        if line_count < 2:
            return False, 0, 0, False
        minimum = max(
            1,
            math.ceil(line_count / max_lines),
            math.ceil(byte_size / max_bytes),
            math.ceil(tokens / max_tokens),
        )
        parts = requested
        infeasible = requested < minimum
    output_bytes = byte_size + parts * 1024
    return True, int(parts), int(output_bytes), bool(infeasible)


def _build_fallback_plan(
    scope: Any,
    args: Any,
    engine_module: Any,
    deadline: _Deadline,
    git_dir: Optional[Path],
    ignore_mode: str,
    *,
    pointer_rel: Optional[str] = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    rules, case = _load_initial_fallback_rules(scope, deadline, git_dir)
    _check_fallback_handoff_visibility(scope, deadline, git_dir, pointer_rel=pointer_rel)
    result = _walk_inventory(
        scope,
        args,
        engine_module,
        deadline,
        fallback=True,
        initial_rules=rules,
        fallback_case_sensitive=case,
    )
    return result, {}


def build_repository_plan(
    scope: Any,
    args: Any,
    *,
    engine_module: Any = None,
    deadline_seconds: float = SCAN_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Return a JSON-serializable, read-only RepositoryPlan."""
    if engine_module is None:
        from . import engine as engine_module

    deadline = _Deadline(deadline_seconds)
    no_gitignore = getattr(args, "no_gitignore", False) is True
    include_untracked = getattr(args, "include_untracked", False) is True
    if no_gitignore and not include_untracked:
        raise RepositoryInventoryError(
            "--no-gitignore requires --include-untracked; files excluded by .gitignore "
            "are untracked in Git and require explicit --include-untracked opt-in.",
            2,
        )
    user_patterns = [
        str(value) for value in (getattr(args, "ignore", None) or []) if str(value)
    ]
    if any(pattern.lstrip().startswith("!") for pattern in user_patterns):
        raise RepositoryInventoryError(
            "--ignore supports exclusion globs and folder names only; "
            ".gitignore-style ! negation is not supported.",
            2,
        )
    try:
        root_input = Path(scope.repository_root)
        scan_input = Path(scope.scan_scope)
        handoff_input = Path(scope.handoff_root)
        # Check the original spelling before resolve(), otherwise a symlinked
        # scope can disappear from the safety check after canonicalization.
        _assert_no_reparse_points(root_input, require_exists=True)
        _assert_no_reparse_points(scan_input, require_exists=True)
        _assert_no_reparse_points(handoff_input)
        root = root_input.resolve(strict=True)
        scan_scope = scan_input.resolve(strict=True)
        handoff_root = _canonical(handoff_input)
        scan_scope.relative_to(root)
        handoff_root.relative_to(root)
        if scan_scope == handoff_root or scan_scope.is_relative_to(handoff_root):
            raise ValueError("scan_scope must not select the active handoff or one of its descendants")
        if handoff_root == root:
            raise ValueError("handoff_root must not equal repository_root")
    except (OSError, ValueError, RuntimeError, _GitOperationalError) as exc:
        raise RepositoryInventoryError(f"Unsafe Repository Mode scope: {exc}", 2) from exc

    ignore_mode = (
        "fallback_gitignore_bypassed"
        if no_gitignore
        else (
            "manual_non_git"
            if not getattr(scope, "is_git_repo", False)
            else "fallback_subset_global_unknown"
        )
    )
    git_context: Optional[_GitContext] = None
    validated_git_dir: Optional[Path] = None
    tracked_paths: set[str] = set()
    missing_from_worktree: list[str] = []
    ignored_files: dict[str, str] = {}
    ignored_directories: dict[str, str] = {}
    invalid_git_paths = 0

    emit_root_pointer = not (getattr(args, "no_root_pointer", False) is True)
    pointer_rel = (
        getattr(args, "_allocated_pointer_rel", None)
        or (ROOT_POINTER_FILENAME if emit_root_pointer else None)
    )
    managed_doc_paths: set[str] = set()
    raw_managed_docs = getattr(args, "_managed_doc_banner_paths", None)
    if raw_managed_docs is not None:
        managed_doc_paths = {str(p) for p in raw_managed_docs if p in {"README.md", "AGENTS.md"}}
    else:
        from . import repo_doc_banner
        banner_mode = repo_doc_banner.normalize_doc_banner_mode(getattr(args, "inject_doc_banner", "off"))
        managed_doc_paths.update(repo_doc_banner.target_filenames_for_mode(banner_mode))
        try:
            scope_handoff_rel = scope.handoff_root.relative_to(scope.repository_root).as_posix()
            existing_entry = repo_ledger.load_ledger_entry(
                scope.repository_root,
                scope_handoff_rel,
                ledger_dir=getattr(args, "_ledger_dir", None),
            )
            if existing_entry and isinstance(existing_entry.get("doc_injections"), Mapping):
                managed_doc_paths.update(
                    k for k in existing_entry["doc_injections"] if k in {"README.md", "AGENTS.md"}
                )
        except Exception:
            pass

    if getattr(scope, "is_git_repo", False):
        # Scope detection established that this is a Git repository. Revalidate
        # the marker/metadata path before deciding whether Git itself is usable;
        # a changed .git symlink or malformed pointer is unsafe, not a fallback.
        try:
            validated_git_dir = _validated_git_dir(scope)
        except _GitOperationalError as exc:
            raise RepositoryInventoryError(
                f"Unsafe validated Git metadata path: {exc}",
                2,
            ) from exc
        try:
            git_context = _prepare_git_context(scope, deadline, validated_git_dir)
            if git_context is not None:
                _handoff_visibility_git(git_context, scope, deadline, pointer_rel=pointer_rel)
                tracked_paths, invalid_git_paths = _git_tracked_paths(
                    git_context, scope, deadline
                )
                ignore_mode = "git_cli_gitignore_bypassed" if no_gitignore else "git_cli"
        except _DubiousOwnershipError as exc:
            raise RepositoryInventoryError(str(exc), 2) from exc
        except RepositoryInventoryError:
            raise
        except _GitOperationalError:
            # Discard every partial Git result; never mix with the fallback parser.
            git_context = None
            tracked_paths = set()
            invalid_git_paths = 0
            ignore_mode = (
                "fallback_gitignore_bypassed"
                if no_gitignore else "fallback_subset_global_unknown"
            )

    if git_context is not None:
        try:
            walk = _walk_inventory(
                scope,
                args,
                engine_module,
                deadline,
                fallback=False,
                git_context=git_context,
                tracked_paths=tracked_paths,
            )
            if no_gitignore:
                ignored_files, ignored_files_directories, bad_count = {}, {}, 0
            else:
                ignored_files, ignored_files_directories, bad_count = _git_ignore_candidates(
                    git_context,
                    walk["files"],
                    [],
                    tracked_paths,
                    scope,
                    deadline,
                )
            ignored_directories = dict(walk["git_ignored_directories"])
            ignored_directories.update(ignored_files_directories)
            invalid_git_paths += bad_count + int(walk["git_invalid_paths"])
        except _DubiousOwnershipError as exc:
            raise RepositoryInventoryError(str(exc), 2) from exc
        except RepositoryInventoryError:
            raise
        except _GitOperationalError:
            # Git results are all-or-nothing. Restart with local ignore rules only.
            git_context = None
            tracked_paths = set()
            missing_from_worktree = []
            ignored_files = {}
            ignored_directories = {}
            invalid_git_paths = 0
            ignore_mode = (
                "fallback_gitignore_bypassed"
                if no_gitignore else "fallback_subset_global_unknown"
            )
    else:
        walk = None

    if git_context is None:
        try:
            walk, _unused = _build_fallback_plan(
                scope, args, engine_module, deadline, validated_git_dir, ignore_mode,
                pointer_rel=pointer_rel,
            )
        except _IgnoreParseError as exc:
            raise RepositoryInventoryError(f"Root ignore configuration fail-closed: {exc}", 2) from exc
    else:
        for tracked in sorted(tracked_paths, key=lambda value: (value.casefold(), value)):
            deadline.check()
            candidate = root.joinpath(*tracked.split("/"))
            try:
                if not candidate.exists():
                    missing_from_worktree.append(tracked)
            except OSError:
                missing_from_worktree.append(tracked)

        for directory_rel, provenance in sorted(ignored_directories.items()):
            tracked_prefix = directory_rel.rstrip("/") + "/"
            has_tracked_descendant = any(
                path.casefold().startswith(tracked_prefix.casefold())
                for path in tracked_paths
            )
            if not has_tracked_descendant:
                # _walk_inventory() already emitted the single git_ignore_directory
                # rollup when it pruned this untracked ignored directory.
                continue
            walk["rollups"].append({
                "path": directory_rel,
                "reason": "ignored_directory_with_tracked_descendants",
                "rule": provenance,
                "count": 1,
            })

    invalid_paths = int(invalid_git_paths)
    if invalid_paths:
        walk["inventory_complete"] = False
        walk["rollups"].append({
            "reason": "invalid_utf8_git_path",
            "count": invalid_paths,
        })

    extensions = getattr(args, "extensions", None)
    if isinstance(extensions, str):
        allowed_extensions = {
            ("." + item.strip().lstrip(".")).casefold()
            for item in extensions.split(",") if item.strip()
        }
    elif extensions:
        allowed_extensions = {str(item).casefold() for item in extensions}
    else:
        allowed_extensions = {
            str(item).casefold()
            for item in getattr(engine_module, "SUPPORTED_EXTENSIONS", set())
        }
    all_extensions = getattr(args, "all_extensions", False) is True
    include_sensitive = getattr(args, "include_sensitive", False) is True
    sensitive_check = getattr(engine_module, "_looks_sensitive", None)
    sensitive_counts: dict[str, int] = {}
    untracked_files: list[str] = []
    exclusions: list[dict[str, Any]] = list(walk.get("file_exclusions", []))
    if invalid_paths:
        exclusions.append({"reason": "invalid_utf8_git_path", "count": invalid_paths})
    eligible: list[tuple[_FileEntry, str]] = []
    ignored_dir_prefixes = tuple(sorted(
        ignored_directories,
        key=lambda value: (value.count("/"), value.casefold(), value),
    ))

    for item in walk["files"]:
        deadline.check()
        if item.canonical_path in managed_doc_paths:
            exclusions.append({
                "path": item.canonical_path,
                "reason": "doc_banner_managed",
            })
            continue
        category = ""
        if sensitive_check and not include_sensitive:
            try:
                is_sensitive = bool(sensitive_check(item.path, scan_scope))
            except Exception:
                is_sensitive = True
            if is_sensitive:
                category = _sensitive_category(item.path, scan_scope, engine_module)
                sensitive_counts[category] = sensitive_counts.get(category, 0) + 1
                continue

        if not all_extensions and item.path.suffix.casefold() not in allowed_extensions:
            continue

        if git_context is not None:
            if item.canonical_path in tracked_paths:
                tracking_status = "tracked"
            else:
                if not no_gitignore and item.canonical_path in ignored_files:
                    exclusions.append({
                        "path": item.canonical_path,
                        "reason": "git_ignored",
                        "rule": ignored_files[item.canonical_path],
                    })
                    continue
                if not no_gitignore and any(
                    item.canonical_path == prefix.rstrip("/")
                    or item.canonical_path.startswith(prefix.rstrip("/") + "/")
                    for prefix in ignored_dir_prefixes
                ):
                    exclusions.append({
                        "path": item.canonical_path,
                        "reason": "git_ignored_directory",
                    })
                    continue
                untracked_files.append(item.canonical_path)
                if not getattr(args, "include_untracked", False):
                    exclusions.append({
                        "path": item.canonical_path,
                        "reason": "untracked_not_opted_in",
                    })
                    continue
                tracking_status = "untracked"
        elif ignore_mode in {"fallback_subset_global_unknown", "fallback_gitignore_bypassed"}:
            tracking_status = "tracked_unknown"
        else:
            tracking_status = "manual_non_git"

        eligible.append((item, tracking_status))

    eligible.sort(key=lambda pair: (pair[0].canonical_path.casefold(), pair[0].canonical_path))
    if len(eligible) > MAX_SELECTED_FILES:
        walk["inventory_complete"] = False
        walk["truncation_reasons"].append("max_selected_files")
        exclusions.append({
            "reason": "budget_truncated",
            "budget": "max_selected_files",
            "count": len(eligible) - MAX_SELECTED_FILES,
        })
    eligible = eligible[:MAX_SELECTED_FILES]

    selected_files: list[dict[str, Any]] = []
    monolith_candidates: list[dict[str, Any]] = []
    secret_warnings: list[dict[str, Any]] = []
    split_count = 0
    split_input_bytes = 0
    projected_output_bytes = 0
    total_parts = 0
    max_file_mb = float(getattr(args, "max_file_mb", 128) or 0)
    max_file_bytes = int(max_file_mb * 1024 * 1024) if max_file_mb > 0 else 0
    secret_patterns = list(getattr(engine_module, "SECRET_PATTERNS", []))

    for item, tracking_status in eligible:
        deadline.check()
        if max_file_bytes and item.size > max_file_bytes:
            monolith_candidates.append({
                "canonical_path": item.canonical_path,
                "byte_size": item.size,
                "reason": "over_hard_size_limit",
                "tracking_status": tracking_status,
            })
            exclusions.append({
                "path": item.canonical_path,
                "reason": "over_hard_size_limit",
            })
            continue

        measured, error_reason = _measure_file(item, args, engine_module, deadline)
        if measured is None:
            exclusions.append({
                "path": item.canonical_path,
                "reason": error_reason or "binary_or_unsupported",
            })
            if error_reason == "source_changed_during_inventory":
                walk["inventory_complete"] = False
                walk["scan_errors"].append({
                    "path": item.canonical_path,
                    "error": "SourceChanged",
                    "message": "File metadata changed during the read-only inventory pass.",
                })
            continue

        split, parts, output_bytes, infeasible = _estimate_parts(
            measured["line_count"],
            measured["byte_size"],
            measured["rough_token_estimate"],
            args,
        )
        # The aggregate input budget applies only to split targets. A
        # non-split file must remain selected even if a later split target is
        # truncated by this limit.
        exceeds_split_input_budget = (
            split
            and split_input_bytes + measured["byte_size"] > MAX_TOTAL_INPUT_BYTES
        )
        if exceeds_split_input_budget:
            walk["inventory_complete"] = False
            if "max_total_input_bytes" not in walk["truncation_reasons"]:
                walk["truncation_reasons"].append("max_total_input_bytes")
            exclusions.append({
                "path": item.canonical_path,
                "reason": "budget_truncated",
                "budget": "max_total_input_bytes",
            })
            continue

        if split:
            split_count += 1
            split_input_bytes += measured["byte_size"]
            total_parts += parts
            projected_output_bytes += output_bytes
            if len(secret_warnings) < MAX_SECRET_PER_RUN:
                secret_warnings.extend(_secret_findings(
                    item,
                    measured["encoding"],
                    measured["bom"],
                    secret_patterns,
                    deadline,
                    MAX_SECRET_PER_RUN - len(secret_warnings),
                ))
        elif no_gitignore and tracking_status != "tracked":
            if len(secret_warnings) < MAX_SECRET_PER_RUN:
                secret_warnings.extend(_secret_findings(
                    item,
                    measured["encoding"],
                    measured["bom"],
                    secret_patterns,
                    deadline,
                    MAX_SECRET_PER_RUN - len(secret_warnings),
                ))

        selected_files.append({
            "canonical_path": item.canonical_path,
            "byte_size": int(measured["byte_size"]),
            "line_count": int(measured["line_count"]),
            "detected_eol": measured["detected_eol"],
            "rough_token_estimate": int(measured["rough_token_estimate"]),
            "split": bool(split),
            "estimated_parts": int(parts),
            "estimated_output_bytes": int(output_bytes),
            "parts_infeasible": bool(infeasible),
            "tracking_status": tracking_status,
        })

    if total_parts > MAX_TOTAL_PARTS:
        raise RepositoryInventoryError(
            f"Repository plan exceeds max_total_parts ({MAX_TOTAL_PARTS}).",
            2,
        )
    if projected_output_bytes > MAX_TOTAL_OUTPUT_BYTES:
        raise RepositoryInventoryError(
            f"Repository plan exceeds max_total_output_bytes ({MAX_TOTAL_OUTPUT_BYTES}).",
            2,
        )

    confirmation_reasons: list[str] = []
    if split_count > 50:
        confirmation_reasons.append("split_files>50")
    if total_parts > 200:
        confirmation_reasons.append("projected_parts>200")
    if projected_output_bytes > 16 * 1024 * 1024:
        confirmation_reasons.append("projected_output_bytes>16MiB")

    rollups = list(walk["rollups"])
    if sensitive_counts:
        rollups.append({
            "reason": "sensitive_path",
            "categories": dict(sorted(sensitive_counts.items())),
            "count": sum(sensitive_counts.values()),
        })
    if walk["scan_errors"]:
        walk["inventory_complete"] = False

    plan = {
        "schema_version": 1,
        "mode": "repository_inventory_plan",
        "scan_scope_rel": _repo_rel(scan_scope, root),
        "handoff_rel": _repo_rel(handoff_root, root),
        "ignore_evaluation_mode": ignore_mode,
        "gitignore_bypassed": bool(no_gitignore),
        "active_ignore_patterns": list(user_patterns),
        "inventory_complete": bool(walk["inventory_complete"]),
        "truncation_reasons": sorted(set(walk["truncation_reasons"])),
        "discovered_entries": int(walk["discovered_entries"]),
        "selected_file_count": len(selected_files),
        "split_file_count": split_count,
        "projected_parts": total_parts,
        "projected_output_bytes": projected_output_bytes,
        "split_input_bytes": split_input_bytes,
        "selected_files": selected_files,
        "monolith_over_limit_candidates": monolith_candidates,
        "exclusions": exclusions,
        "exclusion_rollups": rollups,
        "scan_errors": walk["scan_errors"],
        "missing_from_worktree": sorted(
            set(missing_from_worktree),
            key=lambda value: (value.casefold(), value),
        ),
        "untracked_files": sorted(
            set(untracked_files),
            key=lambda value: (value.casefold(), value),
        ),
        "requires_untracked_opt_in": ignore_mode == "fallback_subset_global_unknown",
        "sensitive_skips": dict(sorted(sensitive_counts.items())),
        "secret_warnings": secret_warnings,
        "requires_confirmation": bool(confirmation_reasons),
        "confirmation_reasons": confirmation_reasons,
        "handoff_ignored": False,
        "manual_non_git_notice": (
            MANUAL_NON_GIT_NOTICE if ignore_mode == "manual_non_git" else ""
        ),
        "budgets": {
            "max_depth": MAX_DEPTH,
            "max_discovered_entries": MAX_DISCOVERED_ENTRIES,
            "max_selected_files": MAX_SELECTED_FILES,
            "max_total_input_bytes": MAX_TOTAL_INPUT_BYTES,
            "max_total_output_bytes": MAX_TOTAL_OUTPUT_BYTES,
            "max_total_parts": MAX_TOTAL_PARTS,
            "scan_timeout_seconds": float(deadline_seconds),
        },
    }
    deadline.check()
    return plan


__all__ = [
    "HANDOFF_MARKER_FILENAME",
    "HANDOFF_MANIFEST_FILENAME",
    "MAX_DEPTH",
    "MAX_DISCOVERED_ENTRIES",
    "MAX_SELECTED_FILES",
    "MAX_TOTAL_INPUT_BYTES",
    "MAX_TOTAL_OUTPUT_BYTES",
    "MAX_TOTAL_PARTS",
    "RepositoryInventoryError",
    "build_repository_plan",
    "_parse_ignore_lines",
    "_is_ignored",
    "_resolve_git_executable",
    "_git_environment",
    "_parse_check_ignore_records",
    "_parse_ls_files",
    "_TextCounter",
    "_RoughTokenCounter",
    "_estimate_parts",
]
