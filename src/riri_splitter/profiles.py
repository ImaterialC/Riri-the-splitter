"""Persistent storage for five independent Riri project profiles."""
from __future__ import annotations

import copy
import json
import math
import os
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .paths import normalize_path_text
from .repo_scope import DEFAULT_HANDOFF_REL

PROFILE_COUNT = 5
STORE_VERSION = 1
MAX_PROFILE_STORE_BYTES = 1024 * 1024
DEFAULT_REPO_IGNORE_PATTERNS = "docs, tests, backups"
_PROFILE_SAVE_LOCK = threading.RLock()


@contextmanager
def _profile_store_lock(target: Path) -> Iterator[None]:
    """Serialize profile replacement across threads and Riri processes."""
    lock_path = target.with_suffix(target.suffix + ".lock")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(str(lock_path), flags, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b"\\0")
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)
DEFAULT_PROFILE: dict[str, Any] = {
    "name": "Project",
    "source": "",
    "output": "",
    "output_is_auto": True,
    "output_subfolder": "part",
    "output_subfolder_enabled": True,
    "include_subfolders": True,
    "filter_extensions": True,
    "strategy": "max_budget",
    "target_parts": 4,
    "max_lines": 600,
    "max_bytes_kb": 64,
    "max_tokens": 9000,
    "threshold_lines": 300,
    "threshold_bytes_kb": 32,
    "context_lines": 0,
    "extended_context": False,
    "group_multi_file_parts": True,
    "create_gitignore": False,
    "max_file_mb": 128.0,
    "encoding": "auto",
    "extensions": "",
    "ignore_patterns": "",
    "include_sensitive": False,
    "force": False,
    "repo_mode": False,
    "repo_handoff_dir": DEFAULT_HANDOFF_REL,
    "repo_respect_gitignore": True,
    "repo_include_untracked": False,
    "repo_ignore_patterns": DEFAULT_REPO_IGNORE_PATTERNS,
    "repo_pack_manifest": True,
    "repo_full_integrity": False,
    "repo_emit_root_pointer": True,
    "repo_map_hashes": False,
    "repo_inject_doc_banner": "off",
    "clean_to_recycle_bin": True,
}


def config_path() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "RiriSplitter" / "profiles.json"


def make_default_preset(*, source: str = "", name: str = "Project") -> dict[str, Any]:
    """Return a fresh baseline preset while retaining the caller's source/name.

    The result is intentionally separate from the five persisted project
    profiles. Applying it in the GUI is transient until the user explicitly
    saves the current settings to a profile.
    """
    return normalize_profile(
        {
            **DEFAULT_PROFILE,
            "source": normalize_path_text(source),
            "name": name,
            "repo_mode": False,
            "repo_handoff_dir": DEFAULT_HANDOFF_REL,
            "repo_respect_gitignore": True,
            "repo_include_untracked": False,
            "repo_ignore_patterns": DEFAULT_REPO_IGNORE_PATTERNS,
            "repo_pack_manifest": True,
            "repo_full_integrity": False,
            "repo_emit_root_pointer": True,
            "repo_map_hashes": False,
            "repo_inject_doc_banner": "off",
        },
        1,
    )


def default_profiles() -> list[dict[str, Any]]:
    return [
        {**DEFAULT_PROFILE, "name": f"Project {index}"}
        for index in range(1, PROFILE_COUNT + 1)
    ]


def extract_raw_repo_fields(value: Any) -> dict[str, Any]:
    """Return a deep copy of stored legacy repo_* keys without coercing values."""
    if not isinstance(value, dict):
        return {}
    return {
        key: copy.deepcopy(raw_value)
        for key, raw_value in value.items()
        if isinstance(key, str) and key.startswith("repo_")
    }


def normalize_profile(
    value: Any,
    index: int,
    *,
    preserve_legacy_repo: bool = False,
) -> dict[str, Any]:
    raw_repo = extract_raw_repo_fields(value) if preserve_legacy_repo else None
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
    # Only an explicit JSON false disables the safer Recycle Bin default.
    profile["clean_to_recycle_bin"] = False if profile.get("clean_to_recycle_bin") is False else True
    profile["repo_respect_gitignore"] = (
        False if profile.get("repo_respect_gitignore") is False else True
    )
    profile["repo_include_untracked"] = profile.get("repo_include_untracked") is True
    profile["repo_pack_manifest"] = (
        False if profile.get("repo_pack_manifest") is False else True
    )
    profile["repo_full_integrity"] = profile.get("repo_full_integrity") is True
    profile["repo_emit_root_pointer"] = (
        False if profile.get("repo_emit_root_pointer") is False else True
    )
    profile["repo_map_hashes"] = profile.get("repo_map_hashes") is True
    raw_doc_banner = profile.get("repo_inject_doc_banner")
    profile["repo_inject_doc_banner"] = (
        raw_doc_banner if isinstance(raw_doc_banner, str) and raw_doc_banner in {"off", "readme", "agents", "both"} else "off"
    )
    if isinstance(value, dict) and "repo_ignore_patterns" in value:
        raw_repo_ignore_patterns = value["repo_ignore_patterns"]
        profile["repo_ignore_patterns"] = (
            raw_repo_ignore_patterns.strip()
            if isinstance(raw_repo_ignore_patterns, str)
            else DEFAULT_REPO_IGNORE_PATTERNS
        )
    else:
        profile["repo_ignore_patterns"] = DEFAULT_REPO_IGNORE_PATTERNS
    handoff_dir = profile.get("repo_handoff_dir")
    stripped_handoff = handoff_dir.strip() if isinstance(handoff_dir, str) else ""
    if not stripped_handoff or stripped_handoff in {"riri-ai-handoff", "ai-audit"}:
        profile["repo_handoff_dir"] = DEFAULT_HANDOFF_REL
    else:
        profile["repo_handoff_dir"] = stripped_handoff
    for key in ("source", "output"):
        profile[key] = normalize_path_text(profile[key])
    for key in ("encoding", "extensions", "ignore_patterns", "output_subfolder"):
        profile[key] = str(profile[key] or "")
    profile["encoding"] = profile["encoding"] or "auto"
    profile["output_subfolder"] = profile["output_subfolder"] or "part"
    if profile["output_subfolder"].lower() == ".riri_output":
        profile["output_subfolder"] = "part"

    # Migrate profiles created before output-root and output-subfolder were
    # separate controls. Old ".riri_output" roots become parent + "part";
    # manually selected roots remain direct output roots.
    has_new_output_settings = (
        isinstance(value, dict)
        and "output_subfolder_enabled" in value
    )
    auto_flag = value.get("output_is_auto") if isinstance(value, dict) else None
    profile["output_is_auto"] = (
        auto_flag if isinstance(auto_flag, bool) else not bool(profile["output"])
    )
    if not has_new_output_settings:
        old_output = Path(profile["output"]) if profile["output"] else None
        if (
            profile["output_is_auto"]
            and old_output is not None
            and old_output.name.lower() == ".riri_output"
        ):
            profile["output"] = normalize_path_text(old_output.parent)
            profile["output_subfolder"] = "part"
            profile["output_subfolder_enabled"] = True
        elif old_output is not None:
            profile["output_subfolder_enabled"] = False
        else:
            profile["output_subfolder_enabled"] = True
    else:
        profile["output_subfolder_enabled"] = value.get("output_subfolder_enabled") is True

    # Preserve safe defaults when reading older profiles. Only JSON booleans
    # enable controls; strings such as "false" must never be truthy.
    for key in ("include_sensitive", "force", "include_subfolders", "filter_extensions", "extended_context", "group_multi_file_parts", "create_gitignore", "repo_mode"):
        profile[key] = profile[key] is True
    if raw_repo is not None:
        for key in list(profile):
            if key.startswith("repo_"):
                profile.pop(key, None)
        profile.update(raw_repo)
    # Runtime repository roots, transient workspace state, and ci_* settings
    # never belong in profiles.json. Legacy repo_use_root is preserved verbatim
    # when preserve_legacy_repo=True and stripped in default CLI normalization.
    strip_keys = (
        ("repository_root", "scan_scope", "handoff_root")
        if preserve_legacy_repo
        else ("repository_root", "scan_scope", "handoff_root", "repo_use_root")
    )
    for key in list(profile):
        if key in strip_keys or key.startswith("ci_"):
            profile.pop(key, None)
    return profile


def load_store(
    path: Path | None = None,
    *,
    preserve_legacy_repo: bool = False,
) -> dict[str, Any]:
    """Load profiles without ever turning a damaged store into an overwrite target.

    A missing file is a normal first-run condition. An unreadable, malformed,
    or unsupported existing file is different: return safe defaults for this
    session, but mark the store read-only so GUI auto-save cannot destroy it.
    """
    target = path or config_path()

    def defaults(*, writable: bool, error: str = "") -> dict[str, Any]:
        return {
            "active_profile": 0,
            "profiles": default_profiles(),
            "_store_writable": writable,
            "_store_error": error,
        }

    try:
        with target.open("rb") as handle:
            raw_payload = handle.read(MAX_PROFILE_STORE_BYTES + 1)
        if len(raw_payload) > MAX_PROFILE_STORE_BYTES:
            return defaults(
                writable=False,
                error=(
                    f"The existing profile store at {target} exceeds the "
                    f"{MAX_PROFILE_STORE_BYTES:,}-byte safety limit. "
                    "The original file was left untouched; profile changes will not be saved."
                ),
            )
        raw_text = raw_payload.decode("utf-8")
    except FileNotFoundError:
        return defaults(writable=True)
    except (OSError, UnicodeError) as exc:
        return defaults(
            writable=False,
            error=f"Could not read the existing profile store at {target}: {exc}. "
                  "The original file was left untouched; profile changes will not be saved.",
        )

    try:
        data = json.loads(raw_text)
        if not isinstance(data, dict) or data.get("store_version") != STORE_VERSION:
            raise ValueError("Unsupported profile store schema/version.")
        raw = data.get("profiles")
        if not isinstance(raw, list):
            raise ValueError("Invalid profile list.")
        profiles = [
            normalize_profile(
                raw[index] if index < len(raw) else {},
                index + 1,
                preserve_legacy_repo=preserve_legacy_repo,
            )
            for index in range(PROFILE_COUNT)
        ]
        active = int(data.get("active_profile", 0))
        if not 0 <= active < PROFILE_COUNT:
            active = 0
        return {
            "active_profile": active,
            "profiles": profiles,
            "_store_writable": True,
            "_store_error": "",
        }
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        return defaults(
            writable=False,
            error=f"The existing profile store at {target} is invalid or unsupported: {exc}. "
                  "The original file was left untouched; profile changes will not be saved.",
        )


def save_store(
    data: dict[str, Any],
    path: Path | None = None,
    *,
    preserve_legacy_repo: bool = False,
) -> Path:
    target = path or config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = data.get("profiles", [])
    profiles = [
        normalize_profile(
            raw[index] if index < len(raw) else {},
            index + 1,
            preserve_legacy_repo=preserve_legacy_repo,
        )
        for index in range(PROFILE_COUNT)
    ]
    active = int(data.get("active_profile", 0))
    if not 0 <= active < PROFILE_COUNT:
        active = 0
    payload = {"store_version": STORE_VERSION, "active_profile": active, "profiles": profiles}
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    # Unique temp files prevent symlink reuse/collisions; the stable lock file
    # serializes the final replace across simultaneous app instances.
    with _PROFILE_SAVE_LOCK, _profile_store_lock(target):
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=str(target.parent),
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        except BaseException:
            try:
                temporary.unlink()
            except OSError:
                pass
            raise
    return target
