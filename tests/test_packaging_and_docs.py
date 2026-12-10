"""Regression checks for package metadata and concise user documentation."""

from __future__ import annotations

import importlib
import re
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _toml_section(text: str, name: str) -> str:
    """Return one simple TOML table body for the Python 3.10 fallback."""
    match = re.search(
        rf"(?ms)^\[{re.escape(name)}\]\s*\n(.*?)(?=^\[|\Z)", text
    )
    if match is None:
        raise AssertionError(f"Missing TOML section [{name}]")
    return match.group(1)


class PackagingAndDocsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.project_text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        cls.readme = (ROOT / "README.md").read_text(encoding="utf-8")
        cls.metadata = None
        if sys.version_info >= (3, 11):
            import tomllib

            cls.metadata = tomllib.loads(cls.project_text)

    def test_project_metadata_and_entry_points(self) -> None:
        if self.metadata is not None:
            project = self.metadata["project"]
            self.assertEqual(project["dependencies"], [])
            self.assertEqual(project["requires-python"], ">=3.10")
            self.assertEqual(project["readme"], "README.md")
            self.assertEqual(project["dynamic"], ["version"])
            self.assertEqual(
                self.metadata["tool"]["setuptools"]["dynamic"]["version"]["attr"],
                "riri_splitter.version.VERSION",
            )
            scripts = project["scripts"]
            gui_scripts = project["gui-scripts"]
        else:
            project = _toml_section(self.project_text, "project")
            self.assertRegex(project, r"(?m)^dependencies\s*=\s*\[\]\s*$")
            self.assertIn('requires-python = ">=3.10"', project)
            self.assertIn('readme = "README.md"', project)
            self.assertIn('dynamic = ["version"]', project)
            dynamic = _toml_section(self.project_text, "tool.setuptools.dynamic")
            self.assertRegex(
                dynamic,
                r'version\s*=\s*\{\s*attr\s*=\s*"riri_splitter\.version\.VERSION"\s*\}',
            )
            scripts = _toml_section(self.project_text, "project.scripts")
            gui_scripts = _toml_section(self.project_text, "project.gui-scripts")

        if isinstance(scripts, str):
            self.assertIn('riri = "riri_splitter.cli:main"', scripts)
            self.assertIn('riri-gui = "riri_splitter.bootstrap:main"', gui_scripts)
        else:
            self.assertEqual(scripts["riri"], "riri_splitter.cli:main")
            self.assertEqual(
                gui_scripts["riri-gui"], "riri_splitter.bootstrap:main"
            )

    def test_source_layout_and_build_backend(self) -> None:
        if self.metadata is not None:
            self.assertEqual(
                self.metadata["build-system"]["requires"], ["setuptools>=61.0"]
            )
            self.assertEqual(
                self.metadata["build-system"]["build-backend"],
                "setuptools.build_meta",
            )
            package_find = self.metadata["tool"]["setuptools"]["packages"]["find"]
            self.assertEqual(package_find["where"], ["src"])
            self.assertEqual(package_find["include"], ["riri_splitter*"])
        else:
            build = _toml_section(self.project_text, "build-system")
            self.assertIn('requires = ["setuptools>=61.0"]', build)
            self.assertIn('build-backend = "setuptools.build_meta"', build)
            package_find = _toml_section(
                self.project_text, "tool.setuptools.packages.find"
            )
            self.assertIn('where = ["src"]', package_find)
            self.assertIn('include = ["riri_splitter*"]', package_find)

    def test_entry_point_targets_are_importable_callables(self) -> None:
        for module_name in ("riri_splitter.cli", "riri_splitter.bootstrap"):
            with self.subTest(module=module_name):
                module = importlib.import_module(module_name)
                self.assertTrue(callable(module.main))

    def test_readme_describes_map_hashes_and_editable_install(self) -> None:
        self.assertRegex(self.readme, r"LF-normalized `SHA-256`")
        self.assertNotRegex(
            self.readme,
            r"(?i)default.{0,40}raw-bytes.{0,30}`SHA-256`",
        )
        self.assertIn("`--map-hashes`", self.readme)
        self.assertIn("64 hex", self.readme)
        self.assertIn("`handoff-manifest.json` / `1_MANIFEST.json`", self.readme)
        self.assertIn("`pip install -e .`", self.readme)


if __name__ == "__main__":
    unittest.main()
