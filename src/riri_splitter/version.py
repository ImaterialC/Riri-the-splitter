"""Single source of truth for the Riri Splitter application version."""

from __future__ import annotations

import re

VERSION = "4.0.35"
_VERSION_PATTERN = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


def parse_version(value: str) -> tuple[int, int, int]:
    """Parse a strict semantic x.y.z version without prerelease suffixes."""
    match = _VERSION_PATTERN.fullmatch(str(value).strip())
    if not match:
        raise ValueError(f"Invalid application version: {value!r}; expected x.y.z.")
    return tuple(int(part) for part in match.groups())


def bump_patch(value: str) -> str:
    """Increment patch exactly once while keeping major and minor unchanged."""
    major, minor, patch = parse_version(value)
    return f"{major}.{minor}.{patch + 1}"
