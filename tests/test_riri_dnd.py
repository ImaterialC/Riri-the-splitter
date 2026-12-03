from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from riri_splitter.dnd import resolve_single_drop, source_kind


class DropPathTests(unittest.TestCase):
    def test_accepts_one_file_path_with_spaces(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "project source.py"
            source.write_text("value = 1\n", encoding="utf-8")

            resolved = resolve_single_drop([f'"{source}"'])

            self.assertEqual(resolved, source.resolve())
            self.assertEqual(source_kind(resolved), "file")

    def test_accepts_one_folder_even_when_name_has_a_dot(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "project.v4"
            source.mkdir()

            resolved = resolve_single_drop([str(source)])

            self.assertEqual(resolved, source.resolve())
            self.assertEqual(source_kind(resolved), "folder")

    def test_rejects_multiple_dropped_items(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            file_a = root / "a.py"
            file_b = root / "b.py"
            file_a.write_text("a = 1\n", encoding="utf-8")
            file_b.write_text("b = 2\n", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "one source at a time"):
                resolve_single_drop([str(file_a), str(file_b)])

    def test_rejects_missing_drop(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            missing = Path(folder) / "missing.py"
            with self.assertRaises(FileNotFoundError):
                resolve_single_drop([str(missing)])

    def test_rejects_empty_drop(self) -> None:
        with self.assertRaisesRegex(ValueError, "Drop one source"):
            resolve_single_drop([])


if __name__ == "__main__":
    unittest.main()
