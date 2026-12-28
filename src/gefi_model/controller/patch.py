"""Structural checks on an untrusted unified Git diff, before it reaches any tool."""

from __future__ import annotations

import difflib
import re

from gefi_model.errors import ContractError, PolicyError, ReasonCode
from gefi_model.paths import normalize_path, outside_scope

MAX_PATCH_BYTES = 256 * 1024
_HEADER = re.compile(r"diff --git a/(.+) b/(.+)")
_HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@(?: .*)?")
_ALLOWED_MODE = "100644"


def _refuse(message: str, line: int) -> ContractError:
    return ContractError("invalid_patch", message, detail={"line": line})


def _side(text: str, prefix: str, expected: str, line: int) -> bool:
    """Check one `---`/`+++` path. Returns True for /dev/null."""
    if text == "/dev/null":
        return True
    if text != f"{prefix}/{expected}":
        raise _refuse("file header does not match the diff header", line)
    return False


def changed_paths(patch: bytes) -> tuple[str, ...]:
    """Parse the whole patch and return the paths it touches.

    Only plain text edits, additions and deletions of regular files are understood. Renames, copies, mode changes,
    symlinks, submodules, binary data, quoted paths and stray text are refused rather than guessed at.
    """
    if not patch or len(patch) > MAX_PATCH_BYTES:
        raise _refuse("patch is empty or too large", 0)
    try:
        lines = patch.decode("utf-8").split("\n")
    except UnicodeDecodeError:
        raise _refuse("patch is not UTF-8", 0) from None
    if lines[-1] != "":
        raise _refuse("patch does not end with a newline", len(lines))
    lines.pop()
    paths: list[str] = []
    index = 0

    def peek() -> str | None:
        return lines[index] if index < len(lines) else None

    while (line := peek()) is not None:
        header = _HEADER.fullmatch(line)
        if header is None or header[1] != header[2]:
            raise _refuse("expected a diff header naming one unrenamed file", index + 1)
        path = normalize_path(header[1])
        index += 1
        created = deleted = False
        if (line := peek()) is not None and line.startswith(("new file mode ", "deleted file mode ")):
            created, deleted = line.startswith("new"), line.startswith("deleted")
            if line.rsplit(" ", 1)[1] != _ALLOWED_MODE:
                raise _refuse("only regular, non-executable files are allowed", index + 1)
            index += 1
        if (line := peek()) is not None and re.fullmatch(r"index [0-9a-f]+\.\.[0-9a-f]+(?: 100644)?", line):
            index += 1
        old, new = peek(), lines[index + 1] if index + 1 < len(lines) else None
        if old is None or new is None or not old.startswith("--- ") or not new.startswith("+++ "):
            raise _refuse("expected ---/+++ file headers", index + 1)
        if _side(old[4:], "a", path, index + 1) != created or _side(new[4:], "b", path, index + 2) != deleted:
            raise _refuse("file headers disagree with the declared change", index + 1)
        index += 2
        hunks = 0
        while (line := peek()) is not None and (hunk := _HUNK.fullmatch(line)):
            hunks += 1
            before, after = int(hunk[1] or 1), int(hunk[2] or 1)
            index += 1
            changed = False
            while before or after:
                line = peek()
                kind = line[:1] if line is not None else None
                if kind == " ":
                    before, after = before - 1, after - 1
                elif kind == "-":
                    before, changed = before - 1, True
                elif kind == "+":
                    after, changed = after - 1, True
                elif line != "\\ No newline at end of file":
                    raise _refuse("hunk is shorter than its header says", index + 1)
                if before < 0 or after < 0:
                    raise _refuse("hunk is longer than its header says", index + 1)
                index += 1
            if peek() == "\\ No newline at end of file":
                index += 1
            if not changed:
                raise _refuse("hunk changes nothing", index)
        if not hunks:
            raise _refuse("file has no hunks", index + 1)
        paths.append(path)
    if len({p.casefold() for p in paths}) != len(paths):
        raise _refuse("a file appears more than once", 0)
    return tuple(paths)


_RUNS_TESTS = re.compile(
    r"(^|/)(conftest\.py|\.?pytest\.(ini|toml)|(tox|hypothesis)\.ini|noxfile\.py|setup\.(cfg|py)|pyproject\.toml|uv\.(toml|lock)"
    r"|\.python-version|\.coveragerc|requirements[^/]*\.(txt|in)|(site|user)customize\.py|[^/]+\.pth"
    r"|package(-lock)?\.json|npm-shrinkwrap\.json|pnpm-(lock|workspace)\.yaml|yarn\.lock|bun\.lockb?|bunfig\.toml"
    r"|[jt]sconfig[^/]*\.json|(turbo|nx)\.json|deno\.(jsonc?|lock)|setuptests\.[^/]+"
    r"|\.(npmrc|nvmrc|node-version|pnpmfile\.c?js|(yarnrc|pnp|babelrc|swcrc|nycrc|mocharc|env)[^/]*)"
    r"|(vitest|vite|jest|babel|playwright|cypress)[^/]*[.-](config|workspace|setup|preset|environment)[^/]*"
    r"|cargo\.(toml|lock)|build\.rs|rust-toolchain(\.toml)?|nextest\.toml|\.(cargo|husky)/.+"
    r"|(gnu)?makefile|justfile|dockerfile[^/]*|action\.ya?ml)$",
    re.IGNORECASE,
)
"""Files that decide how tests run or what they import. A patch could pass its own tests by changing one. No list is
complete, so the runner also has to take its settings from the base commit."""


_AMONG_TESTS = re.compile(
    r"(^|/)(tests?|__tests__|specs?|e2e|fixtures?|testdata|__(snapshots|mocks|fixtures)__)/"
    r"|(^|/)(test_[^/]*|[^/]*[._-](test|spec|tests|snap|fixture)(\.[^/]*)?)$",
    re.IGNORECASE,
)


def among_tests(path: str) -> bool:
    """A test, or something beside tests. A helper there can decide what counts as right."""
    return _AMONG_TESTS.search(path) is not None


def steers_tests(path: str) -> bool:
    return _RUNS_TESTS.search(path) is not None


def check_patch(patch: bytes, allowed: tuple[str, ...], protected: tuple[str, ...]) -> tuple[str, ...]:
    """Return the changed paths if all are in scope and none decides how the patch itself is judged.

    A file that steers the test run is allowed only when `allowed` names exactly this file. A folder around it is not
    enough: the operator who authorized the plan would not have seen it.
    """
    paths = changed_paths(patch)
    if bad := outside_scope(paths, allowed):
        raise PolicyError(ReasonCode.PATH_OUT_OF_SCOPE, "patch leaves the allowed paths", detail={"paths": bad})
    shielded = {p.casefold() for p in protected}
    if touched := [p for p in paths if p.casefold() in shielded]:
        raise PolicyError("protected_test_modified", "patch changes a protected test", detail={"paths": touched})
    named = {p.casefold() for p in allowed}
    if steering := [p for p in paths if steers_tests(p) and p.casefold() not in named]:
        raise PolicyError(
            "test_runner_modified", "patch changes how tests run, and the plan does not name the file",
            detail={"paths": steering},
        )  # fmt: skip
    return paths


def make_patch(path: str, before: bytes, after: bytes) -> bytes:
    """A Git diff that replaces one file's text."""
    old, new = (text.decode("utf-8").splitlines(keepends=True) for text in (before, after))
    body = "".join(difflib.unified_diff(old, new, f"a/{path}", f"b/{path}"))
    return f"diff --git a/{path} b/{path}\n{body}".encode() if body else b""
