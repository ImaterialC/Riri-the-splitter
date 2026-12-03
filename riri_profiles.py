"""Persistent storage for five independent Riri project profiles."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any

PROFILE_COUNT = 5
STORE_VERSION = 1
DEFAULT_PROFILE: dict[str, Any] = {
    "name": "Project",
    "source": "",
    "output": "",
    "output_is_auto": True,
    "strategy": "max_budget",
    "target_parts": 4,
    "max_lines": 600,
    "max_bytes_kb": 64,
    "max_tokens": 9000,
    "threshold_lines": 300,
    "threshold_bytes_kb": 32,
    "context_lines": 24,
    "max_file_mb": 128.0,
    "encoding": "auto",
    "extensions": "",
    "ignore_patterns": "",
    "include_sensitive": False,
    "force": False,
}


def config_path() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "RiriSplitter" / "profiles.json"


def default_profiles() -> list[dict[str, Any]]:
    return [
        {**DEFAULT_PROFILE, "name": f"Project {index}"}
        for index in range(1, PROFILE_COUNT + 1)
    ]


def normalize_profile(value: Any, index: int) -> dict[str, Any]:
    profile = {**DEFAULT_PROFILE, "name": f"Project {index}"}
    if isinstance(value, dict):
        for key in DEFAULT_PROFILE:
            if key in value:
                profile[key] = value[key]
    profile["name"] = str(profile["name"] or f"Project {index}")[:48]
    minimums = {
        "target_parts": 2,
        "max_lines": 1,
        "max_bytes_kb": 1,
        "max_tokens": 1,
        "threshold_lines": 0,
        "threshold_bytes_kb": 0,
        "context_lines": 0,
    }
    for key, minimum in minimums.items():
        try:
            profile[key] = max(minimum, int(profile[key]))
        except (TypeError, ValueError, OverflowError):
            profile[key] = DEFAULT_PROFILE[key]
    try:
        max_file_mb = float(profile["max_file_mb"])
        profile["max_file_mb"] = (
            max_file_mb
            if math.isfinite(max_file_mb) and max_file_mb >= 0
            else DEFAULT_PROFILE["max_file_mb"]
        )
    except (TypeError, ValueError, OverflowError):
        profile["max_file_mb"] = DEFAULT_PROFILE["max_file_mb"]
    profile["strategy"] = "exact_parts" if profile["strategy"] == "exact_parts" else "max_budget"
    for key in ("source", "output", "encoding", "extensions", "ignore_patterns"):
        profile[key] = str(profile[key] or "")
    profile["encoding"] = profile["encoding"] or "auto"
    # JSON booleans are expected. Strings such as "false" must not enable
    # sensitive-file inclusion or force-refresh behavior through truthiness.
    profile["include_sensitive"] = profile["include_sensitive"] is True
    profile["force"] = profile["force"] is True
    auto_flag = value.get("output_is_auto") if isinstance(value, dict) else None
    profile["output_is_auto"] = (
        auto_flag if isinstance(auto_flag, bool) else not bool(profile["output"])
    )
    return profile


def load_store(path: Path | None = None) -> dict[str, Any]:
    target = path or config_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("store_version") != STORE_VERSION:
            raise ValueError("Unsupported profile store.")
        raw = data.get("profiles")
        if not isinstance(raw, list):
            raise ValueError("Invalid profile list.")
        profiles = [
            normalize_profile(raw[index] if index < len(raw) else {}, index + 1)
            for index in range(PROFILE_COUNT)
        ]
        active = int(data.get("active_profile", 0))
        if not 0 <= active < PROFILE_COUNT:
            active = 0
        return {"active_profile": active, "profiles": profiles}
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return {"active_profile": 0, "profiles": default_profiles()}


def save_store(data: dict[str, Any], path: Path | None = None) -> Path:
    target = path or config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = data.get("profiles", [])
    profiles = [
        normalize_profile(raw[index] if index < len(raw) else {}, index + 1)
        for index in range(PROFILE_COUNT)
    ]
    active = int(data.get("active_profile", 0))
    if not 0 <= active < PROFILE_COUNT:
        active = 0
    payload = {"store_version": STORE_VERSION, "active_profile": active, "profiles": profiles}
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(target)
    return target
