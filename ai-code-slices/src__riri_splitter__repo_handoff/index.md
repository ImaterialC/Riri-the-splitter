# `src/riri_splitter/repo_handoff.py` — 4840L | 221.6 KB | `python_ast` (valid) | Base: `2738c85` | sha256-lf:ca6d487dbe95
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `ast`, `codecs`, `contextlib`, `errno`, `hashlib`, `json`, `os`, `re`, `stat`, `subprocess`, `time`, `unicodedata`, `datetime`, `pathlib`, `typing`, `urllib`, `.`, `.log`, `.version`; 4 deferred

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-506.py.txt`](01_L1-506.py.txt) | 1-506 | 24.1 | module: `_resolve_engine_module`..`_read_git_head` (16) |
| 2 | [`02_L507-1048.py.txt`](02_L507-1048.py.txt) | 507-1048 | 22.0 | module: `_probe_git_dirty`..`_sanitize_docstring_summary` (11) |
| 3 | [`03_L1049-1599.py.txt`](03_L1049-1599.py.txt) | 1049-1599 | 24.8 | module: `_extract_python_docstring_from_file`..`render_v2_2_map` (4) |
| 4 | [`04_L1600-2064.py.txt`](04_L1600-2064.py.txt) | 1600-2064 | 19.8 | module: `render_v2_1_map`..`_check_v2_1_windows_path_budget` (6) |
| 5 | [`05_L2065-2579.py.txt`](05_L2065-2579.py.txt) | 2065-2579 | 21.7 | module: `_v2_1_pack_file_record`..`_pack_file_record` (4) |
| 6 | [`06_L2580-3130.py.txt`](06_L2580-3130.py.txt) | 2580-3130 | 23.4 | module: `_build_stage`..`_verify_v2_2_layout` (8) |
| 7 | [`07_L3131-3669.py.txt`](07_L3131-3669.py.txt) | 3131-3669 | 24.5 | module: `_verify_v2_1_layout`..`_verify_v2_layout` (2) |
| 8 | [`08_L3670-4076.py.txt`](08_L3670-4076.py.txt) | 3670-4076 | 21.0 | module: `verify_repository_handoff` |
| 9 | [`09_L4077-4445.py.txt`](09_L4077-4445.py.txt) | 4077-4445 | 17.8 | module: `_lock_root_for_clean`..`_apply_doc_strips_in_place` (8) |
| 10 | [`10_L4446-4840.py.txt`](10_L4446-4840.py.txt) | 4446-4840 | 22.6 | module: `clean_repository_handoff` |

## Symbols

### `module`
- `_resolve_engine_module` 57-61 [1]
- `_sanitize_markdown_display` 64-65 [1]
- `_markdown_code_span` 68-69 [1]
- `render_readme_for_ai_audit` 72-135 [1]
- `render_v2_readme` 141-181 [1]
- `render_v2_root_pointer` 184-202 [1]
- `_absolute_path_patterns` 210-219 [1]
- `_check_deadline` 222-226 [1]
- `_safe_rel` 229-238 [1]
- `_replace_path_prefix` 241-248 [1]
- `_scrub_host_text` 251-295 [1]
- `_markdown_cell` 298-300 [1]
- `_overview_relpath` 303-307 [1]
- `_read_regular_bounded` 310-341 [1]
- `hash_source_dual` 344-441 [1]
  - `feed_lf` 391-404 [1]
- `_read_git_head` 444-504 [1]
- `_probe_git_dirty` 507-580 [2]
- `_safe_source_path` 583-592 [2]
- `_stat_snapshot` 595-602 [2]
- `_write_new` 605-612 [2]
- `_json_bytes` 615-616 [2]
- `_path_is_sensitive` 619-624 [2]
- `_safe_exclusion_rows` 627-657 [2]
- `_build_exclusions` 660-780 [2]
  - `encode` 750-751 [2]
- `_overview` 783-949 [2]
  - `render` 915-922 [2]
- `_build_host_pii_checker` 960-995 [2]
  - `_contains_pii` 985-993 [2]
- `_sanitize_docstring_summary` 998-1046 [2]
- `_extract_python_docstring_from_file` 1049-1068 [3]
- `_extract_python_module_constants` 1071-1092 [3]
- `render_v2_2_unsplit_symbols` 1095-1341 [3]
  - `_emit_unsplit_node` 1223-1230 [3]
  - `_render_doc` 1273-1305 [3]
- `render_v2_2_map` 1344-1597 [3]
  - `_build_rows` 1504-1543 [3]
  - `_render_clamped` 1564-1570 [3]
- `render_v2_1_map` 1600-1789 [4]
  - `render` 1753-1762 [4]
- `render_v2_map` 1793-1987 [4]
  - `render` 1953-1960 [4]
- `_worst_case_part_filename` 1990-1997 [4]
- `_check_windows_path_budget` 2000-2018 [4]
- `_check_v2_windows_path_budget` 2021-2039 [4]
- `_check_v2_1_windows_path_budget` 2042-2062 [4]
- `_v2_1_pack_file_record` 2065-2131 [5]
- `_v2_pack_file_record` 2134-2193 [5]
- `_build_v2_stage` 2196-2516 [5]
- `_pack_file_record` 2519-2577 [5]
- `_build_stage` 2580-2797 [6]
- `_assert_no_host_pii` 2802-2919 [6]
- `generate_repository_handoff` 2923-2980 [6]
  - `build_stage` 2946-2964 [6]
- `_manifest_and_repository_root` 2983-3005 [6]
- `_stream_part_into_digest` 3008-3049 [6]
- `_cross_check_pack_manifest` 3052-3088 [6]
- `_safe_handoff_marker_state` 3091-3101 [6]
- `_verify_v2_2_layout` 3104-3128 [6]
- `_verify_v2_1_layout` 3131-3418 [7]
- `_verify_v2_layout` 3421-3667 [7]
- `verify_repository_handoff` 3670-4074 [8]
- `_lock_root_for_clean` 4077-4082 [9]
- `_git_rm_guidance` 4085-4089 [9]
- `_delete_regular_file_checked` 4092-4104 [9]
- `_recycle_path_strict` 4107-4114 [9]
- `_preflight_ledger_doc_strips` 4117-4144 [9]
- `_infer_machine_b_repo_and_handoff` 4147-4162 [9]
- `plan_repository_handoff_clean` 4165-4408 [9]
- `_apply_doc_strips_in_place` 4411-4443 [9]
- `clean_repository_handoff` 4446-4816 [10]
