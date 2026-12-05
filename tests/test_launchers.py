from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from riri_splitter.bootstrap import STARTUP_MESSAGES, choose_startup_message


def _quote_windows_argument(value: str) -> str:
    # Matches the quoting helper in run_gui.vbs for valid Windows paths.
    return '"' + value.replace('"', '""') + '"'


class StartupMessageTests(unittest.TestCase):
    def test_startup_message_pool_is_local_unique_and_compact(self) -> None:
        self.assertGreaterEqual(len(STARTUP_MESSAGES), 20)
        self.assertEqual(len(STARTUP_MESSAGES), len(set(STARTUP_MESSAGES)))
        self.assertTrue(all(message.startswith("Riri ") for message in STARTUP_MESSAGES))
        self.assertLessEqual(max(map(len, STARTUP_MESSAGES)), 75)
        self.assertIn("Riri greets Quria...", STARTUP_MESSAGES)
        self.assertIn("Riri is brewing tea...", STARTUP_MESSAGES)

    def test_startup_message_uses_one_random_choice_from_the_local_pool(self) -> None:
        expected = STARTUP_MESSAGES[0]
        with mock.patch("riri_splitter.bootstrap.random.choice", return_value=expected) as chooser:
            self.assertEqual(choose_startup_message(), expected)
        chooser.assert_called_once_with(STARTUP_MESSAGES)


class WindowsLauncherTests(unittest.TestCase):
    def test_vbs_wraps_cmd_c_string_in_an_outer_quote_pair(self) -> None:
        root = Path(__file__).resolve().parents[1]
        script = (root / "run_gui.vbs").read_text(encoding="utf-8")
        expected = 'command = "cmd.exe /d /c " & Chr(34) & QuoteArgument(batch) & arguments & Chr(34)'
        self.assertIn(expected, script)

    @unittest.skipUnless(os.name == "nt", "cmd.exe argument parsing is Windows-specific")
    def test_cmd_c_launch_preserves_batch_and_dropped_paths_with_spaces(self) -> None:
        with tempfile.TemporaryDirectory(prefix="Riri launcher test ") as folder:
            root = Path(folder)
            repository = root / "Repository With Spaces"
            repository.mkdir()
            batch = repository / "capture arguments.bat"
            source = root / "Source Folder" / "input file.py"
            source.parent.mkdir()
            captured = root / "Captured Arguments.txt"

            batch.write_bytes(
                b'@echo off\r\n'
                b'> "%~2" echo %~1\r\n'
            )

            command = (
                "cmd.exe /d /c "
                + '"'
                + _quote_windows_argument(str(batch))
                + " "
                + _quote_windows_argument(str(source))
                + " "
                + _quote_windows_argument(str(captured))
                + '"'
            )
            result = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            self.assertEqual(captured.read_text(encoding="utf-8"), str(source) + "\n")


if __name__ == "__main__":
    unittest.main()
