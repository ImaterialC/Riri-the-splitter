# `tests/test_riri_gui.py` — 1862L | 85.5 KB | `python_ast` (valid) | Base: `77bac57` | sha256-lf:dd67ad9f72de
> Cite original lines (`orig_line = slice_start + local_line - 1`). Cross-slice: `DestructiveSafetyGuiTests` [2-3]

## Context
- **Imports:** `__future__`, `ast`, `dataclasses`, `decimal`, `json`, `os`, `pathlib`, `queue`, `subprocess`, `tempfile`, `threading`, `_tkinter`, `tkinter`, `types`, `unittest`, `riri_splitter`; 3 deferred
- **Classes (10):**
  - `_FakeVar` L50-58 [1]
  - `GuiHardeningTests(unittest.TestCase)` L99-324 [1]
  - `ExecutionBoundaryAndRetirementTests(unittest.TestCase)` L327-450 [1]
  - `CapabilityReducerAndLifecycleTests(unittest.TestCase)` L453-580 [2]
  - `RealTkPersistenceAndLayoutTests(unittest.TestCase)` L583-819 [2]
  - `DestructiveSafetyGuiTests(unittest.TestCase)` L822-1002 [2-3]
  - `ExistingCleanAndJoinGuiTests(unittest.TestCase)` L1005-1085 [3]
  - (+3 more)

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-452.py.txt`](01_L1-452.py.txt) | 1-452 | 19.6 | module: `__init__`..`test_copy_helpers_never_invoke_subprocess` (19) |
| 2 | [`02_L453-898.py.txt`](02_L453-898.py.txt) | 453-898 | 23.0 | module: `test_capability_reducer_ownership_and_blocker_axes`..`test_legacy_clean_always_enforces_recycle_bin_and_tracked_warning` (9) |
| 3 | [`03_L899-1408.py.txt`](03_L899-1408.py.txt) | 899-1408 | 23.3 | DestructiveSafetyGuiTests: `test_uninstall_sheet_mapped_modal_refresh_lock_and_transition`..`test_timer_cancellation_stdin_devnull_and_bounded_child_reap` (14) |
| 4 | [`04_L1409-1862.py.txt`](04_L1409-1862.py.txt) | 1409-1862 | 19.6 | module: `_pump_events`..`test_clean_allowlist_requires_one_deletion_mode_and_keeps_ci_recycle_bin_only` (13) |

## Symbols

### `module`
- `_teardown_tk_root` 61-66 [1]
- `_try_tk_root` 69-82 [1]
- `_pump_dashboard_startup` 85-96 [1]

### `class _FakeVar` (50-58) [1]
- `__init__` 51-52 [1]
- `get` 54-55 [1]
- `set` 57-58 [1]

### `class GuiHardeningTests` (99-324) [1]
- `test_busy_widget_state_locks_workspace_and_only_enables_cancel_for_engine` 100-127 [1]
- `test_profile_and_drop_handlers_are_noops_while_busy` 129-141 [1]
- `test_run_context_rejects_stale_workspace_state` 143-161 [1]
- `test_open_confirm_and_repository_plan_protocol_lines_are_anchored_and_schema_checked` 163-205 [1]
- `test_cancel_uses_terminate_then_kill_after_timeout` 207-225 [1]
  - cls `FakeProcess` 208-220 [1]
    - `__init__` 209-211 [1]
    - `terminate` 213-214 [1]
    - `wait` 216-217 [1]
    - `kill` 219-220 [1]
- `test_cancelled_completion_suppresses_followup_and_on_close_confirms` 227-262 [1]
  - cls `DeferredThread` 243-248 [1]
    - `__init__` 244-245 [1]
    - `start` 247-248 [1]
- `test_on_close_blocks_during_log_export_or_active_ci_mutation` 264-279 [1]
- `test_stale_process_error_releases_busy_and_pending_state` 281-307 [1]
- `test_estimate_view_omits_unavailable_tokens_without_fabricating` 309-324 [1]

### `class ExecutionBoundaryAndRetirementTests` (327-450) [1]
- `test_retired_repository_mode_symbols_and_ghost_columns_removed` 328-362 [1]
- `test_subprocess_dispatch_guard_refuses_non_dry_run_repo_mode` 364-401 [1]
- `test_run_engine_blocks_unsafe_repo_mode_before_thread_or_popen` 403-414 [1]
- `test_copy_helpers_never_invoke_subprocess` 416-450 [1]

### `class CapabilityReducerAndLifecycleTests` (453-580) [2]
- `test_capability_reducer_ownership_and_blocker_axes` 454-528 [2]
- `test_stale_ci_generation_and_incomplete_preview_handling` 530-580 [2]

### `class RealTkPersistenceAndLayoutTests` (583-819) [2]
- `_launch_with_temp_appdata` 584-595 [2]
- `test_ci_only_session_performs_zero_profile_writes_and_preserves_missing_or_existing` 597-683 [2]
- `test_local_save_reset_switch_close_preserve_raw_legacy_repo_and_dirty_policy` 685-739 [2]
- `test_real_tk_layout_sanity_and_log_drawer_and_no_routine_modals` 741-780 [2]
- `test_ci_yaml_exact_bytes_comma_rules_and_secret_invalidation_in_gui` 782-819 [2]

### `class DestructiveSafetyGuiTests` (822-1002) [2-3]
- `test_plan_sheet_decline_performs_zero_writes_and_stale_refuses` 823-849 [2]
- `test_legacy_clean_always_enforces_recycle_bin_and_tracked_warning` 851-897 [2]
- `test_uninstall_sheet_mapped_modal_refresh_lock_and_transition` 899-943 [3]
  - `fake_refresh` 909-910 [3]
- `test_partial_apply_outcome_and_uninstall_trash_error_fail_closed` 945-1002 [3]
  - cls `ImmediateThread` 960-966 [3]
    - `__init__` 961-962 [3]
    - `start` 964-966 [3]
  - `partial_apply` 969-971 [3]

### `class ExistingCleanAndJoinGuiTests` (1005-1085) [3]
- `test_clean_helpers_parse_build_and_format_without_tk` 1006-1026 [3]
- `test_clean_passes_output_base_only_for_a_direct_child_use_subfolder` 1028-1056 [3]
- `test_doc_banner_check_and_manifest_free_pack_detection` 1058-1075 [3]
- `test_dialog_centering_clamps_to_screen` 1077-1085 [3]

### `class Slice2CHardeningRegressionTests` (1088-1406) [3]
- `_launch` 1089-1100 [3]
- `test_ci_refresh_race_and_repo_path_edit_invalidation` 1102-1136 [3]
- `test_ci_plan_post_compute_cancel_and_single_terminal_outcome` 1138-1199 [3]
  - cls `ImmediateThread` 1154-1160 [3]
    - `__init__` 1155-1156 [3]
    - `start` 1158-1160 [3]
  - `plan_and_cancel` 1163-1165 [3]
- `test_secret_warning_obligation_survives_budget_edit_until_complete_preview` 1201-1262 [3]
- `test_clean_plan_sheet_untruncated_and_identity_bound` 1264-1315 [3]
- `test_partial_write_notice_survives_post_apply_refresh` 1317-1340 [3]
- `test_wrapping_button_bar_independent_rows_and_scoped_wheel_bindings` 1342-1374 [3]
- `test_timer_cancellation_stdin_devnull_and_bounded_child_reap` 1376-1406 [3]

### `class GuiVisibilityAndDpiRegressionTests` (1409-1714) [4]
- `_pump_events` 1410-1416 [4]
- `_pump_startup` 1418-1430 [4]
- `_launch_mapped` 1432-1446 [4]
- `_assert_bar_visible_without_overlap` 1448-1483 [4]
- `test_all_six_dashboard_bars_survive_real_resizes_and_dynamic_labels` 1485-1564 [4]
- `test_inline_notice_recomputes_text_width_when_actions_change_in_place` 1566-1607 [4]
- `test_status_uninstall_and_clean_labels_follow_actual_dpi_widths` 1609-1714 [4]

### `class SecretObligationAndCleanAllowlistRegressionTests` (1717-1858) [4]
- `_fake_dashboard` 1718-1752 [4]
- `_assert_workflow_writes_disabled` 1754-1774 [4]
- `test_path_edit_and_pre_resolution_refresh_preserve_secret_obligation` 1776-1798 [4]
- `test_inspect_error_preserves_secret_obligation_without_tk` 1800-1812 [4]
- `test_rootless_and_same_root_inspection_preserve_but_different_root_resolves` 1814-1834 [4]
- `test_clean_allowlist_requires_one_deletion_mode_and_keeps_ci_recycle_bin_only` 1836-1858 [4]
