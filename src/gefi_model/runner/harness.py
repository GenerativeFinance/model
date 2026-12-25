"""Runs named Python unittest cases inside the guest and writes /out/tests.json.

Each test gets its own process, so one test cannot edit another's result in memory. The code under test still runs as
the same user as this harness. The report is therefore a claim by the guest, and the host checks it against the
manifest and the exit code. It is not proof that the tests were honest.
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest

# Not 0: code under test that ends the process early, for example with os._exit(0), must not count as a pass.
PASSED, FAILED, SKIPPED, NOT_RUN = 90, 1, 91, 92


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
    return SKIPPED if result.skipped else PASSED


def main() -> int:
    if len(sys.argv) == 2:
        return one(sys.argv[1])
    with open("/in/tests.json", encoding="utf-8") as handle:
        test_ids = json.load(handle)
    names = {PASSED: "passed", SKIPPED: "skipped", NOT_RUN: "not_run"}
    outcomes = {}
    for test_id in test_ids:
        done = subprocess.run([sys.executable, "-I", "-B", __file__, test_id], check=False)  # noqa: S603 - host's ids
        outcomes[test_id] = names.get(done.returncode, "failed")
    with open("/out/tests.json", "w", encoding="utf-8") as handle:
        json.dump(outcomes, handle)
    return 0 if set(outcomes.values()) <= {"passed", "skipped"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
