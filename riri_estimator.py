"""Background preflight estimates for Riri Splitter."""
from __future__ import annotations

import fnmatch
import io
import math
import os
import tokenize
from pathlib import Path
from typing import Any

import riri_engine as engine

SAMPLE_BYTES = 64 * 1024


def _decode_sample(raw: bytes, encoding: str, path: Path) -> str:
    # Check UTF-32 before UTF-16 because the little-endian UTF-32 BOM starts
    # with the UTF-16LE BOM bytes.
    if raw.startswith(b"\xff\xfe\x00\x00"):
        payload, codec = raw[4:], "utf-32-le"
    elif raw.startswith(b"\x00\x00\xfe\xff"):
        payload, codec = raw[4:], "utf-32-be"
    elif raw.startswith(b"\xef\xbb\xbf"):
        payload, codec = raw[3:], "utf-8"
    elif raw.startswith(b"\xff\xfe"):
        payload, codec = raw[2:], "utf-16-le"
    elif raw.startswith(b"\xfe\xff"):
        payload, codec = raw[2:], "utf-16-be"
    else:
        payload = raw
        codec = encoding if encoding.lower() != "auto" else "utf-8"
        if encoding.lower() == "auto" and path.suffix.lower() in {".py", ".pyi"}:
            try:
                codec, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
            except (SyntaxError, UnicodeDecodeError):
                codec = "utf-8"
    try:
        return payload.decode(codec, errors="replace")
    except (LookupError, UnicodeError):
        return payload.decode("utf-8", errors="replace")

def estimate_source(source: str | Path, output: str | Path, settings: dict[str, Any]) -> dict[str, Any]:
    source_path = Path(source).expanduser().resolve()
    output_path = Path(output).expanduser().resolve()
    raw_extensions = str(settings.get("extensions", "")).strip()
    extensions = (
        {("." + item.strip().lstrip(".")).lower() for item in raw_extensions.split(",") if item.strip()}
        if raw_extensions else set(engine.SUPPORTED_EXTENSIONS)
    )
    filter_extensions = settings.get("filter_extensions", True) is True
    include_subfolders = settings.get("include_subfolders", True) is True
    patterns = [item.strip() for item in str(settings.get("ignore_patterns", "")).split(",") if item.strip()]
    max_file_mb = float(settings.get("max_file_mb", 128) or 0)
    if not math.isfinite(max_file_mb) or max_file_mb < 0:
        raise ValueError("Maximum file size must be a finite, non-negative number.")
    max_file_bytes = max_file_mb * 1024 * 1024 if max_file_mb > 0 else 0
    paths: list[Path] = []

    if source_path.is_file():
        paths = [source_path]
    elif source_path.is_dir():
        for current, directories, filenames in os.walk(source_path):
            current_path = Path(current)
            if not include_subfolders and current_path == source_path:
                directories[:] = []
            kept = []
            for name in directories:
                child = current_path / name
                if child.is_symlink():
                    continue
                relative = str(child.relative_to(source_path))
                child_resolved = child.resolve()
                ignored = (
                    name in engine.DEFAULT_IGNORED_DIRS
                    or any(fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(relative, pattern) for pattern in patterns)
                    or child_resolved == output_path
                    or output_path in child_resolved.parents
                )
                if not ignored:
                    kept.append(name)
            directories[:] = kept
            for filename in filenames:
                candidate = current_path / filename
                if candidate.is_symlink():
                    continue
                if filter_extensions and candidate.suffix.lower() not in extensions:
                    continue
                relative = str(candidate.relative_to(source_path))
                if any(fnmatch.fnmatch(filename, pattern) or fnmatch.fnmatch(relative, pattern) for pattern in patterns):
                    continue
                candidate_resolved = candidate.resolve()
                if candidate_resolved == output_path or output_path in candidate_resolved.parents:
                    continue
                paths.append(candidate)
    else:
        raise FileNotFoundError(f"Source path does not exist: {source_path}")

    max_lines = max(1, int(settings["max_lines"]))
    max_bytes = max(1, int(settings["max_bytes_kb"]) * 1024)
    max_tokens = max(1, int(settings["max_tokens"]))
    threshold_lines = max(0, int(settings["threshold_lines"]))
    threshold_bytes = max(0, int(settings["threshold_bytes_kb"]) * 1024)
    target_parts = max(2, int(settings.get("target_parts", 4)))
    exact_parts = settings.get("strategy") == "exact_parts"
    include_sensitive = bool(settings.get("include_sensitive"))

    files = 0
    split_candidates = 0
    skipped_sensitive = 0
    skipped_binary = 0
    skipped_large = 0
    total_bytes = 0
    split_source_bytes = 0
    total_lines = 0
    total_tokens = 0
    total_parts = 0

    for path in paths:
        try:
            size = path.stat().st_size
            if max_file_bytes and size > max_file_bytes:
                skipped_large += 1
                continue
            if not include_sensitive and engine._looks_sensitive(path):
                skipped_sensitive += 1
                continue
            with path.open("rb") as stream:
                sample = stream.read(SAMPLE_BYTES)
        except OSError:
            continue
        if engine._is_binary(sample):
            skipped_binary += 1
            continue

        sample_text = _decode_sample(sample, str(settings.get("encoding", "auto")), path)
        files += 1
        total_bytes += size
        lines = max(1, len(engine.physical_lines(sample_text)))
        tokens = engine.rough_tokens(sample_text) if sample_text else 0
        if size > len(sample) and sample:
            multiplier = size / len(sample)
            lines = max(1, round(lines * multiplier))
            tokens = max(1, round(tokens * multiplier))
        total_lines += lines
        total_tokens += tokens

        should_attempt_split = (
            lines >= threshold_lines
            or size >= threshold_bytes
            or tokens > max_tokens
        )
        if not should_attempt_split:
            continue

        budget_parts = max(
            math.ceil(lines / max_lines),
            math.ceil(size / max_bytes),
            math.ceil(tokens / max_tokens),
        )
        # The engine keeps a max-budget file intact when it triggers only the
        # threshold but still fits all three per-part budgets.
        if exact_parts:
            parts = target_parts
        elif budget_parts <= 1:
            continue
        else:
            parts = budget_parts

        split_candidates += 1
        split_source_bytes += size
        total_parts += parts

    source_mb = total_bytes / (1024 * 1024)
    metadata_bytes = (
        total_parts * max(1024, int(settings["context_lines"]) * 160)
        + split_candidates * 12 * 1024
        + 4 * 1024
    )
    output_mb = (split_source_bytes + metadata_bytes) / (1024 * 1024)
    time_min = 0.25 + source_mb * 0.12 + files * 0.002 + total_parts * 0.008
    time_max = max(time_min + 0.4, 0.60 + source_mb * 0.42 + files * 0.008 + total_parts * 0.025)
    return {
        "files": files,
        "split_candidates": split_candidates,
        "parts": total_parts,
        "lines": total_lines,
        "tokens": total_tokens,
        "source_bytes": total_bytes,
        "output_mb": output_mb,
        "time_min": time_min,
        "time_max": time_max,
        "skipped_sensitive": skipped_sensitive,
        "skipped_binary": skipped_binary,
        "skipped_large": skipped_large,
    }
