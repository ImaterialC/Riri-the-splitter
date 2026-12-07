"""Fail-closed, standard-library-only moves to the operating-system Trash.

A requested Trash move either succeeds or raises a TrashError. This module
never converts a failed Recycle Bin operation into a permanent delete.
Linux intentionally uses the per-user FreeDesktop Trash only; external-volume
top-level .Trash-$uid directories are deliberately omitted.
"""
from __future__ import annotations

import ctypes
import errno
import os
from pathlib import Path
import stat
import sys
from datetime import datetime
from urllib.parse import quote


class TrashError(OSError):
    """Base class for safe Trash failures."""


class TrashUnavailableError(TrashError):
    """The platform, volume, policy, or Trash configuration is unsupported."""


class TrashOperationError(TrashError):
    """The OS accepted or began a Trash operation but did not complete it."""


def _is_reparse(path: Path, info: os.stat_result) -> bool:
    if stat.S_ISLNK(info.st_mode):
        return True
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if getattr(info, "st_file_attributes", 0) & flag:
        return True
    checker = getattr(path, "is_junction", None)
    if callable(checker):
        try:
            return bool(checker())
        except OSError as exc:
            raise TrashUnavailableError(f"Cannot verify whether {path} is a junction: {exc}") from exc
    return False


def _walk_verified(target: Path) -> list[tuple[Path, os.stat_result]]:
    """Return a complete lstat tree without following links or accepting special entries."""
    try:
        root_info = os.lstat(target)
    except OSError as exc:
        raise TrashUnavailableError(f"Cannot inspect Trash target {target}: {exc}") from exc
    entries: list[tuple[Path, os.stat_result]] = []
    pending: list[tuple[Path, os.stat_result]] = [(target, root_info)]
    while pending:
        current, info = pending.pop()
        if _is_reparse(current, info):
            raise TrashUnavailableError(f"Trash target contains a symlink, junction, or reparse point: {current}")
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise TrashUnavailableError(f"Trash target contains a special filesystem entry: {current}")
        entries.append((current, info))
        if stat.S_ISDIR(info.st_mode):
            try:
                with os.scandir(current) as iterator:
                    children = [(Path(item.path), os.lstat(item.path)) for item in iterator]
            except OSError as exc:
                raise TrashUnavailableError(f"Cannot completely inspect Trash target directory {current}: {exc}") from exc
            pending.extend(children)
    return entries


def _clear_windows_readonly(entries: list[tuple[Path, os.stat_result]]) -> None:
    """Clear READONLY only after the entire tree passed the non-reparse walk."""
    readonly = getattr(stat, "FILE_ATTRIBUTE_READONLY", 1)
    for path, info in entries:
        if getattr(info, "st_file_attributes", 0) & readonly:
            try:
                os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
            except OSError as exc:
                raise TrashOperationError(f"Could not clear READONLY on verified Trash entry {path}: {exc}") from exc


def _registry_value(winreg, hive, key_name: str, value_name: str):
    try:
        with winreg.OpenKey(hive, key_name, 0, winreg.KEY_READ) as key:
            value, _kind = winreg.QueryValueEx(key, value_name)
            return value
    except FileNotFoundError:
        return None
    except OSError as exc:
        if getattr(exc, "winerror", None) == 2 or getattr(exc, "errno", None) == errno.ENOENT:
            return None
        raise TrashUnavailableError(
            f"Cannot verify Windows Recycle Bin policy {key_name}\\{value_name}: {exc}"
        ) from exc


def _windows_preflight(target: Path, entries: list[tuple[Path, os.stat_result]]):
    raw = os.fspath(target)
    normalized = raw.replace("/", "\\")
    if normalized.startswith("\\\\?\\") or normalized.startswith("\\\\") or raw.startswith("//"):
        raise TrashUnavailableError("Windows Recycle Bin does not accept UNC or extended-length paths.")

    for path, _info in entries:
        units = len(os.fspath(path).encode("utf-16-le")) // 2
        if units > 258:
            raise TrashUnavailableError(
                f"Windows Recycle Bin path exceeds 258 UTF-16 code units: {path}"
            )

    try:
        import winreg
    except ImportError as exc:
        raise TrashUnavailableError("Windows registry policy cannot be checked.") from exc

    policy_key = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        if _registry_value(winreg, hive, policy_key, "NoRecycleFiles") == 1:
            raise TrashUnavailableError("Windows policy NoRecycleFiles=1 disables Recycle Bin moves.")

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    volume_buffer = ctypes.create_unicode_buffer(32768)
    if not kernel32.GetVolumePathNameW(
        ctypes.c_wchar_p(raw), volume_buffer, len(volume_buffer)
    ):
        raise TrashUnavailableError("Could not resolve the target's Windows volume mount path.")
    volume_root = volume_buffer.value
    if kernel32.GetDriveTypeW(ctypes.c_wchar_p(volume_root)) != 3:
        raise TrashUnavailableError("Windows Recycle Bin moves require a fixed local drive.")

    guid_buffer = ctypes.create_unicode_buffer(32768)
    if not kernel32.GetVolumeNameForVolumeMountPointW(
        ctypes.c_wchar_p(volume_root), guid_buffer, len(guid_buffer)
    ):
        raise TrashUnavailableError("Could not resolve the volume GUID for Recycle Bin policy checks.")
    guid = guid_buffer.value
    if guid.startswith("\\\\?\\Volume{") and guid.endswith("}\\"):
        guid = guid[len("\\\\?\\Volume"):].rstrip("\\")
    else:
        guid = guid.rstrip("\\")
    volume_key = (
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume" + "\\"
        + guid
    )
    if _registry_value(winreg, winreg.HKEY_CURRENT_USER, volume_key, "NukeOnDelete") == 1:
        raise TrashUnavailableError("This volume is configured with NukeOnDelete=1.")

    class SHQUERYRBINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", ctypes.c_ulong),
            ("i64Size", ctypes.c_longlong),
            ("i64NumItems", ctypes.c_longlong),
        ]

    query = SHQUERYRBINFO()
    query.cbSize = ctypes.sizeof(SHQUERYRBINFO)
    shell32.SHQueryRecycleBinW.argtypes = [
        ctypes.c_wchar_p, ctypes.POINTER(SHQUERYRBINFO)
    ]
    shell32.SHQueryRecycleBinW.restype = ctypes.c_long
    result = shell32.SHQueryRecycleBinW(volume_root, ctypes.byref(query))
    if result != 0:
        raise TrashUnavailableError(
            f"Windows could not verify Recycle Bin state (HRESULT {result})."
        )

    max_capacity = _registry_value(winreg, winreg.HKEY_CURRENT_USER, volume_key, "MaxCapacity")
    item_bytes = sum(
        info.st_size for _path, info in entries if stat.S_ISREG(info.st_mode)
    )
    if max_capacity is not None:
        try:
            capacity_bytes = int(max_capacity) * 1024 * 1024
        except (TypeError, ValueError, OverflowError) as exc:
            raise TrashUnavailableError("The configured Recycle Bin MaxCapacity is invalid.") from exc
        if item_bytes > capacity_bytes:
            raise TrashUnavailableError(
                "The target exceeds this volume's configured Recycle Bin MaxCapacity."
            )
    _clear_windows_readonly(entries)
    return volume_root


def _windows_move(target: Path, entries: list[tuple[Path, os.stat_result]]) -> Path:
    _windows_preflight(target, entries)

    class SHFILEOPSTRUCTW(ctypes.Structure):
        if ctypes.sizeof(ctypes.c_void_p) == 4:
            _pack_ = 1
        _fields_ = [
            ("hwnd", ctypes.c_void_p),
            ("wFunc", ctypes.c_uint),
            ("pFrom", ctypes.c_wchar_p),
            ("pTo", ctypes.c_wchar_p),
            ("fFlags", ctypes.c_ushort),
            ("fAnyOperationsAborted", ctypes.c_int),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", ctypes.c_wchar_p),
        ]

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
    shell32.SHFileOperationW.restype = ctypes.c_int
    source = ctypes.create_unicode_buffer(os.fspath(target) + "\0\0")
    operation = SHFILEOPSTRUCTW()
    operation.hwnd = None
    operation.wFunc = 3
    operation.pFrom = ctypes.cast(source, ctypes.c_wchar_p)
    operation.pTo = None
    # FO_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    operation.fFlags = 0x0040 | 0x0010 | 0x0004 | 0x0400
    operation.fAnyOperationsAborted = 0
    operation.hNameMappings = None
    operation.lpszProgressTitle = None
    result = shell32.SHFileOperationW(ctypes.byref(operation))
    if result != 0 or operation.fAnyOperationsAborted != 0 or os.path.lexists(target):
        raise TrashOperationError(
            "Windows Recycle Bin operation did not complete "
            f"(result={result}, aborted={operation.fAnyOperationsAborted})."
        )
    return target



def _assert_existing_components_nonreparse(path: Path) -> None:
    """Reject links in every existing path component before creating Trash paths."""
    absolute = Path(os.path.abspath(os.fspath(path)))
    current = Path(absolute.anchor)
    for component in absolute.parts[1:]:
        current = current / component
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise TrashUnavailableError(f"Cannot verify Trash path component {current}: {exc}") from exc
        if _is_reparse(current, info):
            raise TrashUnavailableError(f"Trash path contains a symlink or reparse point: {current}")


def _assert_safe_directory(path: Path) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
        info = os.lstat(path)
    except OSError as exc:
        raise TrashUnavailableError(f"Cannot prepare Trash directory {path}: {exc}") from exc
    if _is_reparse(path, info) or not stat.S_ISDIR(info.st_mode):
        raise TrashUnavailableError(f"Trash location is not an ordinary directory: {path}")


def _linux_move(target: Path, entries: list[tuple[Path, os.stat_result]]) -> Path:
    data_home = Path(
        os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")
    ).expanduser()
    if not data_home.is_absolute():
        raise TrashUnavailableError("XDG_DATA_HOME must be an absolute path.")
    trash_root = data_home / "Trash"
    _assert_existing_components_nonreparse(data_home)
    files_dir, info_dir = trash_root / "files", trash_root / "info"
    _assert_existing_components_nonreparse(files_dir)
    _assert_safe_directory(files_dir)
    _assert_existing_components_nonreparse(info_dir)
    _assert_safe_directory(info_dir)
    try:
        if os.stat(files_dir).st_dev != os.stat(info_dir).st_dev:
            raise TrashUnavailableError("FreeDesktop Trash files and info directories are on different filesystems.")
        if os.stat(target).st_dev != os.stat(files_dir).st_dev:
            raise TrashUnavailableError(
                "The FreeDesktop Trash is on another filesystem; cross-volume moves are not attempted."
            )
    except OSError as exc:
        raise TrashUnavailableError(
            f"Cannot verify the FreeDesktop Trash filesystem: {exc}"
        ) from exc

    stem = target.name or "item"
    for suffix in range(10000):
        name = stem if suffix == 0 else f"{stem}.{suffix}"
        destination = files_dir / name
        info_path = info_dir / f"{name}.trashinfo"
        if os.path.lexists(destination):
            continue
        payload = (
            "[Trash Info]\n"
            f"Path={quote(os.fspath(target), safe='/')}\n"
            f"DeletionDate={datetime.now().astimezone().strftime('%Y-%m-%dT%H:%M:%S')}\n"
        ).encode("utf-8")
        descriptor = None
        try:
            descriptor = os.open(
                os.fspath(info_path),
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0),
                0o600,
            )
            with os.fdopen(descriptor, "wb") as handle:
                descriptor = None
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            if os.path.lexists(destination):
                info_path.unlink()
                continue
            os.rename(target, destination)
            return destination
        except FileExistsError:
            if descriptor is not None:
                os.close(descriptor)
            continue
        except OSError as exc:
            if descriptor is not None:
                os.close(descriptor)
            try:
                info_path.unlink()
            except OSError:
                pass
            if exc.errno == errno.EXDEV:
                raise TrashUnavailableError(
                    "The target and FreeDesktop Trash are on different filesystems."
                ) from exc
            raise TrashOperationError(
                f"Could not move target into FreeDesktop Trash: {exc}"
            ) from exc
    raise TrashUnavailableError("Could not allocate a collision-free FreeDesktop Trash name.")


def _macos_move(target: Path, entries: list[tuple[Path, os.stat_result]]) -> Path:
    trash_root = Path.home() / ".Trash"
    _assert_existing_components_nonreparse(trash_root)
    _assert_safe_directory(trash_root)
    try:
        if os.stat(target).st_dev != os.stat(trash_root).st_dev:
            raise TrashUnavailableError(
                "macOS ~/.Trash is on another filesystem; cross-volume moves are not attempted."
            )
    except OSError as exc:
        raise TrashUnavailableError(f"Cannot verify macOS Trash filesystem: {exc}") from exc
    for suffix in range(10000):
        name = target.name if suffix == 0 else f"{target.name}.{suffix}"
        destination = trash_root / name
        if os.path.lexists(destination):
            continue
        try:
            os.rename(target, destination)
            return destination
        except OSError as exc:
            if exc.errno == errno.EXDEV:
                raise TrashUnavailableError(
                    "The target and macOS ~/.Trash are on different filesystems."
                ) from exc
            raise TrashOperationError(f"Could not move target into macOS Trash: {exc}") from exc
    raise TrashUnavailableError("Could not allocate a collision-free macOS Trash name.")


def move_to_trash(path: str | os.PathLike[str]) -> Path:
    """Move one existing file or directory to OS Trash, or fail closed."""
    target = Path(path).expanduser().absolute()
    _assert_existing_components_nonreparse(target)
    entries = _walk_verified(target)
    if os.name == "nt":
        return _windows_move(target, entries)
    if sys.platform.startswith("linux"):
        return _linux_move(target, entries)
    if sys.platform == "darwin":
        return _macos_move(target, entries)
    raise TrashUnavailableError(f"No safe Trash implementation exists on {sys.platform}.")
