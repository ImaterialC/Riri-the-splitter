# `src/riri_splitter/repo_scope.py` — 884L | 35.6 KB | `python_ast` (valid) | Base: `77bac57` | sha256-lf:5bb7bc59daea
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `hashlib`, `ntpath`, `os`, `re`, `stat`, `sys`, `unicodedata`, `dataclasses`, `pathlib`, `typing`
- **Classes (3):**
  - `ScopePathError(ValueError)` L56-57 [1]
  - `RepositoryScope` L313-353 [1]
  - `RepoDetectionResult` L356-385 [1]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-457.py.txt`](01_L1-457.py.txt) | 1-457 | 17.9 | module: `_as_absolute_path`..`detect_repository_root` (18) |
| 2 | [`02_L458-884.py.txt`](02_L458-884.py.txt) | 458-884 | 17.7 | module: `_validate_repo_relative_parts`..`promote_scan_scope_to_repository_root` (17) |

## Symbols

### `module`
- `_as_absolute_path` 60-64 [1]
- `_is_reparse_stat` 67-83 [1]
- `is_verified_macos_root_symlink` 86-110 [1]
- `_assert_no_reparse_points_in_path` 113-148 [1]
- `_canonical_existing_directory` 151-161 [1]
- `_has_control_characters` 164-165 [1]
- `_contains_git_component` 168-172 [1]
- `_is_unc_path` 175-184 [1]
- `_lstat_optional` 187-191 [1]
- `_validate_gitdir_pointer` 194-278 [1]
- `_validate_git_marker` 281-296 [1]
- `_looks_like_bare_repository` 299-310 [1]
- `detect_repository_root` 388-455 [1]
- `_validate_repo_relative_parts` 458-488 [2]
- `find_case_insensitive_collision` 491-510 [2]
- `has_case_insensitive_collision` 513-515 [2]
- `validate_handoff_parent_and_syntax` 518-542 [2]
- `resolve_handoff_root` 545-576 [2]
- `is_nested_repo_boundary` 579-598 [2]
- `to_repo_relative_posix` 601-618 [2]
- `_validate_source_id_path` 621-636 [2]
- `make_stable_source_id` 639-666 [2]
- `make_v2_1_folder_name` 669-695 [2]
- `_v2_2_needs_safety_prefix` 713-727 [2]
- `_v2_2_apply_suffix` 730-738 [2]
- `_nfc_casefold` 741-742 [2]
- `make_v2_2_folder_names` 745-813 [2]
  - `_collision_groups` 783-787 [2]
- `manual_repository_scope` 816-835 [2]
- `create_manual_repository_scope` 838-844 [2]
- `promote_scan_scope_to_repository_root` 847-851 [2]

### `class ScopePathError` (56-57) [1]

### `class RepositoryScope` (313-353) [1]
- `__post_init__` 323-349 [1]
- `promote_scan_scope_to_repository_root` 351-353 [1]

### `class RepoDetectionResult` (356-385) [1]
- prop `is_git_repo` 366-368 [1]
- prop `selected_path` 370-373 [1]
- `to_scope` 375-385 [1]
