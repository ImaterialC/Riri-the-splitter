from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from riri_profiles import PROFILE_COUNT, default_profiles, load_store, normalize_profile, save_store


class ProfileStoreTests(unittest.TestCase):
    def test_store_has_five_independent_profiles(self) -> None:
        store = load_store(Path("/path/that/does/not/exist/profiles.json"))
        self.assertEqual(len(store["profiles"]), PROFILE_COUNT)
        self.assertEqual([item["name"] for item in store["profiles"]], [
            "Project 1", "Project 2", "Project 3", "Project 4", "Project 5"
        ])

    def test_profile_keeps_every_project_setting(self) -> None:
        source = {
            "name": "Translation",
            "source": "D:/Work/source",
            "output": "D:/Work/output",
            "strategy": "exact_parts",
            "target_parts": 8,
            "max_lines": 450,
            "max_bytes_kb": 48,
            "max_tokens": 7200,
            "threshold_lines": 200,
            "threshold_bytes_kb": 24,
            "context_lines": 40,
            "max_file_mb": 64,
            "encoding": "cp932",
            "extensions": ".py,.ts",
            "ignore_patterns": "vendor,*.min.js",
            "include_sensitive": True,
            "force": True,
            "output_is_auto": False,
        }
        normalized = normalize_profile(source, 1)
        self.assertEqual(normalized["source"], source["source"])
        self.assertEqual(normalized["output"], source["output"])
        self.assertEqual(normalized["target_parts"], 8)
        self.assertEqual(normalized["encoding"], "cp932")
        self.assertTrue(normalized["include_sensitive"])
        self.assertTrue(normalized["force"])
        self.assertFalse(normalized["output_is_auto"])

    def test_string_false_values_do_not_enable_dangerous_options(self) -> None:
        normalized = normalize_profile(
            {"include_sensitive": "false", "force": "false"},
            1,
        )
        self.assertFalse(normalized["include_sensitive"])
        self.assertFalse(normalized["force"])

    def test_profiles_round_trip_without_overwriting_other_slots(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "profiles.json"
            profiles = default_profiles()
            profiles[0]["source"] = "D:/ProjectA"
            profiles[0]["output"] = "D:/OutputA"
            profiles[0]["output_is_auto"] = True
            profiles[0]["max_lines"] = 450
            profiles[1]["source"] = "D:/ProjectB"
            save_store({"active_profile": 1, "profiles": profiles}, path)
            loaded = load_store(path)
            self.assertEqual(loaded["active_profile"], 1)
            self.assertEqual(loaded["profiles"][0]["source"], "D:/ProjectA")
            self.assertEqual(loaded["profiles"][0]["output_is_auto"], True)
            self.assertEqual(loaded["profiles"][0]["max_lines"], 450)
            self.assertEqual(loaded["profiles"][1]["source"], "D:/ProjectB")
            self.assertEqual(len(loaded["profiles"]), 5)


if __name__ == "__main__":
    unittest.main()
