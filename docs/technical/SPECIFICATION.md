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

The output root contains an ownership marker used by safe cleanup. A multi-file scan creates a project navigation index named `0_INDEX_<project>.md` in the effective output root. Every per-source directory contains its own `0_INDEX_<source>.md`, `1_MANIFEST.json`, `3_SYMBOL_CATALOG.md`, and exact-byte source parts. Extended mode also adds `2_README_AI.md` and per-part context sidecars. The `subpart/` container itself has no third index.

Source part names begin with `P` and carry the original line range, for example `P01L1-60_module.py`. The numeric width follows the total part count: one digit for 1–9 parts, two for 10–99, three for 100–999, and so on. In extended-context mode, each Markdown sidecar uses the exact same basename as its paired non-Markdown source part and changes only the extension, for example `P01L1-60_module.md`. When the source part is itself Markdown, the sidecar instead appends `.context.md` to the complete part filename (for example `P01L1-60_notes.md.context.md`) to avoid overwriting the source part.

### Compact mode (default for new profiles)

Compact mode keeps the AI-facing entry point small. Each per-source directory contains `0_INDEX_<source>.md`, `1_MANIFEST.json`, `3_SYMBOL_CATALOG.md`, and exact-byte source parts. The index includes source identity, part boundaries, parser status, warnings, and a link to the catalog; it contains no full symbol table or embedded JSON. The manifest is machine-only integrity data and must not be loaded into routine AI prompts.

### Extended context mode

Extended mode adds `2_README_AI.md` and one context sidecar beside each source part; it uses the same basename as the paired part with the extension changed to `.md`, except Markdown source parts use `.context.md`. `1_MANIFEST.json` is always present as machine-only metadata in both output modes. The primary index links each context sidecar by its exact filename.

### AI navigation formats

New outputs use index format 3. The compact per-source index is O(parts), not O(symbols), and has no embedded JSON. `3_SYMBOL_CATALOG.md` contains the complete declaration map and clickable cross-part links. The catalog and external `1_MANIFEST.json` are required owned artifacts in compact and extended modes; Verify, Join, cache validation, refresh, and Clean validate them. Legacy v1 output (`INDEX.md`, `manifest.json`, `README_AI.md`, and `.riri-integrity.json`) and embedded v2 compact/extended output remain readable and verifiable.

The optional generated `.gitignore` is a Git convenience only. It must not overwrite an existing `.gitignore`.

## Actions and integrity

- **Estimate:** read metadata/sample data and compute planning projections; no generated output.
- **Dry Run:** optional CLI preflight that applies scan filters and reports candidate files and output placement without publishing parts. It is useful before large or filter-sensitive batches, but is not required for everyday use and does not replace Estimate.
- **Split Now:** use manifest identity to find prior results even after a folder rename, but reuse and prompt for replacement only when a folder still has a Riri-generated destination name (`<stem>_part`, `<stem>_2_part`, and so on). A user-renamed folder is preserved and reported; it does not take over the canonical destination or block creation of that destination when free. When active Riri-named outputs are found, the GUI offers **Purge**, **Cancel**, and **Check Integrity**. Purge first moves matched, manifest-verified active output folders to hidden same-volume staging names, then generates and verifies replacement output. Only after every selected source has produced a successful replacement are the staged contents permanently removed. If planning or writing fails, newly created replacement folders are rolled back and the previous folders are restored; interrupted staging folders are excluded from future source scans. Unrelated or user-renamed folders are never purged by this action. Cancel leaves everything untouched. Check Integrity prefers active Riri-named output, and can fall back to manifest identity when only renamed results exist; it reconstructs the parts and compares their bytes and SHA-256 directly with the selected monolith source without splitting or changing output.
- **Verify Parts:** validate source/part digests, metadata, and reconstructability.
- **Join Parts:** concatenate ordered parts to reconstruct the source; modified parts are rejected unless an explicit override is selected.
- **Clean Output:** construct and display the complete ownership-verified cleanup plan before confirmation. By default, eligible Riri-owned outputs are moved to the operating system Recycle Bin; an unavailable or unsafe Recycle Bin operation fails closed and never silently falls back to permanent deletion. Modified files, extra files, and unowned directories are preserved.

Both output modes preserve byte-exact source parts and SHA-256 integrity. Machine metadata is size-bounded; reconstructed source output is subject to the engine's safety cap. Force refresh stages replacement output and preserves a backup when existing generated content has user modifications. Clean recognizes these preserved backups, keeps manual edits by default, and removes them only when `--delete-modified` is explicitly selected.


### Split exit status

A Split run returns a nonzero exit status for scan errors, file-processing errors, or when every scanned candidate is skipped and no source file is split, reused from cache, or kept. Skips remain non-fatal in a mixed scan when at least one eligible file is processed; they are reported in the per-file status and run summary.

## Repository Mode v1.1

Repository Mode is an explicit, directory-only pipeline that inventories a project and publishes one verified handoff beneath the validated repository root. Its scope is represented by three distinct paths:

- `repository_root`: the validated Git working-tree root, or the explicitly selected manual project root when no Git marker is found.
- `scan_scope`: the selected source directory; nested selections remain narrow by default. Promotion to `repository_root` requires the explicit GUI action or `--use-repo-root`.
- `handoff_root`: a validated repository-relative destination (default `riri-ai-handoff/`) resolved with path-component containment and reparse-point/collision checks.

GUI detection runs in the debounced source-probe worker, not the Tk event thread. Results are applied only when both the probe token and the raw lexical source selection still match. Repository detection is suggest-only: a detected Git root never enables Repository Mode automatically. A non-Git directory requires explicit manual-root selection and surfaces the limitation that Git tracking and global ignore state are unknown. File targets and invalid marker, bare repository, Git metadata interior, reparse-point, walk-limit, and invalid-path states block the mode.

Repository Mode persists `repo_mode`, `repo_handoff_dir`, `repo_respect_gitignore`, `repo_include_untracked`, the clearable `repo_ignore_patterns` list, and `repo_pack_manifest` (default `true`); repository root, scan scope, handoff root, root-promotion choice, and last-published location are transient. The GUI locks the ordinary output entry/picker, subfolder controls, `.gitignore` creation, extended context, multi-file subpart grouping, and Force refresh without mutating the underlying profile values. `6 · Default` resets the working Repository Mode toggle to off, the handoff folder to `riri-ai-handoff`, and `repo_pack_manifest` to `true`, while preserving saved Project 1–5 slots unless the user explicitly saves.

### Optional per-pack manifest and two-layer verification

Per-pack `1_MANIFEST.json` is optional in Repository Mode only (`--no-pack-manifest` on CLI; **Generate per-pack 1_MANIFEST.json** in the GUI `Repository` tab, default ON). Passing `--no-pack-manifest` without `--repo-mode` fails closed with exit code `2`. `handoff-manifest.json` and `.riri-handoff-marker.json` remain mandatory in all Repository Mode runs as the sole ownership ledger for Clean and replacement.

`handoff-manifest.json` keeps `schema_version: 1` and records `pack_manifests_included` at top level and `pack_manifest_included` on each split entry (legacy v1.0 manifests missing the flag default to `true`). Verification is strictly read-only and enforces two independent layers:

- **Layer A (Ledger):** strict JSON validation (rejecting duplicate keys, `NaN`/`Infinity`, and unknown `schema_version`), path validation (rejecting traversal, absolute paths, Windows ADS `:`, and case-insensitive duplicates), non-reparse and non-hardlink (`st_nlink <= 1`) enforcement, and exact byte-size + streaming SHA-256 verification of every owned artifact and directory set.
- **Layer B (Source reconstruction):** numeric `P01..Pnn` ordering (`>99` parts safe), contiguous `[0, end)` byte-range validation, pack directory set equality, and streaming concatenation compared against `source_sha256_raw` (plus optional `--check-stale` raw/LF verification).

Mode enforcement is strict in both directions: present mode with a missing `1_MANIFEST.json` fails with no fallback; omitted mode with a stray `1_MANIFEST.json` fails closed as a foreign file (`modified_or_extra`) and is never adopted or deleted. When per-pack manifests are included, per-pack verification also runs and cross-checks `1_MANIFEST.json` against global `files[]` records. `cmd_join` refuses manifest-free packs before creating any parent directory or output byte; ordinary `cmd_verify` on a manifest-free pack returns actionable guidance without a traceback. Permanent Clean removes `.riri-handoff-marker.json` last; Recycle Bin moves the verified root as one item with no permanent-delete fallback.

### AI discoverability, Markdown safety, and provenance

- **Shared Markdown code-span sanitizer:** `engine.py` and `repo_handoff.py` share one stdlib helper that keeps underscores literal (no `&#95;`), wraps paths/filenames/symbols in CommonMark N+1 backtick code spans, escapes `|` as `\|` inside GFM table cells, and neutralizes control, newline, and Unicode bidi-override characters in displayed Markdown only (exact strings remain in `handoff-manifest.json`).
- **Mode-aware `README_FOR_AI_AUDIT.md`:** bounded to `<100` lines and `<= 8,192` UTF-8 bytes (LF, no BOM), with the untrusted-data security boundary in the top lines, token-efficient 5-step reading order, explicit warning not to load manifests wholesale, and mode-aware `Join` guidance.
- **Compact overview and catalog:** `repository-overview.md` omits the 64-char Raw SHA-256 column (pointing tooling to `handoff-manifest.json`), reports active `Ignore folders` and split thresholds/budgets, and displays `Base Git HEAD (before committing this handoff)`, `Git ref` (`refs/...` or `detached`), and hardened read-only `Working tree dirty` (`--no-optional-locks`, `GIT_OPTIONAL_LOCKS=0`, zero Git config/index mutations). `3_SYMBOL_CATALOG.md` collapses only genuinely contiguous part runs (`[P02](...)–[P26](...)`) with both endpoints hyperlinked in strict numeric order. `0_INDEX_<source>.md` and `3_SYMBOL_CATALOG.md` in Repository Mode packs begin with a static 2-line provenance and untrusted-data header; `P...` source files never receive headers.
- **Zero-mutation discoverability helpers:** the GUI `Repository` tab offers clipboard-only **Copy AGENTS.md Pointer** (noting the handoff complements, rather than replaces, `AGENTS.md`/`PROJECT_STATE.md`) and **Copy AI Audit Prompt** buttons with a selectable-text dialog fallback on `TclError`. Successful CLI publication emits safe-quoted POSIX and Windows PowerShell/cmd verify snippets. `make_atoms()` guards against splitting oversized lines between `\r` and `\n`, and `_build_stage()` detects generation-time `stable_source_id` collisions (NFC/NFD casefolded) while preserving the 16-hex suffix.


Repository ignore behavior is fail-safe. Source `.gitignore` rules are applied by default; `--no-gitignore` is valid only with `--repo-mode --include-untracked`, and the same two-key rule is enforced by the inventory planner. User `--ignore` patterns are pruning exclusions; `!`-prefixed negation is rejected. With the bypass enabled, Git CLI and fallback scans skip only source `.gitignore` pruning and classify previously untracked files accordingly. The independent handoff visibility checks still evaluate root `.gitignore` rules and fail closed on an ignored handoff or malformed root ignore configuration. `.git`, `.hg`, `.svn`, built-in ignored directories, nested repositories, active/renamed Riri handoffs, interrupted stage/previous directories, reparse points, sensitive names/suffixes, and user exclusions remain enforced. Bypassed non-tracked small files receive the bounded secret-pattern warning scan. `RepositoryPlan` and `handoff-manifest.json` record `gitignore_bypassed` and `active_ignore_patterns`; `repository-overview.md` lists the patterns and displays a prominent warning when bypass is enabled.

### Typed GUI protocol

Repository Mode refusal and publication events are emitted under the `[REPO]` log level using compact, sorted, ASCII JSON. The GUI accepts only timestamped lines with the exact `[REPO]` event prefix and supported schema:

- `RepoDecision`: `schema_version: 1`, a typed `reason`, the single explicit `retry_flag` (or null), and the relevant inventory counts/reasons. Reasons are `requires_untracked_opt_in`, `requires_confirmation`, `orphans_pending_recovery`, and `modified_or_extra`. Preflight order is fixed: untracked opt-in, broad-run confirmation, orphan recovery, then modified/extra handoff refusal.
- `RepositoryPlan`: the `repository_inventory_plan` payload from the dry-run inventory planner, consumed by the GUI Estimate adapter.
- `RepoHandoffPublished`: `schema_version: 1`, `handoff_root`, and `handoff_rel` emitted after a successful publication.

Non-Repository Mode output remains on the legacy logging path and retains its golden stdout contract. Unknown or malformed Repository Mode exit-3 decisions are handled as read-only refusals; they never fall through to Purge or Check Integrity. Retry actions append only the one flag authorized by the typed decision and re-run the complete preflight.

### Repository Mode actions and ownership

Estimate runs `split --repo-mode --dry-run` through the engine worker and adapts the returned plan for the Estimate view, so it shares the inventory/exclusion planner with Split and does not publish output. Split emits the publication event and reminds the developer that review and Git staging are manual. Riri performs no index mutations, Git staging, or commits.

Verify targets the freshly revalidated lexical handoff root and may add `--check-stale`. Join selects one individual `*_part` pack directly under `handoff_root/packs/`; the handoff root itself is not a join target. Clean targets the full handoff root and deletes only an intact, verified handoff. Modified or extra files cause exit code 3 and are preserved. Open Folder uses the most recently published handoff or the validated configured location.

## Profiles and configuration

The GUI provides five independent profiles. Profiles are persisted outside the source project in the user's configuration directory. Each profile stores source/output paths, scan filters, split strategy and budgets, encoding, normal ignore rules, Repository Mode settings (respect .gitignore, include untracked, clearable repository ignore-pattern list, and per-pack manifest generation), safety options, grouping, output mode, and context settings. Legacy profiles that lack the repository ignore-pattern key migrate to `docs, tests, backups`, and legacy profiles that lack `repo_pack_manifest` migrate to `true`; an explicitly saved empty string remains empty. Boolean normalization is fail-safe: only JSON `false` disables `.gitignore` respect or per-pack manifests, and only JSON `true` opts into untracked files. Applying `6 · Default` resets the working repository preferences without mutating saved Project 1–5 slots. A missing profile store is a normal first-run condition. Existing unreadable, malformed, or unsupported profile data must not be silently replaced by defaults.

## Logging and reporting

Activity records use local timezone-aware timestamps. Split reporting identifies processing phases and elapsed durations, reports generated artifact names and byte sizes, and separates source-part estimates, AI-facing Markdown, and machine-only metadata. AI navigation cost is a heuristic symbol-lookup simulation, not a provider billing prediction. A generated result should distinguish one-time source listings from subsequent per-file progress to avoid repeating long absolute paths.

## CLI

The CLI module is `riri_splitter.cli`; engine subcommands are `split`, `verify`, `join`, and `clean`. The Windows launcher is the root-level `run_cli.bat`. Use `--help` for authoritative command options and `--version` for the application version.

## Verification

CI runs `python -m compileall -q src/riri_splitter tests` and `python -m unittest discover -s tests -v` on Windows and Linux across supported Python versions. CI does not substitute for interactive Windows checks of Tk rendering, first paint, Explorer drop behavior, or cold-start timing.
