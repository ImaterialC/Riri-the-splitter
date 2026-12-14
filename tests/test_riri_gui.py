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
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest import mock

import riri_splitter.gui as riri_gui
from riri_splitter import profiles as riri_profiles
from riri_splitter import repo_ci_workflow as ci
from riri_splitter.dnd import single_drop_path
from riri_splitter.gui import (
    LogDrawer,
    RiriDashboard,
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


def _try_tk_root(testcase: unittest.TestCase) -> tk.Tk:
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        testcase.skipTest(f"Tk display unavailable: {exc}")
    root.withdraw()
    return root


def _pump_dashboard_startup(root: tk.Tk, dashboard: RiriDashboard) -> None:
    import time

    for _ in range(30):
        root.update()
        if getattr(dashboard, "profile_ready", False) and hasattr(dashboard, "ci_primary_btn"):
            break
        time.sleep(0.015)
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

        # Unacknowledged secret warnings -> blocks write until acked
        c_sec_unacked = compute_ci_capabilities(absent, secret_warning_count=2, secret_acked=False)
        self.assertFalse(c_sec_unacked["primary_enabled"])
        c_sec_acked = compute_ci_capabilities(absent, secret_warning_count=2, secret_acked=True)
        self.assertTrue(c_sec_acked["primary_enabled"])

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
        _pump_dashboard_startup(root, dashboard)
        return td, root, dashboard, appdata / "RiriSplitter" / "profiles.json"

    def test_ci_only_session_performs_zero_profile_writes_and_preserves_missing_or_existing(self) -> None:
        # Case 1: Missing profiles.json remains missing (and no .lock) after CI-only session.
        _td1, root1, dash1, store1 = self._launch_with_temp_appdata()
        self.assertFalse(store1.exists())
        dash1._switch_workspace("ci")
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
        root.update_idletasks()
        root.update()
        self.assertLessEqual(root.winfo_reqheight(), root.minsize()[1])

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
            root_dir = Path(folder)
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
                _ci_mutation_active=False,
                _ci_repo=repo,
                _ci_generation=9,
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
            with mock.patch.object(riri_gui.messagebox, "askyesno", return_value=False) as ask:
                RiriDashboard._show_clean_preview(dash, "ci_legacy_clean_preview", 0, plan)
            ask.assert_called_once()
            self.assertIn("GIT WARNING", ask.call_args.args[1])

    def test_uninstall_sheet_gates_step2_on_verified_mirror_absence_only(self) -> None:
        tk_root = _try_tk_root(self)
        self.addCleanup(tk_root.destroy)
        with tempfile.TemporaryDirectory() as folder:
            repo_root = Path(folder)
            wf = repo_root / ci.WORKFLOW_PATH
            wf.parent.mkdir(parents=True)
            wf.write_bytes(ci.render_workflow(ci.Caller("absent", None), "install", "main"))

            for mirrors, expected_state in ((None, "disabled"), (("ai-slices",), "disabled"), (("pr4-ai-slices",), "disabled"), ((), "normal")):
                repo = ci.Repository(repo_root, "owner/repo", "main", mirrors, ci.parse_workflow(wf.read_bytes()))
                sheet = riri_gui.UninstallPlanSheet(
                    tk_root,
                    repo,
                    explicit_branch="",
                    copy_callback=mock.Mock(),
                    open_actions_callback=mock.Mock(),
                    refresh_mirrors_callback=mock.Mock(),
                    apply_uninstall_callback=mock.Mock(),
                )
                self.assertEqual(str(sheet.remove_button.cget("state")), expected_state)
                sheet._close_sheet()

    def test_partial_apply_outcome_and_uninstall_trash_error_fail_closed(self) -> None:
        from riri_splitter import trash

        with tempfile.TemporaryDirectory() as folder:
            repo_root = Path(folder)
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


if __name__ == "__main__":
    unittest.main()
