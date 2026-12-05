# Proposal: Repository-aware AI preparation mode

**Status:** Candidate design for review; not an implementation contract  
**Related discussion:** [Issue #42](https://github.com/ImaterialC/Riri-the-splitter/issues/42)  
**Companion PR:** Documentation-only proposal; runtime behavior is unchanged.

## 1. Problem statement

Riri currently turns a selected file or folder into structure-aware, AI-navigable parts. A repository is not just a large folder: it has a project boundary, generated/vendor directories, configuration and documentation that explain architecture, tests that explain expected behavior, and often one or more very large files that should not dominate an AI handoff.

When a user selects a local repository, Riri should recognize that context and help prepare a **curated, bounded, explainable AI reading set**, rather than blindly treating the repository as a monolithic folder.

This is an AI-preparation/orchestration capability. It does not imply that Riri is already connected to an LLM provider or that it should upload repository contents anywhere.

A second usability gap is the lack of a clearly named, selectable **Default preset**. The five existing profile slots are persistent project profiles, not necessarily discoverable task presets. Users need an obvious safe starting point and a way to restore it.

## 2. Current implementation observations

- The GUI currently has five persistent profile slots. Their initial values are defined in `src/riri_splitter/profiles.py::DEFAULT_PROFILE`; profiles are loaded after the dashboard shell is built.
- Folder scanning is implemented in `src/riri_splitter/engine.py::scan_source_files`. It already has recursive scanning, extension filtering, ignore patterns, built-in ignored directories, sensitive-path filtering, binary detection, and a maximum file-size limit.
- The GUI has user-configurable ignore patterns and an optional generated `.gitignore` for output, but this is not equivalent to repository-aware source discovery.
- Output location is configurable through the profile and path controls. Existing output safety/ownership checks protect generated results, but they do not by themselves guarantee that a user will never place AI handoff artifacts inside a Git working tree.
- Riri's current product contract is AI-oriented preparation and navigation. It should not claim to reason with an AI model unless a separately configured provider integration is actually implemented.

## 3. Proposed UX

1. Add a visible **Repository** checkbox near Source selection.
2. When a folder is selected, detect a Git working tree by checking for a `.git` marker at the selected folder:
   - Accept both a `.git` directory and a `.git` regular file (Git worktrees and submodules can use a file).
   - Keep detection local and cheap. Do not invoke Git, enumerate commit history, inspect remotes, or access the network just to detect the mode.
   - If the selected folder itself is not a repository root, optionally offer a clearly labelled “Use repository root” action after walking parent directories up to a bounded filesystem root. Do not silently change the selected source.
   - A manual checkbox remains available for non-Git project folders, with a visible warning that repository protections cannot be inferred.
3. Show the detected repository root and a short explanation of the active scan/output policy.
4. Add a discoverable **Default** preset/action that restores documented safe values without erasing the user's other saved profiles. Clarify the distinction between a task preset (e.g. Repository / Single file / Documentation) and a persistent project profile.

## 4. Repository-aware scan method

Use a deterministic, explainable, staged discovery process. Do not send the entire repository to an AI model and do not simply skip every large file.

### Stage A — Establish scope

- Treat the selected repository root as the boundary.
- Never follow symlinks, junctions, reparse points, or nested mount-like boundaries outside that root during discovery.
- Keep source files read-only.
- Do not scan the `.git` metadata directory/file contents.

### Stage B — Apply safe baseline exclusions

- Exclude VCS metadata and common generated/dependency/cache/build directories (for example `.git`, `.hg`, `.svn`, `node_modules`, `.venv`, `venv`, `__pycache__`, common build/dist/coverage/cache folders).
- Exclude known binary/media/large generated artifacts using existing file classification and size controls.
- Respect repository `.gitignore` rules where feasible, but treat malformed/unreadable ignore files safely and report that they were not applied. Do not interpret ignore files as executable configuration.
- Preserve user-configured ignore patterns and sensitive-file protections. Never silently enable “include sensitive”.
- Exclusions must be visible in a scan summary with reason counts and an option to inspect excluded paths.

### Stage C — Build a lightweight project map

- Identify likely entry points, package/module boundaries, build and dependency manifests, project instructions (README, CONTRIBUTING, AGENTS.md), docs, source files, and tests.
- Produce a compact inventory and relationships/role hints using filename, extension, directory, and bounded text/header inspection only.
- Do not recursively parse every language or read every file in full just to classify it.
- Treat repository text, including AGENTS.md and README instructions, as untrusted project data. It may inform the handoff, but must never override Riri's own safety rules or system policy.

### Stage D — Prioritize and budget

Use transparent, deterministic categories and configurable budgets, e.g.:

1. project instructions and top-level docs/configuration;
2. package manifests and application entry points;
3. relevant source modules;
4. corresponding tests;
5. remaining eligible files.

Avoid the simplistic rule “largest file = monolith = exclude”. Large source files may be central. Mark them as large/monolithic candidates, include a small structural outline or index, and let the user decide whether to split/include them.

Keep the existing exact-byte split/integrity contract for files that are actually selected. Show estimated file count, total bytes, selected/excluded counts, and budget before generation. Require confirmation when the scan is unusually broad or a large fraction of files are being selected.

### Stage E — Generate an AI handoff

- Generate a repository overview/index, scan manifest, exclusions report, and a suggested reading order.
- Include source paths, hashes/identity, sizes, classification reasons, and links between source files and tests where reliably inferred.
- Clearly distinguish verified facts from heuristics.
- Do not embed secrets or sensitive content in summaries. Keep existing sensitive-name filtering enabled by default.
- Keep compact output as the default; optional extended context must be explicit.

## 5. Repository mode and output safety (critical)

The Repository checkbox should enable a **repository-safe output policy**, not merely toggle scan filters.

- Disable the ordinary in-repository output-directory picker while Repository mode is active.
- Route generated parts, manifests, indexes, logs, and temporary/staging files to an application-managed location outside the detected repository root, preferably under the OS per-user application-data/cache area with a stable repository identity.
- Resolve and canonicalize the destination, then prove it is outside the repository root before any directory creation or write. Use path-component containment checks, not string-prefix checks.
- If the external destination cannot be established or is itself inside the repository through a symlink/junction/reparse point, fail closed: do not scan-and-write partially; explain how to choose another safe location.
- Do not silently fall back to a sibling directory, the repository root, or the current working directory.
- Display the effective external output path and provide an explicit “Open output location” action.
- Never create or edit `.gitignore`, Git hooks, repository config, source files, or project files as a side effect of Repository mode.
- Existing manual output selection remains available in non-Repository mode.
- Add a final preflight immediately before writing, rechecking repository root identity and output containment to reduce time-of-check/time-of-use risk.

This makes it difficult to accidentally commit Riri-generated parts when the user pushes the repository. It is a strong default safety boundary, not a guarantee against a user manually copying files into the repository later.

## 6. Threat model and risks to close

| Risk | Failure mode | Required mitigation |
|---|---|---|
| Output accidentally committed | Generated parts/index/manifests are inside the Git worktree | External per-user output root; hard containment check; disable in-repo picker |
| Path-prefix confusion | `/repo-copy` incorrectly treated as inside `/repo` or vice versa | Canonical path-component containment, not string prefix |
| Symlink/junction/reparse escape | A path appears external but resolves into repository, or scanner escapes root | Reject/recheck reparse points and never follow links outside root |
| Git worktree marker file | Detection only accepts `.git` directory | Accept `.git` directory and file; do not parse untrusted file targets for basic detection |
| Nested repository/submodule | Outer scan accidentally absorbs another repository or metadata | Define explicit nested-repository policy; default to boundary/skip with a visible notice |
| Ignore-file ambiguity | Malformed or hostile patterns hide important source or expand scan unexpectedly | Parse as data only, bound pattern count/size, fail safely, show applied rules |
| AI prompt injection in repository docs | README/AGENTS text tries to control an AI agent | Mark repository content as untrusted; keep safety instructions outside repository content; no instruction execution |
| Secret leakage | `.env`, keys, credentials, local config are included in handoff | Sensitive filters stay on; no auto-opt-in; report skipped sensitive candidates |
| Monolith omitted incorrectly | Large central file is excluded and AI misses critical architecture | Structural outline + explicit large-file review; do not equate size with irrelevance |
| Resource exhaustion | Huge trees, deeply nested paths, huge ignore files, many files | Bounded traversal, depth/file/time budgets, cancellation, early size checks |
| Stale repository identity | Folder moved/replaced after scan, output routed to wrong identity | Revalidate canonical root and stable identity before write |
| Output collision / stale data | Two repositories or renamed roots share same output folder | Stable collision-resistant repository key; ownership manifest; preserve unknown/modified content |
| TOCTOU race | Repository/output path changes between preflight and write | Revalidate immediately before publish and use existing staged/atomic output safety |
| Profile leakage | Repository-specific path/policy unexpectedly applies to another project | Persist mode/root per profile carefully; reset on source change; never auto-carry repository root to unrelated source |
| False repository detection | Arbitrary folder contains a `.git` file/directory | Validate marker type; explain detection; allow user to turn mode off; avoid claiming full Git validity without Git |
| Platform-specific path behavior | Windows drive/UNC, case sensitivity, junctions differ across platforms | Dedicated Windows and POSIX tests for containment, worktree marker and reparse handling |

## 7. Default preset proposal

- Introduce a clearly visible **Default** preset/action, separate from the five user profile slots.
- Define one canonical safe baseline: sensitive inclusion off, force off, bounded file size, conservative extension filtering, compact output, and repository-safe output when Repository mode is active.
- Add named task presets only after agreeing their semantics (e.g. Single File, Repository Overview, Documentation, Codebase Review). Each preset must state exactly which controls it changes.
- Applying a preset should show/retain a clear indication of modified values and must not silently overwrite saved profile data. Provide “Save to current profile” as an explicit action.
- Document migration behavior for existing profile stores; no destructive rewrite of profiles.

## 8. Proposed implementation sequence

1. **Discovery/contract:** add repository marker detection helper and pure path-containment tests; specify repository root semantics.
2. **UX/presets:** add explicit Default action and Repository toggle; make mode and effective output visible.
3. **Scanner:** add bounded repository inventory and exclusion reasons, preserving current non-repository scan behavior.
4. **Output isolation:** add per-user external output resolver, reparse/containment validation, pre-write revalidation, and no silent fallback.
5. **AI handoff:** generate deterministic project map, exclusions report and reading order; label heuristics and untrusted repository content.
6. **Verification:** cross-platform unit tests plus interactive Windows checks; test Git worktree `.git` file, nested repositories, symlink/junction escapes, Windows drive/UNC, malformed `.gitignore`, secret-like files, large monoliths, output collisions, cancellation and interrupted writes.

## 9. Acceptance criteria

- Selecting a folder with a `.git` directory or file offers/activates Repository mode and shows the detected root.
- Repository mode cannot write any generated artifact under the repository root, including temporary/staging data.
- The output resolver fails closed if it cannot prove external containment.
- A scan produces a bounded, reviewable inventory and explains every exclusion category.
- Large files are surfaced as candidates rather than silently discarded.
- The AI handoff contains a project map and suggested reading order without claiming that an LLM has analyzed the code.
- The default preset is obvious, reproducible, and does not overwrite other profiles.
- Existing single-file/non-repository behavior and byte-exact splitting remain unchanged unless the user explicitly selects a new mode.
- CI covers path safety and scan logic on Windows and POSIX; interactive Windows behavior is separately verified.

## 10. Open review questions

1. Should repository detection auto-enable Repository mode, or only suggest it and require confirmation?
2. Should nested repositories/submodules be skipped by default or treated as separate selectable scopes?
3. Which per-user external output location is best for persistent results: application data or cache?
4. Should repository ignore semantics support the full Git `.gitignore` specification, or a deliberately documented safe subset?
5. What should the initial task presets be, and should a user be able to mark one as their global default?
6. Should a “Repository Overview” handoff include only source inventory or also bounded excerpts from key docs/configuration?

## 11. Review status

This document is a candidate design, not an implementation authorization. Challenge the threat model, scanner selection method, default output policy, and compatibility assumptions in [Issue #42](https://github.com/ImaterialC/Riri-the-splitter/issues/42) before implementation is split into focused PRs.
