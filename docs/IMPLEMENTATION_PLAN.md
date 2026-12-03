# Implementation Plan and Acceptance Checklist

Read [AI_HANDOFF.md](AI_HANDOFF.md) first. This file is the task queue; check an item only after its acceptance criteria and tests pass.

## Phase 0 — Documentation baseline

- [x] Create the mandatory AI handoff contract.
- [x] Record the actual V1 source behavior and limitations.
- [x] Record the current V4 output layout and define Compact vs Extended output.
- [ ] Link the handoff and research from the repository README.
- [ ] Keep this checklist current as implementation progresses.

**Acceptance:** a new AI agent can start from the README, read the handoff and research, identify the current branch/PR, and execute this plan without relying on chat history.

## Phase 1 — Versioning

- [ ] Add one canonical `x.y.z` version module initialized to `4.0.0`.
- [ ] Import the canonical version in the engine and GUI; remove hard-coded version strings.
- [ ] Display the full version in the GUI and CLI.
- [ ] Add a GitHub Actions workflow triggered only by a `pull_request: closed` event where `merged == true`.
- [ ] Workflow increments patch by one on current `main`, retries on a concurrent push race, and never increments for unmerged PRs.
- [ ] Add workflow-level safeguards and documentation for default-branch write permission / branch protection.
- [ ] Add tests for version parsing, increment behavior, and major/minor preservation.

**Acceptance:** one merged PR event advances `4.0.0` to `4.0.1`; non-merged PR events do nothing. Concurrent merge handlers must not lose an increment. Normal commits and workflow pushes must not recursively bump the version.

## Phase 2 — Output format toggle

- [ ] Add profile setting `extended_context`, default `true`.
- [ ] Strictly normalize the value as a JSON boolean.
- [ ] Migrate legacy profiles missing the key to `true`.
- [ ] Add the GUI checkbox **Generate extended AI context (V4)**.
- [ ] Pass the setting to the engine as an explicit output-mode argument.
- [ ] Add each part's full SHA-256 to the human-readable index.
- [ ] Implement Compact index output without writing `manifest.json`, `README_AI.md`, or `*.context.md`.
- [ ] Embed a bounded, schema-validated machine-readable payload in Compact `INDEX.md` so maintenance operations still work.
- [ ] Update manifest loading to read either the V4 JSON sidecar or the Compact index payload.
- [ ] Keep Verify, Join, cache hits, stale-output cleanup, ownership checks, and force-refresh behavior valid in both modes.
- [ ] Do not generate a duplicate root-level project index for a single-file input.
- [ ] Make the estimator's output-size projection reflect the chosen output mode.

**Acceptance:** a split run in either mode produces source parts with bytes identical to the original. Compact mode has only part files and one source index in the `.parts` directory; Extended mode includes the context package. Verify and Join succeed in both modes. Clean preserves manual edits/extra files in both modes. Old profiles still select Extended mode.

## Phase 3 — Per-part Quick Estimate

- [ ] Preserve current total metrics while adding per-file details.
- [ ] Calculate per-file required parts independently for line, byte, and estimated-token budgets.
- [ ] Identify all dimensions tied for the highest part-count requirement.
- [ ] Generate a balanced projected row for each part, with line range, lines, bytes, tokens, utilization, and limiting budget.
- [ ] Report “kept whole” when thresholds are reached but all budgets still fit, matching engine behavior.
- [ ] For Exact parts, compare requested count with minimum budget-driven count and flag infeasibility.
- [ ] Label full-file versus sampled estimates and the token heuristic limitations.
- [ ] Add tests where lines are the only driver, bytes are the only driver, tokens are the only driver, and multiple drivers tie.
- [ ] Add tests for small full-file estimates, large sampled estimates, exact count feasible/infeasible cases, filtered files, and output-mode metadata sizing.
- [ ] Add a scrollable file/part estimate tree to the GUI, cap rendered rows, and report omitted rows.

**Acceptance:** a user can see why the estimate expects a certain part count and, for each predicted part, whether line, size, or token utilization is closest to its configured limit. The estimate clearly states that it is approximate and may differ from semantic partitioning.

## Phase 4 — Tooltips and UI polish

- [ ] Add a reusable tooltip helper with no third-party package.
- [ ] Attach tooltips to all profile controls, inputs, checkboxes, Browse buttons, strategy controls, and settings.
- [ ] Attach tooltips to Estimate, Dry Run, Split Now, Verify Parts, Join Parts, and Clean Output.
- [ ] Explain every estimate metric and the per-part table columns.
- [ ] Explain output modes and retain visible warning text for Include Sensitive Files.
- [ ] Test that tooltips do not block click/focus/keyboard operation.
- [ ] Review the main window at normal 1080×760 and maximized 1240×900 layouts.

**Acceptance:** no actionable control requires the user to infer its behavior from an undocumented label. Tooltip text is concise, specific, and accurate.

## Phase 5 — Regression and platform verification

- [ ] Run all unittest tests.
- [ ] Run compile checks for every runtime module.
- [ ] Run GitHub Actions Python matrix (3.10, 3.12, 3.13).
- [ ] Test split/verify/join for Compact and Extended modes.
- [ ] Test directory mode and single-file mode for both modes.
- [ ] Test force refresh with unchanged output, edited parts, changed index, and extra user files.
- [ ] Verify current profile migration from the old profile schema.
- [ ] On Windows 10/11, manually test Tkinter layout, tooltips, path display, `python.exe`/`pythonw.exe`, launchers, Explorer drag-and-drop, and output folder contents.

**Acceptance:** all automated tests and CI pass. Windows-only claims are only marked complete after a real Windows run.

## Phase 6 — PR handoff

- [ ] Update user documentation and PR body with behavior changes and limitations.
- [ ] Record completed phases and test results in the handoff.
- [ ] Confirm exact branch, head SHA, PR state, and latest CI result.
- [ ] Confirm that `main` remains untouched and the PR is still unmerged.
- [ ] Leave the PR draft unless the user expressly authorizes marking it ready or merging it.
