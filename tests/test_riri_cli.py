from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from riri_splitter.profiles import PROFILE_COUNT, default_profiles, load_store, normalize_profile, save_store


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
            "include_subfolders": False,
            "filter_extensions": False,
            "extended_context": False,
            "output_subfolder_enabled": True,
            "output_subfolder": "Parts",
        }
        normalized = normalize_profile(source, 1)
        self.assertEqual(Path(normalized["source"]), Path(source["source"]))
        self.assertEqual(Path(normalized["output"]), Path(source["output"]))
        self.assertEqual(normalized["target_parts"], 8)
        self.assertEqual(normalized["encoding"], "cp932")
        self.assertTrue(normalized["include_sensitive"])
        self.assertTrue(normalized["force"])
        self.assertFalse(normalized["output_is_auto"])
        self.assertFalse(normalized["include_subfolders"])
        self.assertFalse(normalized["filter_extensions"])
        self.assertFalse(normalized["extended_context"])
        self.assertTrue(normalized["output_subfolder_enabled"])
        self.assertEqual(normalized["output_subfolder"], "Parts")

    def test_string_false_values_do_not_enable_options(self) -> None:
        normalized = normalize_profile(
            {
                "include_sensitive": "false",
                "force": "false",
                "include_subfolders": "false",
                "filter_extensions": "false",
            "extended_context": "false",
                "output_subfolder_enabled": "false",
            },
            1,
        )
        self.assertFalse(normalized["include_sensitive"])
        self.assertFalse(normalized["force"])
        self.assertFalse(normalized["include_subfolders"])
        self.assertFalse(normalized["filter_extensions"])
        self.assertFalse(normalized["output_subfolder_enabled"])

    def test_legacy_auto_output_is_migrated_without_double_nesting(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            legacy_output = root / ".riri_output"
            normalized = normalize_profile(
                {
                    "source": str(root / "source"),
                    "output": str(legacy_output),
                    "output_is_auto": True,
                },
                1,
            )
            self.assertEqual(normalized["output"], str(root))
            self.assertTrue(normalized["output_subfolder_enabled"])
            self.assertEqual(normalized["output_subfolder"], "part")

    def test_legacy_manual_output_remains_the_effective_output(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            manual_output = Path(folder) / "chosen-output"
            normalized = normalize_profile(
                {"output": str(manual_output), "output_is_auto": False},
                1,
            )
            self.assertEqual(normalized["output"], str(manual_output))
            self.assertFalse(normalized["output_subfolder_enabled"])

    def test_profiles_round_trip_without_overwriting_other_slots(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "profiles.json"
            profiles = default_profiles()
            profiles[0]["source"] = "D:/ProjectA"
            profiles[0]["output"] = "D:/OutputA"
            profiles[0]["output_is_auto"] = True
            profiles[0]["max_lines"] = 450
            profiles[0]["include_subfolders"] = False
            profiles[0]["filter_extensions"] = False
            profiles[0]["output_subfolder"] = "SplitResults"
            profiles[1]["source"] = "D:/ProjectB"
            save_store({"active_profile": 1, "profiles": profiles}, path)
            loaded = load_store(path)
            self.assertEqual(loaded["active_profile"], 1)
            self.assertEqual(Path(loaded["profiles"][0]["source"]), Path("D:/ProjectA"))
            self.assertEqual(loaded["profiles"][0]["output_is_auto"], True)
            self.assertEqual(loaded["profiles"][0]["max_lines"], 450)
            self.assertFalse(loaded["profiles"][0]["include_subfolders"])
            self.assertFalse(loaded["profiles"][0]["filter_extensions"])
            self.assertEqual(loaded["profiles"][0]["output_subfolder"], "SplitResults")
            self.assertEqual(Path(loaded["profiles"][1]["source"]), Path("D:/ProjectB"))
            self.assertEqual(len(loaded["profiles"]), 5)


    def test_legacy_profiles_default_to_extended_context_and_part_folder(self) -> None:
        normalized = normalize_profile({"name": "Old profile"}, 1)
        self.assertFalse(normalized["extended_context"])
        self.assertEqual(normalized["output_subfolder"], "part")

    def test_extended_context_setting_survives_profile_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "profiles.json"
            profiles = default_profiles()
            profiles[0]["extended_context"] = False
            profiles[1]["extended_context"] = True
            save_store({"active_profile": 0, "profiles": profiles}, path)
            loaded = load_store(path)
            self.assertFalse(loaded["profiles"][0]["extended_context"])
            self.assertTrue(loaded["profiles"][1]["extended_context"])



if __name__ == "__main__":
    unittest.main()
