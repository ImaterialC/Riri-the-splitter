"""Human-readable formatting for Riri's GUI and CLI event stream."""

from __future__ import annotations

import re
from datetime import datetime

_TIMESTAMP = re.compile(
    r"^\[(?:(?:\d{4}-\d{2}-\d{2}T)?"
    r"(?P<clock>\d{2}:\d{2}:\d{2}\.\d{3})"
    r"(?:[+-]\d{2}:\d{2}|Z)?)\]\s*"
    r"(?:\[(?P<level>[A-Z][A-Z0-9 _-]*)\]\s*)?"
    r"(?P<message>.*)$"
)
_LEVEL = re.compile(r"^\[(?P<level>[A-Z][A-Z0-9 _-]*)\]\s*(?P<message>.*)$")
_ESCAPED_ANSI = re.compile(r"\\x1b\[[0-?]*[ -/]*[@-~]")
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def timestamp_now(now: datetime | None = None) -> str:
    """Return local wall-clock time as HH:MM:SS.mmm, without timezone decoration."""
    current = now or datetime.now()
    return current.strftime("%H:%M:%S.%f")[:-3]


def _escape_controls(value: str) -> str:
    safe: list[str] = []
    for char in value:
        if char.isprintable():
            safe.append(char)
        else:
            code = ord(char)
            safe.append(f"\\x{code:02x}" if code <= 0xFF else f"\\u{code:04x}")
    return "".join(safe)


def format_log_record(value: str, now: datetime | None = None) -> tuple[str, str, str]:
    """Normalize one engine/GUI event; embedded continuations stay indented."""
    raw = _escape_controls(str(value).rstrip("\r\n"))
    raw = _ANSI.sub("", raw)
    raw = _ESCAPED_ANSI.sub("", raw)

    match = _TIMESTAMP.match(raw)
    if match:
        stamp = match.group("clock")
        level = (match.group("level") or "INFO").strip()
        message = match.group("message")
    else:
        stamp = timestamp_now(now)
        level_match = _LEVEL.match(raw)
        if level_match:
            level = level_match.group("level").strip()
            message = level_match.group("message")
        else:
            level = "INFO"
            message = raw

    if level == "GUI":
        level = "INFO"

    message = _ESCAPED_ANSI.sub("", message)
    message = message.replace(r"\x0d", "")
    message = message.replace(r"\x09", "    ")
    message = message.replace(r"\x0a", "\n        ")
    return stamp, level, message
