# `.github/scripts/publish_ai_slices.py` — 1011L | 42.9 KB | `python_ast` (valid) | Base: `77bac57` | sha256-lf:cfedf57cd81b
> Cite original lines (`orig_line = slice_start + local_line - 1`). Cross-slice: `Publisher` [1-2]

## Context
- **Imports:** `__future__`, `base64`, `decimal`, `hashlib`, `json`, `os`, `re`, `shlex`, `stat`, `subprocess`, `sys`, `tempfile`, `unicodedata`, `dataclasses`, `pathlib`, `typing`, `urllib`
- **Classes (4):**
  - `PublisherError(RuntimeError)` L90-91 [1]
  - `PublishResult` L110-116 [1]
  - `PublishConfig` L119-142 [1]
  - `Publisher` L262-962 [1-2]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-501.py.txt`](01_L1-501.py.txt) | 1-501 | 20.1 | module: `parse_pr_number`..`_ls_remote` (16) |
| 2 | [`02_L502-1011.py.txt`](02_L502-1011.py.txt) | 502-1011 | 22.9 | Publisher: `_fetch_mirror`..`main` (18) |

## Symbols

### `module`
- `parse_pr_number` 94-98 [1]
- `mirror_branch_for_pr` 101-107 [1]
- `_decode` 145-150 [1]
- `consume_token_and_scrub` 153-161 [1]
- `_validate_server_url` 164-175 [1]
- `remote_git_environment` 178-198 [1]
- `parse_ignore_patterns` 201-229 [1]
- `config_hash` 232-251 [1]
- `_assert_safe_riri_argv` 254-259 [1]
- `run_workflow` 965-980 [2]
- `write_github_outputs` 983-995 [2]
- `main` 998-1007 [2]

### `class PublisherError` (90-91) [1]

### `class PublishResult` (110-116) [1]

### `class PublishConfig` (119-142) [1]

### `class Publisher` (262-962) [1-2]
- `__init__` 263-276 [1]
- `_run` 278-302 [1]
- `git` 304-305 [1]
- `remote_git` 307-308 [1]
- `_require_sha` 310-313 [1]
- `_validate_inputs` 315-488 [1]
- `_ls_remote` 490-500 [1]
- `_fetch_mirror` 502-513 [2]
- `_trailers` 515-564 [2]
- `_single_parent_is` 566-569 [2]
- `_fetch_and_validate_mirror` 571-606 [2]
- `_preflight_ignore` 608-635 [2]
- `_regular_root_doc` 637-642 [2]
- `_validate_publish_source` 644-661 [2]
- `_run_riri` 663-716 [2]
- `_strict_json` 718-734 [2]
  - `pairs` 720-726 [2]
  - `bad_constant` 728-729 [2]
- `_parse_publication_event` 736-801 [2]
- `_stage_and_verify` 803-838 [2]
- `_write_commit_and_push` 840-891 [2]
- `publish` 893-933 [2]
- `teardown` 935-956 [2]
- `run` 958-962 [2]

## Warnings
- Potential secret-like literals detected (2 pattern matches). Output duplicates source content; review before sharing or committing.
