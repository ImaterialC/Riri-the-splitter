from __future__ import annotations

import errno
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from riri_splitter.repo_publish import (
    AmbiguousOrphansError,
    HashSnapshot,
    OrphansPendingRecovery,
    PublishLockError,
    PublishSafetyError,
    PublishSwapError,
    SourceDriftError,
    StatSnapshot,
    _canonical_json,
    _provisional_marker,
    _publish_lock,
    hash_source_raw,
    inspect_handoff_destination,
    inspect_orphaned_handoff_dirs,
    marker_identity_sha256,
    publish_handoff,
    reclaim_orphaned_handoff_dirs,
    write_handoff_manifest,
)
from riri_splitter.repo_scope import ScopePathError, manual_repository_scope


RUN_A = "20261206T100000Z-aaaaaaaaaaaa"
RUN_B = "20261206T100001Z-bbbbbbbbbbbb"
RUN_C = "20261206T100002Z-cccccccccccc"


def _scope(root: Path, handoff_rel: str = "riri-ai-handoff"):
    return manual_repository_scope(root, handoff_rel=handoff_rel)


def _builder(payload: bytes = b"pack-data"):
    def build(stage: Path, run_id: str) -> None:
        (stage / "packs").mkdir()
        (stage / "packs" / "one.bin").write_bytes(payload)
        write_handoff_manifest(stage, run_id)
    return build


def _finalize_owned_folder(folder: Path, run_id: str, payload: bytes = b"old"):
    folder.mkdir()
    (folder / ".riri-handoff-marker.json").write_bytes(_provisional_marker(run_id))
    (folder / "payload.bin").write_bytes(payload)
    write_handoff_manifest(folder, run_id)
    manifest = folder / "handoff-manifest.json"
    digest, size = hash_source_raw(manifest)
    marker = {
        "manifest_bytes": size,
        "manifest_sha256": digest,
        "output_kind": "repository_handoff",
        "run_id": run_id,
        "schema_version": 1,
        "tool_id": "riri_splitter",
    }
    (folder / ".riri-handoff-marker.json").write_bytes(_canonical_json(marker, newline=True))


def _snapshot(path: Path) -> HashSnapshot:
    digest, size = hash_source_raw(path)
    return HashSnapshot(path, digest, size)


def _hold_lock_in_child(root_text, lock_dir_text, started, release):
    root = Path(root_text)
    with _publish_lock(root, lock_dir=Path(lock_dir_text), timeout=3):
        started.set()
        release.wait(10)


class RepositoryPublishTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / "repo"
        self.root.mkdir()
        self.lock_dir = self.base / "locks"

    def tearDown(self):
        self.temp.cleanup()

    def publish(self, run_id=RUN_A, handoff_rel="riri-ai-handoff", builder=None, **kwargs):
        return publish_handoff(
            _scope(self.root, handoff_rel),
            run_id,
            builder or _builder(),
            lock_dir=self.lock_dir,
            **kwargs,
        )

    def test_fresh_and_replace_publish_default_and_nested_paths(self):
        first = self.publish()
        self.assertEqual(first.exit_code, 0)
        self.assertEqual(inspect_handoff_destination(_scope(self.root)).status, "owned_clean")
        self.assertEqual(inspect_handoff_destination(_scope(self.root)).run_id, RUN_A)

        second = self.publish(RUN_B)
        self.assertEqual(second.handoff_root, self.root / "riri-ai-handoff")
        self.assertEqual(inspect_handoff_destination(_scope(self.root)).run_id, RUN_B)

        nested = self.publish(RUN_C, "audit/handoff")
        self.assertEqual(nested.handoff_root, self.root / "audit" / "handoff")
        self.assertEqual(inspect_handoff_destination(_scope(self.root, "audit/handoff")).status, "owned_clean")

        names = {path.name for path in self.root.iterdir()}
        self.assertFalse(any(name.startswith(".riri-handoff-stage-") for name in names))
        self.assertFalse(any(name.startswith(".riri-handoff-prev-") for name in names))
        self.assertFalse(any(name.endswith(".lock") for name in names))
        lockfiles = list(self.lock_dir.glob("*.lock"))
        self.assertEqual(len(lockfiles), 1)
        self.assertNotEqual(lockfiles[0].parent, self.root)

        marker_raw = (nested.handoff_root / ".riri-handoff-marker.json").read_bytes()
        marker = json.loads(marker_raw)
        self.assertEqual(marker_raw, _canonical_json(marker, newline=True))
        manifest_raw = (nested.handoff_root / "handoff-manifest.json").read_bytes()
        self.assertEqual(marker["manifest_bytes"], len(manifest_raw))
        self.assertEqual(marker["manifest_sha256"], hashlib.sha256(manifest_raw).hexdigest())
        manifest = json.loads(manifest_raw)
        self.assertEqual(manifest["marker_identity_sha256"], marker_identity_sha256(RUN_C))

    def test_nested_parent_abort_does_not_remove_preexisting_or_user_populated_parent(self):
        audit = self.root / "audit"
        audit.mkdir()
        user_file = audit / "keep.txt"
        user_file.write_text("user data", encoding="utf-8")

        def abort(stage, run_id):
            (stage / "partial.txt").write_text("partial", encoding="utf-8")
            raise RuntimeError("simulated build abort")

        with self.assertRaisesRegex(RuntimeError, "simulated"):
            self.publish(RUN_A, "audit/handoff", abort)
        self.assertEqual(user_file.read_text(encoding="utf-8"), "user data")
        self.assertFalse((audit / "handoff").exists())
        self.assertFalse((self.root / f".riri-handoff-stage-{RUN_A}").exists())

    def test_v2_markerless_stage_recovery_requires_exact_external_proof(self):
        from riri_splitter import repo_ledger, repo_publish

        ledger_dir = self.base / "ledgers"
        cases = (
            (RUN_A, None),
            (RUN_B, "run_id"),
            (RUN_C, "repo_key"),
            ("20261206T100003Z-dddddddddddd", "forged_marker"),
        )
        for run_id, mismatch in cases:
            with self.subTest(mismatch=mismatch):
                stage_name = f".riri-handoff-stage-{run_id}"
                stage = self.root / stage_name
                stage.mkdir()
                note = stage / "notes.txt"
                note.write_bytes(b"keep these bytes\x00\xff\n")
                if mismatch == "forged_marker":
                    (stage / ".riri-handoff-marker.json").write_bytes(b'{"run_id":"forged"}\n')
                elif mismatch in {"run_id", "repo_key"}:
                    repo_key = repo_ledger.canonical_repo_key(self.root)
                    base_dir = repo_ledger.resolve_ledger_dir(self.root, ledger_dir=ledger_dir, create=True)
                    reserve_path = repo_ledger._stage_reservation_file_path(base_dir, repo_key, stage_name)
                    record = {
                        "repo_key": repo_key if mismatch == "run_id" else repo_key + "-other",
                        "stage_dir_name": stage_name,
                        "run_id": RUN_A if mismatch == "run_id" else run_id,
                    }
                    reserve_path.write_text(json.dumps(record), encoding="utf-8")

                if mismatch is None or mismatch in {"run_id", "repo_key", "forged_marker"}:
                    with self.assertRaises(PublishSafetyError):
                        repo_publish.reclaim_v2_orphans(self.root, ledger_dir=ledger_dir)
                    self.assertEqual(note.read_bytes(), b"keep these bytes\x00\xff\n")
                    self.assertTrue(stage.is_dir())
                    if mismatch in {"run_id", "repo_key"}:
                        reserve_path.unlink()
                    shutil.rmtree(stage)

        run_id = "20261206T100004Z-eeeeeeeeeeee"
        stage_name = f".riri-handoff-stage-{run_id}"
        stage = self.root / stage_name
        stage.mkdir()
        (stage / "notes.txt").write_bytes(b"interrupted owned stage")
        repo_ledger.save_stage_reservation(self.root, stage_name, run_id, ledger_dir=ledger_dir)
        self.assertEqual(repo_publish.reclaim_v2_orphans(self.root, ledger_dir=ledger_dir).status, "recovered")
        self.assertFalse(stage.exists())
        self.assertIsNone(repo_ledger.load_stage_reservation(self.root, stage_name, ledger_dir=ledger_dir))

    @unittest.skipUnless(__import__("sys").platform == "darwin", "macOS system temp root aliases are platform-specific")
    def test_macos_temp_root_alias_does_not_break_publish_lock(self):
        from riri_splitter.repo_publish import _assert_no_reparse_points, _lock_path

        _assert_no_reparse_points(Path("/var/tmp"), require_exists=True)
        self.assertTrue(_lock_path(self.root, None).parent.is_dir())

    def test_nested_parent_junction_or_symlink_is_rejected(self):
        outside = self.base / "outside"
        outside.mkdir()
        link = self.root / "audit"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"Directory symlinks are unavailable: {exc}")
        from types import SimpleNamespace
        raw_scope = SimpleNamespace(
            repository_root=self.root,
            scan_scope=self.root,
            handoff_root=link / "handoff",
            is_git_repo=False,
        )
        with self.assertRaises(PublishSafetyError):
            publish_handoff(raw_scope, RUN_A, _builder(), lock_dir=self.lock_dir)
        self.assertTrue(outside.is_dir())
        self.assertFalse((outside / "handoff").exists())

    def test_nested_parent_created_during_swap_is_unwound_on_abort(self):
        original_rename = os.rename
        calls = {"count": 0}

        def fail_promotion(src, dst, *args, **kwargs):
            calls["count"] += 1
            # Only stage -> destination is the first rename in this absent-destination case.
            raise OSError(errno.EACCES, "injected promotion failure")

        with mock.patch("riri_splitter.repo_publish.os.rename", side_effect=fail_promotion):
            with self.assertRaises(PublishSwapError):
                self.publish(RUN_A, "audit/handoff")
        self.assertFalse((self.root / "audit").exists())
        self.assertFalse((self.root / f".riri-handoff-stage-{RUN_A}").exists())

    def test_tamper_detection_for_artifact_manifest_marker_extra_and_unowned_directory(self):
        self.publish()
        destination = self.root / "riri-ai-handoff"

        (destination / "packs" / "one.bin").write_bytes(b"tampered")
        result = inspect_handoff_destination(_scope(self.root))
        self.assertEqual((result.status, result.exit_code), ("modified_or_extra", 3))
        shutil.rmtree(destination)

        self.publish(RUN_B)
        manifest = destination / "handoff-manifest.json"
        manifest.write_bytes(manifest.read_bytes() + b" ")
        result = inspect_handoff_destination(_scope(self.root))
        self.assertEqual((result.status, result.exit_code), ("unowned_or_corrupt", 2))
        shutil.rmtree(destination)

        self.publish(RUN_C)
        marker = destination / ".riri-handoff-marker.json"
        marker.write_bytes(marker.read_bytes().replace(b'"schema_version":1', b'"schema_version":2'))
        result = inspect_handoff_destination(_scope(self.root))
        self.assertEqual((result.status, result.exit_code), ("unowned_or_corrupt", 2))
        shutil.rmtree(destination)

        self.publish("20261206T100003Z-dddddddddddd")
        (destination / "user-extra.txt").write_text("extra", encoding="utf-8")
        self.assertEqual(inspect_handoff_destination(_scope(self.root)).status, "modified_or_extra")
        shutil.rmtree(destination)

        self.publish("20261206T100004Z-eeeeeeeeeeee")
        (destination / "empty-user-dir").mkdir()
        result = inspect_handoff_destination(_scope(self.root))
        self.assertEqual((result.status, result.exit_code), ("unowned_or_corrupt", 2))

    def test_in_process_lock_fails_closed_and_lockfile_is_outside_repository(self):
        stage = self.root / f".riri-handoff-stage-{RUN_A}"
        stage.mkdir()
        (stage / ".riri-handoff-marker.json").write_bytes(_provisional_marker(RUN_A))
        with _publish_lock(self.root, lock_dir=self.lock_dir, timeout=1):
            with self.assertRaises(PublishLockError) as caught:
                inspect_orphaned_handoff_dirs(_scope(self.root), lock_dir=self.lock_dir, lock_timeout=0.02)
        self.assertEqual(caught.exception.exit_code, 2)
        self.assertTrue(stage.exists())
        self.assertTrue(list(self.lock_dir.glob("*.lock")))
        self.assertFalse(any(path.name.endswith(".lock") for path in self.root.iterdir()))

    def test_cross_process_lock_blocks_another_process(self):
        if os.name == "nt":
            # The Windows byte-range lock is covered by this same process test
            # plus the Windows Actions job; spawn startup is comparatively flaky.
            self.test_in_process_lock_fails_closed_and_lockfile_is_outside_repository()
            return
        ctx = multiprocessing.get_context("spawn")
        started = ctx.Event()
        release = ctx.Event()
        process = ctx.Process(
            target=_hold_lock_in_child,
            args=(str(self.root), str(self.lock_dir), started, release),
        )
        process.start()
        try:
            self.assertTrue(started.wait(8), "child did not acquire its file lock")
            with self.assertRaises(PublishLockError):
                inspect_orphaned_handoff_dirs(_scope(self.root), lock_dir=self.lock_dir, lock_timeout=0.05)
        finally:
            release.set()
            process.join(8)
            if process.is_alive():
                process.terminate()
                process.join()
        self.assertEqual(process.exitcode, 0)

    def test_fd_hash_rejects_leaf_and_ancestor_symlinks(self):
        source = self.root / "source.bin"
        source.write_bytes(b"abc")
        self.assertEqual(hash_source_raw(source), (hashlib.sha256(b"abc").hexdigest(), 3))

        outside = self.base / "outside.bin"
        outside.write_bytes(b"secret")
        leaf = self.root / "linked.bin"
        try:
            leaf.symlink_to(outside)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"File symlinks are unavailable: {exc}")
        with self.assertRaises(SourceDriftError):
            hash_source_raw(leaf)

        target_dir = self.base / "real-dir"
        target_dir.mkdir()
        (target_dir / "file.bin").write_bytes(b"abc")
        linked_dir = self.root / "linked-dir"
        linked_dir.symlink_to(target_dir, target_is_directory=True)
        with self.assertRaises(SourceDriftError):
            hash_source_raw(linked_dir / "file.bin")

    def test_hash_snapshot_detects_content_edit_and_preserves_old_handoff(self):
        self.publish()
        previous = (self.root / "riri-ai-handoff" / "packs" / "one.bin").read_bytes()
        source = self.root / "input.txt"
        source.write_text("before", encoding="utf-8")
        snapshot = _snapshot(source)

        def mutate(stage, run_id):
            _builder(b"new output")(stage, run_id)
            source.write_text("changed", encoding="utf-8")

        with self.assertRaises(SourceDriftError) as caught:
            self.publish(RUN_B, builder=mutate, source_snapshots=[snapshot])
        self.assertEqual(caught.exception.exit_code, 1)
        self.assertEqual((self.root / "riri-ai-handoff" / "packs" / "one.bin").read_bytes(), previous)
        self.assertFalse((self.root / f".riri-handoff-stage-{RUN_B}").exists())

    def test_source_deletion_and_stat_snapshot_drift_are_detected(self):
        source = self.root / "input.txt"
        source.write_text("before", encoding="utf-8")
        snapshot = _snapshot(source)

        def delete_source(stage, run_id):
            _builder()(stage, run_id)
            source.unlink()

        with self.assertRaises(SourceDriftError):
            self.publish(RUN_A, builder=delete_source, source_snapshots=[snapshot])

        source.write_text("mapped small file", encoding="utf-8")
        info = os.lstat(source)
        stat_snapshot = StatSnapshot(source, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino)

        def alter_stat(stage, run_id):
            _builder()(stage, run_id)
            source.write_text("changed mapped small file", encoding="utf-8")

        with self.assertRaises(SourceDriftError):
            self.publish(RUN_B, builder=alter_stat, source_snapshots=[stat_snapshot])

    def test_crash_between_7a_and_7b_restores_prev_before_deleting_stage(self):
        self.publish()
        destination = self.root / "riri-ai-handoff"
        previous = self.root / f".riri-handoff-prev-{RUN_B}"
        os.rename(destination, previous)
        stage = self.root / f".riri-handoff-stage-{RUN_B}"
        stage.mkdir()
        (stage / ".riri-handoff-marker.json").write_bytes(_provisional_marker(RUN_B))
        (stage / "partial.txt").write_text("partial", encoding="utf-8")

        inspected = inspect_orphaned_handoff_dirs(_scope(self.root), lock_dir=self.lock_dir)
        self.assertEqual(inspected.status, "orphans_pending_recovery")
        prior = next(entry for entry in inspected.entries if entry.kind == "prev")
        self.assertEqual(prior.folder_run_id, RUN_B)
        self.assertEqual(prior.content_run_id, RUN_A)
        with self.assertRaises(OrphansPendingRecovery):
            reclaim_orphaned_handoff_dirs(_scope(self.root), allow_restore=False, lock_dir=self.lock_dir)
        recovered = reclaim_orphaned_handoff_dirs(_scope(self.root), lock_dir=self.lock_dir)
        self.assertEqual(recovered.status, "recovered")
        restored = inspect_handoff_destination(_scope(self.root))
        self.assertEqual((restored.status, restored.run_id), ("owned_clean", RUN_A))
        self.assertFalse(stage.exists())
        self.assertFalse(previous.exists())

    def test_crash_after_7b_reclaims_matching_prev_and_stage(self):
        self.publish()
        live = self.root / "riri-ai-handoff"
        previous = self.root / f".riri-handoff-prev-{RUN_B}"
        shutil.copytree(live, previous)
        shutil.rmtree(live)
        _finalize_owned_folder(live, RUN_B, b"new live generation")
        stage = self.root / f".riri-handoff-stage-{RUN_C}"
        stage.mkdir()
        (stage / ".riri-handoff-marker.json").write_bytes(_provisional_marker(RUN_C))
        (stage / "partial.txt").write_text("partial", encoding="utf-8")

        inspected = inspect_orphaned_handoff_dirs(_scope(self.root), lock_dir=self.lock_dir)
        prior = next(entry for entry in inspected.entries if entry.kind == "prev")
        self.assertEqual(prior.folder_run_id, RUN_B)
        self.assertEqual(prior.content_run_id, RUN_A)
        result = reclaim_orphaned_handoff_dirs(_scope(self.root), lock_dir=self.lock_dir)
        self.assertEqual(result.status, "recovered")
        self.assertFalse(previous.exists())
        self.assertFalse(stage.exists())
        live_inspection = inspect_handoff_destination(_scope(self.root))
        self.assertEqual((live_inspection.status, live_inspection.run_id), ("owned_clean", RUN_B))

    def test_mismatched_prev_multiple_prev_and_unowned_orphan_fail_closed(self):
        self.publish()
        live = self.root / "riri-ai-handoff"
        mismatched = self.root / f".riri-handoff-prev-{RUN_B}"
        _finalize_owned_folder(mismatched, RUN_A, b"previous generation under wrong transaction suffix")
        with self.assertRaises(AmbiguousOrphansError):
            reclaim_orphaned_handoff_dirs(_scope(self.root), lock_dir=self.lock_dir)
        shutil.rmtree(mismatched)

        os.rename(live, self.root / f".riri-handoff-prev-{RUN_B}")
        second = self.root / f".riri-handoff-prev-{RUN_C}"
        _finalize_owned_folder(second, RUN_B)
        with self.assertRaises(AmbiguousOrphansError):
            reclaim_orphaned_handoff_dirs(_scope(self.root), lock_dir=self.lock_dir)
        shutil.rmtree(second)

        unsafe = self.root / f".riri-handoff-stage-{RUN_C}"
        unsafe.mkdir()
        (unsafe / "unowned.txt").write_text("not marked", encoding="utf-8")
        with self.assertRaises(PublishSafetyError):
            reclaim_orphaned_handoff_dirs(_scope(self.root), lock_dir=self.lock_dir)
        self.assertTrue(unsafe.exists())
        self.assertTrue((self.root / f".riri-handoff-prev-{RUN_B}").exists())

    def test_step_7b_transient_permission_error_retries_then_succeeds(self):
        original_rename = os.rename
        calls = {"promotion": 0}

        def transient(src, dst, *args, **kwargs):
            source = Path(src)
            target = Path(dst)
            if source.name == f".riri-handoff-stage-{RUN_A}" and target.name == "riri-ai-handoff":
                calls["promotion"] += 1
                if calls["promotion"] == 1:
                    raise OSError(errno.EACCES, "temporary sharing violation")
            return original_rename(src, dst, *args, **kwargs)

        with mock.patch("riri_splitter.repo_publish.os.rename", side_effect=transient):
            self.publish()
        self.assertEqual(calls["promotion"], 2)
        self.assertEqual(inspect_handoff_destination(_scope(self.root)).status, "owned_clean")

    def test_exdev_is_not_retried_and_fails_closed(self):
        original_rename = os.rename
        calls = {"count": 0}

        def cross_volume(src, dst, *args, **kwargs):
            if Path(src).name == f".riri-handoff-stage-{RUN_A}":
                calls["count"] += 1
                raise OSError(errno.EXDEV, "cross-device")
            return original_rename(src, dst, *args, **kwargs)

        with mock.patch("riri_splitter.repo_publish.os.rename", side_effect=cross_volume):
            with self.assertRaises(PublishSafetyError) as caught:
                self.publish()
        self.assertEqual(caught.exception.exit_code, 2)
        self.assertEqual(calls["count"], 1)
        self.assertFalse((self.root / "riri-ai-handoff").exists())

    def test_exdev_after_step_7a_restores_previous_before_raising(self):
        self.publish()
        destination = self.root / "riri-ai-handoff"
        old_payload = (destination / "packs" / "one.bin").read_bytes()
        original_rename = os.rename
        calls = {"promotion": 0}

        def cross_volume(src, dst, *args, **kwargs):
            if Path(src).name == f".riri-handoff-stage-{RUN_B}" and Path(dst).name == "riri-ai-handoff":
                calls["promotion"] += 1
                raise OSError(errno.EXDEV, "cross-device")
            return original_rename(src, dst, *args, **kwargs)

        with mock.patch("riri_splitter.repo_publish.os.rename", side_effect=cross_volume):
            with self.assertRaises(PublishSafetyError) as caught:
                self.publish(RUN_B)
        self.assertEqual(caught.exception.exit_code, 2)
        self.assertEqual(calls["promotion"], 1)
        self.assertEqual(inspect_handoff_destination(_scope(self.root)).run_id, RUN_A)
        self.assertEqual((destination / "packs" / "one.bin").read_bytes(), old_payload)
        self.assertFalse((self.root / f".riri-handoff-prev-{RUN_B}").exists())
        self.assertFalse((self.root / f".riri-handoff-stage-{RUN_B}").exists())

    def test_publish_exit_codes_for_unowned_and_modified_destinations(self):
        destination = self.root / "riri-ai-handoff"
        destination.mkdir()
        (destination / "user-data.txt").write_text("not owned", encoding="utf-8")
        with self.assertRaises(PublishSafetyError) as unowned:
            self.publish()
        self.assertEqual(unowned.exception.exit_code, 2)

        shutil.rmtree(destination)
        self.publish()
        (destination / "user-extra.txt").write_text("modified", encoding="utf-8")
        with self.assertRaises(PublishSafetyError) as modified:
            self.publish(RUN_B)
        self.assertEqual(modified.exception.exit_code, 3)

    def test_step_7b_failure_rolls_back_previous_handoff(self):
        self.publish()
        old_bytes = (self.root / "riri-ai-handoff" / "packs" / "one.bin").read_bytes()
        original_rename = os.rename
        state = {"failed": False}

        def fail_once(src, dst, *args, **kwargs):
            source = Path(src)
            if source.name == f".riri-handoff-stage-{RUN_B}" and Path(dst).name == "riri-ai-handoff":
                state["failed"] = True
                raise OSError(errno.EACCES, "injected persistent stage promotion lock")
            return original_rename(src, dst, *args, **kwargs)

        with mock.patch("riri_splitter.repo_publish.os.rename", side_effect=fail_once):
            with self.assertRaises(PublishSwapError) as caught:
                self.publish(RUN_B)
        self.assertTrue(caught.exception.rolled_back)
        self.assertEqual((self.root / "riri-ai-handoff" / "packs" / "one.bin").read_bytes(), old_bytes)
        self.assertFalse((self.root / f".riri-handoff-prev-{RUN_B}").exists())
        self.assertFalse((self.root / f".riri-handoff-stage-{RUN_B}").exists())

    def test_failed_rollback_retains_both_prev_and_stage(self):
        self.publish()
        original_rename = os.rename
        state = {"promotion_failed": False}

        def fail_promotion_and_rollback(src, dst, *args, **kwargs):
            source = Path(src)
            if source.name == f".riri-handoff-stage-{RUN_B}":
                state["promotion_failed"] = True
                raise OSError(errno.EACCES, "promotion denied")
            if source.name == f".riri-handoff-prev-{RUN_B}" and state["promotion_failed"]:
                raise OSError(errno.EACCES, "rollback denied")
            return original_rename(src, dst, *args, **kwargs)

        with mock.patch("riri_splitter.repo_publish.os.rename", side_effect=fail_promotion_and_rollback):
            with self.assertRaises(PublishSwapError) as caught:
                self.publish(RUN_B)
        self.assertFalse(caught.exception.rolled_back)
        previous = self.root / f".riri-handoff-prev-{RUN_B}"
        stage = self.root / f".riri-handoff-stage-{RUN_B}"
        self.assertTrue(previous.exists())
        self.assertTrue(stage.exists())
        self.assertFalse((self.root / "riri-ai-handoff").exists())

        orphan_state = inspect_orphaned_handoff_dirs(_scope(self.root), lock_dir=self.lock_dir)
        prior = next(entry for entry in orphan_state.entries if entry.kind == "prev")
        self.assertEqual(prior.folder_run_id, RUN_B)
        self.assertEqual(prior.content_run_id, RUN_A)
        recovered = reclaim_orphaned_handoff_dirs(_scope(self.root), lock_dir=self.lock_dir)
        self.assertEqual(recovered.status, "recovered")
        restored = inspect_handoff_destination(_scope(self.root))
        self.assertEqual((restored.status, restored.run_id), ("owned_clean", RUN_A))
        self.assertFalse(previous.exists())
        self.assertFalse(stage.exists())

    def test_mid_build_edit_is_preserved_as_leftover_prev_warning(self):
        self.publish()
        previous_file = self.root / "riri-ai-handoff" / "packs" / "one.bin"

        def edit_then_build(stage, run_id):
            previous_file.write_bytes(b"user edit during build")
            _builder(b"new output")(stage, run_id)

        result = self.publish(RUN_B, builder=edit_then_build)
        self.assertIn("Previous handoff changed during build; backup preserved", result.warnings)
        self.assertEqual(result.leftover_prev_dir, self.root / f".riri-handoff-prev-{RUN_B}")
        self.assertEqual((result.leftover_prev_dir / "packs" / "one.bin").read_bytes(), b"user edit during build")
        self.assertEqual(inspect_handoff_destination(_scope(self.root)).run_id, RUN_B)

    def test_readonly_owned_file_is_removed_without_following_symlinks(self):
        self.publish()
        old_file = self.root / "riri-ai-handoff" / "packs" / "one.bin"
        old_file.chmod(0o444)
        outside = self.base / "outside.txt"
        outside.write_text("must survive", encoding="utf-8")
        link = self.root / "riri-ai-handoff" / "outside-link"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            link = None
        if link is not None:
            # A symlink is an unowned unsafe entry and must not be followed or deleted.
            self.assertEqual(inspect_handoff_destination(_scope(self.root)).status, "unsafe_reparse_or_unreadable")
            link.unlink()
        self.publish(RUN_B)
        self.assertEqual(outside.read_text(encoding="utf-8"), "must survive")
        self.assertTrue(old_file.parent.exists())

    def test_t10_hash_valid_forged_manifest_with_malicious_ledger_paths_refused(self):
        malicious_keys = (
            "../escape.txt",
            "/etc/passwd",
            "packs/file.txt:ads_stream",
            "C:drive_prefixed.txt",
            "packs/nested/../escape.txt",
        )
        for bad_key in malicious_keys:
            with self.subTest(bad_key=bad_key):
                dest = self.root / "riri-ai-handoff"
                if dest.exists():
                    shutil.rmtree(dest)
                dest.mkdir()
                manifest = {
                    "marker_identity_sha256": marker_identity_sha256(RUN_A),
                    "mode": "repository_handoff",
                    "owned_artifacts": {
                        bad_key: {"byte_size": 4, "sha256": hashlib.sha256(b"data").hexdigest()},
                    },
                    "run_id": RUN_A,
                    "schema_version": 1,
                    "tool_id": "riri_splitter",
                }
                manifest_raw = _canonical_json(manifest, newline=True)
                (dest / "handoff-manifest.json").write_bytes(manifest_raw)
                marker = {
                    "manifest_bytes": len(manifest_raw),
                    "manifest_sha256": hashlib.sha256(manifest_raw).hexdigest(),
                    "output_kind": "repository_handoff",
                    "run_id": RUN_A,
                    "schema_version": 1,
                    "tool_id": "riri_splitter",
                }
                (dest / ".riri-handoff-marker.json").write_bytes(_canonical_json(marker, newline=True))
                result = inspect_handoff_destination(_scope(self.root))
                self.assertEqual((result.status, result.exit_code), ("unowned_or_corrupt", 2))

    def test_t11_hardlink_and_fifo_and_root_symlink_refused(self):
        self.publish(RUN_A)
        dest = self.root / "riri-ai-handoff"
        outside = self.root / "external_hardlink.bin"
        try:
            os.link(dest / "packs" / "one.bin", outside)
        except (OSError, AttributeError):
            self.skipTest("Hardlinks are unavailable in this environment.")
        try:
            result = inspect_handoff_destination(_scope(self.root))
            self.assertEqual((result.status, result.exit_code), ("unsafe_reparse_or_unreadable", 2))
        finally:
            outside.unlink(missing_ok=True)

        marker_link = self.root / "external_marker.json"
        os.link(dest / ".riri-handoff-marker.json", marker_link)
        try:
            result = inspect_handoff_destination(_scope(self.root))
            self.assertEqual((result.status, result.exit_code), ("unsafe_reparse_or_unreadable", 2))
        finally:
            marker_link.unlink(missing_ok=True)

        if hasattr(os, "mkfifo"):
            fifo_path = dest / "packs" / "pipe.fifo"
            try:
                os.mkfifo(fifo_path)
            except OSError:
                pass
            else:
                try:
                    result = inspect_handoff_destination(_scope(self.root))
                    self.assertEqual((result.status, result.exit_code), ("unsafe_reparse_or_unreadable", 2))
                finally:
                    fifo_path.unlink(missing_ok=True)

        shutil.rmtree(dest)
        real_target = self.root / "real_target"
        real_target.mkdir()
        try:
            dest.symlink_to(real_target, target_is_directory=True)
        except (OSError, NotImplementedError):
            pass
        else:
            with self.assertRaises(ScopePathError):
                _scope(self.root)
            raw_scope = SimpleNamespace(
                repository_root=self.root,
                scan_scope=self.root,
                handoff_root=dest,
                is_git_repo=False,
            )
            result = inspect_handoff_destination(raw_scope)
            self.assertEqual((result.status, result.exit_code), ("unsafe_reparse_or_unreadable", 2))

    def test_t12_duplicate_json_keys_and_nan_infinity_refused(self):
        from riri_splitter import repo_publish

        bad_payloads = (
            b'{"run_id":"20261206T100000Z-aaaaaaaaaaaa","run_id":"20261206T100001Z-bbbbbbbbbbbb"}',
            b'{"a":1,"nested":{"k":1,"k":2}}',
            b'{"value":NaN}',
            b'{"value":Infinity}',
            b'{"value":-Infinity}',
        )
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(PublishSafetyError):
                    repo_publish._json_object(payload, "Test JSON")

        for bad_manifest in (
            (
                b'{"marker_identity_sha256":"' + marker_identity_sha256(RUN_A).encode("ascii")
                + b'","mode":"repository_handoff","owned_artifacts":{},"owned_artifacts":{},"run_id":"'
                + RUN_A.encode("ascii") + b'","schema_version":1,"tool_id":"riri_splitter"}\n'
            ),
            (
                b'{"marker_identity_sha256":"' + marker_identity_sha256(RUN_A).encode("ascii")
                + b'","mode":"repository_handoff","owned_artifacts":{},"run_id":"'
                + RUN_A.encode("ascii") + b'","schema_version":1,"score":NaN,"tool_id":"riri_splitter"}\n'
            ),
        ):
            dest = self.root / "riri-ai-handoff"
            if dest.exists():
                shutil.rmtree(dest)
            dest.mkdir()
            (dest / "handoff-manifest.json").write_bytes(bad_manifest)
            marker = {
                "manifest_bytes": len(bad_manifest),
                "manifest_sha256": hashlib.sha256(bad_manifest).hexdigest(),
                "output_kind": "repository_handoff",
                "run_id": RUN_A,
                "schema_version": 1,
                "tool_id": "riri_splitter",
            }
            (dest / ".riri-handoff-marker.json").write_bytes(_canonical_json(marker, newline=True))
            result = inspect_handoff_destination(_scope(self.root))
            self.assertEqual((result.status, result.exit_code), ("unowned_or_corrupt", 2))

    def test_t13_case_insensitive_duplicate_artifact_paths_in_ledger_refused(self):
        dest = self.root / "riri-ai-handoff"
        dest.mkdir()
        digest = hashlib.sha256(b"x").hexdigest()
        manifest = {
            "marker_identity_sha256": marker_identity_sha256(RUN_A),
            "mode": "repository_handoff",
            "owned_artifacts": {
                "packs/Item.py": {"byte_size": 1, "sha256": digest},
                "packs/item.py": {"byte_size": 1, "sha256": digest},
            },
            "run_id": RUN_A,
            "schema_version": 1,
            "tool_id": "riri_splitter",
        }
        manifest_raw = _canonical_json(manifest, newline=True)
        (dest / "handoff-manifest.json").write_bytes(manifest_raw)
        marker = {
            "manifest_bytes": len(manifest_raw),
            "manifest_sha256": hashlib.sha256(manifest_raw).hexdigest(),
            "output_kind": "repository_handoff",
            "run_id": RUN_A,
            "schema_version": 1,
            "tool_id": "riri_splitter",
        }
        (dest / ".riri-handoff-marker.json").write_bytes(_canonical_json(marker, newline=True))
        result = inspect_handoff_destination(_scope(self.root))
        self.assertEqual((result.status, result.exit_code), ("unowned_or_corrupt", 2))

    def test_x3_permanent_delete_unlinks_marker_last(self):
        from riri_splitter import repo_publish

        self.publish(RUN_A)
        dest = self.root / "riri-ai-handoff"
        unlinked: list[str] = []
        real_unlink = os.unlink

        def tracked_unlink(path, *args, **kwargs):
            unlinked.append(Path(path).name)
            return real_unlink(path, *args, **kwargs)

        with mock.patch("os.unlink", side_effect=tracked_unlink):
            repo_publish._remove_owned_tree(dest, verify_clean=True)
        self.assertTrue(unlinked)
        self.assertEqual(unlinked[-1], repo_publish.HANDOFF_MARKER_FILENAME)


class RepositoryModeV2CollisionTests(unittest.TestCase):
    @staticmethod
    def _run(*args: object) -> tuple[int, str]:
        import io
        from riri_splitter import engine

        buf = io.StringIO()
        import contextlib
        with contextlib.redirect_stdout(buf):
            code = engine.main([str(a) for a in args])
        return code, buf.getvalue()

    def test_v2_t15_t16_t17_collision_fail_sibling_reuse_overflow_and_isolated_clean(self) -> None:
        """V2-T15..T17: Collision fail (exit 3), sibling allocation/reuse/overflow, isolated Clean."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            repo = base / "repo"
            repo.mkdir()
            (repo / ".git").mkdir()
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")

            # Unowned ai-code-slices/ and AI_CODE_SLICES.md trigger exit 3 collision_detected by default (--on-collision=fail).
            unowned_dir = repo / "ai-code-slices"
            unowned_dir.mkdir()
            (unowned_dir / "keep.txt").write_text("user notes\n", encoding="utf-8")
            unowned_ptr = repo / "AI_CODE_SLICES.md"
            unowned_ptr.write_text("# User README\n", encoding="utf-8")

            c_fail, out_fail = self._run("split", repo, "--repo-mode", "--include-untracked")
            self.assertEqual(c_fail, 3, out_fail)
            self.assertIn("collision_detected", out_fail)
            self.assertIn("--on-collision=sibling", out_fail)
            self.assertEqual((unowned_dir / "keep.txt").read_text(encoding="utf-8"), "user notes\n")
            self.assertEqual(unowned_ptr.read_text(encoding="utf-8"), "# User README\n")

            # Sibling allocation -> ai-code-slices-2/ + AI_CODE_SLICES_2.md linked together.
            c_sib, out_sib = self._run(
                "split", repo, "--repo-mode", "--include-untracked", "--on-collision=sibling",
            )
            self.assertEqual(c_sib, 0, out_sib)
            sib_dir = repo / "ai-code-slices-2"
            sib_ptr = repo / "AI_CODE_SLICES_2.md"
            self.assertTrue((sib_dir / "00_MAP.md").is_file())
            self.assertTrue(sib_ptr.is_file())
            ptr_text = sib_ptr.read_text(encoding="utf-8")
            self.assertIn("ai-code-slices-2/00_MAP.md", ptr_text)
            self.assertFalse((repo / "ai-code-slices-3").exists())

            # Reuse-before-allocate: re-running with --on-collision=sibling updates ai-code-slices-2 & AI_CODE_SLICES_2.md.
            (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
            c_reuse, out_reuse = self._run(
                "split", repo, "--repo-mode", "--include-untracked", "--on-collision=sibling",
            )
            self.assertEqual(c_reuse, 0, out_reuse)
            self.assertFalse((repo / "ai-code-slices-3").exists())
            self.assertIn("x = 2", (repo / "app.py").read_text(encoding="utf-8"))

            # Exact-path Clean on sibling removes ONLY ai-code-slices-2/ and AI_CODE_SLICES_2.md; unowned files untouched!
            c_clean, out_clean = self._run("clean", sib_dir, "--yes")
            self.assertEqual(c_clean, 0, out_clean)
            self.assertFalse(sib_dir.exists())
            self.assertFalse(sib_ptr.exists())
            self.assertTrue((unowned_dir / "keep.txt").is_file())
            self.assertTrue(unowned_ptr.is_file())

            # Collision also catches regular file at ai-code-slices & case-variants.
            file_repo = base / "file_collide"
            file_repo.mkdir()
            (file_repo / ".git").mkdir()
            (file_repo / "main.py").write_text("y = 1\n", encoding="utf-8")
            (file_repo / "ai-code-slices").write_text("regular file\n", encoding="utf-8")
            cf, of = self._run("split", file_repo, "--repo-mode", "--include-untracked")
            self.assertEqual(cf, 3, of)
            self.assertIn("collision_detected", of)

            if os.name == "nt":
                case_repo = base / "case_collide"
                case_repo.mkdir()
                (case_repo / ".git").mkdir()
                (case_repo / "main.py").write_text("z = 1\n", encoding="utf-8")
                (case_repo / "AI-CODE-SLICES").mkdir()
                cc, oc = self._run("split", case_repo, "--repo-mode", "--include-untracked")
                self.assertEqual(cc, 3, oc)
                self.assertIn("collision_detected", oc)

            # Bounded overflow beyond 9 slots fails closed (exit 3).
            full_repo = base / "full_slots"
            full_repo.mkdir()
            (full_repo / ".git").mkdir()
            (full_repo / "app.py").write_text("a = 1\n", encoding="utf-8")
            (full_repo / "ai-code-slices").mkdir()
            for slot in range(2, 10):
                (full_repo / f"ai-code-slices-{slot}").mkdir()
            co, oo = self._run(
                "split", full_repo, "--repo-mode", "--include-untracked", "--on-collision=sibling",
            )
            self.assertEqual(co, 3, oo)
            self.assertIn("occupied", oo.lower())

    def test_v2_sibling_pointer_gitignore_visibility_checks_allocated_pointer(self) -> None:
        """Ignoring colliding user AI_CODE_SLICES.md allows sibling AI_CODE_SLICES_2.md; ignoring AI_CODE_SLICES_2.md fails closed (exit 2)."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)

            # Case 1: AI_CODE_SLICES.md is user-owned and ignored by .gitignore; AI_CODE_SLICES_2.md is NOT ignored -> succeeds.
            repo_ok = base / "repo_ok"
            repo_ok.mkdir()
            (repo_ok / ".git").mkdir()
            (repo_ok / "app.py").write_text("x = 1\n", encoding="utf-8")
            (repo_ok / "AI_CODE_SLICES.md").write_text("# User notes\n", encoding="utf-8")
            (repo_ok / ".gitignore").write_text("AI_CODE_SLICES.md\n", encoding="utf-8")

            c_ok, out_ok = self._run(
                "split", repo_ok, "--repo-mode", "--include-untracked", "--on-collision=sibling",
            )
            self.assertEqual(c_ok, 0, out_ok)
            self.assertTrue((repo_ok / "ai-code-slices" / "00_MAP.md").is_file())
            self.assertTrue((repo_ok / "AI_CODE_SLICES_2.md").is_file())
            self.assertEqual((repo_ok / "AI_CODE_SLICES.md").read_text(encoding="utf-8"), "# User notes\n")
            c_clean, out_clean = self._run("clean", repo_ok / "ai-code-slices", "--yes")
            self.assertEqual(c_clean, 0, out_clean)

            # Case 2: AI_CODE_SLICES.md is user-owned and .gitignore ignores the allocated sibling AI_CODE_SLICES_2.md -> exit 2.
            repo_blocked = base / "repo_blocked"
            repo_blocked.mkdir()
            (repo_blocked / ".git").mkdir()
            (repo_blocked / "app.py").write_text("x = 1\n", encoding="utf-8")
            (repo_blocked / "AI_CODE_SLICES.md").write_text("# User notes\n", encoding="utf-8")
            (repo_blocked / ".gitignore").write_text("AI_CODE_SLICES_2.md\n", encoding="utf-8")

            c_blocked, out_blocked = self._run(
                "split", repo_blocked, "--repo-mode", "--include-untracked", "--on-collision=sibling",
            )
            self.assertEqual(c_blocked, 2, out_blocked)
            self.assertIn("AI_CODE_SLICES_2.md", out_blocked)
            self.assertFalse((repo_blocked / "ai-code-slices").exists())
            self.assertFalse((repo_blocked / "AI_CODE_SLICES_2.md").exists())

    def test_v2_2_atomic_republish_over_v2_1_leaves_zero_parallel_folders(self) -> None:
        """Republishing v2.2 over a ledger-owned v2.1 handoff replaces 01_* with prefixless folders atomically."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            repo = base / "repo"
            repo.mkdir()
            (repo / ".git").mkdir()
            (repo / "src").mkdir()
            (repo / "src" / "app.py").write_text(
                "".join(f"def fn_{i}():\n    return {i}\n\n" for i in range(40)),
                encoding="utf-8",
            )
            # First publish v2.2 to establish ledger, then simulate a v2.1 01_src__app folder in ledger.
            c1, out1 = self._run(
                "split", repo, "--repo-mode", "--include-untracked",
                "--threshold-lines", "20", "--max-lines", "30",
            )
            self.assertEqual(c1, 0, out1)
            handoff = repo / "ai-code-slices"
            self.assertTrue((handoff / "src__app" / "index.md").is_file())
            self.assertFalse((handoff / "01_src__app").exists())

            # Simulate a clean v2.1 handoff + ledger entry on disk, then republish v2.2 over it.
            from riri_splitter import repo_ledger, repo_publish

            entry = repo_ledger.load_ledger_entry(repo, "ai-code-slices")
            self.assertIsNotNone(entry)
            old_dir = handoff / "src__app"
            v21_dir = handoff / "01_src__app"
            old_dir.rename(v21_dir)
            new_artifacts = {}
            for rel, rec in entry["owned_artifacts"].items():
                new_rel = rel.replace("src__app/", "01_src__app/", 1) if rel.startswith("src__app/") else rel
                new_artifacts[new_rel] = rec
            entry["layout_version"] = 3
            entry["owned_dirs"] = ["01_src__app"]
            entry["owned_artifacts"] = new_artifacts
            repo_ledger.save_ledger_entry(repo, "ai-code-slices", entry)
            self.assertTrue(v21_dir.is_dir())

            # Republish v2.2 over v2.1: must succeed and leave ZERO 01_* parallel folders.
            c2, out2 = self._run(
                "split", repo, "--repo-mode", "--include-untracked",
                "--threshold-lines", "20", "--max-lines", "30",
            )
            self.assertEqual(c2, 0, out2)
            self.assertTrue((handoff / "src__app" / "index.md").is_file())
            self.assertFalse((handoff / "01_src__app").exists())
            self.assertEqual(
                [p.name for p in handoff.iterdir() if p.is_dir()],
                ["src__app"],
            )

    def test_v2_2_numeric_and_metadata_named_sources_publish_without_staging_leaks(self) -> None:
        from riri_splitter.repo_scope import make_v2_2_folder_names

        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder) / "repo"
            repo.mkdir()
            (repo / ".git").mkdir()
            source_names = ("1.py", "2.py", "exclusions.json.py", "README.md.py")
            source_text = "".join(f"def fn_{i}():\n    return {i}\n\n" for i in range(30))
            for name in source_names:
                (repo / name).write_text(source_text, encoding="utf-8")

            code, output = self._run(
                "split", repo, "--repo-mode", "--include-untracked",
                "--threshold-lines", "10", "--max-lines", "12",
            )
            self.assertEqual(code, 0, output)
            handoff = repo / "ai-code-slices"
            expected = make_v2_2_folder_names(source_names)
            for name in source_names:
                folder_name = expected[name]
                self.assertTrue(folder_name.startswith("s_"), (name, folder_name))
                self.assertTrue((handoff / folder_name / "index.md").is_file(), (name, folder_name))
            self.assertFalse(any(path.name == ".riri-staging" for path in handoff.rglob("*")))


if __name__ == "__main__":
    unittest.main()
