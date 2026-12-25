"""Run Node tests in fresh Linux namespaces.

This is a stopgap until the isolated executor (#13) exists. The tests get no network, no other processes and an empty
/home, /root, /tmp and /run. It is not qualified: the kernel is shared, system directories stay readable, and memory
is not limited. Receipts therefore say `enforced: false`.

The code under test shares a process with its tests, so hostile code could forge a report. A person must read the patch.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from gefi_model.canonical import digest
from gefi_model.contracts import Isolation, TestOutcome, ToolchainEntry
from gefi_model.errors import GefiModelError, ReasonCode
from gefi_model.pilots.spec import SuiteFile

_OUTPUT_LIMIT = 4 * 1024 * 1024
_SETUP = """
set -eu
mount --bind "$1" /mnt
for place in /home /root /tmp /var/tmp /run; do
  if [ -d "$place" ]; then mount -t tmpfs -o size=64m none "$place"; fi
done
cd "/mnt/$2"
ulimit -c 0 -f 65536 -t "$3"
shift 3
exec setpriv --no-new-privs --bounding-set=-all --inh-caps=-all "$@"
"""
_NAMESPACES = ("unshare", "--user", "--map-root-user", "--net", "--ipc", "--pid", "--fork", "--kill-child", "--mount")
# Succeeds only if there is no route out, the user's files are gone and no mount can be undone.
_PROBE = (
    "test \"$(tail -n +3 /proc/net/dev | grep -cv '^ *lo:')\" = 0"
    ' && test -z "$(ls -A /home /root /tmp | grep -v :)" && ! umount /tmp 2>/dev/null'
)


@dataclass(frozen=True)
class SuiteRun:
    outcomes: tuple[TestOutcome, ...]
    assertion_failures: bool
    """Every failure was an assertion, and not a crash or a missing module."""
    wall_ms: int


class Sandbox:
    def __init__(self, *, require_isolation: bool = True) -> None:
        """Without isolation, run only code that is trusted, such as this repository's own fixtures."""
        node = shutil.which("node")
        if node is None:
            raise GefiModelError(ReasonCode.UNAVAILABLE, "Node is not installed")
        self._node = str(Path(node).resolve())
        self.isolated = self._probe()
        if require_isolation and not self.isolated:
            raise GefiModelError(ReasonCode.UNAVAILABLE, "this host cannot run tests without network and file access")
        version = subprocess.run([self._node, "--version"], capture_output=True, text=True, check=True).stdout  # noqa: S603
        self.toolchain = (ToolchainEntry(name="node", version=version.strip().lstrip("v")),)
        self.isolation = Isolation(
            profile="linux-namespaces-unqualified" if self.isolated else "none",
            network="denied" if self.isolated else "allowed",
            enforced=False,
        )

    def _command(self, tree: Path, workdir: str, seconds: int, *command: str) -> list[str]:
        shell = ("bash", "-c", _SETUP, "sandbox", str(tree), workdir, str(seconds))
        return [*_NAMESPACES, "--mount-proc", *shell, *command]

    def _probe(self) -> bool:
        try:
            command = self._command(Path("/usr"), ".", 10, "bash", "-c", _PROBE)
            done = subprocess.run(command, capture_output=True, check=False, timeout=20)  # noqa: S603
        except (OSError, subprocess.TimeoutExpired):
            return False
        return done.returncode == 0

    def run(self, tree: Path, workdir: str, arguments: tuple[str, ...], suite: SuiteFile, seconds: int) -> SuiteRun:
        """Run one test file. A suite that does not report exactly its tests counts as not run."""
        test = os.path.relpath(suite.path, workdir)
        node = (self._node, *arguments, "--test", "--test-reporter=tap", test)
        command = self._command(tree, workdir, seconds, *node) if self.isolated else list(node)
        started = time.monotonic()
        with subprocess.Popen(  # noqa: S603
            command,
            cwd=None if self.isolated else tree / workdir,
            env={"PATH": "/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8", "NO_COLOR": "1"},  # noqa: S108
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        ) as process:
            try:
                output, _ = process.communicate(timeout=seconds)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate()
                raise GefiModelError(ReasonCode.TIMED_OUT, "the tests ran out of time") from None
        elapsed = round((time.monotonic() - started) * 1000)
        if len(output) > _OUTPUT_LIMIT:
            raise GefiModelError(ReasonCode.BUDGET_EXCEEDED, "the tests printed too much")
        return SuiteRun(*read_tap(output.decode("utf-8", "replace"), suite), elapsed)


def read_tap(text: str, suite: SuiteFile) -> tuple[tuple[TestOutcome, ...], bool]:
    found: dict[int, str] = {}
    results = re.findall(r"(?m)^(not ok|ok) (\d+) - (.*?)( # (?:SKIP|TODO)\b.*)?$", text)
    for verdict, position, _, directive in results:
        found[int(position)] = "skipped" if directive else "passed" if verdict == "ok" else "failed"
    names = [name for _, _, name, _ in results]
    complete = (
        set(found) == set(range(1, suite.tests + 1))
        and len(results) == suite.tests
        and digest(names) == suite.names_sha256
    )
    outcomes = tuple(
        TestOutcome.model_validate({"test_id": suite.test_id(n), "outcome": found[n] if complete else "not_run"})
        for n in range(1, suite.tests + 1)
    )
    failed = sum(o.outcome == "failed" for o in outcomes)
    return outcomes, complete and len(re.findall(r"(?m)^\s+code: 'ERR_ASSERTION'", text)) == failed
