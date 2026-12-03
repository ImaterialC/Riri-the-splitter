#!/usr/bin/env python3
"""Riri Splitter GUI — one-screen workflow with five presets."""
from __future__ import annotations

import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

from riri_cli import PRESETS, build_engine_args, default_output, load_config, save_config

APP_DIR = Path(__file__).resolve().parent
CLI_FILE = APP_DIR / "riri_cli.py"


class RiriWindow:
    def __init__(self, root: tk.Tk, preselected: str = "") -> None:
        self.root = root
        self.root.title("Riri Splitter 4.0")
        self.root.geometry("820x650")
        self.root.minsize(720, 570)
        self.config = load_config()
        saved_source = str(self.config.get("source", ""))
        different_drop_target = False
        if preselected and saved_source:
            try:
                different_drop_target = Path(preselected).expanduser().resolve() != Path(saved_source).expanduser().resolve()
            except OSError:
                different_drop_target = preselected != saved_source
        self.output_is_auto = not bool(self.config.get("output")) or different_drop_target
        self.messages: queue.Queue[tuple[str, object]] = queue.Queue()
        self.process: subprocess.Popen[str] | None = None

        self.source_var = tk.StringVar(value=preselected or saved_source)
        self.initial_source = self.source_var.get()
        self.output_var = tk.StringVar(value="" if self.output_is_auto else self.config.get("output", ""))
        self.preset_var = tk.StringVar(value=self.config.get("preset", "2"))
        self.status_var = tk.StringVar(value="Pilih satu file atau folder proyek untuk memulai.")

        self._build()
        if self.source_var.get() and not self.output_var.get():
            self._update_auto_output()
        self.root.after(120, self._drain_messages)

    def _build(self) -> None:
        outer = ttk.Frame(self.root, padding=22)
        outer.pack(fill="both", expand=True)

        header = ttk.Frame(outer)
        header.pack(fill="x", pady=(0, 18))
        ttk.Label(header, text="Riri Splitter", font=("Segoe UI", 22, "bold")).pack(anchor="w")
        ttk.Label(
            header,
            text="Ubah monolith menjadi bagian yang lebih mudah dipahami AI. Source asli tetap aman.",
            font=("Segoe UI", 10),
        ).pack(anchor="w", pady=(4, 0))

        source_box = ttk.LabelFrame(outer, text="Sumber", padding=12)
        source_box.pack(fill="x", pady=(0, 10))
        source_row = ttk.Frame(source_box)
        source_row.pack(fill="x")
        self.source_entry = ttk.Entry(source_row, textvariable=self.source_var)
        self.source_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(source_row, text="Pilih file", command=self._browse_file).pack(side="left", padx=(0, 6))
        ttk.Button(source_row, text="Pilih folder", command=self._browse_folder).pack(side="left")
        self.source_var.trace_add("write", lambda *_: self._on_source_change())

        output_box = ttk.LabelFrame(outer, text="Simpan hasil ke", padding=12)
        output_box.pack(fill="x", pady=(0, 10))
        output_row = ttk.Frame(output_box)
        output_row.pack(fill="x")
        self.output_entry = ttk.Entry(output_row, textvariable=self.output_var)
        self.output_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(output_row, text="Pilih output", command=self._browse_output).pack(side="left")

        preset_box = ttk.LabelFrame(outer, text="Preset pembagian", padding=12)
        preset_box.pack(fill="x", pady=(0, 10))
        preset_row = ttk.Frame(preset_box)
        preset_row.pack(fill="x")
        for key, item in PRESETS.items():
            title = f"{key}. {item['name']}\n{item['max_lines']} baris · {item['max_bytes'] // 1024} KB"
            ttk.Radiobutton(
                preset_row, text=title, value=key, variable=self.preset_var,
                style="Tool.TRadiobutton",
            ).pack(side="left", fill="both", expand=True, padx=3, pady=4)

        self.actions = ttk.Frame(outer)
        self.actions.pack(fill="x", pady=(4, 10))
        self.save_button = ttk.Button(self.actions, text="Simpan pengaturan", command=self._save)
        self.save_button.pack(side="left")
        self.clean_button = ttk.Button(self.actions, text="Bersihkan hasil", command=self._clean)
        self.clean_button.pack(side="right", padx=(8, 0))
        self.preview_button = ttk.Button(self.actions, text="Preview", command=lambda: self._start("preview"))
        self.preview_button.pack(side="right", padx=(8, 0))
        self.split_button = ttk.Button(self.actions, text="Split sekarang", command=lambda: self._start("split"))
        self.split_button.pack(side="right")

        log_box = ttk.LabelFrame(outer, text="Hasil", padding=8)
        log_box.pack(fill="both", expand=True)
        self.log = scrolledtext.ScrolledText(log_box, wrap="word", height=12, font=("Consolas", 9))
        self.log.pack(fill="both", expand=True)
        self.log.insert("end", "Belum ada proses. Pilih sumber, gunakan preset, lalu tekan Split sekarang.\n")
        self.log.configure(state="disabled")

        footer = ttk.Frame(outer)
        footer.pack(fill="x", pady=(8, 0))
        ttk.Label(footer, textvariable=self.status_var).pack(side="left", fill="x", expand=True)
        ttk.Label(footer, text="Python 3.10+ · tanpa package tambahan").pack(side="right")

    def _append_log(self, message: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", message + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _on_source_change(self) -> None:
        current = self.source_var.get().strip()
        if current != self.initial_source:
            self.output_is_auto = True
        if self.output_is_auto:
            self._update_auto_output()

    def _update_auto_output(self) -> None:
        raw = self.source_var.get().strip().strip('"')
        if not raw:
            return
        source = Path(raw).expanduser()
        self.output_var.set(str(default_output(source)))

    def _browse_file(self) -> None:
        chosen = filedialog.askopenfilename(title="Pilih file source")
        if chosen:
            self.source_var.set(chosen)
            self.output_is_auto = True
            self._update_auto_output()

    def _browse_folder(self) -> None:
        chosen = filedialog.askdirectory(title="Pilih folder proyek", mustexist=True)
        if chosen:
            self.source_var.set(chosen)
            self.output_is_auto = True
            self._update_auto_output()

    def _browse_output(self) -> None:
        chosen = filedialog.askdirectory(title="Pilih folder output", mustexist=False)
        if chosen:
            self.output_var.set(chosen)
            self.output_is_auto = False

    def _selected_paths(self) -> tuple[Path, Path] | None:
        raw_source = self.source_var.get().strip().strip('"')
        raw_output = self.output_var.get().strip().strip('"')
        if not raw_source:
            messagebox.showwarning("Sumber belum dipilih", "Pilih satu file atau folder terlebih dahulu.")
            return None
        source = Path(raw_source).expanduser()
        if not source.is_file() and not source.is_dir():
            messagebox.showerror("Sumber tidak ditemukan", f"Path ini tidak ditemukan:\n{source}")
            return None
        output = Path(raw_output).expanduser() if raw_output else default_output(source)
        try:
            output = output.resolve()
            source = source.resolve()
        except OSError:
            pass
        if source.is_dir() and (output == source or output in source.parents):
            messagebox.showerror("Folder output tidak aman", "Pilih output di luar folder sumber.")
            return None
        return source, output

    def _set_busy(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        for button in (self.save_button, self.clean_button, self.preview_button, self.split_button):
            button.configure(state=state)

    def _save(self) -> None:
        paths = self._selected_paths()
        if paths is None:
            return
        source, output = paths
        try:
            path = save_config({"source": source, "output": output, "preset": self.preset_var.get()})
            self.status_var.set(f"Pengaturan tersimpan di {path}")
            self._append_log(f"[SETUP] Pengaturan tersimpan: {path}")
        except OSError as exc:
            messagebox.showerror("Gagal menyimpan", str(exc))

    def _start(self, action: str) -> None:
        if self.process is not None:
            return
        paths = self._selected_paths()
        if paths is None:
            return
        source, output = paths
        args = build_engine_args(source, output, self.preset_var.get(), dry_run=(action == "preview"))
        self._append_log(f"\n[{action.upper()}] {source}")
        self.status_var.set("Sedang memproses…")
        self._set_busy(True)
        self._launch(args)

    def _clean(self) -> None:
        if self.process is not None:
            return
        paths = self._selected_paths()
        if paths is None:
            return
        _, output = paths
        if not messagebox.askyesno("Bersihkan hasil", f"Hapus hasil split milik Riri di folder ini?\n\n{output}\n\nFile yang diedit manual akan dipertahankan."):
            return
        self._append_log(f"\n[CLEAN] {output}")
        self.status_var.set("Membersihkan hasil…")
        self._set_busy(True)
        self._launch(["clean", str(output), "--yes"])

    def _launch(self, args: list[str]) -> None:
        command = [sys.executable, str(CLI_FILE), *args]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

        def worker() -> None:
            try:
                self.process = subprocess.Popen(
                    command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace", bufsize=1,
                    creationflags=flags,
                )
                assert self.process.stdout is not None
                for line in self.process.stdout:
                    self.messages.put(("log", line.rstrip("\r\n")))
                code = self.process.wait()
                self.messages.put(("done", code))
            except Exception as exc:
                self.messages.put(("error", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _drain_messages(self) -> None:
        try:
            while True:
                kind, payload = self.messages.get_nowait()
                if kind == "log":
                    if payload:
                        self._append_log(str(payload))
                elif kind == "done":
                    code = int(payload)
                    self.process = None
                    self._set_busy(False)
                    self.status_var.set("Selesai." if code == 0 else f"Proses selesai dengan kode {code}.")
                elif kind == "error":
                    self.process = None
                    self._set_busy(False)
                    self.status_var.set("Tidak dapat menjalankan proses.")
                    messagebox.showerror("Riri Splitter", str(payload))
        except queue.Empty:
            pass
        self.root.after(120, self._drain_messages)


def main() -> None:
    preselected = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] not in {"-h", "--help"} else ""
    root = tk.Tk()
    RiriWindow(root, preselected)
    root.mainloop()


if __name__ == "__main__":
    main()
