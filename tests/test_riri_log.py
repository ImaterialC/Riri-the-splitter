from __future__ import annotations

import unittest
from datetime import datetime

from riri_splitter.log import format_log_record, timestamp_now


class RiriLogFormatTests(unittest.TestCase):
    def test_clock_timestamp_has_milliseconds_and_no_timezone(self) -> None:
        self.assertEqual(
            timestamp_now(datetime(2026, 12, 4, 3, 20, 38, 359000)),
            "03:20:38.359",
        )

    def test_legacy_iso_timezone_is_reduced_to_clock_text(self) -> None:
        stamp, level, message = format_log_record(
            "[2026-12-04T03:20:38.311+07:00] [GUI] Ready."
        )
        self.assertEqual((stamp, level, message), ("03:20:38.311", "INFO", "Ready."))
        self.assertNotIn("+07:00", stamp)

    def test_escaped_newlines_become_indented_continuations(self) -> None:
        _stamp, level, message = format_log_record(
            r"[03:20:38.311] [PROGRESS] Writing part.\x0a[03:20:38.312] [PROGRESS] Verify."
        )
        self.assertEqual(level, "PROGRESS")
        self.assertEqual(
            message,
            "Writing part.\n        [03:20:38.312] [PROGRESS] Verify.",
        )

    def test_escaped_ansi_color_codes_are_removed(self) -> None:
        _stamp, _level, message = format_log_record(
            r"[03:20:38.311] [INFO] \x1b[32mOutput ready\x1b[0m"
        )
        self.assertEqual(message, "Output ready")


if __name__ == "__main__":
    unittest.main()
