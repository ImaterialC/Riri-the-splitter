# AI-Facing Navigation Wishlist

This is the active wishlist for making Riri easier for AI systems to navigate and audit. Coding agents must read it before proposing or implementing related changes. Keep open items here concise and evidence-driven; do not copy resolved bug histories into this file.

## Shipped baseline — do not re-propose without new evidence

- [x] Keep `0_INDEX_<source>.md` as a compact first-pass entry point instead of embedding hundreds of symbol rows in it.
- [x] Generate a separate `3_SYMBOL_CATALOG.md` containing the searchable declaration map and cross-part symbol links.
- [x] Keep context sidecars on demand: the index links the exact sidecar for each part, and AI instructions must not assume one filename suffix.
- [x] Keep machine-only integrity metadata outside the AI-facing index.
- [x] Validate the generated symbol catalog together with the index and source parts during Verify/Join and cache/ownership checks.
- [x] Preserve legacy output reading and verification when changing the index format.

## Open wishlist

### 1. Feature and subsystem navigation map

Generate an optional map that groups relevant source declarations into recognizable product areas or subsystems, so an AI can start from a feature-level audit request rather than guessing method names.

Acceptance requirements:
- Link every suggested area to concrete symbols and source parts.
- Distinguish parser-confirmed structure from heuristic grouping; expose confidence or evidence.
- Never infer a feature solely from a symbol name and present it as fact.
- Keep this map separate from the compact primary index and load it only when useful.
- Work across supported languages and degrade clearly when reliable grouping is unavailable.

### 2. Task-scoped AI context pack

Provide an on-demand way to assemble a bounded reading pack for a specific audit task, symbol, or feature.

Acceptance requirements:
- Include the relevant source part(s), exact context sidecars when available, enclosing declarations, and useful callers/callees or imports.
- Include every part needed when a class/function crosses a split boundary.
- Respect a user-selected estimated-token budget without silently truncating required source; report when the request cannot fit.
- Record source SHA-256, part hashes, original line ranges, parser status, and unresolved dependency gaps.
- Never modify source files or treat context excerpts as authoritative source.

### 3. Project-wide dependency and symbol navigation

Extend navigation across files when a folder/project is split, not only within one monolithic source file.

Acceptance requirements:
- Link imports and resolvable cross-file references to their source files and symbols.
- Separate confirmed static relationships from heuristic or unresolved dynamic relationships.
- Do not claim a complete runtime call graph where callbacks, reflection, dynamic dispatch, or runtime-generated names prevent certainty.
- Keep the project index concise and place detailed maps in on-demand artifacts.

### 4. Navigation quality regression fixtures

Maintain representative large-monolith and multi-file fixtures that test AI navigation quality as well as byte integrity.

Acceptance requirements:
- Assert that the primary index remains bounded as symbol counts grow.
- Verify all index/catalog/context links resolve to generated files and valid source part ranges.
- Test symbols spanning multiple parts, files without parseable symbols, and languages using fallback parsing.
- Confirm that navigation artifacts are covered by ownership, Verify, Join, cache, and Clean behavior.
