# Getting Started

This guide covers the normal desktop workflow. For exact limits, output schemas, and maintenance behavior, see the [technical specification](../technical/SPECIFICATION.md).

## 1. Install and open

Use Windows 10 or 11 with Python 3.10 or newer. Install Python with **Tkinter** enabled; no third-party Python package is required.

Open `run_gui.vbs` to start the desktop interface. Use `run_gui.bat` when you prefer a visible command wrapper. To create a desktop shortcut with the Riri icon, double-click `Create Riri Shortcut.vbs` once; keep the repository folder in place so the shortcut can find the launcher and icon. For a terminal workflow, run `run_cli.bat --help` from the repository.

You can drag one source file or one project folder onto `run_gui.bat`. In the open window, drop one file or folder anywhere in the application. Riri processes one source selection at a time.

## 2. Choose the source and destination

- **Source:** choose one source file or a project folder. For a folder, choose whether to include nested folders and filter by the listed extensions.
- **Output folder:** choose the parent directory for generated results. Riri creates a separate `<source>_part` folder for each source file. The optional subfolder setting adds a container such as `part` before those result folders. Existing unrelated folders and files are preserved. If a source's output folder is already occupied by unrelated content or a modified previous result, Riri selects a free numbered sibling folder rather than clearing it.

The source is not modified. Keep the output somewhere convenient to inspect or share.

## 3. Review settings

For most projects, start with **Maximum budgets**. The configured line count is the normal target; byte and estimated-token limits are hard ceilings. **Exact parts per file** is useful when you need a fixed number of chunks, but the request may be infeasible when the selected budgets require more parts.

Use **Estimate** before a large split. It reports eligible files, likely part counts, estimated size and tokens, and a runtime range. Estimates for larger files are based on a sample and scaling, so they are planning guidance—not exact tokenizer or runtime guarantees.

**Dry Run** is an optional preflight (available from the command line) that walks the selected source, applies extension/ignore/sensitivity filters, and reports candidate files plus the destination plan without writing part files. It is useful before a large batch or after changing filters when you want to catch an empty/wrong scan early. It does not perform the actual split or replace Estimate; for everyday use, you can go straight from **Estimate** to **Split Now**.

## 4. Generate and navigate

The Projects toolbar has six preset buttons: **Project 1–5** are the five saved project profiles, while **6 · Default** applies Riri's built-in baseline to the current working settings while retaining the selected source and current profile name. Default is a temporary action, not a sixth saved profile; it does not overwrite any of Project 1–5. Use the Save button only when you explicitly want to store the resulting settings in the currently selected project profile. Switching to another project button discards an unsaved Default configuration and restores the selected saved profile.


Choose **Split Now**. The activity tab reports progress and phase timing. The rightmost **Open Folder** action opens the folder containing the navigation index: for one source file it opens that file's part folder; for a multi-file scan it opens the effective output folder (including the selected Use subfolder). Start with the project-level `0_INDEX_<project>.md` when present, then open the relevant per-source `0_INDEX_<source>.md`. The source index stays small and links to `3_SYMBOL_CATALOG.md` for declaration and cross-part lookup. Open only the part files linked by the catalog or index. Source parts use compact sortable names such as `P01L1-60_name.py`.

Compact mode creates the source index, symbol catalog, machine-only `1_MANIFEST.json`, and exact source parts. Enable **Generate extended AI context (V4)** only when the additional `2_README_AI.md` guide and per-part context notes are useful. The index shows the exact sidecar link to use; Markdown source parts use a `.context.md` suffix.

Do not routinely load machine-only `1_MANIFEST.json` into an AI prompt. It exists so Riri can verify, join, cache, and safely clean generated output. The symbol catalog is intended for AI navigation; the manifest is not.

## 5. Verify, join, and clean

- **Verify Parts** checks generated parts and integrity metadata.
- **Join Parts** reconstructs the original source file from its ordered parts.
- **Clean Output** first shows the complete ownership-verified cleanup plan. By default, eligible items are moved to the OS Recycle Bin; if that operation is unavailable or unsafe, Clean refuses instead of silently deleting permanently. Edited parts, extra user files, and unowned folders are preserved.

The five project profiles keep independent source paths, output locations, budgets, and scan options. Use **Save Profile** to persist the active profile immediately. Profiles are stored in your user configuration directory, not inside the project being split.

## 6. Use Repository Mode

Repository Mode is an explicit, folder-only workflow that publishes an AI handoff inside the selected project, normally at `riri-ai-handoff/`. When a folder is inside a validated Git working tree, the GUI displays a suggestion but does not enable the mode for you. Review the three read-only paths before opting in:

- **Repository root:** the detected Git working-tree root.
- **Scan scope:** the selected folder, which can be narrower than the repository root.
- **Handoff root:** the repository-relative destination for generated handoff files.

Use **Use repository root** only when you intend to scan the whole repository. The source field itself is not rewritten. A folder without a valid Git marker can be used only as an explicitly selected manual project root; the GUI explains that Git tracking and ignore visibility cannot be inferred. Single-file selections and invalid/unsafe repository markers are blocked.

While Repository Mode is enabled, the normal Output destination, Use subfolder, Create optional .gitignore, Extended AI context, Group multi-file results, and Force refresh controls are locked. Their profile values are retained; switching modes does not silently rewrite those settings. The handoff folder can be changed to another safe repository-relative path. Invalid or unsafe paths are reported instead of silently replaced.

The Repository tab also contains **Respect .gitignore** (on by default), **Include untracked files** (off by default), **Generate per-pack 1_MANIFEST.json** (on by default), and **Ignore folders** (default: docs, tests, backups). The ignore-folder list fully excludes matching folders/files from the handoff and can be cleared. Turning off Respect .gitignore automatically checks Include untracked files and warns that ignored/untracked local content may be scanned. The CLI requires both `--no-gitignore` and `--include-untracked` to bypass source ignore rules. Unchecking **Generate per-pack 1_MANIFEST.json** (CLI `--no-pack-manifest`) omits per-pack manifests while keeping mandatory global `handoff-manifest.json` for Verify and Clean; `Join` requires regenerating with per-pack manifests enabled. Handoff visibility and Riri safety exclusions continue to apply even in bypass mode.

Two clipboard-only helper buttons on the Repository tab — **Copy AGENTS.md Pointer** and **Copy AI Audit Prompt** — copy ready-to-use AI routing snippets without modifying any repository file. If the system clipboard is unavailable, Riri opens a selectable-text dialog for manual copying.

Run **Estimate** to execute the same read-only Repository Mode inventory planner used by Split. Review untracked-file/global-exclude uncertainty, secret-pattern warnings, truncation, and broad-run confirmation details. When Split Now requires untracked acknowledgement, broad-run confirmation, or orphan recovery, the GUI presents a separate explicit retry prompt and repeats the preflight. A handoff containing modified or extra files is a read-only refusal: Riri does not offer the legacy Purge or Check Integrity actions for it.

**Verify Parts** verifies the whole published handoff and optionally checks whether source files have changed. **Join Parts** asks you to select one individual `*_part` directory inside the handoff's `packs/` folder. **Clean Output** asks for confirmation before deleting the entire verified handoff; it refuses with exit code 3 if it finds modified or extra files. **Open Folder** opens the last published handoff, or the resolved handoff location when it exists.

After Split succeeds, manually review the handoff and inspect `git status`. Use Git yourself to stage and commit only the files you intend to share. Riri never stages or commits files automatically. Repository Mode and its ignore preferences are saved with the active Project 1–5 profile. **6 · Default** resets Repository Mode to off, the handoff folder to `riri-ai-handoff`, and ignore preferences to their safe defaults for the current working session; it does not overwrite saved Project 1–5 profiles unless you explicitly save.

## Command-line examples

Run these from the repository root in a Windows command prompt:

```bat
launchers\run_cli.bat split "D:\Project" -o "D:\ProjectOutput"
launchers\run_cli.bat split "D:\Project" -o "D:\ProjectOutput" --dry-run
launchers\run_cli.bat verify "D:\ProjectOutput\main_part"
launchers\run_cli.bat join "D:\ProjectOutput\main_part" -o "D:\Temp\main_restored.py"
launchers\run_cli.bat clean "D:\ProjectOutput"
launchers\run_cli.bat --help
```

For the complete command and output contract, see the technical specification.
