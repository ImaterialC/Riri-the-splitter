# `tests/test_repo_doc_banner.py` — 808L | 41.7 KB | `python_ast` (valid) | Base: `2738c85` | sha256-lf:9a81c200d75a
> Cite original lines (`orig_line = slice_start + local_line - 1`). Cross-slice: `RepoDocBannerEndToEndTests` [1-2]

## Context
- **Imports:** `__future__`, `hashlib`, `copy`, `io`, `json`, `os`, `stat`, `subprocess`, `tempfile`, `unittest`, `contextlib`, `pathlib`, `types`, `riri_splitter`; 2 deferred
- **Classes (2):**
  - `RepoDocBannerParserAndFsTests(unittest.TestCase)` L45-293 [1]
  - `RepoDocBannerEndToEndTests(unittest.TestCase)` L296-804 [1-2]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-482.py.txt`](01_L1-482.py.txt) | 1-482 | 23.9 | module: `_init_git_repo`..`test_b1_inventory_exclusion_check_stale_298_to_302_refresh_and_c1_diff` (12) |
| 2 | [`02_L483-808.py.txt`](02_L483-808.py.txt) | 483-808 | 17.8 | RepoDocBannerEndToEndTests: `test_b3_s3_roll_forward_after_swap_at_before_doc_inject_and_between_docs`..`test_profiles_and_gui_clean_plan_restore_in_place_formatting` (8) |

## Symbols

### `module`
- `_init_git_repo` 30-42 [1]

### `class RepoDocBannerParserAndFsTests` (45-293) [1]
- `test_draft3_templates_link_only_to_00_map_and_neutral_wording` 46-60 [1]
- `test_handoff_rel_validation_rejects_breakout_and_double_dash` 62-69 [1]
- `test_commonmark_fences_indented_code_and_inline_prose_ignored` 71-89 [1]
- `test_strict_yaml_frontmatter_vs_setext_and_hr` 91-114 [1]
- `test_five_boundary_files_byte_exact_invertibility` 116-154 [1]
- `test_strip_uses_verified_span_when_exact_banner_copy_is_in_fence` 156-171 [1]
- `test_bom_crlf_and_file_mode_preservation` 173-205 [1]
- `test_exact_case_scandir_symlink_hardlink_readonly_size_utf8` 207-263 [1]
- `test_plain_template_cross_handoff_and_path_b_formatter_edit_fail_closed` 265-293 [1]

### `class RepoDocBannerEndToEndTests` (296-804) [1-2]
- `_make_args` 297-343 [1]
- `test_b1_inventory_exclusion_check_stale_298_to_302_refresh_and_c1_diff` 345-481 [1]
- `test_b3_s3_roll_forward_after_swap_at_before_doc_inject_and_between_docs` 483-523 [2]
  - `_crash` 498-500 [2]
- `test_s2_clean_order_recycle_bin_safety_and_remaining_doc_injections` 525-580 [2]
  - `_fake_recycle` 563-569 [2]
- `test_b2_trap2_absent_handoff_with_remaining_doc_injections_still_strips` 582-610 [2]
- `test_b4_machine_b_absent_and_full_integrity_clean_with_sibling_isolation` 612-646 [2]
- `test_s1_cli_flags_isolation_dry_run_and_typed_repo_decision` 648-701 [2]
- `test_sibling_allocation_is_used_for_doc_banner_decisions_and_injection` 703-735 [2]
- `test_doc_failure_unwinds_and_removes_stage_directory` 737-764 [2]
  - `fail_second` 749-754 [2]
- `test_profiles_and_gui_clean_plan_restore_in_place_formatting` 766-804 [2]
