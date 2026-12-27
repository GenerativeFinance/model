"""Runs named pytest tests inside the guest and writes /out/tests.json. A test is named by its node id.

pytest has to be in the image. Configuration, `conftest.py` and plugins of the tree are used, so a test manifest has
to protect them. The report is a claim by the guest, as harness.py says.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from typing import Any

PASSED, FAILED, SKIPPED, NOT_RUN = 90, 1, 91, 92
WORK = "/work"
_ID = re.compile(r"(?!.*(?:^|/)\.\.?/)[A-Za-z0-9_][A-Za-z0-9_./-]*\.py::[^\0\n]+")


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


def main() -> int:
    if len(sys.argv) == 2:
        return one(sys.argv[1])
    with open("/in/tests.json", encoding="utf-8") as handle:
        test_ids = json.load(handle)
    names = {PASSED: "passed", SKIPPED: "skipped", NOT_RUN: "not_run"}
    outcomes = {}
    for test_id in test_ids:
        done = subprocess.run([sys.executable, "-I", "-B", __file__, test_id], check=False, cwd=WORK)  # noqa: S603 - host's ids
        outcomes[test_id] = names.get(done.returncode, "failed")
    with open("/out/tests.json", "w", encoding="utf-8") as handle:
        json.dump(outcomes, handle)
    return 0 if set(outcomes.values()) <= {"passed", "skipped"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
