from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from riri_splitter.paths import normalize_path_text, resolve_output_path, validate_subfolder_name


class PathHandlingTests(unittest.TestCase):
    def test_path_text_uses_native_separator_normalization(self) -> None:
        value = os.path.join("alpha", "beta", "gamma")
        mixed = value.replace(os.sep, "/" if os.sep == "\\" else "\\")
        self.assertEqual(normalize_path_text(mixed), os.path.normpath(mixed))

    def test_output_folder_can_use_a_named_subfolder(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            result = resolve_output_path(folder, True, "Riri Results")
            self.assertEqual(result, Path(folder) / "Riri Results")

    def test_disabling_output_subfolder_uses_selected_folder_directly(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            result = resolve_output_path(folder, False, ".riri_output")
            self.assertEqual(result, Path(folder))

    def test_subfolder_name_rejects_traversal_and_path_separators(self) -> None:
        for invalid in ("", ".", "..", "../outside", "child/name", r"child\name"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    validate_subfolder_name(invalid)

    def test_subfolder_name_rejects_windows_invalid_characters(self) -> None:
        with self.assertRaises(ValueError):
            validate_subfolder_name("bad:name")


if __name__ == "__main__":
    unittest.main()
