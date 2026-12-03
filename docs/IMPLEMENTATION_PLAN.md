# Implementation Plan and Acceptance Checklist

Read [AI_HANDOFF.md](AI_HANDOFF.md) first. This file is the task queue; check an item only after its acceptance criteria and tests pass.

## Phase 0 — Documentation baseline

- [x] Create the mandatory AI handoff contract.
- [x] Record the actual V1 source behavior and limitations.
- [x] Record the current V4 output layout and define Compact vs Extended output.
- [x] Link the handoff and research from the repository README.
- [x] Keep this checklist current as implementation progresses.

**Acceptance:** a new AI agent can start from the README, read the handoff and research, identify the current branch/PR, and execute this plan without relying on chat history.

## Phase 1 — Versioning

- [x] Add one canonical `x.y.z` version module initialized to `4.0.0`.
- [x] Import the canonical version in the engine and GUI; remove hard-coded version strings.
- [x] Display the full version in the GUI and CLI.
- [x] Add a GitHub Actions workflow triggered only by a `pull_request: closed` event where `merged == true`.
- [x] Workflow increments patch by one on current `main`, retries on a concurrent push race, and never increments for unmerged PRs.
- [x] Add workflow-level safeguards and documentation for default-branch write permission / branch protection.
- [x] Add tests for version parsing, increment behavior, and major/minor preservation.

**Acceptance:** one merged PR event advances `4.0.0` to `4.0.1`; non-merged PR events do nothing. Concurrent merge handlers must not lose an increment. Normal commits and workflow pushes must not recursively bump the version.


**Deployment note:** the post-merge workflow is committed. Before the policy is relied on, a repository administrator must allow Actions workflow write access and permit `github-actions[bot]` to push the version commit to `main`; see [AI_HANDOFF.md](AI_HANDOFF.md#version-workflow-deployment-checklist).

## Phase 2 — Output format toggle

- [x] Add profile setting `extended_context`, default `true`.
- [x] Strictly normalize the value as a JSON boolean.
- [x] Migrate legacy profiles missing the key to `true`.
- [x] Add the GUI checkbox **Generate extended AI context (V4)**.
- [x] Pass the setting to the engine as an explicit output-mode argument.
- [x] Add each part's full SHA-256 to the human-readable index.
- [x] Implement Compact index output without writing `manifest.json`, `README_AI.md`, or `*.context.md`.
- [x] Embed a bounded, schema-validated machine-readable payload in Compact `INDEX.md` so maintenance operations still work.
- [x] Update manifest loading to read either the V4 JSON sidecar or the Compact index payload.
- [x] Keep Verify, Join, cache hits, stale-output cleanup, ownership checks, and force-refresh behavior valid in both modes.
- [x] Do not generate a duplicate root-level project index for a single-file input.
- [x] Make the estimator's output-size projection reflect the chosen output mode.

**Acceptance:** a split run in either mode produces source parts with bytes identical to the original. Compact mode has only part files and one source index in the `*_part` directory (legacy `.parts` remains readable); Extended mode includes the context package. Verify and Join succeed in both modes. Clean preserves manual edits/extra files in both modes. Old profiles still select Extended mode.

## Phase 3 — Per-part Quick Estimate

- [x] Preserve current total metrics while adding per-file details.
- [x] Calculate per-file required parts independently for line, byte, and estimated-token budgets.
- [x] Identify all dimensions tied for the highest part-count requirement.
- [x] Generate a balanced projected row for each part, with line range, lines, bytes, tokens, utilization, and limiting budget.
- [x] Report “kept whole” when thresholds are reached but all budgets still fit, matching engine behavior.
- [x] For Exact parts, compare requested count with minimum budget-driven count and flag infeasibility.
- [x] Label full-file versus sampled estimates and the token heuristic limitations.
- [x] Add tests where lines are the only driver, bytes are the only driver, tokens are the only driver, and multiple drivers tie.
- [x] Add tests for small full-file estimates, large sampled estimates, exact count feasible/infeasible cases, filtered files, and output-mode metadata sizing.
- [x] Add a scrollable file/part estimate tree to the GUI, cap rendered rows, and report omitted rows.

**Acceptance:** a user can see why the estimate expects a certain part count and, for each predicted part, whether line, size, or token utilization is closest to its configured limit. The estimate clearly states that it is approximate and may differ from semantic partitioning.

## Phase 4 — Tooltips and UI polish

- [x] Add a reusable tooltip helper with no third-party package.
- [x] Attach tooltips to all profile controls, inputs, checkboxes, Browse buttons, strategy controls, and settings.
- [x] Attach tooltips to Estimate, Dry Run, Split Now, Verify Parts, Join Parts, and Clean Output.
- [x] Explain every estimate metric and the per-part table columns.
- [x] Explain output modes and retain visible warning text for Include Sensitive Files.
- [ ] Test that tooltips do not block click/focus/keyboard operation.
- [ ] Review the main window at normal 1080×760 and maximized 1240×900 layouts on Windows 10/11.

**Acceptance:** no actionable control requires the user to infer its behavior from an undocumented label. Tooltip text is concise, specific, and accurate.

## Phase 5 — Regression and platform verification

- [x] Run all unittest tests.
- [x] Run compile checks for every runtime module.
- [x] Run GitHub Actions Python matrix (3.10, 3.12, 3.13).
- [x] Test split/verify/join for Compact and Extended modes.
- [x] Test directory mode and single-file mode for both modes.
- [x] Test force refresh with unchanged output, edited parts, changed index, and extra user files.
- [x] Verify current profile migration from the old profile schema.
- [ ] On Windows 10/11, manually test Tkinter layout, tooltips, path display, `python.exe`/`pythonw.exe`, launchers, Explorer drag-and-drop, and output folder contents.

**Acceptance:** all automated tests and CI pass. Windows-only claims are only marked complete after a real Windows run.


**Latest automated verification:** PR run [#197](https://github.com/ImaterialC/Riri-the-splitter/actions/runs/47100482428) completed successfully on commit `42494c8aeb73d20e186673902266e9a8d6c10cba`. Compile checks and the complete unittest suite passed on Python 3.10, 3.12, and 3.13. Windows 10/11 Tkinter rendering, Open Folder behavior, tooltip interaction, Windows launchers, and Explorer drag-and-drop remain unverified in this environment.
## Phase 6 — PR handoff

- [x] PR #1 was merged into `main`; the post-merge version workflow advanced the app to `4.0.1`.
- [x] Update the handoff for the merged baseline and open the next work on a feature branch.
- [x] PR #2 is kept as a draft pending user review; it has not been merged.
- [x] Confirm that implementation commits in this follow-up remain off `main`.

## Phase 7 — Output folder behavior and index hierarchy

- [x] Add **Open Folder** beside Browse Output; open the effective destination or its existing parent before creation.
- [x] Change the default optional output folder from `.riri_output` to `part` and migrate existing default profiles.
- [x] Make **Use subfolder** optional; direct per-source `*_part/` output beneath the chosen parent is supported for file and folder scans.
- [x] Keep `.gitignore` generation off by default; retain the root ownership marker used by safe Clean Output.
- [x] Keep the multi-file `subpart/` grouping default while making it independently configurable.
- [x] Keep exactly two index roles: per-source `*_part/INDEX.md` and output-root project overview for multi-file folder scans; do not create an index inside `subpart/`.
- [x] Add tests for direct single-file output and grouped multi-file output.

**Acceptance:** switching off Use subfolder writes per-source `*_part/` folders directly under the selected Output parent for both file and folder input. Multi-file output can be grouped under `subpart/` or written flat by its separate setting. The per-source index is always retained; the project index is created only for multi-file folder scans.

## Phase 8 — Feedback_v4 hybrid navigation and UX compacting

- [x] Review all five files in `Feedback_v4/` and compare the actual Misora V1 and V4 reference outputs.
- [x] Add a class/function Symbol jump map to Compact and Extended per-source indexes.
- [x] Add a Cross-part symbols table to locate functions that overlap multiple part files.
- [x] Put source part links in real Markdown table cells and remove detached table-breaking bullet links.
- [x] Exclude function-local assignments from the symbol index while keeping module/class-level declarations.
- [x] Move shared imports and constructor hints to one per-source `README_AI.md`.
- [x] Reduce repeated context payload and use a 12-line default neighboring excerpt for new profiles and CLI runs.
- [x] Add profile settings for optional `subpart/` grouping and optional `.gitignore` generation.
- [x] Preserve existing `.gitignore` contents rather than overwriting user rules.
- [x] Compact the profile presets and align the action buttons.
- [x] Add tests for index navigation, local-variable filtering, flat multi-file output, Git-ignore opt-in, and profile defaults.
- [x] Document the Git text-normalization caveat observed in the supplied reference pack.
- [x] Re-check current PR head and CI after all documentation updates (PR run #197 passed on the current head).
- [ ] Physically test the Tkinter UI at normal and maximized sizes on Windows 10/11.

**Acceptance:** both output layouts work; the compact index is searchable by symbol; a function crossing boundaries links to every affected part; context files do not repeat source-wide import/constructor inventories; the dashboard uses less vertical space; Git ignore rules are created only on explicit opt-in; integrity and Clean protections remain tested.

## Phase 9 — User-directed output parent and extension-free result folders

- [x] Treat Output as the parent directory chosen by the user for both single-file and folder input.
- [x] Create one readable `<source-stem>_part/` folder for every split source; do not append the source extension or a dot-based suffix to that directory name.
- [x] Keep source part files byte-exact and retain their original source extensions.
- [x] Disambiguate source files whose normalized output folder names would collide.
- [x] Permit an Output directory that is the source folder, its parent, or another existing directory; do not reject the selection based only on path ancestry.
- [x] Prevent generated `_part/` result directories and Riri root metadata from being re-scanned as input, including when the chosen Output is inside the source tree.
- [x] Keep Clean compatible with the new `_part/` naming and legacy `.parts/` output directories.
- [x] Update GUI tooltips, CLI defaults/help, README, and the mandatory AI handoff.
- [x] Run full compile/unit-test CI and inspect the final PR diff (PR run #223 passed on Python 3.10, 3.12, and 3.13).

**Acceptance:** for `Source = D:\\Project\\Monolit.py` and `Output = D:\\Project\\`, with **Use subfolder** off, the result directory is `D:\\Project\\Monolit_part\\`. The same parent-selection model works for folder scans, including selecting the source folder itself. Existing files in the selected Output parent remain untouched; Clean removes only verified Riri-owned result folders. Legacy `.parts/` directories remain verifiable and cleanable.
## Phase 10 — Structural line tolerance and estimate ranges

- [x] Treat configured Lines as the normal target in Maximum budgets mode, with a documented 10% allowance only for complete structural spans bounded at AST/structural edges.
- [x] Keep byte and estimated-token budgets hard; do not relax either limit.
- [x] Penalize cuts inside functions that can fit whole within the soft line ceiling; permit internal cuts when hard budgets require them or the function exceeds the ceiling.
- [x] Keep Exact parts mode strict with no line overshoot.
- [x] Add explicit warnings for any emitted part above the normal line target.
- [x] Calculate strict and tolerant part-count estimates per file and in aggregate; display the resulting range and ± spread in Quick Estimate.
- [x] Label per-part preview rows as conservative upper-count projections and state that the range is a structural scenario, not statistical confidence.
- [x] Add regression tests for 632-line structural units, strict Exact parts, count ranges, whole-file keep behavior, and hard byte and token limits.
- [x] Update the GUI tooltip, README, and mandatory AI handoff.
- [x] Run full CI on the final implementation head `d02ad4a12ed98c8b51f30a993ad4a47f3fa2ba47`; push run [#272](https://github.com/ImaterialC/Riri-the-splitter/actions/runs/47113026150) passed on Python 3.10, 3.12, and 3.13.

**Acceptance:** with a 600-line target, a complete structural span may reach 660 lines only when byte/token budgets fit and the chosen segment starts and ends at a structure-aware boundary. A 632-line complete function should remain intact in Maximum budgets mode when the surrounding partition permits; a 1,500-line function still requires internal splitting. Quick Estimate reports the strict-to-tolerant part-count range (including ±), while Exact parts never exceeds the configured line cap.


## Phase 12 — CLI help formatting and Python 3.15 compatibility

- [x] Escape the literal percentage sign in the --max-lines argparse help text (%% in the source renders as %).
- [x] Add a regression test that invokes split --help and asserts the +10% lines text renders successfully.
- [x] Extend the CI version matrix to include Python 3.15, matching the user's runtime.
- [x] Run compile and the complete test suite on Python 3.10, 3.12, 3.13, and 3.15; [push CI run #365](https://github.com/ImaterialC/Riri-the-splitter/actions/runs/47153311278) and [PR CI run #366](https://github.com/ImaterialC/Riri-the-splitter/actions/runs/47153333701) passed.

**Acceptance:** building the parser and requesting split help must succeed on every supported CI version, and the displayed help must contain a literal percent sign.

## Phase 11 — Compact project-first dashboard

- [x] Open the GUI in a compact `940×600` window instead of maximizing; retain an `820×540` minimum and reduce widget padding/field widths throughout the workspace.
- [x] Arrange Projects in two compact rows: five profile slots, then profile name and save.
- [x] Move source mode/count inline beside Source and remove its dedicated status row; keep scan scope explicit through Subfolders and Extensions.
- [x] Move Exact part count beside Exact parts per file; enable the count field only in that strategy.
- [x] Give numeric settings compact fixed-width fields; do not stretch number inputs to fill wide grid columns.
- [x] Populate empty/default Extensions values from `riri_engine.SUPPORTED_EXTENSIONS` while preserving custom saved per-profile extension lists.
- [x] Fit the Split / Options tab area to the active page so Split does not reserve unused Options height.
- [x] Make the project/profile and source/output folder controls the visual priority and tighten spacing/secondary labels.
- [x] Separate configuration into dedicated Split and Options tabs; keep scan, safety, and output preferences out of the Split workspace.
- [x] Keep all six primary action buttons text-labeled; do not replace them with icons.
- [x] Use compact Unicode/emoji icons for secondary file, folder, output, open, and save controls; retain descriptive tooltips for icon-only buttons.
- [x] Provide three main workspace tabs: Project (all project/folder/configuration/action controls), Estimate, and Log.
- [x] Automatically open Estimate when Estimate is clicked and Log when any of the other five actions starts.
- [x] Keep Split and Options as nested configuration tabs within Project.
- [x] Document the interaction contract and preserve the no-third-party-runtime-dependency requirement.
- [x] Run compile and full unittest CI on Python 3.10, 3.12, and 3.13 for the three-main-tab UI, compact numeric fields, and automatic Extensions default; [push CI run #353](https://github.com/ImaterialC/Riri-the-splitter/actions/runs/47150771098) and [PR CI run #354](https://github.com/ImaterialC/Riri-the-splitter/actions/runs/47150786186) passed.
- [ ] Physically inspect normal and minimum window sizes, path-field behavior, and tab expansion on Windows 10/11.

**Acceptance:** Project contains all profile, folder, configuration, and primary action controls; Estimate opens its own tab; the five process actions open Log; numeric settings remain compact at minimum width; empty profile extension lists are populated from the engine's supported set. Linux CI is not a substitute for physical Windows visual verification.



## Phase 13 — Audit consistency and safe navigation fixes

- [x] Use one shared, output-aware scanner for Estimate and Split; exclude the actual nested output path without pruning its ancestor source folders.
- [x] Report inaccessible directories/files as an incomplete scan rather than silently presenting a complete result.
- [x] Verify Exact Parts feasibility with the bounded engine planner for complete files and mark sampled feasibility as unverified.
- [x] Protect project-level indexes with a recorded content hash; refresh or remove only unchanged Riri-owned indexes.
- [x] Distinguish symbol-based AI lookup simulation from part-based fallback when no symbols are indexed.
- [x] Expand known credential path exclusions to GitHub CLI and Google Cloud configuration files.
- [x] Refresh the AI handoff so it instructs contributors to resolve live branch/PR/version state.
- [x] Add regression tests for nested output, generated output re-scan, exact atom and indivisible-budget constraints, inaccessible paths, credential paths, index preservation, and AI-route fallback.
- [x] Run compile checks and the complete test suite on Python 3.10, 3.12, 3.13, and 3.15 on Ubuntu and Windows; [PR workflow run #399 passed 8/8 jobs](https://github.com/ImaterialC/Riri-the-splitter/actions/runs/47189531658).

**Acceptance:** Estimate and Split enumerate the same source candidates under identical scan settings; a nested output folder cannot hide sibling source folders; incomplete scans are visibly reported; Exact Parts never claims atom feasibility it has not established; project indexes are not overwritten or removed after manual edits; AI token reports accurately label symbol and fallback routes.


## Phase 14 — Utility-first compact GUI footprint

- [x] Reduce the default window to `900×460` and the minimum to `820×430`; do not maximize on startup.
- [x] Remove the repeated in-window brand/version banner; the title bar already identifies Riri.
- [x] Combine the five profile slots, profile name, and Save action into one toolbar row.
- [x] Tighten outer and settings spacing while preserving readable labels and the six text-labeled primary actions.
- [x] Keep Estimate and Log as separate main tabs and retain the dedicated Split / Options configuration tabs.
- [x] Update README and AI handoff with the compact utility-first layout contract.
- [ ] Physically inspect the normal and minimum window sizes, profile toolbar, path fields, and tab resizing on Windows 10/11.

**Acceptance:** Riri opens as a compact secondary utility with no oversized blank banner or duplicate branding. All project/profile, path, scan, configuration, estimate, log, and action features remain reachable. Python CI is required; Windows visual verification remains explicitly pending until performed on a real Windows desktop.


## Phase 15 — Narrower Options layout and persistent action dock

- [x] Reduce the default window width from 900 px to 760 px and the minimum width from 820 px to 700 px.
- [x] Bound source/output path, Extensions, Encoding, Ignore Patterns, and output-subfolder entry widths.
- [x] Remove horizontal expansion weights from Scanning/Safety and Output option groups.
- [x] Left-align the Output preferences rather than spreading them across equal-width columns.
- [x] Move the six primary actions out of the Project tab into a root-level dock.
- [x] Enclose the action row, separator, and Ready/status line in one bottom frame so tab content cannot push buttons below the viewport.
- [x] Update README and AI handoff with the new width and bottom-dock contract.
- [ ] Run the full CI matrix on the revised implementation.
- [ ] Physically inspect normal and minimum widths on Windows 10/11, including Options, path fields, tab changes, and the always-visible action dock.

**Acceptance:** a 760 px utility window has no oversized text inputs or evenly distributed empty space in Options. The six primary actions remain visible and visually grouped with the status line on every main tab. Automated tests and a real Windows visual check are required before merge.


## Phase 16 — Compact Estimate and readable operation log

- [x] Keep the screenshot-12 reference default width at 760 px; size fields and table columns to content, not unused space.
- [x] Align Encoding and Ignore Patterns to identical entry widths.
- [x] Shorten option and Estimate explanations without dropping their behavior/safety meaning.
- [x] Make Estimate summary responsive and left-aligned; narrow the default table columns to fit the workspace.
- [x] Use local `HH:MM:SS.sss` log timestamps with no timezone suffix or GUI source label.
- [x] Render log line breaks/continuations and remove escaped ANSI sequences.
- [x] Add Save Log export as UTF-8 text.
- [x] Report per-file threshold triggers, budget lower bounds/driver, actual part count, source size and estimated tokens.
- [x] Expand run summary with file counts, parts, source size/tokens, generated output size, AI-readable token total, and machine-only metadata.
- [x] Launch through `pyw.exe`/`pythonw.exe` and detach the batch wrapper to avoid a persistent console.
- [x] Add `run_gui.vbs` as a fully hidden entry point so the command window does not flash on GUI launch.
- [x] Run the full CI matrix: [run #47199863540 passed 8/8 Ubuntu/Windows jobs on Python 3.10, 3.12, 3.13, and 3.15](https://github.com/ImaterialC/Riri-the-splitter/actions/runs/47199863540).
- [ ] Physically verify the Windows GUI/log/launcher.

**Acceptance:** Estimate fits the 760 px reference width with concise aligned information. Logs are readable/exportable and explain every split plus total size/token cost. Launching the GUI leaves only the GUI window open apart from transient launcher startup.
