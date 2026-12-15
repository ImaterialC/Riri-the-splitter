# `tests/test_repo_publish.py` — 1012L | 47.0 KB | `python_ast` (valid) | Base: `2738c85` | sha256-lf:3bf7baa3218c
> Cite original lines (`orig_line = slice_start + local_line - 1`). Cross-slice: `RepositoryPublishTests` [1-2]

## Context
- **Imports:** `__future__`, `errno`, `hashlib`, `json`, `multiprocessing`, `os`, `pathlib`, `shutil`, `stat`, `tempfile`, `types`, `unittest`, `riri_splitter`; 10 deferred
- **Classes (2):**
  - `RepositoryPublishTests(unittest.TestCase)` L86-791 [1-2]
  - `RepositoryModeV2CollisionTests(unittest.TestCase)` L794-1008 [2]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-506.py.txt`](01_L1-506.py.txt) | 1-506 | 22.7 | module: `_scope`..`test_exdev_after_step_7a_restores_previous_before_raising` (26) |
| 2 | [`02_L507-1012.py.txt`](02_L507-1012.py.txt) | 507-1012 | 24.3 | RepositoryPublishTests: `test_publish_exit_codes_for_unowned_and_modified_destinations`..`test_v2_2_numeric_and_metadata_named_sources_publish_without_staging_leaks` (15) |

## Symbols

### `module`
- `_scope` 44-45 [1]
- `_builder` 48-53 [1]
  - `build` 49-52 [1]
- `_finalize_owned_folder` 56-71 [1]
- `_snapshot` 74-76 [1]
- `_hold_lock_in_child` 79-83 [1]

### `class RepositoryPublishTests` (86-791) [1-2]
- `setUp` 87-92 [1]
- `tearDown` 94-95 [1]
- `publish` 97-104 [1]
- `test_fresh_and_replace_publish_default_and_nested_paths` 106-135 [1]
- `test_nested_parent_abort_does_not_remove_preexisting_or_user_populated_parent` 137-151 [1]
  - `abort` 143-145 [1]
- `test_v2_markerless_stage_recovery_requires_exact_external_proof` 153-200 [1]
- `test_macos_temp_root_alias_does_not_break_publish_lock` 202-207 [1]
- `test_nested_parent_junction_or_symlink_is_rejected` 209-227 [1]
- `test_nested_parent_created_during_swap_is_unwound_on_abort` 229-242 [1]
  - `fail_promotion` 233-236 [1]
- `test_tamper_detection_for_artifact_manifest_marker_extra_and_unowned_directory` 244-275 [1]
- `test_in_process_lock_fails_closed_and_lockfile_is_outside_repository` 277-287 [1]
- `test_cross_process_lock_blocks_another_process` 289-313 [1]
- `test_fd_hash_rejects_leaf_and_ancestor_symlinks` 315-336 [1]
- `test_hash_snapshot_detects_content_edit_and_preserves_old_handoff` 338-353 [1]
  - `mutate` 345-347 [1]
- `test_source_deletion_and_stat_snapshot_drift_are_detected` 355-376 [1]
  - `delete_source` 360-362 [1]
  - `alter_stat` 371-373 [1]
- `test_crash_between_7a_and_7b_restores_prev_before_deleting_stage` 378-400 [1]
- `test_crash_after_7b_reclaims_matching_prev_and_stage` 402-423 [1]
- `test_mismatched_prev_multiple_prev_and_unowned_orphan_fail_closed` 425-447 [1]
- `test_step_7b_transient_permission_error_retries_then_succeeds` 449-465 [1]
  - `transient` 453-460 [1]
- `test_exdev_is_not_retried_and_fails_closed` 467-482 [1]
  - `cross_volume` 471-475 [1]
- `test_exdev_after_step_7a_restores_previous_before_raising` 484-505 [1]
  - `cross_volume` 491-495 [1]
- `test_publish_exit_codes_for_unowned_and_modified_destinations` 507-520 [2]
- `test_step_7b_failure_rolls_back_previous_handoff` 522-541 [2]
  - `fail_once` 528-533 [2]
- `test_failed_rollback_retains_both_prev_and_stage` 543-576 [2]
  - `fail_promotion_and_rollback` 548-555 [2]
- `test_mid_build_edit_is_preserved_as_leftover_prev_warning` 578-590 [2]
  - `edit_then_build` 582-584 [2]
- `test_readonly_owned_file_is_removed_without_following_symlinks` 592-609 [2]
- `test_t10_hash_valid_forged_manifest_with_malicious_ledger_paths_refused` 611-647 [2]
- `test_t11_hardlink_and_fifo_and_root_symlink_refused` 649-701 [2]
- `test_t12_duplicate_json_keys_and_nan_infinity_refused` 703-745 [2]
- `test_t13_case_insensitive_duplicate_artifact_paths_in_ledger_refused` 747-774 [2]
- `test_x3_permanent_delete_unlinks_marker_last` 776-791 [2]
  - `tracked_unlink` 784-786 [2]

### `class RepositoryModeV2CollisionTests` (794-1008) [2]
- `_run` 795-804 [2]
- `test_v2_t15_t16_t17_collision_fail_sibling_reuse_overflow_and_isolated_clean` 806-891 [2]
- `test_v2_sibling_pointer_gitignore_visibility_checks_allocated_pointer` 893-930 [2]
- `test_v2_2_atomic_republish_over_v2_1_leaves_zero_parallel_folders` 932-983 [2]
- `test_v2_2_numeric_and_metadata_named_sources_publish_without_staging_leaks` 985-1008 [2]
