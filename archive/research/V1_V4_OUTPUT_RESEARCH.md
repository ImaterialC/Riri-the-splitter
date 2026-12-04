# V1 vs V4 Output Research

This is a repository-source comparison, not a reconstruction from chat recollection. The references below are the exact archived files in the repository's current `main` branch and the current V4 implementation on `v4/ux-first-rebuild`.

## 1. Primary sources inspected

| Generation | Repository file | What it establishes |
|---|---|---|
| V1 | [Old Version/split_code_for_ai.bat](https://github.com/ImaterialC/Riri-the-splitter/blob/main/Old%20Version/split_code_for_ai.bat) | Original single-file, compact index-oriented workflow |
| V2 | [Old Version/ai_code_splitter_v2.bat](https://github.com/ImaterialC/Riri-the-splitter/blob/main/Old%20Version/ai_code_splitter_v2.bat) | Recursive folder workflow, structured part metadata, JSON index |
| V3.0 | [Old Version/AI_Code_Splitter_v3.0_SingleFile.bat](https://github.com/ImaterialC/Riri-the-splitter/blob/main/Old%20Version/AI_Code_Splitter_v3.0_SingleFile.bat) | Single-file packaging and integrity evolution |
| V3.1 | [Old Version/AI_Code_Splitter_v3.1_SingleFile.bat](https://github.com/ImaterialC/Riri-the-splitter/blob/main/Old%20Version/AI_Code_Splitter_v3.1_SingleFile.bat) | Interactive wizard and byte-preserving engine generation |
| V3.1 guide | [Old Version/README_AI_CODE_SPLITTER_v3.1_ID.md](https://github.com/ImaterialC/Riri-the-splitter/blob/main/Old%20Version/README_AI_CODE_SPLITTER_v3.1_ID.md) | User-visible V3.1 workflow and guarantees |
| V4 | [riri_engine.py](https://github.com/ImaterialC/Riri-the-splitter/blob/v4/ux-first-rebuild/riri_engine.py), [riri_estimator.py](https://github.com/ImaterialC/Riri-the-splitter/blob/v4/ux-first-rebuild/riri_estimator.py), and [riri_gui.py](https://github.com/ImaterialC/Riri-the-splitter/blob/v4/ux-first-rebuild/riri_gui.py) | Current part generation, index/manifest/context output, and estimate UI |

## 2. What V1 actually generated

The archived V1 program is `Old Version/split_code_for_ai.bat` (blob SHA `f85eb2344acf1bab3edeccc312003358bd456f45`).

### Workflow and scope

- Processes one source file, not a project folder.
- Its built-in default source is `D:\\Misora-Editor\\misora.py`.
- Writes under a `Misora-Reference` folder beside the script, then creates `<source-stem>_parts`.
- Offers maximum-lines splitting (default 1,500 lines) or a fixed part count.
- Uses Python AST for top-level definitions and direct class children; if parsing fails it falls back to blank-line boundaries.
- Produces source-part files and one `00_INDEX_<stem>.md` navigation file.
- There is no `manifest.json`, no per-part `.context.md`, no AI reading guide, and no root-level project index/ownership marker.

### What the index contained

The index includes:
- Source name, total physical lines, and source byte count.
- A SHA-256 prefix of 16 hexadecimal characters for the source.
- One row per part with filename, original line span, line count, output byte count, and a short list of symbols.
- Each source-part header repeats a 12-character source SHA prefix and the symbols in that part.

This explains the V1 feeling of a simple output: the navigation index is the main companion artifact rather than a group of sidecars and JSON files.

### V1 limitations that must not be reintroduced

- It decodes using UTF-8 with replacement and normalizes CRLF/CR to LF before splitting. Its generated part bytes are therefore not guaranteed to match the original bytes.
- It prepends descriptive comments to each part. Those headers are not original source bytes.
- It only accepts one file and is Python-AST-oriented.
- It shows truncated SHA prefixes rather than the full SHA-256 digest.
- It does not provide the current V4 verify/join workflow or ownership-safe cleanup contract.
- Its boundary discovery is intentionally much simpler than V4.

**Conclusion:** retain V1's compact presentation, not its implementation or integrity limitations.

## 3. What changed by V2 and V3.1

V2 expanded the program into recursive folder scanning and a polyglot set of source formats. Its source defines structured per-file and per-part records, token estimates, symbol/scope/import metadata, and named Markdown/JSON indexes. It deliberately introduced more generated metadata to make folder-scale projects easier for AI to navigate.

V3.1's archived guide documents a more complete workflow: folder or file input, explicit output selection, Split/Dry Run/Clean, maximum-budget or fixed-part strategies, drag-and-drop, CLI access, and integrity-aware output. It explicitly says source part files contain original bytes while context and metadata are kept in sidecars.

This history matters: the user is not asking to discard the V4 engine or go back to V1's constraints. The request is for a user-selectable output density.

## 4. Current V4 output behavior

Current V4 creates two output levels.

### Output root

For the selected output parent, the root receives `.ai-code-splitter-root.json`, the ownership marker used by safe Clean Output. A project-level `INDEX.md` is created only for folder scans with multiple candidate source files; its paths point to each per-source directory beneath `subpart/`.

Riri does not need or create `.gitignore`. That file only changes Git's treatment of generated files; it is not needed for split/verify/join/clean. The root marker is different: Clean Output refuses to operate on an unmarked output root.

### Per-source part directory

Each source file gets a directory named `<source-name>.parts`. For a folder scan with multiple candidates, all these directories are grouped beneath `subpart/`; each directory contains:

- The exact source-byte part files.
- One `*.context.md` sidecar per part.
- `manifest.json`, which records source/part digests, ranges, parser results, configuration signature, warnings, and related metadata.
- `INDEX.md`, a human-readable source-level part map.
- `README_AI.md`, which explains how an AI should read and edit this set.

The per-source `INDEX.md` displays the source SHA-256, each part's SHA-256, and the line/byte/token map. It remains mandatory in both Compact and Extended modes.

The current V4 manifest is also used by cache validation, Verify Parts, Join Parts, stale-output detection, and Clean Output. Therefore simply hiding or deleting `manifest.json` would break more than display: it would break important maintenance operations.

## 5. Proposed two-level output choice

The GUI control is named **Generate extended AI context (V4)**.

### Enabled — extended V4 context pack

Keep the current V4 behavior:
- Per-part `*.context.md` files.
- `manifest.json`.
- `README_AI.md`.
- Detailed `INDEX.md` with the full source and each part's SHA-256.
- Root ownership marker.
- Project-level root index for folder scans.

### Disabled — compact V1-style index

The per-source directory contains only:
- The byte-exact source-part files.
- One `INDEX.md` with original line ranges, line/byte/token estimates, full source SHA-256, and full SHA-256 for every part.

It does not contain a separate `manifest.json`, `README_AI.md`, or `*.context.md` files.

The compact `INDEX.md` carries an embedded, documented machine-readable metadata block so Verify, Join, cache, stale-output, and Clean remain fully functional. This is an internal index payload, not a separate JSON artifact; the block is size-bounded and schema-validated before maintenance operations.

The root ownership marker remains in both modes because Clean Output uses it to verify the selected output root. No `.gitignore` is generated. The project-level root `INDEX.md` is created only for multi-file folder scans and stays above `subpart/`; each per-source `.parts` directory keeps its own `INDEX.md`.

## 6. Quick Estimate — current gap and intended model

Current V4 `estimate_source()` reads a sample of up to 64 KiB per candidate. It scales sampled line and rough-token counts by file-size ratio for larger files. It then computes a file's projected part count as the maximum of:

- `ceil(estimated_lines / max_lines)`
- `ceil(actual_bytes / max_bytes)`
- `ceil(estimated_tokens / max_tokens)`

This gives a rough total number, but the GUI only displays aggregate metrics. It does not explain which budget caused the count or show per-part projected loads.

### Required estimator result model

Per file, return:
- Estimated total lines, source bytes, and estimated tokens.
- Whether the sample covers the whole file or only a prefix sample.
- Required part count from the line budget, byte budget, and token budget separately.
- The overall part count driver(s).
- Per-part projected line range, line count, bytes, tokens, maximum utilization, and limiting dimension.
- A status and plain-language explanation when the file remains whole or an exact part count is likely infeasible.

The predicted per-part distribution is not the engine's final partition. It should be explicitly described as a balanced planning model; actual part boundaries are selected by V4's AST/semantic-aware partitioner and may differ. Do not imply the estimator has run the complete parser/partition DP when it has only sampled the file.

For an exact-part strategy, compare the requested count with the minimum count implied by all three budgets. Flag a requested count below that minimum before the user starts the split.

## 7. UI language and tooltip intent

Use labels understandable without knowledge of internal architecture:
- **Generate extended AI context (V4)** — checked means more AI guidance and metadata; unchecked means compact index-only output.
- Quick Estimate's table should use “Limiting budget” rather than “failure cause”, since it describes the budget closest to its cap, not an actual error.
- Use “Estimated tokens” everywhere; never call them exact tokens.
- Every actionable control needs a tooltip that explains what it does, what is affected, and any meaningful risk.

## 8. Implementation status on the active branch

The active feature branch implements the compact/extended selector, profile persistence, embedded compact metadata, full per-part checksums, and Compact/Extended Verify/Join/cache/Clean support. Quick Estimate returns per-file and per-part projections and identifies independent Lines/Size/Tokens drivers. The GUI has a scrollable estimate breakdown and a reusable tooltip helper attached to the project controls and primary actions. Automated CI passes on the active branch for Python 3.10, 3.12, and 3.13, including the added Compact/Extended, estimator, cleanup-preservation, and force-refresh tests. Windows-only GUI/Explorer visual verification remains a separate acceptance step.
## 9. Design decision

The target is a **V4 engine with a selectable V1-style compact output**.

Both modes retain byte-exact source parts, complete SHA-256 checksums, and current safety/ownership guarantees. The extended checkbox only controls optional AI-context artifacts and rich metadata files; it must not control data integrity, split correctness, or access to Verify/Join/Clean.


## Follow-up: Compact integrity data is now a separate machine artifact

The original V4 implementation embedded its compact machine payload in an HTML comment inside `INDEX.md`. Although invisible in a rendered Markdown view, the raw text could still be ingested by an AI reader. The current compact format moves that payload to `.riri-integrity.json`, keeping `INDEX.md` focused on source/part ranges, compact symbol navigation, and cross-part links; full SHA-256 values remain in the machine metadata. Older embedded Compact indexes remain readable for compatibility.

New profiles default to Compact output and zero neighboring context lines. Extended output remains available as an explicit opt-in. New Extended manifests are also reduced to the fields needed for integrity, source ranges, and symbol navigation; local-variable inventories and repeated source-wide details are not emitted as routine AI context.

The Split result log now inventories the actual generated files and their byte sizes, estimates tokens separately for source parts and AI-facing Markdown, marks machine-only metadata as excluded from AI reading, and estimates the cost of navigating from a project index to a selected symbol's part(s). These counts are heuristic and do not include task-specific dependency reads or guarantee a provider's token billing.

The project-level INDEX.md now links directly to each per-source INDEX.md. Token reporting labels all counts as heuristic and explains that the symbol lookup simulation excludes additional imports/dependencies not requested by the indexed symbol.

The symbol jump map and per-part table were shortened further by removing repeated full SHA-256 strings and redundant table columns from AI-facing INDEX.md. Full checksums remain in machine metadata and are still used by Verify/Join. Extended output retains its one-time shared imports list in README_AI.md; it does not repeat imports in every per-part context file.
