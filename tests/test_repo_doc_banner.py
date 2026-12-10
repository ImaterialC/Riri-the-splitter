from __future__ import annotations

import hashlib
import copy
import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from riri_splitter import (
    engine as riri_engine,
    gui as riri_gui,
    profiles as riri_profiles,
    repo_doc_banner,
    repo_handoff,
    repo_inventory,
    repo_ledger,
    repo_publish,
    repo_scope,
)


def _init_git_repo(root: Path, files: dict[str, bytes | str]) -> None:
    subprocess.run(["git", "init", "-q"], cwd=str(root), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(root), check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(root), check=True)
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8", newline="\n")
    subprocess.run(["git", "add", "."], cwd=str(root), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=str(root), check=True)


class RepoDocBannerParserAndFsTests(unittest.TestCase):
    def test_draft3_templates_link_only_to_00_map_and_neutral_wording(self) -> None:
        for target in ("readme", "agents"):
            lines, injected_text = repo_doc_banner.render_doc_banner_lines(target, "ai-code-slices")
            joined = "\n".join(lines)
            self.assertEqual(injected_text, joined)
            self.assertIn("ai-code-slices/00_MAP.md", joined)
            self.assertNotIn("01_UNSPLIT_SYMBOLS.md", joined)
            self.assertNotIn("OVERRIDE", joined.upper())
            self.assertNotIn("MANDATORY COMMAND", joined.upper())
            self.assertTrue(lines[0].startswith("## AI Code Audit — Start Here ("))
            self.assertNotIn("<!--", joined)
            self.assertNotIn("-->", joined)
            self.assertFalse(any(line.startswith(">") for line in lines))
            self.assertNotIn("AI_CODE_SLICES.md", joined)
            self.assertNotIn("riri", joined.lower())

    def test_handoff_rel_validation_rejects_breakout_and_double_dash(self) -> None:
        for bad in ("", "-lead", "trail-", "/abs", "a//b", "../esc", "a/./b", "has space"):
            with self.subTest(bad=bad):
                with self.assertRaises(repo_doc_banner.DocBannerError) as ctx:
                    repo_doc_banner.validate_banner_handoff_rel(bad)
                self.assertEqual(ctx.exception.exit_code, 2)
        self.assertEqual(repo_doc_banner.validate_banner_handoff_rel("ai-code-slices-2"), "ai-code-slices-2")
        self.assertEqual(repo_doc_banner.validate_banner_handoff_rel("docs/ai_slices.v2"), "docs/ai_slices.v2")

    def test_commonmark_fences_indented_code_and_inline_prose_ignored(self) -> None:
        raw = (
            "# Docs\n\n"
            "Inline mention `<!-- RIRI:SLICE_BANNER:BEGIN v=9 target=bad handoff=x sha256=000000000000 -->` is prose.\n\n"
            "````markdown\n"
            "```\n"
            "<!-- RIRI:SLICE_BANNER:BEGIN v=9 target=bad handoff=x sha256=000000000000 -->\n"
            "<!-- RIRI:SLICE_BANNER -->\n"
            "````\n\n"
            "~~~\n"
            "<!-- RIRI:SLICE_BANNER:END -->\n"
            "~~~\n\n"
            "    <!-- RIRI:SLICE_BANNER:BEGIN v=9 target=bad handoff=x sha256=000000000000 -->\n"
            "    <!-- RIRI:SLICE_BANNER -->\n"
        ).encode("utf-8")
        _bom, _lines, blocks = repo_doc_banner.scan_doc_banners(
            raw, rel_path="README.md", expected_target="readme",
        )
        self.assertEqual(blocks, ())

    def test_strict_yaml_frontmatter_vs_setext_and_hr(self) -> None:
        yaml_raw = b"---\ntitle: Demo\nauthor: Riri\n---\n# Heading\n"
        injected, _sha, had_existing = repo_doc_banner.inject_banner_bytes(
            yaml_raw, rel_path="README.md", target="readme", handoff_rel="ai-code-slices",
        )
        self.assertFalse(had_existing)
        text = injected.decode("utf-8")
        self.assertTrue(text.startswith("---\ntitle: Demo\nauthor: Riri\n---\n## AI Code Audit — Start Here ("))
        stripped, stripped_any = repo_doc_banner.strip_banner_bytes(
            injected, rel_path="README.md", target="readme", expected_handoff_rel="ai-code-slices",
        )
        self.assertTrue(stripped_any)
        self.assertEqual(stripped, yaml_raw)

        # Horizontal rule + ATX heading inside should NOT be treated as YAML frontmatter.
        hr_raw = b"---\n# Not YAML\n---\nBody\n"
        injected_hr, _sha2, _ = repo_doc_banner.inject_banner_bytes(
            hr_raw, rel_path="README.md", target="readme", handoff_rel="ai-code-slices",
        )
        self.assertTrue(injected_hr.decode("utf-8").startswith("## AI Code Audit — Start Here ("))
        stripped_hr, _ = repo_doc_banner.strip_banner_bytes(
            injected_hr, rel_path="README.md", target="readme", expected_handoff_rel="ai-code-slices",
        )
        self.assertEqual(stripped_hr, hr_raw)

    def test_five_boundary_files_byte_exact_invertibility(self) -> None:
        boundary_cases = [
            ("empty", b""),
            ("single_no_trailing_lf", b"# Title"),
            ("user_leading_blank_lines", b"\n\n# Title\n"),
            ("frontmatter_only_no_trailing_lf", b"---\ntitle: x\n---"),
        ]
        for label, raw in boundary_cases:
            with self.subTest(case=label):
                injected, _sha, _ = repo_doc_banner.inject_banner_bytes(
                    raw, rel_path="README.md", target="readme", handoff_rel="ai-code-slices",
                )
                stripped, stripped_any = repo_doc_banner.strip_banner_bytes(
                    injected,
                    rel_path="README.md",
                    target="readme",
                    expected_handoff_rel="ai-code-slices",
                    post_inject_sha256=hashlib.sha256(injected).hexdigest(),
                    original_sha256=hashlib.sha256(raw).hexdigest(),
                )
                self.assertTrue(stripped_any)
                self.assertEqual(stripped, raw)

        # Case 5: user-relocated banner at EOF (with and without trailing LF).
        banner_lines, _ = repo_doc_banner.render_doc_banner_lines("readme", "ai-code-slices")
        banner_str = "\n".join(banner_lines)
        eof_with_lf = f"# Title\n\n{banner_str}\n".encode("utf-8")
        stripped_eof, ok = repo_doc_banner.strip_banner_bytes(
            eof_with_lf, rel_path="README.md", target="readme", expected_handoff_rel="ai-code-slices",
        )
        self.assertTrue(ok)
        self.assertEqual(stripped_eof, b"# Title\n")

        eof_no_lf = f"# Title\n\n{banner_str}".encode("utf-8")
        stripped_eof_nolf, ok2 = repo_doc_banner.strip_banner_bytes(
            eof_no_lf, rel_path="README.md", target="readme", expected_handoff_rel="ai-code-slices",
        )
        self.assertTrue(ok2)
        self.assertEqual(stripped_eof_nolf, b"# Title")

    def test_strip_uses_verified_span_when_exact_banner_copy_is_in_fence(self) -> None:
        banner_lines, _ = repo_doc_banner.render_doc_banner_lines("readme", "ai-code-slices")
        banner = "\n".join(banner_lines)
        fenced_copy = f"```markdown\n{banner}\n```\n\n"
        real_banner = f"{banner}\n\n"
        raw = (fenced_copy + real_banner + "# Original body\n").encode("utf-8")

        stripped, stripped_any = repo_doc_banner.strip_banner_bytes(
            raw,
            rel_path="README.md",
            target="readme",
            expected_handoff_rel="ai-code-slices",
        )

        self.assertTrue(stripped_any)
        self.assertEqual(stripped, (fenced_copy + "# Original body\n").encode("utf-8"))

    def test_bom_crlf_and_file_mode_preservation(self) -> None:
        raw = b"\xef\xbb\xbf---\r\ntitle: win\r\n---\r\n# Hello\r\n"
        injected, _sha, _ = repo_doc_banner.inject_banner_bytes(
            raw, rel_path="README.md", target="readme", handoff_rel="ai-code-slices",
        )
        self.assertTrue(injected.startswith("\ufeff---\r\ntitle: win\r\n---\r\n## AI Code Audit — Start Here (".encode("utf-8")))
        self.assertNotIn(b"\n", injected.replace(b"\r\n", b""))
        stripped, _ = repo_doc_banner.strip_banner_bytes(
            injected, rel_path="README.md", target="readme", expected_handoff_rel="ai-code-slices",
        )
        self.assertEqual(stripped, raw)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            readme = root / "README.md"
            readme.write_bytes(raw)
            if os.name != "nt":
                os.chmod(readme, 0o640)
            before_mode = stat.S_IMODE(os.lstat(readme).st_mode)
            plan, _ = repo_doc_banner.plan_doc_injection(root, "README.md", "ai-code-slices")
            assert plan is not None
            repo_doc_banner.atomic_write_doc_with_toctou_guard(
                root,
                "README.md",
                plan.post_bytes,
                expected_pre_sha256=plan.pre_sha256,
                expected_pre_size=plan.pre_byte_size,
                expected_st_mode=plan.st_mode,
                expected_st_dev=plan.st_dev,
                expected_st_ino=plan.st_ino,
            )
            after_mode = stat.S_IMODE(os.lstat(readme).st_mode)
            self.assertEqual(after_mode, before_mode)

    def test_exact_case_scandir_symlink_hardlink_readonly_size_utf8(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Case variant skipped cleanly.
            (root / "readme.md").write_text("# lower\n", encoding="utf-8")
            insp_case = repo_doc_banner.inspect_doc_target(root, "README.md")
            self.assertEqual(insp_case.status, "skipped_case_variant")
            self.assertIn("case_variant (readme.md)", insp_case.reason)

            # Invalid UTF-8 rejected exit 2.
            (root / "AGENTS.md").write_bytes(b"\xff\xfeinvalid")
            with self.assertRaises(repo_doc_banner.DocBannerError) as ctx_utf8:
                repo_doc_banner.inspect_doc_target(root, "AGENTS.md")
            self.assertEqual(ctx_utf8.exception.exit_code, 2)

            # > 2 MiB rejected exit 2.
            (root / "AGENTS.md").write_bytes(b"a" * (repo_doc_banner.MAX_DOC_BYTES + 1))
            with self.assertRaises(repo_doc_banner.DocBannerError) as ctx_big:
                repo_doc_banner.inspect_doc_target(root, "AGENTS.md")
            self.assertEqual(ctx_big.exception.exit_code, 2)

            # Read-only rejected exit 2.
            (root / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
            os.chmod(root / "AGENTS.md", 0o444)
            try:
                with self.assertRaises(repo_doc_banner.DocBannerError) as ctx_ro:
                    repo_doc_banner.inspect_doc_target(root, "AGENTS.md", require_writable=True)
                self.assertEqual(ctx_ro.exception.exit_code, 2)
            finally:
                os.chmod(root / "AGENTS.md", 0o644)

            # Hardlink rejected exit 2.
            hl_target = root / "AGENTS_LINK.md"
            try:
                os.link(root / "AGENTS.md", hl_target)
            except OSError:
                hl_target = None
            if hl_target is not None:
                try:
                    with self.assertRaises(repo_doc_banner.DocBannerError) as ctx_hl:
                        repo_doc_banner.inspect_doc_target(root, "AGENTS.md")
                    self.assertEqual(ctx_hl.exception.exit_code, 2)
                finally:
                    hl_target.unlink(missing_ok=True)

            # Symlinked AGENTS.md skipped cleanly.
            (root / "AGENTS.md").unlink()
            real_agents = root / "real_agents.md"
            real_agents.write_text("# Real\n", encoding="utf-8")
            try:
                (root / "AGENTS.md").symlink_to(real_agents)
            except (OSError, NotImplementedError):
                pass
            else:
                insp_sym = repo_doc_banner.inspect_doc_target(root, "AGENTS.md")
                self.assertEqual(insp_sym.status, "skipped_symlink")
                self.assertEqual(insp_sym.reason, "skipped: symlink")

    def test_plain_template_cross_handoff_and_path_b_formatter_edit_fail_closed(self) -> None:
        # Old marker syntax has no parser or compatibility behavior.
        legacy = b"<!-- RIRI:SLICE_BANNER -->\n> old\n"
        _bom, _lines, old_blocks = repo_doc_banner.scan_doc_banners(legacy, rel_path="README.md", expected_target="readme")
        self.assertEqual(old_blocks, ())

        # Cross-handoff banner.
        injected, _sha, _ = repo_doc_banner.inject_banner_bytes(
            b"# Readme\n", rel_path="README.md", target="readme", handoff_rel="ai-code-slices",
        )
        with self.assertRaises(repo_doc_banner.DocBannerError) as ctx_cross:
            repo_doc_banner.scan_doc_banners(
                injected, rel_path="README.md", expected_target="readme", expected_handoff_rel="ai-code-slices-2",
            )
        self.assertEqual(ctx_cross.exception.exit_code, 3)

        # Path B formatter edit within the exact template.
        wrapped = injected.replace(b"STOP before reading", b"STOP before loading")
        with self.assertRaises(repo_doc_banner.DocBannerError) as ctx_wrap:
            repo_doc_banner.scan_doc_banners(
                wrapped,
                rel_path="README.md",
                expected_target="readme",
                expected_handoff_rel="ai-code-slices",
                backup_filename="0" * 32 + "_README.md.bak",
            )
        self.assertEqual(ctx_wrap.exception.exit_code, 3)
        self.assertIn("edited", str(ctx_wrap.exception).lower())
        self.assertIn("do NOT blind-overwrite", str(ctx_wrap.exception))


class RepoDocBannerEndToEndTests(unittest.TestCase):
    def _make_args(self, root: Path, ledger_dir: Path, **overrides: object) -> SimpleNamespace:
        base = {
            "target": str(root),
            "repo_mode": True,
            "repo_handoff_dir": "ai-code-slices",
            "include_untracked": False,
            "no_gitignore": False,
            "no_pack_manifest": False,
            "full_integrity": False,
            "no_root_pointer": False,
            "map_hashes": False,
            "on_collision": None,
            "use_repo_root": False,
            "manual_repo_root": False,
            "confirm_broad_run": False,
            "recover_orphans": False,
            "inject_doc_banner": "both",
            "yes": True,
            "dry_run": False,
            "encoding": "auto",
            "extensions": ".py,.md",
            "all_extensions": False,
            "no_recursive": False,
            "ignore": [],
            "include_sensitive": False,
            "force": False,
            "create_gitignore": False,
            "output": None,
            "purge_existing": False,
            "confirm_existing": False,
            "check_integrity": False,
            "strategy": "max_budget",
            "parts": None,
            "max_lines": 600,
            "max_bytes": 65536,
            "max_tokens": 9000,
            "threshold_lines": 300,
            "threshold_bytes": 32768,
            "max_file_mb": 128.0,
            "context_lines": 0,
            "compact_output": True,
            "extended_output": False,
            "group_parts": False,
            "_ledger_dir": ledger_dir,
        }
        base.update(overrides)
        return SimpleNamespace(**base)

    def test_b1_inventory_exclusion_check_stale_298_to_302_refresh_and_c1_diff(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "repo"
            ledger_dir = Path(td) / "ledgers"
            root.mkdir()
            readme_298 = "\n".join(f"line {i}" for i in range(298)) + "\n"
            _init_git_repo(root, {
                "README.md": readme_298,
                "AGENTS.md": "# Agents\n",
                "app.py": "\n".join(f"def fn_{i}():\n    return {i}\n" for i in range(180)),
            })
            scope = repo_scope.detect_repository_root(root).to_scope("ai-code-slices")
            args = self._make_args(root, ledger_dir, inject_doc_banner="both")
            plan = repo_inventory.build_repository_plan(scope, args, engine_module=riri_engine)
            selected_paths = {item["canonical_path"] for item in plan["selected_files"]}
            self.assertNotIn("README.md", selected_paths)
            self.assertNotIn("AGENTS.md", selected_paths)
            managed_excls = [e for e in plan["exclusions"] if e.get("reason") == "doc_banner_managed"]
            self.assertEqual({e["path"] for e in managed_excls}, {"README.md", "AGENTS.md"})

            res = repo_handoff.generate_repository_handoff(scope, plan, args, ledger_dir=ledger_dir)
            self.assertEqual(res.exit_code, 0)
            self.assertEqual(set(res.injected_docs), {"README.md", "AGENTS.md"})

            # 00_MAP.md discloses Injected docs and excludes them from C1 git diff; git_dirty is false (probed before inject).
            map_text = (root / "ai-code-slices" / "00_MAP.md").read_text(encoding="utf-8")
            self.assertIn("**Dirty:** false", map_text)
            self.assertIn("**Injected docs:** `README.md`, `AGENTS.md`", map_text)
            self.assertIn('":(exclude)README.md"', map_text)
            self.assertIn('":(exclude)AGENTS.md"', map_text)

            # verify --check-stale passes immediately after publish!
            v_code = repo_handoff.verify_repository_handoff(
                root / "ai-code-slices", check_stale=True, ledger_dir=ledger_dir,
            )
            self.assertEqual(v_code, 0)

            # Ledger doc_injections is separate from owned_artifacts and absent from list_owned_paths_for_repo().
            entry = repo_ledger.load_ledger_entry(root, "ai-code-slices", ledger_dir=ledger_dir)
            assert entry is not None
            self.assertEqual(set(entry["doc_injections"]), {"README.md", "AGENTS.md"})
            injected_text = entry["doc_injections"]["README.md"]["injected_text"]
            self.assertTrue(injected_text.startswith("## AI Code Audit — Start Here (ai-code-slices/00_MAP.md)"))
            self.assertNotIn("<!--", injected_text)
            self.assertNotIn("-->", injected_text)
            self.assertFalse(any(line.startswith(">") for line in injected_text.splitlines()))

            # A prior-version banner remains ledger-valid, verifies, refreshes in place,
            # and can still be stripped by Clean.
            older_text = injected_text.replace("STOP before reading", "STOP before inspecting", 1)
            self.assertNotEqual(older_text, injected_text)
            readme_path = root / "README.md"
            older_bytes = readme_path.read_bytes().replace(injected_text.encode("utf-8"), older_text.encode("utf-8"), 1)
            self.assertNotEqual(older_bytes, readme_path.read_bytes())
            readme_path.write_bytes(older_bytes)
            old_record = entry["doc_injections"]["README.md"]
            old_record["injected_text"] = older_text
            old_record["post_inject_sha256"] = hashlib.sha256(older_bytes).hexdigest()
            old_record["post_inject_byte_size"] = len(older_bytes)
            repo_ledger.save_ledger_entry(root, "ai-code-slices", entry, ledger_dir=ledger_dir)
            entry = repo_ledger.load_ledger_entry(root, "ai-code-slices", ledger_dir=ledger_dir)
            assert entry is not None
            self.assertEqual(entry["doc_injections"]["README.md"]["injected_text"], older_text)
            self.assertEqual(
                repo_handoff.verify_repository_handoff(root / "ai-code-slices", ledger_dir=ledger_dir),
                0,
            )
            for invalid_text in (
                older_text.replace("ai-code-slices/00_MAP.md", "elsewhere/00_MAP.md", 1),
                older_text + "\n<!-- comment -->",
                older_text + "\n> quote",
                older_text.replace("\n", "\r\n"),
            ):
                malformed = copy.deepcopy(entry)
                malformed["doc_injections"]["README.md"]["injected_text"] = invalid_text
                with self.assertRaises(repo_ledger.LedgerSafetyError):
                    repo_ledger.validate_ledger_entry(malformed)

            old_refresh_plan = repo_inventory.build_repository_plan(scope, args, engine_module=riri_engine)
            old_refresh_result = repo_handoff.generate_repository_handoff(
                scope, old_refresh_plan, args, ledger_dir=ledger_dir,
            )
            self.assertEqual(old_refresh_result.exit_code, 0)
            entry = repo_ledger.load_ledger_entry(root, "ai-code-slices", ledger_dir=ledger_dir)
            assert entry is not None
            self.assertEqual(entry["doc_injections"]["README.md"]["injected_text"], injected_text)
            self.assertNotIn(b"STOP before inspecting", readme_path.read_bytes())

            self.assertFalse((root / "AI_CODE_SLICES.md").exists())
            self.assertNotIn('":(exclude)AI_CODE_SLICES.md"', map_text)
            owned = repo_ledger.list_owned_paths_for_repo(root, ledger_dir=ledger_dir)
            self.assertNotIn("README.md", owned["pointers"])
            self.assertNotIn("AGENTS.md", owned["pointers"])
            first_orig_sha = entry["doc_injections"]["README.md"]["original_sha256"]
            first_bak = entry["doc_injections"]["README.md"]["backup_filename"]
            # Missing backup on refresh is recreated from the banner-free document.
            (ledger_dir / "backups" / first_bak).unlink()

            # User edits outside delimiters in README.md -> verify still passes, refresh preserves FIRST original_sha256 & .bak.
            (root / "README.md").write_text(
                (root / "README.md").read_text(encoding="utf-8") + "\nUser extra note\n",
                encoding="utf-8",
            )
            self.assertEqual(
                repo_handoff.verify_repository_handoff(root / "ai-code-slices", check_stale=True, ledger_dir=ledger_dir),
                0,
            )
            plan2 = repo_inventory.build_repository_plan(scope, args, engine_module=riri_engine)
            res2 = repo_handoff.generate_repository_handoff(scope, plan2, args, ledger_dir=ledger_dir)
            self.assertEqual(res2.exit_code, 0)
            entry2 = repo_ledger.load_ledger_entry(root, "ai-code-slices", ledger_dir=ledger_dir)
            assert entry2 is not None
            self.assertEqual(entry2["doc_injections"]["README.md"]["original_sha256"], first_orig_sha)
            self.assertEqual(entry2["doc_injections"]["README.md"]["backup_filename"], first_bak)
            self.assertIn("User extra note", (root / "README.md").read_text(encoding="utf-8"))
            self.assertNotIn(
                b"RIRI:SLICE_BANNER",
                (ledger_dir / "backups" / first_bak).read_bytes(),
            )

            # Deselection refresh (both -> readme) strips AGENTS.md cleanly and removes its .bak.
            agents_bak = entry2["doc_injections"]["AGENTS.md"]["backup_filename"]
            args_readme = self._make_args(root, ledger_dir, inject_doc_banner="readme")
            plan3 = repo_inventory.build_repository_plan(scope, args_readme, engine_module=riri_engine)
            res3 = repo_handoff.generate_repository_handoff(scope, plan3, args_readme, ledger_dir=ledger_dir)
            self.assertEqual(res3.exit_code, 0)
            self.assertEqual(res3.stripped_docs, ("AGENTS.md",))
            self.assertEqual((root / "AGENTS.md").read_text(encoding="utf-8"), "# Agents\n")
            self.assertFalse((ledger_dir / "backups" / agents_bak).exists())

            # Clean after the outside-delimiter edit and refresh preserves all user bytes.
            clean_code = repo_handoff.clean_repository_handoff(
                root / "ai-code-slices", yes=True, recycle_bin=False, ledger_dir=ledger_dir,
            )
            self.assertEqual(clean_code, 0)
            self.assertEqual((root / "README.md").read_text(encoding="utf-8"), readme_298 + "\nUser extra note\n")
            self.assertIsNone(repo_ledger.load_ledger_entry(root, "ai-code-slices", ledger_dir=ledger_dir))

    def test_b3_s3_roll_forward_after_swap_at_before_doc_inject_and_between_docs(self) -> None:
        for hook_name in ("before_doc_inject", "between_docs"):
            with self.subTest(hook=hook_name), tempfile.TemporaryDirectory() as td:
                root = Path(td) / "repo"
                ledger_dir = Path(td) / "ledgers"
                root.mkdir()
                _init_git_repo(root, {
                    "README.md": "# Readme\n",
                    "AGENTS.md": "# Agents\n",
                    "app.py": "x = 1\n",
                })
                scope = repo_scope.detect_repository_root(root).to_scope("ai-code-slices")
                args = self._make_args(root, ledger_dir, inject_doc_banner="both")
                plan = repo_inventory.build_repository_plan(scope, args, engine_module=riri_engine)

                def _crash(point: str) -> None:
                    if point == hook_name:
                        raise RuntimeError(f"simulated crash at {point}")

                with self.assertRaisesRegex(RuntimeError, "simulated crash"):
                    repo_handoff.generate_repository_handoff(
                        scope, plan, args, ledger_dir=ledger_dir, fault_hook=_crash,
                    )

                # Plant a stale .riri-doc-banner-*.tmp file to ensure reclaim sweeps it.
                stale_tmp = root / ".riri-doc-banner-stale.tmp"
                stale_tmp.write_text("junk", encoding="utf-8")

                orphan_state = repo_publish.inspect_v2_orphans_for_repo(root, ledger_dir=ledger_dir)
                self.assertEqual(orphan_state.status, "orphans_pending_recovery")

                recovered = repo_publish.reclaim_v2_orphans(root, ledger_dir=ledger_dir)
                self.assertEqual(recovered.status, "recovered")
                self.assertFalse(stale_tmp.exists())
                self.assertIn("## AI Code Audit — Start Here (", (root / "README.md").read_text(encoding="utf-8"))
                self.assertIn("## AI Code Audit — Start Here (", (root / "AGENTS.md").read_text(encoding="utf-8"))
                self.assertFalse((root / "AI_CODE_SLICES.md").exists())
                self.assertEqual(
                    repo_handoff.verify_repository_handoff(root / "ai-code-slices", ledger_dir=ledger_dir),
                    0,
                )

    def test_s2_clean_order_recycle_bin_safety_and_remaining_doc_injections(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "repo"
            ledger_dir = Path(td) / "ledgers"
            root.mkdir()
            _init_git_repo(root, {
                "README.md": "# Original Readme\n",
                "AGENTS.md": "# Original Agents\n",
                "app.py": "x = 1\n",
            })
            scope = repo_scope.detect_repository_root(root).to_scope("ai-code-slices")
            args = self._make_args(root, ledger_dir, inject_doc_banner="both")
            plan = repo_inventory.build_repository_plan(scope, args, engine_module=riri_engine)
            repo_handoff.generate_repository_handoff(scope, plan, args, ledger_dir=ledger_dir)

            # S2: If Recycle Bin fails closed before removing anything, user docs and .bak are untouched.
            with mock.patch.object(repo_handoff, "_recycle_path_strict", side_effect=repo_publish.PublishSafetyError("trash unavailable", 2)):
                code = repo_handoff.clean_repository_handoff(
                    root / "ai-code-slices", yes=True, recycle_bin=True, ledger_dir=ledger_dir,
                )
            self.assertEqual(code, 2)
            self.assertIn("## AI Code Audit — Start Here (", (root / "README.md").read_text(encoding="utf-8"))
            entry = repo_ledger.load_ledger_entry(root, "ai-code-slices", ledger_dir=ledger_dir)
            assert entry is not None
            self.assertFalse(entry["pending_clean"])
            self.assertTrue((ledger_dir / "backups" / entry["doc_injections"]["README.md"]["backup_filename"]).exists())

            # CleanPlan puts user docs in restore_in_place, NEVER targets.
            cplan = repo_handoff.plan_repository_handoff_clean(
                root / "ai-code-slices", recycle_bin=True, ledger_dir=ledger_dir,
            )
            self.assertEqual(cplan["status"], "ready")
            self.assertNotIn("README.md", cplan["targets"])
            self.assertNotIn("AGENTS.md", cplan["targets"])
            self.assertEqual([r["path"] for r in cplan["restore_in_place"]], ["AGENTS.md", "README.md"])

            # Recycle Bin Clean NEVER moves README.md or AGENTS.md to trash.
            recycled: list[Path] = []
            def _fake_recycle(p: Path) -> None:
                recycled.append(p)
                if p.is_dir():
                    import shutil
                    shutil.rmtree(p)
                elif p.exists():
                    p.unlink()

            with mock.patch.object(repo_handoff, "_recycle_path_strict", side_effect=_fake_recycle):
                code_ok = repo_handoff.clean_repository_handoff(
                    root / "ai-code-slices", yes=True, recycle_bin=True, ledger_dir=ledger_dir,
                )
            self.assertEqual(code_ok, 0)
            self.assertNotIn(root / "README.md", recycled)
            self.assertNotIn(root / "AGENTS.md", recycled)
            self.assertEqual((root / "README.md").read_text(encoding="utf-8"), "# Original Readme\n")
            self.assertEqual((root / "AGENTS.md").read_text(encoding="utf-8"), "# Original Agents\n")
            self.assertIsNone(repo_ledger.load_ledger_entry(root, "ai-code-slices", ledger_dir=ledger_dir))

    def test_b2_trap2_absent_handoff_with_remaining_doc_injections_still_strips(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "repo"
            ledger_dir = Path(td) / "ledgers"
            root.mkdir()
            _init_git_repo(root, {"README.md": "# Original\n", "app.py": "x = 1\n"})
            scope = repo_scope.detect_repository_root(root).to_scope("ai-code-slices")
            args = self._make_args(root, ledger_dir, inject_doc_banner="readme")
            plan = repo_inventory.build_repository_plan(scope, args, engine_module=riri_engine)
            repo_handoff.generate_repository_handoff(scope, plan, args, ledger_dir=ledger_dir)

            # Simulate crash after deleting handoff + pointer, before stripping README.md.
            import shutil
            shutil.rmtree(root / "ai-code-slices")
            (root / "AI_CODE_SLICES.md").unlink(missing_ok=True)

            entry = repo_ledger.load_ledger_entry(root, "ai-code-slices", ledger_dir=ledger_dir)
            assert entry is not None
            insp = repo_ledger.inspect_handoff_against_ledger(
                root, "ai-code-slices", entry, include_pointer=True, allow_pending_clean=True,
            )
            self.assertEqual(insp.status, "owned_clean")  # NEVER "absent" while doc_injections remain!

            code = repo_handoff.clean_repository_handoff(
                root / "ai-code-slices", yes=True, recycle_bin=False, ledger_dir=ledger_dir,
            )
            self.assertEqual(code, 0)
            self.assertEqual((root / "README.md").read_text(encoding="utf-8"), "# Original\n")
            self.assertIsNone(repo_ledger.load_ledger_entry(root, "ai-code-slices", ledger_dir=ledger_dir))

    def test_b4_machine_b_absent_and_full_integrity_clean_with_sibling_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "repo"
            ledger_a = Path(td) / "ledger_a"
            ledger_b = Path(td) / "ledger_b"
            root.mkdir()
            _init_git_repo(root, {"README.md": "# Readme\n", "app.py": "x = 1\n"})
            scope = repo_scope.detect_repository_root(root).to_scope("ai-code-slices")
            args = self._make_args(root, ledger_a, inject_doc_banner="readme", full_integrity=True)
            plan = repo_inventory.build_repository_plan(scope, args, engine_module=riri_engine)
            repo_handoff.generate_repository_handoff(scope, plan, args, ledger_dir=ledger_a)

            # Machine B Full-Integrity refresh over existing banner without local ledger fails closed exit 3.
            args_b = self._make_args(root, ledger_b, inject_doc_banner="readme", full_integrity=True, no_root_pointer=True)
            with self.assertRaises(repo_publish.PublishSafetyError) as ctx_mb:
                repo_handoff.generate_repository_handoff(scope, plan, args_b, ledger_dir=ledger_b)
            self.assertEqual(ctx_mb.exception.exit_code, 3)

            # Machine B sibling isolation: cleaning ai-code-slices-2 NEVER touches banner for ai-code-slices.
            sib_plan = repo_handoff.plan_repository_handoff_clean(
                root / "ai-code-slices-2", recycle_bin=False, ledger_dir=ledger_b,
            )
            self.assertEqual(sib_plan["restore_in_place"], [])

            # Machine B Full-Integrity Clean strips README.md in-place!
            fi_plan = repo_handoff.plan_repository_handoff_clean(
                root / "ai-code-slices", recycle_bin=False, ledger_dir=ledger_b,
            )
            self.assertEqual(fi_plan["status"], "ready")
            self.assertEqual([r["path"] for r in fi_plan["restore_in_place"]], ["README.md"])
            code = repo_handoff.clean_repository_handoff(
                root / "ai-code-slices", yes=True, recycle_bin=False, ledger_dir=ledger_b,
            )
            self.assertEqual(code, 0)
            self.assertEqual((root / "README.md").read_text(encoding="utf-8"), "# Readme\n")

    def test_s1_cli_flags_isolation_dry_run_and_typed_repo_decision(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "repo"
            root.mkdir()
            _init_git_repo(root, {"README.md": "# Readme\n", "app.py": "x = 1\n"})

            # --inject-doc-banner and --yes fail closed exit 2 outside --repo-mode.
            self.assertEqual(riri_engine.main(["split", str(root), "--inject-doc-banner", "readme"]), 2)
            self.assertEqual(riri_engine.main(["split", str(root), "--yes"]), 2)

            # --dry-run Estimate never prompts or fails on missing --yes.
            buf_dry = io.StringIO()
            with redirect_stdout(buf_dry):
                dry_code = riri_engine.main([
                    "split", str(root), "--repo-mode", "--dry-run", "--inject-doc-banner", "readme",
                ])
            self.assertEqual(dry_code, 0)
            self.assertEqual((root / "README.md").read_text(encoding="utf-8"), "# Readme\n")

            # Non-TTY without --yes emits typed RepoDecision(requires_doc_banner_confirmation) and exits 3.
            buf_refuse = io.StringIO()
            with mock.patch.object(riri_engine.sys.stdin, "isatty", return_value=False), \
                 mock.patch.object(riri_engine.sys.stdout, "isatty", return_value=False), \
                 redirect_stdout(buf_refuse):
                code_refuse = riri_engine.main([
                    "split", str(root), "--repo-mode", "--inject-doc-banner", "readme",
                ])
            self.assertEqual(code_refuse, 3)
            decision_lines = [
                ln for ln in buf_refuse.getvalue().splitlines()
                if "RepoDecision:" in ln
            ]
            self.assertEqual(len(decision_lines), 1)
            parsed = riri_gui.parse_repo_protocol_line(decision_lines[0])
            self.assertIsNotNone(parsed)
            assert parsed is not None
            kind, payload = parsed
            self.assertEqual(kind, "RepoDecision")
            self.assertEqual(payload["reason"], "requires_doc_banner_confirmation")
            self.assertEqual(payload["retry_flag"], "--yes")
            self.assertEqual(payload["inject_paths"], ["README.md"])
            self.assertTrue(payload["readme_publish_warning"])
            self.assertEqual(riri_gui.repo_exit3_route(payload), "requires_doc_banner_confirmation")

            # --yes does NOT bypass --on-collision=sibling when an unowned collision exists.
            (root / "ai-code-slices").mkdir()
            (root / "ai-code-slices" / "user.txt").write_text("keep", encoding="utf-8")
            buf_col = io.StringIO()
            with redirect_stdout(buf_col):
                code_col = riri_engine.main([
                    "split", str(root), "--repo-mode", "--inject-doc-banner", "readme", "--yes",
                ])
            self.assertEqual(code_col, 3)
            self.assertIn("collision_detected", buf_col.getvalue())

    def test_sibling_allocation_is_used_for_doc_banner_decisions_and_injection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "repo"
            root.mkdir()
            _init_git_repo(root, {
                "README.md": "# Readme\n",
                "ai-code-slices/user.txt": "keep\n",
                "app.py": "x = 1\n",
            })
            buf = io.StringIO()
            with mock.patch.object(riri_engine.sys.stdin, "isatty", return_value=False), \
                 mock.patch.object(riri_engine.sys.stdout, "isatty", return_value=False), \
                 redirect_stdout(buf):
                code = riri_engine.main([
                    "split", str(root), "--repo-mode", "--on-collision", "sibling",
                    "--inject-doc-banner", "readme",
                ])
            self.assertEqual(code, 3)
            payload = next(
                riri_gui.parse_repo_protocol_line(ln)[1]
                for ln in buf.getvalue().splitlines()
                if "RepoDecision:" in ln and riri_gui.parse_repo_protocol_line(ln)
            )
            self.assertEqual(payload["handoff_rel"], "ai-code-slices-2")

            with redirect_stdout(io.StringIO()):
                yes_code = riri_engine.main([
                    "split", str(root), "--repo-mode", "--on-collision", "sibling",
                    "--inject-doc-banner", "readme", "--yes",
                ])
            self.assertEqual(yes_code, 0)
            self.assertTrue((root / "ai-code-slices-2" / "00_MAP.md").exists())
            self.assertIn("ai-code-slices-2/00_MAP.md", (root / "README.md").read_text(encoding="utf-8"))

    def test_doc_failure_unwinds_and_removes_stage_directory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "repo"
            ledger_dir = Path(td) / "ledgers"
            root.mkdir()
            _init_git_repo(root, {"README.md": "# Readme\n", "AGENTS.md": "# Agents\n", "app.py": "x=1\n"})
            scope = repo_scope.detect_repository_root(root).to_scope("ai-code-slices")
            args = self._make_args(root, ledger_dir, inject_doc_banner="both")
            plan = repo_inventory.build_repository_plan(scope, args, engine_module=riri_engine)
            original_write = repo_doc_banner.atomic_write_doc_with_toctou_guard
            calls = 0

            def fail_second(*a: object, **kw: object) -> None:
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError("injected second document failure")
                original_write(*a, **kw)

            with mock.patch.object(repo_doc_banner, "atomic_write_doc_with_toctou_guard", side_effect=fail_second):
                with self.assertRaises(repo_publish.PublishSafetyError) as ctx:
                    repo_handoff.generate_repository_handoff(scope, plan, args, ledger_dir=ledger_dir)
            self.assertEqual(ctx.exception.exit_code, 2)
            self.assertEqual((root / "README.md").read_text(encoding="utf-8"), "# Readme\n")
            self.assertFalse((root / "ai-code-slices").exists())
            self.assertIsNone(repo_ledger.load_ledger_entry(root, "ai-code-slices", ledger_dir=ledger_dir))
            self.assertEqual(list(root.glob(".riri-handoff-stage-*")), [])
            self.assertEqual(list(ledger_dir.glob("stage-*.json")), [])

    def test_profiles_and_gui_clean_plan_restore_in_place_formatting(self) -> None:
        # Profile normalization & 6 · Default reset.
        self.assertEqual(riri_profiles.DEFAULT_PROFILE["repo_inject_doc_banner"], "off")
        norm_bad = riri_profiles.normalize_profile({"repo_inject_doc_banner": "invalid"}, 1)
        self.assertEqual(norm_bad["repo_inject_doc_banner"], "off")
        norm_ok = riri_profiles.normalize_profile({"repo_inject_doc_banner": "both"}, 1)
        self.assertEqual(norm_ok["repo_inject_doc_banner"], "both")
        preset = riri_profiles.make_default_preset(source="C:/repo", name="Project 1")
        self.assertEqual(preset["repo_inject_doc_banner"], "off")

        # CleanPlan restore_in_place protocol validation & formatting.
        plan_obj = {
            "schema_version": 1,
            "mode": "repository_handoff",
            "status": "ready",
            "delete_mode": "recycle_bin",
            "target_root": "C:/repo/ai-code-slices",
            "will_remove_subfolder": False,
            "targets": [],
            "restore_in_place": [{"path": "README.md", "reason": "Strip Riri banner in-place"}],
            "preserved": [],
            "message": "Ready.",
        }
        line = "[00:00:00.000] [CLEAN] CleanPlan: " + json.dumps(plan_obj)
        parsed = riri_gui.parse_clean_protocol_line(line)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["restore_in_place"][0]["path"], "README.md")
        rendered = riri_gui.format_clean_confirmation_text(parsed)
        self.assertIn("Restore (strip Riri banner in-place):", rendered)
        self.assertIn("README.md", rendered)

        # check_repo_doc_banners reminder no longer claims "Riri never modifies repo docs".
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
            chk = riri_gui.check_repo_doc_banners(repo, "ai-code-slices")
            self.assertIsNotNone(chk["reminder"])
            self.assertNotIn("Riri never modifies repo docs", chk["reminder"])


if __name__ == "__main__":
    unittest.main()
