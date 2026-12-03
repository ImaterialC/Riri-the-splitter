"""Human-readable formatting for Riri's GUI and CLI event stream."""

from __future__ import annotations

import json
import re
import tempfile
import threading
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


def render_formatted_record(record: tuple[str, str, str]) -> str:
    """Render a record using the GUI's timestamp and continuation layout."""
    stamp, level, message = record
    lines = message.split("\n")
    indent = " " * (len(stamp) + len(level) + 5)
    return (
        f"{stamp}  [{level}] {(lines[0] if lines else '')}\n"
        + "".join(indent + line + "\n" for line in lines[1:])
    )


class SessionLog:
    """Thread-safe session history that rolls from memory to a temporary disk file."""

    def __init__(self, max_memory_bytes: int = 1024 * 1024) -> None:
        if max_memory_bytes < 1:
            raise ValueError("The in-memory log spool limit must be positive.")
        self._stream = tempfile.SpooledTemporaryFile(
            max_size=max_memory_bytes,
            mode="w+t",
            encoding="utf-8",
            newline="\n",
        )
        self._lock = threading.RLock()
        self._read_offset = 0
        self._closed = False

    def append(self, value: str) -> tuple[str, str, str]:
        """Format and persist one record; safe for GUI and subprocess-reader threads."""
        record = format_log_record(value)
        with self._lock:
            if self._closed:
                raise ValueError("The activity log is already closed.")
            self._stream.seek(0, 2)
            self._stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        return record

    def read_new(self, limit: int = 500) -> list[tuple[str, str, str]]:
        """Return a bounded batch of unread records without discarding export history."""
        if limit < 1:
            raise ValueError("The log read limit must be positive.")
        with self._lock:
            if self._closed:
                return []
            self._stream.flush()
            self._stream.seek(self._read_offset)
            records: list[tuple[str, str, str]] = []
            while len(records) < limit:
                line = self._stream.readline()
                if not line:
                    break
                item = json.loads(line)
                if isinstance(item, list) and len(item) == 3:
                    records.append((str(item[0]), str(item[1]), str(item[2])))
            self._read_offset = self._stream.tell()
            return records

    def write_to(self, handle) -> int:
        """Export the complete history, regardless of how many rows the viewer trims."""
        with self._lock:
            if self._closed:
                raise ValueError("The activity log is already closed.")
            self._stream.flush()
            previous_position = self._stream.tell()
            count = 0
            try:
                self._stream.seek(0)
                for line in self._stream:
                    item = json.loads(line)
                    if isinstance(item, list) and len(item) == 3:
                        record = (str(item[0]), str(item[1]), str(item[2]))
                        handle.write(render_formatted_record(record))
                        count += 1
            finally:
                self._stream.seek(previous_position)
            return count

    def close(self) -> None:
        """Close the temporary spool and release its memory or disk resource."""
        with self._lock:
            if not self._closed:
                self._stream.close()
                self._closed = True
