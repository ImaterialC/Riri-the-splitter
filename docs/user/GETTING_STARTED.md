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

Repository Mode is an explicit, folder-only workflow that publishes an AI-discoverable handoff inside the selected project, normally at `ai-code-slices/` together with a small root pointer at `AI_CODE_SLICES.md`. Inside `ai-code-slices/`, navigation starts at `00_MAP.md` (plus `01_UNSPLIT_SYMBOLS.md` for unsplit Python files when applicable), with prefixless readable split folders `<slug>/` containing lean `A2-Scope` `index.md` and non-executable slices `01_L1-607<ext>.txt`, `02_L608-1200<ext>.txt`, .... When a folder is inside a validated Git working tree, the GUI displays a suggestion but does not enable the mode for you. Review the three read-only paths before opting in:

- **Repository root:** the detected Git working-tree root.
- **Scan scope:** the selected folder, which can be narrower than the repository root.
- **Handoff root:** the repository-relative destination for generated handoff files.

Use **Use repository root** only when you intend to scan the whole repository. The source field itself is not rewritten. A folder without a valid Git marker can be used only as an explicitly selected manual project root; the GUI explains that Git tracking and ignore visibility cannot be inferred. Single-file selections and invalid/unsafe repository markers are blocked.

While Repository Mode is enabled, the normal Output destination, Use subfolder, Create optional .gitignore, Extended AI context, Group multi-file results, and Force refresh controls are locked. Their profile values are retained; switching modes does not silently rewrite those settings. The handoff folder can be changed to another safe repository-relative path. Invalid or unsafe paths are reported instead of silently replaced.

The Repository tab includes **Respect .gitignore** (on by default), **Include untracked files** (off by default), **Emit root AI_CODE_SLICES.md pointer** (on by default; CLI `--no-root-pointer`), **Full Integrity (in-repo JSON)** (off by default; CLI `--full-integrity`), **Generate per-pack 1_MANIFEST.json** (enabled when Full Integrity is on; CLI `--no-pack-manifest` to omit), **Include SHA-256 in 00_MAP.md** (off by default; CLI `--map-hashes`), and **Ignore folders** (default: docs, tests, backups). By default, AI-Only mode writes zero Riri metadata JSON files into the repository and stores local ownership in Riri's per-user state ledger; enable **Full Integrity** when you need in-repo manifests for cross-machine `Verify` or per-pack `Join`. Unowned destination collisions fail closed by default (`--on-collision=fail`), or can be allocated cleanly to bounded siblings (`ai-code-slices-2`..`9` and `AI_CODE_SLICES_2.md`..`9.md`) via `--on-collision=sibling` or the GUI retry prompt.

Three clipboard-only helper buttons on the Repository tab — **Copy AGENTS.md Pointer**, **Copy AI Audit Prompt**, and **Copy README.md Banner** — copy ready-to-use AI routing snippets without modifying any repository file. If the system clipboard is unavailable, Riri opens a selectable-text dialog for manual copying.

For automated discoverability, the strictly opt-in **Doc banner** selector (default `off`; CLI `--inject-doc-banner {off,readme,agents,both}`) can inject or update a plain Markdown audit banner linking directly to `<handoff_rel>/00_MAP.md` in existing root `README.md` and/or `AGENTS.md` files. If a banner is injected, the redundant root pointer is suppressed; the pointer remains available when no target document qualifies. Every run that will inject or strip a banner requires explicit confirmation and never auto-creates missing files. **Clean Output** displays injected docs under **Restore (strip Riri banner in-place)** and strips the exact recorded text in place — it never moves `README.md` or `AGENTS.md` to the OS Recycle Bin.

Run **Estimate** to execute the same read-only Repository Mode inventory planner used by Split. Review untracked-file/global-exclude uncertainty, secret-pattern warnings, truncation, and broad-run confirmation details. When Split Now requires untracked acknowledgement, broad-run confirmation, orphan recovery, or sibling collision allocation, the GUI presents a separate explicit retry prompt and repeats the preflight. A handoff containing modified or extra files is a read-only refusal: Riri does not offer the legacy Purge or Check Integrity actions for it.

**Verify Parts** verifies the whole published handoff and optionally checks whether source files have changed. **Join Parts** asks you to select one individual split folder (`<handoff>/<slug>/`, or legacy `<handoff>/01_<slug>/`, `<handoff>/<id>/`, or `packs/*_part` under a Full Integrity run with per-pack `1_MANIFEST.json`). **Clean Output** asks for confirmation before removing the verified handoff (and its linked root pointer); it refuses with exit code 3 if it finds modified or extra files. **Open Folder** opens the last published handoff, or the resolved handoff location when it exists.

After Split succeeds, manually review the handoff and inspect `git status`. Use Git yourself to stage and commit only the files you intend to share. Riri never stages or commits files automatically. Repository Mode preferences are saved with the active Project 1–5 profile (legacy `riri-ai-handoff` and `ai-audit` defaults auto-migrate to `ai-code-slices`). **6 · Default** resets Repository Mode to off, the handoff folder to `ai-code-slices`, and options to their safe defaults for the current working session; it does not overwrite saved Project 1–5 profiles unless you explicitly save.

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
