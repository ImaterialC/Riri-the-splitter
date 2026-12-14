# Getting Started

This guide covers the normal desktop workflow. For exact limits, output schemas, and maintenance behavior, see the [technical specification](../technical/SPECIFICATION.md).

## 1. Install and open

Use Windows 10 or 11 with Python 3.10 or newer. Install Python with **Tkinter** enabled; no third-party Python package is required.

Open `run_gui.vbs` to start the desktop interface. Use `run_gui.bat` when you prefer a visible command wrapper. To create a desktop shortcut with the Riri icon, double-click `Create Riri Shortcut.vbs` once; keep the repository folder in place so the shortcut can find the launcher and icon. For a terminal workflow, run `run_cli.bat --help` from the repository.

You can drag one source file or one project folder onto `run_gui.bat`. In the open window, drop one file or folder anywhere in the application.

The desktop window has two top-level workspaces: **Local Split** and **GitHub CI Mirror**, plus a collapsible bottom **Log Drawer** (`Show Log` / `Hide Log`, showing an unread count while collapsed and full-history `Save Log…` export).

## 2. Local Split workspace

### Choose source and destination

- **Source:** click **File...** for one source file or **Folder...** for a project folder. For a folder, choose whether to scan **Subfolders** and **Filter extensions** (`Edit...` opens the extension allowlist dialog).
- **Output:** click **Browse...** to choose the parent directory for generated results, and **Open** to open it in Explorer. Riri creates a separate `<source>_part` folder for each source file, optionally beneath the **Use subfolder** container (default: `part`). Existing unrelated folders and modified results are preserved.

### Profiles and Reset to Defaults

The **Projects** toolbar has five saved profile buttons (**1–5**), **Profile name**, **Save**, and **Reset to Defaults**. Clicking **Reset to Defaults** applies Riri's built-in baseline transiently for the current session without overwriting saved slots until you explicitly click **Save**. Switching away or closing after an unsaved reset leaves your saved profile untouched.

If a legacy profile has `repo_mode: true`, Riri displays a one-time notice in **Local Split** explaining that local repository handoffs moved to the CLI while preserving your legacy `repo_*` values verbatim in `profiles.json`.

### Preview, Split, Verify, Join, and Clean

- **Preview:** runs an off-thread estimate and populates the inline **Preview** strip with file counts, part ranges, `KiB`/`MiB` sizes, and heuristic token estimates without writing files.
- **Split Now:** writes compact v3 output (`0_INDEX_<source>.md`, `3_SYMBOL_CATALOG.md`, machine-only `1_MANIFEST.json`, and byte-exact `P…L…_<source>` parts) or **Extended AI context** (`2_README_AI.md` + sidecars). Click **Open Output** to jump to the generated index folder.
- **Verify... / Join... / Clean...:** validate integrity, reconstruct a source file, or preview ownership-verified cleanup. Under **Scan & Safety**, **Move Clean Output to Recycle Bin instead of deleting permanently** is enabled by default and fails closed rather than permanently deleting if the Recycle Bin is unavailable.

## 3. GitHub CI Mirror workspace

When **Local Split** detects a Git repository, it displays a non-intrusive hint with a **Switch to GitHub CI Mirror** button (it never switches workspaces automatically).

### Persistence & repository status

- Recent repositories in **GitHub CI Mirror** are stored separately in `ci_state.json` (`recent_ci_repos`). CI-only sessions never modify `profiles.json`.
- Select a folder (**Browse...** or **Recent**) and click **Refresh** to inspect independent status axes: validated `github.com/<owner>/<repo>` slug, remote default branch (with an explicit entry box if unknown), `.github/workflows/riri-ai-slices.yml` ownership and trigger state, Git sync state, pinned SHA and comment, PR mirror enablement, remote `ai-slices` / `pr<N>-ai-slices` branches, 5-target `.gitignore` check, legacy local slice status, and `Synced with .yml` vs `Unsaved edits`.

### Configure settings & preview slices

- **Doc banner:** `both` (default), `readme`, `agents`, or `off`.
- **PR mirror branches (`pr<N>-ai-slices`, auto-delete on close):** publishes per-PR mirror branches for same-repository PRs and removes them automatically when the PR closes or merges.
- **Ignore folders:** one pattern per line (default `docs` and `backups`; `tests/` stays included unless listed). Clear all lines to disable exclusions; new entries reject commas.
- **Slice Budgets:** collapsible section preserving exact byte values (`max_bytes`, `threshold_bytes`) and `max_file_mb` MiB values from your YAML without rounding.
- **Preview Slices:** runs a read-only `riri split --repo-mode --dry-run` preview against the local working tree. Remember that GitHub Actions runs on the pushed default branch (or PR head), so local uncommitted or untracked differences can change CI results. If secret-pattern warnings appear, review **Show paths** (contents are redacted) and check the acknowledgement box before writing workflows.
- **Preview YAML** & **Copy CLI --repo-mode Command:** inspect generated YAML without writing, or copy a safely quoted `riri split --repo-mode` CLI command for offline, non-GitHub, or GitHub Enterprise Server (GHES) repositories (using preserved legacy profile options when valid).

### Review and apply workflow changes

Riri **never automatically stages, commits, pushes, or deletes remote branches**.

- **Install Workflow (.yml) / Update Workflow (.yml) / Migrate Legacy Workflow / Pause Auto-Sync / Resume Auto-Sync:** each action opens one confirmation sheet showing exact target paths, preserved Dependabot pin info (never silently downgraded; upgrade to `v4.0.74` only when you opt in), any proposed `.gitignore` exception block, and the complete unified diff.
- Local YAML edits (including **Paused locally — commit and push to `<branch>` to apply on GitHub**) take effect on GitHub only after you run the shown `git add` / `git commit` / `git push` commands yourself.
- **AI handoff helpers:** **Copy AI Prompt (ai-slices)** and **Copy 00_MAP.md URL** copy ready-to-use `ai-slices` navigation instructions (with a brief `Copied ✓` indicator, or a selectable dialog if the clipboard is unavailable).
- **Uninstall... (teardown-first):** opens one sequenced dialog requiring verification that remote `ai-slices` and `pr<N>-ai-slices` mirrors are absent (using **Open GitHub Actions** and copyable `gh workflow run ... -f mode=teardown` commands) before moving the local workflow file to the OS Recycle Bin without editing `.gitignore`.
- **Clean Legacy Local Slices:** inspects local `ai-code-slices/`, `ai-audit/`, or `riri-ai-handoff/` via `CleanPlan`, warns if any files are tracked by Git, and always uses the OS Recycle Bin.

## 4. Command-line examples

Run these from the repository root in a Windows command prompt (including `riri split --repo-mode` for local repository handoffs):

```bat
run_cli.bat split "D:\Project" -o "D:\ProjectOutput"
run_cli.bat split "D:\Project" -o "D:\ProjectOutput" --dry-run
run_cli.bat split "D:\Repo" --repo-mode --use-repo-root
run_cli.bat verify "D:\ProjectOutput\main_part"
run_cli.bat join "D:\ProjectOutput\main_part" -o "D:\Temp\main_restored.py"
run_cli.bat clean "D:\ProjectOutput"
run_cli.bat --help
```

For the complete command and output contract, see the technical specification.
