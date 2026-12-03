from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from riri_estimator import estimate_source


class EstimateTests(unittest.TestCase):
    def test_estimate_counts_a_large_source_file(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            output = Path(folder) / "output"
            root.mkdir()
            source = root / "large.py"
            source.write_text("def item():\n    return 1\n\n" * 200, encoding="utf-8")
            settings = {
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
            }
            result = estimate_source(root, output, settings)
            self.assertEqual(result["files"], 1)
            self.assertEqual(result["split_candidates"], 1)
            self.assertGreaterEqual(result["parts"], 2)
            self.assertGreater(result["output_mb"], 0)
            self.assertGreater(result["time_max"], result["time_min"])


if __name__ == "__main__":
    unittest.main()
