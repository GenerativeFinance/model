"""Repository path rules shared by contracts, leases and policy.

A scope is a repository-relative path. It covers itself and everything beneath it, segment by segment, so
`src/a` covers `src/a/b.ts` but not `src/ab.ts`. Comparison ignores case and Unicode form, because two spellings
that name one file on macOS must never be leased to two writers.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable

from gefi_model.errors import ContractError, ReasonCode

MAX_PATH_LENGTH = 512

# Also published in the JSON schemas, so consumers in other languages refuse the same escapes.
PATH_PATTERN = (
    r"^(?!/)(?!.*//)(?!.*/$)"
    r"(?!(?:.*/)?\.{1,2}(?:/|$))"
    r"(?!(?:.*/)?\.[gG][iI][tT](?:/|$))"
    r"[^\x00-\x1f\x7f\\*?<>|\"]+$(?!\n)"
)


def normalize_path(path: str) -> str:
    """Return `path` unchanged if it is a safe repository path, otherwise raise PATH_ESCAPE."""
    segments = path.split("/")
    unsafe = (
        not path
        or len(path) > MAX_PATH_LENGTH
        or any(segment in ("", ".", "..") or segment.casefold() == ".git" for segment in segments)
        or any(unicodedata.category(char).startswith("C") for char in path)
        or any(char in '\\*?<>|"' for char in path)
        or (len(path) > 1 and path[1] == ":")
        or path.startswith("~")
        or unicodedata.normalize("NFC", path) != path
    )
    if unsafe:
        raise ContractError(
            ReasonCode.PATH_ESCAPE, "path is not a safe repository path", detail={"path": ascii(path)[:200]}
        )
    return path


def _key(path: str) -> tuple[str, ...]:
    folded = unicodedata.normalize("NFC", unicodedata.normalize("NFD", path).casefold())
    return tuple(folded.split("/"))


def covers(scope: str, path: str) -> bool:
    """True when `path` is `scope` or lies beneath it."""
    outer, inner = _key(scope), _key(path)
    return inner[: len(outer)] == outer


def overlaps(left: str, right: str) -> bool:
    return covers(left, right) or covers(right, left)


def any_overlap(left: Iterable[str], right: Iterable[str]) -> tuple[str, str] | None:
    """Return the first overlapping pair, or None."""
    others = list(right)
    for a in left:
        for b in others:
            if overlaps(a, b):
                return a, b
    return None


def outside_scope(paths: Iterable[str], scopes: Iterable[str]) -> list[str]:
    """Paths that no scope covers."""
    allowed = list(scopes)
    return [path for path in paths if not any(covers(scope, path) for scope in allowed)]
