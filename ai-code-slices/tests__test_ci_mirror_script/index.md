# `tests/test_ci_mirror_script.py` — 939L | 45.5 KB | `python_ast` (valid) | Base: `2738c85` | sha256-lf:50736d3c78a4
> Cite original lines (`orig_line = slice_start + local_line - 1`). Cross-slice: `BareRemotePublisherTests` [1-2]

## Context
- **Imports:** `__future__`, `base64`, `hashlib`, `importlib`, `json`, `os`, `re`, `shutil`, `subprocess`, `sys`, `tempfile`, `unittest`, `pathlib`, `typing`, `riri_splitter`
- **Classes:** `BareRemotePublisherTests(unittest.TestCase)` L32-935 [1-2]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-482.py.txt`](01_L1-482.py.txt) | 1-482 | 22.5 | BareRemotePublisherTests: `setUp`..`test_stale_run_rewind_is_skipped` (22) |
| 2 | [`02_L483-939.py.txt`](02_L483-939.py.txt) | 483-939 | 23.0 | BareRemotePublisherTests: `test_unowned_branch_and_spoofed_body_trailer_are_refused`..`test_transient_auth_env_scrubs_tokens_config_and_never_puts_token_in_argv` (28) |

## Symbols

### `class BareRemotePublisherTests` (32-935) [1-2]
- `setUp` 33-94 [1]
- `git` 96-117 [1]
- `git_text` 119-120 [1]
- `_fake_runner` 122-181 [1]
- `reset_to_source` 183-194 [1]
- `run_publish` 196-214 [1]
- `run_teardown` 216-228 [1]
- `validated_config` 230-233 [1]
- `push_source_commit` 235-244 [1]
- `remote_sha` 246-248 [1]
- `make_unowned_mirror` 250-256 [1]
- `test_first_publish_uses_empty_lease_and_creates_owned_one_parent_commit` 258-269 [1]
- `test_engine_budget_defaults_match_publisher_effective_defaults` 271-310 [1]
- `test_omitted_budgets_keep_legacy_argv_and_hash_like_explicit_defaults` 312-333 [1]
- `test_each_budget_changes_hash_and_republishes` 335-350 [1]
- `test_max_file_decimal_canonicalization_skips_equivalent_republish` 352-360 [1]
- `test_v1_config_hash_is_republished_once_then_skipped` 362-395 [1]
- `test_budget_validation_boundaries_and_adversarial_values` 397-425 [1]
- `test_cli_uses_flag_equals_values_and_forbidden_flags_are_rejected` 427-453 [1]
- `test_owned_republish_idempotent_skip_and_config_change` 455-463 [1]
- `test_owned_republish_after_source_update` 465-470 [1]
- `test_stale_run_rewind_is_skipped` 472-481 [1]
- `test_unowned_branch_and_spoofed_body_trailer_are_refused` 483-489 [2]
- `test_duplicate_and_conflicting_ownership_trailers_are_refused` 491-501 [2]
- `test_publish_lease_race_is_rejected` 503-509 [2]
- `test_teardown_lease_race_is_rejected` 511-516 [2]
- `test_remote_transport_failure_is_not_treated_as_branch_absence` 518-521 [2]
- `test_txt_gitignore_completeness_gate_detects_silently_skipped_slice` 523-532 [2]
- `test_five_target_ignore_preflight` 534-551 [2]
- `has_remote_ref` 553-561 [2]
- `run_pr_event` 563-601 [2]
- `rewrite_mirror_message` 603-618 [2]
- `test_root_pointer_is_staged_when_banner_injection_is_off` 620-623 [2]
- `test_injected_and_stripped_docs_must_be_allowlisted` 625-633 [2]
- `test_existing_handoff_refuses_before_running_riri` 635-646 [2]
- `test_manual_banner_exit_three_hint` 648-653 [2]
- `test_unanchored_publication_event_line_is_rejected` 655-658 [2]
- `test_empty_and_invalid_mode_event_ref_and_workflow_pin_fail_closed` 660-674 [2]
- `test_teardown_deletes_owned_branch_and_absent_teardown_is_noop` 676-684 [2]
- `test_teardown_requires_manual_dispatch_and_bypasses_gitignore` 686-700 [2]
- `test_pr_publish_lifecycle_is_scoped_idempotent_and_updates` 702-731 [2]
- `test_pr_stale_run_uses_refs_pull_head_not_default_branch` 733-746 [2]
- `test_pr_close_teardown_works_from_main_with_global_gitignore` 748-776 [2]
- `test_pr_close_before_first_publish_returns_already_absent` 778-783 [2]
- `test_manual_dispatch_tears_down_pr_mirror_but_cannot_publish_it` 785-800 [2]
- `test_pr_fail_closed_for_forks_bad_actions_numbers_and_recursive_sources` 802-836 [2]
- `test_scope_bound_ownership_rejects_wrong_missing_and_cross_scope_pr_trailers` 838-869 [2]
- `test_pr_publish_and_teardown_lease_races_are_rejected` 871-887 [2]
- `test_ignore_pattern_normalization_warnings_and_rejections` 889-903 [2]
- `test_transient_auth_env_scrubs_tokens_config_and_never_puts_token_in_argv` 905-935 [2]
