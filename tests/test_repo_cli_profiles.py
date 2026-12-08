from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from riri_splitter import engine
from riri_splitter.repo_scope import MANUAL_NON_GIT_NOTICE


class RepositoryCliPreflightTests(unittest.TestCase):
    @staticmethod
    def _run(*args: object) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = engine.main([str(arg) for arg in args])
        return code, output.getvalue()

    @staticmethod
    def _snapshot(root: Path) -> tuple[str, ...]:
        return tuple(sorted(item.relative_to(root).as_posix() for item in root.rglob("*")))

    @staticmethod
    def _make_git_repo(root: Path) -> Path:
        root.mkdir(parents=True, exist_ok=True)
        (root / ".git").mkdir()
        return root

    def test_split_parser_repo_flags_are_safe_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            args = engine.build_parser().parse_args(["split", folder])
        self.assertIs(args.repo_mode, False)
        self.assertIsNone(args.repo_handoff_dir)
        self.assertIs(args.include_untracked, False)
        self.assertIs(args.no_gitignore, False)
        self.assertIs(args.no_pack_manifest, False)
        self.assertIs(args.use_repo_root, False)
        self.assertIs(args.manual_repo_root, False)
        self.assertIs(args.confirm_broad_run, False)
        self.assertIs(args.recover_orphans, False)

    def test_conflicting_and_repo_only_flags_fail_closed_without_writes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_git_repo(Path(folder) / "repo")
            source_file = root / "module.py"
            source_file.write_text("print('safe')\n", encoding="utf-8")
            cases = (
                ("repo-mode + create-gitignore", ("--repo-mode", "--create-gitignore", "--dry-run")),
                ("repo-mode + output", ("--repo-mode", "--output", str(root / "external"), "--dry-run")),
                ("handoff-dir without repo-mode", ("--repo-handoff-dir", "handoff")),
                ("include-untracked without repo-mode", ("--include-untracked",)),
                ("no-gitignore without repo-mode", ("--no-gitignore",)),
                ("no-pack-manifest without repo-mode", ("--no-pack-manifest",)),
                ("use-repo-root without repo-mode", ("--use-repo-root",)),
                ("manual-repo-root without repo-mode", ("--manual-repo-root",)),
                ("confirm-broad-run without repo-mode", ("--confirm-broad-run",)),
                ("recover-orphans without repo-mode", ("--recover-orphans",)),
                ("repo-mode + force", ("--repo-mode", "--force")),
                ("repo-mode + purge-existing", ("--repo-mode", "--purge-existing")),
                ("repo-mode + confirm-existing", ("--repo-mode", "--confirm-existing")),
                ("repo-mode + check-integrity", ("--repo-mode", "--check-integrity")),
                ("single-file target", ("--repo-mode", "--dry-run")),
            )
            for label, flags in cases:
                with self.subTest(case=label):
                    before = self._snapshot(root)
                    target = source_file if label == "single-file target" else root
                    code, output = self._run("split", target, *flags)
                    self.assertEqual(code, 2, output)
                    self.assertEqual(self._snapshot(root), before)

    def test_invalid_git_marker_bare_repo_and_git_metadata_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder)
            invalid = parent / "invalid-marker"
            invalid.mkdir()
            (invalid / ".git").write_text("not a gitdir pointer\n", encoding="utf-8")
            bare = parent / "bare"
            bare.mkdir()
            (bare / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
            (bare / "objects").mkdir()
            (bare / "refs").mkdir()
            repo = self._make_git_repo(parent / "repo")
            metadata = repo / ".git" / "objects"
            metadata.mkdir()
            cases = ((invalid, "invalid_marker"), (bare, "bare_repository"), (metadata, "inside_git_metadata"))
            for target, expected_status in cases:
                with self.subTest(status=expected_status):
                    before = self._snapshot(parent)
                    code, output = self._run("split", target, "--repo-mode", "--dry-run")
                    self.assertEqual(code, 2, output)
                    self.assertIn(expected_status, output)
                    self.assertEqual(self._snapshot(parent), before)

    def test_symlinked_target_is_rejected_without_writes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder)
            real_repo = self._make_git_repo(parent / "real-repo")
            link = parent / "linked-repo"
            try:
                link.symlink_to(real_repo, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Directory symlinks unavailable: {exc}")
            before = self._snapshot(parent)
            code, output = self._run("split", link, "--repo-mode", "--dry-run")
            self.assertEqual(code, 2, output)
            self.assertIn("reparse_point", output)
            self.assertEqual(self._snapshot(parent), before)

    def test_invalid_handoff_paths_and_case_collisions_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_git_repo(Path(folder) / "repo")
            (root / "Existing-Handoff").mkdir()
            unsafe = (
                "../escape",
                chr(92) * 2 + "server" + chr(92) + "share",
                "CON",
                ".git/child",
                "existing-handoff",
            )
            for handoff in unsafe:
                with self.subTest(handoff=handoff):
                    before = self._snapshot(root)
                    code, output = self._run(
                        "split", root, "--repo-mode", "--dry-run",
                        "--repo-handoff-dir", handoff,
                    )
                    self.assertEqual(code, 2, output)
                    self.assertIn("unsafe scope", output)
                    self.assertEqual(self._snapshot(root), before)

    def test_handoff_path_reparse_escape_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder)
            root = self._make_git_repo(parent / "repo")
            outside = parent / "outside"
            outside.mkdir()
            link = root / "redirect"
            try:
                link.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Directory symlinks unavailable: {exc}")
            before = self._snapshot(parent)
            code, output = self._run(
                "split", root, "--repo-mode", "--dry-run",
                "--repo-handoff-dir", "redirect/handoff",
            )
            self.assertEqual(code, 2, output)
            self.assertIn("unsafe scope", output)
            self.assertEqual(self._snapshot(parent), before)

    def test_not_found_requires_explicit_manual_root(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "plain-project"
            root.mkdir()
            before = self._snapshot(root)
            code, output = self._run("split", root, "--repo-mode", "--dry-run")
            self.assertEqual(code, 2, output)
            self.assertIn("--manual-repo-root", output)
            self.assertEqual(self._snapshot(root), before)

    def test_walk_limit_detection_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            detection = SimpleNamespace(status="walk_limit", diagnostic="bounded walk reached its limit")
            before = self._snapshot(root)
            with mock.patch("riri_splitter.engine.detect_repository_root", return_value=detection):
                code, output = self._run("split", root, "--repo-mode", "--dry-run")
            self.assertEqual(code, 2, output)
            self.assertIn("walk_limit", output)
            self.assertEqual(self._snapshot(root), before)

    def test_valid_git_root_nested_scope_and_explicit_root_promotion(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_git_repo(Path(folder) / "repo")
            nested = root / "src" / "component"
            nested.mkdir(parents=True)
            canonical_root = root.resolve()
            canonical_nested = nested.resolve()
            before = self._snapshot(root)

            code, output = self._run("split", root, "--repo-mode", "--dry-run")
            self.assertEqual(code, 0, output)
            self.assertIn(f"[REPO] repository_root={canonical_root}", output)
            self.assertIn(f"[REPO] scan_scope={canonical_root}", output)
            self.assertIn(f"[REPO] handoff_root={canonical_root / 'ai-code-slices'}", output)
            self.assertIn("[REPO] is_git_repo=true", output)
            self.assertIn("[REPO] include_untracked=false", output)
            self.assertIn("[REPO] create_gitignore=False", output)

            code, output = self._run("split", nested, "--repo-mode", "--dry-run")
            self.assertEqual(code, 0, output)
            self.assertIn(f"[REPO] repository_root={canonical_root}", output)
            self.assertIn(f"[REPO] scan_scope={canonical_nested}", output)
            self.assertNotEqual(root, nested)

            code, output = self._run(
                "split", nested, "--repo-mode", "--dry-run", "--use-repo-root",
            )
            self.assertEqual(code, 0, output)
            self.assertIn(f"[REPO] repository_root={canonical_root}", output)
            self.assertIn(f"[REPO] scan_scope={canonical_root}", output)
            self.assertEqual(self._snapshot(root), before)

    def test_manual_non_git_root_emits_notice_and_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "manual-project"
            root.mkdir()
            canonical_root = root.resolve()
            before = self._snapshot(root)
            code, output = self._run(
                "split", root, "--repo-mode", "--dry-run", "--manual-repo-root",
            )
            self.assertEqual(code, 0, output)
            self.assertIn(MANUAL_NON_GIT_NOTICE, output)
            self.assertIn("[REPO] is_git_repo=false", output)
            self.assertIn(f"[REPO] repository_root={canonical_root}", output)
            self.assertEqual(self._snapshot(root), before)

    def test_repo_mode_without_dry_run_generates_a_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_git_repo(Path(folder) / "repo")
            (root / "sample.py").write_text("value = 1\n", encoding="utf-8")
            code, output = self._run(
                "split", root, "--repo-mode", "--include-untracked",
            )
            self.assertEqual(code, 0, output)
            published_lines = [
                line for line in output.splitlines()
                if "] [REPO] RepoHandoffPublished: " in line
            ]
            self.assertEqual(len(published_lines), 1, output)
            published = json.loads(published_lines[0].split("] [REPO] RepoHandoffPublished: ", 1)[1])
            self.assertEqual(published["schema_version"], 2)
            self.assertEqual(published["layout_version"], 3)
            self.assertIs(published["full_integrity"], False)
            self.assertEqual(published["handoff_rel"], "ai-code-slices")
            self.assertEqual(published["pointer_rel"], "AI_CODE_SLICES.md")
            self.assertEqual(Path(published["handoff_root"]).resolve(), (root / "ai-code-slices").resolve())
            handoff = root / "ai-code-slices"
            self.assertTrue((handoff / "00_MAP.md").is_file())
            self.assertTrue((root / "AI_CODE_SLICES.md").is_file())
            self.assertFalse((handoff / "README.md").exists())
            self.assertFalse((handoff / "MAP.md").exists())
            self.assertFalse((handoff / ".riri-handoff-marker.json").exists())
            self.assertFalse((handoff / "handoff-manifest.json").exists())
            self.assertFalse((handoff / "exclusions.json").exists())
            self.assertFalse((handoff / ".ai-code-splitter-root.json").exists())
            self.assertFalse((root / ".ai-code-splitter-root.json").exists())
            self.assertFalse(any(path.name.startswith((".riri-handoff-stage-", ".riri-handoff-prev-")) for path in root.iterdir()))

            # Clean default AI-Only handoff, then verify --full-integrity emits in-repo JSON manifests.
            self.assertEqual(self._run("clean", handoff, "--yes")[0], 0)
            code2, output2 = self._run(
                "split", root, "--repo-mode", "--include-untracked", "--full-integrity",
            )
            self.assertEqual(code2, 0, output2)
            self.assertTrue((handoff / ".riri-handoff-marker.json").is_file())
            self.assertTrue((handoff / "handoff-manifest.json").is_file())
            self.assertTrue((handoff / "00_MAP.md").is_file())
            self.assertTrue((handoff / "exclusions.json").is_file())
            manifest = json.loads((handoff / "handoff-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["mode"], "repository_handoff")
            self.assertEqual(manifest["schema_version"], 2)
            self.assertEqual(manifest["layout_version"], 3)
            self.assertEqual(manifest["files"][0]["canonical_path"], "sample.py")

    @staticmethod
    def _repo_decision(output: str) -> dict[str, object]:
        lines = [
            line for line in output.splitlines()
            if "] [REPO] RepoDecision: " in line
        ]
        if len(lines) != 1:
            raise AssertionError(f"Expected one RepoDecision event, got {len(lines)}: {output}")
        return json.loads(lines[0].split("] [REPO] RepoDecision: ", 1)[1])

    def test_repo_exit_three_emits_untracked_opt_in_decision(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_git_repo(Path(folder) / "repo")
            (root / "sample.py").write_text("value = 1\\n", encoding="utf-8")
            with mock.patch("riri_splitter.repo_inventory._resolve_git_executable", return_value=None):
                code, output = self._run("split", root, "--repo-mode")
            self.assertEqual(code, 3, output)
            decision = self._repo_decision(output)
            self.assertEqual(decision["schema_version"], 1)
            self.assertEqual(decision["reason"], "requires_untracked_opt_in")
            self.assertEqual(decision["retry_flag"], "--include-untracked")
            self.assertEqual(decision["ignore_evaluation_mode"], "fallback_subset_global_unknown")

    def test_repo_exit_three_emits_confirmation_decision(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_git_repo(Path(folder) / "repo")
            for index in range(51):
                (root / f"module_{index:03}.py").write_text("abc\\n", encoding="utf-8")
            flags = (
                "--repo-mode", "--include-untracked",
                "--threshold-lines", "0", "--threshold-bytes", "0",
                "--max-lines", "1", "--max-bytes", "1", "--max-tokens", "1000000",
            )
            with mock.patch("riri_splitter.repo_inventory._resolve_git_executable", return_value=None):
                code, output = self._run("split", root, *flags)
            self.assertEqual(code, 3, output)
            decision = self._repo_decision(output)
            self.assertEqual(decision["reason"], "requires_confirmation")
            self.assertEqual(decision["retry_flag"], "--confirm-broad-run")
            self.assertEqual(decision["schema_version"], 1)
            self.assertEqual(decision["split_file_count"], 51)
            self.assertIn("split_files>50", decision["confirmation_reasons"])

    def test_repo_exit_three_emits_orphan_recovery_decision(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_git_repo(Path(folder) / "repo")
            (root / "sample.py").write_text("value = 1\\n", encoding="utf-8")
            orphan_state = SimpleNamespace(status="orphans_pending_recovery", message="recovery required", orphan_count=2)
            with (
                mock.patch("riri_splitter.repo_inventory._resolve_git_executable", return_value=None),
                mock.patch("riri_splitter.engine.repo_publish.inspect_orphaned_handoff_dirs", return_value=orphan_state),
            ):
                code, output = self._run("split", root, "--repo-mode", "--include-untracked")
            self.assertEqual(code, 3, output)
            decision = self._repo_decision(output)
            self.assertEqual(decision["reason"], "orphans_pending_recovery")
            self.assertEqual(decision["retry_flag"], "--recover-orphans")
            self.assertEqual(decision["orphan_count"], 2)

    def test_repo_exit_three_emits_modified_handoff_decision(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_git_repo(Path(folder) / "repo")
            (root / "sample.py").write_text("value = 1\\n", encoding="utf-8")
            modified_state = SimpleNamespace(status="modified_or_extra", message="user edits detected")
            with (
                mock.patch("riri_splitter.repo_inventory._resolve_git_executable", return_value=None),
                mock.patch("riri_splitter.engine.repo_publish.inspect_orphaned_handoff_dirs", return_value=modified_state),
            ):
                code, output = self._run("split", root, "--repo-mode", "--include-untracked")
            self.assertEqual(code, 3, output)
            decision = self._repo_decision(output)
            self.assertEqual(decision["reason"], "modified_or_extra")
            self.assertIsNone(decision["retry_flag"])
            self.assertEqual(decision["operation"], "split")
            self.assertEqual(decision["handoff_rel"], "ai-code-slices")

    def test_repo_clean_refusal_emits_modified_handoff_decision(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_git_repo(Path(folder) / "repo")
            (root / "sample.py").write_text("value = 1\\n", encoding="utf-8")
            with mock.patch("riri_splitter.repo_inventory._resolve_git_executable", return_value=None):
                code, output = self._run("split", root, "--repo-mode", "--include-untracked")
            self.assertEqual(code, 0, output)
            handoff = root / "ai-code-slices"
            (handoff / "00_MAP.md").write_text("manual change\\n", encoding="utf-8")
            code, clean_output = self._run("clean", handoff, "--yes")
            self.assertEqual(code, 3, clean_output)
            decision = self._repo_decision(clean_output)
            self.assertEqual(decision["reason"], "modified_or_extra")
            self.assertIsNone(decision["retry_flag"])
            self.assertEqual(decision["operation"], "clean")
            self.assertEqual(decision["handoff_rel"], "ai-code-slices")

    def test_non_repository_mode_stdout_matches_golden_legacy_snapshot(self) -> None:
        fixed_time = "2026-01-01 00:00:00"
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "input"
            target.mkdir()
            source = target / "sample.py"
            source.write_text("print('hello')\n", encoding="utf-8")
            resolved_target = target.resolve()
            args = engine.build_parser().parse_args(["split", str(target), "--dry-run"])
            self.assertIs(args.repo_mode, False)
            capture = io.StringIO()
            with (
                mock.patch.object(engine, "timestamp_now", return_value=fixed_time),
                mock.patch.object(engine.time, "perf_counter", return_value=5.0),
                mock.patch.object(engine, "collect_targets", return_value=([source], target)),
                contextlib.redirect_stdout(capture),
            ):
                code = engine.main(["split", str(target), "--dry-run"])
            expected = (
                f"[{fixed_time}] [SPLIT] Split started\n"
                f"[{fixed_time}] [CONFIG] Configuration: Maximum budgets; output=Extended AI context; "
                f"budgets=600 lines / 64.00 KB / ~9,000 estimated tokens; neighbor context=0 lines; "
                f"source root={resolved_target}; output root={resolved_target.parent}\n"
                f"[{fixed_time}] [SCAN] Starting target scan: input\n"
                f"[{fixed_time}] [SCAN] Scan complete: 1 candidate file(s).\n"
                f"[{fixed_time}] [SOURCES] Sources (1):\n"
                f"[{fixed_time}] [SOURCE] sample.py\n"
                f"[{fixed_time}] [RESULT] Dry run complete in 00:00.000; no files were written.\n"
            )
            self.assertEqual(code, 0)
            self.assertEqual(capture.getvalue(), expected)
            self.assertEqual(tuple(sorted(p.name for p in resolved_target.iterdir())), ("sample.py",))


    def test_repo_mode_dry_run_runs_inventory_plan_without_writes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_git_repo(Path(folder) / "repo")
            source = root / "sample.py"
            source.write_text("print('inventory')\n", encoding="utf-8")
            before = self._snapshot(root)
            with mock.patch(
                "riri_splitter.repo_inventory._resolve_git_executable",
                return_value=None,
            ):
                code, output = self._run("split", root, "--repo-mode", "--dry-run")
            self.assertEqual(code, 0, output)
            self.assertIn("ignore_evaluation_mode=fallback_subset_global_unknown", output)
            self.assertIn("requires_untracked_opt_in=true", output)
            self.assertIn("RepositoryPlan: ", output)
            plan_line = next(
                line.split("RepositoryPlan: ", 1)[1]
                for line in output.splitlines()
                if "RepositoryPlan: " in line
            )
            plan = json.loads(plan_line)
            self.assertEqual(plan["selected_files"][0]["canonical_path"], "sample.py")
            self.assertEqual(plan["selected_files"][0]["tracking_status"], "tracked_unknown")
            self.assertEqual(self._snapshot(root), before)

    def test_repo_mode_dry_run_broad_confirmation_still_returns_zero(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_git_repo(Path(folder) / "repo")
            for index in range(51):
                (root / f"module_{index:03}.py").write_text("abc\n", encoding="utf-8")
            before = self._snapshot(root)
            flags = (
                "--repo-mode", "--dry-run", "--threshold-lines", "0",
                "--threshold-bytes", "0", "--max-lines", "1",
                "--max-bytes", "1", "--max-tokens", "1000000",
            )
            with mock.patch(
                "riri_splitter.repo_inventory._resolve_git_executable",
                return_value=None,
            ):
                code, output = self._run("split", root, *flags)
            self.assertEqual(code, 0, output)
            self.assertIn("requires_confirmation=true", output)
            plan_line = next(
                line.split("RepositoryPlan: ", 1)[1]
                for line in output.splitlines()
                if "RepositoryPlan: " in line
            )
            plan = json.loads(plan_line)
            self.assertTrue(plan["requires_confirmation"])
            self.assertIn("split_files>50", plan["confirmation_reasons"])
            self.assertEqual(self._snapshot(root), before)

    def test_repo_mode_dry_run_root_ignore_conflict_returns_two_without_writes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_git_repo(Path(folder) / "repo")
            (root / ".gitignore").write_text("ai-code-slices/\n", encoding="utf-8")
            (root / "sample.py").write_text("x = 1\n", encoding="utf-8")
            before = self._snapshot(root)
            with mock.patch(
                "riri_splitter.repo_inventory._resolve_git_executable",
                return_value=None,
            ):
                code, output = self._run("split", root, "--repo-mode", "--dry-run")
            self.assertEqual(code, 2, output)
            self.assertIn("handoff path is ignored", output)
            self.assertEqual(self._snapshot(root), before)

    def test_repo_mode_dry_run_hard_plan_cap_returns_two(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_git_repo(Path(folder) / "repo")
            (root / "sample.py").write_text("x = 1\n", encoding="utf-8")
            before = self._snapshot(root)
            error = engine.repo_inventory.RepositoryInventoryError(
                "Repository plan exceeds max_total_parts", 2
            )
            with mock.patch.object(
                engine.repo_inventory, "build_repository_plan", side_effect=error
            ):
                code, output = self._run("split", root, "--repo-mode", "--dry-run")
            self.assertEqual(code, 2, output)
            self.assertIn("max_total_parts", output)
            self.assertEqual(self._snapshot(root), before)


    def test_no_gitignore_requires_repository_mode_and_untracked_opt_in(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_git_repo(Path(folder) / "repo")
            for flags in (
                ("--repo-mode", "--no-gitignore", "--dry-run"),
                ("--repo-mode", "--no-gitignore"),
            ):
                with self.subTest(flags=flags):
                    code, output = self._run("split", root, *flags)
                    self.assertEqual(code, 2, output)
                    self.assertIn("--include-untracked", output)

            code, output = self._run(
                "split", root, "--repo-mode", "--ignore", "!keep.py", "--dry-run",
            )
            self.assertEqual(code, 2, output)
            self.assertIn("! negation", output)

    def test_t24_cli_help_and_safe_quoted_discoverability_snippets(self) -> None:
        help_text = engine.build_parser()._subparsers._group_actions[0].choices["split"].format_help()
        for expected_flag in ("--no-pack-manifest", "--full-integrity", "--no-root-pointer", "--map-hashes", "--on-collision"):
            self.assertIn(expected_flag, help_text)

        snippets = engine._format_repo_cli_snippets(
            Path("/tmp/my project/ai-code-slices"),
            "ai-code-slices",
            full_integrity=True,
            pack_manifests_included=False,
            pointer_rel="AI_CODE_SLICES.md",
        )
        joined = "\n".join(snippets)
        self.assertIn("ai-code-slices/00_MAP.md", joined)
        self.assertIn("AI_CODE_SLICES.md", joined)
        self.assertIn("--no-pack-manifest", joined)
        self.assertIn("'/tmp/my project/ai-code-slices'", joined)
        self.assertIn("PowerShell", joined)

        tricky = engine._format_repo_cli_snippets(
            Path("/tmp/a$b&c'd/ai-code-slices"),
            "ai-code-slices",
            full_integrity=True,
            pack_manifests_included=True,
        )
        tricky_text = "\n".join(tricky)
        self.assertIn("a$b&c''d", tricky_text)
        self.assertIn("cmd metacharacters", tricky_text)

    def test_v2_cli_repo_only_flags_require_repo_mode(self) -> None:
        """V2-T20 CLI: Repository v2 flags fail with exit 2 without --repo-mode."""
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_git_repo(Path(folder) / "repo")
            (root / "sample.py").write_text("x = 1\n", encoding="utf-8")
            for extra in (
                ("--full-integrity",),
                ("--no-root-pointer",),
                ("--map-hashes",),
                ("--on-collision=sibling",),
            ):
                with self.subTest(extra=extra):
                    code, out = self._run("split", root, *extra, "--dry-run")
                    self.assertEqual(code, 2, out)
                    self.assertIn("--repo-mode", out)


if __name__ == "__main__":
    unittest.main()
