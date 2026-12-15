# `src/riri_splitter/repo_ci_workflow.py` — 1233L | 53.0 KB | `python_ast` (valid) | Base: `77bac57` | sha256-lf:3e32262432e6
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `codecs`, `dataclasses`, `decimal`, `difflib`, `hashlib`, `json`, `os`, `pathlib`, `re`, `shlex`, `stat`, `subprocess`, `tempfile`, `threading`, `time`, `typing`, `unicodedata`, `urllib`, `.repo_scope`; 1 deferred
- **Classes (10):**
  - `WorkflowError(ValueError)` L59-60 [1]
  - `CISettings` L88-113 [1]
  - `Caller` L144-158 [1]
  - `_Span` L161-166 [1]
  - `_Git` L674-738 [2]
  - `IgnoreCheck` L748-756 [2]
  - `Repository` L824-840 [2]
  - (+3 more)

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-422.py.txt`](01_L1-422.py.txt) | 1-422 | 17.2 | module: `_require`..`_setting_lines` (18) |
| 2 | [`02_L423-842.py.txt`](02_L423-842.py.txt) | 423-842 | 17.5 | module: `_install`..`legacy_state` (23) |
| 3 | [`03_L843-1233.py.txt`](03_L843-1233.py.txt) | 843-1233 | 18.4 | module: `_legacy`..`ai_prompt` (15) |

## Symbols

### `module`
- `_require` 63-65 [1]
- `_control` 68-69 [1]
- `parse_ignore_patterns` 72-85 [1]
- `_budget` 119-127 [1]
- `_number` 130-132 [1]
- `_branch` 135-141 [1]
- `_scalar` 169-183 [1]
- `_uncomment` 186-199 [1]
- `_scan` 202-258 [1]
- `_list` 261-266 [1]
- `_canonical` 273-365 [1]
  - `take` 277-281 [1]
- `_decode` 368-374 [1]
- `parse_workflow` 377-386 [1]
- `_triggers` 400-405 [1]
- `_pr_trigger` 408-409 [1]
- `_setting_lines` 412-420 [1]
- `_install` 423-438 [2]
- `_edit` 441-503 [2]
  - `change` 447-449 [2]
- `_encode` 506-510 [2]
- `render_workflow` 513-536 [2]
- `_linked` 543-546 [2]
- `_directories` 549-561 [2]
- `_regular` 564-567 [2]
- `_read` 570-584 [2]
- `_verify` 587-593 [2]
- `_atomic` 596-614 [2]
- `_recent_repos` 617-630 [2]
  - `unique` 621-623 [2]
- `load_recent_repos` 633-634 [2]
- `remember_repo` 637-646 [2]
- `_slug` 650-653 [2]
- `github_slug` 656-671 [2]
- `_ignore_checks` 759-780 [2]
- `_exceptions` 783-797 [2]
- `_duplicates` 800-821 [2]
- `_legacy` 843-853 [3]
- `inspect_repository` 856-913 [3]
- `plan_workflow` 958-987 [3]
- `apply_plan` 990-1039 [3]
- `_assert_safe_preview_argv` 1066-1120 [3]
- `build_ci_preview_argv` 1123-1132 [3]
- `_command` 1135-1146 [3]
  - `escape` 1140-1144 [3]
- `build_cli_command` 1155-1190 [3]
- `git_guidance` 1193-1209 [3]
- `teardown_guidance` 1212-1220 [3]
- `map_url` 1223-1225 [3]
- `ai_prompt` 1228-1233 [3]

### `class WorkflowError` (59-60) [1]

### `class CISettings` (88-113) [1]
- `__post_init__` 100-113 [1]

### `class Caller` (144-158) [1]
- prop `paused` 156-158 [1]

### `class _Span` (161-166) [1]

### `class _Git` (674-738) [2]
- `run` 679-715 [2]
- `default_branch` 717-729 [2]
- `mirrors` 731-738 [2]

### `class IgnoreCheck` (748-756) [2]
- prop `blocked` 754-756 [2]

### `class Repository` (824-840) [2]
- prop `legacy_state` 837-840 [2]

### `class Change` (916-927) [3]
- prop `diff` 922-927 [3]

### `class WorkflowPlan` (930-955) [3]
- prop `changes` 939-941 [3]
- `post_write_commands` 943-955 [3]

### `class Guidance` (1149-1152) [3]
