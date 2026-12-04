from __future__ import annotations

import unittest

from riri_splitter.gui import _centered_window_origin


class DialogPlacementTests(unittest.TestCase):
    def test_existing_output_prompt_centers_over_main_window(self) -> None:
        self.assertEqual(
            _centered_window_origin(
                parent_x=160, parent_y=90,
                parent_width=900, parent_height=620,
                window_width=500, window_height=320,
                screen_width=1920, screen_height=1080,
            ),
            (360, 240),
        )

    def test_existing_output_prompt_is_clamped_to_visible_screen(self) -> None:
        self.assertEqual(
            _centered_window_origin(
                parent_x=1700, parent_y=900,
                parent_width=700, parent_height=500,
                window_width=600, window_height=400,
                screen_width=1920, screen_height=1080,
            ),
            (1320, 680),
        )

    def test_oversized_dialog_starts_at_visible_screen_origin(self) -> None:
        self.assertEqual(
            _centered_window_origin(
                parent_x=100, parent_y=100,
                parent_width=600, parent_height=400,
                window_width=2200, window_height=1400,
                screen_width=1920, screen_height=1080,
            ),
            (0, 0),
        )


if __name__ == "__main__":
    unittest.main()
