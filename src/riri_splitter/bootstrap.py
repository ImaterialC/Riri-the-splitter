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


def choose_startup_message() -> str:
    """Choose one short, local startup line without performing any I/O."""
    return random.choice(STARTUP_MESSAGES)


def main() -> None:
    started = time.perf_counter()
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
    root.geometry("760x510")
    root.minsize(700, 480)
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
