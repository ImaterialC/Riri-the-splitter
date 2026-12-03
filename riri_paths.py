"""Portable path normalization and output-folder composition."""

from __future__ import annotations

import os
from pathlib import Path


def normalize_path_text(value: str | os.PathLike[str] | None) -> str:
    """Normalize a user path using the current operating system's separators."""
    if value is None:
        return ""
    raw = str(value).strip().strip('"')
    if not raw:
        return ""
    expanded = os.path.expandvars(os.path.expanduser(raw))
    return os.path.normpath(expanded)


def validate_subfolder_name(value: str) -> str:
    """Validate a single folder name, never a path or traversal expression."""
    name = str(value).strip()
    if not name or name in {".", ".."}:
        raise ValueError("Output subfolder name cannot be empty, '.' or '..'.")
    if "/" in name or "\\" in name:
        raise ValueError("Output subfolder must be one folder name, not a path.")
    if any(char in name for char in '<>:"|?*'):
        raise ValueError("Output subfolder contains characters that Windows does not allow.")
    if name.endswith((" ", ".")):
        raise ValueError("Output subfolder cannot end with a space or period.")
    return name


def resolve_output_path(base_folder: str | os.PathLike[str],
                        use_subfolder: bool,
                        subfolder_name: str) -> Path:
    """Return the effective output root from its parent and optional child name."""
    base_text = normalize_path_text(base_folder)
    if not base_text:
        raise ValueError("Choose an output folder.")
    base = Path(base_text).expanduser()
    if use_subfolder:
        return base / validate_subfolder_name(subfolder_name)
    return base
