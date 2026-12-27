"""Runs named Python unittest cases inside the guest and writes /out/tests.json.

Each test gets its own process, so one test cannot edit another's result in memory. The code under test still runs as
the same user as this harness. The report is therefore a claim by the guest, and the host checks it against the
manifest and the exit code. It is not proof that the tests were honest.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import traceback
import unittest
from collections.abc import Callable

# Not 0: code under test that ends the process early, for example with os._exit(0), must not count as a pass.
PASSED, FAILED, SKIPPED, NOT_RUN = 90, 1, 91, 92
NO_REPORT = 3
REPORT = "/out/tests.json"


def one(test_id: str) -> int:
    sys.path.insert(0, "/work")
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromName(test_id)
    if loader.errors or suite.countTestCases() != 1:
        sys.stdout.write("\n".join(map(str, loader.errors)) + "\n")
        return NOT_RUN
    result = unittest.TextTestRunner(stream=sys.stdout).run(suite)
    if not result.wasSuccessful() or result.testsRun != 1:
        return FAILED
    # As in the other harnesses, a test that failed as expected is no pass.
    return SKIPPED if result.skipped or result.expectedFailures else PASSED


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
        done = subprocess.run([sys.executable, "-I", "-B", __file__, test_id], check=False)  # noqa: S603 - host's ids
        outcomes[test_id] = names.get(done.returncode, "failed")
        alone()
    return outcomes


def main() -> int:
    return one(sys.argv[1]) if len(sys.argv) == 2 else guarded(every)


if __name__ == "__main__":
    raise SystemExit(main())
