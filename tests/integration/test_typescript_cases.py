"""Every case pair really behaves as labelled, under Node: the seeded file fails its test and the clean one passes."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2] / "cases" / "ts"
SETS = {"first-author": ROOT, "second-author": ROOT / "second-author", "third-author": ROOT / "third-author"}


def node() -> str:
    found = shutil.which("node")
    if found:
        version = subprocess.run([found, "--version"], capture_output=True, text=True, check=True).stdout
        major, minor, *_ = map(int, version.strip().lstrip("v").split("."))
        if (major, minor) >= (22, 18):
            return found
    if os.environ.get("CI"):
        pytest.fail("CI must provide Node 22.18 or later")
    pytest.skip("needs Node 22.18 or later, which runs TypeScript directly")


def run(executable: str, test: Path, variant: str) -> tuple[int, str]:
    environment = {"PATH": os.environ["PATH"], "VARIANT": variant}
    done = subprocess.run(
        [executable, "--test", "--test-reporter=tap", str(test)],
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return done.returncode, done.stdout


@pytest.mark.parametrize("name", SETS)
def test_seeded_defects_are_real_and_corrected_twins_pass(name: str) -> None:
    executable = node()
    jobs = [
        (test.parent, variant, test)
        for test in sorted(SETS[name].glob("*/regression.test.mjs"))
        for variant in ("seeded", "clean")
        if (test.parent / variant).is_dir()
    ]
    assert jobs
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda job: run(executable, job[2], job[1]), jobs))
    for (case, variant, _), (code, output) in zip(jobs, results, strict=True):
        if variant == "clean":
            assert code == 0, f"{case.name}: {output}"
        else:
            # A crash or a failed import would prove nothing about the defect.
            assert code != 0, f"{case.name}: the seeded defect was not detected"
            assert re.search(r"ERR_ASSERTION|AssertionError", output), f"{case.name}: {output}"


def test_two_tenant_trace_passes_only_on_the_corrected_code() -> None:
    executable, trace = node(), ROOT / "two-tenant" / "trace.test.mjs"
    assert run(executable, trace, "clean")[0] == 0
    code, output = run(executable, trace, "seeded")
    assert code != 0
    assert "other organization sees nothing" in output
