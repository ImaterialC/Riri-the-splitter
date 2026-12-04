# Review of Feedback_v4 and Hybrid Output Decisions

This document records the review of the five AI feedback files in the Feedback_v4/ directory and the comparison of the supplied V1 and V4 Misora reference outputs.

## Test fixture

- Source: ImaterialC/Misora-Editor — misora.py
- Reference V1: ImaterialC/Misora-Reference/misora_parts/00_INDEX_misora.md
- Reference V4: ImaterialC/Misora-Reference/misora_partsv4/misora.py.parts/
- Requested line ceiling: 600 lines per part
- Source size in the V4 manifest: 24,390 lines, 1,151,090 bytes, approximately 319,539 tokens
- V1 index: 46 parts
- V4 reference: 50 parts; the configured line ceiling was 600, but the byte and estimated-token budgets also constrained the actual boundaries.

The outputs are reference artifacts, not importable Python modules. A fragment that begins or ends inside a function is not independently executable.

## What the reviewers agree on

1. **Navigation must start from INDEX.md.** An AI should be able to search for a class or method and jump directly to the part(s) containing it. Requiring the AI to inspect dozens of sidecars or a multi-megabyte manifest before finding a method defeats the purpose of splitting.
2. **Keep source fragments clean.** Generated comments or metadata headers must not be inserted into .py part bytes. Metadata belongs in the index, manifest, and separate context files.
3. **Context should be selective and low-noise.** Imports, constructor-wide attributes, and global facts should be recorded once per source, not duplicated in every part. Local temporary variables are not useful entries in an AI symbol map.
4. **Cross-part functions need an explicit map.** If a method crosses two or more boundaries, the index must show all affected parts. A context note should explain the enclosing scope and boundary status.
5. **Integrity matters as much as navigation.** Full SHA-256 values, deterministic part order, verification, and lossless join must remain available. The old V1 display hashes and injected source headers should not return.
6. **A splitter is not a refactor.** The output should say clearly that parts are reference fragments; the authoritative source and actual editable implementation remain the original source file unless a user deliberately reconstructs it.

## Differences in the AI recommendations

- **GPT and Qwen** prefer V4's integrity and context model, but recommend a project-wide symbol map, cross-part navigation, and less repetitive context metadata. Their feedback is substantially overlapping, so they are not treated as two independent measurements of the same issue.
- **Gemini** prefers V1 as delivered for direct index navigation and predictable reading cost. It identifies duplicated imports, constructor attributes, and local variables as major sources of V4 context bloat, and proposes a hybrid.
- **Grok** prefers V4's clean source bytes and verification, but flags the oversized manifest/sidecars, the split of MisoraApp.on_replace_all(), and the Git line-ending mismatch.
- **Meta** prefers V4 for triage and machine-verifiable metadata, while warning that sidecars can become stale, fragments are not executable units, and the true maintainability solution for a monolith is a later module refactor rather than ever-larger context packages.

The combined recommendation is **V4 integrity + V1-style navigation + compact, on-demand context**. This is not a rollback to V1 and not an endorsement of every V4 artifact.

## Specific findings

### V1

Strengths:
- The index exposes symbol/function names and original line positions directly.
- It is comparatively simple to consume without loading auxiliary context files.

Weaknesses:
- The supplied index has 46 parts, but its symbol list is truncated in some rows (for example, (+N)) and at least one part has no useful symbol label.
- V1's part09 contains only 25 lines, while part30 contains 636 lines and exceeds the requested 600-line ceiling.
- Generated header comments inside part files change the source byte stream and shift line interpretation.
- The abbreviated hashes shown by V1 are not sufficient for the current full-integrity workflow.

### V4

Strengths:
- The 50 part files are clean source fragments without generated headers.
- The manifest contains full hashes, byte ranges, parser status, and per-part metadata.
- Sidecars can identify the enclosing scope and provide read-only neighboring excerpts.
- Local generation validates byte-exact reconstruction before publishing output.

Weaknesses:
- The index table puts a separate bullet link below each table row, which breaks the Markdown table structure.
- The index does not expose class/function names, so a user cannot jump directly to a method such as on_save from INDEX.md.
- The manifest is 2,446,814 bytes in the published reference tree. The sidecars repeat source-wide imports and constructor attributes, and include many function-local assignments that are not useful navigation entries.
- Part 032 and Part 033 divide MisoraApp.on_replace_all() at the control-statement boundary. This is a real example of a large method crossing the part limit; the cross-part map must make it discoverable.
- A 600-line setting is only one constraint. In this fixture, the configured 9,000-token and 65,536-byte budgets also influenced boundaries, so a typical part is shorter than 600 lines. The limit is not a promise that all parts will be exactly 600 lines.

### Git line-ending conversion — integrity caveat

The V4 manifest records a CRLF source stream of 1,151,090 bytes and 24,390 CRLF newlines. The current GitHub blob for Misora-Editor/main/misora.py is LF-normalized: 1,126,700 bytes and 24,390 LF newlines. The Reference repository's .gitattributes explicitly applies *.py text eol=lf, so the published part blobs are also smaller than the raw-byte sizes recorded in the manifest (for example, part 001: 20,375 bytes in the manifest versus 19,870 bytes in the Git tree).

This does **not** disprove the local splitter's pre-publication byte-exact check. It demonstrates that Git's later text normalization can change the committed bytes after generation. A pack generated from a CRLF working copy and committed under LF-normalizing attributes may not pass byte-exact Verify/Join after clone. Generate committed reference packs from the canonical LF working representation in that repository, then verify the staged/checked-out artifacts. Do not silently rewrite or shorten checksums to mask this conversion.

## Hybrid changes in this branch

- Add a full **Symbol jump map** to the per-source INDEX.md in both Compact and Extended output.
- Add **Cross-part symbols** so functions spanning multiple parts link to all affected chunks.
- Fix the Extended index table so source links are cells in the table rather than detached bullet lines.
- Omit function-local assignments from the symbol inventory while retaining module/class-level declarations.
- Move shared imports and constructor attributes to the single per-source README_AI.md; do not repeat them across every *.context.md.
- Keep per-part context notes focused on enclosing scope, overlapping declarations, limited call/caller hints, and a bounded neighboring excerpt. Normalize signatures so CR characters do not leak into Markdown.
- Make multi-file subpart/ grouping a profile setting. The default remains on to preserve the behavior users already have; off writes each source's .parts folder directly under the selected output root. The separate Use subfolder setting remains independent.
- Restore optional .gitignore generation as a separate profile setting, default off. The generated rule is only a Git convenience. Existing .gitignore files are never overwritten.
- New profiles default to Compact output and zero neighboring context lines; explicit profile choices remain persisted.
- Move Compact mode's machine-readable integrity payload out of the AI-facing INDEX.md comment and into a separate `.riri-integrity.json` file. INDEX.md now contains navigation-relevant source/part data and symbol links; full SHA-256 values stay in the machine file. The loader retains backward compatibility with older Compact indexes that embedded JSON.
- Slim new Extended manifests to source-level declarations and part integrity/range records. Keep detailed runtime/call/scope context out of the default AI reading path; context sidecars remain optional.
- Add timestamped phase logs, per-file/whole-run elapsed time, actual output artifact sizes, token-cost inventory, and an explicitly heuristic root-index → source-index → symbol-part reading simulation.
- Make each project index row link directly to the corresponding per-source INDEX.md, so the simulated project → source → symbol-part route is actionable.
- Compress the GUI's vertical layout, make the five profile presets single-line/shorter, and align the six action buttons in one compact row.

## Deliberate trade-off: long functions versus hard budgets

A function longer than the configured line/byte/token budgets cannot both remain a single part and obey every hard ceiling. This branch does not silently violate user budgets to keep a function intact. Instead, the index explicitly maps such a function to every part it crosses, and the matching context notes retain its enclosing scope and neighboring code. A future policy may offer a separate, explicit “prefer intact symbols” mode with a documented maximum oversize allowance; it must never be introduced as an invisible exception to the current budgets.

## Reading order for AI agents

1. Read the per-source INDEX.md and search the Symbol jump map.
2. Follow only the relevant part links.
3. Read the corresponding context note(s) for enclosing scope and boundary details.
4. Read README_AI.md once for shared imports and constructor-level hints.
5. Treat manifest.json as a machine/integrity artifact, not a first-pass AI context document.
6. Verify any important claim against the authoritative source file and its actual current line endings.


## Follow-up: token-aware output and run reporting

The generated `.riri-integrity.json` (Compact) and `manifest.json` (Extended) are maintenance artifacts for Riri, not first-pass AI context. Compact INDEX.md no longer embeds their serialized JSON. Legacy Compact folders remain supported by Verify/Join/Clean and are not rewritten merely by reading them.

New output summaries distinguish (a) bytes and estimated tokens in source fragments, (b) AI-facing Markdown indexes/guides/optional sidecars, and (c) machine-only integrity metadata. The Markdown symbol map omits repeated SHA-256 strings; Verify/Join still validate their full values from the machine metadata. The simulated lookup path includes the relevant index chain and only the part(s) mapped to one symbol; its average is compared with a whole-source read. Dependencies beyond the indexed symbol are intentionally excluded and must be followed when a task requires them. Token values are rough lexical estimates, not exact counts for any model tokenizer.
