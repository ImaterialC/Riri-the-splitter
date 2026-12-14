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
        cls.ci_mirror_guide = (ROOT / "docs/user/CI_MIRROR_BRANCH.md").read_text(
            encoding="utf-8"
        )
        cls.reusable_workflow_path = ROOT / ".github/workflows/publish-ai-slices.yml"
        cls.reusable_workflow = cls.reusable_workflow_path.read_text(encoding="utf-8")
        cls.orchestrator = (ROOT / ".github/scripts/publish_ai_slices.py").read_text(
            encoding="utf-8"
        )
        cls.tests_workflow = (ROOT / ".github/workflows/tests.yml").read_text(
            encoding="utf-8"
        )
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
        self.assertIn("Local Split", self.readme)
        self.assertIn("GitHub CI Mirror", self.readme)
        self.assertIn("ci_state.json", self.readme)
        self.assertIn("Copy CLI --repo-mode Command", self.readme)
        self.assertIn("Riri never automatically stages, commits, pushes, or deletes remote branches.", self.readme)

    def test_getting_started_covers_two_workspaces_and_ci_safeguards(self) -> None:
        guide = (ROOT / "docs/user/GETTING_STARTED.md").read_text(encoding="utf-8")
        for required in (
            "Local Split",
            "GitHub CI Mirror",
            "Reset to Defaults",
            "ci_state.json",
            "profiles.json",
            "Copy CLI --repo-mode Command",
            "Preview Slices",
            "Secret-pattern",
            "Uninstall...",
            "Clean Legacy Local Slices",
            "never automatically stages, commits, pushes, or deletes remote branches",
        ):
            with self.subTest(required=required):
                self.assertIn(required.lower(), guide.lower())

    def test_ci_mirror_guide_is_linked_and_preserves_generation_only_invariant(
        self,
    ) -> None:
        self.assertTrue((ROOT / "docs/user/CI_MIRROR_BRANCH.md").is_file())
        self.assertIn(
            "[CI mirror branch recipe](docs/user/CI_MIRROR_BRANCH.md)", self.readme
        )
        self.assertIn("Riri never runs Git commit or staging commands.", self.readme)

    def test_ci_mirror_recipe_documents_hardened_workflow_contract(self) -> None:
        guide = self.ci_mirror_guide
        self.assertIn("## Standalone manually pinned workflow fallback", guide)
        self.assertIn(
            "actions/checkout@11d5960a326750d5838078e36cf38b85af677262", guide
        )
        self.assertIn("RIRI_COMMIT: 52fbf644c5302857f8e3413648d7904370e56a51", guide)
        self.assertIn('fetch --depth=1 origin "$RIRI_COMMIT"', guide)
        self.assertIn("    permissions:\n      contents: write", guide)
        self.assertIn("cancel-in-progress: true", guide)
        self.assertIn("git status --porcelain", guide)
        self.assertIn('test "$GITHUB_REF" = "refs/heads/main"', guide)
        self.assertIn('git check-ignore -q --no-index -- ai-code-slices', guide)
        self.assertIn("XDG_STATE_HOME", guide)
        self.assertIn("--repo-mode --use-repo-root", guide)
        self.assertIn("Generated on ref: refs/heads/main", guide)
        self.assertIn("Source-Base-HEAD: $BASE_SHA", guide)
        self.assertIn("Riri-Mirror-Branch: true", guide)
        self.assertIn("--force-with-lease", guide)
        self.assertLess(
            guide.index("git interpret-trailers --parse"),
            guide.index("--force-with-lease"),
        )
        self.assertIn('git add -- "${paths[@]}"', guide)
        self.assertIn("-c commit.gpgsign=false", guide)
        self.assertIn("--inject-doc-banner both --yes", guide)
        self.assertIn("only in the `ai-slices` mirror", guide)
        self.assertIn("--ignore docs --ignore backups", guide)
        self.assertIn("!ai-code-slices", guide)
        self.assertIn("!ai-code-slices/**", guide)
        self.assertNotRegex(guide, r"(?m)^\s*git add\s+(?:-A|\.)(?:\s|$)")

    def test_reusable_workflow_contract_and_primary_caller_docs(self) -> None:
        workflow = self.reusable_workflow
        input_names = (
            "mode", "inject_doc_banner", "ignore_patterns", "max_lines", "max_bytes",
            "max_tokens", "threshold_lines", "threshold_bytes", "max_file_mb", "pr_number",
        )
        input_block = workflow.split("    inputs:\n", 1)[1].split("    outputs:", 1)[0]
        declared_inputs = re.findall(r"(?m)^      ([a-z_]+):$", input_block)
        self.assertEqual(declared_inputs, list(input_names))
        for input_name in input_names:
            with self.subTest(input=input_name):
                self.assertRegex(
                    input_block,
                    rf"(?ms)^      {input_name}:\n(?:(?!^      [A-Za-z_]).)*?^        type: string$",
                )
        for input_name in input_names[3:]:
            with self.subTest(default=input_name):
                self.assertRegex(
                    input_block,
                    rf"(?ms)^      {input_name}:\n(?:(?!^      [A-Za-z_]).)*?^        default: \"\"$",
                )
        for forbidden in (
            "map_hashes", "extensions", "encoding", "include_subfolders", "strategy",
            "target_parts", "all_extensions", "context_lines",
        ):
            self.assertNotRegex(input_block, rf"(?m)^      {forbidden}:")
        self.assertIn("workflow_call:", workflow)
        self.assertIn("permissions: {}", workflow)
        self.assertIn("contents: write", workflow)
        self.assertIn("timeout-minutes: 15", workflow)
        self.assertIn("format('riri-ai-slices-{0}-ai-slices', github.repository)", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("job.workflow_repository", workflow)
        self.assertIn("job.workflow_sha", workflow)
        self.assertIn('rm -rf "$riri"', workflow)
        self.assertIn("github.event_name == 'push'", workflow)
        self.assertIn("github.event_name == 'workflow_dispatch'", workflow)
        self.assertIn("github.event_name == 'pull_request'", workflow)
        self.assertIn("inputs.mode != 'teardown'", workflow)
        self.assertIn("inputs.pr_number == ''", workflow)
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", workflow)
        self.assertIn("github.event.pull_request.head.ref", workflow)
        self.assertIn("pr{0}-ai-slices", workflow)
        self.assertIn("github.event.pull_request.head.sha", workflow)
        self.assertIn("github.event.action == 'closed'", workflow)
        self.assertIn("github.event.repository.default_branch", workflow)
        self.assertIn('TARGET_BRANCH = "ai-slices"', self.orchestrator)
        for output_name in ("mirror_sha", "source_sha", "tool_sha", "action_taken", "target_branch"):
            with self.subTest(output=output_name):
                self.assertIn(f"      {output_name}:", workflow)
        self.assertIn("actions/checkout@11d5960a326750d5838078e36cf38b85af677262", workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertNotIn("actions/setup-python@v5", workflow)
        self.assertNotIn("secrets: inherit", workflow)
        self.assertNotIn("pull_request_target", workflow)
        self.assertNotRegex(workflow, r"(?m)^env:")
        self.assertEqual(len(declared_inputs), 10)
        run_blocks = re.findall(r"(?ms)^        run:.*?(?=^      - name:|\Z)", workflow)
        for run_block in run_blocks:
            self.assertNotRegex(run_block, r"\$\{\{\s*inputs\.")
        self.assertIn("      pr_number:\n        description: Optional PR number for manual teardown of pr<N>-ai-slices (empty targets ai-slices).\n        required: false\n        type: string\n        default: \"\"", input_block)
        self.assertIn("      target_branch:", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertNotRegex(workflow, r"\$\{\{\s*inputs\.[^}]+\}\}.*run:")
        self.assertNotIn("${{ github.workflow }}", workflow)
        self.assertIn(".github/scripts/publish_ai_slices.py", workflow)
        self.assertIn(".github/scripts", self.tests_workflow)
        self.assertIn('os: [ubuntu-latest, windows-latest, macos-latest]', self.tests_workflow)
        self.assertIn('python-version: ["3.10", "3.12", "3.13", "3.15"]', self.tests_workflow)

        guide = self.ci_mirror_guide
        reusable_start = guide.index("## GitHub.com reusable workflow")
        fallback_start = guide.index("## Standalone manually pinned workflow fallback")
        self.assertLess(reusable_start, fallback_start)
        reusable_section = guide[reusable_start:fallback_start]
        self.assertIn("pr_number: ${{ inputs.pr_number", reusable_section)
        self.assertIn("permissions: {}", reusable_section)
        for required in (
            "mode: ${{ inputs.mode || 'publish' }}",
            "@<40-char-release-commit-sha> # vX.Y.Z",
            "permissions:",
            "contents: write",
            "no top-level `concurrency:`",
            "no `secrets: inherit`",
            "no `pull_request_target`",
            "workflow_dispatch",
            "teardown",
            "Dependabot",
            "force-push",
            "GITHUB_TOKEN",
            "version-bump-after-merge.yml",
            "manually pinned snapshot",
            "max_lines",
            "max_bytes",
            "max_tokens",
            "threshold_lines",
            "threshold_bytes",
            "max_file_mb",
            "MiB",
            "10,485,760 bytes",
            "one byte",
            "--no-gitignore",
            "--include-untracked",
            "tests/",
            "### Optional PR mirror branches (pr<N>-ai-slices)",
            "types: [opened, synchronize, reopened, closed]",
            "blob/pr<N>-ai-slices/ai-code-slices/00_MAP.md",
            "same-repository pull requests",
            "Fork PRs",
            "automatically tears down",
        ):
            with self.subTest(required=required):
                self.assertIn(required, guide)

    def test_external_orchestrator_is_excluded_from_setuptools_discovery(self) -> None:
        script = ROOT / ".github/scripts/publish_ai_slices.py"
        self.assertTrue(script.is_file())
        self.assertFalse(script.is_relative_to(ROOT / "src"))
        self.assertFalse(script.is_relative_to(ROOT / "src/riri_splitter"))
        if self.metadata is not None:
            find = self.metadata["tool"]["setuptools"]["packages"]["find"]
            self.assertEqual(find["where"], ["src"])
            self.assertEqual(find["include"], ["riri_splitter*"])
        else:
            package_find = _toml_section(
                self.project_text, "tool.setuptools.packages.find"
            )
            self.assertIn('where = ["src"]', package_find)
            self.assertIn('include = ["riri_splitter*"]', package_find)


if __name__ == "__main__":
    unittest.main()
