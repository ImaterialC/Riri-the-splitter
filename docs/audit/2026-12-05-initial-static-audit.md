# Initial Static Audit — Riri Splitter

**Audit date:** 2026-12-05  
**Repository:** [ImaterialC/Riri-the-splitter](https://github.com/ImaterialC/Riri-the-splitter)  
**Audited baseline:** `main` at `1d20d381c265a6a8ee870ed212e41dec48b0af37` (Riri v4.0.37)  
**Purpose:** Independent findings for follow-up AI review and cross-check. This is an audit report, not an implementation patch.

## Scope and method

The review inspected the current `main` implementation and related regression tests, concentrating on filesystem boundaries / generated-output lifecycle and Python structural parsing. Existing fixes were checked before reporting findings; in particular, the audit took account of the current protections for final-component symlinks, mirrored output paths, Verify/Join paths, and manifest filenames.

This report is based on static inspection of the pinned source snapshot. A working tree could not be obtained in this execution environment, so the findings have **not** been represented as locally executed reproductions, and no claim is made that the test suite ran here. The suggested tests below should be added/run by the next reviewer. The repository CI workflow runs the unittest suite on Ubuntu and Windows for Python 3.10, 3.12, 3.13, and 3.15.

The currently open navigation PR #39 was not treated as part of the audited baseline because it is not merged into `main`.

## Findings

### RIRI-AUDIT-001 — Split and Clean do not reject reparse-point ancestors of the output root

**Priority: P2 — filesystem safety / path-boundary inconsistency**  
**Confidence: High (static control-flow finding)**

#### Evidence

- `src/riri_splitter/engine.py:1368-1385` — `_ensure_output_root()` checks whether the selected output-root path itself is a symlink/junction, then calls `mkdir(parents=True)` and writes the ownership marker. It does not inspect the output root's ancestor components.
- `src/riri_splitter/engine.py:3246-3300` — `cmd_split()` repeats a check of the final `output_root` component, but does not check its ancestors before scanning and preparing output.
- `src/riri_splitter/engine.py:1789-1811` — `_ensure_safe_output_parent()` validates the selected root and descendants *under* it. A symlink/junction above that root is outside the checked component sequence.
- `src/riri_splitter/engine.py:3958-3969` — the existing `_assert_no_reparse_points_in_path()` helper already checks every component of an absolute path. Verify and Join use this stronger whole-path check.
- `src/riri_splitter/engine.py:4172-4180` — `cmd_clean()` checks only whether the requested root itself is a symlink/junction and then calls `.resolve()`. A reparse point in a parent component can therefore be followed before the ownership check and cleanup traversal.
- `tests/test_audit_regressions.py:724-760,762-790` — regression tests cover a reparse point below the output root and a reparse point that is itself the output root, but not a reparse point in an ancestor of the selected output root.

#### Failure mode

Suppose a real directory contains an output folder, and another path is a symlink/junction to that real directory:

```text
real-parent/
  output/
alias-parent  ->  real-parent/
```

The selected lexical output path is `alias-parent/output`. The final `output` component is not itself a link, so the current leaf-only checks pass. Split's recursive `mkdir` and subsequent writes can then create the ownership marker and generated parts under the link target. Clean similarly resolves the aliased path and may remove owned part directories reached through that ancestor.

This is inconsistent with the explicit no-follow policy used by Verify/Join and with the output-root and mirrored-parent protections. Depending on how the path was selected or redirected, the program can write to or delete data outside the physical directory a reviewer/user expects from the lexical path.

#### Reproduction to add

Add a platform-aware regression (POSIX directory symlink; Windows junction using the existing test helper):

1. Create `real-parent` and a directory symlink/junction `alias-parent -> real-parent`.
2. Select `alias-parent/new-output` as the output root; make sure the final `new-output` component does not exist and is not itself a link.
3. Run Split on a normal source file that exceeds the split threshold.
4. Assert Split fails closed before creating `real-parent/new-output`, the root ownership marker, or any part directory.

Add a corresponding Clean case:

1. Create an owned output root and a generated part directory under `real-parent/output`.
2. Invoke Clean using `alias-parent/output`.
3. Assert it refuses the path and leaves the owned part directory and its bytes unchanged.

The current implementation's final-component checks do not cover these cases; the expected regression behavior is rejection before any write/delete.

#### Recommended correction

Use `_assert_no_reparse_points_in_path(output_root, "output root")` before Split creates or resolves output paths, and before Clean resolves the requested root. Consider enforcing the invariant inside `_ensure_output_root()` as a defence-in-depth guard for non-CLI callers. Keep the existing checks for descendants under the selected root.

---

### RIRI-AUDIT-002 — Python AST analysis does not visit `except*` suites (`ast.TryStar`)

**Priority: P3 — structural parsing / AI navigation quality**  
**Confidence: High (static AST visitor omission)**

#### Evidence

- `src/riri_splitter/engine.py:461-672` — `analyse_python()` recursively visits nested Python statement suites through its local `visit_body()` function.
- `src/riri_splitter/engine.py:559-568` — the visitor has a branch for `ast.Try`, covering `try`, `except`, `else`, and `finally`.
- There is no corresponding branch for `ast.TryStar`, the distinct AST node used for `except*` exception-group handlers (Python 3.11+).

#### Failure mode

For valid Python that uses exception groups, `ast.parse()` succeeds, so the syntax-error fallback is not entered. However, when `visit_body()` encounters an `ast.TryStar` statement, it does not recurse into its handler suites. Function/class declarations, nested imports-as-context, and useful sibling statement boundaries inside those suites are omitted from the semantic analysis.

The later partitioner can still fall back to generic line boundaries, so byte reconstruction is not inherently affected. The impact is that symbol navigation and structure-aware split quality degrade specifically inside `except*` blocks; a large handler may be cut using fallback boundaries rather than the same semantic rules applied to ordinary `except` suites.

#### Minimal reproduction to add

Run under Python 3.11 or newer:

```python
source = """\\
try:
    do_work()
except* ValueError:
    def handle_value_error():
        return 1

    def record_value_error():
        return 2
"""
analysis = analyse_python(source)
names = {symbol.name for symbol in analysis.symbols}
assert "handle_value_error" in names
assert "record_value_error" in names
```

The assertions describe the expected result; the current `visit_body()` implementation does not visit the `TryStar` handler suite.

#### Recommended correction

Add a visitor branch for `ast.TryStar` that traverses its `body`, `orelse` (if available), `finalbody`, and `ExceptHandler.body` suites using the same scope/boundary policy as `ast.Try`. Preserve Python 3.10 compatibility: do not unconditionally reference `ast.TryStar` on runtimes where that attribute is absent. Add a feature-detected regression test that runs on 3.11+ and is skipped on 3.10.

---

## Reviewer cross-check checklist

Please independently verify each item against the exact baseline and either confirm, refute with evidence, or narrow its impact:

- [ ] **RIRI-AUDIT-001:** Does a symlink/junction in an ancestor of the selected output root currently pass Split's and Clean's path checks? Confirm by tracing the exact call order and running the proposed test on POSIX and Windows.
- [ ] **RIRI-AUDIT-001:** Is rejecting the whole lexical output path the intended invariant, consistent with Verify/Join and the existing no-reparse-point protections?
- [ ] **RIRI-AUDIT-002:** Does `ast.TryStar` remain unvisited in supported Python 3.11+ runtimes, and are nested definitions/boundaries omitted as described?
- [ ] **RIRI-AUDIT-002:** Can the visitor share the `ast.Try` traversal logic without breaking Python 3.10?
- [ ] Run `python -m compileall -q src/riri_splitter tests` and `python -m unittest discover -s tests -v` on the repository's supported CI matrix after any implementation patch.

## Change boundary

This PR adds only this audit report. It intentionally does **not** change runtime code, existing tests, output formats, or user-facing behavior. The findings are submitted for independent AI review/cross-check before deciding whether and how to implement fixes.
