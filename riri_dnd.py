"""Native Windows Explorer file-drop support for Riri Splitter."""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path
from typing import Callable, Iterable


def resolve_single_drop(items: Iterable[str | Path]) -> Path:
    """Validate one Explorer drop or launcher argument and return an absolute path."""
    values = [str(item).strip().strip('"') for item in items if str(item).strip().strip('"')]
    if not values:
        raise ValueError("Drop one source file or one source folder.")
    if len(values) != 1:
        raise ValueError("Riri accepts one source at a time. Drop exactly one file or one folder.")
    source = Path(values[0]).expanduser()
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
    """Accept Explorer WM_DROPFILES messages on a Tk top-level window."""

    WM_DROPFILES = 0x0233
    GWLP_WNDPROC = -4
    DROP_ALL = 0xFFFFFFFF

    def __init__(self, root, callback: Callable[[list[str]], None]) -> None:
        self.root = root
        self.callback = callback
        self.enabled = False
        self.error = ""
        self._hwnd = None
        self._old_proc = None
        self._wndproc = None
        self._user32 = None
        self._shell32 = None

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

            self._hwnd = wintypes.HWND(root.winfo_id())
            callback_type = ctypes.WINFUNCTYPE(
                ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                wintypes.WPARAM, wintypes.LPARAM
            )
            self._wndproc = callback_type(self._window_proc)
            ctypes.set_last_error(0)
            old_proc = setter(
                self._hwnd,
                self.GWLP_WNDPROC,
                ctypes.cast(self._wndproc, ctypes.c_void_p),
            )
            if not old_proc and ctypes.get_last_error():
                raise ctypes.WinError(ctypes.get_last_error())
            self._old_proc = old_proc
            self._shell32.DragAcceptFiles(self._hwnd, True)
            self.enabled = True
        except Exception as exc:
            self.error = str(exc)
            self._restore_window_proc()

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

        return self._user32.CallWindowProcW(
            self._old_proc, hwnd, message, wparam, lparam
        )

    def _restore_window_proc(self) -> None:
        if self._user32 is None or self._hwnd is None or self._old_proc is None:
            return
        try:
            self._set_window_proc(
                self._hwnd, self.GWLP_WNDPROC, self._old_proc
            )
        except Exception:
            pass
        self._old_proc = None

    def close(self) -> None:
        if not self.enabled:
            self._restore_window_proc()
            return
        try:
            self._shell32.DragAcceptFiles(self._hwnd, False)
        finally:
            self._restore_window_proc()
            self.enabled = False
