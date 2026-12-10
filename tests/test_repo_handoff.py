from __future__ import annotations

import codecs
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
import time
import unittest
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from riri_splitter import engine, repo_handoff, repo_ledger, repo_publish, repo_scope


class RepositoryHandoffTestSupport(unittest.TestCase):
    @staticmethod
    def _git_env() -> dict[str, str]:
        # The host runner may inject partial GIT_CONFIG_* variables for its
        # own authentication. Keep them out of temporary test repositories.
        env = {
            key: value for key, value in os.environ.items()
            if not key.upper().startswith("GIT_")
        }
        env["GIT_TERMINAL_PROMPT"] = "0"
        return env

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
        git_env = RepositoryHandoffTestSupport._git_env()
        subprocess.run(
            ["git", "init", "-q"],
            cwd=root,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=git_env,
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
                env=git_env,
            )
        subprocess.run(
            ["git", "add", "--", *paths],
            cwd=root,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=git_env,
        )
        subprocess.run(
            ["git", "commit", "-qm", "Gate 5 tracked fixture"],
            cwd=root,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=git_env,
        )
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=git_env,
            text=True,
        )
        return result.stdout.strip()

    def _generate(
        self,
        root: Path,
        *,
        extra_args: tuple[str, ...] = (),
        full_integrity: bool = True,
    ) -> tuple[int, str, Path]:
        args = ["split", root, "--repo-mode", "--include-untracked"]
        if full_integrity:
            args.append("--full-integrity")
        code, output = self._run(*args, *extra_args)
        return code, output, root / "ai-code-slices"

    @staticmethod
    def _load_manifest(handoff: Path) -> dict:
        return json.loads((handoff / "handoff-manifest.json").read_text(encoding="utf-8"))


class RepositoryHandoffHashTests(RepositoryHandoffTestSupport):
    def test_repo_index_uses_lf_sha_fallback_and_marks_single_symbol_over_budget(self) -> None:
        lf_sha = "a" * 64
        raw_sha = "b" * 64
        manifest = {
            "source_relative_path": "src/large.py",
            "source_bytes": 200,
            "source_lines": 10,
            "parser": "python_ast",
            "parse_status": "ok",
            "source_sha256": raw_sha,
            "source_sha256_lf": lf_sha,
            "lf_hash_applicable": True,
            "git_head_short": "1234567",
            "config": {"max_bytes": 100, "max_tokens": 40},
            "symbols": [{
                "name": "large_function", "qualified_name": "large_function", "kind": "function",
                "start_line": 1, "end_line": 10, "is_nested": False,
            }],
            "parts": [{
                "number": 1, "filename": "P01.py", "start_line": 1, "end_line": 10,
                "raw_bytes": 200, "est_tokens": 50, "enclosing_scope": "module",
            }],
        }
        index = engine.render_v2_2_source_index(manifest)
        self.assertIn(f"sha256-lf:{lf_sha[:12]}", index.splitlines()[0])
        self.assertIn("(over budget: single symbol)", index)

        manifest["lf_hash_applicable"] = False
        fallback = engine.render_v2_2_source_index(manifest)
        self.assertIn(f"sha256-lf:{raw_sha[:12]}", fallback.splitlines()[0])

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
                self.assertEqual(repo_handoff._read_git_head(detached_scope), (detached_sha, "detached", "resolved"))
                self.assertEqual(repo_handoff._read_git_head(loose_scope), (branch_sha, "refs/heads/main", "resolved"))
                self.assertEqual(repo_handoff._read_git_head(packed_scope), (branch_sha, "refs/heads/main", "resolved"))
                self.assertEqual(repo_handoff._read_git_head(worktree_scope), (branch_sha, "refs/heads/main", "resolved"))
                self.assertEqual(repo_handoff._read_git_head(missing_scope), (None, None, "unavailable"))
                self.assertEqual(repo_handoff._read_git_head(manual_scope), (None, None, "unavailable"))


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
            code, output = self._run("split", root, "--repo-mode", "--full-integrity", *split_args)
            handoff = root / "ai-code-slices"
            self.assertEqual(code, 0, output)
            manifest = self._load_manifest(handoff)
            self.assertEqual(manifest["mode"], "repository_handoff")
            self.assertEqual(manifest["schema_version"], 2)
            self.assertEqual(manifest["layout_version"], 4)
            self.assertEqual(manifest["git_head_sha"], expected_head)
            self.assertEqual(manifest["git_head_short"], expected_head[:7])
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
            self.assertEqual(large["folder_id"], 1)
            self.assertEqual(large["pack_rel_path"], "src__large")
            self.assertEqual(large["index_rel_path"], "src__large/index.md")
            self.assertEqual(len(large["parts"]), large["part_count"])
            self.assertGreater(large["part_count"], 1)

            self.assertFalse((handoff / "packs").exists())
            pack_dirs = sorted(item for item in handoff.iterdir() if item.is_dir())
            self.assertEqual([item.name for item in pack_dirs], ["src__large"])
            pack_dir = pack_dirs[0]
            pack_manifest = engine.load_part_manifest(pack_dir)
            self.assertEqual(pack_manifest["index_format"], 3)
            self.assertEqual(pack_manifest["layout_version"], 4)
            self.assertFalse(pack_manifest["extended_output"])
            self.assertEqual(pack_manifest["source_sha256"], large["source_sha256_raw"])
            self.assertEqual(pack_manifest["source_relative_path"], "src/large.py")
            self.assertTrue((pack_dir / "index.md").is_file())
            self.assertFalse((pack_dir / "s.md").exists())
            self.assertFalse((pack_dir / "i.md").exists())
            self.assertTrue((pack_dir / "1_MANIFEST.json").is_file())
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

            map_text = (handoff / "00_MAP.md").read_text(encoding="utf-8")
            hrefs = re.findall(r"\[index\.md\]\(([^)]+)\)", map_text)
            self.assertEqual(len(hrefs), 1)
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
            self.assertFalse(any(".riri-staging" in path.parts for path in handoff.rglob("*")))
            self.assertNotIn(".riri-handoff-locks", root_entries)

            code, clean_output = self._run("clean", handoff, "--yes")
            self.assertEqual(code, 0, clean_output)
            code, include_output = self._run(
                "split", root, "--repo-mode", "--full-integrity", "--include-untracked", *split_args,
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
            scrubbed = repo_handoff._scrub_host_text("Cannot open /home/in/private/file.txt")
            self.assertIn("<local-path>", scrubbed)
            self.assertNotIn("/home/in/", scrubbed)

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
                len([item for item in handoff.iterdir() if item.is_dir()]),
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
            self.assertFalse(any(item.is_dir() for item in handoff.iterdir()))

            verify_code, verify_output = self._run("verify", handoff)
            self.assertEqual(verify_code, 0, verify_output)

    def test_split_source_with_path_examples_and_common_username_generates_successfully(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            for username in ("root", "app", "runner", "admin"):
                with self.subTest(username=username):
                    root = self._make_repo(Path(folder) / username / "repo")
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
                        {"USER": username, "USERNAME": username, "LOGNAME": username},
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
                    map_text = (handoff / "00_MAP.md").read_text(encoding="utf-8")
                    self.assertIn("`src/user_guide.py`", map_text)
                    self.assertNotIn("&#95;", map_text)
                    self.assertNotIn("src/ma<user>.py", map_text)

    def test_docstring_pii_filter_ignores_common_words_but_rejects_absolute_home_paths(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "repo"
            with mock.patch.dict(os.environ, {"USER": "src", "USERNAME": "src"}, clear=False):
                checker = repo_handoff._build_host_pii_checker(root)
                for text in ("src/tests/admin helper", "root/app/runner", "ordinary neutral prose"):
                    self.assertFalse(checker(text), text)
                self.assertTrue(checker("See /home/src/private/config"))
                self.assertTrue(checker(r"See C:\Users\src\private\config"))

    def test_absolute_path_pii_boundaries_match_exact_roots_without_relative_false_positives(self) -> None:
        srv_checker = repo_handoff._build_host_pii_checker(Path("/srv/secret-client/repo"))
        self.assertTrue(srv_checker("`/srv/secret-client/repo`"))
        self.assertTrue(srv_checker("/srv/secret-client/repo\n"))

        app_checker = repo_handoff._build_host_pii_checker(Path("/app"))
        self.assertFalse(app_checker("src/app/foo.py"))
        self.assertFalse(app_checker("my-pkg/app/bar.py"))

    def test_zero_pii_scanner_rejects_host_local_leaks_in_generated_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder)
            root = parent / "repository"
            stage = root / "stage"
            cases = (
                ("exclusions.json", str(root)),
                ("00_MAP.md", "/home/another-user/private/data.txt"),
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
            map_bytes, map_truncated = repo_handoff.render_v2_map(
                {
                    "scan_scope_rel": "src",
                    "ignore_evaluation_mode": "fallback_subset_global_unknown",
                    "exclusion_rollups": [],
                    "budgets": {},
                },
                records,
                root,
                "ai-audit",
                None,
                False,
                engine,
            )
            self.assertLessEqual(len(map_bytes), repo_handoff.MAP_MAX_BYTES)
            self.assertTrue(map_truncated)
            map_text = map_bytes.decode("utf-8")
            self.assertIn("truncated", map_text.lower())
            self.assertIn("Working tree dirty: unknown", map_text)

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
                    "Mapped hash budget exceeded",
                    (handoff / "00_MAP.md").read_text(encoding="utf-8"),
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
            self.assertFalse((root / "ai-code-slices").exists())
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

            map_text = (handoff / "00_MAP.md").read_text(encoding="utf-8")
            self.assertIn("Ignores (", map_text)
            self.assertIn("`docs`, `tests`, `backups`", map_text)
            self.assertIn("**Budgets:**", map_text)
            self.assertIn("`.gitignore` rules were bypassed (`--no-gitignore`)", map_text)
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
            map_path = handoff / "00_MAP.md"
            map_path.write_bytes(map_path.read_bytes() + b"\nmanual edit\n")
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
                "split", root, "--repo-mode", "--include-untracked", "--full-integrity", "--recover-orphans",
            )
            self.assertEqual(code, 0, output)
            self.assertFalse(orphan.exists())
            self.assertTrue((root / "ai-code-slices").is_dir())

        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "modified-repo")
            code, output, handoff = self._generate(root)
            self.assertEqual(code, 0, output)
            (handoff / "unowned-extra.txt").write_text("extra\n", encoding="utf-8")
            code, output = self._run("split", root, "--repo-mode", "--include-untracked", "--full-integrity")
            self.assertEqual(code, 3, output)
            self.assertIn("modified", output.lower())

        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "corrupt-repo")
            handoff = root / "ai-code-slices"
            handoff.mkdir()
            (handoff / ".riri-handoff-marker.json").write_text("{}\n", encoding="utf-8")
            code, output = self._run("split", root, "--repo-mode", "--include-untracked", "--full-integrity")
            self.assertEqual(code, 2, output)

    def test_generation_opt_ins_and_broad_confirmation_return_exit_three(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "fallback")
            plan = {
                "scan_scope_rel": ".", "handoff_rel": "ai-audit",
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
                handoff_root=root / "ai-audit", warnings=(),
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
                "scan_scope_rel": ".", "handoff_rel": "ai-code-slices",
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
                handoff_root=root / "ai-code-slices", warnings=(),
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
            self.assertEqual(plan["targets"], [handoff.name + "/", "AI_CODE_SLICES.md"])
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

            def tracked_move(path, **_kwargs):
                self.assertGreater(state["depth"], 0, "Recycle Bin move must happen under _publish_lock")
                return Path(path)

            with mock.patch.object(repo_publish, "_publish_lock", side_effect=tracked_lock):
                with mock.patch.object(repo_publish, "_inspect_folder", side_effect=tracked_inspect):
                    with mock.patch.object(trash, "move_to_trash", side_effect=tracked_move) as mover:
                        code, output = self._run(
                            "clean", handoff, "--yes", "--recycle-bin",
                        )
            self.assertEqual(code, 0, output)
            moved_paths = [
                os.path.normcase(os.path.normpath(os.fspath(Path(call.args[0]))))
                for call in mover.call_args_list
            ]
            self.assertIn(
                os.path.normcase(os.path.normpath(os.fspath(handoff.resolve()))),
                moved_paths,
            )
            self.assertEqual(state["inspected_under_lock"], 1)
            self.assertTrue(handoff.is_dir(), "The mocked Trash move must not mutate the test fixture.")

    def test_repository_clean_yes_uses_single_lock_held_inspection(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            _root, handoff = self._make_generated_handoff(Path(folder))
            from riri_splitter import trash

            original_inspect = repo_publish._inspect_folder
            inspection_paths = []

            def tracked_inspect(path):
                inspection_paths.append(Path(path))
                return original_inspect(path)

            with mock.patch.object(repo_publish, "_inspect_folder", side_effect=tracked_inspect):
                with mock.patch.object(trash, "move_to_trash", return_value=handoff):
                    code, output = self._run("clean", handoff, "--yes", "--recycle-bin")
            self.assertEqual(code, 0, output)
            self.assertEqual(inspection_paths, [handoff.resolve()])
            plan = self._clean_plan(output)
            self.assertEqual(plan["status"], "ready")
            self.assertEqual(plan["delete_mode"], "recycle_bin")

    def test_ai_only_repository_clean_yes_recycle_bin_emits_parseable_plan(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "repo")
            source = root / "src" / "main.py"
            source.parent.mkdir(parents=True)
            source.write_text("def main():\n    return 1\n", encoding="utf-8")
            self._commit_git_files(root, ("src/main.py",))
            code, split_output, handoff = self._generate(root, full_integrity=False)
            self.assertEqual(code, 0, split_output)
            from riri_splitter import trash

            with mock.patch.object(
                trash, "move_to_trash", return_value=handoff,
            ):
                code, output = self._run("clean", handoff, "--yes", "--recycle-bin")
            self.assertEqual(code, 0, output)
            plan = self._clean_plan(output)
            self.assertEqual(plan["mode"], "repository_handoff")
            self.assertEqual(plan["status"], "ready")
            self.assertEqual(plan["delete_mode"], "recycle_bin")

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


class RepositoryModeV11Tests(RepositoryHandoffTestSupport):
    """Comprehensive T01-T09 and T14-T23 matrix coverage for Repository Mode v1.1."""

    @staticmethod
    def _reforge_handoff(handoff: Path, manifest: dict) -> None:
        manifest_raw = repo_publish._canonical_json(manifest, newline=True)
        (handoff / "handoff-manifest.json").write_bytes(manifest_raw)
        marker = {
            "manifest_bytes": len(manifest_raw),
            "manifest_sha256": hashlib.sha256(manifest_raw).hexdigest(),
            "output_kind": "repository_handoff",
            "run_id": manifest["run_id"],
            "schema_version": 1,
            "tool_id": "riri_splitter",
        }
        (handoff / ".riri-handoff-marker.json").write_bytes(
            repo_publish._canonical_json(marker, newline=True)
        )

    def _make_split_repo(self, base: Path, *, functions: int = 36, filename: str = "src/core_mod.py") -> tuple[Path, Path]:
        root = self._make_repo(base / "repo")
        target = root / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "class BigService:\n"
            + "".join(f"    def step_{i}(self):\n        return {i}\n\n" for i in range(functions)),
            encoding="utf-8",
        )
        small = root / "src" / "small_helper.py"
        small.write_text("VALUE = 1\n", encoding="utf-8")
        if shutil.which("git") is not None:
            self._commit_git_files(root, (filename, "src/small_helper.py"))
        return root, target

    def _gen(self, root: Path, *extra: str) -> tuple[int, str, Path]:
        args = [
            "split", root, "--repo-mode", "--include-untracked", "--full-integrity",
            "--threshold-lines", "2", "--threshold-bytes", "64",
            "--max-lines", "12", "--max-bytes", "65536", "--max-tokens", "10000",
            *extra,
        ]
        code, output = self._run(*args)
        return code, output, root / "ai-code-slices"

    def test_t01_t02_present_and_omitted_modes_happy_path_and_pack_headers(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root, source = self._make_split_repo(Path(folder))
            raw_bytes = source.read_bytes()

            # T01: Present-mode (default ON under --full-integrity).
            code, out, handoff = self._gen(root)
            self.assertEqual(code, 0, out)
            manifest = json.loads((handoff / "handoff-manifest.json").read_text(encoding="utf-8"))
            self.assertIs(manifest["pack_manifests_included"], True)
            split_rec = next(f for f in manifest["files"] if f["split"])
            self.assertIs(split_rec["pack_manifest_included"], True)
            pack_dir = handoff / split_rec["pack_rel_path"]
            self.assertTrue((pack_dir / "1_MANIFEST.json").is_file())
            index_text = (handoff / split_rec["index_rel_path"]).read_text(encoding="utf-8")
            self.assertIn("`src/core_mod.py`", index_text.splitlines()[0])
            self.assertIn("Base:", index_text.splitlines()[0])
            self.assertIn("sha256-lf:", index_text.splitlines()[0])
            self.assertIn("Orig Lines", index_text)
            self.assertIn("| Span |", index_text)
            self.assertNotIn("Enclosing Scope", index_text)
            concat = b"".join((handoff / p["rel_path"]).read_bytes() for p in split_rec["parts"])
            self.assertEqual(concat, raw_bytes)
            for p in split_rec["parts"]:
                self.assertTrue(p["filename"].endswith(".txt"))
                self.assertNotIn(b"Untrusted data", (handoff / p["rel_path"]).read_bytes())
            # Both repository verify and ordinary per-pack verify + join pass.
            v_code, v_out = self._run("verify", handoff, "--check-stale")
            self.assertEqual(v_code, 0, v_out)
            pv_code, pv_out = self._run("verify", pack_dir)
            self.assertEqual(pv_code, 0, pv_out)
            joined = Path(folder) / "joined.py"
            j_code, j_out = self._run("join", pack_dir, "--output", joined)
            self.assertEqual(j_code, 0, j_out)
            self.assertEqual(joined.read_bytes(), raw_bytes)

            # T02 & T14 (ON -> OFF replacement): Omitted-mode (--no-pack-manifest).
            code2, out2, handoff = self._gen(root, "--no-pack-manifest")
            self.assertEqual(code2, 0, out2)
            manifest2 = json.loads((handoff / "handoff-manifest.json").read_text(encoding="utf-8"))
            self.assertIs(manifest2["pack_manifests_included"], False)
            split_rec2 = next(f for f in manifest2["files"] if f["split"])
            self.assertIs(split_rec2["pack_manifest_included"], False)
            pack_dir2 = handoff / split_rec2["pack_rel_path"]
            self.assertFalse((pack_dir2 / "1_MANIFEST.json").exists())
            v2_code, v2_out = self._run("verify", handoff, "--check-stale")
            self.assertEqual(v2_code, 0, v2_out)

            # T14 (OFF -> ON replacement) + Clean idempotency (absent root -> 0).
            code3, out3, handoff = self._gen(root)
            self.assertEqual(code3, 0, out3)
            self.assertTrue((handoff / split_rec2["pack_rel_path"] / "1_MANIFEST.json").is_file())
            c1, c1_out = self._run("clean", handoff, "--yes")
            self.assertEqual(c1, 0, c1_out)
            self.assertFalse(handoff.exists())
            c2, c2_out = self._run("clean", handoff, "--yes")
            self.assertEqual(c2, 0, c2_out)

    def test_t03_t04_t05_t06_t07_strict_mode_and_two_layer_verify_failures(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)

            # T03: Present-mode + missing 1_MANIFEST.json -> FAIL (even if forged out of owned_artifacts).
            r3, _ = self._make_split_repo(base / "t03")
            code, out, handoff = self._gen(r3)
            self.assertEqual(code, 0, out)
            manifest = json.loads((handoff / "handoff-manifest.json").read_text(encoding="utf-8"))
            split_rec = next(f for f in manifest["files"] if f["split"])
            pm_rel = f"{split_rec['pack_rel_path']}/1_MANIFEST.json"
            (handoff / pm_rel).unlink()
            v_code, _ = self._run("verify", handoff)
            self.assertNotEqual(v_code, 0)
            # Even if forged out of owned_artifacts while pack_manifests_included==True, must NOT fall back!
            manifest["owned_artifacts"].pop(pm_rel, None)
            self._reforge_handoff(handoff, manifest)
            v_code2, v_out2 = self._run("verify", handoff)
            self.assertNotEqual(v_code2, 0, v_out2)

            # T04: Omitted-mode + stray 1_MANIFEST.json -> FOREIGN (modified_or_extra), never deleted.
            r4, _ = self._make_split_repo(base / "t04")
            code, out, handoff = self._gen(r4, "--no-pack-manifest")
            self.assertEqual(code, 0, out)
            manifest = json.loads((handoff / "handoff-manifest.json").read_text(encoding="utf-8"))
            split_rec = next(f for f in manifest["files"] if f["split"])
            stray_pm = handoff / split_rec["pack_rel_path"] / "1_MANIFEST.json"
            stray_pm.write_text('{"stray": true}\n', encoding="utf-8")
            v_code, v_out = self._run("verify", handoff)
            self.assertEqual(v_code, 1, v_out)
            c_code, c_out = self._run("clean", handoff, "--yes")
            self.assertEqual(c_code, 3, c_out)
            self.assertIn("1_MANIFEST.json", c_out)
            self.assertTrue(stray_pm.is_file(), "Stray 1_MANIFEST.json must never be deleted.")
            r_code, r_out, _ = self._gen(r4)
            self.assertEqual(r_code, 3, r_out)
            self.assertTrue(stray_pm.is_file())

            # T05: Per-pack 1_MANIFEST.json vs global record divergence -> FAIL.
            r5, _ = self._make_split_repo(base / "t05")
            code, out, handoff = self._gen(r5)
            self.assertEqual(code, 0, out)
            manifest = json.loads((handoff / "handoff-manifest.json").read_text(encoding="utf-8"))
            split_rec = next(f for f in manifest["files"] if f["split"])
            split_rec["line_count"] = int(split_rec["line_count"]) + 1
            self._reforge_handoff(handoff, manifest)
            v_code, v_out = self._run("verify", handoff)
            self.assertEqual(v_code, 1, v_out)
            self.assertIn("diverges", v_out)

            # T06: Corrupted part, missing part, extra part, extra pack dir, byte-range mismatch -> FAIL.
            r6, _ = self._make_split_repo(base / "t06")
            code, out, handoff = self._gen(r6, "--no-pack-manifest")
            self.assertEqual(code, 0, out)
            manifest = json.loads((handoff / "handoff-manifest.json").read_text(encoding="utf-8"))
            # Byte-range contiguity mismatch in forged manifest:
            bad_range_manifest = json.loads(json.dumps(manifest))
            bad_split = next(f for f in bad_range_manifest["files"] if f["split"])
            bad_split["parts"][0]["start_byte"] = 1
            self._reforge_handoff(handoff, bad_range_manifest)
            self.assertNotEqual(self._run("verify", handoff)[0], 0)
            # Extra pack dir in forged manifest:
            extra_pack_dir = handoff / "99"
            extra_pack_dir.mkdir()
            (extra_pack_dir / "note.txt").write_bytes(b"hi")
            extra_manifest = json.loads(json.dumps(manifest))
            extra_manifest["owned_artifacts"]["99/note.txt"] = {
                "byte_size": 2,
                "sha256": hashlib.sha256(b"hi").hexdigest(),
            }
            self._reforge_handoff(handoff, extra_manifest)
            self.assertNotEqual(self._run("verify", handoff)[0], 0)

            # T07: Marker tamper, unknown schema_version, invalid SHA-256 -> fail-closed.
            r7, _ = self._make_split_repo(base / "t07")
            code, out, handoff = self._gen(r7, "--no-pack-manifest")
            self.assertEqual(code, 0, out)
            manifest = json.loads((handoff / "handoff-manifest.json").read_text(encoding="utf-8"))
            bad_schema = json.loads(json.dumps(manifest))
            bad_schema["schema_version"] = 99
            self._reforge_handoff(handoff, bad_schema)
            self.assertEqual(self._run("verify", handoff)[0], 2)
            bad_sha = json.loads(json.dumps(manifest))
            next(f for f in bad_sha["files"] if f["split"])["source_sha256_raw"] = "not-a-sha"
            self._reforge_handoff(handoff, bad_sha)
            self.assertEqual(self._run("verify", handoff)[0], 2)

    def test_t08_t09_t15_join_refusal_zero_bytes_ordinary_verify_guidance_and_readonly_verify(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root, _ = self._make_split_repo(base)
            code, out, handoff = self._gen(root, "--no-pack-manifest")
            self.assertEqual(code, 0, out)
            manifest = json.loads((handoff / "handoff-manifest.json").read_text(encoding="utf-8"))
            split_rec = next(f for f in manifest["files"] if f["split"])
            pack_dir = handoff / split_rec["pack_rel_path"]

            # T08: Join refuses manifest-free pack BEFORE creating parent dir or any output byte!
            nonexistent_parent = base / "must_not_exist_dir" / "nested"
            join_target = nonexistent_parent / "restored.py"
            j_code, j_out = self._run("join", pack_dir, "--output", join_target)
            self.assertNotEqual(j_code, 0, j_out)
            self.assertIn(pack_dir.name, j_out)
            self.assertIn("Regenerate", j_out)
            self.assertFalse(nonexistent_parent.exists(), "Join must not create parent dirs on refusal.")
            self.assertFalse(join_target.exists(), "Join must write zero bytes on refusal.")

            # T08: Ordinary cmd_verify on manifest-free pack prints actionable guidance (no traceback).
            ov_code, ov_out = self._run("verify", pack_dir)
            self.assertEqual(ov_code, 2, ov_out)
            self.assertIn(pack_dir.name, ov_out)
            self.assertIn("--no-pack-manifest", ov_out)
            self.assertIn("parent Repository Mode handoff root", ov_out)
            self.assertNotIn("Traceback", ov_out)

            # T08 accuracy: present-mode pack with deleted 1_MANIFEST.json fails closed
            # pre-flight (zero output bytes/dirs) WITHOUT claiming --no-pack-manifest.
            present_base = base / "present_case"
            present_root, _ = self._make_split_repo(present_base)
            p_code, p_out, p_handoff = self._gen(present_root)
            self.assertEqual(p_code, 0, p_out)
            p_manifest = json.loads((p_handoff / "handoff-manifest.json").read_text(encoding="utf-8"))
            p_split = next(f for f in p_manifest["files"] if f["split"])
            p_pack_dir = p_handoff / p_split["pack_rel_path"]
            (p_pack_dir / "1_MANIFEST.json").unlink()

            p_missing_parent = present_base / "must_not_create_present" / "nested"
            p_join_target = p_missing_parent / "restored.py"
            pj_code, pj_out = self._run("join", p_pack_dir, "--output", p_join_target)
            self.assertNotEqual(pj_code, 0, pj_out)
            self.assertIn(p_pack_dir.name, pj_out)
            self.assertIn("required per-pack 1_MANIFEST.json is missing", pj_out)
            self.assertNotIn("--no-pack-manifest", pj_out)
            self.assertFalse(p_missing_parent.exists())
            self.assertFalse(p_join_target.exists())

            pv_code, pv_out = self._run("verify", p_pack_dir)
            self.assertEqual(pv_code, 2, pv_out)
            self.assertIn(p_pack_dir.name, pv_out)
            self.assertIn("missing its required per-pack 1_MANIFEST.json", pv_out)
            self.assertNotIn("--no-pack-manifest", pv_out)
            self.assertNotIn("Traceback", pv_out)

            # T15: Verify is pure read-only (zero writes under handoff or repo).
            def _snapshot(directory: Path) -> list[tuple[str, int, int]]:
                items = []
                for item in sorted(directory.rglob("*")):
                    st = os.lstat(item)
                    items.append((item.relative_to(directory).as_posix(), st.st_size, st.st_mtime_ns))
                return items

            before_repo = _snapshot(root)
            before_handoff = _snapshot(handoff)
            self.assertEqual(self._run("verify", handoff, "--check-stale")[0], 0)
            self.assertEqual(_snapshot(root), before_repo)
            self.assertEqual(_snapshot(handoff), before_handoff)

            # T09: Foreign file refuses replacement (exit 3), Clean refuses (exit 3) & lists offender, never deleted.
            foreign = handoff / "user_notes.txt"
            foreign.write_text("keep me\n", encoding="utf-8")
            self.assertEqual(self._gen(root, "--no-pack-manifest")[0], 3)
            c_code, c_out = self._run("clean", handoff, "--yes")
            self.assertEqual(c_code, 3, c_out)
            self.assertIn("user_notes.txt", c_out)
            self.assertTrue(foreign.is_file())

    def test_t16_t17_byte_exact_encodings_and_streaming_lf_hash_vectors(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = self._make_repo(base / "repo")
            samples = {
                "empty.txt": b"",
                "one_byte.txt": b"x",
                "no_final_nl.py": b"def a():\n    return 1\n\ndef b():\n    return 2",
                "crlf_file.py": ("def f():\r\n" + "    x = 1\r\n" * 30).encode("utf-8"),
                "utf16le.txt": ("# head\r\n" + "line value\r\n" * 30).encode("utf-16"),
                "utf16be.txt": (b"\xfe\xff" + ("# head\r\n" + "line value\r\n" * 30).encode("utf-16-be")),
                "utf32le.txt": ("# head\n" + "line value\n" * 30).encode("utf-32"),
                "oversized_line.txt": (b"A" * 500 + b"\r\n" + b"B" * 500 + b"\r\n"),
            }
            for name, payload in samples.items():
                (root / name).write_bytes(payload)
            if shutil.which("git") is not None:
                self._commit_git_files(root, tuple(samples.keys()))

            code, out, handoff = self._gen(
                root, "--no-pack-manifest", "--all-extensions",
                "--max-bytes", "256", "--max-lines", "8",
            )
            self.assertEqual(code, 0, out)
            manifest = json.loads((handoff / "handoff-manifest.json").read_text(encoding="utf-8"))
            by_path = {item["canonical_path"]: item for item in manifest["files"]}
            for name, expected_bytes in samples.items():
                self.assertIn(name, by_path, f"Missing {name} from manifest")
                rec = by_path[name]
                self.assertEqual(rec["source_sha256_raw"], hashlib.sha256(expected_bytes).hexdigest())
                if rec["split"]:
                    reconstructed = b"".join((handoff / p["rel_path"]).read_bytes() for p in rec["parts"])
                    self.assertEqual(reconstructed, expected_bytes, f"Byte mismatch on {name}")
            # UTF-16 and UTF-32 mark lf_hash_applicable: false.
            for wide_name in ("utf16le.txt", "utf16be.txt", "utf32le.txt"):
                self.assertIs(by_path[wide_name]["lf_hash_applicable"], False)
            # Verify passes on the entire mixed-encoding handoff.
            self.assertEqual(self._run("verify", handoff, "--check-stale")[0], 0)

            # T17: Streaming CRLF boundary carry across exact HASH_CHUNK_BYTES boundary.
            chunk_boundary = base / "chunk_carry.txt"
            payload = (b"a" * (repo_handoff.HASH_CHUNK_BYTES - 1)) + b"\r\n" + b"end\r\n"
            chunk_boundary.write_bytes(payload)
            raw_h, lf_h, size, lf_app = repo_handoff.hash_source_dual(chunk_boundary)
            self.assertTrue(lf_app)
            self.assertEqual(size, len(payload))
            self.assertEqual(raw_h, hashlib.sha256(payload).hexdigest())
            self.assertEqual(lf_h, hashlib.sha256(payload.replace(b"\r\n", b"\n")).hexdigest())

    def test_t18_over_99_parts_numeric_ordering_and_contiguous_spans(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = self._make_repo(base / "repo")
            # 110 lines inside one class with max-lines=1 -> >100 parts!
            big = root / "src" / "many_parts.py"
            big.parent.mkdir(parents=True)
            big.write_text(
                "class Mega:\n" + "".join(f"    v{i} = {i}\n" for i in range(105)),
                encoding="utf-8",
            )
            if shutil.which("git") is not None:
                self._commit_git_files(root, ("src/many_parts.py",))
            code, out, handoff = self._gen(
                root, "--no-pack-manifest", "--max-lines", "1", "--threshold-lines", "1", "--threshold-bytes", "1",
            )
            self.assertEqual(code, 0, out)
            manifest = json.loads((handoff / "handoff-manifest.json").read_text(encoding="utf-8"))
            rec = next(f for f in manifest["files"] if f["canonical_path"] == "src/many_parts.py")
            self.assertGreaterEqual(rec["part_count"], 100)
            numbers = [p["number"] for p in rec["parts"]]
            self.assertEqual(numbers, list(range(1, rec["part_count"] + 1)))
            filenames = [p["filename"] for p in rec["parts"]]
            self.assertTrue(filenames[98].startswith("099_L"), filenames[98])
            self.assertTrue(filenames[99].startswith("100_L"), filenames[99])
            self.assertTrue(all(fn.endswith(".py.txt") for fn in filenames))
            index_md = (handoff / rec["index_rel_path"]).read_text(encoding="utf-8")
            self.assertIn(f"[`{filenames[0]}`]({filenames[0]})", index_md)
            self.assertIn(f"[`{filenames[99]}`]({filenames[99]})", index_md)
            self.assertEqual(self._run("verify", handoff)[0], 0)

    def test_t19_git_provenance_ref_dirty_and_zero_git_mutation(self) -> None:
        if shutil.which("git") is None:
            self.skipTest("Git executable is unavailable.")
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = self._make_repo(base / "repo")
            (root / ".gitattributes").write_text("* text=auto eol=crlf\n", encoding="utf-8")
            (root / "app.py").write_text("x = 1\n" * 4, encoding="utf-8")
            head_sha = self._commit_git_files(root, (".gitattributes", "app.py"))

            def _git_snapshot() -> tuple[bytes, bytes, bytes]:
                idx = (root / ".git" / "index").read_bytes()
                cfg = (root / ".git" / "config").read_bytes()
                st = subprocess.run(
                    ["git", "--no-optional-locks", "status", "--porcelain=v1"],
                    cwd=root, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    env=self._git_env(),
                ).stdout
                return idx, cfg, st

            # Clean committed repo -> git_dirty is False, git_ref is refs/heads/...
            idx_b, cfg_b, _ = _git_snapshot()
            code, out, handoff = self._gen(root, "--no-pack-manifest")
            self.assertEqual(code, 0, out)
            manifest = json.loads((handoff / "handoff-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["git_head_sha"], head_sha)
            self.assertTrue(str(manifest["git_ref"]).startswith("refs/heads/"))
            self.assertIs(manifest["git_dirty"], False)
            map_text = (handoff / "00_MAP.md").read_text(encoding="utf-8")
            self.assertIn("Base HEAD:", map_text)
            self.assertIn("Dirty:** false", map_text)
            self.assertIn(f"`{head_sha}`", map_text)
            # Verify .git/index and .git/config byte-unchanged!
            self.assertEqual((root / ".git" / "index").read_bytes(), idx_b)
            self.assertEqual((root / ".git" / "config").read_bytes(), cfg_b)

            # Dirty + untracked -> git_dirty is True, index/config still byte-unchanged.
            (root / "extra_untracked.py").write_text("y = 2\n", encoding="utf-8")
            idx_b2, cfg_b2, _ = _git_snapshot()
            code2, out2, handoff = self._gen(root, "--no-pack-manifest")
            self.assertEqual(code2, 0, out2)
            manifest2 = json.loads((handoff / "handoff-manifest.json").read_text(encoding="utf-8"))
            self.assertIs(manifest2["git_dirty"], True)
            self.assertEqual((root / ".git" / "index").read_bytes(), idx_b2)
            self.assertEqual((root / ".git" / "config").read_bytes(), cfg_b2)
            (root / "extra_untracked.py").unlink()

            # Detached HEAD -> git_ref == "detached".
            subprocess.run(
                ["git", "checkout", "-q", "--detach", head_sha], cwd=root, check=True,
                env=self._git_env(),
            )
            idx_b3, cfg_b3, _ = _git_snapshot()
            code3, out3, handoff = self._gen(root, "--no-pack-manifest")
            self.assertEqual(code3, 0, out3)
            manifest3 = json.loads((handoff / "handoff-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest3["git_ref"], "detached")
            self.assertEqual((root / ".git" / "index").read_bytes(), idx_b3)
            self.assertEqual((root / ".git" / "config").read_bytes(), cfg_b3)

            # Git absent -> git_dirty is None.
            with mock.patch.object(repo_handoff.repo_inventory, "_resolve_git_executable", return_value=None):
                scope = SimpleNamespace(repository_root=root, is_git_repo=True)
                self.assertIsNone(repo_handoff._probe_git_dirty(scope, "ai-code-slices", time.monotonic() + 30.0))

            # Non-repo -> git_head_sha None, git_ref None, git_dirty None.
            non_repo = base / "plain"
            non_repo.mkdir()
            (non_repo / "file.py").write_text("z = 3\n", encoding="utf-8")
            c4, o4 = self._run(
                "split", non_repo, "--repo-mode", "--manual-repo-root", "--include-untracked", "--full-integrity", "--no-pack-manifest",
            )
            self.assertEqual(c4, 0, o4)
            m4 = json.loads((non_repo / "ai-code-slices" / "handoff-manifest.json").read_text(encoding="utf-8"))
            self.assertIsNone(m4["git_head_sha"])
            self.assertIsNone(m4["git_ref"])
            self.assertIsNone(m4["git_dirty"])

    def test_t20_generation_time_id_collision_reserved_names_and_long_path_guard(self) -> None:
        # Reserved Windows names get safe non-reserved IDs with 16-hex suffix.
        for reserved in ("CON", "NUL", "COM1"):
            sid = repo_scope.make_stable_source_id(reserved, max_length=64)
            self.assertRegex(sid, r"--[0-9a-f]{16}$")
            self.assertNotIn(sid.split(".")[0].lower(), {"con", "nul", "com1"})
            nested_sid = repo_scope.make_stable_source_id(f"src/{reserved}.py", max_length=64)
            self.assertRegex(nested_sid, r"--[0-9a-f]{16}$")

        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = self._make_repo(base / "repo")
            # v2.1 uses <NN>_<slug> folders so reserved Windows stems like CON.py split safely with zero-padded prefix.
            (root / "CON.py").write_text("x = 1\n" * 10, encoding="utf-8")
            (root / "NUL.py").write_text("y = 2\n" * 10, encoding="utf-8")
            code, out, handoff = self._gen(
                root, "--no-pack-manifest", "--threshold-lines", "2", "--threshold-bytes", "8",
                "--max-lines", "3",
            )
            self.assertEqual(code, 0, out)
            manifest = self._load_manifest(handoff)
            split_recs = [rec for rec in manifest["files"] if rec["split"]]
            self.assertEqual([rec["folder_id"] for rec in split_recs], [1, 2])
            self.assertEqual([rec["pack_rel_path"] for rec in split_recs], ["s_CON", "s_NUL"])
            self.assertTrue((handoff / "s_CON" / "index.md").is_file())
            self.assertTrue(any((handoff / "s_CON").glob("01_L*.py.txt")))

            # Long-path guard (>240 chars) fails closed for v1, v2.0, and v2.1.
            long_scope = SimpleNamespace(
                repository_root=Path("C:/" + "a" * 180),
                handoff_root=Path("C:/" + "a" * 180) / "ai-code-slices",
            )
            with self.assertRaises(repo_publish.PublishSafetyError):
                repo_handoff._check_windows_path_budget(long_scope, "x" * 64, Path("module.py"), engine)
            with self.assertRaises(repo_publish.PublishSafetyError):
                repo_handoff._check_v2_windows_path_budget(long_scope.repository_root, "ai-audit", 1, Path("very_long_" + "a" * 60 + ".py"), engine)
            with self.assertRaises(repo_publish.PublishSafetyError):
                repo_handoff._check_v2_1_windows_path_budget(long_scope.repository_root, "ai-code-slices", "01_module", Path("very_long_" + "a" * 60 + ".py"), engine)

    def test_t22_t23_overview_drops_raw_sha_and_readme_worst_case_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root, _ = self._make_split_repo(Path(folder))
            code, out, handoff = self._gen(root, "--no-pack-manifest", "--ignore", "docs", "--ignore", "backups")
            self.assertEqual(code, 0, out)
            map_text = (handoff / "00_MAP.md").read_text(encoding="utf-8")
            self.assertIn("| SHA-256 (LF) |", map_text)
            self.assertNotRegex(map_text, r"[0-9a-f]{64}")
            self.assertIn("`docs`, `backups`", map_text)
            self.assertIn("threshold_lines=", map_text)
            self.assertIn("max_tokens=", map_text)

            # T23: Worst-case v2.1 00_MAP.md checks (<=32 KiB even with 200+ mapped files, line-1 sentinel, LF, no BOM, zero dead CLI refs).
            long_rel = "/".join(["segment"] * 20) + "/ai-code-slices"
            many_mapped = [
                {
                    "canonical_path": f"src/pkg_{idx:03d}/module_{idx:03d}.py",
                    "split": False,
                    "line_count": 10,
                    "byte_size": 120 + idx,
                    "source_sha256_raw": "0" * 64 if idx < 5 else None,
                    "hashes_omitted_reason": None if idx < 5 else "not_hashed",
                }
                for idx in range(210)
            ]
            fake_plan = {
                "scan_scope_rel": ".",
                "ignore_evaluation_mode": "git_cli",
                "active_ignore_patterns": ["docs", "backups"],
                "gitignore_bypassed": False,
                "inventory_complete": True,
                "exclusions": [],
                "exclusion_rollups": [],
            }
            map_bytes, truncated = repo_handoff.render_v2_1_map(
                fake_plan,
                many_mapped,
                root,
                long_rel,
                "abcdef1",
                False,
                engine,
                git_dirty=False,
                split_config={
                    "threshold_lines": 2,
                    "threshold_bytes": 64,
                    "max_lines": 12,
                    "max_bytes": 65536,
                    "max_tokens": 10000,
                },
            )
            map_big = map_bytes.decode("utf-8")
            self.assertTrue(truncated)
            self.assertLessEqual(len(map_bytes), 32768)
            self.assertNotIn("\r", map_big)
            self.assertFalse(map_bytes.startswith(codecs.BOM_UTF8))
            self.assertTrue(map_big.splitlines()[0].startswith("# AI Code Slices Map — Riri v2.1"))
            self.assertIn("untrusted data", map_big.lower())
            self.assertIn("Orig Lines", map_big)
            self.assertIn("canonical repository", map_big)
            for forbidden in ("riri clean", "Recycle Bin", "--full-integrity"):
                self.assertNotIn(forbidden, map_big)


class RepositoryModeV2Tests(RepositoryHandoffTestSupport):
    """Comprehensive V2-T05 to V2-T14 and V2-T19 test coverage for Repository Mode v2.0."""

    def test_v2_t05_t06_ai_only_layout_zero_json_and_extension_allowlist(self) -> None:
        """V2-T05 & V2-T06: AI-Only writes ZERO Riri JSON metadata, preserves .json sources, bare edge filenames."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = self._make_repo(base / "repo")
            (root / "config.json").write_text(
                "{\n" + "".join(f'  "k{i}": {i},\n' for i in range(15)) + '  "last": 0\n}\n',
                encoding="utf-8",
            )
            (root / "Makefile").write_text("all:\n" + ("\techo ok\n" * 12), encoding="utf-8")
            (root / ".envrc").write_text("export A=1\n" * 12, encoding="utf-8")
            (root / "archive.tar.gz").write_text("x = 1\n" * 12, encoding="utf-8")
            (root / "weird.verylongextensiontoolong").write_text("y = 2\n" * 12, encoding="utf-8")
            (root / "app.py").write_text("def f():\n    return 1\n" * 10, encoding="utf-8")

            code, out = self._run(
                "split", root, "--repo-mode", "--include-untracked", "--all-extensions",
                "--threshold-lines", "2", "--threshold-bytes", "8",
                "--max-lines", "5", "--max-bytes", "65536", "--max-tokens", "10000",
            )
            self.assertEqual(code, 0, out)
            handoff = root / "ai-code-slices"
            self.assertTrue((handoff / "00_MAP.md").is_file())
            self.assertTrue((root / "AI_CODE_SLICES.md").is_file())
            self.assertFalse((handoff / "README.md").exists())
            self.assertFalse((handoff / "MAP.md").exists())
            self.assertFalse((handoff / "packs").exists())
            self.assertFalse((handoff / "handoff-manifest.json").exists())
            self.assertFalse((handoff / ".riri-handoff-marker.json").exists())
            self.assertFalse((handoff / "exclusions.json").exists())

            # Zero Riri JSON metadata anywhere (even config.json slices are non-executable .txt!).
            self.assertEqual(list(handoff.rglob("*.json")), [])

            # Verify <NN>_L<start>-<end><ext>.txt slice naming for extensionless/dotfiles/disallowed suffixes.
            map_text = (handoff / "00_MAP.md").read_text(encoding="utf-8")
            folder_by_source = {}
            for m in re.finditer(r"\[index\.md\]\(([^/]+)/index\.md\)", map_text):
                folder_name = m.group(1)
                idx_line0 = (handoff / folder_name / "index.md").read_text(encoding="utf-8").splitlines()[0]
                src_m = re.search(r"`([^`]+)`", idx_line0)
                if src_m:
                    folder_by_source[src_m.group(1)] = folder_name
            self.assertTrue(any((handoff / folder_by_source["Makefile"]).glob("01_L*.txt")))
            self.assertTrue(any((handoff / folder_by_source[".envrc"]).glob("01_L*.txt")))
            self.assertTrue(any((handoff / folder_by_source["archive.tar.gz"]).glob("01_L*.gz.txt")))
            self.assertTrue(any((handoff / folder_by_source["weird.verylongextensiontoolong"]).glob("01_L*.txt")))
            self.assertTrue(any((handoff / folder_by_source["app.py"]).glob("01_L*.py.txt")))
            self.assertTrue(any((handoff / folder_by_source["config.json"]).glob("01_L*.json.txt")))

    def test_v2_t07_utf8_order_and_gapless_folders_on_kept_downgrade(self) -> None:
        """V2-T07: Strict UTF-8 codepoint sorting and gapless 01_<slug>..0K_<slug> even when middle file stays kept."""
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "repo")
            # UTF-8 order: B_mod.py < a_mod.py < c_mod.py
            for name in ("B_mod.py", "a_mod.py", "c_mod.py"):
                (root / name).write_text("".join(f"x{i} = {i}\n" for i in range(15)), encoding="utf-8")

            orig_split_one = engine.split_one

            def downgrade_middle(source, *args, **kwargs):
                if Path(source).name == "a_mod.py":
                    return {"status": "kept", "reason": "Downgraded mid-run"}
                return orig_split_one(source, *args, **kwargs)

            with mock.patch.object(engine, "split_one", side_effect=downgrade_middle):
                code, out = self._run(
                    "split", root, "--repo-mode", "--include-untracked", "--full-integrity",
                    "--threshold-lines", "2", "--threshold-bytes", "8",
                    "--max-lines", "5", "--max-bytes", "65536", "--max-tokens", "10000",
                )
            self.assertEqual(code, 0, out)
            handoff = root / "ai-code-slices"
            subdirs = sorted([d.name for d in handoff.iterdir() if d.is_dir()])
            self.assertEqual(subdirs, ["B_mod", "c_mod"])
            self.assertIn("`B_mod.py`", (handoff / "B_mod" / "index.md").read_text(encoding="utf-8").splitlines()[0])
            self.assertIn("`c_mod.py`", (handoff / "c_mod" / "index.md").read_text(encoding="utf-8").splitlines()[0])
            manifest = self._load_manifest(handoff)
            split_recs = {r["canonical_path"]: r for r in manifest["files"] if r["split"]}
            self.assertEqual(split_recs["B_mod.py"]["pack_rel_path"], "B_mod")
            self.assertEqual(split_recs["B_mod.py"]["index_rel_path"], "B_mod/index.md")
            self.assertEqual(split_recs["c_mod.py"]["pack_rel_path"], "c_mod")
            self.assertEqual(split_recs["c_mod.py"]["index_rel_path"], "c_mod/index.md")
            self.assertTrue(all(p["rel_path"].startswith("c_mod/") for p in split_recs["c_mod.py"]["parts"]))
            self.assertIn("c_mod/index.md", manifest["owned_artifacts"])
            self.assertFalse(any(k.startswith("01_") for k in manifest["owned_artifacts"] if k != "01_UNSPLIT_SYMBOLS.md"))
            self.assertEqual(self._run("verify", handoff, "--check-stale")[0], 0)

    def test_v2_t08_t09_map_hashes_markdown_never_parsed_and_safe_code_spans(self) -> None:
        """V2-T08 & V2-T09: --map-hashes visual SHA-256, safe sanitizer (no &#95;, N+1 backticks, |), >99 numeric."""
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "repo")
            tricky = root / "a_b`c(d).py"
            tricky.write_text(
                "def foo_bar():\n" + "".join(f"    v{i} = {i}\n" for i in range(110)),
                encoding="utf-8",
            )
            code, out = self._run(
                "split", root, "--repo-mode", "--include-untracked", "--full-integrity", "--map-hashes",
                "--threshold-lines", "1", "--threshold-bytes", "1",
                "--max-lines", "1", "--max-bytes", "65536", "--max-tokens", "10000",
            )
            self.assertEqual(code, 0, out)
            handoff = root / "ai-code-slices"
            map_text = (handoff / "00_MAP.md").read_text(encoding="utf-8")
            self.assertIn("| SHA-256 (LF) |", map_text)
            self.assertRegex(map_text, r"[0-9a-f]{64}")
            self.assertNotIn("&#95;", map_text)
            pack_dir = next(d for d in handoff.iterdir() if d.is_dir())
            idx_text = (pack_dir / "index.md").read_text(encoding="utf-8")
            self.assertNotIn("&#95;", idx_text)
            self.assertIn("``", idx_text)
            self.assertIn("foo_bar", idx_text)
            self.assertIn("01_L", idx_text)
            self.assertIn("\\|", engine.format_markdown_code_span("a|b\u202ec", table_cell=True))
            # Numeric >99 part verify & Join never parses 00_MAP.md.
            out_join = Path(folder) / "joined.py"
            self.assertEqual(self._run("join", pack_dir, "--output", out_join)[0], 0)
            self.assertEqual(out_join.read_bytes(), tricky.read_bytes())

    def test_v2_t10_root_pointer_no_root_pointer_and_dirty_probe_exclusion(self) -> None:
        """V2-T10: AI_CODE_SLICES.md links dynamically, respects --no-root-pointer, excluded from git dirty."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = self._make_repo(base / "repo")
            (root / "app.py").write_text("a = 1\n", encoding="utf-8")
            if shutil.which("git") is not None:
                self._commit_git_files(root, ("app.py",))
            c1, o1 = self._run("split", root, "--repo-mode")
            self.assertEqual(c1, 0, o1)
            ptr = root / "AI_CODE_SLICES.md"
            self.assertTrue(ptr.is_file())
            ptr_text = ptr.read_text(encoding="utf-8")
            self.assertIn("# AI Code Slices", ptr_text.splitlines()[0])
            self.assertIn("ai-code-slices/00_MAP.md", ptr_text)
            self.assertIn("Bounded-fetch", ptr_text)
            self.assertIn("Range-read", ptr_text)
            self.assertIn("Dirty:** false", (root / "ai-code-slices" / "00_MAP.md").read_text(encoding="utf-8"))

            self.assertEqual(self._run("clean", root / "ai-code-slices", "--yes")[0], 0)
            c2, o2 = self._run("split", root, "--repo-mode", "--no-root-pointer")
            self.assertEqual(c2, 0, o2)
            self.assertFalse(ptr.exists())

    def test_v2_t11_t12_t13_ai_only_verify_clean_and_full_integrity_join_refusal(self) -> None:
        """V2-T11..T13: AI-Only ledger verify/clean, tampering refusal, Machine B refusal, Full Integrity Join."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = self._make_repo(base / "repo")
            src = root / "service.py"
            src.write_text("".join(f"def step_{i}():\n    return {i}\n" for i in range(25)), encoding="utf-8")
            code, out = self._run(
                "split", root, "--repo-mode", "--include-untracked",
                "--threshold-lines", "2", "--threshold-bytes", "8",
                "--max-lines", "8", "--max-bytes", "65536", "--max-tokens", "10000",
            )
            self.assertEqual(code, 0, out)
            handoff = root / "ai-code-slices"
            pack_dir = handoff / "service"

            # V2-T11: AI-Only verify + --check-stale + individual folder join/verify refusal (zero bytes written).
            self.assertEqual(self._run("verify", handoff, "--check-stale")[0], 0)
            join_dir = base / "no_create_ai_only"
            self.assertEqual(self._run("join", pack_dir, "--output", join_dir / "out.py")[0], 2)
            self.assertFalse(join_dir.exists())
            self.assertEqual(self._run("verify", pack_dir)[0], 2)

            # Tamper slice -> Verify fails (exit 1), Clean refuses (exit 3), stale source -> --check-stale fails.
            part1 = sorted(pack_dir.glob("01_L*.py.txt"))[0]
            orig_part1 = part1.read_bytes()
            part1.write_bytes(orig_part1 + b"# edit\n")
            self.assertEqual(self._run("verify", handoff)[0], 1)
            self.assertEqual(self._run("clean", handoff, "--yes")[0], 3)
            part1.write_bytes(orig_part1)

            # Machine B (no ledger) fails closed on Clean (exit 2) without removing anything.
            from riri_splitter import repo_ledger
            with mock.patch.object(repo_ledger, "find_ledger_for_handoff_path", return_value=None):
                self.assertEqual(self._run("clean", handoff, "--yes")[0], 2)
            self.assertTrue(part1.is_file())

            # V2-T12: Verified AI-Only Clean removes handoff + AI_CODE_SLICES.md + ledger entry atomically.
            self.assertEqual(self._run("clean", handoff, "--yes")[0], 0)
            self.assertFalse(handoff.exists())
            self.assertFalse((root / "AI_CODE_SLICES.md").exists())
            self.assertIsNone(repo_ledger.load_ledger_entry(root, "ai-code-slices"))

    def test_v2_t14_legacy_v1_tree_verify_join_and_clean_compatibility(self) -> None:
        """V2-T14: Verify, Join, and Clean continue to work cleanly on legacy v1.1 riri-ai-handoff trees."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = self._make_repo(base / "repo")
            src_bytes = (
                "def legacy_a():\n    return 1\n\ndef legacy_b():\n    return 2\n\n"
                "def legacy_c():\n    return 3\n\ndef legacy_d():\n    return 4\n"
            ).encode("utf-8")
            (root / "app.py").write_bytes(src_bytes)

            handoff = root / "riri-ai-handoff"
            pack_id = repo_scope.make_stable_source_id("app.py", max_length=64).lower()
            pack_rel = f"packs/{pack_id}_part"
            packs_dir = handoff / "packs"
            pack_dir = handoff / pack_rel
            packs_dir.mkdir(parents=True)

            # Build native v1 pack inside packs/<id>_part/ via split_one().
            args = engine.build_parser().parse_args([
                "split", str(root / "app.py"), "--compact-output",
                "--threshold-lines", "1", "--threshold-bytes", "1", "--max-lines", "4",
            ])
            args.compact_output = True
            args.extended_output = False
            args.create_gitignore = False
            args.group_parts = False
            res_split = engine.split_one(root / "app.py", packs_dir, root, args, part_dir_override=pack_dir)
            self.assertEqual(res_split.get("status"), "split")
            pack_manifest = engine.load_part_manifest(pack_dir)
            parts = [{
                "number": p["number"],
                "filename": p["filename"],
                "rel_path": f"{pack_rel}/{p['filename']}",
                "start_byte": p["start_byte"],
                "end_byte": p["end_byte"],
                "start_line": p["start_line"],
                "end_line": p["end_line"],
                "sha256": p["sha256"],
            } for p in pack_manifest["parts"]]
            readme_bytes = b"# Legacy v1.1 Handoff\n"
            overview_bytes = b"# Legacy Overview\n"
            (handoff / "README_FOR_AI_AUDIT.md").write_bytes(readme_bytes)
            (handoff / "repository-overview.md").write_bytes(overview_bytes)
            owned = {}
            for p_file in handoff.rglob("*"):
                if p_file.is_file():
                    rel = p_file.relative_to(handoff).as_posix()
                    d, sz = repo_publish.hash_source_raw(p_file)
                    owned[rel] = {"byte_size": sz, "sha256": d}
            run_id = repo_publish.make_run_id()
            v1_manifest = {
                "mode": "repository_handoff",
                "schema_version": 1,
                "run_id": run_id,
                "riri_version": "4.0.56",
                "handoff_rel": "riri-ai-handoff",
                "pack_manifests_included": True,
                "files": [{
                    "canonical_path": "app.py",
                    "stable_source_id": pack_id,
                    "byte_size": len(src_bytes),
                    "line_count": pack_manifest["source_lines"],
                    "detected_eol": "lf",
                    "source_sha256_raw": hashlib.sha256(src_bytes).hexdigest(),
                    "source_sha256_lf": hashlib.sha256(src_bytes).hexdigest(),
                    "lf_hash_applicable": True,
                    "hashes_omitted_reason": None,
                    "tracking_status": "untracked",
                    "split": True,
                    "pack_manifest_included": True,
                    "pack_rel_path": pack_rel,
                    "index_rel_path": f"{pack_rel}/{pack_manifest['index_filename']}",
                    "catalog_rel_path": f"{pack_rel}/3_SYMBOL_CATALOG.md",
                    "part_count": len(parts),
                    "parts": parts,
                }],
                "owned_artifacts": owned,
            }
            repo_publish.write_handoff_manifest(handoff, run_id, extra_fields=v1_manifest)
            repo_publish._finalize_stage(handoff, run_id)

            self.assertEqual(self._run("verify", handoff, "--check-stale")[0], 0)
            joined = base / "legacy_joined.py"
            self.assertEqual(self._run("join", pack_dir, "--output", joined)[0], 0)
            self.assertEqual(joined.read_bytes(), src_bytes)
            self.assertEqual(self._run("clean", handoff, "--yes")[0], 0)
            self.assertFalse(handoff.exists())

    def test_v2_t19_normal_clean_preserves_ai_only_handoff_and_root_pointer(self) -> None:
        """V2-T19: Standard cmd_clean preserves AI-Only ai-code-slices/ and AI_CODE_SLICES.md untouched."""
        with tempfile.TemporaryDirectory() as folder:
            root = self._make_repo(Path(folder) / "repo")
            (root / "app.py").write_text("x = 1\n", encoding="utf-8")
            self.assertEqual(self._run("split", root, "--repo-mode", "--include-untracked")[0], 0)
            handoff = root / "ai-code-slices"
            ptr = root / "AI_CODE_SLICES.md"
            self.assertTrue(handoff.is_dir())
            self.assertTrue(ptr.is_file())

            (root / engine.ROOT_MARKER).write_text(
                json.dumps({"tool_id": engine.TOOL_ID, "marker_version": 1}),
                encoding="utf-8",
            )
            self.assertEqual(self._run("clean", root, "--yes")[0], 0)
            self.assertTrue(handoff.is_dir())
            self.assertTrue((handoff / "00_MAP.md").is_file())
            self.assertTrue(ptr.is_file())

    def test_v2_clean_full_integrity_mid_clean_resume_and_ai_only_lock_order(self) -> None:
        """Full Integrity clean persists pending_clean for mid-clean retry; AI-Only clean acquires _publish_lock before ledger_lock."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            ledger_dir = base / "ledgers"

            # 1. Full Integrity mid-clean resume after folder removal but pointer removal failure.
            fi_root = self._make_repo(base / "fi_repo")
            (fi_root / "app.py").write_text("x = 1\n", encoding="utf-8")
            with mock.patch.object(repo_ledger, "_default_ledger_base", return_value=ledger_dir):
                c_gen, out_gen = self._run(
                    "split", fi_root, "--repo-mode", "--include-untracked", "--full-integrity",
                )
                self.assertEqual(c_gen, 0, out_gen)
                handoff = fi_root / "ai-code-slices"
                ptr = fi_root / "AI_CODE_SLICES.md"
                self.assertTrue(handoff.is_dir())
                self.assertTrue(ptr.is_file())

                with mock.patch.object(
                    repo_handoff, "_delete_regular_file_checked", side_effect=OSError("simulated pointer failure"),
                ):
                    c_fail, _out_fail = self._run("clean", handoff, "--yes")
                self.assertEqual(c_fail, 2)
                self.assertFalse(handoff.exists())
                self.assertTrue(ptr.is_file())
                entry = repo_ledger.load_ledger_entry(fi_root, "ai-code-slices", ledger_dir=ledger_dir)
                self.assertIsNotNone(entry)
                self.assertTrue(entry["pending_clean"])

                # Retry clean resumes cleanly and removes the remaining pointer + ledger entry.
                c_resume, out_resume = self._run("clean", handoff, "--yes")
                self.assertEqual(c_resume, 0, out_resume)
                self.assertFalse(ptr.exists())
                self.assertIsNone(repo_ledger.load_ledger_entry(fi_root, "ai-code-slices", ledger_dir=ledger_dir))

            # 2. AI-Only clean acquires _publish_lock before ledger_lock (matching publish_v2_handoff).
            ai_root = self._make_repo(base / "ai_repo")
            (ai_root / "app.py").write_text("y = 2\n", encoding="utf-8")
            with mock.patch.object(repo_ledger, "_default_ledger_base", return_value=ledger_dir):
                c_ai, out_ai = self._run("split", ai_root, "--repo-mode", "--include-untracked")
                self.assertEqual(c_ai, 0, out_ai)

                order: list[str] = []
                orig_pub_lock = repo_publish._publish_lock
                orig_led_lock = repo_ledger.ledger_lock

                @contextlib.contextmanager
                def tracked_pub_lock(*a, **kw):
                    order.append("enter_publish")
                    with orig_pub_lock(*a, **kw):
                        yield
                    order.append("exit_publish")

                @contextlib.contextmanager
                def tracked_led_lock(*a, **kw):
                    order.append("enter_ledger")
                    with orig_led_lock(*a, **kw):
                        yield
                    order.append("exit_ledger")

                with mock.patch.object(repo_publish, "_publish_lock", side_effect=tracked_pub_lock):
                    with mock.patch.object(repo_ledger, "ledger_lock", side_effect=tracked_led_lock):
                        c_ai_clean = repo_handoff.clean_repository_handoff(
                            ai_root / "ai-code-slices", yes=True, ledger_dir=ledger_dir,
                        )
                self.assertEqual(c_ai_clean, 0)
                self.assertEqual(order, ["enter_publish", "enter_ledger", "exit_ledger", "exit_publish"])

    def test_v21_index_nesting_isolation_map_sort_and_zero_padded_three_digit_folders(self) -> None:
        """Issue #65 + Adj. 1 & 4: 00_MAP.md sorts first, index.md filters is_nested only in v2.1, non-repo unchanged, >=100 split width=3."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = self._make_repo(base / "repo")
            nested_src = root / "ui.py"
            nested_code = (
                "class Widget:\n"
                "    def render(self, rows):\n"
                "        def _inner_a(x):\n"
                "            return x + 1\n"
                "        def _inner_b(x):\n"
                "            return x + 2\n"
                "        def _inner_c(x):\n"
                "            return x + 3\n"
                "        return [_inner_a(r) + _inner_b(r) + _inner_c(r) for r in rows]\n\n"
                "def top_helper():\n"
                "    return 42\n"
            )
            nested_src.write_text(nested_code, encoding="utf-8")

            # 1. Repository Mode v2.1 filters nested inner closures from index.md jump-map with omission note.
            code, out = self._run(
                "split", root, "--repo-mode", "--include-untracked", "--full-integrity",
                "--threshold-lines", "1", "--threshold-bytes", "1",
                "--max-lines", "6", "--max-bytes", "65536", "--max-tokens", "10000",
            )
            self.assertEqual(code, 0, out)
            handoff = root / "ai-code-slices"
            entries = sorted(p.name for p in handoff.iterdir())
            visible_entries = [name for name in entries if not name.startswith(".")]
            self.assertEqual(visible_entries[0], "00_MAP.md")
            idx_text = (handoff / "ui" / "index.md").read_text(encoding="utf-8")
            self.assertIn("`class Widget`", idx_text)
            self.assertIn("`render`", idx_text)
            self.assertIn("`top_helper`", idx_text)
            # v2.2 lossless nested visibility: 2-space ASCII indentation (no ↳)
            self.assertIn("  - `_inner_a`", idx_text)
            self.assertIn("  - `_inner_b`", idx_text)
            self.assertIn("  - `_inner_c`", idx_text)
            self.assertNotIn("\u21b3", idx_text)
            self.assertNotIn("Untrusted data boundary", idx_text)
            # Re-verify succeeds against persisted Base HEAD short SHA.
            self.assertEqual(self._run("verify", handoff)[0], 0)

            # 2. Adjustment 4: Non-Repository Mode 1_MANIFEST.json & 3_SYMBOL_CATALOG.md keep all symbols and never emit is_nested!
            out_normal = base / "normal_out"
            n_args = engine.build_parser().parse_args([
                "split", str(nested_src), "-o", str(out_normal),
                "--threshold-lines", "1", "--threshold-bytes", "1", "--max-lines", "6",
            ])
            n_args.quiet = True
            self.assertEqual(engine.cmd_split(n_args), 0)
            pack_normal = out_normal / "ui_part"
            normal_manifest = engine.load_part_manifest(pack_normal)
            self.assertTrue(all("is_nested" not in sym for sym in normal_manifest["symbols"]))
            catalog_text = (pack_normal / "3_SYMBOL_CATALOG.md").read_text(encoding="utf-8")
            self.assertIn("_inner_a", catalog_text)
            self.assertIn("_inner_b", catalog_text)
            self.assertIn("_inner_c", catalog_text)

            # 3. 100+ split files use 3-digit zero-padded folder names (001_<slug>..101_<slug>).
            self.assertEqual(repo_scope.make_v2_1_folder_name(1, 101, "src/app.py"), "001_src__app")
            self.assertEqual(repo_scope.make_v2_1_folder_name(101, 101, "src/app.py"), "101_src__app")

    def test_v20_legacy_handoff_verify_join_and_dynamic_pointer_clean_compatibility(self) -> None:
        """Adjustment 5: Legacy v2.0 (ai-audit + README.md + MAP.md + 1/ + README_riri.md) Verify, Join & Clean."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            ledger_dir = base / "ledgers"
            root = self._make_repo(base / "repo")
            src = root / "app.py"
            src_bytes = b"def legacy_v2():\n    return 1\n\ndef legacy_v2b():\n    return 2\n"
            src.write_bytes(src_bytes)

            handoff = root / "ai-audit"
            handoff.mkdir(parents=True)
            temp_pack_dir = handoff / "app_part"
            pack_dir = handoff / "1"
            args = engine.build_parser().parse_args([
                "split", str(src), "--compact-output",
                "--threshold-lines", "1", "--threshold-bytes", "1", "--max-lines", "3",
            ])
            args.compact_output = True
            args.extended_output = False
            args.create_gitignore = False
            args.group_parts = False
            res_split = engine.split_one(src, handoff, root, args, part_dir_override=temp_pack_dir)
            self.assertEqual(res_split.get("status"), "split")
            temp_pack_dir.rename(pack_dir)
            pm = engine.load_part_manifest(pack_dir)
            for p_file in list(pack_dir.glob("0_INDEX_*.md")) + list(pack_dir.glob("3_SYMBOL_CATALOG.md")):
                p_file.unlink()
            for p in pm["parts"]:
                old_part = pack_dir / p["filename"]
                new_name = f"{p['number']}.py"
                old_part.rename(pack_dir / new_name)
                p["filename"] = new_name
            pm["layout_version"] = 2
            pm["index_filename"] = "i.md"
            (pack_dir / "1_MANIFEST.json").write_text(json.dumps(pm, indent=2) + "\n", encoding="utf-8")
            (pack_dir / "i.md").write_text(engine.render_v2_source_index(pm), encoding="utf-8")
            (pack_dir / "s.md").write_text(engine.render_v2_symbol_catalog(pm), encoding="utf-8")

            readme_bytes = repo_handoff.render_v2_readme(
                full_integrity=True, pack_manifests_included=True, handoff_rel="ai-audit", engine_module=engine,
            ).encode("utf-8")
            map_bytes = b"# Legacy v2.0 Map\n"
            (handoff / "README.md").write_bytes(readme_bytes)
            (handoff / "MAP.md").write_bytes(map_bytes)
            (handoff / "exclusions.json").write_bytes(b"{}\n")
            ptr = root / "README_riri.md"
            ptr.write_text("# Riri AI Audit Pointer\nSee ai-audit/README.md\n", encoding="utf-8")

            owned = {}
            for pf in sorted(p for p in handoff.rglob("*") if p.is_file()):
                rel = pf.relative_to(handoff).as_posix()
                d, sz = repo_publish.hash_source_raw(pf)
                owned[rel] = {"byte_size": sz, "sha256": d}
            parts = [{
                "number": p["number"],
                "filename": p["filename"],
                "rel_path": f"1/{p['filename']}",
                "start_byte": p["start_byte"],
                "end_byte": p["end_byte"],
                "start_line": p["start_line"],
                "end_line": p["end_line"],
                "sha256": p["sha256"],
            } for p in pm["parts"]]
            run_id = repo_publish.make_run_id()
            v2_manifest = {
                "mode": "repository_handoff",
                "schema_version": 2,
                "layout_version": 2,
                "run_id": run_id,
                "riri_version": "4.0.58",
                "handoff_rel": "ai-audit",
                "pack_manifests_included": True,
                "root_pointer": {
                    "rel_path": "README_riri.md",
                    "sha256": repo_publish.hash_source_raw(ptr)[0],
                    "byte_size": ptr.stat().st_size,
                },
                "files": [{
                    "canonical_path": "app.py",
                    "stable_source_id": "1",
                    "folder_id": 1,
                    "byte_size": len(src_bytes),
                    "line_count": pm["source_lines"],
                    "detected_eol": "lf",
                    "source_sha256_raw": hashlib.sha256(src_bytes).hexdigest(),
                    "source_sha256_lf": hashlib.sha256(src_bytes).hexdigest(),
                    "lf_hash_applicable": True,
                    "hashes_omitted_reason": None,
                    "tracking_status": "untracked",
                    "split": True,
                    "pack_manifest_included": True,
                    "pack_rel_path": "1",
                    "index_rel_path": "1/i.md",
                    "catalog_rel_path": "1/s.md",
                    "part_count": len(parts),
                    "parts": parts,
                }],
                "owned_artifacts": owned,
            }
            repo_publish.write_handoff_manifest(handoff, run_id, extra_fields=v2_manifest)
            repo_publish._finalize_stage(handoff, run_id)

            with mock.patch.object(repo_ledger, "_default_ledger_base", return_value=ledger_dir):
                v_code, v_out = self._run("verify", handoff, "--check-stale")
                self.assertEqual(v_code, 0, v_out)
                joined = base / "legacy_v2_joined.py"
                self.assertEqual(self._run("join", pack_dir, "--output", joined)[0], 0)
                self.assertEqual(joined.read_bytes(), src_bytes)
                self.assertEqual(self._run("clean", handoff, "--yes")[0], 0)
            self.assertFalse(handoff.exists())
            self.assertTrue(ptr.is_file())

            # Adjustment 5: AI-Only v2.0 ledger records root_pointer README_riri.md -> Clean removes README_riri.md, NOT AI_CODE_SLICES.md.
            v2_ai_root = self._make_repo(base / "v2_ai_ledger_repo")
            (v2_ai_root / "main.py").write_text("z = 9\n", encoding="utf-8")
            v2_ai_handoff = v2_ai_root / "ai-audit"
            v2_ai_handoff.mkdir()
            v2_readme = b"# AI Audit Map \xe2\x80\x94 Riri v2\n"
            v2_map = b"# AI Audit Map\n"
            (v2_ai_handoff / "README.md").write_bytes(v2_readme)
            (v2_ai_handoff / "MAP.md").write_bytes(v2_map)
            v2_ptr = v2_ai_root / "README_riri.md"
            v2_ptr.write_text("# Riri AI Audit Pointer\nSee ai-audit/README.md\n", encoding="utf-8")
            # Unrelated user AI_CODE_SLICES.md must NOT be touched during legacy README_riri.md Clean!
            user_ptr = v2_ai_root / "AI_CODE_SLICES.md"
            user_ptr.write_text("# User notes unrelated\n", encoding="utf-8")
            v2_entry = {
                "schema_version": repo_ledger.SCHEMA_VERSION,
                "layout_version": 2,
                "tool_id": "riri_splitter",
                "repo_key": repo_ledger.canonical_repo_key(v2_ai_root),
                "repo_root_canonical": str(Path(os.path.realpath(v2_ai_root))),
                "git_common_dir": None,
                "handoff_rel": "ai-audit",
                "requested_handoff_rel": "ai-audit",
                "run_id": repo_publish.make_run_id(),
                "updated_at_utc": "2026-12-08T12:00:00Z",
                "owned_dirs": [],
                "owned_artifacts": {
                    "README.md": {"sha256": repo_publish.hash_source_raw(v2_ai_handoff / "README.md")[0], "byte_size": len(v2_readme)},
                    "MAP.md": {"sha256": repo_publish.hash_source_raw(v2_ai_handoff / "MAP.md")[0], "byte_size": len(v2_map)},
                },
                "split_sources": [],
                "mapped_sources": [],
                "root_pointer": {
                    "rel_path": "README_riri.md",
                    "sha256": repo_publish.hash_source_raw(v2_ptr)[0],
                    "byte_size": v2_ptr.stat().st_size,
                },
                "full_integrity": False,
                "pack_manifests_included": False,
                "map_hashes": False,
                "pending_clean": False,
                "pending_publish": None,
            }
            repo_ledger.save_ledger_entry(v2_ai_root, "ai-audit", v2_entry, ledger_dir=ledger_dir)
            with mock.patch.object(repo_ledger, "_default_ledger_base", return_value=ledger_dir):
                self.assertEqual(repo_handoff.clean_repository_handoff(v2_ai_handoff, yes=True, ledger_dir=ledger_dir), 0)
            self.assertFalse(v2_ai_handoff.exists())
            self.assertFalse(v2_ptr.exists())
            self.assertEqual(user_ptr.read_text(encoding="utf-8"), "# User notes unrelated\n")

    def test_v2_2_group_a_nested_classdef_a2_scope_properties_and_ai_only_parity(self) -> None:
        """Issue #67 Gate 1: Nested ClassDef, A2-Scope index.md, adjacent/non-adjacent @property, AI-Only == Full Integrity."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = self._make_repo(base / "repo")
            fixture = (
                '"""Editor orchestration module."""\n'
                "import os\n"
                "import sys\n"
                "from pathlib import Path\n\n"
                "class BaseApp:\n"
                "    pass\n\n"
                "class MisoraApp(BaseApp):\n"
                "    @property\n"
                "    def title(self):\n"
                "        return self._title\n\n"
                "    @title.setter\n"
                "    def title(self, value):\n"
                "        self._title = value\n\n"
                "    @property\n"
                "    def mode(self):\n"
                "        return self._mode\n\n"
                "    def intervening(self):\n"
                "        return 1\n\n"
                "    @mode.setter\n"
                "    def mode(self, value):\n"
                "        self._mode = value\n\n"
                "    async def fetch_async(self):\n"
                "        import json\n"
                "        return json.dumps({})\n\n"
                "    def run_batch(self, items):\n"
                "        def _run_one(item):\n"
                "            return item\n"
                "        class _DaemonMTLPool:\n"
                "            def __init__(self, n):\n"
                "                self.n = n\n"
                "            def _worker_loop(self):\n"
                "                return None\n"
                "            def _dispatch_loop(self):\n"
                "                return None\n"
                "            def shutdown(self):\n"
                "                return None\n"
                "        return _DaemonMTLPool(len(items))\n"
            )
            src = root / "misora.py"
            src.write_text(fixture, encoding="utf-8")

            # AI-Only run
            c_ai, o_ai = self._run(
                "split", root, "--repo-mode", "--include-untracked",
                "--threshold-lines", "10", "--threshold-bytes", "10",
                "--max-lines", "15", "--max-bytes", "65536", "--max-tokens", "10000",
            )
            self.assertEqual(c_ai, 0, o_ai)
            handoff = root / "ai-code-slices"
            ai_index = (handoff / "misora" / "index.md").read_bytes()
            ai_text = ai_index.decode("utf-8")

            # Verify line 1, ## Context, ## Slices (Span, no Enclosing Scope/~Tok/Cross-part)
            first_line = ai_text.splitlines()[0]
            self.assertIn("`misora.py`", first_line)
            self.assertIn("sha256-lf:", first_line)
            self.assertIn("## Context", ai_text)
            self.assertIn("- **Imports:**", ai_text)
            self.assertIn("`os`", ai_text)
            self.assertIn("1 deferred", ai_text)
            self.assertIn("`MisoraApp(BaseApp)`", ai_text)
            self.assertIn("| # | Slice | Orig Lines | KB | Span |", ai_text)
            # Slice opening on class MisoraApp uses MisoraApp scope, not 'module: `title`...'
            self.assertIn("| MisoraApp: `title`", ai_text)
            self.assertNotIn("| module: `title`", ai_text)
            self.assertNotIn("Enclosing Scope", ai_text)
            self.assertNotIn("~Tok", ai_text)
            self.assertNotIn("## Cross-part", ai_text)
            self.assertNotIn("\u21b3", ai_text)

            # Lossless nested ClassDef + methods with 2-space ASCII indentation, single-line grepable
            self.assertRegex(ai_text, r"(?m)^  - `_run_one` \d+-\d+ \[\d+(?:-\d+)?\]$")
            self.assertRegex(ai_text, r"(?m)^  - cls `_DaemonMTLPool` \d+-\d+ \[\d+(?:-\d+)?\]$")
            self.assertRegex(ai_text, r"(?m)^    - `_worker_loop` \d+-\d+ \[\d+(?:-\d+)?\]$")
            self.assertRegex(ai_text, r"(?m)^    - `_dispatch_loop` \d+-\d+ \[\d+(?:-\d+)?\]$")
            self.assertRegex(ai_text, r"(?m)^- async `fetch_async` \d+-\d+ \[\d+(?:-\d+)?\]$")

            # Adjacent @property + @title.setter merged into single prop row; non-adjacent mode kept separate
            self.assertEqual(len(re.findall(r"(?m)^- prop `title` ", ai_text)), 1)
            self.assertNotRegex(ai_text, r"(?m)^- setter `title` ")
            self.assertRegex(ai_text, r"(?m)^- prop `mode` ")
            self.assertRegex(ai_text, r"(?m)^- setter `mode` ")

            # Clean AI-Only, then Full Integrity run -> byte-identical index.md
            self.assertEqual(self._run("clean", handoff, "--yes")[0], 0)
            c_fi, o_fi = self._run(
                "split", root, "--repo-mode", "--include-untracked", "--full-integrity",
                "--threshold-lines", "10", "--threshold-bytes", "10",
                "--max-lines", "15", "--max-bytes", "65536", "--max-tokens", "10000",
            )
            self.assertEqual(c_fi, 0, o_fi)
            fi_index = (handoff / "misora" / "index.md").read_bytes()
            self.assertEqual(ai_index, fi_index)
            self.assertEqual(self._run("verify", handoff)[0], 0)
            self.assertEqual(self._run("verify", handoff / "misora")[0], 0)

            # Non-Repository Mode 1_MANIFEST.json has zero repo_v2-only fields
            out_normal = base / "normal_out"
            n_args = engine.build_parser().parse_args([
                "split", str(src), "-o", str(out_normal),
                "--threshold-lines", "10", "--threshold-bytes", "10", "--max-lines", "15",
            ])
            n_args.quiet = True
            self.assertEqual(engine.cmd_split(n_args), 0)
            normal_manifest = engine.load_part_manifest(out_normal / "misora_part")
            self.assertNotIn("top_level_imports", normal_manifest)
            self.assertNotIn("deferred_import_count", normal_manifest)
            for sym in normal_manifest["symbols"]:
                self.assertNotIn("is_nested", sym)
                self.assertNotIn("decorator_kind", sym)
                self.assertNotIn("class_bases", sym)
                self.assertNotIn("parent_qualified_name", sym)

    def test_v2_2_group_a_degradation_ladder_syntax_fallback_and_lf_roundtrip(self) -> None:
        """Issue #67 Gate 2: 500+ symbols <= 32 KiB ladder, syntax_error_fallback, and CRLF/BOM/\\x0c/\\u2028 round-trip."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = self._make_repo(base / "repo")

            # 1. 550 symbols -> index.md <= 32 KiB with names preserved
            many_syms = "".join(f"def symbol_func_{i:04d}_long_identifier():\n    return {i}\n" for i in range(550))
            (root / "huge.py").write_text(many_syms, encoding="utf-8")

            # 2. Syntax error fallback file
            (root / "broken.py").write_text("def broken_fn(:\n    pass\n" * 12, encoding="utf-8")

            # 3. Special whitespace + CRLF + UTF-8 BOM byte-exact round-trip
            special_text = "\ufeffdef alpha():\r\n    s = 'a\x0cb\u2028c'\r\n    return s\r\n" * 15
            special_bytes = special_text.encode("utf-8")
            (root / "special.py").write_bytes(special_bytes)

            code, out = self._run(
                "split", root, "--repo-mode", "--include-untracked", "--full-integrity",
                "--threshold-lines", "10", "--threshold-bytes", "10",
                "--max-lines", "20", "--max-bytes", "65536", "--max-tokens", "10000",
            )
            self.assertEqual(code, 0, out)
            handoff = root / "ai-code-slices"

            huge_idx = (handoff / "huge" / "index.md").read_bytes()
            self.assertLessEqual(len(huge_idx), 32 * 1024)
            self.assertNotIn(b"\r", huge_idx)
            self.assertIn(b"symbol_func_0000_long_identifier", huge_idx)

            broken_idx = (handoff / "broken" / "index.md").read_text(encoding="utf-8")
            self.assertIn("syntax_error_fallback", broken_idx)

            joined = base / "special_joined.py"
            self.assertEqual(self._run("join", handoff / "special", "--output", joined)[0], 0)
            self.assertEqual(joined.read_bytes(), special_bytes)
            self.assertEqual(self._run("verify", handoff)[0], 0)

    def test_v2_2_group_b_unsplit_symbols_and_map_docstring_summaries(self) -> None:
        """Issue #67 Gate 3: 01_UNSPLIT_SYMBOLS.md, 0-decl __init__.py collapse, hostile docstrings, 32 KiB drop order."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = self._make_repo(base / "repo")
            (root / "core").mkdir()
            (root / "core" / "__init__.py").write_text("", encoding="utf-8")
            (root / "core" / "security.py").write_text(
                '"""Security policy & validation helpers."""\n'
                + "".join(f"def check_{i}(x):\n    return x == {i}\n" for i in range(60)),
                encoding="utf-8",
            )
            (root / "core" / "constants.py").write_text(
                '"""Shared constants."""\nMAX_ITEMS = 100\n__all__ = ["MAX_ITEMS"]\n',
                encoding="utf-8",
            )
            (root / "core" / "hostile_doc.py").write_text(
                '"""====\nCopyright 2026 Example\nPipe | `tick` <!-- html --> \u202ebidi [link]"""\n'
                "def safe_fn():\n    return 1\n",
                encoding="utf-8",
            )
            (root / "core" / "pii_doc.py").write_text(
                '"""Helper located at C:\\Users\\Alice\\secret\\repo."""\n'
                "def pii_fn():\n    return 2\n",
                encoding="utf-8",
            )
            # One split file so handoff has both split & unsplit files
            (root / "big.py").write_text(
                '"""Main split module."""\n' + "".join(f"def big_{i}():\n    return {i}\n" for i in range(120)),
                encoding="utf-8",
            )

            code, out = self._run(
                "split", root, "--repo-mode", "--include-untracked", "--full-integrity",
                "--threshold-lines", "180", "--threshold-bytes", "999999",
                "--max-lines", "40", "--max-bytes", "65536", "--max-tokens", "10000",
            )
            self.assertEqual(code, 0, out)
            handoff = root / "ai-code-slices"
            unsplit_path = handoff / "01_UNSPLIT_SYMBOLS.md"
            self.assertTrue(unsplit_path.is_file())
            unsplit_text = unsplit_path.read_text(encoding="utf-8")
            self.assertIn("`core/security.py`", unsplit_text)
            self.assertIn("`core/constants.py`", unsplit_text)
            self.assertIn("`MAX_ITEMS`", unsplit_text)
            self.assertIn("Collapsed 1 empty `__init__.py`", unsplit_text)
            self.assertNotIn("C:\\Users\\Alice", unsplit_text)
            self.assertNotIn("<!--", unsplit_text)
            self.assertNotIn("\u202e", unsplit_text)

            map_text = (handoff / "00_MAP.md").read_text(encoding="utf-8")
            self.assertIn("[01_UNSPLIT_SYMBOLS.md](01_UNSPLIT_SYMBOLS.md)", map_text)
            self.assertIn("Main split module.", map_text)
            self.assertIn("Security policy & validation helpers.", map_text)
            self.assertNotIn("C:\\Users\\Alice", map_text)
            self.assertNotIn("<!--", map_text)
            self.assertEqual(self._run("verify", handoff)[0], 0)

            # Truncation order test on render_v2_2_unsplit_symbols: drops <100L before >=100L with budget_skipped tombstones
            trunc_root = base / "trunc_repo"
            trunc_root.mkdir()
            (trunc_root / "large_keep.py").write_text(
                "".join(f"def keep_fn_{i}():\n    return {i}\n" for i in range(60)),
                encoding="utf-8",
            )
            (trunc_root / "small_drop.py").write_text(
                "".join(f"def drop_fn_{i}():\n    return {i}\n" for i in range(25)),
                encoding="utf-8",
            )
            recs = [
                {"canonical_path": "large_keep.py", "split": False, "line_count": 120, "byte_size": (trunc_root / "large_keep.py").stat().st_size},
                {"canonical_path": "small_drop.py", "split": False, "line_count": 50, "byte_size": (trunc_root / "small_drop.py").stat().st_size},
            ]
            # Pick a tight byte cap that forces small_drop.py to collapse while keeping large_keep.py details
            full_bytes, _, _ = repo_handoff.render_v2_2_unsplit_symbols(recs, trunc_root, engine)
            self.assertIsNotNone(full_bytes)
            tight_cap = len(full_bytes) - 200
            tight_bytes, was_trunc, _ = repo_handoff.render_v2_2_unsplit_symbols(
                recs, trunc_root, engine, max_bytes=tight_cap,
            )
            self.assertTrue(was_trunc)
            self.assertLessEqual(len(tight_bytes), tight_cap)
            tight_text = tight_bytes.decode("utf-8")
            self.assertIn("`small_drop.py` (50L) `[budget_skipped]`", tight_text)
            self.assertIn("`keep_fn_0`", tight_text)

            # Zero qualifying unsplit Python files omits 01_UNSPLIT_SYMBOLS.md and its 00_MAP.md link
            no_py_repo = self._make_repo(base / "no_py_repo")
            (no_py_repo / "notes.txt").write_text("hello\n", encoding="utf-8")
            c_np, o_np = self._run("split", no_py_repo, "--repo-mode", "--include-untracked")
            self.assertEqual(c_np, 0, o_np)
            self.assertFalse((no_py_repo / "ai-code-slices" / "01_UNSPLIT_SYMBOLS.md").exists())
            self.assertNotIn("01_UNSPLIT_SYMBOLS.md", (no_py_repo / "ai-code-slices" / "00_MAP.md").read_text(encoding="utf-8"))

    def test_v2_2_group_c_freshness_short_sha_and_git_diff_self_check(self) -> None:
        """Issue #67 Gate 4: Source Base HEAD, Generated on ref, 8-hex + 12-hex SHA-256, double-quoted git diff, EOL note."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            # Non-Git repo: git diff command must be omitted
            non_git = base / "non_git"
            non_git.mkdir()
            (non_git / "app.py").write_text("def f():\n    return 1\n" * 20, encoding="utf-8")
            c_ng, o_ng = self._run(
                "split", non_git, "--repo-mode", "--manual-repo-root", "--include-untracked",
                "--threshold-lines", "5", "--threshold-bytes", "5", "--max-lines", "10",
            )
            self.assertEqual(c_ng, 0, o_ng)
            ng_map = (non_git / "ai-code-slices" / "00_MAP.md").read_text(encoding="utf-8")
            self.assertEqual("# AI Code Slices Map", ng_map.splitlines()[0])
            self.assertIn("**Source Base HEAD:**", ng_map)
            self.assertIn("**Generated on ref:**", ng_map)
            self.assertIn("-path:ai-code-slices", ng_map)
            self.assertNotIn("git diff --name-only", ng_map)

            # Real Git repo (clean): double-quoted Windows/POSIX-safe git diff command emitted
            if shutil.which("git") is not None:
                git_repo = self._make_repo(base / "git_repo")
                (git_repo / "app.py").write_text("def g():\n    return 2\n" * 20, encoding="utf-8")
                self._commit_git_files(git_repo, ("app.py",))
                c_g, o_g = self._run(
                    "split", git_repo, "--repo-mode",
                    "--threshold-lines", "5", "--threshold-bytes", "5", "--max-lines", "10",
                )
                self.assertEqual(c_g, 0, o_g)
                g_map = (git_repo / "ai-code-slices" / "00_MAP.md").read_text(encoding="utf-8")
                self.assertIn('git diff --name-only ', g_map)
                self.assertIn('":(exclude)ai-code-slices"', g_map)
                self.assertIn('SHA-256 (LF)', g_map)
                self.assertRegex(g_map, r"\| `[0-9a-f]{8}` \|")
                self.assertIn('":(exclude)AI_CODE_SLICES.md"', g_map)
                self.assertRegex(g_map, r"\| `[0-9a-f]{8}` \|")
                g_idx_line1 = (git_repo / "ai-code-slices" / "app" / "index.md").read_text(encoding="utf-8").splitlines()[0]
                self.assertRegex(g_idx_line1, r"sha256-lf:[0-9a-f]{12}")


if __name__ == "__main__":
    unittest.main()
