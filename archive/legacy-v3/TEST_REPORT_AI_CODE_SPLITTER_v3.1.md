# AI Code Splitter 3.1.0 — test report

## UX restored from the v1/v2 workflow described by the user

- Double-click/no argument routes to an interactive wizard.
- Wizard supports choosing a folder (recursive scan), one file, or entering a path manually.
- Source can be selected through native Browse dialogs when Tkinter is available.
- Output folder is explicitly selectable through Browse or a manually entered path; the default is `.ai_code_splitter` beside/inside the selected source root.
- Actions include Split, Dry-run preview, Clean generated results, and Change source/output.
- Split strategy supports maximum-budget splitting or an exact target number of parts per eligible source file. All line/byte/token budgets remain enforced in both modes.
- Explorer drag-and-drop file/folder paths are detected and pre-filled into the wizard.
- CLI subcommands (`split`, `verify`, `join`, `clean`) remain available.
- Launcher tries `py -3` first, then falls back to `python`.

## Automated results

- Engine and UX regression suite: **27/27 passed** (21 original tests + 3 workflow tests + 2 exact-partition unit tests + 1 exact-partition CLI integration test).
- UX tests cover default output selection, dry-run with chosen source/output, and drag-and-drop path routing.
- Exact-partition tests confirm the requested part count is produced when feasible and fail clearly if the count conflicts with configured budgets.
- CLI integration created exactly four parts, then verified the manifest and byte-exact reconstruction successfully.
- Embedded Python body in the `.bat` is byte-identical to the tested Python engine and compiles successfully.
- `--version` reports `AI Code Splitter 3.1.0`.

## Important unverified item

This environment is Linux, so actual Windows CMD/Explorer launch behavior could not be exercised. The batch polyglot header was inspected and the embedded Python body was compiled and tested, but a final smoke test on Windows 10/11 is still recommended—especially native Browse dialogs, double-click pause, Python Launcher fallback, and Explorer drag-and-drop.
