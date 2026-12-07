# Riri Splitter v4

Riri turns a source file or project folder into structure-aware parts that are easier for AI tools to navigate. Original source bytes are preserved, and generated parts can be verified or joined back into the source.

## Start on Windows

Requirements: **Windows 10/11** and **Python 3.10+** with Tkinter. Riri uses only the Python standard library.

- **GUI (recommended):** double-click [`run_gui.vbs`](run_gui.vbs).
- **GUI with a visible command wrapper:** [`run_gui.bat`](run_gui.bat).
- **Command line:** [`run_cli.bat`](run_cli.bat).

Drop one file or one folder onto the GUI launcher, or drop one item into the open application.

To create a desktop shortcut with the Riri icon, double-click `Create Riri Shortcut.vbs` once. It creates `Riri Splitter.lnk` on the current user's Desktop. Keep the repository folder in place after creating the shortcut. The GUI uses the original `Riri.png`; the shortcut uses its matching `Riri.ico`. Windows controls the icons shown for the `.bat` and `.vbs` files themselves, so the custom artwork is applied to the shortcut and application window.

## Typical workflow

The **Default** action applies the built-in baseline to the current session without replacing any of the five saved project profiles. Use the adjacent Save control to explicitly store those settings in the active profile.


1. Select a source file or project folder and an output parent folder.
2. Run **Estimate** to review approximate file, part, size, token, and time projections.
3. Optionally use **Dry Run** from the command line to preview file selection and destination without writing output; it is not required for normal use. Then choose **Split Now**.
4. Use the rightmost **Open Folder** action to open the folder containing the first navigation index. Start with `0_INDEX_<project>.md` for a multi-file scan, or `0_INDEX_<source>.md` for a single source file. Follow its links to `P…L…_<source>` part files.
5. Use **Clean Output** to review the complete ownership-verified cleanup preview, then move eligible Riri-owned results to the OS Recycle Bin by default.

Compact output is the default. Each source folder contains a small navigation index, a separate symbol catalog, and machine-only 1_MANIFEST.json. Extended context adds 2_README_AI.md and exact per-part context links; do not load the manifest into an AI prompt.

## Repository Mode (v1.0)

Repository Mode creates a repository-relative AI handoff at `riri-ai-handoff/` (or a validated custom relative folder). It is available for folder sources only. A detected Git repository is a **suggestion**, never an automatic mode switch: enable the Repository Mode checkbox explicitly after reviewing the displayed repository root, scan scope, and handoff root. A nested folder remains the scan scope unless you choose **Use repository root**.

Repository Mode locks the ordinary output destination and incompatible output overrides without changing their saved profile values. Estimate and Split use the same read-only inventory planner. The preflight may require explicit acknowledgement for unknown Git tracking/global excludes, a broad run, or interrupted handoff recovery. A modified or extra handoff is never automatically purged or overwritten. Verify checks the handoff; Join selects one part pack under `packs/`; Clean removes the entire verified handoff only when its contents remain intact.

After publication, inspect the generated files and `git status` yourself. Stage and commit only the handoff files you intentionally reviewed. Riri never runs Git commit or staging commands. The **6 · Default** preset turns Repository Mode off for the working session and restores the `riri-ai-handoff` default without changing saved Project 1–5 profiles.

Repository Mode respects source .gitignore rules by default and excludes the user-configured **Ignore folders** (default: docs, tests, backups) from the handoff. Clearing that field removes these additional exclusions. **Include untracked files** is off by default. Turning off **Respect .gitignore** automatically opts in to untracked files and displays a warning because ignored local files may enter the handoff. The CLI equivalent is `--no-gitignore --include-untracked`; the pair is mandatory. Riri still enforces handoff visibility, built-in safety exclusions, sensitive-path filtering, and user ignore patterns.

**Clean Output** previews all eligible Riri-owned targets before confirmation. The default cleanup destination is the OS Recycle Bin; if the operation is unavailable or unsafe, cleanup fails closed rather than silently falling back to permanent deletion.

## Documentation

- **[Getting started](docs/user/GETTING_STARTED.md):** human-oriented setup and task walkthrough.
- **[Technical specification](docs/technical/SPECIFICATION.md):** behavior, output formats, constraints, and architecture.
- **[AI contributor instructions](docs/ai/AGENTS.md):** repository rules for coding agents, not a user tutorial.
- **[Historical archive](archive/README.md):** pre-v4 launchers, feedback, research notes, and original reference images retained for comparison.

## Safety note

Source files are read-only. Riri writes to the selected output location. Sensitive filenames and common credential directories are excluded by default, but this is a path-based safeguard rather than a complete secret scanner. Review generated output before sharing it.
