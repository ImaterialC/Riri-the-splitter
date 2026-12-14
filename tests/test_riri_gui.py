from __future__ import annotations

import ast
from dataclasses import replace
from decimal import Decimal
import json
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import _tkinter
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
from unittest import mock

import riri_splitter.gui as riri_gui
from riri_splitter import profiles as riri_profiles
from riri_splitter import repo_ci_workflow as ci
from riri_splitter.dnd import single_drop_path
from riri_splitter.gui import (
    CleanPlanSheet,
    InlineNotice,
    LogDrawer,
    RiriDashboard,
    ScrollableFrame,
    UninstallPlanSheet,
    WrappingButtonBar,
    _centered_window_origin,
    assert_safe_subprocess_args,
    build_clean_engine_args,
    check_repo_doc_banners,
    compute_ci_capabilities,
    compute_local_widget_states,
    detect_manifest_free_pack_error,
    format_clean_confirmation_text,
    parse_clean_protocol_line,
    parse_confirm_protocol_line,
    parse_open_protocol_line,
    parse_repository_plan_line,
    plan_to_estimate_view,
)
from riri_splitter.paths import normalize_path_text
from riri_splitter.profiles import make_default_preset, normalize_profile


class _FakeVar:
    def __init__(self, value=None):
        self._value = value

    def get(self):
        return self._value

    def set(self, value):
        self._value = value


def _teardown_tk_root(root: tk.Tk) -> None:
    try:
        if root.winfo_exists():
            root.destroy()
    except tk.TclError:
        pass


def _try_tk_root(testcase: unittest.TestCase, *, mapped: bool = False) -> tk.Tk:
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        testcase.skipTest(f"Tk display unavailable: {exc}")
    testcase.addCleanup(_teardown_tk_root, root)
    if mapped:
        root.geometry("320x240+40+40")
        root.deiconify()
        root.update_idletasks()
        root.update()
    else:
        root.withdraw()
    return root


def _pump_dashboard_startup(root: tk.Tk, dashboard: RiriDashboard) -> None:
    import time

    for _ in range(80):
        root.update()
        if getattr(dashboard, "startup_complete", False):
            break
        time.sleep(0.01)
    if not getattr(dashboard, "startup_complete", False):
        raise AssertionError("Dashboard startup_complete marker was not reached.")
    root.update_idletasks()
    root.update()


class GuiHardeningTests(unittest.TestCase):
    def test_busy_widget_state_locks_workspace_and_only_enables_cancel_for_engine(self) -> None:
        state = compute_local_widget_states(
            source_kind="folder",
            filter_extensions=True,
            subfolder_enabled=True,
            strategy="max_budget",
            busy=True,
            engine_active=True,
        )
        for name in (
            "source_entry", "source_browse_button", "source_folder_browse_button",
            "output_entry", "output_browse", "profile_save_button", "profile_name_entry",
            "workspace_switcher", "reset_defaults_button", "local_actions",
        ):
            self.assertEqual(state[name], "disabled", name)
        self.assertEqual(state["profile_buttons"], "disabled")
        self.assertEqual(state["cancel_button"], "normal")
        self.assertEqual(
            compute_local_widget_states(
                source_kind="folder",
                filter_extensions=True,
                subfolder_enabled=True,
                strategy="max_budget",
                busy=True,
                engine_active=False,
            )["cancel_button"],
            "disabled",
        )

    def test_profile_and_drop_handlers_are_noops_while_busy(self) -> None:
        dashboard = SimpleNamespace(busy=True, _ci_mutation_active=False)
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
            _active_run_context=(1, "local", 2, "source.py"),
            _source_probe_token=3,
            _ci_generation=1,
            source=_FakeVar("source.py"),
            ci_repo_path=_FakeVar(""),
        )
        self.assertFalse(RiriDashboard._run_context_is_current(dashboard, (1, "local", 2, "source.py")))
        dashboard._source_probe_token = 2
        self.assertTrue(RiriDashboard._run_context_is_current(dashboard, (1, "local", 2, "source.py")))

        ci_ctx = (2, "ci", 5, "C:/repo")
        dashboard._active_run_context = ci_ctx
        dashboard._ci_generation = 6
        dashboard.ci_repo_path.set("C:/repo")
        self.assertFalse(RiriDashboard._run_context_is_current(dashboard, ci_ctx))
        dashboard._ci_generation = 5
        self.assertTrue(RiriDashboard._run_context_is_current(dashboard, ci_ctx))

    def test_open_confirm_and_repository_plan_protocol_lines_are_anchored_and_schema_checked(self) -> None:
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

        valid_plan = {
            "mode": "repository_inventory_plan",
            "selected_file_count": 4,
            "split_file_count": 2,
            "projected_parts": 6,
            "projected_output_bytes": 4096,
            "inventory_complete": True,
            "selected_files": [],
            "secret_warnings": [],
        }
        self.assertEqual(
            parse_repository_plan_line(prefix + "[REPO] RepositoryPlan: " + json.dumps(valid_plan)),
            valid_plan,
        )
        for bad_line in (
            prefix + '[REPO] RepoDecision: {"schema_version":1,"reason":"requires_confirmation"}',
            prefix + '[REPO] RepoHandoffPublished: {"schema_version":2}',
            prefix + '[REPO] RepositoryPlan: {"mode":"wrong"}',
            prefix + '[REPO] RepositoryPlan: {"mode":"repository_inventory_plan","selected_file_count":true}',
            prefix + '[REPO] RepositoryPlan: {bad',
        ):
            self.assertIsNone(parse_repository_plan_line(bad_line))

    def test_cancel_uses_terminate_then_kill_after_timeout(self) -> None:
        class FakeProcess:
            def __init__(self):
                self.terminated = False
                self.killed = False

            def terminate(self):
                self.terminated = True

            def wait(self, timeout):
                raise riri_gui.subprocess.TimeoutExpired("engine", timeout)

            def kill(self):
                self.killed = True

        process = FakeProcess()
        RiriDashboard._terminate_process(process)
        self.assertTrue(process.terminated)
        self.assertTrue(process.killed)

    def test_cancelled_completion_suppresses_followup_and_on_close_confirms(self) -> None:
        process = SimpleNamespace(terminate=mock.Mock(), wait=mock.Mock(return_value=0), poll=lambda: None)
        lock = threading.Lock()
        dashboard = SimpleNamespace(
            busy=True, _closing=False, _log_exporting=False, _ci_mutation_active=False,
            _ci_cancel_event=None,
            _active_run_context=(5, "local", 2, "a.py"), _source_probe_token=2,
            _ci_generation=0, source=_FakeVar("a.py"), ci_repo_path=_FakeVar(""),
            _process_lock=lock, _active_process=process, _active_process_run_id=5,
            _cancel_active_operation=lambda: RiriDashboard._cancel_active_operation(dashboard),
            _cancelled_runs=set(), _log=mock.Mock(), status=_FakeVar(""),
            _apply_widget_states=mock.Mock(), _drain_pending_messages=mock.Mock(),
            _close=mock.Mock(),
        )
        started = []

        class DeferredThread:
            def __init__(self, target, args=(), daemon=None):
                self.target, self.args = target, args

            def start(self):
                started.append(self)

        with mock.patch.object(riri_gui.threading, "Thread", DeferredThread):
            RiriDashboard._cancel_active_operation(dashboard)
        process.terminate.assert_called_once()
        process.wait.assert_not_called()
        self.assertEqual(len(started), 1)
        started[0].target(*started[0].args)
        process.wait.assert_called_once_with(timeout=2.0)

        with mock.patch.object(riri_gui, "messagebox") as dialogs:
            dialogs.askyesno.return_value = True
            RiriDashboard._on_close(dashboard)
        dialogs.askyesno.assert_called_once()
        dashboard._close.assert_called_once()

    def test_on_close_blocks_during_log_export_or_active_ci_mutation(self) -> None:
        for flag in ("_log_exporting", "_ci_mutation_active"):
            dashboard = SimpleNamespace(
                _closing=False,
                _log_exporting=(flag == "_log_exporting"),
                _ci_mutation_active=(flag == "_ci_mutation_active"),
                busy=False,
                _drain_pending_messages=mock.Mock(),
                _close=mock.Mock(),
                _destroy_window=mock.Mock(),
            )
            with self.subTest(flag=flag), mock.patch.object(riri_gui, "messagebox") as dialogs:
                RiriDashboard._on_close(dashboard)
            dialogs.showwarning.assert_called_once()
            dashboard._close.assert_not_called()
            dashboard._destroy_window.assert_not_called()

    def test_stale_process_error_releases_busy_and_pending_state(self) -> None:
        context = (11, "local", 4, "source.py")
        process = mock.Mock()
        dashboard = SimpleNamespace(
            _closing=False,
            messages=queue.Queue(), _active_run_context=context, _source_probe_token=5,
            source=_FakeVar("source.py"), ci_repo_path=_FakeVar(""), _ci_generation=0,
            busy=True, pending_split_args=["split"], pending_existing_outputs={"paths": ["x"]},
            pending_clean={"plan": {}}, _process_lock=threading.Lock(),
            _active_process_run_id=11, _active_process=process, _cancelled_runs={11},
            _set_busy=mock.Mock(), status=_FakeVar(""),
            history=SimpleNamespace(read_new=mock.Mock(return_value=[])),
            log_drawer=None, _history_error_reported=False,
            _run_context_is_current=lambda _ctx: False,
        )
        dashboard.messages.put(("process_error", (context, "stale worker error")))
        with mock.patch.object(riri_gui, "messagebox") as dialogs:
            RiriDashboard._drain_pending_messages(dashboard)
        dashboard._set_busy.assert_called_once_with(False)
        self.assertIsNone(dashboard._active_run_context)
        self.assertIsNone(dashboard.pending_split_args)
        self.assertIsNone(dashboard.pending_existing_outputs)
        self.assertIsNone(dashboard.pending_clean)
        self.assertIsNone(dashboard._active_process)
        self.assertIsNone(dashboard._active_process_run_id)
        self.assertNotIn(11, dashboard._cancelled_runs)
        dialogs.showerror.assert_not_called()

    def test_estimate_view_omits_unavailable_tokens_without_fabricating(self) -> None:
        view = plan_to_estimate_view({
            "selected_file_count": 3, "split_file_count": 1, "projected_parts": 4,
            "projected_output_bytes": 2048, "total_lines": 90,
        })
        self.assertIsNone(view["estimated_tokens"])
        self.assertIn("unavailable", view["token_label"].lower())
        self.assertIn("3 selected files", view["summary"])
        self.assertIn("KiB", view["summary"])

        view_with_tokens = plan_to_estimate_view({
            "selected_file_count": 3, "split_file_count": 1, "projected_parts": 4,
            "projected_output_bytes": 2048, "total_lines": 90, "estimated_tokens": 1200,
        })
        self.assertEqual(view_with_tokens["estimated_tokens"], 1200)
        self.assertIn("heuristic", view_with_tokens["summary"])


class ExecutionBoundaryAndRetirementTests(unittest.TestCase):
    def test_retired_repository_mode_symbols_and_ghost_columns_removed(self) -> None:
        gui_path = Path(__file__).resolve().parents[1] / "src" / "riri_splitter" / "gui.py"
        src = gui_path.read_text(encoding="utf-8")
        tree = ast.parse(src)
        dashboard_cls = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "RiriDashboard"
        )
        dashboard_src = ast.get_source_segment(src, dashboard_cls) or ""
        for retired in (
            "build_repo_engine_args",
            "classify_repo_detection",
            "repo_process_completion_route",
            "_handle_repo_split_refusal",
            "_prepare_repo_action",
            "repo_mode_check",
            "repo_settings_tab",
            'uniform="actions"',
            "6 · Default",
            "_select_main_tab",
        ):
            self.assertNotIn(retired, src, f"Retired reference still present: {retired}")
        for retired_in_dashboard in (
            "RepoDecision",
            "RepoHandoffPublished",
            "parse_repo_protocol_line",
            "repo_exit3_route",
            "--recover-orphans",
            "--on-collision=sibling",
        ):
            self.assertNotIn(
                retired_in_dashboard, dashboard_src,
                f"Retired handler/protocol still referenced in RiriDashboard: {retired_in_dashboard}",
            )
        self.assertIn("Reset to Defaults", src)

    def test_subprocess_dispatch_guard_refuses_non_dry_run_repo_mode(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            valid = ci.build_ci_preview_argv(Path(folder), ci.CISettings())
            assert_safe_subprocess_args(valid)
            # Removing --dry-run must fail closed.
            no_dry = [arg for arg in valid if arg != "--dry-run"]
            with self.assertRaisesRegex(ValueError, "--dry-run"):
                assert_safe_subprocess_args(no_dry)
            # Non-split command with --repo-mode must fail closed.
            with self.assertRaisesRegex(ValueError, "--dry-run"):
                assert_safe_subprocess_args(["verify", folder, "--repo-mode"])
            # Adding forbidden flag must fail closed.
            with self.assertRaises(ci.WorkflowError):
                assert_safe_subprocess_args([*valid, "--force"])
            with self.assertRaises(ci.WorkflowError):
                assert_safe_subprocess_args([*valid, "--no-gitignore"])
            with self.assertRaises(ci.WorkflowError):
                assert_safe_subprocess_args([*valid, "--yes"])
            # Abbreviations, short flags, --max-file-mb=0, duplicates, and positionals fail closed.
            for bad in (
                ["split", folder, "--repo-mod"],
                [*valid, "--include-sens"],
                ["join", folder, "-o", str(Path(folder) / "out.py")],
                [*valid[:-1], "--max-file-mb=0"],
                [*valid, "--max-lines=700"],
                [*valid, "unexpected-positional"],
                ["split", folder, "--output", str(Path(folder) / "out"), "--include-sens"],
                ["split", folder, "--output", str(Path(folder) / "out"), "-o", "dup"],
                ["clean", folder, "--recycle-bin", "--permanent-delete"],
                ["verify", folder, "extra"],
            ):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    assert_safe_subprocess_args(bad)
            # Valid canonical local commands pass.
            assert_safe_subprocess_args(["verify", folder])
            assert_safe_subprocess_args(["join", folder, "--output", str(Path(folder) / "out.py")])
            assert_safe_subprocess_args(["clean", folder, "--recycle-bin", "--dry-run"])
            assert_safe_subprocess_args(["split", folder, "--output", str(Path(folder) / "out"), "--max-file-mb", "0"])

    def test_run_engine_blocks_unsafe_repo_mode_before_thread_or_popen(self) -> None:
        dash = SimpleNamespace(
            busy=False, _run_counter=0, _source_probe_token=1, _ci_generation=1,
            source=_FakeVar("src"), ci_repo_path=_FakeVar("repo"),
            _process_lock=threading.Lock(), _active_process=None,
            _active_process_run_id=None, _cancelled_runs=set(),
            _set_busy=mock.Mock(), status=_FakeVar(""), _log=mock.Mock(),
        )
        with mock.patch.object(riri_gui.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(ValueError, "--dry-run"):
                RiriDashboard._run_engine(dash, ["split", "repo", "--repo-mode"], "split")
        popen.assert_not_called()

    def test_copy_helpers_never_invoke_subprocess(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            repo_root = Path(folder)
            copied_history: list[str] = []
            dash = SimpleNamespace(
                _ci_repo=ci.Repository(repo_root, "owner/repo", "main", (), ci.Caller("absent", None)),
                _slot_raw_repo=[{"repo_handoff_dir": "custom/dir", "repo_extra": 1}],
                active_profile=0,
                ci_pr_mirrors=_FakeVar(True),
                ci_notice=SimpleNamespace(set=mock.Mock()),
                ci_copy_cli_btn=SimpleNamespace(cget=lambda _k: "Copy CLI"),
                ci_copy_prompt_btn=SimpleNamespace(cget=lambda _k: "Copy Prompt"),
                ci_copy_map_btn=SimpleNamespace(cget=lambda _k: "Copy URL"),
                ci_copy_git_btn=SimpleNamespace(cget=lambda _k: "Copy Git"),
                ci_post_write_text=_FakeVar("git status"),
                root=SimpleNamespace(
                    clipboard_clear=lambda: None,
                    clipboard_append=lambda text: copied_history.append(text),
                    update_idletasks=lambda: None,
                ),
                toast=SimpleNamespace(flash_button=mock.Mock()),
                status=_FakeVar(""),
                _log=mock.Mock(),
                _show_selectable_copy_dialog=mock.Mock(),
            )
            dash._ci_copy_with_feedback = lambda t, txt, btn=None: RiriDashboard._ci_copy_with_feedback(dash, t, txt, btn)
            with mock.patch.object(riri_gui.subprocess, "Popen") as popen, \
                    mock.patch.object(riri_gui.subprocess, "run") as srun:
                RiriDashboard._ci_copy_cli_command(dash)
                RiriDashboard._ci_copy_ai_prompt(dash)
                RiriDashboard._ci_copy_map_url(dash)
                RiriDashboard._ci_copy_post_write_git(dash)
            popen.assert_not_called()
            srun.assert_not_called()
            self.assertEqual(len(copied_history), 4)


class CapabilityReducerAndLifecycleTests(unittest.TestCase):
    def test_capability_reducer_ownership_and_blocker_axes(self) -> None:
        root = Path("/tmp/repo")
        # Absent -> Install
        absent = ci.Repository(root, "owner/repo", "main", (), ci.Caller("absent", None))
        c_absent = compute_ci_capabilities(absent)
        self.assertEqual(c_absent["primary_action"], "install")
        self.assertTrue(c_absent["primary_enabled"])
        self.assertFalse(c_absent["uninstall_enabled"])

        # Legacy -> Migrate
        legacy = ci.Repository(root, "owner/repo", "main", (), ci.Caller("legacy_riri_standalone", b""))
        c_legacy = compute_ci_capabilities(legacy)
        self.assertEqual(c_legacy["primary_action"], "migrate")
        self.assertTrue(c_legacy["primary_enabled"])

        # Active -> Update disabled when synced, Pause enabled
        active_caller = ci.Caller("riri_canonical_active", b"", settings=ci.CISettings(), branch="main", pin=ci.DEFAULT_WORKFLOW_PIN_SHA)
        active = ci.Repository(root, "owner/repo", "main", (), active_caller)
        c_active = compute_ci_capabilities(active, unsaved_edits=False)
        self.assertEqual(c_active["primary_action"], "update")
        self.assertFalse(c_active["primary_enabled"])
        self.assertTrue(c_active["secondary_trigger_enabled"])
        self.assertEqual(c_active["secondary_trigger_label"], "Pause Auto-Sync")
        self.assertTrue(c_active["uninstall_enabled"])

        # Paused -> Update-while-paused enabled on edits, Resume enabled when synced
        paused_caller = ci.Caller("riri_canonical_paused", b"", settings=ci.CISettings(), branch="main", pin=ci.DEFAULT_WORKFLOW_PIN_SHA)
        paused = ci.Repository(root, "owner/repo", "main", (), paused_caller)
        c_paused_edit = compute_ci_capabilities(paused, unsaved_edits=True)
        self.assertEqual(c_paused_edit["primary_label"], "Update Workflow (.yml)")
        self.assertTrue(c_paused_edit["primary_enabled"])
        self.assertEqual(c_paused_edit["secondary_trigger_label"], "Resume Auto-Sync")
        self.assertFalse(c_paused_edit["secondary_trigger_enabled"])
        c_paused_synced = compute_ci_capabilities(paused, unsaved_edits=False)
        self.assertTrue(c_paused_synced["secondary_trigger_enabled"])

        # Custom/unowned -> all writes disabled
        custom = ci.Repository(root, "owner/repo", "main", (), ci.Caller("custom_unowned", b"", reason="extra job"))
        c_custom = compute_ci_capabilities(custom)
        self.assertFalse(c_custom["primary_enabled"])
        self.assertFalse(c_custom["secondary_trigger_enabled"])
        self.assertFalse(c_custom["uninstall_enabled"])

        # Duplicate publisher -> all writes & uninstall disabled
        dups = replace(active, duplicates=("other.yml",))
        c_dups = compute_ci_capabilities(dups, unsaved_edits=True)
        self.assertFalse(c_dups["primary_enabled"])
        self.assertFalse(c_dups["uninstall_enabled"])

        # Non-GitHub origin -> writes disabled, CLI copy enabled
        non_gh = replace(absent, slug="")
        c_nongh = compute_ci_capabilities(non_gh)
        self.assertFalse(c_nongh["primary_enabled"])
        self.assertTrue(c_nongh["can_copy_cli"])

        # Blocking ai-code-slices -> install disabled, clean legacy enabled
        with_slices = replace(absent, legacy=(("ai-code-slices", "untracked"),))
        c_slices = compute_ci_capabilities(with_slices)
        self.assertFalse(c_slices["primary_enabled"])
        self.assertTrue(c_slices["clean_legacy_enabled"])

        # Unacknowledged secret warnings -> blocks write until acked; stale obligation also blocks.
        c_sec_unacked = compute_ci_capabilities(absent, secret_warning_count=2, secret_acked=False)
        self.assertFalse(c_sec_unacked["primary_enabled"])
        c_sec_acked = compute_ci_capabilities(absent, secret_warning_count=2, secret_acked=True)
        self.assertTrue(c_sec_acked["primary_enabled"])
        c_sec_stale = compute_ci_capabilities(absent, secret_warning_count=0, secret_acked=False, stale_previously_warned=True)
        self.assertFalse(c_sec_stale["primary_enabled"])

        # Uninstall mirror gating pure reducer covers all permutations headlessly.
        self.assertEqual(UninstallPlanSheet.classify_mirror_state(None)["remove_state"], "disabled")
        self.assertEqual(UninstallPlanSheet.classify_mirror_state(("ai-slices",))["remove_state"], "disabled")
        self.assertEqual(UninstallPlanSheet.classify_mirror_state(("pr4-ai-slices",))["remove_state"], "disabled")
        self.assertEqual(UninstallPlanSheet.classify_mirror_state(())["remove_state"], "normal")
        self.assertEqual(UninstallPlanSheet.classify_mirror_state((), refreshing=True)["remove_state"], "disabled")

    def test_stale_ci_generation_and_incomplete_preview_handling(self) -> None:
        root = Path("/tmp/repo")
        repo_old = ci.Repository(root, "owner/old", "main", (), ci.Caller("absent", None))
        dash = SimpleNamespace(
            _closing=False,
            _ci_generation=5,
            _ci_repo=None,
            _ci_recent_repos=(),
            messages=queue.Queue(),
            history=SimpleNamespace(read_new=lambda limit=500: []),
            log_drawer=None,
            _history_error_reported=False,
            _hydrate_ci_from_repo=mock.Mock(),
            status=_FakeVar(""),
        )
        # Stale generation 4 must be ignored.
        dash.messages.put(("ci_inspect_done", (4, repo_old, ("/tmp/repo",))))
        RiriDashboard._drain_pending_messages(dash)
        self.assertIsNone(dash._ci_repo)
        dash._hydrate_ci_from_repo.assert_not_called()

        # Incomplete CI preview marks preview incomplete and does not bind ack.
        dash2 = SimpleNamespace(
            _ci_repo=ci.Repository(root, "owner/repo", "main", (), ci.Caller("absent", None)),
            _ci_generation=2,
            _ci_settings_from_ui=lambda: ci.CISettings(),
            _ci_settings_key=RiriDashboard._ci_settings_key,
            _ci_preview_binding=("stale",),
            ci_preview_metrics={k: _FakeVar("") for k in ("selected", "split", "parts", "tokens")},
            ci_preview_box=SimpleNamespace(configure=mock.Mock(), grid=mock.Mock()),
            ci_preview_note=_FakeVar(""),
            ci_notice=SimpleNamespace(set=mock.Mock()),
            ci_secret_frame=SimpleNamespace(grid=mock.Mock(), grid_remove=mock.Mock()),
            ci_secret_label=SimpleNamespace(configure=mock.Mock()),
            ci_secret_ack=_FakeVar(True),
            _ci_secret_warnings=[],
            _ci_secret_ack_binding=("stale",),
            status=_FakeVar(""),
            _refresh_ci_capabilities=mock.Mock(),
            _invalidate_ci_preview_and_secret_ack=lambda: None,
        )
        key = RiriDashboard._ci_settings_key(ci.CISettings())
        with mock.patch.object(riri_gui.threading, "Thread"):
            RiriDashboard._show_ci_preview(
                dash2,
                {"selected_file_count": 2, "split_file_count": 1, "projected_parts": 3, "inventory_complete": False, "truncation_reasons": ["max_depth"]},
                key,
            )
        self.assertIsNone(dash2._ci_preview_binding)
        self.assertEqual(dash2.ci_preview_metrics["tokens"].get(), "Unavailable")
        dash2.ci_notice.set.assert_called_once()


class RealTkPersistenceAndLayoutTests(unittest.TestCase):
    def _launch_with_temp_appdata(self) -> tuple[tempfile.TemporaryDirectory[str], tk.Tk, RiriDashboard, Path]:
        root = _try_tk_root(self)
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        appdata = Path(td.name)
        patcher = mock.patch.object(riri_profiles, "config_path", return_value=appdata / "RiriSplitter" / "profiles.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        dashboard = RiriDashboard(root, startup_message="Riri greets Quria...")
        self.addCleanup(dashboard._destroy_window)
        _pump_dashboard_startup(root, dashboard)
        return td, root, dashboard, appdata / "RiriSplitter" / "profiles.json"

    def test_ci_only_session_performs_zero_profile_writes_and_preserves_missing_or_existing(self) -> None:
        # Case 1: Missing profiles.json remains missing (and no .lock) after CI-only session
        # across install, update, pause, resume, uninstall, refresh, and cancel lifecycles.
        _td1, root1, dash1, store1 = self._launch_with_temp_appdata()
        self.assertFalse(store1.exists())
        dash1._switch_workspace("ci")
        with tempfile.TemporaryDirectory() as repo_td:
            repo_root = Path(repo_td).resolve(strict=True)
            for action_name, ownership, paused in (
                ("install", "absent", False),
                ("update", "riri_canonical_active", False),
                ("pause", "riri_canonical_active", False),
                ("resume", "riri_canonical_paused", True),
            ):
                raw_wf = None if ownership == "absent" else ci.render_workflow(
                    ci.Caller("absent", None), "install", "main",
                )
                if paused and raw_wf is not None:
                    raw_wf = ci.render_workflow(ci.parse_workflow(raw_wf), "pause", "main")
                caller = ci.parse_workflow(raw_wf)
                repo_obj = ci.Repository(repo_root, "owner/repo", "main", (), caller)
                dash1._ci_generation += 1
                dash1._ci_repo = repo_obj
                dash1._hydrate_ci_from_repo(repo_obj)
                plan = ci.WorkflowPlan(
                    root=repo_root,
                    action=action_name,
                    workflow=ci.Change(repo_root / ci.WORKFLOW_PATH, raw_wf, raw_wf or b"name: x\n"),
                    slug="owner/repo",
                    sync="clean",
                )
                with mock.patch.object(ci, "apply_plan"), \
                        mock.patch.object(ci, "inspect_repository", return_value=repo_obj):
                    dash1._apply_reviewed_ci_plan(dash1._ci_generation, plan)
                    for _ in range(30):
                        root1.update()
                        dash1._drain_pending_messages()
                        if not dash1._ci_mutation_active and not dash1.busy:
                            break
            # Exercise cancel and uninstall sheet cancel in CI workspace.
            dash1._cancel_active_operation()
            fake_sheet = SimpleNamespace(_closed=False)
            with mock.patch.object(riri_gui, "UninstallPlanSheet", return_value=fake_sheet), \
                    mock.patch.object(root1, "wait_window"):
                dash1._ci_uninstall()
            dash1.ci_doc_banner.set("off")
            dash1.ci_max_bytes.set("50000")
            dash1._on_close()
        self.assertFalse(store1.exists())
        self.assertFalse(store1.with_suffix(".json.lock").exists())

        # Case 2: Existing profiles.json is byte-identical with unchanged st_mtime_ns.
        root2 = _try_tk_root(self)
        td2 = tempfile.TemporaryDirectory()
        self.addCleanup(td2.cleanup)
        store2 = Path(td2.name) / "RiriSplitter" / "profiles.json"
        store2.parent.mkdir(parents=True)
        raw_payload = {
            "store_version": 1,
            "active_profile": 0,
            "profiles": [
                {
                    "name": "LegacyRepo",
                    "source": "D:/work/repo",
                    "max_lines": 600,
                    "repo_mode": True,
                    "repo_use_root": True,
                    "repo_handoff_dir": "  riri-ai-handoff  ",
                    "repo_unknown_nested": {"a": [1, 2]},
                },
            ],
        }
        raw_bytes = (json.dumps(raw_payload, indent=2) + "\n").encode("utf-8")
        store2.write_bytes(raw_bytes)
        mtime_before = store2.stat().st_mtime_ns
        with mock.patch.object(riri_profiles, "config_path", return_value=store2):
            dash2 = RiriDashboard(root2)
            self.addCleanup(dash2._destroy_window)
            _pump_dashboard_startup(root2, dash2)
            # Legacy repo_mode: true triggers one-time non-modal notice without modal.
            self.assertIn("legacy Repository Mode", dash2.local_notice._text.get())
            dash2._switch_workspace("ci")
            dash2.ci_doc_banner.set("readme")
            dash2._on_close()
        self.assertEqual(store2.read_bytes(), raw_bytes)
        self.assertEqual(store2.stat().st_mtime_ns, mtime_before)
        self.assertFalse(store2.with_suffix(".json.lock").exists())

    def test_local_save_reset_switch_close_preserve_raw_legacy_repo_and_dirty_policy(self) -> None:
        root = _try_tk_root(self)
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        store_path = Path(td.name) / "RiriSplitter" / "profiles.json"
        store_path.parent.mkdir(parents=True)
        slot0 = {
            "name": "Work",
            "max_lines": 600,
            "repo_mode": "legacy-str",
            "repo_handoff_dir": "  ai-audit  ",
            "repo_custom": {"nested": True},
        }
        store_path.write_text(json.dumps({"store_version": 1, "active_profile": 0, "profiles": [slot0]}), encoding="utf-8")
        with mock.patch.object(riri_profiles, "config_path", return_value=store_path):
            dash = RiriDashboard(root)
            self.addCleanup(dash._destroy_window)
            _pump_dashboard_startup(root, dash)
            self.assertFalse(dash.local_profile_dirty)

            # Edit Local Split -> Reset to Defaults -> switch away: must discard reset and keep original 600.
            dash.max_lines.set("888")
            self.assertTrue(dash.local_profile_dirty)
            dash._apply_default_preset()
            self.assertTrue(dash.default_preset_active)
            self.assertFalse(dash.local_profile_dirty)
            dash._switch_profile(1)
            self.assertEqual(dash.profiles[0]["max_lines"], 600)

            # Switch back -> Reset to Defaults -> explicit Save: saves defaults AND keeps raw legacy repo_*.
            dash._switch_profile(0)
            dash._apply_default_preset()
            dash.max_lines.set("777")
            dash._save_profile()
            self.assertFalse(dash.default_preset_active)
            self.assertFalse(dash.local_profile_dirty)
            saved = json.loads(store_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["profiles"][0]["max_lines"], 777)
            self.assertEqual(saved["profiles"][0]["repo_mode"], "legacy-str")
            self.assertEqual(saved["profiles"][0]["repo_handoff_dir"], "  ai-audit  ")
            self.assertEqual(saved["profiles"][0]["repo_custom"], {"nested": True})
            self.assertFalse(any(k.startswith("ci_") for k in saved["profiles"][0]))

            # Failed save must NOT clear local_profile_dirty.
            dash.max_lines.set("999")
            self.assertTrue(dash.local_profile_dirty)
            with mock.patch.object(riri_gui, "save_store", side_effect=OSError("disk full")):
                dash._save_profile()
            self.assertTrue(dash.local_profile_dirty)

            # Reset to Defaults -> close without Save: must NOT overwrite 777 on disk.
            dash._apply_default_preset()
            dash._on_close()
            after_close = json.loads(store_path.read_text(encoding="utf-8"))
            self.assertEqual(after_close["profiles"][0]["max_lines"], 777)

    def test_real_tk_layout_sanity_and_log_drawer_and_no_routine_modals(self) -> None:
        _td, root, dash, _store = self._launch_with_temp_appdata()
        # Local Split height sanity at default & minsize
        min_w, min_h = root.minsize()
        self.assertLessEqual(root.winfo_reqheight(), min_h)
        self.assertIsNot(dash.local_actions_bar, dash.ci_actions_bar)

        # LogDrawer starts collapsed, tracks unread count, clears on open.
        self.assertFalse(dash.log_drawer._expanded)
        dash.log_drawer.append_records([("10:00:00", "INFO", "first"), ("10:00:01", "INFO", "second")])
        self.assertGreaterEqual(dash.log_drawer._unread, 2)
        self.assertIn("unread", dash.log_drawer._toggle_var.get())
        dash.log_drawer.set_expanded(True)
        self.assertEqual(dash.log_drawer._unread, 0)
        self.assertEqual(dash.log_drawer._toggle_var.get(), "Hide Log")

        # Switch to GitHub CI Mirror and expand Slice Budgets -> reqheight <= minsize.
        dash._switch_workspace("ci")
        dash._toggle_ci_budgets()
        root.geometry(f"{min_w}x{root.minsize()[1]}")
        root.update_idletasks()
        dash.ci_util_bar.relayout()
        dash.ci_actions_bar.relayout()
        root.update()
        self.assertLessEqual(root.winfo_reqheight(), root.minsize()[1])
        for bar in (dash.ci_util_bar, dash.ci_actions_bar):
            bar_w = max(bar.winfo_width(), min_w)
            for child in bar._items:
                self.assertLessEqual(child.winfo_x() + child.winfo_width(), bar_w)

        # Routine validation error uses InlineNotice, NOT messagebox.
        with mock.patch.object(riri_gui, "messagebox") as dialogs:
            dash._switch_workspace("local")
            dash.source.set("")
            dash._estimate()
            dash._split()
        dialogs.showerror.assert_not_called()
        dialogs.showwarning.assert_not_called()
        self.assertTrue(dash.local_notice._text.get())
        dash._on_close()

    def test_ci_yaml_exact_bytes_comma_rules_and_secret_invalidation_in_gui(self) -> None:
        _td, root, dash, _store = self._launch_with_temp_appdata()
        dash._switch_workspace("ci")
        raw = (
            ci.render_workflow(ci.Caller("absent", None), "install", "main", ci.CISettings(max_bytes=50000))
            .replace(b'ignore_patterns: |-\n        docs\n        backups', b'ignore_patterns: "docs,tests"')
            .replace(ci.DEFAULT_WORKFLOW_PIN_SHA.encode(), b"b" * 40)
            .replace(b"# v4.0.74", b"# v4.0.99")
        )
        caller = ci.parse_workflow(raw)
        repo = ci.Repository(Path(tempfile.gettempdir()), "owner/repo", "main", (), caller)
        dash._ci_repo = repo
        dash._hydrate_ci_from_repo(repo)
        self.assertEqual(dash.ci_max_bytes.get(), "50000")
        self.assertEqual(dash.ci_sync_badge.get(), "Synced with .yml")
        # Loaded legacy comma pattern survives unrelated budget edit.
        dash.ci_max_lines.set("700")
        parsed = dash._ci_settings_from_ui()
        self.assertEqual(parsed.ignore_patterns, ("docs,tests",))
        self.assertEqual(parsed.max_bytes, 50000)
        # New comma edit is rejected per contract.
        dash.ci_ignore_widget.delete("1.0", "end")
        dash.ci_ignore_widget.insert("1.0", "a,b")
        with self.assertRaises(ci.WorkflowError):
            dash._ci_settings_from_ui()

        # Secret acknowledgement invalidates when config changes.
        dash.ci_ignore_widget.delete("1.0", "end")
        dash.ci_ignore_widget.insert("1.0", "docs\nbackups")
        dash._ci_preview_binding = (1, str(repo.root), dash._ci_settings_key(ci.CISettings()))
        dash._ci_secret_warnings = [{"canonical_path": ".env.sample", "line": 1, "pattern_name": "key"}]
        dash.ci_secret_ack.set(True)
        dash._ci_secret_ack_toggled()
        self.assertTrue(dash._is_ci_secret_acked())
        dash.ci_doc_banner.set("off")
        self.assertFalse(dash.ci_secret_ack.get())
        self.assertFalse(dash._is_ci_secret_acked())
        dash._on_close()


class DestructiveSafetyGuiTests(unittest.TestCase):
    def test_plan_sheet_decline_performs_zero_writes_and_stale_refuses(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root_dir = Path(folder).resolve(strict=True)
            repo = ci.Repository(root_dir, "owner/repo", "main", (), ci.Caller("absent", None))
            with mock.patch.object(ci, "_legacy", return_value=()), \
                    mock.patch.object(ci, "_ignore_checks", return_value=()):
                plan = ci.plan_workflow(repo, "install")
            dash = SimpleNamespace(
                _closing=False,
                _ci_generation=3,
                root=SimpleNamespace(wait_window=lambda _w: None),
                status=_FakeVar(""),
                ci_notice=SimpleNamespace(set=mock.Mock()),
                _apply_reviewed_ci_plan=mock.Mock(),
            )
            fake_sheet = SimpleNamespace(approved=False, plan=plan)
            with mock.patch.object(riri_gui, "PlanSheet", return_value=fake_sheet):
                RiriDashboard._present_plan_sheet(dash, 3, plan, repo)
            dash._apply_reviewed_ci_plan.assert_not_called()
            self.assertFalse((root_dir / ci.WORKFLOW_PATH).exists())

            # Approved sheet with stale generation refuses apply.
            fake_sheet.approved = True
            with mock.patch.object(riri_gui, "PlanSheet", return_value=fake_sheet):
                dash._ci_generation = 4
                RiriDashboard._present_plan_sheet(dash, 3, plan, repo)
            dash._apply_reviewed_ci_plan.assert_not_called()

    def test_legacy_clean_always_enforces_recycle_bin_and_tracked_warning(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            repo_root = Path(folder)
            repo = ci.Repository(
                repo_root, "owner/repo", "main", (), ci.Caller("absent", None),
                legacy=(("ai-code-slices", "tracked"),),
            )
            dash = SimpleNamespace(
                busy=False,
                _closing=False,
                _ci_mutation_active=False,
                _ci_repo=repo,
                _ci_generation=9,
                root=SimpleNamespace(wait_window=lambda _w: None),
                ci_repo_path=_FakeVar(str(repo_root)),
                clean_to_recycle_bin=_FakeVar(False),  # Local Split permanent must NOT leak to CI legacy clean!
                pending_clean=None,
                ci_notice=SimpleNamespace(set=mock.Mock()),
                _log=mock.Mock(),
                _run_engine=mock.Mock(),
            )
            RiriDashboard._ci_clean_legacy(dash)
            args = dash._run_engine.call_args.args[0]
            self.assertIn("--recycle-bin", args)
            self.assertNotIn("--permanent-delete", args)
            self.assertIn("--recycle-bin", dash.pending_clean["clean_args"])
            self.assertTrue(dash.pending_clean["tracked_warning"])

            # Confirmation dialog includes tracked Git warning and exact targets.
            plan = {
                "schema_version": 1,
                "mode": "repository_handoff",
                "status": "ready",
                "delete_mode": "recycle_bin",
                "target_root": str(repo_root / "ai-code-slices"),
                "will_remove_subfolder": True,
                "targets": ["ai-code-slices/"],
                "preserved": [],
                "message": "Ready.",
            }
            dash.status = _FakeVar("")
            dash._log = mock.Mock()
            fake_clean_sheet = SimpleNamespace(approved=False)
            with mock.patch.object(riri_gui, "CleanPlanSheet", return_value=fake_clean_sheet) as sheet_cls:
                RiriDashboard._show_clean_preview(dash, "ci_legacy_clean_preview", 0, plan)
            sheet_cls.assert_called_once()
            self.assertTrue(sheet_cls.call_args.kwargs["tracked_warning"])

    def test_uninstall_sheet_mapped_modal_refresh_lock_and_transition(self) -> None:
        tk_root = _try_tk_root(self, mapped=True)
        with tempfile.TemporaryDirectory() as folder:
            repo_root = Path(folder).resolve(strict=True)
            wf = repo_root / ci.WORKFLOW_PATH
            wf.parent.mkdir(parents=True)
            wf.write_bytes(ci.render_workflow(ci.Caller("absent", None), "install", "main"))

            pending_cb: list = []

            def fake_refresh(_root, cb):
                pending_cb.append(cb)

            apply_mock = mock.Mock()
            repo = ci.Repository(repo_root, "owner/repo", "main", ("ai-slices",), ci.parse_workflow(wf.read_bytes()))
            sheet = UninstallPlanSheet(
                tk_root,
                repo,
                explicit_branch="",
                copy_callback=mock.Mock(),
                open_actions_callback=mock.Mock(),
                refresh_mirrors_callback=fake_refresh,
                apply_uninstall_callback=apply_mock,
            )
            self.addCleanup(sheet._close_sheet)
            tk_root.update()
            self.assertEqual(str(sheet.remove_button.cget("state")), "disabled")

            # Starting refresh locks Step 2 Remove and _confirm_remove() refuses while _refreshing.
            sheet._refresh_mirrors()
            self.assertTrue(sheet._refreshing)
            self.assertEqual(str(sheet.remove_button.cget("state")), "disabled")
            sheet._confirm_remove()
            apply_mock.assert_not_called()

            # Even if Step 2 was previously unlocked, starting refresh immediately locks it.
            pending_cb[0]((), "")
            self.assertEqual(str(sheet.remove_button.cget("state")), "normal")
            sheet._refresh_mirrors()
            self.assertEqual(str(sheet.remove_button.cget("state")), "disabled")
            sheet._confirm_remove()
            apply_mock.assert_not_called()
            pending_cb[1]((), "")
            self.assertEqual(str(sheet.remove_button.cget("state")), "normal")
            sheet._close_sheet()

    def test_partial_apply_outcome_and_uninstall_trash_error_fail_closed(self) -> None:
        from riri_splitter import trash

        with tempfile.TemporaryDirectory() as folder:
            repo_root = Path(folder).resolve(strict=True)
            (repo_root / ".gitignore").write_bytes(b"*\n")
            plan = ci.WorkflowPlan(
                root=repo_root,
                action="install",
                workflow=ci.Change(repo_root / ci.WORKFLOW_PATH, None, b"name: x\n"),
                slug="owner/repo",
                sync="untracked",
                exceptions=ci.Change(repo_root / ".gitignore", b"*\n", b"*\n!ai-code-slices\n!ai-code-slices/**\n"),
            )

            class ImmediateThread:
                def __init__(self, target=None, daemon=False):
                    self._target = target

                def start(self):
                    if self._target:
                        self._target()

            # Simulate .gitignore already written on disk while apply_plan fails on workflow write.
            def partial_apply(p, *, cancel=None):
                p.exceptions.path.write_bytes(p.exceptions.after)
                raise OSError("workflow write denied")

            dash = SimpleNamespace(
                _ci_mutation_active=False,
                _ci_generation=2,
                _ci_cancel_event=None,
                _set_busy=mock.Mock(),
                status=_FakeVar(""),
                messages=queue.Queue(),
            )
            with mock.patch.object(ci, "apply_plan", side_effect=partial_apply), \
                    mock.patch.object(riri_gui.threading, "Thread", ImmediateThread):
                RiriDashboard._apply_reviewed_ci_plan(dash, 2, plan)
            kind, payload = dash.messages.get_nowait()
            self.assertEqual(kind, "ci_apply_error")
            self.assertIn("Partial update", payload[1])
            self.assertIn(".gitignore was updated", payload[1])
            self.assertIn("riri-ai-slices.yml remained unchanged", payload[1])

            # Uninstall TrashError never falls back to unlink and never edits .gitignore.
            wf = repo_root / ci.WORKFLOW_PATH
            wf.parent.mkdir(parents=True)
            wf_bytes = ci.render_workflow(ci.Caller("absent", None), "install", "main")
            wf.write_bytes(wf_bytes)
            u_repo = ci.Repository(repo_root, "owner/repo", "main", (), ci.parse_workflow(wf_bytes))
            u_plan = ci.plan_workflow(u_repo, "uninstall")
            with mock.patch.object(ci._Git, "run", return_value=(0, "https://github.com/owner/repo")), \
                    mock.patch.object(ci._Git, "mirrors", return_value=()), \
                    mock.patch.object(trash, "move_to_trash", side_effect=trash.TrashError("recycle bin unavailable")):
                with self.assertRaises(trash.TrashError):
                    ci.apply_plan(u_plan)
            self.assertEqual(wf.read_bytes(), wf_bytes)


class ExistingCleanAndJoinGuiTests(unittest.TestCase):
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
        self.assertEqual(
            build_clean_engine_args("C:/Reference/Splitter", recycle_bin=True, dry_run=True, output_base="C:/Reference"),
            ["clean", os.path.normpath("C:/Reference/Splitter"), "--recycle-bin", "--output-base", os.path.normpath("C:/Reference"), "--dry-run"],
        )
        formatted = format_clean_confirmation_text(plan)
        self.assertIn("Move to Recycle Bin", formatted)
        self.assertIn("part_14.py", formatted)

    def test_clean_passes_output_base_only_for_a_direct_child_use_subfolder(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "Reference"
            base.mkdir()
            for effective_folder, subfolder_text, expect_output_base in (
                (base / "Splitter", "Splitter", True),
                (base / "a" / "b", "a/b", False),
                (base, "", False),
            ):
                with self.subTest(folder=effective_folder):
                    dashboard = SimpleNamespace(
                        busy=False,
                        local_notice=SimpleNamespace(clear=mock.Mock(), set=mock.Mock()),
                        clean_to_recycle_bin=_FakeVar(True),
                        output=_FakeVar(str(base)),
                        output_subfolder_enabled=_FakeVar(True),
                        output_subfolder=_FakeVar(subfolder_text),
                        source=_FakeVar("source"),
                        _source_probe_token=4,
                        status=_FakeVar(""),
                        _log=mock.Mock(),
                        _run_engine=mock.Mock(),
                    )
                    with mock.patch("riri_splitter.gui.resolve_output_path", return_value=effective_folder):
                        RiriDashboard._clean(dashboard)
                    preview_args = dashboard._run_engine.call_args.args[0]
                    clean_args = dashboard.pending_clean["clean_args"]
                    self.assertEqual("--output-base" in preview_args, expect_output_base)
                    self.assertEqual("--output-base" in clean_args, expect_output_base)

    def test_doc_banner_check_and_manifest_free_pack_detection(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder) / "repo"
            repo.mkdir()
            (repo / "README.md").write_text("# My Repo\n", encoding="utf-8")
            (repo / "AGENTS.md").write_text("# Agents\nSee ai-code-slices/00_MAP.md\n", encoding="utf-8")
            res = check_repo_doc_banners(repo, "ai-code-slices")
            self.assertEqual(res["missing"], ["README.md"])
            self.assertEqual(res["linked"], ["AGENTS.md"])

            handoff = Path(folder) / "ai-code-slices"
            pack = handoff / "src__core"
            pack.mkdir(parents=True)
            (handoff / "00_MAP.md").write_text("# AI Code Slices Map — Riri v2.2\n", encoding="utf-8")
            (pack / "index.md").write_text("# `src/core.py`\n", encoding="utf-8")
            self.assertIn("AI-Only", detect_manifest_free_pack_error(pack) or "")
            (pack / "1_MANIFEST.json").write_text("{}", encoding="utf-8")
            self.assertIsNone(detect_manifest_free_pack_error(pack))

    def test_dialog_centering_clamps_to_screen(self) -> None:
        self.assertEqual(
            _centered_window_origin(160, 90, 900, 620, 500, 320, 1920, 1080),
            (360, 240),
        )
        self.assertEqual(
            _centered_window_origin(100, 100, 600, 400, 2200, 1400, 1920, 1080),
            (0, 0),
        )


class Slice2CHardeningRegressionTests(unittest.TestCase):
    def _launch(self) -> tuple[tk.Tk, RiriDashboard, Path]:
        root = _try_tk_root(self)
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        store_path = Path(td.name) / "RiriSplitter" / "profiles.json"
        patcher = mock.patch.object(riri_profiles, "config_path", return_value=store_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        dash = RiriDashboard(root)
        self.addCleanup(dash._destroy_window)
        _pump_dashboard_startup(root, dash)
        return root, dash, Path(td.name)

    def test_ci_refresh_race_and_repo_path_edit_invalidation(self) -> None:
        _root, dash, td = self._launch()
        dash._switch_workspace("ci")
        repo_a = td / "repo_a"
        repo_b = td / "repo_b"
        repo_a.mkdir()
        repo_b.mkdir()
        obj_a = ci.Repository(repo_a, "owner/a", "main", (), ci.Caller("absent", None))
        obj_b = ci.Repository(repo_b, "owner/b", "main", (), ci.Caller("absent", None))

        dash._ci_repo = obj_a
        dash._hydrate_ci_from_repo(obj_a)
        self.assertEqual(str(dash.ci_primary_btn.cget("state")), "normal")

        # Editing ci_repo_path immediately invalidates _ci_repo and disables dependent actions.
        dash.ci_repo_path.set(str(repo_b))
        self.assertIsNone(dash._ci_repo)
        self.assertEqual(str(dash.ci_primary_btn.cget("state")), "disabled")
        self.assertEqual(str(dash.ci_preview_btn.cget("state")), "disabled")

        # A -> B refresh race: stale A result must be ignored; B hydrates cleanly.
        gen_a = dash._ci_generation + 1
        dash._ci_generation = gen_a + 1
        dash.messages.put(("ci_inspect_done", (gen_a, obj_a, None)))
        dash.messages.put(("ci_inspect_done", (gen_a + 1, obj_b, None)))
        dash._drain_pending_messages()
        self.assertEqual(dash._ci_repo, obj_b)
        self.assertEqual(dash.ci_slug_var.get(), "github.com/owner/b")

        # Inspection failure clears _ci_repo and disables actions.
        dash.messages.put(("ci_inspect_error", (dash._ci_generation, "git broken")))
        dash._drain_pending_messages()
        self.assertIsNone(dash._ci_repo)
        self.assertEqual(str(dash.ci_primary_btn.cget("state")), "disabled")
        dash._on_close()

    def test_ci_plan_post_compute_cancel_and_single_terminal_outcome(self) -> None:
        _root, dash, td = self._launch()
        dash._switch_workspace("ci")
        repo_dir = td / "repo"
        repo_dir.mkdir()
        repo = ci.Repository(repo_dir, "owner/repo", "main", (), ci.Caller("absent", None))
        dash._ci_repo = repo
        dash._hydrate_ci_from_repo(repo)
        plan = ci.WorkflowPlan(
            root=repo_dir,
            action="install",
            workflow=ci.Change(repo_dir / ci.WORKFLOW_PATH, None, b"name: x\n"),
            slug="owner/repo",
            sync="untracked",
        )

        class ImmediateThread:
            def __init__(self, target=None, daemon=False):
                self._target = target

            def start(self):
                if self._target:
                    self._target()

        # Simulate cancellation occurring right after plan_workflow finishes before returning.
        def plan_and_cancel(*_args, cancel=None, **_kwargs):
            cancel.set()
            return plan

        with mock.patch.object(ci, "plan_workflow", side_effect=plan_and_cancel), \
                mock.patch.object(riri_gui.threading, "Thread", ImmediateThread), \
                mock.patch.object(riri_gui, "PlanSheet") as sheet_cls:
            dash._drain_pending_messages()
            dash._start_ci_plan("install")
            self.assertTrue(dash.busy)
            events = []
            while not dash.messages.empty():
                events.append(dash.messages.get_nowait())
            plan_events = [(k, p) for (k, p) in events if k == "ci_plan_outcome"]
            self.assertEqual(len(plan_events), 1)
            kind, payload = plan_events[0]
            self.assertEqual(payload[1], "CANCELLED")
            dash.messages.put((kind, payload))
            dash._drain_pending_messages()
        sheet_cls.assert_not_called()
        self.assertFalse(dash.busy)

        # Non-owning operation_id cannot release busy held by active operation.
        dash._active_operation_id = 42
        dash.busy = True
        self.assertFalse(dash._release_busy(41))
        self.assertTrue(dash.busy)
        self.assertTrue(dash._release_busy(42))
        self.assertFalse(dash.busy)

        # Banner worker captures generation/root/settings at dispatch time and ignores stale results.
        dash._ci_generation = 10
        dash.messages.put(("ci_doc_banner_done", (9, str(repo_dir.resolve()), dash._ci_settings_key(ci.CISettings()), {"reminder": "stale"})))
        with mock.patch.object(dash, "_log") as log_mock:
            dash._drain_pending_messages()
        log_mock.assert_not_called()
        dash._on_close()

    def test_secret_warning_obligation_survives_budget_edit_until_complete_preview(self) -> None:
        _root, dash, td = self._launch()
        dash._switch_workspace("ci")
        repo_dir = td / "repo"
        repo_dir.mkdir()
        repo = ci.Repository(repo_dir, "owner/repo", "main", (), ci.Caller("absent", None))
        dash._ci_repo = repo
        dash._hydrate_ci_from_repo(repo)
        # Never-warned repo allows write without upfront preview.
        self.assertEqual(str(dash.ci_primary_btn.cget("state")), "normal")

        # Complete preview detects secret -> blocks write.
        key1 = dash._ci_settings_key(dash._ci_settings_from_ui())
        with mock.patch.object(riri_gui.threading, "Thread"):
            dash._show_ci_preview(
                {
                    "selected_file_count": 2,
                    "split_file_count": 1,
                    "projected_parts": 2,
                    "inventory_complete": True,
                    "secret_warnings": [{"canonical_path": ".env", "line": 1, "pattern_name": "key"}],
                },
                key1,
            )
        self.assertEqual(str(dash.ci_primary_btn.cget("state")), "disabled")

        # Editing budget must NOT clear stale_previously_warned or re-enable write.
        dash.ci_max_lines.set("700")
        self.assertTrue(dash._ci_secret_stale_obligation)
        self.assertEqual(str(dash.ci_primary_btn.cget("state")), "disabled")

        # Incomplete preview with 0 warnings must NOT clear stale_previously_warned.
        key2 = dash._ci_settings_key(dash._ci_settings_from_ui())
        with mock.patch.object(riri_gui.threading, "Thread"):
            dash._show_ci_preview(
                {
                    "selected_file_count": 2,
                    "split_file_count": 1,
                    "projected_parts": 2,
                    "inventory_complete": False,
                    "secret_warnings": [],
                },
                key2,
            )
        self.assertTrue(dash._ci_secret_stale_obligation)
        self.assertEqual(str(dash.ci_primary_btn.cget("state")), "disabled")

        # Fresh complete preview with 0 warnings resolves the obligation.
        with mock.patch.object(riri_gui.threading, "Thread"):
            dash._show_ci_preview(
                {
                    "selected_file_count": 2,
                    "split_file_count": 1,
                    "projected_parts": 2,
                    "inventory_complete": True,
                    "secret_warnings": [],
                },
                key2,
            )
        self.assertFalse(dash._ci_secret_stale_obligation)
        self.assertEqual(str(dash.ci_primary_btn.cget("state")), "normal")
        dash._on_close()

    def test_clean_plan_sheet_untruncated_and_identity_bound(self) -> None:
        tk_root = _try_tk_root(self, mapped=True)
        plan = {
            "schema_version": 1,
            "mode": "normal",
            "status": "ready",
            "delete_mode": "recycle_bin",
            "target_root": str(Path(tempfile.gettempdir()).resolve() / "out"),
            "will_remove_subfolder": True,
            "targets": [f"target_{i}.py" for i in range(20)],
            "restore_in_place": [{"path": f"doc_{i}.md", "reason": "strip"} for i in range(18)],
            "preserved": [{"path": f"keep_{i}.txt", "reason": "extra"} for i in range(17)],
            "message": "Review complete list.",
        }
        body = format_clean_confirmation_text(plan)
        self.assertNotIn("... and", body)
        self.assertIn("target_19.py", body)
        self.assertIn("doc_17.md", body)
        self.assertIn("keep_16.txt", body)

        sheet = CleanPlanSheet(tk_root, body=body, plan=plan, tracked_warning=True)
        self.addCleanup(sheet._decline)
        tk_root.update()
        text_contents = sheet.text_box.get("1.0", "end-1c")
        self.assertIn("target_19.py", text_contents)
        self.assertIn("doc_17.md", text_contents)
        self.assertIn("keep_16.txt", text_contents)
        sheet._decline()

        # Root/mode mismatch must refuse before opening CleanPlanSheet.
        dash = SimpleNamespace(
            _closing=False,
            _source_probe_token=1,
            source=_FakeVar("src"),
            pending_clean={
                "workspace": "local",
                "token": 1,
                "raw": "src",
                "expected_target_root": str(Path(tempfile.gettempdir()).resolve() / "expected"),
                "expected_delete_mode": "recycle_bin",
                "expected_mode": "normal",
                "clean_args": ["clean", "expected", "--recycle-bin", "--yes"],
                "clean_label": "clean",
            },
            local_notice=SimpleNamespace(set=mock.Mock()),
            ci_notice=SimpleNamespace(set=mock.Mock()),
            status=_FakeVar(""),
        )
        with mock.patch.object(riri_gui, "CleanPlanSheet") as sheet_cls:
            RiriDashboard._show_clean_preview(dash, "clean_preview", 0, plan)
        sheet_cls.assert_not_called()
        dash.local_notice.set.assert_called_once()

    def test_partial_write_notice_survives_post_apply_refresh(self) -> None:
        root, dash, td = self._launch()
        dash._switch_workspace("ci")
        repo_dir = td / "repo"
        repo_dir.mkdir()
        repo = ci.Repository(repo_dir, "owner/repo", "main", (), ci.Caller("absent", None))
        dash._ci_repo = repo
        dash._hydrate_ci_from_repo(repo)
        gen = dash._ci_generation

        with mock.patch.object(ci, "inspect_repository", return_value=repo):
            dash.messages.put((
                "ci_apply_error",
                (gen, "Write denied. Partial update: .gitignore was updated, while riri-ai-slices.yml remained unchanged.", 7, "FAILED", " Partial update: .gitignore was updated, while riri-ai-slices.yml remained unchanged."),
            ))
            dash._drain_pending_messages()
            for _ in range(20):
                root.update()
                dash._drain_pending_messages()
                if dash._ci_repo is not None:
                    break
        self.assertIn("Partial update", dash.ci_partial_write_notice._text.get())
        self.assertIn(".gitignore was updated", dash.ci_partial_write_notice._text.get())
        dash._on_close()

    def test_wrapping_button_bar_independent_rows_and_scoped_wheel_bindings(self) -> None:
        root = _try_tk_root(self, mapped=True)
        bar = WrappingButtonBar(root)
        bar.pack(fill="x")
        widths = (60, 60, 60, 220, 70)
        buttons = []
        for idx, w in enumerate(widths):
            btn = bar.add_button(ttk.Button(bar, text=f"B{idx}", width=max(4, w // 8)))
            buttons.append(btn)
        root.geometry("280x240+40+40")
        root.update_idletasks()
        bar._perform_relayout(force=True)
        root.update()
        # Independent row frames: row 0 buttons don't inherit row 1's wide button width.
        self.assertGreaterEqual(len(bar._row_frames), 2)
        for btn in buttons:
            self.assertLessEqual(btn.winfo_x() + btn.winfo_width(), 280)

        # Scoped wheel bindings: no bind_all, two containers don't clobber, nested Text is skipped.
        with mock.patch.object(tk.Canvas, "bind_all") as bind_all_mock, \
                mock.patch.object(tk.Canvas, "unbind_all") as unbind_all_mock:
            sf1 = ScrollableFrame(root, initial_height=80)
            sf2 = ScrollableFrame(root, initial_height=80)
            nested_text = tk.Text(sf1.inner, height=3)
            lbl1 = ttk.Label(sf1.inner, text="inside")
            sf1.bind_wheel_scope()
            sf2.bind_wheel_scope()
            bind_all_mock.assert_not_called()
            unbind_all_mock.assert_not_called()
            self.assertIn(sf1._wheel_tag, lbl1.bindtags())
            self.assertNotIn(sf1._wheel_tag, nested_text.bindtags())
            self.assertNotEqual(sf1._wheel_tag, sf2._wheel_tag)
            self.assertFalse(sf1._can_scroll_event(SimpleNamespace(widget=nested_text)))

    def test_timer_cancellation_stdin_devnull_and_bounded_child_reap(self) -> None:
        root, dash, _td = self._launch()
        self.assertTrue(dash.startup_complete)
        dash.source.set(str(Path(__file__).resolve()))
        self.assertIsNotNone(dash._source_probe_after)
        self.assertTrue(dash._after_ids)

        fake_proc = SimpleNamespace(
            poll=mock.Mock(side_effect=[None, None, 0]),
            terminate=mock.Mock(),
            kill=mock.Mock(),
            wait=mock.Mock(return_value=0),
            stdout=iter([]),
        )
        with mock.patch.object(riri_gui.subprocess, "Popen", return_value=fake_proc) as popen_mock:
            dash._run_engine(["verify", str(Path(__file__).resolve().parent)], "verify")
        self.assertIs(popen_mock.call_args.kwargs["stdin"], subprocess.DEVNULL)

        # Inject a live child to verify _destroy_window terminates/reaps before root.destroy.
        live_proc = SimpleNamespace(
            poll=mock.Mock(return_value=None),
            terminate=mock.Mock(),
            kill=mock.Mock(),
            wait=mock.Mock(return_value=-9),
        )
        with dash._process_lock:
            dash._tracked_processes[id(live_proc)] = live_proc
        dash._destroy_window()
        live_proc.terminate.assert_called_once()
        live_proc.kill.assert_called_once()
        self.assertFalse(dash._after_ids)


class GuiVisibilityAndDpiRegressionTests(unittest.TestCase):
    @staticmethod
    def _pump_events(root: tk.Tk) -> None:
        flags = _tkinter.ALL_EVENTS | _tkinter.IDLE_EVENTS | _tkinter.DONT_WAIT
        for _ in range(10000):
            if not root.tk.dooneevent(flags):
                return
        raise AssertionError("Tk event queue did not settle; possible Configure oscillation.")

    def _pump_startup(self, root: tk.Tk, dashboard: RiriDashboard) -> None:
        import time

        for _ in range(80):
            self._pump_events(root)
            if getattr(dashboard, "startup_complete", False):
                break
            time.sleep(0.01)
        self.assertTrue(
            getattr(dashboard, "startup_complete", False),
            "Dashboard startup_complete marker was not reached.",
        )
        self._pump_events(root)

    def _launch_mapped(self) -> tuple[tk.Tk, RiriDashboard, Path]:
        root = _try_tk_root(self, mapped=True)
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        store_path = Path(td.name) / "RiriSplitter" / "profiles.json"
        patcher = mock.patch.object(riri_profiles, "config_path", return_value=store_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        dash = RiriDashboard(root)
        self.addCleanup(dash._destroy_window)
        self._pump_startup(root, dash)
        root.minsize(480, 500)
        root.geometry("560x760+40+40")
        self._pump_events(root)
        return root, dash, Path(td.name)

    def _assert_bar_visible_without_overlap(self, root: tk.Tk, bar: WrappingButtonBar) -> None:
        self.assertTrue(bar.winfo_ismapped(), f"{bar!r} is not mapped")
        self.assertTrue(bar._row_frames, f"{bar!r} has no laid-out rows")
        rectangles: list[tuple[tk.Widget, int, int, int, int]] = []
        for widget in bar._items:
            self.assertTrue(widget.winfo_ismapped(), f"{widget!r} is occluded or unmapped")
            x1 = int(widget.winfo_rootx())
            y1 = int(widget.winfo_rooty())
            x2 = x1 + int(widget.winfo_width())
            y2 = y1 + int(widget.winfo_height())
            self.assertGreater(x2, x1)
            self.assertGreater(y2, y1)
            rectangles.append((widget, x1, y1, x2, y2))
            center_y = (y1 + y2) // 2
            row = min(
                bar._row_frames,
                key=lambda frame: abs(
                    center_y - (int(frame.winfo_rooty()) + int(frame.winfo_height()) // 2)
                ),
            )
            stacking = bar.winfo_children()
            self.assertIn(row, stacking)
            self.assertIn(widget, stacking)
            self.assertTrue(
                stacking.index(row) < stacking.index(widget),
                f"{widget!r} is stacked below its row frame",
            )
        for index, first in enumerate(rectangles):
            for second in rectangles[index + 1:]:
                overlap = (
                    first[1] < second[3]
                    and second[1] < first[3]
                    and first[2] < second[4]
                    and second[2] < first[4]
                )
                self.assertFalse(overlap, f"{first[0]!r} overlaps {second[0]!r} in {bar!r}")

    def test_all_six_dashboard_bars_survive_real_resizes_and_dynamic_labels(self) -> None:
        root, dash, _td = self._launch_mapped()
        dash._switch_workspace("local")
        self._pump_events(root)
        local_bars = (dash.local_actions_bar, dash.profile_preset_bar)
        for bar in local_bars:
            self._assert_bar_visible_without_overlap(root, bar)

        dash.local_action_buttons[0].configure(text="Preview with updated file projections")
        dash.local_actions_bar.relayout()
        dash.profiles[0]["name"] = "LongName42"
        with mock.patch.object(
            dash.profile_preset_bar, "relayout", wraps=dash.profile_preset_bar.relayout,
        ) as profile_relayout:
            dash._update_profile_buttons()
            profile_relayout.assert_called_once()
        self._pump_events(root)
        for bar in local_bars:
            self._assert_bar_visible_without_overlap(root, bar)

        local_narrow_rows = {id(bar): len(bar._row_frames) for bar in local_bars}
        root.geometry("1040x760+40+40")
        self._pump_events(root)
        for bar in local_bars:
            self._assert_bar_visible_without_overlap(root, bar)
            self.assertLessEqual(len(bar._row_frames), local_narrow_rows[id(bar)])

        dash._detected_git_root = None
        dash._ci_suppress_dirty = True
        dash.ci_repo_path.set("")
        dash._ci_suppress_dirty = False
        dash._switch_workspace("ci")
        dash.ci_secret_frame.grid()
        root.geometry("560x760+40+40")
        self._pump_events(root)
        ci_bars = (
            dash.ci_actions_bar,
            dash.ci_settings_bar,
            dash.ci_util_bar,
            dash.ci_secret_bar,
        )
        for bar in ci_bars:
            self._assert_bar_visible_without_overlap(root, bar)

        dash.ci_primary_btn.configure(text="stale placeholder label")
        with mock.patch.object(
            dash.ci_actions_bar, "relayout", wraps=dash.ci_actions_bar.relayout,
        ) as ci_relayout:
            dash._refresh_ci_capabilities()
            ci_relayout.assert_called_once()
        with mock.patch.object(
            dash.ci_actions_bar, "relayout", wraps=dash.ci_actions_bar.relayout,
        ) as ci_relayout:
            dash._refresh_ci_capabilities()
            ci_relayout.assert_not_called()
        dash.ci_primary_btn.configure(text="Install and review the complete workflow configuration")
        dash.ci_actions_bar.relayout()
        dash.ci_doc_banner_combo.configure(width=24)
        dash.ci_settings_bar.relayout()
        dash.ci_copy_cli_btn.configure(text="Copy a complete offline CLI command")
        dash.ci_util_bar.relayout()
        dash.ci_secret_ack_check.configure(
            text="I reviewed every flagged path and confirm that no secrets will be published"
        )
        dash.ci_secret_bar.relayout()
        self._pump_events(root)
        for bar in ci_bars:
            self._assert_bar_visible_without_overlap(root, bar)

        ci_narrow_rows = {id(bar): len(bar._row_frames) for bar in ci_bars}
        root.geometry("1040x760+40+40")
        self._pump_events(root)
        for bar in ci_bars:
            self._assert_bar_visible_without_overlap(root, bar)
            self.assertLessEqual(len(bar._row_frames), ci_narrow_rows[id(bar)])

        root.geometry("560x760+40+40")
        self._pump_events(root)
        for bar in ci_bars:
            self._assert_bar_visible_without_overlap(root, bar)

    def test_inline_notice_recomputes_text_width_when_actions_change_in_place(self) -> None:
        root = _try_tk_root(self, mapped=True)
        root.geometry("620x260+40+40")
        notice = InlineNotice(root, dismissible=True)
        notice.pack(fill="x", padx=12, pady=12)
        message = "This is a long actionable notice that must wrap inside its text column. " * 8

        notice.set("warning", message)
        self._pump_events(root)
        no_action_width = int(notice._label.winfo_width())
        self.assertGreater(no_action_width, 100)
        self.assertLessEqual(int(notice._label.cget("wraplength")), no_action_width)

        notice.set(
            "warning", message,
            action_text="Open the relevant documentation and retry",
            action_cmd=lambda: None,
        )
        self._pump_events(root)
        action_width = int(notice._label.winfo_width())
        self.assertLess(action_width, no_action_width)
        self.assertLessEqual(int(notice._label.cget("wraplength")), action_width)
        self.assertLess(
            int(notice._label.winfo_rootx()) + action_width,
            int(notice._actions.winfo_rootx()),
        )

        notice.set(
            "warning", message,
            action_text="Open a much longer troubleshooting guide and instructions",
            action_cmd=lambda: None,
        )
        self._pump_events(root)
        longer_action_width = int(notice._label.winfo_width())
        self.assertLess(longer_action_width, action_width)
        self.assertLessEqual(int(notice._label.cget("wraplength")), longer_action_width)

        notice.set("info", message)
        self._pump_events(root)
        restored_width = int(notice._label.winfo_width())
        self.assertGreater(restored_width, longer_action_width)
        self.assertLessEqual(int(notice._label.cget("wraplength")), restored_width)

    def test_status_uninstall_and_clean_labels_follow_actual_dpi_widths(self) -> None:
        root, dash, td = self._launch_mapped()
        dash._detected_git_root = None
        dash._ci_suppress_dirty = True
        dash.ci_repo_path.set("")
        dash._ci_suppress_dirty = False
        dash._switch_workspace("ci")
        dash.ci_slug_var.set("github.com/owner/" + "repository-name-" * 12)
        dash.ci_workflow_var.set("workflow-" * 24)
        root.geometry("720x760+40+40")
        self._pump_events(root)
        status_wraps_narrow = []
        for label in dash._ci_status_labels:
            width = int(label.winfo_width())
            wrap = int(label.cget("wraplength"))
            self.assertGreater(width, 40)
            self.assertLessEqual(wrap, width)
            status_wraps_narrow.append(wrap)

        root.geometry("1040x760+40+40")
        self._pump_events(root)
        status_wraps_wide = []
        for label in dash._ci_status_labels:
            width = int(label.winfo_width())
            wrap = int(label.cget("wraplength"))
            self.assertLessEqual(wrap, width)
            status_wraps_wide.append(wrap)
        self.assertGreater(max(status_wraps_wide), max(status_wraps_narrow))

        repo_root = td / "repo"
        repo_root.mkdir()
        repo = ci.Repository(
            repo_root,
            "owner/" + "long-repository-slug-" * 8,
            "main",
            (),
            ci.Caller("absent", None),
        )
        uninstall = UninstallPlanSheet(
            root,
            repo,
            explicit_branch="main",
            copy_callback=mock.Mock(),
            open_actions_callback=mock.Mock(),
            refresh_mirrors_callback=mock.Mock(),
            apply_uninstall_callback=mock.Mock(),
        )
        uninstall.geometry("680x560+60+60")
        self._pump_events(root)
        uninstall_labels = (
            uninstall.step1_heading_label,
            uninstall.warning_label,
            uninstall.mirror_status_label,
            uninstall.step2_heading_label,
            uninstall.target_path_label,
        )
        uninstall_narrow = []
        for label in uninstall_labels:
            width = int(label.winfo_width())
            wrap = int(label.cget("wraplength"))
            self.assertGreater(width, 40)
            self.assertLessEqual(wrap, width)
            uninstall_narrow.append(wrap)
        uninstall.geometry("920x560+60+60")
        self._pump_events(root)
        uninstall_wide = []
        for label in uninstall_labels:
            width = int(label.winfo_width())
            wrap = int(label.cget("wraplength"))
            self.assertLessEqual(wrap, width)
            uninstall_wide.append(wrap)
        self.assertGreater(max(uninstall_wide), max(uninstall_narrow))
        uninstall._close_sheet()

        plan = {
            "schema_version": 1,
            "mode": "normal",
            "status": "ready",
            "delete_mode": "recycle_bin",
            "target_root": str(repo_root / ("long-output-folder-" * 8)),
            "will_remove_subfolder": True,
            "targets": ["one.py"],
            "preserved": [],
            "message": "Review every target before continuing.",
        }
        clean = CleanPlanSheet(root, body="Review all planned cleanup targets.", plan=plan, tracked_warning=True)
        clean.geometry("620x520+80+80")
        self._pump_events(root)
        clean_labels = (clean.header_label, clean.warning_label)
        clean_narrow = []
        for label in clean_labels:
            width = int(label.winfo_width())
            wrap = int(label.cget("wraplength"))
            self.assertGreater(width, 40)
            self.assertLessEqual(wrap, width)
            clean_narrow.append(wrap)
        clean.geometry("900x520+80+80")
        self._pump_events(root)
        clean_wide = []
        for label in clean_labels:
            width = int(label.winfo_width())
            wrap = int(label.cget("wraplength"))
            self.assertLessEqual(wrap, width)
            clean_wide.append(wrap)
        self.assertGreater(max(clean_wide), max(clean_narrow))
        clean._decline()


class SecretObligationAndCleanAllowlistRegressionTests(unittest.TestCase):
    def _fake_dashboard(self, warned_root: Path) -> tuple[SimpleNamespace, list[dict[str, object]]]:
        warnings: list[dict[str, object]] = [
            {"canonical_path": ".env", "line": 1, "pattern_name": "key"},
        ]
        fake = SimpleNamespace(
            _ci_suppress_dirty=False,
            _closing=False,
            _ci_cancel_event=None,
            _ci_mutation_active=False,
            _uninstall_refresh_cancel=None,
            _ci_generation=7,
            _ci_repo=object(),
            _ci_preview_binding=(7, str(warned_root), "settings"),
            _ci_secret_warnings=list(warnings),
            _ci_secret_ack_binding=(7, str(warned_root), "settings", "digest"),
            _ci_secret_stale_obligation=False,
            _ci_secret_repo_root=riri_gui._canonical_path_str(warned_root),
            ci_secret_ack=_FakeVar(True),
            ci_preview_metrics={"selected": _FakeVar("2")},
            ci_preview_note=_FakeVar("preview"),
            ci_secret_label=SimpleNamespace(configure=mock.Mock()),
            ci_secret_ack_check=SimpleNamespace(configure=mock.Mock()),
            ci_secret_frame=SimpleNamespace(grid=mock.Mock(), grid_remove=mock.Mock()),
            ci_notice=SimpleNamespace(clear=mock.Mock(), set=mock.Mock()),
            status=SimpleNamespace(set=mock.Mock()),
            _clear_ci_status_card=mock.Mock(),
            _refresh_ci_capabilities=mock.Mock(),
            _ci_config_dir=mock.Mock(return_value=warned_root.parent),
            _register_cancel_event=mock.Mock(side_effect=lambda event: event),
            messages=SimpleNamespace(put=mock.Mock()),
        )
        fake._invalidate_ci_preview_and_secret_ack = (
            lambda **kwargs: RiriDashboard._invalidate_ci_preview_and_secret_ack(fake, **kwargs)
        )
        return fake, warnings

    def _assert_workflow_writes_disabled(self, fake: SimpleNamespace) -> None:
        active_repo = SimpleNamespace(
            root=Path("/repo"),
            slug="owner/repo",
            duplicates=(),
            default_branch="main",
            legacy=(),
            caller=SimpleNamespace(
                ownership="absent",
                branch="main",
                warnings=(),
                reason="",
            ),
        )
        caps = compute_ci_capabilities(
            active_repo,
            secret_warning_count=len(fake._ci_secret_warnings),
            secret_acked=False,
            stale_previously_warned=bool(fake._ci_secret_stale_obligation),
        )
        self.assertFalse(caps["primary_enabled"])

    def test_path_edit_and_pre_resolution_refresh_preserve_secret_obligation(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            warned_root = Path(folder) / "warned"
            selected_root = Path(folder) / "selected"
            warned_root.mkdir()
            selected_root.mkdir()
            fake, warnings = self._fake_dashboard(warned_root)

            RiriDashboard._on_ci_repo_path_edited(fake)
            self.assertEqual(fake._ci_secret_warnings, warnings)
            self.assertTrue(fake._ci_secret_stale_obligation)
            self.assertEqual(fake._ci_secret_repo_root, riri_gui._canonical_path_str(warned_root))
            self.assertFalse(fake.ci_secret_ack.get())
            fake.ci_secret_ack_check.configure.assert_called_with(state="disabled")
            self._assert_workflow_writes_disabled(fake)

            with mock.patch.object(riri_gui.threading, "Thread") as thread_cls:
                RiriDashboard._ci_refresh_repository(fake, selected_root, remember=False)
            self.assertEqual(fake._ci_secret_warnings, warnings)
            self.assertTrue(fake._ci_secret_stale_obligation)
            self.assertEqual(fake._ci_secret_repo_root, riri_gui._canonical_path_str(warned_root))
            self._assert_workflow_writes_disabled(fake)
            thread_cls.assert_called_once()

    def test_inspect_error_preserves_secret_obligation_without_tk(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            warned_root = Path(folder) / "warned"
            warned_root.mkdir()
            fake, warnings = self._fake_dashboard(warned_root)
            RiriDashboard._handle_ci_inspect_error(fake, "repository probe failed")
            self.assertIsNone(fake._ci_repo)
            self.assertEqual(fake._ci_secret_warnings, warnings)
            self.assertTrue(fake._ci_secret_stale_obligation)
            self.assertEqual(fake._ci_secret_repo_root, riri_gui._canonical_path_str(warned_root))
            fake.ci_notice.set.assert_called_once_with("error", "repository probe failed")
            fake._clear_ci_status_card.assert_called_once_with("Inspection failed")
            self._assert_workflow_writes_disabled(fake)

    def test_rootless_and_same_root_inspection_preserve_but_different_root_resolves(self) -> None:
        warnings = [{"canonical_path": ".env", "line": 1, "pattern_name": "key"}]
        warned_root = "/repo/warned"
        preserved = riri_gui._resolve_ci_secret_warning_obligation(
            warnings, True, warned_root, "",
        )
        self.assertEqual(preserved, (warnings, True, warned_root, False))
        same_root = riri_gui._resolve_ci_secret_warning_obligation(
            warnings, True, warned_root, warned_root,
        )
        self.assertEqual(same_root, (warnings, True, warned_root, False))

        different_root = riri_gui._resolve_ci_secret_warning_obligation(
            warnings, True, warned_root, "/repo/other",
        )
        self.assertEqual(different_root, ([], False, "/repo/other", True))

        no_obligation = riri_gui._resolve_ci_secret_warning_obligation(
            [], False, warned_root, "/repo/new",
        )
        self.assertEqual(no_obligation, ([], False, "/repo/new", False))

    def test_clean_allowlist_requires_one_deletion_mode_and_keeps_ci_recycle_bin_only(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, "exactly one"):
                assert_safe_subprocess_args(["clean", folder, "--yes"])
            with self.assertRaisesRegex(ValueError, "exactly one"):
                assert_safe_subprocess_args(["clean", folder, "--recycle-bin", "--permanent-delete"])
            assert_safe_subprocess_args(["clean", folder, "--recycle-bin", "--dry-run"])
            assert_safe_subprocess_args(["clean", folder, "--permanent-delete", "--yes"])

            with self.assertRaisesRegex(ValueError, "locked to --recycle-bin"):
                RiriDashboard._run_engine(
                    SimpleNamespace(_closing=False, busy=False),
                    ["clean", folder, "--permanent-delete"],
                    "ci_legacy_clean_preview",
                    workspace="ci",
                )
            with self.assertRaisesRegex(ValueError, "exactly one"):
                RiriDashboard._run_engine(
                    SimpleNamespace(_closing=False, busy=False),
                    ["clean", folder],
                    "ci_legacy_clean_preview",
                    workspace="ci",
                )


if __name__ == "__main__":
    unittest.main()
