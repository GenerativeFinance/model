"""What later became true about a rehearsed question may judge the answer, and must not have been its input.

Session E's pairing decides that from approved lineage (issue 133). integration: mock
"""

from __future__ import annotations

import importlib
import importlib.util
from typing import Any

import pytest
from integration.platform_world import World
from knowledge.test_datasets import RULE, cell
from knowledge.test_datasets import ask as view_request

from gefi_model.errors import GefiModelError
from gefi_model.knowledge.datasets import Access

if importlib.util.find_spec("gefi_model.knowledge.pairing") is None:
    pytest.skip("not_run: session E's pairing of input and target is not in this tree", allow_module_level=True)
pairing: Any = importlib.import_module("gefi_model.knowledge.pairing")
lineage: Any = importlib.import_module("gefi_model.knowledge.lineage")

REVIEWER = Access("reviewer", "tenant-a", frozenset())
LATER = "2026-01-22"


class Judged:
    """The rehearsed question, and the outcome that arrived after it."""

    def __init__(self) -> None:
        self.world = World()
        self.found = self.world.run()
        self.data: Any = self.world.desk.data  # The lineage methods come with the same part as the pairing.
        self.me = self.world.access["tenant-a"]
        self.pairs = pairing.Pairing(self.data)
        self.outcome("outcome-1", "1900.00")
        self.world.desk.clock.now = "2026-01-27T00:00:00Z"

    def outcome(self, name: str, amount: str, day: str = "25") -> None:
        late = cell(name, amount, entity="demo-company", period=LATER, known=f"2026-01-{day}T00:00:00Z")
        self.world.desk.deliver(name, late, at=f"2026-01-{day}T00:00:00Z")

    def target(self, period: str = LATER) -> str:
        asked = view_request(
            role="target", entities=("demo-company",), periods=(period,), cutoff="2026-01-26T00:00:00Z"
        )
        found: str = self.data.freeze(self.me, "balances", asked, "computation")[0]
        return found

    def state(self, statement: Any) -> int:
        seq: int = self.data.state_lineage(self.me, statement)
        self.data.decide_lineage(REVIEWER, seq, "approve")
        return seq

    def explain(self) -> int:
        """A person says what the sources and the dataset are, and another one approves it."""
        for name in ("file-1", "outcome-1"):
            self.state(
                lineage.SourceFamily(subject=name, family="demo-books", origin="first_hand", evidence_sha256="a" * 64)
            )
        names = {field.name: field.name for field in RULE.fields}
        return self.state(
            lineage.DatasetMeaning(
                subject="balances",
                entity_scheme="demo",
                entities={"demo-company": "demo-company"},
                metrics=names,
                evidence_sha256="b" * 64,
            )
        )

    def why(self, period: str = LATER) -> str:
        with pytest.raises(GefiModelError) as caught:
            self.pairs.decide(self.me, self.world.view, self.target(period))
        return caught.value.code


def test_an_outcome_judges_the_answer_only_with_an_approved_lineage() -> None:
    life = Judged()
    bare = life.pairs.decide(life.me, life.world.view, life.target())
    assert (bare.standing, set(bare.reasons)) == ("unverified", {"family_missing", "mapping_missing"})
    with pytest.raises(GefiModelError):
        life.pairs.confirm(life.me, bare)
    life.explain()
    pair = life.pairs.decide(life.me, life.world.view, life.target())
    assert pair.standing == "verified"
    life.pairs.confirm(life.me, pair)
    # It is about exactly the view that the answer rests on, and the answer stays what it was.
    given = {item.name: item.digest for step in life.found.steps for item in step.evidence}
    assert pair.input_view == given["input_view"]
    assert life.found.outcome == "simulated"


def test_the_input_itself_is_no_outcome() -> None:
    life = Judged()
    life.explain()
    assert life.why("2025-12-31") == "target_in_input"


def test_a_correction_a_withdrawn_statement_and_a_withdrawn_source_end_the_pair() -> None:
    def verified() -> tuple[Judged, Any, int]:
        life = Judged()
        seq = life.explain()
        return life, life.pairs.decide(life.me, life.world.view, life.target()), seq

    def ended(life: Judged, pair: Any) -> str:
        with pytest.raises(GefiModelError) as caught:
            life.pairs.confirm(life.me, pair)
        return caught.value.code

    life, pair, _ = verified()
    life.outcome("outcome-2", "1950.00", day="28")
    assert ended(life, pair) == "pair_changed"

    life, pair, seq = verified()
    life.data.decide_lineage(REVIEWER, seq, "withdraw")
    assert ended(life, pair) == "pair_changed"

    life, pair, _ = verified()
    life.world.desk.research.revoke("source:file-1", actor="rights-officer", reason="withdrawn")
    assert ended(life, pair) == "derivative_revoked"


def test_another_tenant_cannot_pair_these_views() -> None:
    life = Judged()
    life.explain()
    with pytest.raises(GefiModelError):
        life.pairs.decide(life.world.access["tenant-b"], life.world.view, life.target())
