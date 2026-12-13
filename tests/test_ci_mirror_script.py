"""Bare-remote safety and contract tests for the reusable publisher."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from riri_splitter import engine

SCRIPT = ROOT / ".github/scripts/publish_ai_slices.py"
SPEC = importlib.util.spec_from_file_location("publish_ai_slices", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
publish_ai_slices = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = publish_ai_slices
SPEC.loader.exec_module(publish_ai_slices)


class BareRemotePublisherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="riri-mirror-tests-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.repo = self.base / "caller"
        self.bare = self.base / "origin.git"
        self.git_env = {
            key: value for key, value in os.environ.items() if not key.startswith("GIT_")
        }
        self.git_env["GIT_CONFIG_NOSYSTEM"] = "1"
        self.git_env["PYTHONUTF8"] = "1"
        self.messages: list[str] = []
        self.cli_code = 0
        self.cli_log_override: str | None = None
        self.event_mutator = None
        self.remote_ls_error = False
        self.ignore_check_override: set[str] | None = None
        self.race_ref: str | None = None
        self.race_sha: str | None = None
        self.remote_calls: list[tuple[list[str], dict[str, str]]] = []
        self.cli_argv: list[str] | None = None
        self.cli_kwargs: dict[str, Any] | None = None
        self.source_sha = ""

        self.git("init", "--bare", "--initial-branch=main", str(self.bare), cwd=self.base)
        self.git("--git-dir", str(self.bare), "config", "gc.auto", "0", cwd=self.base)
        self.git("--git-dir", str(self.bare), "config", "maintenance.auto", "false", cwd=self.base)
        self.git("init", "--initial-branch=main", str(self.repo), cwd=self.base)
        self.git("config", "user.name", "Mirror Test", cwd=self.repo)
        self.git("config", "user.email", "mirror@example.invalid", cwd=self.repo)
        self.git("config", "core.autocrlf", "false", cwd=self.repo)
        self.git("config", "gc.auto", "0", cwd=self.repo)
        self.git("config", "maintenance.auto", "false", cwd=self.repo)
        (self.repo / "README.md").write_text("# Caller\n", encoding="utf-8")
        (self.repo / "AGENTS.md").write_text("# Agent notes\n", encoding="utf-8")
        (self.repo / "app.py").write_text("print('caller')\n", encoding="utf-8")
        self.git("add", "--all", cwd=self.repo)
        self.git("commit", "-m", "source one", cwd=self.repo)
        self.source_sha = self.git_text("rev-parse", "HEAD", cwd=self.repo)
        self.git("remote", "add", "origin", str(self.bare), cwd=self.repo)
        self.git("push", "origin", "HEAD:refs/heads/main", cwd=self.repo)

        self.riri_source = self.base / "riri-source"
        (self.riri_source / "src").mkdir(parents=True)
        self.env = {
            **self.git_env,
            "GITHUB_TOKEN": "test-token-88",
            "GITHUB_ACTIONS": "true",
            "GITHUB_WORKSPACE": str(self.repo),
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_EVENT_NAME": "push",
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_SHA": self.source_sha,
            "GITHUB_REPOSITORY": "ImaterialC/Riri-the-splitter",
            "DEFAULT_BRANCH": "main",
            "WORKFLOW_REPOSITORY": "ImaterialC/Riri-the-splitter",
            "WORKFLOW_SHA": "a" * 40,
            "RIRI_SOURCE": str(self.riri_source),
            "INPUT_MODE": "publish",
            "INPUT_INJECT_DOC_BANNER": "off",
            "INPUT_IGNORE_PATTERNS": "docs\r\nbackups\r\n",
        }

    def git(
        self,
        *args: str,
        cwd: Path,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        argv = ["git", *args]
        result = subprocess.run(
            argv,
            cwd=str(cwd),
            env=env or self.git_env,
            capture_output=True,
            text=False,
            shell=False,
        )
        if result.returncode:
            self.fail(
                f"git command failed: {argv!r}\n"
                f"stdout={result.stdout.decode(errors='replace')}\n"
                f"stderr={result.stderr.decode(errors='replace')}"
            )
        return result

    def git_text(self, *args: str, cwd: Path | None = None) -> str:
        return self.git(*args, cwd=cwd or self.repo).stdout.decode().strip()

    def _fake_runner(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        cwd = Path(kwargs["cwd"])
        if argv[:3] == [sys.executable, "-m", "riri_splitter.cli"]:
            self.cli_argv = list(argv)
            self.cli_kwargs = dict(kwargs)
        if argv[:2] == ["git", "ls-remote"] or argv[:2] == ["git", "fetch"] or argv[:2] == ["git", "push"]:
            self.remote_calls.append((list(argv), dict(kwargs["env"])))
        if argv[:3] == ["git", "ls-remote", "origin"] and self.remote_ls_error:
            return subprocess.CompletedProcess(argv, 128, b"", b"simulated transport failure")
        if argv[:2] == ["git", "check-ignore"] and self.ignore_check_override is not None:
            target = argv[-1]
            if target in self.ignore_check_override:
                return subprocess.CompletedProcess(argv, 0, b"", b"")
            return subprocess.CompletedProcess(argv, 1, b"", b"")
        if argv[:2] == ["git", "push"] and self.race_ref and self.race_sha:
            self.git(
                "--git-dir", str(self.bare), "update-ref", self.race_ref, self.race_sha,
                cwd=self.base,
            )
            self.race_ref = None
        if "riri_splitter.cli" in argv:
            if self.cli_code:
                return subprocess.CompletedProcess(argv, self.cli_code, b"", b"manual audit banner found")
            if self.cli_log_override is not None:
                return subprocess.CompletedProcess(argv, 0, self.cli_log_override.encode(), b"")
            handoff = cwd / "ai-code-slices"
            (handoff / "sample").mkdir(parents=True)
            (handoff / "00_MAP.md").write_text("# Map\n", encoding="utf-8")
            (handoff / "sample" / "index.md").write_text("# Index\n", encoding="utf-8")
            (handoff / "sample" / "01_L1-1.py.txt").write_bytes(b"print('slice')\n")
            banner = kwargs["env"].get("INPUT_INJECT_DOC_BANNER", "off")
            if banner == "off":
                (cwd / "AI_CODE_SLICES.md").write_text("# Pointer\n", encoding="utf-8")
                injected: list[str] = []
                pointer: str | None = "AI_CODE_SLICES.md"
            else:
                injected = []
                if banner in {"both", "readme"}:
                    injected.append("README.md")
                    (cwd / "README.md").write_text("<!-- Riri banner -->\n# Caller\n", encoding="utf-8")
                if banner in {"both", "agents"}:
                    injected.append("AGENTS.md")
                    (cwd / "AGENTS.md").write_text("<!-- Riri banner -->\n# Agent notes\n", encoding="utf-8")
                pointer = None
            event = {
                "handoff_root": str(handoff.resolve()),
                "handoff_rel": "ai-code-slices",
                "injected_docs": injected,
                "layout_version": 4,
                "pointer_rel": pointer,
                "schema_version": 2,
                "stripped_docs": [],
            }
            if self.event_mutator is not None:
                event = self.event_mutator(event)
            line = "[2026-12-11 00:00:00] [REPO] RepoHandoffPublished: " + json.dumps(
                event, separators=(",", ":")
            )
            return subprocess.CompletedProcess(argv, 0, (line + "\n").encode(), b"")
        return subprocess.run(**kwargs, args=argv)

    def reset_to_source(self, sha: str | None = None) -> str:
        self.source_sha = sha or self.source_sha
        handoff = self.repo / "ai-code-slices"
        if handoff.exists():
            shutil.rmtree(handoff)
        pointer = self.repo / "AI_CODE_SLICES.md"
        if pointer.exists():
            pointer.unlink()
        self.git("checkout", "--", "README.md", "AGENTS.md", cwd=self.repo)
        self.git("checkout", "-B", "main", self.source_sha, cwd=self.repo)
        self.env["GITHUB_SHA"] = self.source_sha
        return self.source_sha

    def run_publish(self, **changes: str) -> publish_ai_slices.PublishResult:
        self.reset_to_source()
        self.env.update(
            {
                "GITHUB_EVENT_NAME": "push",
                "GITHUB_REF": "refs/heads/main",
                "DEFAULT_BRANCH": "main",
                "WORKFLOW_REPOSITORY": "ImaterialC/Riri-the-splitter",
                "WORKFLOW_SHA": "a" * 40,
                "INPUT_MODE": "publish",
                "INPUT_PR_NUMBER": "",
                "INPUT_INJECT_DOC_BANNER": "off",
                "INPUT_IGNORE_PATTERNS": "docs\nbackups",
            }
        )
        self.env.update(changes)
        self.env["GITHUB_TOKEN"] = "test-token-88"
        self.messages = []
        return publish_ai_slices.run_workflow(self.env, runner=self._fake_runner, output=self.messages.append)

    def run_teardown(self, **changes: str) -> publish_ai_slices.PublishResult:
        self.reset_to_source()
        self.env.update({
            "INPUT_MODE": "teardown",
            "INPUT_PR_NUMBER": "",
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_REF": "refs/heads/main",
            "DEFAULT_BRANCH": "main",
            **changes,
        })
        self.env["GITHUB_TOKEN"] = "test-token-88"
        self.messages = []
        return publish_ai_slices.run_workflow(self.env, runner=self._fake_runner, output=self.messages.append)

    def validated_config(self, **changes: str) -> publish_ai_slices.PublishConfig:
        env = dict(self.env)
        env.update(changes)
        return publish_ai_slices.Publisher(env, "test-token-88", runner=self._fake_runner)._validate_inputs()

    def push_source_commit(self, path: str = "app.py", content: str = "print('two')\n") -> str:
        self.reset_to_source()
        (self.repo / path).write_text(content, encoding="utf-8")
        self.git("add", "--", path, cwd=self.repo)
        self.git("commit", "-m", "source update", cwd=self.repo)
        sha = self.git_text("rev-parse", "HEAD")
        self.git("push", "origin", "HEAD:refs/heads/main", cwd=self.repo)
        self.source_sha = sha
        self.env["GITHUB_SHA"] = sha
        return sha

    def remote_sha(self, branch: str = "ai-slices") -> str:
        result = self.git("--git-dir", str(self.bare), "rev-parse", f"refs/heads/{branch}", cwd=self.base)
        return result.stdout.decode().strip()

    def make_unowned_mirror(self, message: list[str]) -> str:
        self.reset_to_source()
        self.git("-c", "user.name=Mirror Test", "-c", "user.email=mirror@example.invalid", "commit", "--allow-empty", *message, cwd=self.repo)
        sha = self.git_text("rev-parse", "HEAD")
        self.git("push", "--force", "origin", f"{sha}:refs/heads/ai-slices", cwd=self.repo)
        self.reset_to_source()
        return sha

    def test_first_publish_uses_empty_lease_and_creates_owned_one_parent_commit(self) -> None:
        result = self.run_publish()
        self.assertEqual(result.action_taken, "published")
        self.assertEqual(result.source_sha, self.source_sha)
        self.assertEqual(self.remote_sha(), result.mirror_sha)
        raw = self.git_text("--git-dir", str(self.bare), "cat-file", "-p", result.mirror_sha, cwd=self.base)
        self.assertIn(f"parent {self.source_sha}", raw)
        self.assertIn("Source-Base-HEAD: " + self.source_sha, raw)
        self.assertIn("Riri-Mirror-Branch: true", raw)
        self.assertNotIn("Riri-Mirror-PR:", raw)
        self.assertEqual(result.target_branch, "ai-slices")
        self.assertIn("::add-mask::" + base64.b64encode(b"x-access-token:test-token-88").decode(), "\n".join(self.messages))

    def test_engine_budget_defaults_match_publisher_effective_defaults(self) -> None:
        config = self.validated_config()
        self.assertEqual(
            (
                config.resolved_max_lines,
                config.resolved_max_bytes,
                config.resolved_max_tokens,
                config.resolved_threshold_lines,
                config.resolved_threshold_bytes,
                int(config.resolved_max_file_mb),
            ),
            (
                engine.DEFAULT_MAX_LINES,
                engine.DEFAULT_MAX_BYTES,
                engine.DEFAULT_MAX_TOKENS,
                engine.DEFAULT_THRESHOLD_LINES,
                engine.DEFAULT_THRESHOLD_BYTES,
                engine.DEFAULT_MAX_FILE_MB,
            ),
        )
        payload = {
            "v": 2,
            "handoff_dir": "ai-code-slices",
            "target_branch": "ai-slices",
            "default_branch": "main",
            "inject_doc_banner": "off",
            "ignore_patterns": ["backups", "docs"],
            "cli_flags": publish_ai_slices.CLI_FLAGS,
            "budgets": {
                "max_lines": 600,
                "max_bytes": 65536,
                "max_tokens": 9000,
                "threshold_lines": 300,
                "threshold_bytes": 32768,
                "max_file_mb": "128",
            },
        }
        canonical = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        expected_hash = "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        self.assertEqual(publish_ai_slices.config_hash(config), expected_hash)

    def test_omitted_budgets_keep_legacy_argv_and_hash_like_explicit_defaults(self) -> None:
        omitted = self.validated_config()
        explicit = self.validated_config(
            INPUT_MAX_LINES="600",
            INPUT_MAX_BYTES="65536",
            INPUT_MAX_TOKENS="9000",
            INPUT_THRESHOLD_LINES="300",
            INPUT_THRESHOLD_BYTES="32768",
            INPUT_MAX_FILE_MB="128.00",
        )
        self.assertEqual(publish_ai_slices.config_hash(omitted), publish_ai_slices.config_hash(explicit))
        self.assertTrue(all(getattr(omitted, name) is None for name in (
            "max_lines", "max_bytes", "max_tokens", "threshold_lines", "threshold_bytes", "max_file_mb"
        )))
        self.run_publish()
        assert self.cli_argv is not None
        self.assertFalse(any(arg.startswith((
            "--max-lines=", "--max-bytes=", "--max-tokens=", "--threshold-lines=",
            "--threshold-bytes=", "--max-file-mb="
        )) for arg in self.cli_argv))
        self.assertNotIn("--inject-doc-banner", self.cli_argv)
        self.assertFalse(self.cli_kwargs["shell"])

    def test_each_budget_changes_hash_and_republishes(self) -> None:
        self.run_publish()
        for env_name, value in (
            ("INPUT_MAX_LINES", "601"),
            ("INPUT_MAX_BYTES", "65537"),
            ("INPUT_MAX_TOKENS", "9001"),
            ("INPUT_THRESHOLD_LINES", "301"),
            ("INPUT_THRESHOLD_BYTES", "32769"),
            ("INPUT_MAX_FILE_MB", "128.5"),
        ):
            with self.subTest(input=env_name):
                before = publish_ai_slices.config_hash(self.validated_config())
                changed = self.validated_config(**{env_name: value})
                self.assertNotEqual(before, publish_ai_slices.config_hash(changed))
                result = self.run_publish(**{env_name: value})
                self.assertEqual(result.action_taken, "published")

    def test_max_file_decimal_canonicalization_skips_equivalent_republish(self) -> None:
        first = self.run_publish(INPUT_MAX_FILE_MB="128")
        second = self.run_publish(INPUT_MAX_FILE_MB="128.0")
        self.assertEqual(second.action_taken, "skipped_up_to_date")
        self.assertEqual(second.mirror_sha, first.mirror_sha)
        self.assertEqual(
            publish_ai_slices.config_hash(self.validated_config(INPUT_MAX_FILE_MB="128")),
            publish_ai_slices.config_hash(self.validated_config(INPUT_MAX_FILE_MB="128.00")),
        )

    def test_v1_config_hash_is_republished_once_then_skipped(self) -> None:
        first_v2 = self.run_publish()
        legacy_payload = {
            "v": 1,
            "handoff_dir": publish_ai_slices.HANDOFF_DIR,
            "target_branch": publish_ai_slices.TARGET_BRANCH,
            "default_branch": "main",
            "inject_doc_banner": "off",
            "ignore_patterns": ["backups", "docs"],
            "cli_flags": publish_ai_slices.CLI_FLAGS,
        }
        canonical = json.dumps(legacy_payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        legacy_hash = "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        message = self.git_text(
            "--git-dir", str(self.bare), "show", "-s", "--format=%B", first_v2.mirror_sha, cwd=self.base
        )
        message = re.sub(r"(?m)^Riri-Config-Hash: .*$", f"Riri-Config-Hash: {legacy_hash}", message)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", delete=False) as stream:
            stream.write(message)
            message_path = Path(stream.name)
        try:
            self.git("fetch", "origin", "refs/heads/ai-slices", cwd=self.repo)
            self.git("checkout", "-B", "legacy-mirror", "FETCH_HEAD", cwd=self.repo)
            self.git("commit", "--amend", "-F", str(message_path), cwd=self.repo)
            self.git("push", "--force", "origin", "HEAD:refs/heads/ai-slices", cwd=self.repo)
            legacy_sha = self.git_text("rev-parse", "HEAD", cwd=self.repo)
        finally:
            message_path.unlink(missing_ok=True)

        upgraded = self.run_publish()
        self.assertEqual(upgraded.action_taken, "published")
        self.assertNotEqual(upgraded.mirror_sha, legacy_sha)
        stable = self.run_publish()
        self.assertEqual(stable.action_taken, "skipped_up_to_date")

    def test_budget_validation_boundaries_and_adversarial_values(self) -> None:
        integer_cases = (
            ("INPUT_MAX_LINES", "50", "50000", "49", "50001"),
            ("INPUT_MAX_BYTES", "4096", "10485760", "4095", "10485761"),
            ("INPUT_MAX_TOKENS", "500", "500000", "499", "500001"),
            ("INPUT_THRESHOLD_LINES", "1", "50000", "0", "50001"),
            ("INPUT_THRESHOLD_BYTES", "1024", "10485760", "1023", "10485761"),
        )
        for env_name, minimum, maximum, below, above in integer_cases:
            with self.subTest(input=env_name):
                self.validated_config(**{env_name: minimum})
                self.validated_config(**{env_name: maximum})
                for invalid in (below, above, "   ", "\t", " 600 ", "+600", "-1", "0600", "600.5", "1e3", "0x258", "1_000"):
                    with self.subTest(value=invalid):
                        with self.assertRaises(publish_ai_slices.PublisherError):
                            self.validated_config(**{env_name: invalid})
        with self.assertRaises(publish_ai_slices.PublisherError):
            self.validated_config(INPUT_MAX_LINES="9" * 5000)

        self.assertEqual(self.validated_config(INPUT_MAX_FILE_MB="0.000001").max_file_mb, "0.000001")
        self.assertEqual(self.validated_config(INPUT_MAX_FILE_MB="256").max_file_mb, "256")
        self.assertEqual(self.validated_config(INPUT_MAX_FILE_MB="128.50").max_file_mb, "128.5")
        for invalid in (
            "0", "0.0", "0.0000001", "256.01", "1e-7", "1e2", "+128", "-1",
            "0128", ".5", "128.", "NaN", "Infinity", "   ", " 128 ",
        ):
            with self.subTest(max_file_mb=invalid):
                with self.assertRaises(publish_ai_slices.PublisherError):
                    self.validated_config(INPUT_MAX_FILE_MB=invalid)

    def test_cli_uses_flag_equals_values_and_forbidden_flags_are_rejected(self) -> None:
        self.run_publish(
            INPUT_INJECT_DOC_BANNER="both",
            INPUT_MAX_LINES="601",
            INPUT_MAX_BYTES="65537",
            INPUT_MAX_TOKENS="9001",
            INPUT_THRESHOLD_LINES="301",
            INPUT_THRESHOLD_BYTES="32769",
            INPUT_MAX_FILE_MB="128.50",
        )
        assert self.cli_argv is not None
        self.assertIn("--inject-doc-banner=both", self.cli_argv)
        self.assertIn("--max-lines=601", self.cli_argv)
        self.assertIn("--max-bytes=65537", self.cli_argv)
        self.assertIn("--max-tokens=9001", self.cli_argv)
        self.assertIn("--threshold-lines=301", self.cli_argv)
        self.assertIn("--threshold-bytes=32769", self.cli_argv)
        self.assertIn("--max-file-mb=128.5", self.cli_argv)
        self.assertIn("--yes", self.cli_argv)
        self.assertFalse(any(arg in publish_ai_slices.FORBIDDEN_RIRI_FLAGS or any(
            arg.startswith(flag + "=") for flag in publish_ai_slices.FORBIDDEN_RIRI_FLAGS
        ) for arg in self.cli_argv))
        for flag in sorted(publish_ai_slices.FORBIDDEN_RIRI_FLAGS):
            for argument in (flag, flag + "=value"):
                with self.subTest(argument=argument):
                    with self.assertRaises(publish_ai_slices.PublisherError):
                        publish_ai_slices._assert_safe_riri_argv(["riri", argument])

    def test_owned_republish_idempotent_skip_and_config_change(self) -> None:
        first = self.run_publish()
        second = self.run_publish()
        self.assertEqual(second.action_taken, "skipped_up_to_date")
        self.assertEqual(second.mirror_sha, first.mirror_sha)
        self.assertTrue(publish_ai_slices.Publisher(self.env, "test-token-88", runner=self._fake_runner)._single_parent_is(first.mirror_sha, self.source_sha))
        changed = self.run_publish(INPUT_IGNORE_PATTERNS="docs\nbackups\nextra")
        self.assertEqual(changed.action_taken, "published")
        self.assertNotEqual(changed.mirror_sha, first.mirror_sha)

    def test_owned_republish_after_source_update(self) -> None:
        self.run_publish()
        source = self.push_source_commit()
        result = self.run_publish()
        self.assertEqual(result.action_taken, "published")
        self.assertEqual(result.source_sha, source)

    def test_stale_run_rewind_is_skipped(self) -> None:
        old = self.source_sha
        new = self.push_source_commit()
        self.run_publish()
        self.source_sha = old
        self.env["GITHUB_SHA"] = old
        result = self.run_publish(GITHUB_SHA=old)
        self.assertEqual(self.env["GITHUB_SHA"], old)
        self.assertNotEqual(old, new)
        self.assertEqual(result.action_taken, "skipped_stale_run")

    def test_unowned_branch_and_spoofed_body_trailer_are_refused(self) -> None:
        for message in (["-m", "unowned commit"], ["-m", "subject", "-m", "Riri-Mirror-Branch: true", "-m", "not a trailer"]):
            with self.subTest(message=message):
                self.make_unowned_mirror(message)
                with self.assertRaises(publish_ai_slices.PublisherError):
                    self.run_publish()
                self.git("--git-dir", str(self.bare), "update-ref", "-d", "refs/heads/ai-slices", cwd=self.base)

    def test_duplicate_and_conflicting_ownership_trailers_are_refused(self) -> None:
        for first, second in (("true", "true"), ("true", "false")):
            with self.subTest(duplicate_values=(first, second)):
                self.make_unowned_mirror([
                    "-m", "subject", "-m",
                    f"Riri-Mirror-Branch: {first}\nRiri-Mirror-Branch: {second}",
                ])
                with self.assertRaises(publish_ai_slices.PublisherError):
                    self.run_publish()
                if self.has_remote_ref():
                    self.git("--git-dir", str(self.bare), "update-ref", "-d", "refs/heads/ai-slices", cwd=self.base)

    def test_publish_lease_race_is_rejected(self) -> None:
        self.run_publish()
        new_source = self.push_source_commit()
        self.race_ref = "refs/heads/ai-slices"
        self.race_sha = new_source
        with self.assertRaisesRegex(publish_ai_slices.PublisherError, "Command failed"):
            self.run_publish()

    def test_teardown_lease_race_is_rejected(self) -> None:
        self.run_publish()
        self.race_ref = "refs/heads/ai-slices"
        self.race_sha = self.source_sha
        with self.assertRaisesRegex(publish_ai_slices.PublisherError, "Command failed"):
            self.run_teardown()

    def test_remote_transport_failure_is_not_treated_as_branch_absence(self) -> None:
        self.remote_ls_error = True
        with self.assertRaisesRegex(publish_ai_slices.PublisherError, "simulated transport failure"):
            self.run_publish()

    def test_txt_gitignore_completeness_gate_detects_silently_skipped_slice(self) -> None:
        (self.repo / ".gitignore").write_text("*.txt\n", encoding="utf-8")
        self.git("add", ".gitignore", cwd=self.repo)
        self.git("commit", "-m", "ignore txt", cwd=self.repo)
        self.source_sha = self.git_text("rev-parse", "HEAD")
        self.git("push", "origin", "HEAD:refs/heads/main", cwd=self.repo)
        self.env["GITHUB_SHA"] = self.source_sha
        self.ignore_check_override = set()
        with self.assertRaisesRegex(publish_ai_slices.PublisherError, "exactly match regular files"):
            self.run_publish()

    def test_five_target_ignore_preflight(self) -> None:
        targets = {
            "ai-code-slices",
            "ai-code-slices/00_MAP.md",
            "ai-code-slices/_probe/index.md",
            "ai-code-slices/_probe/01_L1-1.py.txt",
            "AI_CODE_SLICES.md",
        }
        for target in sorted(targets):
            with self.subTest(target=target):
                self.ignore_check_override = {target}
                self.env["INPUT_INJECT_DOC_BANNER"] = "off"
                with self.assertRaisesRegex(publish_ai_slices.PublisherError, "Git ignores"):
                    self.run_publish()
                self.ignore_check_override = None
                # Remove a mirror created by any preceding subtest if applicable.
                if self.has_remote_ref():
                    self.git("--git-dir", str(self.bare), "update-ref", "-d", "refs/heads/ai-slices", cwd=self.base, env=self.git_env)

    def has_remote_ref(self, branch: str = "ai-slices") -> bool:
        result = subprocess.run(
            [
                "git", "--git-dir", str(self.bare), "show-ref", "--verify", "--quiet",
                f"refs/heads/{branch}",
            ],
            cwd=str(self.base), env=self.git_env, capture_output=True,
        )
        return result.returncode == 0

    def run_pr_event(
        self,
        action: str = "opened",
        *,
        pr_number: str = "32",
        head_sha: str | None = None,
        head_ref: str = "feature/change",
        head_repo: str = "ImaterialC/Riri-the-splitter",
        update_live: bool = True,
        **changes: str,
    ) -> publish_ai_slices.PublishResult:
        selected_head_sha = head_sha or self.source_sha
        checkout_sha = self.source_sha if action == "closed" else selected_head_sha
        self.reset_to_source(checkout_sha)
        if update_live and action != "closed" and re.fullmatch(r"[0-9]+", pr_number):
            self.git(
                "--git-dir", str(self.bare), "update-ref",
                f"refs/pull/{pr_number}/head", selected_head_sha, cwd=self.base,
            )
        self.env.update({
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_REF": f"refs/pull/{pr_number}/merge",
            "GITHUB_REPOSITORY": "ImaterialC/Riri-the-splitter",
            "PR_NUMBER": pr_number,
            "PR_ACTION": action,
            "PR_HEAD_SHA": selected_head_sha,
            "PR_HEAD_REF": head_ref,
            "PR_HEAD_REPO": head_repo,
            "INPUT_PR_NUMBER": "",
            "INPUT_MODE": "publish",
            "INPUT_INJECT_DOC_BANNER": "off",
            "INPUT_IGNORE_PATTERNS": "docs\nbackups",
        })
        self.env.update(changes)
        self.env["GITHUB_TOKEN"] = "test-token-88"
        self.messages = []
        return publish_ai_slices.run_workflow(
            self.env, runner=self._fake_runner, output=self.messages.append
        )

    def rewrite_mirror_message(self, branch: str, transform) -> None:
        mirror = self.remote_sha(branch)
        self.git("checkout", "-B", "tamper-mirror", mirror, cwd=self.repo)
        message = self.git_text("show", "-s", "--format=%B", "HEAD")
        rewritten = transform(message)
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="\n", delete=False
        ) as stream:
            stream.write(rewritten)
            message_path = Path(stream.name)
        try:
            self.git("commit", "--amend", "--cleanup=verbatim", "-F", str(message_path), cwd=self.repo)
            self.git("push", "--force", "origin", f"HEAD:refs/heads/{branch}", cwd=self.repo)
        finally:
            message_path.unlink(missing_ok=True)
        self.reset_to_source()

    def test_root_pointer_is_staged_when_banner_injection_is_off(self) -> None:
        result = self.run_publish()
        pointer = self.git("--git-dir", str(self.bare), "show", f"{result.mirror_sha}:AI_CODE_SLICES.md", cwd=self.base)
        self.assertIn(b"# Pointer", pointer.stdout)

    def test_injected_and_stripped_docs_must_be_allowlisted(self) -> None:
        for field in ("injected_docs", "stripped_docs"):
            with self.subTest(field=field):
                self.event_mutator = lambda event, name=field: {**event, name: ["../README.md"]}
                with self.assertRaisesRegex(publish_ai_slices.PublisherError, "unexpected"):
                    self.run_publish(INPUT_INJECT_DOC_BANNER="both")
                self.event_mutator = None
                if self.has_remote_ref():
                    self.git("--git-dir", str(self.bare), "update-ref", "-d", "refs/heads/ai-slices", cwd=self.base)

    def test_existing_handoff_refuses_before_running_riri(self) -> None:
        self.reset_to_source()
        (self.repo / "ai-code-slices").mkdir()
        (self.repo / "ai-code-slices" / "manual.md").write_text("manual\n", encoding="utf-8")
        self.git("add", "ai-code-slices", cwd=self.repo)
        self.git("commit", "-m", "preexisting handoff", cwd=self.repo)
        self.source_sha = self.git_text("rev-parse", "HEAD")
        self.git("push", "origin", "HEAD:refs/heads/main", cwd=self.repo)
        self.env["GITHUB_SHA"] = self.source_sha
        self.env["GITHUB_TOKEN"] = "test-token-88"
        with self.assertRaisesRegex(publish_ai_slices.PublisherError, "already exists"):
            publish_ai_slices.run_workflow(self.env, runner=self._fake_runner, output=self.messages.append)

    def test_manual_banner_exit_three_hint(self) -> None:
        self.cli_code = 3
        with self.assertRaises(publish_ai_slices.PublisherError) as ctx:
            self.run_publish(INPUT_INJECT_DOC_BANNER="both")
        self.assertIn("inject_doc_banner: off", str(ctx.exception))
        self.assertIn("manual audit banner found", str(ctx.exception))

    def test_unanchored_publication_event_line_is_rejected(self) -> None:
        self.cli_log_override = '2026-12-11 00:00:00 [REPO] RepoHandoffPublished: {"schema_version":2,"layout_version":4}\n'
        with self.assertRaisesRegex(publish_ai_slices.PublisherError, "anchored"):
            self.run_publish()

    def test_empty_and_invalid_mode_event_ref_and_workflow_pin_fail_closed(self) -> None:
        cases = (
            ({"INPUT_MODE": ""}, "mode input is empty"),
            ({"INPUT_MODE": "publish-now"}, "mode must be exactly"),
            ({"GITHUB_EVENT_NAME": "pull_request"}, "unsupported pull_request action"),
            ({"GITHUB_EVENT_NAME": "workflow_run"}, "unsupported event"),
            ({"GITHUB_REF": "refs/tags/v4.0.71"}, "non-default branch ref"),
            ({"DEFAULT_BRANCH": "-main"}, "not a safe Git branch"),
            ({"WORKFLOW_REPOSITORY": "owner/repo/extra"}, "malformed"),
            ({"WORKFLOW_SHA": "not-a-sha"}, "lowercase 40-character"),
        )
        for values, message in cases:
            with self.subTest(values=values):
                with self.assertRaisesRegex(publish_ai_slices.PublisherError, message):
                    self.run_publish(**values)

    def test_teardown_deletes_owned_branch_and_absent_teardown_is_noop(self) -> None:
        first = self.run_publish()
        deleted = self.run_teardown()
        self.assertEqual(deleted.action_taken, "deleted")
        self.assertEqual(deleted.mirror_sha, first.mirror_sha)
        self.assertFalse(self.has_remote_ref())
        absent = self.run_teardown()
        self.assertEqual(absent.action_taken, "already_absent")
        self.assertEqual(absent.mirror_sha, "")

    def test_teardown_requires_manual_dispatch_and_bypasses_gitignore(self) -> None:
        self.run_publish()
        self.reset_to_source()
        (self.repo / ".gitignore").write_text("*\n", encoding="utf-8")
        self.git("add", "-f", ".gitignore", cwd=self.repo)
        self.git("commit", "-m", "ignore everything", cwd=self.repo)
        self.source_sha = self.git_text("rev-parse", "HEAD")
        self.git("push", "origin", "HEAD:refs/heads/main", cwd=self.repo)
        self.env["GITHUB_SHA"] = self.source_sha
        self.env["GITHUB_EVENT_NAME"] = "push"
        with self.assertRaisesRegex(publish_ai_slices.PublisherError, "workflow_dispatch"):
            self.run_teardown(GITHUB_EVENT_NAME="push")
        self.env["GITHUB_EVENT_NAME"] = "workflow_dispatch"
        result = self.run_teardown(GITHUB_EVENT_NAME="workflow_dispatch")
        self.assertEqual(result.action_taken, "deleted")

    def test_pr_publish_lifecycle_is_scoped_idempotent_and_updates(self) -> None:
        default = self.run_publish()
        first = self.run_pr_event("opened")
        self.assertEqual(first.action_taken, "published")
        self.assertEqual(first.target_branch, "pr32-ai-slices")
        self.assertEqual(self.remote_sha("pr32-ai-slices"), first.mirror_sha)
        self.assertEqual(self.remote_sha("ai-slices"), default.mirror_sha)
        raw = self.git_text(
            "--git-dir", str(self.bare), "show", "-s", "--format=%B",
            first.mirror_sha, cwd=self.base,
        )
        self.assertIn(f"Source-Base-HEAD: {self.source_sha}", raw)
        self.assertIn("Riri-Mirror-Branch: true", raw)
        self.assertIn("Riri-Mirror-PR: 32", raw)
        self.assertEqual(
            self.git_text("--git-dir", str(self.bare), "show", "-s", "--format=%s",
                          first.mirror_sha, cwd=self.base),
            f"chore(pr32-ai-slices): publish Riri AI code slices for {self.source_sha[:12]}",
        )
        repeated = self.run_pr_event("synchronize")
        reopened = self.run_pr_event("reopened")
        self.assertEqual(repeated.action_taken, "skipped_up_to_date")
        self.assertEqual(reopened.action_taken, "skipped_up_to_date")
        self.assertEqual(repeated.mirror_sha, first.mirror_sha)
        self.assertEqual(reopened.target_branch, "pr32-ai-slices")
        updated_source = self.push_source_commit(content="print('PR update')\n")
        updated = self.run_pr_event("synchronize", head_sha=updated_source)
        self.assertEqual(updated.action_taken, "published")
        self.assertNotEqual(updated.mirror_sha, first.mirror_sha)
        self.assertEqual(self.remote_sha("ai-slices"), default.mirror_sha)

    def test_pr_stale_run_uses_refs_pull_head_not_default_branch(self) -> None:
        old_source = self.source_sha
        live_source = self.push_source_commit(content="print('new PR head')\n")
        current = self.run_pr_event("synchronize", head_sha=live_source)
        stale = self.run_pr_event(
            "synchronize", head_sha=old_source, update_live=False
        )
        self.assertEqual(current.action_taken, "published")
        self.assertEqual(stale.action_taken, "skipped_stale_run")
        self.assertEqual(stale.mirror_sha, current.mirror_sha)
        self.assertIn(
            "refs/pull/32/head",
            [argv[-1] for argv, _env in self.remote_calls if argv[:3] == ["git", "ls-remote", "origin"]],
        )

    def test_pr_close_teardown_works_from_main_with_global_gitignore(self) -> None:
        default = self.run_publish()
        pr32 = self.run_pr_event("opened")
        pr32_head = self.source_sha
        pr33 = self.run_pr_event("opened", pr_number="33")
        self.reset_to_source()
        (self.repo / ".gitignore").write_text("*\n", encoding="utf-8")
        self.git("add", "-f", "--", ".gitignore", cwd=self.repo)
        self.git("commit", "-m", "ignore all files", cwd=self.repo)
        ignored_source = self.git_text("rev-parse", "HEAD")
        self.git("push", "origin", "HEAD:refs/heads/main", cwd=self.repo)
        self.source_sha = ignored_source
        self.env["GITHUB_SHA"] = ignored_source
        self.assertEqual(
            self.git_text("branch", "--show-current", cwd=self.repo), "main"
        )
        deleted = self.run_pr_event(
            "closed", head_sha=pr32_head, update_live=False
        )
        self.assertEqual(deleted.action_taken, "deleted")
        self.assertFalse(self.has_remote_ref("pr32-ai-slices"))
        self.assertTrue(self.has_remote_ref("pr33-ai-slices"))
        self.assertEqual(self.remote_sha("pr33-ai-slices"), pr33.mirror_sha)
        self.assertEqual(self.remote_sha("ai-slices"), default.mirror_sha)
        self.assertEqual(pr32.target_branch, "pr32-ai-slices")
        self.assertEqual(
            self.git_text("branch", "--show-current", cwd=self.repo), "main"
        )
        self.assertEqual(self.git_text("rev-parse", "HEAD", cwd=self.repo), ignored_source)

    def test_pr_close_before_first_publish_returns_already_absent(self) -> None:
        result = self.run_pr_event("closed")
        self.assertEqual(result.action_taken, "already_absent")
        self.assertEqual(result.target_branch, "pr32-ai-slices")
        self.assertEqual(result.mirror_sha, "")
        self.assertFalse(self.has_remote_ref("pr32-ai-slices"))

    def test_manual_dispatch_tears_down_pr_mirror_but_cannot_publish_it(self) -> None:
        created = self.run_pr_event("opened")
        deleted = self.run_teardown(INPUT_PR_NUMBER="32")
        self.assertEqual(deleted.action_taken, "deleted")
        self.assertEqual(deleted.target_branch, "pr32-ai-slices")
        self.assertEqual(deleted.mirror_sha, created.mirror_sha)
        self.assertFalse(self.has_remote_ref("pr32-ai-slices"))
        with self.assertRaisesRegex(
            publish_ai_slices.PublisherError, "allowed only with mode: teardown"
        ):
            self.validated_config(
                GITHUB_EVENT_NAME="workflow_dispatch",
                GITHUB_REF="refs/heads/main",
                INPUT_MODE="publish",
                INPUT_PR_NUMBER="32",
            )

    def test_pr_fail_closed_for_forks_bad_actions_numbers_and_recursive_sources(self) -> None:
        cases = (
            ({"head_repo": "fork-owner/Riri-the-splitter"}, "fork"),
            ({"head_repo": ""}, "fork"),
            ({"PR_ACTION": "edited"}, "unsupported pull_request action"),
            ({"PR_ACTION": "labeled"}, "unsupported pull_request action"),
            ({"PR_NUMBER": "0"}, "PR_NUMBER must match"),
            ({"PR_NUMBER": "032"}, "PR_NUMBER must match"),
            ({"PR_NUMBER": "-1"}, "PR_NUMBER must match"),
            ({"PR_NUMBER": "abc"}, "PR_NUMBER must match"),
            ({"PR_NUMBER": " 32"}, "PR_NUMBER must match"),
            ({"PR_NUMBER": "+32"}, "PR_NUMBER must match"),
            ({"PR_NUMBER": "1234567890"}, "PR_NUMBER must match"),
            ({"PR_HEAD_REF": "ai-slices"}, "recursive"),
            ({"PR_HEAD_REF": "pr32-ai-slices"}, "recursive"),
            ({"PR_HEAD_REF": "feature/pr32-ai-slices"}, "recursive"),
            ({"INPUT_PR_NUMBER": "32"}, "must be empty"),
            ({"INPUT_MODE": "teardown"}, "only for the closed action"),
        )
        for changes, message in cases:
            with self.subTest(changes=changes):
                kwargs = dict(changes)
                head_ref = kwargs.pop("PR_HEAD_REF", "feature/change")
                action = kwargs.pop("PR_ACTION", "opened")
                pr_number = kwargs.pop("PR_NUMBER", "32")
                head_repo = kwargs.pop("head_repo", "ImaterialC/Riri-the-splitter")
                with self.assertRaisesRegex(publish_ai_slices.PublisherError, message):
                    self.run_pr_event(
                        action, pr_number=pr_number, head_ref=head_ref,
                        head_repo=head_repo, **kwargs,
                    )
        with self.assertRaisesRegex(publish_ai_slices.PublisherError, "INPUT_PR_NUMBER"):
            self.run_publish(INPUT_PR_NUMBER="32")
        with self.assertRaisesRegex(publish_ai_slices.PublisherError, "INPUT_PR_NUMBER"):
            self.run_publish(INPUT_PR_NUMBER=" 32")

    def test_scope_bound_ownership_rejects_wrong_missing_and_cross_scope_pr_trailers(self) -> None:
        self.run_pr_event("opened")
        self.rewrite_mirror_message(
            "pr32-ai-slices",
            lambda message: re.sub(
                r"(?m)^Riri-Mirror-PR: 32$", "Riri-Mirror-PR: 31", message
            ),
        )
        with self.assertRaisesRegex(publish_ai_slices.PublisherError, "expected exactly"):
            self.run_pr_event("synchronize")
        with self.assertRaisesRegex(publish_ai_slices.PublisherError, "expected exactly"):
            self.run_pr_event("closed")

        # A PR mirror copied from the default branch is missing the required PR trailer.
        self.git("--git-dir", str(self.bare), "update-ref", "-d",
                 "refs/heads/pr32-ai-slices", cwd=self.base)
        self.run_publish()
        default_sha = self.remote_sha("ai-slices")
        self.git(
            "push", "--force", "origin",
            f"{default_sha}:refs/heads/pr32-ai-slices", cwd=self.repo,
        )
        with self.assertRaisesRegex(publish_ai_slices.PublisherError, "expected exactly"):
            self.run_pr_event("closed")

        # The default mirror must reject an otherwise-owned commit with a PR trailer.
        self.rewrite_mirror_message(
            "ai-slices",
            lambda message: message.rstrip() + "\nRiri-Mirror-PR: 32\n",
        )
        with self.assertRaisesRegex(publish_ai_slices.PublisherError, "PR-scoped"):
            self.run_publish()

    def test_pr_publish_and_teardown_lease_races_are_rejected(self) -> None:
        self.run_pr_event("opened")
        original_mirror = self.remote_sha("pr32-ai-slices")
        self.race_ref = "refs/heads/pr32-ai-slices"
        self.race_sha = self.source_sha
        with self.assertRaisesRegex(publish_ai_slices.PublisherError, "Command failed"):
            self.run_pr_event(
                "synchronize", INPUT_IGNORE_PATTERNS="docs\nbackups\nchanged"
            )
        self.git(
            "--git-dir", str(self.bare), "update-ref",
            "refs/heads/pr32-ai-slices", original_mirror, cwd=self.base,
        )
        self.race_ref = "refs/heads/pr32-ai-slices"
        self.race_sha = self.source_sha
        with self.assertRaisesRegex(publish_ai_slices.PublisherError, "Command failed"):
            self.run_pr_event("closed")

    def test_ignore_pattern_normalization_warnings_and_rejections(self) -> None:
        warnings: list[str] = []
        self.assertEqual(
            publish_ai_slices.parse_ignore_patterns(" docs \r\n\rbackups\nfoo,bar\r", warnings.append),
            ["docs", "backups", "foo,bar"],
        )
        self.assertEqual(len(warnings), 1)
        for invalid in ("-option", "!negation", "bad\x00pattern", "x\x7f", "\tpattern"):
            with self.subTest(invalid=repr(invalid)):
                with self.assertRaises(publish_ai_slices.PublisherError):
                    publish_ai_slices.parse_ignore_patterns(invalid)
        with self.assertRaisesRegex(publish_ai_slices.PublisherError, "at most"):
            publish_ai_slices.parse_ignore_patterns("\n".join(f"p{i}" for i in range(129)))
        with self.assertRaisesRegex(publish_ai_slices.PublisherError, "512 characters"):
            publish_ai_slices.parse_ignore_patterns("x" * 513)

    def test_transient_auth_env_scrubs_tokens_config_and_never_puts_token_in_argv(self) -> None:
        source = {
            "GITHUB_TOKEN": "secret-token",
            "GH_TOKEN": "other-token",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_VALUE_0": "leaked",
            "PATH": "safe",
        }
        token, clean = publish_ai_slices.consume_token_and_scrub(source)
        self.assertEqual(token, "secret-token")
        self.assertNotIn("GITHUB_TOKEN", source)
        self.assertNotIn("GH_TOKEN", source)
        self.assertFalse(any(key.startswith("GIT_CONFIG_") for key in source))
        self.assertFalse(any(key.startswith("GIT_CONFIG_") for key in clean))
        remote = publish_ai_slices.remote_git_environment(clean, token, "https://github.com")
        self.assertEqual(remote["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(remote["GIT_CONFIG_COUNT"], "2")
        self.assertEqual(remote["GIT_CONFIG_VALUE_0"], "")
        self.assertIn(base64.b64encode(b"x-access-token:secret-token").decode(), remote["GIT_CONFIG_VALUE_1"])
        self.assertNotIn("secret-token", " ".join(["git", "push", "origin"]))

        self.remote_calls.clear()
        self.run_publish()
        self.assertTrue(self.remote_calls)
        for argv, remote_env in self.remote_calls:
            self.assertNotIn("test-token-88", " ".join(argv))
            self.assertNotIn("GITHUB_TOKEN", remote_env)
            self.assertNotIn("GH_TOKEN", remote_env)
            self.assertEqual(remote_env["GIT_CONFIG_COUNT"], "2")
        local_config = (self.repo / ".git/config").read_text(encoding="utf-8")
        self.assertNotIn("test-token-88", local_config)


if __name__ == "__main__":
    unittest.main()
