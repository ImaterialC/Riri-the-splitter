from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from riri_splitter import engine, repo_inventory
from riri_splitter.repo_scope import manual_repository_scope


class RepositoryInventoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.base = Path(self._temporary.name)

    def make_scope(self, *, git: bool = True, root: Path | None = None):
        root = root or (self.base / "project")
        root.mkdir(parents=True, exist_ok=True)
        if git:
            (root / ".git").mkdir(exist_ok=True)
        if git:
            scope = SimpleNamespace(
                repository_root=root.resolve(),
                scan_scope=root.resolve(),
                handoff_root=(root / "riri-ai-handoff").resolve(),
                is_git_repo=True,
                notice="",
            )
        else:
            scope = manual_repository_scope(root)
        return root, scope

    @staticmethod
    def args(**overrides):
        values = {
            "threshold_lines": 300,
            "threshold_bytes": 32 * 1024,
            "max_lines": 600,
            "max_bytes": 64 * 1024,
            "max_tokens": 9000,
            "target_parts": None,
            "max_file_mb": 128,
            "encoding": "auto",
            "extensions": {".py"},
            "all_extensions": False,
            "include_sensitive": False,
            "include_untracked": False,
            "no_gitignore": False,
            "no_recursive": False,
            "ignore": [],
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    @unittest.skipUnless(sys.platform == "darwin", "macOS system root aliases are platform-specific")
    def test_macos_temp_root_alias_passes_inventory_ancestor_preflight(self) -> None:
        repo_inventory._assert_no_reparse_points(Path("/var/tmp"), require_exists=True)

    def build_fallback(self, scope, args=None):
        with mock.patch.object(repo_inventory, "_resolve_git_executable", return_value=None):
            return repo_inventory.build_repository_plan(
                scope, args or self.args(), engine_module=engine
            )

    def init_real_git_repo(self, root: Path, *, force_paths: tuple[str, ...] = ()) -> None:
        git = shutil.which("git")
        if git is None:
            self.skipTest("Git executable is unavailable.")
        git_env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
        subprocess.run(
            [git, "init", "-q"], cwd=root, check=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=git_env,
        )
        subprocess.run(
            [git, "config", "--local", "user.name", "Riri Inventory Tests"],
            cwd=root, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=git_env,
        )
        subprocess.run(
            [git, "config", "--local", "user.email", "riri-inventory-tests@example.invalid"],
            cwd=root, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=git_env,
        )
        subprocess.run(
            [git, "add", "--", "."], cwd=root, check=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=git_env,
        )
        if force_paths:
            subprocess.run(
                [git, "add", "-f", "--", *force_paths], cwd=root, check=True,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=git_env,
            )
        subprocess.run(
            [git, "-c", "commit.gpgsign=false", "commit", "-qm", "Real Git integration fixture"],
            cwd=root, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=git_env,
        )

    @staticmethod
    def snapshot(root: Path) -> tuple[tuple[str, int], ...]:
        items = []
        for path in sorted(root.rglob("*")):
            if path.is_file():
                items.append((path.relative_to(root).as_posix(), path.stat().st_size))
            else:
                items.append((path.relative_to(root).as_posix() + "/", -1))
        return tuple(items)

    def test_env_strips_all_inherited_git_variables_and_keeps_os_config(self):
        supplied = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(self.base),
            "USERPROFILE": str(self.base),
            "GIT_DIR": "/hostile/repo",
            "GIT_WORK_TREE": "/hostile/worktree",
            "GIT_INDEX_FILE": "/hostile/index",
            "GIT_CONFIG_PARAMETERS": "core.fsmonitor=true",
            "GIT_EXEC_PATH": "/hostile/bin",
        }
        with mock.patch.dict(os.environ, supplied, clear=True):
            env = repo_inventory._git_environment()
        self.assertEqual(
            {key for key in env if key.startswith("GIT_")},
            {"GIT_TERMINAL_PROMPT", "GIT_PAGER", "GIT_OPTIONAL_LOCKS"},
        )
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(env["GIT_PAGER"], "cat")
        self.assertEqual(env["GIT_OPTIONAL_LOCKS"], "0")
        self.assertEqual(env["HOME"], str(self.base))
        self.assertEqual(env["USERPROFILE"], str(self.base))

    def test_git_executable_planted_inside_repository_is_rejected(self):
        root, _scope = self.make_scope()
        binary_name = "git.exe" if os.name == "nt" else "git"
        planted = root / binary_name
        planted.write_bytes(b"not an executable")
        try:
            planted.chmod(0o755)
        except OSError:
            pass
        self.assertIsNone(
            repo_inventory._resolve_git_executable(root, path_value=str(root))
        )

    def test_git_path_resolution_ignores_empty_and_dot_path_entries(self):
        root, _scope = self.make_scope()
        elsewhere = self.base / "trusted-bin"
        elsewhere.mkdir()
        binary_name = "git.exe" if os.name == "nt" else "git"
        binary = elsewhere / binary_name
        binary.write_bytes(b"not executed by this test")
        try:
            binary.chmod(0o755)
        except OSError:
            pass
        resolved = repo_inventory._resolve_git_executable(
            root,
            path_value=os.pathsep.join(["", ".", str(elsewhere)]),
        )
        self.assertEqual(resolved, binary.resolve())

    def test_dubious_ownership_is_not_treated_as_operational_fallback(self):
        deadline = repo_inventory._Deadline()
        response = subprocess.CompletedProcess(
            args=["git"], returncode=128, stdout=b"",
            stderr=b"fatal: detected dubious ownership in repository",
        )
        with mock.patch.object(repo_inventory.subprocess, "run", return_value=response):
            with self.assertRaises(repo_inventory._DubiousOwnershipError):
                repo_inventory._run_process(
                    ["git"], cwd=self.base,
                    env=repo_inventory._git_environment(), deadline=deadline,
                )

    def test_missing_git_falls_back_and_marks_tracking_unknown(self):
        root, scope = self.make_scope()
        (root / "example.py").write_text("print('safe')\n", encoding="utf-8")
        plan = self.build_fallback(scope)
        self.assertEqual(plan["ignore_evaluation_mode"], "fallback_subset_global_unknown")
        self.assertTrue(plan["requires_untracked_opt_in"])
        self.assertEqual(plan["selected_files"][0]["tracking_status"], "tracked_unknown")

    def test_manual_non_git_marks_candidates_and_exposes_notice(self):
        root, scope = self.make_scope(git=False)
        (root / "module.py").write_text("x = 1\n", encoding="utf-8")
        plan = self.build_fallback(scope)
        self.assertEqual(plan["ignore_evaluation_mode"], "manual_non_git")
        self.assertEqual(plan["selected_files"][0]["tracking_status"], "manual_non_git")
        self.assertEqual(plan["manual_non_git_notice"], repo_inventory.MANUAL_NON_GIT_NOTICE)
        self.assertFalse(plan["requires_untracked_opt_in"])

    def test_git_handoff_check_uses_no_index_nul_quadruples_and_rejects_positive_rule(self):
        root, scope = self.make_scope()
        context = repo_inventory._GitContext(
            executable=Path("git"),
            repository_root=root,
            git_dir=root / ".git",
            env={},
            trusted_excludes="",
        )
        payload = (
            b".gitignore\x0012\x00riri-ai-handoff/\x00riri-ai-handoff/\x00"
        )
        completed = subprocess.CompletedProcess(
            args=["git"], returncode=0, stdout=payload, stderr=b""
        )
        with mock.patch.object(repo_inventory, "_git_call", return_value=completed) as call:
            rules = repo_inventory._git_handoff_visibility(context, scope, repo_inventory._Deadline())
        self.assertTrue(rules)
        self.assertEqual(
            call.call_args.args[1],
            ["check-ignore", "--no-index", "--stdin", "-v", "-z"],
        )
        self.assertEqual(
            call.call_args.kwargs["input_bytes"],
            (
                b"riri-ai-handoff\x00"
                b"riri-ai-handoff/\x00"
                b"riri-ai-handoff/handoff-manifest.json\x00"
                b"riri-ai-handoff/00_MAP.md\x00"
                b"riri-ai-handoff/01_UNSPLIT_SYMBOLS.md\x00"
            ),
        )


    def test_real_stock_git_cli_tracks_committed_files_and_excludes_untracked_by_default(self):
        root = self.base / "real-stock-git"
        root.mkdir()
        (root / "tracked.py").write_text("value = 1\n", encoding="utf-8")
        self.init_real_git_repo(root)
        (root / "untracked.py").write_text("value = 2\n", encoding="utf-8")
        _root, scope = self.make_scope(root=root)

        plan = repo_inventory.build_repository_plan(
            scope, self.args(), engine_module=engine
        )

        self.assertEqual(plan["ignore_evaluation_mode"], "git_cli")
        selected = {
            item["canonical_path"]: item["tracking_status"]
            for item in plan["selected_files"]
        }
        self.assertEqual(selected, {"tracked.py": "tracked"})
        self.assertIn("untracked.py", plan["untracked_files"])
        exclusions = {
            item.get("path"): item["reason"]
            for item in plan["exclusions"]
            if item.get("path")
        }
        self.assertEqual(exclusions["untracked.py"], "untracked_not_opted_in")

    def test_real_stock_git_cli_fails_closed_for_ignored_handoff_with_tracked_child(self):
        cases = (
            ("ignored-directory", "riri-ai-handoff/\n", "riri-ai-handoff/existing.py"),
            (
                "ignored-manifest",
                "riri-ai-handoff/handoff-manifest.json\n",
                "riri-ai-handoff/handoff-manifest.json",
            ),
        )
        for name, rule, forced_path in cases:
            with self.subTest(name=name):
                root = self.base / name
                root.mkdir()
                (root / ".gitignore").write_text(rule, encoding="utf-8")
                source_dir = root / "src"
                source_dir.mkdir()
                (source_dir / "tracked.py").write_text("value = 1\n", encoding="utf-8")
                ignored_child = root / forced_path
                ignored_child.parent.mkdir(parents=True, exist_ok=True)
                ignored_child.write_text("{}\n", encoding="utf-8")
                self.init_real_git_repo(root, force_paths=(forced_path,))
                _root, scope = self.make_scope(root=root)

                with self.assertRaises(repo_inventory.RepositoryInventoryError) as caught:
                    repo_inventory.build_repository_plan(
                        scope, self.args(), engine_module=engine
                    )

                self.assertEqual(caught.exception.exit_code, 2)
                self.assertIn("ignored by Git", str(caught.exception))

    def test_real_stock_git_cli_recognizes_negated_handoff_directory_rule_as_visible(self):
        root = self.base / "real-stock-git-negation"
        root.mkdir()
        (root / ".gitignore").write_text(
            "riri-ai-handoff/\n!riri-ai-handoff/\n",
            encoding="utf-8",
        )
        source_dir = root / "src"
        source_dir.mkdir()
        (source_dir / "tracked.py").write_text("value = 1\n", encoding="utf-8")
        self.init_real_git_repo(root)
        _root, scope = self.make_scope(root=root)

        plan = repo_inventory.build_repository_plan(
            scope, self.args(), engine_module=engine
        )

        self.assertEqual(plan["ignore_evaluation_mode"], "git_cli")
        self.assertEqual(
            [item["tracking_status"] for item in plan["selected_files"]],
            ["tracked"],
        )

    def test_git_handoff_negation_record_is_not_an_ignore_conflict(self):
        root, scope = self.make_scope()
        context = repo_inventory._GitContext(
            executable=Path("git"), repository_root=root,
            git_dir=root / ".git", env={}, trusted_excludes="",
        )
        payload = (
            b".gitignore\x0012\x00!riri-ai-handoff/\x00riri-ai-handoff/\x00"
        )
        completed = subprocess.CompletedProcess(
            args=["git"], returncode=0, stdout=payload, stderr=b""
        )
        with mock.patch.object(repo_inventory, "_git_call", return_value=completed):
            self.assertEqual(
                repo_inventory._git_handoff_visibility(
                    context, scope, repo_inventory._Deadline()
                ),
                [],
            )

    def test_check_ignore_quadruple_and_ls_files_parsers_are_nul_safe(self):
        records, invalid = repo_inventory._parse_check_ignore_records(
            b".gitignore\x007\x00*.tmp\x00file.tmp\x00"
        )
        self.assertEqual(invalid, 0)
        self.assertEqual(records[0], (".gitignore", "7", "*.tmp", "file.tmp"))
        paths, invalid_paths = repo_inventory._parse_ls_files(
            b"src/a.py\x00dir/file name.py\x00"
        )
        self.assertEqual(paths, {"src/a.py", "dir/file name.py"})
        self.assertEqual(invalid_paths, 0)
        _records, invalid = repo_inventory._parse_check_ignore_records(
            b".gitignore\x001\x00*.py\x00bad-\xff.py\x00"
        )
        self.assertEqual(invalid, 1)

    def test_ls_files_uses_literal_top_anchored_pathspec(self):
        root, _scope = self.make_scope()
        nested = root / "special[dir]"
        nested.mkdir()
        scope = SimpleNamespace(
            repository_root=root.resolve(),
            scan_scope=nested.resolve(),
            handoff_root=root / "riri-ai-handoff",
            is_git_repo=True,
        )
        context = repo_inventory._GitContext(
            executable=Path("git"), repository_root=root,
            git_dir=root / ".git", env={}, trusted_excludes="",
        )
        completed = subprocess.CompletedProcess(
            args=["git"], returncode=0, stdout=b"special[dir]/file.py\x00", stderr=b""
        )
        with mock.patch.object(repo_inventory, "_git_call", return_value=completed) as call:
            paths, invalid = repo_inventory._git_tracked_paths(
                context, scope, repo_inventory._Deadline()
            )
        self.assertEqual(paths, {"special[dir]/file.py"})
        self.assertEqual(invalid, 0)
        argv = call.call_args.args[1]
        self.assertIn(":(literal,top)special[dir]", argv)

    def test_missing_tracked_path_is_reported_not_crashed(self):
        root, scope = self.make_scope()
        (root / "present.py").write_text("x = 1\n", encoding="utf-8")
        context = repo_inventory._GitContext(
            executable=Path("git"), repository_root=root,
            git_dir=root / ".git", env={}, trusted_excludes="",
        )
        with (
            mock.patch.object(repo_inventory, "_prepare_git_context", return_value=context),
            mock.patch.object(repo_inventory, "_handoff_visibility_git"),
            mock.patch.object(
                repo_inventory, "_git_tracked_paths",
                return_value=({"present.py", "deleted.py"}, 0),
            ),
            mock.patch.object(repo_inventory, "_git_ignore_candidates", return_value=({}, {}, 0)),
        ):
            plan = repo_inventory.build_repository_plan(
                scope, self.args(), engine_module=engine
            )
        self.assertEqual(plan["ignore_evaluation_mode"], "git_cli")
        self.assertEqual(plan["missing_from_worktree"], ["deleted.py"])
        self.assertEqual(plan["selected_files"][0]["tracking_status"], "tracked")

    def test_git_operational_failure_discards_partial_tracked_results_before_fallback(self):
        root, scope = self.make_scope()
        (root / "sample.py").write_text("print('x')\n", encoding="utf-8")
        context = repo_inventory._GitContext(
            executable=Path("git"), repository_root=root,
            git_dir=root / ".git", env={}, trusted_excludes="",
        )
        with (
            mock.patch.object(repo_inventory, "_prepare_git_context", return_value=context),
            mock.patch.object(repo_inventory, "_handoff_visibility_git"),
            mock.patch.object(repo_inventory, "_git_tracked_paths", return_value=({"sample.py"}, 0)),
            mock.patch.object(
                repo_inventory, "_git_ignore_candidates",
                side_effect=repo_inventory._GitOperationalError("simulated failure"),
            ),
        ):
            plan = repo_inventory.build_repository_plan(
                scope, self.args(), engine_module=engine
            )
        self.assertEqual(plan["ignore_evaluation_mode"], "fallback_subset_global_unknown")
        self.assertEqual(plan["selected_files"][0]["tracking_status"], "tracked_unknown")
        self.assertTrue(plan["requires_untracked_opt_in"])

    def test_git_mode_excludes_untracked_by_default_but_keeps_tracked(self):
        root, scope = self.make_scope()
        (root / "tracked.py").write_text("x = 1\n", encoding="utf-8")
        (root / "untracked.py").write_text("y = 2\n", encoding="utf-8")
        (root / "ignored.py").write_text("z = 3\n", encoding="utf-8")
        context = repo_inventory._GitContext(
            executable=Path("git"), repository_root=root,
            git_dir=root / ".git", env={}, trusted_excludes="",
        )
        with (
            mock.patch.object(repo_inventory, "_prepare_git_context", return_value=context),
            mock.patch.object(repo_inventory, "_handoff_visibility_git"),
            mock.patch.object(repo_inventory, "_git_tracked_paths", return_value=({"tracked.py"}, 0)),
            mock.patch.object(
                repo_inventory, "_git_ignore_candidates",
                return_value=({"ignored.py": ".gitignore:1:ignored.py"}, {}, 0),
            ),
        ):
            plan = repo_inventory.build_repository_plan(
                scope, self.args(), engine_module=engine
            )
        self.assertEqual(
            [item["canonical_path"] for item in plan["selected_files"]],
            ["tracked.py"],
        )
        self.assertIn("untracked.py", plan["untracked_files"])
        reasons = {item.get("path"): item["reason"] for item in plan["exclusions"] if item.get("path")}
        self.assertEqual(reasons["untracked.py"], "untracked_not_opted_in")
        self.assertEqual(reasons["ignored.py"], "git_ignored")

    def test_git_mode_include_untracked_is_explicit_and_ignored_files_stay_excluded(self):
        root, scope = self.make_scope()
        for name in ("tracked.py", "untracked.py", "ignored.py"):
            (root / name).write_text("x = 1\n", encoding="utf-8")
        context = repo_inventory._GitContext(
            executable=Path("git"), repository_root=root,
            git_dir=root / ".git", env={}, trusted_excludes="",
        )
        with (
            mock.patch.object(repo_inventory, "_prepare_git_context", return_value=context),
            mock.patch.object(repo_inventory, "_handoff_visibility_git"),
            mock.patch.object(repo_inventory, "_git_tracked_paths", return_value=({"tracked.py"}, 0)),
            mock.patch.object(
                repo_inventory, "_git_ignore_candidates",
                return_value=({"ignored.py": ".gitignore:1:ignored.py"}, {}, 0),
            ),
        ):
            plan = repo_inventory.build_repository_plan(
                scope, self.args(include_untracked=True), engine_module=engine
            )
        paths = {item["canonical_path"] for item in plan["selected_files"]}
        self.assertEqual(paths, {"tracked.py", "untracked.py"})
        statuses = {item["canonical_path"]: item["tracking_status"] for item in plan["selected_files"]}
        self.assertEqual(statuses["untracked.py"], "untracked")

    def test_tracked_files_inside_an_ignored_directory_remain_included(self):
        root, scope = self.make_scope()
        cache = root / "cache"
        cache.mkdir()
        (cache / "tracked.py").write_text("x = 1\n", encoding="utf-8")
        (cache / "local.py").write_text("y = 2\n", encoding="utf-8")
        context = repo_inventory._GitContext(
            executable=Path("git"), repository_root=root,
            git_dir=root / ".git", env={}, trusted_excludes="",
        )
        with (
            mock.patch.object(repo_inventory, "_prepare_git_context", return_value=context),
            mock.patch.object(repo_inventory, "_handoff_visibility_git"),
            mock.patch.object(
                repo_inventory, "_git_tracked_paths",
                return_value=({"cache/tracked.py"}, 0),
            ),
            mock.patch.object(
                repo_inventory, "_git_ignore_candidates",
                return_value=({}, {"cache": ".gitignore:1:cache/"}, 0),
            ),
        ):
            plan = repo_inventory.build_repository_plan(
                scope, self.args(), engine_module=engine
            )
        self.assertEqual(
            [item["canonical_path"] for item in plan["selected_files"]],
            ["cache/tracked.py"],
        )
        rollups = [
            item for item in plan["exclusion_rollups"]
            if item.get("path") == "cache"
        ]
        self.assertEqual(len(rollups), 1)
        self.assertEqual(
            rollups[0]["reason"],
            "ignored_directory_with_tracked_descendants",
        )

    def test_gitignore_excluded_docs_parent_cannot_be_reincluded_by_child(self):
        root, scope = self.make_scope()
        (root / ".gitignore").write_text(
            "docs/\n!docs/keep.py\n",
            encoding="utf-8",
        )
        docs = root / "docs"
        docs.mkdir()
        (docs / "keep.py").write_text("print('kept?')\n", encoding="utf-8")
        (root / "main.py").write_text("print('main')\n", encoding="utf-8")
        plan = self.build_fallback(scope, self.args())
        paths = {item["canonical_path"] for item in plan["selected_files"]}
        self.assertEqual(paths, {"main.py"})
        self.assertTrue(any(
            item.get("reason") == "gitignore_directory" and item.get("path") == "docs"
            for item in plan["exclusion_rollups"]
        ))

    def test_gitignore_docs_star_allows_negated_child_to_be_reincluded(self):
        root, scope = self.make_scope()
        (root / ".gitignore").write_text(
            "docs/*\n!docs/keep.py\n",
            encoding="utf-8",
        )
        docs = root / "docs"
        docs.mkdir()
        (docs / "keep.py").write_text("print('keep')\n", encoding="utf-8")
        (docs / "drop.py").write_text("print('drop')\n", encoding="utf-8")
        plan = self.build_fallback(scope, self.args())
        paths = {item["canonical_path"] for item in plan["selected_files"]}
        self.assertEqual(paths, {"docs/keep.py"})

    def test_gitignore_docs_parent_can_be_reincluded_and_traversed(self):
        root, scope = self.make_scope()
        (root / ".gitignore").write_text("docs/\n!docs/\n", encoding="utf-8")
        docs = root / "docs"
        docs.mkdir()
        (docs / "keep.py").write_text("print('keep')\n", encoding="utf-8")
        (docs / "drop.py").write_text("print('drop')\n", encoding="utf-8")
        plan = self.build_fallback(scope, self.args())
        paths = {item["canonical_path"] for item in plan["selected_files"]}
        self.assertEqual(paths, {"docs/keep.py", "docs/drop.py"})

    def test_nested_ignore_precedence_and_supported_escape_syntax(self):
        root, scope = self.make_scope()
        (root / ".gitignore").write_text(
            "*.log\n\\#hash.py\n\\!bang.py\ntrailing\\ \n",
            encoding="utf-8",
        )
        nested = root / "nested"
        nested.mkdir()
        (nested / ".gitignore").write_text("!keep.log\n", encoding="utf-8")
        for name in ("drop.log", "#hash.py", "!bang.py", "keep.py"):
            (root / name).write_text("x\n", encoding="utf-8")
        if os.name != "nt":
            (root / "trailing ").write_text("x\n", encoding="utf-8")
        else:
            # Windows normalizes trailing spaces in file names.
            (root / "trailing").write_text("x\n", encoding="utf-8")
        (nested / "keep.log").write_text("keep\n", encoding="utf-8")
        (nested / "drop.log").write_text("drop\n", encoding="utf-8")
        plan = self.build_fallback(scope, self.args(all_extensions=True))
        paths = {item["canonical_path"] for item in plan["selected_files"]}
        # Escaped leading sigils are literal ignore patterns, not negations/comments.
        self.assertNotIn("#hash.py", paths)
        self.assertNotIn("!bang.py", paths)
        if os.name != "nt":
            self.assertNotIn("trailing ", paths)
        else:
            self.assertIn("trailing", paths)
        self.assertIn("nested/keep.log", paths)
        self.assertNotIn("drop.log", paths)
        self.assertNotIn("nested/drop.log", paths)

    def test_double_star_and_bracket_globs(self):
        root, scope = self.make_scope()
        (root / ".gitignore").write_text("workspace/**/[ab]?.py\n", encoding="utf-8")
        nested = root / "workspace" / "nested"
        nested.mkdir(parents=True)
        (nested / "a1.py").write_text("x\n", encoding="utf-8")
        (nested / "b2.py").write_text("x\n", encoding="utf-8")
        (nested / "c3.py").write_text("x\n", encoding="utf-8")
        plan = self.build_fallback(scope, self.args())
        paths = {item["canonical_path"] for item in plan["selected_files"]}
        self.assertEqual(paths, {"workspace/nested/c3.py"})

    def test_case_insensitive_match_is_available_on_any_filesystem(self):
        rules = repo_inventory._parse_ignore_lines("FOO.PY\n")
        self.assertTrue(
            repo_inventory._is_ignored("foo.py", False, rules, case_sensitive=False)[0]
        )
        self.assertFalse(
            repo_inventory._is_ignored("foo.py", False, rules, case_sensitive=True)[0]
        )

    def test_core_ignore_case_is_read_as_plain_config_data(self):
        root, _scope = self.make_scope()
        (root / ".git" / "config").write_text(
            "[core]\n\tignoreCase = true\n",
            encoding="utf-8",
        )
        self.assertIs(repo_inventory._git_config_case_sensitivity(root / ".git"), False)
        (root / ".git" / "config").write_text(
            "[core]\n\tignoreCase = false\n",
            encoding="utf-8",
        )
        self.assertIs(repo_inventory._git_config_case_sensitivity(root / ".git"), True)

    def test_malformed_root_ignore_file_fails_closed_with_exit_two(self):
        root, scope = self.make_scope()
        (root / ".gitignore").write_text("[unterminated\n", encoding="utf-8")
        (root / "visible.py").write_text("x = 1\n", encoding="utf-8")
        with self.assertRaises(repo_inventory.RepositoryInventoryError) as caught:
            self.build_fallback(scope)
        self.assertEqual(caught.exception.exit_code, 2)
        self.assertIn(".gitignore", str(caught.exception))

    def test_malformed_nested_ignore_excludes_only_that_subtree(self):
        root, scope = self.make_scope()
        (root / "root.py").write_text("x = 1\n", encoding="utf-8")
        nested = root / "nested"
        nested.mkdir()
        (nested / ".gitignore").write_text("[unterminated\n", encoding="utf-8")
        (nested / "secret.py").write_text("y = 2\n", encoding="utf-8")
        plan = self.build_fallback(scope)
        paths = {item["canonical_path"] for item in plan["selected_files"]}
        self.assertEqual(paths, {"root.py"})
        self.assertFalse(plan["inventory_complete"])
        self.assertIn("nested_ignore_parse_error", plan["truncation_reasons"])

    def test_malformed_git_info_exclude_is_root_fail_closed(self):
        root, scope = self.make_scope()
        info = root / ".git" / "info"
        info.mkdir()
        (info / "exclude").write_text("[bad\n", encoding="utf-8")
        (root / "sample.py").write_text("x\n", encoding="utf-8")
        with self.assertRaises(repo_inventory.RepositoryInventoryError) as caught:
            self.build_fallback(scope)
        self.assertEqual(caught.exception.exit_code, 2)
        self.assertIn("exclude", str(caught.exception))

    def test_oversized_ignore_file_is_rejected(self):
        root, scope = self.make_scope()
        (root / ".gitignore").write_bytes(
            b"#" + b"x" * repo_inventory.MAX_IGNORE_FILE_BYTES
        )
        with self.assertRaises(repo_inventory.RepositoryInventoryError):
            self.build_fallback(scope)

    def test_symlinked_ignore_file_fails_closed_when_supported(self):
        root, scope = self.make_scope()
        outside = self.base / "external-ignore"
        outside.write_text("*.py\n", encoding="utf-8")
        try:
            (root / ".gitignore").symlink_to(outside)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"File symlinks unavailable: {exc}")
        with self.assertRaises(repo_inventory.RepositoryInventoryError):
            self.build_fallback(scope)

    def test_active_handoff_is_pruned_and_plan_does_not_write(self):
        root, scope = self.make_scope()
        active = root / "riri-ai-handoff"
        active.mkdir()
        (active / "old.py").write_text("secret = 'not a source'\n", encoding="utf-8")
        (root / "source.py").write_text("x = 1\n", encoding="utf-8")
        before = self.snapshot(root)
        plan = self.build_fallback(scope)
        self.assertEqual(
            [item["canonical_path"] for item in plan["selected_files"]],
            ["source.py"],
        )
        self.assertEqual(self.snapshot(root), before)
        self.assertTrue(any(
            item.get("reason") == "active_handoff"
            for item in plan["exclusion_rollups"]
        ))

    def test_scan_scope_inside_handoff_is_rejected(self):
        root, _scope = self.make_scope()
        handoff = root / "riri-ai-handoff"
        child = handoff / "packs"
        child.mkdir(parents=True)
        scope = SimpleNamespace(
            repository_root=root.resolve(),
            scan_scope=child.resolve(),
            handoff_root=handoff.resolve(),
            is_git_repo=True,
        )
        with self.assertRaises(repo_inventory.RepositoryInventoryError):
            self.build_fallback(scope)

    def test_renamed_handoff_requires_valid_marker_or_manifest(self):
        root, scope = self.make_scope()
        renamed = root / "renamed-handoff"
        renamed.mkdir()
        (renamed / repo_inventory.HANDOFF_MARKER_FILENAME).write_text(
            json.dumps({
                "tool_id": "riri_splitter",
                "output_kind": "repository_handoff",
                "schema_version": 1,
            }),
            encoding="utf-8",
        )
        (renamed / "source.py").write_text("x = 1\n", encoding="utf-8")
        invalid = root / "ordinary-fixture"
        invalid.mkdir()
        (invalid / "handoff-manifest.json").write_text(
            json.dumps({"schema_version": 1, "mode": "ordinary-data"}),
            encoding="utf-8",
        )
        (invalid / "fixture.py").write_text("y = 2\n", encoding="utf-8")
        plan = self.build_fallback(scope, self.args(all_extensions=True))
        paths = {item["canonical_path"] for item in plan["selected_files"]}
        self.assertNotIn("renamed-handoff/source.py", paths)
        self.assertIn("ordinary-fixture/fixture.py", paths)
        self.assertTrue(any(
            item.get("reason") == "prior_repository_handoff"
            and item.get("path") == "renamed-handoff"
            for item in plan["exclusion_rollups"]
        ))

    def test_valid_handoff_manifest_also_marks_renamed_output(self):
        root, scope = self.make_scope()
        renamed = root / "old-output"
        renamed.mkdir()
        (renamed / repo_inventory.HANDOFF_MANIFEST_FILENAME).write_text(
            json.dumps({
                "tool_id": "riri_splitter",
                "mode": "repository_handoff",
            }),
            encoding="utf-8",
        )
        (renamed / "ignored.py").write_text("x\n", encoding="utf-8")
        plan = self.build_fallback(scope)
        self.assertFalse(any(
            item["canonical_path"].startswith("old-output/")
            for item in plan["selected_files"]
        ))

    def test_generic_handoff_manifest_fixture_is_not_false_positive(self):
        root, scope = self.make_scope()
        fixture = root / "tests" / "fixtures"
        fixture.mkdir(parents=True)
        (fixture / "handoff-manifest.json").write_text(
            json.dumps({"tool_id": "other-tool", "mode": "fixture"}),
            encoding="utf-8",
        )
        (fixture / "test_data.py").write_text("x = 1\n", encoding="utf-8")
        plan = self.build_fallback(scope, self.args(all_extensions=True))
        paths = {item["canonical_path"] for item in plan["selected_files"]}
        self.assertIn("tests/fixtures/test_data.py", paths)

    def test_legacy_owned_part_and_interrupted_folders_are_collapsed(self):
        root, scope = self.make_scope()
        legacy = root / "large_source_part"
        legacy.mkdir()
        (legacy / "1_MANIFEST.json").write_text("{}", encoding="utf-8")
        (root / ".riri-handoff-stage-run123").mkdir()
        (root / ".riri-handoff-prev-run123").mkdir()
        (root / ".riri-purge-stage-run123").mkdir()
        (root / ".backup-previous").mkdir()
        (root / "source_part.tmp-abcd1234").mkdir()
        with mock.patch.object(engine, "_owned_part_dir", return_value=True):
            plan = self.build_fallback(scope)
        reasons = {item.get("path"): item["reason"] for item in plan["exclusion_rollups"]}
        self.assertEqual(reasons["large_source_part"], "legacy_riri_part_directory")
        self.assertEqual(reasons[".riri-handoff-stage-run123"], "interrupted_stage_or_backup")
        self.assertEqual(reasons[".riri-handoff-prev-run123"], "interrupted_stage_or_backup")
        self.assertEqual(reasons[".riri-purge-stage-run123"], "interrupted_stage_or_backup")
        self.assertEqual(reasons[".backup-previous"], "interrupted_stage_or_backup")
        self.assertEqual(reasons["source_part.tmp-abcd1234"], "interrupted_stage_or_backup")

    def test_sensitive_exclusions_are_category_counts_only(self):
        root, scope = self.make_scope()
        (root / ".env").write_text("API_KEY='super_secret_value'\n", encoding="utf-8")
        (root / "normal.py").write_text("x = 1\n", encoding="utf-8")
        plan = self.build_fallback(scope, self.args(all_extensions=True))
        serialized = json.dumps(plan, sort_keys=True)
        self.assertNotIn(".env", serialized)
        self.assertEqual(plan["sensitive_skips"]["sensitive_filename"], 1)
        self.assertFalse(any(
            item.get("path", "").endswith(".env")
            for item in plan["exclusions"]
        ))

    def test_secret_pattern_across_stream_boundary_never_leaks_value(self):
        root, scope = self.make_scope()
        secret = 'api_key = "synthetic_secret_value_98765"'
        content = "x" * 65519 + " " + secret + "\n" + ("y" * 70000)
        (root / "source.py").write_text(content, encoding="utf-8")
        args = self.args(
            threshold_lines=0,
            threshold_bytes=1,
            max_lines=100000,
            max_bytes=4096,
            max_tokens=1000000,
        )
        plan = self.build_fallback(scope, args)
        serialized = json.dumps(plan)
        self.assertTrue(plan["secret_warnings"])
        self.assertEqual(plan["secret_warnings"][0]["canonical_path"], "source.py")
        self.assertEqual(plan["secret_warnings"][0]["line"], 1)
        self.assertIn("pattern_name", plan["secret_warnings"][0])
        self.assertNotIn("synthetic_secret_value_98765", serialized)

    def test_exact_byte_line_eol_and_token_counts(self):
        root, scope = self.make_scope()
        content = "alpha 12\r\nbeta!\ngamma".encode("utf-8")
        (root / "counts.py").write_bytes(content)
        plan = self.build_fallback(scope)
        item = plan["selected_files"][0]
        self.assertEqual(item["byte_size"], len(content))
        self.assertEqual(item["line_count"], 3)
        self.assertEqual(item["detected_eol"], "mixed")
        self.assertEqual(
            item["rough_token_estimate"],
            engine.rough_tokens("alpha 12\r\nbeta!\ngamma"),
        )
        self.assertNotIn("sha256", json.dumps(item).lower())

    def test_small_file_maps_without_splitting_and_large_file_projects_parts(self):
        root, scope = self.make_scope()
        (root / "small.py").write_text("x = 1\n", encoding="utf-8")
        (root / "large.py").write_text("a\nb\nc\nd\n", encoding="utf-8")
        args = self.args(
            threshold_lines=3,
            threshold_bytes=10**9,
            max_lines=2,
            max_bytes=10**6,
            max_tokens=10**6,
        )
        plan = self.build_fallback(scope, args)
        items = {item["canonical_path"]: item for item in plan["selected_files"]}
        self.assertFalse(items["small.py"]["split"])
        self.assertEqual(items["small.py"]["estimated_parts"], 0)
        self.assertTrue(items["large.py"]["split"])
        self.assertGreaterEqual(items["large.py"]["estimated_parts"], 2)
        self.assertEqual(items["large.py"]["line_count"], 4)

    def test_file_over_max_file_mb_is_reported_without_reading(self):
        root, scope = self.make_scope()
        (root / "oversized.py").write_bytes(b"x" * 256)
        plan = self.build_fallback(
            scope,
            self.args(max_file_mb=0.0001),
        )
        self.assertEqual(plan["monolith_over_limit_candidates"][0]["reason"], "over_hard_size_limit")
        self.assertEqual(plan["selected_files"], [])

    def test_depth_and_selected_file_budgets_truncate_without_blocking_plan(self):
        root, scope = self.make_scope()
        deep = root
        for index in range(repo_inventory.MAX_DEPTH + 1):
            deep = deep / f"d{index}"
        deep.mkdir(parents=True)
        (deep / "too_deep.py").write_text("x\n", encoding="utf-8")
        for index in range(repo_inventory.MAX_SELECTED_FILES + 1):
            (root / f"f{index:04}.py").write_text("x\n", encoding="utf-8")
        plan = self.build_fallback(scope)
        self.assertFalse(plan["inventory_complete"])
        self.assertIn("max_depth", plan["truncation_reasons"])
        self.assertIn("max_selected_files", plan["truncation_reasons"])
        self.assertEqual(plan["selected_file_count"], repo_inventory.MAX_SELECTED_FILES)

    def test_discovered_entry_budget_stops_inventory_and_marks_truncation(self):
        root, scope = self.make_scope()
        for index in range(8):
            (root / f"f{index}.py").write_text("x\n", encoding="utf-8")
        with mock.patch.object(repo_inventory, "MAX_DISCOVERED_ENTRIES", 3):
            plan = self.build_fallback(scope)
        self.assertFalse(plan["inventory_complete"])
        self.assertIn("max_discovered_entries", plan["truncation_reasons"])

    def test_broad_run_requires_confirmation_but_still_returns_plan(self):
        root, scope = self.make_scope()
        for index in range(51):
            (root / f"f{index:03}.py").write_text("abcdef\n", encoding="utf-8")
        args = self.args(
            threshold_lines=0,
            threshold_bytes=1,
            max_lines=1,
            max_bytes=2,
            max_tokens=10**6,
        )
        plan = self.build_fallback(scope, args)
        self.assertTrue(plan["requires_confirmation"])
        self.assertIn("split_files>50", plan["confirmation_reasons"])

    def test_hard_part_and_output_caps_are_blocking(self):
        root, scope = self.make_scope()
        (root / "one.py").write_text("x\n", encoding="utf-8")
        args = self.args(threshold_lines=0, threshold_bytes=1, max_lines=1, max_bytes=1, max_tokens=1)
        with mock.patch.object(
            repo_inventory, "_estimate_parts",
            return_value=(True, repo_inventory.MAX_TOTAL_PARTS + 1, 1_000_000, False),
        ):
            with self.assertRaises(repo_inventory.RepositoryInventoryError) as caught:
                self.build_fallback(scope, args)
        self.assertEqual(caught.exception.exit_code, 2)

    def test_timeout_uses_shared_deadline_and_exit_two(self):
        with self.assertRaises(repo_inventory.RepositoryInventoryError) as caught:
            repo_inventory._Deadline(-0.1).check()
        self.assertEqual(caught.exception.exit_code, 2)

    def test_owned_handoff_marker_rejects_symlink_marker_when_supported(self):
        root, scope = self.make_scope()
        renamed = root / "renamed"
        renamed.mkdir()
        external = self.base / "external-marker.json"
        external.write_text(json.dumps({
            "tool_id": "riri_splitter",
            "output_kind": "repository_handoff",
            "schema_version": 1,
        }), encoding="utf-8")
        try:
            (renamed / repo_inventory.HANDOFF_MARKER_FILENAME).symlink_to(external)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"File symlinks unavailable: {exc}")
        self.assertFalse(repo_inventory._valid_handoff_marker(renamed))


    def test_global_excludes_setting_is_resolved_from_user_config_outside_repository(self):
        root, _scope = self.make_scope()
        external = self.base / "global-ignore"
        external.write_text("*.private\n", encoding="utf-8")
        response = subprocess.CompletedProcess(
            args=["git"], returncode=0, stdout=(str(external) + "\n").encode("utf-8"), stderr=b""
        )
        with mock.patch.object(repo_inventory, "_run_process", return_value=response) as run:
            result = repo_inventory._global_excludes_path(
                Path("/trusted/git"),
                repo_inventory._git_environment(),
                root,
                repo_inventory._Deadline(),
            )
        self.assertEqual(result, str(external.resolve()))
        command = run.call_args.args[0]
        self.assertEqual(
            command[1:],
            [
                "--no-optional-locks", "--no-pager",
                "-c", "core.fsmonitor=false",
                "-c", "core.untrackedCache=false",
                "config", "--global", "--path", "--get", "core.excludesFile",
            ],
        )
        self.assertNotEqual(Path(run.call_args.kwargs["cwd"]).resolve(), root.resolve())

    def test_repo_git_commands_use_explicit_roots_and_disable_side_effect_helpers(self):
        root, _scope = self.make_scope()
        context = repo_inventory._GitContext(
            executable=Path("/trusted/git"),
            repository_root=root,
            git_dir=root / ".git",
            env=repo_inventory._git_environment(),
            trusted_excludes="",
        )
        argv = repo_inventory._git_base(context)
        self.assertIn(f"--git-dir={root / '.git'}", argv)
        self.assertIn(f"--work-tree={root}", argv)
        self.assertIn("--no-optional-locks", argv)
        self.assertIn("--no-pager", argv)
        self.assertIn("core.fsmonitor=false", argv)
        self.assertIn("core.untrackedCache=false", argv)
        self.assertNotIn("safe.directory=*", argv)

    def test_fallback_handoff_ignore_is_a_blocking_conflict(self):
        root, scope = self.make_scope()
        (root / ".gitignore").write_text("riri-ai-handoff/\n", encoding="utf-8")
        with self.assertRaises(repo_inventory.RepositoryInventoryError) as caught:
            self.build_fallback(scope)
        self.assertEqual(caught.exception.exit_code, 2)
        self.assertIn("handoff path is ignored", str(caught.exception))

    def test_nested_repository_and_builtin_directories_are_collapsed(self):
        root, scope = self.make_scope()
        (root / ".venv").mkdir()
        nested = root / "subproject"
        nested.mkdir(parents=True)
        (nested / ".git").mkdir()
        (nested / "inner.py").write_text("x\n", encoding="utf-8")
        (root / "main.py").write_text("y\n", encoding="utf-8")
        plan = self.build_fallback(scope)
        reasons = {
            item.get("path"): item["reason"]
            for item in plan["exclusion_rollups"]
        }
        self.assertEqual(reasons[".venv"], "builtin_ignored_directory")
        self.assertEqual(reasons["subproject"], "nested_repository_boundary")
        self.assertNotIn("subproject/inner.py", {
            item["canonical_path"] for item in plan["selected_files"]
        })

    def test_reparse_directory_is_pruned_when_supported(self):
        root, scope = self.make_scope()
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "external.py").write_text("x\n", encoding="utf-8")
        link = root / "linked"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"Directory symlinks unavailable: {exc}")
        plan = self.build_fallback(scope)
        self.assertNotIn("linked/external.py", {
            item["canonical_path"] for item in plan["selected_files"]
        })
        self.assertTrue(any(
            item.get("path") == "linked" and item.get("reason") == "reparse_point"
            for item in plan["exclusion_rollups"]
        ))

    def test_total_input_budget_truncates_later_split_targets(self):
        root, scope = self.make_scope()
        (root / "a.py").write_text("a\n", encoding="utf-8")
        (root / "b.py").write_text("b\n", encoding="utf-8")
        measured = {
            "byte_size": 40 * 1024 * 1024,
            "line_count": 2,
            "detected_eol": "lf",
            "rough_token_estimate": 2,
            "encoding": "utf-8",
            "bom": b"",
        }
        args = self.args(
            threshold_lines=0,
            threshold_bytes=1,
            max_bytes=32 * 1024 * 1024,
            max_lines=100000,
            max_tokens=100000,
        )
        with mock.patch.object(repo_inventory, "_measure_file", return_value=(measured, None)):
            plan = self.build_fallback(scope, args)
        self.assertEqual(plan["selected_file_count"], 1)
        self.assertFalse(plan["inventory_complete"])
        self.assertIn("max_total_input_bytes", plan["truncation_reasons"])
        self.assertTrue(any(
            item.get("budget") == "max_total_input_bytes"
            for item in plan["exclusions"]
        ))

    def test_total_input_budget_keeps_non_split_files_before_truncated_split_target(self):
        root, scope = self.make_scope()
        (root / "a.py").write_text("a\\n", encoding="utf-8")
        (root / "b.py").write_text("b\\n", encoding="utf-8")
        non_split_measurement = {
            "byte_size": 1,
            "line_count": 1,
            "detected_eol": "lf",
            "rough_token_estimate": 1,
            "encoding": "utf-8",
            "bom": b"",
        }
        oversized_split_measurement = {
            "byte_size": repo_inventory.MAX_TOTAL_INPUT_BYTES + 1,
            "line_count": 2,
            "detected_eol": "lf",
            "rough_token_estimate": 2,
            "encoding": "utf-8",
            "bom": b"",
        }

        def measure(item, _args, _engine_module, _deadline):
            if item.path.name == "a.py":
                return non_split_measurement, None
            return oversized_split_measurement, None

        args = self.args(
            threshold_lines=300,
            threshold_bytes=1024,
            max_lines=1_000_000,
            max_bytes=repo_inventory.MAX_TOTAL_INPUT_BYTES // 2,
            max_tokens=1_000_000,
        )
        with mock.patch.object(repo_inventory, "_measure_file", side_effect=measure):
            plan = self.build_fallback(scope, args)

        self.assertEqual(
            [item["canonical_path"] for item in plan["selected_files"]],
            ["a.py"],
        )
        self.assertFalse(plan["selected_files"][0]["split"])
        self.assertEqual(plan["split_file_count"], 0)
        self.assertEqual(plan["split_input_bytes"], 0)
        self.assertFalse(plan["inventory_complete"])
        self.assertIn("max_total_input_bytes", plan["truncation_reasons"])
        truncated = [
            item for item in plan["exclusions"]
            if item.get("budget") == "max_total_input_bytes"
        ]
        self.assertEqual(len(truncated), 1)
        self.assertEqual(truncated[0]["path"], "b.py")

    def test_total_output_budget_is_a_blocking_error(self):
        root, scope = self.make_scope()
        (root / "large.py").write_text("x\n", encoding="utf-8")
        measured = {
            "byte_size": int(63.5 * 1024 * 1024),
            "line_count": 2,
            "detected_eol": "lf",
            "rough_token_estimate": 2,
            "encoding": "utf-8",
            "bom": b"",
        }
        args = self.args(
            threshold_lines=0,
            threshold_bytes=1,
            max_lines=10000000,
            max_bytes=75 * 1024,
            max_tokens=1000000,
        )
        with mock.patch.object(repo_inventory, "_measure_file", return_value=(measured, None)):
            with self.assertRaises(repo_inventory.RepositoryInventoryError) as caught:
                self.build_fallback(scope, args)
        self.assertEqual(caught.exception.exit_code, 2)
        self.assertIn("max_total_output_bytes", str(caught.exception))

    def test_inventory_never_calls_source_hash_helpers(self):
        root, scope = self.make_scope()
        (root / "source.py").write_text("x = 1\n", encoding="utf-8")
        with mock.patch.object(engine, "sha256_file", side_effect=AssertionError("hashing forbidden")):
            plan = self.build_fallback(scope)
        self.assertTrue(plan["selected_files"])
        self.assertNotIn("sha256", json.dumps(plan).casefold())

    def test_non_utf8_git_names_become_privacy_safe_exclusion_rollups(self):
        _paths, count = repo_inventory._parse_ls_files(b"good.py\x00bad-\xff.py\x00")
        self.assertEqual(count, 1)
        records, count = repo_inventory._parse_check_ignore_records(
            b".gitignore\x001\x00*.py\x00bad-\xff.py\x00"
        )
        self.assertEqual(count, 1)
        self.assertIsNone(records[0][3])

    def test_global_excludes_inside_untrusted_repository_is_rejected(self):
        root, _scope = self.make_scope()
        response = subprocess.CompletedProcess(
            args=["git"], returncode=0,
            stdout=(str(root / "local-ignore") + "\n").encode("utf-8"),
            stderr=b"",
        )
        with mock.patch.object(repo_inventory, "_run_process", return_value=response):
            with self.assertRaises(repo_inventory._GitOperationalError):
                repo_inventory._global_excludes_path(
                    Path("/trusted/git"),
                    repo_inventory._git_environment(),
                    root,
                    repo_inventory._Deadline(),
                )


    def test_git_info_exclude_rules_are_applied_and_reported_in_fallback(self):
        root, scope = self.make_scope()
        info = root / ".git" / "info"
        info.mkdir()
        (info / "exclude").write_text("local.py\n", encoding="utf-8")
        (root / "local.py").write_text("x\n", encoding="utf-8")
        (root / "public.py").write_text("y\n", encoding="utf-8")
        plan = self.build_fallback(scope)
        paths = {item["canonical_path"] for item in plan["selected_files"]}
        self.assertEqual(paths, {"public.py"})
        self.assertTrue(any(
            item.get("path") == "local.py" and item.get("reason") == "git_ignored"
            for item in plan["exclusions"]
        ))

    def test_handoff_local_ignore_file_cannot_hide_manifest(self):
        root, scope = self.make_scope()
        handoff = root / "riri-ai-handoff"
        handoff.mkdir()
        (handoff / ".gitignore").write_text("handoff-manifest.json\n", encoding="utf-8")
        with self.assertRaises(repo_inventory.RepositoryInventoryError) as caught:
            self.build_fallback(scope)
        self.assertEqual(caught.exception.exit_code, 2)
        self.assertIn("manifest is ignored", str(caught.exception))

    def test_handoff_marker_requires_matching_tool_kind_and_positive_schema(self):
        root, _scope = self.make_scope()
        handoff = root / "renamed"
        handoff.mkdir()
        marker = handoff / repo_inventory.HANDOFF_MARKER_FILENAME
        marker.write_text(json.dumps({
            "tool_id": "riri_splitter",
            "output_kind": "repository_handoff",
            "schema_version": 0,
        }), encoding="utf-8")
        self.assertFalse(repo_inventory._valid_handoff_marker(handoff))
        marker.write_text(json.dumps({
            "tool_id": "other",
            "output_kind": "repository_handoff",
            "schema_version": 1,
        }), encoding="utf-8")
        self.assertFalse(repo_inventory._valid_handoff_marker(handoff))

    def test_secret_warning_caps_are_enforced_without_secret_values(self):
        root, scope = self.make_scope()
        lines = ["password = 'a_synthetic_secret_value_12345'"] * 30
        (root / "many.py").write_text("\n".join(lines), encoding="utf-8")
        args = self.args(
            threshold_lines=0,
            threshold_bytes=1,
            max_lines=1,
            max_bytes=16,
            max_tokens=100000,
        )
        plan = self.build_fallback(scope, args)
        self.assertLessEqual(len(plan["secret_warnings"]), 20)
        self.assertTrue(all(
            set(warning) == {"canonical_path", "line", "pattern_name"}
            for warning in plan["secret_warnings"]
        ))
        self.assertNotIn("a_synthetic_secret_value_12345", json.dumps(plan))


    def test_threshold_hit_is_split_target_even_when_single_part_would_fit(self):
        single_part = repo_inventory._estimate_parts(
            line_count=300,
            byte_size=1024,
            tokens=100,
            args=self.args(
                threshold_lines=300,
                threshold_bytes=10**9,
                max_lines=600,
                max_bytes=64 * 1024,
                max_tokens=9000,
            ),
        )
        self.assertEqual(single_part, (False, 0, 0, False))

        over_budget = repo_inventory._estimate_parts(
            line_count=700,
            byte_size=70 * 1024,
            tokens=10000,
            args=self.args(
                threshold_lines=300,
                threshold_bytes=10**9,
                max_lines=600,
                max_bytes=64 * 1024,
                max_tokens=9000,
            ),
        )
        split, parts, output_bytes, infeasible = over_budget
        self.assertTrue(split)
        self.assertGreaterEqual(parts, 2)
        self.assertGreater(output_bytes, 70 * 1024)
        self.assertFalse(infeasible)

    def test_user_ignore_prunes_directories_at_directory_boundary(self):
        root, scope = self.make_scope()
        for dirname in ("docs", "tests", "backups"):
            directory = root / dirname
            directory.mkdir()
            (directory / "inside.py").write_text("value = 1\n", encoding="utf-8")

        plan = self.build_fallback(
            scope,
            self.args(ignore=["docs", "tests/", "backups"]),
        )

        self.assertEqual(plan["selected_files"], [])
        ignored = {
            item.get("path"): item.get("reason")
            for item in plan["exclusion_rollups"]
            if item.get("reason") == "user_ignore_directory"
        }
        self.assertEqual(
            ignored,
            {
                "docs": "user_ignore_directory",
                "tests": "user_ignore_directory",
                "backups": "user_ignore_directory",
            },
        )
        self.assertFalse(any(
            item.get("path", "").startswith(("docs/", "tests/", "backups/"))
            for item in plan["exclusions"]
        ))

    def test_file_symlink_is_collapsed_as_reparse_point_when_supported(self):
        root, scope = self.make_scope()
        external = self.base / "external.py"
        external.write_text("outside = True\n", encoding="utf-8")
        link = root / "linked.py"
        try:
            link.symlink_to(external)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"File symlinks unavailable: {exc}")
        plan = self.build_fallback(scope)
        self.assertNotIn("linked.py", {
            item["canonical_path"] for item in plan["selected_files"]
        })
        self.assertTrue(any(
            item.get("path") == "linked.py" and item.get("reason") == "reparse_point"
            for item in plan["exclusion_rollups"]
        ))


    def test_git_metadata_symlink_after_scope_selection_fails_closed(self):
        root, scope = self.make_scope()
        git_dir = root / ".git"
        git_dir.rmdir()
        outside = self.base / "external-git"
        outside.mkdir()
        try:
            git_dir.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"Directory symlinks unavailable: {exc}")
        with self.assertRaises(repo_inventory.RepositoryInventoryError) as caught:
            self.build_fallback(scope)
        self.assertEqual(caught.exception.exit_code, 2)

    def test_nul_parsers_reject_unterminated_git_output(self):
        with self.assertRaises(repo_inventory._GitOperationalError):
            repo_inventory._parse_ls_files(b"file.py")
        with self.assertRaises(repo_inventory._GitOperationalError):
            repo_inventory._parse_check_ignore_records(
                b".gitignore\x001\x00*.py\x00file.py"
            )


    def test_scan_scope_symlink_is_rejected_before_canonicalization(self):
        root, _scope = self.make_scope()
        child = root / "child"
        child.mkdir()
        link = self.base / "linked-scan"
        try:
            link.symlink_to(child, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"Directory symlinks unavailable: {exc}")
        bad_scope = SimpleNamespace(
            repository_root=root.resolve(),
            scan_scope=link,
            handoff_root=(root / "riri-ai-handoff"),
            is_git_repo=True,
        )
        with self.assertRaises(repo_inventory.RepositoryInventoryError) as caught:
            self.build_fallback(bad_scope)
        self.assertEqual(caught.exception.exit_code, 2)

    def test_global_excludes_symlink_is_rejected_before_resolving(self):
        root, _scope = self.make_scope()
        target = self.base / "actual-global-ignore"
        target.write_text("*.ignored\n", encoding="utf-8")
        link = self.base / "linked-global-ignore"
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"File symlinks unavailable: {exc}")
        response = subprocess.CompletedProcess(
            args=["git"], returncode=0,
            stdout=(str(link) + "\n").encode("utf-8"),
            stderr=b"",
        )
        with mock.patch.object(repo_inventory, "_run_process", return_value=response):
            with self.assertRaises(repo_inventory._GitOperationalError):
                repo_inventory._global_excludes_path(
                    Path("/trusted/git"),
                    repo_inventory._git_environment(),
                    root,
                    repo_inventory._Deadline(),
                )


    def test_git_cli_prunes_ignored_directory_before_descendant_walk(self):
        root, scope = self.make_scope()
        cache = root / "cache"
        nested = cache / "nested"
        nested.mkdir(parents=True)
        (nested / "hidden.py").write_text("x = 1\n", encoding="utf-8")
        (root / "visible.py").write_text("y = 2\n", encoding="utf-8")
        context = repo_inventory._GitContext(
            executable=Path("git"), repository_root=root,
            git_dir=root / ".git", env={}, trusted_excludes="",
        )

        def ignore_batch(_context, files, directories, tracked, _scope, _deadline):
            # Deliberately report cache in both ignore passes. The inventory
            # walk already emitted its prune rollup, so the final pass must
            # not add a second git_ignore_directory entry.
            return {}, {"cache": ".gitignore:1:cache/"}, 0

        with (
            mock.patch.object(repo_inventory, "_prepare_git_context", return_value=context),
            mock.patch.object(repo_inventory, "_handoff_visibility_git"),
            mock.patch.object(repo_inventory, "_git_tracked_paths", return_value=(set(), 0)),
            mock.patch.object(repo_inventory, "_git_ignore_candidates", side_effect=ignore_batch),
        ):
            plan = repo_inventory.build_repository_plan(
                scope, self.args(), engine_module=engine
            )

        paths = {item["canonical_path"] for item in plan["selected_files"]}
        self.assertEqual(paths, set())
        self.assertNotIn("cache/nested/hidden.py", paths)
        rollups = [
            item for item in plan["exclusion_rollups"]
            if item.get("path") == "cache"
        ]
        self.assertEqual(len(rollups), 1)
        self.assertEqual(rollups[0]["reason"], "git_ignore_directory")
        # The root .git marker and cache/visible.py are counted; cache's
        # nested directory and file are never walked.
        self.assertLessEqual(plan["discovered_entries"], 3)


    def test_gitignore_bypass_includes_ignored_files_but_keeps_guardrails(self):
        root = self.base / "gitignore-bypass"
        root.mkdir()
        (root / ".gitignore").write_text("generated/local.py\n", encoding="utf-8")
        generated = root / "generated"
        generated.mkdir()
        (generated / "local.py").write_text(
            'secret = "synthetic_secret_token"\n', encoding="utf-8"
        )
        docs = root / "docs"
        docs.mkdir()
        (docs / "guide.py").write_text("documentation = True\n", encoding="utf-8")
        (root / ".env").write_text("TOKEN=private\n", encoding="utf-8")
        (root / "tracked.py").write_text("tracked = True\n", encoding="utf-8")
        self.init_real_git_repo(root)
        _root, scope = self.make_scope(root=root)

        default = repo_inventory.build_repository_plan(scope, self.args(), engine_module=engine)
        self.assertEqual(default["ignore_evaluation_mode"], "git_cli")
        default_exclusions = {
            item.get("path"): item.get("reason")
            for item in default["exclusions"] if item.get("path")
        }
        self.assertEqual(default_exclusions.get("generated/local.py"), "git_ignored")

        synthetic_pattern = re.compile(r"synthetic_secret_token")
        with mock.patch.object(engine, "SECRET_PATTERNS", [synthetic_pattern]):
            bypassed = repo_inventory.build_repository_plan(
                scope,
                self.args(
                    no_gitignore=True,
                    include_untracked=True,
                    ignore=["docs"],
                ),
                engine_module=engine,
            )

        self.assertEqual(bypassed["ignore_evaluation_mode"], "git_cli_gitignore_bypassed")
        self.assertIs(bypassed["gitignore_bypassed"], True)
        self.assertEqual(bypassed["active_ignore_patterns"], ["docs"])
        selected = {
            item["canonical_path"]: item["tracking_status"]
            for item in bypassed["selected_files"]
        }
        self.assertEqual(selected["generated/local.py"], "untracked")
        self.assertEqual(selected["tracked.py"], "tracked")
        self.assertNotIn(".env", selected)
        self.assertFalse(any(path.startswith(".git/") for path in selected))
        self.assertFalse(any(path.startswith("docs/") for path in selected))
        self.assertTrue(any(
            item["canonical_path"] == "generated/local.py"
            and item["pattern_name"] == "secret_pattern_1"
            for item in bypassed["secret_warnings"]
        ))

        with (root / ".gitignore").open("a", encoding="utf-8") as handle:
            handle.write("riri-ai-handoff/\n")
        with self.assertRaises(repo_inventory.RepositoryInventoryError) as caught:
            repo_inventory.build_repository_plan(
                scope,
                self.args(no_gitignore=True, include_untracked=True),
                engine_module=engine,
            )
        self.assertEqual(caught.exception.exit_code, 2)
        self.assertIn("handoff path is ignored", str(caught.exception))

    def test_fallback_gitignore_bypass_keeps_handoff_visibility_fail_closed(self):
        root, scope = self.make_scope()
        (root / ".gitignore").write_text("generated/local.py\n", encoding="utf-8")
        generated = root / "generated"
        generated.mkdir()
        (generated / "local.py").write_text("ignored = True\n", encoding="utf-8")

        plan = self.build_fallback(
            scope,
            self.args(no_gitignore=True, include_untracked=True),
        )
        self.assertEqual(plan["ignore_evaluation_mode"], "fallback_gitignore_bypassed")
        self.assertIs(plan["gitignore_bypassed"], True)

        manual_root, manual_scope = self.make_scope(
            root=self.base / "manual-project", git=False,
        )
        (manual_root / ".gitignore").write_text("generated/manual.py\n", encoding="utf-8")
        (manual_root / "generated").mkdir()
        (manual_root / "generated" / "manual.py").write_text("manual = True\n", encoding="utf-8")
        manual_plan = repo_inventory.build_repository_plan(
            manual_scope,
            self.args(no_gitignore=True, include_untracked=True),
            engine_module=engine,
        )
        self.assertEqual(manual_plan["ignore_evaluation_mode"], "fallback_gitignore_bypassed")
        self.assertIs(manual_plan["gitignore_bypassed"], True)
        self.assertIn(
            "generated/manual.py",
            {item["canonical_path"] for item in manual_plan["selected_files"]},
        )
        selected = {
            item["canonical_path"]: item["tracking_status"]
            for item in plan["selected_files"]
        }
        self.assertEqual(selected["generated/local.py"], "tracked_unknown")

        with (root / ".gitignore").open("a", encoding="utf-8") as handle:
            handle.write("riri-ai-handoff/\n")
        with self.assertRaises(repo_inventory.RepositoryInventoryError) as caught:
            self.build_fallback(
                scope,
                self.args(no_gitignore=True, include_untracked=True),
            )
        self.assertEqual(caught.exception.exit_code, 2)
        self.assertIn("handoff path is ignored", str(caught.exception))

        (root / ".gitignore").write_text("[unterminated\n", encoding="utf-8")
        with self.assertRaises(repo_inventory.RepositoryInventoryError) as caught:
            self.build_fallback(
                scope,
                self.args(no_gitignore=True, include_untracked=True),
            )
        self.assertEqual(caught.exception.exit_code, 2)
        self.assertIn(".gitignore", str(caught.exception))

    def test_ignore_negation_is_rejected_and_bypass_requires_untracked_opt_in(self):
        root, scope = self.make_scope(git=False)
        (root / "keep.py").write_text("keep = True\n", encoding="utf-8")
        for pattern in ("!keep.py", "  !keep.py"):
            with self.subTest(pattern=pattern):
                with self.assertRaises(repo_inventory.RepositoryInventoryError) as caught:
                    self.build_fallback(scope, self.args(ignore=[pattern]))
                self.assertEqual(caught.exception.exit_code, 2)
                self.assertIn("! negation", str(caught.exception))

        with self.assertRaises(repo_inventory.RepositoryInventoryError) as caught:
            self.build_fallback(scope, self.args(no_gitignore=True))
        self.assertEqual(caught.exception.exit_code, 2)
        self.assertIn("--include-untracked", str(caught.exception))

    def test_v2_t18_anti_self_ingestion_and_pointer_gitignore_guard(self):
        """V2-T18: Anti-self-ingestion skips active, ledger-owned sibling, sentinel, pointer, and legacy trees."""
        root, scope = self.make_scope(git=False)
        (root / "src.py").write_text("x = 1\n", encoding="utf-8")

        # Legacy v1 tree with valid marker
        legacy = root / "riri-ai-handoff" / "packs" / "p_part"
        legacy.mkdir(parents=True)
        (root / "riri-ai-handoff" / ".riri-handoff-marker.json").write_text(
            json.dumps({"tool_id": "riri_splitter", "output_kind": "repository_handoff", "schema_version": 1}),
            encoding="utf-8",
        )
        (legacy / "1_fake.py").write_text("bad = 1\n", encoding="utf-8")

        # AI-Only v2.2 sentinel directory (prefixless folder, no JSON files)
        sentinel_v22 = root / "cloned-slices-v22"
        (sentinel_v22 / "src__app").mkdir(parents=True)
        (sentinel_v22 / "00_MAP.md").write_text("# AI Code Slices Map — Riri v2.2\n", encoding="utf-8")
        (sentinel_v22 / "src__app" / "01_L1-10.py.txt").write_text("bad = 22\n", encoding="utf-8")

        # AI-Only v2.1 sentinel directory (no JSON files!)
        sentinel_v21 = root / "cloned-slices"
        (sentinel_v21 / "01_src__app").mkdir(parents=True)
        (sentinel_v21 / "00_MAP.md").write_text("# AI Code Slices Map — Riri v2.1\n", encoding="utf-8")
        (sentinel_v21 / "01_src__app" / "01_L1-10.py.txt").write_text("bad = 21\n", encoding="utf-8")

        # Legacy AI-Only v2.0 sentinel directory (no JSON files!)
        sentinel = root / "cloned-audit"
        (sentinel / "1").mkdir(parents=True)
        (sentinel / "README.md").write_text("# AI Audit Map — Riri v2\n", encoding="utf-8")
        (sentinel / "MAP.md").write_text("# AI Audit Map\n", encoding="utf-8")
        (sentinel / "1" / "1.py").write_text("bad = 2\n", encoding="utf-8")

        # Root pointer files (matching actual v2.2, v2.1 & legacy v2.0 pointer sentinels)
        (root / "AI_CODE_SLICES.md").write_text("# AI Code Slices — Riri v2.2\nSee ai-code-slices/00_MAP.md\n", encoding="utf-8")
        (root / "AI_CODE_SLICES_2.md").write_text("# AI Code Slices — Riri v2.1\nSee ai-code-slices-2/00_MAP.md\n", encoding="utf-8")
        (root / "README_riri.md").write_text("# Riri AI Audit Pointer\nSee ai-audit/README.md\n", encoding="utf-8")
        (root / "README_riri_2.md").write_text("# Riri AI Audit Pointer\nSee ai-audit-2/README.md\n", encoding="utf-8")

        # Custom ledger-owned handoff dir without sentinel file inside
        from riri_splitter import repo_ledger
        custom_owned = root / "custom-ledger-audit"
        custom_owned.mkdir()
        (custom_owned / "notes.md").write_text("custom\n", encoding="utf-8")

        with mock.patch.object(
            repo_ledger,
            "list_owned_paths_for_repo",
            return_value={"handoff_dirs": {"custom-ledger-audit"}, "pointers": {"AI_CODE_SLICES.md", "README_riri.md"}},
        ):
            plan = repo_inventory.build_repository_plan(
                scope, self.args(include_untracked=True, all_extensions=True), engine_module=engine,
            )
            scanned_files, _ = engine.scan_source_files(root, None, filter_extensions=False)

        plan_paths = {item["canonical_path"] for item in plan["selected_files"]}
        self.assertEqual(plan_paths, {"src.py"})
        self.assertEqual([p.name for p in scanned_files], ["src.py"])

        # Root pointer ignored by .gitignore fails closed (exit 2).
        (root / ".gitignore").write_text("AI_CODE_SLICES.md\n", encoding="utf-8")
        args_ptr = self.args(include_untracked=True)
        args_ptr.no_root_pointer = False
        with self.assertRaises(repo_inventory.RepositoryInventoryError) as caught:
            self.build_fallback(scope, args_ptr)
        self.assertEqual(caught.exception.exit_code, 2)
        self.assertIn("AI_CODE_SLICES.md", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
