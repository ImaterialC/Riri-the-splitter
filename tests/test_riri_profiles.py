from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from riri_splitter.profiles import (
    DEFAULT_PROFILE, DEFAULT_REPO_IGNORE_PATTERNS, STORE_VERSION, load_store,
    make_default_preset, normalize_profile, save_store,
)


class ProfileOutputPreferenceTests(unittest.TestCase):
    def test_default_preset_is_fresh_baseline_and_preserves_source_and_name(self) -> None:
        source = str(Path("project") / "src")
        preset = make_default_preset(source=source, name="My project")

        self.assertEqual(preset["source"], source)
        self.assertEqual(preset["name"], "My project")
        self.assertEqual(preset["output"], "")
        self.assertTrue(preset["output_is_auto"])
        self.assertTrue(preset["include_subfolders"])
        self.assertTrue(preset["filter_extensions"])
        self.assertFalse(preset["extended_context"])
        self.assertFalse(preset["include_sensitive"])
        self.assertFalse(preset["force"])
        self.assertFalse(preset["create_gitignore"])
        self.assertEqual(preset["strategy"], "max_budget")
        self.assertEqual(preset["max_lines"], DEFAULT_PROFILE["max_lines"])

    def test_default_preset_does_not_mutate_default_profile_or_other_instances(self) -> None:
        first = make_default_preset(source="one", name="One")
        first["name"] = "Changed"
        second = make_default_preset(source="two", name="Two")

        self.assertEqual(second["name"], "Two")
        self.assertEqual(second["source"], "two")
        self.assertEqual(DEFAULT_PROFILE["name"], "Project")
        self.assertEqual(DEFAULT_PROFILE["source"], "")


    def test_new_profiles_default_to_compact_low_context(self) -> None:
        profile = normalize_profile({}, 1)
        self.assertFalse(profile["extended_context"])
        self.assertEqual(profile["context_lines"], 0)

    def test_legacy_profiles_without_extended_preference_default_to_compact(self) -> None:
        profile = normalize_profile({"name": "Legacy profile"}, 1)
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


    def test_concurrent_saves_use_unique_atomic_temporary_files(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "profiles.json"

            def save(index: int) -> None:
                profile = {"name": f"Concurrent {index}", "source": f"/source/{index}"}
                save_store({"active_profile": index % 5, "profiles": [profile]}, target)

            with ThreadPoolExecutor(max_workers=8) as executor:
                list(executor.map(save, range(32)))

            payload = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(len(payload["profiles"]), 5)
            self.assertIn(payload["profiles"][0]["name"],
                          {f"Concurrent {index}" for index in range(32)})
            self.assertEqual(list(Path(folder).glob(".profiles.json.*.tmp")), [])
            self.assertFalse((Path(folder) / "profiles.json.tmp").exists())

    def test_save_does_not_follow_a_preexisting_fixed_temp_symlink(self) -> None:
        if not hasattr(os, "symlink"):
            self.skipTest("Symbolic links are unavailable")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "profiles.json"
            sentinel = root / "sentinel.txt"
            old_temp = root / "profiles.json.tmp"
            sentinel.write_text("keep me", encoding="utf-8")
            try:
                old_temp.symlink_to(sentinel)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Could not create a symlink on this runner: {exc}")

            save_store({"active_profile": 0, "profiles": [{"name": "Fresh"}]}, target)

            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep me")
            self.assertTrue(old_temp.is_symlink())
            self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["profiles"][0]["name"], "Fresh")


    def test_oversized_profile_store_is_read_only_and_left_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "profiles.json"
            original = b'{"store_version":1,"profiles":[' + (b" " * 256)
            target.write_bytes(original)

            with mock.patch("riri_splitter.profiles.MAX_PROFILE_STORE_BYTES", 128):
                loaded = load_store(target)

            self.assertFalse(loaded["_store_writable"])
            self.assertIn("safety limit", loaded["_store_error"])
            self.assertEqual(target.read_bytes(), original)


    def test_repository_mode_profile_defaults_and_strict_normalization(self) -> None:
        default = normalize_profile({}, 1)
        self.assertIs(default["repo_mode"], False)
        self.assertEqual(default["repo_handoff_dir"], "ai-code-slices")
        self.assertIs(default["repo_full_integrity"], False)
        self.assertIs(default["repo_emit_root_pointer"], True)
        self.assertIs(default["repo_map_hashes"], False)

        enabled = normalize_profile({
            "repo_mode": True,
            "repo_handoff_dir": "  audit-handoff  ",
        }, 2)
        self.assertIs(enabled["repo_mode"], True)
        self.assertEqual(enabled["repo_handoff_dir"], "audit-handoff")

        for invalid in ("true", "false", 1, None):
            normalized = normalize_profile({"repo_mode": invalid}, 3)
            self.assertIs(normalized["repo_mode"], False)

        for invalid in (None, 7, "", "   "):
            normalized = normalize_profile({"repo_handoff_dir": invalid}, 4)
            self.assertEqual(normalized["repo_handoff_dir"], "ai-code-slices")

    def test_repository_runtime_roots_are_never_normalized_or_persisted(self) -> None:
        runtime_roots = {
            "repository_root": "D:/old/repository",
            "scan_scope": "D:/old/repository/subdir",
            "handoff_root": "D:/old/repository/riri-ai-handoff",
        }
        profile = normalize_profile({
            "repo_mode": True,
            "repo_handoff_dir": "handoff",
            **runtime_roots,
        }, 1)
        for key in runtime_roots:
            self.assertNotIn(key, profile)

        with tempfile.TemporaryDirectory() as folder:
            store_path = Path(folder) / "profiles.json"
            save_store({"active_profile": 0, "profiles": [{
                "repo_mode": True,
                "repo_handoff_dir": "  review-bundle ",
                **runtime_roots,
            }]}, store_path)
            raw = store_path.read_text(encoding="utf-8")
            loaded = load_store(store_path)
            self.assertNotIn('"repository_root"', raw)
            self.assertNotIn('"scan_scope"', raw)
            self.assertNotIn('"handoff_root"', raw)
            self.assertIs(loaded["profiles"][0]["repo_mode"], True)
            self.assertEqual(loaded["profiles"][0]["repo_handoff_dir"], "review-bundle")

    def test_default_preset_resets_repository_settings_without_mutating_saved_profile(self) -> None:
        saved = normalize_profile({
            "name": "Saved project",
            "repo_mode": True,
            "repo_handoff_dir": "custom-handoff",
        }, 1)
        before = dict(saved)

        preset = make_default_preset(source="project", name="Temporary")
        self.assertIs(preset["repo_mode"], False)
        self.assertEqual(preset["repo_handoff_dir"], "ai-code-slices")
        self.assertEqual(saved, before)


    def test_clean_to_recycle_bin_fails_safe_and_persists_explicit_false(self) -> None:
        self.assertIs(DEFAULT_PROFILE["clean_to_recycle_bin"], True)
        for value in (None, "false", 0, "0", "no"):
            with self.subTest(value=value):
                normalized = normalize_profile({"clean_to_recycle_bin": value}, 1)
                self.assertIs(normalized["clean_to_recycle_bin"], True)

        disabled = normalize_profile({"clean_to_recycle_bin": False}, 1)
        self.assertIs(disabled["clean_to_recycle_bin"], False)
        preset = make_default_preset(source="project", name="Temporary")
        self.assertIs(preset["clean_to_recycle_bin"], True)

        with tempfile.TemporaryDirectory() as folder:
            store = Path(folder) / "profiles.json"
            profile = normalize_profile(
                {"name": "No recycle", "clean_to_recycle_bin": False},
                1,
            )
            save_store({"active_profile": 0, "profiles": [profile]}, store)
            loaded = load_store(store)
            self.assertIs(loaded["profiles"][0]["clean_to_recycle_bin"], False)

    def test_repository_ignore_preferences_are_fail_safe_and_clearable(self) -> None:
        self.assertEqual(DEFAULT_REPO_IGNORE_PATTERNS, "docs, tests, backups")
        self.assertEqual(DEFAULT_PROFILE["repo_ignore_patterns"], DEFAULT_REPO_IGNORE_PATTERNS)

        legacy = normalize_profile({"repo_mode": True}, 1)
        self.assertIs(legacy["repo_respect_gitignore"], True)
        self.assertIs(legacy["repo_include_untracked"], False)
        self.assertEqual(legacy["repo_ignore_patterns"], DEFAULT_REPO_IGNORE_PATTERNS)

        for invalid in (None, "false", 0):
            with self.subTest(repo_respect_gitignore=invalid):
                self.assertIs(
                    normalize_profile({"repo_respect_gitignore": invalid}, 1)["repo_respect_gitignore"],
                    True,
                )
        self.assertIs(
            normalize_profile({"repo_respect_gitignore": False}, 1)["repo_respect_gitignore"],
            False,
        )
        for invalid in ("true", 1, None):
            with self.subTest(repo_include_untracked=invalid):
                self.assertIs(
                    normalize_profile({"repo_include_untracked": invalid}, 1)["repo_include_untracked"],
                    False,
                )
        self.assertIs(
            normalize_profile({"repo_include_untracked": True}, 1)["repo_include_untracked"],
            True,
        )

        self.assertEqual(
            normalize_profile({"repo_ignore_patterns": "  archive, tmp  "}, 1)["repo_ignore_patterns"],
            "archive, tmp",
        )
        self.assertEqual(
            normalize_profile({"repo_ignore_patterns": "   "}, 1)["repo_ignore_patterns"],
            "",
        )
        for invalid in (None, 123, []):
            with self.subTest(repo_ignore_patterns=invalid):
                self.assertEqual(
                    normalize_profile({"repo_ignore_patterns": invalid}, 1)["repo_ignore_patterns"],
                    DEFAULT_REPO_IGNORE_PATTERNS,
                )

        with tempfile.TemporaryDirectory() as folder:
            store_path = Path(folder) / "profiles.json"
            save_store({
                "active_profile": 0,
                "profiles": [{"name": "Cleared", "repo_ignore_patterns": ""}],
            }, store_path)
            loaded = load_store(store_path)
            self.assertEqual(loaded["profiles"][0]["repo_ignore_patterns"], "")

    def test_default_preset_resets_repository_ignore_preferences_without_mutating_saved_slots(self) -> None:
        saved_profiles = [
            normalize_profile({
                "name": "Saved",
                "repo_respect_gitignore": False,
                "repo_include_untracked": True,
                "repo_ignore_patterns": "",
                "max_lines": 777,
            }, 1)
        ]
        before = [dict(profile) for profile in saved_profiles]
        preset = make_default_preset(source="project", name="Temporary")
        self.assertIs(preset["repo_respect_gitignore"], True)
        self.assertIs(preset["repo_include_untracked"], False)
        self.assertEqual(preset["repo_ignore_patterns"], DEFAULT_REPO_IGNORE_PATTERNS)
        self.assertIs(preset["repo_pack_manifest"], True)
        self.assertEqual(saved_profiles, before)

    def test_t24_legacy_profile_migration_and_fail_safe_repo_pack_manifest(self) -> None:
        self.assertIs(DEFAULT_PROFILE["repo_pack_manifest"], True)
        legacy = normalize_profile({"name": "Legacy", "repo_mode": True}, 1)
        self.assertIs(legacy["repo_pack_manifest"], True)
        for invalid in (None, "false", 0, "", []):
            with self.subTest(repo_pack_manifest=invalid):
                self.assertIs(
                    normalize_profile({"repo_pack_manifest": invalid}, 1)["repo_pack_manifest"],
                    True,
                )
        self.assertIs(
            normalize_profile({"repo_pack_manifest": False}, 1)["repo_pack_manifest"],
            False,
        )
        with tempfile.TemporaryDirectory() as folder:
            store_path = Path(folder) / "profiles.json"
            save_store({
                "active_profile": 0,
                "profiles": [{"name": "Omitted", "repo_pack_manifest": False}],
            }, store_path)
            loaded = load_store(store_path)
            self.assertIs(loaded["profiles"][0]["repo_pack_manifest"], False)
            saved_copy = [dict(p) for p in loaded["profiles"]]
            preset = make_default_preset(source="src", name="Temp")
            self.assertIs(preset["repo_pack_manifest"], True)
            self.assertEqual(loaded["profiles"], saved_copy)

    def test_v2_profile_migration_and_new_boolean_fields(self) -> None:
        """V2-T20: Auto-migrate default/exact legacy handoff dir (v1 & v2.0 -> v2.1); preserve custom dirs; safe booleans."""
        self.assertEqual(normalize_profile({"repo_handoff_dir": "riri-ai-handoff"}, 1)["repo_handoff_dir"], "ai-code-slices")
        self.assertEqual(normalize_profile({"repo_handoff_dir": "  riri-ai-handoff  "}, 1)["repo_handoff_dir"], "ai-code-slices")
        self.assertEqual(normalize_profile({"repo_handoff_dir": "ai-audit"}, 1)["repo_handoff_dir"], "ai-code-slices")
        self.assertEqual(normalize_profile({"repo_handoff_dir": "  ai-audit  "}, 1)["repo_handoff_dir"], "ai-code-slices")
        self.assertEqual(normalize_profile({}, 1)["repo_handoff_dir"], "ai-code-slices")
        self.assertEqual(normalize_profile({"repo_handoff_dir": "custom/audit"}, 1)["repo_handoff_dir"], "custom/audit")

        p = normalize_profile({
            "repo_full_integrity": True,
            "repo_emit_root_pointer": False,
            "repo_map_hashes": True,
        }, 1)
        self.assertIs(p["repo_full_integrity"], True)
        self.assertIs(p["repo_emit_root_pointer"], False)
        self.assertIs(p["repo_map_hashes"], True)

        for bad in ("true", "false", 1, 0, None, []):
            bad_p = normalize_profile({
                "repo_full_integrity": bad,
                "repo_emit_root_pointer": bad,
                "repo_map_hashes": bad,
            }, 1)
            self.assertIs(bad_p["repo_full_integrity"], False)
            self.assertIs(bad_p["repo_emit_root_pointer"], True)
            self.assertIs(bad_p["repo_map_hashes"], False)

        preset = make_default_preset(source="src", name="Temp")
        self.assertIs(preset["repo_full_integrity"], False)
        self.assertIs(preset["repo_emit_root_pointer"], True)
        self.assertIs(preset["repo_map_hashes"], False)

    def test_lossless_repo_persistence_preserves_legacy_values_and_excludes_ci_keys(self) -> None:
        self.assertEqual(STORE_VERSION, 1)
        legacy_slot = {
            "name": "Legacy",
            "source": "D:/work/repo",
            "max_lines": 500,
            "repo_mode": "noncanonical-truthy",
            "repo_handoff_dir": "  riri-ai-handoff  ",
            "repo_ignore_patterns": "  docs,  custom ",
            "repo_unknown_nested": {"flags": [1, 2], "note": "keep"},
            "ci_doc_banner": "off",
            "ci_max_bytes": 12345,
            "repository_root": "D:/work/repo",
            "repo_use_root": True,
        }
        with tempfile.TemporaryDirectory() as folder:
            store_path = Path(folder) / "profiles.json"
            store_path.write_text(
                json.dumps({"store_version": 1, "active_profile": 0, "profiles": [legacy_slot]}),
                encoding="utf-8",
            )
            loaded = load_store(store_path, preserve_legacy_repo=True)
            slot = loaded["profiles"][0]
            self.assertEqual(slot["repo_mode"], "noncanonical-truthy")
            self.assertEqual(slot["repo_handoff_dir"], "  riri-ai-handoff  ")
            self.assertEqual(slot["repo_ignore_patterns"], "  docs,  custom ")
            self.assertEqual(slot["repo_unknown_nested"], {"flags": [1, 2], "note": "keep"})
            self.assertNotIn("ci_doc_banner", slot)
            self.assertNotIn("ci_max_bytes", slot)
            self.assertNotIn("repository_root", slot)
            self.assertIs(slot["repo_use_root"], True)

            slot["max_lines"] = 750
            slot["ci_pr_mirrors"] = False
            save_store({"active_profile": 0, "profiles": loaded["profiles"]}, store_path, preserve_legacy_repo=True)
            raw_after = json.loads(store_path.read_text(encoding="utf-8"))
            saved_slot = raw_after["profiles"][0]
            self.assertEqual(saved_slot["max_lines"], 750)
            self.assertEqual(saved_slot["repo_mode"], "noncanonical-truthy")
            self.assertEqual(saved_slot["repo_handoff_dir"], "  riri-ai-handoff  ")
            self.assertEqual(saved_slot["repo_unknown_nested"], {"flags": [1, 2], "note": "keep"})
            self.assertIs(saved_slot["repo_use_root"], True)
            self.assertNotIn("ci_pr_mirrors", saved_slot)
            self.assertNotIn("ci_doc_banner", saved_slot)

            # Compatibility normalization path still coerces noncanonical repo_* values and strips repo_use_root.
            compat = normalize_profile(saved_slot, 1)
            self.assertIs(compat["repo_mode"], False)
            self.assertEqual(compat["repo_handoff_dir"], "ai-code-slices")
            self.assertNotIn("repo_unknown_nested", compat)
            self.assertNotIn("repo_use_root", compat)


if __name__ == "__main__":
    unittest.main()
