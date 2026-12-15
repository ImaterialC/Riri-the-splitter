#!/usr/bin/env python3
"""Riri Splitter v4 desktop dashboard: Local Split and GitHub CI Mirror."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import TYPE_CHECKING, Any, Callable, Mapping, Optional

from .dnd import WindowsFileDropTarget, single_drop_path, source_kind
from .extensions import SUPPORTED_EXTENSIONS
from .log import SessionLog
from .paths import normalize_path_text, resolve_output_path
from .profiles import (
    PROFILE_COUNT,
    extract_raw_repo_fields,
    load_store,
    make_default_preset,
    save_store,
)
from .version import VERSION

if TYPE_CHECKING:
    from .repo_ci_workflow import CISettings, Repository, WorkflowPlan

APP_DIR = Path(__file__).resolve().parent
MAX_LOG_LINES = 10000
DEFAULT_EXTENSIONS_TEXT = ",".join(sorted(SUPPORTED_EXTENSIONS))
DEFAULT_ENCODINGS = (
    "auto",
    "utf-8",
    "utf-8-sig",
    "utf-16",
    "utf-16-le",
    "utf-16-be",
    "cp1252",
    "cp932",
    "latin-1",
)

_CLEAN_PROTOCOL_RE = re.compile(r"^\[[^\]\r\n]+\] \[CLEAN\] CleanPlan: (.+)$")
_REPO_PLAN_PROTOCOL_RE = re.compile(r"^\[[^\]\r\n]+\] \[REPO\] RepositoryPlan: (.+)$")
_REPO_LEGACY_PROTOCOL_RE = re.compile(
    r"^\[[^\]\r\n]+\] \[REPO\] "
    r"(RepoDecision|RepositoryPlan|RepoHandoffPublished): (.+)$"
)
_OPEN_PROTOCOL_RE = re.compile(r"^\[[^\]\r\n]+\] \[OPEN\] Open folder target: (.+)$")
_CONFIRM_PROTOCOL_RE = re.compile(r"^\[[^\]\r\n]+\] \[CONFIRM\] Existing Riri output: (.+)$")

DOC_BANNER_MAX_READ_BYTES = 256 * 1024
_DOC_BANNER_TARGETS = ("README.md", "AGENTS.md", "docs/ai/CONTEXT_ROUTER.md")


def parse_open_protocol_line(line: str) -> Optional[str]:
    """Return a target only from a complete timestamped OPEN protocol line."""
    if not isinstance(line, str) or any(ch in line for ch in "\r\n\x00"):
        return None
    match = _OPEN_PROTOCOL_RE.fullmatch(line)
    if match is None:
        return None
    target = match.group(1)
    return target if target.strip() and not any(ch in target for ch in "\r\n\x00") else None


def parse_confirm_protocol_line(line: str) -> Optional[dict[str, Any]]:
    """Return a validated existing-output confirmation payload."""
    if not isinstance(line, str) or any(ch in line for ch in "\r\n\x00"):
        return None
    match = _CONFIRM_PROTOCOL_RE.fullmatch(line)
    if match is None:
        return None
    try:
        payload = json.loads(match.group(1))
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    paths = payload.get("paths")
    sources = payload.get("sources", [])
    if (
        not isinstance(paths, list)
        or any(
            not isinstance(path, str) or not path.strip() or any(ch in path for ch in "\r\n\x00")
            for path in paths
        )
    ):
        return None
    if not isinstance(sources, list) or any(
        not isinstance(source, str) or any(ch in source for ch in "\r\n\x00")
        for source in sources
    ):
        return None
    return payload


def parse_repository_plan_line(line: str) -> Optional[dict[str, Any]]:
    """Decode only schema-validated read-only RepositoryPlan lines for CI Preview."""
    if not isinstance(line, str):
        return None
    match = _REPO_PLAN_PROTOCOL_RE.fullmatch(line.rstrip("\r\n"))
    if match is None:
        return None
    try:
        payload = json.loads(match.group(1))
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("mode") != "repository_inventory_plan":
        return None
    for int_key in ("selected_file_count", "split_file_count", "projected_parts", "projected_output_bytes"):
        if int_key in payload and (type(payload[int_key]) is not int or payload[int_key] < 0):
            return None
    if "inventory_complete" in payload and type(payload["inventory_complete"]) is not bool:
        return None
    for list_key in ("selected_files", "secret_warnings", "truncation_reasons", "confirmation_reasons"):
        if list_key in payload and not isinstance(payload[list_key], list):
            return None
    return payload


def parse_repo_protocol_line(line: str) -> Optional[tuple[str, dict[str, Any]]]:
    """Pure read-only CLI protocol line decoder retained for compatibility tests.

    RiriDashboard does not dispatch local Repository Mode writes or retry loops;
    GUI CI Preview uses parse_repository_plan_line() exclusively.
    """
    if not isinstance(line, str):
        return None
    match = _REPO_LEGACY_PROTOCOL_RE.fullmatch(line.rstrip("\r\n"))
    if match is None:
        return None
    kind, encoded = match.groups()
    try:
        payload = json.loads(encoded)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if kind == "RepositoryPlan":
        return (kind, payload) if payload.get("mode") == "repository_inventory_plan" else None
    schema_version = payload.get("schema_version")
    if type(schema_version) is not int or schema_version not in {1, 2}:
        return None
    if kind == "RepoHandoffPublished":
        if not all(isinstance(payload.get(f), str) and payload[f] for f in ("handoff_rel", "handoff_root")):
            return None
        return kind, payload
    if schema_version != 1:
        return None
    reason = payload.get("reason")
    retry_by_reason = {
        "requires_untracked_opt_in": "--include-untracked",
        "requires_confirmation": "--confirm-broad-run",
        "orphans_pending_recovery": "--recover-orphans",
        "collision_detected": "--on-collision=sibling",
        "requires_doc_banner_confirmation": "--yes",
        "modified_or_extra": None,
    }
    if not isinstance(reason, str) or reason not in retry_by_reason or payload.get("retry_flag") != retry_by_reason[reason]:
        return None
    return kind, payload


def repo_exit3_route(decision: Optional[Mapping[str, Any]]) -> str:
    """Pure read-only classifier retained for CLI exit-3 protocol tests."""
    if (
        not isinstance(decision, Mapping)
        or type(decision.get("schema_version")) is not int
        or decision.get("schema_version") != 1
    ):
        return "fallback"
    reason = decision.get("reason")
    if isinstance(reason, str) and reason in {
        "requires_untracked_opt_in",
        "requires_confirmation",
        "orphans_pending_recovery",
        "collision_detected",
        "requires_doc_banner_confirmation",
        "modified_or_extra",
    }:
        return reason
    return "fallback"


def parse_clean_protocol_line(line: str) -> Optional[dict[str, Any]]:
    """Parse a timestamped CleanPlan only when its complete schema is valid."""
    if not isinstance(line, str):
        return None
    match = _CLEAN_PROTOCOL_RE.fullmatch(line.rstrip("\r\n"))
    if match is None:
        return None
    try:
        payload = json.loads(match.group(1))
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if type(payload.get("schema_version")) is not int or payload["schema_version"] != 1:
        return None
    if payload.get("mode") not in {"normal", "repository_handoff"}:
        return None
    if payload.get("status") not in {
        "ready", "nothing_to_clean", "modified_or_extra", "unowned_or_corrupt", "unsafe",
    }:
        return None
    if payload.get("delete_mode") not in {"recycle_bin", "permanent"}:
        return None
    if not isinstance(payload.get("target_root"), str) or not payload["target_root"]:
        return None
    if type(payload.get("will_remove_subfolder")) is not bool:
        return None
    targets = payload.get("targets")
    preserved = payload.get("preserved")
    if not isinstance(targets, list) or any(
        not isinstance(item, str) or not item or "\r" in item or "\n" in item
        for item in targets
    ):
        return None
    if not isinstance(preserved, list):
        return None
    for item in preserved:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("path"), str)
            or not item["path"]
            or not isinstance(item.get("reason"), str)
            or not item["reason"]
        ):
            return None
    if "restore_in_place" in payload:
        restore_in_place = payload.get("restore_in_place")
        if not isinstance(restore_in_place, list):
            return None
        for item in restore_in_place:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("path"), str)
                or not item["path"]
                or "\r" in item["path"]
                or "\n" in item["path"]
                or not isinstance(item.get("reason"), str)
                or not item["reason"]
            ):
                return None
    if not isinstance(payload.get("message"), str):
        return None
    return payload


def build_clean_engine_args(
    output_root: str | os.PathLike[str],
    *,
    recycle_bin: bool,
    dry_run: bool = False,
    yes: bool = False,
    output_base: str | os.PathLike[str] | None = None,
) -> list[str]:
    """Build an explicit clean command without depending on Tk."""
    root_text = normalize_path_text(os.fspath(output_root))
    if not root_text or not root_text.strip():
        raise ValueError("Clean requires an output root.")
    args = ["clean", root_text]
    args.append("--recycle-bin" if recycle_bin else "--permanent-delete")
    if output_base is not None:
        base_text = normalize_path_text(os.fspath(output_base))
        if not base_text or not base_text.strip():
            raise ValueError("Output base must not be empty.")
        args.extend(["--output-base", base_text])
    if dry_run:
        args.append("--dry-run")
    if yes:
        args.append("--yes")
    return args


def _canonical_path_str(path: str | os.PathLike[str]) -> str:
    """Normalize a path lexically/canonically without calling Path.resolve()."""
    return os.path.realpath(os.path.abspath(os.fspath(path)))


def _workflow_baseline_hash(raw: Optional[bytes]) -> str:
    """Return an immutable fingerprint for workflow file baseline bytes."""
    if raw is None:
        return "ABSENT"
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class _CIOperationIdentity:
    """Immutable binding for CI plan, review, apply, and clean lifecycles."""

    operation_id: int
    workspace: str
    repo_generation: int
    canonical_root: str
    settings_fingerprint: str
    workflow_baseline_hash: str


def format_clean_confirmation_text(plan: Mapping[str, Any]) -> str:
    """Format a complete, untruncated preview of exact targets and preserved items."""
    mode = (
        "Move to Recycle Bin"
        if plan.get("delete_mode") == "recycle_bin"
        else "Permanently delete"
    )
    targets = plan.get("targets", [])
    restore_in_place = plan.get("restore_in_place", [])
    preserved = plan.get("preserved", [])
    targets = targets if isinstance(targets, list) else []
    restore_in_place = restore_in_place if isinstance(restore_in_place, list) else []
    preserved = preserved if isinstance(preserved, list) else []
    lines = [
        f"Action: {mode}",
        f"Target root: {plan.get('target_root', '(unknown)')}",
        "",
        "Exact cleanup targets:",
    ]
    if not targets:
        lines.append("(none)")
    else:
        lines.extend(f"  - {item}" for item in targets)
    if restore_in_place:
        lines.extend(["", "Restore (strip Riri banner in-place):"])
        for item in restore_in_place:
            if isinstance(item, Mapping):
                lines.append(
                    f"  - {item.get('path', '(unknown)')}: {item.get('reason', 'Strip Riri banner in-place')}"
                )
    lines.extend([
        "",
        "Will remove container folder itself: "
        + ("Yes (complete folder is Riri-owned)" if plan.get("will_remove_subfolder") is True else "No"),
        "",
        "Preserved items:",
    ])
    if not preserved:
        lines.append("(none)")
    else:
        for item in preserved:
            if isinstance(item, Mapping):
                lines.append(f"  {item.get('path', '(unknown)')}: {item.get('reason', 'preserved')}")
    lines.extend(["", str(plan.get("message", ""))])
    return "\n".join(lines)


def check_repo_doc_banners(
    repo_root: Path,
    handoff_rel: str = "ai-code-slices",
) -> dict[str, Any]:
    """Strictly read-only check of existing repo docs for a 00_MAP.md link."""
    import stat

    checked: list[str] = []
    linked: list[str] = []
    missing: list[str] = []
    root = Path(repo_root)
    for rel in _DOC_BANNER_TARGETS:
        candidate = root.joinpath(*rel.split("/"))
        try:
            cur = root
            safe = True
            info = None
            for part in rel.split("/"):
                cur = cur / part
                info = os.lstat(cur)
                if stat.S_ISLNK(info.st_mode):
                    safe = False
                    break
                if os.name == "nt":
                    rp_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
                    if getattr(info, "st_file_attributes", 0) & rp_flag:
                        safe = False
                        break
            if not safe or info is None or not stat.S_ISREG(info.st_mode):
                continue
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(os.fspath(candidate), flags)
            try:
                raw = os.read(fd, DOC_BANNER_MAX_READ_BYTES)
            finally:
                os.close(fd)
        except OSError:
            continue
        checked.append(rel)
        text = raw.decode("utf-8", errors="replace")
        if "00_MAP.md" in text:
            linked.append(rel)
        else:
            missing.append(rel)

    reminder: Optional[str] = None
    if missing:
        doc_list = ", ".join(missing)
        reminder = f"Docs without {handoff_rel}/00_MAP.md link: {doc_list}."
    return {
        "checked": checked,
        "linked": linked,
        "missing": missing,
        "reminder": reminder,
    }


def detect_manifest_free_pack_error(pack_dir: Path) -> Optional[str]:
    """Return an actionable pre-flight refusal message if a Repository Mode pack lacks 1_MANIFEST.json."""
    try:
        if not pack_dir.is_dir() or pack_dir.is_symlink():
            return None
        for name in ("1_MANIFEST.json", "manifest.json", ".riri-integrity.json"):
            if os.path.lexists(pack_dir / name):
                return None
        import stat
        from . import repo_inventory, repo_ledger, repo_publish

        if repo_publish._is_reparse(pack_dir):
            return None

        is_v1_pack = (
            pack_dir.parent.name.casefold() == "packs"
            and pack_dir.name.casefold().endswith("_part")
        )
        is_v2_pack = (
            pack_dir.name.isdigit()
            and int(pack_dir.name) >= 1
            and str(int(pack_dir.name)) == pack_dir.name
            and (os.path.lexists(pack_dir / "i.md") or os.path.lexists(pack_dir / "s.md"))
        )
        is_v2_1_pack = (
            re.fullmatch(r"[0-9]{2,}_[A-Za-z0-9._-]+", pack_dir.name) is not None
            and int(pack_dir.name.split("_", 1)[0]) >= 1
            and os.path.lexists(pack_dir / "index.md")
        )
        is_v2_2_pack = (
            bool(pack_dir.name)
            and not pack_dir.name.startswith(".")
            and os.path.lexists(pack_dir / "index.md")
        )
        if not (is_v1_pack or is_v2_pack or is_v2_1_pack or is_v2_2_pack):
            return None

        handoff_root = pack_dir.parent.parent if is_v1_pack else pack_dir.parent
        marker_path = handoff_root / ".riri-handoff-marker.json"
        manifest_path = handoff_root / "handoff-manifest.json"
        marker_ok = (
            os.path.lexists(marker_path)
            and not repo_publish._is_reparse(marker_path)
            and stat.S_ISREG(os.lstat(marker_path).st_mode)
        )
        manifest_ok = (
            os.path.lexists(manifest_path)
            and not repo_publish._is_reparse(manifest_path)
            and stat.S_ISREG(os.lstat(manifest_path).st_mode)
        )
        if is_v1_pack:
            has_pack_nav = (
                os.path.lexists(pack_dir / "3_SYMBOL_CATALOG.md")
                or any(pack_dir.glob("0_INDEX_*.md"))
            )
            if not ((marker_ok or manifest_ok) and has_pack_nav):
                return None
            if manifest_ok:
                try:
                    raw_manifest = repo_publish._read_raw_bounded(
                        manifest_path,
                        repo_publish.MAX_HANDOFF_MANIFEST_BYTES,
                    )
                    parent_manifest = repo_publish._json_object(raw_manifest, "Handoff manifest")
                    if parent_manifest.get("pack_manifests_included") is False:
                        return (
                            f"Cannot join manifest-free Repository Mode pack '{pack_dir.name}': "
                            "per-pack 1_MANIFEST.json was omitted (--no-pack-manifest). "
                            "Regenerate the handoff with --full-integrity via CLI to use Join."
                        )
                except (OSError, repo_publish.PublishError):
                    pass
            return (
                f"Cannot join Repository Mode pack '{pack_dir.name}': "
                "required per-pack 1_MANIFEST.json is missing. "
                "Verify the parent handoff root or regenerate the handoff."
            )

        found_ledger = repo_ledger.find_ledger_for_handoff_path(handoff_root)
        if found_ledger is not None:
            entry = found_ledger[2]
            if not entry.get("full_integrity"):
                return (
                    f"Cannot join AI-Only Repository Mode pack '{pack_dir.name}': "
                    "per-pack 1_MANIFEST.json is not generated in AI-Only mode. "
                    "Regenerate with --full-integrity via CLI to use Join."
                )
            if entry.get("pack_manifests_included") is False:
                return (
                    f"Cannot join manifest-free Repository Mode pack '{pack_dir.name}': "
                    "per-pack 1_MANIFEST.json was omitted (--no-pack-manifest). "
                    "Regenerate with --full-integrity via CLI to use Join."
                )
            return (
                f"Cannot join Repository Mode pack '{pack_dir.name}': "
                "required per-pack 1_MANIFEST.json is missing."
            )
        if manifest_ok:
            try:
                raw_manifest = repo_publish._read_raw_bounded(
                    manifest_path,
                    repo_publish.MAX_HANDOFF_MANIFEST_BYTES,
                )
                parent_manifest = repo_publish._json_object(raw_manifest, "Handoff manifest")
                if parent_manifest.get("pack_manifests_included") is False:
                    return (
                        f"Cannot join manifest-free Repository Mode pack '{pack_dir.name}': "
                        "per-pack 1_MANIFEST.json was omitted (--no-pack-manifest). "
                        "Regenerate with --full-integrity via CLI to use Join."
                    )
            except (OSError, repo_publish.PublishError):
                pass
            return (
                f"Cannot join Repository Mode pack '{pack_dir.name}': "
                "required per-pack 1_MANIFEST.json is missing. "
                "Verify the parent handoff root or regenerate the handoff."
            )
        if marker_ok:
            return (
                f"Cannot join Repository Mode pack '{pack_dir.name}': "
                "required per-pack 1_MANIFEST.json is missing."
            )
        if repo_inventory._is_v2_handoff_sentinel_dir(handoff_root):
            return (
                f"Cannot join AI-Only Repository Mode pack '{pack_dir.name}': "
                "per-pack 1_MANIFEST.json is not generated in AI-Only mode. "
                "Regenerate with --full-integrity via CLI to use Join."
            )
        return None
    except OSError:
        return None


_LOCAL_SPLIT_VALUE_FLAGS = frozenset({
    "--output",
    "--max-lines",
    "--parts",
    "--max-bytes",
    "--max-tokens",
    "--threshold-lines",
    "--threshold-bytes",
    "--context-lines",
    "--max-file-mb",
    "--encoding",
    "--extensions",
})
_LOCAL_SPLIT_BOOL_FLAGS = frozenset({
    "--compact-output",
    "--no-subpart",
    "--create-gitignore",
    "--no-recursive",
    "--all-extensions",
    "--include-sensitive",
    "--force",
    "--dry-run",
    "--confirm-existing",
    "--purge-existing",
    "--check-integrity",
})
_LOCAL_SPLIT_EXISTING_ACTION_FLAGS = frozenset({
    "--confirm-existing",
    "--purge-existing",
    "--check-integrity",
})


def assert_safe_subprocess_args(args: list[str] | tuple[str, ...]) -> None:
    """Enforce a strict canonical allowlist grammar before GUI subprocess dispatch."""
    if not isinstance(args, (list, tuple)) or not args:
        raise ValueError("Empty engine command.")
    if any(not isinstance(arg, str) or any(ch in arg for ch in "\x00\r\n") for arg in args):
        raise ValueError("Engine command contains invalid argument characters.")

    subcommand = args[0]
    if subcommand not in {"split", "verify", "join", "clean"}:
        raise ValueError(f"Unsupported GUI engine subcommand: {subcommand!r}")
    if len(args) < 2 or not args[1].strip() or args[1].startswith("-"):
        raise ValueError("Engine command requires a valid non-option target path.")

    has_repo_mode = any(
        arg == "--repo-mode" or arg.startswith("--repo-mode=") or arg.startswith("--repo-m")
        for arg in args[1:]
    )
    if has_repo_mode:
        if subcommand != "split" or "--dry-run" not in args[2:]:
            raise ValueError("GUI refuses executable --repo-mode commands without --dry-run.")
        required = {"--use-repo-root", "--confirm-broad-run", "--repo-handoff-dir=ai-code-slices", "--dry-run"}
        if not required.issubset(set(args[2:])):
            raise ValueError("CI Preview command is missing mandatory locked safety arguments.")
        from .repo_ci_workflow import _assert_safe_preview_argv

        _assert_safe_preview_argv(args)
        return

    rest = list(args[2:])
    if subcommand == "verify":
        if rest:
            raise ValueError("Unexpected option or positional argument in verify command.")
        return

    if subcommand == "join":
        if len(rest) != 2 or rest[0] != "--output" or not rest[1].strip():
            raise ValueError("Join command must match ['join', <folder>, '--output', <destination>].")
        return

    if subcommand == "clean":
        seen: set[str] = set()
        idx = 0
        while idx < len(rest):
            token = rest[idx]
            if token in {"--recycle-bin", "--permanent-delete", "--dry-run", "--yes"}:
                if token in seen:
                    raise ValueError(f"Duplicate option in clean command: {token}")
                seen.add(token)
                idx += 1
            elif token == "--output-base":
                if token in seen or idx + 1 >= len(rest) or not rest[idx + 1].strip():
                    raise ValueError("Invalid --output-base option in clean command.")
                seen.add(token)
                idx += 2
            else:
                raise ValueError(f"Disallowed option or positional argument in clean command: {token}")
        delete_modes = seen & {"--recycle-bin", "--permanent-delete"}
        if len(delete_modes) != 1:
            raise ValueError("Clean command must specify exactly one of --recycle-bin or --permanent-delete.")
        return

    # Local split canonical grammar
    seen_split: set[str] = set()
    idx = 0
    while idx < len(rest):
        token = rest[idx]
        if token in _LOCAL_SPLIT_BOOL_FLAGS:
            if token in seen_split:
                raise ValueError(f"Duplicate option in split command: {token}")
            seen_split.add(token)
            idx += 1
        elif token == "--ignore":
            if idx + 1 >= len(rest):
                raise ValueError("Missing value for --ignore in split command.")
            idx += 2
        elif token in _LOCAL_SPLIT_VALUE_FLAGS:
            if token in seen_split or idx + 1 >= len(rest):
                raise ValueError(f"Duplicate or incomplete option in split command: {token}")
            val = rest[idx + 1]
            if token == "--max-file-mb":
                try:
                    parsed_mb = float(val)
                except (TypeError, ValueError):
                    raise ValueError("Invalid --max-file-mb value in split command.") from None
                if not math.isfinite(parsed_mb) or parsed_mb < 0:
                    raise ValueError("Invalid --max-file-mb value in split command.")
            seen_split.add(token)
            idx += 2
        else:
            raise ValueError(f"Disallowed option, abbreviation, or positional argument in split command: {token}")
    if len(seen_split & _LOCAL_SPLIT_EXISTING_ACTION_FLAGS) > 1:
        raise ValueError("Split command cannot combine existing-output action flags.")


def compute_local_widget_states(
    *,
    source_kind: str,
    filter_extensions: bool,
    subfolder_enabled: bool,
    strategy: str,
    busy: bool,
    engine_active: bool = False,
    mutating: bool = False,
) -> dict[str, str]:
    """Return authoritative enabled/disabled state for Local Split controls."""
    folder_controls = source_kind == "folder"
    states = {
        "workspace_switcher": "disabled" if (busy or mutating) else "normal",
        "source_entry": "normal",
        "source_browse_button": "normal",
        "source_folder_browse_button": "normal",
        "output_entry": "normal",
        "output_browse": "normal",
        "output_open_button": "normal",
        "output_subfolder_check": "normal",
        "output_subfolder_entry": "normal" if subfolder_enabled else "disabled",
        "include_subfolders_check": "normal" if folder_controls else "disabled",
        "filter_extensions_check": "normal" if folder_controls else "disabled",
        "extensions_edit_button": "normal" if (folder_controls and filter_extensions) else "disabled",
        "encoding_combo": "readonly",
        "ignore_entry": "normal",
        "max_file_entry": "normal",
        "include_sensitive_check": "normal",
        "force_check": "normal",
        "extended_context_check": "normal",
        "group_parts_check": "normal",
        "create_gitignore_check": "normal",
        "clean_to_recycle_bin_check": "normal",
        "parts_entry": "normal" if strategy == "exact_parts" else "disabled",
        "parts_label": "normal" if strategy == "exact_parts" else "disabled",
        "profile_save_button": "normal",
        "profile_name_entry": "normal",
        "profile_buttons": "normal",
        "reset_defaults_button": "normal",
        "local_actions": "normal",
        "cancel_button": "normal" if (busy and engine_active) else "disabled",
    }
    if busy or mutating:
        for key in states:
            if key not in {"cancel_button", "workspace_switcher"}:
                states[key] = "disabled"
        states["cancel_button"] = "normal" if (busy and engine_active) else "disabled"
    return states


def compute_ci_capabilities(
    repo: Optional["Repository"],
    *,
    explicit_branch: str = "",
    unsaved_edits: bool = False,
    update_pin: bool = False,
    secret_warning_count: int = 0,
    secret_acked: bool = False,
    stale_previously_warned: bool = False,
    busy: bool = False,
    mutating: bool = False,
) -> dict[str, Any]:
    """Pure capability reducer for GitHub CI Mirror controls.

    Button enablement is a UX convenience only; write operations still validate
    through plan_workflow() and apply_plan().
    """
    if repo is None or repo.root is None or repo.caller is None:
        return {
            "primary_action": "install",
            "primary_label": "Install Workflow (.yml)",
            "primary_enabled": False,
            "secondary_trigger_action": "pause",
            "secondary_trigger_label": "Pause Auto-Sync",
            "secondary_trigger_enabled": False,
            "uninstall_enabled": False,
            "preview_enabled": False,
            "clean_legacy_enabled": False,
            "legacy_targets": (),
            "pin_upgrade_available": False,
            "handoff_helpers_enabled": False,
            "can_copy_cli": False,
            "cancel_enabled": bool(busy and not mutating),
            "blockers": ("Select a folder inside a Git repository.",),
        }

    caller = repo.caller
    ownership = caller.ownership
    blockers: list[str] = []
    if not repo.slug:
        blockers.append("Install/manage requires a valid github.com origin. Use Copy CLI --repo-mode Command.")
    if repo.duplicates:
        blockers.append("Duplicate ai-slices publishers found: " + ", ".join(repo.duplicates))
    if ownership == "custom_unowned":
        blockers.append(caller.reason or "Workflow is custom or unowned.")

    effective_branch = repo.default_branch or explicit_branch.strip()
    branch_ok = bool(effective_branch)
    if not branch_ok:
        blockers.append("Remote default branch is unknown; enter it explicitly.")
    elif caller.branch and effective_branch and caller.branch != effective_branch:
        blockers.append(
            f"Workflow branch '{caller.branch}' differs from remote default '{effective_branch}'."
        )

    has_blocking_slices = any(name == "ai-code-slices" for name, _ in repo.legacy)
    if has_blocking_slices:
        blockers.append("Existing or unverified ai-code-slices/ blocks publication; clean it first.")

    secret_blocked = (secret_warning_count > 0 and not secret_acked) or bool(stale_previously_warned)
    if secret_blocked:
        if secret_warning_count > 0 and not secret_acked:
            blockers.append("Acknowledge secret-pattern warnings from CI Preview before writing.")
        else:
            blockers.append("Run a fresh complete CI Preview to resolve prior secret-pattern warnings before writing.")

    pin_upgrade_available = (
        ownership in {"riri_canonical_active", "riri_canonical_paused"}
        and bool(caller.warnings)
    )
    can_write_base = (
        not busy
        and not mutating
        and bool(repo.slug)
        and not repo.duplicates
        and ownership != "custom_unowned"
        and branch_ok
    )

    if ownership == "absent":
        primary_action = "install"
        primary_label = "Install Workflow (.yml)"
        primary_enabled = can_write_base and not has_blocking_slices and not secret_blocked
        secondary_action = "pause"
        secondary_label = "Pause Auto-Sync"
        secondary_enabled = False
    elif ownership == "legacy_riri_standalone":
        primary_action = "migrate"
        primary_label = "Migrate Legacy Workflow"
        primary_enabled = can_write_base and not has_blocking_slices and not secret_blocked
        secondary_action = "pause"
        secondary_label = "Pause Auto-Sync"
        secondary_enabled = False
    elif ownership == "riri_canonical_paused":
        primary_action = "update"
        primary_label = "Update Workflow (.yml)"
        primary_enabled = (
            can_write_base
            and (unsaved_edits or update_pin)
            and not has_blocking_slices
            and not secret_blocked
        )
        secondary_action = "resume"
        secondary_label = "Resume Auto-Sync"
        secondary_enabled = (
            can_write_base
            and not unsaved_edits
            and not update_pin
            and not has_blocking_slices
            and not secret_blocked
            and caller.branch == effective_branch
        )
    elif ownership == "riri_canonical_active":
        primary_action = "update"
        primary_label = "Update Workflow (.yml)"
        primary_enabled = (
            can_write_base
            and (unsaved_edits or update_pin)
            and not has_blocking_slices
            and not secret_blocked
        )
        secondary_action = "pause"
        secondary_label = "Pause Auto-Sync"
        secondary_enabled = (
            can_write_base
            and not unsaved_edits
            and not update_pin
            and caller.branch == effective_branch
        )
    else:
        primary_action = "install"
        primary_label = "Install Workflow (.yml)"
        primary_enabled = False
        secondary_action = "pause"
        secondary_label = "Pause Auto-Sync"
        secondary_enabled = False

    uninstall_enabled = (
        not busy
        and not mutating
        and ownership in {"riri_canonical_active", "riri_canonical_paused"}
        and bool(repo.slug)
        and not repo.duplicates
    )
    return {
        "primary_action": primary_action,
        "primary_label": primary_label,
        "primary_enabled": primary_enabled,
        "secondary_trigger_action": secondary_action,
        "secondary_trigger_label": secondary_label,
        "secondary_trigger_enabled": secondary_enabled,
        "uninstall_enabled": uninstall_enabled,
        "preview_enabled": not busy and not mutating,
        "clean_legacy_enabled": bool(repo.legacy) and not busy and not mutating,
        "legacy_targets": repo.legacy,
        "pin_upgrade_available": pin_upgrade_available,
        "handoff_helpers_enabled": bool(repo.slug),
        "can_copy_cli": True,
        "cancel_enabled": bool(busy and not mutating),
        "blockers": tuple(blockers),
    }


def plan_to_estimate_view(plan: Mapping[str, Any]) -> dict[str, Any]:
    """Adapt a RepositoryPlan to compact, display-ready CI Preview data without fabricating missing metrics."""
    selected = int(plan.get("selected_file_count", 0) or 0)
    split = int(plan.get("split_file_count", 0) or 0)
    parts = int(plan.get("projected_parts", 0) or 0)
    output_bytes = int(plan.get("projected_output_bytes", 0) or 0)
    selected_items = plan.get("selected_files", [])
    if not isinstance(selected_items, list):
        selected_items = []
    total_lines = int(plan.get("total_lines", plan.get("selected_lines", 0)) or 0)
    if not total_lines:
        total_lines = sum(
            int(item.get("lines", item.get("line_count", 0)) or 0)
            for item in selected_items if isinstance(item, Mapping)
        )
    total_bytes = sum(
        int(item.get("byte_size", item.get("size_bytes", item.get("bytes", 0))) or 0)
        for item in selected_items if isinstance(item, Mapping)
    )
    if not total_bytes:
        total_bytes = output_bytes
    tokens_value = plan.get("estimated_tokens", plan.get("tokens"))
    if tokens_value is None and any(
        isinstance(item, Mapping) and "rough_token_estimate" in item for item in selected_items
    ):
        tokens_value = sum(
            int(item.get("rough_token_estimate", 0) or 0)
            for item in selected_items if isinstance(item, Mapping)
        )
    tokens = int(tokens_value) if tokens_value is not None else None
    mapped = max(0, selected - split)
    size_kib = total_bytes / 1024
    size_mib = total_bytes / (1024 * 1024)
    return {
        "selected_file_count": selected,
        "split_file_count": split,
        "projected_parts": parts,
        "projected_output_bytes": output_bytes,
        "total_lines": total_lines,
        "total_bytes": total_bytes,
        "mapped_file_count": mapped,
        "estimated_tokens": tokens,
        "ignore_evaluation_mode": str(plan.get("ignore_evaluation_mode", "unknown")),
        "inventory_complete": bool(plan.get("inventory_complete", False)),
        "truncation_reasons": list(plan.get("truncation_reasons", []) or []),
        "requires_confirmation": bool(plan.get("requires_confirmation", False)),
        "confirmation_reasons": list(plan.get("confirmation_reasons", []) or []),
        "requires_untracked_opt_in": bool(plan.get("requires_untracked_opt_in", False)),
        "untracked_files": list(plan.get("untracked_files", []) or []),
        "secret_warnings": list(plan.get("secret_warnings", []) or []),
        "monolith_over_limit_candidates": list(plan.get("monolith_over_limit_candidates", []) or []),
        "handoff_rel": str(plan.get("handoff_rel", "")),
        "files": selected,
        "split_candidates": split,
        "parts": parts,
        "tokens": tokens,
        "output_mb": size_mib,
        "output_kb": size_kib,
        "projected_output_mb": output_bytes / (1024 * 1024),
        "token_label": "Estimated tokens (heuristic)" if tokens is not None else "Estimated tokens unavailable",
        "summary": (
            f"{selected:,} selected files · {split:,} requiring splits · {mapped:,} mapped · "
            f"{total_lines:,} lines · {size_kib:,.1f} KiB ({size_mib:.2f} MiB) · "
            f"~{tokens:,} estimated tokens (heuristic)."
            if tokens is not None else
            f"{selected:,} selected files · {split:,} requiring splits · {mapped:,} mapped · "
            f"{total_lines:,} lines · {size_kib:,.1f} KiB ({size_mib:.2f} MiB) · "
            "Token estimate unavailable."
        ),
    }


def _centered_window_origin(
    parent_x: int,
    parent_y: int,
    parent_width: int,
    parent_height: int,
    window_width: int,
    window_height: int,
    screen_width: int,
    screen_height: int,
) -> tuple[int, int]:
    """Center a dialog over its parent while keeping it inside the current screen."""
    x = parent_x + (parent_width - window_width) // 2
    y = parent_y + (parent_height - window_height) // 2
    max_x = max(0, screen_width - window_width)
    max_y = max(0, screen_height - window_height)
    return min(max(0, x), max_x), min(max(0, y), max_y)


class ToolTip:
    """Small native Tk tooltip that does not intercept widget interaction."""

    def __init__(self, widget: tk.Widget, message: str) -> None:
        self.widget = widget
        self.message = message
        self.window: tk.Toplevel | None = None
        widget.bind("<Enter>", self.show, add="+")
        widget.bind("<Leave>", self.hide, add="+")
        widget.bind("<ButtonPress>", self.hide, add="+")
        widget.bind("<Destroy>", self._destroyed, add="+")

    def show(self, _event: Any = None) -> None:
        if self.window is not None or not self.message:
            return
        try:
            if not self.widget.winfo_exists():
                return
            window = tk.Toplevel(self.widget)
            window.wm_overrideredirect(True)
            label = tk.Label(
                window,
                text=self.message,
                justify="left",
                wraplength=440,
                background="#FFF8D8",
                foreground="#262626",
                relief="solid",
                borderwidth=1,
                padx=8,
                pady=6,
                font=("Segoe UI", 9),
            )
            label.pack()
            window.update_idletasks()
            x = self.widget.winfo_rootx() + 10
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 7
            window.wm_geometry(f"+{x}+{y}")
            self.window = window
        except tk.TclError:
            self.window = None

    def hide(self, _event: Any = None) -> None:
        if self.window is not None:
            try:
                self.window.destroy()
            except tk.TclError:
                pass
            self.window = None

    def _destroyed(self, event: Any = None) -> None:
        if event is None or getattr(event, "widget", None) is self.widget:
            self.hide()


def _resolve_ci_secret_warning_obligation(
    warnings: list[dict[str, Any]],
    stale_obligation: bool,
    warned_root: str,
    resolved_root: str,
) -> tuple[list[dict[str, Any]], bool, str, bool]:
    """Resolve a prior secret warning only after inspection proves a different Git root."""
    if warnings or stale_obligation:
        if warned_root and resolved_root and resolved_root != warned_root:
            return [], False, resolved_root, True
        return warnings, stale_obligation, warned_root, False
    return warnings, stale_obligation, resolved_root, False


def _bind_coalesced_wraplength(
    container: tk.Misc,
    labels: Any,
    *,
    min_wrap: int = 200,
    pad: int = 24,
    min_width: int = 120,
    compute_wrap: Optional[Callable[[int], int]] = None,
) -> Callable[[], None]:
    """Coalesce wrap updates and clamp them to the container's actual available width."""
    label_list = [labels] if isinstance(labels, tk.Widget) else list(labels)
    state: dict[str, Any] = {
        "after_id": None,
        "last_wrap": 0,
        "destroyed": False,
    }

    def _target_for(width: int) -> Optional[int]:
        if width <= 1:
            return None
        available = max(1, width - max(0, pad))
        requested = compute_wrap(width) if compute_wrap is not None else max(min_wrap, available)
        return max(1, min(available, int(requested)))

    def _apply() -> None:
        state["after_id"] = None
        if state["destroyed"]:
            return
        try:
            if not container.winfo_exists():
                return
            width = int(container.winfo_width() or 0)
        except tk.TclError:
            return
        target = _target_for(width)
        if target is None or target == state["last_wrap"]:
            return
        state["last_wrap"] = target
        for lbl in label_list:
            try:
                if lbl.winfo_exists():
                    lbl.configure(wraplength=target)
            except tk.TclError:
                pass

    def _schedule() -> None:
        if state["destroyed"] or state["after_id"] is not None:
            return
        try:
            state["after_id"] = container.after_idle(_apply)
        except tk.TclError:
            state["after_id"] = None

    def _on_configure(event: Any) -> None:
        if state["destroyed"]:
            return
        width = int(getattr(event, "width", 0) or 0)
        target = _target_for(width)
        if target is None or target == state["last_wrap"]:
            return
        _schedule()

    def _on_destroy(event: Any = None) -> None:
        if event is not None and getattr(event, "widget", None) is not container:
            return
        state["destroyed"] = True
        aid = state["after_id"]
        state["after_id"] = None
        if aid is not None:
            try:
                container.after_cancel(aid)
            except tk.TclError:
                pass

    # min_width remains accepted for callers from older releases. Actual widget width
    # is authoritative: even a narrow mapped widget must receive a non-clipping wrap.
    _ = min_width
    container.bind("<Configure>", _on_configure, add="+")
    container.bind("<Destroy>", _on_destroy, add="+")
    return _schedule

def _release_modal_dialog(window: tk.Toplevel) -> None:
    """Cancel pending modal grab retries and release any active grab before destroy."""
    state = getattr(window, "_riri_modal_state", None)
    if isinstance(state, dict):
        state["released"] = True
        aid = state.get("after_id")
        state["after_id"] = None
        if aid is not None:
            try:
                window.after_cancel(aid)
            except tk.TclError:
                pass
    try:
        if window.winfo_exists() and window.grab_current() is window:
            window.grab_release()
    except tk.TclError:
        pass


def _present_modal_dialog(
    window: tk.Toplevel,
    parent: tk.Misc,
    *,
    focus_widget: Optional[tk.Misc] = None,
) -> None:
    """Present a modal Toplevel safely on Windows, Linux, and macOS Aqua without blocking."""
    try:
        if parent.winfo_exists() and parent.winfo_viewable():
            window.transient(parent)
    except tk.TclError:
        pass
    try:
        window.deiconify()
        window.lift()
    except tk.TclError:
        return

    state: dict[str, Any] = {"after_id": None, "released": False}
    window._riri_modal_state = state  # type: ignore[attr-defined]

    def _on_destroy(event: Any = None) -> None:
        if event is None or getattr(event, "widget", None) is window:
            _release_modal_dialog(window)

    def _try_grab(attempt: int = 0) -> None:
        state["after_id"] = None
        if state["released"]:
            return
        try:
            if not window.winfo_exists():
                return
            if window.winfo_viewable():
                window.grab_set()
                target = focus_widget if focus_widget is not None and focus_widget.winfo_exists() else window
                target.focus_set()
                return
        except tk.TclError:
            pass
        if attempt < 12:
            try:
                state["after_id"] = window.after(15, _try_grab, attempt + 1)
            except tk.TclError:
                pass
        else:
            try:
                if window.winfo_exists():
                    target = focus_widget if focus_widget is not None and focus_widget.winfo_exists() else window
                    target.focus_set()
            except tk.TclError:
                pass

    window.bind("<Destroy>", _on_destroy, add="+")
    _try_grab(0)


class InlineNotice(ttk.Frame):
    """Persistent non-modal inline banner for actionable errors, warnings, and hints."""

    _PALETTES = {
        "info": ("#EAF2FB", "#1F4E79", "#B9D3EE"),
        "success": ("#EAF7EE", "#1E6F43", "#B4DFC1"),
        "warning": ("#FFF7E0", "#8A5300", "#E8CC86"),
        "error": ("#FCECEC", "#9D1C1C", "#E8B0B0"),
    }

    def __init__(self, parent: tk.Misc, *, dismissible: bool = True) -> None:
        super().__init__(parent)
        self.columnconfigure(0, weight=1)
        self._container = tk.Frame(self, bd=1, relief="solid", padx=8, pady=5)
        self._container.grid(row=0, column=0, sticky="ew")
        self._container.columnconfigure(0, weight=1)
        self._text = tk.StringVar(value="")
        self._label = tk.Label(
            self._container,
            textvariable=self._text,
            justify="left",
            anchor="w",
            wraplength=640,
            font=("Segoe UI", 9),
        )
        self._label.grid(row=0, column=0, sticky="ew")
        self._actions = ttk.Frame(self._container)
        self._actions.grid(row=0, column=1, sticky="e", padx=(8, 0))
        self._action_btn = ttk.Button(self._actions, text="", command=self._invoke_action)
        self._action_cb: Optional[Callable[[], Any]] = None
        self._dismiss_btn = (
            ttk.Button(self._actions, text="Dismiss", command=self.clear)
            if dismissible else None
        )
        if self._dismiss_btn is not None:
            self._dismiss_btn.pack(side="right", padx=(4, 0))

        def _px(widget: tk.Misc, option: str, default: int = 0) -> int:
            try:
                raw = widget.cget(option)
                if raw in ("", None):
                    return default
                return int(widget.winfo_pixels(raw))
            except (tk.TclError, TypeError, ValueError):
                return default

        def _compute_wrap(container_width: int) -> int:
            actions_requested_width = int(self._actions.winfo_reqwidth())
            visible_actions = any(
                child.winfo_manager() == "pack"
                for child in self._actions.winfo_children()
            )
            # The gridded empty frame still reserves its 1px Tk minimum width.
            actions_width = (
                actions_requested_width
                if visible_actions else min(actions_requested_width, 1)
            )
            # Container border/padding, label's default 1px padx on each side,
            # and the action column's 8px left grid gap are outside the text area.
            horizontal_chrome = (
                2 * _px(self._container, "bd", 1)
                + 2 * _px(self._container, "padx", 8)
                + 2 * _px(self._label, "padx", 1)
                + 8
            )
            return max(1, container_width - horizontal_chrome - actions_width)

        self._refresh_wraplength = _bind_coalesced_wraplength(
            self._container, self._label, min_wrap=80, pad=0, min_width=1,
            compute_wrap=_compute_wrap,
        )
        last_actions_width = [0]

        def _on_actions_configure(event: Any) -> None:
            width = int(getattr(event, "width", 0) or 0)
            if width > 1 and width != last_actions_width[0]:
                last_actions_width[0] = width
                self._refresh_wraplength()

        self._actions.bind("<Configure>", _on_actions_configure, add="+")
        self._container.grid_remove()

    def _invoke_action(self) -> None:
        if self._action_cb is not None:
            self._action_cb()

    def set(
        self,
        kind: str,
        message: str,
        *,
        action_text: str = "",
        action_cmd: Optional[Callable[[], Any]] = None,
    ) -> None:
        if not message:
            self.clear()
            return
        bg, fg, border = self._PALETTES.get(kind, self._PALETTES["info"])
        self._container.configure(background=bg, highlightbackground=border, highlightthickness=0)
        self._label.configure(background=bg, foreground=fg)
        self._text.set(message)
        self._action_cb = action_cmd
        if action_text and action_cmd is not None:
            self._action_btn.configure(text=action_text)
            self._action_btn.pack(side="left")
        else:
            self._action_btn.pack_forget()
        self._container.grid()
        if self.winfo_manager() != "pack":
            self.grid()
        self._refresh_wraplength()

    def clear(self) -> None:
        self._text.set("")
        self._action_cb = None
        self._action_btn.pack_forget()
        self._container.grid_remove()
        if self.winfo_manager() == "grid":
            self.grid_remove()


class StatusToast:
    """Non-blocking transient feedback helper for bottom status and tracked button flash."""

    def __init__(self, root: tk.Misc, status_var: tk.StringVar) -> None:
        self.root = root
        self.status_var = status_var
        self._flash_tokens: dict[int, int] = {}
        self._flash_after_ids: dict[int, str] = {}
        self._cancelled = False

    def show(self, message: str) -> None:
        self.status_var.set(message)

    def cancel_all(self) -> None:
        self._cancelled = True
        for key, after_id in list(self._flash_after_ids.items()):
            self._flash_after_ids.pop(key, None)
            try:
                self.root.after_cancel(after_id)
            except tk.TclError:
                pass

    def flash_button(self, button: ttk.Button, original_text: str, flash_text: str = "Copied ✓", ms: int = 1500) -> None:
        if self._cancelled:
            return
        key = id(button)
        prev_after = self._flash_after_ids.pop(key, None)
        if prev_after is not None:
            try:
                self.root.after_cancel(prev_after)
            except tk.TclError:
                pass
        token = self._flash_tokens.get(key, 0) + 1
        self._flash_tokens[key] = token
        try:
            if button.winfo_exists():
                button.configure(text=flash_text)
        except tk.TclError:
            return

        def restore() -> None:
            self._flash_after_ids.pop(key, None)
            if self._cancelled or self._flash_tokens.get(key) != token:
                return
            try:
                if button.winfo_exists():
                    button.configure(text=original_text)
            except tk.TclError:
                pass

        try:
            self._flash_after_ids[key] = self.root.after(ms, restore)
        except tk.TclError:
            pass


class ScrollableFrame(ttk.Frame):
    """Scrollable viewport whose inner content adapts to width without Configure loops."""

    _INDEPENDENT_SCROLL_TYPES = (tk.Text, ttk.Treeview, ttk.Combobox)

    def __init__(self, parent: tk.Misc, *, initial_height: int = 160) -> None:
        super().__init__(parent)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, highlightthickness=0, bd=0, height=initial_height)
        self.vscroll = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vscroll.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vscroll.grid(row=0, column=1, sticky="ns")
        self.inner = ttk.Frame(self.canvas, padding=4)
        self._window_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self._last_canvas_w = 0
        self._pending_canvas_w = 0
        self._last_scrollregion: tuple[int, int, int, int] | None = None
        self._scroll_after_id: str | None = None
        self._width_after_id: str | None = None
        self._destroyed = False
        self._wheel_tag = f"RiriScroll_{id(self)}"

        self.canvas.bind_class(self._wheel_tag, "<MouseWheel>", self._on_mousewheel, add="+")
        self.canvas.bind_class(self._wheel_tag, "<Button-4>", self._on_mousewheel_button, add="+")
        self.canvas.bind_class(self._wheel_tag, "<Button-5>", self._on_mousewheel_button, add="+")
        self._attach_wheel_tag(self.canvas)
        self._attach_wheel_tag(self.inner)

        self.inner.bind("<Configure>", self._on_inner_configure, add="+")
        self.canvas.bind("<Configure>", self._on_canvas_configure, add="+")
        self.bind("<Destroy>", self._on_destroy, add="+")

    def _attach_wheel_tag(self, widget: tk.Misc) -> None:
        if isinstance(widget, self._INDEPENDENT_SCROLL_TYPES):
            return
        try:
            tags = widget.bindtags()
            if self._wheel_tag not in tags:
                widget.bindtags((*tags, self._wheel_tag))
        except tk.TclError:
            pass

    def bind_wheel_scope(self) -> None:
        """Attach scoped wheel bindtag to non-scrolling descendants without bind_all."""
        if self._destroyed:
            return
        pending: list[tk.Misc] = [self.inner]
        while pending:
            current = pending.pop()
            if isinstance(current, self._INDEPENDENT_SCROLL_TYPES):
                continue
            self._attach_wheel_tag(current)
            try:
                pending.extend(current.winfo_children())
            except tk.TclError:
                pass

    def _on_inner_configure(self, _event: Any = None) -> None:
        if self._destroyed:
            return
        if self._scroll_after_id is not None:
            try:
                self.after_cancel(self._scroll_after_id)
            except tk.TclError:
                pass
        try:
            self._scroll_after_id = self.after_idle(self._sync_scrollregion)
        except tk.TclError:
            self._scroll_after_id = None

    def _sync_scrollregion(self) -> None:
        self._scroll_after_id = None
        if self._destroyed:
            return
        try:
            if not self.canvas.winfo_exists():
                return
            bbox = self.canvas.bbox("all")
            if bbox and bbox != self._last_scrollregion:
                self._last_scrollregion = bbox
                self.canvas.configure(scrollregion=bbox)
            self.bind_wheel_scope()
        except tk.TclError:
            pass

    def _on_canvas_configure(self, event: Any) -> None:
        if self._destroyed:
            return
        width = int(getattr(event, "width", 0) or 0)
        if width > 20 and width != self._last_canvas_w:
            self._pending_canvas_w = width
            if self._width_after_id is not None:
                try:
                    self.after_cancel(self._width_after_id)
                except tk.TclError:
                    pass
            try:
                self._width_after_id = self.after_idle(self._sync_canvas_width)
            except tk.TclError:
                self._width_after_id = None

    def _sync_canvas_width(self) -> None:
        self._width_after_id = None
        if self._destroyed:
            return
        width = self._pending_canvas_w
        if width <= 20 or width == self._last_canvas_w:
            return
        try:
            if self.canvas.winfo_exists():
                self._last_canvas_w = width
                self.canvas.itemconfigure(self._window_id, width=width)
        except tk.TclError:
            pass

    def _can_scroll_event(self, event: Any) -> bool:
        if self._destroyed:
            return False
        widget = getattr(event, "widget", None)
        if isinstance(widget, self._INDEPENDENT_SCROLL_TYPES):
            return False
        try:
            if not self.canvas.winfo_exists() or not self.canvas.winfo_ismapped():
                return False
            bbox = self.canvas.bbox("all")
            if not bbox:
                return False
            content_h = bbox[3] - bbox[1]
            return content_h > self.canvas.winfo_height()
        except tk.TclError:
            return False

    def _on_mousewheel(self, event: Any) -> None:
        if not self._can_scroll_event(event):
            return
        delta = int(getattr(event, "delta", 0) or 0)
        if delta:
            step = -1 if delta > 0 else 1
            try:
                self.canvas.yview_scroll(step, "units")
            except tk.TclError:
                pass

    def _on_mousewheel_button(self, event: Any) -> None:
        if not self._can_scroll_event(event):
            return
        num = getattr(event, "num", None)
        if num in (4, 5):
            try:
                self.canvas.yview_scroll(-1 if num == 4 else 1, "units")
            except tk.TclError:
                pass

    def _on_destroy(self, event: Any = None) -> None:
        if event is not None and getattr(event, "widget", None) is not self:
            return
        self._destroyed = True
        for attr in ("_scroll_after_id", "_width_after_id"):
            aid = getattr(self, attr, None)
            setattr(self, attr, None)
            if aid is not None:
                try:
                    self.after_cancel(aid)
                except tk.TclError:
                    pass
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            try:
                self.canvas.unbind_class(self._wheel_tag, seq)
            except tk.TclError:
                pass


class WrappingButtonBar(ttk.Frame):
    """Action bar that wraps controls into independent row frames without shared-column overflow."""

    def __init__(self, parent: tk.Misc, *, on_layout_change: Optional[Callable[[], Any]] = None) -> None:
        super().__init__(parent)
        self.columnconfigure(0, weight=1)
        self._items: list[tk.Widget] = []
        self._row_frames: list[ttk.Frame] = []
        self._last_layout_sig: tuple[tuple[int, ...], ...] = ()
        self._last_configure_width = 0
        self._relayout_after_id: str | None = None
        self._destroyed = False
        self._on_layout_change = on_layout_change
        self.bind("<Configure>", self._on_configure, add="+")
        self.bind("<Destroy>", self._on_destroy, add="+")

    def add_button(self, button: tk.Widget) -> Any:
        self._items.append(button)
        return button

    def relayout(self) -> None:
        self._last_layout_sig = ()
        self._perform_relayout(force=True)

    def _on_configure(self, event: Any) -> None:
        if self._destroyed:
            return
        avail = int(getattr(event, "width", 0) or 0)
        if avail <= 1:
            self._last_configure_width = avail
            return
        if avail == self._last_configure_width:
            return
        self._last_configure_width = avail
        if self._relayout_after_id is not None:
            return
        try:
            self._relayout_after_id = self.after_idle(self._perform_relayout)
        except tk.TclError:
            self._relayout_after_id = None

    def _perform_relayout(self, *, force: bool = False) -> None:
        self._relayout_after_id = None
        if self._destroyed:
            return
        try:
            if not self.winfo_exists():
                return
            avail = int(self.winfo_width() or 0)
        except tk.TclError:
            return
        if avail <= 1:
            return
        pad = 6
        rows: list[list[tk.Widget]] = []
        current_row: list[tk.Widget] = []
        used_w = 0
        live: list[tk.Widget] = []
        for child in self._items:
            try:
                if not child.winfo_exists():
                    continue
                live.append(child)
                req_w = max(48, int(child.winfo_reqwidth()))
                needed = req_w if not current_row else (req_w + pad)
                if current_row and used_w + needed > avail:
                    rows.append(current_row)
                    current_row = [child]
                    used_w = req_w
                else:
                    current_row.append(child)
                    used_w += needed
            except tk.TclError:
                pass
        if current_row:
            rows.append(current_row)

        sig = tuple(tuple(id(w) for w in row) for row in rows)
        if not force and sig == self._last_layout_sig:
            return
        prev_row_count = len(self._row_frames)
        self._last_layout_sig = sig

        for child in live:
            try:
                child.pack_forget()
                child.grid_forget()
            except tk.TclError:
                pass
        for frame in self._row_frames:
            try:
                if frame.winfo_exists():
                    frame.destroy()
            except tk.TclError:
                pass
        self._row_frames = []

        for row_idx, row_widgets in enumerate(rows):
            row_frame = ttk.Frame(self)
            row_frame.grid(row=row_idx, column=0, sticky="ew", pady=(0, 3))
            # The row frame and its packed controls are siblings. Keep the frame
            # below those controls so it cannot occlude their Tk windows.
            row_frame.lower()
            self._row_frames.append(row_frame)
            for child in row_widgets:
                try:
                    child.pack(in_=row_frame, side="left", padx=(0, pad))
                    child.lift()
                except tk.TclError:
                    pass
        if self._on_layout_change is not None and len(rows) != prev_row_count:
            try:
                self._on_layout_change()
            except Exception:
                pass

    def _on_destroy(self, event: Any = None) -> None:
        if event is not None and getattr(event, "widget", None) is not self:
            return
        self._destroyed = True
        aid = self._relayout_after_id
        self._relayout_after_id = None
        if aid is not None:
            try:
                self.after_cancel(aid)
            except tk.TclError:
                pass


class LogDrawer(ttk.Frame):
    """Collapsible bottom activity log drawer with unread badge and full export."""

    def __init__(
        self,
        parent: tk.Misc,
        save_command: Callable[[], Any],
        *,
        on_toggle: Optional[Callable[[bool], Any]] = None,
    ) -> None:
        super().__init__(parent)
        self.columnconfigure(0, weight=1)
        self._expanded = False
        self._unread = 0
        self._trimmed = False
        self._on_toggle = on_toggle
        self._toggle_var = tk.StringVar(value="Show Log")

        header = ttk.Frame(self)
        header.grid(row=0, column=0, sticky="ew")
        self.toggle_button = ttk.Button(
            header, textvariable=self._toggle_var, command=self.toggle,
        )
        self.toggle_button.pack(side="left")
        self.save_log_button = ttk.Button(
            header, text="Save Log…", command=save_command,
        )
        self.save_log_button.pack(side="right")

        self.body = ttk.Frame(self)
        self.body.grid(row=1, column=0, sticky="nsew", pady=(3, 0))
        self.body.columnconfigure(0, weight=1)
        self.body.rowconfigure(0, weight=1)
        self.text = scrolledtext.ScrolledText(
            self.body, wrap="word", height=6, font=("Consolas", 9),
            state="disabled", undo=False,
        )
        self.text.grid(row=0, column=0, sticky="nsew")
        self.text.tag_configure("timestamp", foreground="#777777")
        self.text.tag_configure("error", foreground="#B3261E")
        self.text.tag_configure("warn", foreground="#9A6700")
        self.text.tag_configure("result", font=("Consolas", 9, "bold"))
        self.text.tag_configure("phase", foreground="#245B91")
        self.body.grid_remove()

    def _update_label(self) -> None:
        if self._expanded:
            self._toggle_var.set("Hide Log")
        elif self._unread > 0:
            self._toggle_var.set(f"Show Log ({self._unread} unread)")
        else:
            self._toggle_var.set("Show Log")

    def toggle(self) -> None:
        self.set_expanded(not self._expanded)

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        if self._expanded:
            self._unread = 0
            self.body.grid()
            try:
                self.text.see("end")
            except tk.TclError:
                pass
        else:
            self.body.grid_remove()
        self._update_label()
        if self._on_toggle is not None:
            try:
                self._on_toggle(self._expanded)
            except Exception:
                pass

    def append_records(self, records: list[tuple[str, str, str]]) -> None:
        if not records:
            return
        self.text.configure(state="normal")
        for stamp, level, message in records:
            tag = level.casefold().replace(" ", "_")
            self.text.insert("end", f"{stamp}  ", ("timestamp",))
            self.text.insert("end", f"[{level}] ", (tag,))
            message_lines = message.split("\n")
            self.text.insert("end", (message_lines[0] if message_lines else "") + "\n")
            continuation_indent = " " * (len(stamp) + len(level) + 5)
            for line in message_lines[1:]:
                self.text.insert("end", continuation_indent + line + "\n")
        line_count = int(self.text.index("end-1c").split(".")[0])
        if line_count > MAX_LOG_LINES:
            remove_count = line_count - MAX_LOG_LINES
            self.text.delete("1.0", f"{remove_count + 1}.0")
            if not self._trimmed:
                self.text.insert("1.0", "[Earlier log lines trimmed to keep the viewer responsive.]\n")
                self._trimmed = True
        self.text.see("end")
        self.text.configure(state="disabled")
        if not self._expanded:
            self._unread += len(records)
            self._update_label()


class ExtensionsDialog(tk.Toplevel):
    """Modal editor for Local Split file extension allowlist."""

    def __init__(self, parent: tk.Misc, current: str) -> None:
        super().__init__(parent)
        self.withdraw()
        self.title("Edit Target Extensions")
        self.transient(parent)
        self.result: Optional[str] = None
        frame = ttk.Frame(self, padding=12)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)
        ttk.Label(
            frame,
            text="Comma-separated extension allowlist (e.g. .py,.ts,.md). Empty restores supported defaults.",
            wraplength=520,
            justify="left",
        ).grid(row=0, column=0, sticky="w", pady=(0, 6))
        self.box = scrolledtext.ScrolledText(frame, width=64, height=8, wrap="word", font=("Consolas", 9))
        self.box.insert("1.0", current)
        self.box.grid(row=1, column=0, sticky="nsew")
        btns = ttk.Frame(frame)
        btns.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        ttk.Button(btns, text="Restore Defaults", command=self._reset).pack(side="left")
        ttk.Button(btns, text="Cancel", command=self._cancel).pack(side="right")
        ttk.Button(btns, text="Apply Extensions", style="Primary.TButton", command=self._apply).pack(side="right", padx=(0, 6))
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.bind("<Escape>", lambda _e: self._cancel())
        self.update_idletasks()
        w, h = min(620, max(440, self.winfo_reqwidth())), min(380, max(240, self.winfo_reqheight()))
        x, y = _centered_window_origin(
            parent.winfo_rootx(), parent.winfo_rooty(),
            max(1, parent.winfo_width()), max(1, parent.winfo_height()),
            w, h, self.winfo_screenwidth(), self.winfo_screenheight(),
        )
        self.geometry(f"{w}x{h}+{x}+{y}")
        _present_modal_dialog(self, parent, focus_widget=self.box)

    def _reset(self) -> None:
        self.box.delete("1.0", "end")
        self.box.insert("1.0", DEFAULT_EXTENSIONS_TEXT)

    def _apply(self) -> None:
        self.result = self.box.get("1.0", "end-1c").strip() or DEFAULT_EXTENSIONS_TEXT
        _release_modal_dialog(self)
        self.destroy()

    def _cancel(self) -> None:
        self.result = None
        _release_modal_dialog(self)
        self.destroy()


class PlanSheet(tk.Toplevel):
    """Single reviewed-plan confirmation sheet for CI workflow changes."""

    _ACTION_VERBS = {
        "install": "Install Workflow",
        "update": "Update Workflow",
        "migrate": "Migrate Legacy Workflow",
        "pause": "Pause Auto-Sync",
        "resume": "Resume Auto-Sync",
    }

    def __init__(
        self,
        parent: tk.Misc,
        plan: "WorkflowPlan",
        *,
        pin_summary: str,
    ) -> None:
        super().__init__(parent)
        self.withdraw()
        self.plan = plan
        self.approved = False
        verb = self._ACTION_VERBS.get(plan.action, plan.action.title())
        self.title(f"Review: {verb}")
        self.transient(parent)

        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(3, weight=1)

        ttk.Label(
            outer,
            text=f"{verb} — {plan.slug}",
            font=("Segoe UI", 11, "bold"),
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", pady=(0, 4))

        targets_text = "\n".join(f"- {ch.path}" for ch in plan.changes)
        info_lines = [
            "Target files:",
            targets_text,
            f"Workflow pin: {pin_summary}",
        ]
        if plan.exceptions is not None:
            info_lines.append("Includes .gitignore exception block so GitHub Actions can read ai-code-slices/.")
        info_label = ttk.Label(outer, text="\n".join(info_lines), justify="left", wraplength=640)
        info_label.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        _bind_coalesced_wraplength(outer, info_label, min_wrap=320, pad=36)

        notice = tk.Label(
            outer,
            text="Saved locally only — Riri never commits or pushes.",
            background="#EAF2FB",
            foreground="#1F4E79",
            padx=8,
            pady=4,
            anchor="w",
            font=("Segoe UI", 9, "bold"),
        )
        notice.grid(row=2, column=0, sticky="ew", pady=(0, 6))

        diff_frame = ttk.Frame(outer)
        diff_frame.grid(row=3, column=0, sticky="nsew")
        diff_frame.columnconfigure(0, weight=1)
        diff_frame.rowconfigure(0, weight=1)
        diff_box = tk.Text(
            diff_frame, wrap="none", width=84, height=18,
            font=("Consolas", 9), undo=False,
        )
        yscroll = ttk.Scrollbar(diff_frame, orient="vertical", command=diff_box.yview)
        xscroll = ttk.Scrollbar(diff_frame, orient="horizontal", command=diff_box.xview)
        diff_box.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        diff_box.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")

        diff_chunks = []
        for change in plan.changes:
            diff = change.diff
            diff_chunks.append(diff if diff else f"(No byte changes to {change.path})")
        diff_box.insert("1.0", "\n".join(diff_chunks))
        diff_box.configure(state="disabled")

        buttons = ttk.Frame(outer)
        buttons.grid(row=4, column=0, sticky="ew", pady=(10, 0))
        ttk.Button(buttons, text="Cancel", command=self._decline).pack(side="right")
        ttk.Button(buttons, text=verb, style="Primary.TButton", command=self._approve).pack(
            side="right", padx=(0, 8),
        )

        self.protocol("WM_DELETE_WINDOW", self._decline)
        self.bind("<Escape>", lambda _e: self._decline())
        self.update_idletasks()
        max_w = max(480, self.winfo_screenwidth() - 80)
        max_h = max(360, self.winfo_screenheight() - 100)
        w = min(max_w, max(620, self.winfo_reqwidth()))
        h = min(max_h, max(420, self.winfo_reqheight()))
        x, y = _centered_window_origin(
            parent.winfo_rootx(), parent.winfo_rooty(),
            max(1, parent.winfo_width()), max(1, parent.winfo_height()),
            w, h, self.winfo_screenwidth(), self.winfo_screenheight(),
        )
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.minsize(min(500, max_w), min(340, max_h))
        _present_modal_dialog(self, parent)

    def _approve(self) -> None:
        self.approved = True
        _release_modal_dialog(self)
        self.destroy()

    def _decline(self) -> None:
        self.approved = False
        _release_modal_dialog(self)
        self.destroy()


class CleanPlanSheet(tk.Toplevel):
    """Scrollable review sheet showing every Clean target, restore, and preserved item."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        body: str,
        plan: Mapping[str, Any],
        tracked_warning: bool = False,
    ) -> None:
        super().__init__(parent)
        self.withdraw()
        self.plan = dict(plan)
        self.body = body
        self.tracked_warning = tracked_warning
        self.approved = False
        self.title("Review Clean Targets")

        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(2 if tracked_warning else 1, weight=1)

        header = ttk.Label(
            outer,
            text=f"Clean Preview — {self.plan.get('target_root', '(unknown)')}",
            font=("Segoe UI", 11, "bold"),
            anchor="w",
            wraplength=640,
        )
        self.header_label = header
        header.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        _bind_coalesced_wraplength(header, header, min_wrap=160, pad=0, min_width=1)

        body_row = 1
        if tracked_warning:
            warn = tk.Label(
                outer,
                text=(
                    "GIT WARNING: Some artifacts are tracked by Git. Moving them to the OS Recycle Bin "
                    "leaves unstaged deletions in Git until you review and commit or restore them."
                ),
                background="#FFF7E0",
                foreground="#8A5300",
                wraplength=640,
                justify="left",
                anchor="w",
                padx=8,
                pady=5,
                font=("Segoe UI", 9, "bold"),
            )
            self.warning_label = warn
            warn.grid(row=1, column=0, sticky="ew", pady=(0, 6))
            _bind_coalesced_wraplength(warn, warn, min_wrap=160, pad=16, min_width=1)
            body_row = 2

        text_frame = ttk.Frame(outer)
        text_frame.grid(row=body_row, column=0, sticky="nsew")
        text_frame.columnconfigure(0, weight=1)
        text_frame.rowconfigure(0, weight=1)
        self.text_box = tk.Text(
            text_frame, wrap="none", width=84, height=20,
            font=("Consolas", 9), undo=False,
        )
        yscroll = ttk.Scrollbar(text_frame, orient="vertical", command=self.text_box.yview)
        xscroll = ttk.Scrollbar(text_frame, orient="horizontal", command=self.text_box.xview)
        self.text_box.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.text_box.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        self.text_box.insert("1.0", body)
        self.text_box.configure(state="disabled")

        buttons = ttk.Frame(outer)
        buttons.grid(row=body_row + 1, column=0, sticky="ew", pady=(10, 0))
        ttk.Button(buttons, text="Cancel", command=self._decline).pack(side="right")
        ttk.Button(buttons, text="Continue Clean", style="Primary.TButton", command=self._approve).pack(
            side="right", padx=(0, 8),
        )

        self.protocol("WM_DELETE_WINDOW", self._decline)
        self.bind("<Escape>", lambda _e: self._decline())
        self.update_idletasks()
        max_w = max(480, self.winfo_screenwidth() - 80)
        max_h = max(360, self.winfo_screenheight() - 100)
        w = min(max_w, max(640, self.winfo_reqwidth()))
        h = min(max_h, max(440, self.winfo_reqheight()))
        x, y = _centered_window_origin(
            parent.winfo_rootx(), parent.winfo_rooty(),
            max(1, parent.winfo_width()), max(1, parent.winfo_height()),
            w, h, self.winfo_screenwidth(), self.winfo_screenheight(),
        )
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.minsize(min(500, max_w), min(340, max_h))
        _present_modal_dialog(self, parent)

    def _approve(self) -> None:
        self.approved = True
        _release_modal_dialog(self)
        self.destroy()

    def _decline(self) -> None:
        self.approved = False
        _release_modal_dialog(self)
        self.destroy()


class UninstallPlanSheet(tk.Toplevel):
    """Single sequenced teardown-first Uninstall sheet (Step 1 remote, Step 2 local Trash)."""

    @staticmethod
    def classify_mirror_state(
        mirrors: Optional[tuple[str, ...]],
        *,
        refreshing: bool = False,
    ) -> dict[str, Any]:
        """Pure mirror-gating reducer for Uninstall Step 2."""
        if refreshing:
            return {
                "status_text": "Checking remote mirror branches on origin...",
                "choices": ["ai-slices"],
                "remove_state": "disabled",
            }
        if mirrors is None:
            return {
                "status_text": (
                    "Remote mirror status: UNKNOWN (offline or probe failed). "
                    "Verify mirror absence before removing the workflow."
                ),
                "choices": ["ai-slices"],
                "remove_state": "disabled",
            }
        if mirrors == ():
            return {
                "status_text": (
                    "Remote mirror status: Verified ABSENT "
                    "(no ai-slices or pr<N>-ai-slices mirror branches on origin). Step 2 is unlocked."
                ),
                "choices": ["ai-slices"],
                "remove_state": "normal",
            }
        return {
            "status_text": (
                "Remote mirror status: ACTIVE mirrors found on origin: "
                + ", ".join(mirrors)
                + ". Run GitHub Actions teardown and click Verify Mirror Absence."
            ),
            "choices": list(mirrors),
            "remove_state": "disabled",
        }

    def __init__(
        self,
        parent: tk.Misc,
        repo: "Repository",
        *,
        explicit_branch: str,
        copy_callback: Callable[[str, str, Optional[ttk.Button]], Any],
        open_actions_callback: Callable[[str], Any],
        refresh_mirrors_callback: Callable[[Path, Callable[[Optional[tuple[str, ...]], str], None]], Any],
        apply_uninstall_callback: Callable[["Repository"], Any],
        on_close_callback: Optional[Callable[[], Any]] = None,
    ) -> None:
        super().__init__(parent)
        self.withdraw()
        self.repo = repo
        self.explicit_branch = explicit_branch
        self._copy_cb = copy_callback
        self._open_actions_cb = open_actions_callback
        self._refresh_mirrors_cb = refresh_mirrors_callback
        self._apply_uninstall_cb = apply_uninstall_callback
        self._on_close_cb = on_close_callback
        self._closed = False
        self._refreshing = False
        self._refresh_seq = 0
        self.title("Uninstall CI Mirror — Teardown First")

        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)

        self.step1_heading_label = ttk.Label(
            outer,
            text=f"Step 1 — Remove remote mirror branches first ({repo.slug})",
            font=("Segoe UI", 10, "bold"),
            wraplength=640,
            justify="left",
        )
        self.step1_heading_label.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        _bind_coalesced_wraplength(
            self.step1_heading_label, self.step1_heading_label, min_wrap=160, pad=0, min_width=1,
        )

        warn = tk.Label(
            outer,
            text=(
                "Warning: Deleting .github/workflows/riri-ai-slices.yml before removing remote "
                "ai-slices / pr<N>-ai-slices branches can strand mirror branches on GitHub."
            ),
            background="#FFF7E0",
            foreground="#8A5300",
            wraplength=640,
            justify="left",
            anchor="w",
            padx=8,
            pady=5,
        )
        self.warning_label = warn
        warn.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        _bind_coalesced_wraplength(warn, warn, min_wrap=160, pad=16, min_width=1)

        self.mirror_status_var = tk.StringVar(value="")
        self.mirror_status_label = ttk.Label(
            outer, textvariable=self.mirror_status_var, wraplength=640, justify="left",
        )
        self.mirror_status_label.grid(row=2, column=0, sticky="ew", pady=(0, 6))
        _bind_coalesced_wraplength(
            self.mirror_status_label, self.mirror_status_label, min_wrap=160, pad=0, min_width=1,
        )

        teardown_row = ttk.Frame(outer)
        teardown_row.grid(row=3, column=0, sticky="ew", pady=(0, 4))
        ttk.Label(teardown_row, text="Teardown target:").pack(side="left", padx=(0, 6))
        self.target_var = tk.StringVar(value="ai-slices")
        self.target_combo = ttk.Combobox(
            teardown_row, textvariable=self.target_var, state="readonly", width=22,
        )
        self.target_combo.pack(side="left", padx=(0, 6))
        self.copy_gh_button = ttk.Button(
            teardown_row, text="Copy gh teardown", command=self._copy_gh_teardown,
        )
        self.copy_gh_button.pack(side="left", padx=(0, 6))

        teardown_actions = ttk.Frame(outer)
        teardown_actions.grid(row=4, column=0, sticky="ew", pady=(0, 6))
        ttk.Button(
            teardown_actions,
            text="Open GitHub Actions",
            command=lambda: self._open_actions_cb(self.repo.slug),
        ).pack(side="left", padx=(0, 6))
        self.refresh_button = ttk.Button(
            teardown_actions, text="Verify Mirror Absence", command=self._refresh_mirrors,
        )
        self.refresh_button.pack(side="left")

        self.step1_notice = InlineNotice(outer, dismissible=True)
        self.step1_notice.grid(row=5, column=0, sticky="ew", pady=(0, 6))

        ttk.Separator(outer, orient="horizontal").grid(row=6, column=0, sticky="ew", pady=6)

        self.step2_heading_label = ttk.Label(
            outer,
            text="Step 2 — Move local caller workflow to OS Recycle Bin",
            font=("Segoe UI", 10, "bold"),
            wraplength=640,
            justify="left",
        )
        self.step2_heading_label.grid(row=7, column=0, sticky="ew", pady=(0, 4))
        _bind_coalesced_wraplength(
            self.step2_heading_label, self.step2_heading_label, min_wrap=160, pad=0, min_width=1,
        )

        from .repo_ci_workflow import WORKFLOW_PATH
        self.target_path_label = ttk.Label(
            outer,
            text=(
                f"Target: {repo.root / WORKFLOW_PATH}\n"
                "Uses the OS Recycle Bin (fails closed on TrashError; never permanently deletes and never modifies .gitignore)."
            ),
            wraplength=640,
            justify="left",
        )
        self.target_path_label.grid(row=8, column=0, sticky="ew", pady=(0, 8))
        _bind_coalesced_wraplength(
            self.target_path_label, self.target_path_label, min_wrap=160, pad=0, min_width=1,
        )

        btns = ttk.Frame(outer)
        btns.grid(row=9, column=0, sticky="ew")
        ttk.Button(btns, text="Cancel", command=self._close_sheet).pack(side="right")
        self.remove_button = ttk.Button(
            btns,
            text="Move Workflow to Recycle Bin",
            style="Primary.TButton",
            command=self._confirm_remove,
        )
        self.remove_button.pack(side="right", padx=(0, 8))

        self.protocol("WM_DELETE_WINDOW", self._close_sheet)
        self.bind("<Escape>", lambda _e: self._close_sheet())
        self._render_mirrors(repo.mirrors, "")
        self.update_idletasks()
        max_w = max(500, self.winfo_screenwidth() - 80)
        max_h = max(340, self.winfo_screenheight() - 100)
        w = min(max_w, max(660, self.winfo_reqwidth()))
        h = min(max_h, max(360, self.winfo_reqheight()))
        x, y = _centered_window_origin(
            parent.winfo_rootx(), parent.winfo_rooty(),
            max(1, parent.winfo_width()), max(1, parent.winfo_height()),
            w, h, self.winfo_screenwidth(), self.winfo_screenheight(),
        )
        self.geometry(f"{w}x{h}+{x}+{y}")
        _present_modal_dialog(self, parent)

    def _render_mirrors(self, mirrors: Optional[tuple[str, ...]], error: str) -> None:
        if self._closed:
            return
        from dataclasses import replace as dc_replace
        self.repo = dc_replace(self.repo, mirrors=mirrors)
        if error:
            self.step1_notice.set("error", error)
        gate = self.classify_mirror_state(mirrors, refreshing=self._refreshing)
        self.mirror_status_var.set(gate["status_text"])
        self.remove_button.configure(state=gate["remove_state"])
        choices = gate["choices"]
        self.target_combo.configure(values=choices)
        if self.target_var.get() not in choices:
            self.target_var.set(choices[0])

    def _copy_gh_teardown(self) -> None:
        from .repo_ci_workflow import WorkflowError, teardown_guidance

        branch = self.repo.default_branch or self.explicit_branch.strip()
        if not branch:
            self.step1_notice.set("warning", "Enter the remote default branch first to build the gh teardown command.")
            return
        selected = self.target_var.get()
        pr_number: Optional[int] = None
        if selected.startswith("pr") and selected.endswith("-ai-slices"):
            num_text = selected[2:-len("-ai-slices")]
            if num_text.isdigit():
                pr_number = int(num_text)
        try:
            guidance = teardown_guidance(self.repo.slug, branch, pr_number)
        except WorkflowError as exc:
            self.step1_notice.set("error", str(exc))
            return
        self.step1_notice.set("info", guidance.warning)
        self._copy_cb("gh teardown command", guidance.command, self.copy_gh_button)

    def _refresh_mirrors(self) -> None:
        if self._refreshing or self._closed or self.repo.root is None:
            return
        self._refreshing = True
        self._refresh_seq += 1
        seq = self._refresh_seq
        self.refresh_button.configure(state="disabled")
        self.remove_button.configure(state="disabled")
        self.step1_notice.clear()
        self.mirror_status_var.set("Checking remote mirror branches on origin...")

        def done(mirrors: Optional[tuple[str, ...]], error: str) -> None:
            if self._closed or seq != self._refresh_seq:
                return
            self._refreshing = False
            try:
                self.refresh_button.configure(state="normal")
                self._render_mirrors(mirrors, error)
            except tk.TclError:
                pass

        self._refresh_mirrors_cb(self.repo.root, done)

    def _confirm_remove(self) -> None:
        if self._closed:
            return
        if self._refreshing:
            self.step1_notice.set("warning", "Wait for mirror verification to finish before removing the local workflow.")
            return
        if self.repo.mirrors != ():
            self.step1_notice.set("warning", "Verify that all remote mirrors are absent before removing the local workflow.")
            return
        repo_snapshot = self.repo
        self._closed = True
        _release_modal_dialog(self)
        self.destroy()
        self._apply_uninstall_cb(repo_snapshot)

    def _close_sheet(self) -> None:
        self._closed = True
        if self._on_close_cb is not None:
            try:
                self._on_close_cb()
            except Exception:
                pass
        _release_modal_dialog(self)
        self.destroy()


class RiriDashboard:
    def __init__(
        self,
        root: tk.Tk,
        startup_paths: list[str] | None = None,
        startup_started: float | None = None,
        startup_message: str | None = None,
    ) -> None:
        self.root = root
        self._icon_photo = getattr(root, "_riri_icon_photo", None)
        if self._icon_photo is None:
            try:
                self._icon_photo = tk.PhotoImage(file=str(APP_DIR.parents[1] / "Riri.png"))
                root.iconphoto(True, self._icon_photo)
                root._riri_icon_photo = self._icon_photo  # type: ignore[attr-defined]
            except (OSError, tk.TclError):
                self._icon_photo = None
        self.root.title(f"Riri Splitter {VERSION}")
        self.startup_paths = list(startup_paths or [])
        self.startup_started = startup_started
        self.startup_message = (
            startup_message.strip()
            if isinstance(startup_message, str) and startup_message.strip()
            else ""
        )
        for child in self.root.winfo_children():
            child.destroy()

        # Profile & Local Split state
        self.store: dict[str, Any] = {}
        self.profile_store_writable = True
        self.profile_store_error = ""
        self.profiles: list[dict[str, Any]] = []
        self._slot_raw_repo: list[dict[str, Any]] = [{} for _ in range(PROFILE_COUNT)]
        self.active_profile = 0
        self.profile_ready = False
        self.default_preset_active = False
        self.local_profile_dirty = False
        self._legacy_repo_notice_shown: set[int] = set()
        self.loading_profile = False
        self.updating_output = False
        self.output_is_auto = True

        # Async & process coordination
        self.messages: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.history = SessionLog()
        self._history_error_reported = False
        self._log_exporting = False
        self._closing = False
        self.startup_complete = False
        self._after_ids: set[str] = set()
        self._source_probe_token = 0
        self._source_probe_after: str | None = None
        self._drain_after_id: str | None = None
        self._drop_after_id: str | None = None
        self._geometry_after_id: str | None = None
        self._last_minsize: tuple[int, int] | None = None
        self._ui_scale: float = 1.0
        self._work_area: tuple[int, int] | None = None
        self._source_kind = "missing"
        self._pending_drop_raw: str | None = None
        self._detected_git_root = ""
        self._run_counter = 0
        self._operation_counter = 0
        self._active_operation_id: int | None = None
        self._active_run_context: tuple[int, str, int, str] | None = None
        self._process_lock = threading.Lock()
        self._active_process: Any = None
        self._active_process_run_id: int | None = None
        self._tracked_processes: dict[int, Any] = {}
        self._cancelled_runs: set[int] = set()
        self._active_cancel_events: set[threading.Event] = set()
        self.busy = False
        self.last_generated_folder: Path | None = None
        self.pending_split_args: list[str] | None = None
        self.pending_existing_outputs: dict[str, Any] | None = None
        self.pending_clean: dict[str, Any] | None = None
        self.drop_target: WindowsFileDropTarget | None = None

        # Active workspace & CI state (strictly isolated from Local Split profiles)
        self.active_workspace = "local"
        self._ci_generation = 0
        self._ci_repo: Optional["Repository"] = None
        self._ci_recent_repos: tuple[str, ...] = ()
        self._ci_cancel_event: Optional[threading.Event] = None
        self._uninstall_refresh_cancel: Optional[threading.Event] = None
        self._ci_mutation_active = False
        self._ci_loaded_ignore_text = ""
        self._ci_loaded_ignore_tuple: tuple[str, ...] = ()
        self._ci_preview_binding: Optional[tuple[int, str, str]] = None
        self._ci_secret_warnings: list[dict[str, Any]] = []
        self._ci_secret_ack_binding: Optional[tuple[int, str, str, str]] = None
        self._ci_secret_stale_obligation = False
        self._ci_secret_repo_root = ""
        self._ci_suppress_dirty = False

        # Tk variables: Local Split
        self.status = tk.StringVar(value=self.startup_message or "Preparing workspace…")
        self.profile_name = tk.StringVar()
        self.source = tk.StringVar()
        self.output = tk.StringVar()
        self.output_subfolder = tk.StringVar(value="part")
        self.output_subfolder_enabled = tk.BooleanVar(value=True)
        self.include_subfolders = tk.BooleanVar(value=True)
        self.filter_extensions = tk.BooleanVar(value=True)
        self.extended_context = tk.BooleanVar(value=False)
        self.group_multi_file_parts = tk.BooleanVar(value=True)
        self.create_gitignore = tk.BooleanVar(value=False)
        self.clean_to_recycle_bin = tk.BooleanVar(value=True)
        self.strategy = tk.StringVar(value="max_budget")
        self.target_parts = tk.StringVar(value="4")
        self.max_lines = tk.StringVar(value="600")
        self.max_bytes_kb = tk.StringVar(value="64")
        self.max_tokens = tk.StringVar(value="9000")
        self.threshold_lines = tk.StringVar(value="300")
        self.threshold_bytes_kb = tk.StringVar(value="32")
        self.context_lines = tk.StringVar(value="0")
        self.max_file_mb = tk.StringVar(value="128")
        self.encoding = tk.StringVar(value="auto")
        self.extensions = tk.StringVar(value=DEFAULT_EXTENSIONS_TEXT)
        self.extensions_summary = tk.StringVar(value="")
        self.ignore_patterns = tk.StringVar()
        self.include_sensitive = tk.BooleanVar(value=False)
        self.force = tk.BooleanVar(value=False)
        self.metrics = {
            "files": tk.StringVar(value="—"),
            "split": tk.StringVar(value="—"),
            "parts": tk.StringVar(value="—"),
            "tokens": tk.StringVar(value="—"),
            "output": tk.StringVar(value="—"),
            "time": tk.StringVar(value="—"),
        }
        self.estimate_note = tk.StringVar(value="Run Preview for approximate file, part, size, and token projections.")

        # Tk variables: GitHub CI Mirror (isolated ci_* only)
        self.ci_repo_path = tk.StringVar(value="")
        self.ci_mru_choice = tk.StringVar(value="")
        self.ci_explicit_branch = tk.StringVar(value="")
        self.ci_doc_banner = tk.StringVar(value="both")
        self.ci_pr_mirrors = tk.BooleanVar(value=True)
        self.ci_update_pin = tk.BooleanVar(value=False)
        self.ci_budgets_expanded = tk.BooleanVar(value=False)
        self.ci_max_lines = tk.StringVar(value="600")
        self.ci_max_bytes = tk.StringVar(value="65536")
        self.ci_max_tokens = tk.StringVar(value="9000")
        self.ci_threshold_lines = tk.StringVar(value="300")
        self.ci_threshold_bytes = tk.StringVar(value="32768")
        self.ci_max_file_mb = tk.StringVar(value="128")
        self.ci_secret_ack = tk.BooleanVar(value=False)
        self.ci_sync_badge = tk.StringVar(value="Not inspected")
        self.ci_slug_var = tk.StringVar(value="—")
        self.ci_branch_var = tk.StringVar(value="—")
        self.ci_workflow_var = tk.StringVar(value="—")
        self.ci_git_sync_var = tk.StringVar(value="—")
        self.ci_pin_var = tk.StringVar(value="—")
        self.ci_pr_status_var = tk.StringVar(value="—")
        self.ci_mirrors_var = tk.StringVar(value="—")
        self.ci_gitignore_var = tk.StringVar(value="—")
        self.ci_legacy_var = tk.StringVar(value="—")
        self.ci_preview_metrics = {
            "selected": tk.StringVar(value="—"),
            "split": tk.StringVar(value="—"),
            "parts": tk.StringVar(value="—"),
            "tokens": tk.StringVar(value="—"),
        }
        self.ci_preview_note = tk.StringVar(value="")

        # Widget refs
        self.profile_buttons: list[ttk.Button] = []
        self.default_preset_button: ttk.Button | None = None
        self.cancel_button: ttk.Button | None = None
        self.ci_cancel_button: ttk.Button | None = None
        self.open_generated_button: ttk.Button | None = None
        self.profile_save_button: ttk.Button | None = None
        self.profile_name_entry: ttk.Entry | None = None
        self.source_browse_button: ttk.Button | None = None
        self.source_folder_browse_button: ttk.Button | None = None
        self.estimate_tree: ttk.Treeview | None = None
        self.log_drawer: LogDrawer | None = None
        self.save_log_button: ttk.Button | None = None
        self.log: scrolledtext.ScrolledText | None = None
        self.ci_ignore_widget: tk.Text | None = None
        self.tooltips: list[ToolTip] = []
        self.toast = StatusToast(self.root, self.status)

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._build()

    def _startup_root_exists(self) -> bool:
        if self._closing:
            return False
        try:
            return bool(self.root.winfo_exists())
        except tk.TclError:
            return False

    def _schedule_after(self, delay_ms: int, callback: Callable[..., Any], *args: Any) -> Optional[str]:
        if not self._startup_root_exists():
            return None
        holder: dict[str, Optional[str]] = {"id": None}

        def _invoke() -> None:
            aid = holder["id"]
            if aid is not None:
                self._after_ids.discard(aid)
            if not self._startup_root_exists():
                return
            callback(*args)

        try:
            aid = self.root.after(delay_ms, _invoke)
        except tk.TclError:
            return None
        holder["id"] = aid
        self._after_ids.add(aid)
        return aid

    def _schedule_after_idle(self, callback: Callable[..., Any], *args: Any) -> Optional[str]:
        if not self._startup_root_exists():
            return None
        holder: dict[str, Optional[str]] = {"id": None}

        def _invoke() -> None:
            aid = holder["id"]
            if aid is not None:
                self._after_ids.discard(aid)
            if not self._startup_root_exists():
                return
            callback(*args)

        try:
            aid = self.root.after_idle(_invoke)
        except tk.TclError:
            return None
        holder["id"] = aid
        self._after_ids.add(aid)
        return aid

    def _cancel_after(self, after_id: Optional[str]) -> None:
        if after_id is None:
            return
        self._after_ids.discard(after_id)
        try:
            self.root.after_cancel(after_id)
        except tk.TclError:
            pass

    def _next_operation_id(self) -> int:
        self._operation_counter += 1
        return self._operation_counter

    def _register_cancel_event(self, event: threading.Event) -> threading.Event:
        self._active_cancel_events.add(event)
        return event

    def _discard_cancel_event(self, event: Optional[threading.Event]) -> None:
        if event is not None:
            self._active_cancel_events.discard(event)

    def _release_busy(self, operation_id: Optional[int]) -> bool:
        if operation_id is not None and getattr(self, "_active_operation_id", None) not in (None, operation_id):
            return False
        self._active_operation_id = None
        self._set_busy(False)
        return True

    def _schedule_geometry_floor_update(self) -> None:
        if not getattr(self, "startup_complete", False) or not self._startup_root_exists():
            return
        if self._geometry_after_id is not None:
            return
        self._geometry_after_id = self._schedule_after_idle(self._run_scheduled_geometry_floor_update)

    def _run_scheduled_geometry_floor_update(self) -> None:
        self._geometry_after_id = None
        self._apply_responsive_window_geometry(initial=False)

    def _tip(self, widget: tk.Widget, message: str) -> tk.Widget:
        self.tooltips.append(ToolTip(widget, message))
        return widget

    def _build(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Metric.TLabel", font=("Segoe UI", 10, "bold"))
        style.configure("TButton", padding=(6, 3))
        style.configure("Primary.TButton", font=("Segoe UI", 9, "bold"), padding=(8, 3))
        style.configure("SegmentActive.TButton", font=("Segoe UI", 9, "bold"), padding=(10, 4))
        style.configure("Segment.TButton", padding=(10, 4))
        style.configure("Profile.TButton", font=("Segoe UI", 8, "bold"), padding=(5, 2))
        style.configure("ProfileActive.TButton", font=("Segoe UI", 8, "bold"), padding=(5, 2))

        outer = ttk.Frame(self.root, padding=6)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(1, weight=1)
        self._outer = outer

        # Top workspace switcher bar
        top = ttk.Frame(outer)
        top.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        top.columnconfigure(1, weight=1)
        switcher = ttk.Frame(top)
        switcher.grid(row=0, column=0, sticky="w")
        self.local_ws_button = ttk.Button(
            switcher,
            text="Local Split",
            command=lambda: self._switch_workspace("local"),
            style="SegmentActive.TButton",
        )
        self.local_ws_button.pack(side="left", padx=(0, 4))
        self.ci_ws_button = ttk.Button(
            switcher,
            text="GitHub CI Mirror",
            command=lambda: self._switch_workspace("ci"),
            style="Segment.TButton",
        )
        self.ci_ws_button.pack(side="left")
        ttk.Label(top, text=f"v{VERSION}", foreground="#666666").grid(row=0, column=2, sticky="e")

        # Workspace container (swapped cleanly via grid / grid_remove)
        self.workspace_host = ttk.Frame(outer)
        self.workspace_host.grid(row=1, column=0, sticky="nsew")
        self.workspace_host.columnconfigure(0, weight=1)
        self.workspace_host.rowconfigure(0, weight=1)

        self.local_scroll = ScrollableFrame(self.workspace_host, initial_height=160)
        self.local_scroll.grid(row=0, column=0, sticky="nsew")
        self.local_workspace = self.local_scroll.inner
        self.local_workspace.columnconfigure(0, weight=1)

        self.ci_scroll = ScrollableFrame(self.workspace_host, initial_height=160)
        self.ci_scroll.grid(row=0, column=0, sticky="nsew")
        self.ci_workspace = self.ci_scroll.inner
        self.ci_workspace.columnconfigure(0, weight=1)
        self.ci_scroll.grid_remove()

        self.startup_placeholder = ttk.Label(
            self.local_workspace,
            text=self.startup_message or "Preparing workspace…",
            anchor="center",
            justify="center",
            font=("Segoe UI", 12),
        )
        self.startup_placeholder.grid(row=0, column=0, sticky="nsew", pady=40)

        # Bottom dock: independent per-workspace action bars + status + LogDrawer
        self.bottom_dock = ttk.Frame(outer, relief="groove", borderwidth=1, padding=(6, 5))
        self.bottom_dock.grid(row=2, column=0, sticky="ew", pady=(4, 0))
        self.bottom_dock.columnconfigure(0, weight=1)

        self.local_actions_bar = WrappingButtonBar(
            self.bottom_dock, on_layout_change=self._schedule_geometry_floor_update,
        )
        self.local_actions_bar.grid(row=0, column=0, sticky="ew")
        self._build_local_actions(self.local_actions_bar)

        self.ci_actions_bar = WrappingButtonBar(
            self.bottom_dock, on_layout_change=self._schedule_geometry_floor_update,
        )
        self.ci_actions_bar.grid(row=0, column=0, sticky="ew")
        self._build_ci_actions(self.ci_actions_bar)
        self.ci_actions_bar.grid_remove()

        ttk.Separator(self.bottom_dock, orient="horizontal").grid(row=1, column=0, sticky="ew", pady=4)
        status_row = ttk.Frame(self.bottom_dock)
        status_row.grid(row=2, column=0, sticky="ew")
        ttk.Label(status_row, textvariable=self.status, anchor="w").pack(side="left", fill="x", expand=True)

        self.log_drawer = LogDrawer(
            self.bottom_dock,
            self._save_log,
            on_toggle=lambda _expanded: self._schedule_geometry_floor_update(),
        )
        self.log_drawer.grid(row=3, column=0, sticky="ew", pady=(4, 0))
        self.save_log_button = self.log_drawer.save_log_button
        self.log = self.log_drawer.text

        self._set_action_buttons_enabled(False)
        self._schedule_after(10, self._build_local_basics)

    def _build_local_actions(self, bar: WrappingButtonBar) -> None:
        self.local_action_buttons: list[ttk.Button] = []
        specs = [
            ("Preview", self._estimate, True, "Estimate files, part counts, size, and heuristic tokens without writing files."),
            ("Split Now", self._split, True, "Scan and generate source parts. Preserves unrelated or modified folders."),
            ("Verify...", self._verify, False, "Verify SHA-256 digests, metadata, and byte-exact reconstruction."),
            ("Join...", self._join, False, "Reconstruct a source file from its numbered parts."),
            ("Clean...", self._clean, False, "Preview and clean only verified Riri-owned output directories."),
            ("Open Output", self._open_generated_folder, False, "Open the generated result folder from the last Split Now."),
            ("Cancel", self._cancel_active_operation, False, "Cancel the active operation."),
        ]
        for label, cb, primary, tip in specs:
            btn = ttk.Button(
                bar, text=label, command=cb,
                style="Primary.TButton" if primary else "TButton",
            )
            bar.add_button(btn)
            self.local_action_buttons.append(btn)
            if label == "Open Output":
                self.open_generated_button = btn
                btn.configure(state="disabled")
            elif label == "Cancel":
                self.cancel_button = btn
                btn.configure(state="disabled")
            self._tip(btn, tip)

    def _build_ci_actions(self, bar: WrappingButtonBar) -> None:
        self.ci_preview_btn = bar.add_button(
            ttk.Button(bar, text="Preview Slices", command=self._ci_preview_slices)
        )
        self.ci_primary_btn = bar.add_button(
            ttk.Button(bar, text="Install Workflow (.yml)", style="Primary.TButton", command=self._ci_primary_clicked)
        )
        self.ci_secondary_trigger_btn = bar.add_button(
            ttk.Button(bar, text="Pause Auto-Sync", command=self._ci_secondary_trigger_clicked)
        )
        self.ci_uninstall_btn = bar.add_button(
            ttk.Button(bar, text="Uninstall...", command=self._ci_uninstall)
        )
        self.ci_clean_legacy_btn = bar.add_button(
            ttk.Button(bar, text="Clean Legacy Local Slices", command=self._ci_clean_legacy)
        )
        self.ci_cancel_button = bar.add_button(
            ttk.Button(bar, text="Cancel", command=self._cancel_active_operation, state="disabled")
        )
        self._tip(self.ci_preview_btn, "Run read-only CI inventory preview (--dry-run) using CI settings only.")
        self._tip(self.ci_primary_btn, "Preview diff and apply the reviewed workflow update locally.")
        self._tip(self.ci_secondary_trigger_btn, "Pause or resume automatic triggers while keeping manual dispatch.")
        self._tip(self.ci_uninstall_btn, "Verify remote mirror teardown first, then move caller workflow to Recycle Bin.")
        self._tip(self.ci_clean_legacy_btn, "Verify ownership and move legacy local handoff directories to Recycle Bin.")

    def _set_action_buttons_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        for btn in getattr(self, "local_action_buttons", []):
            if btn not in {self.open_generated_button, self.cancel_button}:
                try:
                    btn.configure(state=state)
                except tk.TclError:
                    pass

    def _build_local_basics(self) -> None:
        if not self._startup_root_exists():
            return
        self.startup_placeholder.destroy()
        self._build_profiles(self.local_workspace)
        self._build_paths(self.local_workspace)
        self._schedule_after(10, self._build_local_settings_and_preview)

    def _build_local_settings_and_preview(self) -> None:
        if not self._startup_root_exists():
            return
        self._build_local_settings(self.local_workspace)
        self._build_local_preview_strip(self.local_workspace)
        self._install_local_traces()
        self.local_scroll.bind_wheel_scope()

        self.store = load_store(preserve_legacy_repo=True)
        self.profile_store_writable = self.store.get("_store_writable", True) is True
        self.profile_store_error = str(self.store.get("_store_error", ""))
        self.profiles = self.store["profiles"]
        self._slot_raw_repo = [extract_raw_repo_fields(slot) for slot in self.profiles]
        self.active_profile = self.store["active_profile"]
        self.profile_ready = True
        self._load_profile(self.active_profile)
        self._schedule_after(10, self._build_ci_and_finish_startup)

    def _build_ci_and_finish_startup(self) -> None:
        if not self._startup_root_exists():
            return
        self._build_ci_workspace(self.ci_workspace)
        self.ci_scroll.bind_wheel_scope()
        self._set_action_buttons_enabled(True)
        self._apply_widget_states()
        self._apply_responsive_window_geometry(initial=True)
        if not self.profile_store_writable:
            self.status.set("Profile store protected; changes will not be saved.")
            self.local_notice.set("warning", self.profile_store_error)
            self._log(f"[WARN] {self.profile_store_error}")
        else:
            self.status.set("Ready. Choose a project profile or switch to GitHub CI Mirror.")
        if self.startup_started is not None:
            elapsed = max(0.0, time.perf_counter() - self.startup_started)
            self._log(f"[STARTUP] Workspace ready {elapsed:.2f}s after bootstrap entry; the initial window was shown first.")
        self._drop_after_id = self._schedule_after(250, self._initialize_drop_target)
        if self.startup_paths:
            self._schedule_after(250, self._handle_drop, self.startup_paths)
        self._drain_after_id = self._schedule_after(100, self._drain_messages)
        self.startup_complete = True

    def _apply_responsive_window_geometry(self, *, initial: bool = False) -> None:
        """Apply DPI-aware initial geometry and idempotent minsize floor clamped to work area."""
        try:
            if initial:
                from .bootstrap import apply_windows_tk_scaling, windows_dpi_and_work_area

                self._ui_scale = apply_windows_tk_scaling(self.root)
                _, self._work_area = windows_dpi_and_work_area(self.root)
            scale = self._ui_scale
            work_area = self._work_area
            self.root.update_idletasks()
            req_w = max(1, int(self.root.winfo_reqwidth()))
            req_h = max(1, int(self.root.winfo_reqheight()))
            min_w = max(req_w, int(round(780 * scale)))
            min_h = max(req_h, int(round(540 * scale)))
            init_w = max(min_w, int(round(920 * scale)))
            init_h = max(min_h, int(round(680 * scale)))
            if work_area is not None:
                max_w = max(320, work_area[0] - 40)
                max_h = max(280, work_area[1] - 40)
                min_w = min(min_w, max_w)
                min_h = min(min_h, max_h)
                init_w = min(init_w, max_w)
                init_h = min(init_h, max_h)
            floor = (min_w, min_h)
            if floor != self._last_minsize:
                self._last_minsize = floor
                self.root.minsize(min_w, min_h)
            if initial:
                self.root.geometry(f"{init_w}x{init_h}")
                self.root.update_idletasks()
                for attr in (
                    "local_actions_bar",
                    "ci_actions_bar",
                    "profile_preset_bar",
                    "ci_settings_bar",
                    "ci_util_bar",
                    "ci_secret_bar",
                ):
                    bar = getattr(self, attr, None)
                    if bar is not None:
                        bar.relayout()
        except Exception:
            pass

    def _initialize_drop_target(self) -> None:
        try:
            if not self._startup_root_exists():
                return
            self.drop_target = WindowsFileDropTarget(self.root, self._handle_drop)
            if sys.platform == "win32" and not self.drop_target.enabled:
                self._log(f"[WARN] Explorer drag-and-drop could not be enabled: {self.drop_target.error}")
        except tk.TclError:
            return

    def _build_profiles(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="Projects", padding=5)
        box.grid(row=0, column=0, sticky="ew", pady=(0, 5))
        box.columnconfigure(0, weight=1)

        preset_row = WrappingButtonBar(box)
        preset_row.grid(row=0, column=0, sticky="ew")
        self.profile_preset_bar = preset_row
        for index in range(PROFILE_COUNT):
            button = ttk.Button(
                preset_row,
                text=f"{index + 1} · Project {index + 1}",
                command=lambda slot=index: self._switch_profile(slot),
                style="Profile.TButton",
            )
            preset_row.add_button(button)
            self.profile_buttons.append(button)
            self._tip(button, f"Switch to Project Profile {index + 1}.")
        preset_row.relayout()

        name_row = ttk.Frame(box)
        name_row.grid(row=1, column=0, sticky="ew", pady=(5, 0))
        ttk.Label(name_row, text="Profile name").pack(side="left", padx=(0, 6))
        self.profile_name_entry = ttk.Entry(name_row, textvariable=self.profile_name, width=22)
        self.profile_name_entry.pack(side="left")
        self.profile_save_button = ttk.Button(
            name_row, text="Save", command=self._save_profile, style="Primary.TButton",
        )
        self.profile_save_button.pack(side="left", padx=(6, 0))
        self._tip(self.profile_save_button, "Save current Local Split settings to the active profile slot.")

        self.default_preset_button = ttk.Button(
            name_row,
            text="Reset to Defaults",
            command=self._apply_default_preset,
            style="TButton",
        )
        self.default_preset_button.pack(side="right")
        self._tip(
            self.default_preset_button,
            "Apply Riri's built-in defaults for this session without modifying saved profiles until you click Save.",
        )

    def _build_paths(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="Source & Output", padding=5)
        box.grid(row=1, column=0, sticky="ew", pady=(0, 5))
        box.columnconfigure(1, weight=1)

        src_head = ttk.Frame(box)
        src_head.grid(row=0, column=0, sticky="w", padx=(0, 6), pady=2)
        ttk.Label(src_head, text="Source").pack(side="left")
        self.source_lamp = tk.Canvas(src_head, width=12, height=12, highlightthickness=0, bd=0)
        self.source_lamp.pack(side="left", padx=(6, 3))
        self.source_lamp_dot = self.source_lamp.create_oval(2, 2, 10, 10, fill="#8A8F98", outline="")
        self.source_mode = tk.StringVar(value="NO SOURCE")
        ttk.Label(src_head, textvariable=self.source_mode, font=("Segoe UI", 8, "bold")).pack(side="left")

        self.source_entry = ttk.Entry(box, textvariable=self.source)
        self.source_entry.grid(row=0, column=1, sticky="ew", pady=2)
        self.source_entry.bind("<FocusOut>", lambda _e: self._normalize_path_field(self.source))
        self.source_browse_button = ttk.Button(box, text="File...", command=self._browse_file)
        self.source_browse_button.grid(row=0, column=2, padx=(6, 0), pady=2)
        self.source_folder_browse_button = ttk.Button(box, text="Folder...", command=self._browse_folder)
        self.source_folder_browse_button.grid(row=0, column=3, padx=(4, 0), pady=2)

        folder_row = ttk.Frame(box)
        folder_row.grid(row=1, column=1, columnspan=3, sticky="ew", pady=2)
        self.include_subfolders_check = ttk.Checkbutton(
            folder_row, text="Subfolders", variable=self.include_subfolders,
            command=self._source_options_changed,
        )
        self.include_subfolders_check.pack(side="left", padx=(0, 10))
        self.filter_extensions_check = ttk.Checkbutton(
            folder_row, text="Filter extensions", variable=self.filter_extensions,
            command=self._source_options_changed,
        )
        self.filter_extensions_check.pack(side="left", padx=(0, 6))
        ttk.Label(folder_row, textvariable=self.extensions_summary, foreground="#555555").pack(side="left", padx=(0, 6))
        self.extensions_edit_button = ttk.Button(
            folder_row, text="Edit...", command=self._edit_extensions,
        )
        self.extensions_edit_button.pack(side="left")

        ttk.Label(box, text="Output").grid(row=2, column=0, sticky="w", padx=(0, 6), pady=2)
        self.output_entry = ttk.Entry(box, textvariable=self.output)
        self.output_entry.grid(row=2, column=1, sticky="ew", pady=2)
        self.output_entry.bind("<FocusOut>", lambda _e: self._normalize_path_field(self.output))
        self.output_browse = ttk.Button(box, text="Browse...", command=self._browse_output)
        self.output_browse.grid(row=2, column=2, padx=(6, 0), pady=2)
        self.output_open_button = ttk.Button(box, text="Open", command=self._open_output_folder)
        self.output_open_button.grid(row=2, column=3, padx=(4, 0), pady=2)

        sub_row = ttk.Frame(box)
        sub_row.grid(row=3, column=1, columnspan=3, sticky="ew", pady=(2, 0))
        self.output_subfolder_check = ttk.Checkbutton(
            sub_row, text="Use subfolder", variable=self.output_subfolder_enabled,
            command=self._apply_widget_states,
        )
        self.output_subfolder_check.pack(side="left", padx=(0, 6))
        self.output_subfolder_entry = ttk.Entry(sub_row, textvariable=self.output_subfolder, width=16)
        self.output_subfolder_entry.pack(side="left")

        self.git_hint_notice = InlineNotice(parent, dismissible=False)
        self.git_hint_notice.grid(row=2, column=0, sticky="ew", pady=(0, 4))
        self.local_notice = InlineNotice(parent, dismissible=True)
        self.local_notice.grid(row=3, column=0, sticky="ew", pady=(0, 4))

    def _build_local_settings(self, parent: ttk.Frame) -> None:
        grid = ttk.Frame(parent)
        grid.grid(row=4, column=0, sticky="ew", pady=(0, 5))
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)

        budgets = ttk.LabelFrame(grid, text="Budgets", padding=5)
        budgets.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
        budgets.columnconfigure(1, weight=1)

        strat_row = ttk.Frame(budgets)
        strat_row.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))
        ttk.Radiobutton(
            strat_row, text="Maximum budgets", variable=self.strategy,
            value="max_budget", command=self._update_strategy,
        ).pack(side="left", padx=(0, 8))
        ttk.Radiobutton(
            strat_row, text="Exact parts", variable=self.strategy,
            value="exact_parts", command=self._update_strategy,
        ).pack(side="left", padx=(0, 6))
        self.parts_label = ttk.Label(strat_row, text="Parts:")
        self.parts_label.pack(side="left", padx=(0, 4))
        self.parts_entry = ttk.Entry(strat_row, textvariable=self.target_parts, width=5)
        self.parts_entry.pack(side="left")

        budget_fields = (
            ("Max lines / part", self.max_lines, "Normal physical-line target per part (+10% structural allowance in Maximum budgets mode)."),
            ("Max size / part (KiB)", self.max_bytes_kb, "Hard maximum encoded bytes per part in KiB (1 KiB = 1,024 bytes)."),
            ("Max est. tokens", self.max_tokens, "Heuristic token ceiling per part."),
            ("Split threshold (lines)", self.threshold_lines, "Minimum line count before splitting."),
            ("Split threshold (KiB)", self.threshold_bytes_kb, "Minimum source file size in KiB before splitting."),
            ("Context lines", self.context_lines, "Neighboring source lines in optional Extended AI context sidecars."),
        )
        for row_idx, (label, var, tip) in enumerate(budget_fields, start=1):
            lbl = ttk.Label(budgets, text=label)
            lbl.grid(row=row_idx, column=0, sticky="w", padx=(0, 8), pady=2)
            ent = ttk.Entry(budgets, textvariable=var, width=10)
            ent.grid(row=row_idx, column=1, sticky="w", pady=2)
            self._tip(lbl, tip)
            self._tip(ent, tip)

        safety = ttk.LabelFrame(grid, text="Scan & Safety", padding=5)
        safety.grid(row=0, column=1, sticky="nsew", padx=(4, 0))
        safety.columnconfigure(1, weight=1)

        ttk.Label(safety, text="Encoding").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=2)
        self.encoding_combo = ttk.Combobox(
            safety, textvariable=self.encoding, values=DEFAULT_ENCODINGS, state="readonly", width=18,
        )
        self.encoding_combo.grid(row=0, column=1, sticky="w", pady=2)

        ttk.Label(safety, text="Ignore patterns").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=2)
        self.ignore_entry = ttk.Entry(safety, textvariable=self.ignore_patterns, width=22)
        self.ignore_entry.grid(row=1, column=1, sticky="ew", pady=2)

        ttk.Label(safety, text="Max file size (MiB; 0 = off)").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=2)
        self.max_file_entry = ttk.Entry(safety, textvariable=self.max_file_mb, width=10)
        self.max_file_entry.grid(row=2, column=1, sticky="w", pady=2)

        self.include_sensitive_check = ttk.Checkbutton(
            safety, text="Include sensitive filenames (may copy secrets)", variable=self.include_sensitive,
        )
        self.include_sensitive_check.grid(row=3, column=0, columnspan=2, sticky="w", pady=2)
        self.force_check = ttk.Checkbutton(
            safety, text="Force refresh existing Riri output", variable=self.force,
        )
        self.force_check.grid(row=4, column=0, columnspan=2, sticky="w", pady=2)
        self.extended_context_check = ttk.Checkbutton(
            safety, text="Extended AI context (2_README_AI.md + sidecars)", variable=self.extended_context,
        )
        self.extended_context_check.grid(row=5, column=0, columnspan=2, sticky="w", pady=2)
        self.group_parts_check = ttk.Checkbutton(
            safety, text="Group multi-file results in subpart/", variable=self.group_multi_file_parts,
        )
        self.group_parts_check.grid(row=6, column=0, columnspan=2, sticky="w", pady=2)
        self.create_gitignore_check = ttk.Checkbutton(
            safety, text="Create optional .gitignore", variable=self.create_gitignore,
        )
        self.create_gitignore_check.grid(row=7, column=0, columnspan=2, sticky="w", pady=2)
        self.clean_to_recycle_bin_check = ttk.Checkbutton(
            safety, text="Move Clean Output to Recycle Bin instead of deleting permanently",
            variable=self.clean_to_recycle_bin,
        )
        self.clean_to_recycle_bin_check.grid(row=8, column=0, columnspan=2, sticky="w", pady=2)

    def _build_local_preview_strip(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="Preview", padding=5)
        box.grid(row=5, column=0, sticky="ew")
        box.columnconfigure(0, weight=1)
        self.local_preview_box = box

        metric_row = ttk.Frame(box)
        metric_row.grid(row=0, column=0, sticky="ew")
        items = (
            ("files", "Files"),
            ("split", "To split"),
            ("parts", "Parts (min–max)"),
            ("tokens", "Tokens (est.)"),
            ("output", "Output (est.)"),
            ("time", "Time (est.)"),
        )
        for col, (key, title) in enumerate(items):
            metric_row.columnconfigure(col, weight=1)
            cell = ttk.Frame(metric_row)
            cell.grid(row=0, column=col, sticky="ew", padx=3)
            ttk.Label(cell, text=title).pack(anchor="w")
            ttk.Label(cell, textvariable=self.metrics[key], style="Metric.TLabel").pack(anchor="w")

        self.estimate_note_label = ttk.Label(
            box, textvariable=self.estimate_note, foreground="#555555", wraplength=700, justify="left", anchor="w",
        )
        self.estimate_note_label.grid(row=1, column=0, sticky="ew", pady=(4, 4))
        _bind_coalesced_wraplength(box, self.estimate_note_label, min_wrap=260, pad=24)

        table = ttk.Frame(box)
        table.grid(row=2, column=0, sticky="nsew")
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        columns = ("status", "lines", "bytes", "tokens", "limit", "confidence")
        self.estimate_tree = ttk.Treeview(table, columns=columns, show="tree headings", height=4)
        self.estimate_tree.heading("#0", text="Source / predicted part")
        self.estimate_tree.column("#0", width=180, minwidth=120, stretch=True)
        for key, (heading, width) in {
            "status": ("State", 82),
            "lines": ("Lines", 56),
            "bytes": ("Size", 68),
            "tokens": ("Tokens", 68),
            "limit": ("Budget/driver", 132),
            "confidence": ("Basis", 68),
        }.items():
            self.estimate_tree.heading(key, text=heading)
            self.estimate_tree.column(key, width=width, minwidth=max(45, width - 14), stretch=False)
        yscroll = ttk.Scrollbar(table, orient="vertical", command=self.estimate_tree.yview)
        xscroll = ttk.Scrollbar(table, orient="horizontal", command=self.estimate_tree.xview)
        self.estimate_tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.estimate_tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        self.estimate_tree.tag_configure("file", font=("Segoe UI", 9, "bold"))
        self.estimate_tree.tag_configure("part", foreground="#555555")
        self.estimate_tree.tag_configure("infeasible", foreground="#B3261E")
        self.estimate_tree.tag_configure("kept", foreground="#666666")

    def _build_ci_workspace(self, parent: ttk.Frame) -> None:
        # 1. Repository Header
        header = ttk.LabelFrame(parent, text="Repository", padding=5)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 5))
        header.columnconfigure(1, weight=1)

        ttk.Label(header, text="Folder").grid(row=0, column=0, sticky="w", padx=(0, 6), pady=2)
        self.ci_repo_entry = ttk.Entry(header, textvariable=self.ci_repo_path)
        self.ci_repo_entry.grid(row=0, column=1, sticky="ew", pady=2)
        self.ci_repo_browse_btn = ttk.Button(header, text="Browse...", command=self._ci_browse_repo)
        self.ci_repo_browse_btn.grid(row=0, column=2, padx=(6, 0), pady=2)
        self.ci_refresh_btn = ttk.Button(header, text="Refresh", command=self._ci_refresh_clicked)
        self.ci_refresh_btn.grid(row=0, column=3, padx=(4, 0), pady=2)

        ttk.Label(header, text="Recent").grid(row=1, column=0, sticky="w", padx=(0, 6), pady=2)
        self.ci_mru_combo = ttk.Combobox(header, textvariable=self.ci_mru_choice, state="readonly")
        self.ci_mru_combo.grid(row=1, column=1, columnspan=3, sticky="ew", pady=2)
        self.ci_mru_combo.bind("<<ComboboxSelected>>", self._ci_mru_selected, add="+")

        self.ci_notice = InlineNotice(parent, dismissible=True)
        self.ci_notice.grid(row=1, column=0, sticky="ew", pady=(0, 4))
        self.ci_partial_write_notice = InlineNotice(parent, dismissible=True)
        self.ci_partial_write_notice.grid(row=2, column=0, sticky="ew", pady=(0, 4))

        # 2. Orthogonal Status Card
        status_box = ttk.LabelFrame(parent, text="CI Mirror Status", padding=5)
        self.ci_status_box = status_box
        status_box.grid(row=3, column=0, sticky="ew", pady=(0, 5))
        status_box.columnconfigure(1, weight=1)
        status_box.columnconfigure(3, weight=1)

        self._ci_status_labels: list[ttk.Label] = []
        rows = (
            ("GitHub repo", self.ci_slug_var, "Edit state", self.ci_sync_badge),
            ("Default branch", self.ci_branch_var, "Git sync", self.ci_git_sync_var),
            ("Workflow (.yml)", self.ci_workflow_var, "Pinned SHA", self.ci_pin_var),
            ("PR mirrors", self.ci_pr_status_var, "Remote mirrors", self.ci_mirrors_var),
            (".gitignore", self.ci_gitignore_var, "Legacy slices", self.ci_legacy_var),
        )
        for r_idx, (l1, v1, l2, v2) in enumerate(rows):
            ttk.Label(status_box, text=l1, foreground="#555555").grid(row=r_idx, column=0, sticky="nw", padx=(0, 6), pady=2)
            lbl1 = ttk.Label(status_box, textvariable=v1, wraplength=280, justify="left")
            lbl1.grid(row=r_idx, column=1, sticky="ew", padx=(0, 12), pady=2)
            ttk.Label(status_box, text=l2, foreground="#555555").grid(row=r_idx, column=2, sticky="nw", padx=(0, 6), pady=2)
            lbl2 = ttk.Label(status_box, textvariable=v2, wraplength=280, justify="left")
            lbl2.grid(row=r_idx, column=3, sticky="ew", pady=2)
            self._ci_status_labels.extend([lbl1, lbl2])

        self.ci_explicit_branch_row = ttk.Frame(status_box)
        self.ci_explicit_branch_row.grid(row=len(rows), column=0, columnspan=4, sticky="ew", pady=(4, 0))
        ttk.Label(
            self.ci_explicit_branch_row,
            text="Remote default branch unknown — enter explicitly:",
            foreground="#8A5300",
        ).pack(side="left", padx=(0, 6))
        self.ci_explicit_branch_entry = ttk.Entry(
            self.ci_explicit_branch_row, textvariable=self.ci_explicit_branch, width=22,
        )
        self.ci_explicit_branch_entry.pack(side="left")
        self.ci_explicit_branch_row.grid_remove()
        for status_label in self._ci_status_labels:
            _bind_coalesced_wraplength(
                status_label, status_label, min_wrap=80, pad=0, min_width=1,
            )

        # 3. Workflow Settings
        cfg = ttk.LabelFrame(parent, text="Workflow Settings (.github/workflows/riri-ai-slices.yml)", padding=5)
        cfg.grid(row=4, column=0, sticky="ew", pady=(0, 5))
        cfg.columnconfigure(1, weight=1)

        row0 = WrappingButtonBar(cfg)
        self.ci_settings_bar = row0
        row0.grid(row=0, column=0, columnspan=2, sticky="ew", pady=2)
        banner_pair = ttk.Frame(row0)
        ttk.Label(banner_pair, text="Doc banner").pack(side="left", padx=(0, 6))
        self.ci_doc_banner_combo = ttk.Combobox(
            banner_pair, textvariable=self.ci_doc_banner, values=("both", "readme", "agents", "off"),
            state="readonly", width=10,
        )
        self.ci_doc_banner_combo.pack(side="left")
        row0.add_button(banner_pair)
        self.ci_pr_mirrors_check = ttk.Checkbutton(
            row0,
            text="PR mirror branches (pr<N>-ai-slices, auto-delete on close)",
            variable=self.ci_pr_mirrors,
        )
        row0.add_button(self.ci_pr_mirrors_check)
        row0.relayout()

        self.ci_pin_upgrade_check = ttk.Checkbutton(
            cfg,
            text="Upgrade workflow pin to v4.0.74",
            variable=self.ci_update_pin,
        )
        self.ci_pin_upgrade_check.grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 2))
        self.ci_pin_upgrade_check.grid_remove()

        ttk.Label(cfg, text="Ignore folders").grid(row=2, column=0, sticky="nw", padx=(0, 8), pady=2)
        ignore_box = ttk.Frame(cfg)
        ignore_box.grid(row=2, column=1, sticky="ew", pady=2)
        ignore_box.columnconfigure(0, weight=1)
        self.ci_ignore_widget = tk.Text(ignore_box, height=3, width=36, font=("Consolas", 9), undo=True)
        self.ci_ignore_widget.insert("1.0", "docs\nbackups")
        self.ci_ignore_widget.grid(row=0, column=0, sticky="ew")
        self.ci_ignore_widget.bind("<KeyRelease>", self._on_ci_config_changed, add="+")
        self.ci_ignore_widget.bind("<FocusOut>", self._on_ci_config_changed, add="+")
        ignore_hint = ttk.Label(
            ignore_box,
            text="One pattern per line (no commas). Clear all lines for no exclusions; tests/ stays included unless listed.",
            foreground="#555555",
            wraplength=560,
            justify="left",
        )
        ignore_hint.grid(row=1, column=0, sticky="ew", pady=(2, 0))
        _bind_coalesced_wraplength(ignore_box, ignore_hint, min_wrap=220, pad=12)

        # Collapsible Slice Budgets
        budget_toggle_row = ttk.Frame(cfg)
        budget_toggle_row.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(4, 2))
        self.ci_budgets_toggle_btn = ttk.Button(
            budget_toggle_row,
            text="Show Slice Budgets (Omitted when default)",
            command=self._toggle_ci_budgets,
        )
        self.ci_budgets_toggle_btn.pack(side="left")

        self.ci_budgets_frame = ttk.Frame(cfg, padding=(4, 4))
        self.ci_budgets_frame.grid(row=4, column=0, columnspan=2, sticky="ew")
        self.ci_budgets_frame.columnconfigure(1, weight=1)
        self.ci_budgets_frame.columnconfigure(3, weight=1)
        ci_budget_specs = (
            ("Max lines", self.ci_max_lines, 0, 0),
            ("Max bytes (bytes)", self.ci_max_bytes, 0, 2),
            ("Max est. tokens", self.ci_max_tokens, 1, 0),
            ("Threshold lines", self.ci_threshold_lines, 1, 2),
            ("Threshold bytes (bytes)", self.ci_threshold_bytes, 2, 0),
            ("Max file size (MiB)", self.ci_max_file_mb, 2, 2),
        )
        for label, var, r, c in ci_budget_specs:
            ttk.Label(self.ci_budgets_frame, text=label).grid(row=r, column=c, sticky="w", padx=(0, 6), pady=2)
            ttk.Entry(self.ci_budgets_frame, textvariable=var, width=12).grid(
                row=r, column=c + 1, sticky="w", padx=(0, 12), pady=2,
            )
        self.ci_budgets_frame.grid_remove()

        util_row = WrappingButtonBar(cfg)
        util_row.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        self.ci_util_bar = util_row
        self.ci_preview_yaml_btn = util_row.add_button(
            ttk.Button(util_row, text="Preview YAML", command=self._ci_preview_yaml)
        )
        self.ci_copy_cli_btn = util_row.add_button(
            ttk.Button(util_row, text="Copy CLI --repo-mode Command", command=self._ci_copy_cli_command)
        )
        self.ci_copy_prompt_btn = util_row.add_button(
            ttk.Button(util_row, text="Copy AI Prompt (ai-slices)", command=self._ci_copy_ai_prompt)
        )
        self.ci_copy_map_btn = util_row.add_button(
            ttk.Button(util_row, text="Copy 00_MAP.md URL", command=self._ci_copy_map_url)
        )
        util_row.relayout()

        # 4. Secret Warnings + Inline CI Preview + Post-Write Guidance
        self.ci_secret_frame = tk.Frame(parent, bd=1, relief="solid", background="#FFF7E0", padx=8, pady=6)
        self.ci_secret_frame.grid(row=5, column=0, sticky="ew", pady=(0, 5))
        self.ci_secret_frame.columnconfigure(0, weight=1)
        self.ci_secret_label = tk.Label(
            self.ci_secret_frame, text="", background="#FFF7E0", foreground="#9D1C1C",
            justify="left", anchor="w", wraplength=640, font=("Segoe UI", 9, "bold"),
        )
        self.ci_secret_label.grid(row=0, column=0, sticky="ew")
        _bind_coalesced_wraplength(self.ci_secret_frame, self.ci_secret_label, min_wrap=220, pad=24)
        secret_ctl = WrappingButtonBar(self.ci_secret_frame)
        self.ci_secret_bar = secret_ctl
        secret_ctl.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        self.ci_show_secrets_btn = secret_ctl.add_button(
            ttk.Button(secret_ctl, text="Show paths", command=self._ci_show_secret_paths)
        )
        self.ci_secret_ack_check = secret_ctl.add_button(
            ttk.Checkbutton(
                secret_ctl,
                text="I reviewed the flagged paths and confirm no secrets will be published",
                variable=self.ci_secret_ack,
                command=self._ci_secret_ack_toggled,
            )
        )
        secret_ctl.relayout()
        self.ci_secret_frame.grid_remove()

        self.ci_preview_box = ttk.LabelFrame(parent, text="CI Slices Preview (Read-Only Dry Run)", padding=5)
        self.ci_preview_box.grid(row=6, column=0, sticky="ew", pady=(0, 5))
        self.ci_preview_box.columnconfigure(0, weight=1)
        p_metrics = ttk.Frame(self.ci_preview_box)
        p_metrics.grid(row=0, column=0, sticky="ew")
        for col, (key, title) in enumerate((
            ("selected", "Selected files"),
            ("split", "Files requiring splits"),
            ("parts", "Approx. parts"),
            ("tokens", "Est. heuristic tokens"),
        )):
            p_metrics.columnconfigure(col, weight=1)
            c = ttk.Frame(p_metrics)
            c.grid(row=0, column=col, sticky="ew", padx=3)
            ttk.Label(c, text=title).pack(anchor="w")
            ttk.Label(c, textvariable=self.ci_preview_metrics[key], style="Metric.TLabel").pack(anchor="w")
        self.ci_preview_note_label = ttk.Label(
            self.ci_preview_box, textvariable=self.ci_preview_note, foreground="#555555",
            wraplength=680, justify="left",
        )
        self.ci_preview_note_label.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        _bind_coalesced_wraplength(self.ci_preview_box, self.ci_preview_note_label, min_wrap=240, pad=24)
        self.ci_preview_box.grid_remove()

        self.ci_post_write_box = ttk.LabelFrame(parent, text="Next Steps (User-Controlled Git)", padding=5)
        self.ci_post_write_box.grid(row=7, column=0, sticky="ew", pady=(0, 4))
        self.ci_post_write_box.columnconfigure(0, weight=1)
        self.ci_post_write_text = tk.StringVar(value="")
        ttk.Label(
            self.ci_post_write_box,
            text="Saved locally only. Stage, commit, and push when ready:",
            foreground="#1F4E79",
        ).grid(row=0, column=0, sticky="w")
        self.ci_post_write_cmd_label = ttk.Label(
            self.ci_post_write_box, textvariable=self.ci_post_write_text,
            font=("Consolas", 9), wraplength=660, justify="left",
        )
        self.ci_post_write_cmd_label.grid(row=1, column=0, sticky="ew", pady=3)
        _bind_coalesced_wraplength(self.ci_post_write_box, self.ci_post_write_cmd_label, min_wrap=240, pad=24)
        pw_btns = ttk.Frame(self.ci_post_write_box)
        pw_btns.grid(row=2, column=0, sticky="w")
        self.ci_copy_git_btn = ttk.Button(pw_btns, text="Copy Git Command", command=self._ci_copy_post_write_git)
        self.ci_copy_git_btn.pack(side="left", padx=(0, 6))
        self.ci_open_actions_btn = ttk.Button(
            pw_btns, text="Open GitHub Actions", command=self._ci_open_actions_current,
        )
        self.ci_open_actions_btn.pack(side="left")
        self.ci_post_write_box.grid_remove()

        self._install_ci_traces()
        self._load_recent_repos_async()

    def _install_local_traces(self) -> None:
        for var in (
            self.profile_name, self.output_subfolder, self.output_subfolder_enabled,
            self.include_subfolders, self.filter_extensions, self.extended_context,
            self.group_multi_file_parts, self.create_gitignore, self.clean_to_recycle_bin,
            self.strategy, self.target_parts, self.max_lines, self.max_bytes_kb,
            self.max_tokens, self.threshold_lines, self.threshold_bytes_kb,
            self.context_lines, self.max_file_mb, self.encoding, self.extensions,
            self.ignore_patterns, self.include_sensitive, self.force,
        ):
            var.trace_add("write", self._on_local_var_edited)
        self.source.trace_add("write", self._source_changed)
        self.output.trace_add("write", self._output_changed)

    def _install_ci_traces(self) -> None:
        self.ci_repo_path.trace_add("write", self._on_ci_repo_path_edited)
        for var in (
            self.ci_explicit_branch, self.ci_doc_banner, self.ci_pr_mirrors,
            self.ci_update_pin, self.ci_max_lines, self.ci_max_bytes,
            self.ci_max_tokens, self.ci_threshold_lines, self.ci_threshold_bytes,
            self.ci_max_file_mb,
        ):
            var.trace_add("write", self._on_ci_config_changed)

    def _clear_ci_status_card(self, badge: str = "Not inspected") -> None:
        for var in (
            self.ci_slug_var, self.ci_branch_var, self.ci_workflow_var,
            self.ci_git_sync_var, self.ci_pin_var, self.ci_pr_status_var,
            self.ci_mirrors_var, self.ci_gitignore_var, self.ci_legacy_var,
        ):
            var.set("—")
        self.ci_sync_badge.set(badge)
        if hasattr(self, "ci_explicit_branch_row"):
            self.ci_explicit_branch_row.grid_remove()

    def _on_ci_repo_path_edited(self, *_args: Any) -> None:
        if self._ci_suppress_dirty or self._closing:
            return
        if self._ci_cancel_event is not None and not self._ci_mutation_active:
            self._ci_cancel_event.set()
        if self._uninstall_refresh_cancel is not None:
            self._uninstall_refresh_cancel.set()
        self._ci_generation += 1
        self._ci_repo = None
        self._invalidate_ci_preview_and_secret_ack(preserve_warning=True)
        if hasattr(self, "ci_partial_write_notice"):
            self.ci_partial_write_notice.clear()
        if hasattr(self, "ci_post_write_box"):
            self.ci_post_write_box.grid_remove()
        self._clear_ci_status_card("Not inspected — click Refresh")
        self._refresh_ci_capabilities()

    def _on_local_var_edited(self, *_args: Any) -> None:
        if self.loading_profile or self.updating_output or not self.profile_ready or self.busy:
            return
        self.local_profile_dirty = True

    def _switch_workspace(self, workspace: str) -> None:
        if self.busy or self._ci_mutation_active or workspace == self.active_workspace:
            return
        self.active_workspace = workspace
        if workspace == "local":
            self.ci_scroll.grid_remove()
            self.local_scroll.grid()
            self.ci_actions_bar.grid_remove()
            self.local_actions_bar.grid()
            self.local_ws_button.configure(style="SegmentActive.TButton")
            self.ci_ws_button.configure(style="Segment.TButton")
            self.local_actions_bar.relayout()
            self.local_scroll.bind_wheel_scope()
        else:
            self.local_scroll.grid_remove()
            self.ci_scroll.grid()
            self.local_actions_bar.grid_remove()
            self.ci_actions_bar.grid()
            self.local_ws_button.configure(style="Segment.TButton")
            self.ci_ws_button.configure(style="SegmentActive.TButton")
            self.ci_actions_bar.relayout()
            self.ci_scroll.bind_wheel_scope()
            if (
                not self.ci_repo_path.get().strip()
                and self._detected_git_root
            ):
                self.ci_repo_path.set(self._detected_git_root)
                self._ci_refresh_repository(Path(self._detected_git_root), remember=False)
            elif self._ci_repo is None and self.ci_repo_path.get().strip():
                self._ci_refresh_repository(Path(self.ci_repo_path.get().strip()), remember=False)
            self._refresh_ci_capabilities()
        self._schedule_geometry_floor_update()

    def _switch_to_ci_from_hint(self) -> None:
        if self.busy or self._ci_mutation_active:
            return
        if self._detected_git_root:
            self.ci_repo_path.set(self._detected_git_root)
            self._switch_workspace("ci")
            self._ci_refresh_repository(Path(self._detected_git_root), remember=True)
        else:
            self._switch_workspace("ci")

    # ------------------------------------------------------------------
    # Profile persistence (strictly isolated from CI and lossless on repo_*)
    # ------------------------------------------------------------------

    def _update_extensions_summary(self) -> None:
        items = [p.strip() for p in self.extensions.get().split(",") if p.strip()]
        if self._source_kind == "file":
            self.extensions_summary.set(f"{len(items)} configured (folder only)")
        elif not self.filter_extensions.get():
            self.extensions_summary.set(f"{len(items)} configured (disabled: all text)")
        else:
            self.extensions_summary.set(f"{len(items)} extensions")

    def _edit_extensions(self) -> None:
        if self.busy:
            return
        dialog = ExtensionsDialog(self.root, self.extensions.get())
        self.root.wait_window(dialog)
        if dialog.result is not None and dialog.result != self.extensions.get():
            self.extensions.set(dialog.result)
            self._update_extensions_summary()

    def _load_profile(self, index: int) -> None:
        self.loading_profile = True
        try:
            profile = self.profiles[index]
            self.active_profile = index
            self.profile_name.set(profile["name"])
            self.source.set(profile["source"])
            self.output.set(profile["output"])
            self.output_is_auto = bool(profile["output_is_auto"])
            self.output_subfolder.set(profile["output_subfolder"])
            self.output_subfolder_enabled.set(profile["output_subfolder_enabled"])
            self.include_subfolders.set(profile["include_subfolders"])
            self.filter_extensions.set(profile["filter_extensions"])
            self.extended_context.set(profile["extended_context"])
            self.group_multi_file_parts.set(profile["group_multi_file_parts"])
            self.create_gitignore.set(profile["create_gitignore"])
            self.clean_to_recycle_bin.set(profile.get("clean_to_recycle_bin") is not False)
            self.strategy.set(profile["strategy"])
            self.target_parts.set(str(profile["target_parts"]))
            self.max_lines.set(str(profile["max_lines"]))
            self.max_bytes_kb.set(str(profile["max_bytes_kb"]))
            self.max_tokens.set(str(profile["max_tokens"]))
            self.threshold_lines.set(str(profile["threshold_lines"]))
            self.threshold_bytes_kb.set(str(profile["threshold_bytes_kb"]))
            self.context_lines.set(str(profile["context_lines"]))
            self.max_file_mb.set(str(profile["max_file_mb"]))
            enc = str(profile["encoding"] or "auto")
            if hasattr(self, "encoding_combo"):
                values = list(DEFAULT_ENCODINGS)
                if enc not in values:
                    values.append(enc)
                self.encoding_combo.configure(values=tuple(values))
            self.encoding.set(enc)
            extension_text = str(profile.get("extensions", "")).strip() or DEFAULT_EXTENSIONS_TEXT
            self.extensions.set(extension_text)
            self.ignore_patterns.set(profile["ignore_patterns"])
            self.include_sensitive.set(profile["include_sensitive"])
            self.force.set(profile["force"])
            if self.source.get() and not self.output.get():
                self._update_default_output()
            elif self.output_is_auto and self.source.get():
                self._update_default_output()
        finally:
            self.loading_profile = False
        self.local_profile_dirty = False
        self._update_extensions_summary()
        self._update_strategy()
        self._update_profile_buttons()
        self._clear_metrics()
        self._update_source_indicator()
        self._apply_widget_states()
        self._maybe_show_legacy_repo_notice(index)

    def _maybe_show_legacy_repo_notice(self, index: int) -> None:
        if not hasattr(self, "local_notice"):
            return
        raw_repo = self._slot_raw_repo[index] if index < len(self._slot_raw_repo) else {}
        if raw_repo.get("repo_mode") is True and index not in self._legacy_repo_notice_shown:
            self._legacy_repo_notice_shown.add(index)
            self.local_notice.set(
                "info",
                "This profile has legacy Repository Mode settings. Local repository handoff generation has moved to the CLI "
                "(Copy CLI --repo-mode Command in GitHub CI Mirror); your legacy settings remain preserved.",
                action_text="Open GitHub CI Mirror",
                action_cmd=lambda: self._switch_workspace("ci"),
            )

    def _capture_profile(self) -> dict[str, Any]:
        raw_repo = (
            dict(self._slot_raw_repo[self.active_profile])
            if 0 <= self.active_profile < len(self._slot_raw_repo)
            else {}
        )
        captured: dict[str, Any] = {
            "name": self.profile_name.get().strip() or f"Project {self.active_profile + 1}",
            "source": normalize_path_text(self.source.get()),
            "output": normalize_path_text(self.output.get()),
            "output_is_auto": bool(self.output_is_auto),
            "output_subfolder": self.output_subfolder.get().strip(),
            "output_subfolder_enabled": bool(self.output_subfolder_enabled.get()),
            "include_subfolders": bool(self.include_subfolders.get()),
            "filter_extensions": bool(self.filter_extensions.get()),
            "extended_context": bool(self.extended_context.get()),
            "group_multi_file_parts": bool(self.group_multi_file_parts.get()),
            "create_gitignore": bool(self.create_gitignore.get()),
            "clean_to_recycle_bin": bool(self.clean_to_recycle_bin.get()),
            "strategy": self.strategy.get() or "max_budget",
            "target_parts": self.target_parts.get(),
            "max_lines": self.max_lines.get(),
            "max_bytes_kb": self.max_bytes_kb.get(),
            "max_tokens": self.max_tokens.get(),
            "threshold_lines": self.threshold_lines.get(),
            "threshold_bytes_kb": self.threshold_bytes_kb.get(),
            "context_lines": self.context_lines.get(),
            "max_file_mb": self.max_file_mb.get(),
            "encoding": self.encoding.get().strip() or "auto",
            "extensions": self.extensions.get().strip() or DEFAULT_EXTENSIONS_TEXT,
            "ignore_patterns": self.ignore_patterns.get().strip(),
            "include_sensitive": bool(self.include_sensitive.get()),
            "force": bool(self.force.get()),
        }
        captured.update(raw_repo)
        return captured

    def _update_profile_buttons(self) -> None:
        labels_changed = False
        for index, button in enumerate(self.profile_buttons):
            name = str(self.profiles[index].get("name", f"Project {index + 1}"))
            active = " *" if index == self.active_profile and not self.default_preset_active else ""
            text = f"{index + 1} · {name[:10]}{active}"
            style = (
                "ProfileActive.TButton"
                if (index == self.active_profile and not self.default_preset_active)
                else "Profile.TButton"
            )
            if str(button.cget("text")) != text or str(button.cget("style")) != style:
                labels_changed = True
            button.configure(text=text, style=style)
        if labels_changed and hasattr(self, "profile_preset_bar"):
            self.profile_preset_bar.relayout()

    def _save_profile(self) -> None:
        if getattr(self, "busy", False):
            return
        if not self.profile_store_writable:
            msg = self.profile_store_error + " Restore or repair the profile file before saving."
            if hasattr(self, "local_notice"):
                self.local_notice.set("error", msg)
            self.status.set("Profile store is protected.")
            return
        captured = self._capture_profile()
        updated_profiles = list(self.profiles)
        updated_profiles[self.active_profile] = captured
        store = {"active_profile": self.active_profile, "profiles": updated_profiles}
        try:
            path = save_store(store, preserve_legacy_repo=True)
        except OSError as exc:
            if hasattr(self, "local_notice"):
                self.local_notice.set("error", f"Could not save profile: {exc}")
            self.status.set("Profile save failed.")
            return
        reloaded = load_store(path, preserve_legacy_repo=True)
        self.profiles = reloaded["profiles"] if reloaded.get("_store_writable", True) else updated_profiles
        self._slot_raw_repo = [extract_raw_repo_fields(slot) for slot in self.profiles]
        self.store = {"active_profile": self.active_profile, "profiles": self.profiles}
        self.default_preset_active = False
        self.local_profile_dirty = False
        self._update_profile_buttons()
        self.status.set(f"Saved {self.profiles[self.active_profile]['name']} to {path}.")
        self._log(f"[PROFILE] Saved slot {self.active_profile + 1}: {path}")

    def _apply_default_preset(self) -> None:
        """Apply built-in Local Split baseline transiently without overwriting saved slots."""
        if getattr(self, "busy", False):
            return
        profile_name = self.profile_name.get().strip() or f"Project {self.active_profile + 1}"
        default_profile = make_default_preset(source=self.source.get(), name=profile_name)
        saved_profile = self.profiles[self.active_profile]
        self.profiles[self.active_profile] = default_profile
        try:
            self._load_profile(self.active_profile)
        finally:
            self.profiles[self.active_profile] = saved_profile
        self.default_preset_active = True
        self.local_profile_dirty = False
        self._update_profile_buttons()
        self.status.set("Defaults applied for this session. Use Save to store them in the active profile.")
        self._log(f"[PROFILE] Applied Reset to Defaults on slot {self.active_profile + 1}; saved profile unchanged.")

    def _switch_profile(self, index: int) -> None:
        if getattr(self, "busy", False):
            return
        if index == self.active_profile:
            if self.default_preset_active:
                self.default_preset_active = False
                self._load_profile(index)
                self.status.set(f"Restored saved {self.profiles[index]['name']} settings.")
                self._log(f"[PROFILE] Restored saved slot {index + 1}; discarded unsaved defaults.")
            return
        dirty = self.local_profile_dirty and not self.default_preset_active
        if dirty:
            self.profiles[self.active_profile] = self._capture_profile()
        elif self.default_preset_active:
            self._log(f"[PROFILE] Discarded unsaved Reset to Defaults from slot {self.active_profile + 1}.")
        self.default_preset_active = False
        self._load_profile(index)
        self.store = {"active_profile": index, "profiles": self.profiles}
        if self.profile_store_writable:
            try:
                save_store(self.store, preserve_legacy_repo=True)
            except OSError as exc:
                self._log(f"[WARN] Could not persist active profile selection: {exc}")
                if dirty:
                    self.local_profile_dirty = True
        self.status.set(f"Loaded {self.profiles[index]['name']}.")

    # ------------------------------------------------------------------
    # Local Split source probing & operations
    # ------------------------------------------------------------------

    def _source_changed(self, *_args: Any) -> None:
        raw = self.source.get().strip().strip('"')
        self._detected_git_root = ""
        self.last_generated_folder = None
        if self.open_generated_button is not None:
            self.open_generated_button.configure(state="disabled")
        if self._pending_drop_raw is not None and raw != self._pending_drop_raw:
            self._pending_drop_raw = None
        if not self.loading_profile and self.profile_ready and not self.busy:
            self.local_profile_dirty = True
        self._schedule_source_probe()
        if not self.loading_profile and self.output_is_auto:
            self._update_default_output()

    def _schedule_source_probe(self) -> None:
        self._source_probe_token += 1
        token = self._source_probe_token
        raw = self.source.get().strip().strip('"')
        self._cancel_after(self._source_probe_after)
        self._source_probe_after = None
        if not raw:
            self._source_kind = "missing"
            self._update_source_indicator()
            self._update_extensions_summary()
            self._apply_widget_states()
            if hasattr(self, "git_hint_notice"):
                self.git_hint_notice.clear()
            return
        self._source_kind = "checking"
        self._update_source_indicator()
        self._apply_widget_states()
        self._source_probe_after = self._schedule_after(180, self._start_source_probe, raw, token)

    def _start_source_probe(self, raw: str, token: int) -> None:
        self._source_probe_after = None
        if self._closing:
            return

        def worker() -> None:
            try:
                kind = source_kind(raw)
            except OSError:
                kind = "missing"
            git_root = ""
            if kind == "folder":
                try:
                    from .repo_scope import detect_repository_root

                    det = detect_repository_root(Path(raw).expanduser())
                    if det.status == "detected" and det.repository_root is not None:
                        git_root = str(det.repository_root)
                except Exception:
                    git_root = ""
            self.messages.put(("source_probe_done", (token, raw, kind, git_root)))

        threading.Thread(target=worker, daemon=True).start()

    def _normalize_path_field(self, variable: tk.StringVar) -> None:
        if getattr(self, "busy", False):
            return
        raw = variable.get()
        normalized = normalize_path_text(raw)
        if raw != normalized:
            variable.set(normalized)

    def _apply_widget_states(self) -> None:
        states = compute_local_widget_states(
            source_kind=self._source_kind,
            filter_extensions=bool(self.filter_extensions.get()),
            subfolder_enabled=bool(self.output_subfolder_enabled.get()),
            strategy=self.strategy.get(),
            busy=bool(self.busy),
            engine_active=self._engine_process_active(),
            mutating=bool(self._ci_mutation_active),
        )
        widgets = {
            "source_entry": getattr(self, "source_entry", None),
            "source_browse_button": self.source_browse_button,
            "source_folder_browse_button": self.source_folder_browse_button,
            "output_entry": getattr(self, "output_entry", None),
            "output_browse": getattr(self, "output_browse", None),
            "output_open_button": getattr(self, "output_open_button", None),
            "output_subfolder_check": getattr(self, "output_subfolder_check", None),
            "output_subfolder_entry": getattr(self, "output_subfolder_entry", None),
            "include_subfolders_check": getattr(self, "include_subfolders_check", None),
            "filter_extensions_check": getattr(self, "filter_extensions_check", None),
            "extensions_edit_button": getattr(self, "extensions_edit_button", None),
            "encoding_combo": getattr(self, "encoding_combo", None),
            "ignore_entry": getattr(self, "ignore_entry", None),
            "max_file_entry": getattr(self, "max_file_entry", None),
            "include_sensitive_check": getattr(self, "include_sensitive_check", None),
            "force_check": getattr(self, "force_check", None),
            "extended_context_check": getattr(self, "extended_context_check", None),
            "group_parts_check": getattr(self, "group_parts_check", None),
            "create_gitignore_check": getattr(self, "create_gitignore_check", None),
            "clean_to_recycle_bin_check": getattr(self, "clean_to_recycle_bin_check", None),
            "parts_entry": getattr(self, "parts_entry", None),
            "parts_label": getattr(self, "parts_label", None),
            "profile_save_button": self.profile_save_button,
            "profile_name_entry": self.profile_name_entry,
            "reset_defaults_button": self.default_preset_button,
            "cancel_button": self.cancel_button,
        }
        for name, widget in widgets.items():
            if widget is not None:
                try:
                    widget.configure(state=states[name])
                except tk.TclError:
                    pass
        for button in self.profile_buttons:
            try:
                button.configure(state=states["profile_buttons"])
            except tk.TclError:
                pass
        for button in (getattr(self, "local_ws_button", None), getattr(self, "ci_ws_button", None)):
            if button is not None:
                try:
                    button.configure(state=states["workspace_switcher"])
                except tk.TclError:
                    pass
        for button in getattr(self, "local_action_buttons", []):
            if button in {self.open_generated_button, self.cancel_button}:
                continue
            try:
                button.configure(state=states["local_actions"])
            except tk.TclError:
                pass
        if self.open_generated_button is not None and not self.busy:
            try:
                self.open_generated_button.configure(
                    state="normal" if self.last_generated_folder is not None else "disabled"
                )
            except tk.TclError:
                pass

    def _source_options_changed(self) -> None:
        self._update_extensions_summary()
        self._apply_widget_states()
        self._clear_metrics()

    def _update_source_indicator(self) -> None:
        raw = self.source.get().strip().strip('"')
        if not raw:
            color, label = "#8A8F98", "NO SOURCE"
        elif self._source_kind == "checking":
            color, label = "#9A8B45", "CHECKING"
        elif self._source_kind == "file":
            color, label = "#28A45B", "FILE · 1"
        elif self._source_kind == "folder":
            color, label = "#2788D8", "FOLDER · 1"
        else:
            color, label = "#D9534F", "NOT FOUND"
        try:
            self.source_lamp.itemconfigure(self.source_lamp_dot, fill=color)
        except tk.TclError:
            pass
        self.source_mode.set(label)

    def _handle_drop(self, items: list[str]) -> None:
        if getattr(self, "busy", False) or getattr(self, "_ci_mutation_active", False):
            return
        try:
            source = single_drop_path(items)
        except ValueError as exc:
            self.status.set("Drag-and-drop was not accepted.")
            if hasattr(self, "local_notice"):
                self.local_notice.set("warning", str(exc))
            return
        raw = normalize_path_text(source)
        if self.active_workspace == "ci":
            self.ci_repo_path.set(raw)
            self._ci_refresh_repository(Path(raw), remember=True)
            return
        self.output_is_auto = True
        self._pending_drop_raw = raw
        self.source.set(raw)
        self._clear_metrics()
        self.status.set("Checking dropped source path in the background...")
        self._update_profile_buttons()

    def _output_changed(self, *_args: Any) -> None:
        if not self.loading_profile and not self.updating_output:
            self.output_is_auto = False
            if self.profile_ready and not self.busy:
                self.local_profile_dirty = True

    def _browse_file(self) -> None:
        if getattr(self, "busy", False):
            return
        chosen = filedialog.askopenfilename(title="Choose a source file")
        if chosen:
            self.source.set(normalize_path_text(chosen))
            self.output_is_auto = True
            self._update_default_output()

    def _browse_folder(self) -> None:
        if getattr(self, "busy", False):
            return
        chosen = filedialog.askdirectory(title="Choose a source folder", mustexist=True)
        if chosen:
            self.source.set(normalize_path_text(chosen))
            self.output_is_auto = True
            self._update_default_output()

    def _browse_output(self) -> None:
        if self.busy:
            return
        chosen = filedialog.askdirectory(title="Choose an output folder", mustexist=False)
        if chosen:
            self.output.set(normalize_path_text(chosen))
            self.output_is_auto = False

    def _open_output_folder(self) -> None:
        try:
            base_text = normalize_path_text(self.output.get())
            if not base_text:
                raise ValueError("Choose an output folder first.")
            base = Path(base_text).expanduser()
            selected = resolve_output_path(
                base,
                bool(self.output_subfolder_enabled.get()),
                self.output_subfolder.get(),
            )
        except ValueError as exc:
            self.local_notice.set("error", str(exc))
            return

        self.status.set("Checking output folder in the background...")

        def worker() -> None:
            try:
                if selected.is_dir():
                    folder = selected
                elif base.is_dir():
                    folder = base
                else:
                    folder = base.parent
                if not folder.is_dir():
                    raise ValueError(f"No existing folder is available to open: {folder}")
                if sys.platform == "win32":
                    os.startfile(str(folder))  # type: ignore[attr-defined]
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", str(folder)])
                else:
                    subprocess.Popen(["xdg-open", str(folder)])
                self.messages.put(("open_folder_done", str(folder)))
            except (OSError, ValueError) as exc:
                self.messages.put(("open_folder_error", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _open_generated_folder(self) -> None:
        folder = self.last_generated_folder
        if folder is None:
            self.local_notice.set("info", "Run Split Now or Clean first.")
            return
        self.status.set("Opening generated result folder...")

        def worker() -> None:
            try:
                if not folder.is_dir():
                    raise ValueError(f"The generated folder no longer exists: {folder}")
                if sys.platform == "win32":
                    os.startfile(str(folder))  # type: ignore[attr-defined]
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", str(folder)])
                else:
                    subprocess.Popen(["xdg-open", str(folder)])
                self.messages.put(("open_folder_done", str(folder)))
            except (OSError, ValueError) as exc:
                self.messages.put(("open_folder_error", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _update_default_output(self) -> None:
        raw = self.source.get().strip().strip('"')
        if not raw:
            return
        path = Path(normalize_path_text(raw)).expanduser()
        base = path.parent
        self.updating_output = True
        self.output.set(normalize_path_text(base))
        self.updating_output = False

    def _update_strategy(self) -> None:
        state = "normal" if self.strategy.get() == "exact_parts" else "disabled"
        try:
            self.parts_label.configure(state=state)
            self.parts_entry.configure(state=state)
        except tk.TclError:
            pass

    def _clear_metrics(self) -> None:
        for value in self.metrics.values():
            value.set("—")
        self.estimate_note.set("Run Preview for approximate file, part, size, and token projections.")
        if self.estimate_tree is not None:
            for item in self.estimate_tree.get_children(""):
                self.estimate_tree.delete(item)

    def _read_settings(self) -> dict[str, Any]:
        source_text = normalize_path_text(self.source.get())
        output_text = normalize_path_text(self.output.get())
        if not source_text:
            raise ValueError("Choose a source file or folder.")
        if self._source_kind == "checking":
            raise ValueError("Riri is still checking the source path. Please try again in a moment.")
        if self._source_kind not in {"file", "folder"}:
            raise ValueError(f"Source path is not an existing file or folder: {source_text}")
        source = Path(source_text).expanduser()
        if not output_text:
            raise ValueError("Choose an output folder.")
        output_base = Path(output_text).expanduser()
        output = resolve_output_path(
            output_base,
            bool(self.output_subfolder_enabled.get()),
            self.output_subfolder.get(),
        )

        def integer(label: str, raw: str, minimum: int) -> int:
            try:
                value = int(raw)
            except (TypeError, ValueError):
                raise ValueError(f"{label} must be a whole number.") from None
            if value < minimum:
                raise ValueError(f"{label} must be at least {minimum}.")
            return value

        try:
            max_mb = float(self.max_file_mb.get())
        except (TypeError, ValueError):
            raise ValueError("Maximum source file size must be a number.") from None
        if not math.isfinite(max_mb) or max_mb < 0:
            raise ValueError("Maximum source file size must be a finite, non-negative number.")
        if 0 < max_mb < 0.01:
            raise ValueError("Maximum source file size must be 0 or at least 0.01 MiB.")

        strategy = self.strategy.get()
        if strategy not in {"max_budget", "exact_parts"}:
            raise ValueError("Choose a valid split strategy.")
        return {
            "source": source,
            "source_kind": self._source_kind,
            "output": output,
            "output_base": output_base,
            "strategy": strategy,
            "target_parts": integer("Exact part count", self.target_parts.get(), 2),
            "max_lines": integer("Maximum lines per part", self.max_lines.get(), 1),
            "max_bytes": integer("Maximum part size (KiB)", self.max_bytes_kb.get(), 1) * 1024,
            "max_tokens": integer("Maximum estimated tokens", self.max_tokens.get(), 1),
            "threshold_lines": integer("Split threshold (lines)", self.threshold_lines.get(), 0),
            "threshold_bytes": integer("Split threshold (KiB)", self.threshold_bytes_kb.get(), 0) * 1024,
            "context_lines": integer("Context lines", self.context_lines.get(), 0),
            "max_file_mb": max_mb,
            "encoding": self.encoding.get().strip() or "auto",
            "extensions": self.extensions.get().strip() or DEFAULT_EXTENSIONS_TEXT,
            "ignore_patterns": self.ignore_patterns.get().strip(),
            "include_sensitive": bool(self.include_sensitive.get()),
            "force": bool(self.force.get()),
            "include_subfolders": bool(self.include_subfolders.get()),
            "filter_extensions": bool(self.filter_extensions.get()),
            "extended_context": bool(self.extended_context.get()),
            "group_multi_file_parts": bool(self.group_multi_file_parts.get()),
            "create_gitignore": bool(self.create_gitignore.get()),
        }

    def _engine_args(self, config: dict[str, Any], dry_run: bool = False) -> list[str]:
        args = [
            "split", str(config["source"]), "--output", str(config["output"]),
            "--max-lines", str(config["max_lines"]),
            "--max-bytes", str(config["max_bytes"]),
            "--max-tokens", str(config["max_tokens"]),
            "--threshold-lines", str(config["threshold_lines"]),
            "--threshold-bytes", str(config["threshold_bytes"]),
            "--context-lines", str(config["context_lines"]),
            "--max-file-mb", str(config["max_file_mb"]),
            "--encoding", str(config["encoding"]),
        ]
        if config["strategy"] == "exact_parts":
            args.extend(["--parts", str(config["target_parts"])])
        if not config["extended_context"]:
            args.append("--compact-output")
        if config["source_kind"] == "folder" and not config["group_multi_file_parts"]:
            args.append("--no-subpart")
        if config["create_gitignore"]:
            args.append("--create-gitignore")
        if config["source_kind"] == "folder":
            if not config["include_subfolders"]:
                args.append("--no-recursive")
            if not config["filter_extensions"]:
                args.append("--all-extensions")
        if config["extensions"]:
            args.extend(["--extensions", config["extensions"]])
        for pattern in (item.strip() for item in config["ignore_patterns"].split(",") if item.strip()):
            args.extend(["--ignore", pattern])
        if config["include_sensitive"]:
            args.append("--include-sensitive")
        if config["force"]:
            args.append("--force")
        if dry_run:
            args.append("--dry-run")
        return args

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        self._apply_widget_states()
        self._refresh_ci_capabilities()

    def _engine_process_active(self) -> bool:
        with self._process_lock:
            return (
                self._active_process is not None
                and self._active_process.poll() is None
                and self._active_process_run_id not in self._cancelled_runs
            )

    def _run_context_is_current(self, context: Any) -> bool:
        if not isinstance(context, tuple) or len(context) != 4 or self._active_run_context != context:
            return False
        _, ws, token, ident = context
        if ws == "ci":
            return token == self._ci_generation and ident == self.ci_repo_path.get().strip().strip('"')
        return token == self._source_probe_token and ident == self.source.get().strip().strip('"')

    def _cancel_active_operation(self) -> None:
        if not getattr(self, "_ci_mutation_active", False):
            cancelled_ci = False
            ci_cancel = getattr(self, "_ci_cancel_event", None)
            if ci_cancel is not None and not ci_cancel.is_set():
                ci_cancel.set()
                cancelled_ci = True
            uninstall_cancel = getattr(self, "_uninstall_refresh_cancel", None)
            if uninstall_cancel is not None and not uninstall_cancel.is_set():
                uninstall_cancel.set()
                cancelled_ci = True
            if cancelled_ci:
                self._log("[CANCEL] Cancellation requested for background CI task.")
                self.status.set("Cancellation requested...")
        if not self.busy:
            return
        context = self._active_run_context
        if context is None:
            return
        run_id = context[0]
        with self._process_lock:
            if run_id in self._cancelled_runs:
                return
            self._cancelled_runs.add(run_id)
            process = self._active_process if self._active_process_run_id == run_id else None
        self._log("[CANCEL] Cancellation requested for the running operation.")
        self.status.set("Cancellation requested; waiting for the engine to stop...")
        self._apply_widget_states()
        if process is not None:
            try:
                process.terminate()
            except OSError:
                pass
            threading.Thread(target=RiriDashboard._wait_and_kill_process, args=(process,), daemon=True).start()

    @staticmethod
    def _wait_and_kill_process(process: subprocess.Popen[str]) -> None:
        try:
            process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except OSError:
                pass

    @staticmethod
    def _terminate_process(process: subprocess.Popen[str]) -> None:
        try:
            process.terminate()
        except OSError:
            pass
        try:
            process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except OSError:
                pass

    def _on_close(self) -> None:
        if not self._closing:
            self._drain_pending_messages()
        if self._log_exporting:
            messagebox.showwarning(
                "Operation in Progress",
                "A log export is still running. Wait for it to finish before closing the application.",
            )
            return
        if self._ci_mutation_active:
            messagebox.showwarning(
                "Workflow Update in Progress",
                "An approved workflow file update is finishing. Wait for it to complete before closing.",
            )
            return
        if self.busy:
            if not messagebox.askyesno(
                "Cancel Operation and Close?",
                "A Riri operation is running. Cancel it and close the application?",
            ):
                return
            self._cancel_active_operation()
            self._close()
            return
        self._close()

    def _reap_active_children_bounded(self) -> None:
        """Terminate and reap tracked child processes safely without unbounded UI-thread waits."""
        with self._process_lock:
            procs = list(self._tracked_processes.values())
            if self._active_process is not None and self._active_process not in procs:
                procs.append(self._active_process)
        live = []
        for proc in procs:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    live.append(proc)
            except OSError:
                pass
        if live:
            deadline = time.monotonic() + 0.15
            while live and time.monotonic() < deadline:
                still_live = []
                for proc in live:
                    try:
                        if proc.poll() is None:
                            still_live.append(proc)
                    except OSError:
                        pass
                live = still_live
                if live:
                    time.sleep(0.01)
            for proc in live:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=0.1)
                except (OSError, subprocess.TimeoutExpired):
                    pass

    def _destroy_window(self) -> None:
        self._closing = True
        if self._ci_cancel_event is not None:
            self._ci_cancel_event.set()
        if self._uninstall_refresh_cancel is not None:
            self._uninstall_refresh_cancel.set()
        for event in list(self._active_cancel_events):
            event.set()
        self._active_cancel_events.clear()
        for aid in list(self._after_ids):
            self._cancel_after(aid)
        for attr in ("_source_probe_after", "_drain_after_id", "_drop_after_id", "_geometry_after_id"):
            after_id = getattr(self, attr, None)
            if after_id is not None:
                self._cancel_after(after_id)
                setattr(self, attr, None)
        if hasattr(self, "toast"):
            self.toast.cancel_all()
        for tip in list(getattr(self, "tooltips", ())):
            try:
                tip.hide()
            except Exception:
                pass
        self.tooltips.clear()
        self._reap_active_children_bounded()
        if self.drop_target is not None:
            try:
                self.drop_target.close()
            except Exception as exc:
                self._log(f"[WARN] Could not detach the Explorer drop handler cleanly: {exc}")
        self.history.close()
        self._icon_photo = None
        try:
            self.root._riri_icon_photo = None  # type: ignore[attr-defined]
        except Exception:
            pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def _estimate(self) -> None:
        if self._closing or self.busy:
            return
        self.local_notice.clear()
        try:
            config = self._read_settings()
        except (ValueError, OSError) as exc:
            self.local_notice.set("error", str(exc))
            self.status.set("Check settings before running Preview.")
            return
        estimate_config = {
            **config,
            "max_bytes_kb": config["max_bytes"] // 1024,
            "threshold_bytes_kb": config["threshold_bytes"] // 1024,
        }
        op_id = self._next_operation_id()
        self._active_operation_id = op_id
        self._set_busy(True)
        self.status.set("Estimating file and per-part budgets in the background...")
        self._log("[ESTIMATE] Reading metadata and up to 64 KiB per candidate file.")

        def worker() -> None:
            status_tag = "FAILED"
            payload: Any = "Estimate aborted unexpectedly."
            try:
                from .estimator import estimate_source

                result = estimate_source(config["source"], config["output"], estimate_config)
                status_tag = "SUCCESS"
                payload = result
            except Exception as exc:
                status_tag = "FAILED"
                payload = str(exc)
            finally:
                if status_tag == "SUCCESS":
                    self.messages.put(("estimate_done", (op_id, status_tag, payload)))
                else:
                    self.messages.put(("estimate_error", (op_id, status_tag, payload)))

        threading.Thread(target=worker, daemon=True).start()

    def _format_time(self, low: float, high: float) -> str:
        def format_value(seconds: float) -> str:
            if seconds < 60:
                return f"{max(1, round(seconds))} s"
            return f"{seconds / 60:.1f} min"

        return f"~{format_value(low)} – {format_value(high)}"

    def _show_estimate(self, result: dict[str, Any]) -> None:
        self.metrics["files"].set(f"{result['files']:,}")
        self.metrics["split"].set(f"{result['split_candidates']:,}")
        parts_low = int(result.get("parts_min", result["parts"]))
        parts_high = int(result.get("parts_max", result["parts"]))
        if parts_low == parts_high:
            parts_label = f"~{parts_high:,}"
        else:
            parts_delta = int(result.get("parts_delta", (parts_high - parts_low + 1) // 2))
            parts_label = f"~{parts_low:,}–{parts_high:,} (±{parts_delta:,})"
        self.metrics["parts"].set(parts_label)
        self.metrics["tokens"].set(f"~{result['tokens']:,}")
        self.metrics["output"].set(f"~{result['output_mb']:.2f} MiB")
        self.metrics["time"].set(self._format_time(result["time_min"], result["time_max"]))

        infeasible = result.get("infeasible_files", 0)
        skipped = (
            result["skipped_sensitive"] + result["skipped_binary"]
            + result["skipped_large"] + result.get("skipped_unreadable", 0)
        )
        scan_errors = result.get("scan_errors", [])
        sampled_files = sum(1 for item in result.get("files_detail", []) if item.get("sampled"))
        sample_note = (
            f"Samples: {sampled_files} file(s), up to 64 KiB each; Lines/Tokens are scaled estimates."
            if sampled_files else "Samples: complete file reads; no prefix scaling."
        )
        range_note = (
            "Exact-parts mode is strict; no structural line allowance."
            if result.get("exact_parts_mode") else
            "Lower bound allows +10% only at complete structural boundaries; upper bound is strict."
        )
        self.estimate_note.set(
            f"{sample_note} Parts: {parts_low:,}–{parts_high:,} "
            f"(±{int(result.get('parts_delta', 0)):,}). {range_note} "
            f"Size/Token limits are always hard. Conflicts: {infeasible}; skipped: {skipped}; "
            f"scan errors: {len(scan_errors)}"
            + (" — scan incomplete." if scan_errors else ".")
        )
        if self.estimate_tree is not None:
            for item in self.estimate_tree.get_children(""):
                self.estimate_tree.delete(item)
            shown = 0
            row_limit = 500
            for file_item in result.get("files_detail", []):
                if shown >= row_limit:
                    break
                required = file_item.get("parts_by_budget", {})
                tolerant = file_item.get("parts_by_tolerance", {})
                file_parts_min = int(file_item.get("estimated_parts_min", 0))
                file_parts_max = int(file_item.get("estimated_parts_max", 0))
                state_text = file_item.get("status", "").upper()
                if file_parts_max:
                    state_text += f" {file_parts_min}-{file_parts_max}"
                drivers = {"lines": "L", "size": "S", "tokens": "T"}
                driver_text = ",".join(
                    drivers[name] for name in file_item.get("part_count_drivers", [])
                    if name in drivers
                )
                parent = self.estimate_tree.insert(
                    "",
                    "end",
                    text=file_item.get("source", ""),
                    values=(
                        state_text,
                        f"{file_item.get('lines', 0):,}",
                        f"{file_item.get('bytes', 0):,}",
                        f"~{file_item.get('tokens', 0):,}",
                        f"L{required.get('lines', 1)}/{tolerant.get('lines', 1)} "
                        f"S{required.get('size', 1)} T{required.get('tokens', 1)} [{driver_text}]",
                        "Sample" if file_item.get("sampled") else "Full",
                    ),
                    tags=("infeasible",) if file_item.get("status") == "infeasible" else (
                        ("kept",) if file_item.get("status") == "kept" else ("file",)
                    ),
                )
                shown += 1
                for part in file_item.get("parts", []):
                    if shown >= row_limit:
                        break
                    self.estimate_tree.insert(
                        parent,
                        "end",
                        text=f"Part {part['number']:03d} · L{part['start_line']}–L{part['end_line']}",
                        values=(
                            "PROJECTED",
                            f"{part['lines']:,}",
                            f"{part['bytes']:,}",
                            f"~{part['tokens']:,}",
                            f"{part['utilization']:.0%} · {part['limiting_budget']}",
                            "Upper projection",
                        ),
                        tags=("part",),
                    )
                    shown += 1
            total_rows = sum(1 + len(item.get("parts", [])) for item in result.get("files_detail", []))
            if total_rows > shown:
                self.estimate_note.set(
                    self.estimate_note.get()
                    + f" Detail table capped at {row_limit} rows; {total_rows - shown} additional rows omitted."
                )
            for item in self.estimate_tree.get_children(""):
                self.estimate_tree.item(item, open=True)

        self.status.set(
            f"Preview complete: {result['files']} files · "
            f"{result['split_candidates']} to split · {infeasible} conflicts · {skipped} skipped."
        )
        self._log(
            f"[ESTIMATE] {result['files']} files · {result['split_candidates']} to split · "
            f"{parts_label} parts · ~{result['output_mb']:.2f} MiB · ~{result['tokens']:,} source tokens."
        )

    def _python_executable(self) -> Path:
        executable = Path(sys.executable)
        if executable.name.lower() == "pythonw.exe":
            console = executable.with_name("python.exe")
            if console.exists():
                return console
        return executable

    def _run_engine(
        self,
        args: list[str],
        label: str,
        *,
        workspace: str = "local",
        ci_generation: Optional[int] = None,
        ci_root: str = "",
        ci_settings_key: str = "",
    ) -> None:
        if getattr(self, "_closing", False) or self.busy:
            return
        assert_safe_subprocess_args(args)
        if workspace == "ci" and args[0] == "clean" and "--recycle-bin" not in args:
            raise ValueError("GitHub CI Mirror Clean is locked to --recycle-bin.")
        self._run_counter += 1
        op_id = self._next_operation_id() if hasattr(self, "_next_operation_id") else self._run_counter
        self._active_operation_id = op_id
        token = ci_generation if workspace == "ci" and ci_generation is not None else self._source_probe_token
        ident = ci_root if workspace == "ci" else self.source.get().strip().strip('"')
        run_context = (self._run_counter, workspace, token, ident)
        self._active_run_context = run_context
        with self._process_lock:
            self._active_process = None
            self._active_process_run_id = run_context[0]
        self._set_busy(True)
        self.status.set(f"{label.replace('_', ' ').title()} running...")
        self._log(f"[{label.upper()}] Starting.")
        command = [str(self._python_executable()), "-u", "-m", "riri_splitter.engine", *args]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

        def worker() -> None:
            process: Any = None
            terminal_sent = False
            try:
                process = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=flags,
                )
                with self._process_lock:
                    self._active_process = process
                    self._active_process_run_id = run_context[0]
                    if hasattr(self, "_tracked_processes"):
                        self._tracked_processes[id(process)] = process
                    cancelled_before_start = run_context[0] in self._cancelled_runs
                self.messages.put(("engine_started", run_context))
                if cancelled_before_start:
                    threading.Thread(target=self._terminate_process, args=(process,), daemon=True).start()
                assert process.stdout is not None
                history_error = ""
                repo_plan: dict[str, Any] | None = None
                clean_plan: dict[str, Any] | None = None
                for line in process.stdout:
                    parsed_clean_plan = parse_clean_protocol_line(line)
                    if parsed_clean_plan is not None:
                        clean_plan = parsed_clean_plan
                    parsed_repo_plan = parse_repository_plan_line(line)
                    if parsed_repo_plan is not None:
                        repo_plan = parsed_repo_plan
                    confirmation = parse_confirm_protocol_line(line.rstrip("\r\n"))
                    if confirmation is not None:
                        self.messages.put(("existing_output_confirmation", (run_context, confirmation)))
                    target = parse_open_protocol_line(line.rstrip("\r\n"))
                    if target is not None:
                        self.messages.put(("open_folder_target", (run_context, target)))
                    if not history_error:
                        try:
                            self.history.append(line.rstrip("\r\n"))
                        except Exception as exc:
                            history_error = str(exc)
                if history_error:
                    self.messages.put(("history_error", history_error))
                code = process.wait()
                with self._process_lock:
                    cancelled = run_context[0] in self._cancelled_runs
                    if self._active_process_run_id == run_context[0]:
                        self._active_process = None
                        self._active_process_run_id = None
                    if hasattr(self, "_tracked_processes"):
                        self._tracked_processes.pop(id(process), None)
                outcome = "CANCELLED" if cancelled else ("SUCCESS" if code == 0 else "FAILED")
                self.messages.put((
                    "process_done",
                    (run_context, label, code, repo_plan, clean_plan, cancelled, ci_settings_key, op_id, outcome),
                ))
                terminal_sent = True
            except Exception as exc:
                with self._process_lock:
                    cancelled = run_context[0] in self._cancelled_runs
                    if self._active_process_run_id == run_context[0]:
                        self._active_process = None
                        self._active_process_run_id = None
                    if process is not None and hasattr(self, "_tracked_processes"):
                        self._tracked_processes.pop(id(process), None)
                outcome = "CANCELLED" if cancelled else "FAILED"
                self.messages.put(("process_error", (run_context, str(exc), op_id, outcome)))
                terminal_sent = True
            finally:
                if process is not None:
                    with self._process_lock:
                        if hasattr(self, "_tracked_processes"):
                            self._tracked_processes.pop(id(process), None)
                if not terminal_sent:
                    self.messages.put(("process_error", (run_context, "Worker stopped unexpectedly.", op_id, "FAILED")))

        threading.Thread(target=worker, daemon=True).start()

    def _ask_existing_output_action(self, payload: dict[str, Any]) -> str | None:
        paths = payload.get("paths", []) if isinstance(payload, dict) else []
        safe_paths = [str(item) for item in paths if isinstance(item, str)]
        path_text = "\n".join(safe_paths[:6])
        if len(safe_paths) > 6:
            path_text += f"\n… and {len(safe_paths) - 6} more folder(s)"
        message = (
            "Riri found existing split output for this source.\n\n"
            f"{path_text or '(folder details unavailable)'}\n\n"
            "Purge stages the listed Riri-owned output folders, creates and verifies replacement output, "
            "then permanently removes the previous contents only after every selected source succeeds. "
            "If splitting fails, the previous folders are restored. Unrelated or unowned folders are not purged.\n\n"
            "Check Integrity compares the reconstructed part bytes with the selected monolith. "
            "Cancel leaves the existing output untouched."
        )
        result: dict[str, str | None] = {"choice": None}
        window = tk.Toplevel(self.root)
        window.withdraw()
        window.title("Existing Split Output")
        window.transient(self.root)
        window.resizable(False, False)
        frame = ttk.Frame(window, padding=18)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=message, justify="left", wraplength=560).pack(fill="both", expand=True)
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(16, 0))

        def choose(value: str | None) -> None:
            result["choice"] = value
            _release_modal_dialog(window)
            try:
                window.destroy()
            except tk.TclError:
                pass

        ttk.Button(buttons, text="Purge", command=lambda: choose("purge")).pack(side="left")
        ttk.Button(buttons, text="Cancel", command=lambda: choose(None)).pack(side="left", padx=8)
        ttk.Button(buttons, text="Check Integrity", command=lambda: choose("check")).pack(side="right")
        window.protocol("WM_DELETE_WINDOW", lambda: choose(None))
        window.bind("<Escape>", lambda _event: choose(None))
        window.update_idletasks()
        x, y = _centered_window_origin(
            self.root.winfo_rootx(),
            self.root.winfo_rooty(),
            max(1, self.root.winfo_width()),
            max(1, self.root.winfo_height()),
            max(1, window.winfo_reqwidth()),
            max(1, window.winfo_reqheight()),
            window.winfo_screenwidth(),
            window.winfo_screenheight(),
        )
        window.geometry(f"+{x}+{y}")
        _present_modal_dialog(window, self.root)
        self.root.wait_window(window)
        return result["choice"]

    def _split(self, dry_run: bool = False) -> None:
        if self._closing or self.busy:
            return
        self.local_notice.clear()
        try:
            config = self._read_settings()
        except (ValueError, OSError) as exc:
            self.local_notice.set("error", str(exc))
            self.status.set("Check settings before running Split.")
            return
        args = self._engine_args(config, dry_run=dry_run)
        if dry_run:
            self.pending_split_args = None
            self.pending_existing_outputs = None
            self._run_engine(args, "dry_run")
            return
        self.pending_split_args = list(args)
        self.pending_existing_outputs = None
        self._run_engine([*args, "--confirm-existing"], "split")

    def _output_initial_dir(self) -> str:
        try:
            base_text = normalize_path_text(self.output.get())
            return str(Path(base_text).expanduser()) if base_text else str(Path.home())
        except (OSError, ValueError):
            return str(Path.home())

    def _verify(self) -> None:
        if self._closing or self.busy:
            return
        self.local_notice.clear()
        folder = filedialog.askdirectory(
            title="Choose a generated _part folder to verify",
            initialdir=self._output_initial_dir(),
        )
        if folder:
            self._run_engine(["verify", folder], "verify")

    def _join(self) -> None:
        if self._closing or self.busy:
            return
        self.local_notice.clear()
        folder = filedialog.askdirectory(
            title="Choose a generated _part folder to join",
            initialdir=self._output_initial_dir(),
        )
        if not folder:
            return
        op_id = self._next_operation_id()
        self._active_operation_id = op_id
        self._set_busy(True)
        self.status.set("Checking selected part directory in the background...")

        def worker() -> None:
            status_tag = "FAILED"
            refusal: Optional[str] = "Join preflight failed."
            try:
                refusal = detect_manifest_free_pack_error(Path(folder))
                status_tag = "SUCCESS"
            except Exception as exc:
                refusal = str(exc)
                status_tag = "FAILED"
            finally:
                self.messages.put(("normal_join_preflight_done", (op_id, status_tag, folder, refusal)))

        threading.Thread(target=worker, daemon=True).start()

    def _clean_review_context_matches(self, pending: Mapping[str, Any]) -> tuple[bool, str]:
        if getattr(self, "_closing", False):
            return False, "Window is closing; clean preview discarded."
        if pending.get("workspace") == "ci":
            repo = getattr(self, "_ci_repo", None)
            repo_root = str(repo.root) if repo is not None and repo.root is not None else ""
            raw_path = self.ci_repo_path.get().strip().strip('"')
            if (
                pending.get("generation") != self._ci_generation
                or pending.get("repo_root") != repo_root
                or (raw_path and _canonical_path_str(raw_path) != _canonical_path_str(pending.get("repo_root", "")))
            ):
                return False, "Repository selection changed while Clean was being checked. Preview discarded."
            return True, ""
        raw = self.source.get().strip().strip('"')
        if pending.get("token") != self._source_probe_token or pending.get("raw") != raw:
            return False, "The source selection changed while Clean was being checked. Preview discarded."
        return True, ""

    def _show_clean_preview(
        self,
        label: str,
        code: int,
        plan: Optional[Mapping[str, Any]],
    ) -> None:
        pending = self.pending_clean
        self.pending_clean = None
        notice_target = self.ci_notice if label == "ci_legacy_clean_preview" else self.local_notice
        if not isinstance(pending, dict):
            notice_target.set("error", "The clean preview could not be matched to its pending action. Nothing was removed.")
            self.status.set("Clean preview was discarded; no files were removed.")
            return
        still_valid, stale_reason = RiriDashboard._clean_review_context_matches(self, pending)
        if not still_valid:
            notice_target.set("warning", stale_reason)
            self.status.set("Clean preview expired; try again.")
            return

        if not isinstance(plan, Mapping):
            meanings = {
                1: "Clean could not completely inspect or process the selected target.",
                2: "Clean refused an unsafe, unowned, corrupt, or unavailable Recycle Bin target.",
                3: "Clean refused because the target changed or contains modified/extra content.",
            }
            notice_target.set(
                "error",
                meanings.get(code, "Clean preflight failed; no permanent-delete fallback was attempted."),
            )
            self.status.set(f"Clean preflight failed with exit code {code}.")
            return
        expected_delete_mode = pending.get("expected_delete_mode")
        expected_mode = pending.get("expected_mode")
        expected_target = pending.get("expected_target_root")
        if expected_delete_mode and plan.get("delete_mode") != expected_delete_mode:
            notice_target.set("error", "Clean preview delete mode mismatched requested safety policy. Nothing was removed.")
            self.status.set("Clean preview rejected (delete mode mismatch).")
            return
        if expected_mode and plan.get("mode") != expected_mode:
            notice_target.set("error", "Clean preview mode mismatched requested workspace scope. Nothing was removed.")
            self.status.set("Clean preview rejected (mode mismatch).")
            return
        if expected_target:
            plan_target = str(plan.get("target_root") or "")
            if not plan_target or _canonical_path_str(plan_target) != _canonical_path_str(str(expected_target)):
                notice_target.set("error", "Clean preview target root mismatched requested target. Nothing was removed.")
                self.status.set("Clean preview rejected (target root mismatch).")
                return
        status = plan.get("status")
        if status in {"modified_or_extra", "unowned_or_corrupt", "unsafe"}:
            details = format_clean_confirmation_text(plan)
            notice_target.set("warning" if status == "modified_or_extra" else "error", details)
            self.status.set(f"Clean refused ({status}); no files were removed.")
            return
        if code != 0:
            notice_target.set("error", f"Clean preflight failed with exit code {code}; no files were removed.")
            self.status.set(f"Clean preflight failed with exit code {code}.")
            return
        if status == "nothing_to_clean" or (not plan.get("targets") and not plan.get("restore_in_place")):
            notice_target.set("info", format_clean_confirmation_text(plan))
            self.status.set("Nothing eligible for Clean; preserved items were left untouched.")
            return
        if status != "ready":
            notice_target.set("error", format_clean_confirmation_text(plan))
            self.status.set(f"Clean refused ({status}); no files were removed.")
            return

        body = format_clean_confirmation_text(plan)
        sheet = CleanPlanSheet(
            self.root,
            body=body,
            plan=plan,
            tracked_warning=bool(pending.get("tracked_warning")),
        )
        self.root.wait_window(sheet)
        if not sheet.approved:
            self.status.set("Clean cancelled; all output was left untouched.")
            self._log("[CANCEL] Clean preview was declined; no files were removed.")
            return
        still_valid_after, stale_after_reason = RiriDashboard._clean_review_context_matches(self, pending)
        if not still_valid_after:
            notice_target.set("warning", stale_after_reason)
            self.status.set("Clean preview expired during review; no files were removed.")
            return
        args = pending.get("clean_args")
        clean_label = str(pending.get("clean_label") or "clean")
        if not isinstance(args, list) or not all(isinstance(item, str) for item in args):
            notice_target.set("error", "The confirmed clean command is invalid. Nothing was removed.")
            return
        pending["plan"] = dict(plan)
        self.pending_clean = pending
        if pending.get("workspace") == "ci":
            self._run_engine(
                args,
                clean_label,
                workspace="ci",
                ci_generation=pending.get("generation"),
                ci_root=str(pending.get("repo_root", "")),
            )
        else:
            self._run_engine(args, clean_label)

    def _clean(self) -> None:
        if getattr(self, "_closing", False) or self.busy:
            return
        self.local_notice.clear()
        recycle_bin = bool(self.clean_to_recycle_bin.get())
        try:
            folder = resolve_output_path(
                self.output.get(),
                bool(self.output_subfolder_enabled.get()),
                self.output_subfolder.get(),
            ).expanduser()
            output_base = None
            output_text = self.output.get().strip()
            if bool(self.output_subfolder_enabled.get()) and output_text:
                base_path = Path(normalize_path_text(output_text)).expanduser().absolute()

                def clean_path_key(path: Path) -> str:
                    return os.path.normcase(os.path.normpath(os.path.abspath(os.fspath(path))))

                folder_key = clean_path_key(folder)
                base_key = clean_path_key(base_path)
                parent_key = clean_path_key(folder.parent)
                if folder_key != base_key and parent_key == base_key:
                    output_base = os.fspath(base_path)
            preview_args = build_clean_engine_args(
                folder, recycle_bin=recycle_bin, dry_run=True, output_base=output_base,
            )
            clean_args = build_clean_engine_args(
                folder, recycle_bin=recycle_bin, yes=True, output_base=output_base,
            )
        except (OSError, ValueError) as exc:
            self.local_notice.set("error", str(exc))
            return
        self.pending_clean = {
            "operation_id": self._next_operation_id() if hasattr(self, "_next_operation_id") else 0,
            "workspace": "local",
            "token": self._source_probe_token,
            "raw": self.source.get().strip().strip('"'),
            "expected_target_root": str(folder),
            "expected_delete_mode": "recycle_bin" if recycle_bin else "permanent",
            "expected_mode": "normal",
            "clean_label": "clean",
            "clean_args": clean_args,
            "plan": None,
        }
        self._log("[CLEAN] Requesting a read-only ownership preview before confirmation.")
        self._run_engine(preview_args, "clean_preview")

    # ------------------------------------------------------------------
    # GitHub CI Mirror workspace
    # ------------------------------------------------------------------

    def _ci_config_dir(self) -> Path:
        from .profiles import config_path

        return config_path().parent

    def _load_recent_repos_async(self) -> None:
        config_dir = self._ci_config_dir()

        def worker() -> None:
            try:
                from .repo_ci_workflow import load_recent_repos

                recent = load_recent_repos(config_dir)
            except Exception:
                recent = ()
            self.messages.put(("ci_mru_loaded", recent))

        threading.Thread(target=worker, daemon=True).start()

    def _ci_browse_repo(self) -> None:
        if self.busy or self._ci_mutation_active:
            return
        chosen = filedialog.askdirectory(title="Choose a Git repository folder", mustexist=True)
        if chosen:
            norm = normalize_path_text(chosen)
            self.ci_repo_path.set(norm)
            self._ci_refresh_repository(Path(norm), remember=True)

    def _ci_refresh_clicked(self) -> None:
        if self.busy or self._ci_mutation_active:
            return
        raw = self.ci_repo_path.get().strip().strip('"')
        if not raw:
            self.ci_notice.set("warning", "Choose a Git repository folder first.")
            return
        self._ci_refresh_repository(Path(raw), remember=False)

    def _ci_mru_selected(self, _event: Any = None) -> None:
        if self.busy or self._ci_mutation_active:
            return
        chosen = self.ci_mru_choice.get().strip()
        if chosen:
            self.ci_repo_path.set(chosen)
            self._ci_refresh_repository(Path(chosen), remember=True)

    def _ci_refresh_repository(
        self,
        folder: Optional[Path] = None,
        *,
        remember: bool = False,
        preserve_notices: bool = False,
        clear_post_write: bool = True,
    ) -> None:
        if self._closing:
            return
        target = folder or (Path(self.ci_repo_path.get().strip().strip('"')) if self.ci_repo_path.get().strip() else None)
        if target is None:
            return
        if self._ci_cancel_event is not None and not self._ci_mutation_active:
            self._ci_cancel_event.set()
        if self._uninstall_refresh_cancel is not None:
            self._uninstall_refresh_cancel.set()
        self._ci_generation += 1
        gen = self._ci_generation
        cancel = self._register_cancel_event(threading.Event())
        self._ci_cancel_event = cancel
        self._ci_repo = None
        # A selected path is not proof of a different canonical Git root. Keep any
        # prior secret-warning obligation until inspection verifies the new root.
        self._invalidate_ci_preview_and_secret_ack(preserve_warning=True)
        if not preserve_notices:
            self.ci_notice.clear()
        if clear_post_write and hasattr(self, "ci_post_write_box"):
            self.ci_post_write_box.grid_remove()
        self._clear_ci_status_card("Inspecting…")
        self._refresh_ci_capabilities()
        self.status.set("Inspecting repository in the background...")
        config_dir = self._ci_config_dir()

        def worker() -> None:
            try:
                from .repo_ci_workflow import inspect_repository, remember_repo

                repo = inspect_repository(target, cancel=cancel)
                recent: Optional[tuple[str, ...]] = None
                if remember and repo.root is not None and not cancel.is_set():
                    try:
                        recent = remember_repo(config_dir, repo.root)
                    except Exception:
                        recent = None
                if not cancel.is_set():
                    self.messages.put(("ci_inspect_done", (gen, repo, recent)))
            except InterruptedError:
                return
            except Exception as exc:
                if not cancel.is_set():
                    self.messages.put(("ci_inspect_error", (gen, str(exc))))
            finally:
                self._discard_cancel_event(cancel)

        threading.Thread(target=worker, daemon=True).start()

    def _handle_ci_inspect_error(self, err: str) -> None:
        """Invalidate repository state without discharging an unresolved secret warning."""
        self._ci_repo = None
        self._invalidate_ci_preview_and_secret_ack(preserve_warning=True)
        self._clear_ci_status_card("Inspection failed")
        self.ci_notice.set("error", err)
        self.status.set("Repository inspection failed.")
        self._refresh_ci_capabilities()

    def _ci_ignore_text_value(self) -> str:
        if self.ci_ignore_widget is None:
            return "docs\nbackups"
        try:
            return self.ci_ignore_widget.get("1.0", "end-1c")
        except tk.TclError:
            return "docs\nbackups"

    def _ci_settings_from_ui(self) -> "CISettings":
        from .repo_ci_workflow import CISettings, WorkflowError, parse_ignore_patterns

        ignore_raw = self._ci_ignore_text_value()
        loaded_norm = self._ci_loaded_ignore_text
        existing_commas = (
            ignore_raw.replace("\r\n", "\n").replace("\r", "\n").strip() == loaded_norm.strip()
            and any("," in pat for pat in self._ci_loaded_ignore_tuple)
        )
        patterns = parse_ignore_patterns(ignore_raw, existing=existing_commas)

        def parse_int(name: str, raw: str) -> int:
            txt = raw.strip()
            if not re.fullmatch(r"[1-9][0-9]{0,7}", txt):
                raise WorkflowError(f"{name} must be a positive whole integer.")
            return int(txt)

        max_mb_raw = self.ci_max_file_mb.get().strip()
        if not re.fullmatch(r"(?:0|[1-9][0-9]{0,2})(?:\.[0-9]{1,9})?", max_mb_raw):
            raise WorkflowError("Max file size (MiB) must be a plain decimal with up to 9 decimal places.")
        try:
            max_mb = Decimal(max_mb_raw)
        except InvalidOperation:
            raise WorkflowError("Invalid max_file_mb value.") from None

        return CISettings(
            inject_doc_banner=self.ci_doc_banner.get() or "both",
            ignore_patterns=patterns,
            pr_mirrors_enabled=bool(self.ci_pr_mirrors.get()),
            max_lines=parse_int("Max lines", self.ci_max_lines.get()),
            max_bytes=parse_int("Max bytes", self.ci_max_bytes.get()),
            max_tokens=parse_int("Max est. tokens", self.ci_max_tokens.get()),
            threshold_lines=parse_int("Threshold lines", self.ci_threshold_lines.get()),
            threshold_bytes=parse_int("Threshold bytes", self.ci_threshold_bytes.get()),
            max_file_mb=max_mb,
        )

    @staticmethod
    def _ci_settings_key(settings: "CISettings") -> str:
        payload = asdict(settings)
        payload["max_file_mb"] = format(settings.max_file_mb, "f")
        return json.dumps(payload, sort_keys=True)

    def _hydrate_ci_from_repo(self, repo: "Repository") -> None:
        self._ci_suppress_dirty = True
        try:
            from .repo_ci_workflow import CISettings

            defaults = CISettings()
            caller = repo.caller
            settings = caller.settings if caller and caller.settings is not None else defaults
            self.ci_doc_banner.set(settings.inject_doc_banner)
            self.ci_pr_mirrors.set(bool(settings.pr_mirrors_enabled))
            self.ci_update_pin.set(False)
            ignore_text = "\n".join(settings.ignore_patterns)
            self._ci_loaded_ignore_text = ignore_text
            self._ci_loaded_ignore_tuple = settings.ignore_patterns
            if self.ci_ignore_widget is not None:
                self.ci_ignore_widget.delete("1.0", "end")
                self.ci_ignore_widget.insert("1.0", ignore_text)
            self.ci_max_lines.set(str(settings.max_lines))
            self.ci_max_bytes.set(str(settings.max_bytes))
            self.ci_max_tokens.set(str(settings.max_tokens))
            self.ci_threshold_lines.set(str(settings.threshold_lines))
            self.ci_threshold_bytes.set(str(settings.threshold_bytes))
            mb_str = format(settings.max_file_mb, "f")
            if "." in mb_str:
                mb_str = mb_str.rstrip("0").rstrip(".") or "0"
            self.ci_max_file_mb.set(mb_str)
            if repo.default_branch:
                self.ci_explicit_branch.set("")
                self.ci_explicit_branch_row.grid_remove()
            else:
                self.ci_explicit_branch_row.grid()
        finally:
            self._ci_suppress_dirty = False
        self._render_ci_status_card(repo)
        self._refresh_ci_capabilities()

    def _render_ci_status_card(self, repo: "Repository") -> None:
        if repo.root is None:
            self.ci_slug_var.set("Not a Git repository")
            self.ci_branch_var.set("—")
            self.ci_workflow_var.set("—")
            self.ci_git_sync_var.set("—")
            self.ci_pin_var.set("—")
            self.ci_pr_status_var.set("—")
            self.ci_mirrors_var.set("—")
            self.ci_gitignore_var.set("—")
            self.ci_legacy_var.set("—")
            self.ci_sync_badge.set("No repository")
            if repo.warnings:
                self.ci_notice.set("warning", " ".join(repo.warnings))
            return

        if repo.root is not None:
            self._ci_suppress_dirty = True
            try:
                self.ci_repo_path.set(str(repo.root))
            finally:
                self._ci_suppress_dirty = False
        self.ci_slug_var.set(f"github.com/{repo.slug}" if repo.slug else "Not a GitHub.com origin (use CLI fallback)")
        self.ci_branch_var.set(repo.default_branch or "Unknown (enter explicitly below)")

        caller = repo.caller
        if caller is None:
            self.ci_workflow_var.set("Unknown")
            self.ci_pin_var.set("—")
            self.ci_pr_status_var.set("—")
        elif caller.ownership == "absent":
            self.ci_workflow_var.set("Absent (.github/workflows/riri-ai-slices.yml)")
            self.ci_pin_var.set("Bundled v4.0.74 on install")
            self.ci_pr_status_var.set("Available on install")
        elif caller.ownership == "legacy_riri_standalone":
            self.ci_workflow_var.set("Legacy v4.0.69 standalone (ready to migrate)")
            self.ci_pin_var.set("Standalone (upgrade to v4.0.74)")
            self.ci_pr_status_var.set("Available after migration")
        elif caller.ownership == "riri_canonical_active":
            self.ci_workflow_var.set(f"Canonical active (branch: {caller.branch})")
            pin_short = caller.pin[:12]
            note = caller.comment.strip() or "(no comment)"
            warn = f" [{'; '.join(caller.warnings)}]" if caller.warnings else ""
            self.ci_pin_var.set(f"{pin_short} {note}{warn}")
            if caller.settings and caller.settings.pr_mirrors_enabled:
                self.ci_pr_status_var.set("Enabled (pr<N>-ai-slices, auto-delete on close)")
            else:
                self.ci_pr_status_var.set("Disabled" + (" (manual teardown input retained)" if caller.manual_pr else ""))
        elif caller.ownership == "riri_canonical_paused":
            branch = caller.branch or repo.default_branch or "<default_branch>"
            self.ci_workflow_var.set(
                f"Paused locally — commit and push to {branch} to apply on GitHub"
            )
            pin_short = caller.pin[:12]
            note = caller.comment.strip() or "(no comment)"
            warn = f" [{'; '.join(caller.warnings)}]" if caller.warnings else ""
            self.ci_pin_var.set(f"{pin_short} {note}{warn}")
            if caller.settings and caller.settings.pr_mirrors_enabled:
                self.ci_pr_status_var.set("Paused with workflow (will restore on Resume)")
            else:
                self.ci_pr_status_var.set("Disabled")
        else:
            self.ci_workflow_var.set(f"Custom / unowned (blocked: {caller.reason})")
            self.ci_pin_var.set("—")
            self.ci_pr_status_var.set("—")

        self.ci_git_sync_var.set(repo.sync)
        if repo.mirrors is None:
            self.ci_mirrors_var.set("Unknown (offline or probe failed)")
        elif repo.mirrors == ():
            self.ci_mirrors_var.set("Absent (verified)")
        else:
            self.ci_mirrors_var.set(", ".join(repo.mirrors))

        blocked_ignores = [c for c in repo.ignores if c.blocked]
        local_excludes = [c for c in repo.ignores if c.local_only]
        if blocked_ignores:
            self.ci_gitignore_var.set(
                f"Blocked by .gitignore ({len(blocked_ignores)} target(s); reviewed exception offered on write)"
            )
        elif local_excludes:
            self.ci_gitignore_var.set("Local .git/info/exclude hit (not committed; .gitignore unchanged)")
        elif repo.ignores:
            self.ci_gitignore_var.set("Visible (all targets unignored)")
        else:
            self.ci_gitignore_var.set("Unknown")

        if repo.legacy:
            self.ci_legacy_var.set(", ".join(f"{n} ({st})" for n, st in repo.legacy))
        else:
            self.ci_legacy_var.set("None")

        if repo.warnings:
            self.ci_notice.set("warning", " | ".join(repo.warnings))

    def _invalidate_ci_preview_and_secret_ack(self, *, preserve_warning: bool = True) -> None:
        self._ci_preview_binding = None
        self._ci_secret_ack_binding = None
        self.ci_secret_ack.set(False)
        if hasattr(self, "ci_preview_box"):
            self.ci_preview_box.grid_remove()
        for var in self.ci_preview_metrics.values():
            var.set("—")
        self.ci_preview_note.set("")
        if preserve_warning and (self._ci_secret_warnings or self._ci_secret_stale_obligation):
            self._ci_secret_stale_obligation = True
            if hasattr(self, "ci_secret_label"):
                self.ci_secret_label.configure(
                    text=(
                        "SECRET-PATTERN WARNING (stale): Settings changed or preview did not complete. "
                        "Run a fresh complete Preview Slices before writing."
                    )
                )
            if hasattr(self, "ci_secret_ack_check"):
                self.ci_secret_ack_check.configure(state="disabled")
            if hasattr(self, "ci_secret_frame"):
                self.ci_secret_frame.grid()
        else:
            self._ci_secret_warnings = []
            self._ci_secret_stale_obligation = False
            if hasattr(self, "ci_secret_frame"):
                self.ci_secret_frame.grid_remove()

    def _on_ci_config_changed(self, *_args: Any) -> None:
        if self._ci_suppress_dirty:
            return
        self._invalidate_ci_preview_and_secret_ack(preserve_warning=True)
        self._refresh_ci_capabilities()

    def _toggle_ci_budgets(self) -> None:
        expanded = not self.ci_budgets_expanded.get()
        self.ci_budgets_expanded.set(expanded)
        if expanded:
            self.ci_budgets_frame.grid()
            self.ci_budgets_toggle_btn.configure(text="Hide Slice Budgets (Omitted when default)")
        else:
            self.ci_budgets_frame.grid_remove()
            self.ci_budgets_toggle_btn.configure(text="Show Slice Budgets (Omitted when default)")
        self._schedule_geometry_floor_update()

    def _ci_secret_ack_toggled(self) -> None:
        if self.ci_secret_ack.get() and self._ci_preview_binding is not None:
            digest = hashlib.sha256(
                json.dumps(self._ci_secret_warnings, sort_keys=True).encode("utf-8")
            ).hexdigest()
            self._ci_secret_ack_binding = (*self._ci_preview_binding, digest)
        else:
            self._ci_secret_ack_binding = None
        self._refresh_ci_capabilities()

    def _is_ci_secret_acked(self) -> bool:
        if not self._ci_secret_warnings:
            return False
        if not self.ci_secret_ack.get() or self._ci_secret_ack_binding is None or self._ci_preview_binding is None:
            return False
        digest = hashlib.sha256(
            json.dumps(self._ci_secret_warnings, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return self._ci_secret_ack_binding == (*self._ci_preview_binding, digest)

    def _refresh_ci_capabilities(self) -> None:
        if not hasattr(self, "ci_primary_btn"):
            return
        action_bar = getattr(self, "ci_actions_bar", None)
        previous_action_labels = (
            tuple(str(widget.cget("text")) for widget in action_bar._items)
            if action_bar is not None else ()
        )
        repo = self._ci_repo
        unsaved = False
        try:
            settings = self._ci_settings_from_ui()
            if repo and repo.caller and repo.caller.settings is not None:
                unsaved = settings != repo.caller.settings
                self.ci_sync_badge.set(
                    "Unsaved edits" if (unsaved or self.ci_update_pin.get()) else "Synced with .yml"
                )
            elif repo and repo.caller:
                self.ci_sync_badge.set(
                    "Unsaved (not installed)" if repo.caller.ownership == "absent" else "Migration ready"
                )
        except Exception as exc:
            self.ci_sync_badge.set(f"Invalid setting: {exc}")
            unsaved = True

        caps = compute_ci_capabilities(
            repo,
            explicit_branch=self.ci_explicit_branch.get(),
            unsaved_edits=unsaved,
            update_pin=bool(self.ci_update_pin.get()),
            secret_warning_count=len(self._ci_secret_warnings),
            secret_acked=self._is_ci_secret_acked(),
            stale_previously_warned=bool(self._ci_secret_stale_obligation),
            busy=bool(self.busy),
            mutating=bool(self._ci_mutation_active),
        )
        self.ci_primary_btn.configure(
            text=caps["primary_label"],
            state="normal" if caps["primary_enabled"] else "disabled",
        )
        self.ci_secondary_trigger_btn.configure(
            text=caps["secondary_trigger_label"],
            state="normal" if caps["secondary_trigger_enabled"] else "disabled",
        )
        self.ci_uninstall_btn.configure(state="normal" if caps["uninstall_enabled"] else "disabled")
        self.ci_preview_btn.configure(state="normal" if caps["preview_enabled"] else "disabled")
        self.ci_clean_legacy_btn.configure(state="normal" if caps["clean_legacy_enabled"] else "disabled")
        self.ci_preview_yaml_btn.configure(state="normal" if (repo and repo.root is not None) else "disabled")
        self.ci_copy_cli_btn.configure(state="normal" if caps["can_copy_cli"] else "disabled")
        self.ci_copy_prompt_btn.configure(state="normal" if caps["handoff_helpers_enabled"] else "disabled")
        self.ci_copy_map_btn.configure(state="normal" if caps["handoff_helpers_enabled"] else "disabled")
        if self.ci_cancel_button is not None:
            self.ci_cancel_button.configure(state="normal" if caps["cancel_enabled"] else "disabled")
        if caps["pin_upgrade_available"]:
            self.ci_pin_upgrade_check.grid()
        else:
            self.ci_pin_upgrade_check.grid_remove()
        if action_bar is not None:
            current_action_labels = tuple(str(widget.cget("text")) for widget in action_bar._items)
            if current_action_labels != previous_action_labels:
                action_bar.relayout()

    def _ci_copy_with_feedback(
        self,
        title: str,
        text: str,
        button: Optional[ttk.Button] = None,
    ) -> bool:
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.root.update_idletasks()
            self.status.set(f"Copied {title} to clipboard (zero repository files modified).")
            self._log(f"[CI] Copied {title} to clipboard.")
            if button is not None:
                original = str(button.cget("text"))
                if original != "Copied ✓":
                    self.toast.flash_button(button, original)
            return True
        except tk.TclError:
            self.status.set(f"Clipboard unavailable; opened selectable copy dialog for {title}.")
            self._show_selectable_copy_dialog(title, text)
            return False

    def _show_selectable_copy_dialog(self, title: str, text: str) -> None:
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.transient(self.root)
        frame = ttk.Frame(dialog, padding=10)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame,
            text="Clipboard is unavailable. Select and copy the text below manually; no files were modified.",
            wraplength=560,
            justify="left",
        ).pack(anchor="w", pady=(0, 6))
        text_box = tk.Text(frame, width=78, height=14, wrap="word")
        text_box.insert("1.0", text)
        text_box.tag_add("sel", "1.0", "end-1c")
        text_box.configure(state="disabled")
        text_box.pack(fill="both", expand=True)
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(8, 0))

        def _select_all() -> None:
            text_box.configure(state="normal")
            text_box.tag_add("sel", "1.0", "end-1c")
            text_box.configure(state="disabled")
            text_box.focus_set()

        ttk.Button(buttons, text="Select All", command=_select_all).pack(side="left")
        ttk.Button(buttons, text="Close", command=dialog.destroy).pack(side="right")

    def _ci_preview_yaml(self) -> None:
        repo = self._ci_repo
        if repo is None or repo.root is None or repo.caller is None:
            self.ci_notice.set("warning", "Inspect a repository first.")
            return
        from .repo_ci_workflow import WorkflowError, render_workflow

        try:
            settings = self._ci_settings_from_ui()
            action = (
                "install" if repo.caller.ownership == "absent"
                else ("migrate" if repo.caller.ownership == "legacy_riri_standalone" else "update")
            )
            branch = repo.default_branch or self.ci_explicit_branch.get().strip()
            rendered = render_workflow(
                repo.caller, action, branch, settings, update_pin=bool(self.ci_update_pin.get()),
            ).decode("utf-8-sig")
        except WorkflowError as exc:
            self.ci_notice.set("error", str(exc))
            return
        self._show_selectable_copy_dialog("YAML Preview (Read-Only)", rendered)

    def _ci_copy_cli_command(self) -> None:
        repo = self._ci_repo
        if repo is None or repo.root is None:
            self.ci_notice.set("warning", "Select a folder first.")
            return
        from .repo_ci_workflow import WorkflowError, build_cli_command

        raw_profile = self._slot_raw_repo[self.active_profile] if 0 <= self.active_profile < len(self._slot_raw_repo) else {}
        ci_enabled = bool(repo.caller and repo.caller.ownership in {"riri_canonical_active", "riri_canonical_paused"})
        try:
            guidance = build_cli_command(repo.root, raw_profile, ci_enabled=ci_enabled)
        except WorkflowError as exc:
            self.ci_notice.set("error", f"Legacy profile value cannot be turned into a CLI option: {exc}")
            return
        if guidance.warning:
            self.ci_notice.set("warning", guidance.warning)
        self._ci_copy_with_feedback("CLI --repo-mode Command", guidance.command, self.ci_copy_cli_btn)

    def _ci_copy_ai_prompt(self) -> None:
        repo = self._ci_repo
        if repo is None or not repo.slug:
            self.ci_notice.set("warning", "A validated GitHub repository is required.")
            return
        from .repo_ci_workflow import WorkflowError, ai_prompt

        pr_on = bool(
            repo.caller and repo.caller.settings and repo.caller.settings.pr_mirrors_enabled
        ) or bool(self.ci_pr_mirrors.get())
        try:
            text = ai_prompt(repo.slug, pr_mirrors_enabled=pr_on)
        except WorkflowError as exc:
            self.ci_notice.set("error", str(exc))
            return
        self._ci_copy_with_feedback("AI Prompt", text, self.ci_copy_prompt_btn)

    def _ci_copy_map_url(self) -> None:
        repo = self._ci_repo
        if repo is None or not repo.slug:
            self.ci_notice.set("warning", "A validated GitHub repository is required.")
            return
        from .repo_ci_workflow import WorkflowError, map_url

        try:
            url = map_url(repo.slug)
        except WorkflowError as exc:
            self.ci_notice.set("error", str(exc))
            return
        self._ci_copy_with_feedback("00_MAP.md URL", url, self.ci_copy_map_btn)

    def _ci_copy_post_write_git(self) -> None:
        text = self.ci_post_write_text.get()
        if text:
            self._ci_copy_with_feedback("Git commands", text, self.ci_copy_git_btn)

    def _ci_open_actions_for_slug(self, slug: str) -> None:
        from .repo_ci_workflow import WorkflowError, _slug

        try:
            clean_slug = _slug(slug)
        except WorkflowError as exc:
            self.ci_notice.set("error", str(exc))
            return
        import webbrowser

        webbrowser.open(f"https://github.com/{clean_slug}/actions")

    def _ci_open_actions_current(self) -> None:
        if self._ci_repo and self._ci_repo.slug:
            self._ci_open_actions_for_slug(self._ci_repo.slug)

    def _ci_preview_slices(self) -> None:
        if self._closing or self.busy or self._ci_mutation_active:
            return
        repo = self._ci_repo
        if repo is None or repo.root is None:
            self.ci_notice.set("warning", "Select and inspect a Git repository first.")
            return
        from .repo_ci_workflow import WorkflowError, build_ci_preview_argv

        try:
            settings = self._ci_settings_from_ui()
            argv = build_ci_preview_argv(repo.root, settings)
        except WorkflowError as exc:
            self.ci_notice.set("error", str(exc))
            return
        self._invalidate_ci_preview_and_secret_ack(preserve_warning=True)
        self.ci_notice.clear()
        settings_key = self._ci_settings_key(settings)
        gen = self._ci_generation
        root_str = str(repo.root)
        self._run_engine(
            argv,
            "ci_preview",
            workspace="ci",
            ci_generation=gen,
            ci_root=root_str,
            ci_settings_key=settings_key,
        )

    def _show_ci_preview(self, plan: Mapping[str, Any], settings_key: str) -> None:
        repo = self._ci_repo
        if repo is None or repo.root is None:
            return
        try:
            current_key = self._ci_settings_key(self._ci_settings_from_ui())
        except Exception:
            return
        if current_key != settings_key:
            self._invalidate_ci_preview_and_secret_ack(preserve_warning=True)
            return
        view = plan_to_estimate_view(plan)
        repo_canon = _canonical_path_str(repo.root)
        self._ci_preview_binding = (self._ci_generation, str(repo.root), settings_key) if view["inventory_complete"] else None
        self.ci_preview_metrics["selected"].set(
            f"{view['selected_file_count']:,}" if "selected_file_count" in plan else "Unavailable"
        )
        self.ci_preview_metrics["split"].set(
            f"{view['split_file_count']:,}" if "split_file_count" in plan else "Unavailable"
        )
        self.ci_preview_metrics["parts"].set(
            f"~{view['projected_parts']:,}" if "projected_parts" in plan else "Unavailable"
        )
        self.ci_preview_metrics["tokens"].set(
            f"~{view['estimated_tokens']:,}" if view["estimated_tokens"] is not None else "Unavailable"
        )
        if not view["inventory_complete"]:
            self.ci_preview_box.configure(text="CI Slices Preview (Incomplete — Truncated)")
            trunc = ", ".join(str(r) for r in view["truncation_reasons"]) or "inventory incomplete"
            self.ci_notice.set("warning", f"CI Preview did not complete full inventory ({trunc}).")
        else:
            self.ci_preview_box.configure(text="CI Slices Preview (Read-Only Dry Run)")
        notes = [
            "Local working-tree preview — GitHub Actions runs on the pushed default branch (or PR head).",
            f"Inventory: {'complete' if view['inventory_complete'] else 'incomplete'}.",
        ]
        if view["truncation_reasons"]:
            notes.append("Truncation: " + ", ".join(str(r) for r in view["truncation_reasons"]) + ".")
        if view["confirmation_reasons"]:
            notes.append("Broad-run notes: " + ", ".join(str(r) for r in view["confirmation_reasons"]) + ".")
        if view["requires_untracked_opt_in"]:
            notes.append("Untracked/global ignore uncertainty detected.")
        if repo.legacy_state != "none":
            notes.append(f"Existing local handoff state: {repo.legacy_state}.")
        self.ci_preview_note.set(" ".join(notes))
        self.ci_preview_box.grid()

        secrets = list(view.get("secret_warnings", []))
        self._ci_secret_ack_binding = None
        self.ci_secret_ack.set(False)
        if secrets:
            self._ci_secret_warnings = secrets
            self._ci_secret_repo_root = repo_canon
            self._ci_secret_stale_obligation = not view["inventory_complete"]
            if view["inventory_complete"]:
                self.ci_secret_label.configure(
                    text=f"SECRET-PATTERN WARNING: {len(secrets)} match(es) detected in candidate files. Review paths before publishing."
                )
                if hasattr(self, "ci_secret_ack_check"):
                    self.ci_secret_ack_check.configure(state="normal")
            else:
                self.ci_secret_label.configure(
                    text=(
                        f"SECRET-PATTERN WARNING ({len(secrets)} match(es); incomplete inventory): "
                        "Run a complete Preview Slices before publishing."
                    )
                )
                if hasattr(self, "ci_secret_ack_check"):
                    self.ci_secret_ack_check.configure(state="disabled")
            self.ci_secret_frame.grid()
        elif view["inventory_complete"]:
            self._ci_secret_warnings = []
            self._ci_secret_stale_obligation = False
            self._ci_secret_repo_root = repo_canon
            if hasattr(self, "ci_secret_ack_check"):
                self.ci_secret_ack_check.configure(state="normal")
            self.ci_secret_frame.grid_remove()
        else:
            # Incomplete preview with 0 new matches must never clear a prior warning obligation.
            if getattr(self, "_ci_secret_stale_obligation", False) or self._ci_secret_warnings:
                self._ci_secret_stale_obligation = True
                if hasattr(self, "ci_secret_ack_check"):
                    self.ci_secret_ack_check.configure(state="disabled")
                self.ci_secret_frame.grid()
            else:
                self.ci_secret_frame.grid_remove()

        # Read-only off-thread doc-banner check with immutable dispatch snapshot
        repo_root = repo.root
        banner_gen = self._ci_generation
        banner_root = repo_canon
        banner_settings_key = settings_key

        def banner_worker() -> None:
            try:
                res = check_repo_doc_banners(repo_root, "ai-code-slices")
                self.messages.put(("ci_doc_banner_done", (banner_gen, banner_root, banner_settings_key, res)))
            except Exception:
                pass

        threading.Thread(target=banner_worker, daemon=True).start()
        self.status.set(
            f"CI Preview complete: {view['selected_file_count']:,} selected · "
            f"{view['split_file_count']:,} split · ~{view['projected_parts']:,} parts."
        )
        self._refresh_ci_capabilities()

    def _ci_show_secret_paths(self) -> None:
        if not self._ci_secret_warnings:
            return
        lines = []
        for item in self._ci_secret_warnings[:100]:
            if isinstance(item, Mapping):
                path = item.get("canonical_path", "(unknown)")
                line = item.get("line", "?")
                pattern = item.get("pattern_name", "pattern")
                lines.append(f"{path}:{line}  [{pattern}]")
        if len(self._ci_secret_warnings) > 100:
            lines.append(f"... and {len(self._ci_secret_warnings) - 100} more")
        self._show_selectable_copy_dialog(
            "Secret-Pattern Warning Paths (Contents Redacted)",
            "\n".join(lines),
        )

    def _ci_primary_clicked(self) -> None:
        repo = self._ci_repo
        if repo is None or repo.caller is None:
            return
        ownership = repo.caller.ownership
        action = (
            "install" if ownership == "absent"
            else ("migrate" if ownership == "legacy_riri_standalone" else "update")
        )
        self._start_ci_plan(action)

    def _ci_secondary_trigger_clicked(self) -> None:
        repo = self._ci_repo
        if repo is None or repo.caller is None:
            return
        action = "resume" if repo.caller.paused else "pause"
        self._start_ci_plan(action)

    def _build_ci_identity(
        self,
        op_id: int,
        repo: "Repository",
        settings_key: str,
    ) -> _CIOperationIdentity:
        assert repo.root is not None
        raw_wf = repo.caller.raw if repo.caller is not None else None
        return _CIOperationIdentity(
            operation_id=op_id,
            workspace="ci",
            repo_generation=self._ci_generation,
            canonical_root=_canonical_path_str(repo.root),
            settings_fingerprint=settings_key,
            workflow_baseline_hash=_workflow_baseline_hash(raw_wf),
        )

    def _ci_identity_matches(
        self,
        identity: _CIOperationIdentity,
        *,
        check_settings: bool = True,
    ) -> bool:
        if getattr(self, "_closing", False) or getattr(self, "active_workspace", "ci") != identity.workspace:
            return False
        if self._ci_generation != identity.repo_generation:
            return False
        repo = getattr(self, "_ci_repo", None)
        if repo is None or repo.root is None:
            return False
        if _canonical_path_str(repo.root) != identity.canonical_root:
            return False
        raw_path = self.ci_repo_path.get().strip().strip('"')
        if raw_path and _canonical_path_str(raw_path) != identity.canonical_root:
            return False
        raw_wf = repo.caller.raw if repo.caller is not None else None
        if _workflow_baseline_hash(raw_wf) != identity.workflow_baseline_hash:
            return False
        if check_settings:
            try:
                current_key = self._ci_settings_key(self._ci_settings_from_ui())
            except Exception:
                return False
            if current_key != identity.settings_fingerprint:
                return False
        return True

    def _start_ci_plan(self, action: str) -> None:
        if self._closing or self.busy or self._ci_mutation_active:
            return
        repo = self._ci_repo
        if repo is None or repo.root is None:
            self.ci_notice.set("warning", "Select a Git repository first.")
            return
        from .repo_ci_workflow import WorkflowError, plan_workflow

        try:
            settings = (
                repo.caller.settings
                if action in {"pause", "resume"} and repo.caller and repo.caller.settings is not None
                else self._ci_settings_from_ui()
            )
            ui_settings_key = self._ci_settings_key(self._ci_settings_from_ui()) if action not in {"pause", "resume"} else self._ci_settings_key(settings)
        except WorkflowError as exc:
            self.ci_notice.set("error", str(exc))
            return

        if action in {"install", "update", "migrate", "resume"} and (
            self._ci_secret_stale_obligation or (self._ci_secret_warnings and not self._is_ci_secret_acked())
        ):
            self.ci_notice.set("warning", "Resolve and acknowledge secret-pattern warnings from a complete CI Preview before writing the workflow.")
            return

        explicit_branch = self.ci_explicit_branch.get().strip()
        update_pin = bool(self.ci_update_pin.get()) if action == "update" else False
        fix_ignore = action in {"install", "update", "migrate", "resume"} and any(c.blocked for c in repo.ignores)
        op_id = self._next_operation_id()
        identity = self._build_ci_identity(op_id, repo, ui_settings_key)
        self._active_operation_id = op_id
        cancel = self._register_cancel_event(threading.Event())
        self._ci_cancel_event = cancel
        self._set_busy(True)
        self.status.set(f"Planning {action} in the background...")

        def worker() -> None:
            status_tag = "FAILED"
            outcome_payload: Any = "Workflow planning failed unexpectedly."
            try:
                plan = plan_workflow(
                    repo,
                    action,
                    settings,
                    explicit_branch=explicit_branch,
                    update_pin=update_pin,
                    fix_ignore=fix_ignore,
                    cancel=cancel,
                )
                if cancel.is_set():
                    status_tag = "CANCELLED"
                    outcome_payload = None
                else:
                    status_tag = "SUCCESS"
                    outcome_payload = plan
            except InterruptedError:
                status_tag = "CANCELLED"
                outcome_payload = None
            except Exception as exc:
                status_tag = "CANCELLED" if cancel.is_set() else "FAILED"
                outcome_payload = None if status_tag == "CANCELLED" else str(exc)
            finally:
                self._discard_cancel_event(cancel)
                self.messages.put(("ci_plan_outcome", (identity, status_tag, outcome_payload, repo, cancel)))

        threading.Thread(target=worker, daemon=True).start()

    def _present_plan_sheet(
        self,
        gen: int,
        plan: "WorkflowPlan",
        repo: "Repository",
        *,
        identity: Optional[_CIOperationIdentity] = None,
        cancel: Optional[threading.Event] = None,
    ) -> None:
        if (cancel is not None and cancel.is_set()) or gen != self._ci_generation or self._closing:
            self.ci_notice.set("warning", "Repository or settings changed or operation cancelled before review. Plan discarded.")
            return
        if identity is not None and not self._ci_identity_matches(
            identity, check_settings=(plan.action not in {"pause", "resume"}),
        ):
            self.ci_notice.set("warning", "Repository or settings changed before review. Plan discarded.")
            return
        from .repo_ci_workflow import DEFAULT_WORKFLOW_PIN_SHA, DEFAULT_WORKFLOW_PIN_TAG

        if plan.action in {"install", "migrate"} or (hasattr(self, "ci_update_pin") and self.ci_update_pin.get()):
            pin_summary = f"{DEFAULT_WORKFLOW_PIN_SHA[:12]} ({DEFAULT_WORKFLOW_PIN_TAG})"
        elif repo.caller and repo.caller.pin:
            pin_summary = f"Preserved {repo.caller.pin[:12]} {repo.caller.comment.strip()}"
        else:
            pin_summary = DEFAULT_WORKFLOW_PIN_TAG

        sheet = PlanSheet(self.root, plan, pin_summary=pin_summary)
        self.root.wait_window(sheet)
        if not sheet.approved:
            self.status.set("Workflow change declined; no files were written.")
            return
        if (cancel is not None and cancel.is_set()) or gen != self._ci_generation or self._closing:
            self.ci_notice.set("warning", "Repository or settings changed during review; stale plan refused.")
            return
        if identity is not None and (
            not self._ci_identity_matches(identity, check_settings=(plan.action not in {"pause", "resume"}))
            or _canonical_path_str(sheet.plan.root) != identity.canonical_root
            or _workflow_baseline_hash(sheet.plan.workflow.before) != identity.workflow_baseline_hash
        ):
            self.ci_notice.set("warning", "Repository or settings changed during review; stale plan refused.")
            return
        if identity is not None:
            self._apply_reviewed_ci_plan(gen, sheet.plan, identity=identity)
        else:
            self._apply_reviewed_ci_plan(gen, sheet.plan)

    def _apply_reviewed_ci_plan(
        self,
        gen: int,
        plan: "WorkflowPlan",
        *,
        identity: Optional[_CIOperationIdentity] = None,
    ) -> None:
        if getattr(self, "_closing", False) or self._ci_mutation_active or gen != self._ci_generation:
            self.ci_notice.set("warning", "Plan is stale; refresh and review again.")
            return
        if identity is not None and not self._ci_identity_matches(
            identity, check_settings=(plan.action not in {"pause", "resume"}),
        ):
            self.ci_notice.set("warning", "Plan identity is stale; refresh and review again.")
            return
        op_id = self._next_operation_id() if hasattr(self, "_next_operation_id") else 1
        if hasattr(self, "_active_operation_id"):
            self._active_operation_id = op_id
        cancel = threading.Event()
        if hasattr(self, "_register_cancel_event"):
            self._register_cancel_event(cancel)
        self._ci_cancel_event = cancel
        self._ci_mutation_active = True
        self._set_busy(True)
        self.status.set(f"Applying {plan.action}...")

        def worker() -> None:
            from .repo_ci_workflow import apply_plan

            status_tag = "FAILED"
            err_msg = "Workflow update failed unexpectedly."
            partial = ""
            try:
                apply_plan(plan, cancel=cancel)
                status_tag = "SUCCESS"
            except InterruptedError:
                status_tag = "CANCELLED"
            except Exception as exc:
                status_tag = "FAILED"
                if plan.exceptions is not None:
                    try:
                        exc_path = plan.exceptions.path
                        wf_path = plan.workflow.path
                        exc_now = exc_path.read_bytes() if os.path.lexists(exc_path) else None
                        wf_now = wf_path.read_bytes() if os.path.lexists(wf_path) else None
                        if exc_now != plan.exceptions.before and wf_now == plan.workflow.before:
                            partial = (
                                f" Partial update: {exc_path.name} was updated, "
                                f"while {wf_path.name} remained unchanged."
                            )
                    except OSError:
                        pass
                err_msg = f"{exc}{partial}"
            finally:
                if hasattr(self, "_discard_cancel_event"):
                    self._discard_cancel_event(cancel)
                if status_tag == "SUCCESS":
                    self.messages.put(("ci_apply_done", (gen, plan, op_id, status_tag)))
                elif status_tag == "CANCELLED":
                    self.messages.put(("ci_apply_cancelled", (gen, op_id, status_tag)))
                else:
                    self.messages.put(("ci_apply_error", (gen, err_msg, op_id, status_tag, partial)))

        threading.Thread(target=worker, daemon=True).start()

    def _ci_uninstall(self) -> None:
        if self._closing or self.busy or self._ci_mutation_active:
            return
        repo = self._ci_repo
        if repo is None or repo.root is None or repo.caller is None:
            return
        gen = self._ci_generation
        identity = self._build_ci_identity(self._next_operation_id(), repo, "")

        def cancel_refresh() -> None:
            if self._uninstall_refresh_cancel is not None:
                self._uninstall_refresh_cancel.set()

        def refresh_mirrors(root: Path, cb: Callable[[Optional[tuple[str, ...]], str], None]) -> None:
            cancel_refresh()
            cancel = self._register_cancel_event(threading.Event())
            self._uninstall_refresh_cancel = cancel

            def worker() -> None:
                try:
                    from .repo_ci_workflow import inspect_repository

                    fresh = inspect_repository(root, cancel=cancel)
                    if cancel.is_set():
                        return
                    err = "" if fresh.mirrors is not None else "Could not verify remote mirrors."
                    self.messages.put(("ci_uninstall_mirrors", (gen, fresh.mirrors, err, cb)))
                except InterruptedError:
                    return
                except Exception as exc:
                    if not cancel.is_set():
                        self.messages.put(("ci_uninstall_mirrors", (gen, None, str(exc), cb)))
                finally:
                    self._discard_cancel_event(cancel)

            threading.Thread(target=worker, daemon=True).start()

        def apply_uninstall(repo_snapshot: "Repository") -> None:
            cancel_refresh()
            if self._closing or not self._ci_identity_matches(identity, check_settings=False):
                self.ci_notice.set("warning", "Repository state changed; reopen Uninstall after Refresh.")
                return
            from .repo_ci_workflow import plan_workflow

            op_id = self._next_operation_id()
            self._active_operation_id = op_id
            self._set_busy(True)
            self._ci_mutation_active = True
            self.status.set("Moving workflow to Recycle Bin...")

            def worker() -> None:
                from .repo_ci_workflow import apply_plan

                status_tag = "FAILED"
                u_plan: Any = None
                err_msg = "Uninstall failed unexpectedly."
                try:
                    u_plan = plan_workflow(repo_snapshot, "uninstall")
                    apply_plan(u_plan)
                    status_tag = "SUCCESS"
                except Exception as exc:
                    status_tag = "FAILED"
                    err_msg = str(exc)
                finally:
                    if status_tag == "SUCCESS":
                        self.messages.put(("ci_apply_done", (gen, u_plan, op_id, status_tag)))
                    else:
                        self.messages.put(("ci_apply_error", (gen, err_msg, op_id, status_tag, "")))

            threading.Thread(target=worker, daemon=True).start()

        sheet = UninstallPlanSheet(
            self.root,
            repo,
            explicit_branch=self.ci_explicit_branch.get(),
            copy_callback=self._ci_copy_with_feedback,
            open_actions_callback=self._ci_open_actions_for_slug,
            refresh_mirrors_callback=refresh_mirrors,
            apply_uninstall_callback=apply_uninstall,
            on_close_callback=cancel_refresh,
        )
        self.root.wait_window(sheet)

    def _ci_clean_legacy(self) -> None:
        if getattr(self, "_closing", False) or self.busy or self._ci_mutation_active:
            return
        repo = self._ci_repo
        if repo is None or repo.root is None or not repo.legacy:
            self.ci_notice.set("info", "No legacy local slice folders were detected.")
            return
        target_name, target_state = repo.legacy[0]
        if len(repo.legacy) > 1:
            chosen = self._choose_legacy_clean_target(repo.legacy)
            if chosen is None:
                return
            target_name, target_state = chosen
        target_path = repo.root / target_name
        preview_args = build_clean_engine_args(target_path, recycle_bin=True, dry_run=True)
        clean_args = build_clean_engine_args(target_path, recycle_bin=True, yes=True)
        op_id = self._next_operation_id() if hasattr(self, "_next_operation_id") else 0
        self.pending_clean = {
            "operation_id": op_id,
            "workspace": "ci",
            "generation": self._ci_generation,
            "repo_root": str(repo.root),
            "expected_target_root": str(target_path),
            "expected_delete_mode": "recycle_bin",
            "expected_mode": "repository_handoff",
            "clean_label": "ci_legacy_clean",
            "clean_args": clean_args,
            "tracked_warning": target_state == "tracked",
            "plan": None,
        }
        self._log(f"[CI CLEAN] Requesting verified CleanPlan for legacy '{target_name}' (Recycle Bin locked).")
        self._run_engine(
            preview_args,
            "ci_legacy_clean_preview",
            workspace="ci",
            ci_generation=self._ci_generation,
            ci_root=str(repo.root),
        )

    def _choose_legacy_clean_target(self, legacy: tuple[tuple[str, str], ...]) -> Optional[tuple[str, str]]:
        dialog = tk.Toplevel(self.root)
        dialog.withdraw()
        dialog.title("Choose Legacy Local Slice Folder")
        choice_var = tk.StringVar(value=legacy[0][0])
        selected: dict[str, Optional[tuple[str, str]]] = {"value": None}
        frame = ttk.Frame(dialog, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame,
            text="Select the exact legacy local folder to inspect and clean (Recycle Bin):",
            wraplength=460,
            justify="left",
        ).pack(anchor="w", pady=(0, 8))
        for name, state in legacy:
            ttk.Radiobutton(
                frame,
                text=f"{name}/ ({state})",
                variable=choice_var,
                value=name,
            ).pack(anchor="w", pady=2)
        btns = ttk.Frame(frame)
        btns.pack(fill="x", pady=(10, 0))

        def cancel() -> None:
            selected["value"] = None
            _release_modal_dialog(dialog)
            dialog.destroy()

        def ok() -> None:
            picked = choice_var.get()
            selected["value"] = next((item for item in legacy if item[0] == picked), None)
            _release_modal_dialog(dialog)
            dialog.destroy()

        dialog.protocol("WM_DELETE_WINDOW", cancel)
        dialog.bind("<Escape>", lambda _e: cancel())
        ttk.Button(btns, text="Cancel", command=cancel).pack(side="right")
        ttk.Button(btns, text="Inspect Target", style="Primary.TButton", command=ok).pack(side="right", padx=(0, 6))
        dialog.update_idletasks()
        x, y = _centered_window_origin(
            self.root.winfo_rootx(), self.root.winfo_rooty(),
            max(1, self.root.winfo_width()), max(1, self.root.winfo_height()),
            max(1, dialog.winfo_reqwidth()), max(1, dialog.winfo_reqheight()),
            dialog.winfo_screenwidth(), dialog.winfo_screenheight(),
        )
        dialog.geometry(f"+{x}+{y}")
        _present_modal_dialog(dialog, self.root)
        self.root.wait_window(dialog)
        return selected["value"]

    # ------------------------------------------------------------------
    # Logging, queue drain, and shutdown
    # ------------------------------------------------------------------

    def _log(self, text: str) -> None:
        try:
            self.history.append(str(text))
        except Exception as exc:
            self.messages.put(("history_error", str(exc)))

    def _save_log(self) -> None:
        initial_name = f"Riri-activity-{datetime.now().strftime('%Y%m%d-%H%M%S')}.log"
        destination = filedialog.asksaveasfilename(
            title="Save Riri activity log",
            defaultextension=".log",
            initialfile=initial_name,
            filetypes=[("Log files", "*.log"), ("Text files", "*.txt"), ("All files", "*.*")],
        )
        if not destination or self._log_exporting:
            return
        self._log_exporting = True
        if self.save_log_button is not None:
            self.save_log_button.configure(state="disabled")
        self.status.set("Exporting complete activity history...")

        def worker() -> None:
            try:
                with open(destination, "w", encoding="utf-8", newline="\n") as handle:
                    self.history.write_to(handle)
            except Exception as exc:
                self.messages.put(("log_export_error", (destination, str(exc))))
            else:
                self.messages.put(("log_export_done", destination))

        threading.Thread(target=worker, daemon=True).start()

    def _drain_messages(self) -> None:
        self._drain_after_id = None
        if self._closing:
            return
        self._drain_pending_messages()
        if self._startup_root_exists():
            self._drain_after_id = self._schedule_after(100, self._drain_messages)

    @staticmethod
    def _finish_busy_from_op(dashboard: Any, op_id: Optional[int]) -> None:
        if hasattr(dashboard, "_release_busy"):
            dashboard._release_busy(op_id)
        else:
            dashboard._set_busy(False)

    def _drain_pending_messages(self) -> None:
        if self._closing:
            return
        for _ in range(500):
            try:
                kind, payload = self.messages.get_nowait()
            except queue.Empty:
                break

            if kind in {"existing_output_confirmation", "open_folder_target", "process_done", "process_error"}:
                context = payload[0] if isinstance(payload, tuple) and payload else None
                if not self._run_context_is_current(context):
                    if (
                        kind in {"process_done", "process_error"}
                        and isinstance(context, tuple)
                        and self._active_run_context == context
                    ):
                        op_id = payload[7] if kind == "process_done" and len(payload) > 7 else (
                            payload[2] if kind == "process_error" and len(payload) > 2 else None
                        )
                        RiriDashboard._finish_busy_from_op(self, op_id)
                        self._active_run_context = None
                        self.pending_split_args = None
                        self.pending_existing_outputs = None
                        self.pending_clean = None
                        with self._process_lock:
                            if self._active_process_run_id == context[0]:
                                self._active_process = None
                                self._active_process_run_id = None
                            self._cancelled_runs.discard(context[0])
                        self.status.set("The operation ended for a workspace that has since changed; no results were applied.")
                    continue

            if kind == "engine_started":
                if self._run_context_is_current(payload):
                    self._apply_widget_states()
                    self._refresh_ci_capabilities()
            elif kind == "source_probe_done":
                token, raw, probed_kind, git_root = payload
                if token == self._source_probe_token and raw == self.source.get().strip().strip('"'):
                    self._source_kind = probed_kind
                    self._detected_git_root = str(git_root or "")
                    self._update_source_indicator()
                    self._update_extensions_summary()
                    self._apply_widget_states()
                    if self._detected_git_root:
                        self.git_hint_notice.set(
                            "info",
                            "Git repository detected. Switch to GitHub CI Mirror.",
                            action_text="Switch to GitHub CI Mirror",
                            action_cmd=self._switch_to_ci_from_hint,
                        )
                    else:
                        self.git_hint_notice.clear()
                    if self._pending_drop_raw == raw:
                        self._pending_drop_raw = None
                        if probed_kind == "missing":
                            self.status.set("Dropped source could not be found or accessed.")
                            self.local_notice.set("warning", f"Dropped source is not accessible: {raw}")
                        elif probed_kind == "file":
                            self.status.set(f"Loaded source file: {Path(raw).name}")
                            self._log(f"[DROP] FILE — {raw}")
                        else:
                            self.status.set(f"Loaded source folder: {Path(raw).name}")
                            self._log(f"[DROP] FOLDER — {raw}")
            elif kind == "estimate_done":
                if isinstance(payload, tuple) and len(payload) == 3:
                    op_id, _status_tag, result = payload
                else:
                    op_id, result = None, payload
                RiriDashboard._finish_busy_from_op(self, op_id)
                self._show_estimate(result)
            elif kind == "estimate_error":
                if isinstance(payload, tuple) and len(payload) == 3:
                    op_id, _status_tag, err_text = payload
                else:
                    op_id, err_text = None, payload
                RiriDashboard._finish_busy_from_op(self, op_id)
                self.status.set("Preview failed.")
                self._log(f"[ERROR] Estimate failed: {err_text}")
                self.local_notice.set("error", f"Preview failed: {err_text}")
            elif kind == "open_folder_target":
                _context, target = payload
                self.last_generated_folder = Path(str(target))
                if self.open_generated_button is not None and not self.busy:
                    self.open_generated_button.configure(state="normal")
            elif kind == "existing_output_confirmation":
                _context, confirmation = payload
                self.pending_existing_outputs = confirmation if isinstance(confirmation, dict) else {"paths": []}
            elif kind == "normal_join_preflight_done":
                if len(payload) == 4:
                    op_id, _status_tag, folder, refusal = payload
                else:
                    op_id = None
                    folder, refusal = payload
                RiriDashboard._finish_busy_from_op(self, op_id)
                if refusal:
                    self.local_notice.set("error", refusal)
                    self.status.set("Join refused: selected pack has no per-pack 1_MANIFEST.json.")
                    continue
                initial = Path(folder).name.removesuffix("_part").removesuffix(".parts")
                destination = filedialog.asksaveasfilename(title="Save reconstructed source as", initialfile=initial)
                if destination:
                    self._run_engine(["join", folder, "--output", destination], "join")
            elif kind == "ci_mru_loaded":
                self._ci_recent_repos = tuple(payload)
                if hasattr(self, "ci_mru_combo"):
                    self.ci_mru_combo.configure(values=self._ci_recent_repos)
            elif kind == "ci_inspect_done":
                gen, repo, recent = payload
                if gen != self._ci_generation:
                    continue
                new_canon = _canonical_path_str(repo.root) if repo.root is not None else ""
                (
                    self._ci_secret_warnings,
                    self._ci_secret_stale_obligation,
                    self._ci_secret_repo_root,
                    resolved_prior_warning,
                ) = _resolve_ci_secret_warning_obligation(
                    self._ci_secret_warnings,
                    self._ci_secret_stale_obligation,
                    getattr(self, "_ci_secret_repo_root", ""),
                    new_canon,
                )
                if resolved_prior_warning:
                    self._ci_secret_ack_binding = None
                    self.ci_secret_ack.set(False)
                    if hasattr(self, "ci_secret_frame"):
                        self.ci_secret_frame.grid_remove()
                self._ci_repo = repo
                if recent is not None:
                    self._ci_recent_repos = tuple(recent)
                    if hasattr(self, "ci_mru_combo"):
                        self.ci_mru_combo.configure(values=self._ci_recent_repos)
                self._hydrate_ci_from_repo(repo)
                self.status.set("Repository inspection complete.")
            elif kind == "ci_inspect_error":
                gen, err = payload
                if gen != self._ci_generation:
                    continue
                self._handle_ci_inspect_error(err)
            elif kind == "ci_doc_banner_done":
                if len(payload) == 4:
                    gen, banner_root, banner_settings_key, res = payload
                    repo = getattr(self, "_ci_repo", None)
                    cur_root = _canonical_path_str(repo.root) if repo is not None and repo.root is not None else ""
                    try:
                        cur_key = self._ci_settings_key(self._ci_settings_from_ui())
                    except Exception:
                        cur_key = ""
                    if (
                        gen == self._ci_generation
                        and cur_root == banner_root
                        and cur_key == banner_settings_key
                        and isinstance(res, Mapping)
                        and res.get("reminder")
                    ):
                        self._log(f"[CI] {res['reminder']}")
                else:
                    gen, res = payload
                    if gen == self._ci_generation and isinstance(res, Mapping) and res.get("reminder"):
                        self._log(f"[CI] {res['reminder']}")
            elif kind == "ci_plan_outcome":
                identity, status_tag, outcome_payload, repo, cancel = payload
                RiriDashboard._finish_busy_from_op(self, identity.operation_id)
                if status_tag == "CANCELLED" or cancel.is_set():
                    if identity.repo_generation == self._ci_generation:
                        self.status.set("Workflow planning cancelled.")
                    continue
                if status_tag == "FAILED":
                    if identity.repo_generation == self._ci_generation:
                        self.ci_notice.set("error", str(outcome_payload))
                        self.status.set("Could not prepare workflow plan.")
                    continue
                if not self._ci_identity_matches(
                    identity, check_settings=(outcome_payload.action not in {"pause", "resume"}),
                ):
                    self.ci_notice.set("warning", "Repository or settings changed before review. Plan discarded.")
                    continue
                self._present_plan_sheet(
                    identity.repo_generation, outcome_payload, repo, identity=identity, cancel=cancel,
                )
            elif kind == "ci_plan_ready":
                gen, plan, repo, _settings = payload
                RiriDashboard._finish_busy_from_op(self, None)
                if gen != self._ci_generation:
                    continue
                self._present_plan_sheet(gen, plan, repo)
            elif kind == "ci_plan_cancelled":
                gen = payload
                RiriDashboard._finish_busy_from_op(self, None)
                if gen == self._ci_generation:
                    self.status.set("Workflow planning cancelled.")
            elif kind == "ci_plan_error":
                gen, err = payload
                RiriDashboard._finish_busy_from_op(self, None)
                if gen == self._ci_generation:
                    self.ci_notice.set("error", err)
                    self.status.set("Could not prepare workflow plan.")
            elif kind == "ci_apply_done":
                if len(payload) == 4:
                    gen, plan, op_id, _status_tag = payload
                else:
                    gen, plan = payload
                    op_id = None
                self._ci_mutation_active = False
                RiriDashboard._finish_busy_from_op(self, op_id)
                if gen == self._ci_generation:
                    self._ci_secret_warnings = []
                    self._ci_secret_stale_obligation = False
                    if hasattr(self, "ci_secret_frame"):
                        self.ci_secret_frame.grid_remove()
                    if hasattr(self, "ci_partial_write_notice"):
                        self.ci_partial_write_notice.clear()
                    self._log(f"[CI] Applied {plan.action} locally for {plan.slug}.")
                    guidance = plan.post_write_commands()
                    if guidance:
                        self.ci_post_write_text.set(guidance)
                        self.ci_post_write_box.grid()
                    else:
                        self.ci_post_write_box.grid_remove()
                    self.status.set(f"Applied {plan.action} locally (Riri never commits or pushes).")
                    self._ci_refresh_repository(plan.root, remember=False, clear_post_write=False)
            elif kind == "ci_apply_cancelled":
                if isinstance(payload, tuple) and len(payload) == 3:
                    gen, op_id, _status_tag = payload
                else:
                    gen, op_id = payload, None
                self._ci_mutation_active = False
                RiriDashboard._finish_busy_from_op(self, op_id)
                if gen == self._ci_generation:
                    self.status.set("Cancelled before file modification.")
            elif kind == "ci_apply_error":
                if len(payload) == 5:
                    gen, err, op_id, _status_tag, partial = payload
                else:
                    gen, err = payload
                    op_id, partial = None, ""
                self._ci_mutation_active = False
                RiriDashboard._finish_busy_from_op(self, op_id)
                if gen == self._ci_generation:
                    if partial and hasattr(self, "ci_partial_write_notice"):
                        self.ci_partial_write_notice.set("error", err)
                    else:
                        self.ci_notice.set("error", err)
                    self.status.set("Workflow update failed.")
                    self._log(f"[ERROR] CI apply failed: {err}")
                    if self._ci_repo and self._ci_repo.root:
                        self._ci_refresh_repository(
                            self._ci_repo.root,
                            remember=False,
                            preserve_notices=True,
                            clear_post_write=False,
                        )
            elif kind == "ci_uninstall_mirrors":
                gen, mirrors, err, cb = payload
                if gen == self._ci_generation:
                    cb(mirrors, err)
            elif kind == "process_done":
                if len(payload) == 9:
                    context, label, code, repo_plan, clean_plan, cancelled, settings_key, op_id, _outcome = payload
                else:
                    context, label, code, repo_plan, clean_plan, cancelled, settings_key = payload
                    op_id = None
                RiriDashboard._finish_busy_from_op(self, op_id)
                self._active_run_context = None
                with self._process_lock:
                    if self._active_process_run_id == context[0]:
                        self._active_process = None
                        self._active_process_run_id = None
                    self._cancelled_runs.discard(context[0])
                if cancelled:
                    self.pending_split_args = None
                    self.pending_existing_outputs = None
                    self.pending_clean = None
                    if label == "ci_preview":
                        self._invalidate_ci_preview_and_secret_ack(preserve_warning=True)
                    self.status.set("Operation cancelled.")
                    self._log("[CANCEL] Operation stopped.")
                    continue
                if label == "ci_preview":
                    if code == 0 and isinstance(repo_plan, dict):
                        self._show_ci_preview(repo_plan, settings_key)
                    else:
                        self._invalidate_ci_preview_and_secret_ack(preserve_warning=True)
                        self.ci_notice.set(
                            "error",
                            f"CI Preview failed (exit code {code}) or returned an incomplete plan. Review the log drawer.",
                        )
                        self.status.set(f"CI Preview failed (exit code {code}).")
                elif label in {"clean_preview", "ci_legacy_clean_preview"}:
                    self._show_clean_preview(label, code, clean_plan)
                elif label in {"clean", "ci_legacy_clean"}:
                    self.pending_clean = None
                    if code == 0:
                        self.status.set("Clean completed.")
                        if label == "ci_legacy_clean" and self._ci_repo and self._ci_repo.root:
                            self._ci_refresh_repository(self._ci_repo.root, remember=False)
                    else:
                        notice = self.ci_notice if label == "ci_legacy_clean" else self.local_notice
                        notice.set("error", f"Clean returned exit code {code}. Review the log drawer.")
                        self.status.set(f"Clean finished with exit code {code}.")
                elif label == "split" and code == 3 and self.pending_split_args is not None:
                    action = self._ask_existing_output_action(self.pending_existing_outputs or {"paths": []})
                    split_args = self.pending_split_args
                    self.pending_split_args = None
                    self.pending_existing_outputs = None
                    if action == "purge":
                        self.last_generated_folder = None
                        if self.open_generated_button is not None:
                            self.open_generated_button.configure(state="disabled")
                        self._run_engine([*split_args, "--purge-existing"], "split")
                    elif action == "check":
                        self._run_engine([*split_args, "--check-integrity"], "integrity_check")
                    else:
                        self.status.set("Split cancelled; existing output was left untouched.")
                        self._log("[CANCEL] Existing split output was left unchanged.")
                else:
                    self.pending_split_args = None
                    self.pending_existing_outputs = None
                    if code == 0:
                        self.status.set(f"{label.replace('_', ' ').title()} finished.")
                    else:
                        self.status.set(f"{label.replace('_', ' ').title()} returned exit code {code}.")
                        self.local_notice.set("warning", f"{label.replace('_', ' ').title()} returned exit code {code}. Check the log drawer.")
                    self._log(f"[{label.upper()}] Exit code: {code}")
            elif kind == "history_error":
                if not self._history_error_reported:
                    self._history_error_reported = True
                    self.status.set("Activity history storage failed; exported log may be incomplete.")
                    self.local_notice.set("warning", f"Activity log spool warning: {payload}")
            elif kind == "log_export_done":
                self._log_exporting = False
                if self.save_log_button is not None:
                    self.save_log_button.configure(state="normal")
                self.status.set(f"Complete log saved: {payload}")
            elif kind == "log_export_error":
                destination, error = payload
                self._log_exporting = False
                if self.save_log_button is not None:
                    self.save_log_button.configure(state="normal")
                self.status.set("Could not export the complete activity log.")
                self.local_notice.set("error", f"Could not save log to {destination}: {error}")
            elif kind == "open_folder_done":
                self.status.set(f"Opened folder: {payload}")
            elif kind == "open_folder_error":
                self.status.set("Could not open folder.")
                self.local_notice.set("error", str(payload))
            elif kind == "process_error":
                if len(payload) == 4:
                    context, error, op_id, _outcome = payload
                else:
                    context, error = payload
                    op_id = None
                RiriDashboard._finish_busy_from_op(self, op_id)
                self._active_run_context = None
                self.pending_clean = None
                with self._process_lock:
                    cancelled = context[0] in self._cancelled_runs
                    self._cancelled_runs.discard(context[0])
                if cancelled:
                    self.pending_split_args = None
                    self.pending_existing_outputs = None
                    self.status.set("Operation cancelled.")
                    continue
                self.status.set("The operation could not be started.")
                self._log(f"[ERROR] Could not start operation: {error}")
                if context[1] == "ci":
                    self.ci_notice.set("error", str(error))
                else:
                    self.local_notice.set("error", str(error))

        try:
            records = self.history.read_new(limit=500)
            if self.log_drawer is not None:
                self.log_drawer.append_records(records)
        except Exception as exc:
            if not self._history_error_reported:
                self.messages.put(("history_error", str(exc)))

    def _close(self) -> None:
        if self._log_exporting:
            messagebox.showwarning(
                "Operation in Progress",
                "A log export is still running. Wait for it to finish before closing the application.",
            )
            return
        if self._ci_mutation_active:
            messagebox.showwarning(
                "Workflow Update in Progress",
                "An approved workflow file update is finishing. Wait for it to complete before closing.",
            )
            return
        if (
            self.profile_ready
            and self.profile_store_writable
            and self.local_profile_dirty
            and not self.default_preset_active
        ):
            try:
                self.profiles[self.active_profile] = self._capture_profile()
                save_store(
                    {"active_profile": self.active_profile, "profiles": self.profiles},
                    preserve_legacy_repo=True,
                )
                self.local_profile_dirty = False
            except OSError as exc:
                if not messagebox.askyesno(
                    "Profile Save Error",
                    f"Could not save the current profile:\n{exc}\n\nExit without saving?",
                ):
                    return
        self._destroy_window()


def main() -> None:
    from .bootstrap import apply_windows_tk_scaling, configure_windows_dpi_awareness

    configure_windows_dpi_awareness()
    startup_paths = sys.argv[1:]
    root = tk.Tk()
    apply_windows_tk_scaling(root)
    RiriDashboard(root, startup_paths)
    root.mainloop()


if __name__ == "__main__":
    main()
