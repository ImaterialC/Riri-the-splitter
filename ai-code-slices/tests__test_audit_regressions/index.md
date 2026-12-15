# `tests/test_audit_regressions.py` — 979L | 44.6 KB | `python_ast` (valid) | Base: `77bac57` | sha256-lf:906d405b1933
> Cite original lines (`orig_line = slice_start + local_line - 1`). Cross-slice: `AuditRegressionTests` [1-2]

## Context
- **Imports:** `__future__`, `ast`, `contextlib`, `hashlib`, `io`, `json`, `os`, `subprocess`, `tempfile`, `unittest`, `pathlib`, `riri_splitter`
- **Classes:** `AuditRegressionTests(unittest.TestCase)` L42-976 [1-2]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-488.py.txt`](01_L1-488.py.txt) | 1-488 | 21.3 | module: `estimate_settings`..`test_clean_preserves_owned_part_tree_containing_junction_even_with_delete_modified` (24) |
| 2 | [`02_L489-979.py.txt`](02_L489-979.py.txt) | 489-979 | 23.2 | AuditRegressionTests: `test_shared_scanner_prunes_only_nested_output_directory`..`test_v3_external_manifest_missing_or_symlink_is_never_treated_as_legacy` (18) |

## Symbols

### `module`
- `estimate_settings` 19-39 [1]

### `class AuditRegressionTests` (42-976) [1-2]
- `_source_index_file` 43-46 [1]
- `_project_index_file` 48-57 [1]
- `_split` 59-71 [1]
- `test_docker_credential_path_is_sensitive_and_estimate_skips_it` 73-85 [1]
- `test_estimate_does_not_exclude_source_when_output_is_its_ancestor` 87-95 [1]
- `test_markdown_fences_require_matching_character_and_sufficient_length` 97-122 [1]
- `test_exact_parts_has_an_explicit_backpointer_memory_limit` 123-132 [1]
- `test_join_rejects_parts_and_manifest_changed_without_matching_index` 134-170 [1]
- `test_join_rejects_symlink_output_without_overwriting_its_target` 172-195 [1]
- `test_verify_and_join_reject_symlinked_part_directory` 197-216 [1]
- `test_verify_and_join_reject_symlinked_part_directory_parent` 218-240 [1]
- `test_join_rejects_symlinked_output_parent` 242-264 [1]
- `test_extended_manifest_size_is_bounded` 266-272 [1]
- `test_declared_reconstruction_size_is_bounded` 274-280 [1]
- `test_root_index_fallback_never_overwrites_unowned_user_files` 282-299 [1]
- `test_split_does_not_reuse_a_dangling_symlink_part_destination` 301-330 [1]
- `test_clean_recognizes_preserved_refresh_backups` 332-366 [1]
- `test_split_returns_nonzero_when_every_candidate_is_skipped` 368-387 [1]
- `test_split_stays_successful_when_mixed_scan_processes_a_valid_file` 389-412 [1]
- `_create_junction` 414-424 [1]
- `test_source_scans_do_not_traverse_junctions` 426-449 [1]
- `test_clean_prunes_output_junction_and_never_deletes_external_parts` 451-466 [1]
- `test_clean_preserves_owned_part_tree_containing_junction_even_with_delete_modified` 468-486 [1]
- `test_shared_scanner_prunes_only_nested_output_directory` 489-515 [2]
- `test_estimator_and_split_share_generated_part_exclusion` 517-535 [2]
- `test_exact_parts_estimate_rejects_more_parts_than_available_atoms` 537-555 [2]
- `test_exact_parts_estimate_rejects_indivisible_atom_budget_mismatch` 557-575 [2]
- `test_ai_route_without_symbols_is_reported_as_part_fallback` 577-595 [2]
- `test_scan_errors_are_returned_instead_of_silently_ignored` 597-610 [2]
  - `failing_walk` 602-605 [2]
- `test_github_cli_and_gcloud_credential_paths_are_sensitive` 612-615 [2]
- `test_project_index_refresh_removes_only_unchanged_generated_index` 617-640 [2]
- `test_project_index_manual_edits_are_preserved_when_project_shrinks` 642-662 [2]
- `test_selected_file_symlink_is_rejected_by_scan_and_split` 666-695 [2]
- `test_selected_directory_symlink_is_not_traversed_as_scan_root` 697-722 [2]
- `test_split_rejects_reparse_point_in_mirrored_output_parent` 725-760 [2]
- `test_split_rejects_symlink_or_junction_output_root_before_writing` 763-791 [2]
- `test_split_rejects_reparse_point_in_output_root_ancestor` 793-824 [2]
- `test_clean_rejects_reparse_point_in_output_root_ancestor` 826-852 [2]
- `test_python_ast_visits_except_star_handler_suites` 854-869 [2]
- `test_symbol_catalog_integrity_fails_closed_across_maintenance_paths` 872-941 [2]
- `test_v3_external_manifest_missing_or_symlink_is_never_treated_as_legacy` 943-976 [2]
