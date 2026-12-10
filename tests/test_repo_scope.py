"""Cross-platform tests for Riri's pure Repository Mode scope helpers."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# The project uses a src/ layout and the full test command does not require an
# installed wheel in all developer environments.
SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from riri_splitter.repo_scope import (  # noqa: E402
    DEFAULT_HANDOFF_REL,
    MANUAL_NON_GIT_NOTICE,
    MAX_STABLE_SOURCE_ID_LENGTH,
    RepoDetectionResult,
    RepositoryScope,
    ScopePathError,
    _assert_no_reparse_points_in_path,
    detect_repository_root,
    find_case_insensitive_collision,
    has_case_insensitive_collision,
    is_nested_repo_boundary,
    is_verified_macos_root_symlink,
    make_stable_source_id,
    manual_repository_scope,
    promote_scan_scope_to_repository_root,
    resolve_handoff_root,
    to_repo_relative_posix,
)


def _assert_same_path(test_case: unittest.TestCase, actual: Path, expected: Path) -> None:
    """Compare filesystem identity, including Windows 8.3/long-name aliases."""
    test_case.assertTrue(
        os.path.samefile(actual, expected),
        f"Paths do not identify the same filesystem object: {actual!s} != {expected!s}",
    )


def _make_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / ".git").mkdir()
    return root


def _make_symlink(target: Path, link: Path, *, is_directory: bool = True) -> None:
    try:
        link.symlink_to(target, target_is_directory=is_directory)
    except (OSError, NotImplementedError) as exc:
        raise unittest.SkipTest(f"Symlinks are unavailable on this runner: {exc}")


class RepositoryDetectionTests(unittest.TestCase):
    def test_git_directory_detected_at_root_and_nested_scope_is_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = _make_repo(Path(temporary) / "repo")
            nested = root / "src" / "parser"
            nested.mkdir(parents=True)

            at_root = detect_repository_root(root)
            self.assertIsInstance(at_root, RepoDetectionResult)
            self.assertTrue(at_root.is_git_repo)
            self.assertEqual(at_root.status, "detected")
            _assert_same_path(self, at_root.repository_root, root)
            _assert_same_path(self, at_root.scan_scope, root)
            self.assertEqual(at_root.handoff_root.name, DEFAULT_HANDOFF_REL)
            _assert_same_path(self, at_root.handoff_root.parent, root)

            from_nested = detect_repository_root(nested)
            self.assertTrue(from_nested.is_git_repo)
            _assert_same_path(self, from_nested.repository_root, root)
            _assert_same_path(self, from_nested.scan_scope, nested)
            self.assertNotEqual(from_nested.scan_scope, from_nested.repository_root)
            nested_scope_handoff = from_nested.to_scope().handoff_root
            self.assertEqual(nested_scope_handoff.name, DEFAULT_HANDOFF_REL)
            _assert_same_path(self, nested_scope_handoff.parent, root)

    def test_valid_git_file_relative_and_absolute_local_targets(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            relative_root = base / "relative-worktree"
            relative_root.mkdir()
            metadata = base / "metadata-relative"
            metadata.mkdir()
            (relative_root / ".git").write_text("gitdir: ../metadata-relative\n", encoding="utf-8")
            relative_result = detect_repository_root(relative_root)
            self.assertTrue(relative_result.is_git_repo)
            _assert_same_path(self, relative_result.repository_root, relative_root)

            absolute_root = base / "absolute-worktree"
            absolute_root.mkdir()
            absolute_metadata = base / "metadata-absolute"
            absolute_metadata.mkdir()
            (absolute_root / ".git").write_text(f"gitdir: {absolute_metadata}\n", encoding="utf-8")
            absolute_result = detect_repository_root(absolute_root)
            self.assertTrue(absolute_result.is_git_repo)
            _assert_same_path(self, absolute_result.repository_root, absolute_root)

            submodule_root = base / "outer" / "submodule"
            submodule_root.mkdir(parents=True)
            submodule_metadata = base / "submodule-gitdir"
            submodule_metadata.mkdir()
            (submodule_root / ".git").write_text("gitdir: ../../submodule-gitdir\n", encoding="utf-8")
            submodule_result = detect_repository_root(submodule_root)
            self.assertTrue(submodule_result.is_git_repo)

    def test_invalid_git_files_report_explicit_invalid_marker(self) -> None:
        invalid_contents = (
            "not a gitdir line\n",
            "gitdir: \n",
            "gitdir: missing-target\n",
            "gitdir: //server/share/git\n",
            "gitdir: \\\\server\\share\\git\n",
            "gitdir: \\\\?\\UNC\\server\\share\\git\n",
            "gitdir: local\nsecond-line\n",
            "gitdir: bad\x00target\n",
            "gitdir: bad\x7ftarget\n",
            "gitdir: " + ("x" * 4100),
        )
        for index, content in enumerate(invalid_contents):
            with self.subTest(content=content[:40]):
                with tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary) / f"repo-{index}"
                    root.mkdir()
                    (root / ".git").write_text(content, encoding="utf-8")
                    result = detect_repository_root(root)
                    self.assertFalse(result.is_git_repo)
                    self.assertEqual(result.status, "invalid_marker")
                    self.assertTrue(result.diagnostic)

    def test_invalid_utf8_git_file_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".git").write_bytes(b"gitdir: \xff\n")
            result = detect_repository_root(root)
            self.assertEqual(result.status, "invalid_marker")

    def test_symlinked_git_directory_and_file_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            real_metadata = base / "real-metadata"
            real_metadata.mkdir()
            dir_repo = base / "dir-repo"
            dir_repo.mkdir()
            _make_symlink(real_metadata, dir_repo / ".git")
            self.assertEqual(detect_repository_root(dir_repo).status, "invalid_marker")

            file_repo = base / "file-repo"
            file_repo.mkdir()
            real_pointer = base / "pointer"
            real_pointer.write_text(f"gitdir: {real_metadata}\n", encoding="utf-8")
            _make_symlink(real_pointer, file_repo / ".git", is_directory=False)
            self.assertEqual(detect_repository_root(file_repo).status, "invalid_marker")

            pointer_repo = base / "pointer-repo"
            pointer_repo.mkdir()
            metadata_link = base / "metadata-link"
            _make_symlink(real_metadata, metadata_link)
            (pointer_repo / ".git").write_text(f"gitdir: {metadata_link}\n", encoding="utf-8")
            self.assertEqual(detect_repository_root(pointer_repo).status, "invalid_marker")

    def test_symlink_in_selected_path_components_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = _make_repo(base / "repo")
            nested = repo / "nested"
            nested.mkdir()
            link = base / "linked-repo"
            _make_symlink(repo, link)
            result = detect_repository_root(link / "nested")
            self.assertIn(result.status, ("reparse_point", "invalid_path"))
            self.assertFalse(result.is_git_repo)

            traversal_spelling = link / ".." / "repo" / "nested"
            traversal_result = detect_repository_root(traversal_spelling)
            self.assertIn(traversal_result.status, ("reparse_point", "invalid_path"))
            self.assertFalse(traversal_result.is_git_repo)

    def test_bare_repository_and_selection_inside_git_metadata_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            bare = base / "bare.git"
            bare.mkdir()
            (bare / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
            (bare / "objects").mkdir()
            (bare / "refs").mkdir()
            bare_result = detect_repository_root(bare)
            self.assertEqual(bare_result.status, "bare_repository")
            self.assertFalse(bare_result.is_git_repo)

            repo = _make_repo(base / "working")
            metadata_child = repo / ".git" / "objects"
            metadata_child.mkdir()
            inside_result = detect_repository_root(metadata_child)
            self.assertEqual(inside_result.status, "inside_git_metadata")
            self.assertFalse(inside_result.is_git_repo)

    def test_nearest_nested_repository_wins_and_boundary_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            outer = _make_repo(Path(temporary) / "outer")
            child = outer / "vendor" / "child"
            _make_repo(child)
            selected = child / "src"
            selected.mkdir()

            result = detect_repository_root(selected)
            _assert_same_path(self, result.repository_root, child)
            _assert_same_path(self, result.scan_scope, selected)
            self.assertTrue(is_nested_repo_boundary(child, outer))
            self.assertFalse(is_nested_repo_boundary(child / "src", outer))
            self.assertFalse(is_nested_repo_boundary(outer, outer))
            self.assertFalse(is_nested_repo_boundary(Path(temporary), outer))

    def test_git_file_marker_also_forms_nested_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            outer = _make_repo(Path(temporary) / "outer")
            child = outer / "submodule"
            child.mkdir()
            git_metadata = Path(temporary) / "submodule-gitdir"
            git_metadata.mkdir()
            (child / ".git").write_text(f"gitdir: {git_metadata}\n", encoding="utf-8")
            self.assertTrue(is_nested_repo_boundary(child, outer))

    def test_detection_never_invokes_subprocess(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repo = _make_repo(Path(temporary) / "repo")
            original_run = subprocess.run
            original_popen = subprocess.Popen
            try:
                def fail(*_args, **_kwargs):
                    raise AssertionError("Repository detection must not invoke subprocesses")
                subprocess.run = fail
                subprocess.Popen = fail
                result = detect_repository_root(repo)
                self.assertTrue(result.is_git_repo)
            finally:
                subprocess.run = original_run
                subprocess.Popen = original_popen

    def test_non_git_directory_and_walked_root_return_not_found(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            result = detect_repository_root(Path(temporary))
            self.assertEqual(result.status, "not_found")
            self.assertFalse(result.is_git_repo)


class RepositoryScopeTests(unittest.TestCase):
    def test_manual_non_git_scope_has_clear_notice_and_explicit_root_promotion(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "project"
            nested = root / "src"
            nested.mkdir(parents=True)
            scope = manual_repository_scope(root, nested)
            self.assertIsInstance(scope, RepositoryScope)
            self.assertFalse(scope.is_git_repo)
            self.assertIn("Git tracking and ignore visibility cannot be inferred", scope.notice)
            _assert_same_path(self, scope.repository_root, root)
            _assert_same_path(self, scope.scan_scope, nested)
            self.assertEqual(scope.handoff_root.name, DEFAULT_HANDOFF_REL)
            _assert_same_path(self, scope.handoff_root.parent, root)

            promoted = promote_scan_scope_to_repository_root(scope)
            self.assertEqual(promoted.scan_scope, promoted.repository_root)
            _assert_same_path(self, scope.scan_scope, nested)  # immutable original

    def test_manual_scope_rejects_scan_scope_outside_project_root(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "project"
            outside = base / "outside"
            root.mkdir()
            outside.mkdir()
            with self.assertRaises(ScopePathError):
                manual_repository_scope(root, outside)


class HandoffPathTests(unittest.TestCase):
    def test_default_and_nested_relative_handoff_paths_resolve_inside_root(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"
            root.mkdir()
            default = resolve_handoff_root(root)
            nested = resolve_handoff_root(root, "audit/handoff")
            self.assertEqual(default.name, "ai-code-slices")
            _assert_same_path(self, default.parent, root)
            self.assertEqual(nested.name, "handoff")
            self.assertEqual(nested.parent.name, "audit")
            _assert_same_path(self, nested.parent.parent, root)

    def test_handoff_rejects_empty_absolute_drive_unc_traversal_and_root(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"
            root.mkdir()
            invalid = (
                "",
                "   ",
                ".",
                "./handoff",
                "../handoff",
                "a/../../outside",
                "/tmp/outside",
                "C:\\temp\\handoff",
                "C:handoff",
                "\\\\server\\share\\handoff",
                "//server/share/handoff",
                "a/",
                "a//b",
                "a/\x00b",
                "a/\x1fb",
                "a/.git",
                ".GIT/objects",
            )
            for value in invalid:
                with self.subTest(value=value):
                    with self.assertRaises(ScopePathError):
                        resolve_handoff_root(root, value)

    def test_handoff_rejects_reserved_windows_device_names(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for device in ("CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))):
                with self.subTest(device=device):
                    with self.assertRaises(ScopePathError):
                        resolve_handoff_root(root, f"reports/{device}.txt")

    def test_handoff_rejects_windows_invalid_characters_and_trailing_dot_space(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for invalid in ("bad:name", "bad?name", "name.", "name "):
                with self.subTest(invalid=invalid):
                    with self.assertRaises(ScopePathError):
                        resolve_handoff_root(root, invalid)

    def test_handoff_rejects_symlink_or_junction_components(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "repo"
            root.mkdir()
            outside = base / "outside"
            outside.mkdir()
            _make_symlink(outside, root / "escape")
            with self.assertRaises(ScopePathError):
                resolve_handoff_root(root, "escape/handoff")
            with self.assertRaises(ScopePathError):
                resolve_handoff_root(root, "escape")

    def test_handoff_root_and_its_ancestors_must_not_be_reparse_points(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            real_root = base / "real"
            real_root.mkdir()
            alias = base / "alias"
            _make_symlink(real_root, alias)
            with self.assertRaises(ScopePathError):
                resolve_handoff_root(alias)

    def test_case_insensitive_collision_helper_and_resolver(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "Riri-AI-Handoff").mkdir()
            collision = find_case_insensitive_collision(root, "riri-ai-handoff")
            self.assertEqual(collision.name, "Riri-AI-Handoff")
            _assert_same_path(self, collision, root / "Riri-AI-Handoff")
            self.assertTrue(has_case_insensitive_collision(root, "riri-ai-handoff"))
            with self.assertRaises(ScopePathError):
                resolve_handoff_root(root, "riri-ai-handoff")

    def test_exact_existing_handoff_directory_is_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            existing = root / DEFAULT_HANDOFF_REL
            existing.mkdir()
            _assert_same_path(self, resolve_handoff_root(root), existing)


class RelativePathAndIdTests(unittest.TestCase):
    def test_repo_relative_paths_are_posix_and_reject_outside_or_root(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"
            source = root / "src" / "module.py"
            source.parent.mkdir(parents=True)
            source.write_text("pass\n", encoding="utf-8")
            relative = to_repo_relative_posix(source, root)
            self.assertEqual(relative, "src/module.py")
            self.assertNotIn("\\", relative)
            self.assertFalse(relative.startswith("/"))
            self.assertNotRegex(relative, r"^[A-Za-z]:")
            with self.assertRaises(ScopePathError):
                to_repo_relative_posix(root, root)
            with self.assertRaises(ScopePathError):
                to_repo_relative_posix(Path(temporary) / "outside.py", root)

    def test_stable_ids_are_deterministic_case_collision_safe_and_bounded(self) -> None:
        lower = make_stable_source_id("src/Thing.py")
        self.assertEqual(lower, make_stable_source_id("src/Thing.py"))
        upper = make_stable_source_id("src/thing.py")
        self.assertNotEqual(lower.casefold(), upper.casefold())
        self.assertLessEqual(len(lower), MAX_STABLE_SOURCE_ID_LENGTH)
        self.assertLessEqual(len(upper), MAX_STABLE_SOURCE_ID_LENGTH)

    def test_stable_ids_sanitize_invalid_characters_and_reserved_names(self) -> None:
        cases = ("CON", "CON.txt", "NUL.py", "COM1.json", "src/NUL.txt", "src/bad:name.py", "\u6df1\u3044/\u30d1\u30b9/\u30d5\u30a1\u30a4\u30eb.py")
        for source in cases:
            with self.subTest(source=source):
                stable_id = make_stable_source_id(source)
                self.assertLessEqual(len(stable_id), MAX_STABLE_SOURCE_ID_LENGTH)
                self.assertRegex(stable_id, r"^[A-Za-z0-9._-]+$")
                self.assertFalse(stable_id.endswith((".", " ")))
                self.assertNotRegex(stable_id, r"^(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)")

    def test_stable_ids_truncate_deep_long_paths_without_losing_hash_disambiguator(self) -> None:
        deep_path = "/".join(["very-long-directory-name"] * 30 + ["source-file-name.py"])
        stable_id = make_stable_source_id(deep_path)
        self.assertLessEqual(len(stable_id), MAX_STABLE_SOURCE_ID_LENGTH)
        self.assertRegex(stable_id, r"--[0-9a-f]{16}$")
        self.assertNotEqual(stable_id, make_stable_source_id(deep_path + "x"))

    def test_stable_id_requires_strict_repo_relative_posix_syntax(self) -> None:
        for invalid in ("", "/absolute/file.py", "C:/drive/file.py", "../outside.py", "a/../b.py", "a\\b.py", "a//b.py", "a/\x00b.py"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ScopePathError):
                    make_stable_source_id(invalid)

    def test_v2_2_folder_names_prefixless_guards_and_symmetric_collisions(self) -> None:
        from riri_splitter.repo_scope import (
            V2_2_MAP_SENTINEL,
            V2_2_POINTER_SENTINEL,
            make_v2_2_folder_names,
        )

        self.assertEqual(V2_2_MAP_SENTINEL, "# AI Code Slices Map")
        self.assertEqual(V2_2_POINTER_SENTINEL, "# AI Code Slices")

        # s_ guard: Windows reserved (incl. CON.foo), ^\d\d_, packs, meta filenames, dotfiles
        guarded = make_v2_2_folder_names([
            "core/story_ast.py",
            "CON.py",
            "CON.foo.py",
            "00_init.py",
            "02_mod.py",
            "packs.py",
            "00_MAP.md.py",
            ".hidden",
            "1.py",
            "2.py",
            "exclusions.json.py",
            "README.md.py",
        ])
        self.assertEqual(guarded["core/story_ast.py"], "core__story_ast")
        self.assertEqual(guarded["CON.py"], "s_CON")
        self.assertEqual(guarded["CON.foo.py"], "s_CON.foo")
        self.assertEqual(guarded["00_init.py"], "s_00_init")
        self.assertEqual(guarded["02_mod.py"], "s_02_mod")
        self.assertEqual(guarded["packs.py"], "s_packs")
        self.assertEqual(guarded["00_MAP.md.py"], "s_00_MAP.md")
        self.assertEqual(guarded["1.py"], "s_1")
        self.assertEqual(guarded["2.py"], "s_2")
        self.assertEqual(guarded["exclusions.json.py"], "s_exclusions.json")
        self.assertEqual(guarded["README.md.py"], "s_README.md")
        self.assertTrue(guarded[".hidden"].startswith("s_") or not guarded[".hidden"].startswith("."))

        # Symmetric collision disambiguation: _<ext> first, then _<4hex>
        ext_coll = make_v2_2_folder_names(["app.py", "app.ts"])
        self.assertEqual(ext_coll["app.py"], "app_py")
        self.assertEqual(ext_coll["app.ts"], "app_ts")

        case_coll = make_v2_2_folder_names(["Foo.py", "foo.py"])
        self.assertNotEqual(case_coll["Foo.py"].casefold(), case_coll["foo.py"].casefold())
        self.assertRegex(case_coll["Foo.py"], r"^Foo_[0-9a-f]{4}$")
        self.assertRegex(case_coll["foo.py"], r"^foo_[0-9a-f]{4}$")

        # 48-char truncation collision stays bounded <= 48 and symmetric
        p1 = "a" * 45 + "/mod_one.py"
        p2 = "a" * 45 + "/mod_two.py"
        trunc = make_v2_2_folder_names([p1, p2], max_slug_length=48)
        self.assertLessEqual(len(trunc[p1]), 48)
        self.assertLessEqual(len(trunc[p2]), 48)
        self.assertNotEqual(trunc[p1].casefold(), trunc[p2].casefold())
        self.assertRegex(trunc[p1], r"_[0-9a-f]{4}$")
        self.assertRegex(trunc[p2], r"_[0-9a-f]{4}$")

    @unittest.skipUnless(sys.platform == "darwin", "macOS system root aliases are platform-specific")
    def test_verified_macos_os_root_aliases_are_the_only_allowed_symlinks(self) -> None:
        for path in (Path("/var"), Path("/tmp"), Path("/etc")):
            self.assertTrue(is_verified_macos_root_symlink(path))
        _assert_no_reparse_points_in_path("/var/tmp")
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            target = base / "target"
            target.mkdir()
            alias = base / "user-link"
            alias.symlink_to(target, target_is_directory=True)
            self.assertFalse(is_verified_macos_root_symlink(alias))
            with self.assertRaises(ScopePathError):
                manual_repository_scope(alias, handoff_rel="ai-code-slices")


if __name__ == "__main__":
    unittest.main()
