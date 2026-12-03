#!/usr/bin/env python3
"""Riri Splitter CLI — fast, low-friction front end for the splitting engine."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import riri_engine as engine

APP_NAME = "Riri Splitter"
CONFIG_VERSION = 1

PRESETS: dict[str, dict[str, Any]] = {
    "1": {"name": "Cepat", "hint": "400 baris · 48 KB · 6.000 token", "max_lines": 400, "max_bytes": 48 * 1024, "max_tokens": 6000, "context_lines": 16},
    "2": {"name": "Seimbang", "hint": "600 baris · 64 KB · 9.000 token", "max_lines": 600, "max_bytes": 64 * 1024, "max_tokens": 9000, "context_lines": 24},
    "3": {"name": "Konteks luas", "hint": "900 baris · 96 KB · 13.500 token", "max_lines": 900, "max_bytes": 96 * 1024, "max_tokens": 13500, "context_lines": 32},
    "4": {"name": "Monolith", "hint": "1.200 baris · 128 KB · 18.000 token", "max_lines": 1200, "max_bytes": 128 * 1024, "max_tokens": 18000, "context_lines": 40},
    "5": {"name": "Debug detail", "hint": "300 baris · 32 KB · 5.000 token", "max_lines": 300, "max_bytes": 32 * 1024, "max_tokens": 5000, "context_lines": 30},
}
COMMANDS = {"split", "verify", "join", "clean"}


def config_path() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "RiriSplitter" / "config.json"


def load_config(path: Path | None = None) -> dict[str, Any]:
    target = path or config_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("config_version") != CONFIG_VERSION:
            return {}
        preset = str(data.get("preset", "2"))
        if preset not in PRESETS:
            preset = "2"
        return {
            "source": str(data.get("source", "")),
            "output": str(data.get("output", "")),
            "preset": preset,
        }
    except (OSError, ValueError, TypeError):
        return {}


def save_config(data: dict[str, Any], path: Path | None = None) -> Path:
    target = path or config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    preset = str(data.get("preset", "2"))
    payload = {
        "config_version": CONFIG_VERSION,
        "source": str(data.get("source", "")),
        "output": str(data.get("output", "")),
        "preset": preset if preset in PRESETS else "2",
    }
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(target)
    return target


def default_output(source: Path) -> Path:
    base = source.parent if source.is_file() or source.suffix else source
    return base / ".riri_output"


def build_engine_args(source: Path | str, output: Path | str, preset: str = "2", dry_run: bool = False) -> list[str]:
    selected = PRESETS.get(str(preset), PRESETS["2"])
    args = [
        "split", str(source), "-o", str(output),
        "--max-lines", str(selected["max_lines"]),
        "--max-bytes", str(selected["max_bytes"]),
        "--max-tokens", str(selected["max_tokens"]),
        "--context-lines", str(selected["context_lines"]),
    ]
    if dry_run:
        args.append("--dry-run")
    return args


def _add_cli_preset(args: list[str]) -> list[str] | None:
    """Expand a preset shortcut without replacing explicit budget flags."""
    if not args or args[0] != "split" or "--preset" not in args:
        return args
    index = args.index("--preset")
    if index + 1 >= len(args) or args[index + 1] not in PRESETS:
        print("--preset harus bernilai 1 sampai 5.")
        return None
    preset = PRESETS[args[index + 1]]
    result = args[:index] + args[index + 2:]
    options = (
        ("--max-lines", preset["max_lines"]),
        ("--max-bytes", preset["max_bytes"]),
        ("--max-tokens", preset["max_tokens"]),
        ("--context-lines", preset["context_lines"]),
    )
    for option, value in options:
        if not any(item == option or item.startswith(option + "=") for item in result):
            result.extend([option, str(value)])
    return result


def _read_source(default: str = "") -> Path | None:
    while True:
        label = f"File/folder sumber [{default}]" if default else "Path file/folder sumber"
        raw = input(label + "\n> ").strip().strip('"')
        raw = raw or default
        if not raw:
            print("Masukkan path sumber, atau ketik Q untuk keluar.")
            continue
        if raw.lower() == "q":
            return None
        candidate = Path(raw).expanduser()
        try:
            candidate = candidate.resolve()
        except OSError:
            pass
        if candidate.is_file() or candidate.is_dir():
            return candidate
        print(f"Path tidak ditemukan: {candidate}")


def _read_output(default: Path) -> Path:
    raw = input(f"Folder hasil [Enter = {default}]\n> ").strip().strip('"')
    return Path(raw).expanduser().resolve() if raw else default.resolve()


def _choose_preset(default: str) -> str:
    print("\nPilih preset:")
    for key, item in PRESETS.items():
        marker = "  (aktif)" if key == default else ""
        print(f"  [{key}] {item['name']:<14} {item['hint']}{marker}")
    raw = input(f"Preset [Enter = {default}]: ").strip()
    return raw if raw in PRESETS else default


def _run_wizard(preselected: Path | None = None) -> int:
    config = load_config()
    source_default = str(preselected or config.get("source", ""))
    while True:
        print("\nRIRI SPLITTER 4.0")
        print("Pecah file besar atau satu folder proyek menjadi bagian yang mudah dibaca AI.")
        source = _read_source(source_default)
        if source is None:
            return 0
        source_default = str(source)
        saved_output = config.get("output", "") if str(config.get("source", "")) == str(source) else ""
        output = _read_output(Path(saved_output) if saved_output else default_output(source))
        preset = _choose_preset(str(config.get("preset", "2")))
        settings = {"source": str(source), "output": str(output), "preset": preset}

        while True:
            print("\nPilih tindakan:")
            print("  [1] Split sekarang")
            print("  [2] Preview dulu (tanpa membuat file)")
            print("  [3] Ganti sumber / output / preset")
            print("  [4] Bersihkan hasil Riri di folder output")
            print("  [S] Simpan pengaturan untuk pemakaian berikutnya")
            print("  [Q] Keluar")
            action = input("> ").strip().lower() or "1"
            if action in {"1", "2"}:
                return engine.main(build_engine_args(source, output, preset, dry_run=(action == "2")))
            if action == "3":
                config.update(settings)
                break
            if action == "4":
                print("Folder hasil hanya dibersihkan setelah konfirmasi engine.")
                return engine.main(["clean", str(output)])
            if action == "s":
                try:
                    saved = save_config(settings)
                    print(f"Pengaturan tersimpan: {saved}")
                except OSError as exc:
                    print(f"Gagal menyimpan pengaturan: {exc}")
                return 0
            if action == "q":
                return 0
            print("Pilihan tidak dikenal.")


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in COMMANDS:
        expanded = _add_cli_preset(args)
        return 2 if expanded is None else engine.main(expanded)
    if args and args[0] in {"-h", "--help", "--version"}:
        return engine.main(args)
    if args and args[0].startswith("-"):
        return engine.main(args)
    preselected = Path(args[0]).expanduser() if args else None
    if len(args) > 1:
        print("CLI interaktif menerima satu path sumber. Gunakan subcommand split untuk otomasi.")
        return 2
    return _run_wizard(preselected)


if __name__ == "__main__":
    raise SystemExit(main())
