"""A chain from a source to a brief, and what each change does to it (issue #127). All records are invented.

Two tenants hold data of the same kind. `uv run python tests/knowledge/rights_cases.py` writes the file for other
sessions.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path[:0] = [str(Path(__file__).parents[1])]

from knowledge.test_catalogue import ONE, profile
from knowledge.test_datasets import ALL, A, B, Desk, ask, cell
from knowledge.test_offer import KNOWN, terms
from knowledge_support import H, right, source

from gefi_model.contracts.common import Integration
from gefi_model.knowledge.datasets import Access
from gefi_model.knowledge.offer import Offer
from gefi_model.knowledge.rights import Rights, RightsState, Subject

FILE = Path(__file__).parents[2] / "experiments/adaptation/rights-cases.v1.json"
PURPOSE = "credit_review"
OFFICER = Access("rights-officer", "tenant-a", frozenset())
NOW, END = "2026-02-01T00:00:00Z", "2026-02-10T00:00:00Z"
LATER = {"role": "target", "cutoff": "2026-01-25T00:00:00Z", "periods": ("2026-01-16",)}


class Chain:
    """Source, delivery, input view, target view, brief and specialist of tenant A, and one view of tenant B."""

    def __init__(self, integration: Integration = Integration.MOCK) -> None:
        self.desk = desk = Desk(integration=integration)
        desk.research.register_source(source("product"))
        for kind in ALL:
            desk.research.decide_right(right(kind, "product"))
        desk.deliver("file-1", cell("r1"), expires_at=END)
        desk.deliver("file-b", cell("r9", "77"), access=B, dataset="other")
        desk.deliver("file-2", cell("r2", "20", period="2026-01-16", known="2026-01-17T00:00:00Z"),
                     at="2026-01-18T00:00:00Z")  # fmt: skip
        desk.clock.now = NOW
        freeze = desk.data.freeze
        self.view = freeze(A, "balances", ask(), "computation")[0]
        self.target = freeze(A, "balances", ask(**LATER), "computation")[0]
        self.other = freeze(B, "other", ask(), "computation")[0]
        self.brief = desk.research.register_derivative(
            "brief-1", kind="answer", use="commercial", parents=[f"dataset:{self.view}"], actor="writer"
        )
        self.rights = self.reader()

    def reader(self, **over: Any) -> Rights:
        fields: dict[str, Any] = {
            "terms": [terms(integration=self.desk.data.integration)], "tools": frozenset({"ratio_reader"}),
            "engines": frozenset({H("engine")}), "knowledge": KNOWN, **over,
        }  # fmt: skip
        return Rights(self.desk.data, Offer(ONE, [profile(ONE)], self.desk.data, **fields))

    def subjects(self) -> dict[str, tuple[Access, Subject]]:
        return {
            "input_view": (A, Subject(kind="view", identity=self.view)),
            "target_view": (A, Subject(kind="view", identity=self.target)),
            "brief": (A, Subject(kind="derivative", identity=self.brief)),
            "specialist": (A, Subject(kind="specialist", identity="SYN-1@v1")),
            "other_tenant_view": (B, Subject(kind="view", identity=self.other)),
        }

    def states(self) -> dict[str, RightsState]:
        return {
            name: self.rights.state(access, subject, "computation", PURPOSE)
            for name, (access, subject) in self.subjects().items()
        }


def revoke(chain: Chain) -> None:
    chain.desk.research.revoke("source:file-1", actor="rights-officer", reason="withdrawn")


def deny(chain: Chain) -> None:
    chain.desk.research.decide_right(right("commercial", "file-1", decision="denied", decided_at=NOW))


def narrow(chain: Chain) -> None:
    chain.desk.data.narrow(OFFICER, "balances", frozenset())


def expire(chain: Chain) -> None:
    chain.desk.clock.now = END


def correct_target(chain: Chain) -> None:
    chain.desk.deliver("file-3", cell("r3", "21", period="2026-01-16", known="2026-01-31T00:00:00Z"))


def end_version(chain: Chain) -> None:
    chain.rights = chain.reader(terms=[terms(integration=Integration.MOCK, withdrawn_at=NOW)])


def unknown_version(chain: Chain) -> None:
    chain.rights = chain.reader(terms=[])


CHANGES: dict[str, Callable[[Chain], None]] = {
    "nothing": lambda _: None,
    "source_revoked": revoke,
    "use_denied": deny,
    "purpose_narrowed": narrow,
    "grant_expired": expire,
    "target_corrected": correct_target,
    "version_withdrawn": end_version,
    "version_terms_absent": unknown_version,
}


def render() -> str:
    steps = []
    for name, change in CHANGES.items():
        chain = Chain()
        kept = chain.states()
        change(chain)
        after = chain.states()
        steps.append(
            {
                "change": name,
                "at": chain.desk.clock.now,
                "subjects": {
                    subject: {
                        "before": kept[subject].state,
                        "kept_answer_still_current": chain.rights.current(chain.subjects()[subject][0], kept[subject]),
                        "after": state.state,
                        "reasons": list(state.reasons),
                    }
                    for subject, state in after.items()
                },
            }
        )
    example = Chain().states()["input_view"].model_dump(mode="json")
    body = {
        "fixture": "gefi.model.rights-cases.v1",
        "integration": "mock",
        "note": "Invented records. The specialist is never allowed, because mock data qualifies nothing.",
        "example": example,
        "steps": steps,
    }
    return json.dumps(body, indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    FILE.write_text(render(), encoding="utf-8")
