from __future__ import annotations

import unittest

from riri_splitter.version import VERSION, bump_patch, parse_version


class VersionTests(unittest.TestCase):
    def test_initial_version_uses_three_numeric_components(self) -> None:
        parsed = parse_version(VERSION)
        self.assertRegex(VERSION, r"^[0-9]+\.[0-9]+\.[0-9]+$")
        self.assertEqual(parsed, tuple(int(part) for part in VERSION.split(".")))

    def test_patch_increment_changes_only_patch(self) -> None:
        self.assertEqual(bump_patch("4.0.0"), "4.0.1")
        self.assertEqual(bump_patch("4.7.19"), "4.7.20")
        self.assertEqual(bump_patch("12.34.99"), "12.34.100")

    def test_invalid_versions_are_rejected(self) -> None:
        for value in ("4.0", "4.0.0.1", "v4.0.0", "4.0.-1", "04.0.0", "4.0.0-beta"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_version(value)


if __name__ == "__main__":
    unittest.main()
