# AI Contributor Instructions

This file is for coding agents. It is not an end-user manual. Human setup instructions are in [Getting Started](../user/GETTING_STARTED.md); authoritative behavior and architecture are in the [Technical Specification](../technical/SPECIFICATION.md).

## Before changing code

1. Resolve the live `main` head, application version, open pull requests, and latest CI state. Never treat an old commit hash or prior conversation summary as the current baseline.
2. Read the technical specification and inspect the affected implementation and tests. Use chat history for current user intent, not as a replacement for repository truth.
3. Read [WISHLIST.md](WISHLIST.md) before auditing, planning, or changing AI navigation, indexes, symbol lookup, context generation, or AI handoff workflows. Do not re-propose completed items; update the wishlist only when an item is implemented, explicitly deferred, or rejected with evidence.
4. Keep changes on a dedicated branch and open a pull request to `main`. Do not commit implementation changes directly to `main`.

## Repository rules

- Runtime Python modules belong in `src/riri_splitter/`; do not add application modules to the repository root.
- Keep the three Windows launchers (`run_gui.vbs`, `run_gui.bat`, `run_cli.bat`) at the repository root for immediate discoverability. Runtime Python modules belong in `src/riri_splitter/`. Human documentation belongs in `docs/user/`; technical contracts belong in `docs/technical/`; AI-only contributor instructions belong in `docs/ai/`.
- Use package-relative imports inside `riri_splitter`. Keep `__init__.py` and the GUI bootstrap lightweight.
- Preserve the GUI-first startup sequence: create and paint the initial window before importing the dashboard, then construct the workspace over separate Tk event-loop turns. Do not move scans, parsing, profile I/O, or engine imports back onto the initial paint path.
- Preserve source-byte integrity, output ownership checks, profile compatibility, and documented CLI behavior. Treat the Technical Specification as the behavior contract; update it when an intentional contract change is made.
- Keep the primary per-source index compact. Put full symbol navigation in the separate symbol catalog, use exact context links, and validate all generated navigation artifacts in Verify/Join/cache/Clean.
- Keep documentation focused on current behavior. Do not retain historical issue inventories, resolved bug narratives, raw review dumps, or implementation diaries in active documentation.
- Keep the human README short. Put detailed usage in the user guide and implementation details in the technical specification.

## Tests and validation

From the repository root on Windows PowerShell:

```powershell
$env:PYTHONPATH = "src"
py -3 -m compileall -q src/riri_splitter tests
py -3 -m unittest discover -s tests -v
```

CI runs the same checks on Windows and Linux. For GUI work, add tests for import/startup boundaries where practical, but do not claim that headless CI proves real Windows rendering, first-paint timing, or Explorer drag-and-drop. Those require an interactive desktop.

## Version and merge policy

- `src/riri_splitter/version.py` is the single version source.
- The repository workflow increments the patch component exactly once after a PR is merged. Do not bump the version manually in an implementation PR.
- PR descriptions should state behavior changes, tests, and remaining desktop-only validation.
- Merge only when required checks are green and the head SHA is unchanged. Verify the post-merge release/version workflow separately.
