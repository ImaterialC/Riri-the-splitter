#!/usr/bin/env python3
"""Riri Splitter v4 dashboard with five complete project profiles."""
from __future__ import annotations

import queue
import subprocess
import sys
import threading
import math
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Any

from riri_estimator import estimate_source
from riri_dnd import WindowsFileDropTarget, resolve_single_drop, source_kind
from riri_profiles import PROFILE_COUNT, load_store, save_store
from riri_paths import normalize_path_text, resolve_output_path
from riri_version import VERSION

APP_DIR = Path(__file__).resolve().parent
ENGINE_FILE = APP_DIR / "riri_engine.py"
MAX_LOG_LINES = 3000


class RiriDashboard:
    def __init__(self, root: tk.Tk, startup_paths: list[str] | None = None) -> None:
        self.root = root
        self.root.title(f"Riri Splitter {VERSION}")
        self.root.geometry("1240x900")
        self.root.minsize(1080, 760)
        try:
            self.root.state("zoomed")
        except tk.TclError:
            pass

        self.store = load_store()
        self.profiles = self.store["profiles"]
        self.active_profile = self.store["active_profile"]
        self.messages: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.busy = False
        self.output_is_auto = True
        self.loading_profile = False
        self.updating_output = False

        self.status = tk.StringVar(value="Ready. Choose a project profile and review its settings.")
        self.profile_name = tk.StringVar()
        self.source = tk.StringVar()
        self.output = tk.StringVar()
        self.output_subfolder = tk.StringVar(value=".riri_output")
        self.output_subfolder_enabled = tk.BooleanVar(value=True)
        self.include_subfolders = tk.BooleanVar(value=True)
        self.filter_extensions = tk.BooleanVar(value=True)
        self.strategy = tk.StringVar()
        self.target_parts = tk.StringVar()
        self.max_lines = tk.StringVar()
        self.max_bytes_kb = tk.StringVar()
        self.max_tokens = tk.StringVar()
        self.threshold_lines = tk.StringVar()
        self.threshold_bytes_kb = tk.StringVar()
        self.context_lines = tk.StringVar()
        self.max_file_mb = tk.StringVar()
        self.encoding = tk.StringVar()
        self.extensions = tk.StringVar()
        self.ignore_patterns = tk.StringVar()
        self.include_sensitive = tk.BooleanVar()
        self.force = tk.BooleanVar()
        self.metrics = {
            "files": tk.StringVar(value="—"),
            "split": tk.StringVar(value="—"),
            "parts": tk.StringVar(value="—"),
            "tokens": tk.StringVar(value="—"),
            "output": tk.StringVar(value="—"),
            "time": tk.StringVar(value="—"),
        }
        self.profile_buttons: list[ttk.Button] = []
        self.action_buttons: list[ttk.Button] = []

        self._build()
        self.source.trace_add("write", self._source_changed)
        self.output.trace_add("write", self._output_changed)
        self._load_profile(self.active_profile)
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.update_idletasks()
        self.drop_target = WindowsFileDropTarget(self.root, self._handle_drop)
        if sys.platform == "win32" and self.drop_target.enabled:
            self._log("[DRAG & DROP] Explorer drop target is active. Drop one file or one folder anywhere in this window.")
        elif sys.platform == "win32":
            self._log(f"[WARN] Native Explorer drop target could not be enabled: {self.drop_target.error}")
        else:
            self._log("[INFO] Native Explorer drag-and-drop is available on Windows.")
        if startup_paths:
            self.root.after_idle(self._handle_drop, startup_paths)
        self.root.after(100, self._drain_messages)

    def _build(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Header.TLabel", font=("Segoe UI", 21, "bold"))
        style.configure("Metric.TLabel", font=("Segoe UI", 14, "bold"))
        style.configure("Primary.TButton", font=("Segoe UI", 10, "bold"), padding=(14, 8))

        outer = ttk.Frame(self.root, padding=14)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(6, weight=1)

        header = ttk.Frame(outer)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(header, text="Riri Splitter", style="Header.TLabel").pack(side="left")
        ttk.Label(
            header,
            text="Project-focused source splitting for AI-assisted development.",
        ).pack(side="left", padx=16, pady=(7, 0))
        ttk.Label(header, text=f"v{VERSION}").pack(side="right", pady=(7, 0))

        self._build_profiles(outer)
        self._build_paths(outer)
        self._build_settings(outer)
        self._build_estimate(outer)
        self._build_actions(outer)
        self._build_log(outer)

        footer = ttk.Frame(outer)
        footer.grid(row=7, column=0, sticky="ew", pady=(6, 0))
        ttk.Label(footer, textvariable=self.status).pack(side="left", fill="x", expand=True)
        ttk.Label(footer, text="Python 3.10+ | Standard library only").pack(side="right")

    def _build_profiles(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="Project Profiles", padding=8)
        box.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        for index in range(PROFILE_COUNT):
            button = ttk.Button(
                box, text=f"{index + 1}\nProject {index + 1}",
                command=lambda slot=index: self._switch_profile(slot),
            )
            button.pack(side="left", padx=(0, 6), ipadx=5)
            self.profile_buttons.append(button)
        ttk.Separator(box, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Label(box, text="Profile name").pack(side="left", padx=(2, 6))
        ttk.Entry(box, textvariable=self.profile_name, width=22).pack(side="left")
        ttk.Button(box, text="Save Profile", command=self._save_profile).pack(side="right", padx=(6, 0))
        ttk.Label(box, text="Each slot saves its own paths and complete configuration.").pack(side="right", padx=12)

    def _build_paths(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="Project Paths", padding=10)
        box.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        box.columnconfigure(1, weight=3)
        box.columnconfigure(6, weight=1)

        ttk.Label(box, text="Source").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=5)
        self.source_entry = ttk.Entry(box, textvariable=self.source, width=38)
        self.source_entry.grid(row=0, column=1, sticky="ew", pady=5)
        self.source_entry.bind("<FocusOut>", lambda _event: self._normalize_path_field(self.source))
        ttk.Button(box, text="Browse File", command=self._browse_file).grid(
            row=0, column=2, padx=(6, 0), pady=5
        )
        ttk.Button(box, text="Browse Folder", command=self._browse_folder).grid(
            row=0, column=3, padx=(6, 0), pady=5
        )
        self.include_subfolders_check = ttk.Checkbutton(
            box, text="Include subfolders", variable=self.include_subfolders,
            command=self._source_options_changed,
        )
        self.include_subfolders_check.grid(row=0, column=4, sticky="w", padx=(12, 4), pady=5)
        self.filter_extensions_check = ttk.Checkbutton(
            box, text="Target extensions", variable=self.filter_extensions,
            command=self._source_options_changed,
        )
        self.filter_extensions_check.grid(row=0, column=5, sticky="w", padx=(6, 4), pady=5)
        self.extensions_entry = ttk.Entry(box, textvariable=self.extensions, width=24)
        self.extensions_entry.grid(row=0, column=6, sticky="ew", padx=(4, 0), pady=5)

        ttk.Label(box, text="Output folder").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=5)
        self.output_entry = ttk.Entry(box, textvariable=self.output, width=38)
        self.output_entry.grid(row=1, column=1, sticky="ew", pady=5)
        self.output_entry.bind("<FocusOut>", lambda _event: self._normalize_path_field(self.output))
        ttk.Button(box, text="Browse Output", command=self._browse_output).grid(
            row=1, column=2, padx=(6, 0), pady=5
        )
        self.output_subfolder_check = ttk.Checkbutton(
            box, text="Use subfolder", variable=self.output_subfolder_enabled,
            command=self._update_output_subfolder_state,
        )
        self.output_subfolder_check.grid(row=1, column=3, columnspan=2, sticky="w", padx=(10, 4), pady=5)
        self.output_subfolder_entry = ttk.Entry(
            box, textvariable=self.output_subfolder, width=24
        )
        self.output_subfolder_entry.grid(
            row=1, column=5, columnspan=2, sticky="ew", padx=(4, 0), pady=5
        )

        indicator = ttk.Frame(box)
        indicator.grid(row=2, column=0, columnspan=7, sticky="ew", pady=(7, 0))
        self.source_lamp = tk.Canvas(
            indicator, width=18, height=18, highlightthickness=0, bd=0
        )
        self.source_lamp.pack(side="left", padx=(0, 6))
        self.source_lamp_dot = self.source_lamp.create_oval(
            3, 3, 15, 15, fill="#8A8F98", outline=""
        )
        self.source_mode = tk.StringVar(value="NO SOURCE SELECTED")
        ttk.Label(
            indicator, textvariable=self.source_mode, font=("Segoe UI", 9, "bold")
        ).pack(side="left")
        ttk.Label(
            indicator,
            text="Blank extensions = supported defaults · Drop one file or folder anywhere.",
            foreground="#666666",
        ).pack(side="right")
        self._update_output_subfolder_state()

    def _build_settings(self, parent: ttk.Frame) -> None:
        columns = ttk.Frame(parent)
        columns.grid(row=3, column=0, sticky="ew", pady=(0, 8))
        columns.columnconfigure(0, weight=3)
        columns.columnconfigure(1, weight=2)

        split = ttk.LabelFrame(columns, text="Split Settings", padding=10)
        split.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        split.columnconfigure(1, weight=1)
        split.columnconfigure(3, weight=1)

        ttk.Label(split, text="Strategy").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=4)
        strategy_row = ttk.Frame(split)
        strategy_row.grid(row=0, column=1, columnspan=3, sticky="w")
        ttk.Radiobutton(
            strategy_row, text="Maximum budgets", variable=self.strategy,
            value="max_budget", command=self._update_strategy,
        ).pack(side="left", padx=(0, 14))
        ttk.Radiobutton(
            strategy_row, text="Exact parts per file", variable=self.strategy,
            value="exact_parts", command=self._update_strategy,
        ).pack(side="left")
        ttk.Label(split, text="Exact part count").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=4)
        self.parts_entry = ttk.Entry(split, textvariable=self.target_parts, width=10)
        self.parts_entry.grid(row=1, column=1, sticky="w", pady=4)
        ttk.Label(split, text="Used only with Exact parts").grid(row=1, column=2, columnspan=2, sticky="w", padx=8)

        split_fields = [
            ("Maximum lines / part", self.max_lines, 2, 0),
            ("Maximum size / part (KB)", self.max_bytes_kb, 2, 2),
            ("Maximum estimated tokens", self.max_tokens, 3, 0),
            ("Split threshold (lines)", self.threshold_lines, 3, 2),
            ("Split threshold (KB)", self.threshold_bytes_kb, 4, 0),
            ("Context lines", self.context_lines, 4, 2),
            ("Maximum file size (MB; 0 = off)", self.max_file_mb, 5, 0),
        ]
        for label, variable, row, col in split_fields:
            ttk.Label(split, text=label).grid(row=row, column=col, sticky="w", padx=(0, 8), pady=4)
            ttk.Entry(split, textvariable=variable, width=12).grid(
                row=row, column=col + 1, sticky="ew", padx=(0, 12), pady=4
            )

        scan = ttk.LabelFrame(columns, text="Scan & Safety", padding=10)
        scan.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        scan.columnconfigure(1, weight=1)
        ttk.Label(scan, text="Encoding").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Entry(scan, textvariable=self.encoding).grid(row=0, column=1, columnspan=2, sticky="ew", pady=4)
        ttk.Label(scan, text="auto, utf-8, cp932, etc.").grid(row=1, column=1, columnspan=2, sticky="w")
        ttk.Label(scan, text="Ignore patterns").grid(row=4, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Entry(scan, textvariable=self.ignore_patterns).grid(row=4, column=1, columnspan=2, sticky="ew", pady=4)
        ttk.Label(scan, text="Comma-separated file or folder patterns.").grid(row=5, column=1, columnspan=2, sticky="w")
        ttk.Checkbutton(
            scan, text="Include sensitive filenames (may copy secrets)",
            variable=self.include_sensitive,
        ).grid(row=6, column=0, columnspan=3, sticky="w", pady=(8, 3))
        ttk.Checkbutton(
            scan, text="Force refresh existing Riri output",
            variable=self.force,
        ).grid(row=7, column=0, columnspan=3, sticky="w", pady=3)

    def _build_estimate(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="Quick Estimate", padding=10)
        box.grid(row=4, column=0, sticky="ew", pady=(0, 8))
        items = [
            ("files", "Supported files"),
            ("split", "Files to split"),
            ("parts", "Estimated parts"),
            ("tokens", "Estimated tokens"),
            ("output", "Approx. output size"),
            ("time", "Approx. run time"),
        ]
        for col, (key, label) in enumerate(items):
            box.columnconfigure(col, weight=1)
            cell = ttk.Frame(box)
            cell.grid(row=0, column=col, sticky="ew", padx=5)
            ttk.Label(cell, text=label).pack(anchor="w")
            ttk.Label(cell, textvariable=self.metrics[key], style="Metric.TLabel").pack(anchor="w", pady=(3, 0))
        ttk.Label(
            box,
            text="Estimate reads file metadata and small samples in the background. Actual results vary with source structure, storage speed, and parser workload.",
            foreground="#666666",
        ).grid(row=1, column=0, columnspan=6, sticky="w", padx=5, pady=(8, 0))

    def _build_actions(self, parent: ttk.Frame) -> None:
        bar = ttk.Frame(parent)
        bar.grid(row=5, column=0, sticky="ew", pady=(0, 8))
        actions = [
            ("Estimate", self._estimate),
            ("Dry Run", self._dry_run),
            ("Split Now", self._split),
            ("Verify Parts", self._verify),
            ("Join Parts", self._join),
            ("Clean Output", self._clean),
        ]
        for label, callback in actions:
            button = ttk.Button(
                bar, text=label, command=callback,
                style="Primary.TButton" if label == "Split Now" else "TButton",
            )
            button.pack(side="left", padx=(0, 8))
            self.action_buttons.append(button)

    def _build_log(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="Activity", padding=6)
        box.grid(row=6, column=0, sticky="nsew")
        self.log = scrolledtext.ScrolledText(box, wrap="word", height=6, font=("Consolas", 9), state="disabled")
        self.log.pack(fill="both", expand=True)
        self._log("Ready. Choose a project, review its settings, then select Estimate, Dry Run, or Split Now.")

    def _log(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text.rstrip("\n") + "\n")
        line_count = int(self.log.index("end-1c").split(".")[0])
        if line_count > MAX_LOG_LINES:
            self.log.delete("1.0", f"{line_count - MAX_LOG_LINES}.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _load_profile(self, index: int) -> None:
        self.loading_profile = True
        profile = self.profiles[index]
        self.active_profile = index
        self.profile_name.set(profile["name"])
        self.source.set(profile["source"])
        self.output.set(profile["output"])
        self.output_is_auto = bool(profile["output_is_auto"])
        self.output_subfolder.set(profile["output_subfolder"])
        self.output_subfolder_enabled.set(profile["output_subfolder_enabled"])
        self.include_subfolders.set(profile["include_subfolders"])
        self.filter_extensions.set(profile["filter_extensions"])
        self.strategy.set(profile["strategy"])
        self.target_parts.set(str(profile["target_parts"]))
        self.max_lines.set(str(profile["max_lines"]))
        self.max_bytes_kb.set(str(profile["max_bytes_kb"]))
        self.max_tokens.set(str(profile["max_tokens"]))
        self.threshold_lines.set(str(profile["threshold_lines"]))
        self.threshold_bytes_kb.set(str(profile["threshold_bytes_kb"]))
        self.context_lines.set(str(profile["context_lines"]))
        self.max_file_mb.set(str(profile["max_file_mb"]))
        self.encoding.set(profile["encoding"])
        self.extensions.set(profile["extensions"])
        self.ignore_patterns.set(profile["ignore_patterns"])
        self.include_sensitive.set(profile["include_sensitive"])
        self.force.set(profile["force"])
        if self.source.get() and not self.output.get():
            self._update_default_output()
        self.loading_profile = False
        if self.output_is_auto and self.source.get():
            self._update_default_output()
        self._update_strategy()
        self._update_profile_buttons()
        self._clear_metrics()
        self._update_source_indicator()
        self._update_source_controls()
        self._update_output_subfolder_state()

    def _capture_profile(self) -> dict[str, Any]:
        return {
            "name": self.profile_name.get().strip() or f"Project {self.active_profile + 1}",
            "source": normalize_path_text(self.source.get()),
            "output": normalize_path_text(self.output.get()),
            "output_is_auto": bool(self.output_is_auto),
            "output_subfolder": self.output_subfolder.get().strip(),
            "output_subfolder_enabled": bool(self.output_subfolder_enabled.get()),
            "include_subfolders": bool(self.include_subfolders.get()),
            "filter_extensions": bool(self.filter_extensions.get()),
            "strategy": self.strategy.get() or "max_budget",
            "target_parts": self.target_parts.get(),
            "max_lines": self.max_lines.get(),
            "max_bytes_kb": self.max_bytes_kb.get(),
            "max_tokens": self.max_tokens.get(),
            "threshold_lines": self.threshold_lines.get(),
            "threshold_bytes_kb": self.threshold_bytes_kb.get(),
            "context_lines": self.context_lines.get(),
            "max_file_mb": self.max_file_mb.get(),
            "encoding": self.encoding.get().strip() or "auto",
            "extensions": self.extensions.get().strip(),
            "ignore_patterns": self.ignore_patterns.get().strip(),
            "include_sensitive": bool(self.include_sensitive.get()),
            "force": bool(self.force.get()),
        }

    def _update_profile_buttons(self) -> None:
        for index, button in enumerate(self.profile_buttons):
            name = str(self.profiles[index].get("name", f"Project {index + 1}"))
            active = "  *" if index == self.active_profile else ""
            button.configure(text=f"{index + 1}\n{name}{active}")

    def _save_profile(self) -> None:
        self.profiles[self.active_profile] = self._capture_profile()
        self.store = {"active_profile": self.active_profile, "profiles": self.profiles}
        try:
            path = save_store(self.store)
        except OSError as exc:
            messagebox.showerror("Profile Save Error", str(exc))
            return
        self._update_profile_buttons()
        self.status.set(f"Saved {self.profiles[self.active_profile]['name']} to {path}.")
        self._log(f"[PROFILE] Saved slot {self.active_profile + 1}: {path}")

    def _switch_profile(self, index: int) -> None:
        if index == self.active_profile:
            return
        self.profiles[self.active_profile] = self._capture_profile()
        try:
            save_store({"active_profile": self.active_profile, "profiles": self.profiles})
        except OSError as exc:
            messagebox.showerror("Profile Save Error", str(exc))
            return
        self._load_profile(index)
        self.store = {"active_profile": index, "profiles": self.profiles}
        try:
            save_store(self.store)
        except OSError as exc:
            self._log(f"[WARN] Could not persist active profile selection: {exc}")
        self.status.set(f"Loaded {self.profiles[index]['name']}.")

    def _source_changed(self, *_args: Any) -> None:
        self._update_source_indicator()
        self._update_source_controls()
        if not self.loading_profile and self.output_is_auto:
            self._update_default_output()

    def _normalize_path_field(self, variable: tk.StringVar) -> None:
        raw = variable.get()
        normalized = normalize_path_text(raw)
        if raw != normalized:
            variable.set(normalized)

    def _update_source_controls(self) -> None:
        kind = source_kind(self.source.get().strip())
        enabled = kind == "folder"
        state = "normal" if enabled else "disabled"
        self.include_subfolders_check.configure(state=state)
        self.filter_extensions_check.configure(state=state)
        self.extensions_entry.configure(
            state="normal" if enabled and self.filter_extensions.get() else "disabled"
        )

    def _source_options_changed(self) -> None:
        self._update_source_controls()
        self._update_source_indicator()
        self._clear_metrics()

    def _update_output_subfolder_state(self) -> None:
        self.output_subfolder_entry.configure(
            state="normal" if self.output_subfolder_enabled.get() else "disabled"
        )

    def _update_source_indicator(self) -> None:
        raw = self.source.get().strip().strip('"')
        if not raw:
            color, label = "#8A8F98", "NO SOURCE SELECTED"
        else:
            kind = source_kind(raw)
            if kind == "file":
                color, label = "#28A45B", "FILE MODE  ·  1 FILE"
            elif kind == "folder":
                scan_mode = "RECURSIVE SCAN" if self.include_subfolders.get() else "TOP LEVEL ONLY"
                extension_mode = "FILTERED" if self.filter_extensions.get() else "ALL EXTENSIONS"
                color, label = "#2788D8", f"FOLDER MODE  ·  1 FOLDER  ·  {scan_mode}  ·  {extension_mode}"
            else:
                color, label = "#D9534F", "SOURCE NOT FOUND"
        self.source_lamp.itemconfigure(self.source_lamp_dot, fill=color)
        self.source_mode.set(label)

    def _handle_drop(self, items: list[str]) -> None:
        try:
            source = resolve_single_drop(items)
        except (ValueError, OSError) as exc:
            self.status.set("Drag-and-drop was not accepted.")
            messagebox.showwarning("Drag-and-Drop", str(exc))
            return

        self.output_is_auto = True
        self.source.set(normalize_path_text(source))
        self._update_default_output()
        self._update_source_indicator()
        self._clear_metrics()
        kind = source_kind(source)
        if kind == "file":
            self.status.set(f"Loaded one source file: {source.name}")
            self._log(f"[DROP] FILE MODE — 1 file: {source}")
        else:
            scan_note = "recursive scan" if self.include_subfolders.get() else "top-level scan"
            extension_note = "filtered extensions" if self.filter_extensions.get() else "all extensions"
            self.status.set(f"Loaded one source folder: {source.name} ({scan_note})")
            self._log(f"[DROP] FOLDER MODE — 1 folder, {scan_note}, {extension_note}: {source}")
        self._update_profile_buttons()

    def _output_changed(self, *_args: Any) -> None:
        if not self.loading_profile and not self.updating_output:
            self.output_is_auto = False

    def _browse_file(self) -> None:
        chosen = filedialog.askopenfilename(title="Choose a source file")
        if chosen:
            self.source.set(normalize_path_text(chosen))
            self.output_is_auto = True
            self._update_default_output()

    def _browse_folder(self) -> None:
        chosen = filedialog.askdirectory(title="Choose a source folder", mustexist=True)
        if chosen:
            self.source.set(normalize_path_text(chosen))
            self.output_is_auto = True
            self._update_default_output()

    def _browse_output(self) -> None:
        chosen = filedialog.askdirectory(title="Choose an output folder", mustexist=False)
        if chosen:
            self.output.set(normalize_path_text(chosen))
            self.output_is_auto = False

    def _update_default_output(self) -> None:
        raw = self.source.get().strip().strip('"')
        if not raw:
            return
        path = Path(normalize_path_text(raw)).expanduser()
        base = path.parent if path.is_file() else path
        self.updating_output = True
        self.output.set(normalize_path_text(base))
        self.updating_output = False

    def _update_strategy(self) -> None:
        self.parts_entry.configure(state="normal" if self.strategy.get() == "exact_parts" else "disabled")

    def _clear_metrics(self) -> None:
        for value in self.metrics.values():
            value.set("—")

    def _read_settings(self) -> dict[str, Any]:
        source_text = normalize_path_text(self.source.get())
        output_text = normalize_path_text(self.output.get())
        if not source_text:
            raise ValueError("Choose a source file or folder.")
        source = Path(source_text).expanduser()
        if not source.is_file() and not source.is_dir():
            raise ValueError(f"Source path does not exist: {source}")
        if not output_text:
            raise ValueError("Choose an output folder.")
        output_base = Path(output_text).expanduser()
        if output_base.exists() and not output_base.is_dir():
            raise ValueError("The output path exists but is not a folder.")
        source = source.resolve()
        output_base = output_base.resolve()
        output = resolve_output_path(
            output_base,
            bool(self.output_subfolder_enabled.get()),
            self.output_subfolder.get(),
        ).resolve()
        if output.exists() and not output.is_dir():
            raise ValueError("The effective output path exists but is not a folder.")
        if source.is_dir() and (output == source or output in source.parents):
            raise ValueError("The output folder cannot be the source folder or one of its parents.")
        if source.is_file() and output == source.parent:
            raise ValueError(
                "For a single file, choose a separate output folder or enable the output subfolder."
            )

        def integer(label: str, raw: str, minimum: int) -> int:
            try:
                value = int(raw)
            except (TypeError, ValueError):
                raise ValueError(f"{label} must be a whole number.") from None
            if value < minimum:
                raise ValueError(f"{label} must be at least {minimum}.")
            return value

        try:
            max_mb = float(self.max_file_mb.get())
        except (TypeError, ValueError):
            raise ValueError("Maximum source file size must be a number.") from None
        if not math.isfinite(max_mb) or max_mb < 0:
            raise ValueError("Maximum source file size must be a finite, non-negative number.")
        if 0 < max_mb < 0.01:
            raise ValueError("Maximum source file size must be 0 or at least 0.01 MB.")

        strategy = self.strategy.get()
        if strategy not in {"max_budget", "exact_parts"}:
            raise ValueError("Choose a valid split strategy.")
        return {
            "source": source,
            "output": output,
            "output_base": output_base,
            "strategy": strategy,
            "target_parts": integer("Exact part count", self.target_parts.get(), 2),
            "max_lines": integer("Maximum lines per part", self.max_lines.get(), 1),
            "max_bytes": integer("Maximum part size (KB)", self.max_bytes_kb.get(), 1) * 1024,
            "max_tokens": integer("Maximum estimated tokens", self.max_tokens.get(), 1),
            "threshold_lines": integer("Split threshold (lines)", self.threshold_lines.get(), 0),
            "threshold_bytes": integer("Split threshold (KB)", self.threshold_bytes_kb.get(), 0) * 1024,
            "context_lines": integer("Context lines", self.context_lines.get(), 0),
            "max_file_mb": max_mb,
            "encoding": self.encoding.get().strip() or "auto",
            "extensions": self.extensions.get().strip(),
            "ignore_patterns": self.ignore_patterns.get().strip(),
            "include_sensitive": bool(self.include_sensitive.get()),
            "force": bool(self.force.get()),
            "include_subfolders": bool(self.include_subfolders.get()),
            "filter_extensions": bool(self.filter_extensions.get()),
        }

    def _engine_args(self, config: dict[str, Any], dry_run: bool = False) -> list[str]:
        args = [
            "split", str(config["source"]), "--output", str(config["output"]),
            "--max-lines", str(config["max_lines"]),
            "--max-bytes", str(config["max_bytes"]),
            "--max-tokens", str(config["max_tokens"]),
            "--threshold-lines", str(config["threshold_lines"]),
            "--threshold-bytes", str(config["threshold_bytes"]),
            "--context-lines", str(config["context_lines"]),
            "--max-file-mb", str(config["max_file_mb"]),
            "--encoding", str(config["encoding"]),
        ]
        if config["strategy"] == "exact_parts":
            args.extend(["--parts", str(config["target_parts"])])
        if Path(config["source"]).is_dir():
            if not config["include_subfolders"]:
                args.append("--no-recursive")
            if not config["filter_extensions"]:
                args.append("--all-extensions")
        if config["extensions"]:
            args.extend(["--extensions", config["extensions"]])
        for pattern in (item.strip() for item in config["ignore_patterns"].split(",") if item.strip()):
            args.extend(["--ignore", pattern])
        if config["include_sensitive"]:
            args.append("--include-sensitive")
        if config["force"]:
            args.append("--force")
        if dry_run:
            args.append("--dry-run")
        return args

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        for button in self.action_buttons:
            button.configure(state="disabled" if busy else "normal")

    def _estimate(self) -> None:
        if self.busy:
            return
        try:
            config = self._read_settings()
        except (ValueError, OSError) as exc:
            messagebox.showerror("Check Settings", str(exc))
            return
        estimate_config = {
            **config,
            "max_bytes_kb": config["max_bytes"] // 1024,
            "threshold_bytes_kb": config["threshold_bytes"] // 1024,
        }
        self._set_busy(True)
        self.status.set("Estimating from small file samples in the background...")
        self._log("[ESTIMATE] Reading metadata and up to 64 KiB per candidate file.")

        def worker() -> None:
            try:
                result = estimate_source(config["source"], config["output"], estimate_config)
                self.messages.put(("estimate_done", result))
            except Exception as exc:
                self.messages.put(("estimate_error", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _format_time(self, low: float, high: float) -> str:
        def format_value(seconds: float) -> str:
            if seconds < 60:
                return f"{max(1, round(seconds))} s"
            return f"{seconds / 60:.1f} min"
        return f"~{format_value(low)} – {format_value(high)}"

    def _show_estimate(self, result: dict[str, Any]) -> None:
        self.metrics["files"].set(f"{result['files']:,}")
        self.metrics["split"].set(f"{result['split_candidates']:,}")
        self.metrics["parts"].set(f"~{result['parts']:,}")
        self.metrics["tokens"].set(f"~{result['tokens']:,}")
        self.metrics["output"].set(f"~{result['output_mb']:.2f} MB")
        self.metrics["time"].set(self._format_time(result["time_min"], result["time_max"]))
        skipped = result["skipped_sensitive"] + result["skipped_binary"] + result["skipped_large"]
        self.status.set(f"Estimate complete. {result['files']} supported files; {skipped} skipped by filters.")
        self._log(
            f"[ESTIMATE] {result['files']} files, {result['split_candidates']} split candidates, "
            f"~{result['parts']} parts, ~{result['output_mb']:.2f} MB output."
        )

    def _python_executable(self) -> Path:
        executable = Path(sys.executable)
        if executable.name.lower() == "pythonw.exe":
            console = executable.with_name("python.exe")
            if console.exists():
                return console
        return executable

    def _run_engine(self, args: list[str], label: str) -> None:
        if self.busy:
            return
        self._set_busy(True)
        self.status.set(f"{label.title()} running...")
        self._log(f"\n[{label.upper()}] Starting.")
        command = [str(self._python_executable()), str(ENGINE_FILE), *args]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

        def worker() -> None:
            try:
                process = subprocess.Popen(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=flags,
                )
                assert process.stdout is not None
                for line in process.stdout:
                    self.messages.put(("log", line.rstrip("\r\n")))
                self.messages.put(("process_done", (label, process.wait())))
            except Exception as exc:
                self.messages.put(("process_error", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _split(self, dry_run: bool = False) -> None:
        try:
            config = self._read_settings()
        except (ValueError, OSError) as exc:
            messagebox.showerror("Check Settings", str(exc))
            return
        self._run_engine(self._engine_args(config, dry_run=dry_run), "dry run" if dry_run else "split")

    def _dry_run(self) -> None:
        self._split(dry_run=True)

    def _output_initial_dir(self) -> str:
        try:
            selected = resolve_output_path(
                self.output.get(),
                bool(self.output_subfolder_enabled.get()),
                self.output_subfolder.get(),
            )
            return str(selected if selected.is_dir() else selected.parent)
        except (OSError, ValueError):
            return self.output.get() or str(Path.home())

    def _verify(self) -> None:
        folder = filedialog.askdirectory(
            title="Choose a generated .parts folder to verify",
            initialdir=self._output_initial_dir(),
        )
        if folder:
            self._run_engine(["verify", folder], "verify")

    def _join(self) -> None:
        folder = filedialog.askdirectory(
            title="Choose a generated .parts folder to join",
            initialdir=self._output_initial_dir(),
        )
        if not folder:
            return
        initial = Path(folder).name.removesuffix(".parts")
        destination = filedialog.asksaveasfilename(title="Save reconstructed source as", initialfile=initial)
        if destination:
            self._run_engine(["join", folder, "--output", destination], "join")

    def _clean(self) -> None:
        try:
            folder = resolve_output_path(
                self.output.get(),
                bool(self.output_subfolder_enabled.get()),
                self.output_subfolder.get(),
            ).expanduser()
        except ValueError as exc:
            messagebox.showerror("Check Settings", str(exc))
            return
        if not folder.is_dir():
            messagebox.showerror("Output Not Found", f"The output folder does not exist:\n{folder}")
            return
        approved = messagebox.askyesno(
            "Clean Riri Output",
            f"Remove unchanged Riri-generated part folders under:\n\n{folder}\n\n"
            "Manually edited part folders will be preserved.",
        )
        if approved:
            self._run_engine(["clean", str(folder), "--yes"], "clean")

    def _drain_messages(self) -> None:
        log_batch: list[str] = []
        for _ in range(500):
            try:
                kind, payload = self.messages.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                if payload:
                    log_batch.append(str(payload))
            elif kind == "estimate_done":
                self._set_busy(False)
                self._show_estimate(payload)
            elif kind == "estimate_error":
                self._set_busy(False)
                self.status.set("Estimate failed.")
                messagebox.showerror("Estimate Error", str(payload))
            elif kind == "process_done":
                label, code = payload
                self._set_busy(False)
                self.status.set(f"{label.title()} finished." if code == 0 else f"{label.title()} returned exit code {code}.")
                log_batch.append(f"[{label.upper()}] Exit code: {code}")
            elif kind == "process_error":
                self._set_busy(False)
                self.status.set("The operation could not be started.")
                messagebox.showerror("Riri Splitter", str(payload))
        if log_batch:
            self._log("\n".join(log_batch))
        self.root.after(100, self._drain_messages)

    def _close(self) -> None:
        if self.busy:
            messagebox.showwarning(
                "Operation in Progress",
                "A Riri operation is still running. Wait for it to finish before closing the application.",
            )
            return
        try:
            self.profiles[self.active_profile] = self._capture_profile()
            save_store({"active_profile": self.active_profile, "profiles": self.profiles})
        except OSError as exc:
            if not messagebox.askyesno(
                "Profile Save Error",
                f"Could not save the current profile:\n{exc}\n\nExit without saving?",
            ):
                return
        try:
            self.drop_target.close()
        except Exception as exc:
            self._log(f"[WARN] Could not detach the Explorer drop handler cleanly: {exc}")
        self.root.destroy()


def main() -> None:
    startup_paths = sys.argv[1:]
    root = tk.Tk()
    RiriDashboard(root, startup_paths)
    root.mainloop()


if __name__ == "__main__":
    main()
