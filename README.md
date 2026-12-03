# Riri Splitter v4

> **For every AI contributor:** begin with [docs/AI_HANDOFF.md](docs/AI_HANDOFF.md). Then read [V1 vs V4 Output Research](docs/V1_V4_OUTPUT_RESEARCH.md), [Feedback_v4 Review](docs/FEEDBACK_V4_REVIEW.md), and execute the checked sequence in [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md). These documents are the repository's handoff and source of truth; do not depend on chat history.

Riri turns large source files and project folders into structure-aware parts for AI-assisted development. The application version uses `x.y.z` format. The initial v4 PR advanced `4.0.0` to `4.0.1`; each subsequent merged PR advances the patch once.

## Launch and navigation

- GUI: double-click `run_gui.bat`.
- CLI: double-click `run_cli.bat` for the interactive workflow, or pass command-line options.
- GUI startup: drag exactly one source file or one project folder onto `run_gui.bat`. While the GUI is open, drop exactly one file or folder anywhere inside its window.
- The source mode and file/folder count are shown inline beside **Source**. **Subfolders** and **Extensions** remain explicit scan controls, with full explanations in tooltips. Multiple simultaneous drop items are rejected.
- Every actionable GUI control and primary action button has a tooltip describing its effect and relevant safety considerations. Secondary path/profile controls use compact Unicode/emoji icons (file, folder, output, open, save); the six primary actions remain text-only.
- The GUI opens as a compact `940×600` window (minimum `820×540`) rather than maximizing. Its main tabs are **Project**, **Estimate**, and **Log**. All project/profile, folder, Split/Options, and action controls live in Project. Clicking **Estimate** opens the Estimate tab; Dry Run, Split Now, Verify Parts, Join Parts, and Clean Output open Log when they start. Projects uses two rows; Project Folders shows source mode/count inline, with shorter **Subfolders** and **Extensions** labels. Exact part count sits beside its strategy. Numeric fields use compact fixed widths rather than stretching across the workspace.
- Configuration is separated into **Split** and **Options** tabs. Split keeps the strategy, part budgets, thresholds, and context-line settings together; Options has its own full-width workspace for scanning, safety, and output preferences.

## Source scan options

Folder sources expose **Subfolders** and **Extensions** beside the Source field. Both are disabled for a single-file source. The editable Extensions field is prefilled from the engine's complete supported-extension list when a new or older saved profile has no custom list; custom per-profile lists are preserved.

- **Include subfolders** on: scan nested folders. Off: scan only the selected folder's top level.
- **Target extensions** on: use the comma-separated extension field. Leave the field blank to use Riri's supported default extensions.
- **Target extensions** off: include every non-binary file, subject to sensitive-file, ignored-path, and maximum-file-size safety checks.

## Output destination

The Output field selects the **parent directory** for generated results. For each eligible source file, Riri creates a separate folder named from the source stem plus `_part`, without copying the source extension into the folder name. For example:

```text
Source : D:\\Project\\Monolit.py
Output : D:\\Project\\

Result : D:\\Project\\Monolit_part\\
```

The source chunks inside that folder retain the original source extension (for example, `.py`); the directory itself has no extension-like suffix. **Use subfolder** optionally adds the named container (default `part`) before the per-source folders. When unchecked, per-source `*_part/` folders are written directly under the selected Output parent. Turning it off does not disable Split.

The same Output-parent rule applies to a single file and a folder scan. The selected Output may be the source folder itself, its parent, or another existing directory. Riri skips its verified generated `*_part/` folders and its own root metadata during later scans, so output placement does not depend on whether the source is a file or folder. **Open Folder** opens the effective Output parent, or the selected parent before an optional container has been created. Paths are normalized to the host operating system's native separator.

Two independent options control multi-file folder output:
- **Group multi-file results in subpart** (default on): folder scans with more than one candidate file place each source's `*_part/` directory beneath `subpart/`. Turn it off to place those directories directly beneath the effective Output parent. This does not change the separate **Use subfolder** option.
- **Create optional .gitignore** (default off): create a `.gitignore` containing `*_part/` and a legacy `*.parts/` rule so Git ignores current and older Riri result folders. This is only a Git convenience, not required by Riri. An existing `.gitignore` is always preserved and never overwritten.

## Choose the generated context level

The profile-persisted checkbox **Generate extended AI context (V4)** controls optional AI guidance artifacts. It does not change the splitting engine, byte integrity, SHA-256 verification, or availability of Verify/Join/Clean.

### Off — compact V1-style index

For one source file, the output parent contains its ownership marker and one per-source `<source-stem>_part/` directory. With **Use subfolder** enabled, this example is under `output/part/`; with it disabled, it is directly under `output/`:

~~~text
output/
├── .ai-code-splitter-root.json
└── misora_part/
    ├── misora_part_001_....py
    ├── misora_part_002_....py
    ├── INDEX.md
    └── .riri-integrity.json
~~~

For a folder scan with more than one candidate source file, the per-source `*_part/` directories are grouped under `subpart/` when **Group multi-file results in subpart** is on. When it is off, the same directories are placed directly beneath the effective output parent. In both cases, the project-level index stays at the output parent and lists the actual relative paths:

~~~text
output/
├── .ai-code-splitter-root.json
├── INDEX.md
└── subpart/
    ├── alpha_part/
    │   ├── INDEX.md
    │   └── .riri-integrity.json
    └── nested/
        └── beta_part/
            ├── INDEX.md
            └── .riri-integrity.json
~~~

There are only two index levels: each `*_part/INDEX.md` is the important source/part map; the output-root `INDEX.md` is a project overview for multi-file folder scans. The `subpart` container itself has no third index. Legacy `*.parts/` outputs remain recognizable to Verify/Join/Clean; new splits use `*_part/`.

`INDEX.md` is the AI-facing navigation document. It contains source/part names, original line ranges, line/byte/token estimates, a compact searchable symbol map, and cross-part links. Full SHA-256 values and byte-exact reconstruction records stay in the machine-only `.riri-integrity.json`, which supports Verify, Join, caching, stale-output checks, force refresh, and safe Clean. The hash payload is kept out of Markdown to avoid spending AI context on repeated integrity strings.

Compact mode does not create per-part `.context.md` sidecars, `manifest.json`, or `README_AI.md`. Each generated source part folder contains its source parts, `INDEX.md`, and `.riri-integrity.json`. The root `.ai-code-splitter-root.json` is retained so Clean Output can verify that the selected output root belongs to Riri. The optional `.gitignore` setting is independent of the output mode and is off by default. A project-level `INDEX.md` is created only for folder scans with multiple candidate files; a single-file run does not create a redundant root index. The per-source compact index includes a searchable class/function map and a cross-part symbol map.

### On — extended V4 context pack

Each `*_part` directory contains the source part files, `manifest.json`, its own `INDEX.md`, a short `README_AI.md`, and one `.context.md` note per part. The context-line setting controls the neighboring-line excerpt in each note; zero disables those excerpts but does not disable the notes themselves. The index includes a compact symbol map and cross-part links. The manifest is a machine record for full source/part hashes, byte ranges, parser status, configuration signature, and Verify/Join/cache/Clean; it is not a reading guide and should not be loaded into an AI prompt. The README_AI file gives a small navigation reminder. Read a context sidecar only when a scope boundary or local context is relevant. In a multi-file scan, the `subpart/` container is controlled by the separate grouping checkbox.

New profiles now default to Compact output with zero neighboring context lines. The normal AI reading path is: project `INDEX.md` (folder scans only) → per-source `INDEX.md` → only the relevant source part(s). Do not load `.riri-integrity.json` or Extended `manifest.json` for routine AI analysis; these are Riri machine data. Context sidecars and `README_AI.md` are optional and should be opened only when a specific boundary or scope question needs them. Existing profiles with an explicitly saved Extended/Compact choice and context-line value retain those settings.

## Quick Estimate: file and per-part budgets

Quick Estimate runs in the background and shows:

- Supported files, files expected to split, estimated part-count range (including an explicit `±` spread), estimated tokens, approximate output size, and a runtime range.
- Per file, strict and tolerant minimum part counts for **Lines**, plus hard minimums for **Size** and **Tokens**, and the dimension(s) that drive the overall count.
- A projected row for each conservative upper-range part: estimated original line span, line count, bytes, tokens, highest budget utilization, and limiting dimension.
- Whether the file remains whole, is expected to split, or has an exact-part request that is below the minimum implied by the configured budgets.

**Maximum budgets** uses the configured line count as the normal target. It may keep a complete structural unit intact up to **+10% lines** (for example, 600 → 660) when the split can begin/end at structural boundaries. Byte and token limits remain hard caps. The calculator reports a range from the strict line-budget count to the best-case structural-tolerance count, for example `37–41 parts (±2)`. This is a structural scenario range, not a statistical confidence interval; the actual AST boundaries determine which end is closer. **Exact parts** keeps all configured budgets strict and does not use the tolerance.

Estimates use a sample of up to 64 KiB per file. Larger files scale sampled line and token counts by file-size ratio. These values are heuristics, not exact model-tokenizer results. Per-part rows use the conservative upper count and are balanced planning projections; the actual AST/semantic partitioner can move boundaries. The estimate table is capped at 500 rows and reports how many additional rows are omitted.

## Project profiles

### Split log and AI reading-cost report

Split activity events use local timezone-aware timestamps and identify each phase (scan, decode, parse, atomize, partition, write, verify, publish), phase duration, per-file duration, and total run duration. The final report inventories every generated artifact with its path and actual byte size, totals the output footprint, and separates source-part token estimates from AI-facing Markdown and machine-only integrity files.

The AI navigation simulation is a heuristic for a single symbol lookup: project index (when present) → per-source index → the part or parts mapped to that symbol. It reports a minimum/average/maximum across the symbols found in the index and compares that average with the estimated token count for reading the entire unsplit source. Optional context sidecars and README_AI costs are shown separately. It does not assume imports, callers, or external dependencies are already loaded, and it is not a billing/tokenizer guarantee. The inventory also reports the cost of reading every generated part and all AI-facing Markdown so users can see the deliberately expensive “read everything” path.
The GUI provides five independent project profiles. Each stores its own profile name, source and output paths, output-subfolder setting, folder-scan controls, whether multi-file results use `subpart/`, optional `.gitignore` generation, split strategy, exact part count, line/byte/token budgets, thresholds, context lines, maximum file size, encoding, extensions, ignore patterns, sensitive-file option, force-refresh option, and output mode.

Switching profiles preserves the current slot and loads the selected slot. Use **Save Profile** to persist the active slot immediately. Profiles are stored in the user configuration directory, outside the source project.

## Split strategy and actions

- **Maximum budgets** seeks the smallest practical part count using the configured line target, with up to +10% allowed only to preserve a complete structural span. Byte and estimated-token budgets remain hard limits.
- **Exact parts per file** requests a specified number of parts for each eligible source file and keeps all three configured budgets strict. Exact counts below the strict budget-imposed minimum are infeasible; Quick Estimate warns before splitting.

The dashboard provides **Estimate**, **Dry Run**, **Split Now**, **Verify Parts**, **Join Parts**, and **Clean Output**. Clean removes only unchanged, verifiably Riri-owned generated part directories. Modified parts, edited indexes, extra user files, and unowned directories are preserved. Force refresh stages new output and keeps a backup when the existing generated directory contains user changes.

## CLI examples

~~~bat
run_cli.bat split "D:\Project" -o "D:\ProjectOutput" --max-lines 600 --max-bytes 65536 --max-tokens 9000
run_cli.bat split "D:\Project" -o "D:\ProjectOutput" --compact-output --no-subpart
run_cli.bat split "D:\Project" -o "D:\ProjectOutput" --create-gitignore
run_cli.bat split "D:\Project" --parts 4 --dry-run
run_cli.bat verify "D:\ProjectOutput\main_part"
run_cli.bat join "D:\ProjectOutput\main_part" -o "D:\Temp\main_restored.py"
run_cli.bat clean "D:\ProjectOutput"
~~~

Run `run_cli.bat --help` for the complete command list and options. The CLI reports the canonical application version using `--version`.

## Requirements and safety

- Windows 10 or Windows 11.
- Python 3.10 or newer.
- Tkinter for the GUI (normally included with the Windows Python installer).
- No third-party runtime packages.

Source files are read-only. Generated files are written to the separate output root. Source part files contain original source bytes; context files and metadata are separate. Both output modes retain SHA-256 checks and byte-exact reconstruction. Verify and Join hash source parts incrementally; manifests are size-bounded and reconstructed source packs are capped at 4 GiB.

Sensitive filenames and common credential-store directories (including `.docker`, `.aws`, `.azure`, `.kube`, `.ssh`, and `.gnupg`) are excluded by default. This is a path-based safety heuristic, not a complete secret scanner. Enabling **Include sensitive filenames** may copy API keys, tokens, passwords, or other secrets into generated output. Review source candidates and results before sharing or committing them.

### Git line-ending note

Local Split/Verify/Join checks the exact bytes read from the source working file. Git can subsequently normalize text files according to `.gitattributes`. In the supplied V4 reference output, the manifest was generated from a CRLF working copy, while the Reference repository's `.gitattributes` normalizes tracked `.py` files to LF. GitHub therefore stores the source and part blobs with fewer bytes than the CRLF hashes in the generated manifest. A clone of that committed artifact may fail byte-exact Verify/Join even though the source text looks unchanged. For a version-controlled reference pack, split from the same canonical line-ending representation used by Git (LF in that Reference repository), and verify again after staging/checkout. Do not hand-edit published hashes to hide a line-ending mismatch.

## Version increment workflow

The repository's patch version is incremented once when GitHub confirms a PR targeting `main` has been merged. Commits, pushes, draft changes, closed-but-unmerged PRs, and CI runs do not increment patch. The workflow records each merged PR in `.github/version-bumps.log` so duplicate delivery cannot bump twice.

The workflow uses `GITHUB_TOKEN` with `contents: write`. Repository Actions settings must permit workflow write access, and branch protection/rulesets on `main` must permit the bot commit; otherwise the workflow fails and must be adjusted by a repository administrator.
