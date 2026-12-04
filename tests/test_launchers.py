from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path


def _quote_windows_argument(value: str) -> str:
    # Matches the quoting helper in run_gui.vbs for valid Windows paths.
    return '"' + value.replace('"', '""') + '"'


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
