# Technical Specification

## Product and runtime

Riri Splitter is a Windows desktop and command-line utility for turning one source file or project folder into structure-aware, AI-navigable parts. Runtime support is Windows 10/11 and Python 3.10 or newer. The application uses the Python standard library; Tkinter is required for the GUI. Source data is read-only.

## Repository and module architecture

- `src/riri_splitter/bootstrap.py`: minimal GUI startup, Windows DPI awareness configuration, and first-window paint.
- `src/riri_splitter/gui.py`: Tkinter two-workspace dashboard (`Local Split` and `GitHub CI Mirror`), user interaction, and background task orchestration.
- `src/riri_splitter/repo_ci_workflow.py`: pure stdlib headless GitHub CI Mirror workflow parser, renderer, read-only Git probes, MRU (`ci_state.json`), and atomic apply engine.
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
2. Bootstrap configures Windows DPI awareness before creating `tk.Tk()`, loads the root-level `Riri.png` into a retained Tk `PhotoImage`, applies it with `iconphoto`, then creates a minimal loading surface. It enters `mainloop()` before importing the full dashboard module.
3. After the initial event/paint opportunity, bootstrap mounts the dashboard on the same root window.
4. The dashboard creates its two-workspace shell (`Local Split` | `GitHub CI Mirror`), independent per-workspace action bars, and collapsible bottom `LogDrawer`, then constructs project controls, settings/profile state, and inline Preview views across separate Tk callbacks.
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

## Repository Mode v2.2 (and Legacy v2.1 / v2.0 / v1.x Compatibility)

Repository Mode is an explicit, directory-only pipeline that inventories a project and publishes one verified handoff beneath the validated repository root. Its scope is represented by three distinct paths:

- `repository_root`: the validated Git working-tree root, or the explicitly selected manual project root when no Git marker is found.
- `scan_scope`: the selected source directory; nested selections remain narrow by default. Promotion to `repository_root` requires the explicit GUI action or `--use-repo-root`.
- `handoff_root`: a validated repository-relative destination (default `ai-code-slices/`) resolved with path-component containment and reparse-point/collision checks.

GUI detection runs in the debounced source-probe worker, not the Tk event thread. Results are applied only when both the probe token and the raw lexical source selection still match. Repository detection is suggest-only: a detected Git root never enables Repository Mode automatically. A non-Git directory requires explicit manual-root selection and surfaces the limitation that Git tracking and global ignore state are unknown. File targets and invalid marker, bare repository, Git metadata interior, reparse-point, walk-limit, and invalid-path states block the mode.

Repository Mode persists `repo_mode`, `repo_handoff_dir` (auto-migrating missing, blank, or exact legacy `riri-ai-handoff` and `ai-audit` values to `ai-code-slices` while preserving custom paths), `repo_respect_gitignore`, `repo_include_untracked`, the clearable `repo_ignore_patterns` list, `repo_emit_root_pointer` (default `true`), `repo_full_integrity` (default `false`), `repo_map_hashes` (default `false`), `repo_pack_manifest` (default `true`, GUI-active only when `repo_full_integrity` is enabled), and `repo_inject_doc_banner` (`"off" | "readme" | "agents" | "both"`, default `"off"`). Repository root, scan scope, handoff root, root-promotion choice, and last-published location are transient. The GUI locks the ordinary output entry/picker, subfolder controls, `.gitignore` creation, extended context, multi-file subpart grouping, and Force refresh without mutating the underlying profile values. `6 · Default` resets the working Repository Mode toggle to off, the handoff folder to `ai-code-slices`, `repo_emit_root_pointer` to `true`, `repo_full_integrity` to `false`, `repo_map_hashes` to `false`, `repo_pack_manifest` to `true`, and `repo_inject_doc_banner` to `"off"`, while preserving saved Project 1–5 slots unless the user explicitly saves.

### External local ownership ledger and two-phase publication

In v2.x, every Repository Mode publication is recorded in a per-user external ownership ledger strictly outside `repository_root`:

- Windows: `%LOCALAPPDATA%\RiriSplitter\ledgers\`
- POSIX: `$XDG_STATE_HOME/riri-splitter/ledgers/` or `~/.local/state/riri-splitter/ledgers/` (with POSIX `0700` directory and `0600` file permissions, symlink/reparse/`O_NOFOLLOW` rejection, and hardlink `st_nlink <= 1` enforcement)

Ledger entries (`schema_version: 2`, `layout_version: 4` for v2.2; `layout_version: 3` for v2.1; `layout_version: 2` for v2.0) are keyed by canonical repository root + normalized `handoff_rel`, use strict UTF-8 JSON parsing (rejecting duplicate keys, `NaN`/`Infinity`, unsafe relative paths, traversal, Windows ADS `:`, and control chars), and use cross-process advisory locks (`msvcrt`/`fcntl`) plus atomic `mkstemp + fsync + os.replace`. Two-phase `pending_publish` state tracks interrupted publications across stage/pointer swaps so `--recover-orphans` can cleanly roll forward when the swap + pointer succeeded or roll back to the previous generation otherwise. Unsupported newer `layout_version > 4` entries fail closed.

### Prefixless readable layout, AI-Only default, and Full Integrity opt-in

- **Default AI-Only Mode (`repo_full_integrity: false`):** Writes zero Riri-generated metadata JSON files inside the repository (`handoff-manifest.json`, `.riri-handoff-marker.json`, `exclusions.json`, and `1_MANIFEST.json` are omitted; genuine `.json` source files still emit `<slug>/01_L1-N.json.txt` slices). Verify and Clean run against the external local ledger; cross-machine Clean without a ledger fails closed with exit code `2`.
- **Full Integrity Opt-In (`--full-integrity`):** Emits the v2.2 layout together with `handoff-manifest.json` (`schema_version: 2`, `layout_version: 4`), `.riri-handoff-marker.json`, `exclusions.json`, and per-pack `1_MANIFEST.json` (unless `--no-pack-manifest` is passed) for portable cross-machine `Verify` and `Join`.
- **Prefixless readable layout (`ai-code-slices/`):** Zero `packs/` subdirectory, zero numeric folder prefixes (`01_`..`17_`), and zero 16-hex source hashes in folder names. Split folders are computed as a batch via `make_v2_2_folder_names()` after any `"kept"` downgrades: readable slugs (`core__story_ast/`) with an `s_` guard for Windows reserved names (including `CON.foo`), `^\d\d_` prefixes, leading dots, `packs`, and meta filenames, plus symmetric NFC+casefold collision disambiguation (`_<ext>`, then `_<4hex>`/`_<8hex>`). Inside each `<folder>/`: lean `A2-Scope` `index.md` and byte-exact non-executable slices `<part:02d>_L<start>-<end><ext>.txt` using strict extension allowlist `^\.[A-Za-z0-9_+-]{1,16}$`. All part ordering uses strict `int(...)` parsing (`>99` parts safe).
- **Unsplit Python symbol index (`01_UNSPLIT_SYMBOLS.md`):** Bounded (`<= 32 KiB`, LF, no BOM) companion symbol index emitted for mapped unsplit `.py`/`.pyi` files with `>= 1` top-level declaration or module-level constants/`__all__` (collapsing 0-declaration `__init__.py` files; omitted completely when zero files qualify). Explicitly marks `valid`, `no_declarations`, `syntax_error_fallback`, and `budget_skipped` states; under 32 KiB pressure drops `< 100L` details before `>= 100L` files with named `budget_skipped` tombstones. Tracked in `owned_artifacts` and `.gitignore` visibility checks.
- **Root pointer `AI_CODE_SLICES.md` (default ON):** Emits a ~7–8-line self-describing pointer file at repository root (`V2_2_POINTER_SENTINEL`) linking dynamically to `<handoff_rel>/00_MAP.md` with capability-lane routing and freshness summary (`--no-root-pointer` skips it). Tracked in the same ledger transaction for atomic update, `.gitignore` visibility validation, Git dirty-probe exclusion, and Clean.
- **Collision safety (`--on-collision`):** Default `--on-collision=fail` refuses with exit code `3` (`collision_detected`) if an unowned `ai-code-slices/` or `AI_CODE_SLICES.md` (including case variants, files, or symlinks) blocks publication. Explicit `--on-collision=sibling` (or GUI collision recovery prompt) reuses a prior sibling ledger entry or atomically allocates bounded siblings (`ai-code-slices-2..9` via `os.mkdir`, `AI_CODE_SLICES_2.md..9.md` via `O_CREAT|O_EXCL`) with exact-path Clean isolation. Anti-self-ingestion excludes active, ledger-owned, sentinel-detected (`00_MAP.md` v2.2/v2.1 and legacy `README.md`/`MAP.md` v2.0), pointer (`AI_CODE_SLICES*.md` and legacy `README_riri*.md`), and legacy v1.x handoff artifacts from source scans, and standard `clean` preserves AI-Only handoff boundaries.
- **Legacy v2.1, v2.0, and v1.x compatibility:** Existing v2.1 (`layout_version: 3`, `01_<slug>/`), v2.0 (`layout_version: 2`, `ai-audit/` + `README_riri.md`), and v1.x (`riri-ai-handoff/packs/*_part/`, `schema_version: 1`) trees retain unchanged `verify`, `join`, and `clean` behavior. Republishing v2.2 over a ledger-owned v2.1 handoff atomically replaces `01_<slug>/` folders with prefixless `<slug>/` folders with zero parallel duplicates. Passing Repository-only flags (`--full-integrity`, `--no-root-pointer`, `--map-hashes`, `--on-collision`, `--no-pack-manifest`) without `--repo-mode` fails closed with exit code `2`.

Verification in both AI-Only (ledger) and Full Integrity modes is strictly read-only and enforces two independent layers:

- **Layer A (Ledger / Manifest Integrity):** strict JSON validation, path/case safety, non-reparse and non-hardlink (`st_nlink <= 1`) checks, and exact byte-size + streaming SHA-256 verification of every owned artifact and directory set.
- **Layer B (Reconstruction & Bounds):** strict numeric `1..N` part ordering (`>99` parts safe), gapless `1..K` folder IDs, deterministic batch folder-name verification (`make_v2_2_folder_names` for v2.2; `make_v2_1_folder_name` for v2.1), optional `01_UNSPLIT_SYMBOLS.md` ownership/safety checks, contiguous `[0, end)` byte ranges, pack directory set equality, and streaming reconstruction compared against `source_sha256_raw` (plus optional `--check-stale` raw/LF checks). `Verify` and `Join` never parse Markdown (`00_MAP.md`, `01_UNSPLIT_SYMBOLS.md`, `index.md`, `AI_CODE_SLICES.md`) as manifests. `cmd_join` refuses AI-Only or `--no-pack-manifest` packs before creating any parent directory or output byte. Permanent Clean removes `.riri-handoff-marker.json` (when present), owned files/pointer (reading the ledger's recorded `root_pointer.rel_path`), and external ledger entry; Recycle Bin moves verified targets without permanent-delete fallback.

### AI discoverability, Markdown safety, and provenance

- **Shared Markdown code-span sanitizer:** `engine.py` and `repo_handoff.py` share one stdlib helper that keeps underscores literal (no `&#95;`), wraps paths/filenames/symbols in CommonMark N+1 backtick code spans, escapes `|` as `\|` inside GFM table cells, and strips control, newline, and Unicode bidi-override characters in displayed Markdown only.
- **Top-sorted `<handoff>/00_MAP.md`:** Bounded to `<= 32 KiB` (LF-only, no BOM), starting with neutral sentinel `# AI Code Slices Map`, a compact untrusted-data boundary, `Orig Lines` citation rule, dual-audience routing, source freshness summary, and a repo-wide search tip to exclude the handoff (`-path:<handoff_rel>`). The split files table links `[index.md](<folder>/index.md)` and shows an LF-normalized `SHA-256 (LF)` prefix (8 hex by default, 64 hex with `--map-hashes`); raw source SHA-256 remains in integrity metadata. The optional `01_UNSPLIT_SYMBOLS.md` title is `# Unsplit Python Symbols`. Under 32 KiB pressure, summaries are removed before inventory rows.
- **Lean `A2-Scope` `<folder>/index.md` (`layout_version: 4`):** Canonical path, stats, `Base` short SHA, and `sha256-lf:<12hex>` on line 1; `Orig Lines` rule + compact cross-slice summary on line 2; bounded `## Context` (capped imports + `ast.unparse` class bases); `## Slices` table with `Span` (marks over-budget whole-symbol slices with `(over budget: single symbol)`; clickable links only here; drops `~Tok`, `Enclosing Scope`, and `## Cross-part`); and `## Symbols` grouped under `### \`module\`` and `### \`class Foo\`` with one symbol per line, backticked identifiers, plain `[NN]` slice tags, adjacent-only `@property`/`@setter` merging, lossless 2-space ASCII nested indentation (including method-local classes, no `↳`), and a deterministic 32 KiB degradation ladder. AI-Only and Full Integrity renders are byte-identical. `render_v2_1_source_index()` remains frozen for `layout_version == 3`.
- **Opt-in exact-text `README.md` / `AGENTS.md` audit banner injection (default OFF):** Controlled by `--inject-doc-banner {off,readme,agents,both}` (`--yes` authorizes only the confirmation gate; both flags fail closed with exit `2` outside `--repo-mode`; Estimate never prompts or writes backups). Targets remain existing exact-case root docs, safely opened as regular, non-reparse, non-hardlink, writable UTF-8 files no larger than 2 MiB. A plain comment-free Markdown audit banner beginning `## AI Code Audit — Start Here (<handoff_rel>/00_MAP.md)` is inserted after valid YAML frontmatter or at the document top. The LF-normalized exact `injected_text` is stored in the external ledger. Matching and replacement ignore fenced/indented code blocks; one exact match is removed by verified-span line slicing, duplicates or an edited banner heading fail closed with exit `3`, and no heading means already removed. Refresh replaces the exact prior text in place. BOM, line endings, trailing newline, file mode, backup and expected-stripped digest safeguards remain. If a banner is injected, the root pointer is suppressed and removed during Phase 2; it remains available when banner mode is off or no target document qualifies. Machine B matches the exact rendered template and isolates sibling handoff paths. Clean preflights docs and strips them in place after handoff cleanup, never moving user docs to the Recycle Bin. GUI snippets emit the same comment-free template.
- **Zero-mutation discoverability helpers:** GUI **Copy AGENTS.md Pointer**, **Copy AI Audit Prompt**, and **Copy README.md Banner** buttons (Draft 3 Split Style linking only to `<handoff_rel>/00_MAP.md`) plus a strictly read-only, off-thread post-publish banner check inspecting existing `README.md`, `AGENTS.md`, and `docs/ai/CONTEXT_ROUTER.md` without modifying any file.

Repository ignore behavior is fail-safe. Source `.gitignore` rules are applied by default; `--no-gitignore` is valid only with `--repo-mode --include-untracked`, and the same two-key rule is enforced by the inventory planner. User `--ignore` patterns are pruning exclusions; `!`-prefixed negation is rejected. Independent handoff visibility checks evaluate root `.gitignore` rules for both the handoff folder and root pointer (`AI_CODE_SLICES.md` when enabled), failing closed on ignored targets or malformed ignore files. `.git`, `.hg`, `.svn`, built-in ignored directories, nested repositories, active/owned/sentinel/legacy handoffs, interrupted stage/previous directories, reparse points, sensitive names/suffixes, and user exclusions remain enforced.

### Typed GUI protocol

Repository Mode refusal and publication events are emitted under the `[REPO]` log level using compact, sorted, ASCII JSON. The GUI accepts only timestamped lines with the exact `[REPO]` event prefix and supported schema:

- `RepoDecision`: `schema_version: 1`, a typed `reason`, the single explicit `retry_flag` (or null), and the relevant details. Reasons are `requires_untracked_opt_in`, `requires_confirmation`, `orphans_pending_recovery`, `collision_detected` (`retry_flag: "--on-collision=sibling"`), `requires_doc_banner_confirmation` (`retry_flag: "--yes"`), and `modified_or_extra`.
- `RepositoryPlan`: the `repository_inventory_plan` payload from the dry-run inventory planner, consumed by the GUI Estimate adapter.
- `RepoHandoffPublished`: `schema_version: 2`, `layout_version: 4`, `handoff_root`, `handoff_rel`, `pointer_rel`, `full_integrity`, `pack_manifests_included`, `map_hashes`, and `ledger_path` emitted after a successful publication.

Non-Repository Mode output remains on the legacy logging path and retains its golden stdout contract. Pre-Join validation (`detect_manifest_free_pack_error`) and Repository actions run in background daemon threads off the Tk event thread. Retry actions append only the one flag authorized by the typed decision and re-run the complete preflight.

### Repository Mode actions and ownership

Estimate runs `split --repo-mode --dry-run` through the engine worker and adapts the returned plan for the Estimate view. Split publishes the handoff cleanly without committing or staging anything in Git. Verify targets the lexical handoff root and may add `--check-stale`. Join accepts a v2.2 prefixless split folder (`<handoff>/<slug>/` with `index.md`), a legacy v2.1 folder (`<handoff>/01_<slug>/`), a legacy v2.0 numeric folder (`<handoff>/<id>/`), or a legacy v1.x `packs/*_part/` directory (when generated with `--full-integrity` and per-pack `1_MANIFEST.json`); the handoff root itself is not a join target. Clean targets the full handoff root (removing the linked root pointer in the same transaction when present) and preserves any modified or extra files with exit code `3`. Open Folder opens the most recently published handoff (including allocated siblings) or the resolved location.

## Profiles and configuration

The GUI provides five independent Local Split profiles (`STORE_VERSION = 1`). Profiles are persisted outside the source project in the user's configuration directory (`profiles.json`). Each profile stores Local Split source/output paths, scan filters, split strategy and budgets, encoding, normal ignore rules, safety options, grouping, output mode, and context settings. Legacy `repo_*` fields stored in `profiles.json` are preserved verbatim across Local Split loads and saves (while compatibility callers retain historical `normalize_profile()` behavior), and `ci_*` settings or runtime repository roots are never written to `profiles.json`. CI recent repositories (`recent_ci_repos`) are persisted separately in `ci_state.json`. Applying `Reset to Defaults` is transient until explicitly saved, and CI-only GUI sessions perform zero writes to `profiles.json`. A missing profile store is a normal first-run condition. Existing unreadable, malformed, or unsupported profile data must not be silently replaced by defaults.

In the GUI, local repository handoff publishing (`riri split --repo-mode` without `--dry-run`) is retired in favor of the `GitHub CI Mirror` workspace and copy-only `Copy CLI --repo-mode Command` helper; the GUI executes `--repo-mode` only for read-only CI Preview (`--dry-run`) and verified legacy cleanup (`clean` locked to Recycle Bin). CLI `riri split --repo-mode` behavior remains unchanged.

## Logging and reporting

Activity records use local timezone-aware timestamps. Split reporting identifies processing phases and elapsed durations, reports generated artifact names and byte sizes, and separates source-part estimates, AI-facing Markdown, and machine-only metadata. AI navigation cost is a heuristic symbol-lookup simulation, not a provider billing prediction. A generated result should distinguish one-time source listings from subsequent per-file progress to avoid repeating long absolute paths.

## CLI

The CLI module is `riri_splitter.cli`; engine subcommands are `split`, `verify`, `join`, and `clean`. The Windows launcher is the root-level `run_cli.bat`. Use `--help` for authoritative command options and `--version` for the application version.

## Verification

CI runs `python -m compileall -q src/riri_splitter tests` and `python -m unittest discover -s tests -v` on Windows and Linux across supported Python versions. CI does not substitute for interactive Windows checks of Tk rendering, first paint, Explorer drop behavior, or cold-start timing.
