# Technical Specification

## Product and runtime

Riri Splitter is a Windows desktop and command-line utility for turning one source file or project folder into structure-aware, AI-navigable parts. Runtime support is Windows 10/11 and Python 3.10 or newer. The application uses the Python standard library; Tkinter is required for the GUI. Source data is read-only.

## Repository and module architecture

- `src/riri_splitter/bootstrap.py`: minimal GUI startup and first-window paint.
- `src/riri_splitter/gui.py`: Tkinter dashboard, user interaction, and background task orchestration.
- `src/riri_splitter/engine.py`: scanning, parsing, partitioning, output generation, Verify/Join/Clean, and CLI commands.
- `src/riri_splitter/estimator.py`: sample-based Estimate calculations.
- `src/riri_splitter/dnd.py`: Windows Explorer file-drop integration and source-kind probing.
- `src/riri_splitter/profiles.py`: five profile slots and persistence.
- `src/riri_splitter/paths.py`: path normalization and output folder validation.
- `src/riri_splitter/log.py`: timestamp formatting shared by GUI and engine.
- `src/riri_splitter/extensions.py`: lightweight supported-extension list.
- `src/riri_splitter/version.py`: canonical application version.
- Root-level `run_gui.vbs`, `run_gui.bat`, and `run_cli.bat`: Windows launchers. `Create Riri Shortcut.vbs` creates a desktop `.lnk` that uses `Riri.ico`; `Riri.png` is the original GUI image asset. `tests/`: automated tests. `.github/workflows/`: CI and post-merge version automation.

The package initializer must stay lightweight. Runtime modules import each other using package-relative imports. GUI engine operations run as `python -m riri_splitter.engine`; launcher scripts set `PYTHONPATH` to the repository's `src` directory.

## Startup sequence

1. The GUI launcher starts `pythonw -m riri_splitter.bootstrap`.
2. Bootstrap loads the root-level `Riri.png` into a retained Tk `PhotoImage`, applies it with `iconphoto`, then creates a minimal loading surface. It enters `mainloop()` before importing the full dashboard module.
3. After the initial event/paint opportunity, bootstrap mounts the dashboard on the same root window.
4. The dashboard creates its workspace shell, then constructs project controls, settings/profile state, and Estimate/Log views across separate Tk callbacks.
5. Windows drag-and-drop setup and any launcher-provided source selection are deferred until after the dashboard is available.

The initial window and the fully ready workspace are separate milestones. Startup timing in the activity log measures the time from bootstrap entry until the workspace is ready. Do not claim a fixed startup duration from CI: cold-start and first-paint measurements must be collected on a real Windows desktop.

## Source selection and scanning

A source is one regular file or one project directory. Folder scans can be recursive or top-level only and can be filtered by an extension allowlist. Ignore patterns, built-in ignored directories, sensitive-path filtering, binary detection, and the configured maximum source file size constrain the scan. Special files such as pipes, sockets, and devices are not regular source files and are excluded.

The default behavior excludes common credential names and credential directories. The opt-in sensitive-file setting can include them; it is not a secret scanner and does not inspect every possible credential format. Treat generated output as potentially sensitive when that option is enabled.

## Partitioning and encoding

The engine detects the source encoding or honors an explicit encoding selection. It retains the original source bytes when writing source parts. Parsing and symbol extraction are used to prefer meaningful structural boundaries when supported; fallback boundaries are available for formats or syntax that cannot be parsed structurally.

The three per-part constraints are independent:

- **Lines:** configured normal physical-line target. Maximum-budget mode may preserve a complete structure up to the documented 10% structural allowance.
- **Size:** maximum encoded bytes per part; a hard ceiling.
- **Tokens:** maximum rough estimated tokens per part; a hard ceiling and not a model-specific tokenizer guarantee.

Maximum-budget mode finds a practical part count subject to all active budgets. For sources with at least 12,000 split atoms it uses a bounded dynamic-programming candidate set (at most 80 candidate starts per end position) to keep planning work predictable; this can change the globally optimal cost, but every emitted part still passes the same byte/token limits and structural-line allowance. Exact-parts mode requests the selected count for each eligible file and keeps budgets strict; infeasible requests are reported. A structural unit larger than the hard size/token ceilings may span multiple parts.

## Estimate model

Estimate samples up to 64 KiB per candidate file. Small files may be read in full; large-file line and token totals are scaled from the sample relative to file size. The result reports its sampling basis and an approximate runtime range. Part rows are balanced projections, not the final parser/partitioner boundaries. Estimated token counts are lexical heuristics and must always be labelled approximate.

## Output contract

The selected Output is an effective parent directory. For every eligible source file, Riri creates a per-source directory named `<source-stem>_part`. Multi-file scans may group those directories under `subpart/`; the independent Use subfolder option can add a container such as `part/` above the result layout. Existing unrelated files and folders are never cleared to make room for output. If a per-source destination is occupied by a foreign folder or a modified previous result, Riri preserves it and selects a free numbered sibling (for example, `module_2_part`). A matching, intact result can still be reused from cache when it remains at a Riri-generated name. If a user renames a generated folder to a noncanonical name (for example, `misora_part2`), Riri preserves it as a separate prior result but does not adopt it as the next destination; when the canonical `misora_part` path is free, a new folder with that name is created.

The output root contains an ownership marker used by safe cleanup. A multi-file scan creates a project navigation index named `0_INDEX_<project>.md` in the effective output root. Every per-source directory contains its own `0_INDEX_<source>.md`, `3_SYMBOL_CATALOG.md`, machine manifest, and exact-byte source parts. The index filename sorts before the machine manifest, optional AI guide, symbol catalog, and source parts. The `subpart/` container itself has no third index.

Source part names begin with `P` and carry the original line range, for example `P01L1-60_module.py`. The numeric width follows the total part count: one digit for 1–9 parts, two for 10–99, three for 100–999, and so on. In extended-context mode, each Markdown sidecar uses the exact same basename as its paired non-Markdown source part and changes only the extension, for example `P01L1-60_module.md`. When the source part is itself Markdown, the sidecar instead appends `.context.md` to the complete part filename (for example `P01L1-60_notes.md.context.md`) to avoid overwriting the source part. AI instructions must use the exact context filename linked by the index, never infer a suffix.

### Compact mode (default for new profiles)

Compact mode keeps the AI-facing entry point small. Each per-source directory contains `0_INDEX_<source>.md`, `3_SYMBOL_CATALOG.md`, `1_MANIFEST.json`, and exact-byte source parts. The index contains source identity, part boundaries, parser status, warnings, and links to the full searchable symbol/cross-part catalog. The manifest is machine-only integrity data and must not be loaded into routine AI prompts. Compact mode does not create `2_README_AI.md` or per-part context notes.

### Extended context mode

Extended mode adds `2_README_AI.md` and one context sidecar beside each source part; it uses the same basename as the paired part with the extension changed to `.md`, except Markdown source parts use `.context.md`. The `1_MANIFEST.json` remains machine-only metadata in both output modes. The index and manifest sort before the optional AI guide, symbol catalog, context notes, and source parts.

### AI navigation format

New outputs use index format 3. The compact per-source index deliberately excludes the full symbol list; `3_SYMBOL_CATALOG.md` contains all indexed class/function declarations and a dedicated Cross-part symbols section with links to each affected source part. The index remains the first-pass entry point, while the catalog is read on demand for symbol lookup. Verify, Join, cache validation, and safe Clean validate the catalog as a Riri-owned generated artifact. Legacy index formats remain readable and verifiable.

The optional generated `.gitignore` is a Git convenience only. It must not overwrite an existing `.gitignore`.

## Actions and integrity

- **Estimate:** read metadata/sample data and compute planning projections; no generated output.
- **Dry Run:** optional CLI preflight that applies scan filters and reports candidate files and output placement without publishing parts. It is useful before large or filter-sensitive batches, but is not required for everyday use and does not replace Estimate.
- **Split Now:** use manifest identity to find prior results even after a folder rename, but reuse and prompt for replacement only when a folder still has a Riri-generated destination name (`<stem>_part`, `<stem>_2_part`, and so on). A user-renamed folder is preserved and reported; it does not take over the canonical destination or block creation of that destination when free. When active Riri-named outputs are found, the GUI offers **Purge**, **Cancel**, and **Check Integrity**. Purge first moves matched, manifest-verified active output folders to hidden same-volume staging names, then generates and verifies replacement output. Only after every selected source has produced a successful replacement are the staged contents permanently removed. If planning or writing fails, newly created replacement folders are rolled back and the previous folders are restored; interrupted staging folders are excluded from future source scans. Unrelated or user-renamed folders are never purged by this action. Cancel leaves everything untouched. Check Integrity prefers active Riri-named output, and can fall back to manifest identity when only renamed results exist; it reconstructs the parts and compares their bytes and SHA-256 directly with the selected monolith source without splitting or changing output.
- **Verify Parts:** validate source/part digests, metadata, and reconstructability.
- **Join Parts:** concatenate ordered parts to reconstruct the source; modified parts are rejected unless an explicit override is selected.
- **Clean Output:** remove only unchanged, verifiably Riri-owned generated part directories and refresh backups. Modified files, extra files, and unowned directories are retained unless the explicit `--delete-modified` option is used.

Both output modes preserve byte-exact source parts and SHA-256 integrity. Machine metadata is size-bounded; reconstructed source output is subject to the engine's safety cap. Force refresh stages replacement output and preserves a backup when existing generated content has user modifications. Clean recognizes these preserved backups, keeps manual edits by default, and removes them only when `--delete-modified` is explicitly selected.


### Split exit status

A Split run returns a nonzero exit status for scan errors, file-processing errors, or when every scanned candidate is skipped and no source file is split, reused from cache, or kept. Skips remain non-fatal in a mixed scan when at least one eligible file is processed; they are reported in the per-file status and run summary.

## Profiles and configuration

The GUI provides five independent profiles. Profiles are persisted outside the source project in the user's configuration directory. Each profile stores source/output paths, scan filters, split strategy and budgets, encoding, ignore rules, safety options, grouping, output mode, and context settings. A missing profile store is a normal first-run condition. Existing unreadable, malformed, or unsupported profile data must not be silently replaced by defaults.

## Logging and reporting

Activity records use local timezone-aware timestamps. Split reporting identifies processing phases and elapsed durations, reports generated artifact names and byte sizes, and separates source-part estimates, AI-facing Markdown, and machine-only metadata. AI navigation cost is a heuristic symbol-lookup simulation, not a provider billing prediction. A generated result should distinguish one-time source listings from subsequent per-file progress to avoid repeating long absolute paths.

## CLI

The CLI module is `riri_splitter.cli`; engine subcommands are `split`, `verify`, `join`, and `clean`. The Windows launcher is the root-level `run_cli.bat`. Use `--help` for authoritative command options and `--version` for the application version.

## Verification

CI runs `python -m compileall -q src/riri_splitter tests` and `python -m unittest discover -s tests -v` on Windows and Linux across supported Python versions. CI does not substitute for interactive Windows checks of Tk rendering, first paint, Explorer drop behavior, or cold-start timing.
