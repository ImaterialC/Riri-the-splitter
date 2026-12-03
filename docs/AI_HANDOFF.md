# Riri Splitter — AI Handoff and Execution Contract

> **Mandatory entry point for every AI agent continuing this repository.** Read this file first, then [V1 vs V4 Output Research](V1_V4_OUTPUT_RESEARCH.md), [Feedback_v4 Review](FEEDBACK_V4_REVIEW.md), and the checked [implementation plan](IMPLEMENTATION_PLAN.md). Do not start by re-reading chat history or guessing the intended behavior.

## 1. Repository state

- Repository: `ImaterialC/Riri-the-splitter`
- Default branch: `main`.
- **Resolve live GitHub state before every task.** Fetch the current `main` head, inspect open pull requests, and read `riri_version.VERSION`. The branch, PR number, commit, and version recorded in an earlier handoff are historical context, not live instructions.
- Do not push implementation changes directly to `main`. Keep each change set on a dedicated branch and deliver it through a pull request.
- Last independently reviewed baseline before the utility-first GUI reduction: `82e1c26300c2ea20fd5f7e922f4535723d1ffb9f`, application version `4.0.8` (December 4, 2026). The compact-window change is being developed on a dedicated branch; re-check live PR and branch state before continuing.
- Latest verified baseline CI: [push workflow run #47190250737](https://github.com/ImaterialC/Riri-the-splitter/actions/runs/47190250737) completed successfully. Windows interactive Tkinter behavior still requires a real desktop check.
- Windows 10/11 interactive UI verification (Tkinter layout, tooltip focus/click/keyboard behavior, launchers, and Explorer drag-and-drop) still requires a real interactive check; CI compile/tests are not substitutes.
- Keep code, UI labels, tooltips, tests, and repository documentation in English. User-facing conversation may be Indonesian.
- Runtime target: Windows 10/11, Python 3.10+, standard library only.

## 2. Non-negotiable product requirements

### R1 — Version increments once for every merged PR

Use semantic version format `x.y.z`.

- A PR merge increments **only** patch `z` by exactly one.
- Major `x` and minor `y` remain unchanged under this rule.
- Do not increment for commits, pushes, draft edits, closed-unmerged PRs, or CI runs.
- The increment happens once after GitHub confirms the PR was merged.
- Make one version source of truth and display the full `x.y.z` version in the GUI and CLI.
- Add automation for post-merge patch increment. It must tolerate concurrent PR merges by retrying a rejected push against the newest `main`.
- A post-merge version-bump workflow must not recursively trigger itself.
- Document any repository branch-protection setting that could prevent the workflow from pushing the version commit.
- Starting version for this policy is `4.0.0`; the first successfully merged PR advances it to `4.0.1`.

### R2 — Quick Estimate must explain every predicted part

The original pre-upgrade estimator reported only an aggregate part count. The active branch now implements the file-and-part breakdown; preserve its per-budget and per-part detail when extending the estimator.

For each supported source file, show:
- Source-relative path and whether the file is estimated to split or remain whole.
- Estimated part count and the reason the count is driven by line, byte, and/or token limits.
- For every predicted part: part number, estimated original line range, estimated line count, estimated bytes, estimated tokens, the tightest budget, and budget utilization.
- A confidence/source note distinguishing a full-file read from a sample-based estimate.
- For exact-part mode, clearly warn when the requested count is below the minimum count implied by the configured budgets.

The three independent limits must be explained separately:
- **Lines**: estimated physical lines versus maximum lines per part.
- **Size**: estimated encoded bytes versus maximum bytes per part.
- **Tokens**: estimated tokens versus maximum estimated tokens per part.

A part's “limiting budget” is the dimension with the highest estimated utilization (or multiple dimensions when tied). The file-level “part count driver” is the dimension(s) whose ceiling calculation requires the greatest number of parts.

Never present estimated tokens as exact model tokens. Keep the 64 KiB sample-based approach clearly labelled as approximate unless the implementation changes and is tested. Predicted part ranges and per-part loads are planning estimates; actual AST/semantic boundaries can move them.

### R2.1 — Structural line tolerance and estimate range

- In **Maximum budgets** mode, treat the configured Lines value as the normal target, not an absolute reason to cut through a complete structural unit.
- Permit a complete structural span to exceed the line target by at most `SEMANTIC_LINE_OVERSHOOT_PERCENT = 10` when both its start and end are structure-aware boundaries (tier 0 or 1). At the default 600-line target, the ceiling is 660 lines.
- Byte and estimated-token budgets remain hard limits. Never use the line allowance to bypass either one.
- Strongly discourage cuts inside a function whose complete line span fits within the soft line ceiling; still allow an internal cut when byte/token limits require it or the function itself exceeds the soft ceiling.
- **Exact parts** mode remains strict and must not use semantic line overshoot.
- Record each emitted over-target part in the warnings so the user can see its actual line count and the configured target.
- Quick Estimate must show both the strict part-count estimate and the best-case structural-tolerance estimate as a range, including an explicit `±` spread (for example `37–41 parts (±2)`).
- The lower bound is a structural best-case scenario, not a statistical confidence interval. The upper bound is the conservative strict-line estimate. Per-part preview rows use the upper count and must be labelled as conservative projections.
- Keep the 64 KiB sample/scale caveat visible. Exact-part feasibility calculations remain based on strict budgets.

### R3 — Offer a compact V1-style output and an extended V4 AI context pack

Add one profile-persisted checkbox named **Generate extended AI context (V4)**.

- Checked: preserve the extended V4 package: per-part `*.context.md` sidecars, `manifest.json`, and `README_AI.md`, with a detailed source index.
- Unchecked: create a compact V1-inspired part directory containing source part files and a single human-readable `INDEX.md` with full source and per-part SHA-256 checksums. Do not emit per-part context files, `manifest.json`, or `README_AI.md`.
- The compact mode is inspired by V1's uncluttered output, **not** a rollback to V1's unsafe byte handling. In both modes source part files must remain exact original source bytes and retain current verify/join integrity guarantees.
- The full SHA-256 digests must be visible in the index; do not truncate them to V1's 12–16-character display.
- Keep the root ownership marker required for safe output ownership/cleanup.
- Add a profile-persisted **Group multi-file results in subpart** option. It defaults to `true` to preserve the grouped layout. When off, place each source's `*_part/` directory directly under the effective Output parent (preserving source-relative nested directories). This is independent from **Use subfolder**, which optionally adds a container such as `part/` before the per-source directories.
- Add a profile-persisted **Create optional .gitignore** option. It defaults to `false`. When enabled, create `*_part/` and legacy `*.parts/` ignore rules at the output parent. This is a Git convenience only; it is not required by Split/Verify/Join/Clean. Never overwrite an existing `.gitignore` or modify its contents.
- Every eligible source file gets a separate directory named `<source-stem>_part` with no source extension in the directory name. Keep the source extension on the byte-exact part files themselves.
- For a single-file source, avoid creating a redundant project-level root `INDEX.md`; the per-source `<source-stem>_part/INDEX.md` is sufficient.
- The Output field is a parent directory selected by the user. It may be the source folder, its parent, or another existing directory for both file and folder input; do not force a different output path based on input kind.
- For folder scans, keep the project-level root index as the overview of multiple source files.
- Existing profiles created before this setting must default to extended V4 mode so their existing behavior is preserved.

The compact index must contain enough machine-readable information for `Verify Parts`, `Join Parts`, caching, stale-output checks, and safe `Clean Output` to keep working even when `manifest.json` is absent. Do not quietly disable these actions in compact mode. An embedded machine-readable block inside `INDEX.md` is acceptable, but it must be documented and must not create a separate JSON file.

### R4 — Every actionable UI control needs a tooltip

Add a reusable standard-library Tkinter tooltip helper. Attach concise, useful tooltips to:
- Every profile slot, profile-name field, and Save Profile.
- Source/output path fields and every Browse action.
- Include subfolders, Target extensions, extension field, Use subfolder, and subfolder-name field.
- Every strategy radio, numeric/configuration field, safety checkbox, and output-format checkbox.
- Each Quick Estimate metric and the estimate detail table.
- Estimate, Dry Run, Split Now, Verify Parts, Join Parts, and Clean Output.
- Any additional interactive controls introduced by this task.

Tooltips explain effect and risk, not just repeat the control label. In particular, warn that Include Sensitive Files can copy secrets and that Clean Output only removes unchanged tool-owned results. Keep the top dashboard vertically compact: single-line profile presets with reduced padding, and uniformly aligned compact action buttons.

## 3. Output layout contract

The **Output folder** is the destination parent for both file and folder input. When **Use subfolder** is checked, the default child name is `part`; when unchecked, Riri writes each per-source `*_part/` directory directly under the selected Output parent. Turning the option off never disables Split. The user-selected Output may be the source folder, its parent, or another existing directory. Riri must not reject a valid selection just because source and output paths overlap. When Output is also the scan folder, exclude only verified Riri-owned `*_part/` directories and Riri-generated root metadata from subsequent scans.

### Single source file

```text
output/
├── .ai-code-splitter-root.json   # Clean Output ownership/safety marker
└── misora_part/
    ├── misora_part_001_....py
    ├── misora_part_002_....py
    └── INDEX.md                  # source SHA-256 + each part SHA-256 and map
```

### Multiple files from a folder scan

When the folder scan has more than one candidate source file, place per-source `*_part/` directories under `subpart/` only when **Group multi-file results in subpart** is enabled. When it is off, write them directly beneath the effective output parent. Keep the project overview at the output parent in either mode. The following tree shows the grouping-enabled layout; with grouping disabled, the per-source folders move one level up and the project index records those direct paths.

```text
output/
├── .ai-code-splitter-root.json
├── INDEX.md                      # project overview; paths point into subpart/
└── subpart/
    ├── alpha_part/
    │   └── INDEX.md              # per-source index (required)
    └── nested/
        └── beta_part/
            └── INDEX.md          # per-source index (required)
```

There are only two index roles:
- **Per-source `*_part/INDEX.md`** is mandatory for every generated source-part directory. It contains the source and part hashes, line/range map, and embedded integrity metadata needed by Verify/Join/cache/Clean. Existing legacy `*.parts/` folders remain supported.
- **Output-root `INDEX.md`** is a project overview for multi-file folder scans. It lists each source's relative result path. It is not duplicated inside `subpart/`; that container has no separate index.

A single-file run or a folder scan with only one candidate file does not receive a redundant project-level root index. `.gitignore` is created only when its separate opt-in setting is checked; an existing file is preserved. The root ownership marker remains because Clean Output refuses to operate on an unmarked root and removes only validated, tool-owned `*_part/` directories (plus legacy `*.parts/` directories).

### Extended V4 per-source directory

When **Generate extended AI context (V4)** is checked, each per-source `*_part/` directory also contains concise `*.context.md` notes, `manifest.json`, and `README_AI.md`. Its own `INDEX.md` remains present and includes a full Symbol jump map plus a Cross-part symbols map. Imports and constructor hints are listed once in `README_AI.md`, not repeated in every sidecar. Sidecars focus on enclosing scope, overlapping declarations, limited calls/callers, and bounded neighboring excerpts. The output-root project index, when applicable, is a separate overview rather than a replacement for per-source indexes.
### R5 — Hybrid V1/V4 navigation and context

- Include each parsed class/function/async-function in the per-source Symbol jump map in both Compact and Extended indexes.
- Map a function to every part its original source range overlaps; separately list functions crossing part boundaries.
- Keep Extended INDEX.md tables valid Markdown. Source links belong in table cells, not detached bullet lines.
- Exclude function-local temporary assignments from the AI symbol inventory. Module/class-level declarations may remain.
- Put source-wide imports and constructor attributes once in per-source README_AI.md; do not repeat global lists in every context sidecar.
- Treat manifest.json as a machine/integrity artifact, not the first document an AI should load.

### R6 — Git line-ending transformations

Local Split/Verify/Join guarantees apply to the exact working-file bytes read by Riri. Git attributes can normalize text files after generation. When a generated reference pack is committed, generate it from the same canonical line-ending representation that Git will store/checkout, then verify the staged/checked-out pack. Do not claim byte-exact VCS round-tripping when .gitattributes changes the bytes.

## 4. Version workflow deployment checklist

The automation is committed at `.github/workflows/version-bump-after-merge.yml`. Before relying on it in production, a repository administrator must verify:

1. **Settings → Actions → General → Workflow permissions** allows read and write access.
2. `main` branch protection/rulesets do not prohibit a workflow-token push, or a specific exception is configured for `github-actions[bot]`.
3. PR #1 merged and advanced the canonical source version from `4.0.0` to `4.0.1`; PR #2 will advance it to `4.0.2` only after GitHub confirms its merge.
4. The `.github/version-bumps.log` ledger contains one entry per merged PR and is checked before every increment.

The workflow uses a retry loop to resolve concurrent push races. If a protected-branch rejection persists, do not edit the version manually on a feature branch; have the repository administrator update the policy settings or amend the release workflow deliberately.

## 5. Ordered execution plan

Work in the order below. Keep each phase reviewable and preserve this document as the authoritative contract.

- [x] **Phase 0 — Documentation baseline**: the handoff, research, and phased acceptance checklist exist and are linked from the README.
- [x] **Phase 1 — Version policy**: a canonical `x.y.z` version module, GUI/CLI display, post-merge patch workflow, duplicate-merge ledger, concurrency retry, and unit tests are committed. The repository write-permission and branch-protection settings still require administrator verification.
- [x] **Phase 2 — Compact/extended output contract**: the persisted selector, Compact/Extended rendering, embedded validated compact metadata, profile migration, SHA-256 index, and maintenance-operation parity are implemented.
- [x] **Phase 3 — Per-part estimator**: per-file and per-part estimates, independent Lines/Size/Tokens counts, budget drivers, exact-part feasibility warnings, full-file/sample basis, and the collapsible estimate UI are implemented.
- [x] **Phase 4 — Tooltips and compact UX**: reusable tooltips are attached throughout the GUI; profile presets and action buttons are shorter and aligned. Physical Windows layout/interaction checks remain outstanding.
- [x] **Phase 5 — Automated verification**: compile and the full unittest suite pass on Python 3.10, 3.12, and 3.13 (latest verified PR run #197).
- [x] **Phase 6 — PR handoff**: PR #1 is merged; PR #2 is open as a draft, with the current base/head/CI snapshot recorded below.
- [x] **Phase 7 — Output layout preferences**: multi-file subpart grouping and optional Git ignore generation are separate persisted settings; both output index roles are preserved.
- [x] **Phase 8 — Feedback_v4 hybrid**: per-source symbol and cross-part maps, clean Markdown tables, no function-local variable noise in the symbol index, shared import/constructor context once per source, and the Git line-ending caveat are documented and tested.

## 6. Engineering constraints

- Preserve the V4 byte-exact splitting engine, source immutability, ownership checks, staged publication, secret-file defaults, and safe cleanup.
- Do not reimplement the V1 engine or copy its content-normalization behavior.
- Never overwrite unowned output directories.
- Never delete user-edited part directories or extra user files during refresh/clean.
- Old project profiles must load without losing paths or settings.
- New profile booleans must be normalized strictly; strings such as `"false"` are not true.
- No third-party runtime dependencies.
- Keep the GUI responsive: scanning and estimation stay in worker threads; UI updates happen on the Tk main thread.
- Avoid an unbounded estimate table; cap rendered rows and state how many rows are omitted.
- Tests running on Linux do not prove Tkinter layout, Windows path, `pyw/pythonw`, Explorer drag-and-drop, or Windows filesystem behavior. Do not claim those were physically tested unless they were.

## 7.1 — Compact utility-first dashboard

Riri is a secondary toolkit, not the user's primary workspace. The reference default width is approximately 760 px (minimum 700 px). Keep text inputs and data columns content-sized; never stretch them merely to fill the window.

The Project / Estimate / Log notebook occupies the flexible upper region. The six primary actions remain in a persistent root-level bottom dock, outside notebook pages, framed together with the status line. This keeps them visible on every main tab. The dock buttons remain text-labelled; action callbacks and busy-state disabling are unchanged.

In Options, Encoding and Ignore Patterns use the same entry width and align at both edges. Explanations stay concise while retaining effects and safety implications. Keep Scanning/Safety groups at natural width; do not spread checkboxes across empty columns.

Estimate uses compact headings and responsive, left-aligned summary text. Default table columns fit the 760 px workspace: Source/part 170 px (minimum 125), State 82, Lines 52, Size 65, Tokens 68, Budget 112, Basis 68. The Budget column abbreviates Lines/Size/Tokens; tooltips retain the explanation. The estimate note distinguishes sampled vs full reads, explains the structural part-range allowance, and states that Size/Token caps remain hard.

Activity Log uses local clock timestamps only (`HH:MM:SS.sss`), without timezone suffix or GUI source labels. Engine output is rendered as separate readable lines; escaped linebreaks become indented continuations and escaped ANSI sequences are removed. Do not flatten output into a single line. Keep **Save Log** to export the visible stream as UTF-8. Omit routine startup chatter; keep operational warnings and results.

Split results identify each file's source lines/bytes/heuristic tokens, threshold rules that triggered splitting, aggregate Lines/Size/Tokens budget lower bounds, the main budget driver, and actual part count. The run summary reports processed/split/cached/kept/skipped/error counts, total parts, source size/lines/tokens, generated output size, AI-readable token estimate (parts + indexes/context), and machine-only metadata separately. Tokens remain heuristic estimates, not exact model tokenizer counts.

The Windows GUI launch path is `run_gui.vbs` → hidden `run_gui.bat` → detached `pyw.exe`/`pythonw.exe`; it forwards Explorer-dropped paths and does not leave a command window open. The `.bat` remains available as a compatibility entry point and detaches its windowed Python process. Neither launcher falls back to console `python.exe`. Engine subprocesses keep using `CREATE_NO_WINDOW` with redirected stdout/stderr. CLI launch remains console-based.

The dimensions and layout defaults are not a substitute for physical Windows verification. Confirm default/minimum widths, Estimate table fit, Options alignment, saved log readability, and the absence of a persistent console window on Windows 10/11.

## 8. Live handoff snapshot — December 4, 2026

- Repository: `ImaterialC/Riri-the-splitter`.
- Pre-change `main` baseline: `82e1c26300c2ea20fd5f7e922f4535723d1ffb9f`; application version at that baseline: `4.0.8`.
- Current task branch: `ux/utility-first-compact-window`.
- Pull request: [#9 — Compact Riri utility, Estimate & Log UX](https://github.com/ImaterialC/Riri-the-splitter/pull/9), open and ready for review, targeting `main`.
- PR implementation and documentation changes were consolidated into a single content commit for review. Resolve the live PR head from GitHub before continuing; later handoff-only edits may advance the tip.
- PR #9 changes the GUI/engine, log formatter, tests, launcher, and documentation. The UI remains `760×460` (minimum `700×430`), with bounded inputs, compact Estimate columns, a root-level action/status dock, readable/exportable logs, and a no-console VBS launcher.
- The current compact Estimate/log/launcher revision passed **8/8 jobs** in [run #47199863540](https://github.com/ImaterialC/Riri-the-splitter/actions/runs/47199863540): compile and full unittest suite succeeded on Ubuntu and Windows with Python 3.10, 3.12, 3.13, and 3.15. The run includes the log formatter module, split diagnostics, and launcher-independent tests. Interactive Windows visual checks remain outstanding.
- Latest CI run [#47200204002](https://github.com/ImaterialC/Riri-the-splitter/actions/runs/47200204002) passed **8/8 jobs** on the final content tree (Ubuntu/Windows, Python 3.10/3.12/3.13/3.15). It ran before the history-only squash; the squashed commit preserves the same tree. Windows 10/11 interactive Tkinter verification remains outstanding: confirm normal/minimum dimensions, profile/path fit, Options alignment, persistent action-dock visibility, tab switching, tooltip interaction, VBS/batch launch, and Explorer drag-and-drop. Do not claim physical verification from CI.
- `main` has not been modified by this task. No merge has been performed.

## 9. Required final report

The next AI agent's handoff must identify:
1. Which phases are complete and which remain.
2. Files changed and design decisions that affect future changes.
3. Exact test commands and results.
4. Current branch, PR state, and head commit.
5. Any unverified Windows-specific behavior.
6. Confirmation that `main` was not modified or merged by the agent.

If a requirement cannot be met safely, document the blocker in this file and stop that specific phase rather than silently weakening integrity or cleanup guarantees.
