# Changelog

All notable changes to **Riri Splitter** (`ImaterialC/Riri-the-splitter`) are documented in this file, reconstructed from the archived single-file scripts (`archive/legacy-v3/`), the automated PR version ledger (`.github/version-bumps.log`), and merged pull requests on `main`.

> **Versioning note:** Since `v4.0.1`, `.github/workflows/version-bump-after-merge.yml` increments the patch version automatically after each merged pull request on `main` and appends an entry to `.github/version-bumps.log`.

---

## Era 5 — Post-Audit Stabilization (`v4.0.63` – `v4.0.69`)

| Version | Date (UTC) | PR | Summary |
| :--- | :--- | :--- | :--- |
| **4.0.69** | 2026-12-10 | #84 | Add stdlib-only PEP 621 `pyproject.toml` (`riri` / `riri-gui` entry points, dynamic `VERSION`), minimal `riri_splitter.cli:main` wrapper, align `README.md` with `SHA-256 (LF)` display semantics, and add packaging/docs regression tests. |
| **4.0.68** | 2026-12-10 | #83 | Harden GUI busy-state locks and run-context tokens, replace unanchored `[OPEN]`/`[CONFIRM]` parsers with strict anchored parsers, add cooperative **Cancel** button + safe close dialog, and surface line/size/token metrics in Estimate view. |
| **4.0.67** | 2026-12-10 | #81 | Fix P1 security & engine issues: fallback `.gitignore` parent-directory negation parity (`!docs/`), host-PII boundary matching for common usernames (`root`/`app`/`runner`/`admin`), Normal Mode `--purge-existing` on `kept`, `make_partition()` single-atom overflow & lowered DP threshold (`2,048`), casefolded `DEFAULT_IGNORED_DIRS`, and `shutil.rmtree(..., onexc=...)`. |
| **4.0.66** | 2026-12-10 | #79 | Resolve all 5 P0 Repository Mode blockers and enable `macos-latest` CI: macOS `/var` OS symlink allowlist (`is_verified_macos_root_symlink`), stage rename collision guards + `.riri-staging/` isolation, initial-publish rollback orphan leak fix, structural doc-banner ledger validation, and proof-based markerless stage reservations (`stage-<32hex>.json`). |
| **4.0.65** | 2026-12-10 | #77 | Eliminate heavy `Clean Output` latency: unify Repository Mode Clean into 1 lock-held `_inspect_folder()`, remove duplicate Normal Mode re-planning, and batch Windows Recycle Bin moves via `trash.move_many_to_trash()` (single `SHFileOperationW` call). |
| **4.0.64** | 2026-12-10 | #74 | Add root `AGENTS.md`, `.codex/agents/{riri-fixer,riri-auditor}.md`, and `Misora-Reference/riri/` plan/report sync protocol. |
| **4.0.63** | 2026-12-09 | #73 | Remove 10 unused images and loose review dumps from `main`. |

---

## Era 4 — Repository Mode v2.0 – v2.2.2 (`v4.0.57` – `v4.0.62`)

| Version | Date (UTC) | PR | Summary |
| :--- | :--- | :--- | :--- |
| **4.0.62** | 2026-12-09 | #72 | **Repository Mode v2.2.2:** pure exact-text `## AI Code Audit — Start Here` doc banner (no HTML comments or blockquotes), automatic `AI_CODE_SLICES.md` suppression when root docs are injected, `SHA-256 (LF)` freshness display parity, neutral titles, and `(over budget: single symbol)` slice markers. |
| **4.0.61** | 2026-12-09 | #70 | **Repository Mode v2.2.1:** opt-in `README.md`/`AGENTS.md` banner injection (`repo_doc_banner.py`), external backups + ledger tracking, `doc_banner_managed` inventory exclusion, Roll-Forward-After-Swap crash recovery, and 2-path Safe Clean (in-place banner strip, never moves user docs to Recycle Bin). |
| **4.0.60** | 2026-12-08 | #69 | **Repository Mode v2.2 (`layout_version: 4`):** lean A2-Scope `index.md`, nested `ClassDef` AST fix, bounded `01_UNSPLIT_SYMBOLS.md`, 1-line AST module docstring summaries in `00_MAP.md`, prefixless semantic folders with `s_` guard, `Source Base HEAD` / `Generated on ref` freshness labels, and dual-lane AI routing. |
| **4.0.59** | 2026-12-08 | #66 | **Repository Mode v2.1 (`layout_version: 3`):** default `ai-code-slices/` folder with top-sorted `00_MAP.md`, semantic folders (`01_<slug>/`), non-executable byte-exact `.txt` slices, merged `index.md`, `AI_CODE_SLICES.md` root pointer, and larger startup greeting font (`Segoe UI 12`). |
| **4.0.58** | 2026-12-08 | #64 | Propagate randomized startup greeting through GUI loading placeholder and auto-switch to the `Estimate` tab after `repo_estimate` completes. |
| **4.0.57** | 2026-12-08 | #63 | **Repository Mode v2.0 (*Ultra-Lean AI Handoff*):** flat numeric `ai-audit/` layout, AI-Only default mode (zero in-repo JSON manifests) backed by external local ledger (`repo_ledger.py`), `README_riri.md` root pointer, optional `--full-integrity` / `--map-hashes`, and `--on-collision=fail\|sibling`. |

---

## Era 3 — Repository Mode v1.0 & v1.1 (`v4.0.43` – `v4.0.56`)

| Version | Date (UTC) | PR | Summary |
| :--- | :--- | :--- | :--- |
| **4.0.56** | 2026-12-07 | #61 | **Repository Mode v1.1:** optional `--no-pack-manifest`, inline backticks replacing `&#95;`, leaner `README_FOR_AI_AUDIT.md`, drop 64-hex SHA from overview, collapse contiguous ranges in `3_SYMBOL_CATALOG.md`, and clipboard pointer/prompt buttons in GUI. |
| **4.0.55** | 2026-12-07 | #59 | **Gate 7B:** `Respect .gitignore` toggle, two-key untracked bypass (`--no-gitignore` requires `--include-untracked`), and clearable `Ignore folders` (default `docs, tests, backups`). |
| **4.0.54** | 2026-12-07 | #58 | **Gate 7A:** fail-closed OS Recycle Bin (`trash.py`: Windows `SHFileOperationW`, Linux FreeDesktop Trash, macOS `~/.Trash`) and complete ownership-verified Clean with `--dry-run` `CleanPlan` preview. |
| **4.0.53** | 2026-12-07 | #57 | **Gate 6.2:** fix split-budget classification (`>= 2` parts in `max_budget`) and directory-level `--ignore` pruning. |
| **4.0.52** | 2026-12-06 | #56 | **Gate 6.1:** fix Repository Mode settings tab clipping on Windows. |
| **4.0.51** | 2026-12-06 | #55 | **Gate 6:** integrate Repository Mode v1.0 into GUI (`Repository` tab, background scope probing, typed decision/publish protocol). |
| **4.0.50** | 2026-12-06 | #54 | **Gate 3.1:** switch Git visibility probe to stock Git stdin invocation. |
| **4.0.49** | 2026-12-06 | #53 | **Gate 5:** Repository audit handoff envelope (`repo_handoff.py`, `riri-ai-handoff/`, overview/exclusions/manifest artifacts, dual raw/LF SHA-256, Zero-PII checks, `verify --check-stale`, `clean`). |
| **4.0.48** | 2026-12-06 | #52 | **Gate 4:** same-volume handoff publication engine (`repo_publish.py`, external cross-process lock, staging, two-phase swap, rollback, and crash recovery). |
| **4.0.47** | 2026-12-06 | #51 | **Gate 3:** read-only Repository Mode inventory planner (`repo_inventory.py`, `git check-ignore`/`ls-files` + fallback `.gitignore`, Map-All / Split-Threshold-Only). |
| **4.0.46** | 2026-12-06 | #50 | **Gate 2:** fail-closed Repository Mode CLI preflight and flag validation. |
| **4.0.45** | 2026-12-05 | #49 | **Gate 1:** pure repository scope detection (`repo_scope.py`, 3-path model, zero-subprocess `.git` marker validation). |
| **4.0.44** | 2026-12-05 | #48 | Rework AI navigation index to **Index v3** (`0_INDEX_<source>.md`, `1_MANIFEST.json`, `3_SYMBOL_CATALOG.md`). |
| **4.0.43** | 2026-12-05 | #43 | Consolidated Repository Mode v2 specification proposal after multi-AI audit. |

---

## Era 2 — v4 Desktop Rebuild & Hardening (`v4.0.1` – `v4.0.42`)

| Version | Date (UTC) | PR | Summary |
| :--- | :--- | :--- | :--- |
| **4.0.42** | 2026-12-05 | #47 | Place `6 · Default` in the sixth preset slot. |
| **4.0.41** | 2026-12-05 | #45 | Reject ancestor reparse points in Split/Clean and cover Python 3.11+ `TryStar` (`except*`) AST traversal. |
| **4.0.40** | 2026-12-05 | #44 | Add non-destructive transient `Default` preset isolated from saved Project 1–5 profiles. |
| **4.0.39** | 2026-12-05 | #40 | Document output-path ancestor and `TryStar` audit findings. |
| **4.0.38** | 2026-12-05 | #41 | Add character-inspired randomized Riri startup greetings. |
| **4.0.37** | 2026-12-04 | #38 | Preserve user-renamed Riri outputs while restoring canonical destinations and active cache reuse. |
| **4.0.36** | 2026-12-04 | #37 | Reject path-traversal and NUL filenames inside part manifests. |
| **4.0.35** | 2026-12-04 | #36 | Abort and report nested filesystem reparse scan errors during Clean. |
| **4.0.34** | 2026-12-04 | #35 | Fail closed when filesystem safety scans or symlink metadata checks are incomplete. |
| **4.0.33** | 2026-12-04 | #34 | Make Purge reversible (restore previous output on replacement failure) and bound large-source planning. |
| **4.0.32** | 2026-12-04 | #33 | Recognize renamed split outputs by manifest identity and add confirmed **Purge** / **Check Integrity** choices. |
| **4.0.31** | 2026-12-04 | #32 | Reject symlinked targets and linked ancestors in Verify and Join. |
| **4.0.30** | 2026-12-04 | #31 | Enforce ordered index-first filenames (`0_INDEX_*`, `1_MANIFEST.json`), collision-safe allocation, contextual `Open Folder`, and restore historical v2/v3 archive. |
| **4.0.29** | 2026-12-04 | #30 | Scope sensitive-path detection relative to the selected source root. |
| **4.0.28** | 2026-12-04 | #28 | Keep compact output sidecar-free while preserving `INDEX.md` and Verify/Join integrity. |
| **4.0.27** | 2026-12-04 | #27 | Embed compact integrity metadata in `INDEX.md` and default legacy profiles to compact mode. |
| **4.0.26** | 2026-12-04 | #26 | Respect Markdown fenced-code delimiter rules during heading detection. |
| **4.0.25** | 2026-12-04 | #25 | Refuse symlinked Join output targets. |
| **4.0.24** | 2026-12-04 | #24 | Reject symlinked output roots before writing. |
| **4.0.23** | 2026-12-04 | #23 | Return non-zero exit status when all split candidates are skipped. |
| **4.0.22** | 2026-12-04 | #22 | Recognize preserved refresh backups safely during Clean. |
| **4.0.21** | 2026-12-04 | #21 | Prevent long-name output collisions and preserve cache validity across patch upgrades. |
| **4.0.20** | 2026-12-04 | #20 | Use a single relative project source list in split logs. |
| **4.0.19** | 2026-12-04 | #19 | Reject symlinked output parents before writing parts. |
| **4.0.18** | 2026-12-04 | #18 | Bound profile store read size during startup. |
| **4.0.17** | 2026-12-04 | #17 | Quote GUI batch launcher command for paths containing spaces. |
| **4.0.16** | 2026-12-04 | #16 | Reject symbolic links and junctions selected as source roots. |
| **4.0.15** | 2026-12-03 | #15 | Spool complete GUI activity log history with bounded memory. |
| **4.0.14** | 2026-12-03 | #14 | Move filesystem/drop probes off Tk main thread and serialize atomic profile saves with cross-process lock. |
| **4.0.13** | 2026-12-03 | #13 | Apply original Riri artwork (`Riri.ico`, `Riri.png`) to app and desktop shortcut. |
| **4.0.12** | 2026-12-03 | #12 | Keep Windows launchers at repository root with normalized path setup. |
| **4.0.11** | 2026-12-03 | #11 | Stage GUI startup (`bootstrap.py`) and organize repository into `src/riri_splitter/`, `tests/`, `docs/`. |
| **4.0.10** | 2026-12-03 | #10 | Defer heavyweight imports until after first paint, protect corrupt profile stores, reject special files, and support explicit UTF-16/32 detection. |
| **4.0.9** | 2026-12-03 | #9 | Compact utility-first window, Estimate, and Log UX. |
| **4.0.8** | 2026-12-03 | #8 | Share safe source scanning between Estimate and Split, validate exact-part feasibility, exclude credential paths, and fix AI route accounting. |
| **4.0.7** | 2026-12-03 | #7 | Add timestamped run report, token-aware split summary, sanitized split logs/indexes, and lean compact integrity output *(includes intermediate in-branch bump `4.0.6`)*. |
| **4.0.5** | 2026-12-03 | #6 | Eliminate split-time DP scope scanning bottleneck causing freezes on large files. |
| **4.0.4** | 2026-12-03 | #4, #5 | Harden Windows junction handling, bound manifest reads, separate part ownership from byte-integrity checks (#4), and land stacked split performance + unbuffered `-u` live progress improvements (#5). |
| **4.0.3** | 2026-12-03 | #3 | Rework workspace into `Project`, `Estimate`, and `Log` tabs, escape `%` in argparse help, and add Python 3.15 CI. |
| **4.0.2** | 2026-12-03 | #2 | Feedback-driven v4 polish: `Split` & `Options` tabs, 10% structural line tolerance, `<stem>_part` naming, and compact dashboard dimensions. |
| **4.0.1** | 2026-12-03 | #1 | **Riri Splitter v4 rebuild:** one-screen Tkinter GUI with 5 persistent project profiles, CLI/GUI launchers, native Windows Explorer drag-and-drop, per-part budget estimator, compact vs. extended output modes, and centralized `version.py` + automated patch-bump CI. |

---

## Era 1 — Single-File Windows `.bat` Editions (`v1` – `v3.1`)

Preserved under `archive/legacy-v3/` for historical reference:

- **v3.1.0 (`AI_Code_Splitter_v3.1_SingleFile.bat`):** Restored the interactive double-click wizard, Tkinter Browse dialogs, Explorer drag-and-drop, and fixed `--parts` strategy on top of the v3.0 byte-preserving engine (`py -3` with `python` fallback).
- **v3.0.0 (`AI_Code_Splitter_v3.0_SingleFile.bat`):** Lossless, byte-preserving architecture separating pure source part bytes from `*.context.md`, `manifest.json`, `INDEX.md`, and `README_AI.md`; DP partitioning over 3 budgets (600 lines / 64 KiB / ~9,000 heuristic tokens); `split`, `verify`, `join`, and `clean` CLI subcommands; call-graph hints, sensitive-file filtering, and atomic staging.
- **v2.0 (`ai_code_splitter_v2.bat`):** *Smart Code Splitter & Folder Scanner* — recursive folder scanning or single-file splitting, multi-language boundary detection (Python AST + JS/TS, SQL, Shell, C-like regexes), balanced thresholds (500 lines / 25 KB, max 1,000 lines), `PREV`/`NEXT`/`SCOPE`/`SYMS` headers, `INDEX.md` + `index.json` + `AI_SPLIT_INDEX.md`, SHA-256 incremental cache, `--dry-run`, and `--clean`.
- **v1 (`split_code_for_ai.bat`):** Initial 175-line polyglot batch + Python AST splitter for single monolith files (default 1,500 lines or fixed part count), writing `*_parts/` with inline symbol headers and `00_INDEX_<stem>.md`.
