# Riri Splitter v4

> **For every AI contributor:** begin with [docs/AI_HANDOFF.md](docs/AI_HANDOFF.md). Then read [V1 vs V4 Output Research](docs/V1_V4_OUTPUT_RESEARCH.md) and execute the checked sequence in [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md). These documents are the repository's handoff and source of truth; do not depend on chat history.

Riri turns large source files and project folders into structure-aware parts for AI-assisted development. The application version uses `x.y.z` format. The first PR merged under the patch policy advances `4.0.0` to `4.0.1`; each later merged PR advances patch once.

## Launch and navigation

- GUI: double-click `run_gui.bat`.
- CLI: double-click `run_cli.bat` for the interactive workflow, or pass command-line options.
- GUI startup: drag exactly one source file or one project folder onto `run_gui.bat`. While the GUI is open, drop exactly one file or folder anywhere inside its window.
- The source status indicator shows file mode or folder mode, including recursive/top-level and extension-filter status. Multiple simultaneous items are rejected.
- Every actionable GUI control and primary action button has a tooltip describing its effect and relevant safety considerations.

## Source scan options

Folder sources expose **Include subfolders** and **Target extensions** beside the Source field. Both are disabled for a single-file source.

- **Include subfolders** on: scan nested folders. Off: scan only the selected folder's top level.
- **Target extensions** on: use the comma-separated extension field. Leave the field blank to use Riri's supported default extensions.
- **Target extensions** off: include every non-binary file, subject to sensitive-file, ignored-path, and maximum-file-size safety checks.

## Output destination

The Output field selects the destination parent. **Use subfolder** appends the named folder (default `part`); when unchecked, Riri writes directly into the selected Output folder. Turning it off does not disable Split. For a single-file source, direct output beside that file is supported; folder scans still require an output folder separate from the source folder. **Open Folder** opens the effective output folder, or its selected parent before the subfolder has been created. Paths are normalized to the host operating system's native separator.

## Choose the generated context level

The profile-persisted checkbox **Generate extended AI context (V4)** controls optional AI guidance artifacts. It does not change the splitting engine, byte integrity, SHA-256 verification, or availability of Verify/Join/Clean.

### Off — compact V1-style index

For one source file, the output root contains its ownership marker and one per-source `.parts` directory. With **Use subfolder** enabled, this example is under `output/part/`; with it disabled, it is directly under `output/`:

~~~text
output/
├── .ai-code-splitter-root.json
└── misora.py.parts/
    ├── misora_part_001_....py
    ├── misora_part_002_....py
    └── INDEX.md
~~~

For a folder scan with more than one candidate source file, the per-source directories are grouped under `subpart/`. The project-level index stays at the output root and lists paths into that group:

~~~text
output/
├── .ai-code-splitter-root.json
├── INDEX.md
└── subpart/
    ├── alpha.py.parts/
    │   └── INDEX.md
    └── nested/
        └── beta.py.parts/
            └── INDEX.md
~~~

There are only two index levels: each `.parts/INDEX.md` is the important source/part map; the output-root `INDEX.md` is a project overview for multi-file folder scans. The `subpart` container itself has no third index.

`INDEX.md` contains source and per-part full SHA-256 hashes, original line ranges, line counts, bytes, and estimated tokens. A bounded machine-readable integrity block is embedded inside the Markdown index so Verify, Join, caching, stale-output checks, force refresh, and safe Clean continue to work without a separate `manifest.json`.

Compact mode does not create per-part `.context.md` sidecars, `manifest.json`, or `README_AI.md`. The root `.ai-code-splitter-root.json` is retained so Clean Output can verify that the selected output root belongs to Riri. Riri no longer creates a `.gitignore`; that file only tells Git to ignore generated output and is not required by splitting, Verify, Join, or Clean. A project-level `INDEX.md` is created only for folder scans with multiple candidate files; a single-file run does not create a redundant root index.

### On — extended V4 context pack

Each `.parts` directory contains the byte-exact source part files, one `.context.md` sidecar per part, `manifest.json`, its own `INDEX.md`, and `README_AI.md`. In a multi-file folder scan, these directories sit under `subpart/`; the separate project overview stays at the output root. The sidecars provide structural breadcrumbs and read-only neighboring context; the manifest supports integrity and maintenance operations.

Existing profiles that predate this checkbox default to Extended V4 mode to preserve their previous behavior.

## Quick Estimate: file and per-part budgets

Quick Estimate runs in the background and shows:

- Supported files, files expected to split, total estimated parts, estimated tokens, approximate output size, and a runtime range.
- Per file, the independent minimum part count imposed by **Lines**, **Size**, and **Tokens**, plus the dimension(s) that drive the overall count.
- A projected row for each part: estimated original line span, line count, bytes, tokens, highest budget utilization, and limiting dimension.
- Whether the file remains whole, is expected to split, or has an exact-part request that is below the minimum implied by the configured budgets.

Estimates use a sample of up to 64 KiB per file. Larger files scale sampled line and token counts by file-size ratio. These values are heuristics, not exact model-tokenizer results. Per-part rows are balanced planning projections; the actual AST/semantic partitioner can move boundaries. The estimate table is capped at 500 rows and reports how many additional rows are omitted.

## Project profiles

The GUI provides five independent project profiles. Each stores its own profile name, source and output paths, output-subfolder setting, folder-scan controls, split strategy, exact part count, line/byte/token budgets, thresholds, context lines, maximum file size, encoding, extensions, ignore patterns, sensitive-file option, force-refresh option, and output mode.

Switching profiles preserves the current slot and loads the selected slot. Use **Save Profile** to persist the active slot immediately. Profiles are stored in the user configuration directory, outside the source project.

## Split strategy and actions

- **Maximum budgets** selects the minimum number of parts required to satisfy the line, byte, and estimated-token budgets.
- **Exact parts per file** requests a specified number of parts for each eligible source file. Exact counts below the budget-imposed minimum are infeasible; Quick Estimate warns before splitting.

The dashboard provides **Estimate**, **Dry Run**, **Split Now**, **Verify Parts**, **Join Parts**, and **Clean Output**. Clean removes only unchanged, verifiably Riri-owned generated part directories. Modified parts, edited indexes, extra user files, and unowned directories are preserved. Force refresh stages new output and keeps a backup when the existing generated directory contains user changes.

## CLI examples

~~~bat
run_cli.bat split "D:\Project" -o "D:\ProjectOutput" --max-lines 600 --max-bytes 65536 --max-tokens 9000
run_cli.bat split "D:\Project" -o "D:\ProjectOutput" --compact-output
run_cli.bat split "D:\Project" --parts 4 --dry-run
run_cli.bat verify "D:\ProjectOutput\main.parts"
run_cli.bat join "D:\ProjectOutput\main.parts" -o "D:\Temp\main_restored.py"
run_cli.bat clean "D:\ProjectOutput"
~~~

Run `run_cli.bat --help` for the complete command list and options. The CLI reports the canonical application version using `--version`.

## Requirements and safety

- Windows 10 or Windows 11.
- Python 3.10 or newer.
- Tkinter for the GUI (normally included with the Windows Python installer).
- No third-party runtime packages.

Source files are read-only. Generated files are written to the separate output root. Source part files contain original source bytes; context files and metadata are separate. Both output modes retain SHA-256 checks and byte-exact reconstruction.

Sensitive filenames are excluded by default. Enabling **Include sensitive filenames** may copy API keys, tokens, passwords, or other secrets into generated output. Review source candidates and results before sharing or committing them.

## Version increment workflow

The repository's patch version is incremented once when GitHub confirms a PR targeting `main` has been merged. Commits, pushes, draft changes, closed-but-unmerged PRs, and CI runs do not increment patch. The workflow records each merged PR in `.github/version-bumps.log` so duplicate delivery cannot bump twice.

The workflow uses `GITHUB_TOKEN` with `contents: write`. Repository Actions settings must permit workflow write access, and branch protection/rulesets on `main` must permit the bot commit; otherwise the workflow fails and must be adjusted by a repository administrator.
