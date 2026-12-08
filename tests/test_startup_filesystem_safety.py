from __future__ import annotations

import ast
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
import sys
import types

from riri_splitter import engine as riri_engine
from riri_splitter.estimator import estimate_source
from riri_splitter.profiles import load_store


class StartupAndFilesystemSafetyTests(unittest.TestCase):
    def test_windows_launchers_are_at_repository_root(self) -> None:
        root = Path(__file__).resolve().parents[1]
        for name in ("run_gui.vbs", "run_gui.bat", "run_cli.bat"):
            self.assertTrue((root / name).is_file(), name)
        self.assertFalse((root / "launchers").exists())

    def test_runtime_modules_are_packaged_outside_repository_root(self) -> None:
        root = Path(__file__).resolve().parents[1]
        self.assertTrue((root / "src" / "riri_splitter" / "engine.py").is_file())
        self.assertTrue((root / "src" / "riri_splitter" / "gui.py").is_file())
        self.assertFalse((root / "riri_engine.py").exists())
        self.assertFalse((root / "riri_gui.py").exists())

    def test_bootstrap_defers_dashboard_import_until_after_initial_window(self) -> None:
        root = Path(__file__).resolve().parents[1]
        path = root / "src" / "riri_splitter" / "bootstrap.py"
        source = path.read_text(encoding="utf-8")
        module = ast.parse(source)
        top_level_imports = {
            node.module for node in module.body
            if isinstance(node, ast.ImportFrom)
        }
        self.assertNotIn("gui", top_level_imports)
        self.assertTrue(any(
            isinstance(node, ast.ImportFrom) and node.module == "gui"
            for node in ast.walk(module)
        ))
        self.assertIn("root.after(80, mount_dashboard)", source)

    def test_gui_does_not_eagerly_import_engine_or_estimator(self) -> None:
        gui_path = Path(__file__).resolve().parents[1] / "src" / "riri_splitter" / "gui.py"
        module = ast.parse(gui_path.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in module.body:
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)

        self.assertNotIn("engine", imported)
        self.assertNotIn("estimator", imported)
        self.assertNotIn("repo_doc_banner", imported)
        self.assertIn("extensions", imported)

    def test_missing_profile_store_is_first_run_and_writable(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = load_store(Path(folder) / "profiles.json")
        self.assertTrue(store["_store_writable"])
        self.assertEqual(store["_store_error"], "")
        self.assertEqual(len(store["profiles"]), 5)

    def test_malformed_profile_store_is_read_only_and_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "profiles.json"
            original = b'{"store_version": 1, "profiles": [broken'
            path.write_bytes(original)

            store = load_store(path)

            self.assertFalse(store["_store_writable"])
            self.assertIn("invalid or unsupported", store["_store_error"])
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(len(store["profiles"]), 5)

    def test_unsupported_profile_schema_is_read_only_and_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "profiles.json"
            original = b'{"store_version": 999, "profiles": []}'
            path.write_bytes(original)

            store = load_store(path)

            self.assertFalse(store["_store_writable"])
            self.assertIn("Unsupported profile store", store["_store_error"])
            self.assertEqual(path.read_bytes(), original)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO special files are only available on Unix")
    def test_scanner_excludes_fifo_even_when_extension_matches(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            regular = root / "valid.py"
            regular.write_text("value = 1\n", encoding="utf-8")
            fifo = root / "named-pipe.py"
            os.mkfifo(fifo)

            files, _report = riri_engine.scan_source_files(
                root, None, recursive=True, extensions={".py"}, filter_extensions=True,
            )

            self.assertEqual(files, [regular])

    def test_scanner_reports_file_metadata_errors_instead_of_silently_skipping(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            regular = root / "valid.py"
            regular.write_text("value = 1\\n", encoding="utf-8")
            inaccessible = root / "unreadable.py"
            inaccessible.write_text("secret = 1\\n", encoding="utf-8")
            original_lstat = Path.lstat

            def selective_lstat(path: Path):
                if path == inaccessible:
                    raise PermissionError("simulated metadata access denial")
                return original_lstat(path)

            with mock.patch.object(Path, "lstat", autospec=True, side_effect=selective_lstat):
                files, report = riri_engine.scan_source_files(
                    root, None, recursive=True, extensions={".py"}, filter_extensions=True,
                )

            self.assertEqual(files, [regular])
            self.assertEqual(len(report["errors"]), 1)
            self.assertIn("unreadable.py", report["errors"][0])
            self.assertIn("simulated metadata access denial", report["errors"][0])

    def test_reparse_point_scan_fails_closed_when_a_subdirectory_cannot_be_read(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            def inaccessible_walk(_root, **kwargs):
                kwargs["onerror"](PermissionError("simulated directory access denial"))
                return
                yield  # pragma: no cover

            with mock.patch.object(riri_engine.os, "walk", side_effect=inaccessible_walk):
                with self.assertRaisesRegex(PermissionError, "simulated directory access denial"):
                    riri_engine._contains_reparse_point(root)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO special files are only available on Unix")
    def test_direct_fifo_input_is_rejected_without_blocking(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            fifo = Path(folder) / "named-pipe.py"
            os.mkfifo(fifo)

            result = riri_engine.split_one(
                fifo, Path(folder) / "output", Path(folder),
                SimpleNamespace(max_file_mb=128),
            )

            self.assertEqual(result["status"], "skipped")
            self.assertEqual(result["reason"], "not a regular file")

    def test_clean_aborts_without_deleting_when_directory_scan_is_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "output"
            root.mkdir()
            riri_engine._ensure_output_root(root)
            protected = root / "module_part"
            protected.mkdir()
            sentinel = protected / "keep.txt"
            sentinel.write_text("preserve", encoding="utf-8")

            def inaccessible_walk(_root, **kwargs):
                kwargs["onerror"](PermissionError("simulated clean scan denial"))
                return
                yield  # pragma: no cover

            with mock.patch.object(riri_engine.os, "walk", side_effect=inaccessible_walk):
                code = riri_engine.cmd_clean(SimpleNamespace(
                    output_root=str(root), delete_modified=False, yes=True,
                ))

            self.assertEqual(code, 1)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "preserve")

    def test_clean_aborts_without_deleting_when_part_reparse_scan_fails(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "module.py"
            source.write_text("".join(f"value_{i} = {i}\n" for i in range(40)), encoding="utf-8")
            output = root / "output"
            code = riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "6", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0",
            ])
            self.assertEqual(code, 0)
            part_dir = output / "module_part"
            self.assertTrue(part_dir.is_dir())
            sentinel = part_dir / "P01_module_L1-L6.py"
            if not sentinel.exists():
                sentinel = next(part_dir.glob("P*.py"))
            original = sentinel.read_bytes()

            with mock.patch.object(
                riri_engine, "_contains_reparse_point",
                side_effect=PermissionError("simulated nested metadata denial"),
            ):
                clean_code = riri_engine.cmd_clean(SimpleNamespace(
                    output_root=str(output), delete_modified=True, yes=True,
                ))

            self.assertEqual(clean_code, 1)
            self.assertEqual(sentinel.read_bytes(), original)

    def test_clean_preserves_part_with_nul_manifest_filename_without_crashing(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "module.py"
            source.write_text(
                "".join(f"value_{index} = {index}\n" for index in range(40)),
                encoding="utf-8",
            )
            output = root / "output"
            code = riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "6", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0",
            ])
            self.assertEqual(code, 0)

            part_dir = output / "module_part"
            manifest_path = part_dir / riri_engine.SOURCE_MANIFEST
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["parts"][0]["filename"] = "bad\x00name.py"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            clean_code = riri_engine.cmd_clean(SimpleNamespace(
                output_root=str(output), delete_modified=False, yes=True,
            ))

            self.assertEqual(clean_code, 0)
            self.assertTrue(part_dir.is_dir(), "invalid metadata must never authorize deletion")


    def test_explicit_utf16_without_bom_splits_and_verifies(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "utf16.txt"
            output = root / "output"
            original = "".join(f"line_{index} = {index}\n" for index in range(40)).encode("utf-16-le")
            source.write_bytes(original)

            self.assertFalse(riri_engine._is_binary(original, "utf-16-le"))
            code = riri_engine.main([
                "split", str(source), "--output", str(output),
                "--encoding", "utf-16-le",
                "--max-lines", "6", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0",
            ])

            self.assertEqual(code, 0)
            part_dir = output / "utf16_part"
            self.assertTrue(part_dir.is_dir())
            parts = sorted(part_dir.glob("*.txt"))
            self.assertGreater(len(parts), 1)
            self.assertEqual(b"".join(path.read_bytes() for path in parts), original)
            self.assertEqual(riri_engine.main(["verify", str(part_dir)]), 0)

    def test_estimator_accepts_explicit_utf16_without_bom(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "utf16.txt"
            source.write_bytes("".join(f"line_{index} = {index}\n" for index in range(20)).encode("utf-16-le"))
            settings = {
                "extensions": ".txt",
                "filter_extensions": True,
                "include_subfolders": True,
                "extended_context": False,
                "ignore_patterns": "",
                "max_file_mb": 128,
                "max_lines": 6,
                "max_bytes_kb": 64,
                "max_tokens": 9000,
                "threshold_lines": 1,
                "threshold_bytes_kb": 0,
                "target_parts": 4,
                "strategy": "max_budget",
                "include_sensitive": False,
                "encoding": "utf-16-le",
                "context_lines": 0,
            }

            result = estimate_source(source, root / "output", settings)

            self.assertEqual(result["files"], 1)
            self.assertGreater(result["tokens"], 0)


    def test_interactive_source_selection_preserves_symlink_path(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "real-source.py"
            target.write_text("value = 1\\n", encoding="utf-8")
            link = root / "source-link.py"
            try:
                link.symlink_to(target)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Could not create a file symlink: {exc}")

            with mock.patch("builtins.input", return_value=""):
                selected = riri_engine._choose_source(link)

            self.assertEqual(selected, link.absolute())
            self.assertTrue(selected.is_symlink())

    def test_interactive_output_selection_preserves_symlink_path(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "module.py"
            source.write_text("value = 1\\n", encoding="utf-8")
            target = root / "external-output"
            target.mkdir()
            link = root / "output-link"
            try:
                link.symlink_to(target, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Could not create a directory symlink: {exc}")

            with mock.patch("builtins.input", return_value=str(link)):
                selected = riri_engine._choose_output(source)

            self.assertEqual(selected, link.absolute())
            self.assertTrue(selected.is_symlink())

    def test_file_picker_preserves_symlink_path(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "real-source.py"
            target.write_text("value = 1\\n", encoding="utf-8")
            link = root / "source-link.py"
            try:
                link.symlink_to(target)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Could not create a file symlink: {exc}")

            class FakeRoot:
                def withdraw(self): pass
                def attributes(self, *_args): pass
                def destroy(self): pass

            fake_tk = types.ModuleType("tkinter")
            fake_tk.Tk = FakeRoot
            fake_dialog = types.ModuleType("tkinter.filedialog")
            fake_dialog.askopenfilename = lambda **_kwargs: str(link)
            fake_dialog.askdirectory = lambda **_kwargs: str(root)
            fake_tk.filedialog = fake_dialog
            with mock.patch.dict(sys.modules, {
                "tkinter": fake_tk,
                "tkinter.filedialog": fake_dialog,
            }):
                selected = riri_engine._browse_path("file")

            self.assertEqual(selected, link.absolute())
            self.assertTrue(selected.is_symlink())

    def test_gui_path_settings_do_not_stat_user_paths_on_tk_thread(self) -> None:
        root = Path(__file__).resolve().parents[1]
        gui = ast.parse((root / "src" / "riri_splitter" / "gui.py").read_text(encoding="utf-8"))
        methods = {
            node.name: node for node in ast.walk(gui)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        guarded = {
            "_read_settings", "_engine_args", "_clean", "_output_initial_dir",
            "_handle_drop", "_join", "_drain_messages",
        }

        for name in guarded:
            with self.subTest(method=name):
                method = methods[name]
                calls = [
                    node.func.attr
                    for node in ast.walk(method)
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                ]
                self.assertFalse(
                    {"is_dir", "is_file", "exists", "resolve", "stat"}.intersection(calls),
                    f"{name} performs synchronous filesystem checks",
                )

        settings_source = (root / "src" / "riri_splitter" / "gui.py").read_text(encoding="utf-8")
        self.assertIn('self._source_kind == "checking"', settings_source)
        self.assertIn('"source_kind": self._source_kind', settings_source)
        self.assertIn('threading.Thread(target=worker, daemon=True).start()', settings_source)


    def test_gui_spools_engine_logs_and_exports_complete_history(self) -> None:
        root = Path(__file__).resolve().parents[1]
        source = (root / "src" / "riri_splitter" / "gui.py").read_text(encoding="utf-8")
        self.assertIn("self.history.append(line.rstrip", source)
        self.assertIn("self.history.read_new(limit=500)", source)
        self.assertIn("self.history.write_to(handle)", source)
        self.assertIn("self.history.close()", source)
        self.assertNotIn('self.messages.put(("log"', source)
        self.assertIn("MAX_LOG_LINES = 10000", source)

    def test_bootstrap_passes_startup_message_without_sync_fs_or_subprocess_calls(self) -> None:
        root = Path(__file__).resolve().parents[1]
        source = (root / "src" / "riri_splitter" / "bootstrap.py").read_text(encoding="utf-8")
        module = ast.parse(source)

        imported: set[str] = set()
        for node in ast.walk(module):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        self.assertNotIn("subprocess", imported)

        forbidden_fs_calls = {
            "is_dir", "is_file", "exists", "stat", "lstat",
            "walk", "scandir", "listdir", "glob", "rglob",
        }
        attr_calls = {
            node.func.attr
            for node in ast.walk(module)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        self.assertFalse(
            forbidden_fs_calls.intersection(attr_calls),
            f"bootstrap.py performs synchronous filesystem stat/scan calls: {forbidden_fs_calls.intersection(attr_calls)}",
        )

        dashboard_calls = [
            node for node in ast.walk(module)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "RiriDashboard"
        ]
        self.assertEqual(len(dashboard_calls), 1)
        kw_names = {kw.arg for kw in dashboard_calls[0].keywords if kw.arg}
        self.assertIn("startup_message", kw_names)

    def test_startup_greeting_and_repo_estimate_paths_avoid_sync_fs_and_subprocess(self) -> None:
        root = Path(__file__).resolve().parents[1]
        gui_tree = ast.parse((root / "src" / "riri_splitter" / "gui.py").read_text(encoding="utf-8"))
        dashboard_cls = next(
            node for node in gui_tree.body
            if isinstance(node, ast.ClassDef) and node.name == "RiriDashboard"
        )
        methods = {
            node.name: node
            for node in dashboard_cls.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }

        forbidden_calls = {
            "is_dir", "is_file", "exists", "resolve", "stat", "lstat",
            "walk", "scandir", "listdir", "glob", "rglob",
            "Popen", "run", "call", "check_call", "check_output",
        }
        for name in ("__init__", "_build", "_show_repo_estimate", "_select_main_tab"):
            with self.subTest(method=name):
                method = methods[name]
                attr_calls = {
                    node.func.attr
                    for node in ast.walk(method)
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                }
                self.assertFalse(
                    forbidden_calls.intersection(attr_calls),
                    f"RiriDashboard.{name} performs forbidden sync FS/subprocess calls: {forbidden_calls.intersection(attr_calls)}",
                )
                for node in ast.walk(method):
                    if isinstance(node, ast.Name):
                        self.assertNotEqual(node.id, "subprocess", f"RiriDashboard.{name} references subprocess")

        init_args = [arg.arg for arg in methods["__init__"].args.args]
        self.assertIn("startup_message", init_args)

        show_repo_body = methods["_show_repo_estimate"].body
        self.assertTrue(show_repo_body)
        final_stmt = show_repo_body[-1]
        self.assertIsInstance(final_stmt, ast.Expr)
        self.assertIsInstance(final_stmt.value, ast.Call)
        self.assertIsInstance(final_stmt.value.func, ast.Attribute)
        self.assertEqual(final_stmt.value.func.attr, "_select_main_tab")
        self.assertEqual(len(final_stmt.value.args), 1)
        self.assertIsInstance(final_stmt.value.args[0], ast.Constant)
        self.assertEqual(final_stmt.value.args[0].value, "estimate")


if __name__ == "__main__":
    unittest.main()
