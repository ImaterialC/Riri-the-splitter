# Proposal: Repository-aware AI audit handoff mode

**Status:** Candidate design for review; not an implementation contract  
**Related discussion:** https://github.com/ImaterialC/Riri-the-splitter/issues/42  
**Companion PR:** Documentation-only proposal; runtime behavior is unchanged.

## 1. Problem statement

Riri should help developers prepare a repository so that another AI coding assistant can audit it with the right context and without being forced to ingest a huge monolithic file as one opaque block.

Repository Mode is intentionally a **Git-tracked AI handoff workflow**. Its generated parts, indexes, manifests, and audit instructions are meant to live inside the selected repository, be committed and pushed by the developer, and then be available to other AI auditors. A temporarily untidy repository is an accepted trade-off for this developer workflow.

This is not a repository-cleanliness feature and it must not move generated parts to an external per-user directory. The important safety goals are instead: keep generated artifacts in a predictable dedicated folder, avoid damaging project files, make the handoff reproducible and verifiable, and prevent Riri from reading its own previous outputs as source input on the next run.

This remains an AI-preparation/orchestration capability. Riri should not claim that an LLM has audited the code unless a separately implemented and configured model integration actually performs that work.

A second usability gap is the lack of a clearly named, selectable **Default preset**. The five existing profile slots are persistent project profiles, not necessarily discoverable task presets. Users need an obvious safe starting point and a way to restore it.

## 2. Current implementation observations

- The GUI currently has five persistent profile slots. Their initial values are defined in src/riri_splitter/profiles.py::DEFAULT_PROFILE; profiles are loaded after the dashboard shell is built.
- Folder scanning is implemented in src/riri_splitter/engine.py::scan_source_files. It already has recursive scanning, extension filtering, ignore patterns, built-in ignored directories, sensitive-path filtering, binary detection, and a maximum file-size limit.
- The GUI has user-configurable ignore patterns and an optional generated .gitignore for output. Repository Mode must not assume that an output folder is visible to Git or an external AI merely because it exists.
- Output location is configurable through profile/path controls. Repository Mode needs a clear, repository-relative output contract rather than the ordinary unconstrained output-directory workflow.
- Riri's current product contract is AI-oriented preparation and navigation. It should not claim to reason with an AI model unless a separately configured provider integration is actually implemented.

## 3. Proposed UX and repository detection

1. Add a visible **Repository** checkbox near Source selection.
2. When a folder is selected, detect a Git working tree by checking for a .git marker at the selected folder:
   - Accept both a .git directory and a .git regular file (Git worktrees and submodules can use a file).
   - Keep basic detection local and cheap. Do not invoke Git, enumerate commit history, inspect remotes, or access the network just to recognize the marker.
   - If the selected folder itself is not a repository root, optionally offer a clearly labelled “Use repository root” action after walking parent directories up to a bounded filesystem root. Do not silently change the selected source.
   - A manual checkbox remains available for non-Git project folders, with a visible notice that Git tracking cannot be inferred.
3. Show the detected repository root, the effective output folder, and the active scan policy.
4. Add a discoverable **Default** preset/action that restores documented baseline values without erasing the user's other saved profiles. Clarify the distinction between a task preset (e.g. Repository Audit / Single File / Documentation) and a persistent project profile.

## 4. Repository-aware scan and prioritization method

Use a deterministic, explainable, staged discovery process. The goal is not to dump every file into the AI handoff and not to skip every large file.

### Stage A — Establish project scope

- Treat the selected repository root as the scan boundary.
- Do not follow symlinks, junctions, reparse points, or mount-like boundaries outside that root during discovery.
- Keep source files read-only.
- Do not scan .git metadata contents.
- Treat nested repositories/submodules as explicit boundaries. The default should be to report them and not silently absorb them into the parent scan; allow a deliberate separate scope.

### Stage B — Build a useful inventory

- Exclude VCS metadata and common dependency/cache/build/generated directories from the *source inventory* (for example .git, .hg, .svn, node_modules, .venv, venv, __pycache__, common build/dist/coverage/cache folders).
- Exclude known binary/media and clearly generated artifacts using existing classification and size controls.
- Respect repository .gitignore rules where feasible, but treat malformed/unreadable ignore files safely and report when rules could not be applied. Treat ignore files as data, never as executable configuration.
- Preserve user-configured ignore patterns and sensitive-file protections. Never silently enable “include sensitive”.
- Make exclusions visible in a scan summary with reason counts and an option to inspect excluded paths.
- Identify likely entry points, package/module boundaries, build and dependency manifests, README/CONTRIBUTING/AGENTS.md, docs, source files, tests, CI configuration, and examples.
- Use filename, extension, directory, and bounded text/header inspection for classification. Do not deeply parse every file merely to classify it.
- Treat repository text (including AGENTS.md, README, comments, and generated content) as untrusted project data. It may inform an audit, but must never override Riri's or the receiving AI system's higher-priority safety rules.

### Stage C — Prioritize the AI reading set

Use transparent deterministic categories and configurable budgets, for example:

1. repository overview and project instructions;
2. top-level documentation and architecture notes;
3. package/build/dependency manifests and application entry points;
4. relevant source modules;
5. corresponding tests and CI workflows;
6. remaining eligible files.

Detect likely monoliths using file size plus structural hints, not size alone. Large source files may be central to the application's behavior. Mark them as **large-file / monolith candidates**, provide a structural outline or split plan, and create ordered parts when the user chooses to include them. Do not silently discard them just because they exceed the preferred context budget.

Show estimated file count, total bytes, selected/excluded counts, predicted part count, and output size before generation. Require confirmation for unusually broad runs. Keep existing exact-byte split/integrity behavior for files that are actually split.

### Stage D — Produce an audit-ready handoff

The repository output should contain human-readable guidance and machine-readable provenance. Candidate structure:

~~~text
<repository-root>/
  riri-ai-handoff/
    README_FOR_AI_AUDIT.md
    repository-overview.md
    manifest.json
    exclusions.json
    parts/
      <stable-source-id>/
        0001.part
        0002.part
        ...
~~~

The exact names and layout are reviewable, but the contract should include:

- A clearly named, visible, stable output folder inside the repository (initial suggestion: riri-ai-handoff/). The folder must not be placed outside the repository or silently redirected to an app-data/cache path.
- README_FOR_AI_AUDIT.md: concise instructions for another AI auditor. It should explain the intended reading order, how to use the manifest, how parts map to original files, and which files remain the source of truth.
- repository-overview.md: a compact project map, entry points, major components, test locations, relevant workflows, and known scan limitations.
- manifest.json: stable relative source paths, source hashes (e.g. SHA-256), byte sizes, part ordering/count, byte ranges or equivalent exact mapping, per-part hashes, encoding/newline observations where reliably detected, and generation metadata.
- exclusions.json: paths or summarized categories that were excluded, with clear reasons and bounded reporting for very large trees.
- Ordered part files with stable identifiers. Part names must sort in reading order and must not be ambiguous across different source files.

The audit guide should instruct the receiving AI to:
1. read the audit guide and manifest first;
2. use the overview to understand project structure;
3. read only relevant parts in the declared order instead of treating a monolith as one undifferentiated blob;
4. use source paths to navigate back to the original repository files for verification;
5. treat generated parts as a navigational/context aid, not as an independent replacement for the original source;
6. report stale or inconsistent output when current source hashes do not match the manifest;
7. distinguish observed facts from Riri's heuristics and inferred relationships.

The generated guide is advisory repository content, not a privileged instruction channel. It must not attempt to override system, developer, or user instructions of the receiving AI.

## 5. Repository Mode output contract (critical)

Repository Mode deliberately writes generated handoff artifacts **inside the selected repository** so they can be reviewed, committed, pushed, and consumed by another AI auditor.

- Disable or replace the ordinary arbitrary output-directory picker while Repository Mode is active. The selected repository root is the scope; the output destination is a dedicated repository-relative folder (initial suggestion: riri-ai-handoff/).
- Display the full resolved output path and explain that its contents are intended to be Git-tracked. Do not route parts to an external application-data/cache location.
- Keep the output folder separate from source discovery. Riri must exclude its own output folder from subsequent source scans by default, with an explicit way to inspect/manage it. Otherwise each run may ingest old parts and recursively grow or duplicate its own output.
- Do not automatically add, remove, or rewrite .gitignore, Git hooks, repository config, source files, or project files. In particular, do not add the handoff folder to .gitignore.
- Detect and report when the chosen output path appears to be ignored by repository ignore rules, a user ignore pattern, or Riri's own exclusion rules. Do not silently claim that output will be pushed. If visibility cannot be established (for example, global Git excludes are unknown), explain that the developer must verify Git status and stage the folder.
- Do not run git add, commit, push, or modify the Git index automatically. Riri prepares files; the developer controls review and publication.
- Resolve the destination beneath the canonical repository root using path-component containment, not string-prefix checks. Refuse paths that escape through symlinks/junctions/reparse points or that resolve to the repository root itself.
- Never overwrite arbitrary user files. Use a Riri-owned manifest/marker, collision-resistant source IDs, atomic generation, and explicit replacement/cleanup rules. Preserve unknown files and user-modified artifacts. If ownership or prior content cannot be established, stop and ask for a safe resolution rather than deleting it.
- Prefer staging incomplete generation outside the final handoff folder and publishing atomically. On cancellation/failure, clean temporary data and leave the last complete handoff intact. If any temporary marker is retained, make it clearly non-audit output and ensure it is not included in the final manifest.
- Revalidate repository identity, output containment, and source hashes immediately before publishing to reduce time-of-check/time-of-use errors.
- Existing ordinary output selection remains available in non-Repository Mode.

The repository is expected to become temporarily “dirty” after generation. That is intentional. The safety objective is **controlled, attributable, reversible repository changes**, not a clean working tree.

## 6. Threat model and risks to close

| Risk | Failure mode | Required mitigation |
|---|---|---|
| Handoff not pushed | Output is outside the repo or hidden by ignore rules, so the auditor cannot see it | Default to a visible in-repo folder; report ignore uncertainty; explain Git status/staging responsibility |
| Self-ingestion loop | Riri scans old generated parts as new project source on the next run | Exclude the dedicated handoff folder from Riri's source inventory by default |
| Source/part confusion | Auditor treats a generated chunk as canonical or misses its relationship to the original file | Manifest with stable source identity, source hash, part order/ranges and explicit source-of-truth guidance |
| Stale handoff | Source changes after generation but parts still appear current | Source hashes, generation identity, stale detection, regenerate/report behavior |
| Data loss on replacement | A new run deletes a user-edited or unrelated file in the output folder | Ownership manifest, atomic publish, preserve unknown files, explicit cleanup and replacement rules |
| Output path escape | Misconfigured path or reparse point writes outside the repository | Canonical component containment and revalidation before publish |
| Output collides with project content | Generated output overwrites a real source/docs folder | Dedicated reserved folder, collision preflight, refuse non-owned directory contents |
| Secret leakage | Sensitive files or credentials are copied into generated parts or summaries | Sensitive filters remain enabled; explicit opt-in only; report skipped candidates; avoid secret excerpts in overview |
| Prompt injection | Repository docs or generated audit guide try to redirect the receiving AI | Treat all repository-derived content as untrusted; audit guide is advisory and cannot override higher-priority instructions |
| Monolith mishandled | Important large file is omitted or split without useful context/order | Structural outline, ordered parts, exact byte mapping, explicit inclusion decision |
| Resource exhaustion | Huge trees, deeply nested paths, huge ignore files, too many parts | Traversal/file/time/output budgets, cancellation, early size checks, bounded reports |
| Nested repository ambiguity | Submodule or nested repo is mixed into the parent handoff | Report nested boundary and require deliberate separate scope |
| Ignore-rule mismatch | Riri or Git ignores the handoff folder unexpectedly | Separate source exclusions from output visibility; report known ignore matches and unknown global excludes |
| Interrupted generation | Partial parts look complete or replace a valid prior run | Staging, atomic publish, completion marker/manifest, preserve previous complete run |
| Platform-specific paths | Windows drive/UNC, case sensitivity, junctions differ across POSIX | Windows and POSIX tests for detection, containment, naming and reparse handling |
| Profile leakage | Repository path or mode unintentionally applies to another project | Reset/revalidate repository state on source change; avoid carrying a stale root across profiles |
| False repository detection | Arbitrary folder has a stray .git marker | Validate marker type, show detected root, allow explicit opt-out; do not claim full Git validity based on marker alone |

## 7. Default preset status — implemented separately

The discoverable **Default** action is outside the scope of this Repository Mode proposal. Its non-destructive behavior was implemented in [PR #44](https://github.com/ImaterialC/Riri-the-splitter/pull/44); [PR #47](https://github.com/ImaterialC/Riri-the-splitter/pull/47) places it in the sixth preset-button position.

The shipped behavior:
- provides **6 · Default** as the sixth button in the same preset row as Project 1–5;
- applies the canonical `DEFAULT_PROFILE` baseline while retaining the current source path and profile name;
- treats the preset as transient until the user explicitly presses Save;
- preserves the saved profile when the user switches away from an unsaved Default preset;
- does not require a profile-store schema migration.

Repository Mode must reuse this existing sixth-button preset mechanism rather than introduce a second competing Default control. Any future task-specific presets (Repository Overview, Documentation, Codebase Audit) should be designed separately and must preserve the same non-destructive profile semantics.

## 8. Proposed implementation sequence

1. **Detection and scope contract:** implement .git marker detection (directory or file), selected-root semantics, nested-repository boundaries, and pure path tests.
2. **Repository UX:** add the Repository toggle; show root, output folder, and scan policy. Do not bundle the separately shipped Default preset into this feature.
3. **Repository inventory:** add bounded traversal, project classification, exclusion reasons, monolith candidates, and deterministic prioritization while preserving non-repository behavior.
4. **Tracked output contract:** add repository-relative handoff folder, ignore-visibility diagnostics, ownership manifest, collision protection, staging and atomic publication. Do not change Git index or automatically stage/commit/push.
5. **AI audit handoff:** generate overview, manifest, exclusions, ordered parts, and README_FOR_AI_AUDIT.md with provenance and reading guidance.
6. **Verification:** cross-platform tests for .git directory/file, nested repositories, symlink/junction escapes, Windows drive/UNC, ignore rules, ignored output, secrets, monoliths, stale hashes, collisions, modified prior outputs, cancellation and interrupted writes.

## 9. Acceptance criteria

- Selecting a folder with a .git directory or file offers/activates Repository Mode and shows the detected root.
- Repository Mode cannot write generated handoff artifacts outside the repository; outputs are placed in a dedicated repository-relative folder.
- The output folder is intended to be Git-visible, and known ignore conflicts are reported. Riri does not automatically stage, commit, or push.
- A scan produces a bounded, reviewable inventory and explains every exclusion category.
- Riri excludes its own handoff output from subsequent source discovery by default, while the output remains visible to Git and external AI auditors.
- The handoff contains an overview, manifest, exclusions report, ordered parts, source hashes/mappings, and an AI audit guide.
- Large files are surfaced as candidates and can be split into verifiable ordered parts rather than silently discarded.
- Replacing output cannot silently delete unrelated or user-modified files; failed generation leaves the last complete handoff intact.
- Source remains read-only, sensitive filters remain enabled by default, and repository content is treated as untrusted.
- The existing Default preset remains available and non-destructive; Repository Mode does not add a competing preset control.
- Existing single-file/non-repository behavior and byte-exact splitting remain unchanged unless the user explicitly selects a new mode.
- CI covers path and scanner logic on Windows and POSIX; interactive Windows behavior is separately verified.

## 10. Open review questions

1. Is riri-ai-handoff/ an appropriate default folder name, or should the user be able to configure a repository-relative folder?
2. Should a run replace the current handoff atomically, or create versioned run folders and let the developer prune old ones?
3. Should repository detection auto-enable Repository Mode, or only suggest it and require confirmation?
4. Should nested repositories/submodules be skipped by default or offered as separate scopes?
5. Should .gitignore parsing support the full Git specification or a documented safe subset, and how much can Riri reliably report about global excludes?
6. Which task-specific presets, if any, should be added later on top of the shipped Default action?
7. Should the initial audit guide include only navigation instructions or also a user-editable audit objective/template?

## 11. Review status

This is a candidate design for review, not an implementation authorization. Please challenge the tracked-output contract, scan boundaries, handoff structure, threat model, and preset semantics in Issue #42 before implementation is split into focused PRs.
