# Riri Splitter v4

> **For AI contributors:** read [docs/AI_HANDOFF.md](docs/AI_HANDOFF.md) first. It is the mandatory project handoff and execution contract. Then read [V1 vs V4 Output Research](docs/V1_V4_OUTPUT_RESEARCH.md) and follow the phased [Implementation Plan](docs/IMPLEMENTATION_PLAN.md). These documents are the source of truth; do not rely on chat history.


Riri Splitter turns large source files and project folders into structure-aware parts for AI-assisted development.

## Launch

- GUI: double-click `run_gui.bat`.
- CLI: double-click `run_cli.bat` for the interactive V3.1-style workflow, or pass standard command-line options.
- GUI startup: drag exactly one source file or one project folder onto `run_gui.bat`; Riri opens with that path selected automatically.
- GUI live drop: while Riri is open, drop exactly one file or folder anywhere inside the application window. The Source field and automatic output path update immediately.
- The source lamp shows the active mode: one file, or one folder with recursive/top-level and extension-filter status. Multiple simultaneous drops are rejected with a clear message; drop one item at a time.
- Folder sources expose **Include subfolders** and **Filter extensions** beside the Source field. Both controls are disabled for a single-file source. Turning off extension filtering accepts any non-binary file; turning off subfolders scans only the selected folder's top level.
- Output is split into a parent folder and an optional subfolder. The checked **Use subfolder** option defaults to `.riri_output`; its name field is disabled when unchecked. The effective destination is shown by combining the selected parent and optional subfolder.

## Five project profiles

The GUI provides five independent project profiles. Each profile stores its own profile name, source, output parent and subfolder settings, recursive-scan and extension-filter options, split strategy, exact part count, line/byte/token budgets, split thresholds, context lines, maximum file size, encoding, target extensions, ignore patterns, include-sensitive option, and force-refresh option.

Switching profiles loads that project's complete settings. The current profile is saved automatically when switching or closing the application. Use Save Profile to persist the current slot immediately. Profiles are saved in the user configuration directory, outside the project.

## One-screen dashboard

All settings remain visible in the main window. Choose a profile, select a source, review its options, and use Estimate, Dry Run, or Split Now. Verify Parts, Join Parts, and Clean Output are also available without leaving the dashboard.

## Quick Estimate

Quick Estimate reads file metadata and samples up to 64 KiB from each supported file in a background thread. It approximates supported files, split candidates, output parts, token count, output size, and run time. It is an estimate only; actual results depend on source structure, parser cost, and disk performance.

## CLI

The CLI retains the V3.1 engine commands and options:

~~~bat
run_cli.bat split "D:\Project" -o "D:\ProjectOutput" --max-lines 600 --max-bytes 65536 --max-tokens 9000
run_cli.bat split "D:\Project" --parts 4 --dry-run
run_cli.bat verify "D:\ProjectOutput\main.parts"
run_cli.bat join "D:\ProjectOutput\main.parts" -o "D:\Temp\main_restored.py"
run_cli.bat clean "D:\ProjectOutput"
~~~

Run `run_cli.bat --help` for the complete list of commands and options.

## Requirements

- Windows 10 or Windows 11.
- Python 3.10 or newer.
- Tkinter for the GUI, normally included with the Windows Python installer.
- No third-party packages are required.

## Source integrity and safety

The source files are read-only. Generated files are written to a separate output root. The engine retains structural analysis, context sidecars, manifests, byte-exact reconstruction checks, and ownership checks before replacing generated output.

Sensitive filenames are excluded by default. Enabling Include Sensitive Files may copy credentials, API keys, or other secrets into the output. Review generated files before sharing or committing them.
