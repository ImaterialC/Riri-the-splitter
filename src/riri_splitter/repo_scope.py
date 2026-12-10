"""Pure, local repository scope and ``.git`` marker detection helpers.

This module deliberately does not invoke Git or inspect repository history,
remotes, configuration, or network resources.  It only validates filesystem
paths and the local marker used to identify a working tree.
"""
from __future__ import annotations

import hashlib
import ntpath
import os
import re
import stat
import sys
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Optional, Sequence, Union

PathLike = Union[str, os.PathLike[str]]

DEFAULT_HANDOFF_REL = "ai-code-slices"
ROOT_POINTER_FILENAME = "AI_CODE_SLICES.md"
UNSPLIT_SYMBOLS_FILENAME = "01_UNSPLIT_SYMBOLS.md"
V2_README_SENTINEL = "# AI Audit Map — Riri v2"
V2_POINTER_SENTINEL = "# Riri AI Audit Pointer"
V2_1_MAP_SENTINEL = "# AI Code Slices Map — Riri v2.1"
V2_1_POINTER_SENTINEL = "# AI Code Slices — Riri v2.1"
V2_2_MAP_SENTINEL = "# AI Code Slices Map"
V2_2_POINTER_SENTINEL = "# AI Code Slices"
MAX_GIT_FILE_BYTES = 4096
MAX_PARENT_WALK = 256
MAX_STABLE_SOURCE_ID_LENGTH = 120
MANUAL_NON_GIT_NOTICE = (
    "Manual project root selected. Git tracking and ignore visibility "
    "cannot be inferred because no validated Git working-tree marker was detected."
)

_WINDOWS_RESERVED_NAMES = frozenset({
    "con", "prn", "aux", "nul", "conin$", "conout$",
    *(f"com{number}" for number in range(1, 10)),
    *(f"lpt{number}" for number in range(1, 10)),
    "com¹", "com²", "com³", "lpt¹", "lpt²", "lpt³",
})

_STATUS_DETECTED = "detected"
_STATUS_NOT_FOUND = "not_found"
_STATUS_INVALID_MARKER = "invalid_marker"
_STATUS_BARE_REPOSITORY = "bare_repository"
_STATUS_INSIDE_GIT_METADATA = "inside_git_metadata"
_STATUS_INVALID_PATH = "invalid_path"
_STATUS_REPARSE_POINT = "reparse_point"
_STATUS_WALK_LIMIT = "walk_limit"


class ScopePathError(ValueError):
    """Raised when a repository scope or handoff path is unsafe."""


def _as_absolute_path(path: PathLike) -> Path:
    try:
        return Path(os.path.abspath(os.fspath(path)))
    except (TypeError, ValueError, OSError) as exc:
        raise ScopePathError("Path is not a valid filesystem path") from exc


def _is_reparse_stat(path: Path, info: os.stat_result) -> bool:
    if stat.S_ISLNK(info.st_mode):
        return not is_verified_macos_root_symlink(path, info)

    # pathlib.Path.is_junction() is available on newer Python versions.  The
    # stat attribute check also covers junctions on Python 3.10/3.11.
    is_junction = getattr(os.path, "isjunction", None)
    if is_junction is not None:
        try:
            if is_junction(path):
                return True
        except (OSError, ValueError):
            return True

    reparse_attribute = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    attributes = getattr(info, "st_file_attributes", 0)
    return bool(attributes & reparse_attribute)


def is_verified_macos_root_symlink(path: PathLike, info: Optional[os.stat_result] = None) -> bool:
    """Allow only Apple's verified OS-owned /var, /tmp, and /etc root aliases."""
    if sys.platform != "darwin":
        return False
    candidate = Path(path)
    expected = {
        Path("/var"): ("private/var", Path("/private/var")),
        Path("/tmp"): ("private/tmp", Path("/private/tmp")),
        Path("/etc"): ("private/etc", Path("/private/etc")),
    }.get(candidate)
    if expected is None:
        return False
    try:
        link_info = info if info is not None else os.lstat(candidate)
        target = os.stat(candidate)
        return (
            stat.S_ISLNK(link_info.st_mode)
            and getattr(link_info, "st_uid", None) == 0
            and os.readlink(candidate) == expected[0]
            and Path(os.path.realpath(os.fspath(candidate))) == expected[1]
            and stat.S_ISDIR(target.st_mode)
            and getattr(target, "st_uid", None) == 0
        )
    except (OSError, RuntimeError, ValueError):
        return False


def _assert_no_reparse_points_in_path(path: PathLike) -> None:
    """Reject symlinks, junctions, and other reparse points in existing parts.

    Walk the spelling supplied by the caller rather than a normalized path so
    a component such as ``link/../target`` cannot hide the link during the
    preflight.  A missing component is acceptable for a future handoff path,
    but a later ``..`` would make that spelling unresolvable and is rejected.
    """
    try:
        raw = os.fspath(path)
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = Path.cwd() / candidate
    except (TypeError, ValueError, OSError) as exc:
        raise ScopePathError("Path is not a valid filesystem path") from exc

    current = Path(candidate.anchor)
    parts = candidate.parts[1:] if candidate.anchor else candidate.parts
    for index, part in enumerate(parts):
        if part in ("", "."):
            continue
        if part == "..":
            if not current.parent == current:
                current = current.parent
            continue
        current = current / part
        try:
            info = os.lstat(current)
        except (FileNotFoundError, NotADirectoryError):
            if ".." in parts[index + 1 :]:
                raise ScopePathError("A parent traversal follows a missing path component")
            break
        except OSError as exc:
            raise ScopePathError("Unable to inspect a path component safely") from exc
        if _is_reparse_stat(current, info):
            raise ScopePathError("Symlink, junction, or reparse point is not allowed")


def _canonical_existing_directory(path: PathLike, *, label: str) -> Path:
    _assert_no_reparse_points_in_path(path)
    absolute = _as_absolute_path(path)
    try:
        if not absolute.is_dir():
            raise ScopePathError(f"{label} must be an existing directory")
        canonical = absolute.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ScopePathError(f"Unable to resolve {label}") from exc
    _assert_no_reparse_points_in_path(canonical)
    return canonical


def _has_control_characters(value: str) -> bool:
    return any(unicodedata.category(char) == "Cc" for char in value)


def _contains_git_component(path: Path) -> bool:
    for part in path.parts:
        if part.casefold().rstrip(" .") == ".git":
            return True
    return False


def _is_unc_path(value: str) -> bool:
    normalized = value.replace("/", "\\")
    folded = normalized.casefold()
    if folded.startswith("\\\\?\\unc\\"):
        return True
    # A local extended-length drive path (\\?\C:\...) is not UNC.
    if folded.startswith("\\\\?\\") and len(normalized) >= 7:
        if normalized[4].isalpha() and normalized[5] == ":" and normalized[6] == "\\":
            return False
    return normalized.startswith("\\\\")


def _lstat_optional(path: Path) -> Optional[os.stat_result]:
    try:
        return os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None


def _validate_gitdir_pointer(marker_file: Path, working_tree: Path) -> tuple[bool, str]:
    """Validate a bounded worktree/submodule ``gitdir:`` file."""
    try:
        marker_stat = os.lstat(marker_file)
    except OSError:
        return False, "The .git marker file could not be inspected."

    if _is_reparse_stat(marker_file, marker_stat):
        return False, "The .git marker file is a symlink or reparse point."
    if not stat.S_ISREG(marker_stat.st_mode):
        return False, "The .git marker is neither a real directory nor a regular file."

    flags = os.O_RDONLY
    flags |= getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    fd: Optional[int] = None
    try:
        fd = os.open(marker_file, flags)
        opened_stat = os.fstat(fd)
        if not stat.S_ISREG(opened_stat.st_mode):
            return False, "The .git marker file is not a regular file."
        if _is_reparse_stat(marker_file, opened_stat):
            return False, "The .git marker file is a reparse point."
        if opened_stat.st_size > MAX_GIT_FILE_BYTES:
            return False, "The .git marker file exceeds the 4096-byte limit."
        with os.fdopen(fd, "rb") as stream:
            fd = None
            payload = stream.read(MAX_GIT_FILE_BYTES + 1)
            if os.fstat(stream.fileno()).st_size > MAX_GIT_FILE_BYTES:
                return False, "The .git marker file exceeds the 4096-byte limit."
    except OSError:
        return False, "The .git marker file is unreadable."
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    if len(payload) > MAX_GIT_FILE_BYTES:
        return False, "The .git marker file exceeds the 4096-byte limit."
    try:
        text = payload.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return False, "The .git marker file is not valid UTF-8."

    if text.endswith("\r\n"):
        line = text[:-2]
    elif text.endswith("\n"):
        line = text[:-1]
    else:
        line = text
    if "\r" in line or "\n" in line or len(line.splitlines()) != 1 or _has_control_characters(line):
        return False, "The .git marker must contain exactly one control-free line."
    if not line.startswith("gitdir: "):
        return False, "The .git marker must use the exact 'gitdir: <path>' form."

    target_text = line[len("gitdir: ") :]
    if not target_text or target_text != target_text.strip():
        return False, "The .git marker has an empty or whitespace-padded target."
    if _is_unc_path(target_text):
        return False, "UNC and network gitdir targets are not allowed."
    if _has_control_characters(target_text):
        return False, "The gitdir target contains control characters."

    drive, _tail = ntpath.splitdrive(target_text)
    if drive and os.name != "nt":
        return False, "A Windows drive-qualified gitdir target is invalid on this platform."
    if drive and not ntpath.isabs(target_text):
        return False, "Drive-relative gitdir targets are not allowed."

    try:
        target_path = Path(target_text)
        if not target_path.is_absolute():
            target_path = working_tree / target_path
        _assert_no_reparse_points_in_path(target_path)
        target_absolute = _as_absolute_path(target_path)
        if not target_absolute.is_dir():
            return False, "The gitdir target is not an existing directory."
        # Resolve only after every existing component has been checked.
        target_absolute.resolve(strict=True)
    except (OSError, RuntimeError, ScopePathError):
        return False, "The gitdir target is missing or crosses a reparse point."

    return True, "Valid local gitdir pointer."


def _validate_git_marker(working_tree: Path) -> tuple[bool, str]:
    marker = working_tree / ".git"
    try:
        marker_stat = os.lstat(marker)
    except FileNotFoundError:
        return False, "No .git marker."
    except OSError:
        return False, "The .git marker could not be inspected."

    if _is_reparse_stat(marker, marker_stat):
        return False, "The .git marker is a symlink, junction, or reparse point."
    if stat.S_ISDIR(marker_stat.st_mode):
        return True, "Valid .git directory marker."
    if stat.S_ISREG(marker_stat.st_mode):
        return _validate_gitdir_pointer(marker, working_tree)
    return False, "The .git marker is neither a real directory nor a regular file."


def _looks_like_bare_repository(directory: Path) -> bool:
    try:
        head = os.lstat(directory / "HEAD")
        objects = os.lstat(directory / "objects")
        refs = os.lstat(directory / "refs")
    except (FileNotFoundError, NotADirectoryError, OSError):
        return False
    if _is_reparse_stat(directory / "HEAD", head):
        return False
    if _is_reparse_stat(directory / "objects", objects) or _is_reparse_stat(directory / "refs", refs):
        return False
    return stat.S_ISREG(head.st_mode) and stat.S_ISDIR(objects.st_mode) and stat.S_ISDIR(refs.st_mode)


@dataclass(frozen=True)
class RepositoryScope:
    """Validated three-path scope for a Git or explicitly manual project."""

    repository_root: Path
    scan_scope: Path
    handoff_root: Path
    is_git_repo: bool = True
    notice: str = ""

    def __post_init__(self) -> None:
        root = _canonical_existing_directory(self.repository_root, label="repository_root")
        _assert_no_reparse_points_in_path(self.scan_scope)
        _assert_no_reparse_points_in_path(self.handoff_root)
        scan_path = _as_absolute_path(self.scan_scope)
        handoff_path = _as_absolute_path(self.handoff_root)
        try:
            if not scan_path.is_dir():
                raise ScopePathError("scan_scope must be an existing directory")
            scan = scan_path.resolve(strict=True)
            handoff = handoff_path.resolve(strict=False)
            scan.relative_to(root)
            handoff.relative_to(root)
        except ValueError as exc:
            raise ScopePathError("scan_scope and handoff_root must be beneath repository_root") from exc
        except (OSError, RuntimeError) as exc:
            raise ScopePathError("Unable to resolve repository scope paths") from exc
        if handoff == root:
            raise ScopePathError("handoff_root must not be repository_root")
        if _contains_git_component(scan):
            raise ScopePathError("scan_scope must not be inside .git metadata")
        handoff_rel = handoff.relative_to(root).as_posix()
        # Re-validate the public dataclass constructor as well as factory paths.
        handoff = resolve_handoff_root(root, handoff_rel)
        object.__setattr__(self, "repository_root", root)
        object.__setattr__(self, "scan_scope", scan)
        object.__setattr__(self, "handoff_root", handoff)

    def promote_scan_scope_to_repository_root(self) -> "RepositoryScope":
        """Explicitly broaden scan scope; no detection path calls this implicitly."""
        return replace(self, scan_scope=self.repository_root)


@dataclass(frozen=True)
class RepoDetectionResult:
    """Outcome of local marker detection, retaining the user's selected scope."""

    scan_scope: Path
    repository_root: Optional[Path]
    status: str
    diagnostic: str
    handoff_root: Optional[Path] = None

    @property
    def is_git_repo(self) -> bool:
        return self.status == _STATUS_DETECTED and self.repository_root is not None

    @property
    def selected_path(self) -> Path:
        """Alias for scan_scope, kept for call sites that use selection terminology."""
        return self.scan_scope

    def to_scope(self, handoff_rel: str = DEFAULT_HANDOFF_REL) -> RepositoryScope:
        if not self.is_git_repo or self.repository_root is None:
            raise ScopePathError("A validated Git repository root is not available")
        handoff = resolve_handoff_root(self.repository_root, handoff_rel)
        return RepositoryScope(
            repository_root=self.repository_root,
            scan_scope=self.scan_scope,
            handoff_root=handoff,
            is_git_repo=True,
            notice=self.diagnostic,
        )


def detect_repository_root(selected_path: PathLike) -> RepoDetectionResult:
    """Find the nearest valid local ``.git`` marker without invoking Git.

    A selected nested directory remains the scan scope.  Invalid nearest
    markers fail closed rather than falling through to a parent repository.
    """
    try:
        _assert_no_reparse_points_in_path(selected_path)
        selected = _as_absolute_path(selected_path)
        if not selected.is_dir():
            return RepoDetectionResult(selected, None, _STATUS_INVALID_PATH, "The selected path is not an existing directory.")
    except ScopePathError as exc:
        selected = Path(os.path.abspath(os.fspath(selected_path))) if isinstance(selected_path, (str, os.PathLike)) else Path(".")
        status = _STATUS_REPARSE_POINT if "reparse point" in str(exc).casefold() else _STATUS_INVALID_PATH
        return RepoDetectionResult(selected, None, status, str(exc))
    except (OSError, TypeError, ValueError):
        return RepoDetectionResult(Path("."), None, _STATUS_INVALID_PATH, "The selected path is invalid or unreadable.")

    if _contains_git_component(selected):
        return RepoDetectionResult(
            selected,
            None,
            _STATUS_INSIDE_GIT_METADATA,
            "Selections inside .git metadata directories are not repository source scopes.",
        )

    current = selected
    for _depth in range(MAX_PARENT_WALK):
        marker_path = current / ".git"
        try:
            marker_stat = _lstat_optional(marker_path)
        except OSError:
            return RepoDetectionResult(selected, None, _STATUS_INVALID_MARKER, "The .git marker could not be inspected.")
        if marker_stat is not None:
            valid, message = _validate_git_marker(current)
            if valid:
                try:
                    root = current.resolve(strict=True)
                except (OSError, RuntimeError):
                    return RepoDetectionResult(selected, None, _STATUS_INVALID_MARKER, "The repository root could not be resolved safely.")
                return RepoDetectionResult(
                    scan_scope=selected,
                    repository_root=root,
                    status=_STATUS_DETECTED,
                    diagnostic=message,
                    handoff_root=root / DEFAULT_HANDOFF_REL,
                )
            return RepoDetectionResult(selected, None, _STATUS_INVALID_MARKER, message)

        if _looks_like_bare_repository(current):
            return RepoDetectionResult(
                selected,
                None,
                _STATUS_BARE_REPOSITORY,
                "A bare Git repository was found; it has no working-tree .git marker.",
            )

        parent = current.parent
        if parent == current:
            return RepoDetectionResult(selected, None, _STATUS_NOT_FOUND, "No valid .git working-tree marker was found.")
        current = parent

    return RepoDetectionResult(
        selected,
        None,
        _STATUS_WALK_LIMIT,
        f"Repository detection stopped after {MAX_PARENT_WALK} parent directories.",
    )


def _validate_repo_relative_parts(value: PathLike, *, label: str) -> tuple[str, ...]:
    try:
        raw = os.fspath(value)
    except TypeError as exc:
        raise ScopePathError(f"{label} must be a path string") from exc
    if not isinstance(raw, str) or not raw or not raw.strip():
        raise ScopePathError(f"{label} must not be empty")
    if _has_control_characters(raw):
        raise ScopePathError(f"{label} must not contain NUL or control characters")
    if _is_unc_path(raw) or raw.startswith(("/", "\\")):
        raise ScopePathError(f"{label} must be repository-relative, not UNC or absolute")
    drive, _tail = ntpath.splitdrive(raw)
    if drive or re.match(r"^[A-Za-z]:", raw):
        raise ScopePathError(f"{label} must not contain a drive prefix")

    normalized = raw.replace("\\", "/")
    parts = tuple(normalized.split("/"))
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ScopePathError(f"{label} must not contain empty, dot, or traversal components")

    for part in parts:
        if part.endswith((" ", ".")):
            raise ScopePathError(f"{label} components must not end in a space or dot")
        if any(char in part for char in '<>:"|?*'):
            raise ScopePathError(f"{label} contains a Windows-invalid path character")
        windows_name = part.split(".", 1)[0].rstrip(" .").casefold()
        if windows_name in _WINDOWS_RESERVED_NAMES:
            raise ScopePathError(f"{label} contains a reserved Windows device name")
        if part.casefold().rstrip(" .") == ".git":
            raise ScopePathError(f"{label} must not target .git metadata")
    return parts


def find_case_insensitive_collision(repository_root: PathLike, relative_path: PathLike) -> Optional[Path]:
    """Return the first existing differently-cased path component, if any."""
    root = _canonical_existing_directory(repository_root, label="repository_root")
    parts = _validate_repo_relative_parts(relative_path, label="relative_path")
    parent = root
    for part in parts:
        if not parent.is_dir():
            return None
        try:
            entries = tuple(parent.iterdir())
        except OSError as exc:
            raise ScopePathError("Unable to inspect directory entries for case collisions") from exc
        matching = next((entry for entry in entries if entry.name.casefold() == part.casefold()), None)
        if matching is None:
            return None
        _assert_no_reparse_points_in_path(matching)
        if matching.name != part:
            return matching
        parent = matching
    return None


def has_case_insensitive_collision(repository_root: PathLike, relative_path: PathLike) -> bool:
    """Boolean convenience wrapper for :func:`find_case_insensitive_collision`."""
    return find_case_insensitive_collision(repository_root, relative_path) is not None


def validate_handoff_parent_and_syntax(
    repository_root: PathLike,
    handoff_rel: PathLike = DEFAULT_HANDOFF_REL,
) -> tuple[Path, str, Path]:
    """Validate repo root, handoff_rel syntax, and ancestor parents without failing on leaf collision."""
    root = _canonical_existing_directory(repository_root, label="repository_root")
    parts = _validate_repo_relative_parts(handoff_rel, label="handoff_rel")
    parent_parts = parts[:-1]
    if parent_parts:
        parent_rel = "/".join(parent_parts)
        parent_candidate = root.joinpath(*parent_parts)
        _assert_no_reparse_points_in_path(parent_candidate)
        collision = find_case_insensitive_collision(root, parent_rel)
        if collision is not None:
            raise ScopePathError("handoff parent collides with an existing path under case-insensitive comparison")
        current = root
        for part in parent_parts:
            current = current / part
            info = _lstat_optional(current)
            if info is None:
                break
            if not stat.S_ISDIR(info.st_mode):
                raise ScopePathError("An existing handoff path component is not a directory")
    norm_rel = "/".join(parts)
    return root, norm_rel, root.joinpath(*parts)


def resolve_handoff_root(repository_root: PathLike, handoff_rel: PathLike = DEFAULT_HANDOFF_REL) -> Path:
    """Resolve a safe in-repository handoff directory without following links."""
    root = _canonical_existing_directory(repository_root, label="repository_root")
    parts = _validate_repo_relative_parts(handoff_rel, label="handoff_rel")
    candidate = root.joinpath(*parts)
    _assert_no_reparse_points_in_path(candidate)
    collision = find_case_insensitive_collision(root, "/".join(parts))
    if collision is not None:
        raise ScopePathError("handoff_rel collides with an existing path under case-insensitive comparison")

    try:
        canonical_candidate = candidate.resolve(strict=False)
        canonical_candidate.relative_to(root)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ScopePathError("handoff_root must resolve canonically beneath repository_root") from exc
    if canonical_candidate == root:
        raise ScopePathError("handoff_root must not resolve to repository_root itself")

    # Any existing intermediate component must be a directory, and an existing
    # destination must itself be a directory.
    current = root
    for index, part in enumerate(parts):
        current = current / part
        info = _lstat_optional(current)
        if info is None:
            break
        if index < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
            raise ScopePathError("An existing handoff path component is not a directory")
        if index == len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
            raise ScopePathError("An existing handoff_root is not a directory")
    _assert_no_reparse_points_in_path(canonical_candidate)
    return canonical_candidate


def is_nested_repo_boundary(candidate_dir: PathLike, repository_root: PathLike) -> bool:
    """Return whether a strict child directory carries a local ``.git`` entry.

    A present marker is treated as a traversal boundary even if it is malformed;
    Gate 3 must not accidentally mix that subtree into its parent inventory.
    """
    try:
        root = _canonical_existing_directory(repository_root, label="repository_root")
        _assert_no_reparse_points_in_path(candidate_dir)
        candidate_abs = _as_absolute_path(candidate_dir)
        if not candidate_abs.is_dir():
            return False
        candidate = candidate_abs.resolve(strict=True)
        relative = candidate.relative_to(root)
        if not relative.parts:
            return False
        marker = candidate / ".git"
        return _lstat_optional(marker) is not None
    except (OSError, RuntimeError, ScopePathError, ValueError):
        return False


def to_repo_relative_posix(path: PathLike, repository_root: PathLike) -> str:
    """Return a strictly contained, canonical POSIX path relative to the root."""
    try:
        _assert_no_reparse_points_in_path(repository_root)
        _assert_no_reparse_points_in_path(path)
        root = Path(_as_absolute_path(repository_root)).resolve(strict=False)
        target = Path(_as_absolute_path(path)).resolve(strict=False)
        relative = target.relative_to(root)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ScopePathError("Path must resolve strictly beneath repository_root") from exc
    if not relative.parts or relative == Path("."):
        raise ScopePathError("A repository-relative source path must identify an item below the root")
    result = relative.as_posix()
    if result.startswith("/") or re.match(r"^[A-Za-z]:", result) or "\\" in result:
        raise ScopePathError("The resulting path is not a safe POSIX-relative path")
    if any(part in ("", ".", "..") for part in result.split("/")):
        raise ScopePathError("The resulting path contains an unsafe component")
    return result


def _validate_source_id_path(value: PathLike) -> str:
    """Validate POSIX-relative syntax while allowing names that need sanitizing."""
    try:
        raw = os.fspath(value)
    except TypeError as exc:
        raise ScopePathError("repo_relative_posix_path must be a string") from exc
    if not isinstance(raw, str) or not raw or not raw.strip():
        raise ScopePathError("repo_relative_posix_path must not be empty")
    if _has_control_characters(raw) or "\\" in raw:
        raise ScopePathError("repo_relative_posix_path must be control-free POSIX text")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ScopePathError("repo_relative_posix_path must not be absolute or drive-prefixed")
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ScopePathError("repo_relative_posix_path contains an unsafe component")
    return raw


def make_stable_source_id(
    repo_relative_posix_path: PathLike,
    *,
    max_length: int = MAX_STABLE_SOURCE_ID_LENGTH,
) -> str:
    """Build a deterministic, Windows-safe ID with a full-path SHA-256 suffix.

    The hash is always included, so names that sanitize identically (including
    case-only path variants) remain distinct.  A bounded readable prefix keeps
    downstream output paths comfortably below the traditional Windows limit.
    """
    normalized = _validate_source_id_path(repo_relative_posix_path)
    if not isinstance(max_length, int) or max_length < 24:
        raise ScopePathError("max_length must be an integer of at least 24 characters")
    bounded_length = min(max_length, MAX_STABLE_SOURCE_ID_LENGTH)

    slug = normalized.replace("/", "__")
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", slug).strip(" ._-_")
    if not slug:
        slug = "source"
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    suffix = "--" + digest
    prefix_length = bounded_length - len(suffix)
    prefix = slug[:prefix_length].rstrip(" ._-_") or "source"
    if prefix.split(".", 1)[0].rstrip(" .").casefold() in _WINDOWS_RESERVED_NAMES:
        prefix = ("file_" + prefix)[:prefix_length].rstrip(" ._-_") or "file"
    stable_id = prefix + suffix
    return stable_id[:bounded_length]


def make_v2_1_folder_name(
    folder_id: int,
    total_split_count: int,
    repo_relative_posix_path: PathLike,
    *,
    max_slug_length: int = 48,
) -> str:
    """Build a zero-padded, readable, Windows-safe v2.1 split folder name (e.g. 01_src__gui)."""
    if isinstance(folder_id, bool) or not isinstance(folder_id, int) or folder_id < 1:
        raise ScopePathError("folder_id must be a positive integer")
    if isinstance(total_split_count, bool) or not isinstance(total_split_count, int) or total_split_count < folder_id:
        raise ScopePathError("total_split_count must be an integer >= folder_id")
    normalized = _validate_source_id_path(repo_relative_posix_path)
    width = max(2, len(str(total_split_count)))
    prefix = f"{folder_id:0{width}d}_"
    parts = normalized.split("/")
    leaf = parts[-1]
    if "." in leaf and not leaf.startswith("."):
        stem = leaf.rsplit(".", 1)[0] or leaf
        parts = [*parts[:-1], stem]
    slug_raw = "__".join(parts)
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", slug_raw).strip(" ._-")
    if not slug:
        slug = "source"
    bounded_slug = max(8, int(max_slug_length))
    slug = slug[:bounded_slug].rstrip(" ._-") or "source"
    return prefix + slug


_V2_2_RESERVED_SLUGS = frozenset({
    "packs",
    "exclusions.json",
    "handoff-manifest.json",
    "readme.md",
    "map.md",
    ".riri-handoff-marker.json",
    "00_map.md",
    "01_unsplit_symbols.md",
    "ai_code_slices.md",
    "ai-code-slices",
})
_V2_2_NUMERIC_PREFIX_RE = re.compile(r"^\d\d_")


def _v2_2_needs_safety_prefix(slug: str) -> bool:
    if not slug:
        return False
    dot_prefix = slug.split(".", 1)[0].rstrip(" .").casefold()
    if dot_prefix in _WINDOWS_RESERVED_NAMES:
        return True
    if _V2_2_NUMERIC_PREFIX_RE.match(slug) is not None:
        return True
    if slug.isdigit():
        return True
    if slug.startswith("."):
        return True
    if slug.casefold() in _V2_2_RESERVED_SLUGS:
        return True
    return False


def _v2_2_apply_suffix(base: str, suffix: str, limit: int) -> str:
    head_limit = max(1, limit - len(suffix))
    trimmed = base[:head_limit].rstrip(" ._-") or "s"
    candidate = trimmed + suffix
    if _v2_2_needs_safety_prefix(candidate):
        prefixed = "s_" + trimmed
        trimmed = prefixed[:head_limit].rstrip(" ._-") or "s"
        candidate = trimmed + suffix
    return candidate


def _nfc_casefold(value: str) -> str:
    return unicodedata.normalize("NFC", value).casefold()


def make_v2_2_folder_names(
    canonical_paths: Sequence[str],
    *,
    max_slug_length: int = 48,
) -> dict[str, str]:
    """Build prefixless, readable, Windows-safe v2.2 split folder names as a batch.

    Computes base slugs, applies the ``s_`` guard for reserved/meta/numeric
    names, then resolves any NFC+casefold collisions symmetrically across every
    colliding member (first by ``_<ext>`` when distinct, otherwise by
    ``_<4hex>``/``_<8hex>`` SHA-256 of the canonical POSIX path).
    """
    bounded_slug = max(8, int(max_slug_length))
    normalized_unique = sorted({_validate_source_id_path(p) for p in canonical_paths})
    base_slugs: dict[str, str] = {}
    ext_by_path: dict[str, str] = {}

    for normalized in normalized_unique:
        parts = normalized.split("/")
        leaf = parts[-1]
        clean_ext = ""
        if "." in leaf and not leaf.startswith("."):
            stem, raw_ext = leaf.rsplit(".", 1)
            if stem:
                parts = [*parts[:-1], stem]
                clean_ext = re.sub(r"[^A-Za-z0-9_-]+", "_", raw_ext).strip("._-")
        slug_raw = "__".join(parts)
        slug = re.sub(r"[^A-Za-z0-9._-]+", "_", slug_raw).strip(" ._-")
        if not slug:
            slug = "source"
        slug = slug[:bounded_slug].rstrip(" ._-") or "source"
        if _v2_2_needs_safety_prefix(slug):
            slug = ("s_" + slug)[:bounded_slug].rstrip(" ._-") or "s_source"
        base_slugs[normalized] = slug
        ext_by_path[normalized] = clean_ext

    names = dict(base_slugs)

    def _collision_groups(mapping: dict[str, str]) -> list[list[str]]:
        buckets: dict[str, list[str]] = {}
        for path_key in normalized_unique:
            buckets.setdefault(_nfc_casefold(mapping[path_key]), []).append(path_key)
        return [members for members in buckets.values() if len(members) > 1]

    # Pass 1: try symmetric _<ext> disambiguation when every member of a
    # colliding group has a distinct non-empty extension.
    for group in _collision_groups(names):
        exts = [ext_by_path[p] for p in group]
        if all(exts) and len({e.casefold() for e in exts}) == len(group):
            proposed = {
                p: _v2_2_apply_suffix(base_slugs[p], f"_{ext_by_path[p]}", bounded_slug)
                for p in group
            }
            if len({_nfc_casefold(v) for v in proposed.values()}) == len(group):
                for p, candidate in proposed.items():
                    names[p] = candidate

    # Pass 2: symmetric hash disambiguation (4-hex, escalating to 8-hex / 16-hex)
    # for any remaining or newly introduced global collisions.
    for hex_len in (4, 8, 16):
        groups = _collision_groups(names)
        if not groups:
            break
        for group in groups:
            for p in group:
                digest = hashlib.sha256(p.encode("utf-8")).hexdigest()[:hex_len]
                names[p] = _v2_2_apply_suffix(base_slugs[p], f"_{digest}", bounded_slug)

    return names


def manual_repository_scope(
    project_root: PathLike,
    scan_scope: Optional[PathLike] = None,
    handoff_rel: PathLike = DEFAULT_HANDOFF_REL,
) -> RepositoryScope:
    """Create an explicitly selected project scope without claiming Git status."""
    root = _canonical_existing_directory(project_root, label="project_root")
    selected = root if scan_scope is None else _canonical_existing_directory(scan_scope, label="scan_scope")
    try:
        selected.relative_to(root)
    except ValueError as exc:
        raise ScopePathError("scan_scope must be beneath the manually selected project_root") from exc
    handoff = resolve_handoff_root(root, handoff_rel)
    return RepositoryScope(
        repository_root=root,
        scan_scope=selected,
        handoff_root=handoff,
        is_git_repo=False,
        notice=MANUAL_NON_GIT_NOTICE,
    )


def create_manual_repository_scope(
    project_root: PathLike,
    scan_scope: Optional[PathLike] = None,
    handoff_rel: PathLike = DEFAULT_HANDOFF_REL,
) -> RepositoryScope:
    """Descriptive alias for :func:`manual_repository_scope`."""
    return manual_repository_scope(project_root, scan_scope, handoff_rel)


def promote_scan_scope_to_repository_root(scope: RepositoryScope) -> RepositoryScope:
    """Explicit helper for the future "Use repository root" action."""
    if not isinstance(scope, RepositoryScope):
        raise TypeError("scope must be a RepositoryScope")
    return scope.promote_scan_scope_to_repository_root()


__all__ = [
    "DEFAULT_HANDOFF_REL",
    "MANUAL_NON_GIT_NOTICE",
    "MAX_GIT_FILE_BYTES",
    "MAX_PARENT_WALK",
    "MAX_STABLE_SOURCE_ID_LENGTH",
    "ROOT_POINTER_FILENAME",
    "RepoDetectionResult",
    "RepositoryScope",
    "ScopePathError",
    "UNSPLIT_SYMBOLS_FILENAME",
    "V2_1_MAP_SENTINEL",
    "V2_1_POINTER_SENTINEL",
    "V2_2_MAP_SENTINEL",
    "V2_2_POINTER_SENTINEL",
    "V2_POINTER_SENTINEL",
    "V2_README_SENTINEL",
    "create_manual_repository_scope",
    "detect_repository_root",
    "find_case_insensitive_collision",
    "has_case_insensitive_collision",
    "is_nested_repo_boundary",
    "make_stable_source_id",
    "make_v2_1_folder_name",
    "make_v2_2_folder_names",
    "manual_repository_scope",
    "promote_scan_scope_to_repository_root",
    "resolve_handoff_root",
    "to_repo_relative_posix",
    "validate_handoff_parent_and_syntax",
]
