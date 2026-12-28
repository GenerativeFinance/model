"""Runs named pytest tests inside the guest and writes /out/tests.json. A test is named by its node id.

pytest has to be in the image. Configuration, `conftest.py` and plugins of the tree are used, so a test manifest has
to protect them. The report is a claim by the guest, as harness.py says.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import traceback
from collections.abc import Callable
from typing import Any

PASSED, FAILED, SKIPPED, NOT_RUN = 90, 1, 91, 92
NO_REPORT = 3
REPORT = "/out/tests.json"
WORK = "/work"
_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*\.py::[^\0\n]+")


class Record:
    """Which test ran, and how each of its three phases ended."""

    def __init__(self) -> None:
        self.phases: dict[str, str] = {}
        self.names: set[str] = set()

    def pytest_runtest_logreport(self, report: Any) -> None:
        self.names.add(report.nodeid)
        # A test that was expected to fail and did not is no plain pass, and neither is one that failed as expected.
        self.phases[report.when] = "skipped" if hasattr(report, "wasxfail") else report.outcome


def one(test_id: str) -> int:
    if not _ID.fullmatch(test_id):
        return NOT_RUN
    import pytest

    record = Record()
    sys.path.insert(0, WORK)
    status = pytest.main(["-p", "no:cacheprovider", "--rootdir", WORK, "-q", test_id], plugins=[record])
    if not record.names:
        return NOT_RUN
    if record.names != {test_id} or status != 0:  # The name of a whole class would start several tests.
        return FAILED if status else NOT_RUN
    if "skipped" in record.phases.values():
        return SKIPPED
    return PASSED if record.phases == dict.fromkeys(("setup", "call", "teardown"), "passed") else FAILED


def alone() -> None:
    """End what a test left running. Only process 1 of a guest does this: nothing inside can kill it, or be missed."""
    while os.getpid() == 1:
        with contextlib.suppress(ProcessLookupError):
            os.kill(-1, signal.SIGKILL)
        try:
            os.waitpid(-1, 0)
        except ChildProcessError:
            return


def publish(outcomes: dict[str, str]) -> int:
    """Write the report while nobody else is alive, and into nothing that a test put there."""
    alone()
    if os.getpid() == 1:
        os.chmod("/out", 0o700)  # a test may have closed it
    if os.path.lexists(REPORT):
        os.unlink(REPORT)
    with open(REPORT, "x", encoding="utf-8") as handle:
        json.dump(outcomes, handle)
    return 0 if set(outcomes.values()) <= {"passed", "skipped"} else 1


def guarded(run: Callable[[], dict[str, str]]) -> int:
    """After any failure a report in /out may come from a test. The exit code then tells the host to read none."""
    if os.getpid() == 1:
        signal.signal(signal.SIGINT, signal.SIG_DFL)  # The kernel drops a signal that process 1 does not handle.
    try:
        return publish(run())
    except BaseException:  # noqa: BLE001 - also an interrupt
        traceback.print_exc()
        return NO_REPORT


# End of the guard


def every() -> dict[str, str]:
    with open("/in/tests.json", encoding="utf-8") as handle:
        test_ids = json.load(handle)
    names = {PASSED: "passed", SKIPPED: "skipped", NOT_RUN: "not_run"}
    outcomes = {}
    for test_id in test_ids:
        done = subprocess.run([sys.executable, "-I", "-B", __file__, test_id], check=False, cwd=WORK)  # noqa: S603 - host's ids
        outcomes[test_id] = names.get(done.returncode, "failed")
        alone()
    return outcomes


def main() -> int:
    return one(sys.argv[1]) if len(sys.argv) == 2 else guarded(every)


if __name__ == "__main__":
    raise SystemExit(main())
