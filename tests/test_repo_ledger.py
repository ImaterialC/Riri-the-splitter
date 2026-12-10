"""Tests for external per-user Repository Mode ownership ledgers (V2-T01 to V2-T04)."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from riri_splitter import engine, repo_handoff, repo_ledger, repo_publish


def _sample_entry(repo: Path, handoff_rel: str = "ai-code-slices") -> dict:
    repo_key = repo_ledger.canonical_repo_key(repo)
    readme_bytes = b"# AI Audit Map \xe2\x80\x94 Riri v2\n"
    return {
        "schema_version": repo_ledger.SCHEMA_VERSION,
        "tool_id": "riri_splitter",
        "repo_key": repo_key,
        "repo_root_canonical": str(Path(os.path.realpath(repo))),
        "git_common_dir": None,
        "handoff_rel": handoff_rel,
        "requested_handoff_rel": handoff_rel,
        "run_id": "20261207T120000Z-abcdef012345",
        "updated_at_utc": "20261207T12:00:00Z",
        "layout_version": 3,
        "owned_dirs": [],
        "owned_artifacts": {
            "00_MAP.md": {
                "sha256": hashlib.sha256(readme_bytes).hexdigest(),
                "byte_size": len(readme_bytes),
            },
        },
        "split_sources": [],
        "mapped_sources": [],
        "root_pointer": None,
        "full_integrity": False,
        "pack_manifests_included": False,
        "map_hashes": False,
        "pending_clean": False,
        "pending_publish": None,
    }


class RepoLedgerSecurityTests(unittest.TestCase):
    def test_v2_t01_external_ledger_location_perms_reparse_hardlink_and_strict_json(self) -> None:
        """V2-T01: Ledger lives outside repository_root, enforces perms/reparse/hardlink/strict JSON."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            repo = base / "repo"
            repo.mkdir()
            (repo / ".git").mkdir()

            # Default base points outside repo (%LOCALAPPDATA% on Windows, $XDG_STATE_HOME / ~/.local/state on POSIX).
            default_dir = repo_ledger.resolve_ledger_dir(repo, create=False)
            self.assertNotIn(repo.resolve(), [default_dir, *default_dir.parents])
            if os.name == "nt":
                self.assertEqual(default_dir.parts[-2:], ("RiriSplitter", "ledgers"))
            else:
                self.assertEqual(default_dir.parts[-2:], ("riri-splitter", "ledgers"))

            # Reject ledger_dir inside repository_root.
            with self.assertRaises(repo_ledger.LedgerSafetyError):
                repo_ledger.resolve_ledger_dir(repo, ledger_dir=repo / "inside-ledger", create=False)

            ledger_root = base / "ext_ledgers"
            entry = _sample_entry(repo)
            saved_path = repo_ledger.save_ledger_entry(repo, "ai-code-slices", entry, ledger_dir=ledger_root)
            self.assertTrue(saved_path.is_file())
            self.assertNotIn(repo.resolve(), [saved_path, *saved_path.parents])
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(ledger_root.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(saved_path.stat().st_mode), 0o600)

            loaded = repo_ledger.load_ledger_entry(repo, "ai-code-slices", ledger_dir=ledger_root)
            self.assertEqual(loaded["run_id"], entry["run_id"])

            # Strict JSON parser rejects duplicate keys, NaN, Infinity.
            for bad_json in (
                '{"schema_version": 2, "schema_version": 2}',
                '{"x": NaN}',
                '{"x": Infinity}',
            ):
                saved_path.write_text(bad_json, encoding="utf-8")
                with self.assertRaises(repo_ledger.LedgerSafetyError):
                    repo_ledger.load_ledger_entry(repo, "ai-code-slices", ledger_dir=ledger_root)

            # Hardlink rejection (st_nlink > 1).
            repo_ledger.save_ledger_entry(repo, "ai-code-slices", entry, ledger_dir=ledger_root)
            link_copy = base / "hardlink_copy.json"
            try:
                os.link(saved_path, link_copy)
            except OSError:
                pass
            else:
                with self.assertRaises(repo_ledger.LedgerSafetyError):
                    repo_ledger.load_ledger_entry(repo, "ai-code-slices", ledger_dir=ledger_root)
                link_copy.unlink()

            # Symlink ledger dir rejection.
            real_dir = base / "real_ledgers"
            real_dir.mkdir()
            symlink_dir = base / "sym_ledgers"
            try:
                symlink_dir.symlink_to(real_dir, target_is_directory=True)
            except OSError:
                pass
            else:
                with self.assertRaises(repo_ledger.LedgerSafetyError):
                    repo_ledger.resolve_ledger_dir(repo, ledger_dir=symlink_dir, create=False)

    def test_v2_t02_ledger_path_safety_rejects_traversal_ads_unc_control_chars(self) -> None:
        """V2-T02: Reject traversal, drive, ADS ':', UNC, and control chars in ledger fields."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            repo = base / "repo"
            repo.mkdir()
            ledger_root = base / "ext_ledgers"
            for unsafe in (
                "../outside.txt",
                "sub/../../escape.py",
                "/etc/passwd",
                "C:\\Windows\\system.ini",
                "1/1.py:secret_ads",
                "\\\\server\\share\\file",
                "1/bad\x00name.py",
            ):
                with self.subTest(unsafe=unsafe):
                    with self.assertRaises(repo_ledger.LedgerSafetyError):
                        repo_ledger.validate_safe_relpath(unsafe)
                    bad_entry = _sample_entry(repo)
                    bad_entry["owned_artifacts"] = {
                        unsafe: {"sha256": "a" * 64, "byte_size": 1},
                    }
                    with self.assertRaises(repo_ledger.LedgerSafetyError):
                        repo_ledger.save_ledger_entry(repo, "ai-code-slices", bad_entry, ledger_dir=ledger_root)

    def test_v2_t03_two_phase_pending_publish_recovery_rollforward_and_rollback(self) -> None:
        """V2-T03: Crash recovery at before_swap (rollback) and after_swap / after_pointer (rollforward)."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            repo = base / "repo"
            repo.mkdir()
            (repo / ".git").mkdir()
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            ledger_root = base / "ext_ledgers"

            class CrashInjected(RuntimeError):
                pass

            def run_with_crash(hook_point: str, *, full_integrity: bool = False) -> None:
                def fault(point: str) -> None:
                    if point == hook_point:
                        raise CrashInjected(point)

                scope = repo_handoff.repo_scope.detect_repository_root(repo).to_scope("ai-code-slices")
                args = engine.build_parser().parse_args([
                    "split", str(repo), "--repo-mode", "--include-untracked",
                    *(("--full-integrity",) if full_integrity else ()),
                ])
                args.extensions = {".py"}
                plan = repo_handoff.repo_inventory.build_repository_plan(scope, args, engine_module=engine)
                with self.assertRaises(CrashInjected):
                    repo_handoff.generate_repository_handoff(
                        scope, plan, args, engine_module=engine, ledger_dir=ledger_root, fault_hook=fault,
                    )

            # 1) Crash at before_swap on initial publish -> orphan state detected, rollback removes stage + ledger.
            run_with_crash("before_swap")
            state = repo_publish.inspect_v2_orphans_for_repo(repo, ledger_dir=ledger_root)
            self.assertEqual(state.status, "orphans_pending_recovery")
            reclaimed = repo_publish.reclaim_v2_orphans(repo, ledger_dir=ledger_root)
            self.assertEqual(reclaimed.status, "recovered")
            self.assertFalse((repo / "ai-code-slices").exists())
            self.assertFalse((repo / "AI_CODE_SLICES.md").exists())
            self.assertIsNone(repo_ledger.load_ledger_entry(repo, "ai-code-slices", ledger_dir=ledger_root))
            self.assertFalse(any(ledger_root.glob("stage-*.json")))

            # 1b) Simulate process death after the first directory rename and before pointer write.
            run_with_crash("after_directory_swap")
            pending_entry = repo_ledger.load_ledger_entry(repo, "ai-code-slices", ledger_dir=ledger_root)
            self.assertIsNotNone(pending_entry)
            stage_name = pending_entry["pending_publish"]["stage_dir_name"]
            self.assertFalse((repo / stage_name).exists())
            self.assertTrue((repo / "ai-code-slices").is_dir())
            reclaimed_initial_swap = repo_publish.reclaim_v2_orphans(repo, ledger_dir=ledger_root)
            self.assertEqual(reclaimed_initial_swap.status, "recovered")
            self.assertFalse((repo / "ai-code-slices").exists())
            self.assertIsNone(repo_ledger.load_ledger_entry(repo, "ai-code-slices", ledger_dir=ledger_root))
            self.assertFalse(any(ledger_root.glob("stage-*.json")))

            # A fresh first publish remains available after recovery.
            scope = repo_handoff.repo_scope.detect_repository_root(repo).to_scope("ai-code-slices")
            args = engine.build_parser().parse_args([
                "split", str(repo), "--repo-mode", "--include-untracked",
            ])
            args.extensions = {".py"}
            plan = repo_handoff.repo_inventory.build_repository_plan(scope, args, engine_module=engine)
            recovered_republish = repo_handoff.generate_repository_handoff(
                scope, plan, args, engine_module=engine, ledger_dir=ledger_root,
            )
            self.assertEqual(recovered_republish.exit_code, 0)

            # A returning after-rename callback is not a simulated process crash:
            # pointer-write failure must still roll the in-process swap back.
            previous_map = (repo / "ai-code-slices" / "00_MAP.md").read_bytes()
            with mock.patch.object(
                repo_publish,
                "_write_pointer_atomic",
                side_effect=OSError("simulated pointer write failure"),
            ):
                with self.assertRaises(repo_ledger.LedgerLockError):
                    repo_handoff.generate_repository_handoff(
                        scope,
                        plan,
                        args,
                        engine_module=engine,
                        ledger_dir=ledger_root,
                        fault_hook=lambda point: None if point == "after_directory_swap" else None,
                    )
            self.assertEqual(
                (repo / "ai-code-slices" / "00_MAP.md").read_bytes(),
                previous_map,
            )
            self.assertFalse(any(p.name.startswith(".riri-handoff-prev-") for p in repo.iterdir()))
            self.assertFalse(any(ledger_root.glob("stage-*.json")))
            failed_publish_recovery = repo_publish.reclaim_v2_orphans(repo, ledger_dir=ledger_root)
            self.assertEqual(failed_publish_recovery.status, "recovered")

            # 2) Clean publish, then update crashing at after_swap (after dir+pointer swap, before ledger commit) -> rollforward promotes pending_publish!
            scope = repo_handoff.repo_scope.detect_repository_root(repo).to_scope("ai-code-slices")
            args = engine.build_parser().parse_args([
                "split", str(repo), "--repo-mode", "--include-untracked",
            ])
            args.extensions = {".py"}
            plan = repo_handoff.repo_inventory.build_repository_plan(scope, args, engine_module=engine)
            res = repo_handoff.generate_repository_handoff(scope, plan, args, engine_module=engine, ledger_dir=ledger_root)
            self.assertEqual(res.exit_code, 0)
            first_run_id = res.run_id

            (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
            run_with_crash("after_swap")
            state2 = repo_publish.inspect_v2_orphans_for_repo(repo, ledger_dir=ledger_root)
            self.assertEqual(state2.status, "orphans_pending_recovery")
            reclaimed2 = repo_publish.reclaim_v2_orphans(repo, ledger_dir=ledger_root)
            self.assertEqual(reclaimed2.status, "recovered")
            entry_promoted = repo_ledger.load_ledger_entry(repo, "ai-code-slices", ledger_dir=ledger_root)
            self.assertIsNotNone(entry_promoted)
            self.assertIsNone(entry_promoted["pending_publish"])
            self.assertNotEqual(entry_promoted["run_id"], first_run_id)
            self.assertFalse(any(p.name.startswith(".riri-handoff-prev-") for p in repo.iterdir()))
            insp = repo_ledger.inspect_handoff_against_ledger(repo, "ai-code-slices", entry_promoted, include_pointer=True)
            self.assertEqual(insp.status, "owned_clean")

    def test_v2_t04_multi_clone_isolated_ledger_keys_and_canonical_matching(self) -> None:
        """V2-T04: Distinct clones get independent ledgers keyed by canonical repo_root + handoff_rel."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            clone_a = base / "clone_a"
            clone_b = base / "clone_b"
            clone_a.mkdir()
            clone_b.mkdir()
            ledger_root = base / "ext_ledgers"

            e_a = _sample_entry(clone_a, "ai-audit")
            e_b = _sample_entry(clone_b, "ai-audit")
            e_b["run_id"] = "20261207T120001Z-111111111111"
            p_a = repo_ledger.save_ledger_entry(clone_a, "ai-audit", e_a, ledger_dir=ledger_root)
            p_b = repo_ledger.save_ledger_entry(clone_b, "ai-audit", e_b, ledger_dir=ledger_root)
            self.assertNotEqual(p_a, p_b)
            self.assertEqual(repo_ledger.load_ledger_entry(clone_a, "ai-audit", ledger_dir=ledger_root)["run_id"], e_a["run_id"])
            self.assertEqual(repo_ledger.load_ledger_entry(clone_b, "ai-audit", ledger_dir=ledger_root)["run_id"], e_b["run_id"])
            if os.name == "nt":
                # Windows canonical normcase lookup matches differing path casing.
                upper_a = Path(str(clone_a).upper())
                self.assertEqual(
                    repo_ledger.canonical_repo_key(clone_a),
                    repo_ledger.canonical_repo_key(upper_a),
                )

    def test_v2_2_ledger_accepts_layout_versions_2_3_4_and_rejects_future_versions(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder) / "repo"
            repo.mkdir()
            for lv in (2, 3, 4):
                entry = _sample_entry(repo)
                entry["layout_version"] = lv
                validated = repo_ledger.validate_ledger_entry(entry)
                self.assertEqual(validated["layout_version"], lv)
            for bad_lv in (1, 5, 99, True, "4"):
                entry = _sample_entry(repo)
                entry["layout_version"] = bad_lv
                with self.assertRaises(repo_ledger.LedgerSafetyError):
                    repo_ledger.validate_ledger_entry(entry)


if __name__ == "__main__":
    unittest.main()
