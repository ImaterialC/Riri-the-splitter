from __future__ import annotations

import argparse
import contextlib
import io
import json
import shutil
import sys
import tempfile
import time
import unittest
import warnings
from unittest import mock
from unittest.mock import patch
from pathlib import Path

from riri_splitter import engine as riri_engine


class EngineWorkflowTests(unittest.TestCase):
    @staticmethod
    def _source_index_file(part_dir: Path) -> Path:
        candidates = sorted(part_dir.glob("0_INDEX_*.md"))
        return candidates[0] if candidates else part_dir / "INDEX.md"

    @staticmethod
    def _project_index_file(root: Path) -> Path:
        candidates = sorted(root.glob("0_INDEX_*.md"))
        return candidates[0] if candidates else root / "INDEX.md"

    @staticmethod
    def _write_crlf(path: Path, content: str) -> None:
        normalized = content.replace("\r\n", "\n").replace("\r", "\n")
        path.write_bytes(normalized.replace("\n", "\r\n").encode("utf-8"))

    def test_txt_analysis_materializes_physical_lines_only_once(self) -> None:
        text = "paragraph\n\n" * 250 + "final paragraph\n"
        with patch.object(
            riri_engine, "physical_lines", wraps=riri_engine.physical_lines
        ) as line_builder:
            analysis = riri_engine.analyse_source(text, Path("notes.txt"))
        self.assertIsNotNone(analysis)
        self.assertEqual(line_builder.call_count, 1)

    def test_giant_single_line_atomization_bounds_token_probe_slices(self) -> None:
        text = "x" * 5000
        original_token_counter = riri_engine.rough_tokens
        probed_lengths: list[int] = []

        def tracked_token_counter(value: str) -> int:
            probed_lengths.append(len(value))
            return original_token_counter(value)

        with patch.object(riri_engine, "rough_tokens", side_effect=tracked_token_counter):
            atoms = riri_engine.make_atoms(
                text, "utf-8", b"", max_bytes=128, max_tokens=9000,
            )

        self.assertTrue(probed_lengths)
        self.assertLessEqual(max(probed_lengths), 128)
        self.assertEqual(b"".join(atom.data for atom in atoms), text.encode("utf-8"))

    def test_max_budget_partition_stops_at_safe_transition_limit(self) -> None:
        source_text = "value_1 = 1\nvalue_2 = 2\nvalue_3 = 3\n"
        analysis = riri_engine.analyse_source(source_text, Path("sample.py"))
        atoms = riri_engine.make_atoms(source_text, "utf-8", b"", 4096, 9000)
        with patch.object(riri_engine, "MAX_BUDGET_DP_TRANSITIONS", 1):
            with self.assertRaisesRegex(RuntimeError, "safe work limit"):
                riri_engine.make_partition(
                    atoms, analysis, max_lines=1, max_bytes=4096, max_tokens=9000,
                )

    def test_single_over_budget_atom_is_a_lossless_diagnostic_part(self) -> None:
        text = "def large_unit():\n    return 'payload'\n"
        data = text.encode("utf-8")
        token_count = riri_engine.rough_tokens(text)
        analysis = riri_engine.analyse_python(text)
        for reason, limits in (
            ("bytes", (10, len(data) - 1, 100)),
            ("tokens", (10, len(data) + 1, token_count - 1)),
            ("lines", (1, len(data) + 1, token_count + 1)),
        ):
            with self.subTest(reason=reason):
                atom = riri_engine.Atom(
                    text, data, 1, 2, 1, 1, 0, len(data), token_count,
                )
                diagnostics: list[str] = []
                ranges = riri_engine.make_partition(
                    [atom], analysis, *limits, progress=diagnostics.append,
                )
                self.assertEqual([(start, end) for start, end, _before, _after in ranges], [(0, 1)])
                self.assertEqual(b"".join(atom.data for atom in [atom]), data)
                self.assertEqual(ranges[0][2:], ("over_budget_single_atom", "over_budget_single_atom"))
                self.assertTrue(any("indivisible atom(s) exceed" in item for item in diagnostics))

    def test_split_round_trips_single_unicode_atom_above_byte_budget(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "symbol.txt"
            output = base / "generated"
            source_bytes = "😀".encode("utf-8")
            source.write_bytes(source_bytes)
            log = io.StringIO()
            with contextlib.redirect_stdout(log):
                code = riri_engine.main([
                    "split", str(source), "--output", str(output),
                    "--max-lines", "1", "--max-bytes", "1", "--max-tokens", "100",
                    "--threshold-lines", "0", "--threshold-bytes", "0", "--compact-output",
                ])

            self.assertEqual(code, 0, log.getvalue())
            part_dir = output / "symbol_part"
            source_parts = sorted(part_dir.glob("P*.txt"))
            self.assertEqual(len(source_parts), 1)
            self.assertEqual(source_parts[0].read_bytes(), source_bytes)
            self.assertIn("indivisible source atom above a configured part budget", log.getvalue())
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(riri_engine.main(["verify", str(part_dir)]), 0)

    def test_twelve_thousand_atom_partition_is_bounded_and_lossless(self) -> None:
        count = 12_000
        atoms = [
            riri_engine.Atom(
                "x\n", b"x\n", index + 1, index + 1, 1, 2,
                index * 2, (index + 1) * 2, 1,
            )
            for index in range(count)
        ]
        analysis = riri_engine.Analysis("text", "ok", "", {}, [], [], [], [], [])
        started = time.perf_counter()
        ranges = riri_engine.make_partition(
            atoms, analysis, max_lines=40, max_bytes=512, max_tokens=256,
        )
        elapsed = time.perf_counter() - started

        self.assertLess(elapsed, 5.0, f"bounded 12k-atom partition took {elapsed:.2f}s")
        self.assertGreater(len(ranges), 1)
        self.assertEqual(ranges[0][0], 0)
        self.assertEqual(ranges[-1][1], count)
        self.assertTrue(all(left[1] == right[0] for left, right in zip(ranges, ranges[1:])))
        self.assertEqual(
            b"".join(atom.data for start, end, _before, _after in ranges for atom in atoms[start:end]),
            b"x\n" * count,
        )

    def test_scan_skips_casefolded_default_ignored_directory_names(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "Node_Modules").mkdir()
            (root / "__PYCACHE__").mkdir()
            (root / "src").mkdir()
            (root / "Node_Modules" / "ignored.py").write_text("x = 1\n", encoding="utf-8")
            (root / "__PYCACHE__" / "ignored.py").write_text("x = 2\n", encoding="utf-8")
            (root / "src" / "kept.py").write_text("x = 3\n", encoding="utf-8")

            files, _report = riri_engine.scan_source_files(
                root, None, extensions={".py"}, filter_extensions=True,
            )
            self.assertEqual({path.relative_to(root).as_posix() for path in files}, {"src/kept.py"})

    def test_writable_rmtree_uses_version_compatible_callback_without_deprecation(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "tree"
            target.mkdir()
            (target / "file.txt").write_text("remove", encoding="utf-8")
            original_rmtree = shutil.rmtree
            calls: list[dict[str, object]] = []

            def capture_rmtree(path, **kwargs):
                calls.append(kwargs)
                return original_rmtree(path, **kwargs)

            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always", DeprecationWarning)
                with mock.patch.object(riri_engine.shutil, "rmtree", side_effect=capture_rmtree):
                    riri_engine._rmtree_writable(target)

            self.assertFalse(target.exists())
            callback_name = "onexc" if sys.version_info >= (3, 12) else "onerror"
            self.assertIn(callback_name, calls[0])
            self.assertFalse([item for item in caught if issubclass(item.category, DeprecationWarning)])

    def test_collect_targets_reports_incremental_scan_progress(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "source"
            nested = source / "nested"
            nested.mkdir(parents=True)
            (source / "top.py").write_text("value = 1\n", encoding="utf-8")
            (nested / "child.py").write_text("value = 2\n", encoding="utf-8")
            args = riri_engine.build_parser().parse_args([
                "split", str(source), "--extensions", ".py",
            ])
            args.extensions = {".py"}
            messages: list[str] = []
            files, input_root = riri_engine.collect_targets(
                source, base / "output", args, progress=messages.append,
            )
            self.assertEqual(
                {path.relative_to(source).as_posix() for path in files},
                {"top.py", "nested/child.py"},
            )
            self.assertEqual(input_root, source)
            self.assertTrue(any("Visited 1 directories" in item for item in messages))
            self.assertTrue(any("Complete:" in item for item in messages))

    def test_split_help_formats_literal_semantic_overshoot_percent(self) -> None:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            with self.assertRaises(SystemExit) as raised:
                riri_engine.build_parser().parse_args(["split", "--help"])

        self.assertEqual(raised.exception.code, 0)
        rendered_help = " ".join(output.getvalue().split())
        self.assertIn(
            f"+{riri_engine.SEMANTIC_LINE_OVERSHOOT_PERCENT}% lines",
            rendered_help,
        )

    def test_max_budget_keeps_complete_structural_function_within_ten_percent(self) -> None:
        large_function_lines = 632
        trailing_function_lines = 60
        source_text = (
            "def on_replace_all():\n"
            + "    value = 1\n" * (large_function_lines - 1)
            + "def trailing_work():\n"
            + "    value = 2\n" * (trailing_function_lines - 1)
        )
        analysis = riri_engine.analyse_python(source_text)
        atoms = riri_engine.make_atoms(source_text, "utf-8", b"", 64 * 1024, 9000)

        ranges = riri_engine.make_partition(
            atoms, analysis, max_lines=600, max_bytes=64 * 1024, max_tokens=9000,
        )
        projected = [
            (atoms[start].line_start, atoms[end - 1].line_end)
            for start, end, _before, _after in ranges
        ]
        self.assertIn((1, large_function_lines), projected)
        self.assertTrue(all(end - start + 1 <= 660 for start, end in projected))

    def test_exact_parts_keep_the_configured_line_limit_strict(self) -> None:
        source_text = (
            "def on_replace_all():\n"
            + "    value = 1\n" * 631
            + "def trailing_work():\n"
            + "    value = 2\n" * 59
        )
        analysis = riri_engine.analyse_python(source_text)
        atoms = riri_engine.make_atoms(source_text, "utf-8", b"", 64 * 1024, 9000)

        ranges = riri_engine.make_partition(
            atoms, analysis, max_lines=600, max_bytes=64 * 1024, max_tokens=9000,
            target_parts=2,
        )
        line_counts = [
            atoms[end - 1].line_end - atoms[start].line_start + 1
            for start, end, _before, _after in ranges
        ]
        self.assertEqual(len(ranges), 2)
        self.assertTrue(all(count <= 600 for count in line_counts))

    def test_semantic_line_tolerance_never_relaxes_token_budget(self) -> None:
        source_text = (
            "def on_replace_all():\n"
            + "    value = 12345678901234567890\n" * 631
            + "def trailing_work():\n"
            + "    value = 2\n" * 59
        )
        analysis = riri_engine.analyse_python(source_text)
        atoms = riri_engine.make_atoms(source_text, "utf-8", b"", 64 * 1024, 1000)

        ranges = riri_engine.make_partition(
            atoms, analysis, max_lines=600, max_bytes=64 * 1024, max_tokens=1000,
        )
        self.assertGreater(len(ranges), 1)
        for start, end, _before, _after in ranges:
            self.assertLessEqual(sum(atom.token_estimate for atom in atoms[start:end]), 1000)

    def test_count_aware_part_filename_width(self) -> None:
        source = Path("module.py")
        self.assertEqual(
            riri_engine._part_source_filename(source, 1, 9, 1, 60),
            "P1L1-60_module.py",
        )
        self.assertEqual(
            riri_engine._part_source_filename(source, 10, 10, 541, 600),
            "P10L541-600_module.py",
        )
        self.assertEqual(
            riri_engine._part_source_filename(source, 1, 10, 1, 60),
            "P01L1-60_module.py",
        )
        self.assertEqual(
            riri_engine._part_source_filename(source, 100, 100, 5941, 6000),
            "P100L5941-6000_module.py",
        )
        self.assertEqual(
            riri_engine._part_source_filename(source, 1, 100, 1, 60),
            "P001L1-60_module.py",
        )
        self.assertEqual(
            riri_engine._part_source_filename(source, 1000, 1000, 59941, 60000),
            "P1000L59941-60000_module.py",
        )
        self.assertEqual(
            riri_engine._part_source_filename(source, 1, 1000, 1, 60),
            "P0001L1-60_module.py",
        )
        self.assertEqual(
            riri_engine._part_context_filename("P01L1-397_misora.py"),
            "P01L1-397_misora.md",
        )
        self.assertEqual(
            riri_engine._part_context_filename("P01L1-397_notes.md"),
            "P01L1-397_notes.md.context.md",
        )

    def test_large_default_budget_partition_uses_bounded_candidate_planner(self) -> None:
        line_count = 26_543
        source_text = "value = 1\n" * line_count
        lines = riri_engine.physical_lines(source_text)
        atoms = riri_engine.make_atoms(
            source_text, "utf-8", b"", max_bytes=64 * 1024, max_tokens=20_000,
            lines=lines,
        )
        analysis = riri_engine.analyse_source(source_text, Path("large.txt"))
        progress: list[str] = []

        ranges = riri_engine.make_partition(
            atoms, analysis, max_lines=1_400, max_bytes=64 * 1024,
            max_tokens=20_000, progress=progress.append,
        )

        self.assertGreater(len(ranges), 1)
        self.assertTrue(any("Large-source planner enabled" in item for item in progress))
        completion = next(item for item in progress if "bounded planner complete" in item)
        transitions = int(completion.split(": ", 1)[1].split(" ", 1)[0].replace(",", ""))
        self.assertLessEqual(
            transitions,
            line_count * riri_engine.MAX_BUDGET_DP_CANDIDATES_PER_END,
        )
        reconstructed = b"".join(
            b"".join(atom.data for atom in atoms[start:end])
            for start, end, _before, _after in ranges
        )
        self.assertEqual(reconstructed, source_text.encode("utf-8"))
        for start, end, _before, _after in ranges:
            part_atoms = atoms[start:end]
            self.assertLessEqual(
                part_atoms[-1].line_end - part_atoms[0].line_start + 1,
                1_400 + (1_400 * riri_engine.SEMANTIC_LINE_OVERSHOOT_PERCENT // 100),
            )
            self.assertLessEqual(sum(len(atom.data) for atom in part_atoms), 64 * 1024)
            self.assertLessEqual(sum(atom.token_estimate for atom in part_atoms), 20_000)

    def test_split_preserves_foreign_existing_part_folder_and_uses_free_sibling(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "module.py"
            output = base / "generated"
            output.mkdir()
            foreign = output / "module_part"
            foreign.mkdir()
            sentinel = foreign / "notes.txt"
            sentinel.write_text("user-owned content", encoding="utf-8")
            source.write_text(
                "".join(f"def item_{index}():\n    return {index}\n\n" for index in range(24)),
                encoding="utf-8",
            )

            code = riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "6", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--compact-output",
            ])

            self.assertEqual(code, 0)
            generated = output / "module_2_part"
            self.assertTrue(generated.is_dir())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "user-owned content")
            self.assertEqual(list(foreign.iterdir()), [sentinel])
            self.assertTrue(self._source_index_file(generated).is_file())
            self.assertEqual(riri_engine.main(["verify", str(generated)]), 0)

    def test_split_creates_canonical_output_after_previous_folder_was_renamed(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "misora.py"
            output = base / "Misora-Reference"
            source.write_text(
                "".join(f"def item_{index}():\n    return {index}\n\n" for index in range(24)),
                encoding="utf-8",
            )
            args = [
                "split", str(source), "--output", str(output),
                "--max-lines", "6", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--compact-output",
            ]
            self.assertEqual(riri_engine.main(args), 0)
            canonical_folder = output / "misora_part"
            renamed_folder = output / "misora_part2"
            canonical_folder.rename(renamed_folder)

            integrity_log = io.StringIO()
            with contextlib.redirect_stdout(integrity_log):
                self.assertEqual(riri_engine.main(args + ["--check-integrity"]), 0)
            self.assertIn("PASS: misora.py", integrity_log.getvalue())
            self.assertIn(renamed_folder.name, integrity_log.getvalue())

            log = io.StringIO()
            with contextlib.redirect_stdout(log):
                self.assertEqual(riri_engine.main(args + ["--confirm-existing"]), 0)

            self.assertTrue(renamed_folder.is_dir())
            self.assertTrue(canonical_folder.is_dir())
            self.assertIn("[PRESERVED]", log.getvalue())
            self.assertIn(str(renamed_folder), log.getvalue())
            self.assertNotIn("[CONFIRM]", log.getvalue())
            self.assertEqual(riri_engine.main(["verify", str(canonical_folder)]), 0)

            confirm_log = io.StringIO()
            with contextlib.redirect_stdout(confirm_log):
                self.assertEqual(riri_engine.main(args + ["--confirm-existing"]), 3)
            confirmation_marker = "[CONFIRM] Existing Riri output: "
            confirmation_line = next(
                line for line in confirm_log.getvalue().splitlines()
                if confirmation_marker in line
            )
            confirmation = json.loads(confirmation_line.split(confirmation_marker, 1)[1])
            self.assertEqual(
                [Path(item).name for item in confirmation["paths"]],
                [canonical_folder.name],
            )

            purge_log = io.StringIO()
            with contextlib.redirect_stdout(purge_log):
                self.assertEqual(riri_engine.main(args + ["--purge-existing"]), 0)
            self.assertTrue(renamed_folder.is_dir())
            self.assertTrue(canonical_folder.is_dir())

    def test_split_reuses_latest_numbered_output_cache_after_source_changes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "module.py"
            output = base / "generated"
            original = "".join(
                f"def item_{index}():\n    return {index}\n\n" for index in range(24)
            )
            source.write_text(original, encoding="utf-8")
            args = [
                "split", str(source), "--output", str(output),
                "--max-lines", "6", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--compact-output",
            ]
            self.assertEqual(riri_engine.main(args), 0)
            first_output = output / "module_part"
            self.assertTrue(first_output.is_dir())

            source.write_text(original + "new_value = 123\n", encoding="utf-8")
            self.assertEqual(riri_engine.main(args), 0)
            latest_output = output / "module_2_part"
            self.assertTrue(first_output.is_dir())
            self.assertTrue(latest_output.is_dir())

            log = io.StringIO()
            with contextlib.redirect_stdout(log):
                self.assertEqual(riri_engine.main(args), 0)
            self.assertIn("[CACHED]", log.getvalue())
            self.assertIn(str(latest_output), log.getvalue())
            self.assertFalse((output / "module_3_part").exists())

    def test_existing_output_confirmation_check_and_purge_for_standard_folder(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "module.py"
            output = base / "generated"
            original = "".join(
                f"def item_{index}():\n    return {index}\n\n"
                for index in range(24)
            )
            source.write_text(original, encoding="utf-8")
            args = [
                "split", str(source), "--output", str(output),
                "--max-lines", "6", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--compact-output",
            ]
            self.assertEqual(riri_engine.main(args), 0)
            part_dir = output / "module_part"
            with (
                patch.object(riri_engine, "_owned_part_dir", return_value=True),
                patch.object(riri_engine, "_contains_reparse_point", return_value=False),
                patch.object(riri_engine, "load_part_manifest", return_value={}),
                patch.object(riri_engine, "MAX_RECONSTRUCTION_BYTES", 1),
            ):
                valid, detail = riri_engine._check_part_directory_matches_source(part_dir, source)
                self.assertFalse(valid)
                self.assertIn("safety limit", detail)
            manual = part_dir / "manual-note.txt"
            manual.write_text("purge requires explicit confirmation", encoding="utf-8")

            log = io.StringIO()
            with contextlib.redirect_stdout(log):
                self.assertEqual(riri_engine.main(args + ["--confirm-existing"]), 3)
            self.assertIn("[CONFIRM] Existing Riri output:", log.getvalue())
            self.assertIn(part_dir.name, log.getvalue())
            self.assertTrue(manual.is_file())

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(riri_engine.main(args + ["--check-integrity"]), 0)
            source.write_text(original + "new_value = 100\n", encoding="utf-8")
            with contextlib.redirect_stdout(log := io.StringIO()):
                self.assertEqual(riri_engine.main(args + ["--check-integrity"]), 1)
            self.assertIn("FAIL: module.py", log.getvalue())
            self.assertTrue(manual.is_file())

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(riri_engine.main(args + ["--purge-existing"]), 0)
            self.assertFalse(manual.exists())
            self.assertTrue(part_dir.is_dir())

    def test_purge_existing_cleans_unchanged_output_when_source_becomes_kept(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "module.py"
            output = base / "generated"
            source.write_text(
                "".join(f"def item_{index}():\n    return {index}\n\n" for index in range(24)),
                encoding="utf-8",
            )
            args = [
                "split", str(source), "--output", str(output),
                "--max-lines", "6", "--max-bytes", "4096", "--max-tokens", "9000",
                "--threshold-lines", "1", "--threshold-bytes", "0", "--compact-output",
            ]
            self.assertEqual(riri_engine.main(args), 0)
            part_dir = output / "module_part"
            self.assertTrue(part_dir.is_dir())

            source.write_text("value = 1\n", encoding="utf-8")
            log = io.StringIO()
            with contextlib.redirect_stdout(log):
                code = riri_engine.main(
                    args + ["--threshold-lines", "300", "--threshold-bytes", "100000", "--purge-existing"]
                )

            self.assertEqual(code, 0, log.getvalue())
            self.assertIn("1 kept", log.getvalue())
            self.assertFalse(part_dir.exists())
            self.assertFalse(list(output.glob(".riri-purge-stage-*")))

    def test_normal_kept_transition_preserves_user_modified_parts(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "module.py"
            output = base / "generated"
            source.write_text(
                "".join(f"def item_{index}():\n    return {index}\n\n" for index in range(24)),
                encoding="utf-8",
            )
            args = [
                "split", str(source), "--output", str(output),
                "--max-lines", "6", "--max-bytes", "4096", "--max-tokens", "9000",
                "--threshold-lines", "1", "--threshold-bytes", "0", "--compact-output",
            ]
            self.assertEqual(riri_engine.main(args), 0)
            part_dir = output / "module_part"
            modified_part = next(part_dir.glob("P*.py"))
            modified_part.write_bytes(modified_part.read_bytes() + b"# user edit\n")
            preserved_bytes = modified_part.read_bytes()
            source.write_text("value = 1\n", encoding="utf-8")

            with contextlib.redirect_stdout(io.StringIO()):
                code = riri_engine.main(
                    args + ["--threshold-lines", "300", "--threshold-bytes", "100000"]
                )

            self.assertEqual(code, 0)
            self.assertEqual(modified_part.read_bytes(), preserved_bytes)
            self.assertTrue(part_dir.is_dir())
            self.assertFalse(list(output.glob(".riri-purge-stage-*")))

    def test_purge_restores_previous_output_when_replacement_split_fails(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "module.py"
            output = base / "generated"
            original = "".join(
                f"def item_{index}():\n    return {index}\n\n"
                for index in range(24)
            )
            source.write_text(original, encoding="utf-8")
            args = [
                "split", str(source), "--output", str(output),
                "--max-lines", "6", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--compact-output",
            ]
            self.assertEqual(riri_engine.main(args), 0)
            original_output = output / "module_part"
            renamed_output = original_output
            sentinel = renamed_output / "manual-note.txt"
            sentinel.write_text("preserve this until replacement is complete", encoding="utf-8")
            original_parts = sorted(renamed_output.glob("P*.py"))
            original_part_bytes = [item.read_bytes() for item in original_parts]

            log = io.StringIO()
            with patch.object(
                riri_engine, "make_partition",
                side_effect=RuntimeError("simulated partition safe work limit"),
            ), contextlib.redirect_stdout(log):
                code = riri_engine.main(args + ["--purge-existing"])

            self.assertEqual(code, 1)
            self.assertTrue(renamed_output.is_dir())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "preserve this until replacement is complete")
            self.assertEqual(
                [item.read_bytes() for item in sorted(renamed_output.glob("P*.py"))],
                original_part_bytes,
            )
            self.assertTrue(original_output.is_dir())
            self.assertFalse(list(output.glob(".riri-purge-stage-*")))
            self.assertIn("Restored previous output", log.getvalue())
            self.assertIn("simulated partition safe work limit", log.getvalue())

    def test_interrupted_purge_staging_directories_are_ignored_by_scans_and_matching(self) -> None:
        stage_name = ".riri-purge-stage-" + "a" * 32
        self.assertTrue(riri_engine._is_interrupted_part_stage(stage_name))
        self.assertFalse(riri_engine._is_interrupted_part_stage("my-project-folder"))

    def test_changed_source_uses_new_sibling_and_keeps_previous_result(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "module.py"
            output = base / "generated"
            original = "".join(f"def item_{index}():\n    return {index}\n\n" for index in range(24))
            source.write_text(original, encoding="utf-8")
            args = [
                "split", str(source), "--output", str(output),
                "--max-lines", "6", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--compact-output",
            ]
            self.assertEqual(riri_engine.main(args), 0)
            previous = output / "module_part"
            previous_parts = sorted(previous.glob("P*.py"))
            previous_bytes = b"".join(path.read_bytes() for path in previous_parts)

            source.write_text(original + "new_value = 123\n", encoding="utf-8")
            self.assertEqual(riri_engine.main(args), 0)
            fresh = output / "module_2_part"
            self.assertTrue(previous.is_dir())
            self.assertEqual(b"".join(path.read_bytes() for path in previous_parts), previous_bytes)
            self.assertTrue(self._source_index_file(fresh).is_file())
            self.assertEqual(riri_engine.main(["verify", str(fresh)]), 0)

    def test_markdown_source_parts_keep_unique_extended_context_sidecars(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "notes.md"
            output = base / "generated"
            original = "".join(
                f"## Section {index}\n\nContent for section {index}.\n\n"
                for index in range(24)
            ).encode("utf-8")
            source.write_bytes(original)

            code = riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "6", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0",
            ])
            self.assertEqual(code, 0)
            part_dir = output / "notes_part"
            manifest = riri_engine.load_part_manifest(part_dir)
            self.assertGreater(len(manifest["parts"]), 1)
            for item in manifest["parts"]:
                self.assertNotEqual(item["filename"], item["context_filename"])
                self.assertEqual(
                    item["context_filename"],
                    f'{item["filename"]}.context.md',
                )
                self.assertTrue((part_dir / item["filename"]).is_file())
                self.assertTrue((part_dir / item["context_filename"]).is_file())
            source_parts = b"".join(
                (part_dir / item["filename"]).read_bytes()
                for item in manifest["parts"]
            )
            self.assertEqual(source_parts, original)
            self.assertEqual(riri_engine.main(["verify", str(part_dir)]), 0)


    def test_split_verify_and_join_preserve_original_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "module.py"
            output = base / "generated"
            original = ("def item_{}():\n    return {}\n\n".format(i, i) for i in range(24))
            source_bytes = "".join(original).encode("utf-8")
            source.write_bytes(source_bytes)

            split_code = riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "6", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0",
            ])
            self.assertEqual(split_code, 0)
            part_dirs = list(output.glob("*_part"))
            self.assertEqual(len(part_dirs), 1)
            self.assertTrue((part_dirs[0] / riri_engine.SOURCE_MANIFEST).is_file())
            self.assertTrue((part_dirs[0] / riri_engine.README_AI).is_file())
            extended_manifest = riri_engine.load_part_manifest(part_dirs[0])
            self.assertEqual(
                [item["context_filename"] for item in extended_manifest["parts"]],
                [Path(item["filename"]).with_suffix(".md").name for item in extended_manifest["parts"]],
            )
            for item in extended_manifest["parts"]:
                self.assertTrue((part_dirs[0] / item["context_filename"]).is_file())
            source_index_path = self._source_index_file(part_dirs[0])
            extended_index = source_index_path.read_text(encoding="utf-8")
            extended_machine_manifest = (part_dirs[0] / riri_engine.SOURCE_MANIFEST).read_text(encoding="utf-8")
            ordered_names = sorted(item.name for item in part_dirs[0].iterdir())
            self.assertEqual(ordered_names[0], source_index_path.name)
            self.assertLess(ordered_names.index(riri_engine.SOURCE_MANIFEST), ordered_names.index(riri_engine.README_AI))
            first_part_name = min(item["filename"] for item in extended_manifest["parts"])
            self.assertLess(ordered_names.index(riri_engine.README_AI), ordered_names.index(first_part_name))
            self.assertIn(riri_engine.sha256_bytes(source_bytes), extended_machine_manifest)
            for part in extended_manifest["parts"]:
                self.assertIn(part["sha256"], extended_machine_manifest)
            self.assertNotIn(riri_engine.sha256_bytes(source_bytes), extended_index)
            catalog_path = part_dirs[0] / riri_engine.SYMBOL_CATALOG
            catalog_text = catalog_path.read_text(encoding="utf-8")
            self.assertIn(f"[`{riri_engine.SYMBOL_CATALOG}`]({riri_engine.SYMBOL_CATALOG})", extended_index)
            self.assertNotIn("## Symbols", extended_index)
            self.assertNotIn("item_0", extended_index)
            self.assertIn("## Symbols", catalog_text)
            self.assertIn("`item_0`", catalog_text)
            self.assertNotIn("&#95;", catalog_text)
            self.assertNotIn("  - Source:", extended_index)
            extended_readme = (part_dirs[0] / riri_engine.README_AI).read_text(encoding="utf-8")
            self.assertIn(f"Open `{extended_manifest['index_filename']}` first, then search", extended_readme)
            self.assertIn("machine-only integrity data", extended_readme)

            self.assertEqual(riri_engine.main(["verify", str(part_dirs[0])]), 0)
            restored = base / "restored.py"
            self.assertEqual(
                riri_engine.main(["join", str(part_dirs[0]), "--output", str(restored)]),
                0,
            )
            self.assertEqual(restored.read_bytes(), source_bytes)

            cached_args = riri_engine.build_parser().parse_args([
                "split", str(source), "--output", str(output),
                "--max-lines", "6", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0",
            ])
            cached_result = riri_engine.split_one(source, output, source.parent, cached_args)
            self.assertEqual(cached_result["status"], "cached")

    def test_exact_parts_mode_creates_the_requested_count(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "exact.py"
            output = base / "generated"
            source.write_text(
                "".join(f"def item_{i}():\n    return {i}\n\n" for i in range(20)),
                encoding="utf-8",
            )

            code = riri_engine.main([
                "split", str(source), "--output", str(output),
                "--parts", "3", "--max-lines", "100",
                "--max-bytes", "65536", "--max-tokens", "9000",
                "--threshold-lines", "1", "--threshold-bytes", "0",
            ])
            self.assertEqual(code, 0)
            part_dirs = list(output.glob("*_part"))
            self.assertEqual(len(part_dirs), 1)
            manifest = riri_engine.load_part_manifest(part_dirs[0])
            self.assertEqual(len(manifest["parts"]), 3)


    def test_multi_file_folder_scan_groups_source_part_folders_under_subpart(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "source"
            nested = source / "nested"
            nested.mkdir(parents=True)
            (source / "alpha.py").write_text(
                "".join(f"def alpha_{i}():\n    return {i}\n\n" for i in range(30)),
                encoding="utf-8",
            )
            (nested / "beta.py").write_text(
                "".join(f"def beta_{i}():\n    return {i}\n\n" for i in range(30)),
                encoding="utf-8",
            )
            output = base / "output"

            code = riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "8", "--max-bytes", "8192",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0",
            ])
            self.assertEqual(code, 0)

            part_dirs = sorted((output / "subpart").rglob("*_part"))
            self.assertEqual(len(part_dirs), 2)
            project_index_path = self._project_index_file(output)
            self.assertTrue(project_index_path.is_file())
            self.assertEqual(list((output / "subpart").glob("0_INDEX_*.md")), [])
            project_index = project_index_path.read_text(encoding="utf-8")
            for part_dir in part_dirs:
                self.assertTrue(self._source_index_file(part_dir).is_file())
                self.assertIn(part_dir.relative_to(output).as_posix(), project_index)
            self.assertTrue((output / ".ai-code-splitter-root.json").is_file())
            self.assertFalse((output / ".gitignore").exists())
            self.assertEqual(riri_engine.main(["verify", str(part_dirs[0])]), 0)

    def test_multi_file_folder_scan_can_write_flat_and_create_optional_gitignore(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "source"
            source.mkdir()
            (source / "alpha.py").write_text("x = 1\n" * 40, encoding="utf-8")
            (source / "beta.py").write_text("y = 2\n" * 40, encoding="utf-8")
            output = base / "output"

            code = riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "8", "--max-bytes", "8192",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--no-subpart", "--create-gitignore",
            ])
            self.assertEqual(code, 0)
            part_dirs = sorted(output.glob("*_part"))
            self.assertEqual({path.name for path in part_dirs}, {"alpha_part", "beta_part"})
            self.assertFalse((output / "subpart").exists())
            project_index_path = self._project_index_file(output)
            self.assertTrue(project_index_path.is_file())
            self.assertIn("alpha_part", project_index_path.read_text(encoding="utf-8"))
            self.assertEqual(
                (output / ".gitignore").read_text(encoding="utf-8"),
                "# Generated by Riri Splitter. Optional Git ignore policy.\n*_part/\n# Legacy Riri output folders\n*.parts/\n",
            )
            for part_dir in part_dirs:
                self.assertTrue(self._source_index_file(part_dir).is_file())
                self.assertEqual(riri_engine.main(["verify", str(part_dir)]), 0)

    def test_optional_gitignore_never_overwrites_existing_user_file(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            source = output / "module.py"
            source.write_text("x = 1\n" * 20, encoding="utf-8")
            ignore = output / ".gitignore"
            original = "# user rules\n*.cache\n"
            ignore.write_text(original, encoding="utf-8")

            code = riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "5", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--create-gitignore",
            ])
            self.assertEqual(code, 0)
            self.assertEqual(ignore.read_text(encoding="utf-8"), original)

    def test_symbol_map_spots_cross_part_functions_without_local_variable_noise(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "large.py"
            output = base / "generated"
            body = "".join(f"    local_value += {index}\n" for index in range(40))
            source.write_text(
                "import math\n\ndef long_work():\n    local_value = 0\n"
                + body + "    return math.sqrt(local_value)\n",
                encoding="utf-8",
            )

            code = riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "8", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0",
            ])
            self.assertEqual(code, 0)
            part_dir = next(output.glob("*_part"))
            index = self._source_index_file(part_dir).read_text(encoding="utf-8")
            catalog = (part_dir / riri_engine.SYMBOL_CATALOG).read_text(encoding="utf-8")
            readme = (part_dir / riri_engine.README_AI).read_text(encoding="utf-8")
            manifest = riri_engine.load_part_manifest(part_dir)
            self.assertIn(f"[`{riri_engine.SYMBOL_CATALOG}`]({riri_engine.SYMBOL_CATALOG})", index)
            self.assertNotIn("long_work", index)
            self.assertIn("`long_work`", catalog)
            self.assertNotIn("&#95;", catalog)
            self.assertIn("## Cross-part symbols", catalog)
            self.assertIn("import math", readme)
            self.assertTrue(any(symbol["qualified_name"] == "long_work" for symbol in manifest["symbols"]))
            self.assertFalse(any("local_value" in symbol["qualified_name"] for symbol in manifest["symbols"]))
            context_files = [
                part_dir / item["context_filename"]
                for item in manifest["parts"]
                if item.get("context_filename")
            ]
            self.assertGreater(len(context_files), 1)
            self.assertTrue(all("Imports found in source" not in path.read_text(encoding="utf-8") for path in context_files))
            self.assertTrue(all("long_work.local_value" not in path.read_text(encoding="utf-8") for path in context_files))

    def test_single_file_can_write_directly_beside_source_when_subfolder_is_off(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            source = output / "Monolit.py"
            source.write_text(
                "".join(f"def item_{i}():\n    return {i}\n\n" for i in range(30)),
                encoding="utf-8",
            )

            code = riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "8", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0",
            ])
            self.assertEqual(code, 0)
            part_dirs = list(output.glob("*_part"))
            self.assertEqual({path.name for path in part_dirs}, {"Monolit_part"})
            self.assertTrue(self._source_index_file(part_dirs[0]).is_file())
            self.assertTrue((output / ".ai-code-splitter-root.json").is_file())
            self.assertFalse((output / ".gitignore").exists())
            self.assertTrue(source.is_file())

    def test_folder_scan_accepts_parent_output_and_uses_per_source_part_directory(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "Monolit"
            source.mkdir()
            source_file = source / "module.py"
            source_file.write_text("".join(f"def item_{i}():\n    return {i}\n\n" for i in range(30)), encoding="utf-8")

            code = riri_engine.main([
                "split", str(source), "--output", str(base),
                "--max-lines", "8", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--all-extensions",
            ])
            self.assertEqual(code, 0)
            part_dir = base / "module_part"
            self.assertTrue(part_dir.is_dir())
            self.assertFalse("." in part_dir.name)
            self.assertTrue(self._source_index_file(part_dir).is_file())
            self.assertTrue((base / ".ai-code-splitter-root.json").is_file())
            self.assertEqual(riri_engine.main(["verify", str(part_dir)]), 0)

    def test_folder_can_use_itself_as_output_without_rescanning_generated_parts(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source"
            source.mkdir()
            source_file = source / "alpha.py"
            source_file.write_text("".join(f"x_{i} = {i}\n" for i in range(40)), encoding="utf-8")

            args = [
                "split", str(source), "--output", str(source),
                "--max-lines", "8", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--all-extensions",
            ]
            self.assertEqual(riri_engine.main(args), 0)
            self.assertTrue(self._source_index_file(source / "alpha_part").is_file())

            scan_args = riri_engine.build_parser().parse_args(args)
            files, input_root = riri_engine.collect_targets(source, source, scan_args)
            self.assertEqual(files, [source_file])
            self.assertEqual(input_root, source)

    def test_same_stem_sources_get_distinct_extension_free_output_directories(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "source"
            source.mkdir()
            for filename, name in (("shared.py", "py"), ("shared.js", "js")):
                (source / filename).write_text("".join(f"{name}_{i} = {i}\n" for i in range(40)), encoding="utf-8")

            code = riri_engine.main([
                "split", str(source), "--output", str(base / "output"),
                "--max-lines", "8", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--no-subpart",
            ])
            self.assertEqual(code, 0)
            names = {path.name for path in (base / "output").glob("*_part")}
            self.assertEqual(len(names), 2)
            self.assertTrue(all(name.endswith("_part") and "." not in name for name in names))
            self.assertTrue(any(name.startswith("shared_py_") for name in names))
            self.assertTrue(any(name.startswith("shared_js_") for name in names))

    def test_directory_scan_respects_recursion_and_extension_options(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "source"
            nested = source / "nested"
            nested.mkdir(parents=True)
            (source / "top.py").write_text("top = 1\n", encoding="utf-8")
            (source / "top.log").write_text("log entry\n", encoding="utf-8")
            (nested / "child.py").write_text("child = 1\n", encoding="utf-8")
            (nested / "child.log").write_text("nested log\n", encoding="utf-8")
            output = base / "output"

            parser = riri_engine.build_parser()
            top_level = parser.parse_args([
                "split", str(source), "--no-recursive", "--extensions", ".py",
            ])
            top_level.extensions = {".py"}
            files, _ = riri_engine.collect_targets(source, output, top_level)
            self.assertEqual({path.name for path in files}, {"top.py"})

            all_top_level = parser.parse_args([
                "split", str(source), "--no-recursive", "--all-extensions",
            ])
            all_top_level.extensions = set(riri_engine.SUPPORTED_EXTENSIONS)
            files, _ = riri_engine.collect_targets(source, output, all_top_level)
            self.assertEqual({path.name for path in files}, {"top.py", "top.log"})

            recursive = parser.parse_args([
                "split", str(source), "--extensions", ".py",
            ])
            recursive.extensions = {".py"}
            files, _ = riri_engine.collect_targets(source, output, recursive)
            self.assertEqual(
                {path.relative_to(source).as_posix() for path in files},
                {"top.py", "nested/child.py"},
            )

    def test_cli_rejects_invalid_budgets_before_processing(self) -> None:
        with self.assertRaises(SystemExit):
            riri_engine.build_parser().parse_args([
                "split", "source.py", "--max-lines", "0",
            ])
        with self.assertRaises(SystemExit):
            riri_engine.build_parser().parse_args([
                "split", "source.py", "--max-file-mb", "nan",
            ])


    def test_split_log_reports_timestamp_elapsed_inventory_and_ai_route(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "large.py"
            output = base / "generated"
            source.write_text(
                "".join(f"def operation_{i}():\n    return {i}\n\n" for i in range(40)),
                encoding="utf-8",
            )
            log = io.StringIO()
            with contextlib.redirect_stdout(log):
                code = riri_engine.main([
                    "split", str(source), "--output", str(output),
                    "--max-lines", "8", "--max-bytes", "4096",
                    "--max-tokens", "9000", "--threshold-lines", "1",
                    "--threshold-bytes", "0", "--compact-output",
                ])
            self.assertEqual(code, 0)
            contents = log.getvalue()
            self.assertRegex(contents, r"\[\d{2}:\d{2}:\d{2}\.\d{3}\] \[SPLIT\]")
            self.assertIn("Split run finished in", contents)
            self.assertIn("Threshold trigger(s):", contents)
            self.assertIn("Budget lower bounds:", contents)
            self.assertIn("Main driver:", contents)
            self.assertIn("Run summary:", contents)
            self.assertIn("Generated output:", contents)
            self.assertIn("AI-readable token estimate:", contents)
            self.assertIn("Output inventory:", contents)
            self.assertIn("AI route for large.py", contents)
            self.assertIn("Compare unsplit source", contents)
            self.assertIn("machine-only / not for AI reading", contents)
            self.assertIn("source parts=", contents)
            self.assertIn("all AI-readable output=", contents)

            part_dir = next(output.glob("*_part"))
            summary = riri_engine._summarize_part_directory(part_dir)
            route = riri_engine._simulate_ai_symbol_route(summary, 0)
            self.assertGreater(summary["index_tokens"], 0)
            self.assertGreater(summary["machine_bytes"], 0)
            self.assertGreater(route["whole_source_tokens"], 0)
            self.assertLessEqual(route["route_min"], route["route_average"])
            self.assertLessEqual(route["route_average"], route["route_max"])

    def test_compact_output_supports_verify_join_cache_and_clean(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "compact.py"
            output = base / "generated"
            original = "".join(f"def item_{i}():\n    return {i}\n\n" for i in range(30)).encode("utf-8")
            source.write_bytes(original)

            code = riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "8", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--compact-output",
            ])
            self.assertEqual(code, 0)
            part_dirs = list(output.glob("*_part"))
            self.assertEqual(len(part_dirs), 1)
            part_dir = part_dirs[0]

            self.assertTrue((output / ".ai-code-splitter-root.json").is_file())
            self.assertFalse((output / ".gitignore").exists())
            self.assertEqual(list(output.glob("0_INDEX_*.md")), [], "single-file runs must not create a duplicate root index")
            self.assertTrue(self._source_index_file(part_dir).is_file())
            self.assertTrue((part_dir / riri_engine.SOURCE_MANIFEST).is_file())
            self.assertTrue((part_dir / riri_engine.SYMBOL_CATALOG).is_file())
            self.assertFalse((part_dir / riri_engine.README_AI).exists())
            integrity_path = part_dir / riri_engine.COMPACT_METADATA
            self.assertFalse(integrity_path.exists())
            part_files = sorted(part_dir.glob("*.py"))
            self.assertGreaterEqual(len(part_files), 2)
            self.assertEqual(b"".join(item.read_bytes() for item in part_files), original)

            index_path = self._source_index_file(part_dir)
            index = index_path.read_text(encoding="utf-8")
            manifest = riri_engine.load_part_manifest(part_dir)
            self.assertEqual(manifest["index_format"], 3)
            self.assertTrue(all(not item.get("context_filename") for item in manifest["parts"]))
            ordered_names = sorted(item.name for item in part_dir.iterdir())
            self.assertEqual(ordered_names[0], index_path.name)
            self.assertLess(ordered_names.index(index_path.name), ordered_names.index(min(item["filename"] for item in manifest["parts"])))
            self.assertFalse(manifest["extended_output"])
            self.assertNotIn(riri_engine.sha256_bytes(original), index)
            self.assertIn(f"[`{riri_engine.SYMBOL_CATALOG}`]({riri_engine.SYMBOL_CATALOG})", index)
            self.assertNotIn("item_0", index)
            self.assertNotIn(riri_engine.COMPACT_MANIFEST_START, index)
            self.assertNotIn('"symbols":', index)
            catalog = (part_dir / riri_engine.SYMBOL_CATALOG).read_text(encoding="utf-8")
            self.assertIn("`item_0`", catalog)
            self.assertNotIn("&#95;", catalog)
            machine_manifest = (part_dir / riri_engine.SOURCE_MANIFEST).read_text(encoding="utf-8")
            self.assertIn(riri_engine.sha256_bytes(original), machine_manifest)
            for item in manifest["parts"]:
                self.assertIn(item["sha256"], machine_manifest)

            self.assertEqual(riri_engine.main(["verify", str(part_dir)]), 0)
            restored = base / "restored_compact.py"
            self.assertEqual(
                riri_engine.main(["join", str(part_dir), "--output", str(restored)]),
                0,
            )
            self.assertEqual(restored.read_bytes(), original)

            self.assertEqual(
                riri_engine.main([
                    "split", str(source), "--output", str(output),
                    "--max-lines", "8", "--max-bytes", "4096",
                    "--max-tokens", "9000", "--threshold-lines", "1",
                    "--threshold-bytes", "0", "--compact-output",
                ]),
                0,
            )

            self.assertEqual(riri_engine.main(["clean", str(output), "--yes"]), 0)
            self.assertFalse(part_dir.exists())
            self.assertFalse((output / ".ai-code-splitter-root.json").exists())

    def test_v3_primary_index_edits_are_detected_by_verify_join_and_cache(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "compact.py"
            output = base / "generated"
            source.write_text("".join(f"def item_{i}():\n    return {i}\n\n" for i in range(20)), encoding="utf-8")
            self.assertEqual(riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "6", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--compact-output",
            ]), 0)
            part_dir = next(output.glob("*_part"))
            manifest = riri_engine.load_part_manifest(part_dir)
            index_path = self._source_index_file(part_dir)
            index_path.write_text(index_path.read_text(encoding="utf-8") + "\nUser edit.\n", encoding="utf-8")
            self.assertNotEqual(riri_engine.main(["verify", str(part_dir)]), 0)
            restored = base / "restored.py"
            self.assertNotEqual(riri_engine.main(["join", str(part_dir), "--output", str(restored)]), 0)
            expected_config = {key: value for key, value in manifest["config"].items() if key != "tool_version"}
            self.assertFalse(riri_engine._part_dir_cache_valid(
                part_dir, manifest["source_sha256"], manifest["config_signature"],
                expected_config=expected_config,
            ))



    def test_legacy_embedded_compact_index_remains_readable(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "legacy.py"
            output = base / "generated"
            source.write_text("".join(f"def item_{i}():\n    return {i}\n\n" for i in range(12)), encoding="utf-8")
            self.assertEqual(riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "4", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--compact-output",
            ]), 0)
            part_dir = next(output.glob("*_part"))
            manifest = riri_engine.load_part_manifest(part_dir)
            manifest.pop("index_format", None)
            manifest.pop("index_filename", None)
            (part_dir / riri_engine.SOURCE_MANIFEST).unlink()
            (part_dir / riri_engine.SYMBOL_CATALOG).unlink()
            index = riri_engine._render_compact_source_index_legacy(manifest)
            self._source_index_file(part_dir).unlink()
            (part_dir / "INDEX.md").write_bytes(index.encode("utf-8"))
            loaded = riri_engine.load_part_manifest(part_dir)
            self.assertTrue(loaded.get("_legacy_embedded_metadata"))
            self.assertEqual(riri_engine.main(["verify", str(part_dir)]), 0)

    def test_legacy_extended_index_and_readme_remain_verifiable(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "legacy_extended.py"
            output = base / "generated"
            source.write_text(
                "import math\n\n" + "".join(f"def item_{i}():\n    return math.sqrt({i})\n\n" for i in range(16)),
                encoding="utf-8",
            )
            self.assertEqual(riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "5", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0",
            ]), 0)
            part_dir = next(output.glob("*_part"))
            manifest_path = part_dir / riri_engine.SOURCE_MANIFEST
            manifest = riri_engine.load_part_manifest(part_dir)
            manifest.pop("index_format", None)
            manifest.pop("index_filename", None)
            (part_dir / riri_engine.SYMBOL_CATALOG).unlink()
            manifest_path.rename(part_dir / riri_engine.LEGACY_SOURCE_MANIFEST)
            self._source_index_file(part_dir).rename(part_dir / riri_engine.LEGACY_INDEX_MD)
            (part_dir / riri_engine.README_AI).rename(part_dir / riri_engine.LEGACY_README_AI)
            (part_dir / riri_engine.LEGACY_SOURCE_MANIFEST).write_text(
                json.dumps(manifest, ensure_ascii=False, separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
            (part_dir / riri_engine.LEGACY_INDEX_MD).write_bytes(
                riri_engine._render_source_index_legacy(manifest).encode("utf-8")
            )
            (part_dir / riri_engine.LEGACY_README_AI).write_bytes(
                riri_engine._render_ai_readme_legacy(manifest).encode("utf-8")
            )
            self.assertEqual(riri_engine.main(["verify", str(part_dir)]), 0)

    def test_class_symbol_map_covers_every_part_in_its_span(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "wide_class.py"
            output = base / "generated"
            source.write_text(
                "class WideClass:\n"
                + "".join(f"    def method_{i}(self):\n        return {i}\n\n" for i in range(24)),
                encoding="utf-8",
            )
            self.assertEqual(riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "6", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--compact-output",
            ]), 0)
            part_dir = next(output.glob("*_part"))
            index = self._source_index_file(part_dir).read_text(encoding="utf-8")
            catalog = (part_dir / riri_engine.SYMBOL_CATALOG).read_text(encoding="utf-8")
            self.assertNotIn("WideClass", index)
            class_row = next(line for line in catalog.splitlines() if "WideClass" in line)
            self.assertGreater(class_row.count("[P"), 1)
            self.assertIn("Cross-part symbols", catalog)

    def test_index_v3_compact_and_extended_full_lifecycle(self) -> None:
        for extended in (False, True):
            with self.subTest(extended=extended), tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                source = base / "lifecycle.py"
                output = base / "generated"
                original = "".join(
                    f"def operation_{index}():\n    return {index}\n\n" for index in range(32)
                ).encode("utf-8")
                source.write_bytes(original)
                args = [
                    "split", str(source), "--output", str(output),
                    "--max-lines", "8", "--max-bytes", "4096",
                    "--max-tokens", "9000", "--threshold-lines", "1",
                    "--threshold-bytes", "0",
                ]
                if not extended:
                    args.append("--compact-output")
                self.assertEqual(riri_engine.main(args), 0)
                part_dir = next(output.glob("*_part"))
                manifest = riri_engine.load_part_manifest(part_dir)
                self.assertEqual(manifest["index_format"], 3)
                self.assertEqual(manifest["extended_output"], extended)
                self.assertTrue((part_dir / riri_engine.SOURCE_MANIFEST).is_file())
                self.assertTrue((part_dir / riri_engine.SYMBOL_CATALOG).is_file())
                index_text = self._source_index_file(part_dir).read_text(encoding="utf-8")
                catalog_text = (part_dir / riri_engine.SYMBOL_CATALOG).read_text(encoding="utf-8")
                self.assertIn(f"[`{riri_engine.SYMBOL_CATALOG}`]({riri_engine.SYMBOL_CATALOG})", index_text)
                self.assertIn("`operation_0`", catalog_text)
                self.assertNotIn("&#95;", catalog_text)
                if extended:
                    self.assertTrue((part_dir / riri_engine.README_AI).is_file())
                    self.assertTrue(all((part_dir / item["context_filename"]).is_file() for item in manifest["parts"]))
                else:
                    self.assertFalse((part_dir / riri_engine.README_AI).exists())
                    self.assertTrue(all(not item["context_filename"] for item in manifest["parts"]))
                self.assertEqual(riri_engine.main(["verify", str(part_dir)]), 0)
                restored = base / "restored.py"
                self.assertEqual(riri_engine.main(["join", str(part_dir), "--output", str(restored)]), 0)
                self.assertEqual(restored.read_bytes(), original)

                cache_log = io.StringIO()
                with contextlib.redirect_stdout(cache_log):
                    self.assertEqual(riri_engine.main(args), 0)
                self.assertIn("CACHED", cache_log.getvalue())

                self.assertEqual(riri_engine.main(["clean", str(output), "--yes"]), 0)
                self.assertFalse(part_dir.exists())

    def test_legacy_v2_embedded_compact_and_extended_outputs_remain_verifiable(self) -> None:
        for extended in (False, True):
            with self.subTest(extended=extended), tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                source = base / "legacy_v2.py"
                output = base / "generated"
                source.write_text(
                    "".join(f"def item_{index}():\n    return {index}\n\n" for index in range(20)),
                    encoding="utf-8",
                )
                args = [
                    "split", str(source), "--output", str(output),
                    "--max-lines", "6", "--max-bytes", "4096",
                    "--max-tokens", "9000", "--threshold-lines", "1",
                    "--threshold-bytes", "0",
                ]
                if not extended:
                    args.append("--compact-output")
                self.assertEqual(riri_engine.main(args), 0)
                part_dir = next(output.glob("*_part"))
                manifest = riri_engine.load_part_manifest(part_dir)
                manifest["index_format"] = 2
                index_path = self._source_index_file(part_dir)
                (part_dir / riri_engine.SYMBOL_CATALOG).unlink()
                if extended:
                    self._write_crlf(index_path, riri_engine._render_source_index_v2(manifest))
                    self._write_crlf(
                        part_dir / riri_engine.README_AI,
                        riri_engine._render_ai_readme_v2(manifest),
                    )
                    self._write_crlf(
                        part_dir / riri_engine.SOURCE_MANIFEST,
                        json.dumps(manifest, ensure_ascii=False, separators=(",", ":")) + "\n",
                    )
                else:
                    (part_dir / riri_engine.SOURCE_MANIFEST).unlink()
                    self._write_crlf(index_path, riri_engine._render_compact_source_index_v2(manifest))
                self.assertEqual(riri_engine.main(["verify", str(part_dir)]), 0)

    def test_legacy_riri_integrity_sidecar_remains_readable(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "old_compact.py"
            output = base / "generated"
            source.write_text("".join(f"def old_{i}():\n    return {i}\n\n" for i in range(12)), encoding="utf-8")
            self.assertEqual(riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "5", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--compact-output",
            ]), 0)
            part_dir = next(output.glob("*_part"))
            manifest = riri_engine.load_part_manifest(part_dir)
            manifest.pop("index_format", None)
            manifest.pop("index_filename", None)
            manifest["_legacy_embedded_metadata"] = True
            (part_dir / riri_engine.SOURCE_MANIFEST).unlink()
            (part_dir / riri_engine.SYMBOL_CATALOG).unlink()
            self._source_index_file(part_dir).unlink()
            self._write_crlf(
                part_dir / riri_engine.LEGACY_INDEX_MD,
                riri_engine._render_compact_source_index_legacy(manifest),
            )
            self._write_crlf(
                part_dir / riri_engine.COMPACT_METADATA,
                riri_engine._serialize_compact_metadata(manifest),
            )
            self.assertEqual(riri_engine.main(["verify", str(part_dir)]), 0)

    def test_markdown_extended_context_uses_exact_context_md_link(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "notes.md"
            output = base / "generated"
            source.write_text(
                "".join(
                    f"# Section {index}\n\nParagraph {index} with enough text to make a separate source unit.\n\n"
                    for index in range(24)
                ),
                encoding="utf-8",
            )
            self.assertEqual(riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "8", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0",
            ]), 0)
            part_dir = next(output.glob("*_part"))
            manifest = riri_engine.load_part_manifest(part_dir)
            index_text = self._source_index_file(part_dir).read_text(encoding="utf-8")
            context_names = [item["context_filename"] for item in manifest["parts"]]
            self.assertTrue(context_names)
            self.assertTrue(all(name.endswith(".md.context.md") for name in context_names))
            for name in context_names:
                self.assertIn(f"[`{name}`]({name})", index_text)
                self.assertTrue((part_dir / name).is_file())
            self.assertEqual(riri_engine.main(["verify", str(part_dir)]), 0)

    def test_empty_symbol_catalog_uses_four_column_fallback_row(self) -> None:
        catalog = riri_engine.render_symbol_catalog({
            "source_name": "plain.txt",
            "source_relative_path": "plain.txt",
            "parts": [],
            "symbols": [],
        })
        fallback = "| No class/function declarations | — | — | — |"
        self.assertIn(fallback, catalog)
        self.assertEqual(fallback.count("|"), 5)

    def test_symbol_catalog_keeps_primary_index_bounded_for_240_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "large_symbols.py"
            output = base / "generated"
            source.write_text(
                "".join(f"def symbol_{index}():\n    return {index}\n\n" for index in range(240)),
                encoding="utf-8",
            )
            self.assertEqual(riri_engine.main([
                "split", str(source), "--output", str(output),
                "--max-lines", "12", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--compact-output",
            ]), 0)
            part_dir = next(output.glob("*_part"))
            index_text = self._source_index_file(part_dir).read_text(encoding="utf-8")
            catalog_text = (part_dir / riri_engine.SYMBOL_CATALOG).read_text(encoding="utf-8")
            manifest = riri_engine.load_part_manifest(part_dir)
            self.assertGreaterEqual(len(manifest["symbols"]), 200)
            self.assertGreaterEqual(len(manifest["parts"]), 20)
            self.assertNotIn("symbol_0", index_text)
            self.assertNotIn("symbol_239", index_text)
            self.assertIn("`symbol_0`", catalog_text)
            self.assertIn("`symbol_239`", catalog_text)
            self.assertNotIn("&#95;", catalog_text)
            self.assertLess(len(index_text), 20000)
            self.assertLess(len(index_text), len(catalog_text))
            self.assertEqual(riri_engine.main(["verify", str(part_dir)]), 0)

    def test_split_diagnostics_distinguish_thresholds_from_budget_drivers(self) -> None:
        args = argparse.Namespace(
            threshold_lines=300, threshold_bytes=32 * 1024,
            max_lines=600, max_bytes=64 * 1024, max_tokens=9000,
            target_parts=None,
        )
        result = riri_engine._split_diagnostics(1800, 192 * 1024, 27000, args)
        self.assertEqual(len(result["trigger_rules"]), 3)
        self.assertEqual(result["budget_minimums"]["lines_strict"], 3)
        self.assertEqual(result["budget_minimums"]["lines_structural"], 3)
        self.assertEqual(result["budget_minimums"]["size"], 3)
        self.assertEqual(result["budget_minimums"]["tokens"], 3)
        self.assertEqual(result["budget_drivers"], ["Lines", "Size", "Tokens"])

    def test_log_messages_escape_control_characters(self) -> None:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            riri_engine._emit("source.py\n[ERROR] forged\x1b[2J")
        lines = output.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("source.py\\x0a[ERROR] forged\\x1b[2J", lines[0])

    def test_markdown_table_cells_escape_user_controlled_names(self) -> None:
        self.assertEqual(
            riri_engine._markdown_cell("folder\\name|part`x\nnext"),
            "folder\\name\\|part&#96;x\\x0anext",
        )
        self.assertNotIn("&#95;", riri_engine._markdown_cell("on_replace_all"))
        self.assertEqual(riri_engine._markdown_cell("on_replace_all"), "on_replace_all")

    def test_t21_shared_markdown_code_span_and_sanitizer_golden_vectors(self) -> None:
        self.assertEqual(riri_engine.format_markdown_code_span("a_b_c.py", table_cell=True), "`a_b_c.py`")
        self.assertEqual(riri_engine.format_markdown_code_span("a|b.py", table_cell=True), "`a\\|b.py`")
        self.assertEqual(riri_engine.format_markdown_code_span("a`b.py", table_cell=True), "``a`b.py``")
        self.assertEqual(riri_engine.format_markdown_code_span("`lead`", table_cell=True), "`` `lead` ``")
        self.assertEqual(riri_engine.format_markdown_code_span(" padded ", table_cell=True), "`  padded  `")
        self.assertEqual(riri_engine.format_markdown_code_span("<b>.py", table_cell=True), "`<b>.py`")
        self.assertEqual(riri_engine.format_markdown_code_span("a&b.py", table_cell=True), "`a&b.py`")
        # Bidi overrides stripped, newlines neutralized, zero double-escaping, zero &#95;.
        bidi_name = "safe_\u202eevil\u2066_\u200f\u061c.py"
        rendered_bidi = riri_engine.format_markdown_code_span(bidi_name, table_cell=True)
        self.assertEqual(rendered_bidi, "`safe_evil_.py`")
        for ch in ("\u202e", "\u2066", "\u200f", "\u061c"):
            self.assertNotIn(ch, rendered_bidi)
        nl_rendered = riri_engine.format_markdown_code_span("line1\r\nline2", table_cell=True)
        self.assertEqual(nl_rendered, "`line1\\x0d\\x0aline2`")
        self.assertNotIn("\n", nl_rendered)
        self.assertNotIn("\r", nl_rendered)
        self.assertNotIn("&#95;", nl_rendered)
        self.assertNotIn("&amp;#95;", nl_rendered)

    def test_t17_make_atoms_crlf_cut_guard_never_splits_inside_crlf(self) -> None:
        # Line of length 11 ending with \r\n: "012345678\r\n". With max_bytes=10,
        # naive cut at index 10 would split between '\r' (index 9) and '\n' (index 10).
        line = "012345678\r\n"
        atoms = riri_engine.make_atoms(line, "utf-8", b"", max_bytes=10, max_tokens=100)
        self.assertEqual(b"".join(atom.data for atom in atoms), line.encode("utf-8"))
        for atom in atoms[:-1]:
            self.assertFalse(atom.data.endswith(b"\r"), f"Cut landed inside CRLF: {atom.data!r}")
        self.assertEqual(atoms[0].text, "012345678")
        self.assertEqual(atoms[1].text, "\r\n")

    def test_t22_t18_contiguous_vs_sparse_symbol_spans_and_over_99_parts_ordering(self) -> None:
        # Contiguous run P02..P05 collapses to [P02](...)–[P05](...) with both endpoints linked;
        # sparse P02 and P05 NEVER collapse; >99 parts sort numerically P099 before P100.
        parts = [
            {"number": n, "filename": f"P{n:03d}L{n}-{n}_mod.py", "start_line": n, "end_line": n}
            for n in range(1, 105)
        ]
        # Pass unsorted parts to prove numeric ordering is strictly enforced.
        shuffled_parts = list(reversed(parts))
        contiguous_links = riri_engine._format_contiguous_part_links(shuffled_parts[1:5], part_width=3)
        self.assertEqual(
            contiguous_links,
            "[P100](P100L100-100_mod.py)–[P103](P103L103-103_mod.py)",
        )
        sparse_links = riri_engine._format_contiguous_part_links([parts[1], parts[4]], part_width=3)
        self.assertEqual(
            sparse_links,
            "[P002](P002L2-2_mod.py), [P005](P005L5-5_mod.py)",
        )
        self.assertNotIn("–", sparse_links)
        mixed_links = riri_engine._format_contiguous_part_links(
            [parts[99], parts[98], parts[100], parts[1]],
            part_width=3,
        )
        self.assertEqual(
            mixed_links,
            "[P002](P002L2-2_mod.py), [P099](P099L99-99_mod.py)–[P101](P101L101-101_mod.py)",
        )
    def test_clean_preserves_manual_edits_and_extra_files_in_both_modes(self) -> None:
        for extended in (False, True):
            with self.subTest(extended=extended), tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                source = base / "protected.py"
                output = base / "generated"
                source.write_text(
                    "".join(f"def item_{i}():\n    return {i}\n\n" for i in range(24)),
                    encoding="utf-8",
                )
                args = [
                    "split", str(source), "--output", str(output),
                    "--max-lines", "6", "--max-bytes", "4096",
                    "--max-tokens", "9000", "--threshold-lines", "1",
                    "--threshold-bytes", "0",
                ]
                if not extended:
                    args.append("--compact-output")
                self.assertEqual(riri_engine.main(args), 0)
                part_dir = next(output.glob("*_part"))
                extra = part_dir / "my-notes.txt"
                extra.write_text("keep this user file", encoding="utf-8")
                if extended:
                    protected = part_dir / riri_engine.README_AI
                    protected.write_text(protected.read_text(encoding="utf-8") + "\nUser note.\n", encoding="utf-8")
                else:
                    protected = sorted(part_dir.glob("*.py"))[0]
                    protected.write_bytes(protected.read_bytes() + b"\n# manual edit\n")

                self.assertEqual(riri_engine.main(["clean", str(output), "--yes"]), 0)
                self.assertTrue(part_dir.is_dir())
                self.assertTrue(extra.is_file())
                self.assertTrue(protected.is_file())

    def test_folder_output_keeps_project_index_in_both_modes(self) -> None:
        for extended in (False, True):
            with self.subTest(extended=extended), tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                source = base / "project"
                source.mkdir()
                (source / "one.py").write_text("x = 1\n" * 20, encoding="utf-8")
                (source / "two.py").write_text("y = 2\n" * 20, encoding="utf-8")
                output = base / "generated"
                args = [
                    "split", str(source), "--output", str(output),
                    "--max-lines", "3", "--max-bytes", "4096",
                    "--max-tokens", "9000", "--threshold-lines", "1",
                    "--threshold-bytes", "0",
                ]
                if not extended:
                    args.append("--compact-output")
                self.assertEqual(riri_engine.main(args), 0)
                project_index_path = self._project_index_file(output)
                self.assertTrue(project_index_path.is_file())
                self.assertEqual(project_index_path.name, "0_INDEX_project.md")
                part_dirs = sorted((output / "subpart").rglob("*_part"))
                self.assertEqual(len(part_dirs), 2)
                self.assertEqual(list((output / "subpart").glob("0_INDEX_*.md")), [])
                project_index = project_index_path.read_text(encoding="utf-8")
                self.assertIn("Source index", project_index)
                for part_dir in part_dirs:
                    source_index_path = self._source_index_file(part_dir)
                    self.assertTrue(source_index_path.is_file())
                    self.assertIn(part_dir.relative_to(output).as_posix(), project_index)
                    source_index = source_index_path.read_text(encoding="utf-8")
                    self.assertIn(f"[`{riri_engine.SYMBOL_CATALOG}`]({riri_engine.SYMBOL_CATALOG})", source_index)
                    self.assertTrue((part_dir / riri_engine.SYMBOL_CATALOG).is_file())
                    manifest = riri_engine.load_part_manifest(part_dir)
                    self.assertEqual(manifest["index_format"], 3)
                    self.assertEqual(manifest["extended_output"], extended)
                    if extended:
                        self.assertTrue((part_dir / riri_engine.SOURCE_MANIFEST).is_file())
                        self.assertTrue((part_dir / riri_engine.README_AI).is_file())
                        self.assertGreaterEqual(
                            len([item for item in manifest["parts"] if item.get("context_filename")]),
                            2,
                        )
                        self.assertTrue(all(
                            (part_dir / item["context_filename"]).is_file()
                            for item in manifest["parts"]
                        ))
                    else:
                        self.assertTrue((part_dir / riri_engine.SOURCE_MANIFEST).is_file())
                        self.assertTrue((part_dir / riri_engine.SYMBOL_CATALOG).is_file())
                        self.assertFalse((part_dir / riri_engine.README_AI).exists())
                        self.assertTrue(all(not item.get("context_filename") for item in manifest["parts"]))
                    self.assertEqual(riri_engine.main(["verify", str(part_dir)]), 0)


    def test_force_refresh_preserves_edited_output_as_backup_in_both_modes(self) -> None:
        for extended in (False, True):
            with self.subTest(extended=extended), tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                source = base / "refresh.py"
                output = base / "generated"
                original = "".join(f"def item_{i}():\n    return {i}\n\n" for i in range(24)).encode("utf-8")
                source.write_bytes(original)
                args = [
                    "split", str(source), "--output", str(output),
                    "--max-lines", "6", "--max-bytes", "4096",
                    "--max-tokens", "9000", "--threshold-lines", "1",
                    "--threshold-bytes", "0",
                ]
                if not extended:
                    args.append("--compact-output")
                self.assertEqual(riri_engine.main(args), 0)
                part_dir = next(output.glob("*_part"))
                extra = part_dir / "user-notes.txt"
                extra.write_text("keep this backup file", encoding="utf-8")
                if extended:
                    edited = sorted(part_dir.glob("*.py"))[0]
                    edited.write_bytes(edited.read_bytes() + b"\n# user edit\n")
                else:
                    edited = self._source_index_file(part_dir)
                    edited.write_text(edited.read_text(encoding="utf-8") + "\nUser note.\n", encoding="utf-8")
                edited_content = edited.read_bytes()

                self.assertEqual(riri_engine.main(args + ["--force"]), 0)
                backups = list(output.glob("*_part.backup-*"))
                self.assertEqual(len(backups), 1)
                backup_file = backups[0] / edited.name
                self.assertEqual(backup_file.read_bytes(), edited_content)
                self.assertTrue((backups[0] / extra.name).is_file())

                fresh_part_dir = output / part_dir.name
                self.assertTrue(fresh_part_dir.is_dir())
                fresh_parts = sorted(fresh_part_dir.glob("*.py"))
                self.assertEqual(b"".join(path.read_bytes() for path in fresh_parts), original)
                self.assertEqual(riri_engine.main(["verify", str(fresh_part_dir)]), 0)




    def test_directory_split_logs_one_relative_sources_list_and_relative_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source_root = base / "Project With Spaces"
            nested = source_root / "src"
            nested.mkdir(parents=True)
            files = [nested / "alpha.py", nested / "beta.py"]
            for index, path in enumerate(files):
                path.write_text(
                    "".join(f"def operation_{n}():\n    return {n + index}\n\n" for n in range(30)),
                    encoding="utf-8",
                )
            output = base / "Generated Output"
            log = io.StringIO()
            with contextlib.redirect_stdout(log):
                code = riri_engine.main([
                    "split", str(source_root), "--output", str(output),
                    "--max-lines", "8", "--max-bytes", "4096",
                    "--max-tokens", "9000", "--threshold-lines", "1",
                    "--threshold-bytes", "0", "--compact-output",
                ])

            self.assertEqual(code, 0)
            contents = log.getvalue()
            self.assertIn("Sources (2):", contents)
            self.assertIn("[SOURCE] src/alpha.py", contents)
            self.assertIn("[SOURCE] src/beta.py", contents)
            self.assertIn("[FILE] File 1/2 — src/alpha.py", contents)
            self.assertIn("[FILE] File 2/2 — src/beta.py", contents)
            self.assertNotIn(str(files[0]), contents)
            self.assertNotIn(str(files[1]), contents)
            self.assertIn("[FILE OUT] subpart/src/alpha_part/", contents)
            self.assertIn("[FILE OUT] subpart/src/beta_part/", contents)
            self.assertNotIn(str(output / "subpart" / "src" / "alpha_part"), contents)


    def test_long_duplicate_stems_keep_distinct_outputs_with_and_without_force(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source_root = base / "source"
            source_root.mkdir()
            stem_prefix = "A" * 90
            sources = [
                source_root / f"{stem_prefix}1.py",
                source_root / f"{stem_prefix}2.py",
            ]
            originals = {}
            for index, source in enumerate(sources):
                original = "".join(
                    f"def operation_{index}_{item}():\n    return {item}\n\n"
                    for item in range(36)
                ).encode("utf-8")
                source.write_bytes(original)
                originals[source.name] = original

            output = base / "output"
            args = [
                "split", str(source_root), "--output", str(output),
                "--max-lines", "8", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0", "--no-subpart",
            ]

            self.assertEqual(riri_engine.main(args), 0)
            part_dirs = sorted(output.glob("*_part"))
            self.assertEqual(len(part_dirs), 2)
            manifests = {
                riri_engine.load_part_manifest(part_dir)["source_name"]: part_dir
                for part_dir in part_dirs
            }
            self.assertEqual(set(manifests), set(originals))

            # A forced refresh must refresh two independent destinations, not
            # replace the first source's output with the second source's output.
            self.assertEqual(riri_engine.main(args + ["--force"]), 0)
            refreshed_dirs = sorted(output.glob("*_part"))
            self.assertEqual(len(refreshed_dirs), 2)
            self.assertFalse(list(output.glob("*_part.backup-*")))
            refreshed = {
                riri_engine.load_part_manifest(part_dir)["source_name"]: part_dir
                for part_dir in refreshed_dirs
            }
            self.assertEqual(set(refreshed), set(originals))
            for name, part_dir in refreshed.items():
                self.assertEqual(riri_engine.main(["verify", str(part_dir)]), 0)
                restored = base / f"restored-{name}"
                self.assertEqual(
                    riri_engine.main(["join", str(part_dir), "--output", str(restored)]),
                    0,
                )
                self.assertEqual(restored.read_bytes(), originals[name])

    def test_split_preflights_output_directory_uniqueness_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source_root = base / "source"
            source_root.mkdir()
            for name in ("alpha.py", "beta.py"):
                (source_root / name).write_text(
                    "".join(f"value_{index} = {index}\n" for index in range(60)),
                    encoding="utf-8",
                )
            output = base / "output"
            log = io.StringIO()
            with patch.object(
                riri_engine, "_source_part_dir", return_value=output / "same_part"
            ), contextlib.redirect_stdout(log):
                code = riri_engine.main([
                    "split", str(source_root), "--output", str(output),
                    "--max-lines", "8", "--max-bytes", "4096",
                    "--max-tokens", "9000", "--threshold-lines", "1",
                    "--threshold-bytes", "0", "--no-subpart", "--force",
                ])

            self.assertEqual(code, 2)
            self.assertIn("Output directory collision detected before writing", log.getvalue())
            self.assertIn("No source output was written", log.getvalue())
            self.assertFalse(output.exists())


    def test_patch_version_change_reuses_legacy_cache_without_force(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "upgrade.py"
            output = base / "output"
            source.write_text(
                "".join(f"def item_{index}():\n    return {index}\n\n" for index in range(36)),
                encoding="utf-8",
            )
            args = riri_engine.build_parser().parse_args([
                "split", str(source), "--output", str(output),
                "--max-lines", "8", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0",
            ])

            first = riri_engine.split_one(source, output, source.parent, args)
            self.assertEqual(first["status"], "split")
            part_dir = Path(first["output"])
            manifest_path = part_dir / riri_engine.SOURCE_MANIFEST
            manifest = riri_engine.load_part_manifest(part_dir)

            # Simulate a cache produced by the previous implementation, whose
            # signature included tool_version in the complete config dictionary.
            legacy_signature = riri_engine.sha256_bytes(
                json.dumps(manifest["config"], sort_keys=True).encode("utf-8")
            )
            manifest["config_signature"] = legacy_signature
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False, separators=(",", ":")) + "\n",
                encoding="utf-8",
            )

            previous_tool_version = manifest["tool_version"]
            with patch.object(riri_engine, "TOOL_VERSION", "99.0.0"):
                second = riri_engine.split_one(source, output, source.parent, args)

            self.assertEqual(second["status"], "cached")
            self.assertEqual(second["output"], str(part_dir))
            self.assertEqual(manifest["tool_version"], previous_tool_version)
            self.assertEqual(
                riri_engine.load_part_manifest(part_dir)["tool_version"],
                previous_tool_version,
            )



    def test_bomless_utf16_and_utf32_with_explicit_encoding_split_and_join(self) -> None:
        source_text = "".join(
            f"value_{index:04d} = {index}\n"
            for index in range(240)
        )
        codecs = ("utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be")
        for codec in codecs:
            with self.subTest(codec=codec), tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                source = base / "wide.py"
                output = base / "output"
                original = source_text.encode(codec)  # Deliberately no BOM.
                source.write_bytes(original)

                self.assertFalse(
                    riri_engine._is_binary(original[:8192], codec),
                    f"explicit {codec} must not be rejected for NUL bytes",
                )
                code = riri_engine.main([
                    "split", str(source), "--output", str(output),
                    "--encoding", codec, "--max-lines", "24",
                    "--max-bytes", "65536", "--max-tokens", "9000",
                    "--threshold-lines", "1", "--threshold-bytes", "0",
                    "--compact-output",
                ])
                self.assertEqual(code, 0)
                part_dir = output / "wide_part"
                self.assertTrue(part_dir.is_dir())
                self.assertEqual(riri_engine.main(["verify", str(part_dir)]), 0)

                restored = base / "restored.py"
                self.assertEqual(
                    riri_engine.main(["join", str(part_dir), "--output", str(restored)]),
                    0,
                )
                self.assertEqual(restored.read_bytes(), original)

    def test_sensitive_path_detection_is_scoped_to_selected_source_root(self) -> None:
        home = Path("/home/alice")
        project = home / ".ssh" / "projects" / "demo"

        # Ancestors above the selected project root must not cause false skips.
        self.assertFalse(riri_engine._looks_sensitive(project / "module.py", project))

        # Credential stores below the selected root and sensitive roots chosen
        # directly by the user must still be detected.
        self.assertTrue(riri_engine._looks_sensitive(project / ".aws" / "config", project))
        self.assertTrue(riri_engine._looks_sensitive(home / ".ssh" / "config", home / ".ssh"))
        self.assertTrue(riri_engine._looks_sensitive(
            home / ".config" / "gh" / "hosts.yml", home
        ))
        self.assertTrue(riri_engine._looks_sensitive(
            home / ".config" / "gh" / "hosts.yml", home / ".config" / "gh"
        ))

    def test_project_inside_sensitive_named_parent_can_be_split(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source_root = base / ".ssh" / "projects" / "demo"
            source_root.mkdir(parents=True)
            source = source_root / "module.py"
            original = "".join(
                f"def item_{index}():\n    return {index}\n\n"
                for index in range(30)
            ).encode("utf-8")
            source.write_bytes(original)
            output = base / "output"

            code = riri_engine.main([
                "split", str(source_root), "--output", str(output),
                "--max-lines", "8", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0",
            ])

            self.assertEqual(code, 0)
            part_dir = output / "module_part"
            self.assertTrue(part_dir.is_dir())
            self.assertEqual(riri_engine.main(["verify", str(part_dir)]), 0)
            restored = base / "restored.py"
            self.assertEqual(
                riri_engine.main(["join", str(part_dir), "--output", str(restored)]),
                0,
            )
            self.assertEqual(restored.read_bytes(), original)


class CleanPlanTests(unittest.TestCase):
    @staticmethod
    def _run(*args: str) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = riri_engine.main(list(args))
        return code, output.getvalue()

    @staticmethod
    def _plan(output: str) -> dict:
        marker = "] [CLEAN] CleanPlan: "
        line = next((item for item in output.splitlines() if marker in item), None)
        if line is None:
            raise AssertionError(f"CleanPlan was not emitted:\n{output}")
        return json.loads(line.split(marker, 1)[1])

    def _make_folder_output(self, base: Path, *, create_gitignore: bool = True) -> Path:
        source = base / "project-source"
        source.mkdir(parents=True)
        (source / "one.py").write_text(
            "".join(f"def one_{index}():\n    return {index}\n\n" for index in range(24)),
            encoding="utf-8",
        )
        (source / "two.py").write_text(
            "".join(f"def two_{index}():\n    return {index}\n\n" for index in range(24)),
            encoding="utf-8",
        )
        output = base / "Splitter"
        args = [
            "split", str(source), "--output", str(output),
            "--max-lines", "6", "--max-bytes", "4096",
            "--max-tokens", "9000", "--threshold-lines", "1",
            "--threshold-bytes", "0",
        ]
        if create_gitignore:
            args.append("--create-gitignore")
        code, log = self._run(*args)
        self.assertEqual(code, 0, log)
        return output

    def test_full_output_base_clean_removes_owned_payload_marker_last_and_never_base(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "Reference"
            base.mkdir()
            output = self._make_folder_output(base)
            marker = output / riri_engine.ROOT_MARKER
            project_index = next(output.glob("0_INDEX_*.md"))
            gitignore = output / ".gitignore"
            self.assertTrue(marker.is_file())
            self.assertTrue(project_index.is_file())
            self.assertTrue(gitignore.is_file())
            marker_data = json.loads(marker.read_text(encoding="utf-8"))
            self.assertEqual(marker_data["marker_version"], 2)
            self.assertEqual(
                marker_data["owned_root_artifacts"][project_index.name]["byte_size"],
                project_index.stat().st_size,
            )
            self.assertIn(".gitignore", marker_data["owned_root_artifacts"])

            code, preview_output = self._run(
                "clean", str(output), "--dry-run", "--output-base", str(base),
            )
            self.assertEqual(code, 0, preview_output)
            plan = self._plan(preview_output)
            self.assertEqual(plan["status"], "ready")
            self.assertEqual(plan["targets"], ["Splitter/"])
            self.assertTrue(plan["will_remove_subfolder"])

            removal_order: list[str] = []
            original_unlink = Path.unlink

            def tracked_unlink(path, *args, **kwargs):
                removal_order.append(path.name)
                return original_unlink(path, *args, **kwargs)

            with mock.patch.object(Path, "unlink", tracked_unlink):
                code, clean_output = self._run(
                    "clean", str(output), "--yes", "--permanent-delete",
                    "--output-base", str(base),
                )
            self.assertEqual(code, 0, clean_output)
            self.assertFalse(output.exists())
            self.assertTrue(base.is_dir(), "The user-selected output base must never be removed.")
            self.assertTrue(removal_order)
            self.assertEqual(removal_order[-1], riri_engine.ROOT_MARKER)

            code, absent_output = self._run(
                "clean", str(output), "--dry-run", "--output-base", str(base),
            )
            self.assertEqual(code, 0, absent_output)
            absent_plan = self._plan(absent_output)
            self.assertEqual(absent_plan["status"], "nothing_to_clean")
            self.assertEqual(absent_plan["targets"], [])

    def test_mixed_direct_child_preserves_user_file_and_root_marker(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "Reference"
            base.mkdir()
            output = self._make_folder_output(base)
            user_file = output / "user-notes.txt"
            user_file.write_text("keep this user file\n", encoding="utf-8")
            part_dirs = list((output / "subpart").rglob("*_part"))
            self.assertTrue(part_dirs)

            code, preview_output = self._run(
                "clean", str(output), "--dry-run", "--output-base", str(base),
            )
            self.assertEqual(code, 0, preview_output)
            plan = self._plan(preview_output)
            self.assertFalse(plan["will_remove_subfolder"])
            self.assertTrue(any(item["path"] == "user-notes.txt" for item in plan["preserved"]))

            code, clean_output = self._run(
                "clean", str(output), "--yes", "--output-base", str(base),
            )
            self.assertEqual(code, 0, clean_output)
            self.assertTrue(output.is_dir())
            self.assertTrue(user_file.is_file())
            self.assertTrue((output / riri_engine.ROOT_MARKER).is_file())
            self.assertFalse(any(part.exists() for part in part_dirs))
            self.assertTrue(base.is_dir())

    def test_mixed_direct_child_preserves_modified_index_and_user_gitignore(self) -> None:
        for edited_name in ("project_index", "gitignore"):
            with self.subTest(edited_name=edited_name), tempfile.TemporaryDirectory() as folder:
                base = Path(folder) / "Reference"
                base.mkdir()
                output = self._make_folder_output(base)
                if edited_name == "project_index":
                    retained = next(output.glob("0_INDEX_*.md"))
                else:
                    retained = output / ".gitignore"
                retained.write_bytes(retained.read_bytes() + b"\n# user edit\n")
                marker = output / riri_engine.ROOT_MARKER
                part_dirs = list((output / "subpart").rglob("*_part"))

                code, preview_output = self._run(
                    "clean", str(output), "--dry-run", "--output-base", str(base),
                )
                self.assertEqual(code, 0, preview_output)
                plan = self._plan(preview_output)
                self.assertFalse(plan["will_remove_subfolder"])
                self.assertTrue(any(item["path"] == retained.name for item in plan["preserved"]))

                code, clean_output = self._run(
                    "clean", str(output), "--yes", "--output-base", str(base),
                )
                self.assertEqual(code, 0, clean_output)
                self.assertTrue(output.is_dir())
                self.assertTrue(marker.is_file())
                self.assertTrue(retained.is_file())
                self.assertFalse(any(part.exists() for part in part_dirs))
                self.assertTrue(base.is_dir())

    def test_recycle_bin_moves_whole_verified_subfolder_as_one_item(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "Reference"
            base.mkdir()
            output = self._make_folder_output(base)
            from riri_splitter import trash

            with mock.patch.object(trash, "move_to_trash", return_value=base / "trashed-Splitter") as mover:
                with mock.patch.object(riri_engine, "_rmtree_writable") as permanent_delete:
                    code, log = self._run(
                        "clean", str(output), "--yes", "--recycle-bin",
                        "--output-base", str(base),
                    )
            self.assertEqual(code, 0, log)
            mover.assert_called_once_with(output)
            permanent_delete.assert_not_called()

    def test_clean_yes_plans_once_and_batches_non_marker_trash_before_marker(self) -> None:
        from riri_splitter import trash

        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            output = self._make_folder_output(base)
            order: list[str] = []
            original_plan = riri_engine._build_normal_clean_plan
            plan, actions = original_plan(output, recycle_bin=False)
            plan.update(
                delete_mode="recycle_bin",
                will_remove_subfolder=False,
            )

            def fake_batch(paths):
                paths = list(paths)
                order.append("batch")
                for path in paths:
                    path = Path(path)
                    if path.is_dir():
                        shutil.rmtree(path)
                    else:
                        path.unlink()
                return paths

            def fake_single(path):
                order.append(Path(path).name)
                path = Path(path)
                if path.is_dir():
                    path.rmdir()
                else:
                    path.unlink()
                return Path(path)

            with mock.patch.object(
                riri_engine, "_build_normal_clean_plan", return_value=(plan, actions)
            ) as planner:
                with mock.patch.object(trash, "move_many_to_trash", side_effect=fake_batch) as batch:
                    with mock.patch.object(trash, "move_to_trash", side_effect=fake_single):
                        code, output_log = self._run("clean", str(output), "--yes", "--recycle-bin")
            self.assertEqual(code, 0, output_log)
            planner.assert_called_once()
            batch.assert_called_once()
            self.assertEqual(order[0], "batch")
            self.assertEqual(order[-1], riri_engine.ROOT_MARKER)
            self.assertFalse((output / riri_engine.ROOT_MARKER).exists())

    def test_recycle_bin_failure_never_falls_back_to_permanent_delete(self) -> None:
        from riri_splitter import trash

        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "single.py"
            source.write_text(
                "".join(f"def fn_{index}():\n    return {index}\n\n" for index in range(24)),
                encoding="utf-8",
            )
            output = base / "generated"
            code, split_log = self._run(
                "split", str(source), "--output", str(output),
                "--max-lines", "6", "--max-bytes", "4096",
                "--max-tokens", "9000", "--threshold-lines", "1",
                "--threshold-bytes", "0",
            )
            self.assertEqual(code, 0, split_log)
            part_dir = next(output.glob("*_part"))
            marker = output / riri_engine.ROOT_MARKER
            with mock.patch.object(
                trash, "move_to_trash",
                side_effect=trash.TrashUnavailableError("Recycle Bin disabled"),
            ) as mover:
                with mock.patch.object(riri_engine, "_rmtree_writable") as permanent_delete:
                    code, log = self._run("clean", str(output), "--yes", "--recycle-bin")
            self.assertEqual(code, 2, log)
            mover.assert_called_once_with(part_dir)
            permanent_delete.assert_not_called()
            self.assertTrue(part_dir.is_dir())
            self.assertTrue(marker.is_file())


    def test_absent_root_is_nothing_to_clean_even_when_output_base_is_absent(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder) / "not-created-yet"
            target = parent / "Splitter"
            code, output = self._run(
                "clean", str(target), "--dry-run", "--output-base", str(parent),
            )
            self.assertEqual(code, 0, output)
            plan = self._plan(output)
            self.assertEqual(plan["status"], "nothing_to_clean")
            self.assertEqual(plan["targets"], [])
            self.assertFalse(parent.exists())

    def test_clean_rejects_mutually_exclusive_flags_and_output_base_equal_target(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "generated"
            output.mkdir()
            (output / riri_engine.ROOT_MARKER).write_text(
                json.dumps({
                    "tool_id": riri_engine.TOOL_ID,
                    "marker_version": 2,
                    "owned_root_artifacts": {},
                }),
                encoding="utf-8",
            )
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    riri_engine.main([
                        "clean", str(output), "--recycle-bin", "--permanent-delete",
                    ])
            self.assertEqual(caught.exception.code, 2)
            code, log = self._run(
                "clean", str(output), "--dry-run", "--output-base", str(output),
            )
            self.assertEqual(code, 2, log)
            self.assertTrue(output.is_dir())


    def _make_nested_multi_folder_output(
        self,
        base: Path,
        *,
        no_subpart: bool,
    ) -> Path:
        source = base / "source"
        (source / "core").mkdir(parents=True)
        (source / "ui").mkdir(parents=True)
        (source / "core" / "alpha.py").write_text(
            "".join(
                f"def alpha_{index}():\n    return {index}\n\n"
                for index in range(36)
            ),
            encoding="utf-8",
        )
        (source / "ui" / "beta.py").write_text(
            "".join(
                f"def beta_{index}():\n    return {index}\n\n"
                for index in range(36)
            ),
            encoding="utf-8",
        )
        output_base = base / "Reference"
        output_base.mkdir()
        output = output_base / "Splitter"
        args = [
            "split", str(source), "--output", str(output),
            "--max-lines", "8", "--max-bytes", "4096",
            "--max-tokens", "9000", "--threshold-lines", "1",
            "--threshold-bytes", "0", "--create-gitignore",
        ]
        if no_subpart:
            args.append("--no-subpart")
        code, log = self._run(*args)
        self.assertEqual(code, 0, log)
        part_dirs = sorted(output.rglob("*_part"))
        self.assertEqual({path.name for path in part_dirs}, {"alpha_part", "beta_part"})
        for part in part_dirs:
            self.assertTrue(riri_engine._owned_part_dir(part), str(part))
        return output

    def test_nested_multi_folder_owned_tree_removes_splitter_for_both_layouts(self) -> None:
        for no_subpart in (False, True):
            with self.subTest(no_subpart=no_subpart), tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                output = self._make_nested_multi_folder_output(base, no_subpart=no_subpart)
                output_base = output.parent

                code, preview = self._run(
                    "clean", str(output), "--dry-run", "--output-base", str(output_base),
                )
                self.assertEqual(code, 0, preview)
                plan = self._plan(preview)
                self.assertEqual(plan["status"], "ready")
                self.assertEqual(plan["targets"], ["Splitter/"])
                self.assertTrue(plan["will_remove_subfolder"])

                code, log = self._run(
                    "clean", str(output), "--yes", "--output-base", str(output_base),
                )
                self.assertEqual(code, 0, log)
                self.assertFalse(output.exists())
                self.assertTrue(output_base.is_dir())

    def test_nested_multi_folder_mixed_tree_preserves_unknown_file_and_containers(self) -> None:
        for no_subpart in (False, True):
            with self.subTest(no_subpart=no_subpart), tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                output = self._make_nested_multi_folder_output(base, no_subpart=no_subpart)
                output_base = output.parent
                container = output if no_subpart else output / "subpart"
                core = container / "core"
                ui = container / "ui"
                self.assertTrue(core.is_dir())
                user_file = core / "user.txt"
                user_file.write_text("preserve this content\n", encoding="utf-8")
                alpha_part = core / "alpha_part"
                beta_part = ui / "beta_part"
                self.assertTrue(alpha_part.is_dir())
                self.assertTrue(beta_part.is_dir())

                code, preview = self._run(
                    "clean", str(output), "--dry-run", "--output-base", str(output_base),
                )
                self.assertEqual(code, 0, preview)
                plan = self._plan(preview)
                self.assertFalse(plan["will_remove_subfolder"])
                self.assertIn(alpha_part.relative_to(output).as_posix() + "/", plan["targets"])
                self.assertIn(beta_part.relative_to(output).as_posix() + "/", plan["targets"])
                self.assertTrue(any(
                    item["path"] == user_file.relative_to(output).as_posix()
                    for item in plan["preserved"]
                ))

                code, log = self._run(
                    "clean", str(output), "--yes", "--output-base", str(output_base),
                )
                self.assertEqual(code, 0, log)
                self.assertFalse(alpha_part.exists())
                self.assertFalse(beta_part.exists())
                self.assertTrue(user_file.is_file())
                self.assertEqual(user_file.read_text(encoding="utf-8"), "preserve this content\n")
                self.assertTrue(core.is_dir())
                self.assertTrue(container.is_dir())
                self.assertTrue((output / riri_engine.ROOT_MARKER).is_file())
                self.assertTrue(output.is_dir())
                self.assertTrue(output_base.is_dir())

    def test_recycle_bin_batches_part_leaves_before_removing_empty_intermediate_directories(self) -> None:
        from riri_splitter import trash

        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            output = self._make_nested_multi_folder_output(base, no_subpart=False)
            core = output / "subpart" / "core"
            ui = output / "subpart" / "ui"
            beta_part = ui / "beta_part"
            (core / "user.txt").write_text("preserve", encoding="utf-8")
            batched: list[Path] = []
            singles: list[Path] = []

            def fake_batch(paths):
                batched.extend(Path(path) for path in paths)
                for path in batched:
                    if path.is_dir():
                        shutil.rmtree(path)
                    else:
                        path.unlink()
                return batched

            def fake_single(path):
                path = Path(path)
                singles.append(path)
                path.rmdir()
                return path

            with mock.patch.object(trash, "move_many_to_trash", side_effect=fake_batch) as batch:
                with mock.patch.object(trash, "move_to_trash", side_effect=fake_single):
                    code, log = self._run(
                        "clean", str(output), "--yes", "--recycle-bin",
                        "--output-base", str(output.parent),
                    )
            self.assertEqual(code, 0, log)
            batch.assert_called_once()
            self.assertIn(beta_part, batched)
            self.assertNotIn(ui, batched)
            self.assertIn(ui, singles)
            self.assertTrue((core / "user.txt").is_file())
            self.assertTrue((output / riri_engine.ROOT_MARKER).is_file())

    def test_recycle_bin_refuses_intermediate_directory_that_becomes_nonempty(self) -> None:
        from riri_splitter import trash

        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            output = self._make_nested_multi_folder_output(base, no_subpart=False)
            ui = output / "subpart" / "ui"
            (output / "subpart" / "core" / "user.txt").write_text("preserve", encoding="utf-8")
            late_file = ui / "arrived-before-removal.txt"

            def trash_leaves(paths):
                paths = [Path(path) for path in paths]
                for path in paths:
                    if path.is_dir():
                        shutil.rmtree(path)
                    else:
                        path.unlink()
                late_file.write_text("keep", encoding="utf-8")
                return paths

            with mock.patch.object(trash, "move_many_to_trash", side_effect=trash_leaves) as batch:
                with mock.patch.object(trash, "move_to_trash") as single:
                    code, log = self._run(
                        "clean", str(output), "--yes", "--recycle-bin",
                        "--output-base", str(output.parent),
                    )
            self.assertEqual(code, 2, log)
            batch.assert_called_once()
            single.assert_not_called()
            self.assertTrue(late_file.is_file())
            self.assertTrue((output / riri_engine.ROOT_MARKER).is_file())

    def test_nested_multi_folder_clean_preserves_unrelated_empty_user_directory(self) -> None:
        for no_subpart in (False, True):
            with self.subTest(no_subpart=no_subpart), tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                output = self._make_nested_multi_folder_output(base, no_subpart=no_subpart)
                output_base = output.parent
                empty_user = output / "empty-user-dir"
                empty_user.mkdir()
                part_dirs = list(output.rglob("*_part"))
                self.assertEqual(len(part_dirs), 2)

                code, preview = self._run(
                    "clean", str(output), "--dry-run", "--output-base", str(output_base),
                )
                self.assertEqual(code, 0, preview)
                plan = self._plan(preview)
                self.assertFalse(plan["will_remove_subfolder"])
                self.assertTrue(any(
                    item["path"] == "empty-user-dir" for item in plan["preserved"]
                ))

                code, log = self._run(
                    "clean", str(output), "--yes", "--output-base", str(output_base),
                )
                self.assertEqual(code, 0, log)
                self.assertFalse(any(path.exists() for path in part_dirs))
                self.assertTrue(empty_user.is_dir())
                self.assertTrue((output / riri_engine.ROOT_MARKER).is_file())
                self.assertTrue(output.is_dir())
                self.assertTrue(output_base.is_dir())

    def test_v1_project_index_hash_is_accepted_but_edits_and_missing_hash_are_preserved(self) -> None:
        for index_state in ("unchanged", "edited", "unhashed"):
            with self.subTest(index_state=index_state), tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                output = self._make_folder_output(base, create_gitignore=False)
                root_indexes = sorted(output.glob("0_INDEX_*.md"))
                index_path = root_indexes[0] if root_indexes else output / "INDEX.md"
                marker_path = output / riri_engine.ROOT_MARKER
                marker = json.loads(marker_path.read_text(encoding="utf-8"))
                self.assertEqual(marker["marker_version"], 2)
                project_index_record = dict(marker["project_index"])
                marker["marker_version"] = 1
                marker.pop("owned_root_artifacts", None)
                if index_state == "edited":
                    index_path.write_bytes(index_path.read_bytes() + b"\n# user edit\n")
                elif index_state == "unhashed":
                    project_index_record.pop("sha256", None)
                marker["project_index"] = project_index_record
                marker_path.write_text(json.dumps(marker, indent=2), encoding="utf-8")

                code, preview = self._run("clean", str(output), "--dry-run")
                self.assertEqual(code, 0, preview)
                plan = self._plan(preview)
                if index_state == "unchanged":
                    self.assertNotIn(index_path.name, [
                        item["path"] for item in plan["preserved"]
                    ])
                    self.assertIn(index_path.name, plan["targets"])
                else:
                    self.assertTrue(any(
                        item["path"] == index_path.name for item in plan["preserved"]
                    ))
                    self.assertNotIn(index_path.name, plan["targets"])

                code, log = self._run("clean", str(output), "--yes")
                self.assertEqual(code, 0, log)
                if index_state == "unchanged":
                    self.assertFalse(index_path.exists())
                    self.assertFalse(marker_path.exists())
                else:
                    self.assertTrue(index_path.is_file())
                    self.assertTrue(marker_path.is_file())
                self.assertTrue(output.is_dir())


    def test_nested_repository_handoff_marker_is_a_preserved_traversal_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            output = self._make_nested_multi_folder_output(base, no_subpart=False)
            output_base = output.parent
            handoff = output / "subpart" / "riri-ai-handoff"
            handoff.mkdir()
            (handoff / ".riri-handoff-marker.json").write_text("{}", encoding="utf-8")
            nested_part = handoff / "untrusted_part"
            nested_part.mkdir()
            (nested_part / "user.txt").write_text("keep", encoding="utf-8")

            code, preview = self._run(
                "clean", str(output), "--dry-run", "--output-base", str(output_base),
            )
            self.assertEqual(code, 0, preview)
            plan = self._plan(preview)
            self.assertFalse(plan["will_remove_subfolder"])
            self.assertTrue(any(
                item["path"] == "subpart/riri-ai-handoff"
                for item in plan["preserved"]
            ))
            self.assertFalse(any(
                target.startswith("subpart/riri-ai-handoff")
                for target in plan["targets"]
            ))

            code, log = self._run(
                "clean", str(output), "--yes", "--output-base", str(output_base),
            )
            self.assertEqual(code, 0, log)
            self.assertTrue(handoff.is_dir())
            self.assertTrue((nested_part / "user.txt").is_file())
            self.assertTrue((output / "subpart").is_dir())
            self.assertTrue((output / riri_engine.ROOT_MARKER).is_file())
            self.assertTrue(output.is_dir())

    def test_repository_clean_race_exit_three_emits_repo_decision_protocol(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            handoff = Path(folder) / "riri-ai-handoff"
            handoff.mkdir()
            (handoff / ".riri-handoff-marker.json").write_text("{}", encoding="utf-8")
            plan = {
                "schema_version": 1,
                "mode": "repository_handoff",
                "status": "ready",
                "delete_mode": "permanent",
                "target_root": str(handoff),
                "will_remove_subfolder": True,
                "targets": [handoff.name + "/"],
                "preserved": [],
                "message": "verified before execution",
            }
            from riri_splitter import repo_handoff

            with mock.patch.object(
                repo_handoff, "plan_repository_handoff_clean", return_value=plan,
            ):
                with mock.patch.object(
                    repo_handoff, "clean_repository_handoff", return_value=3,
                ) as clean:
                    with mock.patch.object(riri_engine, "_emit_repo_decision") as decision:
                        code, log = self._run("clean", str(handoff), "--yes")
            self.assertEqual(code, 3, log)
            clean.assert_called_once()
            decision.assert_called_once_with(
                "modified_or_extra",
                None,
                handoff_rel=handoff.name,
                operation="clean",
            )


if __name__ == "__main__":
    unittest.main()
