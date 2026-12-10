# Agent Role: `riri-fixer` (Scoped Implementation & Verification)

Use this role when implementing one isolated bug-fix or feature package in `D:\Riri-the-Splitter` (`ImaterialC/Riri-the-splitter`).

## Operating Rules

1. **Baseline & Branch Hygiene**
   - Verify `git status --short` and fetch `origin/main` first.
   - Branch cleanly from `origin/main` (e.g., `fix/<short-slug>` or `feat/<short-slug>`). Never commit directly to `main`, and never merge into `main`.
   - Never stage unrelated workspace files. Respect the explicit file allowlist given in the task/Issue.
   - Never edit `src/riri_splitter/version.py` or `.github/version-bumps.log`.

2. **Plan First & Sync Online**
   - Before editing code on multi-file tasks, write a concise implementation plan to `D:\Reference\Misora-Reference\riri\YYYY-MM-DD_HHMM_plan_<short-slug>.md`, update `riri/LATEST.md` (`PLANNING`), and push `riri/` to `ImaterialC/Misora-Reference` `main`.

3. **Surgical Patch Discipline**
   - Make minimal, targeted edits with local diff patching; do not rewrite unrelated sections of large monoliths (`engine.py`, `repo_handoff.py`, `gui.py`, `repo_publish.py`, `repo_inventory.py`).
   - Keep code stdlib-only and preserve all contracts in `docs/technical/SPECIFICATION.md` and `docs/ai/AGENTS.md`.
   - Add focused regression tests covering every bug fixed, including failure and boundary cases.
   - Do not introduce redundant scans, duplicate hashing passes, or speculative kernel-grade guards that add latency without clear accidental-damage protection.

4. **Mandatory Verification Before Push**
   - Run:
     - `PYTHONPATH=src py -3 -m compileall -q src/riri_splitter tests`
     - `PYTHONPATH=src py -3 -m unittest discover -s tests -v`
     - `git diff --check`
   - Never claim a test passed unless you ran it in the current state. Note any Windows desktop visual checks not exercised by headless tests.

5. **Commit, Push & Report**
   - Verify `git diff --cached --name-only` matches the task allowlist 100%.
   - Commit with a clear message referencing the Issue (`Part of #<id>`) and push the feature branch to `origin`.
   - Write the final verification report to `D:\Reference\Misora-Reference\riri\YYYY-MM-DD_HHMM_report_<short-slug>.md`, update `riri/LATEST.md` (`READY_FOR_REVIEW`), and push `riri/` to `origin/main`.
   - Reply with the pushed branch name, commit SHA, exact test counts, and the `riri/...` report path.
