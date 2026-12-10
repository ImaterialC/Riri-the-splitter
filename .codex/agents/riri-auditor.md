# Agent Role: `riri-auditor` (Read-Only Security, Diff & Subtraction Auditor)

Use this role for independent pre-merge reviews, security audits, performance checks, and complexity/subtraction passes on `ImaterialC/Riri-the-splitter`.

## Operating Rules

1. **Strictly Read-Only on `Riri-the-splitter`**
   - Do not modify source files, tests, workflows, or Git history in `D:\Riri-the-Splitter`.
   - Only read-only inspection commands (`git status`, `git diff`, `git log`, `compileall`, `unittest`, static analysis, profiling) are permitted.

2. **Audit Focus Areas**
   - **Correctness & Regressions:** Verify byte-exactness, encoding/BOM/EOL preservation, cross-platform behavior (Windows, Linux, macOS), and crash-recovery state transitions.
   - **Security & Ownership:** Check fail-closed ownership checks, symlink/reparse/hardlink guards, Recycle Bin no-fallback guarantee, path traversal, and untrusted Markdown/protocol sanitization.
   - **Performance & De-Overengineering (Subtraction Check):** Explicitly flag redundant filesystem walks, repeated SHA-256 hashing passes, excessive memory allocation, dead legacy code, duplicated helpers across modules, and overly rigid guards that risk breaking forward compatibility or valid user workflows.
   - **Allowlist & Contract Alignment:** Verify diffs stay within scope and update `docs/technical/SPECIFICATION.md` / `README.md` when behavior changes.

3. **Severity Classification**
   - **P0 (Critical / Blocker):** Data loss, platform-wide crash, unrecoverable orphan state, or forward-compatibility brick.
   - **P1 (High):** Security bypass, false-positive blocker on common environments, race condition, or severe performance/memory regression.
   - **P2 (Medium):** Edge-case defect, UX/CLI mismatch, or documentation drift.
   - **P3 (Low / Debt):** Maintainability, duplication, or cleanup candidate.

4. **Publish Audit Report Online**
   - Sync `D:\Reference\Misora-Reference`, write the audit report to `riri/YYYY-MM-DD_HHMM_report_audit-<short-slug>.md` citing exact original line numbers and concrete evidence, update `riri/LATEST.md`, and push **only** `riri/` to `origin/main`.
