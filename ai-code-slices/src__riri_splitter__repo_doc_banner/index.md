# `src/riri_splitter/repo_doc_banner.py` — 1019L | 39.3 KB | `python_ast` (valid) | Base: `77bac57` | sha256-lf:dcb22e1f6864
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `hashlib`, `os`, `re`, `stat`, `tempfile`, `dataclasses`, `pathlib`, `typing`, `urllib`, `.repo_scope`
- **Classes (4):**
  - `DocBannerError(RuntimeError)` L48-54 [1]
  - `ParsedBannerBlock` L57-64 [1]
  - `DocTargetInspection` L67-83 [1]
  - `DocMutationPlan` L86-106 [1]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-539.py.txt`](01_L1-539.py.txt) | 1-539 | 20.9 | module: `__init__`..`inspect_doc_target` (14) |
| 2 | [`02_L540-1019.py.txt`](02_L540-1019.py.txt) | 540-1019 | 18.4 | module: `_encode_lines`..`sweep_stale_doc_temp_files` (9) |

## Symbols

### `module`
- `normalize_doc_banner_mode` 109-113 [1]
- `target_filenames_for_mode` 116-125 [1]
- `validate_banner_handoff_rel` 128-154 [1]
- `render_doc_banner_lines` 157-185 [1]
- `_is_reparse` 188-208 [1]
- `_is_readonly` 211-221 [1]
- `_assert_no_reparse_root` 224-241 [1]
- `_split_lines_with_eol` 244-257 [1]
- `_detect_eol` 260-264 [1]
- `_find_yaml_frontmatter_end` 267-296 [1]
- `_path_b_guidance` 299-310 [1]
- `scan_doc_banners` 313-407 [1]
- `inspect_doc_target` 410-537 [1]
- `_encode_lines` 540-543 [2]
- `inject_banner_bytes` 546-596 [2]
- `strip_banner_bytes` 599-660 [2]
- `plan_doc_injection` 663-742 [2]
- `plan_doc_strip` 745-811 [2]
- `detect_self_verifying_banners` 814-845 [2]
- `verify_injected_doc` 848-875 [2]
- `atomic_write_doc_with_toctou_guard` 878-966 [2]
  - `_do_replace` 949-950 [2]
- `sweep_stale_doc_temp_files` 969-991 [2]

### `class DocBannerError` (48-54) [1]
- `__init__` 51-54 [1]

### `class ParsedBannerBlock` (57-64) [1]

### `class DocTargetInspection` (67-83) [1]

### `class DocMutationPlan` (86-106) [1]
