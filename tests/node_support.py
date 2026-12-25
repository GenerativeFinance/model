"""Find a Node that runs TypeScript directly."""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest


def node_or_skip() -> str:
    found = shutil.which("node")
    if found:
        version = subprocess.run([found, "--version"], capture_output=True, text=True, check=True).stdout
        major, minor, *_ = map(int, version.strip().lstrip("v").split("."))
        if (major, minor) >= (22, 18):
            return found
    if os.environ.get("CI"):
        pytest.fail("CI must provide Node 22.18 or later")
    pytest.skip("needs Node 22.18 or later, which runs TypeScript directly")
