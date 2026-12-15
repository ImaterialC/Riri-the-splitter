# `tests/test_repo_handoff.py` — 2526L | 130.7 KB | `python_ast` (valid) | Base: `2738c85` | sha256-lf:136096ab9e71
> Cite original lines (`orig_line = slice_start + local_line - 1`). Cross-slice: `RepositoryHandoffEnvelopeTests` [1-2], `RepositoryModeV11Tests` [3-4], `RepositoryModeV2Tests` [4-6]

## Context
- **Imports:** `__future__`, `codecs`, `contextlib`, `hashlib`, `io`, `json`, `os`, `re`, `shutil`, `socket`, `subprocess`, `tempfile`, `time`, `unittest`, `urllib`, `pathlib`, `types`, `riri_splitter`; 5 deferred
- **Classes (7):**
  - `RepositoryHandoffTestSupport(unittest.TestCase)` L24-114 [1]
  - `RepositoryHandoffHashTests(RepositoryHandoffTestSupport)` L117-245 [1]
  - `RepositoryHandoffEnvelopeTests(RepositoryHandoffTestSupport)` L248-768 [1-2]
  - `RepositoryHandoffDispatchTests(RepositoryHandoffTestSupport)` L771-954 [2]
  - `RepositoryHandoffCleanPlanTests(RepositoryHandoffTestSupport)` L957-1104 [3]
  - `RepositoryModeV11Tests(RepositoryHandoffTestSupport)` L1107-1633 [3-4]
  - `RepositoryModeV2Tests(RepositoryHandoffTestSupport)` L1636-2522 [4-6]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-496.py.txt`](01_L1-496.py.txt) | 1-496 | 22.7 | module: `_git_env`..`test_kept_native_split_result_downgrades_to_mapped_and_verifies` (15) |
| 2 | [`02_L497-956.py.txt`](02_L497-956.py.txt) | 497-956 | 22.8 | RepositoryHandoffEnvelopeTests: `test_split_source_with_path_examples_and_common_username_generates_successfully`..`test_generation_opt_ins_and_broad_confirmation_return_exit_three` (16) |
| 3 | [`03_L957-1374.py.txt`](03_L957-1374.py.txt) | 957-1374 | 21.9 | module: `_make_generated_handoff`..`test_t08_t09_t15_join_refusal_zero_bytes_ordinary_verify_guidance_and_readonly_verify` (13) |
| 4 | [`04_L1375-1688.py.txt`](04_L1375-1688.py.txt) | 1375-1688 | 17.9 | RepositoryModeV11Tests: `test_t16_t17_byte_exact_encodings_and_streaming_lf_hash_vectors`..`test_v2_t05_t06_ai_only_layout_zero_json_and_extension_allowlist` (6) |
| 5 | [`05_L1689-2068.py.txt`](05_L1689-2068.py.txt) | 1689-2068 | 21.0 | RepositoryModeV2Tests: `test_v2_t07_utf8_order_and_gapless_folders_on_kept_downgrade`..`test_v21_index_nesting_isolation_map_sort_and_zero_padded_three_digit_folders` (8) |
| 6 | [`06_L2069-2526.py.txt`](06_L2069-2526.py.txt) | 2069-2526 | 24.4 | RepositoryModeV2Tests: `test_v20_legacy_handoff_verify_join_and_dynamic_pointer_clean_compatibility`..`test_v2_2_group_c_freshness_short_sha_and_git_diff_self_check` (5) |

## Symbols

### `class RepositoryHandoffTestSupport` (24-114) [1]
- `_git_env` 25-34 [1]
- `_run` 36-41 [1]
- `_make_repo` 43-47 [1]
- `_commit_git_files` 49-97 [1]
- `_generate` 99-110 [1]
- `_load_manifest` 112-114 [1]

### `class RepositoryHandoffHashTests` (117-245) [1]
- `test_repo_index_uses_lf_sha_fallback_and_marks_single_symbol_over_budget` 118-147 [1]
- `test_dual_hash_normalizes_only_crlf_across_fd_chunk_boundary` 149-160 [1]
- `test_dual_hash_preserves_unsafe_path_exit_code` 162-172 [1]
- `test_utf16_and_utf32_are_not_lf_normalized` 174-194 [1]
- `test_git_head_detached_loose_packed_worktree_and_unavailable_without_subprocess` 196-245 [1]

### `class RepositoryHandoffEnvelopeTests` (248-768) [1-2]
- `test_real_cli_creates_flat_native_compact_packs_and_join_reconstructs` 249-396 [1]
- `test_host_identity_scrubbing_preserves_prose_and_only_redacts_path_segments` 398-406 [1]
- `test_threshold_fit_file_maps_and_only_over_budget_file_is_packed` 408-450 [1]
- `test_kept_native_split_result_downgrades_to_mapped_and_verifies` 452-495 [1]
  - `keep_with_empty_pack_dir` 464-470 [1]
- `test_split_source_with_path_examples_and_common_username_generates_successfully` 497-542 [2]
- `test_docstring_pii_filter_ignores_common_words_but_rejects_absolute_home_paths` 544-552 [2]
- `test_absolute_path_pii_boundaries_match_exact_roots_without_relative_false_positives` 554-561 [2]
- `test_zero_pii_scanner_rejects_host_local_leaks_in_generated_metadata` 563-582 [2]
- `test_zero_pii_scanner_rejects_foreign_posix_home_paths` 584-594 [2]
- `test_zero_pii_scanner_rejects_unc_paths_embedded_in_errors` 596-606 [2]
- `test_exclusions_and_overview_are_bounded_and_redact_sensitive_names` 608-673 [2]
- `test_mapped_hash_budget_uses_stat_snapshot_and_stale_verify_skips_hash` 675-700 [2]
- `test_source_drift_during_native_pack_build_returns_exit_one` 702-726 [2]
  - `split_then_mutate` 712-715 [2]
- `test_gitignore_bypass_and_active_ignore_patterns_are_published_and_verified` 730-768 [2]

### `class RepositoryHandoffDispatchTests` (771-954) [2]
- `test_stale_verify_reports_raw_lf_modified_and_missing_states_and_clean_refuses_edits` 772-814 [2]
- `test_pack_tampering_fails_handoff_verification` 816-839 [2]
- `test_verify_fails_on_overview_tampering` 841-850 [2]
- `test_legacy_clean_prunes_handoff_marker_subtree` 852-867 [2]
- `test_orphan_recovery_and_ownership_exit_codes` 869-901 [2]
- `test_generation_opt_ins_and_broad_confirmation_return_exit_three` 903-954 [2]

### `class RepositoryHandoffCleanPlanTests` (957-1104) [3]
- `_make_generated_handoff` 958-970 [3]
- `_clean_plan` 972-978 [3]
- `test_repository_clean_dry_run_emits_plan_without_deleting_handoff` 980-996 [3]
- `test_recycle_bin_holds_publish_lock_and_rechecks_owned_clean_before_move` 998-1041 [3]
  - `tracked_lock` 1007-1014 [3]
  - `tracked_inspect` 1016-1019 [3]
  - `tracked_move` 1021-1023 [3]
- `test_repository_clean_yes_uses_single_lock_held_inspection` 1043-1062 [3]
  - `tracked_inspect` 1051-1053 [3]
- `test_ai_only_repository_clean_yes_recycle_bin_emits_parseable_plan` 1064-1083 [3]
- `test_recycle_bin_refuses_modified_or_extra_handoff_with_exit_three` 1085-1104 [3]

### `class RepositoryModeV11Tests` (1107-1633) [3-4]
- `_reforge_handoff` 1110-1124 [3]
- `_make_split_repo` 1126-1139 [3]
- `_gen` 1141-1149 [3]
- `test_t01_t02_present_and_omitted_modes_happy_path_and_pack_headers` 1151-1207 [3]
- `test_t03_t04_t05_t06_t07_strict_mode_and_two_layer_verify_failures` 1209-1294 [3]
- `test_t08_t09_t15_join_refusal_zero_bytes_ordinary_verify_guidance_and_readonly_verify` 1296-1373 [3]
  - `_snapshot` 1353-1358 [3]
- `test_t16_t17_byte_exact_encodings_and_streaming_lf_hash_vectors` 1375-1422 [4]
- `test_t18_over_99_parts_numeric_ordering_and_contiguous_spans` 1424-1453 [4]
- `test_t19_git_provenance_ref_dirty_and_zero_git_mutation` 1455-1531 [4]
  - `_git_snapshot` 1465-1473 [4]
- `test_t20_generation_time_id_collision_reserved_names_and_long_path_guard` 1533-1570 [4]
- `test_t22_t23_overview_drops_raw_sha_and_readme_worst_case_bounds` 1572-1633 [4]

### `class RepositoryModeV2Tests` (1636-2522) [4-6]
- `test_v2_t05_t06_ai_only_layout_zero_json_and_extension_allowlist` 1639-1687 [4]
- `test_v2_t07_utf8_order_and_gapless_folders_on_kept_downgrade` 1689-1725 [5]
  - `downgrade_middle` 1699-1702 [5]
- `test_v2_t08_t09_map_hashes_markdown_never_parsed_and_safe_code_spans` 1727-1757 [5]
- `test_v2_t10_root_pointer_no_root_pointer_and_dirty_probe_exclusion` 1759-1781 [5]
- `test_v2_t11_t12_t13_ai_only_verify_clean_and_full_integrity_join_refusal` 1783-1824 [5]
- `test_v2_t14_legacy_v1_tree_verify_join_and_clean_compatibility` 1826-1913 [5]
- `test_v2_t19_normal_clean_preserves_ai_only_handoff_and_root_pointer` 1915-1933 [5]
- `test_v2_clean_full_integrity_mid_clean_resume_and_ai_only_lock_order` 1935-2002 [5]
  - `tracked_pub_lock` 1982-1987 [5]
  - `tracked_led_lock` 1989-1994 [5]
- `test_v21_index_nesting_isolation_map_sort_and_zero_padded_three_digit_folders` 2004-2067 [5]
- `test_v20_legacy_handoff_verify_join_and_dynamic_pointer_clean_compatibility` 2069-2230 [6]
- `test_v2_2_group_a_nested_classdef_a2_scope_properties_and_ai_only_parity` 2232-2349 [6]
- `test_v2_2_group_a_degradation_ladder_syntax_fallback_and_lf_roundtrip` 2351-2388 [6]
- `test_v2_2_group_b_unsplit_symbols_and_map_docstring_summaries` 2390-2482 [6]
- `test_v2_2_group_c_freshness_short_sha_and_git_diff_self_check` 2484-2522 [6]
