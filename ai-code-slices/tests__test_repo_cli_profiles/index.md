# `tests/test_repo_cli_profiles.py` — 550L | 28.2 KB | `python_ast` (valid) | Base: `77bac57` | sha256-lf:cb41fa63de04
> Cite original lines (`orig_line = slice_start + local_line - 1`). Cross-slice: `RepositoryCliPreflightTests` [1-2]

## Context
- **Imports:** `__future__`, `contextlib`, `io`, `json`, `tempfile`, `unittest`, `pathlib`, `types`, `riri_splitter`
- **Classes:** `RepositoryCliPreflightTests(unittest.TestCase)` L16-546 [1-2]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-282.py.txt`](01_L1-282.py.txt) | 1-282 | 14.1 | RepositoryCliPreflightTests: `_run`..`_repo_decision` (15) |
| 2 | [`02_L283-550.py.txt`](02_L283-550.py.txt) | 283-550 | 14.1 | RepositoryCliPreflightTests: `test_repo_exit_three_emits_untracked_opt_in_decision`..`test_v2_cli_repo_only_flags_require_repo_mode` (13) |

## Symbols

### `class RepositoryCliPreflightTests` (16-546) [1-2]
- `_run` 17-22 [1]
- `_snapshot` 24-26 [1]
- `_make_git_repo` 28-32 [1]
- `test_split_parser_repo_flags_are_safe_by_default` 34-45 [1]
- `test_conflicting_and_repo_only_flags_fail_closed_without_writes` 47-75 [1]
- `test_invalid_git_marker_bare_repo_and_git_metadata_are_rejected` 77-98 [1]
- `test_symlinked_target_is_rejected_without_writes` 100-113 [1]
- `test_invalid_handoff_paths_and_case_collisions_are_rejected` 115-135 [1]
- `test_handoff_path_reparse_escape_is_rejected` 137-155 [1]
- `test_not_found_requires_explicit_manual_root` 157-165 [1]
- `test_walk_limit_detection_fails_closed` 167-176 [1]
- `test_valid_git_root_nested_scope_and_explicit_root_promotion` 178-208 [1]
- `test_manual_non_git_root_emits_notice_and_writes_nothing` 210-223 [1]
- `test_repo_mode_without_dry_run_generates_a_handoff` 225-271 [1]
- `_repo_decision` 273-281 [1]
- `test_repo_exit_three_emits_untracked_opt_in_decision` 283-294 [2]
- `test_repo_exit_three_emits_confirmation_decision` 296-314 [2]
- `test_repo_exit_three_emits_orphan_recovery_decision` 316-330 [2]
- `test_repo_exit_three_emits_modified_handoff_decision` 332-347 [2]
- `test_repo_clean_refusal_emits_modified_handoff_decision` 349-364 [2]
- `test_non_repository_mode_stdout_matches_golden_legacy_snapshot` 366-397 [2]
- `test_repo_mode_dry_run_runs_inventory_plan_without_writes` 400-423 [2]
- `test_repo_mode_dry_run_broad_confirmation_still_returns_zero` 425-451 [2]
- `test_repo_mode_dry_run_root_ignore_conflict_returns_two_without_writes` 453-466 [2]
- `test_repo_mode_dry_run_hard_plan_cap_returns_two` 468-482 [2]
- `test_no_gitignore_requires_repository_mode_and_untracked_opt_in` 485-501 [2]
- `test_t24_cli_help_and_safe_quoted_discoverability_snippets` 503-530 [2]
- `test_v2_cli_repo_only_flags_require_repo_mode` 532-546 [2]
