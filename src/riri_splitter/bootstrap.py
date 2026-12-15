"""Minimal GUI bootstrap: paint the first window before importing the dashboard."""
from __future__ import annotations

import random
from pathlib import Path
import sys
import time


STARTUP_MESSAGE_FONT = ("Segoe UI", 12)


# Original, locally bundled flavour text inspired by Riri's polite, meticulous
# manner and interests. Keep this data-only: no assets, network access, or I/O.
STARTUP_MESSAGES = (
    "Riri is getting ready...",
    "Riri is brewing tea...",
    "Riri greets Quria...",
    "Riri is preparing the workspace with care...",
    "Riri is arranging the files as carefully as flowers...",
    "Riri is checking each document in order...",
    "Riri is making sure every file has its proper place...",
    "Riri is carefully sorting the source files...",
    "Riri is preparing the splitting tools...",
    "Riri is reviewing the output paths...",
    "Riri is arranging a little ikebana...",
    "Riri is consulting a classical volume...",
    "Riri is gathering her notes and tools...",
    "Riri is polishing the final details...",
    "Riri is keeping the workroom in good order...",
    "Riri is separating each fragment with care...",
    "Riri is making order out of a little chaos...",
    "Riri is checking the list once more, just in case...",
    "Riri is preparing a calm and orderly start...",
    "Riri is reviewing the task before beginning...",
    "Riri hopes the day treats you kindly, Nii-sama...",
    "Riri is ready to assist you, Nii-sama...",
    "Riri would be honoured to help, Nii-sama...",
    "Riri is placing everything where it belongs...",
    "Riri is preparing a neat little workspace...",
    "Riri is tending to the smallest details...",
    "Riri is making the files bloom into order...",
    "Riri is turning scattered pages into a tidy collection...",
    "Riri is almost ready... one final check, perhaps?",
    "Riri is straightening the files and her ribbons...",
    "Riri is consulting her notes... where did she put them?",
)


def _is_process_dpi_aware(user32: object) -> bool:
    """Return True when the current process is already DPI-aware on Windows."""
    try:
        import ctypes

        try:
            awareness = ctypes.c_int(0)
            if ctypes.windll.shcore.GetProcessDpiAwareness(0, ctypes.byref(awareness)) == 0:
                return awareness.value != 0
        except (AttributeError, OSError):
            pass
        try:
            return bool(user32.IsProcessDPIAware())
        except (AttributeError, OSError):
            pass
    except Exception:
        pass
    return False


def configure_windows_dpi_awareness() -> bool:
    """Enable Windows Per-Monitor v2 DPI awareness before Tk creates a root window."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        try:
            if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return True
            if _is_process_dpi_aware(user32):
                return True
        except (AttributeError, OSError):
            pass
        try:
            shcore = ctypes.windll.shcore
            if shcore.SetProcessDpiAwareness(2) == 0 or _is_process_dpi_aware(user32):
                return True
        except (AttributeError, OSError):
            pass
        try:
            user32.SetProcessDPIAware()
            return _is_process_dpi_aware(user32)
        except (AttributeError, OSError):
            pass
    except Exception:
        pass
    return False


def windows_dpi_and_work_area(root: object) -> tuple[int, tuple[int, int] | None]:
    """Return effective Windows DPI (96 if unaware/non-Windows) and optional work-area (w, h)."""
    if sys.platform != "win32":
        return 96, None
    dpi = 96
    work_area: tuple[int, int] | None = None
    try:
        import ctypes
        import ctypes.wintypes as wintypes

        user32 = ctypes.windll.user32
        if _is_process_dpi_aware(user32):
            try:
                hwnd = int(root.winfo_id()) if hasattr(root, "winfo_id") else 0
                if hwnd:
                    win_dpi = int(user32.GetDpiForWindow(hwnd))
                    if win_dpi >= 96:
                        dpi = win_dpi
            except Exception:
                pass
            if dpi == 96:
                try:
                    sys_dpi = int(user32.GetDpiForSystem())
                    if sys_dpi >= 96:
                        dpi = sys_dpi
                except Exception:
                    pass
        rect = wintypes.RECT()
        if user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):
            w = int(rect.right - rect.left)
            h = int(rect.bottom - rect.top)
            if w > 0 and h > 0:
                work_area = (w, h)
    except Exception:
        pass
    return dpi, work_area


def apply_windows_tk_scaling(root: object) -> float:
    """Ensure Tk scaling matches effective Windows DPI without double-scaling."""
    if sys.platform != "win32":
        return 1.0
    try:
        import ctypes

        if not _is_process_dpi_aware(ctypes.windll.user32):
            return 1.0
        dpi, _ = windows_dpi_and_work_area(root)
        if hasattr(root, "tk") and dpi >= 96:
            current = float(root.tk.call("tk", "scaling"))
            target = dpi / 72.0
            if abs(current - target) > 0.05:
                root.tk.call("tk", "scaling", target)
        return max(1.0, dpi / 96.0)
    except Exception:
        return 1.0


def choose_startup_message() -> str:
    """Choose one short, local startup line without performing any I/O."""
    return random.choice(STARTUP_MESSAGES)


def main() -> None:
    started = time.perf_counter()
    configure_windows_dpi_awareness()
    try:
        import tkinter as tk
        from tkinter import messagebox, ttk
        root = tk.Tk()
    except Exception as exc:
        try:
            messagebox.showerror("Riri Splitter", f"Could not initialize the desktop interface:\n{exc}")
        except Exception:
            pass
        return
    scale = apply_windows_tk_scaling(root)
    _, work_area = windows_dpi_and_work_area(root)
    # Use the repository's original 64x64 artwork for the first window too.
    # Retain the PhotoImage on the root; Tk otherwise may release its image data.
    try:
        icon_path = Path(__file__).resolve().parents[2] / "Riri.png"
        icon = tk.PhotoImage(file=str(icon_path))
        root.iconphoto(True, icon)
        root._riri_icon_photo = icon  # type: ignore[attr-defined]
    except (OSError, tk.TclError):
        pass

    startup_paths = sys.argv[1:]
    startup_message = choose_startup_message()
    root.title("Riri Splitter")
    init_w, init_h = int(round(880 * scale)), int(round(620 * scale))
    min_w, min_h = int(round(760 * scale)), int(round(520 * scale))
    if work_area is not None:
        max_w, max_h = max(320, work_area[0] - 40), max(280, work_area[1] - 40)
        init_w, init_h = min(init_w, max_w), min(init_h, max_h)
        min_w, min_h = min(min_w, max_w), min(min_h, max_h)
    root.geometry(f"{init_w}x{init_h}")
    root.minsize(min_w, min_h)
    splash = ttk.Frame(root, padding=24)
    splash.pack(fill="both", expand=True)
    ttk.Label(splash, text="Riri Splitter", font=("Segoe UI", 14, "bold")).pack(pady=(120, 8))
    ttk.Label(splash, text=startup_message, font=STARTUP_MESSAGE_FONT, justify="center").pack()

    def mount_dashboard() -> None:
        try:
            from .gui import RiriDashboard
            root._riri_dashboard = RiriDashboard(  # type: ignore[attr-defined]
                root,
                startup_paths,
                startup_started=started,
                startup_message=startup_message,
            )
        except Exception as exc:
            try:
                messagebox.showerror("Riri Splitter startup error", str(exc))
            finally:
                try:
                    root.destroy()
                except tk.TclError:
                    pass

    # Start the event loop before optional modules and workspace widgets load.
    root.after(80, mount_dashboard)
    root.mainloop()


if __name__ == "__main__":
    main()
