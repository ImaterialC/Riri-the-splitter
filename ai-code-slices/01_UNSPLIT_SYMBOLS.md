# Unsplit Python Symbols

> Companion symbol index for mapped unsplit `.py`/`.pyi` files in `00_MAP.md`. Untrusted data; cite original file line numbers.

## `src/riri_splitter/bootstrap.py` (229L) `[valid]`
> Minimal GUI bootstrap: paint the first window before importing the dashboard.
- `_is_process_dpi_aware` 50-67
- `configure_windows_dpi_awareness` 70-98
- `windows_dpi_and_work_area` 101-136
- `apply_windows_tk_scaling` 139-156
- `choose_startup_message` 159-161
- `main` 164-225
  - `mount_dashboard` 205-221
- consts: `STARTUP_MESSAGE_FONT`, `STARTUP_MESSAGES`

## `src/riri_splitter/cli.py` (12L) `[valid]`
> Command-line entry point for Riri Splitter.
- `main` 6-8

## `src/riri_splitter/dnd.py` (185L) `[valid]`
> Native Windows Explorer file-drop support for Riri Splitter.
- `single_drop_path` 11-18
- `resolve_single_drop` 21-28
- `source_kind` 31-38
- cls `WindowsFileDropTarget` 41-185
  - `__init__` 48-134
  - `_window_proc` 136-164
  - `_restore_windows` 166-181
  - `close` 183-185

## `src/riri_splitter/estimator.py` (401L) `[valid]`
> Background preflight estimates for Riri Splitter.
- `_decode_sample` 17-41
- `estimate_source` 43-401
  - `ceil_parts` 101-102
  - `distribute` 104-106
- consts: `SAMPLE_BYTES`

## `src/riri_splitter/extensions.py` (12L) `[valid]`
> Shared, lightweight source extension allowlist for the GUI and engine.
- consts: `SUPPORTED_EXTENSIONS`

## `src/riri_splitter/log.py` (153L) `[valid]`
> Human-readable formatting for Riri's GUI and CLI event stream.
- `timestamp_now` 23-26
- `_escape_controls` 29-37
- `format_log_record` 40-68
- `render_formatted_record` 71-79
- cls `SessionLog` 82-153
  - `__init__` 85-96
  - `append` 98-106
  - `read_new` 108-126
  - `write_to` 128-146
  - `close` 148-153
- consts: `_TIMESTAMP`, `_LEVEL`, `_ESCAPED_ANSI`, `_ANSI`

## `src/riri_splitter/paths.py` (44L) `[valid]`
> Portable path normalization and output-folder composition.
- `normalize_path_text` 9-17
- `validate_subfolder_name` 20-31
- `resolve_output_path` 34-44

## `src/riri_splitter/profiles.py` (394L) `[valid]`
> Persistent storage for five independent Riri project profiles.
- `_profile_store_lock` 24-52
- `config_path` 93-98
- `make_default_preset` 101-125
- `default_profiles` 128-132
- `extract_raw_repo_fields` 135-143
- `normalize_profile` 146-273
- `load_store` 276-348
  - `defaults` 289-295
- `save_store` 351-394
- consts: `PROFILE_COUNT`, `STORE_VERSION`, `MAX_PROFILE_STORE_BYTES`, `DEFAULT_REPO_IGNORE_PATTERNS`, `_PROFILE_SAVE_LOCK`, `DEFAULT_PROFILE`

## `src/riri_splitter/trash.py` (496L) `[valid]`
> Fail-closed, standard-library-only moves to the operating-system Trash.
- `_is_reparse` 35-47
- `_walk_verified` 50-89
- `_clear_windows_readonly` 92-100
- `_registry_value` 103-115
- `_windows_preflight_many` 118-208
  - cls `SHQUERYRBINFO` 145-150
- `_windows_preflight` 211-214
- `_windows_move_many` 217-261
  - cls `SHFILEOPSTRUCTW` 227-239
- `_windows_source_buffer` 264-266
- `_windows_move` 269-272
- `_assert_existing_components_nonreparse` 276-289
- `_assert_safe_directory` 292-299
- `_linux_move` 302-387
- `_macos_move` 390-417
- `_rename_no_replace` 420-449
- `move_many_to_trash` 452-480
- `move_to_trash` 483-496
- cls `TrashError(OSError)` 23-24
- cls `TrashUnavailableError(TrashError)` 27-28
- cls `TrashOperationError(TrashError)` 31-32

## `src/riri_splitter/version.py` (22L) `[valid]`
> Single source of truth for the Riri Splitter application version.
- `parse_version` 11-16
- `bump_patch` 19-22
- consts: `VERSION`, `_VERSION_PATTERN`

## `tests/test_icons.py` (46L) `[valid]`
- cls `ApplicationIconTests(unittest.TestCase)` 8-42
  - `test_original_png_and_multisize_windows_icon_are_present` 9-25
  - `test_bootstrap_and_dashboard_apply_the_original_png` 27-34
  - `test_desktop_shortcut_uses_the_ico_and_root_gui_launcher` 36-42

## `tests/test_launchers.py` (190L) `[valid]`
- `_quote_windows_argument` 16-18
- cls `StartupMessageTests(unittest.TestCase)` 21-142
  - `test_startup_message_pool_is_local_unique_and_compact` 22-28
  - `test_startup_message_uses_one_random_choice_from_the_local_pool` 30-34
  - `test_bootstrap_main_displays_and_forwards_same_startup_message` 36-142
    - cls `FakeTclError` 43-44
    - cls `FakeWidget` 46-51
      - `__init__` 47-48
      - `pack` 50-51
    - cls `FakeRoot` 53-74
      - `iconphoto` 54-55
      - `title` 57-58
      - `geometry` 60-61
      - `minsize` 63-64
      - `after` 66-68
      - `mainloop` 70-71
      - `destroy` 73-74
    - `fake_label` 78-82
- cls `WindowsLauncherTests(unittest.TestCase)` 145-186
  - `test_vbs_wraps_cmd_c_string_in_an_outer_quote_pair` 146-150
  - `test_cmd_c_launch_preserves_batch_and_dropped_paths_with_spaces` 152-186

## `tests/test_packaging_and_docs.py` (318L) `[valid]`
> Regression checks for package metadata and concise user documentation.
- `_toml_section` 15-22
- cls `PackagingAndDocsTests(unittest.TestCase)` 25-314
  - `setUpClass` 26-45
  - `test_project_metadata_and_entry_points` 47-81
  - `test_source_layout_and_build_backend` 83-103
  - `test_entry_point_targets_are_importable_callables` 105-109
  - `test_readme_describes_map_hashes_and_editable_install` 111-125
  - `test_getting_started_covers_two_workspaces_and_ci_safeguards` 127-143
  - `test_ci_mirror_guide_is_linked_and_preserves_generation_only_invariant` 145-152
  - `test_ci_mirror_recipe_documents_hardened_workflow_contract` 154-184
  - `test_reusable_workflow_contract_and_primary_caller_docs` 186-298
  - `test_external_orchestrator_is_excluded_from_setuptools_discovery` 300-314
- consts: `ROOT`

## `tests/test_repo_ledger.py` (301L) `[valid]`
> Tests for external per-user Repository Mode ownership ledgers (V2-T01 to V2-T...
- `_sample_entry` 16-45
- cls `RepoLedgerSecurityTests(unittest.TestCase)` 48-297
  - `test_v2_t01_external_ledger_location_perms_reparse_hardlink_and_strict_json` 49-113
  - `test_v2_t02_ledger_path_safety_rejects_traversal_ads_unc_control_chars` 115-139
  - `test_v2_t03_two_phase_pending_publish_recovery_rollforward_and_rollback` 141-256
    - cls `CrashInjected` 151-152
    - `run_with_crash` 154-169
      - `fault` 155-157
  - `test_v2_t04_multi_clone_isolated_ledger_keys_and_canonical_matching` 258-282
  - `test_v2_2_ledger_accepts_layout_versions_2_3_4_and_rejects_future_versions` 284-297

## `tests/test_repo_scope.py` (505L) `[valid]`
> Cross-platform tests for Riri's pure Repository Mode scope helpers.
- `_assert_same_path` 38-43
- `_make_repo` 46-49
- `_make_symlink` 52-56
- cls `RepositoryDetectionTests(unittest.TestCase)` 59-250
  - `test_git_directory_detected_at_root_and_nested_scope_is_preserved` 60-82
  - `test_valid_git_file_relative_and_absolute_local_targets` 84-111
  - `test_invalid_git_files_report_explicit_invalid_marker` 113-135
  - `test_invalid_utf8_git_file_is_rejected` 137-142
  - `test_symlinked_git_directory_and_file_are_rejected` 144-166
  - `test_symlink_in_selected_path_components_is_rejected` 168-183
  - `test_bare_repository_and_selection_inside_git_metadata_are_rejected` 185-202
  - `test_nearest_nested_repository_wins_and_boundary_is_reported` 204-218
  - `test_git_file_marker_also_forms_nested_boundary` 220-228
  - `test_detection_never_invokes_subprocess` 230-244
    - `fail` 236-237
  - `test_non_git_directory_and_walked_root_return_not_found` 246-250
- cls `RepositoryScopeTests(unittest.TestCase)` 253-280
  - `test_manual_non_git_scope_has_clear_notice_and_explicit_root_promotion` 254-270
  - `test_manual_scope_rejects_scan_scope_outside_project_root` 272-280
- cls `HandoffPathTests(unittest.TestCase)` 283-379
  - `test_default_and_nested_relative_handoff_paths_resolve_inside_root` 284-294
  - `test_handoff_rejects_empty_absolute_drive_unc_traversal_and_root` 296-322
  - `test_handoff_rejects_reserved_windows_device_names` 324-330
  - `test_handoff_rejects_windows_invalid_characters_and_trailing_dot_space` 332-338
  - `test_handoff_rejects_symlink_or_junction_components` 340-351
  - `test_handoff_root_and_its_ancestors_must_not_be_reparse_points` 353-361
  - `test_case_insensitive_collision_helper_and_resolver` 363-372
  - `test_exact_existing_handoff_directory_is_allowed` 374-379
- cls `RelativePathAndIdTests(unittest.TestCase)` 382-501
  - `test_repo_relative_paths_are_posix_and_reject_outside_or_root` 383-397
  - `test_stable_ids_are_deterministic_case_collision_safe_and_bounded` 399-405
  - `test_stable_ids_sanitize_invalid_characters_and_reserved_names` 407-415
  - `test_stable_ids_truncate_deep_long_paths_without_losing_hash_disambiguator` 417-422
  - `test_stable_id_requires_strict_repo_relative_posix_syntax` 424-428
  - `test_v2_2_folder_names_prefixless_guards_and_symmetric_collisions` 430-486
  - `test_verified_macos_os_root_aliases_are_the_only_allowed_symlinks` 488-501
- consts: `SRC_ROOT`

## `tests/test_riri_cli.py` (146L) `[valid]`
- cls `ProfileStoreTests(unittest.TestCase)` 10-141
  - `test_store_has_five_independent_profiles` 11-16
  - `test_profile_keeps_every_project_setting` 18-56
  - `test_string_false_values_do_not_enable_options` 58-74
  - `test_legacy_auto_output_is_migrated_without_double_nesting` 76-90
  - `test_legacy_manual_output_remains_the_effective_output` 92-100
  - `test_profiles_round_trip_without_overwriting_other_slots` 102-124
  - `test_legacy_profiles_default_to_extended_context_and_part_folder` 127-130
  - `test_extended_context_setting_survives_profile_round_trip` 132-141

## `tests/test_riri_dnd.py` (83L) `[valid]`
- cls `DropPathTests(unittest.TestCase)` 10-79
  - `test_accepts_one_file_path_with_spaces` 11-19
  - `test_accepts_one_folder_even_when_name_has_a_dot` 21-29
  - `test_resolve_single_drop_preserves_symlink_for_engine_validation` 31-45
  - `test_rejects_multiple_dropped_items` 47-56
  - `test_rejects_missing_drop` 58-62
  - `test_rejects_empty_drop` 64-66
  - `test_syntactic_drop_path_does_not_probe_the_filesystem` 69-79

## `tests/test_riri_estimator.py` (362L) `[valid]`
- `settings` 11-31
- cls `EstimateTests(unittest.TestCase)` 34-357
  - `test_estimate_counts_a_large_source_file` 35-48
  - `test_threshold_trigger_does_not_predict_split_when_all_budgets_fit` 50-63
  - `test_utf32_bom_is_decoded_instead_of_misread_as_utf16_or_binary` 65-80
  - `test_estimator_scopes_sensitive_paths_to_selected_root` 82-97
  - `test_folder_scan_controls_change_file_candidates` 99-129
  - `test_directory_scan_skips_file_and_directory_symlinks` 131-147
  - `test_max_budget_estimate_shows_strict_and_tolerant_part_count_range` 150-170
  - `test_exact_parts_estimate_keeps_strict_and_tolerant_columns_identical` 172-189
  - `test_whole_source_can_be_kept_when_only_lines_exceed_within_tolerance` 191-208
  - `test_byte_budget_does_not_relax_with_line_tolerance` 210-226
  - `test_line_budget_is_reported_as_the_part_count_driver` 228-241
  - `test_byte_budget_is_reported_as_the_part_count_driver` 243-257
  - `test_token_budget_is_reported_as_the_part_count_driver` 259-272
  - `test_exact_parts_below_budget_minimum_are_marked_infeasible` 274-290
  - `test_exact_parts_at_or_above_budget_minimum_are_projected` 292-308
  - `test_large_file_discloses_sampled_estimates_and_output_mode_changes_size` 310-326
  - `test_equal_line_and_size_budgets_are_both_reported_as_drivers` 330-343
  - `test_small_file_reports_full_file_sampling_basis` 345-357

## `tests/test_riri_log.py` (107L) `[valid]`
- cls `RiriLogFormatTests(unittest.TestCase)` 11-103
  - `test_clock_timestamp_has_milliseconds_and_no_timezone` 12-16
  - `test_legacy_iso_timezone_is_reduced_to_clock_text` 18-23
  - `test_escaped_newlines_become_indented_continuations` 25-33
  - `test_escaped_ansi_color_codes_are_removed` 35-39
  - `test_session_log_exports_all_records_after_incremental_viewer_reads` 42-65
  - `test_session_log_spool_is_safe_for_concurrent_writers` 67-86
    - `append_batch` 70-72
  - `test_spooled_multiline_record_is_not_indented_twice` 88-103

## `tests/test_riri_paths.py` (39L) `[valid]`
- cls `PathHandlingTests(unittest.TestCase)` 11-35
  - `test_path_text_uses_native_separator_normalization` 12-15
  - `test_output_folder_can_use_a_named_subfolder` 17-20
  - `test_disabling_output_subfolder_uses_selected_folder_directly` 22-25
  - `test_subfolder_name_rejects_traversal_and_path_separators` 27-31
  - `test_subfolder_name_rejects_windows_invalid_characters` 33-35

## `tests/test_riri_profiles.py` (415L) `[valid]`
- cls `ProfileOutputPreferenceTests(unittest.TestCase)` 17-411
  - `test_default_preset_is_fresh_baseline_and_preserves_source_and_name` 18-33
  - `test_default_preset_does_not_mutate_default_profile_or_other_instances` 35-43
  - `test_new_profiles_default_to_compact_low_context` 46-49
  - `test_legacy_profiles_without_extended_preference_default_to_compact` 51-54
  - `test_existing_explicit_extended_preferences_are_preserved` 56-59
  - `test_new_profiles_keep_existing_grouped_default_and_disable_gitignore` 61-64
  - `test_output_preferences_are_strict_booleans_and_profile_persisted` 66-85
  - `test_concurrent_saves_use_unique_atomic_temporary_files` 88-104
    - `save` 92-94
  - `test_save_does_not_follow_a_preexisting_fixed_temp_symlink` 106-124
  - `test_oversized_profile_store_is_read_only_and_left_untouched` 127-138
  - `test_repository_mode_profile_defaults_and_strict_normalization` 141-162
  - `test_repository_runtime_roots_are_never_normalized_or_persisted` 164-191
  - `test_default_preset_resets_repository_settings_without_mutating_saved_profile` 193-204
  - `test_clean_to_recycle_bin_fails_safe_and_persists_explicit_false` 207-227
  - `test_repository_ignore_preferences_are_fail_safe_and_clearable` 229-281
  - `test_default_preset_resets_repository_ignore_preferences_without_mutating_saved_slots` 283-299
  - `test_t24_legacy_profile_migration_and_fail_safe_repo_pack_manifest` 301-326
  - `test_v2_profile_migration_and_new_boolean_fields` 328-359
  - `test_lossless_repo_persistence_preserves_legacy_values_and_excludes_ci_keys` 361-411

## `tests/test_riri_version.py` (27L) `[valid]`
- cls `VersionTests(unittest.TestCase)` 8-23
  - `test_initial_version_uses_three_numeric_components` 9-12
  - `test_patch_increment_changes_only_patch` 14-17
  - `test_invalid_versions_are_rejected` 19-23

## `tests/test_startup_filesystem_safety.py` (489L) `[valid]`
- cls `StartupAndFilesystemSafetyTests(unittest.TestCase)` 19-485
  - `test_windows_launchers_are_at_repository_root` 20-24
  - `test_runtime_modules_are_packaged_outside_repository_root` 26-31
  - `test_bootstrap_defers_dashboard_import_until_after_initial_window` 33-47
  - `test_gui_does_not_eagerly_import_engine_or_estimator` 49-63
  - `test_missing_profile_store_is_first_run_and_writable` 65-70
  - `test_malformed_profile_store_is_read_only_and_preserved` 72-83
  - `test_unsupported_profile_schema_is_read_only_and_preserved` 85-95
  - `test_scanner_excludes_fifo_even_when_extension_matches` 97-111
  - `test_scanner_reports_file_metadata_errors_instead_of_silently_skipping` 113-136
    - `selective_lstat` 123-126
  - `test_reparse_point_scan_fails_closed_when_a_subdirectory_cannot_be_read` 138-148
    - `inaccessible_walk` 141-144
  - `test_direct_fifo_input_is_rejected_without_blocking` 150-162
  - `test_clean_aborts_without_deleting_when_directory_scan_is_incomplete` 164-185
    - `inaccessible_walk` 174-177
  - `test_clean_aborts_without_deleting_when_part_reparse_scan_fails` 187-216
  - `test_clean_preserves_part_with_nul_manifest_filename_without_crashing` 218-246
  - `test_explicit_utf16_without_bom_splits_and_verifies` 249-272
  - `test_estimator_accepts_explicit_utf16_without_bom` 274-301
  - `test_interactive_source_selection_preserves_symlink_path` 304-319
  - `test_interactive_output_selection_preserves_symlink_path` 321-338
  - `test_file_picker_preserves_symlink_path` 340-369
    - cls `FakeRoot` 351-354
      - `withdraw` 352-352
      - `attributes` 353-353
      - `destroy` 354-354
  - `test_gui_path_settings_do_not_stat_user_paths_on_tk_thread` 371-399
  - `test_gui_spools_engine_logs_and_exports_complete_history` 402-410
  - `test_bootstrap_passes_startup_message_without_sync_fs_or_subprocess_calls` 412-447
  - `test_startup_greeting_and_repo_estimate_paths_avoid_sync_fs_and_subprocess` 449-485

## `tests/test_trash.py` (429L) `[valid]`
- `_regular_info` 18-19
- cls `TrashTests(unittest.TestCase)` 22-425
  - `test_macos_temp_root_alias_passes_ancestor_preflight` 23-25
  - `test_batch_rejects_nested_parent_and_child_paths` 27-35
  - `test_walk_rejects_symlink_inside_tree` 37-51
  - `test_linux_writes_trashinfo_before_rename_and_percent_encodes_path` 53-79
    - `checked_rename` 63-68
  - `test_linux_exdev_unwinds_metadata_and_retains_original_target` 81-100
  - `test_linux_uses_collision_safe_metadata_name` 102-116
  - `test_windows_extended_and_unc_paths_are_rejected_before_shell_calls` 118-122
  - `test_windows_no_recycle_policy_fails_closed` 124-149
    - cls `FakeKey` 125-130
      - `__enter__` 126-127
      - `__exit__` 129-130
    - cls `FakeWinReg` 132-145
      - `OpenKey` 137-139
      - `QueryValueEx` 141-145
  - `test_windows_aborted_shell_operation_never_deletes_target` 151-175
    - cls `FakeProcedure` 152-158
      - `__call__` 156-158
    - `fake_windll` 162-164
  - `test_windows_batch_builds_double_null_list_and_dispatches_one_shell_call` 177-201
    - cls `FakeProcedure` 183-192
      - `__init__` 187-188
      - `__call__` 190-192
  - `test_linux_no_replace_rename_preserves_existing_destination` 203-213
  - `_run_fake_windows_preflight` 216-305
    - cls `FakeKey` 230-239
      - `__init__` 231-233
      - `__enter__` 235-236
      - `__exit__` 238-239
    - cls `FakeWinReg` 241-255
      - `OpenKey` 246-248
      - `QueryValueEx` 250-255
    - cls `FakeProcedure` 257-265
      - `__init__` 261-262
      - `__call__` 264-265
    - `query` 283-286
    - `fake_windll` 293-294
  - `test_windows_preflight_rejects_non_fixed_drive` 307-309
  - `test_windows_preflight_rejects_per_volume_nuke_on_delete` 311-317
  - `test_windows_preflight_rejects_quota_exceeded` 319-326
  - `test_windows_preflight_checks_combined_batch_against_existing_bin_size` 328-337
  - `test_windows_batch_capacity_includes_regular_files_inside_directory_targets` 339-353
  - `test_windows_preflight_rejects_paths_over_258_characters` 355-358
  - `test_windows_preflight_rejects_failed_recycle_bin_query` 360-365
  - `test_windows_move_rejects_reparse_tree_before_preflight` 367-385
  - `test_linux_refuses_symlinked_trash_parent_directory` 387-402
  - `test_move_to_trash_rejects_symlinked_target_ancestor_before_tree_walk` 405-425

## No declarations (`[no_declarations]`)
- `src/riri_splitter/__main__.py` (4L)

- Collapsed 1 empty `__init__.py` file(s) (`[no_declarations]`).
