from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import riri_engine
from riri_estimator import estimate_source


def estimate_settings(**overrides):
    value = {
        "max_lines": 100,
        "max_bytes_kb": 64,
        "max_tokens": 9000,
        "threshold_lines": 1,
        "threshold_bytes_kb": 0,
        "context_lines": 4,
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


class AuditRegressionTests(unittest.TestCase):
    def _split(self, source: Path, output: Path) -> Path:
        source.write_text(
            "".join(f"def item_{index}():\n    return {index}\n\n" for index in range(24)),
            encoding="utf-8",
        )
        code = riri_engine.main([
            "split", str(source), "--output", str(output),
            "--max-lines", "8", "--max-bytes", "4096",
            "--max-tokens", "9000", "--threshold-lines", "1",
            "--threshold-bytes", "0",
        ])
        self.assertEqual(code, 0)
        return next(output.glob("*_part"))

    def test_docker_credential_path_is_sensitive_and_estimate_skips_it(self) -> None:
        self.assertTrue(riri_engine._looks_sensitive(Path("project/.docker/config.json")))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "project"
            docker = root / ".docker"
            docker.mkdir(parents=True)
            (docker / "config.json").write_text(
                '{"auths":{"registry.example":{"auth":"dXNlcjpwYXNzd29yZA=="}}}',
                encoding="utf-8",
            )
            result = estimate_source(root, Path(folder) / "output", estimate_settings())
            self.assertEqual(result["files"], 0)
            self.assertEqual(result["skipped_sensitive"], 1)

    def test_estimate_does_not_exclude_source_when_output_is_its_ancestor(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = base / "project" / "src"
            root.mkdir(parents=True)
            (root / "module.py").write_text("value = 1\n", encoding="utf-8")
            result = estimate_source(root, base, estimate_settings())
            self.assertEqual(result["files"], 1)
            self.assertEqual(result["skipped_sensitive"], 0)

    def test_exact_parts_has_an_explicit_backpointer_memory_limit(self) -> None:
        source_text = "".join(f"value_{index} = {index}\n" for index in range(6))
        atoms = riri_engine.make_atoms(source_text, "utf-8", b"", 4096, 9000)
        analysis = riri_engine.analyse_python(source_text)
        with mock.patch.object(riri_engine, "MAX_EXACT_DP_CELLS", 1):
            with self.assertRaisesRegex(RuntimeError, "safe limit"):
                riri_engine.make_partition(
                    atoms, analysis, max_lines=3, max_bytes=4096,
                    max_tokens=9000, target_parts=2,
                )

    def test_join_rejects_parts_and_manifest_changed_without_matching_index(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "module.py"
            output_root = base / "generated"
            part_dir = self._split(source, output_root)
            manifest_path = part_dir / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

            first = manifest["parts"][0]
            part_path = part_dir / first["filename"]
            changed = part_path.read_bytes() + b" "
            part_path.write_bytes(changed)
            first["raw_bytes"] = len(changed)
            first["sha256"] = hashlib.sha256(changed).hexdigest()
            rebuilt = b"".join(
                (part_dir / item["filename"]).read_bytes()
                for item in manifest["parts"]
            )
            digest = hashlib.sha256(rebuilt).hexdigest()
            manifest["source_bytes"] = len(rebuilt)
            manifest["source_sha256"] = digest
            manifest["reconstruction_sha256"] = digest
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

            restored = base / "restored.py"
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = riri_engine.main([
                    "join", str(part_dir), "--output", str(restored),
                ])
            self.assertNotEqual(code, 0)
            self.assertIn("INDEX.md differs from the manifest", output.getvalue())
            self.assertFalse(restored.exists())

    def test_extended_manifest_size_is_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            part_dir = self._split(base / "module.py", base / "generated")
            with mock.patch.object(riri_engine, "MAX_MANIFEST_BYTES", 16):
                with self.assertRaisesRegex(RuntimeError, "exceeds the"):
                    riri_engine.load_part_manifest(part_dir)

    def test_declared_reconstruction_size_is_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            part_dir = self._split(base / "module.py", base / "generated")
            with mock.patch.object(riri_engine, "MAX_RECONSTRUCTION_BYTES", 1):
                with self.assertRaisesRegex(RuntimeError, "Reconstruction exceeds"):
                    riri_engine.load_part_manifest(part_dir)

    def test_root_index_fallback_never_overwrites_unowned_user_files(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            index = root / "INDEX.md"
            fallback = root / "AI_SPLIT_INDEX.generated.md"
            index.write_text("user index\n", encoding="utf-8")
            fallback.write_text("user fallback\n", encoding="utf-8")
            riri_engine._write_root_index(root, [{
                "status": "split", "source": "module.py", "parts": 2,
                "output": str(root / "module_part"),
            }])
            self.assertEqual(index.read_text(encoding="utf-8"), "user index\n")
            self.assertEqual(fallback.read_text(encoding="utf-8"), "user fallback\n")
            generated = [
                path for path in root.glob("AI_SPLIT_INDEX.generated-*.md")
                if "<!-- AI_CODE_SPLITTER_GENERATED_INDEX -->" in path.read_text(encoding="utf-8")
            ]
            self.assertEqual(len(generated), 1)

    @unittest.skipUnless(os.name == "nt", "Windows junction semantics only")
    def _create_junction(self, link: Path, target: Path) -> None:
        result = subprocess.run(
            f'mklink /J "{link}" "{target}"',
            shell=True,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0 or not link.exists():
            self.skipTest(f"Could not create a Windows junction: {result.stderr or result.stdout}")

    @unittest.skipUnless(os.name == "nt", "Windows junction semantics only")
    def test_source_scans_do_not_traverse_junctions(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "source"
            outside = base / "outside"
            source.mkdir()
            outside.mkdir()
            local_file = source / "local.py"
            local_file.write_text("local = 1\n", encoding="utf-8")
            external_file = outside / "external.py"
            external_file.write_text("external = 1\n", encoding="utf-8")
            self._create_junction(source / "linked", outside)

            args = riri_engine.build_parser().parse_args([
                "split", str(source), "--all-extensions",
            ])
            files, _ = riri_engine.collect_targets(source, base / "output", args)
            self.assertEqual(files, [local_file])

            estimate = estimate_source(
                source, base / "output", estimate_settings(filter_extensions=False),
            )
            self.assertEqual(estimate["files"], 1)

    @unittest.skipUnless(os.name == "nt", "Windows junction semantics only")
    def test_clean_prunes_output_junction_and_never_deletes_external_parts(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            output = base / "generated"
            local_part = self._split(base / "local.py", output)

            vault = base / "vault"
            vault.mkdir()
            external_part = self._split(base / "external.py", vault)
            self._create_junction(output / "external_link", vault)

            code = riri_engine.main(["clean", str(output), "--yes"])
            self.assertEqual(code, 0)
            self.assertFalse(local_part.exists())
            self.assertTrue(external_part.is_dir())

    @unittest.skipUnless(os.name == "nt", "Windows junction semantics only")
    def test_clean_preserves_owned_part_tree_containing_junction_even_with_delete_modified(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            output = base / "generated"
            part_dir = self._split(base / "module.py", output)
            vault = base / "vault"
            vault.mkdir()
            sentinel = vault / "keep.txt"
            sentinel.write_text("outside output root", encoding="utf-8")
            self._create_junction(part_dir / "outside_link", vault)

            code = riri_engine.main([
                "clean", str(output), "--yes", "--delete-modified",
            ])
            self.assertEqual(code, 0)
            self.assertTrue(part_dir.is_dir())
            self.assertTrue(sentinel.is_file())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "outside output root")


if __name__ == "__main__":
    unittest.main()
