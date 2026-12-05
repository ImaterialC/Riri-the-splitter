from __future__ import annotations

import ast
import contextlib
import hashlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from riri_splitter import engine as riri_engine
from riri_splitter.estimator import estimate_source


def estimate_settings(**overrides):
    value = {
        "max_lines": 100,
        "max_bytes_kb": 64,
        "max_tokens": 9000,
        "threshold_lines": 1,
        "threshold_bytes_kb": 0,
        "context_lines": 4,
        "max_file_mb": 128,
        "encoding": "auto",
        "extensions": "",
        "ignore_patterns": "",
        "include_sensitive": False,
        "strategy": "max_budget",
        "target_parts": 4,
        "filter_extensions": True,
        "include_subfolders": True,
        "extended_context": True,
    }
    value.update(overrides)
    return value


class AuditRegressionTests(unittest.TestCase):
    @staticmethod
    def _source_index_file(part_dir: Path) -> Path:
        candidates = sorted(part_dir.glob("0_INDEX_*.md"))
        return candidates[0] if candidates else part_dir / "INDEX.md"

    @staticmethod
    def _project_index_file(root: Path) -> Path:
        marker_path = root / riri_engine.ROOT_MARKER
        if marker_path.is_file():
            marker = json.loads(marker_path.read_text(encoding="utf-8"))
            recorded = marker.get("project_index", {}).get("filename")
            if isinstance(recorded, str) and Path(recorded).name == recorded:
                return root / recorded
        candidates = sorted(root.glob("0_INDEX_*.md"))
        return candidates[0] if candidates else root / "INDEX.md"

    def _split(self, source: Path, output: Path) -> Path:
        source.write_text(
            "".join(f"def item_{index}():\n    return {index}\n\n" for index in range(24)),
            encoding="utf-8",
        )
        code = riri_engine.main([
            "split", str(source), "--output", str(output),
            "--max-lines", "8", "--max-bytes", "4096",
            "--max-tokens", "9000", "--threshold-lines", "1",
            "--threshold-bytes", "0",
        ])
        self.assertEqual(code, 0)
        return next(output.glob("*_part"))

    def test_docker_credential_path_is_sensitive_and_estimate_skips_it(self) -> None:
        self.assertTrue(riri_engine._looks_sensitive(Path("project/.docker/config.json")))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "project"
            docker = root / ".docker"
            docker.mkdir(parents=True)
            (docker / "config.json").write_text(
                '{"auths":{"registry.example":{"auth":"dXNlcjpwYXNzd29yZA=="}}}',
                encoding="utf-8",
            )
            result = estimate_source(root, Path(folder) / "output", estimate_settings())
            self.assertEqual(result["files"], 0)
            self.assertEqual(result["skipped_sensitive"], 1)

    def test_estimate_does_not_exclude_source_when_output_is_its_ancestor(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = base / "project" / "src"
            root.mkdir(parents=True)
            (root / "module.py").write_text("value = 1\n", encoding="utf-8")
            result = estimate_source(root, base, estimate_settings())
            self.assertEqual(result["files"], 1)
            self.assertEqual(result["skipped_sensitive"], 0)

    def test_markdown_fences_require_matching_character_and_sufficient_length(self) -> None:
        source = (
            "# Outside before\n"
            "````python\n"
            "# Inside after short fence\n"
            "```\n"
            "# Still inside\n"
            "````\n"
            "# Outside after long fence\n"
            "~~~text\n"
            "# Tilde content\n"
            "```\n"
            "# Still inside tilde fence\n"
            "~~~\n"
            "# Outside after tilde fence\n"
            "    ```\n"
            "    # Four-space-indented code, not a heading\n"
        )
        analysis = riri_engine.analyse_markdown(source)
        self.assertEqual(
            analysis.headings,
            ["Outside before", "Outside after long fence", "Outside after tilde fence"],
        )
        self.assertNotIn(4, analysis.boundaries)
        self.assertIn(7, analysis.boundaries)
        self.assertIn(13, analysis.boundaries)
    def test_exact_parts_has_an_explicit_backpointer_memory_limit(self) -> None:
        source_text = "".join(f"value_{index} = {index}\n" for index in range(6))
        atoms = riri_engine.make_atoms(source_text, "utf-8", b"", 4096, 9000)
        analysis = riri_engine.analyse_python(source_text)
        with mock.patch.object(riri_engine, "MAX_EXACT_DP_CELLS", 1):
            with self.assertRaisesRegex(RuntimeError, "safe limit"):
                riri_engine.make_partition(
                    atoms, analysis, max_lines=3, max_bytes=4096,
                    max_tokens=9000, target_parts=2,
                )

    def test_join_rejects_parts_and_manifest_changed_without_matching_index(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "module.py"
            output_root = base / "generated"
            part_dir = self._split(source, output_root)
            manifest_path = part_dir / riri_engine.SOURCE_MANIFEST
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

            first = manifest["parts"][0]
            part_path = part_dir / first["filename"]
            changed = part_path.read_bytes() + b" "
            part_path.write_bytes(changed)
            first["raw_bytes"] = len(changed)
            first["sha256"] = hashlib.sha256(changed).hexdigest()
            rebuilt = b"".join(
                (part_dir / item["filename"]).read_bytes()
                for item in manifest["parts"]
            )
            digest = hashlib.sha256(rebuilt).hexdigest()
            manifest["source_bytes"] = len(rebuilt)
            manifest["source_sha256"] = digest
            manifest["reconstruction_sha256"] = digest
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

            restored = base / "restored.py"
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = riri_engine.main([
                    "join", str(part_dir), "--output", str(restored),
                ])
            self.assertNotEqual(code, 0)
            self.assertIn("differs from the manifest", output.getvalue())
            self.assertFalse(restored.exists())

    def test_join_rejects_symlink_output_without_overwriting_its_target(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            part_dir = self._split(base / "module.py", base / "generated")
            target = base / "important-user-file.py"
            original = b"do not overwrite this file\\n"
            target.write_bytes(original)
            output_link = base / "joined.py"
            try:
                output_link.symlink_to(target)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Could not create a file symlink: {exc}")

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = riri_engine.main([
                    "join", str(part_dir), "--output", str(output_link), "--overwrite",
                ])

            self.assertEqual(code, 2)
            self.assertIn("symbolic-link/junction in Join output path", output.getvalue())
            self.assertEqual(target.read_bytes(), original)
            self.assertTrue(output_link.is_symlink())
            self.assertFalse(list(base.glob(".joined.py.*.tmp")))

    def test_verify_and_join_reject_symlinked_part_directory(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            part_dir = self._split(base / "module.py", base / "generated")
            part_link = base / "part-directory-link"
            try:
                part_link.symlink_to(part_dir, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Could not create a directory symlink: {exc}")

            for command, arguments in (
                ("verify", [ "verify", str(part_link) ]),
                ("join", [ "join", str(part_link), "--output", str(base / "restored.py") ]),
            ):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    code = riri_engine.main(arguments)
                self.assertEqual(code, 2, command)
                self.assertIn("symbolic-link/junction in part directory", output.getvalue(), command)
            self.assertFalse((base / "restored.py").exists())

    def test_verify_and_join_reject_symlinked_part_directory_parent(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            output_root = base / "generated"
            part_dir = self._split(base / "module.py", output_root)
            part_parent_link = base / "part-parent-link"
            try:
                part_parent_link.symlink_to(output_root, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Could not create a directory symlink: {exc}")
            aliased_part_dir = part_parent_link / part_dir.name

            commands = (
                ["verify", str(aliased_part_dir)],
                ["join", str(aliased_part_dir), "--output", str(base / "restored.py")],
            )
            for arguments in commands:
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    code = riri_engine.main(arguments)
                self.assertEqual(code, 2)
                self.assertIn("symbolic-link/junction in part directory", output.getvalue())
            self.assertFalse((base / "restored.py").exists())

    def test_join_rejects_symlinked_output_parent(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            part_dir = self._split(base / "module.py", base / "generated")
            external = base / "external"
            external.mkdir()
            output_parent_link = base / "output-parent-link"
            try:
                output_parent_link.symlink_to(external, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Could not create a directory symlink: {exc}")
            restored = output_parent_link / "restored.py"

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = riri_engine.main([
                    "join", str(part_dir), "--output", str(restored),
                ])

            self.assertEqual(code, 2)
            self.assertIn("symbolic-link/junction in Join output path", output.getvalue())
            self.assertFalse((external / "restored.py").exists())
            self.assertFalse(list(external.glob(".restored.py.*.tmp")))

    def test_extended_manifest_size_is_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            part_dir = self._split(base / "module.py", base / "generated")
            with mock.patch.object(riri_engine, "MAX_MANIFEST_BYTES", 16):
                with self.assertRaisesRegex(RuntimeError, "exceeds the"):
                    riri_engine.load_part_manifest(part_dir)

    def test_declared_reconstruction_size_is_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            part_dir = self._split(base / "module.py", base / "generated")
            with mock.patch.object(riri_engine, "MAX_RECONSTRUCTION_BYTES", 1):
                with self.assertRaisesRegex(RuntimeError, "Reconstruction exceeds"):
                    riri_engine.load_part_manifest(part_dir)

    def test_root_index_fallback_never_overwrites_unowned_user_files(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            index = root / "INDEX.md"
            fallback = root / "AI_SPLIT_INDEX.generated.md"
            index.write_text("user index\n", encoding="utf-8")
            fallback.write_text("user fallback\n", encoding="utf-8")
            riri_engine._write_root_index(root, [{
                "status": "split", "source": "module.py", "parts": 2,
                "output": str(root / "module_part"),
            }])
            self.assertEqual(index.read_text(encoding="utf-8"), "user index\n")
            self.assertEqual(fallback.read_text(encoding="utf-8"), "user fallback\n")
            generated = [
                path for path in root.glob("0_INDEX_*.md")
                if "<!-- AI_CODE_SPLITTER_GENERATED_INDEX -->" in path.read_text(encoding="utf-8")
            ]
            self.assertEqual(len(generated), 1)

    def test_split_does_not_reuse_a_dangling_symlink_part_destination(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "module.py"
            output = base / "generated"
            output.mkdir()
            broken_target = base / "missing-target"
            link = output / "module_part"
            try:
                link.symlink_to(broken_target, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Could not create a directory symlink: {exc}")
            source.write_text(
                "".join(f"value_{index} = {index}\n" for index in range(60)),
                encoding="utf-8",
            )

            code = riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "8", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--compact-output",
            ])

            self.assertEqual(code, 0)
            self.assertTrue(link.is_symlink())
            self.assertFalse(broken_target.exists())
            generated = output / "module_2_part"
            self.assertTrue(generated.is_dir())
            self.assertEqual(riri_engine.main(["verify", str(generated)]), 0)

    def test_clean_recognizes_preserved_refresh_backups(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "module.py"
            output = base / "generated"
            part_dir = self._split(source, output)

            manifest = json.loads((part_dir / riri_engine.SOURCE_MANIFEST).read_text(encoding="utf-8"))
            source_part = part_dir / manifest["parts"][0]["filename"]
            source_part.write_bytes(source_part.read_bytes() + b"\\n# manual edit\\n")

            split_code = riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "8", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--force",
            ])
            self.assertEqual(split_code, 0)
            backups = list(output.glob("*.backup-*"))
            self.assertEqual(len(backups), 1)
            backup = backups[0]
            self.assertTrue(backup.is_dir())

            refreshed_parts = list(output.glob("*_part"))
            self.assertEqual(len(refreshed_parts), 1)
            clean_code = riri_engine.main(["clean", str(output), "--yes"])
            self.assertEqual(clean_code, 0)
            self.assertFalse(refreshed_parts[0].exists())
            self.assertTrue(backup.is_dir(), "Clean must preserve manually edited refresh backups by default")

            delete_modified_code = riri_engine.main([
                "clean", str(output), "--yes", "--delete-modified",
            ])
            self.assertEqual(delete_modified_code, 0)
            self.assertFalse(backup.exists(), "Explicit --delete-modified should include preserved refresh backups")

    def test_split_returns_nonzero_when_every_candidate_is_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source_root = base / "source"
            source_root.mkdir()
            (source_root / "binary.py").write_bytes(b"\x00\x01\x00\x02")
            output = base / "generated"
            log = io.StringIO()

            with contextlib.redirect_stdout(log):
                code = riri_engine.main([
                    "split", str(source_root), "--output", str(output),
                    "--all-extensions", "--max-lines", "8",
                    "--max-bytes", "4096", "--max-tokens", "9000",
                    "--threshold-lines", "1", "--threshold-bytes", "0",
                ])

            self.assertEqual(code, 1)
            self.assertIn("all candidate files were skipped", log.getvalue())
            self.assertIn("1 skipped", log.getvalue())

    def test_split_stays_successful_when_mixed_scan_processes_a_valid_file(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source_root = base / "source"
            source_root.mkdir()
            (source_root / "binary.py").write_bytes(b"\x00\x01\x00\x02")
            (source_root / "valid.py").write_text(
                "".join(f"value_{index} = {index}\n" for index in range(32)),
                encoding="utf-8",
            )
            output = base / "generated"
            log = io.StringIO()

            with contextlib.redirect_stdout(log):
                code = riri_engine.main([
                    "split", str(source_root), "--output", str(output),
                    "--all-extensions", "--max-lines", "8",
                    "--max-bytes", "4096", "--max-tokens", "9000",
                    "--threshold-lines", "1", "--threshold-bytes", "0",
                ])

            self.assertEqual(code, 0)
            self.assertIn("1 split", log.getvalue())
            self.assertIn("1 skipped", log.getvalue())

    @unittest.skipUnless(os.name == "nt", "Windows junction semantics only")
    def _create_junction(self, link: Path, target: Path) -> None:
        result = subprocess.run(
            f'mklink /J "{link}" "{target}"',
            shell=True,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0 or not link.exists():
            self.skipTest(f"Could not create a Windows junction: {result.stderr or result.stdout}")

    @unittest.skipUnless(os.name == "nt", "Windows junction semantics only")
    def test_source_scans_do_not_traverse_junctions(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "source"
            outside = base / "outside"
            source.mkdir()
            outside.mkdir()
            local_file = source / "local.py"
            local_file.write_text("local = 1\n", encoding="utf-8")
            external_file = outside / "external.py"
            external_file.write_text("external = 1\n", encoding="utf-8")
            self._create_junction(source / "linked", outside)

            args = riri_engine.build_parser().parse_args([
                "split", str(source), "--all-extensions",
            ])
            files, _ = riri_engine.collect_targets(source, base / "output", args)
            self.assertEqual(files, [local_file])

            estimate = estimate_source(
                source, base / "output", estimate_settings(filter_extensions=False),
            )
            self.assertEqual(estimate["files"], 1)

    @unittest.skipUnless(os.name == "nt", "Windows junction semantics only")
    def test_clean_prunes_output_junction_and_never_deletes_external_parts(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            output = base / "generated"
            local_part = self._split(base / "local.py", output)

            vault = base / "vault"
            vault.mkdir()
            external_part = self._split(base / "external.py", vault)
            self._create_junction(output / "external_link", vault)

            code = riri_engine.main(["clean", str(output), "--yes"])
            self.assertEqual(code, 0)
            self.assertFalse(local_part.exists())
            self.assertTrue(external_part.is_dir())

    @unittest.skipUnless(os.name == "nt", "Windows junction semantics only")
    def test_clean_preserves_owned_part_tree_containing_junction_even_with_delete_modified(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            output = base / "generated"
            part_dir = self._split(base / "module.py", output)
            vault = base / "vault"
            vault.mkdir()
            sentinel = vault / "keep.txt"
            sentinel.write_text("outside output root", encoding="utf-8")
            self._create_junction(part_dir / "outside_link", vault)

            code = riri_engine.main([
                "clean", str(output), "--yes", "--delete-modified",
            ])
            self.assertEqual(code, 0)
            self.assertTrue(part_dir.is_dir())
            self.assertTrue(sentinel.is_file())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "outside output root")


    def test_shared_scanner_prunes_only_nested_output_directory(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = base / "Project"
            src = root / "src"
            output = src / "riri-output"
            (root / "docs").mkdir(parents=True)
            output.mkdir(parents=True)
            (src / "core.py").write_text("core = 1\n", encoding="utf-8")
            (src / "parser.py").write_text("parser = 1\n", encoding="utf-8")
            (root / "docs" / "guide.py").write_text("guide = 1\n", encoding="utf-8")
            (output / "generated.py").write_text("generated = 1\n", encoding="utf-8")

            files, report = riri_engine.scan_source_files(
                root, output, recursive=True, extensions={".py"},
                filter_extensions=True,
            )
            relative = {path.relative_to(root).as_posix() for path in files}
            self.assertEqual(
                relative,
                {"src/core.py", "src/parser.py", "docs/guide.py"},
            )
            self.assertEqual(report["errors"], [])

            estimate = estimate_source(root, output, estimate_settings())
            self.assertEqual(estimate["files"], 3)
            self.assertEqual(estimate["skipped_unreadable"], 0)

    def test_estimator_and_split_share_generated_part_exclusion(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "Project"
            root.mkdir()
            source = root / "main.py"
            source.write_text(
                "".join(f"value_{index} = {index}\n" for index in range(40)),
                encoding="utf-8",
            )
            code = riri_engine.main([
                "split", str(root), "--output", str(root),
                "--max-lines", "8", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--all-extensions",
            ])
            self.assertEqual(code, 0)
            estimate = estimate_source(root, root, estimate_settings())
            self.assertEqual(estimate["files"], 1)
            self.assertEqual(estimate["files_detail"][0]["source"], "main.py")

    def test_exact_parts_estimate_rejects_more_parts_than_available_atoms(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = base / "source"
            root.mkdir()
            (root / "two_lines.py").write_text("alpha = 1\nbeta = 2\n", encoding="utf-8")
            result = estimate_source(
                root, base / "output",
                estimate_settings(
                    strategy="exact_parts", target_parts=4,
                    max_lines=100, max_bytes_kb=64, max_tokens=9000,
                    threshold_lines=1, threshold_bytes_kb=0,
                ),
            )
            detail = result["files_detail"][0]
            self.assertEqual(detail["available_atoms"], 2)
            self.assertEqual(detail["status"], "infeasible")
            self.assertIn("only 2 non-empty split atom(s)", detail["reason"])
            self.assertEqual(detail["parts"], [])

    def test_exact_parts_estimate_rejects_indivisible_atom_budget_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = base / "source"
            root.mkdir()
            (root / "three_blocks.txt").write_text(("x" * 600 + "\n") * 3, encoding="utf-8")
            result = estimate_source(
                root, base / "output",
                estimate_settings(
                    strategy="exact_parts", target_parts=2,
                    max_lines=100, max_bytes_kb=1, max_tokens=9000,
                    threshold_lines=1, threshold_bytes_kb=0,
                ),
            )
            detail = result["files_detail"][0]
            self.assertEqual(detail["parts_by_budget"]["size"], 2)
            self.assertEqual(detail["available_atoms"], 3)
            self.assertEqual(detail["status"], "infeasible")
            self.assertIn("cannot be produced by the current exact planner", detail["reason"])

    def test_ai_route_without_symbols_is_reported_as_part_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "notes.txt"
            output = base / "generated"
            source.write_text(("paragraph text\n\n" * 30), encoding="utf-8")
            code = riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "5", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--compact-output",
            ])
            self.assertEqual(code, 0)
            part_dir = next(output.glob("*_part"))
            summary = riri_engine._summarize_part_directory(part_dir)
            route = riri_engine._simulate_ai_symbol_route(summary, 0)
            self.assertEqual(route["symbol_count"], 0)
            self.assertEqual(route["route_basis"], "part")
            self.assertEqual(route["part_fallback_count"], len(summary["manifest"]["parts"]))

    def test_scan_errors_are_returned_instead_of_silently_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()

            def failing_walk(*args, onerror=None, **kwargs):
                if onerror:
                    onerror(PermissionError("access denied", str(root / "private")))
                return iter(())

            with mock.patch.object(riri_engine.os, "walk", side_effect=failing_walk):
                result = estimate_source(root, Path(folder) / "output", estimate_settings())
            self.assertTrue(result["incomplete_scan"])
            self.assertEqual(len(result["scan_errors"]), 1)

    def test_github_cli_and_gcloud_credential_paths_are_sensitive(self) -> None:
        self.assertTrue(riri_engine._looks_sensitive(Path(".config/gh/hosts.yml")))
        self.assertTrue(riri_engine._looks_sensitive(Path(".config/gcloud/application_default_credentials.json")))
        self.assertTrue(riri_engine._looks_sensitive(Path("GitHub CLI/hosts.yml")))

    def test_project_index_refresh_removes_only_unchanged_generated_index(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "project"
            output = base / "output"
            source.mkdir()
            for name in ("one.py", "two.py"):
                (source / name).write_text("value = 1\n" * 20, encoding="utf-8")
            args = [
                "split", str(source), "--output", str(output),
                "--max-lines", "3", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0",
            ]
            self.assertEqual(riri_engine.main(args), 0)
            index = self._project_index_file(output)
            self.assertTrue(index.is_file())
            marker = json.loads((output / riri_engine.ROOT_MARKER).read_text(encoding="utf-8"))
            self.assertEqual(marker["project_index"]["filename"], index.name)
            self.assertTrue(index.name.startswith("0_INDEX_"))

            (source / "two.py").unlink()
            self.assertEqual(riri_engine.main(args), 0)
            self.assertFalse(index.exists())

    def test_project_index_manual_edits_are_preserved_when_project_shrinks(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "project"
            output = base / "output"
            source.mkdir()
            for name in ("one.py", "two.py"):
                (source / name).write_text("value = 1\n" * 20, encoding="utf-8")
            args = [
                "split", str(source), "--output", str(output),
                "--max-lines", "3", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0",
            ]
            self.assertEqual(riri_engine.main(args), 0)
            index = self._project_index_file(output)
            index.write_text(index.read_text(encoding="utf-8") + "\nUser notes.\n", encoding="utf-8")
            (source / "two.py").unlink()
            self.assertEqual(riri_engine.main(args), 0)
            self.assertTrue(index.is_file())
            self.assertIn("User notes.", index.read_text(encoding="utf-8"))



    def test_selected_file_symlink_is_rejected_by_scan_and_split(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            actual = base / "actual.py"
            actual.write_text("value = 1\n", encoding="utf-8")
            alias = base / "alias.py"
            try:
                alias.symlink_to(actual)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Symlinks are unavailable: {exc}")

            with self.assertRaisesRegex(ValueError, "symbolic link or junction"):
                riri_engine.scan_source_files(alias, base / "output")

            cli_output = io.StringIO()
            with contextlib.redirect_stdout(cli_output):
                cli_code = riri_engine.main([
                    "split", str(alias), "--output", str(base / "cli-output"),
                ])
            self.assertEqual(cli_code, 2)
            self.assertIn("symbolic link or junction source root", cli_output.getvalue())
            self.assertFalse((base / "cli-output").exists())

            result = riri_engine.split_one(
                alias, base / "output", base,
                type("Args", (), {"max_file_mb": 128})(),
            )
            self.assertEqual(result["status"], "skipped")
            self.assertEqual(result["reason"], "symbolic link or junction source")
            self.assertFalse((base / "output").exists())

    def test_selected_directory_symlink_is_not_traversed_as_scan_root(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            outside = base / "outside"
            outside.mkdir()
            secret = outside / "secret.py"
            secret.write_text("credential = 'not-for-splitting'\n", encoding="utf-8")
            alias = base / "linked-source"
            try:
                alias.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Directory symlinks are unavailable: {exc}")

            with self.assertRaisesRegex(ValueError, "symbolic link or junction"):
                riri_engine.scan_source_files(alias, base / "output")

            cli_output = io.StringIO()
            with contextlib.redirect_stdout(cli_output):
                cli_code = riri_engine.main([
                    "split", str(alias), "--output", str(base / "cli-output"),
                ])
            self.assertEqual(cli_code, 2)
            self.assertIn("symbolic link or junction source root", cli_output.getvalue())
            self.assertFalse((base / "cli-output").exists())
            self.assertTrue(secret.is_file())
            self.assertFalse((base / "output").exists())


    def test_split_rejects_reparse_point_in_mirrored_output_parent(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source_root = base / "source"
            nested = source_root / "nested"
            nested.mkdir(parents=True)
            source = nested / "module.py"
            source.write_text("".join(f"value_{index} = {index}\n" for index in range(30)), encoding="utf-8")

            output_root = base / "output"
            output_root.mkdir()
            outside = base / "outside"
            outside.mkdir()
            redirected_parent = output_root / "nested"
            try:
                if os.name == "nt":
                    self._create_junction(redirected_parent, outside)
                else:
                    redirected_parent.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Could not create an output directory link: {exc}")

            args = riri_engine.build_parser().parse_args([
                "split", str(source), "--output", str(output_root),
                "--max-lines", "3", "--max-bytes", "1024", "--max-tokens", "9000",
                "--threshold-lines", "1", "--threshold-bytes", "0",
            ])
            args.group_parts = False
            args.duplicate_part_sources = set()

            result = riri_engine.split_one(source, output_root, source_root, args)

            self.assertEqual(result["status"], "error")
            self.assertIn("symbolic link or junction", result["reason"])
            self.assertEqual(list(outside.iterdir()), [])
            self.assertEqual(list(redirected_parent.iterdir()), [])


    def test_split_rejects_symlink_or_junction_output_root_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "source.py"
            source.write_text("".join(f"def item_{i}():\n    return {i}\n\n" for i in range(24)), encoding="utf-8")
            outside = base / "outside"
            outside.mkdir()
            output_link = base / "output-link"
            try:
                if os.name == "nt":
                    self._create_junction(output_link, outside)
                else:
                    output_link.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Could not create an output directory link: {exc}")

            cli_output = io.StringIO()
            with contextlib.redirect_stdout(cli_output):
                code = riri_engine.main([
                    "split", str(source), "--output", str(output_link),
                    "--max-lines", "3", "--max-bytes", "1024",
                    "--max-tokens", "9000", "--threshold-lines", "1",
                    "--threshold-bytes", "0",
                ])

            self.assertEqual(code, 2)
            self.assertIn("in output root", cli_output.getvalue())
            self.assertEqual(list(outside.iterdir()), [])
            self.assertFalse((outside / riri_engine.ROOT_MARKER).exists())

    def test_split_rejects_reparse_point_in_output_root_ancestor(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "source.py"
            source.write_text(
                "".join(f"def item_{index}():\n    return {index}\n\n" for index in range(24)),
                encoding="utf-8",
            )
            real_parent = base / "real-parent"
            real_parent.mkdir()
            alias_parent = base / "alias-parent"
            try:
                if os.name == "nt":
                    self._create_junction(alias_parent, real_parent)
                else:
                    alias_parent.symlink_to(real_parent, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Could not create an ancestor directory link: {exc}")

            lexical_output = alias_parent / "new-output"
            cli_output = io.StringIO()
            with contextlib.redirect_stdout(cli_output):
                code = riri_engine.main([
                    "split", str(source), "--output", str(lexical_output),
                    "--max-lines", "3", "--max-bytes", "1024",
                    "--max-tokens", "9000", "--threshold-lines", "1",
                    "--threshold-bytes", "0",
                ])

            self.assertEqual(code, 2)
            self.assertIn("output root", cli_output.getvalue())
            self.assertFalse((real_parent / "new-output").exists())

    def test_clean_rejects_reparse_point_in_output_root_ancestor(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "source.py"
            output = base / "real-parent" / "output"
            output.parent.mkdir(parents=True)
            part_dir = self._split(source, output)
            original_part = next(part_dir.glob("P*"))
            original_bytes = original_part.read_bytes()

            alias_parent = base / "alias-parent"
            try:
                if os.name == "nt":
                    self._create_junction(alias_parent, output.parent)
                else:
                    alias_parent.symlink_to(output.parent, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Could not create an ancestor directory link: {exc}")

            cli_output = io.StringIO()
            with contextlib.redirect_stdout(cli_output):
                code = riri_engine.main(["clean", str(alias_parent / "output")])

            self.assertEqual(code, 2)
            self.assertIn("output root", cli_output.getvalue())
            self.assertTrue(part_dir.is_dir())
            self.assertEqual(original_part.read_bytes(), original_bytes)

    @unittest.skipUnless(hasattr(ast, "TryStar"), "ast.TryStar requires Python 3.11+")
    def test_python_ast_visits_except_star_handler_suites(self) -> None:
        source = (
            "try:\n"
            "    do_work()\n"
            "except* ValueError:\n"
            "    def handle_value_error():\n"
            "        return 1\n"
            "\n"
            "    def record_value_error():\n"
            "        return 2\n"
        )
        analysis = riri_engine.analyse_python(source)
        names = {symbol.name for symbol in analysis.symbols}
        self.assertIn("handle_value_error", names)
        self.assertIn("record_value_error", names)


    def test_symbol_catalog_integrity_fails_closed_across_maintenance_paths(self) -> None:
        for mutation in ("missing", "corrupt", "edited", "symlink"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                source = base / "catalog_guard.py"
                output = base / "generated"
                source.write_text(
                    "".join(f"def work_{index}():\n    return {index}\n\n" for index in range(24)),
                    encoding="utf-8",
                )
                self.assertEqual(riri_engine.main([
                    "split", str(source), "--output", str(output),
                    "--max-lines", "6", "--max-bytes", "4096",
                    "--max-tokens", "9000", "--threshold-lines", "1",
                    "--threshold-bytes", "0", "--compact-output",
                ]), 0)
                part_dir = next(output.glob("*_part"))
                manifest = riri_engine.load_part_manifest(part_dir)
                catalog = part_dir / riri_engine.SYMBOL_CATALOG
                external_target = base / "outside-catalog.md"
                external_target.write_text("outside user data", encoding="utf-8")

                if mutation == "missing":
                    catalog.unlink()
                elif mutation == "corrupt":
                    catalog.write_bytes(b"\xff\xfe not utf-8")
                elif mutation == "edited":
                    catalog.write_text("# manually edited catalog\n", encoding="utf-8")
                else:
                    catalog.unlink()
                    try:
                        catalog.symlink_to(external_target)
                    except (OSError, NotImplementedError):
                        continue

                verify_output = io.StringIO()
                with contextlib.redirect_stdout(verify_output):
                    verify_code = riri_engine.main(["verify", str(part_dir)])
                self.assertNotEqual(verify_code, 0)

                restored = base / "restored.py"
                join_output = io.StringIO()
                with contextlib.redirect_stdout(join_output):
                    join_code = riri_engine.main([
                        "join", str(part_dir), "--output", str(restored),
                        "--allow-modified",
                    ])
                self.assertNotEqual(join_code, 0)
                self.assertFalse(restored.exists())

                expected_config = {
                    key: value for key, value in manifest["config"].items()
                    if key != "tool_version"
                }
                self.assertFalse(riri_engine._part_dir_cache_valid(
                    part_dir, manifest["source_sha256"], manifest["config_signature"],
                    expected_config=expected_config,
                ))

                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(riri_engine.main(["clean", str(output), "--yes"]), 0)
                self.assertTrue(part_dir.is_dir(), "Clean must preserve an incomplete or manually changed catalog")
                if mutation in {"corrupt", "edited"}:
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(riri_engine.main([
                            "clean", str(output), "--yes", "--delete-modified",
                        ]), 0)
                    self.assertFalse(part_dir.exists())
                elif mutation == "symlink":
                    self.assertEqual(external_target.read_text(encoding="utf-8"), "outside user data")

    def test_v3_external_manifest_missing_or_symlink_is_never_treated_as_legacy(self) -> None:
        for mutation in ("missing", "corrupt", "symlink"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                source = base / "manifest_guard.py"
                output = base / "generated"
                source.write_text("".join(f"def task_{i}():\n    return {i}\n\n" for i in range(20)), encoding="utf-8")
                self.assertEqual(riri_engine.main([
                    "split", str(source), "--output", str(output),
                    "--max-lines", "6", "--max-bytes", "4096",
                    "--max-tokens", "9000", "--threshold-lines", "1",
                    "--threshold-bytes", "0", "--compact-output",
                ]), 0)
                part_dir = next(output.glob("*_part"))
                manifest_path = part_dir / riri_engine.SOURCE_MANIFEST
                if mutation == "missing":
                    manifest_path.unlink()
                elif mutation == "corrupt":
                    manifest_path.write_text("{not valid JSON", encoding="utf-8")
                else:
                    manifest_path.unlink()
                    target = base / "other-manifest.json"
                    target.write_text("{}", encoding="utf-8")
                    try:
                        manifest_path.symlink_to(target)
                    except (OSError, NotImplementedError):
                        continue
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertNotEqual(riri_engine.main(["verify", str(part_dir)]), 0)
                    self.assertNotEqual(riri_engine.main([
                        "join", str(part_dir), "--output", str(base / "joined.py"),
                    ]), 0)
                    self.assertEqual(riri_engine.main(["clean", str(output), "--yes"]), 0)
                self.assertTrue(part_dir.is_dir())

if __name__ == "__main__":
    unittest.main()
