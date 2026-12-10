# Riri Splitter v4

Riri turns a source file or project folder into structure-aware parts that are easier for AI tools to navigate. Original source bytes are preserved, and generated parts can be verified or joined back into the source.

## Start on Windows

Requirements: **Windows 10/11** and **Python 3.10+** with Tkinter. Riri uses only the Python standard library.

- **GUI (recommended):** double-click [`run_gui.vbs`](run_gui.vbs).
- **GUI with a visible command wrapper:** [`run_gui.bat`](run_gui.bat).
- **Command line:** [`run_cli.bat`](run_cli.bat).

Drop one file or one folder onto the GUI launcher, or drop one item into the open application.

To create a desktop shortcut with the Riri icon, double-click `Create Riri Shortcut.vbs` once. It creates `Riri Splitter.lnk` on the current user's Desktop. Keep the repository folder in place after creating the shortcut. The GUI uses the original `Riri.png`; the shortcut uses its matching `Riri.ico`. Windows controls the icons shown for the `.bat` and `.vbs` files themselves, so the custom artwork is applied to the shortcut and application window.

## Optional local install

For editable installation on Windows, Linux, or macOS, run `pip install -e .` from the repository root. This exposes the `riri` and `riri-gui` commands.

## Typical workflow

The **Default** action applies the built-in baseline to the current session without replacing any of the five saved project profiles. Use the adjacent Save control to explicitly store those settings in the active profile.


1. Select a source file or project folder and an output parent folder.
2. Run **Estimate** to review approximate file, part, size, token, and time projections.
3. Optionally use **Dry Run** from the command line to preview file selection and destination without writing output; it is not required for normal use. Then choose **Split Now**.
4. Use the rightmost **Open Folder** action to open the folder containing the first navigation index. Start with `0_INDEX_<project>.md` for a multi-file scan, or `0_INDEX_<source>.md` for a single source file. Follow its links to `P…L…_<source>` part files.
5. Use **Clean Output** to review the complete ownership-verified cleanup preview, then move eligible Riri-owned results to the OS Recycle Bin by default.

Compact output is the default. Each source folder contains a small navigation index, a separate symbol catalog, and machine-only 1_MANIFEST.json. Extended context adds 2_README_AI.md and exact per-part context links; do not load the manifest into an AI prompt.

## Repository Mode (v2.2)

Repository Mode creates an AI-discoverable, repository-relative handoff at `ai-code-slices/` (with top-sorted `00_MAP.md` featuring AST docstring summaries, default 8-hex LF-normalized `SHA-256` display prefixes (raw-byte fallback only when LF normalization is inapplicable, such as UTF-16/UTF-32), and dual-lane AI routing; companion `01_UNSPLIT_SYMBOLS.md` for unsplit Python files; and prefixless readable split folders `<slug>/` containing lean `A2-Scope` `index.md` with lossless nested symbol visibility and non-executable `<NN>_L<start>-<end><ext>.txt` slices) plus a self-describing root pointer at `AI_CODE_SLICES.md` (opt out with `--no-root-pointer` or the Repository tab checkbox). By default, AI-Only mode writes zero Riri-generated JSON manifests inside the repository and tracks local ownership in an external per-user ledger (`%LOCALAPPDATA%\RiriSplitter\ledgers\` on Windows, `$XDG_STATE_HOME/riri-splitter/ledgers/` or `~/.local/state/riri-splitter/ledgers/` on POSIX). Pass `--full-integrity` (or enable **Full Integrity (in-repo JSON)**) when portable cross-machine `Verify` or per-pack `Join` manifests are needed. `--map-hashes` expands map digests to 64 hex. Full raw-byte integrity digests remain in `handoff-manifest.json` / `1_MANIFEST.json` when Full Integrity (`--full-integrity`) is enabled.

Repository Mode is available for folder sources only. A detected Git repository is a **suggestion**, never an automatic mode switch: enable the Repository Mode checkbox explicitly after reviewing the displayed repository root, scan scope, and handoff root. A nested folder remains the scan scope unless you choose **Use repository root**. Unowned destination collisions fail closed by default (`--on-collision=fail`), or can allocate bounded siblings (`ai-code-slices-2..9` / `AI_CODE_SLICES_2.md..9.md`) via `--on-collision=sibling` with isolated exact-path Clean. Verify, Join, and Clean also preserve compatibility with existing legacy v2.1 (`01_<slug>/`), v2.0 (`ai-audit/` + `README_riri.md`), and v1.0/v1.1 (`riri-ai-handoff/`) trees. Use **Copy AGENTS.md Pointer**, **Copy AI Audit Prompt**, or **Copy README.md Banner** in the Repository tab to copy ready-to-use AI routing snippets without modifying any repository files, or opt in to **Doc banner** (`--inject-doc-banner {readme,agents,both}`) with explicit confirmation to maintain self-verifying banners in existing root `README.md` / `AGENTS.md` files (stripped surgically in-place during Clean, never moved to Recycle Bin).

After publication, inspect the generated files and `git status` yourself. Stage and commit only the handoff files you intentionally reviewed. Riri never runs Git commit or staging commands. The **6 · Default** preset turns Repository Mode off for the working session and restores `ai-code-slices` and safe defaults without changing saved Project 1–5 profiles (legacy `riri-ai-handoff` and `ai-audit` defaults auto-migrate to `ai-code-slices` while custom paths are preserved).

Repository Mode respects source `.gitignore` rules by default and excludes the user-configured **Ignore folders** (default: docs, tests, backups) from the handoff. **Include untracked files** is off by default; bypassing `.gitignore` requires both `--no-gitignore` and `--include-untracked` and displays a warning. Riri continues to enforce handoff visibility (including `AI_CODE_SLICES.md`), built-in safety exclusions, anti-self-ingestion, sensitive-path filtering, and user ignore patterns.

**Clean Output** previews all eligible Riri-owned targets before confirmation. The default cleanup destination is the OS Recycle Bin; if the operation is unavailable or unsafe, cleanup fails closed rather than silently falling back to permanent deletion.

## Documentation

- **[Getting started](docs/user/GETTING_STARTED.md):** human-oriented setup and task walkthrough.
- **[CI mirror branch recipe](docs/user/CI_MIRROR_BRANCH.md):** publish fresh AI slices to a separate GitHub Actions mirror branch.
- **[Technical specification](docs/technical/SPECIFICATION.md):** behavior, output formats, constraints, and architecture.
- **[AI contributor instructions](docs/ai/AGENTS.md):** repository rules for coding agents, not a user tutorial.
- **[Historical archive](archive/README.md):** pre-v4 launchers, feedback, research notes, and original reference images retained for comparison.

## Safety note

Source files are read-only. Riri writes to the selected output location. Sensitive filenames and common credential directories are excluded by default, but this is a path-based safeguard rather than a complete secret scanner. Review generated output before sharing it.
