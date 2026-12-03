#!/usr/bin/env python3
"""Riri Splitter v4 dashboard with five complete project profiles."""
from __future__ import annotations

import os
import queue
from datetime import datetime
import subprocess
import sys
import threading
import math
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Any

import riri_engine as engine
from riri_estimator import estimate_source
from riri_dnd import WindowsFileDropTarget, resolve_single_drop, source_kind
from riri_profiles import PROFILE_COUNT, load_store, save_store
from riri_paths import normalize_path_text, resolve_output_path
from riri_version import VERSION

APP_DIR = Path(__file__).resolve().parent
ENGINE_FILE = APP_DIR / "riri_engine.py"
MAX_LOG_LINES = 3000
DEFAULT_EXTENSIONS_TEXT = ",".join(sorted(engine.SUPPORTED_EXTENSIONS))


class ToolTip:
    """Small native Tk tooltip that does not intercept widget interaction."""

    def __init__(self, widget: tk.Widget, message: str) -> None:
        self.widget = widget
        self.message = message
        self.window: tk.Toplevel | None = None
        widget.bind("<Enter>", self.show, add="+")
        widget.bind("<Leave>", self.hide, add="+")
        widget.bind("<ButtonPress>", self.hide, add="+")
        widget.bind("<Destroy>", self._destroyed, add="+")

    def show(self, _event: Any = None) -> None:
        if self.window is not None or not self.message:
            return
        try:
            if not self.widget.winfo_exists():
                return
            window = tk.Toplevel(self.widget)
            window.wm_overrideredirect(True)
            label = tk.Label(
                window,
                text=self.message,
                justify="left",
                wraplength=440,
                background="#FFF8D8",
                foreground="#262626",
                relief="solid",
                borderwidth=1,
                padx=8,
                pady=6,
                font=("Segoe UI", 9),
            )
            label.pack()
            window.update_idletasks()
            x = self.widget.winfo_rootx() + 10
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 7
            window.wm_geometry(f"+{x}+{y}")
            self.window = window
        except tk.TclError:
            self.window = None

    def hide(self, _event: Any = None) -> None:
        if self.window is not None:
            try:
                self.window.destroy()
            except tk.TclError:
                pass
            self.window = None

    def _destroyed(self, event: Any = None) -> None:
        if event is None or getattr(event, "widget", None) is self.widget:
            self.hide()


class RiriDashboard:
    def __init__(self, root: tk.Tk, startup_paths: list[str] | None = None) -> None:
        self.root = root
        self.root.title(f"Riri Splitter {VERSION}")
        self.root.geometry("940x600")
        self.root.minsize(820, 540)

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
        self.output_subfolder = tk.StringVar(value="part")
        self.output_subfolder_enabled = tk.BooleanVar(value=True)
        self.include_subfolders = tk.BooleanVar(value=True)
        self.filter_extensions = tk.BooleanVar(value=True)
        self.extended_context = tk.BooleanVar(value=True)
        self.group_multi_file_parts = tk.BooleanVar(value=True)
        self.create_gitignore = tk.BooleanVar(value=False)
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
        self.extensions = tk.StringVar(value=DEFAULT_EXTENSIONS_TEXT)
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
        self.estimate_tree: ttk.Treeview | None = None
        self.estimate_note = tk.StringVar(value="No estimate yet. Per-part values are planning estimates.")

        self.tooltips: list[ToolTip] = []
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

    def _tip(self, widget: tk.Widget, message: str) -> tk.Widget:
        self.tooltips.append(ToolTip(widget, message))
        return widget

    def _build(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Header.TLabel", font=("Segoe UI", 15, "bold"))
        style.configure("Metric.TLabel", font=("Segoe UI", 11, "bold"))
        style.configure("TButton", padding=(3, 0))
        style.configure("Primary.TButton", font=("Segoe UI", 9, "bold"), padding=(5, 0))
        style.configure("Profile.TButton", font=("Segoe UI", 8, "bold"), padding=(3, 0))
        style.configure("Utility.TButton", font=("Segoe UI Emoji", 9), padding=(1, 0))

        outer = ttk.Frame(self.root, padding=4)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(1, weight=1)

        header = ttk.Frame(outer)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 3))
        ttk.Label(header, text="Riri Splitter", style="Header.TLabel").pack(side="left")
        ttk.Label(header, text="Project workspace").pack(side="left", padx=10, pady=(5, 0))
        ttk.Label(header, text=f"v{VERSION}").pack(side="right", pady=(5, 0))

        self.main_notebook = ttk.Notebook(outer)
        self.main_notebook.grid(row=1, column=0, sticky="nsew")

        self.project_tab = ttk.Frame(self.main_notebook, padding=4)
        self.estimate_tab = ttk.Frame(self.main_notebook, padding=4)
        self.log_tab = ttk.Frame(self.main_notebook, padding=4)
        self.main_notebook.add(self.project_tab, text="Project")
        self.main_notebook.add(self.estimate_tab, text="Estimate")
        self.main_notebook.add(self.log_tab, text="Log")

        self.project_tab.columnconfigure(0, weight=1)
        self._build_profiles(self.project_tab)
        self._build_paths(self.project_tab)
        self._build_settings(self.project_tab)
        self._build_actions(self.project_tab)
        self._build_estimate(self.estimate_tab)
        self._build_log(self.log_tab)

        footer = ttk.Frame(outer)
        footer.grid(row=2, column=0, sticky="ew", pady=(2, 0))
        ttk.Label(footer, textvariable=self.status).pack(side="left", fill="x", expand=True)
        ttk.Label(footer, text="Python 3.10+ | Standard library only").pack(side="right")

    def _select_main_tab(self, tab: str) -> None:
        pages = {
            "project": self.project_tab,
            "estimate": self.estimate_tab,
            "log": self.log_tab,
        }
        self.main_notebook.select(pages[tab])


    def _build_profiles(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="Projects", padding=2)
        box.grid(row=0, column=0, sticky="ew", pady=(0, 3))

        preset_row = ttk.Frame(box)
        preset_row.pack(fill="x")
        for index in range(PROFILE_COUNT):
            button = ttk.Button(
                preset_row, text=f"{index + 1} · Project {index + 1}",
                command=lambda slot=index: self._switch_profile(slot),
                style="Profile.TButton", width=12,
            )
            button.pack(side="left", padx=(0, 3), ipadx=0)
            self.profile_buttons.append(button)
            self._tip(button, f"Switch to Project Profile {index + 1}. Each profile keeps its own source, output, scan options, budgets, and output format.")

        name_row = ttk.Frame(box)
        name_row.pack(fill="x", pady=(2, 0))
        ttk.Label(name_row, text="Profile name").pack(side="left", padx=(2, 6))
        self.profile_name_entry = ttk.Entry(name_row, textvariable=self.profile_name, width=18)
        self.profile_name_entry.pack(side="left")
        self._tip(self.profile_name_entry, "Name the active project profile. This label helps distinguish the five independent configurations.")
        save_button = ttk.Button(name_row, text="💾", command=self._save_profile, style="Utility.TButton", width=3)
        save_button.pack(side="left", padx=(5, 0))
        self._tip(save_button, "Save the active profile's current settings immediately to your user configuration folder.")


    def _build_paths(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="Project Folders", padding=3)
        box.grid(row=1, column=0, sticky="ew", pady=(0, 3))
        box.columnconfigure(1, weight=3)
        box.columnconfigure(6, weight=1)

        source_info = ttk.Frame(box)
        source_info.grid(row=0, column=0, sticky="w", padx=(0, 6), pady=2)
        ttk.Label(source_info, text="Source").pack(side="left")
        self.source_lamp = tk.Canvas(source_info, width=12, height=12, highlightthickness=0, bd=0)
        self.source_lamp.pack(side="left", padx=(6, 3))
        self.source_lamp_dot = self.source_lamp.create_oval(2, 2, 10, 10, fill="#8A8F98", outline="")
        self.source_mode = tk.StringVar(value="NO SOURCE")
        self.source_mode_label = ttk.Label(source_info, textvariable=self.source_mode, font=("Segoe UI", 8, "bold"))
        self.source_mode_label.pack(side="left")
        self._tip(self.source_mode_label, "Detected source type and count. Folder scan scope is controlled by Subfolders and Extensions.")
        self.source_entry = ttk.Entry(box, textvariable=self.source, width=30)
        self.source_entry.grid(row=0, column=1, sticky="ew", pady=2)
        self.source_entry.bind("<FocusOut>", lambda _event: self._normalize_path_field(self.source))
        self._tip(self.source_entry, "Path to one source file or a project folder. Folder scan options apply only when this path is a folder. Drop one file or folder anywhere in the window.")
        browse_file = ttk.Button(box, text="📄", command=self._browse_file, style="Utility.TButton", width=3)
        browse_file.grid(row=0, column=2, padx=(4, 0), pady=2)
        self._tip(browse_file, "Choose one source file. Recursive scan and extension filtering are disabled for single-file input.")
        browse_folder = ttk.Button(box, text="📁", command=self._browse_folder, style="Utility.TButton", width=3)
        browse_folder.grid(row=0, column=3, padx=(4, 0), pady=2)
        self._tip(browse_folder, "Choose a project folder to scan. Include subfolders and Target extensions then control the scan scope.")
        self.include_subfolders_check = ttk.Checkbutton(
            box, text="Subfolders", variable=self.include_subfolders,
            command=self._source_options_changed,
        )
        self.include_subfolders_check.grid(row=0, column=4, sticky="w", padx=(8, 3), pady=2)
        self._tip(self.include_subfolders_check, "On: scan the selected folder and its nested folders. Off: scan only files directly inside the selected folder.")
        self.filter_extensions_check = ttk.Checkbutton(
            box, text="Extensions", variable=self.filter_extensions,
            command=self._source_options_changed,
        )
        self.filter_extensions_check.grid(row=0, column=5, sticky="w", padx=(4, 3), pady=2)
        self._tip(self.filter_extensions_check, "On: include only the extensions listed in the field. New profiles and older profiles with an empty list are populated automatically from the engine-supported extensions. Off: include all non-binary files.")
        self.extensions_entry = ttk.Entry(box, textvariable=self.extensions, width=22)
        self.extensions_entry.grid(row=0, column=6, sticky="ew", padx=(3, 0), pady=2)
        self.extensions_entry.bind("<FocusOut>", self._ensure_extensions_default)
        self._tip(self.extensions_entry, "Editable comma-separated extension allowlist. Empty values restore the complete SUPPORTED_EXTENSIONS list from riri_engine when you leave the field. Use Ctrl+A to replace the list. This field is used only when Extensions is enabled.")

        ttk.Label(box, text="Output folder").grid(row=1, column=0, sticky="w", padx=(0, 6), pady=2)
        self.output_entry = ttk.Entry(box, textvariable=self.output, width=30)
        self.output_entry.grid(row=1, column=1, sticky="ew", pady=2)
        self.output_entry.bind("<FocusOut>", lambda _event: self._normalize_path_field(self.output))
        self._tip(self.output_entry, "Output parent chosen by you. Riri creates a separate extension-free *_part folder for each source here, optionally beneath the subfolder named to the right.")
        browse_output = ttk.Button(box, text="📂", command=self._browse_output, style="Utility.TButton", width=3)
        browse_output.grid(row=1, column=2, padx=(4, 0), pady=2)
        self._tip(browse_output, "Choose the parent output directory. Riri never modifies the source files.")
        open_output = ttk.Button(box, text="↗", command=self._open_output_folder, style="Utility.TButton", width=3)
        open_output.grid(row=1, column=3, padx=(4, 0), pady=2)
        self._tip(open_output, "Open the effective output folder in your file manager. If the subfolder does not exist yet, open its parent.")
        self.output_subfolder_check = ttk.Checkbutton(
            box, text="Use subfolder", variable=self.output_subfolder_enabled,
            command=self._update_output_subfolder_state,
        )
        self.output_subfolder_check.grid(row=1, column=4, sticky="w", padx=(8, 3), pady=2)
        self._tip(self.output_subfolder_check, "On: append the named container under Output before the per-source *_part folders. Off: place per-source *_part folders directly under Output; Split remains available for file and folder input.")
        self.output_subfolder_entry = ttk.Entry(box, textvariable=self.output_subfolder, width=16)
        self.output_subfolder_entry.grid(row=1, column=5, columnspan=2, sticky="ew", padx=(3, 0), pady=2)
        self._tip(self.output_subfolder_entry, "Name of the optional output subfolder (default: part). Disabled when Use subfolder is unchecked; path traversal is rejected.")

        self._update_output_subfolder_state()



    def _build_settings(self, parent: ttk.Frame) -> None:
        settings = ttk.Notebook(parent)
        settings.grid(row=2, column=0, sticky="ew", pady=(0, 5))
        self.settings_notebook = settings

        split = ttk.Frame(settings, padding=4)
        options = ttk.Frame(settings, padding=4)
        self.split_panel = split
        self.options_panel = options
        settings.add(split, text="Split")
        settings.add(options, text="Options")
        settings.bind("<<NotebookTabChanged>>", self._fit_settings_tab, add="+")
        self.root.after_idle(self._fit_settings_tab)

        split.columnconfigure(1, weight=1)
        split.columnconfigure(3, weight=1)

        ttk.Label(split, text="Strategy").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=2)
        strategy_row = ttk.Frame(split)
        strategy_row.grid(row=0, column=1, columnspan=3, sticky="w")
        max_budget_radio = ttk.Radiobutton(
            strategy_row, text="Maximum budgets", variable=self.strategy,
            value="max_budget", command=self._update_strategy,
        )
        max_budget_radio.pack(side="left", padx=(0, 10))
        self._tip(max_budget_radio, "Choose the smallest part count needed to satisfy all three per-part limits: physical lines, encoded bytes, and estimated tokens.")
        exact_radio = ttk.Radiobutton(
            strategy_row, text="Exact parts per file", variable=self.strategy,
            value="exact_parts", command=self._update_strategy,
        )
        exact_radio.pack(side="left")
        self._tip(exact_radio, "Request the same number of parts for every eligible source file. The request can be impossible when any per-part budget requires more parts.")
        self.parts_label = ttk.Label(strategy_row, text="Count")
        self.parts_label.pack(side="left", padx=(10, 4))
        self.parts_entry = ttk.Entry(strategy_row, textvariable=self.target_parts, width=6)
        self.parts_entry.pack(side="left")
        self._tip(self.parts_label, "Exact part count per eligible source file. Available only with Exact parts per file.")
        self._tip(self.parts_entry, "Number of parts per eligible source file in Exact parts mode. Quick Estimate warns when this is below the minimum imposed by the budgets.")
        split_fields = [
            ("Maximum lines / part", self.max_lines, 1, 0, "Normal line target per part. In Maximum budgets mode only, a complete structural unit may remain intact up to +10% (for example 600 → 660 lines) when byte and token limits still fit. Exact parts mode keeps the configured line limit strict. Quick Estimate shows both scenarios."),
            ("Maximum size / part (KB)", self.max_bytes_kb, 1, 2, "Maximum encoded source bytes per part. Long or minified lines may hit this limit even when the line count is low."),
            ("Maximum estimated tokens", self.max_tokens, 2, 0, "Approximate token ceiling per part. This is a heuristic, not an exact tokenizer count for a particular AI model."),
            ("Split threshold (lines)", self.threshold_lines, 2, 2, "Minimum file line count that triggers a split attempt. A threshold alone does not force parts when all maximum budgets still fit."),
            ("Split threshold (KB)", self.threshold_bytes_kb, 3, 0, "Minimum source file size that triggers a split attempt. A threshold alone does not force a split when all budgets fit."),
            ("Context lines", self.context_lines, 3, 2, "Number of neighboring source lines included in each optional V4 context sidecar. It does not change the source-part bytes."),
        ]
        for label, variable, row, col, tip in split_fields:
            label_widget = ttk.Label(split, text=label)
            label_widget.grid(row=row, column=col, sticky="w", padx=(0, 6), pady=2)
            entry = ttk.Entry(split, textvariable=variable, width=8)
            entry.grid(row=row, column=col + 1, sticky="w", padx=(0, 8), pady=2)
            self._tip(label_widget, tip)
            self._tip(entry, tip)

        options.columnconfigure(0, weight=1)
        options.columnconfigure(1, weight=1)

        scan = ttk.LabelFrame(options, text="Scanning", padding=4)
        scan.grid(row=0, column=0, sticky="new", padx=(0, 6), pady=(0, 6))
        scan.columnconfigure(1, weight=1)

        encoding_label = ttk.Label(scan, text="Encoding")
        encoding_label.grid(row=0, column=0, sticky="w", padx=(0, 6), pady=2)
        self.encoding_entry = ttk.Entry(scan, textvariable=self.encoding)
        self.encoding_entry.grid(row=0, column=1, sticky="ew", pady=2)
        encoding_help = ttk.Label(scan, text="auto, utf-8, cp932, etc.")
        encoding_help.grid(row=1, column=1, sticky="w")
        encoding_tip = "Encoding used to decode source text for parsing. Auto mode detects supported BOMs and safe UTF-8 cases; set a codec such as cp932 when your project requires it."
        self._tip(encoding_label, encoding_tip)
        self._tip(self.encoding_entry, encoding_tip)

        ignore_label = ttk.Label(scan, text="Ignore patterns")
        ignore_label.grid(row=2, column=0, sticky="w", padx=(0, 6), pady=2)
        self.ignore_entry = ttk.Entry(scan, textvariable=self.ignore_patterns)
        self.ignore_entry.grid(row=2, column=1, sticky="ew", pady=2)
        ttk.Label(scan, text="Comma-separated file or folder patterns.").grid(row=3, column=1, sticky="w")
        ignore_tip = "Comma-separated file or folder glob patterns to exclude from scans, such as tests/*,*.log, or generated."
        self._tip(ignore_label, ignore_tip)
        self._tip(self.ignore_entry, ignore_tip)

        safety = ttk.LabelFrame(options, text="Safety", padding=4)
        safety.grid(row=0, column=1, sticky="new", padx=(6, 0), pady=(0, 6))
        safety.columnconfigure(1, weight=1)
        max_file_label = ttk.Label(safety, text="Maximum file size (MB; 0 = off)")
        max_file_label.grid(row=0, column=0, sticky="w", padx=(0, 6), pady=2)
        max_file_entry = ttk.Entry(safety, textvariable=self.max_file_mb, width=8)
        max_file_entry.grid(row=0, column=1, sticky="w", pady=2)
        max_file_tip = "Files larger than this limit are skipped before reading. Set 0 to disable this safety limit."
        self._tip(max_file_label, max_file_tip)
        self._tip(max_file_entry, max_file_tip)
        self.include_sensitive_check = ttk.Checkbutton(
            safety, text="Include sensitive filenames (may copy secrets)",
            variable=self.include_sensitive,
        )
        self.include_sensitive_check.grid(row=1, column=0, columnspan=2, sticky="w", pady=(3, 2))
        self._tip(self.include_sensitive_check, "Allow source files with sensitive filenames such as .env or credential files. This can copy API keys, tokens, passwords, and other secrets into the generated output. Keep off unless you have reviewed the files.")
        self.force_check = ttk.Checkbutton(
            safety, text="Force refresh existing Riri output",
            variable=self.force,
        )
        self.force_check.grid(row=2, column=0, columnspan=2, sticky="w", pady=2)
        self._tip(self.force_check, "Refresh an existing Riri-owned part directory. Existing results with manual edits or extra files are backed up and preserved rather than silently deleted.")

        output_options = ttk.LabelFrame(options, text="Output", padding=4)
        output_options.grid(row=1, column=0, columnspan=2, sticky="ew")
        for column in range(3):
            output_options.columnconfigure(column, weight=1)

        self.extended_context_check = ttk.Checkbutton(
            output_options, text="Generate extended AI context (V4)",
            variable=self.extended_context,
        )
        self.extended_context_check.grid(row=0, column=0, sticky="w", padx=(0, 6), pady=2)
        self._tip(
            self.extended_context_check,
            "Recommended off: generate a compact symbol index plus .riri-integrity.json for Riri's Verify/Join/Clean only. Do not load that JSON into AI context. On: additionally generate per-part context notes, manifest.json, and README_AI.md; read sidecars only when needed. Both modes retain byte-exact source parts.",
        )

        self.group_parts_check = ttk.Checkbutton(
            output_options, text="Group multi-file results in subpart",
            variable=self.group_multi_file_parts,
        )
        self.group_parts_check.grid(row=0, column=1, sticky="w", padx=(0, 6), pady=2)
        self._tip(self.group_parts_check, "On: collect per-source _part folders under one subpart/ container for multi-file folder scans. Off: put them directly under the effective Output folder. This setting does not affect the separate Use subfolder option.")

        self.gitignore_check = ttk.Checkbutton(
            output_options, text="Create optional .gitignore",
            variable=self.create_gitignore,
        )
        self.gitignore_check.grid(row=0, column=2, sticky="w", pady=2)
        self._tip(self.gitignore_check, "Create a small .gitignore that excludes generated *_part/ folders (and legacy *.parts/ folders) from Git. This is only a Git convenience, not required by Split/Verify/Join/Clean. Off by default; an existing .gitignore is never overwritten.")

    def _fit_settings_tab(self, _event: Any = None) -> None:
        """Fit Split / Options to the selected settings page, not the tallest page."""
        try:
            self.root.update_idletasks()
            selected_path = self.settings_notebook.select()
            if not selected_path:
                return
            selected = self.root.nametowidget(selected_path)
            pages = [self.root.nametowidget(path) for path in self.settings_notebook.tabs()]
            if not hasattr(self, "_settings_tab_chrome"):
                natural_height = self.settings_notebook.winfo_reqheight()
                tallest_page = max((page.winfo_reqheight() for page in pages), default=0)
                self._settings_tab_chrome = max(0, natural_height - tallest_page)
            target_height = selected.winfo_reqheight() + self._settings_tab_chrome
            self.settings_notebook.configure(height=max(1, target_height))
        except tk.TclError:
            # The root may be closing while a queued tab-change callback is running.
            return

    def _build_estimate(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="Quick Estimate", padding=4)
        box.pack(fill="both", expand=True, padx=3, pady=3)
        box.rowconfigure(2, weight=1)
        items = [
            ("files", "Supported files", "Files accepted after extension, binary, sensitive-name, and size filters."),
            ("split", "Files to split", "Files expected to receive part output. Exact-part conflicts are called out in the note and detail table."),
            ("parts", "Estimated parts range", "Shows a forecast range: lower end allows up to 10% line overshoot only at complete structural boundaries; upper end enforces the strict line target. Byte and token budgets remain hard limits."),
            ("tokens", "Estimated tokens", "Approximate heuristic token count; not an exact count for any AI model tokenizer."),
            ("output", "Approx. output size", "Approximate generated size, including optional context and metadata files for the selected output mode."),
            ("time", "Approx. run time", "Planning range based on sampled bytes, file count, and estimated parts; actual parser and disk time varies."),
        ]
        for col, (key, label, tip) in enumerate(items):
            box.columnconfigure(col, weight=1)
            cell = ttk.Frame(box)
            cell.grid(row=0, column=col, sticky="ew", padx=3)
            title = ttk.Label(cell, text=label)
            title.pack(anchor="w")
            value = ttk.Label(cell, textvariable=self.metrics[key], style="Metric.TLabel")
            value.pack(anchor="w", pady=(1, 0))
            self._tip(title, tip)
            self._tip(value, tip)

        self.estimate_note_label = ttk.Label(
            box, textvariable=self.estimate_note, foreground="#666666", wraplength=940, justify="left"
        )
        self.estimate_note_label.grid(row=1, column=0, columnspan=6, sticky="w", padx=4, pady=(4, 3))
        table_frame = ttk.Frame(box)
        table_frame.grid(row=2, column=0, columnspan=6, sticky="nsew", padx=4, pady=(0, 2))
        table_frame.columnconfigure(0, weight=1)
        table_frame.rowconfigure(0, weight=1)
        columns = ("status", "lines", "bytes", "tokens", "limit", "confidence")
        self.estimate_tree = ttk.Treeview(table_frame, columns=columns, show="tree headings", height=3)
        self.estimate_tree.heading("#0", text="Source / predicted part")
        self.estimate_tree.column("#0", width=290, minwidth=180, stretch=True)
        headings = {
            "status": ("Status", 145),
            "lines": ("Lines", 75),
            "bytes": ("Size", 90),
            "tokens": ("Est. tokens", 95),
            "limit": ("Strict / tolerant minimums", 205),
            "confidence": ("Estimate basis", 190),
        }
        for key, (heading, width) in headings.items():
            self.estimate_tree.heading(key, text=heading)
            self.estimate_tree.column(key, width=width, minwidth=65, stretch=key in {"status", "limit", "confidence"})
        yscroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.estimate_tree.yview)
        xscroll = ttk.Scrollbar(table_frame, orient="horizontal", command=self.estimate_tree.xview)
        self.estimate_tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.estimate_tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        self._tip(yscroll, "Scroll the estimate file/part breakdown vertically to inspect rows beyond the visible area.")
        self._tip(xscroll, "Scroll the estimate table horizontally to inspect columns that do not fit in the current window width.")
        self.estimate_tree.tag_configure("file", font=("Segoe UI", 9, "bold"))
        self.estimate_tree.tag_configure("part", foreground="#555555")
        self.estimate_tree.tag_configure("infeasible", foreground="#B3261E")
        self.estimate_tree.tag_configure("kept", foreground="#666666")
        self._tip(self.estimate_tree, "Each file row shows strict/tolerant Lines minimums, then hard Size and Token minimums. For example L 41/38 means 41 parts at the strict line target or 38 under the 10% structural allowance. Expand it for conservative per-part projections using the upper range. Exact-parts mode remains strict.")


    def _build_actions(self, parent: ttk.Frame) -> None:
        bar = ttk.Frame(parent)
        bar.grid(row=3, column=0, sticky="ew", pady=(0, 2))
        actions = [
            ("Estimate", self._estimate, "Scan eligible files and calculate approximate file-level and per-part line, byte, and token budgets. Does not write output."),
            ("Dry Run", self._dry_run, "Preview eligible source files and the selected output destination without generating part files."),
            ("Split Now", self._split, "Generate source parts using the selected strategy and budgets. Source files remain unchanged; output is written to the selected output folder."),
            ("Verify Parts", self._verify, "Recheck part SHA-256 digests, metadata, generated sidecars, and byte-exact reconstruction against the source checksum."),
            ("Join Parts", self._join, "Reconstruct a source file by concatenating its numbered parts. Modified parts are rejected unless you explicitly allow them in the join dialog."),
            ("Clean Output", self._clean, "Delete only unchanged Riri-owned part directories under the selected output root. Modified parts, added files, and unowned folders are preserved."),
        ]
        for index in range(len(actions)):
            bar.columnconfigure(index, weight=1, uniform="actions")
        for index, (label, callback, tip) in enumerate(actions):
            button = ttk.Button(
                bar, text=label, command=callback,
                style="Primary.TButton" if label == "Split Now" else "TButton",
                width=11,
            )
            button.grid(row=0, column=index, sticky="ew", padx=(0, 3))
            self.action_buttons.append(button)
            self._tip(button, tip)




    def _build_log(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="Activity log", padding=3)
        box.pack(fill="both", expand=True, padx=3, pady=3)
        self.log = scrolledtext.ScrolledText(box, wrap="word", height=3, font=("Consolas", 9), state="disabled")
        self.log.pack(fill="both", expand=True)
        self._tip(self.log, "Read-only activity log for scan, estimate, split, verify, join, and cleanup messages.")
        self._log("Ready. Choose a project, review its settings, then select Estimate, Dry Run, or Split Now.")

    def _log(self, text: str) -> None:
        # Each GUI event is one physical line. Escape embedded control characters
        # rather than letting a path/error forge additional log entries.
        safe_text = engine._sanitize_log_text(str(text).rstrip("\r\n"))
        if safe_text.startswith("[20") and "] [" in safe_text[:40]:
            rendered = safe_text
        else:
            stamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
            rendered = f"[{stamp}] [GUI] {safe_text}"
        self.log.configure(state="normal")
        self.log.insert("end", rendered + "\n")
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
        self.extended_context.set(profile["extended_context"])
        self.group_multi_file_parts.set(profile["group_multi_file_parts"])
        self.create_gitignore.set(profile["create_gitignore"])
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
        extension_text = str(profile.get("extensions", "")).strip()
        if not extension_text:
            extension_text = DEFAULT_EXTENSIONS_TEXT
            profile["extensions"] = extension_text
        self.extensions.set(extension_text)
        self.extensions_entry.xview_moveto(0)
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
            "extended_context": bool(self.extended_context.get()),
            "group_multi_file_parts": bool(self.group_multi_file_parts.get()),
            "create_gitignore": bool(self.create_gitignore.get()),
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
            "extensions": self.extensions.get().strip() or DEFAULT_EXTENSIONS_TEXT,
            "ignore_patterns": self.ignore_patterns.get().strip(),
            "include_sensitive": bool(self.include_sensitive.get()),
            "force": bool(self.force.get()),
        }

    def _update_profile_buttons(self) -> None:
        for index, button in enumerate(self.profile_buttons):
            name = str(self.profiles[index].get("name", f"Project {index + 1}"))
            active = "  *" if index == self.active_profile else ""
            button.configure(text=f"{index + 1} · {name[:10]}{active}")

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

    def _ensure_extensions_default(self, _event: Any = None) -> None:
        if not self.extensions.get().strip():
            self.extensions.set(DEFAULT_EXTENSIONS_TEXT)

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
            color, label = "#8A8F98", "NO SOURCE"
        else:
            kind = source_kind(raw)
            if kind == "file":
                color, label = "#28A45B", "FILE · 1"
            elif kind == "folder":
                color, label = "#2788D8", "FOLDER · 1"
            else:
                color, label = "#D9534F", "NOT FOUND"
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

    def _open_output_folder(self) -> None:
        try:
            base_text = normalize_path_text(self.output.get())
            if not base_text:
                raise ValueError("Choose an output folder first.")
            base = Path(base_text).expanduser()
            selected = resolve_output_path(
                base,
                bool(self.output_subfolder_enabled.get()),
                self.output_subfolder.get(),
            )
            if selected.is_dir():
                folder = selected
            elif base.is_dir():
                folder = base
            else:
                folder = base.parent
            if not folder.is_dir():
                raise ValueError(f"No existing folder is available to open: {folder}")
            folder = folder.resolve()
            if sys.platform == "win32":
                os.startfile(str(folder))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except (OSError, ValueError) as exc:
            messagebox.showerror("Open Output Folder", str(exc))

    def _update_default_output(self) -> None:
        raw = self.source.get().strip().strip('"')
        if not raw:
            return
        path = Path(normalize_path_text(raw)).expanduser()
        base = path.parent
        self.updating_output = True
        self.output.set(normalize_path_text(base))
        self.updating_output = False

    def _update_strategy(self) -> None:
        state = "normal" if self.strategy.get() == "exact_parts" else "disabled"
        self.parts_label.configure(state=state)
        self.parts_entry.configure(state=state)

    def _clear_metrics(self) -> None:
        for value in self.metrics.values():
            value.set("—")
        self.estimate_note.set("No estimate yet. Per-part values are balanced planning estimates.")
        if self.estimate_tree is not None:
            for item in self.estimate_tree.get_children(""):
                self.estimate_tree.delete(item)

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
            "extensions": self.extensions.get().strip() or DEFAULT_EXTENSIONS_TEXT,
            "ignore_patterns": self.ignore_patterns.get().strip(),
            "include_sensitive": bool(self.include_sensitive.get()),
            "force": bool(self.force.get()),
            "include_subfolders": bool(self.include_subfolders.get()),
            "filter_extensions": bool(self.filter_extensions.get()),
            "extended_context": bool(self.extended_context.get()),
            "group_multi_file_parts": bool(self.group_multi_file_parts.get()),
            "create_gitignore": bool(self.create_gitignore.get()),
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
        if not config["extended_context"]:
            args.append("--compact-output")
        if Path(config["source"]).is_dir() and not config["group_multi_file_parts"]:
            args.append("--no-subpart")
        if config["create_gitignore"]:
            args.append("--create-gitignore")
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
        self._select_main_tab("estimate")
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
        self.status.set("Estimating file and per-part budgets in the background...")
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
        parts_low = int(result.get("parts_min", result["parts"]))
        parts_high = int(result.get("parts_max", result["parts"]))
        if parts_low == parts_high:
            parts_label = f"~{parts_high:,}"
        else:
            parts_delta = int(result.get("parts_delta", (parts_high - parts_low + 1) // 2))
            parts_label = f"~{parts_low:,}–{parts_high:,} (±{parts_delta:,})"
        self.metrics["parts"].set(parts_label)
        self.metrics["tokens"].set(f"~{result['tokens']:,}")
        self.metrics["output"].set(f"~{result['output_mb']:.2f} MB")
        self.metrics["time"].set(self._format_time(result["time_min"], result["time_max"]))

        infeasible = result.get("infeasible_files", 0)
        skipped = (
            result["skipped_sensitive"] + result["skipped_binary"]
            + result["skipped_large"] + result.get("skipped_unreadable", 0)
        )
        scan_errors = result.get("scan_errors", [])
        if result.get("exact_parts_mode"):
            line_policy_note = "Exact parts mode is strict; no line overshoot allowance is applied."
        else:
            line_policy_note = (
                f"Line target {int(result.get('max_lines', 0)):,}; structural ceiling "
                f"{int(result.get('soft_max_lines', 0)):,} (+{int(result.get('line_overshoot_lines', 0)):,}). "
                f"Lower end assumes up to {int(result.get('line_overshoot_percent', 10))}% extra Lines only for a complete structural unit; "
                "upper end enforces the strict line target."
            )
        self.estimate_note.set(
            result.get("sampling_note", "")
            + f" Exact-part conflicts: {infeasible}. Files omitted by safety/size/read filters: {skipped}."
            + f" Directory scan errors: {len(scan_errors)}. "
            + ("Scan is INCOMPLETE; estimates may omit inaccessible folders. " if scan_errors else "")
            + f" Estimated parts: {parts_low:,}–{parts_high:,} (±{int(result.get('parts_delta', 0)):,}); "
            + line_policy_note + " Byte and token budgets remain hard limits. "
            + "The range is a structural scenario, not a statistical confidence interval. "
            + "Part rows use the conservative upper count; actual AST boundaries can move them."
        )
        if self.estimate_tree is not None:
            for item in self.estimate_tree.get_children(""):
                self.estimate_tree.delete(item)
            shown = 0
            row_limit = 500
            for file_item in result.get("files_detail", []):
                if shown >= row_limit:
                    break
                required = file_item.get("parts_by_budget", {})
                driver = ", ".join(file_item.get("part_count_drivers", [])) or "—"
                tolerant = file_item.get("parts_by_tolerance", {})
                estimate_basis = "64 KiB sample" if file_item.get("sampled") else "Whole file"
                file_parts_min = int(file_item.get("estimated_parts_min", 0))
                file_parts_max = int(file_item.get("estimated_parts_max", 0))
                if file_parts_max:
                    part_range = f" · {file_parts_min}–{file_parts_max} parts"
                    if file_parts_min != file_parts_max:
                        part_range += f" (±{int(file_item.get('estimated_parts_delta', 0))})"
                else:
                    part_range = ""
                parent = self.estimate_tree.insert(
                    "",
                    "end",
                    text=file_item.get("source", ""),
                    values=(
                        file_item.get("status", "").upper() + part_range,
                        f"{file_item.get('lines', 0):,}",
                        f"{file_item.get('bytes', 0):,}",
                        f"~{file_item.get('tokens', 0):,}",
                        f"L {required.get('lines', 1)}/{tolerant.get('lines', 1)} · "
                        f"S {required.get('size', 1)} · T {required.get('tokens', 1)} · {driver}",
                        estimate_basis,
                    ),
                    tags=("infeasible",) if file_item.get("status") == "infeasible" else (("kept",) if file_item.get("status") == "kept" else ("file",)),
                )
                shown += 1
                for part in file_item.get("parts", []):
                    if shown >= row_limit:
                        break
                    self.estimate_tree.insert(
                        parent,
                        "end",
                        text=f"Part {part['number']:03d} · L{part['start_line']}–L{part['end_line']}",
                        values=(
                            "PROJECTED",
                            f"{part['lines']:,}",
                            f"{part['bytes']:,}",
                            f"~{part['tokens']:,}",
                            f"{part['utilization']:.0%} · {part['limiting_budget']}",
                            "Conservative upper projection",
                        ),
                        tags=("part",),
                    )
                    shown += 1
                if file_item.get("reason"):
                    self.estimate_tree.item(parent, tags=("infeasible",) if file_item.get("status") == "infeasible" else self.estimate_tree.item(parent, "tags"))
            total_rows = sum(1 + len(item.get("parts", [])) for item in result.get("files_detail", []))
            if total_rows > shown:
                self.estimate_note.set(self.estimate_note.get() + f" Detail table capped at {row_limit} rows; {total_rows - shown} additional rows were omitted.")
            for item in self.estimate_tree.get_children(""):
                self.estimate_tree.item(item, open=True)

        self.status.set(f"Estimate complete. {result['files']} supported files; {infeasible} exact-part conflicts; {skipped} skipped by filters.")
        self._log(
            f"[ESTIMATE] {result['files']} files, {result['split_candidates']} split candidates, "
            f"~{result['parts']} parts, {infeasible} exact-part conflicts, ~{result['output_mb']:.2f} MB output."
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
        self._select_main_tab("log")
        self.status.set(f"{label.title()} running...")
        self._log(f"\n[{label.upper()}] Starting.")
        command = [str(self._python_executable()), "-u", str(ENGINE_FILE), *args]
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
        self._select_main_tab("log")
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
        self._select_main_tab("log")
        folder = filedialog.askdirectory(
            title="Choose a generated _part folder to verify",
            initialdir=self._output_initial_dir(),
        )
        if folder:
            self._run_engine(["verify", folder], "verify")

    def _join(self) -> None:
        self._select_main_tab("log")
        folder = filedialog.askdirectory(
            title="Choose a generated _part folder to join",
            initialdir=self._output_initial_dir(),
        )
        if not folder:
            return
        initial = Path(folder).name.removesuffix("_part").removesuffix(".parts")
        destination = filedialog.asksaveasfilename(title="Save reconstructed source as", initialfile=initial)
        if destination:
            self._run_engine(["join", folder, "--output", destination], "join")

    def _clean(self) -> None:
        self._select_main_tab("log")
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
