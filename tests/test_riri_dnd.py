from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from riri_splitter.dnd import resolve_single_drop, single_drop_path, source_kind


class DropPathTests(unittest.TestCase):
    def test_accepts_one_file_path_with_spaces(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "project source.py"
            source.write_text("value = 1\n", encoding="utf-8")

            resolved = resolve_single_drop([f'"{source}"'])

            self.assertEqual(resolved, source.absolute())
            self.assertEqual(source_kind(resolved), "file")

    def test_accepts_one_folder_even_when_name_has_a_dot(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "project.v4"
            source.mkdir()

            resolved = resolve_single_drop([str(source)])

            self.assertEqual(resolved, source.absolute())
            self.assertEqual(source_kind(resolved), "folder")

    def test_resolve_single_drop_preserves_symlink_for_engine_validation(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "real-source.py"
            target.write_text("value = 1\\n", encoding="utf-8")
            link = root / "source-link.py"
            try:
                link.symlink_to(target)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Could not create a file symlink: {exc}")

            selected = resolve_single_drop([str(link)])

            self.assertEqual(selected, link.absolute())
            self.assertTrue(selected.is_symlink())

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


    def test_syntactic_drop_path_does_not_probe_the_filesystem(self) -> None:
        from unittest import mock

        with mock.patch.object(Path, "exists", side_effect=AssertionError("filesystem access")), \
             mock.patch.object(Path, "is_file", side_effect=AssertionError("filesystem access")), \
             mock.patch.object(Path, "is_dir", side_effect=AssertionError("filesystem access")), \
             mock.patch.object(Path, "resolve", side_effect=AssertionError("filesystem access")):
            result = single_drop_path([str(Path("slow-network") / "source folder")])

        self.assertTrue(result.is_absolute())
        self.assertEqual(result.name, "source folder")


if __name__ == "__main__":
    unittest.main()
