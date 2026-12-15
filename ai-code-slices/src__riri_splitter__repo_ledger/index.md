# `src/riri_splitter/repo_ledger.py` — 1461L | 63.7 KB | `python_ast` (valid) | Base: `77bac57` | sha256-lf:abca5c2c9feb
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `errno`, `hashlib`, `json`, `ntpath`, `os`, `re`, `stat`, `tempfile`, `threading`, `time`, `unicodedata`, `contextlib`, `dataclasses`, `pathlib`, `typing`, `.repo_scope`; 4 deferred
- **Classes (4):**
  - `LedgerError(RuntimeError)` L51-56 [1]
  - `LedgerSafetyError(LedgerError)` L59-63 [1]
  - `LedgerLockError(LedgerError)` L66-70 [1]
  - `LedgerInspection` L73-92 [1]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-498.py.txt`](01_L1-498.py.txt) | 1-498 | 19.9 | module: `__init__`..`write_doc_backup` (26) |
| 2 | [`02_L499-969.py.txt`](02_L499-969.py.txt) | 499-969 | 23.4 | module: `delete_doc_backup`..`ledger_lock` (13) |
| 3 | [`03_L970-1461.py.txt`](03_L970-1461.py.txt) | 970-1461 | 20.5 | module: `load_ledger_entry`..`inspect_handoff_against_ledger` (8) |

## Symbols

### `module`
- `_has_control_chars` 95-96 [1]
- `_is_reparse` 99-119 [1]
- `_assert_no_reparse_points` 122-143 [1]
- `_is_within` 146-153 [1]
- `_ensure_posix_mode` 156-162 [1]
- `_default_ledger_base` 165-188 [1]
- `resolve_ledger_dir` 191-245 [1]
- `canonical_repo_key` 248-255 [1]
- `normalize_handoff_rel` 258-263 [1]
- `validate_safe_relpath` 266-278 [1]
- `_ledger_id` 281-284 [1]
- `_ledger_file_path` 287-288 [1]
- `_stage_reservation_file_path` 291-293 [1]
- `_validate_stage_reservation` 296-314 [1]
- `save_stage_reservation` 317-357 [1]
- `load_stage_reservation` 360-376 [1]
- `delete_stage_reservation` 379-400 [1]
- `ledger_file_path` 403-413 [1]
- `_ledger_lock_path` 416-417 [1]
- `resolve_backup_dir` 420-451 [1]
- `backup_filename_for` 454-460 [1]
- `write_doc_backup` 463-496 [1]
- `delete_doc_backup` 499-519 [2]
- `_reject_duplicate_json_keys` 522-528 [2]
- `_reject_json_constant` 531-532 [2]
- `_strict_json_loads` 535-547 [2]
- `_read_regular_no_follow` 550-589 [2]
- `_hash_regular_no_follow` 592-623 [2]
- `_validate_artifact_map` 626-646 [2]
- `_validate_owned_dirs` 649-661 [2]
- `_validate_root_pointer` 664-678 [2]
- `_validate_doc_injections` 681-740 [2]
- `_validate_pending_doc_actions` 743-806 [2]
- `validate_ledger_entry` 809-876 [2]
- `ledger_lock` 879-967 [2]
- `load_ledger_entry` 970-993 [3]
- `save_ledger_entry` 996-1042 [3]
- `delete_ledger_entry` 1045-1063 [3]
- `list_entries_for_repo` 1066-1095 [3]
- `list_owned_paths_for_repo` 1098-1119 [3]
- `find_reusable_sibling_entry` 1122-1140 [3]
- `find_ledger_for_handoff_path` 1143-1177 [3]
- `inspect_handoff_against_ledger` 1180-1432 [3]
  - `walk_err` 1282-1283 [3]

### `class LedgerError` (51-56) [1]
- `__init__` 54-56 [1]

### `class LedgerSafetyError` (59-63) [1]
- `__init__` 62-63 [1]

### `class LedgerLockError` (66-70) [1]
- `__init__` 69-70 [1]

### `class LedgerInspection` (73-92) [1]
- prop `exit_code` 86-92 [1]
