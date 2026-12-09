"""Opt-in, self-verifying README.md / AGENTS.md banner injection and surgical Clean.

Stdlib-only module implementing Proposal P7 (Repository Mode v2.2.1):
- Hard target allowlist: existing exact-case root README.md and/or AGENTS.md ONLY.
- CommonMark fence-aware, indented-code-aware, strict YAML frontmatter-aware parser.
- UTF-8 BOM, CRLF/LF, trailing-newline, and file-mode preserving atomic writer.
- Self-verifying LF-normalized HTML comment markers with 12-hex SHA-256 body digest.
- Byte-exact invertible inject/strip and fail-closed Path B handling.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence
from urllib.parse import quote

ALLOWED_DOC_TARGETS: dict[str, str] = {
    "README.md": "readme",
    "AGENTS.md": "agents",
}
DOC_BANNER_MODES: tuple[str, ...] = ("off", "readme", "agents", "both")
MAX_DOC_BYTES = 2 * 1024 * 1024  # 2 MiB
MAX_FRONTMATTER_LINES = 50
FILE_CHUNK_BYTES = 64 * 1024
DOC_TEMP_PREFIX = ".riri-doc-banner-"

HANDOFF_REL_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
BACKUP_FILENAME_RE = re.compile(r"^[0-9a-f]{32}_(README|AGENTS)\.md\.bak$")
HEX12_RE = re.compile(r"^[0-9a-f]{12}$")

_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_FENCE_CLOSE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")
_FRONTMATTER_DELIM_RE = re.compile(r"^---[ \t]*$")
_FRONTMATTER_CLOSE_RE = re.compile(r"^(?:---|\.\.\.)[ \t]*$")
_YAML_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*[ \t]*:")
_YAML_ATX_HEADING_RE = re.compile(r"^#{1,6}(?:[ \t]|$)")

_MARKER_ANCHOR_RE = re.compile(r"^ {0,3}<!--\s*RIRI:SLICE_BANNER(?:\b|[:\s])")
_LEGACY_MARKER_RE = re.compile(r"^ {0,3}<!--\s*RIRI:SLICE_BANNER\s*-->[ \t]*$")
_BEGIN_MARKER_RE = re.compile(
    r"^ {0,3}<!-- RIRI:SLICE_BANNER:BEGIN v=(\S+) target=(\S+) handoff=(\S+) sha256=([0-9a-f]{12}) -->[ \t]*$"
)
_END_MARKER_RE = re.compile(r"^ {0,3}<!-- RIRI:SLICE_BANNER:END -->[ \t]*$")
_ATX_OR_BLOCK_RE = re.compile(r"^ {0,3}(?:#{1,6}(?:[ \t]|$)|>|(?:[-*_][ \t]*){3,}$|<!--)")


class DocBannerError(RuntimeError):
    """Fail-closed error for doc banner parsing, safety, or atomic mutation."""

    def __init__(self, message: str, exit_code: int = 3, *, path_rel: str = "") -> None:
        super().__init__(message)
        self.exit_code = int(exit_code)
        self.path_rel = path_rel


@dataclass(frozen=True)
class ParsedBannerBlock:
    """One verified top-level Riri banner block inside a Markdown document."""

    start_line: int
    end_line: int
    version: str
    target: str
    handoff_rel: str
    header_sha256: str
    body_lf_sha256: str


@dataclass(frozen=True)
class DocTargetInspection:
    """Result of inspecting one allowlisted root Markdown document."""

    rel_path: str
    target: str
    status: str  # "ready", "missing", "skipped_symlink", "skipped_case_variant"
    path: Optional[Path] = None
    actual_name: str = ""
    reason: str = ""
    raw_bytes: bytes = b""
    raw_sha256: str = ""
    byte_size: int = 0
    st_mode: int = 0
    st_dev: int = 0
    st_ino: int = 0
    blocks: tuple[ParsedBannerBlock, ...] = ()


@dataclass(frozen=True)
class DocMutationPlan:
    """Pre-validated inject or strip plan for one root Markdown document."""

    action: str  # "inject" | "strip"
    rel_path: str
    target: str
    handoff_rel: str
    path: Path
    pre_bytes: bytes
    pre_sha256: str
    expected_stripped_sha256: str
    pre_byte_size: int
    post_bytes: bytes
    post_sha256: str
    post_byte_size: int
    banner_sha256: str
    st_mode: int
    st_dev: int
    st_ino: int
    had_existing_block: bool


def normalize_doc_banner_mode(value: Any) -> str:
    """Fail-safe normalization of doc banner mode to off|readme|agents|both."""
    if isinstance(value, str) and value in DOC_BANNER_MODES:
        return value
    return "off"


def target_filenames_for_mode(mode: str) -> tuple[str, ...]:
    """Return ordered allowlisted root doc filenames for a banner mode."""
    norm = normalize_doc_banner_mode(mode)
    if norm == "readme":
        return ("README.md",)
    if norm == "agents":
        return ("AGENTS.md",)
    if norm == "both":
        return ("README.md", "AGENTS.md")
    return ()


def validate_banner_handoff_rel(handoff_rel: str) -> str:
    """Strictly validate handoff_rel before HTML comment interpolation."""
    if not isinstance(handoff_rel, str) or not handoff_rel:
        raise DocBannerError("handoff_rel must be a non-empty string for doc banner injection.", exit_code=2)
    if HANDOFF_REL_RE.fullmatch(handoff_rel) is None:
        raise DocBannerError(
            f"handoff_rel '{handoff_rel}' contains characters not allowed in self-verifying doc banners "
            "(allowed: A-Z, a-z, 0-9, '.', '_', '/', '-').",
            exit_code=2,
        )
    if "--" in handoff_rel:
        raise DocBannerError(
            f"handoff_rel '{handoff_rel}' must not contain '--' (illegal inside HTML comments).",
            exit_code=2,
        )
    if handoff_rel.startswith(("-", "/")) or handoff_rel.endswith(("-", "/")):
        raise DocBannerError(
            f"handoff_rel '{handoff_rel}' must not start or end with '-' or '/'.",
            exit_code=2,
        )
    if "//" in handoff_rel:
        raise DocBannerError(
            f"handoff_rel '{handoff_rel}' must not contain empty path segments ('//').",
            exit_code=2,
        )
    parts = handoff_rel.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise DocBannerError(
            f"handoff_rel '{handoff_rel}' must not contain '.' or '..' components.",
            exit_code=2,
        )
    return handoff_rel


def render_doc_banner_lines(target: str, handoff_rel: str) -> tuple[list[str], str]:
    """Return (lines_without_eol, body_sha256_12hex) using Draft 3 Split Style templates."""
    if target not in {"readme", "agents"}:
        raise DocBannerError(f"Unsupported doc banner target: {target!r}", exit_code=2)
    safe_rel = validate_banner_handoff_rel(handoff_rel)
    map_href = quote(f"{safe_rel}/00_MAP.md", safe="/-._~")
    if target == "readme":
        body_lines = [
            f"> **AI Code Map:** Module symbol indexes and large-file slices live in "
            f"[`{safe_rel}/00_MAP.md`]({map_href}). "
            f"Canonical source is authoritative; always cite original repository line numbers."
        ]
    else:
        body_lines = [
            f"> **AI Code Navigation (`{safe_rel}/`):** Open [`{safe_rel}/00_MAP.md`]({map_href}) "
            f"first for file maps and symbol-to-`Orig Lines` indexes.",
            "> - **Bounded-fetch / Chat / MCP AIs:** read only the targeted `.txt` slices linked from `<folder>/index.md`.",
            "> - **Range-read / Shell AIs:** use `Orig Lines` from `index.md` / the unsplit symbol index to read "
            "canonical source directly. Canonical source is authoritative; always cite original repository line numbers.",
        ]
    body_lf = "\n".join(body_lines)
    digest12 = hashlib.sha256(body_lf.encode("utf-8")).hexdigest()[:12]
    begin = (
        f"<!-- RIRI:SLICE_BANNER:BEGIN v=1 target={target} "
        f"handoff={safe_rel} sha256={digest12} -->"
    )
    end = "<!-- RIRI:SLICE_BANNER:END -->"
    return [begin, *body_lines, end], digest12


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


def _is_readonly(path: Path, info: os.stat_result) -> bool:
    if os.name == "nt":
        ro_flag = getattr(stat, "FILE_ATTRIBUTE_READONLY", 0x0001)
        if getattr(info, "st_file_attributes", 0) & ro_flag:
            return True
        if (stat.S_IMODE(info.st_mode) & stat.S_IWUSR) == 0:
            return True
        return False
    if (stat.S_IMODE(info.st_mode) & stat.S_IWUSR) == 0:
        return True
    return not os.access(os.fspath(path), os.W_OK)


def _assert_no_reparse_root(root: Path) -> None:
    try:
        candidate = Path(os.path.abspath(os.fspath(root)))
    except (TypeError, ValueError, OSError) as exc:
        raise DocBannerError(f"Invalid repository_root: {exc}", exit_code=2) from exc
    current = Path(candidate.anchor)
    parts = candidate.parts[1:] if candidate.anchor else candidate.parts
    for part in parts:
        current = current / part
        try:
            info = os.lstat(current)
        except OSError as exc:
            raise DocBannerError(f"Cannot inspect repository_root component: {current}", exit_code=2) from exc
        if _is_reparse(current, info) or not stat.S_ISDIR(info.st_mode):
            raise DocBannerError(f"repository_root crosses a reparse point or non-directory: {current}", exit_code=2)


def _split_lines_with_eol(text: str) -> list[tuple[str, str]]:
    if not text:
        return []
    result: list[tuple[str, str]] = []
    for raw in text.splitlines(keepends=True):
        if raw.endswith("\r\n"):
            result.append((raw[:-2], "\r\n"))
        elif raw.endswith("\n"):
            result.append((raw[:-1], "\n"))
        elif raw.endswith("\r"):
            result.append((raw[:-1], "\r"))
        else:
            result.append((raw, ""))
    return result


def _detect_eol(lines: Sequence[tuple[str, str]]) -> str:
    for _text, eol in lines:
        if eol in {"\r\n", "\n"}:
            return eol
    return "\n"


def _find_yaml_frontmatter_end(lines: Sequence[tuple[str, str]]) -> Optional[int]:
    """Return index of closing YAML frontmatter line (within first 50 lines) or None."""
    if not lines:
        return None
    if _FRONTMATTER_DELIM_RE.fullmatch(lines[0][0]) is None:
        return None
    limit = min(len(lines), MAX_FRONTMATTER_LINES)
    close_idx: Optional[int] = None
    for idx in range(1, limit):
        if _FRONTMATTER_CLOSE_RE.fullmatch(lines[idx][0]) is not None:
            close_idx = idx
            break
    if close_idx is None or close_idx == 1:
        return None
    has_mapping_key = False
    for idx in range(1, close_idx):
        content = lines[idx][0]
        stripped = content.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if _YAML_ATX_HEADING_RE.match(content) is not None:
            return None
        if _YAML_KEY_RE.match(content) is not None:
            has_mapping_key = True
            continue
        # Indented continuation/nested value or YAML sequence item.
        if content[0] in {" ", "\t"} or stripped.startswith("- "):
            continue
        return None
    return close_idx if has_mapping_key else None


def _path_b_guidance(rel_path: str, detail: str, *, backup_filename: Optional[str] = None) -> str:
    msg = (
        f"{rel_path}: {detail} "
        "Refusing to modify user document automatically (Path B). "
        "Manually remove or repair the block between "
        "'<!-- RIRI:SLICE_BANNER:BEGIN ... -->' and '<!-- RIRI:SLICE_BANNER:END -->'."
    )
    if backup_filename:
        msg += (
            f" A pre-injection snapshot exists in external ledger backups ({backup_filename}); "
            "do NOT blind-overwrite newer edits with that backup snapshot."
        )
    return msg


def scan_doc_banners(
    raw_bytes: bytes,
    *,
    rel_path: str,
    expected_target: str,
    expected_handoff_rel: Optional[str] = None,
    backup_filename: Optional[str] = None,
) -> tuple[bool, list[tuple[str, str]], tuple[ParsedBannerBlock, ...]]:
    """Parse raw UTF-8 Markdown bytes and return (has_bom, lines, verified_blocks).

    Fails closed (DocBannerError exit_code=3) on any malformed, legacy, unclosed,
    duplicated, edited-inside-delimiters, unknown-version, or cross-handoff banner.
    """
    has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
    body_bytes = raw_bytes[3:] if has_bom else raw_bytes
    try:
        text = body_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise DocBannerError(f"{rel_path} is not valid UTF-8: {exc}", exit_code=2, path_rel=rel_path) from exc

    lines = _split_lines_with_eol(text)
    blocks: list[ParsedBannerBlock] = []

    in_fence = False
    fence_char = ""
    fence_len = 0
    in_indented_code = False
    prev_was_paragraph = False

    open_begin: Optional[tuple[int, str, str, str, str]] = None  # (start_idx, version, target, handoff, sha12)
    open_body_lines: list[str] = []

    for idx, (line, _eol) in enumerate(lines):
        if in_fence:
            close_m = _FENCE_CLOSE_RE.fullmatch(line)
            if close_m is not None:
                run = close_m.group(1)
                if run[0] == fence_char and len(run) >= fence_len:
                    in_fence = False
                    fence_char = ""
                    fence_len = 0
                    prev_was_paragraph = False
            continue

        # Indented code block handling (CommonMark: 4 spaces or tab, cannot interrupt paragraph).
        is_blank = (line.strip() == "")
        is_indented = (not is_blank) and (line.startswith("    ") or line.startswith("\t"))
        if is_indented and (in_indented_code or not prev_was_paragraph) and open_begin is None:
            in_indented_code = True
            prev_was_paragraph = False
            continue
        if is_blank:
            prev_was_paragraph = False
            if open_begin is not None:
                open_body_lines.append(line)
            continue
        in_indented_code = False

        # Check fence opening (only when not inside an open banner block; inside a banner block
        # a fence would be part of the body and fail SHA-256 verification anyway).
        if open_begin is None:
            open_m = _FENCE_OPEN_RE.match(line)
            if open_m is not None:
                run, info = open_m.group(1), open_m.group(2)
                if not (run[0] == "`" and "`" in info):
                    in_fence = True
                    fence_char = run[0]
                    fence_len = len(run)
                    prev_was_paragraph = False
                    continue

        # Full-line anchored Riri banner marker check.
        if _MARKER_ANCHOR_RE.match(line) is not None:
            if _LEGACY_MARKER_RE.fullmatch(line) is not None:
                raise DocBannerError(
                    _path_b_guidance(
                        rel_path,
                        "Legacy manual '<!-- RIRI:SLICE_BANNER -->' marker detected; remove it manually before enabling managed injection.",
                        backup_filename=backup_filename,
                    ),
                    exit_code=3,
                    path_rel=rel_path,
                )

            begin_m = _BEGIN_MARKER_RE.fullmatch(line)
            if begin_m is not None:
                if open_begin is not None:
                    raise DocBannerError(
                        _path_b_guidance(
                            rel_path,
                            "Nested or unclosed RIRI:SLICE_BANNER:BEGIN marker detected.",
                            backup_filename=backup_filename,
                        ),
                        exit_code=3,
                        path_rel=rel_path,
                    )
                ver, tgt, h_rel, sha12 = begin_m.groups()
                if ver != "1":
                    raise DocBannerError(
                        _path_b_guidance(
                            rel_path,
                            f"Unsupported banner version v={ver!r} (only v=1 is supported).",
                            backup_filename=backup_filename,
                        ),
                        exit_code=3,
                        path_rel=rel_path,
                    )
                if tgt != expected_target:
                    raise DocBannerError(
                        _path_b_guidance(
                            rel_path,
                            f"Banner target={tgt!r} does not match expected target={expected_target!r}.",
                            backup_filename=backup_filename,
                        ),
                        exit_code=3,
                        path_rel=rel_path,
                    )
                try:
                    validate_banner_handoff_rel(h_rel)
                except DocBannerError as exc:
                    raise DocBannerError(
                        _path_b_guidance(rel_path, f"Invalid banner handoff path: {exc}", backup_filename=backup_filename),
                        exit_code=3,
                        path_rel=rel_path,
                    ) from exc
                open_begin = (idx, ver, tgt, h_rel, sha12)
                open_body_lines = []
                prev_was_paragraph = False
                continue

            end_m = _END_MARKER_RE.fullmatch(line)
            if end_m is not None:
                if open_begin is None:
                    raise DocBannerError(
                        _path_b_guidance(
                            rel_path,
                            "Orphan RIRI:SLICE_BANNER:END marker detected without matching BEGIN.",
                            backup_filename=backup_filename,
                        ),
                        exit_code=3,
                        path_rel=rel_path,
                    )
                start_idx, ver, tgt, h_rel, sha12 = open_begin
                body_lf = "\n".join(open_body_lines)
                actual_sha12 = hashlib.sha256(body_lf.encode("utf-8")).hexdigest()[:12]
                if actual_sha12 != sha12:
                    raise DocBannerError(
                        _path_b_guidance(
                            rel_path,
                            f"Banner body digest mismatch (expected {sha12}, actual {actual_sha12}; "
                            "the block may have been manually edited or line-wrapped by a Markdown formatter).",
                            backup_filename=backup_filename,
                        ),
                        exit_code=3,
                        path_rel=rel_path,
                    )
                blocks.append(
                    ParsedBannerBlock(
                        start_line=start_idx,
                        end_line=idx,
                        version=ver,
                        target=tgt,
                        handoff_rel=h_rel,
                        header_sha256=sha12,
                        body_lf_sha256=actual_sha12,
                    )
                )
                open_begin = None
                open_body_lines = []
                prev_was_paragraph = False
                continue

            raise DocBannerError(
                _path_b_guidance(
                    rel_path,
                    "Malformed RIRI:SLICE_BANNER marker line detected.",
                    backup_filename=backup_filename,
                ),
                exit_code=3,
                path_rel=rel_path,
            )

        if open_begin is not None:
            open_body_lines.append(line)
        else:
            prev_was_paragraph = (_ATX_OR_BLOCK_RE.match(line) is None)

    if open_begin is not None:
        raise DocBannerError(
            _path_b_guidance(
                rel_path,
                "Unclosed RIRI:SLICE_BANNER:BEGIN marker (missing END).",
                backup_filename=backup_filename,
            ),
            exit_code=3,
            path_rel=rel_path,
        )

    if len(blocks) >= 2:
        raise DocBannerError(
            _path_b_guidance(
                rel_path,
                f"Multiple ({len(blocks)}) top-level Riri banner blocks detected.",
                backup_filename=backup_filename,
            ),
            exit_code=3,
            path_rel=rel_path,
        )

    if blocks and expected_handoff_rel is not None:
        if blocks[0].handoff_rel != expected_handoff_rel:
            raise DocBannerError(
                _path_b_guidance(
                    rel_path,
                    f"Existing banner belongs to handoff '{blocks[0].handoff_rel}', "
                    f"not '{expected_handoff_rel}'.",
                    backup_filename=backup_filename,
                ),
                exit_code=3,
                path_rel=rel_path,
            )

    return has_bom, lines, tuple(blocks)


def inspect_doc_target(
    repository_root: Path,
    rel_path: str,
    *,
    require_writable: bool = True,
    expected_handoff_rel: Optional[str] = None,
    backup_filename: Optional[str] = None,
) -> DocTargetInspection:
    """Inspect one allowlisted root doc via exact-case os.scandir and O_NOFOLLOW."""
    if rel_path not in ALLOWED_DOC_TARGETS:
        raise DocBannerError(f"Target '{rel_path}' is outside the hard doc banner allowlist.", exit_code=2, path_rel=rel_path)
    target = ALLOWED_DOC_TARGETS[rel_path]
    _assert_no_reparse_root(repository_root)
    root = Path(os.path.realpath(os.fspath(repository_root)))

    exact_entry: Optional[os.DirEntry[str]] = None
    case_variant_name: str = ""
    try:
        with os.scandir(root) as it:
            for entry in it:
                if entry.name == rel_path:
                    exact_entry = entry
                    break
                if not case_variant_name and entry.name.casefold() == rel_path.casefold():
                    case_variant_name = entry.name
    except OSError as exc:
        raise DocBannerError(f"Cannot scan repository root for {rel_path}: {exc}", exit_code=2, path_rel=rel_path) from exc

    if exact_entry is None:
        if case_variant_name:
            return DocTargetInspection(
                rel_path=rel_path,
                target=target,
                status="skipped_case_variant",
                actual_name=case_variant_name,
                reason=f"skipped: case_variant ({case_variant_name})",
            )
        return DocTargetInspection(
            rel_path=rel_path,
            target=target,
            status="missing",
            reason="skipped: missing",
        )

    doc_path = root / rel_path
    try:
        before = os.lstat(doc_path)
    except OSError as exc:
        raise DocBannerError(f"Cannot stat {rel_path}: {exc}", exit_code=2, path_rel=rel_path) from exc

    if _is_reparse(doc_path, before):
        return DocTargetInspection(
            rel_path=rel_path,
            target=target,
            status="skipped_symlink",
            path=doc_path,
            actual_name=rel_path,
            reason="skipped: symlink",
        )
    if not stat.S_ISREG(before.st_mode):
        raise DocBannerError(f"{rel_path} is not a regular file.", exit_code=2, path_rel=rel_path)
    if getattr(before, "st_nlink", 1) > 1:
        raise DocBannerError(
            f"Refusing hardlinked document {rel_path} (st_nlink={before.st_nlink}).",
            exit_code=2,
            path_rel=rel_path,
        )
    if require_writable and _is_readonly(doc_path, before):
        raise DocBannerError(f"{rel_path} is read-only; refusing to modify.", exit_code=2, path_rel=rel_path)
    if before.st_size > MAX_DOC_BYTES:
        raise DocBannerError(
            f"{rel_path} exceeds the {MAX_DOC_BYTES:,}-byte safety limit.",
            exit_code=2,
            path_rel=rel_path,
        )

    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(os.fspath(doc_path), flags)
    except OSError as exc:
        raise DocBannerError(f"Cannot safely open {rel_path}: {exc}", exit_code=2, path_rel=rel_path) from exc
    try:
        opened = os.fstat(fd)
        if (
            not stat.S_ISREG(opened.st_mode)
            or _is_reparse(doc_path, opened)
            or getattr(opened, "st_nlink", 1) > 1
            or opened.st_size != before.st_size
            or (before.st_ino != 0 and (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino))
        ):
            raise DocBannerError(f"{rel_path} changed while opening.", exit_code=3, path_rel=rel_path)
        chunks: list[bytes] = []
        remaining = MAX_DOC_BYTES + 1
        while remaining > 0:
            chunk = os.read(fd, min(FILE_CHUNK_BYTES, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw_bytes = b"".join(chunks)
        if len(raw_bytes) > MAX_DOC_BYTES or len(raw_bytes) != opened.st_size:
            raise DocBannerError(f"{rel_path} changed or exceeded size bound while reading.", exit_code=3, path_rel=rel_path)
    finally:
        os.close(fd)

    _has_bom, _lines, blocks = scan_doc_banners(
        raw_bytes,
        rel_path=rel_path,
        expected_target=target,
        expected_handoff_rel=expected_handoff_rel,
        backup_filename=backup_filename,
    )
    return DocTargetInspection(
        rel_path=rel_path,
        target=target,
        status="ready",
        path=doc_path,
        actual_name=rel_path,
        raw_bytes=raw_bytes,
        raw_sha256=hashlib.sha256(raw_bytes).hexdigest(),
        byte_size=len(raw_bytes),
        st_mode=stat.S_IMODE(opened.st_mode),
        st_dev=opened.st_dev,
        st_ino=opened.st_ino,
        blocks=blocks,
    )


def _encode_lines(has_bom: bool, lines: Sequence[tuple[str, str]]) -> bytes:
    text = "".join(content + eol for content, eol in lines)
    encoded = text.encode("utf-8")
    return (b"\xef\xbb\xbf" + encoded) if has_bom else encoded


def inject_banner_bytes(
    raw_bytes: bytes,
    *,
    rel_path: str,
    target: str,
    handoff_rel: str,
    expected_existing_handoff_rel: Optional[str] = None,
    backup_filename: Optional[str] = None,
) -> tuple[bytes, str, bool]:
    """Return (new_bytes, banner_sha256_12hex, had_existing_block)."""
    has_bom, lines, blocks = scan_doc_banners(
        raw_bytes,
        rel_path=rel_path,
        expected_target=target,
        expected_handoff_rel=expected_existing_handoff_rel,
        backup_filename=backup_filename,
    )
    banner_lines, digest12 = render_doc_banner_lines(target, handoff_rel)
    eol = _detect_eol(lines)

    if blocks:
        blk = blocks[0]
        end_eol = lines[blk.end_line][1]
        replacement = [(ln, eol) for ln in banner_lines[:-1]] + [(banner_lines[-1], end_eol)]
        new_lines = list(lines[:blk.start_line]) + replacement + list(lines[blk.end_line + 1:])
        return _encode_lines(has_bom, new_lines), digest12, True

    # Fresh insertion with exact invertibility across all 5 boundary files.
    if not lines:
        new_lines = [(ln, eol) for ln in banner_lines[:-1]] + [(banner_lines[-1], "")]
        return _encode_lines(has_bom, new_lines), digest12, False

    fm_end = _find_yaml_frontmatter_end(lines)
    insert_idx = (fm_end + 1) if fm_end is not None else 0
    had_trailing_eol = bool(lines[-1][1])

    if insert_idx == len(lines):
        # Frontmatter-only document: insert blank line + banner after closing ---.
        prefix = list(lines)
        if not prefix[-1][1]:
            prefix[-1] = (prefix[-1][0], eol)
        end_eol = eol if had_trailing_eol else ""
        banner_tuples = [(ln, eol) for ln in banner_lines[:-1]] + [(banner_lines[-1], end_eol)]
        new_lines = prefix + [("", eol)] + banner_tuples
        return _encode_lines(has_bom, new_lines), digest12, False

    banner_tuples = [(ln, eol) for ln in banner_lines] + [("", eol)]
    new_lines = list(lines[:insert_idx]) + banner_tuples + list(lines[insert_idx:])
    return _encode_lines(has_bom, new_lines), digest12, False


def strip_banner_bytes(
    raw_bytes: bytes,
    *,
    rel_path: str,
    target: str,
    expected_handoff_rel: Optional[str] = None,
    post_inject_sha256: Optional[str] = None,
    original_sha256: Optional[str] = None,
    expected_stripped_sha256: Optional[str] = None,
    backup_filename: Optional[str] = None,
) -> tuple[bytes, bool]:
    """Surgically strip the single verified Riri banner block.

    Returns (stripped_bytes, stripped_anything). If the file matches
    post_inject_sha256 and original_sha256 is provided, asserts exact byte-hash
    equality with original_sha256.
    """
    has_bom, lines, blocks = scan_doc_banners(
        raw_bytes,
        rel_path=rel_path,
        expected_target=target,
        expected_handoff_rel=expected_handoff_rel,
        backup_filename=backup_filename,
    )
    if not blocks:
        return raw_bytes, False

    blk = blocks[0]
    end_had_eol = bool(lines[blk.end_line][1])
    before_lines = list(lines[:blk.start_line])
    after_lines = list(lines[blk.end_line + 1:])

    if after_lines:
        if after_lines[0][0] == "":
            after_lines = after_lines[1:]
        new_lines = before_lines + after_lines
    else:
        if before_lines and before_lines[-1][0] == "":
            before_lines = before_lines[:-1]
        if not end_had_eol and before_lines:
            before_lines[-1] = (before_lines[-1][0], "")
        new_lines = before_lines

    stripped = _encode_lines(has_bom, new_lines)
    if post_inject_sha256 and original_sha256:
        current_sha = hashlib.sha256(raw_bytes).hexdigest()
        if current_sha == post_inject_sha256:
            stripped_sha = hashlib.sha256(stripped).hexdigest()
            expected_sha = expected_stripped_sha256 or original_sha256
            if expected_sha and stripped_sha != expected_sha:
                raise DocBannerError(
                    _path_b_guidance(
                        rel_path,
                        "Surgical strip invertibility check failed against recorded expected stripped SHA-256.",
                        backup_filename=backup_filename,
                    ),
                    exit_code=3,
                    path_rel=rel_path,
                )
    return stripped, True


def plan_doc_injection(
    repository_root: Path,
    rel_path: str,
    handoff_rel: str,
    *,
    previous_record: Optional[Mapping[str, Any]] = None,
    allow_existing_without_ledger: bool = False,
) -> tuple[Optional[DocMutationPlan], DocTargetInspection]:
    """Inspect and plan an injection/refresh for one allowlisted root doc."""
    safe_handoff = validate_banner_handoff_rel(handoff_rel)
    backup_name = str(previous_record.get("backup_filename", "")) if isinstance(previous_record, Mapping) else ""
    expected_existing_handoff = (
        str(previous_record["handoff_rel"])
        if isinstance(previous_record, Mapping) and isinstance(previous_record.get("handoff_rel"), str)
        else None
    )
    insp = inspect_doc_target(
        repository_root,
        rel_path,
        require_writable=True,
        expected_handoff_rel=expected_existing_handoff,
        backup_filename=backup_name or None,
    )
    if insp.status != "ready":
        return None, insp
    assert insp.path is not None

    if insp.blocks and previous_record is None and not allow_existing_without_ledger:
        raise DocBannerError(
            f"{rel_path} already contains a Riri banner (handoff='{insp.blocks[0].handoff_rel}'), "
            "but no local ledger record exists for it (e.g. Machine B or unowned banner). "
            "Run Clean or remove the banner manually first.",
            exit_code=3,
            path_rel=rel_path,
        )

    post_bytes, digest12, had_existing = inject_banner_bytes(
        insp.raw_bytes,
        rel_path=rel_path,
        target=insp.target,
        handoff_rel=safe_handoff,
        expected_existing_handoff_rel=expected_existing_handoff,
        backup_filename=backup_name or None,
    )
    plan = DocMutationPlan(
        action="inject",
        rel_path=rel_path,
        target=insp.target,
        handoff_rel=safe_handoff,
        path=insp.path,
        pre_bytes=insp.raw_bytes,
        pre_sha256=insp.raw_sha256,
        expected_stripped_sha256=(
            hashlib.sha256(strip_banner_bytes(
                insp.raw_bytes,
                rel_path=rel_path,
                target=insp.target,
                expected_handoff_rel=expected_existing_handoff,
                backup_filename=backup_name or None,
            )[0]).hexdigest() if had_existing else insp.raw_sha256
        ),
        pre_byte_size=insp.byte_size,
        post_bytes=post_bytes,
        post_sha256=hashlib.sha256(post_bytes).hexdigest(),
        post_byte_size=len(post_bytes),
        banner_sha256=digest12,
        st_mode=insp.st_mode,
        st_dev=insp.st_dev,
        st_ino=insp.st_ino,
        had_existing_block=had_existing,
    )
    return plan, insp


def plan_doc_strip(
    repository_root: Path,
    rel_path: str,
    *,
    expected_handoff_rel: Optional[str] = None,
    record: Optional[Mapping[str, Any]] = None,
) -> tuple[Optional[DocMutationPlan], DocTargetInspection]:
    """Inspect and plan a surgical in-place strip for one allowlisted root doc."""
    backup_name = str(record.get("backup_filename", "")) if isinstance(record, Mapping) else ""
    handoff_filter = expected_handoff_rel
    if handoff_filter is None and isinstance(record, Mapping) and isinstance(record.get("handoff_rel"), str):
        handoff_filter = str(record["handoff_rel"])
    insp = inspect_doc_target(
        repository_root,
        rel_path,
        require_writable=True,
        expected_handoff_rel=handoff_filter,
        backup_filename=backup_name or None,
    )
    if insp.status != "ready":
        return None, insp
    assert insp.path is not None
    if not insp.blocks:
        return None, insp

    post_sha = str(record.get("post_inject_sha256", "")) if isinstance(record, Mapping) else None
    orig_sha = str(record.get("original_sha256", "")) if isinstance(record, Mapping) else None
    expected_stripped_sha = str(record.get("expected_stripped_sha256", "")) if isinstance(record, Mapping) else None
    stripped_bytes, stripped_any = strip_banner_bytes(
        insp.raw_bytes,
        rel_path=rel_path,
        target=insp.target,
        expected_handoff_rel=handoff_filter,
        post_inject_sha256=post_sha or None,
        original_sha256=orig_sha or None,
        expected_stripped_sha256=expected_stripped_sha or None,
        backup_filename=backup_name or None,
    )
    if not stripped_any:
        return None, insp

    plan = DocMutationPlan(
        action="strip",
        rel_path=rel_path,
        target=insp.target,
        handoff_rel=insp.blocks[0].handoff_rel,
        path=insp.path,
        pre_bytes=insp.raw_bytes,
        pre_sha256=insp.raw_sha256,
        expected_stripped_sha256=hashlib.sha256(stripped_bytes).hexdigest(),
        pre_byte_size=insp.byte_size,
        post_bytes=stripped_bytes,
        post_sha256=hashlib.sha256(stripped_bytes).hexdigest(),
        post_byte_size=len(stripped_bytes),
        banner_sha256=insp.blocks[0].header_sha256,
        st_mode=insp.st_mode,
        st_dev=insp.st_dev,
        st_ino=insp.st_ino,
        had_existing_block=True,
    )
    return plan, insp


def detect_self_verifying_banners(
    repository_root: Path,
    *,
    handoff_rel: str,
) -> tuple[list[DocMutationPlan], list[str]]:
    """Machine B scan: find verified v=1 banners matching exact handoff_rel.

    Returns (strip_plans, warnings). Banners pointing to a different handoff_rel
    are skipped (strict sibling isolation). Malformed/tampered markers produce
    warnings or errors depending on caller policy.
    """
    plans: list[DocMutationPlan] = []
    warnings: list[str] = []
    for rel_path in ("README.md", "AGENTS.md"):
        try:
            insp = inspect_doc_target(repository_root, rel_path, require_writable=False)
        except DocBannerError as exc:
            warnings.append(str(exc))
            continue
        if insp.status != "ready" or not insp.blocks:
            continue
        blk = insp.blocks[0]
        if blk.handoff_rel != handoff_rel:
            # Strict sibling isolation: never touch another handoff's banner.
            continue
        try:
            plan, _ = plan_doc_strip(repository_root, rel_path, expected_handoff_rel=handoff_rel)
            if plan is not None:
                plans.append(plan)
        except DocBannerError as exc:
            warnings.append(str(exc))
    return plans, warnings


def verify_injected_doc(
    repository_root: Path,
    rel_path: str,
    record: Mapping[str, Any],
) -> tuple[bool, str]:
    """Verify a ledger-tracked injected doc; edits outside delimiters are allowed."""
    backup_name = str(record.get("backup_filename", "")) or None
    expected_handoff = str(record.get("handoff_rel", ""))
    expected_sha12 = str(record.get("banner_sha256", ""))
    try:
        insp = inspect_doc_target(
            repository_root,
            rel_path,
            require_writable=False,
            expected_handoff_rel=expected_handoff or None,
            backup_filename=backup_name,
        )
    except DocBannerError as exc:
        return False, str(exc)
    if insp.status != "ready":
        return False, f"{rel_path}: {insp.reason or insp.status}"
    if not insp.blocks:
        return False, f"{rel_path}: expected Riri banner block is missing."
    blk = insp.blocks[0]
    if expected_sha12 and blk.header_sha256 != expected_sha12:
        return False, f"{rel_path}: banner digest {blk.header_sha256} does not match ledger {expected_sha12}."
    return True, ""


def atomic_write_doc_with_toctou_guard(
    repository_root: Path,
    rel_path: str,
    new_bytes: bytes,
    *,
    expected_pre_sha256: str,
    expected_pre_size: int,
    expected_st_mode: int,
    expected_st_dev: int = 0,
    expected_st_ino: int = 0,
    retry_fn: Optional[Callable[[Callable[[], Any]], Any]] = None,
) -> None:
    """Atomically replace an allowlisted root doc with mode preservation & TOCTOU guard."""
    if rel_path not in ALLOWED_DOC_TARGETS:
        raise DocBannerError(f"Refusing to write non-allowlisted document: {rel_path}", exit_code=2, path_rel=rel_path)
    _assert_no_reparse_root(repository_root)
    root = Path(os.path.realpath(os.fspath(repository_root)))
    target = root / rel_path

    fd, tmp_name = tempfile.mkstemp(prefix=DOC_TEMP_PREFIX, suffix=".tmp", dir=str(root))
    tmp_path = Path(tmp_name)
    fd_owned = True
    try:
        stream = os.fdopen(fd, "wb")
        fd_owned = False
        with stream:
            stream.write(new_bytes)
            stream.flush()
            os.fsync(stream.fileno())
            if os.name != "nt" and hasattr(os, "fchmod"):
                os.fchmod(stream.fileno(), stat.S_IMODE(expected_st_mode))
        if os.name == "nt":
            os.chmod(tmp_path, stat.S_IMODE(expected_st_mode))

        # Re-verify target identity and exact pre-write bytes immediately before os.replace.
        before = os.lstat(target)
        if _is_reparse(target, before) or not stat.S_ISREG(before.st_mode):
            raise DocBannerError(f"{rel_path} became a symlink, reparse point, or non-regular file.", exit_code=3, path_rel=rel_path)
        if getattr(before, "st_nlink", 1) > 1:
            raise DocBannerError(f"{rel_path} became hardlinked before replacement.", exit_code=3, path_rel=rel_path)
        if _is_readonly(target, before):
            raise DocBannerError(f"{rel_path} became read-only before replacement.", exit_code=3, path_rel=rel_path)
        if before.st_size != expected_pre_size:
            raise DocBannerError(f"{rel_path} changed size concurrently before replacement.", exit_code=3, path_rel=rel_path)
        if expected_st_ino != 0 and (before.st_dev, before.st_ino) != (expected_st_dev, expected_st_ino):
            raise DocBannerError(f"{rel_path} changed inode concurrently before replacement.", exit_code=3, path_rel=rel_path)

        rflags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        rfd = os.open(os.fspath(target), rflags)
        try:
            ropened = os.fstat(rfd)
            if (
                not stat.S_ISREG(ropened.st_mode)
                or getattr(ropened, "st_nlink", 1) > 1
                or ropened.st_size != expected_pre_size
                or (before.st_ino != 0 and (ropened.st_dev, ropened.st_ino) != (before.st_dev, before.st_ino))
            ):
                raise DocBannerError(f"{rel_path} identity changed during TOCTOU verification.", exit_code=3, path_rel=rel_path)
            digest = hashlib.sha256()
            total = 0
            while True:
                chunk = os.read(rfd, FILE_CHUNK_BYTES)
                if not chunk:
                    break
                digest.update(chunk)
                total += len(chunk)
            if total != expected_pre_size or digest.hexdigest() != expected_pre_sha256:
                raise DocBannerError(f"{rel_path} was modified concurrently before replacement.", exit_code=3, path_rel=rel_path)
        finally:
            os.close(rfd)

        def _do_replace() -> None:
            os.replace(tmp_path, target)

        if retry_fn is not None:
            retry_fn(_do_replace)
        else:
            _do_replace()
    except BaseException:
        if fd_owned:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def sweep_stale_doc_temp_files(repository_root: Path) -> int:
    """Remove leftover regular non-reparse .riri-doc-banner-*.tmp files in repository_root."""
    _assert_no_reparse_root(repository_root)
    root = Path(os.path.realpath(os.fspath(repository_root)))
    removed = 0
    try:
        with os.scandir(root) as it:
            entries = list(it)
    except OSError:
        return 0
    for entry in entries:
        if not (entry.name.startswith(DOC_TEMP_PREFIX) and entry.name.endswith(".tmp")):
            continue
        candidate = root / entry.name
        try:
            info = os.lstat(candidate)
            if _is_reparse(candidate, info) or not stat.S_ISREG(info.st_mode) or getattr(info, "st_nlink", 1) > 1:
                continue
            os.unlink(candidate)
            removed += 1
        except OSError:
            continue
    return removed


__all__ = [
    "ALLOWED_DOC_TARGETS",
    "BACKUP_FILENAME_RE",
    "DOC_BANNER_MODES",
    "DOC_TEMP_PREFIX",
    "DocBannerError",
    "DocMutationPlan",
    "DocTargetInspection",
    "HANDOFF_REL_RE",
    "MAX_DOC_BYTES",
    "ParsedBannerBlock",
    "atomic_write_doc_with_toctou_guard",
    "detect_self_verifying_banners",
    "inject_banner_bytes",
    "inspect_doc_target",
    "normalize_doc_banner_mode",
    "plan_doc_injection",
    "plan_doc_strip",
    "render_doc_banner_lines",
    "scan_doc_banners",
    "strip_banner_bytes",
    "sweep_stale_doc_temp_files",
    "target_filenames_for_mode",
    "validate_banner_handoff_rel",
    "verify_injected_doc",
]
