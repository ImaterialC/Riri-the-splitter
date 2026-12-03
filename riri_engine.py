#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Riri Splitter 4.0

Structure-aware, byte-preserving source chunker for AI-assisted code review.

The source part files contain ONLY original source bytes. Context, navigation,
provenance, parser confidence, and dependency hints are written to sidecar files.
This keeps the source unmodified and makes exact reconstruction possible.

Standard-library only. Python AST is authoritative for Python; other languages
use explicitly-labelled lexical/heading scanners rather than pretending to have
full compiler-grade parsers.
"""
from __future__ import annotations

import argparse
from array import array
from bisect import bisect_right
import ast
import fnmatch
import hashlib
import math
import io
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import tokenize
import traceback
import uuid
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from html.parser import HTMLParser
from typing import Any, Callable, Iterable, Optional
from time import perf_counter

from riri_version import VERSION

TOOL_ID = "riri_splitter"
TOOL_VERSION = VERSION
ROOT_MARKER = ".ai-code-splitter-root.json"
SOURCE_MANIFEST = "manifest.json"
COMPACT_METADATA = ".riri-metadata.json"
SYMBOL_INDEX = "SYMBOLS.md"
INDEX_MD = "INDEX.md"
README_AI = "README_AI.md"

DEFAULT_MAX_LINES = 600
DEFAULT_MAX_BYTES = 64 * 1024
DEFAULT_MAX_TOKENS = 9000  # heuristic estimate, NOT a model tokenizer guarantee
DEFAULT_THRESHOLD_LINES = 300
DEFAULT_THRESHOLD_BYTES = 32 * 1024
DEFAULT_CONTEXT_LINES = 12
DEFAULT_MAX_FILE_MB = 128
SEMANTIC_LINE_OVERSHOOT_PERCENT = 10
MAX_EXACT_DP_CELLS = 8_000_000
MAX_EXACT_DP_TRANSITIONS = 30_000_000
MAX_BUDGET_DP_TRANSITIONS = 30_000_000
MAX_MANIFEST_BYTES = 32 * 1024 * 1024
MAX_RECONSTRUCTION_BYTES = 4 * 1024 * 1024 * 1024

SUPPORTED_EXTENSIONS = {
    ".py", ".pyi", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx",
    ".go", ".rs", ".java", ".cs", ".c", ".h", ".cc", ".cpp", ".hpp",
    ".php", ".swift", ".kt", ".kts", ".scala", ".rb", ".lua", ".sh",
    ".bash", ".zsh", ".ps1", ".sql", ".html", ".htm", ".css", ".scss",
    ".less", ".vue", ".svelte", ".astro", ".md", ".markdown", ".rst",
    ".txt", ".json", ".jsonc", ".yaml", ".yml", ".toml", ".ini", ".cfg",
}

DEFAULT_IGNORED_DIRS = {
    ".git", ".hg", ".svn", ".bzr", "__pycache__", ".venv", "venv", "env",
    "node_modules", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".idea",
    ".vscode", "dist", "build", ".eggs", ".next", ".nuxt", "target", "bin",
    "obj", "coverage", ".tox", ".gradle", ".terraform", "vendor",
}

SENSITIVE_NAMES = {
    ".env", ".env.local", ".env.production", ".npmrc", ".pypirc", ".netrc",
    "_netrc", ".git-credentials", "id_rsa", "id_ed25519", "id_ecdsa",
    "credentials", "credentials.json", "secrets.json", "service-account.json",
    "application_default_credentials.json", "kubeconfig", "known_hosts",
    "authorized_keys", "token.json", "access_tokens.db",
}
SENSITIVE_DIR_NAMES = {".docker", ".aws", ".azure", ".kube", ".ssh", ".gnupg"}
SENSITIVE_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".keystore"}
SECRET_PATTERNS = [
    re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|client[_-]?secret|password|passwd|secret[_-]?key)\b\s*[:=]\s*(['\"])[^'\"\r\n]{8,}\2"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{16,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
]

COMMENT_EXTS = {
    ".py": "#", ".pyi": "#", ".sh": "#", ".bash": "#", ".zsh": "#",
    ".ps1": "#", ".yaml": "#", ".yml": "#", ".toml": "#", ".ini": ";",
    ".cfg": "#", ".sql": "--", ".lua": "--", ".rb": "#",
}

# A boundary with a lower tier is preferred. Tier 0-2 are structure-aware;
# tier 3 is a line fallback; tier 4 is a split inside an unusually long line.
TIER_PENALTY = {0: 0.00, 1: 0.05, 2: 0.18, 3: 1.15, 4: 2.00}


@dataclass
class Boundary:
    tier: int
    kind: str
    symbols: list[str] = field(default_factory=list)
    note: str = ""


@dataclass
class Atom:
    text: str
    data: bytes
    line_start: int
    line_end: int
    col_start: int
    col_end: int  # exclusive, 1-based source columns
    source_byte_start: int
    source_byte_end: int
    token_estimate: int
    split_inside_line: bool = False


@dataclass
class Symbol:
    name: str
    qualified_name: str
    kind: str
    start_line: int
    end_line: int
    signature: str = ""
    calls: list[str] = field(default_factory=list)
    called_by: list[str] = field(default_factory=list)
    self_attributes: list[str] = field(default_factory=list)


@dataclass
class Part:
    number: int
    filename: str
    context_filename: str
    start_line: int
    end_line: int
    start_col: int
    end_col: int
    start_byte: int
    end_byte: int
    line_count: int
    raw_bytes: int
    est_tokens: int
    cut_before: str
    cut_after: str
    enclosing_scopes: list[str] = field(default_factory=list)
    symbols: list[str] = field(default_factory=list)
    sha256: str = ""
    context_sha256: str = ""
    standalone_syntax: str = "not_checked"


@dataclass
class Analysis:
    parser: str
    parse_status: str
    parse_message: str
    boundaries: dict[int, Boundary]
    scopes: list[dict[str, Any]]
    symbols: list[Symbol]
    imports: list[str]
    headings: list[str]
    warnings: list[str]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """Hash a file incrementally so verification does not load it all into RAM."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def rough_tokens(text: str) -> int:
    """Conservative token estimate without allocating a list of every match."""
    if not text:
        return 0
    ascii_est = 0
    non_ascii_est = 0
    pattern = r"[A-Za-z_][A-Za-z0-9_]*|\d+|[^\w\s]|\w+"
    for match in re.finditer(pattern, text, flags=re.UNICODE):
        piece = match.group(0)
        if piece.isascii():
            ascii_est += max(1, (len(piece) + 3) // 4)
        else:
            non_ascii_est += max(1, len(piece))
    return max(1, ascii_est + non_ascii_est)


def detect_encoding(raw: bytes, path: Path, requested: str = "auto") -> tuple[str, bytes, str]:
    """Return (codec, BOM bytes, decoded text). Auto mode fails closed on non-UTF8."""
    bom = b""
    payload = raw
    codec = requested
    if requested.lower() == "auto":
        if raw.startswith(b"\xef\xbb\xbf"):
            bom, payload, codec = raw[:3], raw[3:], "utf-8"
        elif raw.startswith(b"\xff\xfe\x00\x00"):
            bom, payload, codec = raw[:4], raw[4:], "utf-32-le"
        elif raw.startswith(b"\x00\x00\xfe\xff"):
            bom, payload, codec = raw[:4], raw[4:], "utf-32-be"
        elif raw.startswith(b"\xff\xfe"):
            bom, payload, codec = raw[:2], raw[2:], "utf-16-le"
        elif raw.startswith(b"\xfe\xff"):
            bom, payload, codec = raw[:2], raw[2:], "utf-16-be"
        elif path.suffix.lower() in {".py", ".pyi"}:
            try:
                guessed, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
                if guessed.lower().replace("_", "-") == "utf-8-sig":
                    if raw.startswith(b"\xef\xbb\xbf"):
                        bom, payload, codec = raw[:3], raw[3:], "utf-8"
                    else:
                        codec = "utf-8"
                else:
                    codec = guessed
            except (SyntaxError, UnicodeDecodeError):
                codec = "utf-8"
        else:
            codec = "utf-8"
    else:
        if codec.lower().replace("_", "-") in {"utf-8-sig", "utf8-sig"}:
            if raw.startswith(b"\xef\xbb\xbf"):
                bom, payload, codec = raw[:3], raw[3:], "utf-8"
            else:
                codec = "utf-8"
        elif codec.lower() in {"utf-16", "utf-32"}:
            # The endian-specific codec is needed to avoid repeating a BOM per part.
            if codec.lower() == "utf-16" and raw.startswith(b"\xff\xfe"):
                bom, payload, codec = raw[:2], raw[2:], "utf-16-le"
            elif codec.lower() == "utf-16" and raw.startswith(b"\xfe\xff"):
                bom, payload, codec = raw[:2], raw[2:], "utf-16-be"
            elif codec.lower() == "utf-32" and raw.startswith(b"\xff\xfe\x00\x00"):
                bom, payload, codec = raw[:4], raw[4:], "utf-32-le"
            elif codec.lower() == "utf-32" and raw.startswith(b"\x00\x00\xfe\xff"):
                bom, payload, codec = raw[:4], raw[4:], "utf-32-be"
    try:
        text = payload.decode(codec)
        roundtrip = text.encode(codec)
    except (LookupError, UnicodeError) as exc:
        raise ValueError(f"Cannot decode as {codec}: {exc}. Specify --encoding explicitly.") from exc
    if roundtrip != payload:
        raise ValueError(f"Encoding {codec} is not byte-round-trippable; refusing to alter source bytes.")
    return codec, bom, text


def physical_lines(text: str) -> list[str]:
    """Split only on CRLF, LF, or CR; do not treat U+2028/form-feed as lines."""
    if not text:
        return []
    out: list[str] = []
    start = 0
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\r":
            end = i + 2 if i + 1 < len(text) and text[i + 1] == "\n" else i + 1
            out.append(text[start:end])
            start = end
            i = end
        elif ch == "\n":
            end = i + 1
            out.append(text[start:end])
            start = end
            i = end
        else:
            i += 1
    if start < len(text):
        out.append(text[start:])
    return out


def make_atoms(text: str, codec: str, bom: bytes, max_bytes: int, max_tokens: int,
               lines: Optional[list[str]] = None) -> list[Atom]:
    if lines is None:
        lines = physical_lines(text)
    atoms: list[Atom] = []
    byte_cursor = 0
    for line_no, line in enumerate(lines, 1):
        # A line that exceeds the per-part budgets is subdivided at Unicode
        # character boundaries. Such cuts are explicitly labelled as forced.
        first_line_has_bom = (line_no == 1 and not atoms and bool(bom))
        def fits(s: str) -> bool:
            extra = len(bom) if first_line_has_bom else 0
            return len(s.encode(codec)) + extra <= max_bytes and rough_tokens(s) <= max_tokens
        pieces: list[tuple[int, int, str]] = []
        if fits(line):
            pieces.append((0, len(line), line))
        else:
            # Every encoded code point consumes at least one byte. Bound the
            # search window by the byte budget before probing a huge line;
            # whitespace is token-free, so the token budget is not a safe
            # character-count bound.
            extra_bytes = len(bom) if first_line_has_bom else 0
            candidate_char_limit = max(1, max_bytes - extra_bytes)
            pos = 0
            while pos < len(line):
                lo, hi = 1, min(len(line) - pos, candidate_char_limit)
                best = 0
                while lo <= hi:
                    mid = (lo + hi) // 2
                    if fits(line[pos:pos + mid]):
                        best = mid
                        lo = mid + 1
                    else:
                        hi = mid - 1
                if best == 0:
                    # A single Unicode code point can itself exceed a byte cap
                    # in exotic encodings; still preserve it and flag overflow.
                    best = 1
                pieces.append((pos, pos + best, line[pos:pos + best]))
                pos += best
        for c0, c1, piece in pieces:
            data = piece.encode(codec)
            source_start = byte_cursor
            source_end = source_start + len(data)
            if not atoms and bom:
                data = bom + data
                source_end += len(bom)
                byte_cursor += len(bom)
                source_start = 0
            atom = Atom(
                text=piece,
                data=data,
                line_start=line_no,
                line_end=line_no,
                col_start=c0 + 1,
                col_end=c1 + 1,
                source_byte_start=source_start,
                source_byte_end=source_end,
                token_estimate=rough_tokens(piece),
                split_inside_line=(len(pieces) > 1),
            )
            atoms.append(atom)
            byte_cursor += len(piece.encode(codec))
    # Validate each atom against its own text slice. Joining every atom into a
    # second whole-file bytes object here needlessly doubles peak memory.
    expected_offset = 0
    for atom_index, atom in enumerate(atoms):
        expected_data = atom.text.encode(codec)
        if atom_index == 0 and bom:
            expected_data = bom + expected_data
        expected_end = expected_offset + len(expected_data)
        if (
            atom.data != expected_data
            or atom.source_byte_start != expected_offset
            or atom.source_byte_end != expected_end
        ):
            raise RuntimeError("Internal byte mapping failed: atom bytes or offsets differ from source text.")
        expected_offset = expected_end
    if not atoms and bom:
        raise RuntimeError("Internal byte mapping failed: source BOM has no atom.")
    if expected_offset != byte_cursor:
        raise RuntimeError("Internal byte mapping failed: atom byte offsets are inconsistent.")
    return atoms


def _add_boundary(boundaries: dict[int, Boundary], line: int, tier: int, kind: str,
                  symbols: Optional[Iterable[str]] = None, note: str = "") -> None:
    existing = boundaries.get(line)
    names = sorted(set(symbols or []))
    if existing is None or tier < existing.tier:
        boundaries[line] = Boundary(tier, kind, names, note)
    elif tier == existing.tier:
        existing.symbols = sorted(set(existing.symbols).union(names))
        if kind not in existing.kind.split("+"):
            existing.kind += "+" + kind


def _node_start(node: ast.AST) -> int:
    deco = getattr(node, "decorator_list", None)
    if deco:
        return min([getattr(node, "lineno", 1)] + [getattr(d, "lineno", 1) for d in deco])
    return getattr(node, "lineno", 1)


def _qualified_call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _qualified_call_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    if isinstance(node, ast.Call):
        return _qualified_call_name(node.func)
    return ""


def analyse_python(text: str) -> Analysis:
    boundaries: dict[int, Boundary] = {1: Boundary(0, "file_start", [])}
    scopes: list[dict[str, Any]] = []
    symbols: list[Symbol] = []
    imports: list[str] = []
    warnings: list[str] = []
    try:
        tree = ast.parse(text)
        parse_status = "valid"
        parse_message = ""
        lines = physical_lines(text)
        # Include every import, including imports nested in try/if/platform guards.
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.append("import " + ", ".join(a.name + (f" as {a.asname}" if a.asname else "") for a in node.names))
            elif isinstance(node, ast.ImportFrom):
                dots = "." * (node.level or 0)
                module = node.module or ""
                names = ", ".join(a.name + (f" as {a.asname}" if a.asname else "") for a in node.names)
                imports.append(f"from {dots}{module} import {names}")

        def visit_body(body: list[ast.stmt], prefix: str = "", scope_stack: Optional[list[tuple[str, int, int]]] = None,
                       boundary_tier: int = 0, boundary_kind: str = "top_level",
                       in_function: bool = False) -> None:
            scope_stack = list(scope_stack or [])
            for idx, node in enumerate(body):
                start = _node_start(node)
                end = getattr(node, "end_lineno", getattr(node, "lineno", start))
                name = getattr(node, "name", "")
                qname = f"{prefix}.{name}" if prefix and name else (name or prefix)
                # Every sibling after the first is a genuine AST statement boundary.
                if idx > 0:
                    _add_boundary(boundaries, start, boundary_tier, boundary_kind,
                                  [qname] if qname else [])
                if isinstance(node, ast.ClassDef):
                    q = qname or node.name
                    scopes.append({"name": q, "kind": "class", "start_line": start, "end_line": end})
                    symbols.append(Symbol(node.name, q, "class", start, end, signature=f"class {node.name}"))
                    visit_body(node.body, q, scope_stack + [(q, start, end)], 1, "class_member", in_function)
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    q = qname or node.name
                    sig_end = (node.body[0].lineno - 1) if node.body else start
                    signature = "\n".join(lines[start - 1:max(start, sig_end)]) if lines else f"{node.name}(...):"
                    scopes.append({"name": q, "kind": "function", "start_line": start, "end_line": end,
                                   "parent": scope_stack[-1][0] if scope_stack else ""})
                    symbol = Symbol(node.name, q, "async_function" if isinstance(node, ast.AsyncFunctionDef) else "function",
                                    start, end, signature=signature.strip())
                    calls: set[str] = set()
                    attrs: set[str] = set()
                    def walk_current_scope(subnode: ast.AST) -> None:
                        for child in ast.iter_child_nodes(subnode):
                            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                                continue
                            if isinstance(child, ast.Call):
                                call = _qualified_call_name(child.func)
                                if call:
                                    calls.add(call)
                            if isinstance(child, ast.Attribute) and isinstance(child.value, ast.Name) and child.value.id in {"self", "cls"}:
                                attrs.add(child.attr)
                            walk_current_scope(child)
                    walk_current_scope(node)
                    symbol.calls = sorted(calls)
                    symbol.self_attributes = sorted(attrs)
                    symbols.append(symbol)
                    # Do not cut immediately after the def header. Only sibling
                    # statements in its body can be continuation candidates.
                    visit_body(node.body, q, scope_stack + [(q, start, end)], 2, "function_statement", True)
                elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                    # Keep module/class-level declarations, but omit function-local
                    # variables that add noise to the symbol map and repeated context.
                    if not in_function:
                        targets: list[str] = []
                        ts = node.targets if isinstance(node, ast.Assign) else [node.target]
                        for target in ts:
                            if isinstance(target, ast.Name):
                                targets.append(target.id)
                        if targets:
                            symbols.append(Symbol(", ".join(targets), f"{prefix}.{','.join(targets)}" if prefix else ", ".join(targets),
                                                    "assignment", start, end, signature=", ".join(targets)))
                elif isinstance(node, ast.If):
                    # Recurse into guarded suites for symbols/import context. The
                    # first statement of each suite is kept with its control-flow
                    # header; later sibling statements are valid continuation cuts.
                    for label, suite in (("if", node.body), ("else", node.orelse)):
                        if suite:
                            block_start = getattr(suite[0], "lineno", start)
                            block_end = getattr(suite[-1], "end_lineno", getattr(suite[-1], "lineno", end))
                            block_name = f"{qname or 'if'}:{label}@L{start}"
                            scopes.append({"name": block_name, "kind": "control_block", "start_line": block_start, "end_line": block_end})
                            visit_body(suite, prefix, scope_stack + [(block_name, block_start, block_end)], 2, "control_statement", in_function)
                elif isinstance(node, (ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith)):
                    for label, suite in (("body", node.body), ("else", getattr(node, "orelse", []))):
                        if suite:
                            block_start = getattr(suite[0], "lineno", start)
                            block_end = getattr(suite[-1], "end_lineno", getattr(suite[-1], "lineno", end))
                            block_name = f"{type(node).__name__.lower()}@L{start}:{label}"
                            scopes.append({"name": block_name, "kind": "control_block", "start_line": block_start, "end_line": block_end})
                            visit_body(suite, prefix, scope_stack + [(block_name, block_start, block_end)], 2, "control_statement", in_function)
                elif isinstance(node, ast.Try):
                    suites = [("try", node.body), ("else", node.orelse), ("finally", node.finalbody)]
                    suites.extend((f"except@L{getattr(h, 'lineno', start)}", h.body) for h in node.handlers)
                    for label, suite in suites:
                        if suite:
                            block_start = getattr(suite[0], "lineno", start)
                            block_end = getattr(suite[-1], "end_lineno", getattr(suite[-1], "lineno", end))
                            block_name = f"try@L{start}:{label}"
                            scopes.append({"name": block_name, "kind": "control_block", "start_line": block_start, "end_line": block_end})
                            visit_body(suite, prefix, scope_stack + [(block_name, block_start, block_end)], 2, "control_statement", in_function)
                elif isinstance(node, ast.Match):
                    for case in node.cases:
                        suite = case.body
                        if suite:
                            block_start = getattr(suite[0], "lineno", start)
                            block_end = getattr(suite[-1], "end_lineno", getattr(suite[-1], "lineno", end))
                            block_name = f"match_case@L{block_start}"
                            scopes.append({"name": block_name, "kind": "control_block", "start_line": block_start, "end_line": block_end})
                            visit_body(suite, prefix, scope_stack + [(block_name, block_start, block_end)], 2, "control_statement", in_function)

        visit_body(tree.body)
        # Section comments at module/class indentation become high-value hints.
        # tokenize means comment-like text inside strings is never considered.
        try:
            for tok in tokenize.generate_tokens(io.StringIO(text).readline):
                if tok.type == tokenize.COMMENT and tok.start[1] <= 4:
                    raw_comment = tok.string.lstrip("# ").strip()
                    if raw_comment and (re.match(r"^[=*_ -]{4,}$", raw_comment) or
                                        (len(raw_comment) >= 4 and raw_comment.isupper())):
                        _add_boundary(boundaries, tok.start[0], 1, "section_comment", [raw_comment[:100]])
        except (tokenize.TokenError, IndentationError):
            pass
        # Add boundaries for decorators/comments are already covered by node start.
        # Build an approximate call graph after collecting all symbols.
        by_short: dict[str, list[Symbol]] = defaultdict(list)
        by_qual = {s.qualified_name: s for s in symbols if s.kind in {"function", "async_function"}}
        for sym in symbols:
            if sym.kind in {"function", "async_function"}:
                by_short[sym.name].append(sym)
        for sym in symbols:
            resolved: set[str] = set()
            for call in sym.calls:
                short = call.rsplit(".", 1)[-1]
                if call.startswith(("self.", "cls.")):
                    parent = sym.qualified_name.rsplit(".", 1)[0] if "." in sym.qualified_name else ""
                    candidate = f"{parent}.{short}" if parent else short
                    if candidate in by_qual:
                        resolved.add(candidate)
                elif call in by_qual:
                    resolved.add(call)
                elif "." not in call and len(by_short.get(short, [])) == 1:
                    resolved.add(by_short[short][0].qualified_name)
            # Omit unknown/external calls and builtins rather than guessing from receiver names.
            sym.calls = sorted(resolved)
        reverse: dict[str, set[str]] = defaultdict(set)
        for sym in symbols:
            for call in sym.calls:
                if call in by_qual:
                    reverse[call].add(sym.qualified_name)
        for sym in symbols:
            sym.called_by = sorted(reverse.get(sym.qualified_name, set()))
        return Analysis("python_ast", parse_status, parse_message, boundaries, scopes, symbols,
                        sorted(set(imports)), [], warnings)
    except SyntaxError as exc:
        parse_status = "syntax_error_fallback"
        parse_message = f"{exc.msg} at line {exc.lineno}, column {exc.offset}"
        warnings.append("Python AST parsing failed. Boundaries below come from tokenize fallback and are not compiler-validated.")

    # Tokenizer fallback still ignores keywords inside strings/comments. It is
    # intentionally conservative and marks all discovered boundaries degraded.
    try:
        tokens = tokenize.generate_tokens(io.StringIO(text).readline)
        all_tokens = []
        try:
            for tok in tokens:
                all_tokens.append(tok)
        except (tokenize.TokenError, IndentationError, SyntaxError):
            pass
        for i, tok in enumerate(all_tokens[:-1]):
            if tok.type == tokenize.NAME and tok.string in {"def", "class"}:
                nxt = all_tokens[i + 1]
                if nxt.type == tokenize.NAME:
                    _add_boundary(boundaries, tok.start[0], 1, "tokenizer_declaration", [nxt.string])
                    # Indentation-based approximate span ends at next declaration
                    # with same/lower indentation, or EOF.
                    indent = tok.start[1]
                    end_line = len(physical_lines(text))
                    for later in all_tokens[i + 2:]:
                        if later.start[1] <= indent and later.type == tokenize.NAME and later.string in {"def", "class"}:
                            end_line = max(tok.start[0], later.start[0] - 1)
                            break
                    scopes.append({"name": nxt.string, "kind": "approximate", "start_line": tok.start[0],
                                   "end_line": end_line})
        imports = sorted(set(re.findall(r"(?m)^\s*(?:from\s+[^\n]+\s+import\s+[^\n]+|import\s+[^\n]+)", text)))
    except Exception as fallback_exc:
        warnings.append(f"Tokenizer fallback was incomplete: {fallback_exc}")
    return Analysis("python_tokenize_fallback", parse_status, parse_message, boundaries,
                    scopes, symbols, imports, [], warnings)


_CLIKE_DECL = re.compile(
    r"^\s*(?:(?:export|default|public|private|protected|static|async|pub|inline|virtual|override|extern|final|abstract|unsafe|const)\s+)*"
    r"(?:function|class|interface|enum|struct|trait|impl|func|fn|def|namespace|module|type|CREATE\s+(?:OR\s+REPLACE\s+)?(?:FUNCTION|PROCEDURE|VIEW|TABLE)|(?:const|let|var)\s+[A-Za-z_$][\w$]*)\b",
    re.IGNORECASE,
)
_METHOD_LIKE = re.compile(
    r"^\s*(?:(?:public|private|protected|internal|static|final|abstract|virtual|override|async|synchronized)\s+)*"
    r"[A-Za-z_$][\w$<>\[\],.?]*\s+[A-Za-z_$][\w$]*\s*\([^;]*\)\s*(?:\{|=>|:)?\s*$"
)
_JS_METHOD_LIKE = re.compile(
    r"^\s*(?:(?:static|async|get|set|public|private|protected)\s+)*"
    r"[A-Za-z_$][\w$]*\s*\([^;]*\)\s*(?::[^{}]+)?\s*\{?\s*$"
)


def analyse_c_like(text: str, ext: str) -> Analysis:
    boundaries = {1: Boundary(0, "file_start", [])}
    scopes: list[dict[str, Any]] = []
    warnings = ["Non-Python structure uses a lexical scanner, not a full language grammar. Treat boundaries as hints."]
    imports: list[str] = []
    lines = physical_lines(text)
    block_comment = False
    quote: Optional[str] = None
    escaped = False
    brace_depth = 0
    paren_depth = 0
    bracket_depth = 0
    class_depths: list[tuple[int, str, int]] = []
    pending_class: Optional[tuple[str, int]] = None
    for line_no, line in enumerate(lines, 1):
        visible_at_start = not block_comment and quote is None and paren_depth == 0 and bracket_depth == 0
        stripped = line.strip()
        depth = brace_depth
        if visible_at_start and stripped:
            if re.match(r"^(?:import\s|from\s|#include\b|using\s+|require\s*\()", stripped):
                imports.append(stripped)
            if depth == 0 and _CLIKE_DECL.match(line):
                m = re.search(r"(?:class|interface|enum|struct|trait|func|fn|function|def|type)\s+([\w$]+)", stripped)
                name = m.group(1) if m else stripped[:80]
                _add_boundary(boundaries, line_no, 0, "lexical_declaration", [name])
                if re.search(r"\b(class|interface|enum|struct|trait)\b", stripped):
                    pending_class = (name, line_no)
                    scopes.append({"name": name, "kind": "lexical_class", "start_line": line_no,
                                   "end_line": len(lines)})
            elif class_depths and depth == class_depths[-1][0] and (_METHOD_LIKE.match(line) or _JS_METHOD_LIKE.match(line)):
                name_match = re.search(r"([A-Za-z_$][\w$]*)\s*\(", stripped)
                name = name_match.group(1) if name_match else "method"
                _add_boundary(boundaries, line_no, 1, "lexical_method", [name])
            elif depth == 0 and ext in {".css", ".scss", ".less"} and "{" in stripped:
                selector = stripped.split("{", 1)[0].strip()
                if selector and not selector.startswith("@"):
                    _add_boundary(boundaries, line_no, 1, "css_selector", [selector[:100]])
            elif depth == 0 and re.match(r"^(?:export\s+)?(?:const|let|var)\s+[\w$]+", stripped):
                name = re.findall(r"[\w$]+", stripped)
                _add_boundary(boundaries, line_no, 2, "lexical_data", [name[-1] if name else "data"])
        i = 0
        while i < len(line):
            ch = line[i]
            nxt = line[i + 1] if i + 1 < len(line) else ""
            if block_comment:
                if ch == "*" and nxt == "/":
                    block_comment = False
                    i += 2
                    continue
                i += 1
                continue
            if quote:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == quote:
                    quote = None
                i += 1
                continue
            if ch == "/" and nxt == "*":
                block_comment = True
                i += 2
                continue
            if ch == "/" and nxt == "/":
                break
            if ext in {".sql"} and ch == "-" and nxt == "-":
                break
            if ch == "#" and ext in {".sh", ".bash", ".zsh", ".rb", ".yaml", ".yml"}:
                break
            if ch in {"'", '"', "`"}:
                quote = ch
                escaped = False
                i += 1
                continue
            if ch == "{":
                brace_depth += 1
                # Class braces may be on the declaration line or the next line.
                before = line[:i]
                name_m = re.search(r"\b(?:class|interface|struct|enum|trait)\s+([\w$]+)", before)
                if name_m:
                    class_depths.append((brace_depth, name_m.group(1), line_no))
                    pending_class = None
                elif pending_class and depth == 0:
                    class_depths.append((brace_depth, pending_class[0], pending_class[1]))
                    pending_class = None
            elif ch == "}":
                brace_depth = max(0, brace_depth - 1)
                while class_depths and class_depths[-1][0] > brace_depth:
                    d, name, start = class_depths.pop()
                    for item in reversed(scopes):
                        if item["name"] == name and item["start_line"] == start:
                            item["end_line"] = line_no
                            break
            elif ch == "(":
                paren_depth += 1
            elif ch == ")":
                paren_depth = max(0, paren_depth - 1)
            elif ch == "[":
                bracket_depth += 1
            elif ch == "]":
                bracket_depth = max(0, bracket_depth - 1)
            i += 1
        # A line comment or ordinary single/double quote ends at a physical line;
        # backticks and block comments may continue.
        if quote in {"'", '"'}:
            quote = None
            escaped = False
    return Analysis("lexical_c_like", "not_compiler_validated", "", boundaries, scopes, [],
                    sorted(set(imports)), [], warnings)


def analyse_markdown(text: str) -> Analysis:
    boundaries = {1: Boundary(0, "file_start", [])}
    headings: list[str] = []
    stack: list[tuple[int, str]] = []
    fence: Optional[str] = None
    for line_no, line in enumerate(physical_lines(text), 1):
        stripped = line.lstrip()
        fm = re.match(r"^(```+|~~~+)", stripped)
        if fm:
            token = fm.group(1)[0]
            if fence is None:
                fence = token
            elif token == fence:
                fence = None
            continue
        if fence:
            continue
        m = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", stripped)
        if m:
            level, title = len(m.group(1)), m.group(2)
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            path = " > ".join(x[1] for x in stack)
            headings.append(path)
            _add_boundary(boundaries, line_no, 0 if level == 1 else 1, "markdown_heading", [path])
    return Analysis("markdown_heading_scanner", "not_applicable", "", boundaries, [], [], [], headings,
                    ["Markdown headings are detected outside fenced code blocks; this is not a full Markdown AST."])


def analyse_html(text: str) -> Analysis:
    boundaries = {1: Boundary(0, "file_start", [])}
    headings: list[str] = []
    warnings = ["HTML and component-template boundaries are lexical block hints, not a full framework AST."]
    block_tags = {"html", "head", "body", "main", "header", "footer", "nav", "section", "article", "aside", "script", "style", "template", "form"}
    void_tags = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
    class Tracker(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=False)
            self.stack: list[str] = []
        def handle_starttag(self, tag, attrs):
            line, _col = self.getpos()
            if tag.lower() in block_tags:
                _add_boundary(boundaries, line, 1, "html_block_tag", [tag.lower()])
            if tag.lower() not in void_tags:
                self.stack.append(tag.lower())
        def handle_startendtag(self, tag, attrs):
            line, _col = self.getpos()
            if tag.lower() in block_tags:
                _add_boundary(boundaries, line, 1, "html_block_tag", [tag.lower()])
        def handle_endtag(self, tag):
            tag = tag.lower()
            for idx in range(len(self.stack) - 1, -1, -1):
                if self.stack[idx] == tag:
                    del self.stack[idx:]
                    break
    tracker = Tracker()
    try:
        tracker.feed(text)
        tracker.close()
    except Exception as exc:
        warnings.append(f"HTML scanner warning: {exc}")
    return Analysis("html_lexical", "not_compiler_validated", "", boundaries, [], [], [], headings, warnings)


def analyse_data_or_text(text: str, ext: str) -> Analysis:
    boundaries = {1: Boundary(0, "file_start", [])}
    headings: list[str] = []
    if ext in {".yaml", ".yml", ".toml", ".ini", ".cfg"}:
        for no, line in enumerate(physical_lines(text), 1):
            s = line.strip()
            if not s or s.startswith(("#", ";")):
                continue
            if (ext in {".toml", ".ini", ".cfg"} and re.match(r"^\[[^\]]+\]", s)) or \
               (ext in {".yaml", ".yml"} and (re.match(r"^[A-Za-z0-9_.-]+\s*:", s) or s.startswith("- "))):
                _add_boundary(boundaries, no, 1, "data_section_or_key", [s[:100]])
    elif ext in {".json", ".jsonc"}:
        # JSON is validated when possible. The lexical scanner only marks line
        # starts that appear to be top-level members; minified JSON falls back to
        # byte/line chunks and is explicitly marked as a fragment.
        try:
            json.loads(text)
            status = "valid_json"
        except Exception as exc:
            status = f"json_parse_error: {exc}"
        depth = 0
        in_string = False
        escaped = False
        for line_no, physical in enumerate(physical_lines(text), 1):
            stripped = physical.lstrip(" \t")
            if depth == 1 and stripped and stripped[0] not in "},]":
                _add_boundary(boundaries, line_no, 2, "json_top_level_member", [])
            for ch in physical:
                if in_string:
                    if escaped:
                        escaped = False
                    elif ch == "\\":
                        escaped = True
                    elif ch == '"':
                        in_string = False
                    continue
                if ch == '"':
                    in_string = True
                elif ch in "{[":
                    depth += 1
                elif ch in "}]":
                    depth = max(0, depth - 1)
        warnings = [status, "JSON fragments are source excerpts, not guaranteed standalone JSON documents."]
        return Analysis("json_lexical", "valid" if status == "valid_json" else "invalid", status,
                        boundaries, [], [], [], [], warnings)
    return Analysis("data_line_scanner", "not_compiler_validated", "", boundaries, [], [], [], headings,
                    ["Data/text splitting is section-oriented where possible; chunks may be excerpts, not standalone documents."])


def analyse_source(text: str, path: Path) -> Analysis:
    ext = path.suffix.lower()
    if ext in {".py", ".pyi"}:
        return analyse_python(text)
    if ext in {".md", ".markdown", ".rst"}:
        return analyse_markdown(text)
    if ext in {".html", ".htm", ".vue", ".svelte", ".astro"}:
        return analyse_html(text)
    if ext in {".json", ".jsonc", ".yaml", ".yml", ".toml", ".ini", ".cfg"}:
        return analyse_data_or_text(text, ext)
    if ext in {".txt"}:
        # Paragraph breaks are meaningful for plain text, unlike blank lines in code.
        a = analyse_data_or_text(text, ext)
        lines = physical_lines(text)
        line_count = len(lines)
        for no, line in enumerate(lines, 1):
            if not line.strip() and no < line_count:
                _add_boundary(a.boundaries, no + 1, 2, "paragraph_boundary", [])
        return a
    return analyse_c_like(text, ext)


def make_partition(atoms: list[Atom], analysis: Analysis, max_lines: int,
                   max_bytes: int, max_tokens: int,
                   target_parts: Optional[int] = None,
                   progress: Optional[Callable[[str], None]] = None) -> list[tuple[int, int, str, str]]:
    """Dynamic-programming partition over line/byte/token budgets.

    If target_parts is supplied, return exactly that many parts or fail clearly.
    Every segment respects all budgets unless a single encoded codepoint itself
    is larger than a configured budget; that exceptional case is flagged later.
    """
    n = len(atoms)
    if n == 0:
        return []
    if target_parts is not None:
        if target_parts < 2:
            raise ValueError("target_parts must be at least 2")
        if target_parts > n:
            raise RuntimeError(f"Cannot create {target_parts} non-empty parts from only {n} split atoms.")

    # Prefix sums make byte/token checks O(1).
    pbytes = [0]
    ptokens = [0]
    for atom in atoms:
        pbytes.append(pbytes[-1] + len(atom.data))
        ptokens.append(ptokens[-1] + atom.token_estimate)
    total_lines = max(1, atoms[-1].line_end - atoms[0].line_start + 1)
    total_bytes = max(1, pbytes[-1])
    total_tokens = max(1, ptokens[-1])

    atom_at_line: dict[int, int] = {}
    for i, atom in enumerate(atoms):
        if atom.col_start == 1:
            atom_at_line.setdefault(atom.line_start, i)

    boundary_at: dict[int, Boundary] = {}
    for i in range(1, n):
        prev, cur = atoms[i - 1], atoms[i]
        tier = 4 if prev.line_start == cur.line_start else 3
        kind = "inside_line_fallback" if tier == 4 else "line_fallback"
        boundary_at[i] = Boundary(tier, kind, [])
    for line_no, boundary in analysis.boundaries.items():
        atom_index = atom_at_line.get(line_no)
        if atom_index is not None and atom_index > 0:
            current = boundary_at.get(atom_index)
            if current is None or boundary.tier < current.tier:
                boundary_at[atom_index] = boundary
            elif current and boundary.tier == current.tier:
                current.symbols = sorted(set(current.symbols + boundary.symbols))
                current.kind += "+" + boundary.kind

    def segment_metrics(start: int, end: int) -> tuple[int, int, int]:
        end_atom = atoms[end - 1]
        lines_count = end_atom.line_end - atoms[start].line_start + 1
        byte_count = pbytes[end] - pbytes[start]
        token_count = ptokens[end] - ptokens[start]
        return lines_count, byte_count, token_count

    soft_max_lines = max_lines + (max_lines * SEMANTIC_LINE_OVERSHOOT_PERCENT // 100)

    def semantic_edge(index: int) -> bool:
        if index in {0, n}:
            return True
        boundary = boundary_at.get(index)
        return boundary is not None and boundary.tier <= 1

    def within_budgets(start: int, end: int, allow_semantic_overrun: bool = True) -> bool:
        lc, bc, tc = segment_metrics(start, end)
        if bc > max_bytes or tc > max_tokens:
            return False
        if lc <= max_lines:
            return True
        return (
            allow_semantic_overrun
            and lc <= soft_max_lines
            and semantic_edge(start)
            and semantic_edge(end)
        )

    # Build a difference-array over atom boundaries. The old implementation
    # scanned every scope inside each DP transition, multiplying planner work
    # by the number of functions in the source.
    atom_lines = [atom.line_start for atom in atoms]
    function_cut_delta = [0] * (n + 1)
    for scope in analysis.scopes:
        if scope.get("kind") != "function":
            continue
        scope_start = int(scope.get("start_line", 0))
        scope_end = int(scope.get("end_line", 0))
        if scope_end - scope_start + 1 > soft_max_lines:
            continue
        first_cut = bisect_right(atom_lines, scope_start, 1, n)
        after_last_cut = bisect_right(atom_lines, scope_end, first_cut, n)
        if first_cut < after_last_cut:
            function_cut_delta[first_cut] += 1
            function_cut_delta[after_last_cut] -= 1
    cuts_inside_small_function = bytearray(n + 1)
    active_small_functions = 0
    for boundary_index in range(1, n):
        active_small_functions += function_cut_delta[boundary_index]
        if active_small_functions:
            cuts_inside_small_function[boundary_index] = 1

    if target_parts is not None:
        # Rolling cost rows avoid a second large Python matrix. A compact
        # signed-int backpointer array stores only the reconstruction path.
        width = n + 1
        cell_count = (target_parts + 1) * width
        if cell_count > MAX_EXACT_DP_CELLS:
            raise RuntimeError(
                f"Exact-partition planning would require {cell_count:,} backpointer cells; "
                f"the safe limit is {MAX_EXACT_DP_CELLS:,}. Reduce the requested parts or split the source first."
            )
        inf = float("inf")
        backtrack = array("i", [-1]) * cell_count
        previous_costs = [inf] * width
        previous_costs[0] = 0.0
        target_lines = total_lines / target_parts
        target_bytes = total_bytes / target_parts
        target_tokens = total_tokens / target_parts
        transitions = 0
        for part_no in range(1, target_parts + 1):
            if progress:
                progress(f"Exact partition planning: part {part_no:,}/{target_parts:,}.")
            current_costs = [inf] * width
            min_end = part_no
            max_end = n - (target_parts - part_no)
            for end in range(min_end, max_end + 1):
                for start in range(end - 1, part_no - 2, -1):
                    transitions += 1
                    if progress and transitions % 250_000 == 0:
                        progress(f"Exact partition planning: {transitions:,} candidate transitions.")
                    if transitions > MAX_EXACT_DP_TRANSITIONS:
                        raise RuntimeError(
                            "Exact-partition planning exceeded its safe work limit. "
                            "Use fewer requested parts, lower the source size, or increase a budget."
                        )
                    if previous_costs[start] == inf:
                        continue
                    if not within_budgets(start, end, allow_semantic_overrun=False):
                        # Starts are visited right-to-left; earlier starts only enlarge the segment.
                        break
                    lc, bc, tc = segment_metrics(start, end)
                    ratios = (lc / target_lines, bc / target_bytes, tc / target_tokens)
                    size_cost = sum((ratio - 1.0) ** 2 for ratio in ratios)
                    if end == n:
                        boundary_cost = 0.0
                    else:
                        b = boundary_at.get(end, Boundary(3, "line_fallback"))
                        boundary_cost = TIER_PENALTY.get(b.tier, 1.5) * 0.12
                    if cuts_inside_small_function[end]:
                        boundary_cost += 4.0
                    cost = previous_costs[start] + size_cost + boundary_cost
                    if cost < current_costs[end]:
                        current_costs[end] = cost
                        backtrack[part_no * width + end] = start
            previous_costs = current_costs
        if backtrack[target_parts * width + n] < 0:
            raise RuntimeError(
                f"Cannot create exactly {target_parts} parts within the current line/byte/token budgets. "
                "Increase a budget or request fewer parts."
            )
        ranges: list[tuple[int, int]] = []
        cursor = n
        part_no = target_parts
        while part_no > 0:
            start = backtrack[part_no * width + cursor]
            if start < 0 or start >= cursor:
                raise RuntimeError("Exact-partition reconstruction failed.")
            ranges.append((start, cursor))
            cursor = start
            part_no -= 1
        ranges.reverse()
    else:
        inf = float("inf")
        dp = [inf] * (n + 1)
        prev_idx = [-1] * (n + 1)
        dp[0] = 0.0
        transitions = 0
        for end in range(1, n + 1):
            for start in range(end - 1, -1, -1):
                transitions += 1
                if progress and transitions % 250_000 == 0:
                    progress(f"Partition planning: {transitions:,} candidate transitions; atom {end:,}/{n:,}.")
                if transitions > MAX_BUDGET_DP_TRANSITIONS:
                    raise RuntimeError(
                        "Partition planning exceeded its safe work limit "
                        f"({MAX_BUDGET_DP_TRANSITIONS:,} candidate transitions). "
                        "Try larger Max Lines/Max Bytes/Max Tokens budgets, or split the source first."
                    )
                if dp[start] == inf:
                    continue
                if not within_budgets(start, end, allow_semantic_overrun=True):
                    lc, bc, tc = segment_metrics(start, end)
                    # Byte/token/soft-line overflow is monotonic as start moves left.
                    if bc > max_bytes or tc > max_tokens or lc > soft_max_lines:
                        break
                    # A non-semantic start edge may become valid at an earlier AST edge.
                    continue
                lc, bc, tc = segment_metrics(start, end)
                max_ratio = max(lc / max_lines, bc / max_bytes, tc / max_tokens)
                target_ratio = 0.78
                size_cost = ((max_ratio - target_ratio) / target_ratio) ** 2
                if end == n:
                    boundary_cost = 0.0
                else:
                    b = boundary_at.get(end, Boundary(3, "line_fallback"))
                    boundary_cost = TIER_PENALTY.get(b.tier, 1.5)
                if cuts_inside_small_function[end]:
                    boundary_cost += 4.0
                if lc > max_lines:
                    boundary_cost += ((lc / max_lines) - 1.0) ** 2 * 10.0
                cost = dp[start] + size_cost + boundary_cost + 0.025
                if cost < dp[end]:
                    dp[end] = cost
                    prev_idx[end] = start
        if prev_idx[n] < 0:
            raise RuntimeError("Could not partition source within configured budgets.")
        ranges = []
        cursor = n
        while cursor > 0:
            start = prev_idx[cursor]
            if start < 0 or start >= cursor:
                raise RuntimeError("Partition reconstruction failed.")
            ranges.append((start, cursor))
            cursor = start
        ranges.reverse()

    result: list[tuple[int, int, str, str]] = []
    for i, (start, end) in enumerate(ranges):
        cut_before = "file_start" if i == 0 else boundary_at.get(start, Boundary(3, "line_fallback")).kind
        cut_after = "file_end" if i == len(ranges) - 1 else boundary_at.get(end, Boundary(3, "line_fallback")).kind
        result.append((start, end, cut_before, cut_after))
    return result


def _safe_filename(name: str, max_len: int = 64) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._") or "source"
    return cleaned[:max_len]


def _scope_names_for_line(scopes: list[dict[str, Any]], line: int) -> list[str]:
    active = [s for s in scopes if s["start_line"] <= line <= s["end_line"]]
    active.sort(key=lambda s: (s["start_line"], -s["end_line"]))
    return [s["name"] for s in active]


def _symbols_for_part(symbols: list[Symbol], start_line: int, end_line: int) -> list[Symbol]:
    return [s for s in symbols if not (s.end_line < start_line or s.start_line > end_line)]


def _render_context(part: Part, analysis: Analysis, symbols: list[Symbol], imports: list[str],
                    atoms: list[Atom], context_lines: int, source_lines: list[str],
                    source_rel: str, source_sha: str) -> str:
    """Render a concise part note; global imports and constructor hints live in README_AI.md."""
    declaration_kinds = {"class", "function", "async_function"}
    related = [
        symbol for symbol in _symbols_for_part(symbols, part.start_line, part.end_line)
        if symbol.kind in declaration_kinds
    ]
    lines = [
        f"# Part context — {source_rel}", "",
        f"- Source SHA-256: `{source_sha}`",
        f"- Part: `{part.number}` — lines `{part.start_line}:{part.start_col}` to `{part.end_line}:{part.end_col}`",
        f"- Parser: `{analysis.parser}`; source status: `{analysis.parse_status}`",
        f"- Boundary: `{part.cut_before}` → `{part.cut_after}`",
        f"- Standalone syntax: `{part.standalone_syntax}`",
        f"- Approx. tokens: `{part.est_tokens}` (heuristic only)",
        "", "## Enclosing scope",
    ]
    lines.extend([f"- `{scope}`" for scope in part.enclosing_scopes] or ["- Top-level / no known enclosing scope"])
    lines.extend(["", "## Declarations overlapping this part"])
    if related:
        for symbol in related:
            signature = " ".join(symbol.signature.split())
            if len(signature) > 220:
                signature = signature[:217] + "..."
            lines.append(f"- **{symbol.qualified_name}** ({symbol.kind}, L{symbol.start_line}–L{symbol.end_line})")
            if signature:
                lines.append(f"  - Signature: `{signature}`")
            if symbol.calls:
                values = symbol.calls[:12]
                suffix = f" (+{len(symbol.calls) - len(values)} more)" if len(symbol.calls) > len(values) else ""
                lines.append("  - Calls: " + ", ".join(f"`{value}`" for value in values) + suffix)
            if symbol.called_by:
                values = symbol.called_by[:12]
                suffix = f" (+{len(symbol.called_by) - len(values)} more)" if len(symbol.called_by) > len(values) else ""
                lines.append("  - Called by: " + ", ".join(f"`{value}`" for value in values) + suffix)
    else:
        lines.append("- No declaration starts in this fragment; use the enclosing scope and INDEX.md symbol map.")
    declarations = [symbol for symbol in symbols if symbol.kind in declaration_kinds]
    before = [symbol for symbol in declarations if symbol.end_line < part.start_line]
    after = [symbol for symbol in declarations if symbol.start_line > part.end_line]
    lines.extend([
        "", "## Nearby declarations",
        "- Previous: " + (f"`{before[-1].qualified_name}` (L{before[-1].start_line}–L{before[-1].end_line})" if before else "none"),
        "- Next: " + (f"`{after[0].qualified_name}` (L{after[0].start_line}–L{after[0].end_line})" if after else "none"),
    ])
    if context_lines > 0:
        prev_start = max(1, part.start_line - context_lines)
        prev_end = max(0, part.start_line - 1)
        next_start = min(len(source_lines) + 1, part.end_line + 1)
        next_end = min(len(source_lines), part.end_line + context_lines)
        if prev_end >= prev_start:
            lines.extend(["", f"### Before — source lines {prev_start}–{prev_end}", "```text"])
            lines.extend(line.rstrip("\r\n") for line in source_lines[prev_start - 1:prev_end])
            lines.append("```")
        if next_end >= next_start:
            lines.extend(["", f"### After — source lines {next_start}–{next_end}", "```text"])
            lines.extend(line.rstrip("\r\n") for line in source_lines[next_start - 1:next_end])
            lines.append("```")
        # A single physical line can be split by byte limits. Include bounded
        # character context for that case, where line overlap cannot help.
        char_window = max(160, context_lines * 16)
        if 1 <= part.start_line <= len(source_lines) and part.start_col > 1:
            original = source_lines[part.start_line - 1].rstrip("\r\n")
            prefix = original[max(0, part.start_col - 1 - char_window):part.start_col - 1]
            if prefix:
                lines.extend(["", f"### Same-line prefix — L{part.start_line}", "```text", prefix, "```"])
        if 1 <= part.end_line <= len(source_lines):
            original = source_lines[part.end_line - 1].rstrip("\r\n")
            offset = max(0, part.end_col - 1)
            suffix = original[offset:offset + char_window]
            if suffix:
                lines.extend(["", f"### Same-line suffix — L{part.end_line}", "```text", suffix, "```"])
    if analysis.warnings:
        lines.extend(["", "## Parser and safety warnings"])
        lines.extend([f"- {warning}" for warning in analysis.warnings])
    lines.extend(["", "- Advisory context only; the numbered source part is authoritative.", ""])
    return "\n".join(lines)



def _read_text_limited(path: Path, max_bytes: int = MAX_MANIFEST_BYTES) -> str:
    """Read bounded UTF-8 metadata without trusting a prior stat() result."""
    with path.open("rb") as handle:
        payload = handle.read(max_bytes + 1)
    if len(payload) > max_bytes:
        raise RuntimeError(f"{path.name} exceeds the {max_bytes // (1024 * 1024)} MiB safety limit.")
    return payload.decode("utf-8")


def _load_json(path: Path) -> Optional[dict[str, Any]]:
    try:
        obj = json.loads(_read_text_limited(path))
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError, UnicodeError, RuntimeError):
        return None


def _is_root_owned(root: Path) -> bool:
    marker = _load_json(root / ROOT_MARKER)
    return bool(marker and marker.get("tool_id") == TOOL_ID and marker.get("marker_version") == 1)


def _write_optional_gitignore(root: Path) -> None:
    """Create a small optional Git ignore rule without overwriting user policy."""
    path = root / ".gitignore"
    content = (
        "# Generated by Riri Splitter. Optional Git ignore policy.\n"
        "*_part/\n"
        "# Legacy Riri output folders\n"
        "*.parts/\n"
    )
    try:
        with path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        print(f"[GIT] Created optional ignore rules: {path}")
    except FileExistsError:
        print(f"[GIT] Existing .gitignore preserved (not overwritten): {path}")
    except OSError as exc:
        print(f"[WARN] Could not create optional .gitignore: {path} ({exc})")


def _ensure_output_root(root: Path) -> None:
    """Prepare the exact output directory selected by the user.

    Existing files are allowed and are never claimed as Riri output. Riri
    writes only into source-specific *_part directories; those destinations
    must be new or verifiably Riri-owned. Clean likewise removes only verified
    Riri-owned part directories. A conflicting ownership-marker filename is
    never overwritten.
    """
    if root.exists() and not root.is_dir():
        raise RuntimeError(f"Output path exists and is not a directory: {root}")
    root.mkdir(parents=True, exist_ok=True)
    marker_path = root / ROOT_MARKER
    if marker_path.exists() and not _is_root_owned(root):
        raise RuntimeError(f"Refusing to overwrite an unrecognized output ownership marker: {marker_path}")
    if not _is_root_owned(root):
        marker = {"tool_id": TOOL_ID, "marker_version": 1, "tool_version": TOOL_VERSION, "created_at": utc_now()}
        _atomic_write(marker_path, (json.dumps(marker, indent=2) + "\n").encode("utf-8"))


def _rmtree_writable(path: Path) -> None:
    def repair_and_retry(func, name, exc_info):
        try:
            os.chmod(name, stat.S_IWRITE | stat.S_IREAD)
            func(name)
        except OSError:
            raise exc_info[1]
    shutil.rmtree(path, onerror=repair_and_retry)


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_write_new(path: Path, data: bytes) -> None:
    """Create a new file without replacing an existing user file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(str(path), flags, 0o666)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _owned_part_dir(path: Path) -> bool:
    if not path.is_dir() or path.is_symlink() or _is_junction(path):
        return False
    try:
        manifest = load_part_manifest(path)
    except (OSError, ValueError, RuntimeError):
        return False
    return bool(manifest and manifest.get("tool_id") == TOOL_ID and manifest.get("manifest_version") == 1)


def _owned_directory_has_manual_changes(dest: Path) -> tuple[bool, list[str]]:
    if _contains_reparse_point(dest):
        return True, ["contains a symbolic link or junction"]
    try:
        manifest = load_part_manifest(dest)
    except (OSError, ValueError, RuntimeError):
        return True, ["missing or invalid ownership metadata"]
    extended = manifest.get("extended_output", True) is True
    legacy_compact = manifest.get("_legacy_embedded_metadata") is True
    expected = {INDEX_MD}
    if extended:
        expected.update({SOURCE_MANIFEST, README_AI})
    elif not legacy_compact:
        expected.add(COMPACT_METADATA)
    if _has_symbol_index(manifest):
        expected.add(SYMBOL_INDEX)
    changed: list[str] = []
    for item in manifest.get("parts", []):
        try:
            fname = _safe_manifest_filename(item.get("filename"))
            expected.add(fname)
            fp = dest / fname
            if not fp.is_file() or fp.is_symlink() or _is_junction(fp) or sha256_file(fp) != item.get("sha256"):
                changed.append(fname)
            if extended:
                cname = _safe_manifest_filename(item.get("context_filename"))
                expected.add(cname)
                cp = dest / cname
                if not cp.is_file() or cp.is_symlink() or _is_junction(cp) or sha256_file(cp) != item.get("context_sha256"):
                    changed.append(cname)
        except (RuntimeError, OSError):
            return True, ["unsafe manifest path or unreadable generated file"]
    try:
        if _read_text_limited(dest / INDEX_MD) != _render_index_for_manifest(manifest):
            changed.append(INDEX_MD)
        if not _verify_symbol_index(dest, manifest):
            changed.append(SYMBOL_INDEX)
        if not extended and not legacy_compact:
            if _read_text_limited(dest / COMPACT_METADATA) != _compact_metadata_text(manifest):
                changed.append(COMPACT_METADATA)
        if extended and _read_text_limited(dest / README_AI) != render_ai_readme(manifest):
            changed.append(README_AI)
    except (OSError, UnicodeError, RuntimeError):
        changed.append("generated-index-or-metadata-missing")
    extras = sorted({p.name for p in dest.iterdir()} - expected)
    changed.extend(f"extra:{x}" for x in extras)
    return bool(changed), changed

def _part_dir_cache_valid(part_dir: Path, source_sha: str, config_sig: str) -> bool:
    try:
        manifest = load_part_manifest(part_dir)
    except (OSError, ValueError, RuntimeError):
        return False
    if manifest.get("source_sha256") != source_sha or manifest.get("config_signature") != config_sig:
        return False
    parts = manifest.get("parts")
    if not isinstance(parts, list) or not parts:
        return False
    extended = manifest.get("extended_output", True) is True
    legacy_compact = manifest.get("_legacy_embedded_metadata") is True
    for item in parts:
        if not isinstance(item, dict):
            return False
        try:
            part_path = part_dir / _safe_manifest_filename(item.get("filename"))
            if not part_path.is_file() or part_path.is_symlink() or _is_junction(part_path) or sha256_file(part_path) != item.get("sha256"):
                return False
            if extended:
                context_path = part_dir / _safe_manifest_filename(item.get("context_filename"))
                if not context_path.is_file() or context_path.is_symlink() or _is_junction(context_path) or sha256_file(context_path) != item.get("context_sha256"):
                    return False
        except (RuntimeError, OSError):
            return False
    try:
        if _read_text_limited(part_dir / INDEX_MD) != _render_index_for_manifest(manifest):
            return False
        if not _verify_symbol_index(part_dir, manifest):
            return False
        if extended:
            if _read_text_limited(part_dir / README_AI) != render_ai_readme(manifest):
                return False
        elif not legacy_compact:
            if _read_text_limited(part_dir / COMPACT_METADATA) != _compact_metadata_text(manifest):
                return False
    except (OSError, UnicodeError, RuntimeError):
        return False
    return True

def _remove_stale_owned_parts(part_dir: Path) -> str:
    """Remove stale generated output only when all contents are recognizably ours and unchanged."""
    if not part_dir.exists():
        return ""
    if not _owned_part_dir(part_dir):
        return "Existing output directory is not verifiably tool-owned; left untouched."
    try:
        manifest = load_part_manifest(part_dir)
    except (OSError, ValueError, RuntimeError):
        return "Existing output metadata is invalid; output left untouched."
    extended = manifest.get("extended_output", True) is True
    legacy_compact = manifest.get("_legacy_embedded_metadata") is True
    expected = {INDEX_MD}
    if extended:
        expected.update({SOURCE_MANIFEST, README_AI})
    elif not legacy_compact:
        expected.add(COMPACT_METADATA)
    if _has_symbol_index(manifest):
        expected.add(SYMBOL_INDEX)
    for item in manifest.get("parts", []):
        try:
            fname = _safe_manifest_filename(item.get("filename"))
            expected.add(fname)
            part_path = part_dir / fname
            if not part_path.is_file() or part_path.is_symlink() or _is_junction(part_path) or sha256_file(part_path) != item.get("sha256"):
                return "Old parts contain user edits or missing files; stale output left untouched."
            if extended:
                cname = _safe_manifest_filename(item.get("context_filename"))
                expected.add(cname)
                context_path = part_dir / cname
                if not context_path.is_file() or context_path.is_symlink() or _is_junction(context_path) or sha256_file(context_path) != item.get("context_sha256"):
                    return "Old context sidecars contain user edits or missing files; stale output left untouched."
        except (RuntimeError, OSError):
            return "Manifest contains unsafe names or unreadable files; output left untouched."
    try:
        if _read_text_limited(part_dir / INDEX_MD) != _render_index_for_manifest(manifest):
            return "Generated index was manually changed; stale output left untouched."
        if not _verify_symbol_index(part_dir, manifest):
            return "Generated symbol map was manually changed; stale output left untouched."
        if not extended and not legacy_compact:
            if _read_text_limited(part_dir / COMPACT_METADATA) != _compact_metadata_text(manifest):
                return "Compact machine metadata was manually changed; stale output left untouched."
        if extended and _read_text_limited(part_dir / README_AI) != render_ai_readme(manifest):
            return "AI README was manually changed; stale output left untouched."
    except (OSError, UnicodeError, RuntimeError):
        return "Generated index/metadata is missing or unreadable; stale output left untouched."
    actual = {p.name for p in part_dir.iterdir()}
    if actual != expected:
        return "Output directory contains additional user files; stale output left untouched."
    try:
        _rmtree_writable(part_dir)
        return "Removed unchanged stale tool-generated parts."
    except OSError as exc:
        return f"Could not remove stale output: {exc}"

def split_one(source: Path, output_root: Path, input_root: Path, args: argparse.Namespace,
              progress: Optional[Callable[[str], None]] = None) -> dict[str, Any]:
    def report(message: str) -> None:
        if progress:
            progress(message)

    report("Reading source bytes.")
    try:
        size = source.stat().st_size
        if args.max_file_mb > 0 and size > args.max_file_mb * 1024 * 1024:
            return {"status": "skipped", "source": str(source), "reason": f"file exceeds --max-file-mb ({size} bytes)"}
        raw = source.read_bytes()
    except OSError as exc:
        return {"status": "error", "source": str(source), "reason": f"read failed: {exc}"}
    report("Checking file type and decoding source text.")
    if _is_binary(raw):
        return {"status": "skipped", "source": str(source), "reason": "binary file"}
    if _looks_sensitive(source) and not args.include_sensitive:
        return {"status": "skipped", "source": str(source), "reason": "sensitive filename (use --include-sensitive to opt in)"}
    try:
        codec, bom, text = detect_encoding(raw, source, args.encoding)
    except ValueError as exc:
        return {"status": "skipped", "source": str(source), "reason": str(exc)}
    report("Counting physical lines and estimating tokens.")
    lines = physical_lines(text)
    total_lines = len(lines)
    total_bytes = len(raw)
    total_tokens = rough_tokens(text)
    part_dir = _source_part_dir(
        output_root, source, input_root,
        group_parts=bool(getattr(args, "group_parts", False)),
        duplicate_part_sources=getattr(args, "duplicate_part_sources", None),
    )
    if not text:
        stale_note = _remove_stale_owned_parts(part_dir)
        return {"status": "kept", "source": str(source), "reason": "empty file" + (f"; {stale_note}" if stale_note else "")}
    if total_lines < args.threshold_lines and total_bytes < args.threshold_bytes and total_tokens <= args.max_tokens:
        stale_note = _remove_stale_owned_parts(part_dir)
        return {"status": "kept", "source": str(source), "reason": "below split thresholds" + (f"; {stale_note}" if stale_note else "")}

    report("Checking source hash and output cache.")
    source_sha = sha256_bytes(raw)
    extended_output = not getattr(args, "compact_output", False)
    config = {
        "tool_version": TOOL_VERSION, "max_lines": args.max_lines, "max_bytes": args.max_bytes,
        "max_tokens": args.max_tokens, "target_parts": getattr(args, "target_parts", None),
        "context_lines": args.context_lines, "extended_output": extended_output,
        "encoding": codec, "parser_mode": "auto-v1",
    }
    config_sig = sha256_bytes(json.dumps(config, sort_keys=True).encode("utf-8"))
    if _part_dir_cache_valid(part_dir, source_sha, config_sig) and not args.force:
        return {"status": "cached", "source": str(source), "parts": len(load_part_manifest(part_dir).get("parts", [])), "output": str(part_dir)}

    report("Parsing source structure.")
    analysis = analyse_source(text, source)
    report("Building split atoms.")
    atoms = make_atoms(text, codec, bom, args.max_bytes, args.max_tokens, lines=lines)
    report(f"Planning parts from {len(atoms):,} atoms.")
    ranges = make_partition(atoms, analysis, args.max_lines, args.max_bytes, args.max_tokens,
                            target_parts=getattr(args, "target_parts", None), progress=progress)
    if len(ranges) <= 1:
        # A file can remain whole when one complete semantic unit fits within
        # the explicitly documented line tolerance and hard byte/token budgets.
        stale_note = _remove_stale_owned_parts(part_dir)
        if total_lines > args.max_lines:
            reason = (
                f"Kept whole as one structural unit at {total_lines} lines "
                f"({total_lines - args.max_lines} above the {args.max_lines}-line target; "
                f"maximum semantic allowance is {SEMANTIC_LINE_OVERSHOOT_PERCENT}%)."
            )
        else:
            reason = "Fits configured part budgets; source remains whole."
        return {"status": "kept", "source": str(source), "reason": reason + (f"; {stale_note}" if stale_note else "")}

    source_rel = str(source.resolve().relative_to(input_root.resolve())) if source.resolve().is_relative_to(input_root.resolve()) else source.name
    source_lines = lines
    secret_count = _secret_warning_count(text)
    part_dir.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=part_dir.name + ".tmp-", dir=str(part_dir.parent)))
    parts: list[Part] = []
    manifest_parts: list[dict[str, Any]] = []
    try:
        report(f"Writing {len(ranges):,} part(s).")
        for part_no, (a0, a1, cut_before, cut_after) in enumerate(ranges, 1):
            report(f"Writing part {part_no:,}/{len(ranges):,}.")
            subset = atoms[a0:a1]
            data = b"".join(a.data for a in subset)
            start_atom, end_atom = subset[0], subset[-1]
            start_line, start_col = start_atom.line_start, start_atom.col_start
            end_line, end_col = end_atom.line_end, end_atom.col_end
            rel_part = f"{_safe_filename(source.stem, 56)}_part_{part_no:03d}_L{start_line}-L{end_line}{source.suffix}"
            ctx_name = f"{_safe_filename(source.stem, 56)}_part_{part_no:03d}.context.md" if extended_output else ""
            symbols_here = [s.qualified_name for s in _symbols_for_part(analysis.symbols, start_line, end_line)]
            scopes_here = _scope_names_for_line(analysis.scopes, start_line)
            byte_start = start_atom.source_byte_start
            byte_end = end_atom.source_byte_end
            line_count = end_line - start_line + 1
            standalone_syntax = "not_checked"
            if source.suffix.lower() in {".py", ".pyi"}:
                try:
                    syntax_bytes = data
                    if part_no == 1 and bom and syntax_bytes.startswith(bom):
                        syntax_bytes = syntax_bytes[len(bom):]
                    part_text = syntax_bytes.decode(codec, errors="strict")
                    ast.parse(part_text)
                    standalone_syntax = "valid_python_unit"
                except (SyntaxError, UnicodeError):
                    standalone_syntax = "fragment_or_incomplete_unit"
            part = Part(part_no, rel_part, ctx_name, start_line, end_line, start_col, end_col,
                        byte_start, byte_end, line_count, len(data), rough_tokens("".join(a.text for a in subset)),
                        cut_before, cut_after, scopes_here, symbols_here, sha256_bytes(data), "", standalone_syntax)
            _atomic_write(stage / rel_part, data)
            if extended_output:
                context = _render_context(part, analysis, analysis.symbols, analysis.imports, atoms,
                                          args.context_lines, source_lines, source_rel, source_sha)
                context_bytes = context.encode("utf-8")
                part.context_sha256 = sha256_bytes(context_bytes)
                _atomic_write(stage / ctx_name, context_bytes)
            parts.append(part)
            manifest_parts.append(asdict(part))

        # Verify each staged part incrementally against the original source. Do
        # not concatenate all output files into another whole-file RAM buffer.
        report("Verifying byte-exact reconstruction.")
        reconstruction_digest = hashlib.sha256()
        reconstructed_bytes = 0
        for part in parts:
            with (stage / part.filename).open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    expected = raw[reconstructed_bytes:reconstructed_bytes + len(chunk)]
                    if chunk != expected:
                        raise RuntimeError("Pre-publish reconstruction check failed: output bytes differ from source.")
                    reconstruction_digest.update(chunk)
                    reconstructed_bytes += len(chunk)
        if reconstructed_bytes != len(raw):
            raise RuntimeError("Pre-publish reconstruction check failed: output length differs from source.")
        reconstruction_sha256 = reconstruction_digest.hexdigest()

        warnings = list(analysis.warnings)
        if secret_count:
            warnings.append(f"Potential secret-like literals detected ({secret_count} pattern matches). Output duplicates source content; review before sharing or committing.")
        for p in parts:
            if p.cut_before in {"line_fallback", "inside_line_fallback"} or p.cut_after in {"line_fallback", "inside_line_fallback"}:
                warnings.append(f"Part {p.number} uses a forced fallback cut; treat it as a source fragment, not a standalone compilation unit.")
            if p.line_count > args.max_lines:
                over = p.line_count - args.max_lines
                warnings.append(
                    f"Part {p.number} keeps a complete structural span at {p.line_count} lines "
                    f"({over} above the {args.max_lines}-line target; within the "
                    f"{SEMANTIC_LINE_OVERSHOOT_PERCENT}% semantic allowance). Byte and token limits remain enforced."
                )
        manifest = {
            "tool_id": TOOL_ID,
            "manifest_version": 1,
            "tool_version": TOOL_VERSION,
            "extended_output": extended_output,
            "created_at": utc_now(),
            "source_relative_path": source_rel,
            "source_name": source.name,
            "source_sha256": source_sha,
            "source_bytes": total_bytes,
            "source_lines": total_lines,
            "source_estimated_tokens": total_tokens,
            "encoding": codec,
            "bom_hex": bom.hex(),
            "newline_types": {"CRLF": text.count("\r\n"), "LF_only": text.count("\n") - text.count("\r\n"), "CR_only": text.count("\r") - text.count("\r\n")},
            "parser": analysis.parser,
            "parse_status": analysis.parse_status,
            "parse_message": analysis.parse_message,
            "config": config,
            "config_signature": config_sig,
            "symbol_index": True,
            "imports": analysis.imports,
            "symbols": [asdict(s) for s in analysis.symbols],
            "scopes": analysis.scopes,
            "headings": analysis.headings,
            "warnings": sorted(set(warnings)),
            "parts": manifest_parts,
            "reconstruction_sha256": reconstruction_sha256,
            "reconstruction_verified": True,
        }
        index = render_source_index(manifest) if extended_output else render_compact_source_index(manifest)
        _atomic_write(stage / INDEX_MD, index.encode("utf-8"))
        _atomic_write(stage / SYMBOL_INDEX, render_symbol_index(manifest).encode("utf-8"))
        if extended_output:
            _atomic_write(stage / SOURCE_MANIFEST, (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
            ai_readme = render_ai_readme(manifest)
            _atomic_write(stage / README_AI, ai_readme.encode("utf-8"))
        else:
            _atomic_write(stage / COMPACT_METADATA, _compact_metadata_text(manifest).encode("utf-8"))
        report("Publishing verified output directory.")
        _replace_owned_directory(stage, part_dir, args.force)
    except Exception:
        try:
            shutil.rmtree(stage, ignore_errors=True)
        except Exception:
            pass
        raise
    return {"status": "split", "source": str(source), "parts": len(parts), "output": str(part_dir),
            "lines": total_lines, "bytes": total_bytes, "estimated_tokens": total_tokens,
            "parser": analysis.parser, "parse_status": analysis.parse_status,
            "warnings": sorted(set(warnings))}


def _render_legacy_symbol_jump_map(manifest: dict[str, Any]) -> list[str]:
    """Create a full declaration map and a concise index of symbols crossing part boundaries."""
    parts = manifest.get("parts", [])
    symbols = [
        item for item in manifest.get("symbols", [])
        if item.get("kind") in {"class", "function", "async_function"}
    ]
    rows: list[tuple[int, str, int, str, list[dict[str, Any]]]] = []
    for symbol in symbols:
        start_line = int(symbol.get("start_line", 0))
        end_line = int(symbol.get("end_line", start_line))
        kind = str(symbol.get("kind", ""))
        if kind == "class":
            matching = [
                part for part in parts
                if int(part.get("start_line", 0)) <= start_line <= int(part.get("end_line", 0))
            ]
        else:
            matching = [
                part for part in parts
                if not (int(part.get("end_line", 0)) < start_line or int(part.get("start_line", 0)) > end_line)
            ]
        if matching:
            rows.append((start_line, str(symbol.get("qualified_name") or symbol.get("name") or "?"),
                         end_line, kind, matching))
    rows.sort(key=lambda item: (item[0], item[1]))
    lines = [
        "", "## Symbol jump map", "",
        "Search for a class or function name, then open its linked source part. "
        "Functions spanning boundaries link to every affected part.", "",
        "| Symbol | Original lines | Part(s) |",
        "|---|---:|---|",
    ]
    for start_line, name, end_line, _kind, matching in rows:
        links = ", ".join(f"[P{int(part['number']):03d}]({part['filename']})" for part in matching)
        lines.append(f"| `{name}` | L{start_line}–L{end_line} | {links} |")
    if not rows:
        lines.append("| No class/function declarations | — | — |")
    cross = [row for row in rows if row[3] != "class" and len(row[4]) > 1]
    lines.extend(["", "## Cross-part symbols", ""])
    if cross:
        lines.extend(["| Symbol | Original lines | Parts |", "|---|---:|---|"])
        for start_line, name, end_line, _kind, matching in cross:
            links = ", ".join(f"[P{int(part['number']):03d}]({part['filename']})" for part in matching)
            lines.append(f"| `{name}` | L{start_line}–L{end_line} | {links} |")
    else:
        lines.append("- No function spans more than one part.")
    return lines


def render_source_index(manifest: dict[str, Any]) -> str:
    lines = [
        f"# Split index — {manifest['source_name']}", "",
        f"- Source: `{manifest['source_relative_path']}`",
        f"- SHA-256: `{manifest['source_sha256']}`",
        f"- Original: {manifest['source_lines']} lines, {manifest['source_bytes']} bytes, ~{manifest['source_estimated_tokens']} estimated tokens",
        f"- Parser: `{manifest['parser']}`; status: `{manifest['parse_status']}`",
        f"- Encoding: `{manifest['encoding']}`; BOM: `{manifest['bom_hex'] or 'none'}`",
        "", "## Parts", "",
        "| Part | Source file | Original lines / columns | Bytes | Est. tokens | SHA-256 | Cut before | Cut after | Syntax | Context |",
        "|---:|---|---|---:|---:|---|---|---|---|---|",
    ]
    for part in manifest["parts"]:
        context = f"[context]({part['context_filename']})" if manifest.get("extended_output", True) else "—"
        lines.append(
            f"| {part['number']:03d} | [{part['filename']}]({part['filename']}) "
            f"| L{part['start_line']}:{part['start_col']}–L{part['end_line']}:{part['end_col']} "
            f"| {part['raw_bytes']} | {part['est_tokens']} | `{part['sha256']}` "
            f"| `{part['cut_before']}` | `{part['cut_after']}` | `{part.get('standalone_syntax', 'not_checked')}` | {context} |"
        )
    lines.extend(_render_symbol_jump_map(manifest))
    lines.extend(["", "## Warnings", ""])
    lines.extend([f"- {warning}" for warning in manifest.get("warnings", [])] or ["- None"])
    lines.extend([
        "", "## Integrity", "",
        f"- Reconstruction verified before publication: `{manifest['reconstruction_verified']}`",
        f"- Reconstructed SHA-256: `{manifest['reconstruction_sha256']}`",
        "", "Source part files contain exact source bytes only. Context sidecars are advisory and must not be merged into source.", "",
    ])
    return "\n".join(lines)


COMPACT_MANIFEST_START = "<!-- RIRI_COMPACT_MANIFEST"
COMPACT_MANIFEST_END = "RIRI_COMPACT_MANIFEST_END -->"




def _render_symbol_jump_map(manifest: dict[str, Any]) -> list[str]:
    """Create a source declaration map with correct full-span links."""
    parts = manifest.get("parts", [])
    symbols = [
        item for item in manifest.get("symbols", [])
        if item.get("kind") in {"class", "function", "async_function"}
    ]
    rows: list[tuple[int, str, int, str, list[dict[str, Any]]]] = []
    for symbol in symbols:
        start_line = int(symbol.get("start_line", 0))
        end_line = int(symbol.get("end_line", start_line))
        kind = str(symbol.get("kind", ""))
        matching = [
            part for part in parts
            if not (
                int(part.get("end_line", 0)) < start_line
                or int(part.get("start_line", 0)) > end_line
            )
        ]
        if matching:
            rows.append((start_line, str(symbol.get("qualified_name") or symbol.get("name") or "?"),
                         end_line, kind, matching))
    rows.sort(key=lambda item: (item[0], item[1]))
    lines = [
        "", "## Symbol jump map", "",
        "Search a class or function and open its linked source part(s).",
        "", "| Symbol | Original lines | Part(s) |", "|---|---:|---|",
    ]
    for start_line, name, end_line, _kind, matching in rows:
        links = ", ".join(f"[P{int(part['number']):03d}]({part['filename']})" for part in matching)
        lines.append(f"| {name} | L{start_line}-L{end_line} | {links} |")
    if not rows:
        lines.append("| No class/function declarations | - | - |")
    cross = [row for row in rows if row[3] != "class" and len(row[4]) > 1]
    lines.extend(["", "## Cross-part symbols", ""])
    if cross:
        lines.extend(["| Symbol | Original lines | Parts |", "|---|---:|---|"])
        for start_line, name, end_line, _kind, matching in cross:
            links = ", ".join(f"[P{int(part['number']):03d}]({part['filename']})" for part in matching)
            lines.append(f"| {name} | L{start_line}-L{end_line} | {links} |")
    else:
        lines.append("- No function spans more than one part.")
    return lines


def render_symbol_index(manifest: dict[str, Any]) -> str:
    lines = [f"# Symbol map — {manifest['source_name']}", "",
             "Search a class or function and open the linked source part(s).", ""]
    lines.extend(_render_symbol_jump_map(manifest))
    return "\n".join(lines) + "\n"


def render_source_index(manifest: dict[str, Any]) -> str:
    lines = [
        f"# Split index — {manifest['source_name']}", "",
        f"- Source: {manifest['source_relative_path']}",
        f"- SHA-256: {manifest['source_sha256']}",
        f"- Original: {manifest['source_lines']} lines, {manifest['source_bytes']} bytes, ~{manifest['source_estimated_tokens']} estimated tokens",
        f"- Parser: {manifest['parser']}; status: {manifest['parse_status']}",
        f"- Encoding: {manifest['encoding']}; BOM: {manifest['bom_hex'] or 'none'}",
        "", "## Parts", "",
        "| Part | Source file | Original lines / columns | Bytes | Est. tokens | SHA-256 | Cut before | Cut after | Syntax | Context |",
        "|---:|---|---|---:|---:|---|---|---|---|---|",
    ]
    for part in manifest["parts"]:
        context = f"[context]({part['context_filename']})" if manifest.get("extended_output", True) else "-"
        lines.append(
            f"| {part['number']:03d} | [P{part['number']:03d}]({part['filename']}) "
            f"| L{part['start_line']}:{part['start_col']}-L{part['end_line']}:{part['end_col']} "
            f"| {part['raw_bytes']} | {part['est_tokens']} | {part['sha256']} "
            f"| {part['cut_before']} | {part['cut_after']} | {part.get('standalone_syntax', 'not_checked')} | {context} |"
        )
    if manifest.get("symbol_index") is True:
        lines.extend(["", f"- Symbol map: [{SYMBOL_INDEX}]({SYMBOL_INDEX})"])
    else:
        lines.extend(_render_symbol_jump_map(manifest))
    warnings = manifest.get("warnings", [])
    if warnings:
        lines.extend(["", "## Warnings", ""])
        lines.extend(f"- {warning}" for warning in warnings)
    lines.extend([
        "", "## Integrity", "",
        f"- Reconstruction verified before publication: {manifest['reconstruction_verified']}",
        f"- Reconstructed SHA-256: {manifest['reconstruction_sha256']}",
        "", "Source part files contain exact source bytes only. Context sidecars are advisory.", "",
    ])
    return "\n".join(lines)


COMPACT_MANIFEST_START = "<!-- RIRI_COMPACT_MANIFEST"
COMPACT_MANIFEST_END = "RIRI_COMPACT_MANIFEST_END -->"


def _compact_manifest_data(manifest: dict[str, Any]) -> dict[str, Any]:
    """Minimal machine state; intentionally separate from human-facing navigation."""
    minimal = {
        key: manifest[key]
        for key in (
            "tool_id", "manifest_version", "tool_version", "extended_output",
            "created_at", "source_relative_path", "source_name", "source_sha256",
            "source_bytes", "source_lines", "source_estimated_tokens", "encoding",
            "bom_hex", "newline_types", "parser", "parse_status", "parse_message",
            "config", "config_signature", "warnings", "reconstruction_sha256",
            "reconstruction_verified", "symbol_index",
        ) if key in manifest
    }
    minimal["symbols"] = [
        {key: symbol.get(key) for key in ("name", "qualified_name", "kind", "start_line", "end_line")}
        for symbol in manifest.get("symbols", [])
        if symbol.get("kind") in {"class", "function", "async_function"}
    ]
    minimal["parts"] = [
        {key: part.get(key) for key in (
            "number", "filename", "start_line", "end_line", "start_col", "end_col",
            "start_byte", "end_byte", "line_count", "raw_bytes", "est_tokens",
            "cut_before", "cut_after", "sha256", "context_filename", "context_sha256",
        )} for part in manifest["parts"]
    ]
    return minimal


def _compact_metadata_text(manifest: dict[str, Any]) -> str:
    return json.dumps(_compact_manifest_data(manifest), ensure_ascii=False, indent=2) + "\n"


def render_compact_source_index(manifest: dict[str, Any]) -> str:
    """Human-only Compact index; machine state is stored separately."""
    tick = chr(96)
    source_name = manifest["source_name"]
    source_path = manifest["source_relative_path"]
    source_sha = manifest["source_sha256"]
    source_lines = manifest["source_lines"]
    source_bytes = manifest["source_bytes"]
    source_tokens = manifest["source_estimated_tokens"]
    parser = manifest["parser"]
    parse_status = manifest["parse_status"]
    lines = [
        f"# Split index — {source_name}", "",
        f"- Source: {tick}{source_path}{tick}",
        f"- Source SHA-256: {tick}{source_sha}{tick}",
        f"- Original: {source_lines} lines, {source_bytes} bytes, ~{source_tokens} estimated tokens",
        f"- Parser: {tick}{parser}{tick}; status: {tick}{parse_status}{tick}",
        "", "## Parts", "",
        "| Part | File | Original lines | Lines | Bytes | Est. tokens | SHA-256 |",
        "|---:|---|---:|---:|---:|---:|---|",
    ]
    for part in manifest["parts"]:
        number = int(part["number"])
        filename = part["filename"]
        start_line = part["start_line"]
        end_line = part["end_line"]
        line_count = part["line_count"]
        raw_bytes = part["raw_bytes"]
        est_tokens = part["est_tokens"]
        digest = part["sha256"]
        lines.append(
            f"| {number:03d} | [P{number:03d}]({filename}) | L{start_line}-L{end_line} | {line_count} "
            f"| {raw_bytes} | {est_tokens} | {tick}{digest}{tick} |"
        )
    if manifest.get("symbol_index") is True:
        lines.extend(["", f"- Symbol map: [{SYMBOL_INDEX}]({SYMBOL_INDEX})"])
    else:
        lines.extend(_render_symbol_jump_map(manifest))
    warnings = manifest.get("warnings", [])
    if warnings:
        lines.extend(["", "## Warnings", ""])
        lines.extend(f"- {warning}" for warning in warnings)
    verified = manifest["reconstruction_verified"]
    digest = manifest["reconstruction_sha256"]
    lines.extend(["", "## Integrity",
                  f"- Reconstruction verified: {tick}{verified}{tick}",
                  f"- Reconstructed SHA-256: {tick}{digest}{tick}", ""])
    return "\n".join(lines)


def render_compact_source_index_legacy(manifest: dict[str, Any]) -> str:
    """Render the pre-external-metadata Compact index for backward compatibility."""
    return     """Render a compact V1-inspired symbol index with embedded integrity metadata."""
    tick = chr(96)
    lines = [
        f"# Split index — {manifest['source_name']}", "",
        f"- Source: {tick}{manifest['source_relative_path']}{tick}",
        f"- Source SHA-256: {tick}{manifest['source_sha256']}{tick}",
        f"- Original: {manifest['source_lines']} lines, {manifest['source_bytes']} bytes, ~{manifest['source_estimated_tokens']} estimated tokens",
        f"- Parser: {tick}{manifest['parser']}{tick}; status: {tick}{manifest['parse_status']}{tick}",
        "", "## Parts", "",
        "| Part | File | Original lines | Lines | Bytes | Est. tokens | SHA-256 |",
        "|---:|---|---:|---:|---:|---:|---|",
    ]
    for part in manifest["parts"]:
        lines.append(
            f"| {part['number']:03d} | [{part['filename']}]({part['filename']}) "
            f"| L{part['start_line']}–L{part['end_line']} | {part['line_count']} "
            f"| {part['raw_bytes']} | {part['est_tokens']} | {tick}{part['sha256']}{tick} |"
        )
    lines.extend(_render_legacy_symbol_jump_map(manifest))
    minimal = {
        key: manifest[key]
        for key in (
            "tool_id", "manifest_version", "tool_version", "extended_output",
            "created_at", "source_relative_path", "source_name", "source_sha256",
            "source_bytes", "source_lines", "source_estimated_tokens", "encoding",
            "bom_hex", "newline_types", "parser", "parse_status", "parse_message",
            "config", "config_signature", "warnings", "reconstruction_sha256",
            "reconstruction_verified",
        ) if key in manifest
    }
    minimal["symbols"] = [
        {key: symbol.get(key) for key in ("name", "qualified_name", "kind", "start_line", "end_line")}
        for symbol in manifest.get("symbols", [])
        if symbol.get("kind") in {"class", "function", "async_function"}
    ]
    minimal["parts"] = [
        {key: part.get(key) for key in (
            "number", "filename", "start_line", "end_line", "start_col", "end_col",
            "start_byte", "end_byte", "line_count", "raw_bytes", "est_tokens",
            "cut_before", "cut_after", "sha256", "context_filename", "context_sha256",
        )} for part in manifest["parts"]
    ]
    payload = (json.dumps(minimal, ensure_ascii=False, separators=(",", ":"))
               .replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e"))
    lines.extend([
        "",
        "Embedded metadata supports Verify, Join, cache and safe Clean.",
        COMPACT_MANIFEST_START,
        payload,
        COMPACT_MANIFEST_END,
        "",
    ])
    return "\n".join(lines)





def _render_index_for_manifest(manifest: dict[str, Any]) -> str:
    if manifest.get("extended_output", True) is True:
        return render_source_index(manifest)
    if manifest.get("_legacy_embedded_metadata") is True:
        return render_compact_source_index_legacy(manifest)
    return render_compact_source_index(manifest)

def render_ai_readme(manifest: dict[str, Any]) -> str:
    """Short optional guide; navigation lives in INDEX.md and SYMBOLS.md."""
    return "\n".join([
        "# AI guide — " + str(manifest.get("source_name", "source")),
        "",
        "Search INDEX.md, then SYMBOLS.md for a class or function; open only the linked source part(s).",
        "Read a matching .context.md only when scope or neighboring context is needed.",
        "Source parts are authoritative fragments, not necessarily standalone modules.",
        "manifest.json is machine-only for Verify/Join/cache/Clean; do not load it for code navigation.",
        "Split never modifies the original source.",
        "",
    ])



def _is_generated_root_artifact(path: Path) -> bool:
    """Exclude Riri's own root metadata when Output is also the scan folder."""
    if path.name == ROOT_MARKER:
        return _is_root_owned(path.parent)
    if path.name == ".gitignore":
        try:
            with path.open("rb") as handle:
                prefix = handle.read(128).decode("utf-8", errors="replace")
            return prefix.startswith("# Generated by Riri Splitter. Optional Git ignore policy.")
        except OSError:
            return False
    if path.name == INDEX_MD or path.name.startswith("AI_SPLIT_INDEX.generated"):
        try:
            with path.open("rb") as handle:
                prefix = handle.read(1024).decode("utf-8", errors="replace")
            return "<!-- AI_CODE_SPLITTER_GENERATED_INDEX -->" in prefix
        except OSError:
            return False
    return False


def _is_interrupted_part_stage(name: str) -> bool:
    """Recognize an interrupted staging directory without matching user folders."""
    return bool(re.search(r"(?:_part|\.parts)\.tmp-[A-Za-z0-9_-]{8,}$", name, flags=re.IGNORECASE))


def _is_junction(path: Path) -> bool:
    """Detect Windows junctions/reparse directories across supported Python versions."""
    checker = getattr(path, "is_junction", None)
    if callable(checker):
        try:
            return bool(checker())
        except OSError:
            return True
    if os.name != "nt":
        return False
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if not (getattr(info, "st_file_attributes", 0) & reparse_flag):
        return False
    symlink_tag = getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C)
    return getattr(info, "st_reparse_tag", None) != symlink_tag


def _contains_reparse_point(root: Path) -> bool:
    """Return true when a tree contains a symlink or junction; never descend into one."""
    if root.is_symlink() or _is_junction(root):
        return True
    for current, directories, filenames in os.walk(root, topdown=True, followlinks=False):
        current_path = Path(current)
        kept = []
        for name in directories:
            child = current_path / name
            if child.is_symlink() or _is_junction(child):
                return True
            kept.append(name)
        directories[:] = kept
        for name in filenames:
            child = current_path / name
            if child.is_symlink() or _is_junction(child):
                return True
    return False


def collect_targets(target: Path, output_root: Path, args: argparse.Namespace,
                    progress: Optional[Callable[[str], None]] = None) -> tuple[list[Path], Path]:
    # Keep the caller's absolute path spelling; resolve() may replace a Windows
    # long path with an 8.3 alias while os.walk() still yields the long form.
    target = target.expanduser().absolute()
    if target.is_file():
        if progress:
            progress(f"[SCAN] Single-file target: {target}")
        return [target], target.parent
    if not target.is_dir():
        raise FileNotFoundError(f"Target does not exist: {target}")
    files: list[Path] = []
    ignored_patterns = args.ignore or []
    output_resolved = output_root.resolve()
    output_scan_exclusion: Path | None = None
    try:
        output_absolute = output_root.expanduser().absolute()
        output_relative = output_absolute.relative_to(target)
        if output_relative.parts:
            output_scan_exclusion = target / output_relative.parts[0]
    except ValueError:
        pass
    visited_directories = 0
    visited_entries = 0
    for current, dirnames, filenames in os.walk(target, topdown=True, followlinks=False):
        visited_directories += 1
        cur = Path(current)
        if progress and (visited_directories == 1 or visited_directories % 25 == 0):
            progress(
                f"[SCAN] Visited {visited_directories:,} directories; "
                f"{len(files):,} candidate file(s) found so far: {cur}"
            )
        if getattr(args, "no_recursive", False) and cur == target:
            dirnames[:] = []
        kept = []
        for dirname in dirnames:
            dpath = cur / dirname
            if dpath.is_symlink() or _is_junction(dpath):
                continue
            if (
                dirname in DEFAULT_IGNORED_DIRS
                or dpath.resolve() == output_resolved
                or (output_scan_exclusion is not None and dpath.resolve() == output_scan_exclusion.resolve())
            ):
                continue
            if _owned_part_dir(dpath) or _is_interrupted_part_stage(dirname):
                continue
            if any(fnmatch.fnmatch(str(dpath.relative_to(target)), pat) or fnmatch.fnmatch(dirname, pat) for pat in ignored_patterns):
                continue
            kept.append(dirname)
        dirnames[:] = kept
        for filename in filenames:
            visited_entries += 1
            if progress and visited_entries % 5000 == 0:
                progress(
                    f"[SCAN] Inspected {visited_entries:,} directory entries; "
                    f"{len(files):,} candidate file(s) found."
                )
            path = cur / filename
            if path.is_symlink() or _is_junction(path) or path.resolve() == output_resolved or _is_generated_root_artifact(path):
                continue
            rel = str(path.relative_to(target))
            if any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(filename, pat) for pat in ignored_patterns):
                continue
            if not getattr(args, "all_extensions", False) and path.suffix.lower() not in args.extensions:
                continue
            if _looks_sensitive(path) and not args.include_sensitive:
                # Still include in report as a skipped target; split_one handles it.
                files.append(path)
            else:
                files.append(path)
    if progress:
        progress(
            f"[SCAN] Complete: {visited_directories:,} directories and "
            f"{visited_entries:,} entries inspected; {len(files):,} candidate file(s)."
        )
    return sorted(files), target


def _write_root_index(root: Path, results: list[dict[str, Any]]) -> None:
    lines = ["<!-- AI_CODE_SPLITTER_GENERATED_INDEX -->", "# Riri Splitter — project index", "", f"Generated: {utc_now()}", "", "| Status | Source | Parts | Output / reason |", "|---|---|---:|---|"]
    for r in results:
        status = r.get("status", "unknown")
        src = r.get("source", "?")
        raw_output = r.get("output")
        if raw_output:
            try:
                output = Path(raw_output).resolve().relative_to(root.resolve()).as_posix()
            except (OSError, ValueError):
                output = str(raw_output)
        else:
            output = r.get("reason", "")
        lines.append(f"| {status} | `{src}` | {r.get('parts', 0)} | `{output}` |")
    lines.append("")
    payload = "\n".join(lines).encode("utf-8")
    index_path = root / INDEX_MD
    if not index_path.exists():
        try:
            _atomic_write_new(index_path, payload)
            return
        except FileExistsError:
            pass
    else:
        try:
            with index_path.open("rb") as handle:
                existing = handle.read(1024).decode("utf-8", errors="replace")
        except OSError:
            existing = ""
        if "<!-- AI_CODE_SPLITTER_GENERATED_INDEX -->" in existing:
            _atomic_write(index_path, payload)
            return

    fallback = root / "AI_SPLIT_INDEX.generated.md"
    if fallback.exists():
        try:
            with fallback.open("rb") as handle:
                existing = handle.read(1024).decode("utf-8", errors="replace")
        except OSError:
            existing = ""
        if "<!-- AI_CODE_SPLITTER_GENERATED_INDEX -->" in existing:
            _atomic_write(fallback, payload)
            return

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for suffix in range(10000):
        extra = f"-{suffix}" if suffix else ""
        candidate = root / f"AI_SPLIT_INDEX.generated-{stamp}{extra}.md"
        try:
            _atomic_write_new(candidate, payload)
            return
        except FileExistsError:
            continue
    raise RuntimeError("Could not allocate a unique generated project-index filename.")


def _format_duration(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    whole = int(seconds)
    hours, remainder = divmod(whole, 3600)
    minutes, secs = divmod(remainder, 60)
    millis = int((seconds - whole) * 1000)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"
    if minutes:
        return f"{minutes:02d}:{secs:02d}.{millis:03d}"
    return f"{secs:02d}.{millis:03d}s"


def _format_bytes(value: int) -> str:
    amount = float(max(0, value))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if amount < 1024 or unit == "TiB":
            return f"{int(amount):,} B" if unit == "B" else f"{amount:,.2f} {unit}"
        amount /= 1024
    return f"{amount:,.2f} TiB"


def _text_file_token_count(path: Path) -> int:
    try:
        text = _read_text_limited(path, max_bytes=64 * 1024 * 1024)
    except (OSError, UnicodeError, RuntimeError):
        return 0
    return rough_tokens(text)


def _report_split_outputs(
    output_root: Path,
    results: list[dict[str, Any]],
    root_index_path: Path | None,
    log: Callable[[str], None],
) -> None:
    """Inventory artefacts and estimate the one-target AI navigation route."""
    total_files = 0
    total_bytes = 0

    def add_root_file(path: Path, role: str, count_tokens: bool = False) -> int:
        nonlocal total_files, total_bytes
        if not path.is_file() or path.is_symlink() or _is_junction(path):
            return 0
        size = path.stat().st_size
        tokens = _text_file_token_count(path) if count_tokens else 0
        total_files += 1
        total_bytes += size
        try:
            display = path.relative_to(output_root).as_posix()
        except ValueError:
            display = str(path)
        token_note = f"~{tokens:,} estimated tokens" if count_tokens else "excluded from AI prompt route"
        log(f"  {display} | {_format_bytes(size)} | {role} | {token_note}")
        return tokens

    log("[OUTPUT] Root-level generated artefacts:")
    root_project_tokens = 0
    add_root_file(output_root / ROOT_MARKER, "machine-only ownership marker")
    if root_index_path is not None:
        root_project_tokens = add_root_file(root_index_path, "AI project navigation index", count_tokens=True)
    gitignore = output_root / ".gitignore"
    if _is_generated_root_artifact(gitignore):
        add_root_file(gitignore, "optional generated Git ignore")

    split_results = [
        item for item in results
        if item.get("status") in {"split", "cached"} and item.get("output")
    ]
    for result in split_results:
        part_dir = Path(result["output"])
        if not part_dir.is_dir():
            continue
        try:
            manifest = load_part_manifest(part_dir)
        except (OSError, ValueError, RuntimeError) as exc:
            log(f"[OUTPUT][WARN] Cannot inventory {part_dir}: {exc}")
            continue
        extended = manifest.get("extended_output", True) is True
        legacy_compact = manifest.get("_legacy_embedded_metadata") is True
        part_items = manifest.get("parts", [])
        part_by_name = {str(item["filename"]): item for item in part_items}
        expected_names = {INDEX_MD}
        if extended:
            expected_names.update({SOURCE_MANIFEST, README_AI})
        elif not legacy_compact:
            expected_names.add(COMPACT_METADATA)
        if _has_symbol_index(manifest):
            expected_names.add(SYMBOL_INDEX)
        for item in part_items:
            expected_names.add(str(item["filename"]))
            if extended and item.get("context_filename"):
                expected_names.add(str(item["context_filename"]))

        rows: list[tuple[str, int, int | None, str]] = []
        for name in sorted(expected_names):
            path = part_dir / name
            if not path.is_file() or path.is_symlink() or _is_junction(path):
                continue
            size = path.stat().st_size
            total_files += 1
            total_bytes += size
            if name in part_by_name:
                tokens: int | None = int(part_by_name[name].get("est_tokens", 0))
                role = "source part; estimate from manifest"
            elif name in {SOURCE_MANIFEST, COMPACT_METADATA}:
                tokens = None
                role = "machine-only integrity metadata; never include in AI prompt"
            elif name.endswith(".context.md"):
                tokens = _text_file_token_count(path)
                role = "optional per-part context; load only when needed"
            elif name == README_AI:
                tokens = _text_file_token_count(path)
                role = "short optional navigation guide"
            elif name == SYMBOL_INDEX:
                tokens = _text_file_token_count(path)
                role = "on-demand symbol lookup map"
            elif name == INDEX_MD:
                tokens = _text_file_token_count(path)
                role = "source navigation index"
            else:
                tokens = _text_file_token_count(path)
                role = "generated text"
            rows.append((name, size, tokens, role))

        try:
            dir_label = part_dir.relative_to(output_root).as_posix()
        except ValueError:
            dir_label = str(part_dir)
        log(f"[OUTPUT] {dir_label}/ ({len(rows):,} artefact file(s)):")
        for name, size, tokens, role in rows:
            token_note = "machine-only; excluded from AI route" if tokens is None else f"~{tokens:,} estimated tokens"
            log(f"  {name} | {_format_bytes(size)} | {role} | {token_note}")

        source_tokens = int(manifest.get("source_estimated_tokens", result.get("estimated_tokens", 0)))
        source_index_tokens = next((tokens or 0 for name, _size, tokens, _role in rows if name == INDEX_MD), 0)
        symbols_tokens = next((tokens or 0 for name, _size, tokens, _role in rows if name == SYMBOL_INDEX), 0)
        guide_tokens = next((tokens or 0 for name, _size, tokens, _role in rows if name == README_AI), 0)
        part_tokens = [int(item.get("est_tokens", 0)) for item in part_items]
        average_part_tokens = round(sum(part_tokens) / len(part_tokens)) if part_tokens else 0
        context_tokens = [
            next((tokens or 0 for name, _size, tokens, _role in rows if name == item.get("context_filename")), 0)
            for item in part_items if item.get("context_filename")
        ]
        average_context_tokens = round(sum(context_tokens) / len(context_tokens)) if context_tokens else 0

        route_tokens = root_project_tokens + source_index_tokens + symbols_tokens + average_part_tokens
        difference = source_tokens - route_tokens
        percent = difference / source_tokens * 100 if source_tokens else 0.0
        log(f"[AI ROUTE] {manifest.get('source_relative_path', part_dir.name)}")
        route_items = []
        if root_project_tokens:
            route_items.append(f"root INDEX ~{root_project_tokens:,}")
        route_items.extend([
            f"source INDEX ~{source_index_tokens:,}",
            f"SYMBOLS.md ~{symbols_tokens:,}",
            f"one average part ~{average_part_tokens:,}",
        ])
        log(f"  One-target route: {' + '.join(route_items)} = ~{route_tokens:,} tokens.")
        if source_tokens:
            if difference >= 0:
                log(f"  Unsplit source: ~{source_tokens:,} tokens; estimated saving ~{difference:,} ({percent:.1f}%).")
            else:
                log(f"  Unsplit source: ~{source_tokens:,} tokens; navigation overhead ~{-difference:,} ({-percent:.1f}%).")
        else:
            log("  Unsplit source token estimate unavailable.")
        if extended:
            optional_route = route_tokens + guide_tokens + average_context_tokens
            log(
                f"  Optional context route: one-target route + README_AI ~{guide_tokens:,} "
                f"+ one average sidecar ~{average_context_tokens:,} = ~{optional_route:,} tokens."
            )
        spanning: list[tuple[int, str, int]] = []
        for symbol in manifest.get("symbols", []):
            if symbol.get("kind") not in {"function", "async_function", "class"}:
                continue
            start_line = int(symbol.get("start_line", 0))
            end_line = int(symbol.get("end_line", start_line))
            linked = [
                item for item in part_items
                if not (
                    int(item.get("end_line", 0)) < start_line
                    or int(item.get("start_line", 0)) > end_line
                )
            ]
            if len(linked) > 1:
                source_tokens_for_symbol = sum(int(item.get("est_tokens", 0)) for item in linked)
                spanning.append((
                    len(linked),
                    str(symbol.get("qualified_name", symbol.get("name", "?"))),
                    source_tokens_for_symbol,
                ))
        if spanning:
            count, name, linked_tokens = max(spanning, key=lambda row: (row[0], row[2]))
            cross_route = root_project_tokens + source_index_tokens + symbols_tokens + linked_tokens
            log(f"  Cross-part example: {name} spans {count} parts; all linked parts cost ~{cross_route:,} tokens.")
        log("  Machine manifest/metadata is not in this route. Counts are heuristics, not exact model-token billing.")

    log(f"[OUTPUT TOTAL] {total_files:,} generated file(s); {_format_bytes(total_bytes)} total artefact size.")


def cmd_split(args: argparse.Namespace) -> int:
    target = Path(args.target).expanduser().resolve()
    if not target.exists():
        print(f"[ERROR] Target does not exist: {target}", flush=True)
        return 2
    output_root = Path(args.output).expanduser().resolve() if args.output else target.parent
    started_tick = perf_counter()

    def log(message: str) -> None:
        timestamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
        elapsed = _format_duration(perf_counter() - started_tick)
        print(f"[{timestamp}][+{elapsed}] {message}", flush=True)

    log(f"[RUN] Split started. Source={target}; Output={output_root}")
    root_index_path: Path | None = None
    try:
        log("[SCAN] Discovering source files.")
        files, input_root = collect_targets(target, output_root, args, progress=log)
        if not files:
            log("[RESULT] No supported source files found; no part output was created.")
            log(f"[RUN END] Duration {_format_duration(perf_counter() - started_tick)}.")
            return 0
        args.group_parts = target.is_dir() and len(files) > 1 and not args.no_subpart
        stem_groups: dict[tuple[Path, str], list[Path]] = {}
        for source_path in files:
            normalized_output_name = _source_part_dir_name(source_path).casefold()
            stem_groups.setdefault((source_path.parent.resolve(), normalized_output_name), []).append(source_path.resolve())
        args.duplicate_part_sources = {
            source_path for group in stem_groups.values() if len(group) > 1 for source_path in group
        }
        log(f"[SCAN] {len(files):,} candidate file(s); output directory: {output_root}")
        if args.dry_run:
            for path in files:
                log(f"[DRY RUN] {path}")
            log(f"[RUN END] Dry run duration {_format_duration(perf_counter() - started_tick)}; no output was written.")
            return 0
        _ensure_output_root(output_root)
        if args.create_gitignore:
            _write_optional_gitignore(output_root)
        results: list[dict[str, Any]] = []
        for file_number, path in enumerate(files, 1):
            file_tick = perf_counter()
            log(f"[FILE {file_number:,}/{len(files):,}] START {path}")
            try:
                result = split_one(
                    path, output_root, input_root, args,
                    progress=lambda message, source=path: log(f"[FILE {source.name}] {message}"),
                )
            except Exception as exc:
                result = {
                    "status": "error",
                    "source": str(path),
                    "reason": f"{type(exc).__name__}: {exc}",
                    "traceback": traceback.format_exc(limit=8),
                }
            result["elapsed_seconds"] = perf_counter() - file_tick
            results.append(result)
            status = str(result.get("status", "unknown")).upper()
            detail = result.get("output") or result.get("reason", "")
            log(f"[FILE {file_number:,}/{len(files):,}] END {status} after {_format_duration(result['elapsed_seconds'])}: {path} — {detail}")
            for warning in result.get("warnings", []):
                log(f"[WARN] {warning}")
            if result.get("traceback"):
                for line in str(result["traceback"]).rstrip().splitlines():
                    log(f"[TRACE] {line}")
        if target.is_dir() and len(files) > 1:
            root_index_path = _write_root_index(output_root, results)
            log(f"[INDEX] Project overview created: {root_index_path}")
        elif len(files) == 1:
            part_dir_value = results[0].get("output")
            if part_dir_value:
                index_path = Path(part_dir_value) / INDEX_MD
                if index_path.is_file():
                    log(f"[INDEX] Source navigation created: {index_path}")
        counts = {key: sum(1 for result in results if result["status"] == key) for key in {item["status"] for item in results}}
        log("[SUMMARY] " + ", ".join(f"{key}={value}" for key, value in sorted(counts.items())))
        _report_split_outputs(output_root, results, root_index_path, log)
        finished = datetime.now().astimezone().isoformat(timespec="seconds")
        log(f"[RUN END] Finished {finished}; total duration {_format_duration(perf_counter() - started_tick)}.")
        return 1 if any(result["status"] == "error" for result in results) else 0
    except Exception as exc:
        log(f"[ERROR] {type(exc).__name__}: {exc}")
        for line in traceback.format_exc(limit=10).rstrip().splitlines():
            log(f"[TRACE] {line}")
        log(f"[RUN END] Failed after {_format_duration(perf_counter() - started_tick)}.")
        return 2



def _validate_part_manifest(manifest: Any, part_dir: Path) -> dict[str, Any]:
    if not isinstance(manifest, dict) or manifest.get("tool_id") != TOOL_ID or manifest.get("manifest_version") != 1:
        raise RuntimeError(f"Not a valid {TOOL_ID} part directory: {part_dir}")
    if not isinstance(manifest.get("source_sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", manifest["source_sha256"]):
        raise RuntimeError("Part metadata has an invalid source SHA-256.")
    source_bytes = manifest.get("source_bytes")
    if isinstance(source_bytes, bool) or not isinstance(source_bytes, int) or source_bytes < 0:
        raise RuntimeError("Part metadata has an invalid source byte count.")
    if source_bytes > MAX_RECONSTRUCTION_BYTES:
        raise RuntimeError(
            f"Reconstruction exceeds the {MAX_RECONSTRUCTION_BYTES // (1024 ** 3)} GiB safety limit."
        )
    if not isinstance(manifest.get("reconstruction_sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", manifest["reconstruction_sha256"]):
        raise RuntimeError("Part metadata has an invalid reconstruction SHA-256.")
    if manifest.get("reconstruction_verified") is not True:
        raise RuntimeError("Part metadata does not declare a verified reconstruction.")
    parts = manifest.get("parts")
    if not isinstance(parts, list) or not parts or len(parts) > 100000:
        raise RuntimeError("Part metadata has an invalid or excessive part list.")
    extended = manifest.get("extended_output", True) is True
    if not extended and manifest.get("extended_output") is not False:
        raise RuntimeError("Part metadata has an invalid output-mode flag.")
    declared_part_bytes = 0
    for expected_number, item in enumerate(parts, 1):
        if not isinstance(item, dict) or item.get("number") != expected_number:
            raise RuntimeError("Part metadata contains an invalid part entry or sequence.")
        filename = _safe_manifest_filename(item.get("filename"))
        raw_bytes = item.get("raw_bytes")
        if isinstance(raw_bytes, bool) or not isinstance(raw_bytes, int) or raw_bytes < 1:
            raise RuntimeError(f"Part {expected_number} has an invalid byte count.")
        declared_part_bytes += raw_bytes
        if declared_part_bytes > MAX_RECONSTRUCTION_BYTES:
            raise RuntimeError(
                f"Reconstruction exceeds the {MAX_RECONSTRUCTION_BYTES // (1024 ** 3)} GiB safety limit."
            )
        if not isinstance(item.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"]):
            raise RuntimeError(f"Part {expected_number} has an invalid SHA-256.")
        if extended:
            _safe_manifest_filename(item.get("context_filename"))
            if not isinstance(item.get("context_sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", item["context_sha256"]):
                raise RuntimeError(f"Part {expected_number} has an invalid context SHA-256.")
        elif item.get("context_filename") != "" or item.get("context_sha256") != "":
            raise RuntimeError(f"Compact part {expected_number} unexpectedly references context files.")
    if declared_part_bytes != source_bytes:
        raise RuntimeError("Part byte counts do not match the manifest source byte count.")
    return manifest


def load_part_manifest(part_dir: Path) -> dict[str, Any]:
    if not part_dir.is_dir() or part_dir.is_symlink() or _is_junction(part_dir):
        raise FileNotFoundError(f"Part directory not found or is a reparse point: {part_dir}")
    manifest_path = part_dir / SOURCE_MANIFEST
    compact_path = part_dir / COMPACT_METADATA
    if manifest_path.is_file():
        if manifest_path.is_symlink() or _is_junction(manifest_path):
            raise RuntimeError(f"Refusing reparse-point manifest: {manifest_path}")
        if manifest_path.stat().st_size > MAX_MANIFEST_BYTES:
            raise RuntimeError(f"{SOURCE_MANIFEST} exceeds the {MAX_MANIFEST_BYTES // (1024 * 1024)} MiB safety limit.")
        manifest = _load_json(manifest_path)
        if not manifest:
            raise RuntimeError(f"Invalid or oversized {SOURCE_MANIFEST}: {manifest_path}")
    elif compact_path.is_file():
        if compact_path.is_symlink() or _is_junction(compact_path):
            raise RuntimeError(f"Refusing reparse-point compact metadata: {compact_path}")
        if compact_path.stat().st_size > MAX_MANIFEST_BYTES:
            raise RuntimeError(f"{COMPACT_METADATA} exceeds the {MAX_MANIFEST_BYTES // (1024 * 1024)} MiB safety limit.")
        manifest = _load_json(compact_path)
        if not manifest or manifest.get("extended_output") is not False:
            raise RuntimeError(f"Invalid compact machine metadata: {compact_path}")
    else:
        index_path = part_dir / INDEX_MD
        try:
            if index_path.is_symlink() or _is_junction(index_path):
                raise RuntimeError("Compact INDEX.md must not be a symbolic link or junction.")
            index = _read_text_limited(index_path)
        except (OSError, UnicodeError) as exc:
            raise RuntimeError(f"Missing or unreadable compact index metadata: {index_path}") from exc
        pattern = re.escape(COMPACT_MANIFEST_START) + r"\s*(\{.*?\})\s*" + re.escape(COMPACT_MANIFEST_END)
        match = re.search(pattern, index, flags=re.DOTALL)
        if not match:
            raise RuntimeError(f"Not a valid {TOOL_ID} compact index: {part_dir}")
        metadata_text = match.group(1)
        if len(metadata_text.encode("utf-8")) > 16 * 1024 * 1024:
            raise RuntimeError("Embedded compact metadata exceeds the 16 MiB safety limit.")
        try:
            manifest = json.loads(metadata_text)
        except (ValueError, TypeError) as exc:
            raise RuntimeError("Compact index contains invalid embedded metadata.") from exc
        if not isinstance(manifest, dict) or manifest.get("extended_output") is not False:
            raise RuntimeError("Compact index metadata has an invalid output-mode flag.")
        manifest["_legacy_embedded_metadata"] = True
    return _validate_part_manifest(manifest, part_dir)

def _safe_manifest_filename(value: Any) -> str:
    if not isinstance(value, str) or not value or Path(value).name != value or "/" in value or "\\" in value:
        raise RuntimeError(f"Unsafe filename in manifest: {value!r}")
    return value


def cmd_verify(args: argparse.Namespace) -> int:
    part_dir = Path(args.part_dir).expanduser().resolve()
    try:
        manifest = load_part_manifest(part_dir)
        extended = manifest.get("extended_output", True) is True
        legacy_compact = manifest.get("_legacy_embedded_metadata") is True
        problems: list[str] = []
        expected_files = {INDEX_MD}
        if extended:
            expected_files.update({SOURCE_MANIFEST, README_AI})
        elif not legacy_compact:
            expected_files.add(COMPACT_METADATA)
        if _has_symbol_index(manifest):
            expected_files.add(SYMBOL_INDEX)
        reconstruction_hash = hashlib.sha256()
        total_verified_bytes = 0
        for item in manifest["parts"]:
            path = part_dir / _safe_manifest_filename(item.get("filename"))
            expected_files.add(path.name)
            if path.is_symlink() or _is_junction(path) or not path.is_file():
                problems.append(f"Missing or unsafe part file: {path.name}")
                continue
            try:
                actual_size = path.stat().st_size
            except OSError as exc:
                problems.append(f"Could not inspect part {path.name}: {exc}")
                continue
            total_verified_bytes += actual_size
            if total_verified_bytes > MAX_RECONSTRUCTION_BYTES:
                problems.append(f"Reconstruction exceeds the {MAX_RECONSTRUCTION_BYTES // (1024 ** 3)} GiB safety limit.")
                break
            if actual_size != item["raw_bytes"]:
                problems.append(f"Byte-count mismatch: {path.name}")
            part_hash = hashlib.sha256()
            try:
                with path.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        part_hash.update(chunk)
                        reconstruction_hash.update(chunk)
            except OSError as exc:
                problems.append(f"Could not read part {path.name}: {exc}")
                continue
            if part_hash.hexdigest() != item["sha256"]:
                problems.append(f"Hash mismatch: {path.name}")
            if extended:
                context = part_dir / _safe_manifest_filename(item.get("context_filename"))
                expected_files.add(context.name)
                if context.is_symlink() or _is_junction(context) or not context.is_file():
                    problems.append(f"Missing or unsafe context sidecar: {context.name}")
                else:
                    try:
                        if sha256_file(context) != item.get("context_sha256"):
                            problems.append(f"Context hash mismatch: {context.name}")
                    except OSError as exc:
                        problems.append(f"Could not read context sidecar {context.name}: {exc}")
        try:
            index_path = part_dir / INDEX_MD
            if index_path.is_symlink() or _is_junction(index_path):
                problems.append("INDEX.md is a symbolic link or junction")
            elif _read_text_limited(index_path) != _render_index_for_manifest(manifest):
                problems.append("INDEX.md differs from generated content")
            if not _verify_symbol_index(part_dir, manifest):
                problems.append("SYMBOLS.md is missing or differs from generated content")
            if extended:
                readme_path = part_dir / README_AI
                if readme_path.is_symlink() or _is_junction(readme_path):
                    problems.append("README_AI.md is a symbolic link or junction")
                elif _read_text_limited(readme_path) != render_ai_readme(manifest):
                    problems.append("README_AI.md differs from generated content")
            elif not legacy_compact:
                metadata_path = part_dir / COMPACT_METADATA
                if metadata_path.is_symlink() or _is_junction(metadata_path):
                    problems.append("Compact metadata is a symbolic link or junction")
                elif _read_text_limited(metadata_path) != _compact_metadata_text(manifest):
                    problems.append("Compact machine metadata differs from generated content")
        except (OSError, UnicodeError, RuntimeError):
            problems.append("Generated metadata/index files are missing or unreadable")
        actual_files = {p.name for p in part_dir.iterdir()}
        problems.extend(f"Unexpected file or directory in part directory: {name}" for name in sorted(actual_files - expected_files))
        problems.extend(f"Missing generated file: {name}" for name in sorted(expected_files - actual_files))
        digest = reconstruction_hash.hexdigest()
        if digest != manifest["source_sha256"]:
            problems.append("Reconstructed SHA-256 differs from original source SHA-256")
        if digest != manifest["reconstruction_sha256"]:
            problems.append("Reconstructed SHA-256 differs from the recorded reconstruction SHA-256")
        if problems:
            print("[FAIL] Verification failed:")
            for problem in problems:
                print(" - " + problem)
            return 1
        print(f"[OK] {len(manifest['parts'])} parts verified; reconstructed SHA-256 {digest}")
        print("[OK] Compact index mode." if not extended else "[OK] Extended AI context mode.")
        return 0
    except Exception as exc:
        print(f"[ERROR] {exc}")
        return 2

def cmd_join(args: argparse.Namespace) -> int:
    part_dir = Path(args.part_dir).expanduser().resolve()
    output = Path(args.output).expanduser().resolve()
    temp_path: Path | None = None
    try:
        if output == part_dir or part_dir in output.parents:
            raise RuntimeError("Join output must be outside the part directory to protect source parts and manifest.")
        if output.exists() and not args.overwrite:
            raise FileExistsError(f"Output already exists: {output}; use --overwrite.")
        manifest = load_part_manifest(part_dir)
        output.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f".{output.name}.", suffix=".tmp", dir=str(output.parent))
        temp_path = Path(temp_name)
        reconstruction_hash = hashlib.sha256()
        changed_names: set[str] = set()
        total_output_bytes = 0
        try:
            with os.fdopen(fd, "wb") as destination:
                for item in manifest["parts"]:
                    path = part_dir / _safe_manifest_filename(item.get("filename"))
                    if path.is_symlink() or _is_junction(path) or not path.is_file():
                        raise FileNotFoundError(f"Missing or unsafe part: {path.name}")
                    actual_size = path.stat().st_size
                    total_output_bytes += actual_size
                    if total_output_bytes > MAX_RECONSTRUCTION_BYTES:
                        raise RuntimeError(
                            f"Reconstruction exceeds the {MAX_RECONSTRUCTION_BYTES // (1024 ** 3)} GiB safety limit."
                        )
                    if actual_size != item["raw_bytes"]:
                        changed_names.add(path.name)
                    part_hash = hashlib.sha256()
                    with path.open("rb") as source_handle:
                        for chunk in iter(lambda: source_handle.read(1024 * 1024), b""):
                            destination.write(chunk)
                            part_hash.update(chunk)
                            reconstruction_hash.update(chunk)
                    if part_hash.hexdigest() != item["sha256"]:
                        changed_names.add(path.name)
                destination.flush()
                os.fsync(destination.fileno())
            changed = sorted(changed_names)
            if changed and not args.allow_modified:
                preview = ", ".join(changed[:10])
                suffix = f" (+{len(changed) - 10} more)" if len(changed) > 10 else ""
                raise RuntimeError(
                    "Parts have been modified: " + preview + suffix +
                    ". Use --allow-modified only if edits are intentional."
                )
            if not changed:
                digest = reconstruction_hash.hexdigest()
                if digest != manifest["source_sha256"]:
                    raise RuntimeError("Join integrity check failed: source SHA mismatch.")
                if digest != manifest["reconstruction_sha256"]:
                    raise RuntimeError("Join integrity check failed: recorded reconstruction SHA mismatch.")
                index_path = part_dir / INDEX_MD
                if index_path.is_symlink() or _is_junction(index_path):
                    raise RuntimeError("Join integrity check failed: INDEX.md is a symbolic link or junction.")
                if _read_text_limited(index_path) != _render_index_for_manifest(manifest):
                    raise RuntimeError("Join integrity check failed: INDEX.md differs from the manifest.")
                if not _verify_symbol_index(part_dir, manifest):
                    raise RuntimeError("Join integrity check failed: SYMBOLS.md differs from the manifest.")
                if manifest.get("extended_output", True):
                    readme_path = part_dir / README_AI
                    if readme_path.is_symlink() or _is_junction(readme_path):
                        raise RuntimeError("Join integrity check failed: README_AI.md is a symbolic link or junction.")
                    if _read_text_limited(readme_path) != render_ai_readme(manifest):
                        raise RuntimeError("Join integrity check failed: README_AI.md differs from the manifest.")
                elif manifest.get("_legacy_embedded_metadata") is not True:
                    metadata_path = part_dir / COMPACT_METADATA
                    if metadata_path.is_symlink() or _is_junction(metadata_path):
                        raise RuntimeError("Join integrity check failed: compact metadata is a link.")
                    if _read_text_limited(metadata_path) != _compact_metadata_text(manifest):
                        raise RuntimeError("Join integrity check failed: compact machine metadata differs from the manifest.")
            os.replace(temp_path, output)
            temp_path = None
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        print(f"[OK] Joined {len(manifest['parts'])} parts to {output}")
        if changed:
            print(f"[WARN] {len(changed)} part(s) differed from original; output reflects edited part contents.")
        else:
            print(f"[OK] Byte-identical to source SHA-256 {manifest['source_sha256']}")
        return 0
    except Exception as exc:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
        print(f"[ERROR] {exc}")
        return 2


def cmd_clean(args: argparse.Namespace) -> int:
    requested_root = Path(args.output_root).expanduser()
    if requested_root.is_symlink() or _is_junction(requested_root):
        print(f"[ERROR] Refusing to clean a symbolic-link/junction output root: {requested_root}")
        return 2
    root = requested_root.resolve()
    if not _is_root_owned(root):
        print(f"[ERROR] Refusing to clean: output root is not marked as tool-owned: {root}")
        return 2
    owned_dirs: list[Path] = []
    for current, dirs, _files in os.walk(root, topdown=True, followlinks=False):
        cur = Path(current)
        for d in list(dirs):
            candidate = cur / d
            if candidate.is_symlink() or _is_junction(candidate):
                dirs.remove(d)
                continue
            is_part_folder = candidate.name.casefold().endswith(("_part", ".parts"))
            if is_part_folder and _owned_part_dir(candidate):
                if _contains_reparse_point(candidate):
                    print(f"[PRESERVED] {candidate} contains a symbolic link or junction")
                else:
                    changed, details = _owned_directory_has_manual_changes(candidate)
                    if changed and not args.delete_modified:
                        print(f"[PRESERVED] {candidate} has manual edits/extra files: {', '.join(details[:5])}")
                    else:
                        owned_dirs.append(candidate)
                dirs.remove(d)
    print(f"[CLEAN] {len(owned_dirs)} tool-owned part directory/directories found under {root}")
    if not args.yes:
        answer = input("Delete these generated part directories? Type DELETE to confirm: ").strip()
        if answer != "DELETE":
            print("[CANCEL] No files deleted.")
            return 0
    errors = []
    for path in owned_dirs:
        try:
            if path.is_symlink() or _is_junction(path) or _contains_reparse_point(path):
                raise RuntimeError("refusing to delete a tree containing a symbolic link or junction")
            resolved = path.resolve(strict=True)
            try:
                resolved.relative_to(root)
            except ValueError as exc:
                raise RuntimeError("resolved target is outside the selected output root") from exc
            _rmtree_writable(path)
            print(f"[REMOVED] {path}")
        except (OSError, RuntimeError) as exc:
            errors.append(f"{path}: {exc}")
    if errors:
        for err in errors:
            print(f"[WARN] {err}")
        return 1
    print("[OK] Generated part directories cleaned. User-created files and unowned directories were left untouched.")
    return 0


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be an integer") from None
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return parsed


def _at_least_two(value: str) -> int:
    parsed = _positive_int(value)
    if parsed < 2:
        raise argparse.ArgumentTypeError("must be at least 2")
    return parsed


def _non_negative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be an integer") from None
    if parsed < 0:
        raise argparse.ArgumentTypeError("cannot be negative")
    return parsed


def _non_negative_finite_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number") from None
    if not math.isfinite(parsed) or parsed < 0:
        raise argparse.ArgumentTypeError("must be a finite, non-negative number")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="riri",
        description="Riri Splitter: split large source files into structure-aware parts for AI-assisted development.",
        epilog="Example: riri split .\\Project --max-lines 600 --max-bytes 65536 --max-tokens 9000",
    )
    parser.add_argument("--version", action="version", version=f"Riri Splitter {TOOL_VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("split", help="Split one source file or scan a directory; recursive scanning is enabled by default")
    sp.add_argument("target", help="File or directory to process")
    sp.add_argument("-o", "--output", help="Output folder (default: part beside the source)")
    sp.add_argument("--max-lines", type=_positive_int, default=DEFAULT_MAX_LINES, help=f"Normal line target per part (default {DEFAULT_MAX_LINES}); Maximum budgets may keep complete structural spans up to +{SEMANTIC_LINE_OVERSHOOT_PERCENT}%% lines when byte/token limits fit; Exact parts stays strict")
    sp.add_argument("--parts", dest="target_parts", type=_at_least_two, default=None, help="Create exactly this many parts per eligible source file; all budgets still apply")
    sp.add_argument("--max-bytes", type=_positive_int, default=DEFAULT_MAX_BYTES, help=f"Maximum encoded bytes per part (default {DEFAULT_MAX_BYTES})")
    sp.add_argument("--max-tokens", type=_positive_int, default=DEFAULT_MAX_TOKENS, help=f"Approximate token budget per part (default {DEFAULT_MAX_TOKENS}; heuristic only)")
    sp.add_argument("--threshold-lines", type=_non_negative_int, default=DEFAULT_THRESHOLD_LINES)
    sp.add_argument("--threshold-bytes", type=_non_negative_int, default=DEFAULT_THRESHOLD_BYTES)
    sp.add_argument("--context-lines", type=_non_negative_int, default=DEFAULT_CONTEXT_LINES, help="Read-only neighboring source excerpt in each context sidecar")
    sp.add_argument("--compact-output", action="store_true", help="Write source parts and an INDEX.md only; omit V4 context sidecars and JSON manifest")
    sp.add_argument("--no-subpart", action="store_true", help="Place per-source *_part folders directly under the output root instead of grouping multi-file scans under subpart/")
    sp.add_argument("--create-gitignore", action="store_true", help="Create a .gitignore for generated *_part/ folders (and legacy *.parts/); never overwrite an existing file")
    sp.add_argument("--max-file-mb", type=_non_negative_finite_float, default=DEFAULT_MAX_FILE_MB, help=f"Skip files larger than this many MiB before loading them (default {DEFAULT_MAX_FILE_MB}; 0 disables the guard)")
    sp.add_argument("--encoding", default="auto", help="auto, utf-8, cp932, cp1252, etc. Auto only guesses BOM/UTF-8 safely")
    sp.add_argument("--extensions", default=",".join(sorted(SUPPORTED_EXTENSIONS)), help="Comma-separated extensions for directory scans")
    sp.add_argument("--all-extensions", action="store_true", help="Include every non-binary file regardless of its extension")
    sp.add_argument("--no-recursive", action="store_true", help="Scan only the selected folder's top level; do not enter subfolders")
    sp.add_argument("--ignore", action="append", help="Glob to ignore; may be repeated")
    sp.add_argument("--include-sensitive", action="store_true", help="Allow files with sensitive filenames (output may duplicate secrets)")
    sp.add_argument("--force", action="store_true", help="Refresh an existing tool-owned output directory; a backup is kept until new output is published")
    sp.add_argument("--dry-run", action="store_true", help="List candidates without writing output")
    sp.set_defaults(func=cmd_split)

    vp = sub.add_parser("verify", help="Verify part hashes and byte-exact reconstruction")
    vp.add_argument("part_dir")
    vp.set_defaults(func=cmd_verify)

    jp = sub.add_parser("join", help="Reconstruct original source from numbered part files")
    jp.add_argument("part_dir")
    jp.add_argument("-o", "--output", required=True)
    jp.add_argument("--allow-modified", action="store_true", help="Allow intentionally edited part files to be joined")
    jp.add_argument("--overwrite", action="store_true")
    jp.set_defaults(func=cmd_join)

    cp = sub.add_parser("clean", help="Remove only manifest-verified generated part directories")
    cp.add_argument("output_root")
    cp.add_argument("--yes", action="store_true", help="Do not prompt for confirmation")
    cp.add_argument("--delete-modified", action="store_true", help="Also delete modified parts/context files or extra files within owned part directories")
    cp.set_defaults(func=cmd_clean)
    return parser


def _browse_path(kind: str, initial_dir: Optional[Path] = None) -> Optional[Path]:
    """Open a native Windows-friendly path picker; return None on cancel/unavailable."""
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        start = str(initial_dir) if initial_dir and initial_dir.exists() else str(Path.home())
        if kind == "file":
            chosen = filedialog.askopenfilename(
                title="Choose source file", initialdir=start,
                filetypes=[("Supported source and text files", "*.py *.pyi *.js *.ts *.tsx *.jsx *.go *.rs *.java *.cs *.cpp *.c *.h *.hpp *.php *.sql *.json *.yaml *.yml *.toml *.md *.txt *.html *.css *.sh *.ps1"), ("All files", "*.*")]
            )
        else:
            chosen = filedialog.askdirectory(title="Choose folder", initialdir=start, mustexist=True)
        root.destroy()
        return Path(chosen).expanduser().resolve() if chosen else None
    except Exception:
        return None


def _choose_source(preselected: Optional[Path]) -> Optional[Path]:
    if preselected is not None:
        print(f"[SOURCE] Drag-and-drop / supplied path: {preselected}")
        answer = input("Press Enter to use it, or type B to browse/change path: ").strip().strip('"')
        if not answer:
            candidate = preselected.expanduser().resolve()
        elif answer.lower() in {"b", "browse"}:
            candidate = None
        else:
            candidate = Path(answer).expanduser().resolve()
        if candidate is not None:
            if candidate.exists():
                return candidate
            print(f"[ERROR] Path does not exist: {candidate}")
            return None

    while True:
        print("\nChoose source:")
        print("  [1] Browse a folder (scan recursively)")
        print("  [2] Browse a single source file")
        print("  [3] Enter source path manually")
        print("  [Q] Quit")
        choice = input("Source choice [1]: ").strip().lower() or "1"
        if choice in {"q", "quit", "exit"}:
            return None
        if choice == "1":
            candidate = _browse_path("folder")
        elif choice == "2":
            candidate = _browse_path("file")
        elif choice == "3":
            raw = input("Source file or folder path: ").strip().strip('"')
            candidate = Path(raw).expanduser().resolve() if raw else None
        else:
            print("[WARN] Choose 1, 2, 3, or Q.")
            continue
        if candidate is None:
            print("[INFO] Picker cancelled or unavailable. Try manual path entry.")
            continue
        if candidate.exists() and (candidate.is_file() or candidate.is_dir()):
            return candidate
        print(f"[ERROR] Source does not exist: {candidate}")


def _choose_output(source: Path) -> Optional[Path]:
    default = source.parent
    while True:
        print("\nChoose output parent folder:")
        print("  Riri creates a separate *_part folder for each split source; original files are never changed.")
        print(f"  Default: {default}")
        raw = input("Output path [Enter = default, B = browse, Q = cancel]: ").strip().strip('"')
        if raw.lower() in {"q", "quit", "cancel"}:
            return None
        if raw.lower() in {"b", "browse"}:
            selected = _browse_path("folder", default)
            if selected is None:
                print("[INFO] Browse cancelled/unavailable.")
                continue
            output = selected
        elif raw:
            output = Path(raw).expanduser().resolve()
        else:
            output = default.resolve()
        if output.exists() and not output.is_dir():
            print("[ERROR] Output path exists but is not a directory.")
            continue
        return output


def _ask_int(label: str, default: int, minimum: int = 1) -> int:
    raw = input(f"{label} [{default}]: ").strip()
    if not raw:
        return default
    try:
        value = int(raw)
        if value >= minimum:
            return value
    except ValueError:
        pass
    print(f"[WARN] Invalid value; using {default}.")
    return default


def interactive_wizard(preselected: Optional[Path] = None, pause_at_end: bool = False) -> int:
    """Friendly interactive workflow for double-click and Explorer drag-and-drop."""
    print("\n" + "=" * 72)
    print(f"  RIRI SPLITTER {TOOL_VERSION} — INTERACTIVE WORKFLOW")
    print("=" * 72)
    print("  Source selection  |  Output selection  |  Split / Dry-run / Clean")
    print("  Original source files are read-only; generated results go to output.")

    source = _choose_source(preselected)
    if source is None:
        print("[CANCEL] No source selected.")
        return 0
    output = _choose_output(source)
    if output is None:
        print("[CANCEL] No output folder selected.")
        return 0

    while True:
        print("\n" + "-" * 72)
        print(f"SOURCE : {source}")
        print(f"OUTPUT : {output}")
        print("\nSelect action:")
        print("  [1] Split source / scan folder")
        print("  [2] Dry-run preview (no output files written)")
        print("  [3] Clean generated split results in the selected output folder")
        print("  [4] Change source and output")
        print("  [Q] Exit")
        action = input("Action [1]: ").strip().lower() or "1"
        if action in {"q", "quit", "exit"}:
            print("[EXIT] Nothing else to do.")
            return 0
        if action == "4":
            source = _choose_source(None)
            if source is None:
                return 0
            output = _choose_output(source)
            if output is None:
                return 0
            continue
        if action == "3":
            parser = build_parser()
            args = parser.parse_args(["clean", str(output)])
            result = cmd_clean(args)
            if result == 0:
                again = input("Return to menu? [Y/n]: ").strip().lower()
                if again in {"n", "no"}:
                    return 0
                continue
            print("[CLEAN] Clean was not completed. Check the output folder and ownership marker.")
            continue
        if action not in {"1", "2"}:
            print("[WARN] Choose 1, 2, 3, 4, or Q.")
            continue

        dry_run = action == "2"
        print("\nSplit strategy:")
        print("  [1] Maximum budget per part (recommended)")
        print("  [2] Exact number of parts per eligible file (v2 workflow)")
        strategy = input("Strategy [1]: ").strip() or "1"
        target_parts = None
        if strategy == "2":
            target_parts = _ask_int("Exact number of parts", 4, 2)
        elif strategy != "1":
            print("[WARN] Unknown strategy; using maximum-budget mode.")
        print("\nSplit budgets (all limits remain enforced):")
        max_lines = _ask_int("Maximum lines per part", DEFAULT_MAX_LINES, 1)
        max_bytes = _ask_int("Maximum bytes per part", DEFAULT_MAX_BYTES, 1)
        max_tokens = _ask_int("Estimated tokens per part", DEFAULT_MAX_TOKENS, 1)
        threshold_lines = _ask_int("Minimum lines before splitting", DEFAULT_THRESHOLD_LINES, 0)
        threshold_bytes = _ask_int("Minimum bytes before splitting", DEFAULT_THRESHOLD_BYTES, 0)
        context_lines = DEFAULT_CONTEXT_LINES
        max_file_mb = DEFAULT_MAX_FILE_MB
        force = False
        advanced = input("Advanced options (force refresh / context size / file-size guard)? [y/N]: ").strip().lower()
        if advanced in {"y", "yes"}:
            context_lines = _ask_int("Context lines around each part", DEFAULT_CONTEXT_LINES, 0)
            raw_mb = input(f"Maximum input file size in MiB [0 disables, default {DEFAULT_MAX_FILE_MB}]: ").strip()
            if raw_mb:
                try:
                    max_file_mb = max(0.0, float(raw_mb))
                except ValueError:
                    print("[WARN] Invalid value; using default.")
            force = input("Force refresh tool-owned output? [y/N]: ").strip().lower() in {"y", "yes"}

        print("\n[REVIEW]")
        print(f"  Source          : {source}")
        print(f"  Output          : {output}")
        print(f"  Action          : {'DRY RUN' if dry_run else 'SPLIT'}")
        print(f"  Split strategy  : {'exactly ' + str(target_parts) + ' parts/file' if target_parts else 'maximum budgets'}")
        print(f"  Part budgets    : {max_lines} lines / {max_bytes} bytes / ~{max_tokens} tokens")
        print(f"  Split threshold : {threshold_lines} lines / {threshold_bytes} bytes")
        if input("Proceed? [Y/n]: ").strip().lower() in {"n", "no"}:
            print("[CANCEL] No changes made.")
            continue

        cmd = ["split", str(source), "--output", str(output),
               "--max-lines", str(max_lines), "--max-bytes", str(max_bytes),
               "--max-tokens", str(max_tokens), "--threshold-lines", str(threshold_lines),
               "--threshold-bytes", str(threshold_bytes), "--context-lines", str(context_lines),
               "--max-file-mb", str(max_file_mb)]
        if target_parts is not None:
            cmd.extend(["--parts", str(target_parts)])
        if dry_run:
            cmd.append("--dry-run")
        if force:
            cmd.append("--force")
        parser = build_parser()
        args = parser.parse_args(cmd)
        args.extensions = {("." + x.strip().lstrip("." )).lower() for x in args.extensions.split(",") if x.strip()}
        result = cmd_split(args)
        print("\n[WORKFLOW COMPLETE]")
        if result == 0:
            print("[OK] Workflow finished without reported errors.")
        else:
            print(f"[WARN] Workflow returned exit code {result}.")
        again = input("Return to menu? [Y/n]: ").strip().lower()
        if again in {"n", "no"}:
            return result


def main(argv: Optional[list[str]] = None) -> int:
    if sys.version_info < (3, 10):
        print("[ERROR] Python 3.10 or newer is required.")
        return 2
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if not raw_args or raw_args == ["--interactive"]:
        return interactive_wizard()

    # Windows Explorer passes a dropped file/folder as the first positional
    # argument. Recognize an existing path and open the same guided workflow,
    # instead of making users type the `split` subcommand.
    commands = {"split", "verify", "join", "clean"}
    first = raw_args[0].strip('"') if raw_args else ""
    if first and first not in commands and not first.startswith("-"):
        candidate = Path(first).expanduser()
        if candidate.exists():
            result = interactive_wizard(candidate.resolve(), pause_at_end=True)
            try:
                input("\nPress Enter to close this window...")
            except EOFError:
                pass
            return result

    parser = build_parser()
    args = parser.parse_args(raw_args)
    if getattr(args, "command", None) == "split":
        if args.max_lines < 1 or args.max_bytes < 1 or args.max_tokens < 1:
            parser.error("--max-lines, --max-bytes, and --max-tokens must be positive")
        if args.target_parts is not None and args.target_parts < 2:
            parser.error("--parts must be at least 2")
        if args.threshold_lines < 0 or args.threshold_bytes < 0 or args.context_lines < 0 or args.max_file_mb < 0:
            parser.error("thresholds, context lines, and --max-file-mb cannot be negative")
        args.extensions = {("." + x.strip().lstrip("." )).lower() for x in args.extensions.split(",") if x.strip()}
    return int(args.func(args))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\n[INTERRUPTED] No source files were modified.")
        raise SystemExit(130)
