from __future__ import annotations

import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import StringIO

from riri_splitter.log import SessionLog, format_log_record, timestamp_now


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


    def test_session_log_exports_all_records_after_incremental_viewer_reads(self) -> None:
        history = SessionLog(max_memory_bytes=128)
        expected = 10_500
        try:
            for index in range(expected):
                history.append(f"[INFO] record-{index:05d}")

            displayed = []
            while True:
                batch = history.read_new(limit=500)
                if not batch:
                    break
                displayed.extend(batch)

            self.assertEqual(len(displayed), expected)
            exported = StringIO()
            count = history.write_to(exported)
            content = exported.getvalue()
            self.assertEqual(count, expected)
            self.assertIn("record-00000", content)
            self.assertIn("record-10499", content)
            self.assertEqual(content.count("[INFO] record-"), expected)
        finally:
            history.close()

    def test_session_log_spool_is_safe_for_concurrent_writers(self) -> None:
        history = SessionLog(max_memory_bytes=64)
        try:
            def append_batch(worker: int) -> None:
                for index in range(200):
                    history.append(f"[INFO] worker-{worker}-record-{index}")

            with ThreadPoolExecutor(max_workers=8) as executor:
                list(executor.map(append_batch, range(8)))

            records = history.read_new(limit=5000)
            self.assertEqual(len(records), 1600)
            exported = StringIO()
            self.assertEqual(history.write_to(exported), 1600)
            content = exported.getvalue()
            for worker in range(8):
                self.assertIn(f"worker-{worker}-record-0", content)
                self.assertIn(f"worker-{worker}-record-199", content)
        finally:
            history.close()

    def test_spooled_multiline_record_is_not_indented_twice(self) -> None:
        history = SessionLog(max_memory_bytes=64)
        try:
            history.append(r"[INFO] first line.\x0asecond line.")
            record = history.read_new(limit=1)[0]
            self.assertEqual(record[2], "first line.\n        second line.")
            exported = StringIO()
            history.write_to(exported)
            expected_indent = len(record[0]) + len(record[1]) + 5 + 8
            expected = (
                f"{record[0]}  [{record[1]}] first line.\n"
                + " " * expected_indent + "second line.\n"
            )
            self.assertEqual(exported.getvalue(), expected)
        finally:
            history.close()


if __name__ == "__main__":
    unittest.main()
