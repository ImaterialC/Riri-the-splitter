from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import riri_engine


class EngineWorkflowTests(unittest.TestCase):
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
            part_dirs = list(output.glob("*.parts"))
            self.assertEqual(len(part_dirs), 1)

            self.assertEqual(riri_engine.main(["verify", str(part_dirs[0])]), 0)
            restored = base / "restored.py"
            self.assertEqual(
                riri_engine.main(["join", str(part_dirs[0]), "--output", str(restored)]),
                0,
            )
            self.assertEqual(restored.read_bytes(), source_bytes)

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
            part_dirs = list(output.glob("*.parts"))
            self.assertEqual(len(part_dirs), 1)
            manifest = riri_engine.load_part_manifest(part_dirs[0])
            self.assertEqual(len(manifest["parts"]), 3)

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


if __name__ == "__main__":
    unittest.main()
