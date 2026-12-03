"""Native Windows Explorer file-drop support for Riri Splitter."""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path
from typing import Callable, Iterable


def single_drop_path(items: Iterable[str | Path]) -> Path:
    """Validate one dropped path syntactically without touching the filesystem."""
    values = [str(item).strip().strip('"') for item in items if str(item).strip().strip('"')]
    if not values:
        raise ValueError("Drop one source file or one source folder.")
    if len(values) != 1:
        raise ValueError("Riri accepts one source at a time. Drop exactly one file or one folder.")
    return Path(values[0]).expanduser().absolute()


def resolve_single_drop(items: Iterable[str | Path]) -> Path:
    """Validate one Explorer drop or launcher argument and return an existing absolute path."""
    source = single_drop_path(items)
    if not source.exists():
        raise FileNotFoundError(f"Dropped source does not exist: {source}")
    if not source.is_file() and not source.is_dir():
        raise ValueError("The dropped item must be a file or a folder.")
    return source.resolve()


def source_kind(path: str | Path) -> str:
    """Return 'file', 'folder', or 'missing' without guessing from the suffix."""
    source = Path(path).expanduser()
    if source.is_file():
        return "file"
    if source.is_dir():
        return "folder"
    return "missing"


class WindowsFileDropTarget:
    """Accept Explorer WM_DROPFILES messages on a Tk window and its child widgets."""

    WM_DROPFILES = 0x0233
    GWLP_WNDPROC = -4
    DROP_ALL = 0xFFFFFFFF

    def __init__(self, root, callback: Callable[[list[str]], None]) -> None:
        self.root = root
        self.callback = callback
        self.enabled = False
        self.error = ""
        self._windows: list[tuple[int, int | None]] = []
        self._wndproc = None
        self._user32 = None
        self._shell32 = None
        self._wintypes = None
        self._set_window_proc = None

        if sys.platform != "win32":
            return

        try:
            from ctypes import wintypes

            self._wintypes = wintypes
            self._user32 = ctypes.WinDLL("user32", use_last_error=True)
            self._shell32 = ctypes.WinDLL("shell32", use_last_error=True)

            self._shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
            self._shell32.DragAcceptFiles.restype = None
            self._shell32.DragQueryFileW.argtypes = [
                wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT
            ]
            self._shell32.DragQueryFileW.restype = wintypes.UINT
            self._shell32.DragFinish.argtypes = [wintypes.HANDLE]
            self._shell32.DragFinish.restype = None

            self._user32.CallWindowProcW.argtypes = [
                ctypes.c_void_p, wintypes.HWND, wintypes.UINT,
                wintypes.WPARAM, wintypes.LPARAM
            ]
            self._user32.CallWindowProcW.restype = ctypes.c_ssize_t

            if hasattr(self._user32, "SetWindowLongPtrW"):
                setter = self._user32.SetWindowLongPtrW
            else:
                setter = self._user32.SetWindowLongW
            setter.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
            setter.restype = ctypes.c_void_p
            self._set_window_proc = setter

            self._hwnd_callback_type = ctypes.WINFUNCTYPE(
                wintypes.BOOL, wintypes.HWND, wintypes.LPARAM
            )
            self._enum_child_windows = self._user32.EnumChildWindows
            self._enum_child_windows.argtypes = [
                wintypes.HWND, self._hwnd_callback_type, wintypes.LPARAM
            ]
            self._enum_child_windows.restype = wintypes.BOOL

            callback_type = ctypes.WINFUNCTYPE(
                ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                wintypes.WPARAM, wintypes.LPARAM
            )
            self._wndproc = callback_type(self._window_proc)

            root_hwnd = int(root.winfo_id())
            hwnds = [root_hwnd]
            enum_callback = self._hwnd_callback_type(
                lambda hwnd, _param: (hwnds.append(int(hwnd)) or True)
            )
            self._enum_child_windows(wintypes.HWND(root_hwnd), enum_callback, 0)

            for hwnd_value in hwnds:
                hwnd = wintypes.HWND(hwnd_value)
                ctypes.set_last_error(0)
                old_proc = setter(
                    hwnd,
                    self.GWLP_WNDPROC,
                    ctypes.cast(self._wndproc, ctypes.c_void_p),
                )
                if not old_proc:
                    error_code = ctypes.get_last_error()
                    if error_code:
                        raise ctypes.WinError(error_code)
                    raise RuntimeError("Could not retrieve the existing Windows window procedure.")
                self._windows.append((hwnd_value, old_proc))
                self._shell32.DragAcceptFiles(hwnd, True)

            self.enabled = True
        except Exception as exc:
            self.error = str(exc)
            self._restore_windows()

    def _window_proc(self, hwnd, message, wparam, lparam):
        if message == self.WM_DROPFILES and self._shell32 is not None:
            hdrop = self._wintypes.HANDLE(wparam)
            paths: list[str] = []
            try:
                count = self._shell32.DragQueryFileW(
                    hdrop, self.DROP_ALL, None, 0
                )
                for index in range(count):
                    length = self._shell32.DragQueryFileW(hdrop, index, None, 0)
                    buffer = ctypes.create_unicode_buffer(length + 1)
                    self._shell32.DragQueryFileW(
                        hdrop, index, buffer, length + 1
                    )
                    paths.append(buffer.value)
            finally:
                self._shell32.DragFinish(hdrop)
            try:
                self.root.after_idle(self.callback, paths)
            except Exception:
                pass
            return 0

        old_proc = dict(self._windows).get(int(hwnd))
        if old_proc:
            return self._user32.CallWindowProcW(
                old_proc, hwnd, message, wparam, lparam
            )
        return 0

    def _restore_windows(self) -> None:
        if self._user32 is None or self._set_window_proc is None:
            self._windows.clear()
            return
        for hwnd_value, old_proc in reversed(self._windows):
            hwnd = self._wintypes.HWND(hwnd_value)
            try:
                self._shell32.DragAcceptFiles(hwnd, False)
            except Exception:
                pass
            if old_proc:
                try:
                    self._set_window_proc(hwnd, self.GWLP_WNDPROC, old_proc)
                except Exception:
                    pass
        self._windows.clear()

    def close(self) -> None:
        self._restore_windows()
        self.enabled = False
