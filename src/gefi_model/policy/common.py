"""Denials, resource paths, protected paths and secret screening."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from gefi_model.contracts import parse_timestamp
from gefi_model.errors import PolicyError

REASONS: dict[str, str] = json.loads(Path(__file__).with_name("reasons.v1.json").read_text("utf-8"))["reasons"]
SHA256 = re.compile(r"[0-9a-f]{64}")
GIT_SHA = re.compile(r"[0-9a-f]{40}")
MODEL_REPO = "GenerativeFinance/model"
PRODUCT_REPO = "GenerativeFinance/gefi"

# Narrower than gefi_model.paths: ASCII only, so no look-alike or normalization question reaches a comparison, and no
# leading "-", so no segment is ever read as an option. Next.js route folders need brackets, parentheses and "@".
_SEGMENT = re.compile(r"[A-Za-z0-9_.@()\[\]+][A-Za-z0-9_.@()\[\]+-]*")
MAX_PATH = 256
MAX_SEGMENTS = 24

# Never writable through a grant, whoever signs it: the controls, the tests that grade a change, and CI.
# Compared case-folded, because macOS file systems fold case.
_PROTECTED = {
    MODEL_REPO: (
        ".github", "agents.md", "ownership.toml", "pyproject.toml", "uv.lock", "policy", "schemas", "eval",
        "docs/threat-model.md", "docs/runbook.md", "docs/data-policy.md",
        "src/gefi_model/canonical.py", "src/gefi_model/config.py", "src/gefi_model/paths.py",
        "src/gefi_model/ports.py", "src/gefi_model/contracts", "src/gefi_model/controller",
        "src/gefi_model/evaluation", "src/gefi_model/ops", "src/gefi_model/policy", "src/gefi_model/runner",
        "tests/contract", "tests/evaluation", "tests/isolation", "tests/security",
        *(f"connectors/cloudflare/{name}" for name in (
            "policy", "audit", "identity", "tests", "contracts", "package.json", "package-lock.json",
        )),
    ),
    PRODUCT_REPO: (".github", "security", "infrastructure", "platform/ci", "platform/evaluation"),
}  # fmt: skip
_PROTECTED_NAMES = {".gitmodules", ".gitattributes", "codeowners", ".mcp.json", "agents.md", "claude.md"}
_PROTECTED_FOLDERS = {".claude", ".cursor", ".husky", ".vscode"}  # They start programs or instruct an agent.

# Files that decide which tests run, how, and with which dependencies. A grant for a folder does not reach them.
_STEERING = re.compile(
    r"conftest\.py|\.?pytest\.(ini|toml)|setup\.(cfg|py)|tox\.ini|noxfile\.py|pyproject\.toml|uv\.lock|uv\.toml"
    r"|(site|user)customize\.py|[^/]*\.pth|requirements[^/]*\.(txt|in)|\.python-version|\.coveragerc"
    r"|(vitest|vite|jest|playwright|babel|cypress)[.-](config|workspace|setup|preset|environment)\.[^/]+"
    r"|setuptests\.[^/]+|\.pnp\.[^/]+|\.(mocharc|babelrc|swcrc|nycrc)[^/]*"
    r"|package\.json|package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-(lock|workspace)\.yaml|\.pnpmfile\.c?js"
    r"|\.npmrc|\.yarnrc[^/]*|\.nvmrc|\.node-version|tsconfig[^/]*\.json|turbo\.json|nx\.json|deno\.jsonc?|bunfig\.toml"
    r"|cargo\.(toml|lock)|build\.rs|rust-toolchain(\.toml)?|nextest\.toml"
    r"|(gnu)?makefile|justfile|\.env[^/]*"
)

_SECRETS = re.compile(
    rb"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{36,}"
    rb"|\bgithub_pat_[A-Za-z0-9_]{22,}|\bsk_live_[A-Za-z0-9]{16,}|\bxox[baprs]-[A-Za-z0-9-]{10,}"
    rb"|\bAIza[0-9A-Za-z_-]{35}"
)


class Denied(PolicyError):
    """A refusal with a registered reason. The code is safe to log; it never carries request content."""

    def __init__(self, code: str) -> None:
        if code not in REASONS:
            raise AssertionError(f"unregistered denial reason: {code}")
        super().__init__(code, REASONS[code])


def matching(value: object, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise Denied("identity_malformed")
    return value


def exact_keys(value: object, keys: Iterable[str], code: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != set(keys):
        raise Denied(code)
    return value


def path_key(path: object) -> str:
    """A relative POSIX path with no traversal, option-like, control, dot-ended or non-ASCII segment."""
    if not isinstance(path, str) or not 0 < len(path) <= MAX_PATH:
        raise Denied("path_malformed")
    segments = path.split("/")
    if len(segments) > MAX_SEGMENTS:
        raise Denied("path_malformed")
    for segment in segments:
        folded = segment.casefold()
        if not _SEGMENT.fullmatch(segment) or segment.endswith(".") or folded == ".git" or folded.startswith("git~"):
            raise Denied("path_malformed")
    return path


def in_scope(path: str, scopes: Iterable[str]) -> bool:
    """A scope covers itself and everything beneath it. Unlike `paths.covers`, a case variant is not covered."""
    return any(path == scope or path.startswith(scope + "/") for scope in scopes)


def is_protected(path: str, repo: str) -> bool:
    folded = path.casefold()
    *folders, name = folded.split("/")
    return (
        name in _PROTECTED_NAMES
        or not _PROTECTED_FOLDERS.isdisjoint((*folders, name))
        or in_scope(folded, _PROTECTED[repo])
    )


def steers_tests(path: str) -> bool:
    """True for a file that a grant has to name itself, because a change of it can turn tests off."""
    *folders, name = path.casefold().split("/")
    return _STEERING.fullmatch(name) is not None or not {".cargo", ".yarn", "__mocks__"}.isdisjoint(folders)


def covers_protected(scope: str, repo: str) -> bool:
    """True when the scope is protected or contains a protected path, as "tests" does."""
    folded = scope.casefold()
    return is_protected(scope, repo) or any(in_scope(item, (folded,)) for item in _PROTECTED[repo])


def has_secret(data: bytes) -> bool:
    return _SECRETS.search(data) is not None


def seconds(timestamp: str) -> int:
    return int(parse_timestamp(timestamp).timestamp())
