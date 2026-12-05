# AI-Facing Navigation Wishlist

This is the active wishlist for making Riri easier for AI systems to navigate and audit. Coding agents must read it before proposing or implementing related changes. Keep open items concise and evidence-driven.

## Shipped baseline

- [x] Keep the primary per-source index compact and bounded by part count rather than symbol count.
- [x] Place the complete declaration and cross-part map in a separate `3_SYMBOL_CATALOG.md`.
- [x] Link exact per-part context filenames from the primary index, including the `.context.md` form for Markdown source parts.
- [x] Keep machine-only integrity metadata in external `1_MANIFEST.json` in both compact and extended v3 output.
- [x] Validate the index, catalog, manifest, context sidecars, and exact-byte source parts across Verify, Join, cache validation, refresh, and Clean.
- [x] Preserve readability and verification of legacy v1 and embedded v2 outputs.

## Open wishlist

### Feature and subsystem navigation

Generate an optional map that groups parser-confirmed declarations into product areas or subsystems, clearly separating evidence-backed grouping from heuristics and unresolved relationships.

### Task-scoped AI context pack

Assemble a bounded reading pack for an audit task, symbol, or feature. Include exact source parts, exact context sidecars when present, enclosing declarations, and caller/callee or import evidence. Never silently truncate required source.

### Project-wide dependency navigation

Extend navigation across files for resolvable imports and static references. Distinguish confirmed static relationships from heuristic or unresolved dynamic relationships; do not claim a complete runtime call graph when callbacks, reflection, or dynamic dispatch prevent certainty.

### Navigation quality fixtures

Maintain large-monolith and multi-file fixtures that verify bounded primary indexes, resolvable links, symbols spanning part boundaries, files without parseable symbols, fallback parsing, and complete ownership/Verify/Join/cache/Clean coverage.
