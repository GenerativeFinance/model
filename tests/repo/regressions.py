"""Synthetic regressions with a known cause (#23).

Every case is a small Python product with a good commit, a failing commit and unrelated changes in between. The cause
is known because this file injects it. The author of the investigation code wrote the cases, so they show how it
behaves and not how well it would do on unseen failures. Session 5, an AI session, confirmed all 24 labels with separate
code. Adjudication by a person: not_run.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from repo.support import Repo

from gefi_model.canonical import canonical_bytes, sha256_hex
from gefi_model.contracts import DataClass, EvidenceClass, EvidenceReference, Integration
from gefi_model.contracts.evidence import ReceiptLocator
from gefi_model.ports import RetrievedSource

Files = dict[str, str | bytes | None]
CI = "platform/ci/"
SEEN = "2026-12-24T00:00:00Z"


def module(name: str, body: str, imports: str = "") -> Files:
    return {f"{CI}{name}.py": f'"""The {name} step."""\n{imports}\n\n{body}'}


BASE: Files = {
    **module("money", 'def parse(text):\n    if not text:\n        raise ValueError("amount is invalid")\n'
             "    return int(text)\n\n\ndef add(a, b):\n    return a + b\n"),
    **module("rates", 'def rate(name):\n    if name not in TABLE:\n        raise ValueError("amount is invalid")\n'
             '    return TABLE[name]\n\n\nTABLE = {"base": 2, "peak": 3}\n'),
    **module("ledger", "def total(rows):\n    out = 0\n    for row in rows:\n        out = add(out, parse(row))\n"
             "    return out\n", "from money import add, parse"),
    **module("invoice", "def invoice(rows, name):\n    return total(rows) * rate(name)\n",
             "from ledger import total\nfrom rates import rate"),
    **module("report", "def line(rows, name):\n    return label() + str(invoice(rows, name))\n",
             "from invoice import invoice\nfrom labels import label"),
    **module("labels", 'def label():\n    text = (Path(__file__).parent / "label.json").read_text()\n'
             "    return text.strip().strip('\\\"')\n", "from pathlib import Path"),
    f"{CI}label.json": '"Total: "\n',
    **module("mailer", 'def send(text):\n    return "sent " + text\n'),
    **module("archive", "def store(items):\n    return sorted(items)\n"),
    **module("clock", "def tick(n):\n    return n + 1\n"),
    f"{CI}tests/test_steps.py": '''import unittest

import clock
from invoice import invoice
from ledger import total
from mailer import send
from money import parse
from rates import rate
from report import line


class StepTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse("5"), 5)

    def test_rate(self):
        self.assertEqual(rate("peak"), 3)

    def test_total(self):
        self.assertEqual(total(["1", "2"]), 3)

    def test_invoice(self):
        self.assertEqual(invoice(["1", "2"], "peak"), 9)

    def test_line(self):
        self.assertEqual(line(["1", "2"], "peak"), "Total: 9")

    def test_send(self):
        self.assertEqual(send("a"), "sent a")

    def test_tick(self):
        self.assertEqual(clock.tick(1), 2)
''',
    "platform/docs/steps.md": "# Steps\n\nThe steps run in order.\n",
    "platform/package.json": '{"name": "platform"}\n',
}  # fmt: skip


def edit(path: str, old: str, new: str, tree: Files) -> Files:
    text = str(tree[CI + path])
    assert old in text, (path, old)
    return {CI + path: text.replace(old, new)}


def noise(count: int) -> Files:
    """Changes that cannot matter: new modules, a reworded document, a comment in a file that the tests load."""
    out: Files = {f"{CI}extra_{n}.py": f"def extra_{n}():\n    return {n}\n" for n in range(count)}
    out |= {"platform/docs/steps.md": "# Steps\n\nThe steps run one after another.\n"}
    out |= {CI + "archive.py": str(BASE[CI + "archive.py"]).replace("sorted(items)", "sorted(set(items))")}
    return out


@dataclass(frozen=True)
class Case:
    name: str
    family: str
    bad: Files
    test: str
    cause: frozenset[str]
    """Empty when the right answer is to abstain."""
    message: str = "AssertionError"
    good: Files = field(default_factory=lambda: dict(BASE))
    past: dict[str, int] = field(default_factory=dict)
    lessons: tuple[tuple[str, str, bool], ...] = ()
    """(path, symbol, revoked)"""
    base_missing: bool = False
    flip: Callable[[int, str], str] | None = None


def case(
    name: str, family: str, change: Files, test: str, *cause: str, extra: int = 6, message: str = "AssertionError",
    **options: Any,
) -> Case:  # fmt: skip
    bad = {**noise(extra), **change}
    return Case(name, family, bad, test, frozenset(CI + c for c in cause), message, **options)


SAME = "ValueError: amount is invalid"
PARSE = edit("money.py", "if not text:", "if len(text) < 2:", BASE)
RATE = edit("rates.py", '"peak": 3', '"peek": 3', BASE)
ADD = edit("money.py", "return a + b", "return a + b + 1", BASE)
RATE_WRONG = edit("rates.py", '"peak": 3', '"peak": 4', BASE)
LEDGER = edit("ledger.py", "out = 0", "out = 1", BASE)
INVOICE = edit("invoice.py", "* rate(name)", "* rate(name) + 1", BASE)
MAILER = edit("mailer.py", '"sent "', '"send "', BASE)
CLOCK = edit("clock.py", "n + 1", "n + 2", BASE)
LABEL: Files = {CI + "label.json": '"Sum: "\n'}
RENAMED: Files = {
    CI + "rates.py": None,
    CI + "tariffs.py": str(RATE_WRONG[CI + "rates.py"]),
    **edit("invoice.py", "from rates", "from tariffs", BASE),
}
TEST_FILE = str(BASE[CI + "tests/test_steps.py"])
OLD_BUG: Files = {**BASE, **MAILER}


def flaky(run: int, outcome: str) -> str:
    """Fails, passes, passes, passes: a runner fault that looks like a confirmed cause until it is repeated."""
    return ("failed", "passed", "failed", "passed", "passed", "passed")[min(run, 6) - 1]


CASES = (
    case("shared-message-parse", "shared error string", PARSE, "test_invoice", "money.py", message=SAME,
         past={CI + "rates.py": 3}),
    case("shared-message-rate", "shared error string", RATE, "test_invoice", "rates.py", message=SAME,
         past={CI + "money.py": 3}),
    case("shared-message-both-changed", "shared error string", {**RATE, **ADD}, "test_rate", "rates.py", message=SAME,
         past={CI + "money.py": 2}),
    case("repeated-cause", "shared error string", PARSE, "test_total", "money.py", message=SAME,
         past={CI + "money.py": 2}),
    case("direct-call", "changed function", MAILER, "test_send", "mailer.py"),
    case("module-call", "changed function", CLOCK, "test_tick", "clock.py"),
    case("two-steps-away", "changed function", ADD, "test_invoice", "money.py"),
    case("three-steps-away", "changed function", ADD, "test_line", "money.py", extra=14),
    case("neighbour-also-changed", "changed function", {**LEDGER, **MAILER, **CLOCK}, "test_invoice", "ledger.py"),
    case("reached-but-harmless", "changed function",
         {**INVOICE, **edit("money.py", "return int(text)", "return int(str(text))", BASE)}, "test_invoice",
         "invoice.py"),
    case("data-file", "data file", LABEL, "test_line", "label.json"),
    case("data-file-and-code", "data file", {**LABEL, **edit("money.py", "int(text)", "int(text.strip())", BASE)},
         "test_line", "label.json"),
    case("rename-with-change", "path rename", RENAMED, "test_invoice", "rates.py", "tariffs.py", "invoice.py",
         "tests/test_steps.py", good=dict(BASE)),
    case("two-faults-first-test", "two failures at once", {**ADD, **MAILER}, "test_total", "money.py"),
    case("two-faults-second-test", "two failures at once", {**ADD, **MAILER}, "test_send", "mailer.py"),
    case("two-faults-one-test", "two failures at once", {**ADD, **RATE_WRONG}, "test_invoice", "money.py", "rates.py"),
    case("test-changed", "test changed", {CI + "tests/test_steps.py": TEST_FILE.replace('"sent a"', '"sent b"')},
         "test_send", "tests/test_steps.py"),
    case("lesson-helps", "lesson", {**LEDGER, **edit("invoice.py", "total(rows)", "int(total(rows))", BASE)},
         "test_invoice", "ledger.py", lessons=((CI + "ledger.py", "total", False),)),
    case("lesson-revoked", "lesson", {**INVOICE, **edit("rates.py", "return TABLE[name]", "return int(TABLE[name])",
         BASE)}, "test_invoice", "invoice.py", lessons=((CI + "rates.py", "rate", True),)),
    case("lesson-misleads", "lesson", {**INVOICE, **edit("rates.py", "return TABLE[name]", "return int(TABLE[name])",
         BASE)}, "test_invoice", "invoice.py", lessons=((CI + "rates.py", "rate", False),)),
    case("flaky-runner", "flaky runner", LEDGER, "test_send", flip=flaky),
    case("passes-on-replay", "flaky runner", CLOCK, "test_send"),
    case("base-unavailable", "unavailable base", MAILER, "test_send", base_missing=True),
    case("broken-before", "failure is older", LEDGER, "test_send", good=OLD_BUG),
)  # fmt: skip

# The rename also has to bring back the test's import, which this case changes together with it.
_renamed = next(c for c in CASES if c.name == "rename-with-change")
_renamed.bad[CI + "tests/test_steps.py"] = TEST_FILE.replace("from rates", "from tariffs")


class Lessons:
    """A `KnowledgeStore` that serves lesson documents. A revoked one is served once and then withdrawn."""

    integration = Integration.MOCK

    def __init__(self, items: tuple[tuple[str, str, bool], ...], known_at: str = "2026-01-01T00:00:00Z") -> None:
        self.items, self.known_at, self.asked = items, known_at, 0

    def search(self, query: str, limit: int) -> tuple[RetrievedSource, ...]:
        self.asked += 1
        out = []
        for number, (path, symbol, revoked) in enumerate(self.items):
            if revoked and self.asked > 1:
                continue
            body = canonical_bytes(
                {
                    "contract": "gefi.model.lesson.v1", "known_at": self.known_at,
                    "valid_from": "2026-01-01T00:00:00Z", "expires_at": "2027-01-01T00:00:00Z",
                    "affected": [
                        {"path": path, "symbol": symbol, "defective_sha256": "1" * 64, "repaired_sha256": "2" * 64}
                    ],
                }
            )  # fmt: skip
            reference = EvidenceReference(
                reference_id=f"lesson-{number}", title="synthetic lesson",
                locator=ReceiptLocator(contract="gefi.model.lesson.v1", digest=hashlib.sha256(body).hexdigest()),
                content_sha256=sha256_hex(body), data_class=DataClass.SYNTHETIC, evidence_class=EvidenceClass.DEMO,
                retrieved_at=SEEN,
            )  # fmt: skip
            out.append(RetrievedSource(reference, body))
        return tuple(out[:limit])


def build(case: Case, folder: Path) -> tuple[Repo, str, str]:
    """The case as a repository, with its good and failing commit. The changes arrive one file per commit."""
    repo = Repo(folder)
    good = repo.commit("good", case.good)
    bad = good
    for path, text in sorted(case.bad.items()):
        bad = repo.commit(f"change {path}", {path: text})
    return repo, good, bad
