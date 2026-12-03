from __future__ import annotations

import struct
import unittest
from pathlib import Path


class ApplicationIconTests(unittest.TestCase):
    def test_original_png_and_multisize_windows_icon_are_present(self) -> None:
        root = Path(__file__).resolve().parents[1]
        png = (root / "Riri.png").read_bytes()
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))

        ico = (root / "Riri.ico").read_bytes()
        self.assertGreater(len(ico), 1000)
        reserved, image_type, count = struct.unpack("<HHH", ico[:6])
        self.assertEqual(reserved, 0)
        self.assertEqual(image_type, 1)
        self.assertGreaterEqual(count, 3)
        dimensions = set()
        for index in range(count):
            entry = ico[6 + index * 16: 6 + (index + 1) * 16]
            width, height = entry[0] or 256, entry[1] or 256
            dimensions.add((width, height))
        self.assertTrue({(16, 16), (32, 32), (48, 48)}.issubset(dimensions))

    def test_bootstrap_and_dashboard_apply_the_original_png(self) -> None:
        root = Path(__file__).resolve().parents[1]
        bootstrap = (root / "src" / "riri_splitter" / "bootstrap.py").read_text(encoding="utf-8")
        gui = (root / "src" / "riri_splitter" / "gui.py").read_text(encoding="utf-8")
        self.assertIn(' / "Riri.png"', bootstrap)
        self.assertIn("root.iconphoto(True, icon)", bootstrap)
        self.assertIn(' / "Riri.png"', gui)
        self.assertIn("root.iconphoto(True, self._icon_photo)", gui)

    def test_desktop_shortcut_uses_the_ico_and_root_gui_launcher(self) -> None:
        root = Path(__file__).resolve().parents[1]
        script = (root / "Create Riri Shortcut.vbs").read_text(encoding="utf-8")
        self.assertIn('"run_gui.vbs"', script)
        self.assertIn('"Riri.ico"', script)
        self.assertIn('shortcut.IconLocation = iconPath & ",0"', script)
        self.assertIn('shell.SpecialFolders("Desktop")', script)


if __name__ == "__main__":
    unittest.main()
