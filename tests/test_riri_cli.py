from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import riri_cli
from riri_cli import PRESETS, build_engine_args, default_output, load_config, save_config


class PresetTests(unittest.TestCase):
    def test_exactly_five_presets(self) -> None:
        self.assertEqual(list(PRESETS), ["1", "2", "3", "4", "5"])
        for preset in PRESETS.values():
            self.assertGreater(preset["max_lines"], 0)
            self.assertGreater(preset["max_bytes"], 0)
            self.assertGreater(preset["max_tokens"], 0)

    def test_presets_have_distinct_line_budgets(self) -> None:
        self.assertEqual(len({item["max_lines"] for item in PRESETS.values()}), 5)

    def test_build_split_command(self) -> None:
        args = build_engine_args(Path("source.py"), Path("out"), "5", dry_run=True)
        self.assertEqual(args[0], "split")
        self.assertIn("--dry-run", args)
        self.assertEqual(args[args.index("--max-lines") + 1], "300")
        self.assertEqual(args[args.index("--max-bytes") + 1], str(32 * 1024))

    def test_cli_preset_expansion_respects_explicit_values(self) -> None:
        expanded = riri_cli._add_cli_preset([
            "split", "app.py", "--preset", "3", "--max-lines", "500"
        ])
        self.assertIsNotNone(expanded)
        assert expanded is not None
        self.assertEqual(expanded[expanded.index("--max-lines") + 1], "500")
        self.assertEqual(expanded[expanded.index("--max-bytes") + 1], str(96 * 1024))
        self.assertEqual(expanded[expanded.index("--max-tokens") + 1], "13500")

    def test_invalid_cli_preset_is_rejected(self) -> None:
        self.assertIsNone(riri_cli._add_cli_preset(["split", "app.py", "--preset", "9"]))

    def test_file_output_default_uses_parent_folder(self) -> None:
        self.assertEqual(default_output(Path("C:/project/main.py")), Path("C:/project/.riri_output"))

    def test_config_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            value = {"source": "C:/work/app.py", "output": "C:/work/out", "preset": "4"}
            save_config(value, path)
            self.assertEqual(load_config(path), value)

    def test_invalid_config_falls_back_to_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text("{broken", encoding="utf-8")
            self.assertEqual(load_config(path), {})


if __name__ == "__main__":
    unittest.main()
