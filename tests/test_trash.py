from __future__ import annotations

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
            original_rename = os.rename
            observed: list[Path] = []

            def checked_rename(source, destination):
                destination = Path(destination)
                info = data_home / "Trash" / "info" / (destination.name + ".trashinfo")
                self.assertTrue(info.is_file(), "trashinfo must exist before the item is moved")
                observed.append(info)
                return original_rename(source, destination)

            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(data_home)}):
                with mock.patch.object(trash.os, "rename", side_effect=checked_rename):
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
                    trash.os,
                    "rename",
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


    def _run_fake_windows_preflight(
        self,
        path: Path,
        *,
        registry_values=None,
        drive_type: int = 3,
        query_result: int = 0,
        item_size: int = 0,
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
                return trash._windows_preflight(path, [(path, _regular_info(item_size))])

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
