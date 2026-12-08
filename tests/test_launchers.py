from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import riri_splitter.bootstrap as riri_bootstrap
from riri_splitter.bootstrap import STARTUP_MESSAGES, choose_startup_message


def _quote_windows_argument(value: str) -> str:
    # Matches the quoting helper in run_gui.vbs for valid Windows paths.
    return '"' + value.replace('"', '""') + '"'


class StartupMessageTests(unittest.TestCase):
    def test_startup_message_pool_is_local_unique_and_compact(self) -> None:
        self.assertGreaterEqual(len(STARTUP_MESSAGES), 20)
        self.assertEqual(len(STARTUP_MESSAGES), len(set(STARTUP_MESSAGES)))
        self.assertTrue(all(message.startswith("Riri ") for message in STARTUP_MESSAGES))
        self.assertLessEqual(max(map(len, STARTUP_MESSAGES)), 75)
        self.assertIn("Riri greets Quria...", STARTUP_MESSAGES)
        self.assertIn("Riri is brewing tea...", STARTUP_MESSAGES)

    def test_startup_message_uses_one_random_choice_from_the_local_pool(self) -> None:
        expected = STARTUP_MESSAGES[0]
        with mock.patch("riri_splitter.bootstrap.random.choice", return_value=expected) as chooser:
            self.assertEqual(choose_startup_message(), expected)
        chooser.assert_called_once_with(STARTUP_MESSAGES)

    def test_bootstrap_main_displays_and_forwards_same_startup_message(self) -> None:
        chosen = "Riri is brewing tea..."
        events: list[str] = []
        label_texts: list[str] = []
        label_configs: list[dict] = []
        scheduled: list[tuple[int, object]] = []

        class FakeTclError(Exception):
            pass

        class FakeWidget:
            def __init__(self, _parent=None, **kwargs):
                self.kwargs = kwargs

            def pack(self, **_kwargs):
                return self

        class FakeRoot:
            def iconphoto(self, *_args):
                pass

            def title(self, _value):
                pass

            def geometry(self, _value):
                pass

            def minsize(self, _w, _h):
                pass

            def after(self, delay, callback):
                events.append("after")
                scheduled.append((delay, callback))

            def mainloop(self):
                events.append("mainloop")

            def destroy(self):
                pass

        fake_root = FakeRoot()

        def fake_label(parent=None, **kwargs):
            label_configs.append(dict(kwargs))
            if "text" in kwargs:
                label_texts.append(str(kwargs["text"]))
            return FakeWidget(parent, **kwargs)

        fake_tk = types.ModuleType("tkinter")
        fake_tk.Tk = lambda: fake_root
        fake_tk.PhotoImage = mock.Mock(side_effect=FakeTclError("headless"))
        fake_tk.TclError = FakeTclError

        fake_ttk = types.ModuleType("tkinter.ttk")
        fake_ttk.Frame = FakeWidget
        fake_ttk.Label = fake_label

        fake_messagebox = types.ModuleType("tkinter.messagebox")
        fake_messagebox.showerror = mock.Mock()

        fake_tk.ttk = fake_ttk
        fake_tk.messagebox = fake_messagebox

        dashboard_sentinel = object()
        fake_dashboard_cls = mock.Mock(return_value=dashboard_sentinel)
        fake_gui_module = types.ModuleType("riri_splitter.gui")
        fake_gui_module.RiriDashboard = fake_dashboard_cls

        with (
            mock.patch.dict(sys.modules, {
                "tkinter": fake_tk,
                "tkinter.ttk": fake_ttk,
                "tkinter.messagebox": fake_messagebox,
                "riri_splitter.gui": fake_gui_module,
            }),
            mock.patch.object(riri_bootstrap, "choose_startup_message", return_value=chosen) as chooser,
            mock.patch.object(riri_bootstrap.sys, "argv", ["bootstrap.py", "sample.py"]),
        ):
            riri_bootstrap.main()

            chooser.assert_called_once_with()
            self.assertIn(chosen, label_texts)
            self.assertEqual(riri_bootstrap.STARTUP_MESSAGE_FONT, ("Segoe UI", 12))
            self.assertTrue(
                any(
                    cfg.get("text") == chosen
                    and cfg.get("font") == ("Segoe UI", 12)
                    and cfg.get("justify") == "center"
                    for cfg in label_configs
                )
            )
            self.assertEqual(events, ["after", "mainloop"])
            self.assertEqual(len(scheduled), 1)
            delay, mount_dashboard = scheduled[0]
            self.assertEqual(delay, 80)
            fake_dashboard_cls.assert_not_called()

            # Simulate Tk firing the deferred mount callback after painting the splash.
            mount_dashboard()

        fake_dashboard_cls.assert_called_once()
        call_args, call_kwargs = fake_dashboard_cls.call_args
        self.assertEqual(call_args, (fake_root, ["sample.py"]))
        self.assertIsInstance(call_kwargs["startup_started"], float)
        self.assertEqual(call_kwargs["startup_message"], chosen)
        self.assertIs(fake_root._riri_dashboard, dashboard_sentinel)
        fake_messagebox.showerror.assert_not_called()


class WindowsLauncherTests(unittest.TestCase):
    def test_vbs_wraps_cmd_c_string_in_an_outer_quote_pair(self) -> None:
        root = Path(__file__).resolve().parents[1]
        script = (root / "run_gui.vbs").read_text(encoding="utf-8")
        expected = 'command = "cmd.exe /d /c " & Chr(34) & QuoteArgument(batch) & arguments & Chr(34)'
        self.assertIn(expected, script)

    @unittest.skipUnless(os.name == "nt", "cmd.exe argument parsing is Windows-specific")
    def test_cmd_c_launch_preserves_batch_and_dropped_paths_with_spaces(self) -> None:
        with tempfile.TemporaryDirectory(prefix="Riri launcher test ") as folder:
            root = Path(folder)
            repository = root / "Repository With Spaces"
            repository.mkdir()
            batch = repository / "capture arguments.bat"
            source = root / "Source Folder" / "input file.py"
            source.parent.mkdir()
            captured = root / "Captured Arguments.txt"

            batch.write_bytes(
                b'@echo off\r\n'
                b'> "%~2" echo %~1\r\n'
            )

            command = (
                "cmd.exe /d /c "
                + '"'
                + _quote_windows_argument(str(batch))
                + " "
                + _quote_windows_argument(str(source))
                + " "
                + _quote_windows_argument(str(captured))
                + '"'
            )
            result = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            self.assertEqual(captured.read_text(encoding="utf-8"), str(source) + "\n")


if __name__ == "__main__":
    unittest.main()
