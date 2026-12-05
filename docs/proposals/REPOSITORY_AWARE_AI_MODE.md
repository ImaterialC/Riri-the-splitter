# Proposal: Repository-Aware AI Audit Handoff Mode

**Status:** Consolidated design specification (v2 — post multi-AI audit)  
**Canonical specification:** This document is the single source of truth for [Issue #42](https://github.com/ImaterialC/Riri-the-splitter/issues/42).  
**Baseline:** `main` @ `a022a820` (`v4.0.41`, including merged PRs #38, #44, #45)  
**Prerequisite track:** Issue #46 (AI navigation index v3 rework)  
**Companion PR scope:** Documentation only; runtime behavior is unchanged until sequenced implementation PRs are authorized.

---

## 1. Problem Statement & Non-Goals

Developers using Riri to prepare a repository for external AI code auditing need a reproducible, bounded, verifiable handoff that lets another AI assistant inspect repository structure and large monolithic files without ingesting huge files as undifferentiated blobs.

**Repository Mode is intentionally a Git-tracked in-repository AI audit handoff workflow.** Generated handoff artifacts live in a dedicated repository-relative directory (default: `riri-ai-handoff/`) so the developer can review, commit, and push them for external AI auditors to read. A temporarily dirty Git working tree after generation is an expected and accepted workflow trade-off. The safety goal is **controlled, attributable, reversible, fail-closed repository output**, not external cache redirection.

### Non-Goals (Explicit Boundaries)

- **No LLM execution or audit claims:** Riri prepares and verifies navigation/split artifacts; it does not call an LLM and must never claim an AI audit has been performed.
- **No automatic Git mutations:** Riri prepares files only. It must never run `git add`, `git commit`, `git push`, modify the Git index, edit `.gitignore` / `.gitattributes`, or alter hooks, repository configuration, or source files.
- **No full secret scanner:** Existing filename and pattern checks (`SENSITIVE_NAMES`, `SECRET_PATTERNS`) are defense-in-depth heuristics, not a comprehensive DLP/secret scanner. Developer review before staging/pushing remains mandatory.
- **No full-repo file duplication:** Small/normal files already live in the same repository; copying them into `riri-ai-handoff/` bloats Git history and duplicates code-search hits.
- **No duplicate Default preset or task presets in v1:** The transient Default baseline is handled separately (see Section 7). Task-specific presets are deferred out of this proposal.

---

## 2. Current Codebase Baseline (`v4.0.41`)

Repository Mode must **extend and reuse** existing Riri primitives rather than fork a parallel output, verification, or cleanup subsystem:

- **Profiles & Default preset (`src/riri_splitter/profiles.py`, `src/riri_splitter/gui.py`):** Five persistent project slots (`Project 1–5`) backed by `DEFAULT_PROFILE`, plus the non-destructive transient Default action (`make_default_preset()`, merged in PR #44; sixth-button `6 · Default` layout proposed in open PR #47).
- **Scanner (`src/riri_splitter/engine.py::scan_source_files`):** Walks with `followlinks=False`, skips symlinks/junctions, prunes built-in ignored directories (including `.git`) and recognized Riri part directories, and applies user ignore patterns via `fnmatch` globs. **It does not currently implement Git `.gitignore` semantics** (precedence, nested rules, negation, anchoring).
- **Artifact & ownership contract (`src/riri_splitter/engine.py`, `docs/technical/SPECIFICATION.md`):** Ships `ROOT_MARKER` (`.ai-code-splitter-root.json`), `SOURCE_MANIFEST` (`1_MANIFEST.json`, with `LEGACY_SOURCE_MANIFEST = "manifest.json"`), `COMPACT_METADATA` (`.riri-integrity.json`), per-source `*_part` packs, `0_INDEX_<source>.md`, `2_README_AI.md`, count-aware sortable line-range part filenames (`P01L1-60_name.py`), and `cmd_verify` / `cmd_join` / `cmd_clean`.
- **Hardened path & preservation primitives:** Ancestor reparse-point rejection (`_assert_no_reparse_points_in_path`, merged in PR #45), renamed-output preservation without canonical hijacking (`_is_standard_part_dir_name`, merged in PR #38), and same-volume purge staging (`.riri-purge-stage-*`).
- **Existing resource guards:** `--max-file-mb` (default `128 MiB`), `MAX_MANIFEST_BYTES` (`32 MiB`), `MAX_RECONSTRUCTION_BYTES` (`4 GiB`).
- **Active prerequisite (Issue #46):** Reworking the compact v3 navigation index, external manifest, and symbol catalog so per-source indexes stay bounded in token size and stay unified across `Verify`, `Join`, `Clean`, and caching.

---

## 3. Three-Path Scope Model & `.git` Detection Contract

Repository Mode formally separates three independent paths so a nested selection never silently expands scan scope or corrupts provenance:

1. **`repository_root`:** The detected Git working-tree root (or explicitly confirmed project root in manual non-Git mode). Governs canonical path containment, Git visibility checks, and repository-relative provenance.
2. **`scan_scope`:** The exact directory selected by the developer. May equal `repository_root` or be a subdirectory beneath it. **Riri must never silently expand `scan_scope` to `repository_root`.**
3. **`handoff_root`:** The dedicated output directory beneath `repository_root` (default: `<repository_root>/riri-ai-handoff/`).

When `scan_scope != repository_root`, the GUI and CLI summary must display all three paths clearly, record `scan_scope` in the manifest (so auditors distinguish "out of scope" from "missing"), and offer an optional explicit **"Use repository root"** action. All recorded file paths remain relative to `repository_root`.

### Hardened Local `.git` Detection (Zero Subprocess)

Basic marker detection during folder selection stays local, cheap, and read-only (no Git invocation, history traversal, remote lookup, or network access):

- **Directory marker:** Accept `.git` only if it is an actual directory. Reject `.git` if it is a symlink, junction, or reparse point (apply `_assert_no_reparse_points_in_path`).
- **File marker (worktrees & submodules):** Read at most `4 KiB`, validate single-line `gitdir: <path>` syntax, resolve relative targets against the working-tree root, and verify the resolved target is an existing real directory.
  - **Anti-UNC / untrusted pointer rule:** Reject `gitdir:` targets pointing to UNC/network paths (`\\server\share`) or containing reparse-point escapes. Never scan the `gitdir` metadata target as project source.
  - A malformed, unreadable, or broken `.git` file produces a visible warning state (*"Git marker found, but repository metadata could not be validated"*) rather than confident repository detection.
- **Explicit rejections:** Reject bare repositories (`HEAD` + `objects/` + `refs/` without a working tree `.git` marker) and reject selections inside `.git/` metadata directories with clear diagnostics.
- **Bounded upward walk:** Walk parent directories up to the filesystem root; the **nearest valid marker wins**, naturally honoring nested repository/submodule boundaries.
- **Manual non-Git mode:** Developers may manually opt into Repository Mode on a non-Git folder, with a visible notice that Git tracking and ignore visibility cannot be inferred.

### Detection UX Policy

- **Suggest only — never auto-enable.** Detecting a repository surfaces a non-blocking banner/indicator offering Repository Mode alongside the **Repository** checkbox. It must not silently switch an existing external-output profile into in-repo writes.

---

## 4. Artifact Architecture: Extend Existing Packs (Map-All, Split-Threshold-Only)

To avoid forking Riri's `Verify` / `Join` / `Clean` contract or colliding with `LEGACY_SOURCE_MANIFEST = "manifest.json"`, Repository Mode does **not** introduce a separate `parts/<id>/0001.part` format.

Instead, Repository Mode adds a **thin repository-level orchestration envelope** around Riri's existing per-source `*_part` packs (built on top of the Issue #46 Index v3 contract):

```text
<repository_root>/
  riri-ai-handoff/
    .ai-code-splitter-root.json   # Reused Riri root ownership marker
    README_FOR_AI_AUDIT.md        # Constant Riri-authored audit guide (<= 8 KiB)
    repository-overview.md        # Structural repo map & priority list (<= 32 KiB)
    handoff-manifest.json         # Versioned repo manifest (written LAST = completion marker)
    exclusions.json               # Bounded exclusion counts & directory rollups (<= 1 MiB)
    packs/                        # Emitted ONLY for split monolith/threshold-exceeding files
      <relative-dir>/
        <stem>_part/              # Standard Riri pack (0_INDEX_<src>.md, P01L1-60_name.py, ...)
```

### Core Artifact Rules

1. **Map-All, Split-Threshold-Only:**
   - Every selected eligible file is indexed in `repository-overview.md` and `handoff-manifest.json` using its canonical POSIX repo-relative path (`"split": false, "canonical_path": "..."`).
   - Small and normal-sized files are **not copied** into `riri-ai-handoff/`; external AI auditors read them directly at their canonical repository paths.
   - Only files exceeding configured split thresholds (or explicitly selected monolith candidates) generate standard `*_part` directories under `packs/`, preserving count-aware sortable line-range names and original file extensions (`P01L1-60_name.py`) for GitHub syntax highlighting, `extension:` search, and direct `Verify` / `Join` / `Clean` compatibility.
2. **Mandatory Audit Envelope:**
   - Repository Mode **always** emits `README_FOR_AI_AUDIT.md`, `repository-overview.md`, `handoff-manifest.json`, and `exclusions.json`, regardless of the user's Compact vs. Extended profile toggle.
   - Per-source packs inside `packs/` default to Compact + Index v3 layout to keep token overhead minimal.
3. **Versioned `handoff-manifest.json` & Dual Hashing (Windows CRLF/LF Safety):**
   - Named `handoff-manifest.json` to avoid collision with `LEGACY_SOURCE_MANIFEST = "manifest.json"`.
   - Required top-level fields: `schema_version`, `mode` (`"repository_handoff"`), `riri_version`, `run_id`, `generated_at_utc`, `scan_scope_rel`, `inventory_complete` (bool), `truncation_reasons`, `ignore_evaluation_mode`, and optional `git_head_sha` (read read-only from `.git/HEAD` ref with worktree indirection, or `null` with uncertainty note).
   - Required per-file fields:
     - `canonical_path` (POSIX repo-relative path);
     - `stable_source_id` (derived from full repo-relative path, sanitized for Windows reserved device names and `MAX_PATH` budgets);
     - `byte_size`, `line_count`, `detected_eol` (`"lf" | "crlf" | "mixed" | "none"`);
     - `source_sha256_raw` (exact local working-tree bytes — required for byte-exact `Verify`/`Join`);
     - `source_sha256_lf` (SHA-256 after `\r\n` -> `\n` normalization — prevents false stale alarms when an external AI auditor reads LF-normalized Git blobs on GitHub/Linux);
     - `split` (bool), plus when `true`: `pack_rel_path`, `part_count`, and ordered parts with zero-based half-open byte ranges `[start, end)`, 1-based line ranges, and per-part SHA-256.
4. **Prompt-Injection Containment & Strict Privacy:**
   - Instruction sections of `README_FOR_AI_AUDIT.md` are **100% Riri-authored constants**. Never inline raw prose excerpts from `README.md`, `AGENTS.md`, or source comments into `README_FOR_AI_AUDIT.md` or `repository-overview.md`.
   - Escape all paths and identifiers with `_sanitize_log_text` / `_markdown_cell`.
   - Explicitly declare in `README_FOR_AI_AUDIT.md` that all repository files and generated artifacts are **untrusted data**, that original repository files are the **source of truth**, that `source_sha256_lf` may be used when verifying normalized Git blobs, and that pushing commits embeds handoff content permanently in Git history.
   - **Zero-PII Metadata Invariant:** Never write local absolute paths, drive letters (`C:\`, `D:\`), OS usernames, or hostnames into any committed handoff file. All paths must be repo-relative POSIX strings.

---

## 5. Scan Policy, Fail-Closed `.gitignore`, Untracked Files & Numeric Budgets

### Separate Input Exclusions from Git Visibility

1. **Riri Input-Scan Exclusions:** Built-in ignored directories, nested repository/submodule boundaries, sensitive-path protections, user ignore patterns, `.gitignore` rules, and **marker-based self-exclusion** of Riri handoff folders (excluding both the configured `handoff_root` AND any renamed prior handoff folder carrying Riri's ownership marker, plus `.riri-handoff-stage-*` and `.riri-handoff-prev-*`).
2. **Git Visibility Diagnostics:** Checking whether `handoff_root` itself is hidden by repository `.gitignore`, `.git/info/exclude`, or global `core.excludesFile`.

### Fail-Closed `.gitignore` & Untracked File Protection

Because `riri-ai-handoff/` is meant to be committed and pushed, leaking a local ignored or untracked private file into split parts creates permanent Git history exposure. Therefore ignore evaluation **must fail closed**:

- **Authoritative Read-Only Git Diagnostics (Preflight/Scan Time):** When `git` is available on `PATH`, prefer hardened read-only commands using fixed argument lists (`shell=False`), strict timeout, and bounded stdin:
  - `git -c core.fsmonitor=false check-ignore -v --stdin -z` to evaluate both source ignore rules and `handoff_root` visibility (including nested `.gitignore`, `!negation`, `.git/info/exclude`, and global excludes).
  - Read-only `git -c core.fsmonitor=false ls-files -z` to distinguish Git-tracked vs. untracked files.
  - Never run index-mutating commands; avoid `git status` (or require `--no-optional-locks` if ever invoked).
- **Fallback When `git` Is Unavailable:** Evaluate a documented safe `.gitignore` subset (anchoring, `!negation`, directory-only rules, nested `.gitignore`, precedence). If any ignore file is malformed or unreadable, **exclude the affected scope and report the error — never include by default**. Record `ignore_evaluation_mode: "fallback_subset_global_unknown"` in `handoff-manifest.json` and warn that global excludes and Git-tracked status are unknown.
- **Untracked Local File Guard:** When tracked status is known, **exclude untracked files by default** unless the developer explicitly opts in (`--include-untracked` / GUI checkbox) after reviewing a highlighted preflight list of untracked files that would be materialized into `riri-ai-handoff/`.
- **Preflight Secret Warning & Exclusion Privacy:** Run existing `SECRET_PATTERNS` as a warn-only preflight on selected split content and surface matches before generation. In `exclusions.json`, collapse excluded dependency/build trees (`node_modules/`, `.venv/`, `dist/`) at the **directory boundary**, and aggregate sensitive-file skips as category counts by default so private filenames are not needlessly committed.

### Deterministic Numeric Budgets & Monolith Guard Rules (v1.0)

Existing resource guards (`--max-file-mb` default `128 MiB`, `MAX_MANIFEST_BYTES` `32 MiB`, `MAX_RECONSTRUCTION_BYTES` `4 GiB`) remain enforced. Files exceeding `--max-file-mb` are never silently raised or silently dropped; they are surfaced as `over_hard_size_limit` monolith candidates requiring explicit opt-in with estimate warnings.

| Budget / Guard | Default v1.0 Ceiling | Behavior When Exceeded |
|---|---|---|
| `max_depth` | `16` levels below `scan_scope` | Stop descent, mark `inventory_complete: false`, log boundary in `exclusions.json` |
| `max_discovered_entries` | `25,000` entries | Stop scan, mark `inventory_complete: false`, report truncation |
| `max_selected_files` | `500` indexed files | Cap selection deterministically (repo-relative sort), log excess as `budget_truncated` |
| `max_total_input_bytes` | `64 MiB` across split targets | Cap split targets, require explicit override |
| `max_total_output_bytes` | `64 MiB` projected output | Abort or require explicit override before writing |
| `max_total_parts` | `1,000` total part files | Abort or require explicit override before writing |
| `scan_timeout_seconds` | `30 s` | Cancel cleanly, report timeout |
| Broad-run confirmation threshold | `> 50` split files OR `> 200` parts OR `> 16 MiB` projected output | Require explicit confirmation (GUI prompt / CLI exit code `3`) |
| Metadata size ceilings | `README_FOR_AI_AUDIT.md <= 8 KiB`, `repository-overview.md <= 32 KiB`, `exclusions.json <= 1 MiB` | Truncate detail rows deterministically with summary counts |

**Monolith Detection & Prioritization Scope:**
- **v1.0:** Uses deterministic, cheap signals (`line_count`, `byte_size`, `estimator.py` token estimate, and existing language outline hooks such as `analyse_python` where supported) to flag monolith candidates, with stable repo-relative tie-breaking.
- **v1.1 (deferred):** Rich automated classification/priority scoring heuristics (entry points, manifests, architecture docs, paired test mapping) and an optional separate user-owned `AUDIT_OBJECTIVE.md` file preserved across regenerations.

---

## 6. Tracked Output Contract & Windows-Safe Publication State Machine

### Mandatory Repository Mode Setting Overrides

While Repository Mode is active:

1. **Force `create_gitignore = False`:** Suppress `--create-gitignore` in CLI (reject with exit code `2` if combined with `--repo-mode`) and lock/disable the GUI toggle. If a pre-existing `.gitignore` inside `handoff_root` or an ancestor hides the handoff folder, treat it as a **blocking ignore conflict** requiring explicit developer resolution — never silently delete or overwrite a `.gitignore`.
2. **Lock output destination:** Disable the arbitrary external output picker and `use_subfolder` override. Destination must resolve beneath canonical `repository_root` using path-component containment (not string-prefix checks), must never resolve to `repository_root` itself, and must pass case-insensitive collision checks (Windows/macOS) and `_assert_no_reparse_points_in_path` (PR #45).
3. **Preserve non-Repository Mode:** When Repository Mode is off, existing output selection, `--create-gitignore`, and exact-byte splitting remain byte-identical.

### Replace-in-Place Publication State Machine (Same-Volume Staging)

**Final artifacts** are never written outside `repository_root`. **Transient staging** lives as a sibling directory **on the same volume inside `repository_root`** (`.riri-handoff-stage-<run_id>/`) so renames never hit cross-volume `EXDEV` / `WinError 17`. Because neither POSIX `rename()` nor Windows `os.replace()` can atomically replace an existing non-empty directory, publication uses an explicit five-step fail-closed state machine:

1. **Crash-Recovery Preflight:** Check `<repository_root>/` for orphaned `.riri-handoff-stage-*` or `.riri-handoff-prev-*` directories from a killed process or power loss. Surface an explicit recovery/reclamation action so interrupted temp directories are never silently committed to Git.
2. **Fail-Closed Ownership Preflight:** If `handoff_root` already exists:
   - Verify it carries a valid Riri ownership marker (`.ai-code-splitter-root.json`) and check all tracked contents against the previous `handoff-manifest.json`.
   - If the folder is unowned, or contains unknown user files or user-modified Riri files, **abort fail-closed** and require explicit user confirmation/cleanup. Never attempt silent hybrid merge-in-place or silent deletion of user data.
3. **Stage & Verify:** Write all packs and metadata into `.riri-handoff-stage-<run_id>/`, verify reconstructed hashes, and write `handoff-manifest.json` **last** as the sole completeness marker.
4. **Pre-Commit Revalidation (TOCTOU Guard):** Immediately before swap, re-run `_assert_no_reparse_points_in_path` on `repository_root`, `handoff_root`, and staging, and re-verify SHA-256 hashes of every split source file against the bytes actually partitioned. If any source mutated mid-run, abort and delete staging (preserving the previous valid handoff).
5. **Two-Phase Swap with Rollback:**
   - Move existing `handoff_root` -> `.riri-handoff-prev-<run_id>` (if present).
   - Move `.riri-handoff-stage-<run_id>` -> `handoff_root`.
   - Delete `.riri-handoff-prev-<run_id>`.
   - If step 5b fails (e.g., Windows `WinError 5`/`WinError 32` file handle lock), restore `.riri-handoff-prev-<run_id>` -> `handoff_root`, remove staging, and report the failure.
   - *Explicit guarantee:* Publication provides exception rollback and crash-recoverable consistency; the brief non-atomic window between steps 5a and 5b on Windows is explicitly acknowledged and handled by Step 1 on the next run.

### Advisory Developer Git Hygiene (Manual Only)

`README_FOR_AI_AUDIT.md` and UI tooltips may suggest (never automate):
- Committing handoffs to a dedicated ephemeral audit branch (e.g., `audit/riri-handoff`) rather than `main` to avoid long-term history churn;
- Regenerating immediately before an audit rather than on every code commit;
- Optionally adding `riri-ai-handoff/** linguist-generated=true` in `.gitattributes` to collapse generated diffs on GitHub.

---

## 7. CLI, Profile Persistence & Preset Compatibility Contract

### CLI Contract (`riri split` / `verify` / `join` / `clean`)

- New flags on `split`:
  - `--repo-mode`: Enable Repository Mode for the selected source directory.
  - `--repo-handoff-dir <rel-path>`: Optional validated repo-relative handoff directory (default: `riri-ai-handoff`).
  - `--include-untracked`: Explicit opt-in to include Git-untracked files when Git tracked status is known.
- Invalid flag combinations (`--repo-mode` with `--create-gitignore`, external `--output`, or `--use-subfolder`) fail closed with exit code `2`.
- **Pipeline parity:** `Estimate`, `split --dry-run`, and `split` must share the exact same inventory/exclusion planner so previews match generated output.
- **Command compatibility:** `verify`, `join`, and `clean` must operate cleanly on `riri-ai-handoff/` and its `packs/*_part` directories.
- **Exit codes:** Align with existing `engine.py` conventions (`0` = success, `1` = integrity/stale check failure, `2` = unsafe path / ignore conflict / policy or CLI violation, `3` = confirmation required for broad run or prior modified/unowned output).

### Profile Persistence (`src/riri_splitter/profiles.py`)

- `normalize_profile()` adds backward-compatible keys with safe defaults: `repo_mode: False`, `repo_handoff_dir: "riri-ai-handoff"`.
- **Never persist `repository_root` in `profiles.json`:** Always re-derive and revalidate `repository_root` from the active `source` path whenever a profile loads, switches, or changes source, eliminating cross-profile root leakage.

### Default Preset Scope (Separate & Unchanged)

- PR #44 (**merged**) implemented the non-destructive transient Default preset (`make_default_preset()`).
- PR #47 (**open, CI 8/8 passing**) places it as **6 · Default** alongside persistent **Project 1–5**.
- Repository Mode must not add a competing Default control or alter profile-store semantics. Applying `6 · Default` resets working `repo_mode` to `False` transiently without mutating any saved slot.

---

## 8. Consolidated Threat Model & Risk Matrix

| Risk | Failure Mode | Required Mitigation |
|---|---|---|
| **Handoff hidden from Git** | `--create-gitignore`, repo `.gitignore`, or global exclude hides `riri-ai-handoff/` | Force `create_gitignore=False`; run read-only `git check-ignore` preflight; fail closed on known ignore conflict; disclose global-exclude uncertainty |
| **Self-ingestion loop** | Riri scans active or renamed prior handoff / staging folders as source | Exclude by configured path **and** Riri ownership marker + `.riri-handoff-stage-*` / `.riri-handoff-prev-*` prefixes |
| **Untracked / ignored secret leak** | Local private/untracked file or malformed `.gitignore` target gets committed into `riri-ai-handoff/` | Fail-closed `.gitignore` parsing; exclude untracked files by default; `SECRET_PATTERNS` warn-only preflight; explicit permanent-history warning |
| **Local PII / path leakage** | Absolute paths (`C:\Users\...`), drive letters, or hostnames enter committed metadata | Enforce repo-relative POSIX paths only; automated regression test rejecting absolute/user paths |
| **Schema / tool fork** | New part format breaks `Verify`, `Join`, `Clean`, or collides with `manifest.json` | Compose over existing `*_part` + Issue #46 Index v3; name repo manifest `handoff-manifest.json` |
| **Windows publish failure / crash** | Cross-volume `EXDEV`, non-atomic dir swap, or `WinError 5`/`32` leaves corrupt or missing handoff | Same-volume sibling staging inside repo, fail-closed ownership preflight, two-phase swap + rollback, manifest-last completeness, next-run crash reclamation |
| **Data loss on replacement** | Regeneration deletes user notes or manually edited files in `riri-ai-handoff/` | Fail-closed ownership & hash check before swap; preserve unknown/modified files and require explicit user action |
| **False stale alarms (CRLF/LF)** | Windows CRLF working tree hashes mismatch Git LF blobs on GitHub/Linux | Store both `source_sha256_raw` and `source_sha256_lf` + `detected_eol` in `handoff-manifest.json` |
| **Mid-run source mutation (TOCTOU)** | Source edits during scan produce mismatched manifest/parts | Re-validate reparse points and source SHA-256 immediately before swap; abort on drift |
| **Untrusted `.git` / path escape** | Symlinked `.git`, UNC `gitdir:` NTLM probe, bare repo, or junction escape | Bounded `.git` file validation, reject UNC/reparse/bare/`.git`-interior paths, reuse `_assert_no_reparse_points_in_path` |
| **Prompt injection** | Repo docs/comments spoof instructions inside `README_FOR_AI_AUDIT.md` | 100% constant Riri-authored instruction sections; zero raw prose excerpts; sanitize all paths; mark repo content untrusted |
| **Context-window / resource exhaustion** | Giant trees, deep paths, huge files, or bloated metadata overflow AI context or RAM | Hard numeric budgets, directory-boundary exclusion rollups, metadata byte ceilings (`8 KiB` / `32 KiB`), keep `--max-file-mb` guard |
| **Nested repo ambiguity** | Submodule or nested Git repo silently mixed into parent handoff | Nearest valid `.git` wins; stop traversal at nested boundary by default; report in overview/exclusions |
| **Scope / profile leakage** | Subfolder silently expanded to repo root, or stale root leaks across profiles | Separate `repository_root` / `scan_scope` / `handoff_root`; never persist `repository_root`; re-derive on every source/profile change |
| **Windows path hazards** | Case-insensitive collisions, `MAX_PATH` overflow, reserved device names | Case-insensitive preflight, sanitized path-derived `stable_source_id` with hash disambiguator, Windows + POSIX CI matrix |

---

## 9. Resolved Design Decisions (7 Original Review Questions)

| # | Question | Locked Decision | Rationale |
|---|---|---|---|
| **1** | Default folder name (`riri-ai-handoff/` vs dot-folder / configurable)? | Default to **`riri-ai-handoff/`**; allow validated repo-relative override via CLI/advanced setting. Ownership & self-exclusion are **marker-based**. | Visible to GitHub and AI globbers (unlike dot-folders such as `.riri/` that some tools hide); marker-based ownership stays safe even if renamed. |
| **2** | Replace in place vs. versioned run folders (`runs/<id>/`)? | **Replace in place** (single active handoff via same-volume two-phase swap + crash reclamation). | Git commits already version snapshots; versioned run folders inside Git multiply repo bloat and cause auditors to read stale runs. |
| **3** | Auto-enable Repository Mode vs. suggest? | **Suggest only**; never auto-enable. | Changing external output to in-repo tracked writes requires explicit developer consent. |
| **4** | Nested repositories / submodules? | **Skip by default**, report boundaries in `repository-overview.md` and `exclusions.json`, allow separate explicit scope. | Prevents mixed-repo provenance ambiguity and accidental tracking of submodule internals. |
| **5** | `.gitignore` semantics & global excludes? | Zero-subprocess `.git` detection; hardened read-only `git check-ignore` at preflight when `git` is present; documented safe subset + **fail-closed** fallback reporting `unknown` global excludes when `git` is absent. | Solves full Git rule fidelity & global excludes when `git` exists while staying strictly fail-closed without `git`. |
| **6** | Task-specific presets? | **Deferred out of scope.** | Avoid blocking Repository Mode; future presets must reuse `make_default_preset()` transient semantics. |
| **7** | User-editable audit objective? | **Deterministic navigation-only guide in v1.0**; optional separate user-owned `AUDIT_OBJECTIVE.md` deferred to v1.1. | Keeps `README_FOR_AI_AUDIT.md` 100% constant, prompt-injection resistant, and cache-friendly. |

---

## 10. Sequenced Implementation Gates & Testable Acceptance Criteria

### Implementation Gates

- **Gate 0 — Prerequisites:**
  1. Merge PR #47 (`6 · Default` layout, CI 8/8 green).
  2. Complete Issue #46 (unified v3 compact index, external manifest, symbol catalog).
  3. Merge this revised specification PR (#43, docs-only) as the frozen v1.0 contract.
- **Gate 1 — Pure Scope & `.git` Detection Module:** Three-path model, hardened `.git` dir/file validator (anti-UNC, anti-reparse, bare-repo & `.git`-interior rejection), bounded parent walk, nested-repo boundary detector, case-insensitive & component containment tests (Windows + POSIX).
- **Gate 2 — CLI & Profile Persistence Contract:** `--repo-mode`, `--repo-handoff-dir`, `--include-untracked`, `create_gitignore=False` enforcement, `profiles.py` backward-compatible normalization without persisting `repository_root`, exit codes, golden non-Repository regression test.
- **Gate 3 — Read-Only Inventory, Fail-Closed Ignore & Planner:** `git check-ignore` / `git ls-files` read-only adapter + fail-closed fallback, tracked vs. untracked guard, numeric budgets, directory-boundary exclusion rollups, monolith candidate surfacing, shared across `Estimate` / `Dry Run` / `Split`.
- **Gate 4 — Same-Volume Publication Engine:** Crash-recovery orphan detection, fail-closed ownership preflight, sibling staging, TOCTOU re-hash & reparse revalidation, two-phase swap + rollback, crash-injection & `EXDEV` tests.
- **Gate 5 — Repository Audit Envelope over Index v3 Packs:** `README_FOR_AI_AUDIT.md` (`<= 8 KiB`), `repository-overview.md` (`<= 32 KiB`), `exclusions.json` (`<= 1 MiB`), `handoff-manifest.json` (dual `raw`/`lf` hashes, zero-PII test), Map-All / Split-Threshold-Only composition, full `verify` / `join` / `clean` compatibility tests.
- **Gate 6 — GUI Integration:** Suggest-only detection banner, **Repository** toggle, 3-path display + optional "Use repository root", locked-override UI for output/`create_gitignore`, preflight summary & untracked-file warning, verified preservation of `Project 1–5` + `6 · Default`.
- **Deferred (v1.1):** Rich automated priority scoring heuristics and optional user-owned `AUDIT_OBJECTIVE.md`.

### Testable Acceptance Criteria (v1.0)

- Valid `.git` directories and valid local `gitdir:` files are detected without invoking `git`; symlinked `.git`, UNC `gitdir:`, bare repos, and `.git`-interior selections are rejected.
- Selecting a nested subdirectory preserves `scan_scope != repository_root` unless the developer explicitly clicks "Use repository root", and records `scan_scope_rel` in `handoff-manifest.json`.
- **Final** artifacts never leave `repository_root`; **transient** staging lives on the same volume inside `repository_root` and orphaned staging/backup directories are detected and reclaimed after simulated crashes.
- Repository Mode forces `create_gitignore=False`, refuses to publish while a known ignore rule hides `handoff_root`, and fails closed (excludes, never includes) on malformed ignore files.
- Untracked files are excluded by default when Git tracked status is known (opt-in required), and Riri never runs Git write operations or modifies source/project files.
- Marker-based self-exclusion skips active and renamed prior handoff folders plus staging/backup directories.
- Small files are mapped in `repository-overview.md` and `handoff-manifest.json` without duplication; only threshold-exceeding/selected monoliths emit `*_part` packs; all numeric default budgets and broad-run confirmation thresholds are enforced and tested.
- `handoff-manifest.json` includes both `source_sha256_raw` and `source_sha256_lf`, zero-based half-open byte ranges, and **zero** local absolute paths, drive letters, usernames, or hostnames.
- Shipped `verify`, `join`, and `clean` commands operate cleanly on `riri-ai-handoff/`, and non-Repository Mode remains byte-identical on golden regression tests.
- All unit and regression tests pass across the Ubuntu/Windows × Python 3.10/3.12/3.13/3.15 CI matrix; interactive Windows GUI behavior is verified separately.
