"""Failed tests named in the plain text of a CI log: pytest, unittest, vitest or jest, node:test, cargo test.

The text comes from the failing tool and is untrusted. It is read, never run. A log that names no failure says nothing
about success: the result is `unknown`, and only a runner's own closing count can say that all passed.

A log may be written to waste time, so reading takes time that grows with its length and not faster. No pattern here may
try one long run of characters from more than one starting point.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from gefi_model.retrieval.untrusted import suspicion

MAX_LOG = 8 * 1024 * 1024
MAX_FAILURES = 200
SHOWN_FROM = 2_000
"""At most 500 characters of a text are shown. A secret that starts there is looked for with this much room."""
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*\x07")
_STAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ", re.MULTILINE)  # GitHub puts the time before each line
_SECRET = re.compile(
    r"\b(?:gh[pousr]_\w{20,}|github_pat_\w{20,}|sk[-_]\w[\w-]{16,}|AKIA[0-9A-Z]{16}|eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]*)"
    r"|(?i:\b(?:bearer|password|secret|token|api[_-]?key)\b[\s:=]*+)[^\s\"']{8,}"
)


@dataclass
class Failure:
    test_id: str
    runner: str
    line: int
    """Line of the log that names it."""
    path: str | None = None
    source_line: int | None = None
    message: str | None = None
    expected: str | None = None
    actual: str | None = None
    withheld: list[str] = field(default_factory=list)


_PYTEST = re.compile(r"^(?:FAILED|ERROR) (\S++)(?: - (.*))?$")
_UNITTEST = re.compile(r"^(?:FAIL|ERROR): (\w+) \(([\w.]+)\)")
_VITEST = re.compile(
    r"^\s*+(?:FAIL|\u00d7|\u2717)\s++(?:\|[^|]++\|\s++)?(\S+\.(?:test|spec)\.[cm]?[jt]sx?)(?=\s|$)(.*)$"
)
_SPACES = re.compile(r"\s{2,}")
_NODE = re.compile(r"^\s*not ok \d+ - (.+?)(?: # (SKIP|TODO).*)?$")
_CARGO = re.compile(r"^test (\S+) \.\.\. FAILED$")
_PANIC = re.compile(r"^thread '([^']+)' (?:\(\d+\) )?panicked at (?:'.*', )?([^\s:]+):(\d+)(?::\d+)?:?$")
_PLACE = (
    re.compile(r'^\s*File "([^"]+)", line (\d+)'),
    re.compile(r"^\s*(?:\u276f|at)\s++(?:.*?\()?(?:file://)?([^\s():]+\.[cm]?[jt]sx?):(\d+):\d+\)?"),
    re.compile(r"^([\w./-]+\.py):(\d+): "),
)
_ERROR = re.compile(r"^(?:E\s+)?((?:[\w.]+(?:Error|Exception|Failure|Exit))(?:: .*)?)$")
_EXPECTED = re.compile(r"^\s*(?:-\s+)?(?:Expected|expected|left|  left)\s*:\s+(.+)$")
_ACTUAL = re.compile(r"^\s*(?:\+\s+)?(?:Received|received|actual|Actual|right)\s*:\s+(.+)$")
_COUNTS = (
    # (runner, pattern of the closing line). Groups: failed, passed. Absent means none stated.
    ("vitest", re.compile(r"^\s*Tests\s+(?:(\d+) failed)?(?:\s*\|\s*)?(?:(\d+) passed)?.*$")),
    ("node", re.compile(r"^(?:#|\u2139) (?=(?:fail (\d+))?(?:pass (\d+))?)(?:fail|pass) \d+$")),
    ("cargo", re.compile(r"^test result: \w+\. (?=(\d+) passed; (\d+) failed)")),
)
# "3 passed, 1 error in 2s". An error in a fixture or an import is a failure that the word `failed` does not count.
_PYTEST_END = re.compile(r"^=* ?((?:\d+ [a-z]+(?:, )?)+) in [\d.]+s\b")
_TROUBLE = (
    re.compile(r"^\s*+(?:Test Files|Test Suites:|Tests:)\s++(?:.*\D)?[1-9]\d* failed\b"),
    re.compile(r"^\s*Errors\s+[1-9]\d* errors?\b"),
    re.compile(r"^\s*FAIL(?:ED)?\s+\S"),
    re.compile(r"^(?:=+ )?(?:ERROR|FAILED)\b"),
    re.compile(r"^error(?:\[E\d+\])?: "),
    re.compile(r"^test result: FAILED\b"),
    re.compile(r"^npm (?:ERR!|error) "),
    re.compile(r"^!+ .*(?:Interrupted|KeyboardInterrupt|stopping after)"),
    re.compile(r"(?:^|##\[error\]|\b)(?:Process completed|exited) with (?:exit )?code [1-9]\d*"),
)
"""Signs that something went wrong even though a count says that tests passed. With one of them nothing has passed."""


def extract(data: bytes) -> dict[str, Any]:
    """Failures with the log line that names each, and what the runner itself counted."""
    cut = len(data) > MAX_LOG
    # The end of a log holds the summary, so a long one keeps its end.
    text = _STAMP.sub("", _ANSI.sub("", data[-MAX_LOG:].decode("utf-8", "replace").replace("\r\n", "\n")))
    lines = text.split("\n")
    found: dict[tuple[str, str], Failure] = {}
    current: Failure | None = None
    failed = passed = ran = 0
    counted = trouble = False

    def put(item: Failure) -> Failure:
        return found.setdefault((item.runner, item.test_id), item)

    for number, line in enumerate(lines, 1):
        vitest = _vitest(line)
        trouble = trouble or any(p.search(line) for p in _TROUBLE)
        if (m := _PYTEST.match(line)) and (path := _python_file(m[1])):
            item = put(Failure(m[1], "pytest", number, path=path))
            item.message = item.message or m[2]
        elif m := _UNITTEST.match(line):
            name = m[2] if m[2].endswith("." + m[1]) else f"{m[2]}.{m[1]}"
            current = put(Failure(name, "unittest", number))
        elif vitest is not None:
            path, title = vitest
            current = put(Failure(f"{path} > {title}" if title else path, "vitest", number, path=path))
        elif (m := _NODE.match(line)) and not m[2]:
            current = put(Failure(m[1], "node", number))
        elif m := _CARGO.match(line):
            put(Failure(m[1], "cargo", number))
        elif m := _PANIC.match(line):
            current = put(Failure(m[1], "cargo", number))
            current.path, current.source_line = m[2], int(m[3])
        elif current is not None:
            _detail(current, line)
        if m := re.match(r"^Ran (\d+) tests? in ", line):
            ran = int(m[1])
        elif ran and (m := re.match(r"^(OK|FAILED)(?: \((.*)\))?$", line)):
            counts = {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", m[2] or "")}
            bad = counts.get("failures", 0) + counts.get("errors", 0)
            counted, failed = True, failed + bad
            passed, ran = passed + ran - bad - counts.get("skipped", 0) - counts.get("failures expected", 0), 0
        if m := _PYTEST_END.match(line):
            said = {word.rstrip("s"): int(n) for n, word in re.findall(r"(\d+) ([a-z]+)", m[1])}
            if said.keys() & {"passed", "failed", "error"}:
                counted = True
                failed += said.get("failed", 0) + said.get("error", 0)
                passed += said.get("passed", 0)
        for runner, pattern in _COUNTS:
            if (m := pattern.match(line)) and (m[1] or m[2]):
                counted = True
                a, b = (m[2], m[1]) if runner == "cargo" else (m[1], m[2])
                failed, passed = failed + int(a or 0), passed + int(b or 0)
    named = [f for f in found.values() if f.test_id]
    # A cargo test that panicked outside a test has a thread name and no result line. It stays, as it did fail.
    state = "failed" if named or failed else "passed" if counted and passed and not cut and not trouble else "unknown"
    return {
        "contract": "gefi.model.ci-log-evidence.draft",
        "state": state,
        "failures": [_shown(f) for f in named[:MAX_FAILURES]],
        "omitted": max(0, len(named) - MAX_FAILURES),
        "runner_counts": {"failed": failed, "passed": passed} if counted else None,
        "unnamed_failures": max(0, failed - len(named)) if counted else None,
        "trouble_stated": trouble,
        "log_truncated": cut,
        "content_trust": "untrusted_tool_output",
    }


def _python_file(test_id: str) -> str | None:
    """The file of `a/b.py` or `a/b.py::test`."""
    path = test_id.partition("::")[0]
    return path if path.endswith(".py") and len(path) > 3 else None


def _vitest(line: str) -> tuple[str, str] | None:
    """File and title of a failed test. The project, the retry note and the time after the title are left out.

    The end is taken off piece by piece. One pattern for all of it needs a time that grows with the square of the line.
    """
    m = _VITEST.match(line)
    if m is None:
        return None
    rest = m[2].rstrip()
    if rest.endswith("ms"):
        number = rest[:-2].rstrip()
        cut = number.rstrip("0123456789")
        if cut != number and cut[-1:].isspace():
            rest = cut.rstrip()
    if rest.endswith(")") and (at := rest.rfind("(")) > 0 and rest[at - 1].isspace() and ")" not in rest[at:-1]:
        rest = rest[:at].rstrip()
    if rest.endswith(" ]") and (at := _SPACES.sub(" ", rest).find(" [ ")) >= 0:
        rest = _SPACES.sub(" ", rest)[:at].rstrip()
    rest = rest.lstrip()
    if not rest:
        return m[1], ""
    title = rest[1:].strip()
    return (m[1], title) if rest.startswith(">") and rest[1:2].isspace() and title else None


def _detail(item: Failure, line: str) -> None:
    for pattern in _PLACE:
        if m := pattern.match(line):
            ours = not any(part in m[1] for part in ("node_modules", "site-packages", "/lib/python"))
            # Python names the innermost frame last, JavaScript names it first.
            if ours and (item.runner == "unittest" or item.source_line is None):
                item.path, item.source_line = m[1], int(m[2])
            return
    if item.message is None and (m := _ERROR.match(line.strip())):
        item.message = m[1]
    elif item.expected is None and (m := _EXPECTED.match(line)):
        item.expected = m[1]
    elif item.actual is None and (m := _ACTUAL.match(line)):
        item.actual = m[1]


def _shown(item: Failure) -> dict[str, Any]:
    out = {k: v for k, v in item.__dict__.items() if k != "withheld"}
    withheld = []
    for key in ("test_id", "message", "expected", "actual"):
        value = out[key]
        if value is None:
            continue
        value = value[:SHOWN_FROM]
        if reason := suspicion(value):
            out[key] = None
            withheld.append(f"{key}: {reason}")
        elif _SECRET.search(value):
            out[key] = _SECRET.sub("[removed]", value)[:500]
            withheld.append(f"{key}: looks_like_a_secret")
        else:
            out[key] = value[:500]
    return {**out, "withheld": withheld}
