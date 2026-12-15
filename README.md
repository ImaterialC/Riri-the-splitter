## AI Code Audit — Start Here (ai-code-slices/00_MAP.md)
**STOP before reading large source files or scanning the full tree.** Pre-built symbol jump-maps and byte-exact slices for this repository are indexed in [`ai-code-slices/00_MAP.md`](ai-code-slices/00_MAP.md).

- **Step 1:** Open [`ai-code-slices/00_MAP.md`](ai-code-slices/00_MAP.md) first for the file inventory, split monolith folders, and unsplit symbol index.
- **Chat / MCP / Bounded-fetch AI:** Follow `00_MAP.md` → `<folder>/index.md` → read ONLY the targeted `.txt` slices (2 hops max; do not fetch monoliths whole).
- **Shell / Local-clone AI:** Use `<folder>/index.md` and the unsplit symbol index as your symbol-to-`Orig Lines` jump table, then read exact line ranges from canonical files (skip `.txt` mirrors and exclude `ai-code-slices/` from grep).
- **Audit rules:** Always cite **original repository line numbers** (`Orig Lines`), never slice-local line `1`. Canonical source files are authoritative; inspect `docs/` and `tests/` directly when relevant.

# Riri Splitter v4

Riri turns a source file or project folder into structure-aware parts that are easier for AI tools to navigate. Original source bytes are preserved, and generated parts can be verified or joined back into the source.

## Start on Windows

Requirements: **Windows 10/11** and **Python 3.10+** with Tkinter. Riri uses only the Python standard library.

- **GUI (recommended):** double-click [`run_gui.vbs`](run_gui.vbs).
- **GUI with a visible command wrapper:** [`run_gui.bat`](run_gui.bat).
- **Command line:** [`run_cli.bat`](run_cli.bat).

Drop one file or one folder onto the GUI launcher, or drop one item into the open application.

To create a desktop shortcut with the Riri icon, double-click `Create Riri Shortcut.vbs` once. It creates `Riri Splitter.lnk` on the current user's Desktop. Keep the repository folder in place after creating the shortcut. The GUI uses the original `Riri.png`; the shortcut uses its matching `Riri.ico`. Windows controls the icons shown for the `.bat` and `.vbs` files themselves, so the custom artwork is applied to the shortcut and application window.

## Optional local install

For editable installation on Windows, Linux, or macOS, run `pip install -e .` from the repository root. This exposes the `riri` and `riri-gui` commands.

## Desktop Workspaces

The desktop app is organized into two top-level workspaces (`[ Local Split ] | [ GitHub CI Mirror ]`) with a collapsible bottom **Log Drawer** (`Show Log`, unread counter, full-history `Save Log…`).

### Local Split

1. Choose one of the five saved project slots (`1`–`5`) or click **Reset to Defaults** to apply the built-in baseline transiently without overwriting saved profiles until you click **Save**.
2. Select a source file or project folder (`File...` / `Folder...`) and an output parent folder (`Browse...`).
3. Run **Preview** to review approximate file, part, size (`KiB`/`MiB`), heuristic token, and time projections inline without writing output.
4. Choose **Split Now**, then **Open Output** to open the folder containing `0_INDEX_<project>.md` or `0_INDEX_<source>.md`.
5. Use **Verify...**, **Join...**, and **Clean...** (moving eligible Riri-owned results to the OS Recycle Bin by default, failing closed if unavailable).

Compact output is the default (`0_INDEX_<source>.md`, `3_SYMBOL_CATALOG.md`, machine-only `1_MANIFEST.json`, and byte-exact `P…L…_<source>` parts). Extended AI context adds `2_README_AI.md` and per-part context sidecars.

### GitHub CI Mirror

When a Git repository is detected in **Local Split**, Riri displays a one-line hint with an explicit **Switch to GitHub CI Mirror** button (never auto-switches). **GitHub CI Mirror** manages `.github/workflows/riri-ai-slices.yml` (pinned to the bundled `v4.0.74` reusable workflow) independently of **Local Split** profiles:

- **Separate persistence:** CI recent repositories (`recent_ci_repos`) live in `ci_state.json`. CI-only sessions never write to `profiles.json`, and existing legacy `repo_*` settings in `profiles.json` are preserved verbatim across Local Split saves.
- **Install, update, migrate, pause, resume, and uninstall:** Every workflow change previews targets, preserved Dependabot pins, optional `.gitignore` exception additions, and a full unified diff in a single confirmation sheet. Local YAML edits and pause/resume changes only take effect on GitHub after you commit and push to the default branch.
- **PR mirrors & teardown-first uninstall:** Optional PR mirror support publishes `pr<N>-ai-slices` for same-repository PRs and tears them down automatically on close/merge. **Uninstall...** requires verifying remote `ai-slices` / `pr<N>-ai-slices` mirror absence before moving the local workflow file to the OS Recycle Bin.
- **Preview Slices & secret warnings:** Runs a read-only `--dry-run` preview on the local working tree (with an explicit caveat that GitHub Actions runs on the pushed branch). Any secret-pattern warnings display a redacted path view and require explicit acknowledgement before workflow writes.
- **AI handoff helpers & legacy cleanup:** Copy-only **Copy AI Prompt (ai-slices)** and **Copy 00_MAP.md URL** buttons target the `ai-slices` mirror branch. **Clean Legacy Local Slices** uses verified ownership (`CleanPlan`) and always locks cleanup to the OS Recycle Bin (with a Git warning when artifacts are tracked).
- **Offline, non-GitHub, and GHES fallback:** Use **Copy CLI --repo-mode Command** to generate a quoted `riri split --repo-mode` CLI command for manual/offline/GHES use (never executed by the GUI).

Riri never runs Git commit or staging commands. Riri never automatically stages, commits, pushes, or deletes remote branches.

## CLI Repository Mode (`riri split --repo-mode`)

The CLI keeps full `riri split --repo-mode` local handoff generation intact (`ai-code-slices/` with top-sorted `00_MAP.md` featuring AST docstring summaries, default 8-hex LF-normalized `SHA-256` display prefixes, `01_UNSPLIT_SYMBOLS.md`, prefixless `<slug>/index.md`, `<NN>_L<start>-<end><ext>.txt` slices, and `AI_CODE_SLICES.md`). By default, AI-Only mode tracks ownership in an external per-user ledger (`%LOCALAPPDATA%\RiriSplitter\ledgers\` on Windows, `$XDG_STATE_HOME/riri-splitter/ledgers/` or `~/.local/state/riri-splitter/ledgers/` on POSIX); pass `--full-integrity` for in-repo `handoff-manifest.json` / `1_MANIFEST.json`, `--map-hashes` for 64 hex digests, `--on-collision=sibling` for bounded sibling allocation, and `--inject-doc-banner {readme,agents,both} --yes` for self-verifying doc banners.

## Documentation

- **[Getting started](docs/user/GETTING_STARTED.md):** human-oriented setup and task walkthrough.
- **[CI mirror branch recipe](docs/user/CI_MIRROR_BRANCH.md):** publish fresh AI slices to a separate GitHub Actions mirror branch.
- **[Technical specification](docs/technical/SPECIFICATION.md):** behavior, output formats, constraints, and architecture.
- **[AI contributor instructions](docs/ai/AGENTS.md):** repository rules for coding agents, not a user tutorial.
- **[Historical archive](archive/README.md):** pre-v4 launchers, feedback, research notes, and original reference images retained for comparison.

## Safety note

Source files are read-only. Riri writes only to the selected output location or approved local workflow files. Sensitive filenames and common credential directories are excluded by default, but this is a path-based safeguard rather than a complete secret scanner. Review generated output and previews before sharing or pushing.
