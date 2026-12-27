"""Builds a synthetic guest image: this Python, its standard library and the shared libraries they load."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

from gefi_model.runner.images import MOUNT_POINTS

SKIP = shutil.ignore_patterns(
    "__pycache__", "test", "tests", "idlelib", "tkinter", "ensurepip", "turtledemo", "site-packages", "dist-packages",
    "config-*", "pydoc_data", "lib2to3", "*.a",
)  # fmt: skip


def python() -> str:
    return os.path.realpath(sys.executable)


def build(root: Path) -> Path:
    for name in (*MOUNT_POINTS, "host", "usr"):
        (root / name).mkdir(parents=True, exist_ok=True)
    program, library = Path(python()), Path(sysconfig.get_path("stdlib", vars={"installed_base": sys.base_prefix}))
    _copy(program, root)
    shutil.copytree(library, root / library.relative_to("/"), ignore=SKIP)
    for binary in (program, *(library / "lib-dynload").glob("*.so")):
        listed = subprocess.run(["ldd", str(binary)], capture_output=True, text=True, check=False).stdout
        for found in re.findall(r"(/\S+) \(0x", listed):
            if not (root / found.lstrip("/")).exists():
                _copy(Path(found), root)
    for folder, _, _ in os.walk(root):
        os.chmod(folder, 0o755)  # noqa: S103 - the guest user must be able to read it
    return root


def _copy(source: Path, root: Path) -> None:
    target = root / source.relative_to("/")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)  # follows links, so the image holds bytes and not names
    target.chmod(0o755)


def node() -> str | None:
    """The local Node program, if there is one that this container can copy."""
    found = shutil.which("node")
    return None if found is None else os.path.realpath(found)


def build_node(root: Path, program: str) -> Path:
    """This host's Node binary and the shared libraries it loads. Nothing else, so no package manager either."""
    for name in (*MOUNT_POINTS, "host", "usr"):
        (root / name).mkdir(parents=True, exist_ok=True)
    _copy(Path(program), root)
    listed = subprocess.run(["ldd", program], capture_output=True, text=True, check=False).stdout
    for found in re.findall(r"(/\S+) \(0x", listed):
        _copy(Path(found), root)
    for folder, _, _ in os.walk(root):
        os.chmod(folder, 0o755)  # noqa: S103 - the guest user must be able to read it
    return root
