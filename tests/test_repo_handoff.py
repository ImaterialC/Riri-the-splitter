from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from riri_splitter import engine, repo_handoff, repo_publish, repo_scope


class RepositoryHandoffTestSupport(unittest.TestCase):
    @staticmethod
    def _run(*args: object) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = engine.main([str(arg) for arg in args])
        return code, output.getvalue()

    @staticmethod
    def _make_repo(root: Path) -> Path:
        root.mkdir(parents=True, exist_ok=True)
        (root / ".git").mkdir()
        return root

    @staticmethod
    def _commit_git_files(root: Path, paths: tuple[str, ...]) -> str:
        subprocess.run(
            ["git", "init", "-q"],
            cwd=root,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for key, value in (
            ("user.name", "Riri Gate 5 Tests"),
            ("user.email", "riri-gate5-tests@example.invalid"),
        ):
            subprocess.run(
                ["git", "config", key, value],
                cwd=root,
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        subprocess.run(
            ["git", "add", "--", *paths],
            cwd=root,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        subprocess.run(
            ["git", "commit", "-qm", "Gate 5 tracked fixture"],
            cwd=root,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        return result.stdout.strip()

    def _generate(
        self,
        root: Path,
        *,
        extra_args: tuple[str, ...] = (),
    ) -> tuple[int, str, Path]:
        code, output = self._run(
            "split", root, "--repo-mode", "--include-untracked", *extra_args,
        )
        return code, output, root / "riri-ai-handoff"

    @staticmethod
    def _load_manifest(handoff: Path) -> dict:
        return json.loads((handoff / "handoff-manifest.json").read_text(encoding="utf-8"))


class RepositoryHandoffHashTests(RepositoryHandoffTestSupport):
    def test_dual_hash_normalizes_only_crlf_across_fd_chunk_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "boundary.bin"
            payload = b"A" * 65535 + b"\r\nB\rC\nD\r\nE\r"
            path.write_bytes(payload)
            raw, lf, size, applicable = repo_handoff.hash_source_dual(path)
            expected_lf = b"A" * 65535 + b"\nB\rC\nD\nE\r"
            self.assertEqual(size, len(payload))
            self.assertTrue(applicable)
            self.assertEqual(raw, hashlib.sha256(payload).hexdigest())
            self.assertEqual(lf, hashlib.sha256(expected_lf).hexdigest())
            self.assertEqual(raw, repo_publish.hash_source_raw(path)[0])

    def test_dual_hash_preserves_unsafe_path_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "source.py"
            path.write_text("value = 1\\n", encoding="utf-8")
            with mock.patch.object(
                repo_publish,
                "_assert_no_reparse_points",
                side_effect=repo_publish.PublishSafetyError("simulated reparse path"),
            ):
                with self.assertRaises(repo_publish.PublishSafetyError):
                    repo_handoff.hash_source_dual(path)

    def test_utf16_and_utf32_are_not_lf_normalized(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            cases = (
                ("utf16le.txt", b"\xff\xfe" + "A\r\nB".encode("utf-16-le"), "auto"),
                ("utf16be.txt", b"\xfe\xff" + "A\r\nB".encode("utf-16-be"), "auto"),
                ("utf32le.txt", b"\xff\xfe\x00\x00" + "A\r\nB".encode("utf-32-le"), "auto"),
                ("utf32be.txt", b"\x00\x00\xfe\xff" + "A\r\nB".encode("utf-32-be"), "auto"),
                ("explicit16.txt", "A\r\nB".encode("utf-16-le"), "utf-16-le"),
                ("explicit32.txt", "A\r\nB".encode("utf-32-be"), "utf-32-be"),
            )
            for name, payload, encoding in cases:
                with self.subTest(name=name):
                    path = base / name
                    path.write_bytes(payload)
                    raw, lf, size, applicable = repo_handoff.hash_source_dual(path, encoding=encoding)
                    self.assertEqual(raw, hashlib.sha256(payload).hexdigest())
                    self.assertEqual(lf, raw)
                    self.assertEqual(size, len(payload))
                    self.assertFalse(applicable)
                    self.assertEqual(raw, repo_publish.hash_source_raw(path)[0])

    def test_git_head_detached_loose_packed_worktree_and_unavailable_without_subprocess(self) -> None:
        detached_sha = "a" * 40
        branch_sha = "b" * 40
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)

            detached = self._make_repo(base / "detached")
            (detached / ".git" / "HEAD").write_text(detached_sha + "\n", encoding="ascii")
            detached_scope = SimpleNamespace(repository_root=detached, is_git_repo=True)

            loose = self._make_repo(base / "loose")
            (loose / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="ascii")
            loose_ref = loose / ".git" / "refs" / "heads"
            loose_ref.mkdir(parents=True)
            (loose_ref / "main").write_text(branch_sha + "\n", encoding="ascii")
            loose_scope = SimpleNamespace(repository_root=loose, is_git_repo=True)

            packed = self._make_repo(base / "packed")
            (packed / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="ascii")
            (packed / ".git" / "packed-refs").write_text(
                "# pack-refs with: peeled fully-peeled\n" + branch_sha + " refs/heads/main\n",
                encoding="ascii",
            )
            packed_scope = SimpleNamespace(repository_root=packed, is_git_repo=True)

            common = base / "common"
            common_git = common / ".git"
            worktree_git = common_git / "worktrees" / "wt"
            (worktree_git).mkdir(parents=True)
            (worktree_git / "commondir").write_text("../..\n", encoding="ascii")
            (worktree_git / "HEAD").write_text("ref: refs/heads/main\n", encoding="ascii")
            common_ref = common_git / "refs" / "heads"
            common_ref.mkdir(parents=True)
            (common_ref / "main").write_text(branch_sha + "\n", encoding="ascii")
            worktree = base / "worktree"
            worktree.mkdir()
            (worktree / ".git").write_text("gitdir: " + str(worktree_git) + "\n", encoding="utf-8")
            worktree_scope = SimpleNamespace(repository_root=worktree, is_git_repo=True)

            missing = self._make_repo(base / "missing")
            missing_scope = SimpleNamespace(repository_root=missing, is_git_repo=True)
            manual_scope = SimpleNamespace(repository_root=base, is_git_repo=False)

            with mock.patch.object(subprocess, "run", side_effect=AssertionError("Git subprocess must not run")):
                self.assertEqual(repo_handoff._read_git_head(detached_scope), (detached_sha, "resolved"))
                self.assertEqual(repo_handoff._read_git_head(loose_scope), (branch_sha, "resolved"))
                self.assertEqual(repo_handoff._read_git_head(packed_scope), (branch_sha, "resolved"))
                self.assertEqual(repo_handoff._read_git_head(worktree_scope), (branch_sha, "resolved"))
                self.assertEqual(repo_handoff._read_git_head(missing_scope), (None, "unavailable"))
                self.assertEqual(repo_handoff._read_git_head(manual_scope), (None, "unavailable"))


class RepositoryHandoffEnvelopeTests(RepositoryHandoffTestSupport):
    def test_real_cli_creates_flat_native_compact_packs_and_join_reconstructs(self) -> None:
        if shutil.which("git") is None:
            self.skipTest("Git executable is unavailable.")
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder)
            root = self._make_repo(parent / "repo")
            (root / "src").mkdir()
            small_bytes = b"value = 1\n"
            large_bytes = "".join(
                f"def function_{index:03d}():\n"
                f"    value = {index}\n"
                "    return value\n\n"
                for index in range(120)
            ).encode("utf-8")
            (root / "src" / "small.py").write_bytes(small_bytes)
            (root / "src" / "large.py").write_bytes(large_bytes)
            expected_head = self._commit_git_files(
                root, ("src/small.py", "src/large.py")
            )
            untracked_bytes = b"uncommitted = True\n"
            (root / "src" / "untracked.py").write_bytes(untracked_bytes)

            split_args = (
                "--threshold-lines", "2",
                "--threshold-bytes", "64",
                "--max-lines", "12",
                "--max-bytes", "65536",
                "--max-tokens", "10000",
            )
            code, output = self._run("split", root, "--repo-mode", *split_args)
            handoff = root / "riri-ai-handoff"
            self.assertEqual(code, 0, output)
            manifest = self._load_manifest(handoff)
            self.assertEqual(manifest["mode"], "repository_handoff")
            self.assertEqual(manifest["schema_version"], 1)
            self.assertEqual(manifest["git_head_sha"], expected_head)
            self.assertEqual(manifest["git_head_status"], "resolved")
            self.assertEqual(manifest["ignore_evaluation_mode"], "git_cli")
            self.assertTrue(manifest["inventory_complete"])
            records = {item["canonical_path"]: item for item in manifest["files"]}
            small = records["src/small.py"]
            large = records["src/large.py"]
            self.assertNotIn("src/untracked.py", records)
            exclusions = json.loads((handoff / "exclusions.json").read_text(encoding="utf-8"))
            exclusion_reasons = {
                item.get("path"): item["reason"]
                for item in exclusions["exclusions"]
                if item.get("path")
            }
            self.assertEqual(exclusion_reasons["src/untracked.py"], "untracked_not_opted_in")
            self.assertFalse(small["split"])
            self.assertEqual(small["tracking_status"], "tracked")
            self.assertIsNotNone(small["source_sha256_raw"])
            self.assertTrue(large["split"])
            self.assertEqual(large["tracking_status"], "tracked")
            self.assertEqual(
                large["source_sha256_raw"],
                repo_publish.hash_source_raw(root / "src" / "large.py")[0],
            )
            expected_pack_id = repo_scope.make_stable_source_id(
                "src/large.py", max_length=64
            ).lower()
            self.assertEqual(large["stable_source_id"], expected_pack_id)
            self.assertEqual(large["pack_rel_path"], f"packs/{expected_pack_id}_part")
            self.assertEqual(len(large["parts"]), large["part_count"])
            self.assertGreater(large["part_count"], 1)

            packs = handoff / "packs"
            pack_dirs = list(packs.iterdir())
            self.assertEqual([item.name for item in pack_dirs], [f"{expected_pack_id}_part"])
            pack_dir = pack_dirs[0]
            pack_manifest = engine.load_part_manifest(pack_dir)
            self.assertEqual(pack_manifest["index_format"], 3)
            self.assertFalse(pack_manifest["extended_output"])
            self.assertEqual(pack_manifest["source_sha256"], large["source_sha256_raw"])
            self.assertEqual(pack_manifest["source_relative_path"], "src/large.py")
            self.assertTrue((pack_dir / "3_SYMBOL_CATALOG.md").is_file())
            self.assertTrue((pack_dir / "1_MANIFEST.json").is_file())
            self.assertTrue(list(pack_dir.glob("0_INDEX_*.md")))
            self.assertFalse((pack_dir / ".ai-code-splitter-root.json").exists())
            self.assertFalse((handoff / ".ai-code-splitter-root.json").exists())
            self.assertFalse(any(handoff.glob("0_INDEX_*.md")))
            for part in large["parts"]:
                self.assertGreaterEqual(part["start_byte"], 0)
                self.assertGreater(part["end_byte"], part["start_byte"])
                self.assertGreaterEqual(part["start_line"], 1)
                self.assertGreaterEqual(part["end_line"], part["start_line"])
                self.assertEqual(part["rel_path"], f"{large['pack_rel_path']}/{part['filename']}")
            ranges = [(part["start_byte"], part["end_byte"]) for part in large["parts"]]
            self.assertEqual(ranges[0][0], 0)
            self.assertEqual(ranges[-1][1], len(large_bytes))
            for left, right in zip(ranges, ranges[1:]):
                self.assertEqual(left[1], right[0])

            code, verify_output = self._run("verify", handoff)
            self.assertEqual(code, 0, verify_output)

            overview_text = (handoff / "repository-overview.md").read_text(encoding="utf-8")
            hrefs = re.findall(r"\[(?:Index|Catalog)\]\(([^)]+)\)", overview_text)
            self.assertEqual(len(hrefs), 2)
            for href in hrefs:
                with self.subTest(href=href):
                    self.assertNotIn("&#95;", href)
                    resolved = (handoff / urllib.parse.unquote(href)).resolve()
                    resolved.relative_to(handoff.resolve())
                    self.assertTrue(resolved.is_file(), href)

            output_path = parent / "joined-large.py"
            code, join_output = self._run("join", pack_dir, "--output", output_path)
            self.assertEqual(code, 0, join_output)
            self.assertEqual(output_path.read_bytes(), large_bytes)

            for artifact in sorted(path for path in handoff.rglob("*") if path.is_file()):
                content = artifact.read_bytes()
                self.assertNotIn(str(root).encode("utf-8"), content, artifact.relative_to(handoff))
                temp_parent = str(root.parent).encode("utf-8")
                self.assertNotIn(temp_parent, content, artifact.relative_to(handoff))
                username = os.environ.get("USERNAME") or os.environ.get("USER") or os.environ.get("LOGNAME")
                if username and len(username) >= 3:
                    self.assertNotIn(username.encode("utf-8"), content, artifact.relative_to(handoff))
                hostname = socket.gethostname()
                if hostname and len(hostname) >= 3:
                    self.assertNotIn(hostname.encode("utf-8"), content, artifact.relative_to(handoff))
                self.assertNotRegex(content.decode("latin-1"), r"(?i)(?<![A-Za-z0-9])[A-Z]:[\\/]")
                self.assertNotRegex(content.decode("latin-1"), r"(?<!\S)(?:\\\\|//)[^\\/\s]+[\\/]")

            root_entries = [item.name for item in root.iterdir()]
            self.assertFalse(any(name.startswith((".riri-handoff-stage-", ".riri-handoff-prev-")) for name in root_entries))
            self.assertNotIn(".riri-handoff-locks", root_entries)

            code, clean_output = self._run("clean", handoff, "--yes")
            self.assertEqual(code, 0, clean_output)
            code, include_output = self._run(
                "split", root, "--repo-mode", "--include-untracked", *split_args,
            )
            self.assertEqual(code, 0, include_output)
            included_manifest = self._load_manifest(handoff)
            included_records = {
                item["canonical_path"]: item
                for item in included_manifest["files"]
            }
            self.assertEqual(
                included_records["src/untracked.py"]["tracking_status"],
                "untracked",
            )

    def test_host_identity_scrubbing_preserves_prose_and_only_redacts_path_segments(self) -> None:
        with mock.patch.dict(os.environ, {"USER": "in", "USERNAME": "in"}, clear=False):
            self.assertEqual(
                repo_handoff._scrub_host_text("src/main.py user guide developer login"),
                "src/main.py user guide developer login",
            )
            scrubbed = repo_handoff._scrub_host_text("Cannot open /workspace/in/private/file.txt")
            self.assertIn("<host-identity>", scrubbed)
            self.assertNotIn("/in/", scrubbed)

    def test_threshold_fit_file_maps_and_only_over_budget_file_is_packed(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "repo")
            mapped_source = root / "within-budget.py"
            mapped_source.write_text(
                "".join(f"value_{index:04d} = {index}\n" for index in range(350)),
                encoding="utf-8",
            )
            split_source = root / "over-budget.py"
            split_source.write_text(
                "".join(
                    f"def function_{index:04d}():\n    return {index}\n"
                    for index in range(450)
                ),
                encoding="utf-8",
            )

            code, output, handoff = self._generate(
                root,
                extra_args=(
                    "--threshold-lines", "300",
                    "--threshold-bytes", str(1024 * 1024),
                    "--max-lines", "600",
                    "--max-bytes", str(64 * 1024),
                    "--max-tokens", "9000",
                ),
            )

            self.assertEqual(code, 0, output)
            manifest = self._load_manifest(handoff)
            records = {
                item["canonical_path"]: item
                for item in manifest["files"]
            }
            self.assertFalse(records["within-budget.py"]["split"])
            self.assertTrue(records["over-budget.py"]["split"])
            self.assertTrue((handoff / records["over-budget.py"]["pack_rel_path"]).is_dir())
            self.assertEqual(
                len(list((handoff / "packs").iterdir())),
                1,
            )
            verify_code, verify_output = self._run("verify", handoff)
            self.assertEqual(verify_code, 0, verify_output)

    def test_kept_native_split_result_downgrades_to_mapped_and_verifies(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "repo")
            source = root / "large.py"
            source.write_text(
                "".join(
                    f"def function_{index:04d}():\n    return {index}\n"
                    for index in range(80)
                ),
                encoding="utf-8",
            )

            def keep_with_empty_pack_dir(*args, **kwargs):
                part_dir = Path(kwargs["part_dir_override"])
                part_dir.mkdir()
                return {
                    "status": "kept",
                    "reason": "Fits configured part budgets; source remains whole.",
                }

            with mock.patch.object(engine, "split_one", side_effect=keep_with_empty_pack_dir):
                code, output, handoff = self._generate(
                    root,
                    extra_args=(
                        "--threshold-lines", "2",
                        "--threshold-bytes", "32",
                        "--max-lines", "12",
                    ),
                )

            self.assertEqual(code, 0, output)
            manifest = self._load_manifest(handoff)
            record = next(
                item for item in manifest["files"]
                if item["canonical_path"] == "large.py"
            )
            self.assertFalse(record["split"])
            self.assertIsNotNone(record["source_sha256_raw"])
            self.assertIsNotNone(record["source_sha256_lf"])
            self.assertTrue(record["lf_hash_applicable"])
            self.assertFalse((handoff / "packs").exists())

            verify_code, verify_output = self._run("verify", handoff)
            self.assertEqual(verify_code, 0, verify_output)

    def test_split_source_with_path_examples_and_common_username_generates_successfully(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "repo")
            source_dir = root / "src"
            source_dir.mkdir()
            source = source_dir / "user_guide.py"
            source_text = (
                r'PATHS = (r"C:\example\path", "/tmp/demo", "//server/share")' + "\n"
                + "".join(
                    f"def function_{index:03d}():\n"
                    f"    value = {index}\n"
                    "    return value\n\n"
                    for index in range(80)
                )
            )
            source.write_text(source_text, encoding="utf-8")

            with mock.patch.dict(
                os.environ,
                {"USER": "user", "USERNAME": "user"},
                clear=False,
            ):
                code, output, handoff = self._generate(
                    root,
                    extra_args=(
                        "--threshold-lines", "2",
                        "--threshold-bytes", "64",
                        "--max-lines", "12",
                        "--max-bytes", "65536",
                        "--max-tokens", "10000",
                    ),
                )

            self.assertEqual(code, 0, output)
            manifest = self._load_manifest(handoff)
            record = next(
                item for item in manifest["files"]
                if item["canonical_path"] == "src/user_guide.py"
            )
            self.assertTrue(record["split"])
            overview = (handoff / "repository-overview.md").read_text(encoding="utf-8")
            self.assertIn("src/user&#95;guide.py", overview)
            self.assertNotIn("src/ma<user>.py", overview)

    def test_zero_pii_scanner_rejects_host_local_leaks_in_generated_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder)
            root = parent / "repository"
            stage = root / "stage"
            cases = (
                ("exclusions.json", str(root)),
                ("repository-overview.md", "/home/another-user/private/data.txt"),
                ("handoff-manifest.json", r"\\server\share\private.txt"),
            )
            for relative, leaked_value in cases:
                with self.subTest(relative=relative):
                    if stage.exists():
                        shutil.rmtree(stage)
                    stage.mkdir(parents=True)
                    metadata = stage / relative
                    metadata.parent.mkdir(parents=True, exist_ok=True)
                    metadata.write_text(leaked_value, encoding="utf-8")
                    with self.assertRaises(repo_publish.PublishSafetyError):
                        repo_handoff._assert_no_host_pii(stage, root)

    def test_zero_pii_scanner_rejects_foreign_posix_home_paths(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "repository"
            stage = root / "stage"
            stage.mkdir(parents=True)
            (stage / "exclusions.json").write_text(
                "external path: /home/another-user/private/data.txt\\n",
                encoding="utf-8",
            )
            with self.assertRaises(repo_publish.PublishSafetyError):
                repo_handoff._assert_no_host_pii(stage, root)

    def test_zero_pii_scanner_rejects_unc_paths_embedded_in_errors(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "repository"
            stage = root / "stage"
            stage.mkdir(parents=True)
            (stage / "exclusions.json").write_text(
                "read failure filename=\\\\server\\share\\private.txt",
                encoding="utf-8",
            )
            with self.assertRaises(repo_publish.PublishSafetyError):
                repo_handoff._assert_no_host_pii(stage, root)

    def test_exclusions_and_overview_are_bounded_and_redact_sensitive_names(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            count = 14000
            exclusions = [
                {
                    "path": f"docs/generated_{index:05d}_" + ("x" * 72) + ".py",
                    "reason": "git_ignored",
                    "rule": "must-not-copy-user-ignore-rule",
                }
                for index in range(count)
            ]
            exclusions.append({
                "path": ".env",
                "reason": "sensitive_path",
                "rule": ".env",
            })
            plan = {
                "exclusions": exclusions,
                "exclusion_rollups": [{"reason": "ignored_directory", "path": "vendor", "count": 3}],
                "scan_errors": [{
                    "path": ".env",
                    "error": "PermissionError",
                    "message": f"Cannot read {root / '.env'}",
                }],
                "missing_from_worktree": [".env", "src/missing.py"],
                "sensitive_skips": {"credential_file": 1},
            }
            exclusions_payload, truncated = repo_handoff._build_exclusions(plan, root, engine)
            encoded = repo_handoff._json_bytes(exclusions_payload)
            self.assertLessEqual(len(encoded), repo_handoff.EXCLUSIONS_MAX_BYTES)
            self.assertTrue(truncated)
            self.assertTrue(exclusions_payload["truncated"])
            self.assertEqual(exclusions_payload["category_counts"]["git_ignored"], count)
            self.assertEqual(exclusions_payload["category_counts"]["sensitive_path"], 1)
            self.assertNotIn(b".env", encoded)
            self.assertNotIn(b"must-not-copy-user-ignore-rule", encoded)
            self.assertNotIn(str(root).encode("utf-8"), encoded)

            records = [{
                "canonical_path": "src/" + f"long_generated_name_{index:04d}_" + ("n" * 52) + ".py",
                "byte_size": 100,
                "line_count": 10,
                "detected_eol": "lf",
                "split": False,
                "source_sha256_raw": "a" * 64,
            } for index in range(600)]
            overview, overview_truncated = repo_handoff._overview(
                {
                    "scan_scope_rel": "src",
                    "ignore_evaluation_mode": "fallback_subset_global_unknown",
                    "exclusion_rollups": [],
                },
                records,
                root,
                "riri-ai-handoff",
                None,
                False,
                engine,
            )
            self.assertLessEqual(len(overview), repo_handoff.OVERVIEW_MAX_BYTES)
            self.assertTrue(overview_truncated)
            overview_text = overview.decode("utf-8")
            self.assertIn(repo_handoff.OVERVIEW_TRUNCATION_BANNER, overview_text)
            self.assertIn("mapped files exceeded the aggregate hash budget", overview_text)
            self.assertIn("Mapped hashes complete: false", overview_text)

    def test_mapped_hash_budget_uses_stat_snapshot_and_stale_verify_skips_hash(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "repo")
            source = root / "mapped.py"
            source.write_text("value = 12345\n", encoding="utf-8")
            with mock.patch.object(repo_handoff, "MAX_MAPPED_HASH_BYTES", 4):
                code, output, handoff = self._generate(
                    root,
                    extra_args=("--threshold-lines", "100", "--threshold-bytes", "100000"),
                )
                self.assertEqual(code, 0, output)
                manifest = self._load_manifest(handoff)
                record = next(item for item in manifest["files"] if item["canonical_path"] == "mapped.py")
                self.assertFalse(record["split"])
                self.assertIsNone(record["source_sha256_raw"])
                self.assertIsNone(record["source_sha256_lf"])
                self.assertFalse(record["lf_hash_applicable"])
                self.assertEqual(record["hashes_omitted_reason"], "mapped_hash_budget_exceeded")
                self.assertFalse(manifest["mapped_hashes_complete"])
                self.assertIn(
                    "mapped files exceeded the aggregate hash budget",
                    (handoff / "repository-overview.md").read_text(encoding="utf-8"),
                )
                code, verify_output = self._run("verify", handoff, "--check-stale")
                self.assertEqual(code, 0, verify_output)
                self.assertIn("unhashed_skipped", verify_output)

    def test_source_drift_during_native_pack_build_returns_exit_one(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "repo")
            source = root / "large.py"
            source.write_text(
                "".join(f"def f{index}():\n    return {index}\n\n" for index in range(80)),
                encoding="utf-8",
            )
            original_split = engine.split_one

            def split_then_mutate(*args, **kwargs):
                result = original_split(*args, **kwargs)
                source.write_text("def changed():\n    return 'changed'\n", encoding="utf-8")
                return result

            with mock.patch.object(engine, "split_one", side_effect=split_then_mutate):
                code, output = self._run(
                    "split", root, "--repo-mode", "--include-untracked",
                    "--threshold-lines", "2", "--threshold-bytes", "32",
                    "--max-lines", "12",
                )
            self.assertEqual(code, 1, output)
            self.assertIn("source changed", output.lower())
            self.assertFalse((root / "riri-ai-handoff").exists())
            self.assertFalse(any(path.name.startswith(".riri-handoff-stage-") for path in root.iterdir()))



    def test_gitignore_bypass_and_active_ignore_patterns_are_published_and_verified(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "repo")
            (root / ".gitignore").write_text("ignored.py\n", encoding="utf-8")
            (root / "ignored.py").write_text("local = True\n", encoding="utf-8")
            (root / "kept.py").write_text("kept = True\n", encoding="utf-8")
            for name in ("docs", "tests", "backups"):
                directory = root / name
                directory.mkdir()
                (directory / "excluded.py").write_text("excluded = True\n", encoding="utf-8")

            code, output, handoff = self._generate(
                root,
                extra_args=(
                    "--no-gitignore",
                    "--ignore", "docs",
                    "--ignore", "tests",
                    "--ignore", "backups",
                ),
            )
            self.assertEqual(code, 0, output)
            manifest = self._load_manifest(handoff)
            self.assertIs(manifest["gitignore_bypassed"], True)
            self.assertEqual(
                manifest["active_ignore_patterns"],
                ["docs", "tests", "backups"],
            )
            records = {item["canonical_path"] for item in manifest["files"]}
            self.assertIn("ignored.py", records)
            for name in ("docs", "tests", "backups"):
                self.assertFalse(any(path.startswith(name + "/") for path in records))

            overview = (handoff / "repository-overview.md").read_text(encoding="utf-8")
            self.assertIn("- Ignore patterns: docs, tests, backups", overview)
            self.assertIn(
                "> **Warning:** .gitignore rules were explicitly bypassed for source scanning; review all included files carefully before committing.",
                overview,
            )
            verify_code, verify_output = self._run("verify", handoff)
            self.assertEqual(verify_code, 0, verify_output)


class RepositoryHandoffDispatchTests(RepositoryHandoffTestSupport):
    def test_stale_verify_reports_raw_lf_modified_and_missing_states_and_clean_refuses_edits(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "repo")
            source = root / "mapped.py"
            source.write_bytes(b"value = 1\r\n")
            code, output, handoff = self._generate(
                root,
                extra_args=("--threshold-lines", "100", "--threshold-bytes", "100000"),
            )
            self.assertEqual(code, 0, output)
            code, output = self._run("verify", handoff)
            self.assertEqual(code, 0, output)
            code, output = self._run("verify", handoff, "--check-stale")
            self.assertEqual(code, 0, output)
            self.assertIn("FRESH] raw", output)

            source.write_bytes(b"value = 1\n")
            code, output = self._run("verify", handoff, "--check-stale")
            self.assertEqual(code, 0, output)
            self.assertIn("lf_normalized", output)
            self.assertIn("detected_eol=crlf", output)

            source.write_bytes(b"value = 2\n")
            code, output = self._run("verify", handoff, "--check-stale")
            self.assertEqual(code, 1, output)
            self.assertIn("STALE] modified", output)

            source.unlink()
            code, output = self._run("verify", handoff, "--check-stale")
            self.assertEqual(code, 1, output)
            self.assertIn("missing_from_worktree", output)

            extra = handoff / "manual-extra.txt"
            extra.write_text("user data\n", encoding="utf-8")
            code, output = self._run("clean", handoff, "--yes", "--delete-modified")
            self.assertEqual(code, 3, output)
            self.assertTrue(extra.exists())
            code, output = self._run("clean", root, "--yes")
            self.assertEqual(code, 2, output)
            extra.unlink()
            code, output = self._run("clean", handoff, "--yes")
            self.assertEqual(code, 0, output)
            self.assertFalse(handoff.exists())

    def test_pack_tampering_fails_handoff_verification(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "repo")
            source = root / "large.py"
            source.write_text(
                "".join(f"def function_{index}():\n    return {index}\n\n" for index in range(60)),
                encoding="utf-8",
            )
            code, output, handoff = self._generate(
                root,
                extra_args=(
                    "--threshold-lines", "2", "--threshold-bytes", "16",
                    "--max-lines", "10",
                ),
            )
            self.assertEqual(code, 0, output)
            manifest = self._load_manifest(handoff)
            pack = handoff / manifest["files"][0]["pack_rel_path"]
            part = pack / manifest["files"][0]["parts"][0]["filename"]
            original = part.read_bytes()
            part.write_bytes(original + b"# changed\n")
            code, output = self._run("verify", handoff)
            self.assertEqual(code, 1, output)
            self.assertIn("modified_or_extra", output)

    def test_verify_fails_on_overview_tampering(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "repo")
            code, output, handoff = self._generate(root)
            self.assertEqual(code, 0, output)
            overview = handoff / "repository-overview.md"
            overview.write_bytes(overview.read_bytes() + b"\nmanual edit\n")
            code, output = self._run("verify", handoff)
            self.assertEqual(code, 1, output)
            self.assertIn("modified_or_extra", output)

    def test_legacy_clean_prunes_handoff_marker_subtree(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "repo")
            code, output, handoff = self._generate(root)
            self.assertEqual(code, 0, output)
            (root / engine.ROOT_MARKER).write_text(
                json.dumps({
                    "tool_id": engine.TOOL_ID,
                    "marker_version": 1,
                }),
                encoding="utf-8",
            )
            code, output = self._run("clean", root, "--yes")
            self.assertEqual(code, 0, output)
            self.assertTrue(handoff.is_dir())
            self.assertTrue((handoff / ".riri-handoff-marker.json").is_file())

    def test_orphan_recovery_and_ownership_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "orphan-repo")
            run_id = "20261206T235959Z-0123456789ab"
            orphan = root / f".riri-handoff-stage-{run_id}"
            orphan.mkdir()
            (orphan / ".riri-handoff-marker.json").write_bytes(repo_publish._provisional_marker(run_id))
            code, output = self._run("split", root, "--repo-mode", "--include-untracked")
            self.assertEqual(code, 3, output)
            self.assertIn("--recover-orphans", output)
            code, output = self._run(
                "split", root, "--repo-mode", "--include-untracked", "--recover-orphans",
            )
            self.assertEqual(code, 0, output)
            self.assertFalse(orphan.exists())
            self.assertTrue((root / "riri-ai-handoff").is_dir())

        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "modified-repo")
            code, output, handoff = self._generate(root)
            self.assertEqual(code, 0, output)
            (handoff / "unowned-extra.txt").write_text("extra\n", encoding="utf-8")
            code, output = self._run("split", root, "--repo-mode", "--include-untracked")
            self.assertEqual(code, 3, output)
            self.assertIn("modified", output.lower())

        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "corrupt-repo")
            handoff = root / "riri-ai-handoff"
            handoff.mkdir()
            (handoff / ".riri-handoff-marker.json").write_text("{}\n", encoding="utf-8")
            code, output = self._run("split", root, "--repo-mode", "--include-untracked")
            self.assertEqual(code, 2, output)

    def test_generation_opt_ins_and_broad_confirmation_return_exit_three(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "fallback")
            plan = {
                "scan_scope_rel": ".", "handoff_rel": "riri-ai-handoff",
                "ignore_evaluation_mode": "fallback_subset_global_unknown",
                "inventory_complete": True, "truncation_reasons": [],
                "requires_untracked_opt_in": True, "requires_confirmation": False,
                "confirmation_reasons": [], "selected_file_count": 0, "split_file_count": 0,
                "projected_parts": 0, "projected_output_bytes": 0,
                "secret_warnings": [], "selected_files": [], "budgets": {},
                "exclusions": [], "exclusion_rollups": [], "scan_errors": [],
                "missing_from_worktree": [], "sensitive_skips": {},
            }
            result = SimpleNamespace(
                handoff_root=root / "riri-ai-handoff", warnings=(),
                leftover_prev_dir=None, exit_code=0,
            )
            with mock.patch.object(engine.repo_inventory, "build_repository_plan", return_value=plan):
                code, output = self._run("split", root, "--repo-mode")
                self.assertEqual(code, 3, output)
                self.assertIn("--include-untracked", output)
                with mock.patch.object(repo_handoff, "generate_repository_handoff", return_value=result):
                    code, output = self._run("split", root, "--repo-mode", "--include-untracked")
                    self.assertEqual(code, 0, output)

        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "broad")
            plan = {
                "scan_scope_rel": ".", "handoff_rel": "riri-ai-handoff",
                "ignore_evaluation_mode": "git_cli", "inventory_complete": True,
                "truncation_reasons": [], "requires_untracked_opt_in": False,
                "requires_confirmation": True, "confirmation_reasons": ["split_files>50"],
                "selected_file_count": 51, "split_file_count": 51,
                "projected_parts": 51, "projected_output_bytes": 1024,
                "secret_warnings": [], "selected_files": [], "budgets": {},
                "exclusions": [], "exclusion_rollups": [], "scan_errors": [],
                "missing_from_worktree": [], "sensitive_skips": {},
            }
            result = SimpleNamespace(
                handoff_root=root / "riri-ai-handoff", warnings=(),
                leftover_prev_dir=None, exit_code=0,
            )
            with mock.patch.object(engine.repo_inventory, "build_repository_plan", return_value=plan):
                code, output = self._run("split", root, "--repo-mode")
                self.assertEqual(code, 3, output)
                self.assertIn("--confirm-broad-run", output)
                with mock.patch.object(repo_handoff, "generate_repository_handoff", return_value=result):
                    code, output = self._run(
                        "split", root, "--repo-mode", "--confirm-broad-run",
                    )
                    self.assertEqual(code, 0, output)


class RepositoryHandoffCleanPlanTests(RepositoryHandoffTestSupport):
    def _make_generated_handoff(self, base: Path) -> tuple[Path, Path]:
        root = self._make_repo(base / "repo")
        source = root / "src" / "main.py"
        source.parent.mkdir(parents=True)
        source.write_text(
            "".join(f"def item_{index}():\n    return {index}\n\n" for index in range(36)),
            encoding="utf-8",
        )
        self._commit_git_files(root, ("src/main.py",))
        code, output, handoff = self._generate(root)
        self.assertEqual(code, 0, output)
        self.assertTrue(handoff.is_dir())
        return root, handoff

    @staticmethod
    def _clean_plan(output: str) -> dict:
        marker = "] [CLEAN] CleanPlan: "
        line = next((item for item in output.splitlines() if marker in item), None)
        if line is None:
            raise AssertionError(f"CleanPlan was not emitted:\n{output}")
        return json.loads(line.split(marker, 1)[1])

    def test_repository_clean_dry_run_emits_plan_without_deleting_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            _root, handoff = self._make_generated_handoff(Path(folder))
            before = hashlib.sha256((handoff / "handoff-manifest.json").read_bytes()).hexdigest()
            code, output = self._run("clean", handoff, "--dry-run")
            self.assertEqual(code, 0, output)
            plan = self._clean_plan(output)
            self.assertEqual(plan["schema_version"], 1)
            self.assertEqual(plan["mode"], "repository_handoff")
            self.assertEqual(plan["status"], "ready")
            self.assertEqual(plan["targets"], [handoff.name + "/"])
            self.assertTrue(plan["will_remove_subfolder"])
            self.assertTrue(handoff.is_dir())
            self.assertEqual(
                hashlib.sha256((handoff / "handoff-manifest.json").read_bytes()).hexdigest(),
                before,
            )

    def test_recycle_bin_holds_publish_lock_and_rechecks_owned_clean_before_move(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            _root, handoff = self._make_generated_handoff(Path(folder))
            from riri_splitter import trash

            original_lock = repo_publish._publish_lock
            original_inspect = repo_publish._inspect_folder
            state = {"depth": 0, "inspected_under_lock": 0}

            @contextlib.contextmanager
            def tracked_lock(lock_root, *args, **kwargs):
                with original_lock(lock_root, *args, **kwargs):
                    state["depth"] += 1
                    try:
                        yield
                    finally:
                        state["depth"] -= 1

            def tracked_inspect(path):
                if state["depth"] > 0:
                    state["inspected_under_lock"] += 1
                return original_inspect(path)

            def tracked_move(path):
                self.assertGreater(state["depth"], 0, "Recycle Bin move must happen under _publish_lock")
                self.assertEqual(repo_publish._inspect_folder(path).status, "owned_clean")
                return Path(path)

            with mock.patch.object(repo_publish, "_publish_lock", side_effect=tracked_lock):
                with mock.patch.object(repo_publish, "_inspect_folder", side_effect=tracked_inspect):
                    with mock.patch.object(trash, "move_to_trash", side_effect=tracked_move) as mover:
                        code, output = self._run(
                            "clean", handoff, "--yes", "--recycle-bin",
                        )
            self.assertEqual(code, 0, output)
            mover.assert_called_once()
            moved_path = Path(mover.call_args.args[0])
            self.assertEqual(
                os.path.normcase(os.path.normpath(os.fspath(moved_path))),
                os.path.normcase(os.path.normpath(os.fspath(handoff.resolve()))),
            )
            self.assertGreaterEqual(state["inspected_under_lock"], 2)
            self.assertTrue(handoff.is_dir(), "The mocked Trash move must not mutate the test fixture.")

    def test_recycle_bin_refuses_modified_or_extra_handoff_with_exit_three(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            _root, handoff = self._make_generated_handoff(Path(folder))
            extra = handoff / "manual-extra.txt"
            extra.write_text("user-owned\n", encoding="utf-8")
            from riri_splitter import trash

            code, preview_output = self._run("clean", handoff, "--dry-run", "--recycle-bin")
            self.assertEqual(code, 3, preview_output)
            plan = self._clean_plan(preview_output)
            self.assertEqual(plan["status"], "modified_or_extra")
            self.assertEqual(plan["targets"], [])
            self.assertTrue(extra.is_file())

            with mock.patch.object(trash, "move_to_trash") as mover:
                code, output = self._run("clean", handoff, "--yes", "--recycle-bin")
            self.assertEqual(code, 3, output)
            mover.assert_not_called()
            self.assertTrue(handoff.is_dir())
            self.assertTrue(extra.is_file())


if __name__ == "__main__":
    unittest.main()
