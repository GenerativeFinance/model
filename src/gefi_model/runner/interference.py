"""Files that a candidate may not bring along, because they decide which tests run or how they are judged.

A manifest protects files that exist. A new file can still take the place of a protected one, or configure the test
runner. This finds both. It does not make the tests honest: the code under test runs in their process.
"""

from __future__ import annotations

import configparser
import re
import tomllib
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from gefi_model.runner.images import Harness

_BINARY = (".so", ".pyc")
_PACKAGE = re.compile(r"(^|/)[^/]*\.(dist-info|egg-info|egg)(/|$)|\.(pth|egg-link)$", re.IGNORECASE)
"""What says that a package is installed. It can name a plugin, and pytest then loads that plugin by itself."""
_PLAIN = {"conftest.py", "pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml"}


def interferes(
    files: Mapping[str, bytes],
    base: Callable[[str], bytes | None],
    protected: Iterable[str],
    test_ids: Iterable[str],
    harness: Harness,
) -> bool:
    """`base` reads a file of the base commit."""
    kept = tuple(protected)
    if any(_replaces(path, test) for path in files for test in kept):
        return True
    if harness != "python-pytest":
        return False
    if any(_PACKAGE.search(path) for path in files):
        return True
    tests = {*kept, *(test_id.partition("::")[0] for test_id in test_ids)}
    return any(
        _configures(path.rpartition("/")[2], raw, base(path))
        for path, raw in files.items()
        if any(test.startswith(path.rpartition("/")[0] + "/") or "/" not in path for test in tests)
    )


def _replaces(path: str, test: str) -> bool:
    """Python would import `path` where the manifest means `test`, or a package that holds it."""
    if not test.endswith(".py"):
        return False
    module = test.removesuffix(".py")
    if path.startswith(f"{module}/__init__.") or (path.startswith(f"{module}.") and path.endswith(_BINARY)):
        return True
    folders = module.split("/")[:-1]
    above = ("/".join(folders[: count + 1]) for count in range(len(folders)))
    return any(path.startswith(f"{folder}.") and path.endswith((".py", *_BINARY)) for folder in above)


def _configures(name: str, new: bytes, old: bytes | None) -> bool:
    if name in _PLAIN:
        return True
    if name not in ("pyproject.toml", "setup.cfg", "tox.ini"):
        return False
    try:
        return _settings(name, new) != _settings(name, old or b"")
    except (ValueError, configparser.Error):
        return True


def _settings(name: str, raw: bytes) -> list[Any]:
    text = raw.decode("utf-8")
    if name == "pyproject.toml":
        return [tomllib.loads(text).get("tool", {}).get("pytest")]
    parser = configparser.RawConfigParser()
    parser.read_string(text)
    return [dict(parser[part]) if part in parser else None for part in ("pytest", "tool:pytest")]
