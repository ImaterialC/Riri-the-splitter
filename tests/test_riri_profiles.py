from __future__ import annotations

import unittest

from riri_splitter.profiles import DEFAULT_PROFILE, normalize_profile


class ProfileOutputPreferenceTests(unittest.TestCase):
    def test_new_profiles_default_to_compact_low_context(self) -> None:
        profile = normalize_profile({}, 1)
        self.assertFalse(profile["extended_context"])
        self.assertEqual(profile["context_lines"], 0)

    def test_existing_explicit_extended_preferences_are_preserved(self) -> None:
        profile = normalize_profile({"extended_context": True, "context_lines": 12}, 1)
        self.assertTrue(profile["extended_context"])
        self.assertEqual(profile["context_lines"], 12)

    def test_new_profiles_keep_existing_grouped_default_and_disable_gitignore(self) -> None:
        profile = normalize_profile({}, 1)
        self.assertTrue(profile["group_multi_file_parts"])
        self.assertFalse(profile["create_gitignore"])

    def test_output_preferences_are_strict_booleans_and_profile_persisted(self) -> None:
        enabled = normalize_profile({
            "group_multi_file_parts": True,
            "create_gitignore": True,
        }, 1)
        disabled = normalize_profile({
            "group_multi_file_parts": False,
            "create_gitignore": False,
        }, 2)
        invalid = normalize_profile({
            "group_multi_file_parts": "false",
            "create_gitignore": "true",
        }, 3)
        self.assertTrue(enabled["group_multi_file_parts"])
        self.assertTrue(enabled["create_gitignore"])
        self.assertFalse(disabled["group_multi_file_parts"])
        self.assertFalse(disabled["create_gitignore"])
        self.assertFalse(invalid["group_multi_file_parts"])
        self.assertFalse(invalid["create_gitignore"])
        self.assertFalse(DEFAULT_PROFILE["create_gitignore"])


if __name__ == "__main__":
    unittest.main()
