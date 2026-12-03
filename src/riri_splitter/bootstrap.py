"""Minimal GUI bootstrap: paint the first window before importing the dashboard."""
from __future__ import annotations
from pathlib import Path
import sys
import time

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
    root.title("Riri Splitter")
    root.geometry("760x460")
    root.minsize(700, 430)
    splash = ttk.Frame(root, padding=24)
    splash.pack(fill="both", expand=True)
    ttk.Label(splash, text="Riri Splitter", font=("Segoe UI", 14, "bold")).pack(pady=(120, 8))
    ttk.Label(splash, text="Preparing project workspace…").pack()

    def mount_dashboard() -> None:
        try:
            from .gui import RiriDashboard
            root._riri_dashboard = RiriDashboard(root, startup_paths, startup_started=started)  # type: ignore[attr-defined]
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
