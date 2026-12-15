# `tests/test_repo_ci_workflow.py` — 855L | 44.2 KB | `python_ast` (valid) | Base: `77bac57` | sha256-lf:93a8d2b0b363
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `ast`, `codecs`, `concurrent`, `dataclasses`, `decimal`, `os`, `pathlib`, `re`, `shlex`, `shutil`, `stat`, `subprocess`, `sys`, `tempfile`, `threading`, `unittest`, `riri_splitter`; 4 deferred
- **Classes (4):**
  - `CallerTests(unittest.TestCase)` L68-233 [1]
  - `FileTests(unittest.TestCase)` L237-371 [1]
  - `GitTests(unittest.TestCase)` L374-588 [2]
  - `BoundaryTests(unittest.TestCase)` L592-851 [2]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-373.py.txt`](01_L1-373.py.txt) | 1-373 | 19.0 | module: `render`..`test_recent_repos_thread_safe_bounded_and_profile_isolated` (24) |
| 2 | [`02_L374-855.py.txt`](02_L374-855.py.txt) | 374-855 | 25.3 | module: `setUp`..`test_real_filesystem_arbitrary_symlink_refused` (21) |

## Symbols

### `module`
- `render` 64-65 [1]

### `class CallerTests` (68-233) [1]
- `test_install_matches_live_and_workflow_contract` 69-81 [1]
- `test_exact_noop_and_pause_reopen_resume` 83-98 [1]
- `test_formats_and_literal_blocks` 100-110 [1]
- `test_preserve_dependabot_comments_and_exact_budgets` 112-123 [1]
- `test_explicit_pin_upgrade_and_premerge_capabilities` 125-137 [1]
- `test_manual_teardown_survives_disable_and_resume` 139-146 [1]
- `test_ignore_defaults_explicit_clear_load_warning_and_update` 148-165 [1]
- `test_budget_bounds_and_publisher_syntax` 167-186 [1]
- `test_unsupported_constructs_are_never_writable` 188-216 [1]
- `test_pause_marker_integrity_and_remote_mismatch` 218-225 [1]
- `test_legacy_exact_recipe_only` 227-233 [1]

### `class FileTests` (237-371) [1]
- `setUp` 238-244 [1]
- `pause_plan` 246-248 [1]
- `test_atomic_mode_bom_newlines_and_diff` 250-262 [1]
- `test_concurrent_edit_immediately_before_replace` 264-270 [1]
- `test_replace_failure_preserves_original_and_removes_temp` 272-277 [1]
- `test_hardlink_after_preview` 279-285 [1]
- `test_reparse_parent_refused` 287-294 [1]
- `test_reparse_attribute_and_symlink_mode` 296-300 [1]
- `test_symlink_refused` 302-312 [1]
- `test_duplicate_scan_includes_yaml_but_not_reusable_definition` 314-322 [1]
- `test_uninstall_requires_verified_absence_and_trash` 324-345 [1]
- `test_recent_repos_thread_safe_bounded_and_profile_isolated` 347-371 [1]

### `class GitTests` (374-588) [2]
- `setUp` 376-403 [2]
  - `run` 391-397 [2]
- `git` 405-406 [2]
- `test_nested_root_remote_unknown_and_orphan_mirrors` 408-429 [2]
- `test_install_update_status_and_conflicting_creation` 431-450 [2]
- `test_changed_origin_and_ignore_after_preview` 452-465 [2]
- `test_legacy_tracked_untracked_and_invalid_remote_are_independent` 467-487 [2]
- `test_ignore_verdict_provenance_and_post_write` 489-509 [2]
- `test_info_exclude_never_causes_ignore_edit` 511-522 [2]
- `test_conditional_pointer_uses_selected_exact_case_document` 524-528 [2]
- `test_ignore_refusal_on_invalid_utf8_and_links` 530-538 [2]
- `test_pre_cancelled_probe_never_starts_child` 540-545 [2]
- `test_apply_plan_cancellation_boundary_and_partial_mutation_safety` 547-588 [2]
  - `cancel_on_probe` 560-564 [2]
  - `flip_cancel_post_write` 578-582 [2]

### `class BoundaryTests` (592-851) [2]
- `test_headless_fresh_interpreter` 593-602 [2]
- `test_no_git_mutations_in_runtime` 604-621 [2]
- `test_preview_flags_and_boundaries` 623-648 [2]
- `test_legacy_cli_copy_safe_quoting` 650-680 [2]
- `test_state_aware_guidance_and_teardown` 682-703 [2]
- `test_github_only_redaction_and_prompt` 705-721 [2]
- `test_probe_options_and_failure_codes` 723-742 [2]
- `test_macos_var_alias_allowed_only_for_verified_os_root_and_arbitrary_symlinks_rejected` 744-834 [2]
  - `fake_lstat` 756-759 [2]
  - `fake_stat` 761-764 [2]
  - `fake_readlink` 766-769 [2]
  - `fake_realpath` 771-774 [2]
- `test_real_filesystem_arbitrary_symlink_refused` 836-851 [2]
