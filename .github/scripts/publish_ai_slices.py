#!/usr/bin/env python3
"""Publish a Riri AI-slices handoff from a trusted reusable workflow."""

from __future__ import annotations

import base64
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, MutableMapping, Sequence
from urllib.parse import urlsplit


if sys.version_info < (3, 10):
    raise RuntimeError("publish_ai_slices.py requires Python 3.10 or newer")


TARGET_BRANCH = "ai-slices"
HANDOFF_DIR = "ai-code-slices"
ALLOWED_DOCS = frozenset({"README.md", "AGENTS.md"})
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
PR_NUMBER_RE = re.compile(r"^[1-9][0-9]{0,8}$")
PR_BRANCH_RE = re.compile(r"^pr[1-9][0-9]{0,8}-ai-slices$")
VALID_MODES = frozenset({"publish", "teardown"})
VALID_BANNERS = frozenset({"both", "readme", "agents", "off"})
CLI_FLAGS = [
    "--repo-mode",
    "--use-repo-root",
    "--confirm-broad-run",
    "--repo-handoff-dir=ai-code-slices",
]
MAX_IGNORE_PATTERNS = 128
MAX_IGNORE_PATTERN_CHARS = 512
INTEGER_BUDGETS = (
    ("max_lines", "INPUT_MAX_LINES", 50, 50000, 600, "--max-lines"),
    ("max_bytes", "INPUT_MAX_BYTES", 4096, 10485760, 65536, "--max-bytes"),
    ("max_tokens", "INPUT_MAX_TOKENS", 500, 500000, 9000, "--max-tokens"),
    ("threshold_lines", "INPUT_THRESHOLD_LINES", 1, 50000, 300, "--threshold-lines"),
    ("threshold_bytes", "INPUT_THRESHOLD_BYTES", 1024, 10485760, 32768, "--threshold-bytes"),
)
MAX_FILE_MB_ENV = "INPUT_MAX_FILE_MB"
MAX_FILE_MB_FLAG = "--max-file-mb"
DEFAULT_MAX_FILE_MB = "128"
INTEGER_RE = re.compile(r"^[1-9][0-9]*$")
MAX_FILE_MB_RE = re.compile(r"^(?:0|[1-9][0-9]*)(?:\.[0-9]{1,9})?$")
FORBIDDEN_RIRI_FLAGS = frozenset(
    {
        "--no-gitignore",
        "--include-untracked",
        "--include-sensitive",
        "--full-integrity",
        "--no-pack-manifest",
        "--force",
        "--on-collision",
        "--manual-repo-root",
        "--recover-orphans",
        "--parts",
        "--all-extensions",
        "--extensions",
        "--encoding",
        "--context-lines",
        "--no-recursive",
        "--no-root-pointer",
        "--map-hashes",
        "--purge-existing",
        "--confirm-existing",
        "--check-integrity",
        "--create-gitignore",
        "--output",
        "--extended-output",
        "--group-parts",
    }
)
TRAILERS_FORMAT = (
    "%(trailers:only=true,unfold=true,separator=%x00,key_value_separator=%x1f)"
)


class PublisherError(RuntimeError):
    """A fail-closed workflow refusal or failed Git/Riri operation."""


def parse_pr_number(value: str, label: str = "PR number") -> int:
    """Parse a positive, canonical PR number of at most nine digits."""
    if not PR_NUMBER_RE.fullmatch(value):
        raise PublisherError(f"{label} must match ^[1-9][0-9]{0,8}$.")
    return int(value)


def mirror_branch_for_pr(pr_number: int | None) -> str:
    """Return the mirror ref for the default branch or one PR."""
    if pr_number is None:
        return TARGET_BRANCH
    if isinstance(pr_number, bool) or not 1 <= pr_number <= 999_999_999:
        raise PublisherError("PR number must be between 1 and 999999999.")
    return f"pr{pr_number}-ai-slices"


@dataclass(frozen=True)
class PublishResult:
    mirror_sha: str
    source_sha: str
    tool_sha: str
    action_taken: str
    target_branch: str = TARGET_BRANCH


@dataclass(frozen=True)
class PublishConfig:
    mode: str
    banner: str
    default_branch: str
    source_sha: str
    target_branch: str
    pr_number: int | None
    live_source_ref: str
    checkout_branch: str
    patterns: tuple[str, ...]
    tool_sha: str
    max_lines: int | None
    max_bytes: int | None
    max_tokens: int | None
    threshold_lines: int | None
    threshold_bytes: int | None
    max_file_mb: str | None
    resolved_max_lines: int
    resolved_max_bytes: int
    resolved_max_tokens: int
    resolved_threshold_lines: int
    resolved_threshold_bytes: int
    resolved_max_file_mb: str


def _decode(value: bytes | str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def consume_token_and_scrub(environ: MutableMapping[str, str]) -> tuple[str, dict[str, str]]:
    """Read the workflow token once and remove token/Git config variables."""
    token = environ.get("GITHUB_TOKEN", "")
    clean = dict(environ)
    for key in tuple(clean):
        if key in {"GITHUB_TOKEN", "GH_TOKEN"} or key.startswith("GIT_CONFIG_"):
            clean.pop(key, None)
            environ.pop(key, None)
    return token, clean


def _validate_server_url(server_url: str) -> str:
    parsed = urlsplit(server_url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in server_url)
    ):
        raise PublisherError("GITHUB_SERVER_URL must be an HTTP(S) origin URL.")
    return server_url.rstrip("/")


def remote_git_environment(
    clean_env: Mapping[str, str], token: str, server_url: str
) -> dict[str, str]:
    """Build the transient per-process HTTP auth configuration for remote Git."""
    env = dict(clean_env)
    for key in tuple(env):
        if key in {"GITHUB_TOKEN", "GH_TOKEN"} or key.startswith("GIT_CONFIG_"):
            env.pop(key, None)
    url = _validate_server_url(server_url)
    basic = base64.b64encode(("x-access-token:" + token).encode("utf-8")).decode("ascii")
    env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": f"http.{url}/.extraheader",
            "GIT_CONFIG_VALUE_0": "",
            "GIT_CONFIG_KEY_1": f"http.{url}/.extraheader",
            "GIT_CONFIG_VALUE_1": f"AUTHORIZATION: basic {basic}",
        }
    )
    return env


def parse_ignore_patterns(raw: str, warn: Callable[[str], None] | None = None) -> list[str]:
    """Validate newline-delimited Riri ignore patterns."""
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    patterns: list[str] = []
    for line_number, raw_line in enumerate(normalized.split("\n"), start=1):
        if any(unicodedata.category(char) == "Cc" for char in raw_line):
            raise PublisherError(f"ignore_patterns line {line_number} contains a control character.")
        pattern = raw_line.strip()
        if not pattern:
            continue
        if len(raw_line) > MAX_IGNORE_PATTERN_CHARS:
            raise PublisherError(
                f"ignore_patterns line {line_number} exceeds "
                f"{MAX_IGNORE_PATTERN_CHARS} characters."
            )
        if pattern.startswith(("-", "!")):
            raise PublisherError(
                f"ignore_patterns line {line_number} may not begin with '-' or '!'."
            )
        if "," in pattern and warn is not None:
            warn(
                f"ignore_patterns line {line_number} contains a comma; patterns are newline-delimited, not comma-delimited."
            )
        patterns.append(pattern)
        if len(patterns) > MAX_IGNORE_PATTERNS:
            raise PublisherError(
                f"ignore_patterns may contain at most {MAX_IGNORE_PATTERNS} nonblank patterns."
            )
    return patterns


def config_hash(config: PublishConfig) -> str:
    payload = {
        "v": 2,
        "handoff_dir": HANDOFF_DIR,
        "target_branch": config.target_branch,
        "default_branch": config.default_branch,
        "inject_doc_banner": config.banner,
        "ignore_patterns": sorted(set(config.patterns)),
        "cli_flags": CLI_FLAGS,
        "budgets": {
            "max_lines": config.resolved_max_lines,
            "max_bytes": config.resolved_max_bytes,
            "max_tokens": config.resolved_max_tokens,
            "threshold_lines": config.resolved_threshold_lines,
            "threshold_bytes": config.resolved_threshold_bytes,
            "max_file_mb": config.resolved_max_file_mb,
        },
    }
    canonical = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _assert_safe_riri_argv(argv: Sequence[str]) -> None:
    """Fail closed if the publisher ever constructs an unsafe Riri option."""
    for argument in argv:
        for flag in FORBIDDEN_RIRI_FLAGS:
            if argument == flag or argument.startswith(flag + "="):
                raise PublisherError(f"Publisher argv contains forbidden Riri flag {flag}.")


class Publisher:
    def __init__(
        self,
        env: Mapping[str, str],
        token: str,
        runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
        output: Callable[[str], None] = print,
    ) -> None:
        self.env = dict(env)
        self.token = token
        self.runner = runner
        self.output = output
        self.root = Path(self.env.get("GITHUB_WORKSPACE") or os.getcwd()).resolve()
        self.server_url = _validate_server_url(self.env.get("GITHUB_SERVER_URL", "https://github.com"))
        self.remote_env = remote_git_environment(self.env, self.token, self.server_url)

    def _run(
        self,
        argv: Sequence[str],
        *,
        remote: bool = False,
        cwd: Path | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[bytes]:
        result = self.runner(
            list(argv),
            cwd=str(cwd or self.root),
            env=dict(self.remote_env if remote else self.env),
            capture_output=True,
            text=False,
            shell=False,
        )
        if check and result.returncode:
            detail = _decode(result.stderr).strip() or _decode(result.stdout).strip()
            if len(detail) > 1200:
                detail = detail[-1200:]
            raise PublisherError(
                f"Command failed ({result.returncode}): {shlex.join(list(argv))}"
                + (f"\n{detail}" if detail else "")
            )
        return result

    def git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
        return self._run(["git", *args], check=check)

    def remote_git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
        return self._run(["git", *args], remote=True, check=check)

    def _require_sha(self, value: str, label: str) -> str:
        if not SHA_RE.fullmatch(value):
            raise PublisherError(f"{label} must be a lowercase 40-character Git SHA.")
        return value

    def _validate_inputs(self) -> PublishConfig:
        mode = self.env.get("INPUT_MODE", "publish")
        if mode == "":
            raise PublisherError(
                'The mode input is empty; pass "mode: ${{ inputs.mode || \'publish\' }}".'
            )
        if mode not in VALID_MODES:
            raise PublisherError("mode must be exactly 'publish' or 'teardown'.")
        banner = self.env.get("INPUT_INJECT_DOC_BANNER", "both")
        if banner not in VALID_BANNERS:
            raise PublisherError("inject_doc_banner must be one of: both, readme, agents, off.")
        default_branch = self.env.get("DEFAULT_BRANCH", "")
        if (
            not default_branch
            or default_branch.startswith(("-", "refs/"))
            or ":" in default_branch
            or "*" in default_branch
            or any(char.isspace() or unicodedata.category(char) == "Cc" for char in default_branch)
        ):
            raise PublisherError("The repository default branch is not a safe Git branch name.")
        ref_check = self.git("check-ref-format", "--branch", default_branch, check=False)
        if ref_check.returncode != 0 or _decode(ref_check.stdout).strip() != default_branch:
            raise PublisherError("The repository default branch is not a valid Git branch name.")
        event_name = self.env.get("GITHUB_EVENT_NAME", "")
        ref = self.env.get("GITHUB_REF", "")
        expected_ref = f"refs/heads/{default_branch}"
        raw_input_pr = self.env.get("INPUT_PR_NUMBER", "")
        if raw_input_pr:
            input_pr_number = parse_pr_number(raw_input_pr, "INPUT_PR_NUMBER")
        else:
            input_pr_number = None

        target_branch = TARGET_BRANCH
        pr_number: int | None = None
        live_source_ref = expected_ref
        checkout_branch = default_branch
        source_sha: str

        if event_name == "push":
            if ref != expected_ref:
                raise PublisherError(
                    f"Refusing non-default branch ref {ref!r}; expected {expected_ref!r}."
                )
            if mode != "publish":
                raise PublisherError("mode: teardown is allowed only for workflow_dispatch.")
            if input_pr_number is not None:
                raise PublisherError("INPUT_PR_NUMBER is not allowed on push events.")
            source_sha = self._require_sha(self.env.get("GITHUB_SHA", ""), "github.sha")
        elif event_name == "workflow_dispatch":
            if ref != expected_ref:
                raise PublisherError(
                    f"Refusing non-default branch ref {ref!r}; expected {expected_ref!r}."
                )
            if input_pr_number is None:
                source_sha = self._require_sha(self.env.get("GITHUB_SHA", ""), "github.sha")
            else:
                if mode != "teardown":
                    raise PublisherError(
                        "workflow_dispatch with INPUT_PR_NUMBER is allowed only with mode: teardown."
                    )
                pr_number = input_pr_number
                target_branch = mirror_branch_for_pr(pr_number)
                live_source_ref = f"refs/pull/{pr_number}/head"
                checkout_branch = f"riri-pr-source-{pr_number}"
                source_sha = self._require_sha(self.env.get("GITHUB_SHA", ""), "github.sha")
        elif event_name == "pull_request":
            if input_pr_number is not None:
                raise PublisherError("INPUT_PR_NUMBER must be empty for pull_request events.")
            action = self.env.get("PR_ACTION", "")
            if action not in {"opened", "synchronize", "reopened", "closed"}:
                raise PublisherError(f"Refusing unsupported pull_request action: {action or '(empty)'}.")
            repository = self.env.get("GITHUB_REPOSITORY", "")
            head_repository = self.env.get("PR_HEAD_REPO", "")
            if not REPOSITORY_RE.fullmatch(repository) or head_repository != repository:
                raise PublisherError("Refusing pull_request from a fork or missing repository metadata.")
            pr_number = parse_pr_number(self.env.get("PR_NUMBER", ""), "PR_NUMBER")
            accepted_refs = {
                f"refs/pull/{pr_number}/merge",
                f"refs/pull/{pr_number}/head",
            }
            if ref not in accepted_refs:
                raise PublisherError("GITHUB_REF does not match the validated pull request number.")
            head_ref = self.env.get("PR_HEAD_REF", "")
            if (
                head_ref == TARGET_BRANCH
                or PR_BRANCH_RE.fullmatch(head_ref)
                or head_ref.endswith("-ai-slices")
            ):
                raise PublisherError("Refusing recursive PR mirror source branch.")
            source_sha = self._require_sha(
                self.env.get("PR_HEAD_SHA", ""), "pull_request.head.sha"
            )
            target_branch = mirror_branch_for_pr(pr_number)
            live_source_ref = f"refs/pull/{pr_number}/head"
            checkout_branch = f"riri-pr-source-{pr_number}"
            if action == "closed":
                mode = "teardown"
            elif mode == "teardown":
                raise PublisherError("pull_request teardown is allowed only for the closed action.")
            else:
                mode = "publish"
        else:
            raise PublisherError(f"Refusing unsupported event: {event_name or '(empty)'}.")

        workflow_repo = self.env.get("WORKFLOW_REPOSITORY", "")
        if not REPOSITORY_RE.fullmatch(workflow_repo):
            raise PublisherError("job.workflow_repository is missing or malformed.")
        tool_sha = self._require_sha(self.env.get("WORKFLOW_SHA", ""), "job.workflow_sha")
        patterns = parse_ignore_patterns(self.env.get("INPUT_IGNORE_PATTERNS", "docs\nbackups"), self.output)
        optional: dict[str, int | str | None] = {}
        resolved: dict[str, int | str] = {}
        for name, env_name, minimum, maximum, default, _flag in INTEGER_BUDGETS:
            raw = self.env.get(env_name, "")
            if raw == "":
                optional[name] = None
                resolved[f"resolved_{name}"] = default
                continue
            if raw != raw.strip() or not INTEGER_RE.fullmatch(raw):
                raise PublisherError(f"{env_name} must be a strict positive decimal integer.")
            if len(raw) > len(str(maximum)):
                raise PublisherError(f"{env_name} must be between {minimum} and {maximum} inclusive.")
            value = int(raw)
            if not minimum <= value <= maximum:
                raise PublisherError(f"{env_name} must be between {minimum} and {maximum} inclusive.")
            optional[name] = value
            resolved[f"resolved_{name}"] = value

        raw_max_file_mb = self.env.get(MAX_FILE_MB_ENV, "")
        if raw_max_file_mb == "":
            max_file_mb = None
            resolved_max_file_mb = DEFAULT_MAX_FILE_MB
        else:
            if raw_max_file_mb != raw_max_file_mb.strip() or not MAX_FILE_MB_RE.fullmatch(raw_max_file_mb):
                raise PublisherError(
                    f"{MAX_FILE_MB_ENV} must be a plain decimal with at most 9 fractional digits."
                )
            try:
                decimal_value = Decimal(raw_max_file_mb)
            except InvalidOperation as exc:
                raise PublisherError(f"{MAX_FILE_MB_ENV} must be a valid decimal value.") from exc
            if not Decimal("0") < decimal_value <= Decimal("256"):
                raise PublisherError(f"{MAX_FILE_MB_ENV} must be greater than 0 and at most 256 MiB.")
            if int(float(decimal_value) * 1024 * 1024) < 1 or int(decimal_value * 1024 * 1024) < 1:
                raise PublisherError(f"{MAX_FILE_MB_ENV} is too small to preserve the file-size guard.")
            canonical = format(decimal_value.normalize(), "f")
            if "." in canonical:
                canonical = canonical.rstrip("0").rstrip(".")
            max_file_mb = canonical
            resolved_max_file_mb = canonical

        return PublishConfig(
            mode=mode,
            banner=banner,
            default_branch=default_branch,
            source_sha=source_sha,
            target_branch=target_branch,
            pr_number=pr_number,
            live_source_ref=live_source_ref,
            checkout_branch=checkout_branch,
            patterns=tuple(patterns),
            tool_sha=tool_sha,
            max_lines=optional["max_lines"],
            max_bytes=optional["max_bytes"],
            max_tokens=optional["max_tokens"],
            threshold_lines=optional["threshold_lines"],
            threshold_bytes=optional["threshold_bytes"],
            max_file_mb=max_file_mb,
            resolved_max_lines=resolved["resolved_max_lines"],
            resolved_max_bytes=resolved["resolved_max_bytes"],
            resolved_max_tokens=resolved["resolved_max_tokens"],
            resolved_threshold_lines=resolved["resolved_threshold_lines"],
            resolved_threshold_bytes=resolved["resolved_threshold_bytes"],
            resolved_max_file_mb=resolved_max_file_mb,
        )

    def _ls_remote(self, ref: str) -> str:
        result = self.remote_git("ls-remote", "origin", ref)
        lines = [line for line in _decode(result.stdout).splitlines() if line]
        if not lines:
            return ""
        if len(lines) != 1:
            raise PublisherError(f"Unexpected ls-remote response for {ref}.")
        parts = lines[0].split("\t")
        if len(parts) != 2 or parts[1] != ref or not SHA_RE.fullmatch(parts[0]):
            raise PublisherError(f"Malformed ls-remote response for {ref}.")
        return parts[0]

    def _fetch_mirror(self, target_branch: str, expected_sha: str) -> None:
        self.remote_git(
            "fetch",
            "--depth=1",
            "origin",
            f"refs/heads/{target_branch}:refs/remotes/origin/{target_branch}",
        )
        fetched = _decode(
            self.git("rev-parse", f"refs/remotes/origin/{target_branch}").stdout
        ).strip()
        if fetched != expected_sha:
            raise PublisherError("The mirror moved during fetch; refusing to use a mismatched snapshot.")

    def _trailers(self, sha: str) -> dict[str, str]:
        raw = _decode(self.git("show", "-s", f"--format={TRAILERS_FORMAT}", sha).stdout)
        formatted: list[tuple[str, str]] = []
        for line in raw.rstrip("\n").split("\x00"):
            if not line:
                continue
            if "\x1f" not in line:
                raise PublisherError("Mirror commit contains a malformed trailer block.")
            key, value = line.split("\x1f", 1)
            if not key:
                raise PublisherError("Mirror commit contains an empty trailer key.")
            formatted.append((key, value.strip()))

        # Git's trailers pretty-format can coalesce duplicate keys on some Git
        # versions. Cross-check the final paragraph in the raw commit message
        # so duplicate/conflicting headers cannot become an ownership bypass.
        commit = _decode(self.git("cat-file", "-p", sha).stdout)
        header_end = commit.find("\n\n")
        if header_end < 0:
            raise PublisherError("Mirror commit has no message separator.")
        message = commit[header_end + 2 :].rstrip("\n")
        last_paragraph = message.rsplit("\n\n", 1)[-1]
        raw_pairs: list[tuple[str, str]] = []
        for line in last_paragraph.splitlines():
            if line[:1] in {" ", "\t"} and raw_pairs:
                key, value = raw_pairs[-1]
                raw_pairs[-1] = (key, value + " " + line.strip())
                continue
            match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9-]*):[ \t]*(.*)", line)
            if match is None:
                raw_pairs = []
                break
            raw_pairs.append((match.group(1), match.group(2).strip()))
        if not raw_pairs or len(raw_pairs) != len(formatted):
            raise PublisherError("Mirror commit trailer block is malformed or does not match Git's trailer parse.")
        if [(key.casefold(), value) for key, value in raw_pairs] != [
            (key.casefold(), value) for key, value in formatted
        ]:
            raise PublisherError("Mirror commit trailer block is ambiguous or conflicting.")
        trailers: dict[str, str] = {}
        seen_keys: set[str] = set()
        for key, value in raw_pairs:
            normalized_key = key.casefold()
            if normalized_key in seen_keys:
                raise PublisherError(f"Mirror commit contains duplicate trailer key {key!r}.")
            seen_keys.add(normalized_key)
            trailers[key] = value
        if trailers.get("Riri-Mirror-Branch") != "true":
            raise PublisherError("Refusing to overwrite/delete a mirror without Riri-Mirror-Branch: true ownership trailer.")
        return trailers

    def _single_parent_is(self, commit_sha: str, source_sha: str) -> bool:
        raw = _decode(self.git("cat-file", "-p", commit_sha).stdout)
        parents = [line[7:] for line in raw.splitlines() if line.startswith("parent ")]
        return parents == [source_sha]

    def _fetch_and_validate_mirror(
        self,
        mirror_sha: str,
        target_branch: str,
        expected_pr_number: int | None,
    ) -> dict[str, str]:
        self._fetch_mirror(target_branch, mirror_sha)
        trailers = self._trailers(mirror_sha)
        pr_trailers = [
            (key, value) for key, value in trailers.items()
            if key.casefold() == "riri-mirror-pr"
        ]
        if expected_pr_number is None and pr_trailers:
            raise PublisherError(
                "Refusing an ai-slices mirror carrying a PR-scoped Riri-Mirror-PR trailer."
            )
        if expected_pr_number is not None and pr_trailers != [
            ("Riri-Mirror-PR", str(expected_pr_number))
        ]:
            raise PublisherError(
                f"Refusing {target_branch}: expected exactly Riri-Mirror-PR: {expected_pr_number}."
            )
        expected_keys = {
            "Source-Base-HEAD",
            "Riri-Commit",
            "Riri-Config-Hash",
            "Riri-Mirror-Branch",
        }
        if expected_pr_number is not None:
            expected_keys.add("Riri-Mirror-PR")
        if set(trailers) != expected_keys:
            raise PublisherError(
                f"Refusing {target_branch}: ownership trailer keys do not match "
                f"the expected scope ({sorted(expected_keys)!r})."
            )
        return trailers

    def _preflight_ignore(self, banner: str) -> None:
        targets = [
            HANDOFF_DIR,
            f"{HANDOFF_DIR}/00_MAP.md",
            f"{HANDOFF_DIR}/_probe/index.md",
            f"{HANDOFF_DIR}/_probe/01_L1-1.py.txt",
        ]
        docs = {
            "readme": ("README.md",),
            "agents": ("AGENTS.md",),
            "both": ("README.md", "AGENTS.md"),
        }.get(banner, ())
        has_target = any(
            self._regular_root_doc(name)
            for name in docs
        )
        if banner == "off" or not has_target:
            targets.append("AI_CODE_SLICES.md")
        for target in targets:
            result = self.git("check-ignore", "-q", "--no-index", "--", target, check=False)
            if result.returncode == 0:
                raise PublisherError(
                    f"Git ignores {target}; add '!ai-code-slices' and '!ai-code-slices/**' "
                    "(and unignore AI_CODE_SLICES.md when applicable) before publishing."
                )
            if result.returncode != 1:
                detail = _decode(result.stderr).strip()
                raise PublisherError(f"git check-ignore failed for {target}: {detail or result.returncode}")

    def _regular_root_doc(self, name: str) -> bool:
        try:
            mode = (self.root / name).lstat().st_mode
        except FileNotFoundError:
            return False
        return stat.S_ISREG(mode)

    def _validate_publish_source(self, source_sha: str, checkout_branch: str) -> str:
        head = _decode(self.git("rev-parse", "HEAD").stdout).strip()
        if head != source_sha:
            raise PublisherError("Checked-out HEAD does not match github.sha; refusing to publish.")
        status = _decode(self.git("status", "--porcelain").stdout)
        if status:
            raise PublisherError("Expected a clean caller worktree before generation.")
        self.git("checkout", "-B", checkout_branch, source_sha)
        source_sha = _decode(self.git("rev-parse", "HEAD").stdout).strip()
        status = _decode(self.git("status", "--porcelain").stdout)
        if status:
            raise PublisherError("Attaching the caller default branch left a dirty worktree.")
        handoff = self.root / HANDOFF_DIR
        if os.path.lexists(handoff):
            raise PublisherError(
                f"Refusing to publish because {HANDOFF_DIR}/ already exists on the source branch."
            )
        return source_sha

    def _run_riri(self, config: PublishConfig) -> str:
        source = Path(self.env.get("RIRI_SOURCE", Path(os.environ.get("RUNNER_TEMP", tempfile.gettempdir())) / "riri"))
        source = source.resolve()
        if not source.is_dir():
            raise PublisherError(f"Pinned Riri source directory does not exist: {source}")
        with tempfile.TemporaryDirectory(prefix="riri-publish-state-") as state_dir:
            env = dict(self.env)
            for key in tuple(env):
                if key in {"GITHUB_TOKEN", "GH_TOKEN"} or key.startswith("GIT_CONFIG_"):
                    env.pop(key, None)
            env.update(
                {
                    "PYTHONPATH": str(source / "src"),
                    "PYTHONUTF8": "1",
                    "XDG_STATE_HOME": state_dir,
                }
            )
            argv = [
                sys.executable,
                "-m",
                "riri_splitter.cli",
                "split",
                ".",
                *CLI_FLAGS,
            ]
            if config.banner != "off":
                argv.extend([f"--inject-doc-banner={config.banner}", "--yes"])
            argv.extend(f"--ignore={pattern}" for pattern in config.patterns)
            for name, _env_name, _minimum, _maximum, _default, flag in INTEGER_BUDGETS:
                value = getattr(config, name)
                if value is not None:
                    argv.append(f"{flag}={value}")
            if config.max_file_mb is not None:
                argv.append(f"{MAX_FILE_MB_FLAG}={config.max_file_mb}")
            _assert_safe_riri_argv(argv)
            result = self.runner(
                argv,
                cwd=str(self.root),
                env=env,
                capture_output=True,
                text=False,
                shell=False,
            )
            log = _decode(result.stdout) + _decode(result.stderr)
            if result.returncode:
                tail = log.strip()[-1200:]
                if result.returncode == 3:
                    raise PublisherError(
                        "Riri refused publication (exit 3). If a manual audit banner exists on the default branch, "
                        "set inject_doc_banner: off or remove the manual banner before retrying."
                        + (f"\n{tail}" if tail else "")
                    )
                raise PublisherError(f"Riri exited with status {result.returncode}.\n{tail}")
            return log

    @staticmethod
    def _strict_json(text: str) -> Any:
        def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for key, value in items:
                if key in result:
                    raise PublisherError(f"Riri event contains duplicate JSON key {key!r}.")
                result[key] = value
            return result

        def bad_constant(value: str) -> None:
            raise PublisherError(f"Riri event contains invalid JSON constant {value}.")

        try:
            return json.loads(text, object_pairs_hook=pairs, parse_constant=bad_constant)
        except (json.JSONDecodeError, TypeError) as exc:
            raise PublisherError(f"Riri publication event is not valid JSON: {exc}") from exc

    def _parse_publication_event(self, log: str) -> tuple[dict[str, Any], list[str]]:
        normalized_log = log.replace("\r\n", "\n").replace("\r", "\n")
        pattern = re.compile(
            r"^\[[^\]\r\n]+\] \[REPO\] RepoHandoffPublished: (\{.*\})$",
            re.MULTILINE,
        )
        matches = pattern.findall(normalized_log)
        if len(matches) != 1:
            raise PublisherError("Expected exactly one anchored [REPO] RepoHandoffPublished event.")
        event = self._strict_json(matches[0])
        if not isinstance(event, dict):
            raise PublisherError("RepoHandoffPublished event must be a JSON object.")
        if event.get("schema_version") != 2 or event.get("layout_version") != 4:
            raise PublisherError("Unexpected Riri publication schema/layout; expected schema 2, layout 4.")
        if event.get("handoff_rel") != HANDOFF_DIR:
            raise PublisherError("Riri published an unexpected handoff_rel.")
        handoff_path = self.root / HANDOFF_DIR
        try:
            if not stat.S_ISDIR(handoff_path.lstat().st_mode):
                raise PublisherError("ai-code-slices/ must be a real directory, not a symlink.")
        except FileNotFoundError as exc:
            raise PublisherError("Riri publication omitted ai-code-slices/.") from exc
        expected_root = handoff_path.resolve(strict=True)
        event_root = event.get("handoff_root")
        if not isinstance(event_root, str):
            raise PublisherError("Riri publication event omitted handoff_root.")
        try:
            if Path(event_root).resolve(strict=True) != expected_root:
                raise PublisherError("Published handoff_root does not resolve to ai-code-slices/.")
        except OSError as exc:
            raise PublisherError(f"Published handoff_root cannot be resolved: {exc}") from exc
        map_path = expected_root / "00_MAP.md"
        try:
            if not stat.S_ISREG(map_path.lstat().st_mode):
                raise PublisherError("ai-code-slices/00_MAP.md must be a regular non-symlink file.")
        except FileNotFoundError as exc:
            raise PublisherError("Riri publication omitted ai-code-slices/00_MAP.md.") from exc

        approved = [HANDOFF_DIR]
        pointer = event.get("pointer_rel")
        if pointer is not None:
            if pointer != "AI_CODE_SLICES.md":
                raise PublisherError("pointer_rel must be null or exactly AI_CODE_SLICES.md.")
            approved.append(pointer)
        for field in ("injected_docs", "stripped_docs"):
            values = event.get(field, [])
            if not isinstance(values, list):
                raise PublisherError(f"{field} must be a list.")
            for value in values:
                if not isinstance(value, str) or value not in ALLOWED_DOCS:
                    raise PublisherError(f"Refusing unexpected {field} path {value!r}.")
                path = self.root / value
                try:
                    if not stat.S_ISREG(path.lstat().st_mode):
                        raise PublisherError(f"{field} path {value!r} must be a regular non-symlink file.")
                except FileNotFoundError as exc:
                    raise PublisherError(f"{field} path {value!r} does not exist.") from exc
                approved.append(value)
        if pointer is not None:
            pointer_path = self.root / pointer
            try:
                if not stat.S_ISREG(pointer_path.lstat().st_mode):
                    raise PublisherError("AI_CODE_SLICES.md must be a regular non-symlink file.")
            except FileNotFoundError as exc:
                raise PublisherError("Riri event points to a missing AI_CODE_SLICES.md.") from exc
        return event, list(dict.fromkeys(approved))

    def _stage_and_verify(self, approved: Sequence[str], target_branch: str) -> None:
        self.git(
            "switch", "-C", target_branch,
            _decode(self.git("rev-parse", "HEAD").stdout).strip()
        )
        self.git("add", "-A", "--", *approved)
        raw_paths = self.git("diff", "--cached", "--name-only", "-z").stdout
        staged = {item.decode("utf-8", errors="strict") for item in raw_paths.split(b"\x00") if item}
        for item in staged:
            if item not in approved and not item.startswith(HANDOFF_DIR + "/"):
                raise PublisherError(f"Refusing staged path outside the approved set: {item!r}.")

        handoff_root = self.root / HANDOFF_DIR
        disk_files: set[str] = set()
        for current, dirnames, filenames in os.walk(handoff_root, followlinks=False):
            current_path = Path(current)
            for dirname in list(dirnames):
                if (current_path / dirname).is_symlink():
                    raise PublisherError("Generated handoff contains a symlink directory.")
            for filename in filenames:
                full_path = current_path / filename
                try:
                    mode = full_path.lstat().st_mode
                except OSError as exc:
                    raise PublisherError(f"Cannot inspect generated handoff file {full_path}: {exc}") from exc
                if not stat.S_ISREG(mode):
                    raise PublisherError("Generated handoff contains a non-regular file.")
                disk_files.add(full_path.relative_to(self.root).as_posix())
        staged_handoff = {item for item in staged if item == HANDOFF_DIR or item.startswith(HANDOFF_DIR + "/")}
        if staged_handoff != disk_files:
            missing = sorted(disk_files - staged_handoff)
            extra = sorted(staged_handoff - disk_files)
            raise PublisherError(
                "Staged handoff does not exactly match regular files on disk "
                f"(missing={missing[:5]!r}, extra={extra[:5]!r}); check .gitignore rules."
            )

    def _write_commit_and_push(
        self,
        config: PublishConfig,
        source_sha: str,
        tool_sha: str,
        digest: str,
        expected_mirror_sha: str,
    ) -> str:
        subject = (
            f"chore({config.target_branch}): publish Riri AI code slices for {source_sha[:12]}"
            if config.pr_number is not None
            else f"chore(ai-slices): publish Riri AI code slices for {source_sha[:12]}"
        )
        trailers = (
            f"Source-Base-HEAD: {source_sha}\n"
            f"Riri-Commit: {tool_sha}\n"
            f"Riri-Config-Hash: {digest}\n"
            "Riri-Mirror-Branch: true\n"
        )
        if config.pr_number is not None:
            trailers += f"Riri-Mirror-PR: {config.pr_number}\n"
        message = f"{subject}\n\n{trailers}"
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", prefix="riri-mirror-", suffix=".txt", delete=False
        ) as stream:
            stream.write(message)
            message_path = Path(stream.name)
        try:
            self.git(
                "-c", "commit.gpgsign=false",
                "-c", "user.name=github-actions[bot]",
                "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                "commit", "--cleanup=verbatim", "-F", str(message_path),
            )
        finally:
            message_path.unlink(missing_ok=True)
        head = _decode(self.git("rev-parse", "HEAD").stdout).strip()
        parent = _decode(self.git("rev-parse", "HEAD^").stdout).strip()
        if parent != source_sha:
            raise PublisherError("Mirror commit is not a single child of source_sha.")
        if _decode(self.git("status", "--porcelain").stdout):
            raise PublisherError("Worktree is not clean after creating the mirror commit.")
        target_ref = f"refs/heads/{config.target_branch}"
        lease = f"{target_ref}:{expected_mirror_sha}"
        self.remote_git(
            "push",
            f"--force-with-lease={lease}",
            "origin",
            "--",
            f"HEAD:{target_ref}",
        )
        return head

    def publish(self, config: PublishConfig) -> PublishResult:
        banner = config.banner
        source_sha = config.source_sha
        tool_sha = config.tool_sha
        self._require_sha(source_sha, "source SHA")
        source_sha = self._validate_publish_source(source_sha, config.checkout_branch)
        self._preflight_ignore(banner)
        live_source_sha = self._ls_remote(config.live_source_ref)
        mirror_ref = f"refs/heads/{config.target_branch}"
        mirror_sha = self._ls_remote(mirror_ref)
        digest = config_hash(config)
        if mirror_sha:
            mirror_trailers = self._fetch_and_validate_mirror(
                mirror_sha, config.target_branch, config.pr_number
            )
            mirror_source = mirror_trailers.get("Source-Base-HEAD", "")
            mirror_tool = mirror_trailers.get("Riri-Commit", "")
            mirror_config = mirror_trailers.get("Riri-Config-Hash", "")
            if live_source_sha and mirror_source == live_source_sha and source_sha != live_source_sha:
                return PublishResult(
                    mirror_sha, source_sha, tool_sha, "skipped_stale_run", config.target_branch
                )
            if (
                mirror_source == source_sha
                and mirror_tool == tool_sha
                and mirror_config == digest
                and self._single_parent_is(mirror_sha, source_sha)
            ):
                return PublishResult(
                    mirror_sha, source_sha, tool_sha, "skipped_up_to_date", config.target_branch
                )

        log = self._run_riri(config)
        _event, approved = self._parse_publication_event(log)
        self._stage_and_verify(approved, config.target_branch)
        published_sha = self._write_commit_and_push(
            config, source_sha, tool_sha, digest, mirror_sha
        )
        return PublishResult(
            published_sha, source_sha, tool_sha, "published", config.target_branch
        )

    def teardown(self, config: PublishConfig) -> PublishResult:
        source_sha = config.source_sha
        tool_sha = config.tool_sha
        target_ref = f"refs/heads/{config.target_branch}"
        mirror_sha = self._ls_remote(target_ref)
        if not mirror_sha:
            return PublishResult(
                "", source_sha, tool_sha, "already_absent", config.target_branch
            )
        self._fetch_and_validate_mirror(
            mirror_sha, config.target_branch, config.pr_number
        )
        self.remote_git(
            "push",
            f"--force-with-lease={target_ref}:{mirror_sha}",
            "origin",
            "--",
            f":{target_ref}",
        )
        return PublishResult(
            mirror_sha, source_sha, tool_sha, "deleted", config.target_branch
        )

    def run(self) -> PublishResult:
        config = self._validate_inputs()
        if config.mode == "teardown":
            return self.teardown(config)
        return self.publish(config)


def run_workflow(
    environ: MutableMapping[str, str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    output: Callable[[str], None] = print,
) -> PublishResult:
    source_env = os.environ if environ is None else environ
    token, clean_env = consume_token_and_scrub(source_env)
    if not token:
        raise PublisherError("GITHUB_TOKEN was not provided to the reusable workflow step.")
    if clean_env.get("GITHUB_ACTIONS") == "true":
        masked = base64.b64encode(("x-access-token:" + token).encode("utf-8")).decode("ascii")
        output(f"::add-mask::{masked}")
    publisher = Publisher(clean_env, token, runner=runner, output=output)
    result = publisher.run()
    output(f"Action: {result.action_taken}; mirror_sha={result.mirror_sha or '(absent)'}")
    return result


def write_github_outputs(result: PublishResult, output_path: str) -> None:
    values = {
        "mirror_sha": result.mirror_sha,
        "source_sha": result.source_sha,
        "tool_sha": result.tool_sha,
        "action_taken": result.action_taken,
        "target_branch": result.target_branch,
    }
    with open(output_path, "a", encoding="utf-8", newline="\n") as stream:
        for key, value in values.items():
            if "\n" in value or "\r" in value:
                raise PublisherError(f"Refusing multiline workflow output for {key}.")
            stream.write(f"{key}={value}\n")


def main() -> int:
    try:
        result = run_workflow()
        output_path = os.environ.get("GITHUB_OUTPUT")
        if output_path:
            write_github_outputs(result, output_path)
        return 0
    except PublisherError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
