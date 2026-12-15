# `src/riri_splitter/repo_publish.py` — 2689L | 132.1 KB | `python_ast` (valid) | Base: `2738c85` | sha256-lf:a548cfe0ce19
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `errno`, `hashlib`, `json`, `os`, `pathlib`, `re`, `secrets`, `stat`, `tempfile`, `threading`, `time`, `contextlib`, `dataclasses`, `datetime`, `typing`, `.`, `.repo_inventory`, `.repo_scope`; 5 deferred
- **Classes (15):**
  - `PublishError(RuntimeError)` L59-64 [1]
  - `PublishLockError(PublishError)` L67-69 [1]
  - `PublishSafetyError(PublishError)` L72-74 [1]
  - `SourceDriftError(PublishError)` L77-79 [1]
  - `PublishSwapError(PublishError)` L82-94 [1]
  - `AmbiguousOrphansError(PublishSafetyError)` L97-100 [1]
  - `OrphansPendingRecovery(PublishError)` L103-106 [1]
  - (+8 more)

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-438.py.txt`](01_L1-438.py.txt) | 1-438 | 16.3 | module: `__init__`..`_read_raw_bounded` (22) |
| 2 | [`02_L439-838.py.txt`](02_L439-838.py.txt) | 439-838 | 20.3 | module: `hash_source_raw`..`inspect_handoff_destination` (12) |
| 3 | [`03_L839-1282.py.txt`](03_L839-1282.py.txt) | 839-1282 | 21.2 | module: `_provisional_marker`..`reclaim_orphaned_handoff_dirs` (16) |
| 4 | [`04_L1283-1722.py.txt`](04_L1283-1722.py.txt) | 1283-1722 | 21.5 | module: `_check_path_for_swap`..`_remove_unverified_stage_tree` (11) |
| 5 | [`05_L1723-2154.py.txt`](05_L1723-2154.py.txt) | 1723-2154 | 21.1 | module: `_write_pointer_atomic`..`reclaim_v2_orphans` (7) |
| 6 | [`06_L2155-2689.py.txt`](06_L2155-2689.py.txt) | 2155-2689 | 31.7 | module: `publish_v2_handoff` |

## Symbols

### `module`
- `make_run_id` 192-197 [1]
- `_canonical_json` 200-202 [1]
- `_validate_run_id` 205-207 [1]
- `marker_identity_sha256` 210-218 [1]
- `_is_reparse` 221-241 [1]
- `_assert_no_reparse_points` 244-266 [1]
- `_root_and_destination` 269-289 [1]
- `_canonical_root_key` 292-294 [1]
- `_lock_path` 297-319 [1]
- `_publish_lock` 323-394 [1]
- `_read_raw_bounded` 397-436 [1]
- `hash_source_raw` 439-474 [2]
- `_validate_rel_artifact` 477-490 [2]
- `_identity_for_run` 493-495 [2]
- `_walk_error` 498-499 [2]
- `_iter_regular_files` 502-530 [2]
- `_write_new_file` 533-543 [2]
- `write_handoff_manifest` 546-599 [2]
- `_reject_duplicate_json_keys` 602-608 [2]
- `_reject_json_constant` 611-612 [2]
- `_json_object` 615-626 [2]
- `_inspect_folder` 629-800 [2]
- `inspect_handoff_destination` 803-836 [2]
- `_provisional_marker` 839-846 [3]
- `_finalize_stage` 849-874 [3]
- `_revalidate_snapshots` 877-899 [3]
- `_unwind_created_parents` 902-912 [3]
- `_ensure_nested_parents` 915-943 [3]
- `_is_exdev` 946-947 [3]
- `_retryable` 950-953 [3]
- `_retry_operation` 956-971 [3]
- `_remove_owned_tree` 974-1041 [3]
  - `delete_file` 981-996 [3]
  - `delete_dir` 998-1027 [3]
  - `delete_once` 1029-1034 [3]
- `clear_readonly_for_owned_tree` 1045-1091 [3]
  - `walk_error` 1058-1059 [3]
- `recycle_owned_tree_to_trash` 1094-1110 [3]
- `_make_scope` 1113-1119 [3]
  - cls `_Scope` 1114-1118 [3]
- `_orphan_names` 1122-1136 [3]
- `_inspect_orphans_unlocked` 1139-1190 [3]
- `inspect_orphaned_handoff_dirs` 1193-1202 [3]
- `reclaim_orphaned_handoff_dirs` 1205-1280 [3]
- `_check_path_for_swap` 1283-1291 [4]
- `publish_handoff` 1294-1454 [4]
- `_check_v2_dir_collision` 1457-1462 [4]
- `_check_v2_pointer_collision` 1465-1468 [4]
- `_is_v2_full_integrity_dir` 1471-1486 [4]
- `resolve_v2_target` 1499-1645 [4]
- `_pick_free_handoff_slot` 1648-1656 [4]
- `_pick_free_pointer_slot` 1659-1667 [4]
- `_atomic_reserve_sibling_dir` 1670-1690 [4]
- `_atomic_reserve_sibling_pointer` 1693-1712 [4]
- `_remove_unverified_stage_tree` 1715-1720 [4]
- `_write_pointer_atomic` 1723-1740 [5]
- `_verify_dir_matches_pending` 1743-1774 [5]
- `_verify_pointer_matches_record` 1777-1791 [5]
- `inspect_v2_orphans_for_repo` 1794-1812 [5]
- `_prepare_doc_mutations` 1815-1862 [5]
- `_roll_forward_pending_doc_actions` 1865-1972 [5]
- `reclaim_v2_orphans` 1975-2152 [5]
- `publish_v2_handoff` 2155-2676 [6]

### `class PublishError` (59-64) [1]
- `__init__` 62-64 [1]

### `class PublishLockError` (67-69) [1]
- `__init__` 68-69 [1]

### `class PublishSafetyError` (72-74) [1]
- `__init__` 73-74 [1]

### `class SourceDriftError` (77-79) [1]
- `__init__` 78-79 [1]

### `class PublishSwapError` (82-94) [1]
- `__init__` 83-94 [1]

### `class AmbiguousOrphansError` (97-100) [1]
- `__init__` 98-100 [1]

### `class OrphansPendingRecovery` (103-106) [1]
- `__init__` 104-106 [1]

### `class PublishCollisionError` (109-120) [1]
- `__init__` 110-120 [1]

### `class HashSnapshot` (123-127) [1]

### `class StatSnapshot` (130-136) [1]

### `class HandoffInspection` (139-151) [1]
- prop `exit_code` 147-151 [1]

### `class OrphanEntry` (154-166) [1]
- prop `run_id` 163-166 [1]

### `class OrphanInspection` (169-178) [1]
- prop `exit_code` 176-178 [1]

### `class PublishResult` (181-189) [1]

### `class ResolvedV2Target` (1489-1496) [4]
