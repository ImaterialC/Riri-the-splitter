from __future__ import annotations

import ctypes
import errno
import os
from pathlib import Path
import stat
import sys
import tempfile
import types
import unittest
from urllib.parse import quote
from unittest import mock

from riri_splitter import trash


def _regular_info(size: int = 0) -> os.stat_result:
    return os.stat_result((stat.S_IFREG | 0o600, 1, 1, 1, 0, 0, size, 0, 0, 0))


class TrashTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "macOS system root aliases are platform-specific")
    def test_macos_temp_root_alias_passes_ancestor_preflight(self) -> None:
        trash._assert_existing_components_nonreparse(Path("/var/tmp"))

    def test_batch_rejects_nested_parent_and_child_paths(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder) / "parent"
            child = parent / "child.txt"
            parent.mkdir()
            child.write_text("keep", encoding="utf-8")
            with self.assertRaises(trash.TrashUnavailableError):
                trash.move_many_to_trash([parent, child])
            self.assertTrue(child.is_file())

    def test_walk_rejects_symlink_inside_tree(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "target"
            root.mkdir()
            outside = Path(folder) / "outside.txt"
            outside.write_text("keep", encoding="utf-8")
            link = root / "linked.txt"
            try:
                link.symlink_to(outside)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Symlinks are unavailable: {exc}")
            with self.assertRaises(trash.TrashUnavailableError):
                trash._walk_verified(root)
            self.assertTrue(outside.exists())
            self.assertTrue(link.is_symlink())

    @unittest.skipUnless(sys.platform.startswith("linux"), "FreeDesktop Trash behavior is Linux-specific")
    def test_linux_writes_trashinfo_before_rename_and_percent_encodes_path(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            data_home = base / "xdg"
            target = base / "a file 100%.txt"
            target.write_text("payload", encoding="utf-8")
            original_rename = trash._rename_no_replace
            observed: list[Path] = []

            def checked_rename(source, destination):
                destination = Path(destination)
                info = data_home / "Trash" / "info" / (destination.name + ".trashinfo")
                self.assertTrue(info.is_file(), "trashinfo must exist before the item is moved")
                observed.append(info)
                return original_rename(source, destination)

            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(data_home)}):
                with mock.patch.object(trash, "_rename_no_replace", side_effect=checked_rename):
                    moved = trash.move_to_trash(target)
            self.assertFalse(target.exists())
            self.assertTrue(moved.is_file())
            self.assertEqual(len(observed), 1)
            metadata = observed[0].read_text(encoding="utf-8")
            self.assertIn("Path=" + quote(str(target), safe="/"), metadata)
            self.assertIn("[Trash Info]", metadata)
            self.assertIn("DeletionDate=", metadata)

    @unittest.skipUnless(sys.platform.startswith("linux"), "FreeDesktop Trash behavior is Linux-specific")
    def test_linux_exdev_unwinds_metadata_and_retains_original_target(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            data_home = base / "xdg"
            target = base / "report.txt"
            target.write_text("keep", encoding="utf-8")
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(data_home)}):
                with mock.patch.object(
                    trash,
                    "_rename_no_replace",
                    side_effect=OSError(errno.EXDEV, "cross-device link"),
                ):
                    with self.assertRaises(trash.TrashUnavailableError):
                        trash.move_to_trash(target)
            self.assertTrue(target.is_file())
            self.assertEqual(target.read_text(encoding="utf-8"), "keep")
            info_dir = data_home / "Trash" / "info"
            self.assertTrue(info_dir.is_dir())
            self.assertEqual(list(info_dir.iterdir()), [])

    @unittest.skipUnless(sys.platform.startswith("linux"), "FreeDesktop Trash behavior is Linux-specific")
    def test_linux_uses_collision_safe_metadata_name(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            data_home = base / "xdg"
            target = base / "report.txt"
            target.write_text("keep", encoding="utf-8")
            info_dir = data_home / "Trash" / "info"
            info_dir.mkdir(parents=True)
            (info_dir / "report.txt.trashinfo").write_text("occupied", encoding="utf-8")
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(data_home)}):
                moved = trash.move_to_trash(target)
            self.assertEqual(moved.name, "report.txt.1")
            self.assertTrue((info_dir / "report.txt.trashinfo").is_file())
            self.assertTrue((info_dir / "report.txt.1.trashinfo").is_file())

    def test_windows_extended_and_unc_paths_are_rejected_before_shell_calls(self) -> None:
        for raw in (r"\\?\C:\long\path", r"\\server\share\path"):
            with self.subTest(path=raw):
                with self.assertRaises(trash.TrashUnavailableError):
                    trash._windows_preflight(Path(raw), [])

    def test_windows_no_recycle_policy_fails_closed(self) -> None:
        class FakeKey:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        class FakeWinReg:
            KEY_READ = 1
            HKEY_CURRENT_USER = object()
            HKEY_LOCAL_MACHINE = object()

            @staticmethod
            def OpenKey(_hive, _key, *_args):
                return FakeKey()

            @staticmethod
            def QueryValueEx(_key, value_name):
                if value_name == "NoRecycleFiles":
                    return 1, 4
                raise FileNotFoundError(value_name)

        with mock.patch.dict(sys.modules, {"winreg": FakeWinReg}):
            with self.assertRaises(trash.TrashUnavailableError):
                trash._windows_preflight(Path(r"C:\target"), [(Path(r"C:\target"), _regular_info())])

    def test_windows_aborted_shell_operation_never_deletes_target(self) -> None:
        class FakeProcedure:
            argtypes = None
            restype = None

            def __call__(self, pointer):
                pointer._obj.fAnyOperationsAborted = 1
                return 0

        shell = types.SimpleNamespace(SHFileOperationW=FakeProcedure())

        def fake_windll(name, **_kwargs):
            self.assertEqual(name, "shell32")
            return shell

        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "keep.txt"
            target.write_text("still here", encoding="utf-8")
            entries = trash._walk_verified(target)
            with mock.patch.object(trash, "_windows_preflight", return_value="C:\\"):
                with mock.patch.object(trash.ctypes, "WinDLL", side_effect=fake_windll, create=True):
                    with self.assertRaises(trash.TrashOperationError):
                        trash._windows_move(target, entries)
            self.assertTrue(target.is_file())
            self.assertEqual(target.read_text(encoding="utf-8"), "still here")

    def test_windows_batch_builds_double_null_list_and_dispatches_one_shell_call(self) -> None:
        targets = [Path(r"C:\first"), Path(r"C:\second")]
        source = trash._windows_source_buffer(targets)
        expected = r"C:\first" + "\0" + r"C:\second" + "\0\0"
        self.assertEqual(ctypes.wstring_at(ctypes.addressof(source), len(expected)), expected)

        class FakeProcedure:
            argtypes = None
            restype = None

            def __init__(self):
                self.calls = 0

            def __call__(self, _pointer):
                self.calls += 1
                return 0

        procedure = FakeProcedure()
        shell = types.SimpleNamespace(SHFileOperationW=procedure)
        with mock.patch.object(trash, "_windows_preflight_many", return_value=["C:\\"]):
            with mock.patch.object(trash.ctypes, "WinDLL", return_value=shell, create=True):
                with mock.patch.object(trash.os.path, "lexists", return_value=False):
                    moved = trash._windows_move_many([(targets[0], []), (targets[1], [])])
        self.assertEqual(moved, targets)
        self.assertEqual(procedure.calls, 1)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux renameat2 behavior is platform-specific")
    def test_linux_no_replace_rename_preserves_existing_destination(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source"
            destination = Path(folder) / "destination"
            source.write_text("source", encoding="utf-8")
            destination.write_text("existing", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                trash._rename_no_replace(source, destination)
            self.assertEqual(source.read_text(encoding="utf-8"), "source")
            self.assertEqual(destination.read_text(encoding="utf-8"), "existing")


    def _run_fake_windows_preflight(
        self,
        path: Path,
        *,
        registry_values=None,
        drive_type: int = 3,
        query_result: int = 0,
        item_size: int = 0,
        batch_paths=None,
        item_sizes=None,
        batch_entries=None,
    ):
        values = registry_values or {}

        class FakeKey:
            def __init__(self, hive, name):
                self.hive = hive
                self.name = name

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        class FakeWinReg:
            KEY_READ = 1
            HKEY_CURRENT_USER = "HKCU"
            HKEY_LOCAL_MACHINE = "HKLM"

            @staticmethod
            def OpenKey(hive, name, *_args):
                return FakeKey(hive, name)

            @staticmethod
            def QueryValueEx(key, value_name):
                lookup = (key.hive, key.name, value_name)
                if lookup not in values:
                    raise FileNotFoundError(value_name)
                return values[lookup], 4

        class FakeProcedure:
            argtypes = None
            restype = None

            def __init__(self, callback):
                self.callback = callback

            def __call__(self, *args):
                return self.callback(*args)

        volume_key = (
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"
            + r"\{TEST-GUID}"
        )
        kernel32 = types.SimpleNamespace(
            GetVolumePathNameW=FakeProcedure(
                lambda _path, buffer, _size: (setattr(buffer, "value", "C:\\") or 1)
            ),
            GetDriveTypeW=FakeProcedure(lambda _path: drive_type),
            GetVolumeNameForVolumeMountPointW=FakeProcedure(
                lambda _path, buffer, _size: (
                    setattr(buffer, "value", "\\\\?\\Volume{TEST-GUID}\\") or 1
                )
            ),
        )

        def query(_root, pointer):
            pointer._obj.i64Size = 0
            pointer._obj.i64NumItems = 0
            return query_result

        shell32 = types.SimpleNamespace(
            SHQueryRecycleBinW=FakeProcedure(query),
            SHFileOperationW=FakeProcedure(lambda _pointer: 0),
        )

        def fake_windll(name, **_kwargs):
            return kernel32 if name == "kernel32" else shell32

        with mock.patch.dict(sys.modules, {"winreg": FakeWinReg}):
            with mock.patch.object(
                trash.ctypes, "WinDLL", side_effect=fake_windll, create=True
            ):
                targets = batch_paths or [path]
                sizes = item_sizes or [item_size] * len(targets)
                entries = batch_entries or [
                    (target, _regular_info(size)) for target, size in zip(targets, sizes)
                ]
                return trash._windows_preflight_many(targets, entries)

    def test_windows_preflight_rejects_non_fixed_drive(self) -> None:
        with self.assertRaises(trash.TrashUnavailableError):
            self._run_fake_windows_preflight(Path(r"C:\target"), drive_type=2)

    def test_windows_preflight_rejects_per_volume_nuke_on_delete(self) -> None:
        key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume\{TEST-GUID}"
        with self.assertRaises(trash.TrashUnavailableError):
            self._run_fake_windows_preflight(
                Path(r"C:\target"),
                registry_values={("HKCU", key, "NukeOnDelete"): 1},
            )

    def test_windows_preflight_rejects_quota_exceeded(self) -> None:
        key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume\{TEST-GUID}"
        with self.assertRaises(trash.TrashUnavailableError):
            self._run_fake_windows_preflight(
                Path(r"C:\target"),
                registry_values={("HKCU", key, "MaxCapacity"): 1},
                item_size=1024 * 1024 + 1,
            )

    def test_windows_preflight_checks_combined_batch_against_existing_bin_size(self) -> None:
        key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume\{TEST-GUID}"
        paths = [Path(r"C:\one"), Path(r"C:\two")]
        with self.assertRaises(trash.TrashUnavailableError):
            self._run_fake_windows_preflight(
                paths[0],
                registry_values={("HKCU", key, "MaxCapacity"): 1},
                batch_paths=paths,
                item_sizes=[600_000, 600_000],
            )

    def test_windows_batch_capacity_includes_regular_files_inside_directory_targets(self) -> None:
        key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume\{TEST-GUID}"
        root = Path(r"C:\directory")
        other = Path(r"C:\other")
        entries = [
            (root / "nested.txt", _regular_info(600_000)),
            (other, _regular_info(500_000)),
        ]
        with self.assertRaises(trash.TrashUnavailableError):
            self._run_fake_windows_preflight(
                root,
                registry_values={("HKCU", key, "MaxCapacity"): 1},
                batch_paths=[root, other],
                batch_entries=entries,
            )

    def test_windows_preflight_rejects_paths_over_258_characters(self) -> None:
        too_long = Path("C:\\" + ("x" * 260))
        with self.assertRaises(trash.TrashUnavailableError):
            self._run_fake_windows_preflight(too_long)

    def test_windows_preflight_rejects_failed_recycle_bin_query(self) -> None:
        with self.assertRaises(trash.TrashUnavailableError):
            self._run_fake_windows_preflight(
                Path(r"C:\target"),
                query_result=1,
            )

    def test_windows_move_rejects_reparse_tree_before_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "target"
            root.mkdir()
            original = Path(folder) / "original.txt"
            original.write_text("still here", encoding="utf-8")
            link = root / "link.txt"
            try:
                link.symlink_to(original)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Symlinks are unavailable: {exc}")
            with mock.patch.object(trash, "_windows_preflight") as preflight:
                with self.assertRaises(trash.TrashUnavailableError):
                    entries = trash._walk_verified(root)
                    trash._windows_move(root, entries)
            preflight.assert_not_called()
            self.assertTrue(root.is_dir())
            self.assertTrue(original.is_file())
            self.assertTrue(link.is_symlink())

    @unittest.skipUnless(sys.platform.startswith("linux"), "FreeDesktop Trash behavior is Linux-specific")
    def test_linux_refuses_symlinked_trash_parent_directory(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            data_home = base / "xdg"
            elsewhere = base / "elsewhere"
            elsewhere.mkdir()
            data_home.mkdir()
            (data_home / "Trash").symlink_to(elsewhere, target_is_directory=True)
            target = base / "safe.txt"
            target.write_text("keep", encoding="utf-8")
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(data_home)}):
                with self.assertRaises(trash.TrashUnavailableError):
                    trash.move_to_trash(target)
            self.assertTrue(target.is_file())
            self.assertEqual(list(elsewhere.iterdir()), [])


    @unittest.skipUnless(sys.platform.startswith("linux"), "Ancestor symlink test is Linux-specific")
    def test_move_to_trash_rejects_symlinked_target_ancestor_before_tree_walk(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            real_parent = base / "real-parent"
            real_parent.mkdir()
            target = real_parent / "safe.txt"
            target.write_text("keep", encoding="utf-8")
            linked_parent = base / "linked-parent"
            try:
                linked_parent.symlink_to(real_parent, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Directory symlinks are unavailable: {exc}")

            alias_target = linked_parent / "safe.txt"
            with mock.patch.object(trash, "_walk_verified") as walk:
                with self.assertRaises(trash.TrashUnavailableError):
                    trash.move_to_trash(alias_target)
            walk.assert_not_called()
            self.assertTrue(target.is_file())
            self.assertEqual(target.read_text(encoding="utf-8"), "keep")


if __name__ == "__main__":
    unittest.main()
