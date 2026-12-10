from __future__ import annotations

import ast
import json
import os
import queue
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

import riri_splitter.gui as riri_gui
from riri_splitter.dnd import single_drop_path
from riri_splitter.gui import (
    RiriDashboard,
    _centered_window_origin,
    build_agents_md_pointer_snippet,
    build_ai_audit_prompt_snippet,
    build_clean_engine_args,
    build_readme_banner_snippet,
    build_repo_engine_args,
    classify_repo_detection,
    compute_widget_states,
    detect_manifest_free_pack_error,
    parse_clean_protocol_line,
    parse_open_protocol_line,
    parse_confirm_protocol_line,
    parse_repo_protocol_line,
    format_clean_confirmation_text,
    plan_to_estimate_view,
    repo_exit3_route,
    repo_process_completion_route,
)
from riri_splitter.paths import normalize_path_text
from riri_splitter.profiles import make_default_preset, normalize_profile


class GuiHardeningTests(unittest.TestCase):
    def test_busy_widget_state_locks_workspace_and_only_enables_cancel_for_engine(self) -> None:
        state = compute_widget_states(
            source_kind="folder", repo_mode=False, subfolder_enabled=True,
            strategy="max_budget", busy=True, engine_active=True,
        )
        for name in (
            "source_entry", "source_browse_button", "source_folder_browse_button", "output_entry",
            "output_browse", "repo_mode_check", "profile_save_button", "profile_name_entry",
        ):
            self.assertEqual(state[name], "disabled", name)
        self.assertEqual(state["profile_buttons"], "disabled")
        self.assertEqual(state["default_preset_button"], "disabled")
        self.assertEqual(state["cancel_button"], "normal")
        self.assertEqual(compute_widget_states(
            source_kind="folder", repo_mode=False, subfolder_enabled=True,
            strategy="max_budget", busy=True, engine_active=False,
        )["cancel_button"], "disabled")

    def test_profile_and_drop_handlers_are_noops_while_busy(self) -> None:
        dashboard = SimpleNamespace(busy=True)
        for handler, args in (
            (RiriDashboard._switch_profile, (dashboard, 1)),
            (RiriDashboard._apply_default_preset, (dashboard,)),
            (RiriDashboard._save_profile, (dashboard,)),
            (RiriDashboard._handle_drop, (dashboard, ["/tmp/changed.py"])),
            (RiriDashboard._browse_file, (dashboard,)),
            (RiriDashboard._browse_folder, (dashboard,)),
            (RiriDashboard._browse_output, (dashboard,)),
        ):
            with self.subTest(handler=handler.__name__):
                handler(*args)

    def test_run_context_rejects_stale_workspace_state(self) -> None:
        dashboard = SimpleNamespace(
            _active_run_context=(1, False, 2, "source.py"), repo_mode=SimpleNamespace(get=lambda: False),
            _source_probe_token=3, source=SimpleNamespace(get=lambda: "source.py"),
        )
        self.assertFalse(RiriDashboard._run_context_is_current(dashboard, (1, False, 2, "source.py")))
        dashboard._source_probe_token = 2
        self.assertTrue(RiriDashboard._run_context_is_current(dashboard, (1, False, 2, "source.py")))

    def test_open_and_confirm_protocol_lines_are_anchored_and_schema_checked(self) -> None:
        prefix = "[2026-12-11 01:00:00] "
        self.assertEqual(parse_open_protocol_line(prefix + "[OPEN] Open folder target: C:/out"), "C:/out")
        for line in (
            "noise " + prefix + "[OPEN] Open folder target: C:/out",
            prefix + "[WARN] [OPEN] Open folder target: C:/out",
            prefix + "[OPEN] Open folder target: ",
            prefix + "[OPEN] Open folder target:   ",
            prefix + "[OPEN] Open folder target: C:/out\x00bad",
        ):
            self.assertIsNone(parse_open_protocol_line(line))
        valid = prefix + '[CONFIRM] Existing Riri output: {"paths":["C:/out"],"sources":["a.py"]}'
        self.assertEqual(parse_confirm_protocol_line(valid), {"paths": ["C:/out"], "sources": ["a.py"]})
        for payload in (
            "not-json", '{"paths": [3]}', '{"paths": [""]}', '{"paths": ["   "]}',
            '{"paths": ["a"], "sources": "wrong"}', '{"paths": ["a\\nb"]}',
        ):
            self.assertIsNone(parse_confirm_protocol_line(prefix + "[CONFIRM] Existing Riri output: " + payload))
        self.assertIsNone(parse_confirm_protocol_line("prefix " + valid))

    def test_cancel_uses_terminate_then_kill_after_timeout(self) -> None:
        class FakeProcess:
            def __init__(self):
                self.terminated = False
                self.killed = False
            def terminate(self): self.terminated = True
            def wait(self, timeout): raise riri_gui.subprocess.TimeoutExpired("engine", timeout)
            def kill(self): self.killed = True

        process = FakeProcess()
        RiriDashboard._terminate_process(process)
        self.assertTrue(process.terminated)
        self.assertTrue(process.killed)

    def test_cancelled_completion_suppresses_followup_and_on_close_confirms(self) -> None:
        process = SimpleNamespace(terminate=mock.Mock(), wait=mock.Mock(return_value=0), poll=lambda: None)
        lock = __import__("threading").Lock()
        dashboard = SimpleNamespace(
            busy=True, _log_exporting=False, _active_run_context=(5, False, 2, "a.py"), _source_probe_token=2,
            repo_mode=SimpleNamespace(get=lambda: False), source=SimpleNamespace(get=lambda: "a.py"),
            _process_lock=lock, _active_process=process, _active_process_run_id=5,
            _cancel_active_operation=lambda: RiriDashboard._cancel_active_operation(dashboard),
            _cancelled_runs=set(), _log=mock.Mock(), status=SimpleNamespace(set=mock.Mock()),
            _apply_widget_states=mock.Mock(), _destroy_window=mock.Mock(),
        )
        started = []
        class DeferredThread:
            def __init__(self, target, args=(), daemon=None): self.target, self.args = target, args
            def start(self): started.append(self)
        dashboard._destroy_window = mock.Mock(side_effect=lambda: process.terminate.assert_called_once())
        with mock.patch.object(riri_gui.threading, "Thread", DeferredThread):
            RiriDashboard._cancel_active_operation(dashboard)
        process.terminate.assert_called_once()
        process.wait.assert_not_called()
        self.assertEqual(len(started), 1)
        started[0].target(*started[0].args)
        process.wait.assert_called_once_with(timeout=2.0)
        messagebox = mock.patch.object(riri_gui, "messagebox")
        with messagebox as dialogs:
            dialogs.askyesno.return_value = True
            RiriDashboard._on_close(dashboard)
        dialogs.askyesno.assert_called_once()
        dashboard._destroy_window.assert_called_once()

    def test_stale_process_error_releases_busy_and_pending_state(self) -> None:
        context = (11, False, 4, "source.py")
        process = mock.Mock()
        dashboard = SimpleNamespace(
            messages=queue.Queue(), _active_run_context=context, _source_probe_token=5,
            repo_mode=SimpleNamespace(get=lambda: False), source=SimpleNamespace(get=lambda: "source.py"),
            busy=True, pending_split_args=["split"], pending_existing_outputs={"paths": ["x"]},
            pending_clean={"plan": {}}, _process_lock=__import__("threading").Lock(),
            _active_process_run_id=11, _active_process=process, _cancelled_runs={11},
            _set_busy=mock.Mock(), status=SimpleNamespace(set=mock.Mock()),
            history=SimpleNamespace(read_new=mock.Mock(return_value=[])),
            _append_log_records=mock.Mock(), root=SimpleNamespace(after=mock.Mock()),
            _run_context_is_current=lambda _ctx: False, _drain_messages=lambda: None,
        )
        dashboard.messages.put(("process_error", (context, "stale worker error")))
        with mock.patch.object(riri_gui, "messagebox") as dialogs:
            RiriDashboard._drain_messages(dashboard)
        dashboard._set_busy.assert_called_once_with(False)
        self.assertIsNone(dashboard._active_run_context)
        self.assertIsNone(dashboard.pending_split_args)
        self.assertIsNone(dashboard.pending_existing_outputs)
        self.assertIsNone(dashboard.pending_clean)
        self.assertIsNone(dashboard._active_process)
        self.assertIsNone(dashboard._active_process_run_id)
        self.assertNotIn(11, dashboard._cancelled_runs)
        dialogs.showerror.assert_not_called()

    def test_on_close_refuses_while_log_exporting(self) -> None:
        dashboard = SimpleNamespace(
            _log_exporting=True, busy=False, _close=mock.Mock(), _destroy_window=mock.Mock(),
        )
        with mock.patch.object(riri_gui, "messagebox") as dialogs:
            RiriDashboard._on_close(dashboard)
        dialogs.showwarning.assert_called_once()
        dashboard._close.assert_not_called()
        dashboard._destroy_window.assert_not_called()

    def test_cancelled_process_completion_clears_pending_state_without_modals(self) -> None:
        context = (7, False, 4, "source.py")
        dashboard = SimpleNamespace(
            messages=queue.Queue(), _active_run_context=context, _source_probe_token=4,
            repo_mode=SimpleNamespace(get=lambda: False), source=SimpleNamespace(get=lambda: "source.py"),
            busy=True, pending_split_args=["split"], pending_existing_outputs={"paths": ["x"]},
            pending_clean={"plan": {}}, _process_lock=__import__("threading").Lock(),
            _active_process_run_id=None, _active_process=None, _cancelled_runs=set(),
            _run_context_is_current=lambda ctx: ctx == context,
            _set_busy=mock.Mock(), status=SimpleNamespace(set=mock.Mock()), _log=mock.Mock(),
            history=SimpleNamespace(read_new=mock.Mock(return_value=[])),
            _append_log_records=mock.Mock(), root=SimpleNamespace(after=mock.Mock()),
            _drain_messages=lambda: None,
        )
        dashboard.messages.put(("process_done", (context, "split", 1, None, None, None, None, True)))
        with mock.patch.object(riri_gui, "messagebox") as dialogs:
            RiriDashboard._drain_messages(dashboard)
        dashboard._set_busy.assert_called_once_with(False)
        self.assertIsNone(dashboard.pending_split_args)
        self.assertIsNone(dashboard.pending_existing_outputs)
        self.assertIsNone(dashboard.pending_clean)
        self.assertIn("cancelled", dashboard.status.set.call_args.args[0].lower())
        dialogs.showerror.assert_not_called()
        dialogs.askyesno.assert_not_called()

    def test_estimate_view_reports_aggregates_and_heuristic_tokens(self) -> None:
        view = plan_to_estimate_view({
            "selected_file_count": 3, "split_file_count": 1, "projected_parts": 4,
            "projected_output_bytes": 2048, "total_lines": 90, "estimated_tokens": 1200,
        })
        self.assertEqual(view["mapped_file_count"], 2)
        self.assertEqual(view["total_lines"], 90)
        self.assertIn("3 selected files", view["summary"])
        self.assertIn("2 mapped", view["summary"])
        self.assertIn("90 lines", view["summary"])
        self.assertIn("2.0 KB", view["summary"])
        self.assertIn("heuristic", view["token_label"])
        self.assertIn("heuristic", view["summary"])


class DialogPlacementTests(unittest.TestCase):
    def test_existing_output_prompt_centers_over_main_window(self) -> None:
        self.assertEqual(
            _centered_window_origin(
                parent_x=160, parent_y=90,
                parent_width=900, parent_height=620,
                window_width=500, window_height=320,
                screen_width=1920, screen_height=1080,
            ),
            (360, 240),
        )

    def test_existing_output_prompt_is_clamped_to_visible_screen(self) -> None:
        self.assertEqual(
            _centered_window_origin(
                parent_x=1700, parent_y=900,
                parent_width=700, parent_height=500,
                window_width=600, window_height=400,
                screen_width=1920, screen_height=1080,
            ),
            (1320, 680),
        )

    def test_oversized_dialog_starts_at_visible_screen_origin(self) -> None:
        self.assertEqual(
            _centered_window_origin(
                parent_x=100, parent_y=100,
                parent_width=600, parent_height=400,
                window_width=2200, window_height=1400,
                screen_width=1920, screen_height=1080,
            ),
            (0, 0),
        )



class RepositoryModePureHelperTests(unittest.TestCase):
    def test_repo_args_use_validated_source_kind_without_filesystem_access(self) -> None:
        from unittest import mock

        settings = {
            "source_kind": "folder",
            "repo_handoff_dir": "riri-ai-handoff",
        }
        with mock.patch.object(Path, "is_dir", side_effect=AssertionError("unexpected filesystem access")):
            args = build_repo_engine_args("slow-unc/repo", settings)
            self.assertEqual(args[0], "split")
            self.assertEqual(args[2:5], [
                "--repo-mode", "--repo-handoff-dir", "riri-ai-handoff",
            ])
            with self.assertRaises(ValueError):
                build_repo_engine_args(
                    "slow-unc/repo",
                    {"source_kind": "file", "repo_handoff_dir": "riri-ai-handoff"},
                )

    def test_repo_widget_controls_are_bound_and_dialogs_use_real_newlines(self) -> None:
        gui_path = Path(__file__).resolve().parents[1] / "src" / "riri_splitter" / "gui.py"
        gui_tree = ast.parse(gui_path.read_text(encoding="utf-8"))
        functions = {
            node.name: node
            for node in ast.walk(gui_tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }

        compute = functions["compute_widget_states"]
        state_keys: set[str] = set()
        for node in ast.walk(compute):
            if (
                isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id == "states" for target in node.targets)
                and isinstance(node.value, ast.Dict)
            ):
                state_keys = {
                    key.value for key in node.value.keys
                    if isinstance(key, ast.Constant) and isinstance(key.value, str)
                }
                break
        self.assertTrue(state_keys, "compute_widget_states must expose its control-state keys")

        assigned_attributes = {
            node.attr
            for method_name in ("__init__", "_build_profiles", "_build_paths", "_build_settings", "_build_actions")
            for node in ast.walk(functions[method_name])
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.ctx, ast.Store)
                and isinstance(node.value, ast.Name)
                and node.value.id == "self"
            )
        }
        missing = state_keys - assigned_attributes
        self.assertFalse(
            missing,
            f"compute_widget_states controls are not bound on self: {sorted(missing)}",
        )

        refusal_handler = functions["_handle_repo_split_refusal"]
        dialog_literals = [
            node.value for node in ast.walk(refusal_handler)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        self.assertTrue(dialog_literals, "refusal handler should contain dialog text")
        literal_backslash_n = "\\" + "n"
        self.assertFalse(
            any(literal_backslash_n in value for value in dialog_literals),
            "Repository Mode refusal dialogs must use actual newline escapes, not literal backslash-n text",
        )

    def test_repository_details_are_in_the_repository_settings_tab(self) -> None:
        gui_path = Path(__file__).resolve().parents[1] / "src" / "riri_splitter" / "gui.py"
        gui_tree = ast.parse(gui_path.read_text(encoding="utf-8"))
        functions = {
            node.name: node
            for node in ast.walk(gui_tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }

        build_paths = functions["_build_paths"]
        build_settings = functions["_build_settings"]

        settings_tabs: set[str] = set()
        for node in ast.walk(build_settings):
            if (
                not isinstance(node, ast.Call)
                or not isinstance(node.func, ast.Attribute)
                or not isinstance(node.func.value, ast.Name)
                or node.func.value.id != "settings"
                or node.func.attr != "add"
            ):
                continue
            for keyword in node.keywords:
                if (
                    keyword.arg == "text"
                    and isinstance(keyword.value, ast.Constant)
                    and isinstance(keyword.value.value, str)
                ):
                    settings_tabs.add(keyword.value.value)
        self.assertTrue(
            {"Split", "Options", "Repository"}.issubset(settings_tabs),
            f"Expected Split, Options, and Repository tabs; found {sorted(settings_tabs)}",
        )

        path_self_attributes = {
            node.attr
            for node in ast.walk(build_paths)
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "self"
            )
        }
        self.assertIn("repo_mode_check", path_self_attributes)
        self.assertIn("repo_compact_banner", path_self_attributes)
        self.assertNotIn(
            "repo_repository_root", path_self_attributes,
            "Repository root path must live in the Repository settings tab",
        )
        self.assertNotIn(
            "repo_use_root_button", path_self_attributes,
            "Use repository root must live in the Repository settings tab",
        )

        settings_self_attributes = {
            node.attr
            for node in ast.walk(build_settings)
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "self"
            )
        }
        for attribute in (
            "repo_settings_tab", "repo_handoff_dir_entry", "repo_ignore_patterns_entry",
            "repo_respect_gitignore_check", "repo_include_untracked_check",
            "repo_banner_label", "repo_repository_root", "repo_scan_scope",
            "repo_handoff_root", "repo_use_root_button",
        ):
            self.assertIn(attribute, settings_self_attributes, attribute)

    def test_repo_args_omit_legacy_output_and_mutation_flags(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            settings = {
                "repo_handoff_dir": "riri-ai-handoff",
                "max_lines": 600,
                "max_bytes": 65536,
                "max_tokens": 9000,
                "threshold_lines": 300,
                "threshold_bytes": 32768,
                "max_file_mb": 128,
                "encoding": "auto",
                "extensions": ".py,.ts",
                "ignore_patterns": "legacy-only-pattern",
                "repo_ignore_patterns": "tests/*, *.log",
                "include_subfolders": True,
                "filter_extensions": True,
                "include_sensitive": False,
            }
            args = build_repo_engine_args(
                folder, settings,
                retry_flags=("--include-untracked", "--include-untracked", "--recover-orphans"),
            )
            self.assertEqual(args[:5], [
                "split", folder, "--repo-mode", "--repo-handoff-dir", "riri-ai-handoff",
            ])
            self.assertEqual(args.count("--include-untracked"), 1)
            self.assertEqual(args.count("--recover-orphans"), 1)
            forbidden = {
                "--output", "--confirm-existing", "--purge-existing", "--check-integrity",
                "--force", "--create-gitignore", "--no-subpart",
            }
            self.assertTrue(forbidden.isdisjoint(args))
            self.assertIn("--max-lines", args)
            self.assertIn("--max-bytes", args)
            self.assertIn("--threshold-lines", args)
            self.assertIn("--encoding", args)
            self.assertIn("--extensions", args)
            self.assertEqual(args.count("--ignore"), 2)
            ignore_values = [args[index + 1] for index, flag in enumerate(args[:-1]) if flag == "--ignore"]
            self.assertEqual(ignore_values, ["tests/*", "*.log"])

    def test_repo_args_root_and_manual_flags_are_explicit_only(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            settings = {"repo_handoff_dir": "handoff"}
            ordinary = build_repo_engine_args(folder, settings)
            self.assertNotIn("--use-repo-root", ordinary)
            self.assertNotIn("--manual-repo-root", ordinary)
            explicit = build_repo_engine_args(
                folder, settings, use_repo_root=True, manual_repo_root=True, dry_run=True,
            )
            self.assertIn("--use-repo-root", explicit)
            self.assertIn("--manual-repo-root", explicit)
            self.assertIn("--dry-run", explicit)

    def test_repo_args_reject_blank_and_file_sources(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            file_path = Path(folder) / "sample.py"
            file_path.write_text("pass\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "directory"):
                build_repo_engine_args("", {})
            with self.assertRaisesRegex(ValueError, "directory"):
                build_repo_engine_args(file_path, {})

    def test_protocol_parser_accepts_only_exact_repo_events_and_schema(self) -> None:
        prefix = "[2026-12-07 12:00:00] [REPO] "
        valid = {
            "RepoDecision": {
                "schema_version": 1, "reason": "requires_untracked_opt_in",
                "retry_flag": "--include-untracked",
                "ignore_evaluation_mode": "git_check_ignore",
            },
            "RepositoryPlan": {"mode": "repository_inventory_plan", "selected_file_count": 2},
            "RepoHandoffPublished": {"schema_version": 1, "handoff_rel": "riri-ai-handoff", "handoff_root": "/repo/riri-ai-handoff"},
        }
        for kind, payload in valid.items():
            with self.subTest(kind=kind):
                parsed = parse_repo_protocol_line(prefix + kind + ": " + json.dumps(payload))
                self.assertEqual(parsed, (kind, payload))
        invalid = (
            "[INFO] filename ] [REPO] RepoDecision: " + json.dumps(valid["RepoDecision"]),
            prefix + "RepoDecision: {bad json",
            prefix + "RepoDecision: " + json.dumps({"schema_version": 2, "reason": "requires_confirmation"}),
            prefix + "RepoDecision: " + json.dumps({
                "schema_version": True, "reason": "requires_untracked_opt_in",
                "retry_flag": "--include-untracked", "ignore_evaluation_mode": "unknown",
            }),
            prefix + "RepoDecision: " + json.dumps({
                "schema_version": 1.0, "reason": "requires_untracked_opt_in",
                "retry_flag": "--include-untracked", "ignore_evaluation_mode": "unknown",
            }),
            prefix + "RepoDecision: " + json.dumps({
                "schema_version": 1, "reason": "requires_untracked_opt_in",
                "retry_flag": "--recover-orphans", "ignore_evaluation_mode": "unknown",
            }),
            prefix + "RepoDecision: " + json.dumps({
                "schema_version": 1, "reason": ["requires_untracked_opt_in"],
                "retry_flag": "--include-untracked", "ignore_evaluation_mode": "unknown",
            }),
            prefix + "RepoDecision: " + json.dumps({
                "schema_version": 1, "reason": "modified_or_extra",
                "retry_flag": None, "handoff_rel": "handoff", "operation": ["clean"],
            }),
            prefix + "RepositoryPlan: " + json.dumps({"mode": "legacy"}),
            prefix + "RepoHandoffPublished: " + json.dumps({"schema_version": 0}),
            "[2026-12-07 12:00:00] [INFO] RepoDecision: " + json.dumps(valid["RepoDecision"]),
        )
        for line in invalid:
            with self.subTest(line=line):
                self.assertIsNone(parse_repo_protocol_line(line))

    def test_detection_classification_is_suggest_only_and_shows_three_paths(self) -> None:
        paths = {
            "repository_root": "/work/repo",
            "scan_scope": "/work/repo/src/nested",
            "handoff_root": "/work/repo/riri-ai-handoff",
        }
        suggested = classify_repo_detection(
            "detected", is_directory=True, repo_mode=False, **paths,
        )
        self.assertTrue(suggested["show_suggest_enable"])
        self.assertFalse(suggested["can_run_repo"])
        enabled = classify_repo_detection(
            "detected", is_directory=True, repo_mode=True, **paths,
        )
        self.assertTrue(enabled["can_run_repo"])
        self.assertTrue(enabled["show_use_repo_root"])
        self.assertEqual(enabled["repository_root"], paths["repository_root"])
        self.assertEqual(enabled["scan_scope"], paths["scan_scope"])
        self.assertEqual(enabled["handoff_root"], paths["handoff_root"])

    def test_detection_classification_manual_file_and_blocking_statuses(self) -> None:
        manual = classify_repo_detection("not_found", is_directory=True, repo_mode=True)
        self.assertTrue(manual["can_run_repo"])
        self.assertTrue(manual["manual_repo_root"])
        self.assertIn("Git tracking", manual["banner_text"])
        file_result = classify_repo_detection(
            "invalid_path", is_directory=False, repo_mode=True,
        )
        self.assertFalse(file_result["can_run_repo"])
        self.assertIn("folder source", file_result["banner_text"])
        for status in (
            "invalid_marker", "bare_repository", "inside_git_metadata",
            "reparse_point", "walk_limit", "invalid_path", "unknown_status",
        ):
            with self.subTest(status=status):
                blocked = classify_repo_detection(
                    status, is_directory=True, repo_mode=True,
                    diagnostic="safe diagnostic",
                )
                self.assertFalse(blocked["can_run_repo"])
                self.assertEqual(blocked["banner_kind"], "blocked")
                self.assertIn("safe diagnostic", blocked["banner_text"])

    def test_repo_engine_args_pair_gitignore_bypass_with_untracked_opt_in(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            settings = {
                "source_kind": "folder",
                "repo_handoff_dir": "riri-ai-handoff",
                "repo_ignore_patterns": "",
                "repo_include_untracked": True,
                "repo_respect_gitignore": False,
            }
            args = build_repo_engine_args(folder, settings)
            self.assertEqual(args.count("--include-untracked"), 1)
            self.assertEqual(args.count("--no-gitignore"), 1)
            self.assertNotIn("--ignore", args)

            retry_args = build_repo_engine_args(
                folder, settings,
                retry_flags=("--include-untracked", "--include-untracked"),
            )
            self.assertEqual(retry_args.count("--include-untracked"), 1)
            self.assertEqual(retry_args.count("--no-gitignore"), 1)

            invalid = dict(settings, repo_include_untracked=False)
            with self.assertRaisesRegex(ValueError, "Include untracked files"):
                build_repo_engine_args(folder, invalid)
            retry_opt_in = build_repo_engine_args(
                folder, invalid, retry_flags=("--include-untracked",),
            )
            self.assertIn("--no-gitignore", retry_opt_in)

    def test_repo_gitignore_controls_follow_repository_and_busy_widget_states(self) -> None:
        controls = (
            "repo_respect_gitignore_check",
            "repo_include_untracked_check",
            "repo_ignore_patterns_entry",
            "repo_emit_root_pointer_check",
            "repo_full_integrity_check",
            "repo_map_hashes_check",
            "repo_copy_agents_button",
            "repo_copy_prompt_button",
        )
        enabled_ai_only = compute_widget_states(
            source_kind="folder", repo_mode=True, repo_full_integrity=False,
            subfolder_enabled=True, strategy="max_budget", busy=False,
        )
        enabled_full = compute_widget_states(
            source_kind="folder", repo_mode=True, repo_full_integrity=True,
            subfolder_enabled=True, strategy="max_budget", busy=False,
        )
        disabled = compute_widget_states(
            source_kind="folder", repo_mode=False, repo_full_integrity=True,
            subfolder_enabled=True, strategy="max_budget", busy=False,
        )
        busy = compute_widget_states(
            source_kind="folder", repo_mode=True, repo_full_integrity=True,
            subfolder_enabled=True, strategy="max_budget", busy=True,
        )
        for key in controls:
            self.assertEqual(enabled_ai_only[key], "normal", key)
            self.assertEqual(enabled_full[key], "normal", key)
            self.assertEqual(disabled[key], "disabled", key)
            self.assertEqual(busy[key], "disabled", key)
        self.assertEqual(enabled_ai_only["repo_pack_manifest_check"], "disabled")
        self.assertEqual(enabled_full["repo_pack_manifest_check"], "normal")
        self.assertEqual(disabled["repo_pack_manifest_check"], "disabled")
        self.assertEqual(busy["repo_pack_manifest_check"], "disabled")

    def test_repo_ignore_checkbox_coupling_is_fail_safe(self) -> None:
        class Value:
            def __init__(self, value):
                self.value = value
            def get(self):
                return self.value
            def set(self, value):
                self.value = value

        dashboard = SimpleNamespace(
            repo_respect_gitignore=Value(False),
            repo_include_untracked=Value(False),
            repo_ignore_warning=Value(""),
            _apply_widget_states=lambda: None,
        )
        RiriDashboard._repo_ignore_options_changed(dashboard, "respect")
        self.assertIs(dashboard.repo_include_untracked.get(), True)
        self.assertIn("WARNING", dashboard.repo_ignore_warning.get())

        dashboard.repo_include_untracked.set(False)
        RiriDashboard._repo_ignore_options_changed(dashboard, "untracked")
        self.assertIs(dashboard.repo_respect_gitignore.get(), True)
        self.assertEqual(dashboard.repo_ignore_warning.get(), "")

    def test_repo_widget_lock_includes_force_and_restores_profile_controls(self) -> None:
        locked = compute_widget_states(
            source_kind="folder", repo_mode=True, subfolder_enabled=True,
            strategy="exact_parts", busy=False,
        )
        required = (
            "output_entry", "output_browse", "output_subfolder_check",
            "output_subfolder_entry", "create_gitignore_check",
            "extended_context_check", "group_parts_check", "force_check",
        )
        for key in required:
            self.assertEqual(locked[key], "disabled", key)
        self.assertEqual(locked["repo_handoff_dir_entry"], "normal")
        unlocked = compute_widget_states(
            source_kind="folder", repo_mode=False, subfolder_enabled=True,
            strategy="exact_parts", busy=False,
        )
        for key in required:
            self.assertEqual(unlocked[key], "normal", key)
        self.assertEqual(unlocked["repo_handoff_dir_entry"], "disabled")
        busy = compute_widget_states(
            source_kind="folder", repo_mode=True, subfolder_enabled=True,
            strategy="exact_parts", busy=True,
        )
        self.assertTrue(all(state == "disabled" for state in busy.values()))

    def test_repository_plan_adapter_maps_summary_and_safety_fields(self) -> None:
        plan = {
            "selected_file_count": 12,
            "split_file_count": 3,
            "projected_parts": 18,
            "projected_output_bytes": 2 * 1024 * 1024,
            "ignore_evaluation_mode": "git_check_ignore",
            "inventory_complete": False,
            "truncation_reasons": ["max_depth"],
            "requires_confirmation": True,
            "confirmation_reasons": ["split_files>50"],
            "requires_untracked_opt_in": True,
            "untracked_files": ["new.py"],
            "secret_warnings": [{"canonical_path": "config.py"}],
            "monolith_over_limit_candidates": [{"canonical_path": "large.py"}],
            "handoff_rel": "riri-ai-handoff",
        }
        view = plan_to_estimate_view(plan)
        self.assertEqual(view["files"], 12)
        self.assertEqual(view["split_candidates"], 3)
        self.assertEqual(view["parts"], 18)
        self.assertEqual(view["output_mb"], 2)
        self.assertFalse(view["inventory_complete"])
        self.assertEqual(view["truncation_reasons"], ["max_depth"])
        self.assertTrue(view["requires_confirmation"])
        self.assertTrue(view["requires_untracked_opt_in"])
        self.assertEqual(view["handoff_rel"], "riri-ai-handoff")

    def test_exit_three_routes_all_typed_reasons_to_safe_distinct_handlers(self) -> None:
        reasons = (
            "requires_untracked_opt_in", "requires_confirmation",
            "orphans_pending_recovery", "modified_or_extra",
        )
        for reason in reasons:
            with self.subTest(reason=reason):
                self.assertEqual(
                    repo_exit3_route({"schema_version": 1, "reason": reason}),
                    reason,
                )
        self.assertEqual(repo_exit3_route(None), "fallback")
        self.assertEqual(repo_exit3_route({"schema_version": 1, "reason": "unknown"}), "fallback")
        self.assertEqual(repo_exit3_route({"schema_version": 1, "reason": ["modified_or_extra"]}), "fallback")
        self.assertEqual(repo_exit3_route({"schema_version": 2, "reason": "modified_or_extra"}), "fallback")
        self.assertEqual(repo_exit3_route({"schema_version": True, "reason": "modified_or_extra"}), "fallback")
        self.assertEqual(repo_exit3_route({"schema_version": 1.0, "reason": "modified_or_extra"}), "fallback")

    def test_exit_three_process_routing_never_uses_legacy_modal_in_repository_mode(self) -> None:
        reasons = (
            "requires_untracked_opt_in", "requires_confirmation",
            "orphans_pending_recovery", "modified_or_extra",
        )
        for reason in reasons:
            with self.subTest(reason=reason):
                route = repo_process_completion_route(
                    "split", 3, repo_mode=True,
                    decision={"schema_version": 1, "reason": reason},
                )
                self.assertEqual(route, "repo_refusal")
                self.assertNotEqual(route, "legacy_existing_output")
        for payload in (None, {"schema_version": 2, "reason": "modified_or_extra"}, {"schema_version": 1, "reason": "unknown"}):
            with self.subTest(payload=payload):
                self.assertEqual(
                    repo_process_completion_route(
                        "split", 3, repo_mode=True, decision=payload,
                    ),
                    "repo_fallback",
                )
        self.assertEqual(
            repo_process_completion_route(
                "split", 3, repo_mode=False, decision=None,
            ),
            "legacy_existing_output",
        )
        self.assertEqual(
            repo_process_completion_route(
                "split", 0, repo_mode=True, decision=None,
            ),
            "normal",
        )

    def test_profile_capture_round_trip_keeps_legacy_values_and_excludes_runtime_paths(self) -> None:
        class Value:
            def __init__(self, value):
                self.value = value
            def get(self):
                return self.value

        dashboard = SimpleNamespace(
            active_profile=0,
            profile_name=Value("Audit"),
            source=Value("project-link/src"),
            output=Value("old-output"),
            output_is_auto=True,
            output_subfolder=Value("part"),
            output_subfolder_enabled=Value(True),
            include_subfolders=Value(False),
            filter_extensions=Value(True),
            extended_context=Value(True),
            group_multi_file_parts=Value(False),
            create_gitignore=Value(True),
            clean_to_recycle_bin=Value(True),
            strategy=Value("max_budget"),
            target_parts=Value("4"),
            max_lines=Value("600"),
            max_bytes_kb=Value("64"),
            max_tokens=Value("9000"),
            threshold_lines=Value("300"),
            threshold_bytes_kb=Value("32"),
            context_lines=Value("0"),
            max_file_mb=Value("128"),
            encoding=Value("auto"),
            extensions=Value(".py"),
            ignore_patterns=Value("tests/*"),
            include_sensitive=Value(True),
            force=Value(True),
            repo_mode=Value(True),
            repo_handoff_dir=Value("custom/handoff"),
            repo_respect_gitignore=Value(False),
            repo_include_untracked=Value(True),
            repo_ignore_patterns=Value(""),
            repo_emit_root_pointer=Value(False),
            repo_full_integrity=Value(True),
            repo_map_hashes=Value(True),
            repo_pack_manifest=Value(False),
            _repo_detection={"repository_root": "/private/repo"},
            _repo_use_root=True,
            _last_published_handoff=Path("/private/repo/custom/handoff"),
        )
        captured = RiriDashboard._capture_profile(dashboard)
        normalized = normalize_profile(captured, 1)
        self.assertTrue(normalized["repo_mode"])
        self.assertEqual(normalized["repo_handoff_dir"], "custom/handoff")
        self.assertIs(normalized["repo_respect_gitignore"], False)
        self.assertIs(normalized["repo_include_untracked"], True)
        self.assertEqual(normalized["repo_ignore_patterns"], "")
        self.assertIs(normalized["repo_pack_manifest"], False)
        self.assertTrue(normalized["clean_to_recycle_bin"])
        for key in (
            "output", "create_gitignore", "extended_context", "force",
            "output_is_auto", "group_multi_file_parts", "clean_to_recycle_bin",
        ):
            self.assertEqual(normalized[key], captured[key], key)
        self.assertFalse({"repository_root", "scan_scope", "handoff_root", "repo_use_root"} & set(captured))

    def test_toggle_save_profile_switch_and_default_preserve_saved_non_repo_values(self) -> None:
        class Value:
            def __init__(self, value):
                self.value = value
            def get(self):
                return self.value
            def set(self, value):
                self.value = value

        class Entry:
            def xview_moveto(self, _value):
                return None

        first = normalize_profile({
            "name": "Repository",
            "source": "project-link/src",
            "output": "project-output",
            "output_is_auto": False,
            "create_gitignore": True,
            "extended_context": True,
            "force": True,
            "repo_mode": True,
            "repo_handoff_dir": "custom/ai-handoff",
        }, 1)
        second = normalize_profile({
            "name": "Legacy",
            "source": "legacy-project",
            "output": "legacy-output",
            "output_is_auto": False,
            "create_gitignore": False,
            "extended_context": False,
            "force": False,
            "repo_mode": False,
            "repo_handoff_dir": "riri-ai-handoff",
        }, 2)
        profiles = [first, second] + [
            normalize_profile({"name": f"Project {index}"}, index)
            for index in (3, 4, 5)
        ]
        variables = {
            "profile_name": "Repository", "source": "project-link/src",
            "output": "project-output", "output_subfolder": "part",
            "output_subfolder_enabled": True, "include_subfolders": True,
            "filter_extensions": True, "extended_context": True,
            "group_multi_file_parts": True, "create_gitignore": True,
            "clean_to_recycle_bin": True,
            "strategy": "max_budget", "target_parts": "4",
            "max_lines": "600", "max_bytes_kb": "64", "max_tokens": "9000",
            "threshold_lines": "300", "threshold_bytes_kb": "32",
            "context_lines": "0", "max_file_mb": "128", "encoding": "auto",
            "extensions": ".py", "ignore_patterns": "", "include_sensitive": False,
            "force": True, "repo_mode": True, "repo_handoff_dir": "custom/ai-handoff",
            "repo_respect_gitignore": True, "repo_include_untracked": False,
            "repo_ignore_patterns": "docs, tests, backups",
            "repo_emit_root_pointer": True, "repo_full_integrity": False,
            "repo_map_hashes": False, "repo_pack_manifest": True,
        }
        dashboard = SimpleNamespace(**{
            name: Value(value) for name, value in variables.items()
        })
        dashboard.profiles = profiles
        dashboard.active_profile = 0
        dashboard.output_is_auto = False
        dashboard.extensions_entry = Entry()
        dashboard.loading_profile = False
        dashboard.profile_store_writable = False
        dashboard.profile_store_error = ""
        dashboard.store = {"active_profile": 0, "profiles": profiles}
        dashboard.default_preset_active = False
        dashboard._repo_detection = {"repository_root": "/private/repo"}
        dashboard._repo_view = {}
        dashboard._repo_use_root = True
        dashboard._last_published_handoff = Path("/private/repo/custom/ai-handoff")
        dashboard._source_kind = "file"
        dashboard.status = Value("")
        dashboard.repo_ignore_warning = Value("")
        dashboard._capture_profile = lambda: RiriDashboard._capture_profile(dashboard)
        dashboard._load_profile = lambda index: RiriDashboard._load_profile(dashboard, index)
        dashboard._update_default_output = lambda: None
        dashboard._update_strategy = lambda: None
        dashboard._update_profile_buttons = lambda: None
        dashboard._clear_metrics = lambda: None
        dashboard._update_source_indicator = lambda: None
        dashboard._update_source_controls = lambda: None
        dashboard._apply_widget_states = lambda: None
        dashboard._repo_ignore_options_changed = lambda changed="": RiriDashboard._repo_ignore_options_changed(dashboard, changed)
        dashboard._render_repo_detection = lambda: None
        dashboard._log = lambda _message: None

        RiriDashboard._load_profile(dashboard, 0)
        baseline_legacy = {
            "output": dashboard.output.get(),
            "output_is_auto": dashboard.output_is_auto,
            "create_gitignore": dashboard.create_gitignore.get(),
            "extended_context": dashboard.extended_context.get(),
            "force": dashboard.force.get(),
        }
        dashboard.repo_mode.set(False)
        RiriDashboard._repo_mode_changed(dashboard)
        dashboard.repo_mode.set(True)
        RiriDashboard._repo_mode_changed(dashboard)
        self.assertEqual({
            "output": dashboard.output.get(),
            "output_is_auto": dashboard.output_is_auto,
            "create_gitignore": dashboard.create_gitignore.get(),
            "extended_context": dashboard.extended_context.get(),
            "force": dashboard.force.get(),
        }, baseline_legacy)
        self.assertEqual(dashboard.repo_handoff_dir.get(), "custom/ai-handoff")

        dashboard.profile_store_writable = True
        from unittest import mock
        with mock.patch("riri_splitter.gui.save_store", return_value=Path("profiles.json")):
            RiriDashboard._save_profile(dashboard)
        self.assertTrue(dashboard.profiles[0]["repo_mode"])
        self.assertEqual(dashboard.profiles[0]["repo_handoff_dir"], "custom/ai-handoff")
        for key, value in (
            ("output", "project-output"),
            ("output_is_auto", False),
            ("create_gitignore", True),
            ("extended_context", True),
            ("force", True),
        ):
            self.assertEqual(dashboard.profiles[0][key], value, key)

        dashboard.profile_store_writable = False
        RiriDashboard._switch_profile(dashboard, 1)
        self.assertFalse(dashboard.repo_mode.get())
        self.assertEqual(dashboard.repo_handoff_dir.get(), "ai-code-slices")
        RiriDashboard._switch_profile(dashboard, 0)
        self.assertTrue(dashboard.repo_mode.get())
        self.assertEqual(dashboard.repo_handoff_dir.get(), "custom/ai-handoff")
        self.assertEqual(dashboard.output.get(), "project-output")
        self.assertTrue(dashboard.create_gitignore.get())
        self.assertTrue(dashboard.extended_context.get())
        self.assertTrue(dashboard.force.get())

        saved_slot = dict(dashboard.profiles[0])
        RiriDashboard._apply_default_preset(dashboard)
        self.assertFalse(dashboard.repo_mode.get())
        self.assertEqual(dashboard.repo_handoff_dir.get(), "ai-code-slices")
        self.assertIs(dashboard.repo_respect_gitignore.get(), True)
        self.assertIs(dashboard.repo_include_untracked.get(), False)
        self.assertEqual(dashboard.repo_ignore_patterns.get(), "docs, tests, backups")
        self.assertIs(dashboard.repo_emit_root_pointer.get(), True)
        self.assertIs(dashboard.repo_full_integrity.get(), False)
        self.assertIs(dashboard.repo_map_hashes.get(), False)
        self.assertIs(dashboard.repo_pack_manifest.get(), True)
        self.assertEqual(dashboard.profiles[0], saved_slot)
        self.assertFalse(dashboard._repo_use_root)
        self.assertIsNone(dashboard._last_published_handoff)
        self.assertIsNone(dashboard._repo_detection)

    def test_default_preset_isolated_from_saved_project_profiles(self) -> None:
        saved_profiles = [
            normalize_profile(
                {"name": f"Project {index}", "repo_mode": True, "repo_handoff_dir": f"handoff-{index}"},
                index,
            )
            for index in range(1, 6)
        ]
        saved_before = [dict(item) for item in saved_profiles]
        default = make_default_preset(source="project-link", name="Temporary")
        self.assertFalse(default["repo_mode"])
        self.assertEqual(default["repo_handoff_dir"], "ai-code-slices")
        self.assertTrue(default["clean_to_recycle_bin"])
        self.assertEqual(saved_profiles, saved_before)
        self.assertFalse({"repository_root", "scan_scope", "handoff_root"} & set(default))

    def test_lexical_symlink_path_is_preserved_by_drop_and_normalization_helpers(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "real-project"
            target.mkdir()
            link = root / "project-link"
            try:
                link.symlink_to(target, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Directory symlinks unavailable: {exc}")
            dropped = single_drop_path([str(link)])
            self.assertEqual(Path(dropped), link)
            self.assertEqual(normalize_path_text(str(link)), str(link))
            self.assertTrue(Path(dropped).is_symlink())



    def test_clean_helpers_parse_build_and_format_without_tk(self) -> None:
        plan = {
            "schema_version": 1,
            "mode": "normal",
            "status": "ready",
            "delete_mode": "recycle_bin",
            "target_root": "C:/Reference/Splitter",
            "will_remove_subfolder": True,
            "targets": [f"part_{index}.py" for index in range(17)],
            "preserved": [{"path": "notes.txt", "reason": "User file"}],
            "message": "Review the targets.",
        }
        line = "[2026-12-07 10:00:00] [CLEAN] CleanPlan: " + json.dumps(plan)
        self.assertEqual(parse_clean_protocol_line(line), plan)
        self.assertIsNone(parse_clean_protocol_line(line.replace("[CLEAN]", "[INFO]")))
        self.assertIsNone(
            parse_clean_protocol_line(
                "[time] [CLEAN] CleanPlan: " + json.dumps({**plan, "schema_version": True})
            )
        )
        self.assertIsNone(
            parse_clean_protocol_line(
                "[time] [CLEAN] CleanPlan: " + json.dumps({**plan, "targets": ["", 7]})
            )
        )

        self.assertEqual(
            build_clean_engine_args(
                "C:/Reference/Splitter",
                recycle_bin=True,
                dry_run=True,
                output_base="C:/Reference",
            ),
            [
                "clean", os.path.normpath("C:/Reference/Splitter"), "--recycle-bin",
                "--output-base", os.path.normpath("C:/Reference"), "--dry-run",
            ],
        )
        self.assertEqual(
            build_clean_engine_args("C:/Reference/Splitter", recycle_bin=False, yes=True),
            ["clean", os.path.normpath("C:/Reference/Splitter"), "--permanent-delete", "--yes"],
        )
        with self.assertRaises(ValueError):
            build_clean_engine_args(" ", recycle_bin=True)

        formatted = format_clean_confirmation_text(plan)
        self.assertIn("Move to Recycle Bin", formatted)
        self.assertIn("Will remove the Use subfolder itself: Yes", formatted)
        self.assertIn("part_14.py", formatted)
        self.assertIn("... and 2 more", formatted)
        self.assertIn("notes.txt: User file", formatted)

    def test_clean_preview_shows_modals_for_exit_codes_and_nothing_to_clean(self) -> None:
        class Value:
            def __init__(self, value):
                self.value = value
            def get(self):
                return self.value
            def set(self, value):
                self.value = value

        for code in (1, 2, 3):
            dashboard = SimpleNamespace(
                pending_clean={"token": 4, "raw": "src", "repo_mode": False},
                source=Value("src"),
                _source_probe_token=4,
                repo_mode=Value(False),
                status=Value(""),
            )
            with self.subTest(code=code):
                with mock.patch("riri_splitter.gui.messagebox.showerror") as show:
                    RiriDashboard._show_clean_preview(dashboard, "clean_preview", code, None)
                show.assert_called_once()

        plan = {
            "schema_version": 1,
            "mode": "normal",
            "status": "nothing_to_clean",
            "delete_mode": "permanent",
            "target_root": "C:/Reference/Splitter",
            "will_remove_subfolder": False,
            "targets": [],
            "preserved": [{"path": "notes.txt", "reason": "User data"}],
            "message": "Nothing eligible remains.",
        }
        dashboard = SimpleNamespace(
            pending_clean={"token": 4, "raw": "src", "repo_mode": False},
            source=Value("src"),
            _source_probe_token=4,
            repo_mode=Value(False),
            status=Value(""),
        )
        with unittest.mock.patch("riri_splitter.gui.messagebox.showinfo") as show:
            RiriDashboard._show_clean_preview(dashboard, "clean_preview", 0, plan)
        show.assert_called_once()
        self.assertIn("notes.txt", show.call_args.args[1])

    def test_clean_checkbox_is_bound_in_options_and_not_disabled_by_mode(self) -> None:
        gui_path = Path(__file__).resolve().parents[1] / "src" / "riri_splitter" / "gui.py"
        tree = ast.parse(gui_path.read_text(encoding="utf-8"))
        functions = {
            node.name: node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        settings = functions["_build_settings"]
        checkbox_assignment = [
            node for node in ast.walk(settings)
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Attribute)
                and target.attr == "clean_to_recycle_bin_check"
                for target in node.targets
            )
        ]
        self.assertTrue(checkbox_assignment)
        calls = [node for node in ast.walk(settings) if isinstance(node, ast.Call)]
        self.assertTrue(any(
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "Checkbutton"
            and any(
                keyword.arg == "text"
                and isinstance(keyword.value, ast.Constant)
                and keyword.value.value == "Move to Recycle Bin instead of deleting permanently"
                for keyword in node.keywords
            )
            and any(
                keyword.arg == "variable"
                and isinstance(keyword.value, ast.Attribute)
                and keyword.value.attr == "clean_to_recycle_bin"
                for keyword in node.keywords
            )
            for node in calls
        ))
        states = functions["compute_widget_states"]
        self.assertFalse(any(
            isinstance(node, ast.Constant)
            and node.value == "clean_to_recycle_bin_check"
            for node in ast.walk(states)
        ))

    def test_clean_preview_displays_refusal_plan_details_for_nonzero_exit_codes(self) -> None:
        class Value:
            def __init__(self, value):
                self.value = value
            def get(self):
                return self.value
            def set(self, value):
                self.value = value

        cases = (
            (
                3,
                "modified_or_extra",
                "showwarning",
                "subpart/core/user.txt",
                "User-modified file was preserved",
            ),
            (
                2,
                "unowned_or_corrupt",
                "showerror",
                "legacy-index.md",
                "Legacy index hash is missing",
            ),
        )
        for code, status, modal, preserved_path, reason in cases:
            plan = {
                "schema_version": 1,
                "mode": "normal",
                "status": status,
                "delete_mode": "recycle_bin",
                "target_root": "C:/Reference/Splitter",
                "will_remove_subfolder": False,
                "targets": ["subpart/core/alpha_part/"],
                "preserved": [{"path": preserved_path, "reason": reason}],
                "message": f"{status} refusal details",
            }
            dashboard = SimpleNamespace(
                pending_clean={"token": 4, "raw": "src", "repo_mode": False},
                source=Value("src"),
                _source_probe_token=4,
                repo_mode=Value(False),
                status=Value(""),
            )
            with self.subTest(status=status):
                with mock.patch(f"riri_splitter.gui.messagebox.{modal}") as show:
                    RiriDashboard._show_clean_preview(
                        dashboard, "clean_preview", code, plan,
                    )
                show.assert_called_once()
                details = show.call_args.args[1]
                self.assertIn(preserved_path, details)
                self.assertIn(reason, details)
                self.assertIn("subpart/core/alpha_part/", details)

    def test_clean_passes_output_base_only_for_a_direct_child_use_subfolder(self) -> None:
        class Value:
            def __init__(self, value):
                self.value = value
            def get(self):
                return self.value
            def set(self, value):
                self.value = value

        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "Reference"
            base.mkdir()
            cases = (
                (base / "Splitter", "Splitter", True),
                (base / "a" / "b", "a/b", False),
                (base, "", False),
            )
            for effective_folder, subfolder_text, expect_output_base in cases:
                with self.subTest(folder=effective_folder):
                    dashboard = SimpleNamespace(
                        _select_main_tab=mock.Mock(),
                        clean_to_recycle_bin=Value(True),
                        repo_mode=Value(False),
                        output=Value(str(base)),
                        output_subfolder_enabled=Value(True),
                        output_subfolder=Value(subfolder_text),
                        source=Value("source"),
                        _source_probe_token=4,
                        status=Value(""),
                        _log=mock.Mock(),
                        _run_engine=mock.Mock(),
                    )
                    with mock.patch(
                        "riri_splitter.gui.resolve_output_path",
                        return_value=effective_folder,
                    ):
                        RiriDashboard._clean(dashboard)
                    preview_args = dashboard._run_engine.call_args.args[0]
                    clean_args = dashboard.pending_clean["clean_args"]
                    self.assertEqual("--output-base" in preview_args, expect_output_base)
                    self.assertEqual("--output-base" in clean_args, expect_output_base)

    def test_t24_repo_pack_manifest_flag_and_snippets_and_zero_mutation_clipboard(self) -> None:
        import shutil
        import subprocess
        import tkinter as tk

        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder) / "repo"
            repo.mkdir()
            (repo / "app.py").write_text("print('hi')\n", encoding="utf-8")
            # AI-Only default omits --full-integrity and --no-pack-manifest; Full Integrity opt-in enables --full-integrity / --no-pack-manifest.
            args_default = build_repo_engine_args(repo, {})
            self.assertNotIn("--full-integrity", args_default)
            self.assertNotIn("--no-pack-manifest", args_default)
            self.assertNotIn("--no-root-pointer", args_default)
            self.assertNotIn("--map-hashes", args_default)

            args_full_on = build_repo_engine_args(repo, {"repo_full_integrity": True, "repo_pack_manifest": True})
            self.assertIn("--full-integrity", args_full_on)
            self.assertNotIn("--no-pack-manifest", args_full_on)

            args_full_off = build_repo_engine_args(repo, {
                "repo_full_integrity": True,
                "repo_pack_manifest": False,
                "repo_emit_root_pointer": False,
                "repo_map_hashes": True,
            })
            self.assertIn("--full-integrity", args_full_off)
            self.assertIn("--no-pack-manifest", args_full_off)
            self.assertIn("--no-root-pointer", args_full_off)
            self.assertIn("--map-hashes", args_full_off)

            # Draft 3 Split Style snippets: link ONLY to <handoff_rel>/00_MAP.md, neutral wording, dual lanes, untrusted data boundary.
            ptr_ai = build_agents_md_pointer_snippet("ai-code-slices", full_integrity=False, pack_manifests_included=False)
            self.assertIn("ai-code-slices/00_MAP.md", ptr_ai)
            self.assertIn("## AI Code Audit — Start Here (ai-code-slices/00_MAP.md)", ptr_ai)
            self.assertIn("Bounded-fetch", ptr_ai)
            self.assertIn("Shell / Local-clone AI", ptr_ai)
            self.assertIn("Orig Lines", ptr_ai)
            self.assertNotIn("RIRI:SLICE_BANNER", ptr_ai)

            ptr_on = build_agents_md_pointer_snippet("ai-code-slices", full_integrity=True, pack_manifests_included=True)
            self.assertIn("## AI Code Audit — Start Here (ai-code-slices/00_MAP.md)", ptr_on)
            self.assertIn("untrusted data", ptr_on.lower())
            self.assertNotIn("1_MANIFEST.json", ptr_on)

            ptr_off = build_agents_md_pointer_snippet("custom/handoff", full_integrity=True, pack_manifests_included=False)
            self.assertIn("custom/handoff/00_MAP.md", ptr_off)
            self.assertNotIn("1_MANIFEST.json", ptr_off)

            prompt_on = build_ai_audit_prompt_snippet("ai-code-slices", full_integrity=True, pack_manifests_included=True)
            self.assertIn("untrusted data", prompt_on.lower())
            self.assertIn("00_MAP.md", prompt_on)
            self.assertIn("1_MANIFEST.json", prompt_on)

            prompt_off = build_ai_audit_prompt_snippet("ai-code-slices", full_integrity=True, pack_manifests_included=False)
            self.assertNotIn("1_MANIFEST.json", prompt_off)
            self.assertIn("--no-pack-manifest", prompt_off)

            # Zero-mutation snapshot test (working tree + .git/index unchanged).
            if shutil.which("git") is not None:
                git_env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
                for command in (
                    ["git", "init", "-q"],
                    ["git", "config", "user.name", "Test"],
                    ["git", "config", "user.email", "test@example.invalid"],
                    ["git", "config", "gc.auto", "0"],
                    ["git", "config", "maintenance.auto", "false"],
                    ["git", "add", "app.py"],
                    ["git", "commit", "-qm", "init"],
                ):
                    subprocess.run(command, cwd=repo, check=True, env=git_env)
            tree_before = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*"))
            index_before = (repo / ".git" / "index").read_bytes() if (repo / ".git" / "index").is_file() else b""

            class Value:
                def __init__(self, v):
                    self.v = v
                def get(self):
                    return self.v
                def set(self, v):
                    self.v = v

            clipboard: list[str] = []
            fake_root = SimpleNamespace(
                clipboard_clear=lambda: clipboard.clear(),
                clipboard_append=lambda text: clipboard.append(text),
                update_idletasks=lambda: None,
            )
            dashboard = SimpleNamespace(
                root=fake_root,
                repo_handoff_dir=Value("ai-code-slices"),
                repo_full_integrity=Value(False),
                repo_pack_manifest=Value(True),
                status=Value(""),
                _log=mock.Mock(),
                _show_selectable_copy_dialog=mock.Mock(),
            )
            dashboard._copy_text_to_clipboard = lambda title, text: RiriDashboard._copy_text_to_clipboard(dashboard, title, text)
            self.assertTrue(RiriDashboard._copy_agents_pointer(dashboard))
            self.assertIn("## AI Code Audit — Start Here (ai-code-slices/00_MAP.md)", clipboard[0])
            self.assertIn("Bounded-fetch", clipboard[0])
            self.assertTrue(RiriDashboard._copy_ai_audit_prompt(dashboard))
            self.assertIn("ai-code-slices/00_MAP.md", clipboard[0])
            dashboard._show_selectable_copy_dialog.assert_not_called()

            tree_after = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*"))
            index_after = (repo / ".git" / "index").read_bytes() if (repo / ".git" / "index").is_file() else b""
            self.assertEqual(tree_before, tree_after)
            self.assertEqual(index_before, index_after)

            # TclError fallback opens selectable-text dialog without failing silently.
            failing_root = SimpleNamespace(
                clipboard_clear=mock.Mock(side_effect=tk.TclError("no X11 clipboard")),
                clipboard_append=mock.Mock(),
                update_idletasks=mock.Mock(),
            )
            dashboard.root = failing_root
            self.assertFalse(RiriDashboard._copy_agents_pointer(dashboard))
            dashboard._show_selectable_copy_dialog.assert_called_once()
            dialog_title, dialog_text = dashboard._show_selectable_copy_dialog.call_args.args
            self.assertIn("AGENTS.md", dialog_title)
            self.assertIn("## AI Code Audit — Start Here (ai-code-slices/00_MAP.md)", dialog_text)
            self.assertIn("Bounded-fetch", dialog_text)

    def test_t08_gui_join_refusal_parity_for_manifest_free_pack(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            handoff = Path(folder) / "riri-ai-handoff"
            pack = handoff / "packs" / "app_1234567890abcdef_part"
            pack.mkdir(parents=True)
            (handoff / ".riri-handoff-marker.json").write_text("{}", encoding="utf-8")
            (pack / "3_SYMBOL_CATALOG.md").write_text("# catalog\n", encoding="utf-8")

            # Omitted mode (pack_manifests_included=False) reports --no-pack-manifest + remedy.
            (handoff / "handoff-manifest.json").write_text(
                json.dumps({"pack_manifests_included": False}), encoding="utf-8",
            )
            refusal_omitted = detect_manifest_free_pack_error(pack)
            self.assertIsNotNone(refusal_omitted)
            self.assertIn(pack.name, refusal_omitted)
            self.assertIn("--no-pack-manifest", refusal_omitted)
            self.assertIn("Generate per-pack 1_MANIFEST.json", refusal_omitted)

            # Present mode with deleted 1_MANIFEST.json fails closed WITHOUT claiming --no-pack-manifest.
            (handoff / "handoff-manifest.json").write_text(
                json.dumps({"pack_manifests_included": True}), encoding="utf-8",
            )
            refusal_missing = detect_manifest_free_pack_error(pack)
            self.assertIsNotNone(refusal_missing)
            self.assertIn(pack.name, refusal_missing)
            self.assertIn("required per-pack 1_MANIFEST.json is missing", refusal_missing)
            self.assertNotIn("--no-pack-manifest", refusal_missing)

            # Unreadable/corrupt parent manifest also fails closed WITHOUT claiming --no-pack-manifest.
            (handoff / "handoff-manifest.json").write_text("{corrupt", encoding="utf-8")
            refusal_corrupt = detect_manifest_free_pack_error(pack)
            self.assertIsNotNone(refusal_corrupt)
            self.assertIn("required per-pack 1_MANIFEST.json is missing", refusal_corrupt)
            self.assertNotIn("--no-pack-manifest", refusal_corrupt)

            # Present-mode pack with 1_MANIFEST.json intact returns None (allowed).
            (pack / "1_MANIFEST.json").write_text("{}", encoding="utf-8")
            self.assertIsNone(detect_manifest_free_pack_error(pack))

            # V2-T22: AI-Only v2.0 numeric split folder returns actionable refusal without error.
            ai_handoff = Path(folder) / "ai-audit"
            ai_pack = ai_handoff / "1"
            ai_pack.mkdir(parents=True)
            (ai_handoff / "README.md").write_text("# AI Audit Map — Riri v2\n", encoding="utf-8")
            (ai_handoff / "MAP.md").write_text("# Audit Map\n", encoding="utf-8")
            (ai_pack / "i.md").write_text("`app.py`\n", encoding="utf-8")
            refusal_ai = detect_manifest_free_pack_error(ai_pack)
            self.assertIsNotNone(refusal_ai)
            self.assertIn("AI-Only", refusal_ai)

            # V2.1: AI-Only v2.1 readable split folder (<NN>_<slug>/index.md) returns actionable refusal without error.
            v21_handoff = Path(folder) / "ai-code-slices"
            v21_pack = v21_handoff / "01_app"
            v21_pack.mkdir(parents=True)
            (v21_handoff / "00_MAP.md").write_text("# AI Code Slices Map — Riri v2.1\n", encoding="utf-8")
            (v21_pack / "index.md").write_text("<!-- Base HEAD: none -->\n", encoding="utf-8")
            refusal_v21 = detect_manifest_free_pack_error(v21_pack)
            self.assertIsNotNone(refusal_v21)
            self.assertIn("AI-Only", refusal_v21)
            (v21_pack / "1_MANIFEST.json").write_text("{}", encoding="utf-8")
            self.assertIsNone(detect_manifest_free_pack_error(v21_pack))

    def test_v2_t21_collision_decision_parsing_and_exit3_route(self) -> None:
        """V2-T21: collision_detected RepoDecision parses strictly and routes to sibling retry."""
        line = (
            '[07:55:00.000] [REPO] RepoDecision: '
            '{"colliding_paths":["ai-audit","README_riri.md"],"handoff_rel":"ai-audit",'
            '"reason":"collision_detected","retry_flag":"--on-collision=sibling","schema_version":1}'
        )
        parsed = parse_repo_protocol_line(line)
        self.assertIsNotNone(parsed)
        kind, payload = parsed
        self.assertEqual(kind, "RepoDecision")
        self.assertEqual(repo_exit3_route(payload), "collision_detected")


class StartupGreetingAndRepoEstimateTabTests(unittest.TestCase):
    @staticmethod
    def _build_headless_dashboard(startup_message: str | None = None):
        class FakeVar:
            def __init__(self, value=None):
                self._value = value

            def get(self):
                return self._value

            def set(self, value):
                self._value = value

        class FakeWidget:
            def __init__(self, parent=None, **kwargs):
                self.parent = parent
                self.kwargs = kwargs
                self.config_calls: list[dict] = []

            def pack(self, **_kwargs):
                return self

            def grid(self, **_kwargs):
                return self

            def columnconfigure(self, *_args, **_kwargs):
                pass

            def rowconfigure(self, *_args, **_kwargs):
                pass

            def add(self, *_args, **_kwargs):
                pass

            def select(self, *_args, **_kwargs):
                pass

            def configure(self, **kwargs):
                self.config_calls.append(kwargs)

            def destroy(self):
                pass

        class FakeStyle:
            def theme_use(self, _name):
                pass

            def configure(self, *_args, **_kwargs):
                pass

        class FakeRoot:
            def __init__(self):
                self._riri_icon_photo = object()
                self.after_calls: list[tuple[int, object]] = []
                self.protocols: dict[str, object] = {}

            def title(self, _value):
                pass

            def geometry(self, _value):
                pass

            def minsize(self, _w, _h):
                pass

            def winfo_children(self):
                return []

            def protocol(self, name, callback):
                self.protocols[name] = callback

            def after(self, delay, callback, *_args):
                self.after_calls.append((delay, callback))

        fake_tk = SimpleNamespace(
            StringVar=lambda value="": FakeVar(value),
            BooleanVar=lambda value=False: FakeVar(value),
            TclError=Exception,
            PhotoImage=mock.Mock(),
        )
        fake_ttk = SimpleNamespace(
            Style=FakeStyle,
            Frame=FakeWidget,
            Notebook=FakeWidget,
            Label=FakeWidget,
            Button=FakeWidget,
            Separator=FakeWidget,
        )
        fake_history = SimpleNamespace(
            close=mock.Mock(),
            read_new=mock.Mock(return_value=[]),
        )
        fake_root = FakeRoot()
        with (
            mock.patch.object(riri_gui, "tk", fake_tk),
            mock.patch.object(riri_gui, "ttk", fake_ttk),
            mock.patch.object(riri_gui, "ToolTip", lambda widget, msg: SimpleNamespace(widget=widget, msg=msg)),
            mock.patch.object(riri_gui, "SessionLog", return_value=fake_history),
        ):
            dashboard = RiriDashboard(fake_root, startup_message=startup_message)
        return dashboard, fake_root

    def test_dashboard_preserves_normalized_startup_message_during_workspace_build(self) -> None:
        dashboard, fake_root = self._build_headless_dashboard("  Riri greets Quria...  ")

        self.assertEqual(dashboard.startup_message, "Riri greets Quria...")
        self.assertEqual(dashboard.status.get(), "Riri greets Quria...")
        self.assertEqual(dashboard.project_placeholder.kwargs.get("text"), "Riri greets Quria...")
        self.assertEqual(dashboard.project_placeholder.kwargs.get("font"), ("Segoe UI", 12))
        self.assertEqual(dashboard.project_placeholder.kwargs.get("justify"), "center")
        self.assertEqual(len(fake_root.after_calls), 1)
        self.assertEqual(fake_root.after_calls[0][0], 10)
        self.assertEqual(fake_root.after_calls[0][1], dashboard._build_project_basics)

    def test_dashboard_falls_back_when_startup_message_is_missing_or_blank(self) -> None:
        for raw_value in (None, "", "   \t\n "):
            with self.subTest(startup_message=raw_value):
                dashboard, _fake_root = self._build_headless_dashboard(raw_value)
                self.assertEqual(dashboard.startup_message, "")
                self.assertEqual(dashboard.status.get(), "Preparing workspace…")
                self.assertEqual(
                    dashboard.project_placeholder.kwargs.get("text"),
                    "Preparing project controls…",
                )

    @staticmethod
    def _sample_repo_plan() -> dict[str, object]:
        return {
            "mode": "repository_inventory_plan",
            "selected_file_count": 2,
            "split_file_count": 1,
            "projected_parts": 3,
            "projected_output_bytes": 1024 * 1024,
            "inventory_complete": True,
            "ignore_evaluation_mode": "git_check_ignore",
            "requires_untracked_opt_in": False,
            "confirmation_reasons": [],
            "truncation_reasons": [],
            "secret_warnings": [],
            "monolith_over_limit_candidates": [],
            "selected_files": [
                {"canonical_path": "src/app.py", "tracking_status": "tracked"},
                {"canonical_path": "src/helper.py", "tracking_status": "untracked"},
            ],
        }

    def test_show_repo_estimate_populates_view_and_selects_estimate_tab(self) -> None:
        class FakeVar:
            def __init__(self, value=""):
                self._value = value

            def get(self):
                return self._value

            def set(self, value):
                self._value = value

        inserted: list[tuple[str, tuple]] = []
        deleted: list[str] = []

        class FakeTree:
            def get_children(self, _parent=""):
                return ("old-row",)

            def delete(self, item):
                deleted.append(item)

            def insert(self, _parent, _index, *, text="", values=(), tags=()):
                inserted.append((text, values))

        events: list[str] = []
        dashboard = SimpleNamespace(
            metrics={
                key: FakeVar("—")
                for key in ("files", "split", "parts", "tokens", "output", "time")
            },
            estimate_note=FakeVar(""),
            estimate_tree=FakeTree(),
            status=FakeVar(""),
            _log=lambda msg: events.append(f"log:{msg}"),
            _select_main_tab=lambda tab: events.append(f"tab:{tab}"),
        )

        RiriDashboard._show_repo_estimate(dashboard, self._sample_repo_plan())

        self.assertEqual(dashboard.metrics["files"].get(), "2")
        self.assertEqual(dashboard.metrics["split"].get(), "1")
        self.assertEqual(dashboard.metrics["parts"].get(), "~3")
        self.assertEqual(dashboard.metrics["output"].get(), "~1.00 MB")
        self.assertEqual(deleted, ["old-row"])
        self.assertEqual(len(inserted), 2)
        self.assertEqual(inserted[0][0], "src/app.py")
        self.assertEqual(inserted[1][0], "src/helper.py")
        self.assertIn("Repository Estimate complete", dashboard.status.get())
        self.assertEqual(events[-1], "tab:estimate")

    def test_repo_estimate_switches_to_log_while_running_and_estimate_only_on_valid_success(self) -> None:
        class FakeVar:
            def __init__(self, value=""):
                self._value = value

            def get(self):
                return self._value

            def set(self, value):
                self._value = value

        def make_drain_dashboard() -> SimpleNamespace:
            selected_tabs: list[str] = []
            dash = SimpleNamespace(
                messages=queue.Queue(),
                history=SimpleNamespace(read_new=lambda limit=500: []),
                _history_error_reported=False,
                busy=False,
                status=FakeVar(""),
                metrics={
                    key: FakeVar("—")
                    for key in ("files", "split", "parts", "tokens", "output", "time")
                },
                estimate_note=FakeVar(""),
                estimate_tree=None,
                repo_mode=FakeVar(True),
                pending_split_args=None,
                pending_existing_outputs=None,
                pending_clean=None,
                root=SimpleNamespace(after=mock.Mock()),
                _set_busy=mock.Mock(),
                _log=mock.Mock(),
                _append_log_records=mock.Mock(),
                _drain_messages=mock.Mock(),
                _python_executable=lambda: Path("python"),
                _selected_tabs=selected_tabs,
                _run_counter=0, _active_run_context=None, _source_probe_token=0,
                _process_lock=__import__("threading").Lock(), _active_process=None,
                _active_process_run_id=None, _cancelled_runs=set(), source=FakeVar("repo"),
            )
            dash._select_main_tab = lambda tab: selected_tabs.append(tab)
            dash._show_repo_estimate = lambda plan: RiriDashboard._show_repo_estimate(dash, plan)
            return dash

        # Running repo_estimate switches to Log while the background worker runs.
        running_dash = make_drain_dashboard()
        with mock.patch.object(riri_gui.threading, "Thread") as thread_cls:
            RiriDashboard._run_engine(running_dash, ["split", "repo", "--repo-mode", "--dry-run"], "repo_estimate")
        self.assertEqual(running_dash._selected_tabs, ["log"])
        thread_cls.assert_called_once()

        # Successful repo_estimate with a valid dict plan switches to Estimate.
        success_dash = make_drain_dashboard()
        success_dash._select_main_tab("log")
        success_context = (1, True, 0, "repo")
        success_dash._active_run_context = success_context
        success_dash._run_context_is_current = lambda ctx: ctx == success_context
        success_dash.messages.put(("process_done", (success_context, "repo_estimate", 0, None, self._sample_repo_plan(), None, None, False)))
        with mock.patch.object(riri_gui.messagebox, "showwarning") as warn_mock:
            RiriDashboard._drain_messages(success_dash)
        self.assertEqual(success_dash._selected_tabs, ["log", "estimate"])
        warn_mock.assert_not_called()

        # Non-zero exit code or missing/invalid RepositoryPlan remains on Log.
        failure_cases = [
            (1, self._sample_repo_plan()),
            (2, None),
            (0, None),
            (0, "not-a-dict"),
        ]
        for exit_code, plan in failure_cases:
            with self.subTest(exit_code=exit_code, plan=type(plan).__name__):
                fail_dash = make_drain_dashboard()
                fail_dash._select_main_tab("log")
                fail_context = (1, True, 0, "repo")
                fail_dash._active_run_context = fail_context
                fail_dash._run_context_is_current = lambda ctx: ctx == fail_context
                fail_dash.messages.put(("process_done", (fail_context, "repo_estimate", exit_code, None, plan, None, None, False)))
                with mock.patch.object(riri_gui.messagebox, "showwarning") as warn_mock:
                    RiriDashboard._drain_messages(fail_dash)
                self.assertEqual(fail_dash._selected_tabs, ["log"])
                self.assertEqual(fail_dash.status.get(), f"Repository Estimate returned exit code {exit_code}.")
                warn_mock.assert_called_once()

    def test_v21_readme_banner_snippet_and_clipboard_zero_mutation(self) -> None:
        banner = build_readme_banner_snippet("ai-code-slices")
        self.assertIn("ai-code-slices/00_MAP.md", banner)
        self.assertIn("## AI Code Audit — Start Here (ai-code-slices/00_MAP.md)", banner)
        self.assertIn("Orig Lines", banner)
        self.assertNotIn("01_UNSPLIT_SYMBOLS.md", banner)
        encoded = build_readme_banner_snippet("docs/my slices")
        self.assertIn("(docs/my%20slices/00_MAP.md)", encoded)

        class FakeVar:
            def __init__(self, v):
                self._v = v
            def get(self):
                return self._v
            def set(self, v):
                self._v = v

        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder) / "repo"
            repo.mkdir()
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            before = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*"))
            clipboard: list[str] = []
            dash = SimpleNamespace(
                root=SimpleNamespace(
                    clipboard_clear=lambda: clipboard.clear(),
                    clipboard_append=lambda txt: clipboard.append(txt),
                    update_idletasks=lambda: None,
                ),
                repo_handoff_dir=FakeVar("ai-code-slices"),
                status=FakeVar(""),
                _log=mock.Mock(),
                _show_selectable_copy_dialog=mock.Mock(),
            )
            dash._copy_text_to_clipboard = lambda title, text: RiriDashboard._copy_text_to_clipboard(dash, title, text)
            self.assertTrue(RiriDashboard._copy_readme_banner(dash))
            self.assertEqual(len(clipboard), 1)
            self.assertIn("ai-code-slices/00_MAP.md", clipboard[0])
            dash._show_selectable_copy_dialog.assert_not_called()
            after = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*"))
            self.assertEqual(before, after)

            dash.root = SimpleNamespace(
                clipboard_clear=mock.Mock(side_effect=riri_gui.tk.TclError("headless")),
                clipboard_append=mock.Mock(),
                update_idletasks=mock.Mock(),
            )
            self.assertFalse(RiriDashboard._copy_readme_banner(dash))
            dash._show_selectable_copy_dialog.assert_called_once()
            title, body = dash._show_selectable_copy_dialog.call_args.args
            self.assertIn("README.md", title)
            self.assertIn("ai-code-slices/00_MAP.md", body)

    def test_v21_repo_join_preflight_accepts_v21_folders_and_rejects_handoff_root(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            handoff = Path(folder) / "ai-code-slices"
            pack_v21 = handoff / "01_src__app"
            pack_v21.mkdir(parents=True)
            (handoff / "00_MAP.md").write_text("# AI Code Slices Map — Riri v2.1\n", encoding="utf-8")
            (pack_v21 / "index.md").write_text("<!-- Base HEAD: none -->\n", encoding="utf-8")
            (pack_v21 / "1_MANIFEST.json").write_text(
                json.dumps({"source_relative_path": "src/app.py"}), encoding="utf-8",
            )

            class FakeVar:
                def __init__(self, v):
                    self._v = v
                def get(self):
                    return self._v
                def set(self, v):
                    self._v = v

            class ImmediateThread:
                def __init__(self, target=None, daemon=False):
                    self._target = target
                def start(self):
                    if self._target is not None:
                        self._target()

            dash = SimpleNamespace(
                _set_busy=mock.Mock(),
                status=FakeVar(""),
                messages=queue.Queue(),
            )
            with mock.patch.object(riri_gui.threading, "Thread", ImmediateThread):
                RiriDashboard._start_repo_join_preflight(dash, 7, "raw-arg", str(handoff), str(pack_v21))
                kind, payload = dash.messages.get_nowait()
                self.assertEqual(kind, "repo_join_preflight_done")
                _tok, _raw, _sel, initial, refusal, shape_error = payload
                self.assertIsNone(shape_error)
                self.assertIsNone(refusal)
                self.assertEqual(initial, "app.py")

                # Handoff root itself must still be rejected.
                RiriDashboard._start_repo_join_preflight(dash, 8, "raw-arg", str(handoff), str(handoff))
                kind2, payload2 = dash.messages.get_nowait()
                self.assertEqual(kind2, "repo_join_preflight_done")
                self.assertIsNotNone(payload2[5])

                # Wrongly named dir without index.md under handoff root is rejected cleanly.
                rogue = handoff / "notes"
                rogue.mkdir()
                RiriDashboard._start_repo_join_preflight(dash, 9, "raw-arg", str(handoff), str(rogue))
                kind3, payload3 = dash.messages.get_nowait()
                self.assertEqual(kind3, "repo_join_preflight_done")
                self.assertIsNotNone(payload3[5])

                # v2.2 prefixless split folder (<handoff>/<slug> with index.md) is accepted.
                pack_v22 = handoff / "src__core"
                pack_v22.mkdir()
                (pack_v22 / "index.md").write_text("# `src/core.py`\n", encoding="utf-8")
                (pack_v22 / "1_MANIFEST.json").write_text(
                    json.dumps({"source_relative_path": "src/core.py"}), encoding="utf-8",
                )
                RiriDashboard._start_repo_join_preflight(dash, 10, "raw-arg", str(handoff), str(pack_v22))
                kind4, payload4 = dash.messages.get_nowait()
                self.assertEqual(kind4, "repo_join_preflight_done")
                self.assertIsNone(payload4[5])
                self.assertIsNone(payload4[4])
                self.assertEqual(payload4[3], "core.py")

    def test_v2_2_gui_protocol_v4_and_readonly_doc_banner_check(self) -> None:
        """Issue #67 Gate 6: parse_repo_protocol_line accepts layout_version 4; off-thread banner check is read-only."""
        line = (
            "[12:00:00.000] [REPO] RepoHandoffPublished: "
            + json.dumps({
                "schema_version": 2,
                "layout_version": 4,
                "handoff_rel": "ai-code-slices",
                "handoff_root": "C:/repo/ai-code-slices",
                "pointer_rel": "AI_CODE_SLICES.md",
                "full_integrity": False,
                "pack_manifests_included": False,
                "map_hashes": False,
            })
        )
        parsed = parse_repo_protocol_line(line)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed[0], "RepoHandoffPublished")
        self.assertEqual(parsed[1]["layout_version"], 4)

        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder) / "repo"
            (repo / "docs" / "ai").mkdir(parents=True)
            readme = repo / "README.md"
            agents = repo / "AGENTS.md"
            router = repo / "docs" / "ai" / "CONTEXT_ROUTER.md"
            readme_orig = "# My Repo\n"
            agents_orig = "# Agents\nSee ai-code-slices/00_MAP.md\n"
            router_orig = "## AI Code Audit — Start Here (ai-code-slices/00_MAP.md)\n"
            readme.write_text(readme_orig, encoding="utf-8")
            agents.write_text(agents_orig, encoding="utf-8")
            router.write_text(router_orig, encoding="utf-8")

            res = riri_gui.check_repo_doc_banners(repo, "ai-code-slices")
            self.assertEqual(res["missing"], ["README.md"])
            self.assertEqual(sorted(res["linked"]), ["AGENTS.md", "docs/ai/CONTEXT_ROUTER.md"])
            self.assertIn("README.md", res["reminder"])
            self.assertIn("Copy README.md Banner", res["reminder"])
            # Strictly read-only: zero files mutated.
            self.assertEqual(readme.read_text(encoding="utf-8"), readme_orig)
            self.assertEqual(agents.read_text(encoding="utf-8"), agents_orig)
            self.assertEqual(router.read_text(encoding="utf-8"), router_orig)

            # Verify _start_doc_banner_check posts asynchronously via background thread.
            class ImmediateThread:
                def __init__(self, target=None, daemon=None):
                    self._target = target
                def start(self):
                    if self._target:
                        self._target()

            dash = SimpleNamespace(messages=queue.Queue())
            with mock.patch.object(riri_gui.threading, "Thread", ImmediateThread):
                RiriDashboard._start_doc_banner_check(dash, repo, "ai-code-slices")
            msg_kind, msg_payload = dash.messages.get_nowait()
            self.assertEqual(msg_kind, "repo_doc_banner_check_done")
            self.assertEqual(msg_payload["missing"], ["README.md"])

            # Drive _drain_messages with process_done + _repo_view (and _repo_root absent) -> zero AttributeError.
            banner_calls: list[tuple[Path, str]] = []
            logs: list[str] = []

            class FakeVar:
                def __init__(self, value):
                    self._value = value
                def get(self):
                    return self._value
                def set(self, value):
                    self._value = value

            repo_published = {
                "schema_version": 2,
                "layout_version": 4,
                "handoff_rel": "ai-code-slices",
                "handoff_root": str(repo / "ai-code-slices"),
            }
            drain_q: queue.Queue = queue.Queue()
            drain_context = (1, True, 0, str(repo))
            drain_q.put(("process_done", (drain_context, "split", 0, None, None, repo_published, None, False)))
            drain_dash = SimpleNamespace(
                messages=drain_q,
                root=SimpleNamespace(after=lambda _ms, _cb: None),
                repo_mode=FakeVar(True),
                status=FakeVar(""),
                pending_split_args=None,
                pending_existing_outputs=None,
                _last_published_handoff=None,
                last_generated_folder=None,
                _repo_view={"repository_root": str(repo)},
                _repo_detection={},
                _set_busy=lambda _busy: None,
                _apply_widget_states=lambda: None,
                _start_doc_banner_check=lambda root_p, rel: banner_calls.append((root_p, rel)),
                _log=lambda msg: logs.append(msg),
                history=SimpleNamespace(read_new=lambda limit=500: []),
                _append_log_records=lambda _recs: None,
                _history_error_reported=False,
                _drain_messages=lambda: None,
                _active_run_context=drain_context, _run_context_is_current=lambda ctx: ctx == drain_context,
                _process_lock=__import__("threading").Lock(), _active_process_run_id=None,
                _cancelled_runs=set(),
            )
            self.assertFalse(hasattr(drain_dash, "_repo_root"))
            RiriDashboard._drain_messages(drain_dash)
            self.assertEqual(banner_calls, [(repo, "ai-code-slices")])


if __name__ == "__main__":
    unittest.main()
