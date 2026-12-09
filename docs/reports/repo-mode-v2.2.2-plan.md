# Repository Mode v2.2.2 Implementation Plan

**Baseline:** `origin/main` at `e04a044e8a248a6e099872f1e7700445a485930a` (`VERSION = 4.0.61`), Issue [#71](https://github.com/ImaterialC/Riri-the-splitter/issues/71).

**Branch:** `feat/repo-mode-v2.2.2-audit-banner`.

**Scope:** Implement Issue #71 Sections 1–4 within its Section 5 allowlist. Preserve the existing safety rules for exact-case root documents, symlinks/reparse points, hard links, frontmatter, backups, BOM/EOL/mode, publish recovery, Clean order, and source ownership. Use only the Python standard library. Do not edit forbidden version, workflow, launcher, bootstrap, package initializer, profile, or trash files.

## File-by-file plan

### Runtime modules

- **`src/riri_splitter/repo_doc_banner.py`** — Replace marker parsing and marker-version compatibility with canonical comment-free Markdown rendering and exact `injected_text` matching. Validate `handoff_rel` per Issue #71 and render the URL-encoded `00_MAP.md` link. Keep matching outside fenced and indented code blocks, YAML frontmatter handling, and byte-safe read/write safeguards. Injection inserts after valid frontmatter (otherwise at document start) and persists the LF-normalized exact text. Clean/deselection strip accepts exactly one template-plus-separator occurrence and removes it with `replace(..., "")`; zero occurrences means already removed only if the audit heading is absent, otherwise fail closed with exit 3 and manual-removal guidance; duplicates fail closed. Refresh replaces exactly one saved template in place, retaining its location and surrounding edits; first injection fails closed if an unmanaged audit heading already exists. Machine B strips only one exact rendered template for the requested `handoff_rel`. Preserve BOM, CRLF/LF, final-newline state, file mode, and `expected_stripped_sha256` invertibility.
- **`src/riri_splitter/repo_ledger.py`** — Change active and pending doc-injection validation from `banner_sha256` to canonical `injected_text`; validate its type, target/template relationship, normalized LF form, and bounded safe content. Retain `original_sha256`, `expected_stripped_sha256`, `post_inject_sha256`, byte sizes, `handoff_rel`, and backup identity. Keep external ledger and backup safety rules unchanged.
- **`src/riri_splitter/repo_publish.py`** — Persist `injected_text` in active `doc_injections` records and pending publish actions, and carry it through roll-forward/recovery. When at least one document is injected, force `effective_emit_root_pointer = False` and `new_ptr_record = None`; during Phase 2 remove the previously ledger-owned root pointer as part of the swap. Keep the root pointer when banner mode is off or no requested target qualifies, subject to the explicit no-pointer option. Preserve transaction ordering and rollback behavior.
- **`src/riri_splitter/repo_handoff.py`** — In `_build_v2_stage()`, persist `source_sha256_lf` and `lf_hash_applicable` from `hash_source_dual()` on file records and emit both in `1_MANIFEST.json` only for `repo_v2_layout=True`; use the raw digest only when LF normalization is inapplicable. Render the map’s `SHA-256 (LF)` 8-hex value from the LF digest while retaining the raw digest for Verify/Join. Update `00_MAP.md` to the neutral sentinel, trim repeated boilerplate, add the `-path:<handoff_rel>` search exclusion tip, title `01_UNSPLIT_SYMBOLS.md` as `# Unsplit Python Symbols`, and retain existing size bounds and provenance.
- **`src/riri_splitter/repo_scope.py`** — Set `V2_2_MAP_SENTINEL` to `# AI Code Slices Map` and `V2_2_POINTER_SENTINEL` to `# AI Code Slices`; leave v2.1 and older sentinels unchanged.
- **`src/riri_splitter/repo_inventory.py`** — Keep v2.1 sentinels in anti-self-ingestion detection while recognizing the new neutral v2.2 sentinels. Verify detection remains compatible with older generated maps and pointers.
- **`src/riri_splitter/engine.py`** — In `split_one()` manifest generation for Repository v2 layout, include LF digest metadata with the raw source digest retained. Update `render_v2_2_source_index()` line 1 to show `sha256-lf:<12hex>` with the specified inapplicable-only raw fallback. In `## Slices`, annotate single-symbol slices whose byte or token size exceeds its configured maximum with `(over budget: single symbol)`; leave within-budget and multi-symbol labels unchanged.
- **`src/riri_splitter/gui.py`** — Update `build_readme_banner_snippet()` and `build_agents_md_pointer_snippet()` to emit the same plain Markdown templates as the runtime renderer, with no HTML comments, blockquotes, `AI_CODE_SLICES.md`, or product name. Update `check_repo_doc_banners()` to recognize `00_MAP.md` in document text and remove marker-based recognition.

### Focused regression tests (for the implementation phase)

- **`tests/test_repo_doc_banner.py`** — Cover exact single-match removal, duplicates and modified-template Path B refusal, fenced/indented code exclusion, frontmatter placement, refresh in place, Machine B handoff isolation, separators, BOM/EOL/final newline/mode preservation, and digest invertibility.
- **`tests/test_repo_ledger.py`** — Validate `injected_text` in active and pending records and reject missing, malformed, noncanonical, or unsafe template text while retaining backup and digest invariants.
- **`tests/test_repo_publish.py`** — Cover pointer suppression with successful doc injection, pointer retention when mode is off or no docs qualify, deletion of a prior owned pointer during Phase 2, and recovery/rollback of pending doc actions.
- **`tests/test_repo_handoff.py`** — Check LF/raw hash fields in staged records, maps and `1_MANIFEST.json`; verify raw hashes remain available for integrity operations; assert neutral sentinel/title, compact boilerplate, and search tip.
- **`tests/test_repo_scope.py`** and **`tests/test_repo_inventory.py`** — Check the new v2.2 sentinels and continued recognition of v2.1/legacy artifacts.
- **`tests/test_repo_handoff.py`** — Check LF hash display/fallback rules and over-budget single-symbol slice annotations; keep tests within the Issue #71 allowlist.
- **`tests/test_riri_gui.py`** — Check both comment-free snippets match the canonical templates and the read-only check keys on `00_MAP.md`.

### Documentation

- **`docs/technical/SPECIFICATION.md`** — Replace the v2.2.1 HTML-marker banner contract with exact-text `injected_text` behavior, fail-closed cases, and comment-free template rules; document pointer suppression, LF freshness display, neutral sentinels, search tip, and over-budget marker while preserving legacy compatibility and security invariants.
- **`docs/user/GETTING_STARTED.md`** — Update the Repository Mode banner and pointer behavior only where the current user instructions describe the replaced marker or redundant root-pointer flow.
- **`README.md`** — Keep the root README concise; change it only if its existing Repository Mode description becomes inaccurate. The injected runtime banner must remain the plain Markdown template specified above.
- **`docs/reports/repo-mode-v2.2.2-report.md`** — During execution, record the actual files changed, verification commands and results, and any remaining limitations. Do not create or fill this final report until implementation and verification are complete.

## Execution and verification sequence

1. Implement and review the exact-text banner lifecycle and ledger schema together, including recovery payloads.
2. Implement pointer suppression and prior-pointer removal within the existing publication transaction.
3. Implement LF digest propagation and rendering, then neutral titles/search guidance and the oversized single-symbol marker.
4. Update GUI snippets/checking and the behavior documentation; add the focused tests above.
5. Run the Issue #71 verification commands: `PYTHONPATH=src py -3 -m compileall -q src/riri_splitter tests` and `PYTHONPATH=src py -3 -m unittest discover -s tests -v`. Review the final diff against the allowlist and write the execution report.

**Approved implementation adjustments:** Put index display and slice-budget tests in `tests/test_repo_handoff.py`; suppress both newly allocated and prior owned root pointers before staging when documents are injected; ensure `split_one()` LF hashing matches `hash_source_dual()` and index rendering reads limits only from the manifest; neutralize the unsplit-symbol title while preserving v2.1 and previous v2.2 anti-self-ingestion; remove banners by exact LF-canonical text replacement while preserving source line endings and boundary bytes.
