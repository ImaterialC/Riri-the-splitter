# GitHub Actions mirror branch for AI slices

## How the mirror works

This recipe keeps `main` as the source branch and publishes generated `ai-code-slices/` output to `ai-slices`. Each successful run rebuilds that branch as `main` plus one generated commit, so old slice commits do not accumulate. Treat `ai-slices` as a read-only mirror: do not merge it into `main` or base feature work on it.

The workflow uses a standard GitHub-hosted Ubuntu runner and no paid third-party service. Standard hosted runner usage is free for public repositories. Private repository usage draws on the account's included compute and can incur charges if it exceeds that allowance. [GitHub Actions billing](https://docs.github.com/en/actions/concepts/billing-and-usage)

## GitHub.com reusable workflow

For GitHub.com repositories, call Riri's reusable workflow from a small trusted workflow on the source repository's default branch. The reusable workflow fetches Riri at the exact commit that supplied the called workflow and performs its own event, source, ownership, and push-lease checks.

```yaml
name: Refresh AI slices

on:
  push:
    branches: [main]
  workflow_dispatch:
    inputs:
      mode:
        description: Publish or remove the owned ai-slices mirror
        type: choice
        options: [publish, teardown]
        default: publish

permissions: {}

jobs:
  publish:
    permissions:
      contents: write
    uses: ImaterialC/Riri-the-splitter/.github/workflows/publish-ai-slices.yml@<40-char-release-commit-sha> # vX.Y.Z
    with:
      mode: ${{ inputs.mode || 'publish' }}
      inject_doc_banner: both
      ignore_patterns: |-
        docs
        backups
```

The caller must run only for trusted pushes or manual dispatches from its default branch. Explicit caller restrictions: no top-level `concurrency:` (the reusable workflow serializes the mirror itself), no `secrets: inherit`, and no `pull_request_target`. Keep top-level `permissions: {}` and limit the caller job permission to `contents: write`.

### Optional PR mirror branches (pr<N>-ai-slices)

PR mirrors are opt-in. Add the `pull_request` trigger to the caller to publish a separate mirror for same-repository pull requests and tear it down automatically when the PR is closed or merged:

```yaml
on:
  pull_request:
    types: [opened, synchronize, reopened, closed]
  workflow_dispatch:
    inputs:
      mode:
        description: Publish or tear down the selected mirror
        type: choice
        options: [publish, teardown]
        default: publish
      pr_number:
        description: PR number for manual PR-mirror teardown (leave empty for ai-slices)
        type: string
        required: false
        default: ""

permissions: {}

jobs:
  publish:
    permissions:
      contents: write
    uses: ImaterialC/Riri-the-splitter/.github/workflows/publish-ai-slices.yml@<40-char-release-commit-sha> # vX.Y.Z
    with:
      mode: ${{ inputs.mode || 'publish' }}
      pr_number: ${{ inputs.pr_number || '' }}
```

The caller's normal `push` trigger may remain enabled for the default-branch `ai-slices` mirror. The PR workflow publishes to `pr<N>-ai-slices` (for example, PR 32 uses `pr32-ai-slices`) and never changes `ai-slices`. Browse the map at `blob/pr<N>-ai-slices/ai-code-slices/00_MAP.md`. Each PR mirror is serialized independently from the default mirror and other PR mirrors.

Only same-repository pull requests are eligible. Fork PRs, including PRs whose head repository has been deleted, are skipped cleanly by the reusable workflow's job gate; the publisher independently verifies the head repository. Never use `pull_request_target`: the publisher checks out the PR head SHA and only grants write permission after the same-repository gate. The `closed` event automatically tears down the matching PR mirror on close or merge, even if GitHub has already deleted the PR source branch.

To recover manually, dispatch the caller from its default branch with `mode: teardown` and `pr_number: "<N>"`. Leave `pr_number` empty to tear down the default `ai-slices` mirror instead. A PR number with `mode: publish` is rejected: manual dispatch is a teardown-only escape hatch for PR mirrors.

### Optional safe split budgets

The reusable workflow accepts six optional string inputs: `max_lines` (50–50,000 lines; engine default 600), `max_bytes` (4,096–10,485,760 bytes; default 65,536 bytes), `max_tokens` (500–500,000 estimated tokens; default 9,000), `threshold_lines` (1–50,000 lines; default 300), `threshold_bytes` (1,024–10,485,760 bytes; default 32,768 bytes), and `max_file_mb` (greater than 0 through 256 MiB; default 128 MiB). The byte budgets use bytes, while `max_file_mb` uses MiB (1 MiB = 1,048,576 bytes).

Leave a budget input empty or omit it to use the engine default. The publisher omits that CLI flag, preserving the v4.0.72 invocation for callers that set only the original three inputs. Integer inputs accept only strict positive decimal integers within the listed bounds. `max_file_mb` accepts a plain decimal with up to nine fractional digits and rejects values that would truncate the engine's effective file-size guard below one byte.

The publisher locks unsafe options off. Do not pass `--no-gitignore`, `--include-untracked`, `--include-sensitive`, `--full-integrity`, `--no-pack-manifest`, `--force`, `--on-collision`, `--manual-repo-root`, `--recover-orphans`, `--parts`, `--all-extensions`, `--extensions`, `--encoding`, `--context-lines`, `--no-recursive`, `--no-root-pointer`, `--map-hashes`, `--purge-existing`, `--confirm-existing`, `--check-integrity`, `--create-gitignore`, `--output`, `--extended-output`, or `--group-parts`; the reusable workflow rejects any attempt to construct them.

The default `ignore_patterns` excludes `docs` and `backups`; it does not exclude `tests/`, so tests stay included in the generated map unless the caller explicitly adds that pattern.

To remove the mirror, manually dispatch the caller from the default branch with `mode: teardown`, then disable or remove the caller workflow. Repository rulesets must permit the workflow token to force-push and delete `ai-slices`; otherwise publishing or teardown fails closed. Keep the `ImaterialC/Riri-the-splitter` repository publicly fetchable so the reusable workflow can fetch the pinned Riri source without caller credentials. Configure Dependabot's `github-actions` ecosystem for the workflow file, review updates, and pin the peeled full commit SHA (with the `vX.Y.Z` version comment) when accepting tag updates.

GitHub's `GITHUB_TOKEN` bot pushes do not start other workflow runs. If your source repository relies on a subsequent bot workflow (for example, `version-bump-after-merge.yml`), account for that behavior separately.

## Standalone manually pinned workflow fallback

The following standalone workflow is a manually pinned snapshot for GitHub Enterprise Server, private Riri forks, or installations that cannot call the public reusable workflow. It must be maintained and reviewed as a local workflow copy.

## Workflow recipe

Save this as `.github/workflows/riri-ai-slices.yml` in the repository you want to mirror. The workflow only runs for `main`, either after a push or by manual dispatch from `main`.

```yaml
name: Refresh AI slices mirror

on:
  push:
    branches: [main]
  workflow_dispatch:

permissions: {}

concurrency:
  group: riri-ai-slices-${{ github.repository }}-${{ github.ref }}
  cancel-in-progress: true

jobs:
  publish:
    if: github.ref == 'refs/heads/main'
    runs-on: ubuntu-latest
    permissions:
      contents: write
    env:
      RIRI_REPOSITORY: ImaterialC/Riri-the-splitter
      RIRI_COMMIT: 52fbf644c5302857f8e3413648d7904370e56a51
    steps:
      - name: Check out the source branch
        uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
          ref: main
          fetch-depth: 0

      - name: Preflight source and existing mirror
        id: preflight
        shell: bash
        run: |
          set -euo pipefail
          test "$GITHUB_REF" = "refs/heads/main"
          test "$(git branch --show-current)" = "main"
          if [ -n "$(git status --porcelain)" ]; then
            echo "Expected a clean main worktree before generation." >&2
            exit 1
          fi
          if git check-ignore -q --no-index -- ai-code-slices; then
            echo "ai-code-slices is ignored by .gitignore; make the handoff visible first." >&2
            exit 1
          else
            check_ignore_status=$?
            if [ "$check_ignore_status" -ne 1 ]; then
              echo "git check-ignore failed unexpectedly." >&2
              exit "$check_ignore_status"
            fi
          fi

          base_sha="$(git rev-parse HEAD)"
          mirror_sha="$(git ls-remote origin refs/heads/ai-slices | awk 'NR == 1 { print $1 }')"
          if [ -n "$mirror_sha" ]; then
            git fetch --no-tags origin refs/heads/ai-slices:refs/remotes/origin/ai-slices
            fetched_sha="$(git rev-parse refs/remotes/origin/ai-slices)"
            if [ "$fetched_sha" != "$mirror_sha" ]; then
              echo "ai-slices moved during preflight; retry the workflow." >&2
              exit 1
            fi
            if ! git show -s --format=%B "$mirror_sha" \
              | git interpret-trailers --parse \
              | grep -Fxq 'Riri-Mirror-Branch: true'; then
              echo "Refusing to overwrite ai-slices without its ownership trailer." >&2
              exit 1
            fi
          fi
          printf 'base_sha=%s\n' "$base_sha" >> "$GITHUB_OUTPUT"
          printf 'mirror_sha=%s\n' "$mirror_sha" >> "$GITHUB_OUTPUT"

      - name: Fetch the pinned Riri source
        shell: bash
        run: |
          set -euo pipefail
          riri_source="$RUNNER_TEMP/riri-source"
          git init -q "$riri_source"
          git -C "$riri_source" remote add origin "https://github.com/${RIRI_REPOSITORY}.git"
          git -C "$riri_source" fetch --depth=1 origin "$RIRI_COMMIT"
          git -C "$riri_source" checkout --detach FETCH_HEAD
          test "$(git -C "$riri_source" rev-parse HEAD)" = "$RIRI_COMMIT"

      - name: Generate handoff from main
        shell: bash
        env:
          BASE_SHA: ${{ steps.preflight.outputs.base_sha }}
        run: |
          set -euo pipefail
          test "$(git branch --show-current)" = "main"
          test "$(git rev-parse HEAD)" = "$BASE_SHA"
          export PYTHONPATH="$RUNNER_TEMP/riri-source/src"
          export XDG_STATE_HOME="$(mktemp -d "$RUNNER_TEMP/riri-state.XXXXXX")"
          # Exclude docs and backups while keeping tests/ in the generated map.
          python3 -m riri_splitter.cli split . \
            --repo-mode --use-repo-root --confirm-broad-run \
            --inject-doc-banner both --yes \
            --ignore docs --ignore backups \
            2>&1 | tee "$RUNNER_TEMP/riri-output.log"

          python3 - "$RUNNER_TEMP/riri-output.log" "$RUNNER_TEMP/riri-paths.nul" <<'PY'
          import json
          import re
          import sys
          from pathlib import Path, PurePosixPath

          log_path, paths_path = map(Path, sys.argv[1:])
          event_pattern = re.compile(
              r"^\[[^\]\r\n]+\] \[REPO\] RepoHandoffPublished: (\{.*\})$",
              re.MULTILINE,
          )
          matches = event_pattern.findall(log_path.read_text(encoding="utf-8"))
          if len(matches) != 1:
              raise SystemExit("Expected exactly one RepoHandoffPublished event.")
          event = json.loads(matches[0])
          if event.get("schema_version") != 2 or event.get("layout_version") != 4:
              raise SystemExit("Unexpected Riri publication schema or layout.")

          root = Path.cwd().resolve()

          def checked_repo_path(value):
              if not isinstance(value, str) or not value:
                  raise SystemExit("Publication contained an empty or non-text path.")
              if "\\" in value or not re.fullmatch(r"[A-Za-z0-9._/-]+", value):
                  raise SystemExit("Publication path contains unsupported characters.")
              path = PurePosixPath(value)
              if path.is_absolute() or any(part in {"", ".", ".."} for part in value.split("/")):
                  raise SystemExit("Publication path escapes the repository root.")
              resolved = (root / Path(*path.parts)).resolve(strict=True)
              if not resolved.is_relative_to(root):
                  raise SystemExit("Publication path resolves outside the repository.")
              return value

          handoff_rel = checked_repo_path(event.get("handoff_rel"))
          if handoff_rel != "ai-code-slices" or not (root / handoff_rel).is_dir():
              raise SystemExit("Expected the generated ai-code-slices handoff directory.")
          handoff_root = Path(event.get("handoff_root", "")).resolve(strict=True)
          if handoff_root != (root / handoff_rel).resolve(strict=True):
              raise SystemExit("Published handoff_root does not match handoff_rel.")

          paths = [handoff_rel]
          pointer_rel = event.get("pointer_rel")
          if pointer_rel is not None:
              paths.append(checked_repo_path(pointer_rel))
          injected_docs = event.get("injected_docs", [])
          if not isinstance(injected_docs, list):
              raise SystemExit("Published injected_docs must be a list.")
          for name in injected_docs:
              if name not in {"README.md", "AGENTS.md"}:
                  raise SystemExit("Refusing an unexpected injected document path.")
              paths.append(checked_repo_path(name))

          unique_paths = list(dict.fromkeys(paths))
          paths_path.write_bytes("\0".join(unique_paths).encode("utf-8") + b"\0")
          PY

      - name: Commit and publish the mirror
        shell: bash
        env:
          BASE_SHA: ${{ steps.preflight.outputs.base_sha }}
          MIRROR_SHA: ${{ steps.preflight.outputs.mirror_sha }}
        run: |
          set -euo pipefail
          test "$(git branch --show-current)" = "main"
          mapfile -d '' -t paths < "$RUNNER_TEMP/riri-paths.nul"
          test "${#paths[@]}" -gt 0
          git switch -C ai-slices main
          git add -- "${paths[@]}"

          cat > "$RUNNER_TEMP/mirror-commit.txt" <<EOF
          chore: refresh AI code slices

          Source-Base-HEAD: $BASE_SHA
          Riri-Mirror-Branch: true
          EOF
          git -c commit.gpgsign=false \
            -c user.name="github-actions[bot]" \
            -c user.email="41898282+github-actions[bot]@users.noreply.github.com" \
            commit --allow-empty -F "$RUNNER_TEMP/mirror-commit.txt"
          test "$(git rev-parse HEAD^)" = "$BASE_SHA"
          test -z "$(git status --porcelain)"
          git push --force-with-lease="refs/heads/ai-slices:$MIRROR_SHA" \
            origin HEAD:refs/heads/ai-slices
```

The recipe reads the existing mirror's expected SHA before generation, refuses to replace a branch without the ownership trailer, and pins the push lease to that SHA (or to branch absence on first publish). Only paths validated from `RepoHandoffPublished` are passed to `git add --`. Riri runs against `main`; its published map therefore records the source HEAD and `Generated on ref: refs/heads/main`. The generated banner edits are committed only to the resulting `ai-slices` branch; `main` itself is not committed or pushed by this workflow.

## Repository setup and options

- A whitelist-style `.gitignore` (for example, one beginning with `*`) must unignore the generated handoff with both `!ai-code-slices` and `!ai-code-slices/**`. The preflight intentionally fails when Git would ignore the handoff.
- `--inject-doc-banner both --yes` is used so the README and AGENTS banners appear only in the `ai-slices` mirror. Remove those flags if you do not want banners.
- `--ignore` values are exclusions. The workflow uses `--ignore docs --ignore backups` to keep `tests/`; add `--ignore tests` for a smaller architecture map. Customize these values for your project.
- Keep Git's `.gitignore` rules enabled in CI. Do not add `--no-gitignore` or `--include-untracked`; review ignore rules before publishing because slices in a public repository are public too.
- If repository rulesets prohibit force pushes, replace the moving mirror with an append-only `commit-tree` branch strategy and adjust the one-commit mirror expectation accordingly.

## Safety notes

- Review the pinned commits deliberately when updating versions. `actions/checkout` is pinned to `11d5960a326750d5838078e36cf38b85af677262` (v4); the Riri source is fetched at `52fbf644c5302857f8e3413648d7904370e56a51` (v4.0.69). Riri is a Python package source, not a GitHub Action, so the workflow fetches that exact commit instead of invoking it with `uses:`.
- `contents: write` is limited to the publish job. Keep this workflow on trusted `main` pushes/manual runs; do not add untrusted pull request code to a job with write permission.
- Riri only generates the handoff. The workflow owns Git staging and publishing, preserving Riri's no-auto-Git behavior.
