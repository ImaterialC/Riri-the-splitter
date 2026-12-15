"""Contract tests for the headless CI workspace. No display, credentials or network."""

from __future__ import annotations

import ast
import codecs
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from riri_splitter import repo_ci_workflow as ci


ROOT = Path(__file__).resolve().parents[1]
LIVE = (ROOT / ci.WORKFLOW_PATH).read_bytes().replace(b"\r\n", b"\n")
PIN = b"0e9d5ddae0be3a6f3593662541012903f1f507dc"
OLD_PIN = b"97549811df0987dc9c6c6df9344dcd8d604e1d53"
TEST_PIN = b"6ef1e8c69917b7beb095f342d5e6ff2dac5c1e5f"
# riri-ai-slices.yml at e97485f. Keep the fixture independent of the renderer.
V11 = b"""name: Publish AI Code Slices Mirror

on:
  push:
    branches: [main]
  workflow_dispatch:
    inputs:
      mode:
        description: Publish or remove the owned ai-slices mirror
        type: choice
        options: [publish, teardown]
        default: publish

permissions: {}

jobs:
  publish:
    permissions:
      contents: write
    uses: ImaterialC/Riri-the-splitter/.github/workflows/publish-ai-slices.yml@97549811df0987dc9c6c6df9344dcd8d604e1d53 # v4.0.73
    with:
      mode: ${{ inputs.mode || 'publish' }}
      inject_doc_banner: both
      ignore_patterns: |-
        docs
        backups
"""
PRE_MERGE = V11.replace(OLD_PIN, TEST_PIN).replace(b"# v4.0.73", b"# pre-merge test PR #89")
LEGACY = (ROOT / "docs/user/CI_MIRROR_BRANCH.md").read_text(encoding="utf-8").split(
    "## Workflow recipe")[1].split("```yaml\n")[1].split("```")[0].encode()


def render(raw, action="update", settings=None, **kwargs):
    return ci.render_workflow(ci.parse_workflow(raw), action, "main", settings, **kwargs)


class CallerTests(unittest.TestCase):
    def test_install_matches_live_and_workflow_contract(self):
        self.assertEqual(render(None, "install"), LIVE)
        self.assertEqual(ci.DEFAULT_WORKFLOW_PIN_SHA.encode(), PIN)
        self.assertEqual(ci.DEFAULT_WORKFLOW_PIN_TAG, "v4.0.74")
        source = (ROOT / ci.DEFAULT_WORKFLOW_PATH).read_text(encoding="utf-8")
        inputs = source.split("    inputs:\n")[1].split("    outputs:")[0]
        self.assertCountEqual(re.findall(r"^      (\w+):$", inputs, re.M), ci.WORKFLOW_INPUTS)
        self.assertEqual(len(ci.WORKFLOW_INPUTS), 10)
        for name in ci.WORKFLOW_INPUTS[4:]:
            self.assertNotIn(name.encode() + b":", LIVE)
        no_pr = render(None, "install", ci.CISettings(pr_mirrors_enabled=False))
        self.assertNotIn(b"pr_number", no_pr)
        self.assertNotIn(b"pull_request", no_pr)

    def test_exact_noop_and_pause_reopen_resume(self):
        for fixture in (LIVE, V11, PRE_MERGE):
            for raw in (fixture, codecs.BOM_UTF8 + fixture.rstrip().replace(b"\n", b"\r\n")):
                with self.subTest(pin=ci.parse_workflow(raw).pin):
                    self.assertEqual(render(raw), raw)
                    paused = render(raw, "pause")
                    self.assertEqual(paused.split(b"  workflow_dispatch:")[1],
                                     raw.split(b"  workflow_dispatch:")[1])
                    self.assertNotIn(b"  push:", paused)
                    self.assertNotIn(b"  pull_request:", paused)
                    self.assertEqual(b"riri-paused-pr-mirrors" in paused, fixture == LIVE)
                    self.assertEqual(render(paused, "resume"), raw)
                    settings = replace(ci.parse_workflow(paused).settings, inject_doc_banner="readme")
                    updated = render(paused, settings=settings)
                    self.assertTrue(ci.parse_workflow(updated).paused)
                    self.assertEqual(render(updated, "resume"), raw.replace(b"banner: both", b"banner: readme"))

    def test_formats_and_literal_blocks(self):
        for trigger in (b"on:", b"'on':", b'"on":'):
            for literal in (b"|", b"|-", b"|+"):
                raw = LIVE.replace(b"\non:", b"\n" + trigger).replace(b"|-", literal)
                raw = raw.replace(b"[main]", b"\n      - main").replace(
                    b"[opened, synchronize, reopened, closed]",
                    b"\n      - closed\n      - opened\n      - synchronize\n      - reopened")
                self.assertEqual(render(raw), raw)
                self.assertEqual(ci.parse_workflow(raw).settings, ci.CISettings())
        raw = LIVE.replace(b"    permissions:\n      contents: write", b"    permissions: { contents: write }")
        self.assertEqual(render(raw), raw)

    def test_preserve_dependabot_comments_and_exact_budgets(self):
        raw = LIVE.replace(PIN, b"b" * 40).replace(b"# v4.0.74", b"# v4.0.99 # keep this")
        raw += b'      max_bytes: "50000"  # exact\n      threshold_bytes: 12001\n      max_file_mb: "0.0100"\n'
        raw = codecs.BOM_UTF8 + raw.rstrip().replace(b"\n", b"\r\n")
        caller = ci.parse_workflow(raw)
        self.assertTrue(caller.warnings)
        self.assertEqual(caller.settings.max_bytes, 50000)
        self.assertEqual(caller.settings.max_file_mb, Decimal(".01"))
        updated = render(raw, settings=replace(caller.settings, inject_doc_banner="off"))
        self.assertEqual(updated, raw.replace(b"banner: both", b"banner: off"))
        self.assertEqual(render(render(raw, "pause"), "resume"), raw)
        self.assertNotIn(b"max_bytes:", render(raw, settings=replace(caller.settings, max_bytes=65536)))

    def test_explicit_pin_upgrade_and_premerge_capabilities(self):
        unknown = V11.replace(OLD_PIN, b"a" * 40).replace(b"v4.0.73", b"v4.0.74")
        for raw in (V11, PRE_MERGE, unknown):
            with self.assertRaisesRegex(ci.WorkflowError, "v4.0.74"):
                render(raw, settings=ci.CISettings())
            updated = render(raw, settings=ci.CISettings(), update_pin=True)
            self.assertIn(PIN, updated)
            self.assertIn(b"pull_request:", updated)
            self.assertEqual(updated.count(b"pr_number:"), 2)
            self.assertEqual(ci.parse_workflow(updated).settings, ci.CISettings())
            self.assertEqual(render(raw), raw)
        with self.assertRaisesRegex(ci.WorkflowError, "budgets"):
            render(PRE_MERGE, settings=ci.CISettings(pr_mirrors_enabled=False, max_bytes=50000))

    def test_manual_teardown_survives_disable_and_resume(self):
        off = replace(ci.CISettings(), pr_mirrors_enabled=False)
        expected = LIVE.replace(b"  pull_request:\n    types: [opened, synchronize, reopened, closed]\n", b"")
        self.assertEqual(render(LIVE, settings=off), expected)
        self.assertEqual(render(render(expected, "pause"), "resume"), expected)
        self.assertEqual(render(expected, settings=ci.CISettings()), LIVE)
        paused = render(LIVE, "pause")
        self.assertEqual(render(render(paused, settings=off), "resume"), expected)

    def test_ignore_defaults_explicit_clear_load_warning_and_update(self):
        settings = ci.CISettings(ignore_patterns=())
        raw = render(LIVE, settings=settings)
        self.assertIn(b'ignore_patterns: ""', raw)
        self.assertEqual(ci.parse_workflow(raw).settings, settings)
        for scalar in (b"'docs,tests'", b'"docs,tests"', b"docs,tests"):
            existing = raw.replace(b'ignore_patterns: ""', b"ignore_patterns: " + scalar)
            parsed = ci.parse_workflow(existing)
            self.assertTrue(parsed.warnings)
            self.assertEqual(parsed.settings.ignore_patterns, ("docs,tests",))
            self.assertEqual(render(existing), existing)
        for pattern in ("docs,tests", "-a", " !b", "a\tb", "c\x00", "x" * 513,
                        "docs\n" * 129, "${{ github.token }}"):
            with self.subTest(pattern=pattern[:16]), self.assertRaises(ci.WorkflowError):
                ci.parse_ignore_patterns(pattern)
        with self.assertRaises(ci.WorkflowError):
            render(LIVE, settings=ci.CISettings(ignore_patterns=("docs,tests",)))
        self.assertEqual(len(ci.parse_ignore_patterns(("x" * 512 + "\r\n") * 128)), 128)

    def test_budget_bounds_and_publisher_syntax(self):
        limits = {"max_lines": (50, 50000), "max_bytes": (4096, 10485760),
                  "max_tokens": (500, 500000), "threshold_lines": (1, 50000),
                  "threshold_bytes": (1024, 10485760)}
        for key, (lo, hi) in limits.items():
            for value in (lo, hi):
                settings = ci.CISettings(**{key: value})
                raw = render(LIVE, settings=settings)
                self.assertIn(f'{key}: "{value}"'.encode(), raw)
                self.assertEqual(ci.parse_workflow(raw).settings, settings)
            for bad in (lo - 1, hi + 1, True, 1.0):
                with self.assertRaises(ci.WorkflowError):
                    ci.CISettings(**{key: bad})
        for bad in ("0", ".1", "01", "1.", "1e-1", "0.000000953", "0.0000009540", "NaN",
                    "Infinity", "-1", " 2", "256.000000001"):
            self.assertEqual(ci.parse_workflow(LIVE + f'      max_file_mb: "{bad}"\n'.encode()).ownership,
                             "custom_unowned", bad)
        for good in ("0.000000954", "1.50", "256"):
            s = ci.CISettings(max_file_mb=Decimal(good))
            self.assertEqual(ci.parse_workflow(render(LIVE, settings=s)).settings, s)

    def test_unsupported_constructs_are_never_writable(self):
        cases = (
            (b"pull_request:", b"pull_request_target:"), (b"\non:", b"\n---\non:"),
            (b"  push:", b"  push:\n    tags: [main]"), (b"  push:", b"  push:\n    paths-ignore: [docs]"),
            (b"  push:", b"  schedule: []\n  push:"), (b"[main]", b"[main, dev]"),
            (b"types:", b"branches: [main]\n    types:"), (b"closed]", b"edited]"),
            (b"  push:", b"\tpush:"), (b"permissions: {}", b"permissions: write-all"),
            (b"contents: write", b"contents: write\n      actions: write"),
            (b"contents: write", b"contents: write\n      contents: write"),
            (b"jobs:", b"concurrency: a\njobs:"), (b"jobs:", b"jobs:\n  extra:\n    steps: []"),
            (b"    with:", b"    env: {}\n    with:"), (b"    with:", b"    secrets: inherit\n    with:"),
            (b"    with:", b"    steps: []\n    with:"), (b"    with:", b"    with:\n      bad: true"),
            (b"    with:", b"    with:\n      <<: *x"), (b"    with:", b"    with: &x"),
            (b"      inject_doc_banner:", b"      inject_doc_banner: both\n      inject_doc_banner:"),
            (b"|-", b">"), (b"|-", b">-"), (b"|-", b"&x |-"), (b"|-", b"!str |-"),
            (b"|-", b"*alias"), (b"mode: " + ci._MODE.encode(), b"mode: teardown"),
            (b"      mode:", b"      mode:\n        type: choice"), (b"default: publish", b"default: teardown"),
            (b"required: false", b"required: true"), (PIN, PIN.upper()), (PIN, b"main"),
            (b"inputs.pr_number", b"inputs.bad"), (b"  push:", b"  # riri-paused-push-branch: main\n  push:"),
        )
        for old, new in cases:
            with self.subTest(new=new):
                raw = LIVE.replace(old, new, 1)
                parsed = ci.parse_workflow(raw)
                self.assertEqual(parsed.ownership, "custom_unowned")
                self.assertTrue(parsed.reason)
                with self.assertRaises(ci.WorkflowError):
                    render(raw)
        self.assertEqual(ci.parse_workflow(b"\xff").ownership, "custom_unowned")

    def test_pause_marker_integrity_and_remote_mismatch(self):
        paused = render(LIVE, "pause")
        for bad in (paused.replace(b"mirrors: true", b"mirrors: false"),
                    paused.replace(b"  # riri-paused-pr", b"  # riri-paused-push-branch: main\n  # riri-paused-pr"),
                    paused.replace(b"push-branch:", b"bad:")):
            self.assertEqual(ci.parse_workflow(bad).ownership, "custom_unowned")
        with self.assertRaises(ci.WorkflowError):
            ci.render_workflow(ci.parse_workflow(paused), "resume", "develop")

    def test_legacy_exact_recipe_only(self):
        self.assertEqual(ci.parse_workflow(LEGACY).ownership, "legacy_riri_standalone")
        self.assertEqual(render(LEGACY, "migrate"), LIVE)
        self.assertEqual(ci.parse_workflow(LEGACY.replace(b"ubuntu-latest", b"other")).ownership,
                         "custom_unowned")
        with self.assertRaises(ci.WorkflowError):
            render(LEGACY, "update")



class FileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.path = self.root / ci.WORKFLOW_PATH
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(LIVE)

    def pause_plan(self):
        repo = ci.Repository(self.root, "owner/repo", "main", (), ci.parse_workflow(LIVE))
        return ci.plan_workflow(repo, "pause")

    def test_atomic_mode_bom_newlines_and_diff(self):
        raw = codecs.BOM_UTF8 + LIVE.rstrip().replace(b"\n", b"\r\n")
        self.path.write_bytes(raw)
        if os.name == "posix":
            self.path.chmod(0o640)
        repo = ci.Repository(self.root, "owner/repo", "main", (), ci.parse_workflow(raw))
        plan = ci.plan_workflow(repo, "pause")
        self.assertEqual(self.path.read_bytes(), raw)
        self.assertIn("-  push:", plan.workflow.diff)
        ci.apply_plan(plan)
        self.assertEqual(self.path.read_bytes(), render(raw, "pause"))
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o640)

    def test_concurrent_edit_immediately_before_replace(self):
        plan = self.pause_plan()
        with patch.object(ci.os, "fsync", side_effect=lambda _: self.path.write_bytes(b"external edit")):
            with self.assertRaisesRegex(ci.WorkflowError, "changed since preview"):
                ci.apply_plan(plan)
        self.assertEqual(self.path.read_bytes(), b"external edit")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_replace_failure_preserves_original_and_removes_temp(self):
        with patch.object(ci.os, "replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                ci.apply_plan(self.pause_plan())
        self.assertEqual(self.path.read_bytes(), LIVE)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_hardlink_after_preview(self):
        plan = self.pause_plan()
        sibling = self.root / "other"
        os.link(self.path, sibling)
        with self.assertRaises(ci.WorkflowError):
            ci.apply_plan(plan)
        self.assertEqual(sibling.read_bytes(), LIVE)

    def test_reparse_parent_refused(self):
        plan = self.pause_plan()
        original = ci._linked
        parent = self.path.parent.stat()
        with patch.object(ci, "_linked", side_effect=lambda s: os.path.samestat(parent, s) or original(s)):
            with self.assertRaisesRegex(ci.WorkflowError, "Unsafe directory"):
                ci.apply_plan(plan)
        self.assertEqual(self.path.read_bytes(), LIVE)

    def test_reparse_attribute_and_symlink_mode(self):
        from types import SimpleNamespace
        self.assertTrue(ci._linked(SimpleNamespace(st_mode=stat.S_IFLNK)))
        self.assertTrue(ci._linked(SimpleNamespace(st_mode=stat.S_IFREG,
                                                   st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)))

    def test_symlink_refused(self):
        plan = self.pause_plan()
        sibling = self.root / "other"
        self.path.rename(sibling)
        try:
            self.path.symlink_to(sibling)
        except OSError as exc:
            self.skipTest(f"Symlinks unavailable: {exc}")
        with self.assertRaises(ci.WorkflowError):
            ci.apply_plan(plan)
        self.assertEqual(sibling.read_bytes(), LIVE)

    def test_duplicate_scan_includes_yaml_but_not_reusable_definition(self):
        directory = self.path.parent
        shutil.copyfile(ROOT / ci.DEFAULT_WORKFLOW_PATH, directory / "publish-ai-slices.yml")
        self.assertEqual(ci._duplicates(self.root), ())
        (directory / "other.yaml").write_bytes(V11)
        (directory / "legacy.yml").write_bytes(LEGACY)
        self.assertEqual(ci._duplicates(self.root), ("legacy.yml", "other.yaml"))
        with self.assertRaisesRegex(ci.WorkflowError, "Duplicate"):
            self.pause_plan()

    @patch.object(ci._Git, "run", return_value=(0, "https://github.com/owner/repo"))
    def test_uninstall_requires_verified_absence_and_trash(self, run):
        from riri_splitter import trash
        ignore = self.root / ".gitignore"
        ignore.write_bytes(b"local\n")
        repo = ci.Repository(self.root, "owner/repo", "main", (), ci.parse_workflow(LIVE))
        for mirrors in (None, ("ai-slices",), ("pr42-ai-slices",)):
            with self.assertRaises(ci.WorkflowError):
                ci.plan_workflow(replace(repo, mirrors=mirrors), "uninstall")
        plan = ci.plan_workflow(repo, "uninstall")
        self.assertEqual(replace(plan, sync="untracked").post_write_commands(), "")
        self.assertIn("git add -u --", replace(plan, sync="clean").post_write_commands())
        with patch.object(ci._Git, "mirrors", return_value=("ai-slices",)):
            with self.assertRaises(ci.WorkflowError):
                ci.apply_plan(plan)
        with patch.object(ci._Git, "mirrors", return_value=()), \
                patch.object(trash, "move_to_trash", side_effect=trash.TrashError("blocked")) as move:
            with self.assertRaises(trash.TrashError):
                ci.apply_plan(plan)
            move.assert_called_once_with(self.path)
        self.assertEqual(self.path.read_bytes(), LIVE)
        self.assertEqual(ignore.read_bytes(), b"local\n")

    def test_recent_repos_thread_safe_bounded_and_profile_isolated(self):
        config = self.root / "config"
        self.assertEqual(ci.load_recent_repos(config), ())
        self.assertFalse(config.exists())
        repos = [self.root / str(n) for n in range(10)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda p: ci.remember_repo(config, p), repos))
        self.assertCountEqual(ci.load_recent_repos(config), map(str, repos))
        self.assertEqual([p.name for p in config.iterdir()], ["ci_state.json"])
        profile = config / "profiles.json"
        profile.write_bytes(b'{"version":1,"repo_legacy":42}')
        before = profile.stat().st_mtime_ns
        self.assertEqual(ci.remember_repo(config, repos[0])[0], str(repos[0]))
        self.assertEqual(len(ci.remember_repo(config, self.root)), 10)
        self.assertEqual(profile.read_bytes(), b'{"version":1,"repo_legacy":42}')
        self.assertEqual(profile.stat().st_mtime_ns, before)
        self.assertFalse((config / "profiles.json.lock").exists())
        state = config / "ci_state.json"
        state.write_bytes(b'{"recent_ci_repos": [], "recent_ci_repos": []}')
        with self.assertRaises(ci.WorkflowError):
            ci.remember_repo(config, self.root)
        state.write_bytes(b"{not-json")
        with self.assertRaises(ValueError):
            ci.remember_repo(config, self.root)
        self.assertEqual(state.read_bytes(), b"{not-json")


@unittest.skipUnless(shutil.which("git"), "Git is required for local probe tests")
class GitTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.path = self.root / ci.WORKFLOW_PATH
        self.ignore = self.root / ".gitignore"
        self.git("init", "-q")
        self.git("remote", "add", "origin", "https://user:secret@github.com/owner/project.git")
        self.git("symbolic-ref", "HEAD", "refs/heads/local-feature")
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.probe = ci._Git(self.root)
        # Ensure remote probes cannot touch the network, even in fallback tests.
        real_run = ci._Git.run
        self.calls = []

        def run(git, *args, **kwargs):
            self.calls.append(args)
            if args[:2] == ("ls-remote", "--symref"):
                return 0, self.remote_head
            if args[:2] == ("ls-remote", "origin"):
                return 0, self.remote_refs
            return real_run(git, *args, **kwargs)

        self.remote_head = ""
        self.remote_refs = ""
        mock = patch.object(ci._Git, "run", run)
        mock.start()
        self.addCleanup(mock.stop)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, stderr=subprocess.PIPE)

    def test_nested_root_remote_unknown_and_orphan_mirrors(self):
        child = self.root / "nested"
        child.mkdir()
        self.remote_refs = "a" * 40 + "\trefs/heads/ai-slices\n" + "b" * 40 + "\trefs/heads/pr9-ai-slices"
        repo = ci.inspect_repository(child)
        self.assertEqual(repo.root, self.root)
        self.assertEqual(repo.caller.ownership, "absent")
        self.assertEqual(repo.slug, "owner/project")
        self.assertNotIn("secret", repr(repo))
        self.assertEqual(repo.default_branch, "main")
        self.assertEqual(repo.mirrors, ("ai-slices", "pr9-ai-slices"))
        self.git("symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
        self.remote_head = "ref: refs/heads/release/stable\tHEAD\n" + "c" * 40 + "\tHEAD"
        self.assertEqual(ci.inspect_repository(child).default_branch, "release/stable")
        self.remote_head = ""
        repo = ci.inspect_repository(child)
        self.assertIsNone(repo.default_branch)
        with self.assertRaisesRegex(ci.WorkflowError, "Unknown"):
            ci.plan_workflow(repo, "install")
        plan = ci.plan_workflow(repo, "install", explicit_branch="main")
        self.assertEqual(plan.workflow.path, self.path)
        self.assertFalse(self.path.exists())

    def test_install_update_status_and_conflicting_creation(self):
        plan = ci.plan_workflow(ci.inspect_repository(self.root), "install")
        self.assertIn("git add --", plan.post_write_commands())
        ci.apply_plan(plan)
        self.assertEqual(self.path.read_bytes(), LIVE)
        with self.assertRaises(ci.WorkflowError):
            ci.apply_plan(plan)
        self.assertEqual(ci.inspect_repository(self.root).sync, "untracked")
        self.git("add", "--", ci.WORKFLOW_PATH)
        self.assertEqual(ci.inspect_repository(self.root).sync, "modified")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
        repo = ci.inspect_repository(self.root)
        self.assertEqual(repo.sync, "clean")
        plan = ci.plan_workflow(repo, "update", ci.CISettings(max_bytes=50000))
        self.assertIn("git commit --only", plan.post_write_commands())
        ci.apply_plan(plan)
        self.assertEqual(ci.inspect_repository(self.root).sync, "modified")
        self.assertIn(b'max_bytes: "50000"', self.path.read_bytes())
        self.assertEqual(self.git("diff", "--cached", "--name-only"), b"")

    def test_changed_origin_and_ignore_after_preview(self):
        plan = ci.plan_workflow(ci.inspect_repository(self.root), "install")
        self.ignore.write_bytes(b"ai-code-slices\n")
        with self.assertRaisesRegex(ci.WorkflowError, "Ignore rules"):
            ci.apply_plan(plan)
        plan = ci.plan_workflow(ci.inspect_repository(self.root), "install", fix_ignore=True)
        self.ignore.write_bytes(b"ai-code-slices\n# user edit\n")
        with self.assertRaisesRegex(ci.WorkflowError, "changed since preview"):
            ci.apply_plan(plan)
        self.git("remote", "set-url", "origin", "https://github.com/other/repo.git")
        with self.assertRaisesRegex(ci.WorkflowError, "Origin changed"):
            ci.apply_plan(plan)
        self.assertFalse(self.path.exists())
        self.assertIn(b"user edit", self.ignore.read_bytes())

    def test_legacy_tracked_untracked_and_invalid_remote_are_independent(self):
        (self.root / "ai-audit").mkdir()
        legacy = self.root / "ai-code-slices"
        legacy.mkdir()
        (legacy / "file").write_text("owned?", encoding="utf-8")
        repo = ci.inspect_repository(self.root)
        self.assertEqual(repo.legacy_state, "untracked")
        with self.assertRaisesRegex(ci.WorkflowError, "ai-code-slices"):
            ci.plan_workflow(repo, "install")
        self.git("add", "--", "ai-code-slices/file")
        self.git("remote", "set-url", "origin", "https://github.company.test/org/name")
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(V11)
        repo = ci.inspect_repository(self.root)
        self.assertEqual(repo.legacy_state, "tracked")
        self.assertIn(("ai-audit", "untracked"), repo.legacy)
        self.assertEqual(repo.caller.ownership, "riri_canonical_active")
        self.assertEqual(repo.sync, "untracked")
        self.assertFalse(repo.slug)
        with self.assertRaises(ci.WorkflowError):
            ci.plan_workflow(repo, "update")

    def test_ignore_verdict_provenance_and_post_write(self):
        self.ignore.write_bytes(codecs.BOM_UTF8 + b"# keep\r\n*\r\n")
        repo = ci.inspect_repository(self.root)
        self.assertEqual(len(repo.ignores), 5)
        self.assertTrue(all(item.blocked and item.source == ".gitignore" for item in repo.ignores))
        probes = [args for args in self.calls if "check-ignore" in args]
        self.assertEqual(len(probes), 10)
        for args in probes:
            self.assertEqual(args[:3], ("-c", "core.excludesFile=" + ("NUL" if os.name == "nt" else "/dev/null"),
                                        "check-ignore"))
            self.assertNotEqual("-q" in args, "-v" in args)
            self.assertEqual(args[-3:-1], ("--no-index", "--"))
        with self.assertRaisesRegex(ci.WorkflowError, "ignore"):
            ci.plan_workflow(repo, "install")
        plan = ci.plan_workflow(repo, "install", fix_ignore=True)
        self.assertEqual(len(plan.changes), 2)
        self.assertIn("!ai-code-slices/**", plan.exceptions.diff)
        ci.apply_plan(plan)
        self.assertTrue(self.ignore.read_bytes().startswith(codecs.BOM_UTF8 + b"# keep\r\n*\r\n"))
        self.assertNotIn(b"\n", self.ignore.read_bytes().replace(b"\r\n", b""))
        self.assertFalse(any(c.blocked for c in ci.inspect_repository(self.root).ignores))

    def test_info_exclude_never_causes_ignore_edit(self):
        info = self.root / ".git/info/exclude"
        info.write_bytes(b"ai-code-slices\n")
        self.git("config", "core.excludesFile", str(self.root / "global"))
        (self.root / "global").write_bytes(b"AI_CODE_SLICES.md\n")
        repo = ci.inspect_repository(self.root)
        self.assertTrue(all(c.local_only for c in repo.ignores[:4]))
        self.assertFalse(repo.ignores[-1].source)
        plan = ci.plan_workflow(repo, "install", fix_ignore=True)
        self.assertIsNone(plan.exceptions)
        ci.apply_plan(plan)
        self.assertFalse(self.ignore.exists())

    def test_conditional_pointer_uses_selected_exact_case_document(self):
        (self.root / "AGENTS.md").write_bytes(b"")
        (self.root / "readme.md").write_bytes(b"")
        for mode, n in (("agents", 4), ("both", 4), ("off", 5), ("readme", 5)):
            self.assertEqual(len(ci._ignore_checks(self.probe, mode)), n, mode)

    def test_ignore_refusal_on_invalid_utf8_and_links(self):
        self.ignore.write_bytes(b"*\n#\xff\n")
        with self.assertRaises(ValueError):
            ci.plan_workflow(ci.inspect_repository(self.root), "install", fix_ignore=True)
        self.ignore.write_bytes(b"*\n")
        os.link(self.ignore, self.root / "other")
        with self.assertRaises(ci.WorkflowError):
            ci.plan_workflow(ci.inspect_repository(self.root), "install", fix_ignore=True)
        self.assertFalse(self.path.exists())

    def test_pre_cancelled_probe_never_starts_child(self):
        cancel = threading.Event()
        cancel.set()
        with patch.object(subprocess, "Popen") as popen, self.assertRaises(InterruptedError):
            ci.inspect_repository(self.root, cancel=cancel)
        popen.assert_not_called()

    def test_apply_plan_cancellation_boundary_and_partial_mutation_safety(self):
        # 1. Pre-cancelled apply_plan aborts before touching filesystem.
        plan = ci.plan_workflow(ci.inspect_repository(self.root), "install")
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(InterruptedError):
            ci.apply_plan(plan, cancel=cancel)
        self.assertFalse(self.path.exists())

        # 2. Cancellation during preflight Git probe aborts cleanly without writing.
        cancel2 = threading.Event()
        real_run = ci._Git.run

        def cancel_on_probe(git_obj, *args, **kwargs):
            if args[:2] == ("ls-remote", "--get-url"):
                cancel2.set()
                raise InterruptedError("Cancelled")
            return real_run(git_obj, *args, **kwargs)

        with patch.object(ci._Git, "run", cancel_on_probe):
            with self.assertRaises(InterruptedError):
                ci.apply_plan(plan, cancel=cancel2)
        self.assertFalse(self.path.exists())

        # 3. Once .gitignore mutation begins, setting cancel does not interrupt before workflow write.
        self.ignore.write_bytes(b"ai-code-slices\n")
        dual_plan = ci.plan_workflow(ci.inspect_repository(self.root), "install", fix_ignore=True)
        cancel3 = threading.Event()
        real_ignore_checks = ci._ignore_checks
        calls = [0]

        def flip_cancel_post_write(git_obj, banner):
            calls[0] += 1
            if calls[0] >= 2:
                cancel3.set()
            return real_ignore_checks(git_obj, banner)

        with patch.object(ci, "_ignore_checks", side_effect=flip_cancel_post_write):
            ci.apply_plan(dual_plan, cancel=cancel3)
        self.assertEqual(calls[0], 2)
        self.assertTrue(self.path.exists())
        self.assertIn(b"!ai-code-slices/**", self.ignore.read_bytes())



class BoundaryTests(unittest.TestCase):
    def test_headless_fresh_interpreter(self):
        program = """
import sys
import riri_splitter.repo_ci_workflow
assert all(name not in sys.modules for name in (
    'tkinter', 'riri_splitter.engine', 'riri_splitter.estimator',
    'riri_splitter.repo_doc_banner', 'riri_splitter.gui', 'riri_splitter.profiles'))
"""
        subprocess.run([sys.executable, "-S", "-c", program], check=True,
                       env=dict(os.environ, PYTHONPATH=str(ROOT / "src")))

    def test_no_git_mutations_in_runtime(self):
        # Inspect executable call sites, not text destined for the user's clipboard.
        for path in (ROOT / "src/riri_splitter").glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not node.args:
                    continue
                func = ast.unparse(node.func)
                first = node.args[0]
                if func.startswith("subprocess.") or func in ("os.system", "os.popen"):
                    literals = [s.value for s in ast.walk(first) if isinstance(s, ast.Constant)
                                and isinstance(s.value, str)]
                    if "git" in literals:
                        self.assertFalse(set(literals) & {"add", "rm", "push", "commit"}, (path, node.lineno))
                    self.assertNotRegex(" ".join(literals), r"^git\s+(add|rm|push|commit)\b")
                if func in ("git.run", "self.run", "self.git", "git"):
                    if isinstance(first, ast.Constant):
                        self.assertNotIn(first.value, ("add", "rm", "push", "commit"), (path, node.lineno))

    def test_preview_flags_and_boundaries(self):
        s = ci.CISettings(ignore_patterns=("file name",), max_bytes=50000, max_file_mb=Decimal("1.50"))
        argv = ci.build_ci_preview_argv(ROOT, s)
        self.assertEqual(argv, [
            "split", str(ROOT), "--repo-mode", "--use-repo-root", "--confirm-broad-run",
            "--repo-handoff-dir=ai-code-slices", "--dry-run", "--inject-doc-banner=both",
            "--ignore=file name", "--max-lines=600", "--max-bytes=50000", "--max-tokens=9000",
            "--threshold-lines=300", "--threshold-bytes=32768", "--max-file-mb=1.5",
        ])
        for flag in ("--extensions", "--encoding", "--parts", "--force", "--include-sensitive",
                     "--include-untracked", "--no-gitignore", "--yes", "--output"):
            self.assertNotIn(flag, {a.split("=")[0] for a in argv})
            with self.assertRaises(ci.WorkflowError):
                ci._assert_safe_preview_argv(["split", str(ROOT), flag + "=value"])
        for bad_argv in (
            [*argv[:-1], "--max-file-mb=0"],
            [*argv, "--repo-mod"],
            [*argv, "--include-sens"],
            [*argv, "-o", "out"],
            [*argv, "extra-positional"],
            [*argv, "--max-lines=700"],
        ):
            with self.subTest(bad_argv=bad_argv), self.assertRaises(ci.WorkflowError):
                ci._assert_safe_preview_argv(bad_argv)
        off = ci.build_ci_preview_argv(ROOT, ci.CISettings(inject_doc_banner="off", ignore_patterns=()))
        self.assertFalse(any(a.startswith(("--ignore", "--inject-doc-banner")) for a in off))

    def test_legacy_cli_copy_safe_quoting(self):
        profile = {"repo_full_integrity": True, "repo_pack_manifest": False,
                   "repo_emit_root_pointer": False, "repo_include_untracked": True,
                   "repo_respect_gitignore": False, "repo_inject_doc_banner": "readme",
                   "repo_map_hashes": True, "repo_ignore_patterns": "docs, bad's $name",
                   "repo_extra": "untouched", "max_file_mb": 0}
        path = ROOT / "User's $folder"
        posix = ci.build_cli_command(path, profile, powershell=False, ci_enabled=True, manual_root=True)
        self.assertTrue(posix.warning)
        args = shlex.split(posix.command)
        self.assertEqual(args[2], str(path))
        for flag in ("--no-pack-manifest", "--full-integrity", "--no-root-pointer", "--include-untracked",
                     "--no-gitignore", "--map-hashes", "--inject-doc-banner=readme", "--manual-repo-root",
                     "--ignore=bad's $name"):
            self.assertIn(flag, args)
        self.assertNotIn("--yes", args)
        ps = ci.build_cli_command(path, profile, powershell=True).command
        self.assertIn("User''s $folder'", ps)
        self.assertNotIn("&&", ps)
        with self.assertRaises(ci.WorkflowError):
            ci.build_cli_command(path, {"repo_respect_gitignore": False})
        with self.assertRaises(ci.WorkflowError):
            ci.build_cli_command(path, {"repo_handoff_dir": "x\nbad"}, powershell=True)
        # Whitespace-only legacy repo_handoff_dir normalizes to ai-code-slices.
        blank_dir_cmd = ci.build_cli_command(path, {"repo_handoff_dir": "   "}, powershell=False)
        self.assertIn("--repo-handoff-dir=ai-code-slices", shlex.split(blank_dir_cmd.command))
        # Invalid non-string or leading-dash preserved legacy values are rejected.
        with self.assertRaises(ci.WorkflowError):
            ci.build_cli_command(path, {"repo_handoff_dir": 123})
        with self.assertRaises(ci.WorkflowError):
            ci.build_cli_command(path, {"repo_handoff_dir": "--evil"})

    def test_state_aware_guidance_and_teardown(self):
        for ps in (True, False):
            new = ci.git_guidance("untracked", powershell=ps, reviewed_ignore=True)
            self.assertIn("git add -- " + ci.WORKFLOW_PATH + " .gitignore", new)
            self.assertIn("git commit -m", new)
            tracked = ci.git_guidance("modified", powershell=ps)
            self.assertIn("git commit --only", tracked)
            self.assertNotIn("git add", tracked)
            deleted = ci.git_guidance("deleted", powershell=ps)
            self.assertIn("git add -u -- " + ci.WORKFLOW_PATH, deleted)
            self.assertNotIn(".gitignore", deleted)
            guide = ci.teardown_guidance("owner/repo", "main", 42, powershell=ps)
            self.assertIn("mode=teardown", guide.command)
            self.assertIn("pr_number=42", guide.command)
            self.assertNotIn("git push", guide.command)
            if ps:
                self.assertNotIn("&&", new + tracked + deleted + guide.command)
                self.assertIn("$LASTEXITCODE", new)
        with self.assertRaises(ci.WorkflowError):
            ci.teardown_guidance("owner/repo", "main", 0)
        with self.assertRaises(ci.WorkflowError):
            ci.git_guidance("unknown")

    def test_github_only_redaction_and_prompt(self):
        for url in ("https://token:secret@github.com/org/repo.git", "ssh://git@github.com/org/repo",
                    "git@github.com:org/repo.git", "https://github.com/org/repo/"):
            self.assertEqual(ci.github_slug(url), "org/repo")
        for url in ("http://github.com/org/repo", "https://github.com.evil/org/repo",
                    "https://github.com@evil.com/org/repo", "https://github.com/org/..",
                    "https://host/org/repo", "https://github.com/org/foo/bar", "file:///tmp",
                    "git@other.com:org/repo.git", "https://github.com/org/repo?token=secret"):
            with self.assertRaises(ci.WorkflowError) as refused:
                ci.github_slug(url)
            self.assertNotIn("secret", str(refused.exception))
        with self.assertRaises(ci.WorkflowError):
            ci.map_url("owner/repo#bad")
        self.assertEqual(ci.map_url("org/repo"), "https://github.com/org/repo/blob/ai-slices/ai-code-slices/00_MAP.md")
        prompt = ci.ai_prompt("org/repo", pr_mirrors_enabled=True)
        for token in ("Orig Lines", "00_MAP.md", "pr<N>-ai-slices", "untrusted", "private", "first publish"):
            self.assertIn(token, prompt)

    def test_probe_options_and_failure_codes(self):
        with patch.object(subprocess, "Popen") as popen:
            child = popen.return_value.__enter__.return_value
            child.communicate.return_value = (b"", None)
            git = ci._Git(ROOT)
            for status in (128, 129):
                child.returncode = status
                with self.assertRaisesRegex(ci.WorkflowError, str(status)):
                    ci._ignore_checks(git, "off")
            args, kwargs = popen.call_args
            self.assertEqual(args[0][:3], ["git", "-c", "core.quotepath=false"])
            self.assertFalse(kwargs["shell"])
            self.assertEqual(kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")
            self.assertEqual(kwargs["creationflags"], subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            self.assertGreater(child.communicate.call_args.kwargs["timeout"], 0)
            child.communicate.side_effect = subprocess.TimeoutExpired("git", 8)
            with patch.object(ci.time, "monotonic", side_effect=[1, 10]):
                with self.assertRaisesRegex(ci.WorkflowError, "timed out"):
                    git.run("ls-remote", "origin", "HEAD")
            child.kill.assert_called_once()

    def test_macos_var_alias_allowed_only_for_verified_os_root_and_arbitrary_symlinks_rejected(self):
        from types import SimpleNamespace
        from riri_splitter import repo_scope

        # Positive OS-owned /var -> /private/var alias check + lexical/canonical inspect_repository containment.
        dir_stat = SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0, st_file_attributes=0)
        var_link_stat = SimpleNamespace(st_mode=stat.S_IFLNK | 0o755, st_uid=0, st_file_attributes=0)
        real_os_lstat = os.lstat
        real_os_stat = os.stat
        real_os_readlink = os.readlink
        real_os_realpath = os.path.realpath

        def fake_lstat(p):
            if Path(p) == Path("/var"):
                return var_link_stat
            return real_os_lstat(p)

        def fake_stat(p):
            if Path(p) == Path("/var"):
                return dir_stat
            return real_os_stat(p)

        def fake_readlink(p):
            if Path(p) == Path("/var"):
                return "private/var"
            return real_os_readlink(p)

        def fake_realpath(p):
            if Path(p) == Path("/var"):
                return "/private/var"
            return real_os_realpath(p)

        with patch.object(repo_scope.sys, "platform", "darwin"), \
                patch.object(repo_scope.os, "lstat", side_effect=fake_lstat), \
                patch.object(repo_scope.os, "stat", side_effect=fake_stat), \
                patch.object(repo_scope.os, "readlink", side_effect=fake_readlink), \
                patch.object(repo_scope.os.path, "realpath", side_effect=fake_realpath):
            self.assertTrue(repo_scope.is_verified_macos_root_symlink(Path("/var"), var_link_stat))

            # Non-root uid or wrong target on /var must fail closed.
            bad_uid_stat = SimpleNamespace(st_mode=stat.S_IFLNK | 0o755, st_uid=501, st_file_attributes=0)
            self.assertFalse(repo_scope.is_verified_macos_root_symlink(Path("/var"), bad_uid_stat))
            self.assertFalse(repo_scope.is_verified_macos_root_symlink(Path("/var/evil"), var_link_stat))

            # Verify _directories accepts verified macOS /var alias while rejecting arbitrary symlinks.
            var_repo_workflows = Path("/var/folders/xx/repo/.github/workflows")
            safe_map = {
                Path("/"): dir_stat,
                Path("/var"): var_link_stat,
                Path("/var/folders"): dir_stat,
                Path("/var/folders/xx"): dir_stat,
                Path("/var/folders/xx/repo"): dir_stat,
                Path("/var/folders/xx/repo/.github"): dir_stat,
                Path("/var/folders/xx/repo/.github/workflows"): dir_stat,
            }
            with patch.object(Path, "is_absolute", return_value=True), \
                    patch.object(Path, "lstat", autospec=True, side_effect=lambda p: safe_map[p]):
                ci._directories(var_repo_workflows)

            evil_map = dict(safe_map)
            evil_map[Path("/var/folders/xx/repo/.github")] = var_link_stat
            with patch.object(Path, "is_absolute", return_value=True), \
                    patch.object(Path, "lstat", autospec=True, side_effect=lambda p: evil_map[p]):
                with self.assertRaisesRegex(ci.WorkflowError, "Unsafe directory"):
                    ci._directories(var_repo_workflows)

        # Positive lexical /var folder vs canonical /private/var Git toplevel containment check.
        with tempfile.TemporaryDirectory() as td:
            real_repo = Path(td).resolve()
            nested = real_repo / "sub"
            nested.mkdir()
            lexical_nested = Path("/var/folders/xx/repo/sub")
            canonical_nested = nested
            canonical_root = real_repo
            with patch.object(ci, "_directories"), \
                    patch.object(ci, "_duplicates", return_value=()), \
                    patch.object(ci, "_read", return_value=None), \
                    patch.object(ci, "_legacy", return_value=()), \
                    patch.object(ci, "_ignore_checks", return_value=()), \
                    patch.object(ci._Git, "run", side_effect=[
                        (0, str(real_repo)),
                        (0, "https://github.com/owner/repo"),
                        (0, "refs/remotes/origin/main"),
                        (0, ""),
                        (0, ""),
                    ]), \
                    patch.object(Path, "absolute", autospec=True, return_value=lexical_nested), \
                    patch.object(Path, "resolve", autospec=True, side_effect=lambda p, strict=False: canonical_nested if p == lexical_nested else canonical_root):
                repo_res = ci.inspect_repository(lexical_nested)
            self.assertEqual(repo_res.root, real_repo)
            self.assertEqual(repo_res.slug, "owner/repo")

    def test_real_filesystem_arbitrary_symlink_refused(self):
        with tempfile.TemporaryDirectory() as td:
            real_repo = Path(td).resolve()
            nested = real_repo / "sub"
            nested.mkdir()
            # Negative: arbitrary symlink inside real temp directory still fails closed.
            evil_link = real_repo / "evil_link"
            try:
                evil_link.symlink_to(nested, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Symlinks unavailable: {exc}")
            with self.assertRaisesRegex(ci.WorkflowError, "Unsafe directory"):
                ci._directories(evil_link)
            bad_repo = ci.inspect_repository(evil_link)
            self.assertIsNone(bad_repo.root)
            self.assertTrue(any("Unsafe directory" in w for w in bad_repo.warnings))


if __name__ == "__main__":
    unittest.main()
