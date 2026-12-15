# `src/riri_splitter/repo_inventory.py` — 2524L | 93.8 KB | `python_ast` (valid) | Base: `2738c85` | sha256-lf:035e8dd98ed3
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `codecs`, `fnmatch`, `io`, `json`, `math`, `os`, `pathlib`, `re`, `stat`, `subprocess`, `tempfile`, `time`, `tokenize`, `dataclasses`, `typing`, `.`, `.repo_scope`; 2 deferred
- **Classes (10):**
  - `RepositoryInventoryError(RuntimeError)` L58-63 [1]
  - `_GitOperationalError(RuntimeError)` L66-67 [1]
  - `_DubiousOwnershipError(RuntimeError)` L70-71 [1]
  - `_IgnoreParseError(ValueError)` L74-75 [1]
  - `IgnoreRule` L78-87 [1]
  - `_GitContext` L90-96 [1]
  - `_FileEntry` L99-104 [1]
  - (+3 more)

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-545.py.txt`](01_L1-545.py.txt) | 1-545 | 18.8 | module: `__init__`..`_parse_ls_files` (20) |
| 2 | [`02_L546-1089.py.txt`](02_L546-1089.py.txt) | 546-1089 | 20.3 | module: `_git_handoff_visibility`..`_is_v2_pointer_file` (19) |
| 3 | [`03_L1090-1618.py.txt`](03_L1090-1618.py.txt) | 1090-1618 | 20.1 | module: `_directory_ownership_reason`..`_walk_inventory` (10) |
| 4 | [`04_L1619-2009.py.txt`](04_L1619-2009.py.txt) | 1619-2009 | 13.8 | module: `_measure_case_sensitive_fallback`..`_build_fallback_plan` (16) |
| 5 | [`05_L2010-2524.py.txt`](05_L2010-2524.py.txt) | 2010-2524 | 20.7 | module: `build_repository_plan` |

## Symbols

### `module`
- `_canonical` 124-128 [1]
- `_within` 131-136 [1]
- `_is_reparse` 139-163 [1]
- `_assert_no_reparse_points` 166-185 [1]
- `_repo_rel` 188-211 [1]
- `_display_rel` 214-226 [1]
- `_resolve_git_executable` 229-268 [1]
- `_git_environment` 271-281 [1]
- `_validated_git_dir` 284-357 [1]
- `_run_process` 360-394 [1]
- `_global_excludes_path` 397-447 [1]
- `_prepare_git_context` 450-463 [1]
- `_git_base` 466-476 [1]
- `_git_call` 479-491 [1]
- `_parse_check_ignore_records` 494-517 [1]
- `_parse_ls_files` 520-543 [1]
- `_git_handoff_visibility` 546-582 [2]
- `_git_tracked_paths` 585-599 [2]
- `_git_ignore_candidates` 602-668 [2]
- `_strip_escaped_trailing_spaces` 671-682 [2]
- `_glob_regex` 685-742 [2]
- `_parse_ignore_lines` 745-796 [2]
- `_read_ignore_file` 799-828 [2]
- `_git_config_case_sensitivity` 831-876 [2]
- `_probe_case_sensitive` 879-896 [2]
- `_case_sensitive` 899-903 [2]
- `_rule_matches` 906-938 [2]
- `_is_ignored` 941-968 [2]
  - `ignored_at` 949-956 [2]
- `_safe_json` 971-988 [2]
- `_valid_handoff_marker` 991-1002 [2]
- `_valid_handoff_manifest` 1005-1011 [2]
- `_is_interrupted_directory` 1014-1027 [2]
- `_read_first_line_safe` 1030-1045 [2]
- `_is_v2_handoff_sentinel_dir` 1048-1071 [2]
- `_is_v2_pointer_file` 1074-1087 [2]
- `_directory_ownership_reason` 1090-1117 [3]
- `_load_info_exclude` 1120-1129 [3]
- `_load_scope_ignore_rules` 1132-1170 [3]
- `_check_fallback_handoff_visibility` 1173-1217 [3]
- `_user_ignore` 1220-1234 [3]
  - `matches` 1221-1228 [3]
- `_sensitive_category` 1237-1256 [3]
- `_sensitive_directory` 1259-1266 [3]
- `_is_nested_repository` 1269-1281 [3]
- `_load_initial_fallback_rules` 1284-1290 [3]
- `_walk_inventory` 1293-1616 [3]
  - `add_rollup` 1347-1351 [3]
  - `onerror` 1353-1361 [3]
- `_measure_case_sensitive_fallback` 1619-1628 [4]
- `_handoff_visibility_git` 1631-1643 [4]
- `_encoding_for_sample` 1646-1679 [4]
- `_measure_file` 1796-1862 [4]
- `_secret_findings` 1865-1935 [4]
  - `inspect` 1891-1921 [4]
- `_estimate_parts` 1938-1983 [4]
- `_build_fallback_plan` 1986-2007 [4]
- `build_repository_plan` 2010-2501 [5]

### `class RepositoryInventoryError` (58-63) [1]
- `__init__` 61-63 [1]

### `class _GitOperationalError` (66-67) [1]

### `class _DubiousOwnershipError` (70-71) [1]

### `class _IgnoreParseError` (74-75) [1]

### `class IgnoreRule` (78-87) [1]

### `class _GitContext` (90-96) [1]

### `class _FileEntry` (99-104) [1]

### `class _Deadline` (107-121) [1]
- `__init__` 108-109 [1]
- `remaining` 111-118 [1]
- `check` 120-121 [1]

### `class _TextCounter` (1682-1733) [4]
- `__init__` 1685-1692 [4]
- `feed` 1694-1716 [4]
- `line_count` 1718-1724 [4]
- `detected_eol` 1726-1733 [4]

### `class _RoughTokenCounter` (1736-1793) [4]
- `__init__` 1739-1742 [4]
- `_word` 1744-1746 [4]
- `_flush` 1748-1754 [4]
- `feed` 1756-1789 [4]
- `finish` 1791-1793 [4]
