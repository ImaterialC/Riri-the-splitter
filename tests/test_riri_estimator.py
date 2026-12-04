from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from riri_splitter.estimator import estimate_source


def settings(**overrides):
    value = {
        "max_lines": 100,
        "max_bytes_kb": 64,
        "max_tokens": 9000,
        "threshold_lines": 100,
        "threshold_bytes_kb": 32,
        "context_lines": 24,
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


class EstimateTests(unittest.TestCase):
    def test_estimate_counts_a_large_source_file(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            output = Path(folder) / "output"
            root.mkdir()
            source = root / "large.py"
            source.write_text("def item():\n    return 1\n\n" * 200, encoding="utf-8")
            result = estimate_source(root, output, settings())

            self.assertEqual(result["files"], 1)
            self.assertEqual(result["split_candidates"], 1)
            self.assertGreaterEqual(result["parts"], 2)
            self.assertGreater(result["output_mb"], 0)
            self.assertGreater(result["time_max"], result["time_min"])

    def test_threshold_trigger_does_not_predict_split_when_all_budgets_fit(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            (root / "small.py").write_text("x = 1\n" * 30, encoding="utf-8")
            result = estimate_source(
                root,
                Path(folder) / "output",
                settings(max_lines=500, threshold_lines=1, threshold_bytes_kb=1024),
            )

            self.assertEqual(result["files"], 1)
            self.assertEqual(result["split_candidates"], 0)
            self.assertEqual(result["parts"], 0)

    def test_utf32_bom_is_decoded_instead_of_misread_as_utf16_or_binary(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            text = "def item():\n    return 1\n\n" * 150
            (root / "utf32.py").write_bytes(text.encode("utf-32"))
            result = estimate_source(
                root,
                Path(folder) / "output",
                settings(threshold_lines=1, threshold_bytes_kb=1024),
            )

            self.assertEqual(result["files"], 1)
            self.assertEqual(result["skipped_binary"], 0)
            self.assertGreater(result["tokens"], 0)
            self.assertEqual(result["split_candidates"], 1)

    def test_estimator_scopes_sensitive_paths_to_selected_root(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = base / ".ssh" / "projects" / "demo"
            root.mkdir(parents=True)
            (root / "safe.py").write_text("safe = 1\\n", encoding="utf-8")
            nested_credentials = root / ".aws"
            nested_credentials.mkdir()
            (nested_credentials / "credentials.py").write_text(
                "secret = 1\\n", encoding="utf-8"
            )

            result = estimate_source(root, base / "output", settings())

            self.assertEqual(result["files"], 1)
            self.assertEqual(result["skipped_sensitive"], 1)

    def test_folder_scan_controls_change_file_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = base / "source"
            nested = root / "nested"
            nested.mkdir(parents=True)
            (root / "root.py").write_text("root = 1\n", encoding="utf-8")
            (root / "root.log").write_text("root log\n", encoding="utf-8")
            (nested / "child.py").write_text("child = 1\n", encoding="utf-8")
            (nested / "child.log").write_text("child log\n", encoding="utf-8")

            root_only_filtered = estimate_source(
                root,
                base / "output",
                settings(include_subfolders=False, filter_extensions=True),
            )
            self.assertEqual(root_only_filtered["files"], 1)

            root_only_all = estimate_source(
                root,
                base / "output",
                settings(include_subfolders=False, filter_extensions=False),
            )
            self.assertEqual(root_only_all["files"], 2)

            recursive_filtered = estimate_source(
                root,
                base / "output",
                settings(include_subfolders=True, filter_extensions=True),
            )
            self.assertEqual(recursive_filtered["files"], 2)

    def test_directory_scan_skips_file_and_directory_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = base / "source"
            outside = base / "outside"
            root.mkdir()
            outside.mkdir()
            (root / "real.py").write_text("x = 1\n", encoding="utf-8")
            (outside / "external.py").write_text("x = 2\n" * 1000, encoding="utf-8")
            try:
                (root / "linked.py").symlink_to(outside / "external.py")
                (root / "linked_dir").symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("Symbolic links are not available in this environment")

            result = estimate_source(root, base / "output", settings())
            self.assertEqual(result["files"], 1)


    def test_max_budget_estimate_shows_strict_and_tolerant_part_count_range(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            (root / "large.py").write_text("x = 1\n" * 1200, encoding="utf-8")

            result = estimate_source(
                root, Path(folder) / "output",
                settings(
                    max_lines=100, max_bytes_kb=64, max_tokens=9000,
                    threshold_lines=1, threshold_bytes_kb=0,
                ),
            )
            detail = result["files_detail"][0]
            self.assertEqual(detail["parts_by_budget"]["lines"], 12)
            self.assertEqual(detail["parts_by_tolerance"]["lines"], 11)
            self.assertEqual((detail["estimated_parts_min"], detail["estimated_parts_max"]), (11, 12))
            self.assertEqual(result["parts_min"], 11)
            self.assertEqual(result["parts_max"], 12)
            self.assertEqual(result["parts_delta"], 1)
            self.assertIn("structural line allowance", detail["reason"])

    def test_exact_parts_estimate_keeps_strict_and_tolerant_columns_identical(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            (root / "exact.py").write_text("x = 1\n" * 105, encoding="utf-8")

            result = estimate_source(
                root, Path(folder) / "output",
                settings(
                    strategy="exact_parts", target_parts=2,
                    max_lines=100, max_bytes_kb=64, max_tokens=9000,
                    threshold_lines=1, threshold_bytes_kb=0,
                ),
            )
            detail = result["files_detail"][0]
            self.assertEqual(detail["parts_by_tolerance"], detail["parts_by_budget"])
            self.assertEqual((detail["estimated_parts_min"], detail["estimated_parts_max"]), (2, 2))
            self.assertTrue(result["exact_parts_mode"])

    def test_whole_source_can_be_kept_when_only_lines_exceed_within_tolerance(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            (root / "single_function.py").write_text("x = 1\n" * 105, encoding="utf-8")

            result = estimate_source(
                root, Path(folder) / "output",
                settings(
                    max_lines=100, max_bytes_kb=64, max_tokens=9000,
                    threshold_lines=1, threshold_bytes_kb=0,
                ),
            )
            detail = result["files_detail"][0]
            self.assertEqual(detail["status"], "kept")
            self.assertEqual(detail["estimated_parts_min"], 0)
            self.assertEqual(detail["estimated_parts_max"], 0)
            self.assertIn("may remain whole", detail["reason"])

    def test_byte_budget_does_not_relax_with_line_tolerance(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            (root / "large.js").write_text(("x" * 100 + "\n") * 1200, encoding="utf-8")

            result = estimate_source(
                root, Path(folder) / "output",
                settings(
                    max_lines=100, max_bytes_kb=1, max_tokens=100000,
                    threshold_lines=1, threshold_bytes_kb=0,
                ),
            )
            detail = result["files_detail"][0]
            self.assertGreater(detail["parts_by_budget"]["size"], detail["parts_by_tolerance"]["lines"])
            self.assertEqual(detail["estimated_parts_min"], detail["estimated_parts_max"])
            self.assertEqual(detail["estimated_parts_delta"], 0)

    def test_line_budget_is_reported_as_the_part_count_driver(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            (root / "lines.py").write_text("x = 1\n" * 20, encoding="utf-8")
            result = estimate_source(
                root, Path(folder) / "output",
                settings(max_lines=4, max_bytes_kb=64, max_tokens=10000, threshold_lines=1, threshold_bytes_kb=0),
            )
            detail = result["files_detail"][0]
            self.assertEqual(detail["parts_by_budget"], {"lines": 5, "size": 1, "tokens": 1})
            self.assertEqual(detail["part_count_drivers"], ["lines"])
            self.assertEqual(len(detail["parts"]), 5)
            self.assertTrue(all("limiting_budget" in part and "utilization" in part for part in detail["parts"]))

    def test_byte_budget_is_reported_as_the_part_count_driver(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            (root / "minified.js").write_text("x" * 6000, encoding="utf-8")
            result = estimate_source(
                root, Path(folder) / "output",
                settings(max_lines=1000, max_bytes_kb=1, max_tokens=100000, threshold_lines=1, threshold_bytes_kb=0),
            )
            detail = result["files_detail"][0]
            self.assertEqual(detail["parts_by_budget"]["lines"], 1)
            self.assertGreater(detail["parts_by_budget"]["size"], 1)
            self.assertEqual(detail["part_count_drivers"], ["size"])
            self.assertGreater(len(detail["parts"]), 1)
            self.assertTrue(all(part["lines"] >= 1 for part in detail["parts"]))

    def test_token_budget_is_reported_as_the_part_count_driver(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            (root / "many_tokens.py").write_text("x = 1\n" * 100, encoding="utf-8")
            result = estimate_source(
                root, Path(folder) / "output",
                settings(max_lines=1000, max_bytes_kb=64, max_tokens=10, threshold_lines=1, threshold_bytes_kb=0),
            )
            detail = result["files_detail"][0]
            self.assertEqual(detail["parts_by_budget"]["lines"], 1)
            self.assertEqual(detail["parts_by_budget"]["size"], 1)
            self.assertGreater(detail["parts_by_budget"]["tokens"], 1)
            self.assertEqual(detail["part_count_drivers"], ["tokens"])

    def test_exact_parts_below_budget_minimum_are_marked_infeasible(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            (root / "exact.py").write_text("x = 1\n" * 24, encoding="utf-8")
            result = estimate_source(
                root, Path(folder) / "output",
                settings(
                    strategy="exact_parts", target_parts=2,
                    max_lines=4, max_bytes_kb=64, max_tokens=10000,
                    threshold_lines=1, threshold_bytes_kb=0,
                ),
            )
            detail = result["files_detail"][0]
            self.assertEqual(detail["status"], "infeasible")
            self.assertEqual(detail["minimum_budget_parts"], 6)
            self.assertIn("At least 6 parts", detail["reason"])

    def test_exact_parts_at_or_above_budget_minimum_are_projected(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            (root / "exact.py").write_text("x = 1\n" * 24, encoding="utf-8")
            result = estimate_source(
                root, Path(folder) / "output",
                settings(
                    strategy="exact_parts", target_parts=8,
                    max_lines=4, max_bytes_kb=64, max_tokens=10000,
                    threshold_lines=1, threshold_bytes_kb=0,
                ),
            )
            detail = result["files_detail"][0]
            self.assertEqual(detail["status"], "split")
            self.assertEqual(len(detail["parts"]), 8)
            self.assertEqual(len(detail["part_count_drivers"]), 1)

    def test_large_file_discloses_sampled_estimates_and_output_mode_changes_size(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            (root / "large.py").write_text("x = 123456789\n" * 12000, encoding="utf-8")
            extended = estimate_source(
                root, Path(folder) / "extended",
                settings(max_lines=1000, max_bytes_kb=64, max_tokens=9000, threshold_lines=1, threshold_bytes_kb=0, extended_context=True),
            )
            compact = estimate_source(
                root, Path(folder) / "compact",
                settings(max_lines=1000, max_bytes_kb=64, max_tokens=9000, threshold_lines=1, threshold_bytes_kb=0, extended_context=False),
            )
            detail = extended["files_detail"][0]
            self.assertTrue(detail["sampled"])
            self.assertIn("64 KiB prefix", detail["confidence"])
            self.assertLess(compact["output_mb"], extended["output_mb"])



    def test_equal_line_and_size_budgets_are_both_reported_as_drivers(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            (root / "balanced.py").write_text(("x" * 460 + "\n") * 24, encoding="utf-8")
            result = estimate_source(
                root, Path(folder) / "output",
                settings(max_lines=4, max_bytes_kb=2, max_tokens=100000, threshold_lines=1, threshold_bytes_kb=0),
            )
            detail = result["files_detail"][0]
            self.assertEqual(detail["parts_by_budget"]["lines"], 6)
            self.assertEqual(detail["parts_by_budget"]["size"], 6)
            self.assertEqual(detail["parts_by_budget"]["tokens"], 1)
            self.assertEqual(detail["part_count_drivers"], ["lines", "size"])

    def test_small_file_reports_full_file_sampling_basis(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            (root / "small.py").write_text("x = 1\n" * 12, encoding="utf-8")
            result = estimate_source(
                root, Path(folder) / "output",
                settings(max_lines=500, max_bytes_kb=64, max_tokens=9000, threshold_lines=1, threshold_bytes_kb=0),
            )
            detail = result["files_detail"][0]
            self.assertFalse(detail["sampled"])
            self.assertEqual(detail["confidence"], "whole file sampled")
            self.assertEqual(detail["sample_bytes"], detail["bytes"])



if __name__ == "__main__":
    unittest.main()
