@echo off & chcp 65001 >nul & set "PYTHONUTF8=1" & where py >nul 2>nul & (if not errorlevel 1 (py -3 -x "%~f0" %*) else (python -x "%~f0" %*)) & (if "%~1"=="" pause) & exit /b
"""
Smart Code Splitter & Folder Scanner v2.0 (Single-File Polyglot Batch + Python)
===============================================================================
Recursively scans a folder (or processes a single file) and splits oversized
source files into balanced, semantically clean chunks inside `{name}_part/`
directories, complete with AI-ready symbol maps, scope breadcrumbs, token
estimates, and incremental caching.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import math
import os
import re
import shutil
import sys
import tokenize
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

TOOL_ID = "smart_code_splitter_bat"
TOOL_VERSION = "2.0"
INDEX_MD_NAME = "INDEX.md"
INDEX_JSON_NAME = "index.json"
ROOT_INDEX_NAME = "AI_SPLIT_INDEX.md"

DEFAULT_THRESHOLD_LINES = 500
DEFAULT_THRESHOLD_KB = 25.0
DEFAULT_MAX_LINES = 1000
DEFAULT_NUM_PARTS = 4

SUPPORTED_EXTENSIONS = {
    ".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx",
    ".json", ".md", ".txt", ".yaml", ".yml", ".toml",
    ".html", ".css", ".scss", ".sql", ".sh", ".bash", ".ps1",
    ".go", ".rs", ".java", ".cs", ".cpp", ".c", ".h", ".hpp", ".php",
}

IGNORE_DIRS = {
    ".git", ".hg", ".svn", "__pycache__", ".venv", "venv", "env",
    "node_modules", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    ".idea", ".vscode", "dist", "build", ".eggs", ".next", ".nuxt",
    "target", "bin", "obj", "coverage",
}

COMMENT_PREFIX = {
    ".py": "#", ".pyi": "#", ".sh": "#", ".bash": "#", ".ps1": "#",
    ".yaml": "#", ".yml": "#", ".toml": "#",
    ".js": "//", ".mjs": "//", ".cjs": "//", ".ts": "//", ".jsx": "//", ".tsx": "//",
    ".go": "//", ".rs": "//", ".java": "//", ".cs": "//",
    ".cpp": "//", ".c": "//", ".h": "//", ".hpp": "//", ".php": "//",
    ".sql": "--",
}

# Tier weights: lower is better (1=top-level symbol, 2=nested/heading, 3=blank/structural)
TIER_PENALTY_RATIO = {1: 0.0, 2: 0.10, 3: 0.25}


@dataclass
class BoundaryPoint:
    """Safe 1-based line number where a new semantic block starts."""

    line: int
    tier: int = 3
    symbols: list[str] = field(default_factory=list)


@dataclass
class ScopeSpan:
    """Tracks enclosing class/container line range for AI breadcrumbs."""

    name: str
    start_line: int
    end_line: int


@dataclass
class PartResult:
    """Metadata for a single generated part file."""

    part_num: int
    filename: str
    start_line: int
    end_line: int
    line_count: int
    raw_bytes: int
    est_tokens: int
    symbols: list[str]
    enclosing_scopes: list[str] = field(default_factory=list)
    hard_cut: bool = False


@dataclass
class FileSplitSummary:
    """Summary of splitting results for one source file."""

    source_rel: str
    part_dir_rel: str
    total_lines: int
    total_bytes: int
    est_tokens: int
    split_mode: str
    sha256: str
    imports: list[str]
    parts: list[PartResult]
    cached: bool = False


def format_kb(num_bytes: int) -> str:
    return f"{num_bytes / 1024:.1f} KB"


def estimate_tokens(text: str) -> int:
    """Fast heuristic token estimator for source code (~3.8 chars/token)."""
    if not text:
        return 0
    return max(1, round(len(text) / 3.8))


def format_tokens(tokens: int) -> str:
    if tokens >= 1000:
        return f"~{tokens / 1000:.1f}k"
    return f"~{tokens}"


def detect_newline(text: str) -> str:
    if "\r\n" in text:
        return "\r\n"
    return "\n"


def is_probably_binary(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            chunk = f.read(8192)
        return b"\x00" in chunk
    except OSError:
        return True


def _attach_leading_comments(
    lines: list[str], floor_line: int, node_line: int, prefix: Optional[str]
) -> int:
    """Walk backwards from `node_line` so preceding doc/comments stay attached."""
    if not prefix:
        return node_line
    cur = node_line
    while cur - 1 >= floor_line:
        stripped = lines[cur - 2].strip()
        if stripped.startswith(prefix) or stripped.startswith("/*") or stripped.startswith("*"):
            cur -= 1
        else:
            break
    return cur


def _node_start(node: ast.AST) -> int:
    decorators = getattr(node, "decorator_list", [])
    return min([node.lineno] + [d.lineno for d in decorators])


def _python_forbidden_lines(clean_source: str) -> set[int]:
    """
    Identify 1-based lines inside multiline strings or unclosed brackets
    so blank lines there are never chosen as split points.
    """
    forbidden: set[int] = set()
    depth = 0
    try:
        tokens = tokenize.generate_tokens(io.StringIO(clean_source).readline)
        for tok in tokens:
            s_line, _ = tok.start
            e_line, _ = tok.end
            if tok.type == tokenize.STRING and e_line > s_line:
                for ln in range(s_line + 1, e_line + 1):
                    forbidden.add(ln)
            elif tok.type == tokenize.OP:
                if tok.string in "([{":
                    depth += 1
                elif tok.string in ")]}":
                    depth = max(0, depth - 1)
            elif tok.type == tokenize.NL and depth > 0:
                forbidden.add(s_line + 1)
    except (tokenize.TokenError, IndentationError):
        pass
    return forbidden


def _c_style_block_comment_lines(lines: list[str]) -> set[int]:
    """Track interior lines of /* ... */ comments to avoid mid-comment splits."""
    forbidden: set[int] = set()
    in_block = False
    for idx, line in enumerate(lines, start=1):
        if in_block:
            forbidden.add(idx)
            if "*/" in line:
                in_block = False
        elif "/*" in line and "*/" not in line[line.index("/*") + 2 :]:
            in_block = True
    return forbidden


# Multi-language regex patterns: (compiled_regex, format_label_fn)
JS_TS_PATTERNS = [
    re.compile(r"^(?P<indent>[ \t]*)(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s*\*?\s+(?P<name>[A-Za-z_$][\w$]*)"),
    re.compile(r"^(?P<indent>[ \t]*)(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+(?P<name>[A-Za-z_$][\w$]*)"),
    re.compile(r"^(?P<indent>[ \t]*)(?:export\s+)?(?:interface|type|enum)\s+(?P<name>[A-Za-z_$][\w$]*)"),
    re.compile(r"^(?P<indent>[ \t]*)(?:export\s+)?(?:const|let|var)\s+(?P<name>[A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"),
]

SQL_PATTERN = re.compile(
    r"^(?P<indent>[ \t]*)CREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMP(?:ORARY)?\s+)?"
    r"(?P<kind>TABLE|VIEW|MATERIALIZED\s+VIEW|FUNCTION|PROCEDURE|TRIGGER|INDEX)\s+"
    r"(?:IF\s+NOT\s+EXISTS\s+)?(?P<name>[`\"\[\]\w\.]+)",
    re.IGNORECASE,
)

SHELL_PS_PATTERNS = [
    re.compile(r"^(?P<indent>[ \t]*)function\s+(?P<name>[A-Za-z_][\w\-:]*)"),
    re.compile(r"^(?P<indent>[ \t]*)(?P<name>[A-Za-z_][\w\-]*)\s*\(\s*\)\s*\{"),
]

GENERIC_CODE_PATTERNS = [
    re.compile(r"^(?P<indent>[ \t]*)(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn|func)\s+(?:\([^)]*\)\s*)?(?P<name>[A-Za-z_]\w*)"),
    re.compile(r"^(?P<indent>[ \t]*)(?:pub\s+|public\s+|private\s+|protected\s+|internal\s+)?(?:abstract\s+|final\s+|static\s+)?(?:class|struct|interface|enum|trait|impl)\s+(?P<name>[A-Za-z_][\w<>,\s]*?)(?:\s*[:{]|$)"),
]


def _extract_non_python_imports(lines: list[str], ext: str) -> list[str]:
    imports: list[str] = []
    for line in lines[:250]:
        s = line.strip()
        if not s:
            continue
        if ext in {".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx"}:
            if s.startswith("import ") or "require(" in s:
                imports.append(s[:100])
        elif ext in {".go", ".rs", ".java", ".cs", ".php", ".c", ".cpp", ".h", ".hpp"}:
            if s.startswith(("import ", "use ", "using ", "#include ", "require", "namespace ")):
                imports.append(s[:100])
        elif ext in {".sh", ".bash", ".ps1"}:
            if s.startswith(("source ", ". ", "Import-Module ")):
                imports.append(s[:100])
    return imports


def collect_safe_boundaries(
    source_text: str, ext: str, total_lines: int
) -> tuple[list[BoundaryPoint], list[ScopeSpan], list[str], str]:
    """
    Collect prioritized safe line boundaries, enclosing class scopes,
    and import summaries.
    """
    clean_source = source_text.lstrip("\ufeff")
    lines = clean_source.splitlines()
    ext_l = ext.lower()
    comment_pfx = COMMENT_PREFIX.get(ext_l)

    point_map: dict[int, BoundaryPoint] = {1: BoundaryPoint(line=1, tier=1)}
    scopes: list[ScopeSpan] = []
    imports: list[str] = []
    forbidden_lines: set[int] = set()
    mode = "text-semantic"

    def add_point(line_no: int, tier: int = 3, symbol: Optional[str] = None) -> None:
        if not (1 <= line_no <= total_lines):
            return
        bp = point_map.get(line_no)
        if bp is None:
            bp = BoundaryPoint(line=line_no, tier=tier)
            point_map[line_no] = bp
        else:
            bp.tier = min(bp.tier, tier)
        if symbol and symbol not in bp.symbols:
            bp.symbols.append(symbol)

    if ext_l in {".py", ".pyi"}:
        forbidden_lines = _python_forbidden_lines(clean_source)
        try:
            tree = ast.parse(clean_source)
            mode = "python-ast"
            prev_end = 1
            for node in tree.body:
                raw_start = _node_start(node)
                safe_start = _attach_leading_comments(lines, prev_end, raw_start, "#")
                node_end = getattr(node, "end_lineno", None) or raw_start

                if isinstance(node, ast.Import):
                    names = ", ".join(alias.name for alias in node.names)
                    imports.append(f"import {names}")
                    add_point(safe_start, tier=2)
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    dots = "." * node.level
                    names = ", ".join(alias.name for alias in node.names[:5])
                    if len(node.names) > 5:
                        names += ", ..."
                    imports.append(f"from {dots}{mod} import {names}")
                    add_point(safe_start, tier=2)
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                    add_point(safe_start, tier=1, symbol=f"{prefix} {node.name}()")
                elif isinstance(node, ast.ClassDef):
                    add_point(safe_start, tier=1, symbol=f"class {node.name}")
                    scopes.append(ScopeSpan(name=f"class {node.name}", start_line=safe_start, end_line=node_end))
                    child_floor = raw_start + 1
                    for child in node.body:
                        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                            c_raw = _node_start(child)
                            c_safe = _attach_leading_comments(lines, child_floor, c_raw, "#")
                            c_end = getattr(child, "end_lineno", None) or c_raw
                            kind = "class" if isinstance(child, ast.ClassDef) else (
                                "async def" if isinstance(child, ast.AsyncFunctionDef) else "def"
                            )
                            suffix = "" if isinstance(child, ast.ClassDef) else "()"
                            add_point(c_safe, tier=2, symbol=f"{kind} {node.name}.{child.name}{suffix}")
                            if isinstance(child, ast.ClassDef):
                                scopes.append(ScopeSpan(
                                    name=f"class {node.name}.{child.name}",
                                    start_line=c_safe,
                                    end_line=c_end,
                                ))
                            child_floor = c_end + 1
                else:
                    add_point(safe_start, tier=2)

                prev_end = node_end + 1
        except SyntaxError:
            mode = "text-semantic (syntax-fallback)"
    else:
        imports = _extract_non_python_imports(lines, ext_l)
        if ext_l in {".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx", ".css", ".scss", ".java", ".cs", ".cpp", ".c", ".h", ".hpp", ".go", ".rs", ".php"}:
            forbidden_lines = _c_style_block_comment_lines(lines)

        prev_sym_end = 1
        for idx, line in enumerate(lines, start=1):
            if idx in forbidden_lines:
                continue
            stripped = line.strip()
            if not stripped:
                continue

            matched_sym: Optional[str] = None
            tier = 2

            if ext_l == ".md" and stripped.startswith("#"):
                m = re.match(r"^(#{1,4})\s+(.+)", stripped)
                if m:
                    level = len(m.group(1))
                    tier = 1 if level <= 2 else 2
                    matched_sym = stripped[:64]
            elif ext_l in {".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx"}:
                mode = "js-ts-semantic"
                for pat in JS_TS_PATTERNS:
                    m = pat.match(line)
                    if m:
                        tier = 1 if not m.group("indent") else 2
                        matched_sym = m.group("name")
                        break
            elif ext_l == ".sql":
                mode = "sql-semantic"
                m = SQL_PATTERN.match(line)
                if m:
                    tier = 1
                    matched_sym = f"{m.group('kind').upper()} {m.group('name')}"
            elif ext_l in {".sh", ".bash", ".ps1"}:
                mode = "shell-semantic"
                for pat in SHELL_PS_PATTERNS:
                    m = pat.match(line)
                    if m:
                        tier = 1 if not m.group("indent") else 2
                        matched_sym = f"fn {m.group('name')}()"
                        break
            elif ext_l in {".go", ".rs", ".java", ".cs", ".cpp", ".c", ".h", ".hpp", ".php"}:
                mode = "code-regex-semantic"
                for pat in GENERIC_CODE_PATTERNS:
                    m = pat.match(line)
                    if m:
                        tier = 1 if not m.group("indent") else 2
                        matched_sym = m.group("name").strip()[:60]
                        break

            if matched_sym:
                safe_ln = _attach_leading_comments(lines, prev_sym_end, idx, comment_pfx)
                add_point(safe_ln, tier=tier, symbol=matched_sym)
                prev_sym_end = idx + 1

    # Register blank lines & closing top-level braces as Tier 3 soft boundaries
    for idx, line in enumerate(lines, start=1):
        next_ln = idx + 1
        if next_ln > total_lines or next_ln in forbidden_lines:
            continue
        stripped = line.strip()
        if not stripped:
            add_point(next_ln, tier=3)
        elif line in {"}", "};", "},", "]", "],"}:
            add_point(next_ln, tier=2)

    sorted_points = [point_map[ln] for ln in sorted(point_map.keys())]
    return sorted_points, scopes, imports, mode


def _partition_balanced_target(
    boundaries: list[BoundaryPoint],
    total_lines: int,
    desired_parts: int,
    hard_cap: Optional[int] = None,
) -> tuple[list[tuple[int, int]], set[int]]:
    """
    Divide `[1..total_lines]` proportionally into `desired_parts` chunks by
    snapping each ideal split point to the best-scoring safe boundary
    (balancing semantic tier and proximity to target).
    Returns `(ranges, hard_cut_part_indices)`.
    """
    desired_parts = max(1, min(desired_parts, total_lines))
    if desired_parts == 1:
        return [(1, total_lines)], set()

    ranges: list[tuple[int, int]] = []
    hard_cuts: set[int] = set()
    cur_start = 1

    for part_idx in range(1, desired_parts):
        if cur_start > total_lines:
            break

        remaining_lines = total_lines - cur_start + 1
        remaining_parts = desired_parts - part_idx + 1
        ideal_len = remaining_lines / remaining_parts
        ideal_next = cur_start + round(ideal_len)

        min_next = cur_start + 1
        max_next = total_lines - (remaining_parts - 1) + 1
        if min_next > max_next:
            break

        cap_next = min(max_next, cur_start + hard_cap) if hard_cap is not None else max_next

        candidates = [bp for bp in boundaries if min_next <= bp.line <= cap_next]
        if candidates:
            def score(bp: BoundaryPoint) -> tuple[float, int, int]:
                tier_pen = TIER_PENALTY_RATIO.get(bp.tier, 0.25) * max(ideal_len, 20.0)
                return (abs(bp.line - ideal_next) + tier_pen, bp.tier, bp.line)

            best = min(candidates, key=score)
            next_start = best.line
        else:
            # No safe boundary within cap: allow a soft overflow up to 1.35x cap
            # to avoid hard-cutting mid-function/string whenever possible.
            soft_limit = (
                min(max_next, cur_start + int(hard_cap * 1.35))
                if hard_cap is not None
                else max_next
            )
            later = [bp for bp in boundaries if cap_next < bp.line <= soft_limit]
            if later:
                next_start = later[0].line
            else:
                next_start = max(min_next, min(ideal_next, cap_next))
                hard_cuts.add(part_idx)

        ranges.append((cur_start, next_start - 1))
        cur_start = next_start

    if cur_start <= total_lines:
        ranges.append((cur_start, total_lines))

    return ranges, hard_cuts


def partition_by_max_lines(
    boundaries: list[BoundaryPoint], total_lines: int, max_lines: int
) -> tuple[list[tuple[int, int]], set[int]]:
    """
    Compute the minimum parts needed (`ceil(total_lines / max_lines)`) and
    distribute proportionally across safe boundaries. Stops automatically if
    an unbreakable giant block prevents further reduction.
    """
    max_lines = max(1, max_lines)
    if total_lines <= max_lines:
        return [(1, total_lines)], set()

    desired_parts = math.ceil(total_lines / max_lines)
    best_ranges: list[tuple[int, int]] = [(1, total_lines)]
    best_hard_cuts: set[int] = set()
    best_max_len = total_lines
    stagnant_steps = 0

    while desired_parts <= total_lines:
        ranges, hard_cuts = _partition_balanced_target(
            boundaries=boundaries,
            total_lines=total_lines,
            desired_parts=desired_parts,
            hard_cap=max_lines,
        )
        max_actual_len = max(end - start + 1 for start, end in ranges)

        if max_actual_len < best_max_len:
            best_max_len = max_actual_len
            best_ranges = ranges
            best_hard_cuts = hard_cuts
            stagnant_steps = 0
        else:
            stagnant_steps += 1

        if max_actual_len <= max_lines or stagnant_steps >= 3:
            return best_ranges, best_hard_cuts
        desired_parts += 1

    return best_ranges, best_hard_cuts


def partition_by_num_parts(
    boundaries: list[BoundaryPoint], total_lines: int, num_parts: int
) -> tuple[list[tuple[int, int]], set[int]]:
    return _partition_balanced_target(
        boundaries=boundaries,
        total_lines=total_lines,
        desired_parts=num_parts,
        hard_cap=None,
    )


def _read_tool_meta(path: Path) -> Optional[dict]:
    marker = path / INDEX_JSON_NAME
    if not marker.is_file():
        return None
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
        if data.get("generated_by") == TOOL_ID:
            return data
    except Exception:
        pass
    return None


def _is_tool_part_dir(path: Path) -> bool:
    return _read_tool_meta(path) is not None


def _count_stems_in_dir(directory: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    try:
        for entry in directory.iterdir():
            if entry.is_file() and entry.suffix.lower() in SUPPORTED_EXTENSIONS:
                counts[entry.stem] = counts.get(entry.stem, 0) + 1
    except OSError:
        pass
    return counts


def resolve_part_dir(file_path: Path, stem_counts: dict[str, int]) -> Path:
    """Use `{name}_part`, disambiguating with extension if sibling stems collide."""
    if stem_counts.get(file_path.stem, 0) > 1:
        ext_tag = file_path.suffix.lstrip(".")
        return file_path.parent / f"{file_path.stem}_{ext_tag}_part"
    return file_path.parent / f"{file_path.stem}_part"


def _summary_from_cache(
    meta: dict, src_path: Path, base_dir: Path, part_dir: Path
) -> FileSplitSummary:
    parts = [
        PartResult(
            part_num=p["part_num"],
            filename=p["filename"],
            start_line=p["start_line"],
            end_line=p["end_line"],
            line_count=p["line_count"],
            raw_bytes=p["raw_bytes"],
            est_tokens=p.get("est_tokens", max(1, round(p["raw_bytes"] / 3.8))),
            symbols=p.get("symbols", []),
            enclosing_scopes=p.get("enclosing_scopes", []),
            hard_cut=p.get("hard_cut", False),
        )
        for p in meta.get("parts", [])
    ]
    return FileSplitSummary(
        source_rel=src_path.relative_to(base_dir).as_posix(),
        part_dir_rel=part_dir.relative_to(base_dir).as_posix(),
        total_lines=meta["total_lines"],
        total_bytes=meta["total_bytes"],
        est_tokens=meta.get("est_tokens", sum(p.est_tokens for p in parts)),
        split_mode=meta["split_mode"],
        sha256=meta["sha256"],
        imports=meta.get("imports", []),
        parts=parts,
        cached=True,
    )


def split_single_file(
    src_path: Path,
    base_dir: Path,
    part_dir: Path,
    mode: str,
    value: int,
    include_header: bool,
    dry_run: bool,
    force: bool = False,
) -> Optional[FileSplitSummary]:
    """
    Split `src_path` into balanced, semantically clean chunks inside `part_dir`.
    Returns `None` if the file is empty or produces only 1 part.
    """
    if is_probably_binary(src_path):
        return None

    raw_bytes = src_path.read_bytes()
    if not raw_bytes:
        return None

    try:
        source_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return None

    lines_keepends = source_text.splitlines(keepends=True)
    total_lines = len(lines_keepends)
    if total_lines <= 1:
        return None

    src_sha = hashlib.sha256(raw_bytes).hexdigest()
    config_sig = f"v={TOOL_VERSION}|mode={mode}|val={value}|hdr={int(include_header)}"

    # Incremental cache check
    if not force and not dry_run and part_dir.is_dir():
        cached_meta = _read_tool_meta(part_dir)
        if (
            cached_meta
            and cached_meta.get("sha256") == src_sha
            and cached_meta.get("config_sig") == config_sig
            and all((part_dir / p["filename"]).is_file() for p in cached_meta.get("parts", []))
        ):
            return _summary_from_cache(cached_meta, src_path, base_dir, part_dir)

    boundary_points, scopes, imports, split_mode = collect_safe_boundaries(
        source_text, src_path.suffix, total_lines
    )

    if mode == "parts":
        ranges, hard_cuts = partition_by_num_parts(boundary_points, total_lines, value)
        mode_label = f"{split_mode} (balanced parts={value})"
    else:
        ranges, hard_cuts = partition_by_max_lines(boundary_points, total_lines, value)
        mode_label = f"{split_mode} (balanced max_lines={value})"

    # Skip splitting when only 1 part would be produced
    if len(ranges) <= 1:
        if not dry_run and part_dir.exists() and _is_tool_part_dir(part_dir):
            shutil.rmtree(part_dir)
        return None

    # Lossless integrity verification
    reconstructed = "".join(
        "".join(lines_keepends[s - 1 : e]) for s, e in ranges
    )
    if reconstructed != source_text:
        raise RuntimeError(f"Lossless verification failed for {src_path}")

    if not dry_run:
        if part_dir.exists():
            if _is_tool_part_dir(part_dir):
                shutil.rmtree(part_dir)
            else:
                raise RuntimeError(
                    f"Refusing to overwrite non-tool directory: {part_dir}"
                )
        part_dir.mkdir(parents=True, exist_ok=True)

    total_parts = len(ranges)
    pad_part = max(2, len(str(total_parts)))
    pad_line = max(4, len(str(total_lines)))
    prefix = COMMENT_PREFIX.get(src_path.suffix.lower())
    nl = detect_newline(source_text)
    total_tokens = estimate_tokens(source_text)

    # Pre-collect per-part metadata so header can include PREV/NEXT navigation
    parts_meta: list[PartResult] = []
    part_slices: list[str] = []
    part_sym_with_lines: list[list[str]] = []
    full_symbol_map: list[tuple[int, str, str]] = []  # (line, symbol, part_tag)

    for idx, (start_ln, end_ln) in enumerate(ranges, start=1):
        part_syms: list[str] = []
        sym_lines: list[str] = []
        part_tag = f"Part {idx:0{pad_part}d}"

        for bp in boundary_points:
            if start_ln <= bp.line <= end_ln:
                for sym in bp.symbols:
                    if sym not in part_syms:
                        part_syms.append(sym)
                        sym_lines.append(f"L{bp.line}:{sym}")
                        full_symbol_map.append((bp.line, sym, part_tag))

        enclosing = [
            f"{sc.name} (L{sc.start_line}-L{sc.end_line})"
            for sc in scopes
            if sc.start_line < start_ln <= sc.end_line
        ]

        part_filename = (
            f"{src_path.stem}_part_{idx:0{pad_part}d}"
            f"_L{start_ln:0{pad_line}d}-L{end_ln:0{pad_line}d}{src_path.suffix}"
        )
        raw_slice = "".join(lines_keepends[start_ln - 1 : end_ln])
        slice_bytes = len(raw_slice.encode("utf-8"))
        slice_tokens = estimate_tokens(raw_slice)

        parts_meta.append(
            PartResult(
                part_num=idx,
                filename=part_filename,
                start_line=start_ln,
                end_line=end_ln,
                line_count=end_ln - start_ln + 1,
                raw_bytes=slice_bytes,
                est_tokens=slice_tokens,
                symbols=part_syms,
                enclosing_scopes=enclosing,
                hard_cut=(idx in hard_cuts),
            )
        )
        part_slices.append(raw_slice)
        part_sym_with_lines.append(sym_lines)

    index_rows: list[str] = []
    for i, p in enumerate(parts_meta):
        sym_lines = part_sym_with_lines[i]
        sym_cell = ", ".join(f"`{s}`" for s in sym_lines[:6])
        if len(sym_lines) > 6:
            sym_cell += f" (+{len(sym_lines) - 6} more)"
        if p.enclosing_scopes:
            scope_note = f"*[in {p.enclosing_scopes[-1]}]* "
            sym_cell = scope_note + (sym_cell or "(continuation)")
        if p.hard_cut:
            sym_cell = f"{sym_cell} **[hard-cut]**"

        index_rows.append(
            f"| {p.part_num:0{pad_part}d}/{total_parts:0{pad_part}d} "
            f"| [`{p.filename}`](./{p.filename}) "
            f"| `L{p.start_line}-L{p.end_line}` | {p.line_count} "
            f"| {format_kb(p.raw_bytes)} | {format_tokens(p.est_tokens)} "
            f"| {sym_cell or '-'} |"
        )

        if not dry_run:
            header = ""
            if include_header and prefix:
                sym_inline = ", ".join(sym_lines[:10])
                if len(sym_lines) > 10:
                    sym_inline += f" (+{len(sym_lines) - 10} more)"

                prev_info = (
                    f"part_{parts_meta[i - 1].part_num:0{pad_part}d} "
                    f"(ends: {parts_meta[i - 1].symbols[-1] if parts_meta[i - 1].symbols else 'L' + str(parts_meta[i - 1].end_line)})"
                    if i > 0 else "START"
                )
                next_info = (
                    f"part_{parts_meta[i + 1].part_num:0{pad_part}d} "
                    f"(starts: {parts_meta[i + 1].symbols[0] if parts_meta[i + 1].symbols else 'L' + str(parts_meta[i + 1].start_line)})"
                    if i + 1 < total_parts else "END"
                )

                header_lines = [
                    f"{prefix} {src_path.name} PART {p.part_num:0{pad_part}d}/{total_parts:0{pad_part}d} "
                    f"| ORIG L{p.start_line}-L{p.end_line}/{total_lines} "
                    f"| {format_tokens(p.est_tokens)} tok | SHA:{src_sha[:12]} | READ-ONLY SPLIT",
                    f"{prefix} NAV: PREV={prev_info} | NEXT={next_info}",
                ]
                if p.enclosing_scopes:
                    header_lines.append(f"{prefix} SCOPE: continues inside {' > '.join(p.enclosing_scopes)}")
                header_lines.append(f"{prefix} SYMS: {sym_inline or '(top-level / continuation)'}")
                header = nl.join(header_lines) + nl + nl

            # Write with newline="" to preserve original LF/CRLF without double-CR on Windows
            with open(part_dir / p.filename, "w", encoding="utf-8", newline="") as fh:
                fh.write(header + part_slices[i])

    summary = FileSplitSummary(
        source_rel=src_path.relative_to(base_dir).as_posix(),
        part_dir_rel=part_dir.relative_to(base_dir).as_posix(),
        total_lines=total_lines,
        total_bytes=len(raw_bytes),
        est_tokens=total_tokens,
        split_mode=mode_label,
        sha256=src_sha,
        imports=imports,
        parts=parts_meta,
    )

    if not dry_run:
        md_sections = [
            f"# Split Index: `{src_path.name}`",
            "",
            f"- **Original File:** `{summary.source_rel}`",
            f"- **Total Size:** {format_kb(summary.total_bytes)} ({total_lines:,} lines, {format_tokens(total_tokens)} tokens)",
            f"- **Total Parts:** {total_parts}",
            f"- **Split Mode:** `{mode_label}`",
            f"- **SHA-256:** `{src_sha[:16]}`",
            "",
            "## Parts Overview",
            "",
            "| Part | File | Orig Lines | Lines | Size | Est. Tokens | Scope & Symbols |",
            "| :---: | :--- | :---: | ---: | ---: | ---: | :--- |",
            *index_rows,
            "",
        ]

        if imports:
            md_sections.extend([
                "## Imports & Dependencies",
                "",
                *(f"- `{imp}`" for imp in imports[:30]),
            ])
            if len(imports) > 30:
                md_sections.append(f"- *(+{len(imports) - 30} more imports)*")
            md_sections.append("")

        if full_symbol_map:
            md_sections.extend([
                "## Full Symbol Jump Map",
                "",
                "| Orig Line | Symbol | Located In |",
                "| ---: | :--- | :---: |",
                *(f"| `L{ln}` | `{sym}` | {ptag} |" for ln, sym, ptag in full_symbol_map),
                "",
            ])

        with open(part_dir / INDEX_MD_NAME, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(md_sections))

        meta_json = {
            "generated_by": TOOL_ID,
            "tool_version": TOOL_VERSION,
            "config_sig": config_sig,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "source_file": summary.source_rel,
            "sha256": src_sha,
            "total_lines": total_lines,
            "total_bytes": summary.total_bytes,
            "est_tokens": total_tokens,
            "split_mode": mode_label,
            "imports": imports,
            "parts": [
                {
                    "part_num": p.part_num,
                    "filename": p.filename,
                    "start_line": p.start_line,
                    "end_line": p.end_line,
                    "line_count": p.line_count,
                    "raw_bytes": p.raw_bytes,
                    "est_tokens": p.est_tokens,
                    "symbols": p.symbols,
                    "enclosing_scopes": p.enclosing_scopes,
                    "hard_cut": p.hard_cut,
                }
                for p in parts_meta
            ],
        }
        with open(part_dir / INDEX_JSON_NAME, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(meta_json, fh, indent=2)

    return summary


def clean_outputs(root_dir: Path, dry_run: bool) -> None:
    """Remove all generated `*_part` folders and `AI_SPLIT_INDEX.md`."""
    removed = 0
    for dirpath, dirnames, _ in os.walk(root_dir):
        for dname in list(dirnames):
            candidate = Path(dirpath) / dname
            if dname.endswith("_part") and _is_tool_part_dir(candidate):
                rel = candidate.relative_to(root_dir).as_posix()
                if dry_run:
                    print(f"[DRY-RUN] Would remove: {rel}/")
                else:
                    shutil.rmtree(candidate)
                    print(f"[CLEAN]   Removed: {rel}/")
                dirnames.remove(dname)
                removed += 1

    root_idx = root_dir / ROOT_INDEX_NAME
    if root_idx.is_file():
        if dry_run:
            print(f"[DRY-RUN] Would remove: {ROOT_INDEX_NAME}")
        else:
            root_idx.unlink()
            print(f"[CLEAN]   Removed: {ROOT_INDEX_NAME}")

    print(f"\nDone. Matched {removed} generated part folder(s).")


def run_scanner(
    target: Path,
    mode: str,
    value: int,
    threshold_lines: int,
    threshold_kb: float,
    include_header: bool,
    dry_run: bool,
    force: bool = False,
) -> None:
    """Scan a directory or split a single file into >= 2 balanced parts."""
    intact_files: list[tuple[str, int, int, int]] = []  # (rel, bytes, lines, est_tok)

    if target.is_file():
        base_dir = target.parent
        candidates = [(target, target.stat().st_size, 0, 0)]
        write_root_index = False
    else:
        base_dir = target
        candidates = []
        write_root_index = True
        threshold_bytes = int(threshold_kb * 1024)

        for dirpath, dirnames, filenames in os.walk(base_dir):
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in IGNORE_DIRS and not d.endswith("_part")
            )
            for fname in sorted(filenames):
                if fname == ROOT_INDEX_NAME:
                    continue
                fpath = Path(dirpath) / fname
                if fpath.suffix.lower() not in SUPPORTED_EXTENSIONS:
                    continue
                if is_probably_binary(fpath):
                    continue
                try:
                    raw_b = fpath.read_bytes()
                    text = raw_b.decode("utf-8")
                except (OSError, UnicodeDecodeError):
                    continue

                size_b = len(raw_b)
                line_cnt = len(text.splitlines())
                est_tok = estimate_tokens(text)
                if size_b >= threshold_bytes or line_cnt >= threshold_lines:
                    candidates.append((fpath, size_b, line_cnt, est_tok))
                else:
                    intact_files.append(
                        (fpath.relative_to(base_dir).as_posix(), size_b, line_cnt, est_tok)
                    )

    stems_cache: dict[Path, dict[str, int]] = {}
    summaries: list[FileSplitSummary] = []

    for fpath, size_b, line_cnt, est_tok in candidates:
        if fpath.parent not in stems_cache:
            stems_cache[fpath.parent] = _count_stems_in_dir(fpath.parent)
        part_dir = resolve_part_dir(fpath, stems_cache[fpath.parent])

        summary = split_single_file(
            src_path=fpath,
            base_dir=base_dir,
            part_dir=part_dir,
            mode=mode,
            value=value,
            include_header=include_header,
            dry_run=dry_run,
            force=force,
        )
        if summary is None:
            if line_cnt == 0 and fpath.is_file():
                try:
                    t = fpath.read_text(encoding="utf-8")
                    line_cnt = len(t.splitlines())
                    est_tok = estimate_tokens(t)
                except Exception:
                    pass
            intact_files.append(
                (fpath.relative_to(base_dir).as_posix(), size_b, line_cnt, est_tok)
            )
            continue

        summaries.append(summary)
        tag = "[DRY-RUN]" if dry_run else ("[CACHED] " if summary.cached else "[SPLIT]  ")
        hc_warn = " [contains hard-cut]" if any(p.hard_cut for p in summary.parts) else ""
        print(
            f"{tag} {summary.source_rel} ({format_kb(summary.total_bytes)}, "
            f"{summary.total_lines:,}L, {format_tokens(summary.est_tokens)} tok) -> "
            f"{summary.part_dir_rel}/ ({len(summary.parts)} parts){hc_warn}"
        )

    if write_root_index and not dry_run:
        total_split_tok = sum(s.est_tokens for s in summaries)
        total_intact_tok = sum(x[3] for x in intact_files)
        root_lines = [
            f"# AI Codebase Split Index (`{base_dir.name}`)",
            "",
            "> **AI Navigation Guide:** Read this index first. For any split file below, open its `INDEX.md` to inspect the **Full Symbol Jump Map** and **Imports**, then read only the specific `part_XX` file(s) needed.",
            "",
            f"- **Generated (UTC):** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')}",
            f"- **Threshold:** >= {threshold_kb:.1f} KB or >= {threshold_lines} lines",
            f"- **Split Files:** {len(summaries)} ({format_tokens(total_split_tok)} tokens total)",
            f"- **Intact Files (read directly):** {len(intact_files)} ({format_tokens(total_intact_tok)} tokens total)",
            "",
            "## Split Files",
            "",
            "| Original File | Size | Lines | Est. Tokens | Parts | Split Index |",
            "|---|---:|---:|---:|---:|---|",
        ]
        for s in sorted(summaries, key=lambda x: x.total_bytes, reverse=True):
            idx_rel = f"{s.part_dir_rel}/{INDEX_MD_NAME}".replace("\\", "/")
            root_lines.append(
                f"| `{s.source_rel}` | {format_kb(s.total_bytes)} "
                f"| {s.total_lines:,} | {format_tokens(s.est_tokens)} "
                f"| {len(s.parts)} | [`{idx_rel}`](./{idx_rel}) |"
            )
        if not summaries:
            root_lines.append("| *(none)* | - | - | - | - | - |")

        if intact_files:
            root_lines.extend([
                "",
                "## Intact Files (Read Directly)",
                "",
                "| File | Size | Lines | Est. Tokens |",
                "|---|---:|---:|---:|",
            ])
            for rel, sz, ln, tok in sorted(intact_files, key=lambda x: x[0])[:100]:
                root_lines.append(
                    f"| `{rel}` | {format_kb(sz)} | {ln:,} | {format_tokens(tok)} |"
                )
            if len(intact_files) > 100:
                root_lines.append(f"| *(+{len(intact_files) - 100} more intact files)* | - | - | - |")

        root_lines.append("")
        with open(base_dir / ROOT_INDEX_NAME, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(root_lines))
        print(f"[INDEX]   Master index written to {ROOT_INDEX_NAME}")

    cached_cnt = sum(1 for s in summaries if s.cached)
    fresh_cnt = len(summaries) - cached_cnt
    print(
        f"\nCompleted: {fresh_cnt} split, {cached_cnt} cached (unchanged), "
        f"{len(intact_files)} kept intact."
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smart_code_splitter.bat",
        description="Split oversized monolith scripts into AI-friendly, semantically clean parts.",
    )
    parser.add_argument(
        "target",
        nargs="?",
        default=None,
        help="Target folder or file (default: current script directory).",
    )
    mode_grp = parser.add_mutually_exclusive_group()
    mode_grp.add_argument(
        "--max-lines",
        type=int,
        default=None,
        help=f"Balanced split ceiling per part (default: {DEFAULT_MAX_LINES}).",
    )
    mode_grp.add_argument(
        "--parts",
        type=int,
        default=None,
        help=f"Balanced split into fixed number of parts (e.g. {DEFAULT_NUM_PARTS}).",
    )
    parser.add_argument(
        "--threshold-lines",
        type=int,
        default=DEFAULT_THRESHOLD_LINES,
        help=f"Minimum lines to trigger split in folder mode (default: {DEFAULT_THRESHOLD_LINES}).",
    )
    parser.add_argument(
        "--threshold-kb",
        type=float,
        default=DEFAULT_THRESHOLD_KB,
        help=f"Minimum KB to trigger split in folder mode (default: {DEFAULT_THRESHOLD_KB}).",
    )
    parser.add_argument("--no-header", action="store_true", help="Omit AI context headers from part files.")
    parser.add_argument("--force", action="store_true", help="Force re-splitting even if cached SHA-256 matches.")
    parser.add_argument("--dry-run", action="store_true", help="Preview split plan without writing files.")
    parser.add_argument("--clean", action="store_true", help="Remove all generated *_part folders and AI_SPLIT_INDEX.md.")
    return parser


def main() -> int:
    script_dir = Path(__file__).resolve().parent

    # CLI mode when any arguments are passed
    if len(sys.argv) > 1:
        parser = build_arg_parser()
        ns = parser.parse_args()
        target = Path(ns.target).expanduser().resolve() if ns.target else script_dir

        if not target.exists():
            print(f"[ERROR] Path not found: {target}")
            return 1

        if ns.clean:
            clean_outputs(target if target.is_dir() else target.parent, dry_run=ns.dry_run)
            return 0

        if ns.parts is not None:
            mode, value = "parts", max(2, ns.parts)
        else:
            mode, value = "max_lines", max(50, ns.max_lines or DEFAULT_MAX_LINES)

        run_scanner(
            target=target,
            mode=mode,
            value=value,
            threshold_lines=max(1, ns.threshold_lines),
            threshold_kb=max(0.1, ns.threshold_kb),
            include_header=not ns.no_header,
            dry_run=ns.dry_run,
            force=ns.force,
        )
        return 0

    # Interactive mode (double-click / no arguments)
    print("=" * 68)
    print(f"  SMART CODE SPLITTER FOR AI v{TOOL_VERSION} (BALANCED & SEMANTIC SAFE)")
    print("=" * 68)
    raw_target = input(f"Target folder or file [Enter = {script_dir}]: ").strip().strip('"')
    target = Path(raw_target).expanduser().resolve() if raw_target else script_dir

    if not target.exists():
        print(f"[ERROR] Path not found: {target}")
        return 1

    print("\nSelect action / split mode:")
    print(f"  [1] Balanced split up to max lines/part (default ceiling: {DEFAULT_MAX_LINES})")
    print(f"  [2] Balanced split into fixed number of parts (default: {DEFAULT_NUM_PARTS} parts)")
    print("  [3] Dry-run preview (no files written)")
    print("  [4] Clean all generated *_part folders and AI_SPLIT_INDEX.md")
    choice = input("Choice [Enter = 1]: ").strip()

    if choice == "4":
        clean_outputs(target if target.is_dir() else target.parent, dry_run=False)
        return 0

    dry_run = choice == "3"
    mode = "max_lines"
    value = DEFAULT_MAX_LINES

    if choice == "2":
        mode = "parts"
        p_in = input(f"Number of parts [Enter = {DEFAULT_NUM_PARTS}]: ").strip()
        value = int(p_in) if p_in.isdigit() and int(p_in) >= 2 else DEFAULT_NUM_PARTS
    else:
        l_in = input(f"Max lines ceiling per part [Enter = {DEFAULT_MAX_LINES}]: ").strip()
        value = int(l_in) if l_in.isdigit() and int(l_in) >= 50 else DEFAULT_MAX_LINES

    thresh_lines = DEFAULT_THRESHOLD_LINES
    if target.is_dir():
        t_in = input(
            f"Minimum file lines to trigger split [Enter = {DEFAULT_THRESHOLD_LINES}]: "
        ).strip()
        if t_in.isdigit() and int(t_in) >= 50:
            thresh_lines = int(t_in)

    print("")
    run_scanner(
        target=target,
        mode=mode,
        value=value,
        threshold_lines=thresh_lines,
        threshold_kb=DEFAULT_THRESHOLD_KB,
        include_header=True,
        dry_run=dry_run,
        force=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())