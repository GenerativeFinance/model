"""The walkthrough of issue #116: one question through the real components of six sessions. integration: mock"""

from __future__ import annotations

from typing import Any

import pytest
from integration.platform_world import MODEL, NOW, SCOPE, USE, VENTURE, VERSION, Double, Venture, World, market
from knowledge.test_datasets import ask as view_request
from knowledge.test_datasets import cell
from pydantic import ValidationError

from gefi_model.controller.trace import STEPS, Finding, Scope, SpecialistTrace, TraceStep, trace
from gefi_model.errors import GefiModelError

ENGINES = [
    Double,
    pytest.param(
        Venture,
        marks=pytest.mark.skipif(not VENTURE, reason="not_run: session D's venture models are not in this tree"),
    ),
]


def states(found: SpecialistTrace) -> list[str]:
    return [step.state for step in found.steps]


def why(found: SpecialistTrace) -> tuple[str, tuple[str, ...]]:
    (step,) = [step for step in found.steps if step.state == "refused"]
    return step.step, step.refused


@pytest.mark.parametrize("engine", ENGINES)
def test_a_complete_trace_is_a_simulation_and_names_everything_that_is_open(engine: Any) -> None:
    world = World(engine())
    found = world.run()
    assert (found.outcome, found.authorizes) == ("simulated", "nothing")
    assert states(found) == ["held", "held", "held", "open", "open", "open"]
    names = {f"{step.step}.{item.name}" for step in found.steps for item in step.evidence}
    assert names >= {
        "identity.profile", "data_rights.input_view", "proposal.route", "calculation.engine", "calculation.receipt",
        "scientific_status.case_set", "standing.decision",
    }  # fmt: skip
    if engine is Venture:
        assert {"calculation.receipt_startup", "calculation.receipt_valuation"} <= names
    science, standing = found.steps[4], found.steps[5]
    assert {"s0_not_run", "s3_not_run", "s2_mock"} <= set(science.unavailable), "five of six stages never ran"
    assert standing.unavailable
    assert world.market.discover("tenant-a", USE, NOW) == ()


@pytest.mark.parametrize("engine", ENGINES)
def test_two_fresh_worlds_give_the_same_trace_byte_for_byte(engine: Any) -> None:
    first, second = World(engine()).run(), World(engine()).run()
    assert first.canonical() == second.canonical()
    assert SpecialistTrace.model_validate_json(first.canonical()) == second


def test_an_incomplete_import_closure_stops_before_anything_is_asked() -> None:
    world = World(closure="incomplete")
    found = world.run()
    assert why(found) == ("identity", ("import_closure_incomplete",))
    assert states(found)[1:] == ["not_reached"] * 5
    assert world.calls == (0, 0)


@pytest.mark.parametrize(
    ("change", "step", "code"),
    [
        ({"tenant": "tenant-b"}, "data_rights", "dataset_not_admitted"),
        ({"model_version": "runway-0.9.0"}, "identity", "version_not_current"),
        ({"model_id": "GF-M99"}, "identity", "model_unknown"),
        ({"purpose": "marketing"}, "data_rights", "dataset_not_admitted"),
        ({"as_of": "2026-01-10T00:00:00Z"}, "data_rights", "asked_for_another_time"),
    ],
)
def test_another_tenant_version_purpose_or_time_is_refused_without_a_call(
    change: dict[str, str], step: str, code: str
) -> None:
    world = World()
    found = world.run(Scope(**{**SCOPE.model_dump(), **change}))
    assert (why(found)[0], code in why(found)[1]) == (step, True)
    assert world.calls == (0, 0)
    assert all(not (s.model_calls or s.engine_calls) for s in found.steps)


def test_a_principal_without_a_grant_gets_no_model_and_no_engine() -> None:
    world = World()
    found = world.run(Scope(**{**SCOPE.model_dump(), "principal": "visitor"}))
    assert why(found) == ("proposal", ("route_abstained", "nothing_permitted"))
    assert world.calls == (0, 0)


@pytest.mark.parametrize("engine", ENGINES)
def test_one_cent_is_a_difference_although_every_receipt_fits(engine: Any) -> None:
    found = World(engine(skew=1)).run()
    assert why(found) == ("calculation", ("figure_differs:/projection/periods/1/closingMinor",))
    assert states(found)[4:] == ["not_reached"] * 2


def test_what_was_observed_later_changes_nothing_and_cannot_be_used() -> None:
    before, world = World().run(), World()
    data, me = world.desk.data, world.access["tenant-a"]
    held = data.view(me, world.view)[0].view_sha256
    # The outcome of the period arrives after the question, first in one version and then in another.
    for name, amount in (("late-1", "1900.00"), ("late-2", "1950.00")):  # Close enough to the history to be admitted.
        late = cell(name, amount, entity="demo-company", period="2026-01-22", known="2026-01-24T00:00:00Z")
        world.desk.deliver(name, late, at="2026-01-25T00:00:00Z")
        assert data.replay(me, world.view) == "reproduced"
    assert data.view(me, world.view)[0].view_sha256 == held
    given = {i.name: i.digest for i in before.steps[1].evidence}
    assert given["input_view"] == world.view
    # A view that ends after the question is refused, although its rows are permitted.
    asked = view_request(entities=("demo-company",), cutoff="2026-01-26T00:00:00Z")
    world.desk.clock.now = "2026-01-27T00:00:00Z"
    world.view, _ = data.freeze(me, "balances", asked, "computation")
    world.desk.clock.now = NOW
    assert why(world.run()) == ("data_rights", ("view_after_the_question",))
    assert world.calls == (0, 0)


def test_a_withdrawal_after_a_warm_listing_ends_listing_and_trace_in_the_same_objects() -> None:
    shelf: Any = pytest.importorskip("marketplace_test")
    world = World()
    # Invented receipts that say `integrated`, so that something is listed. They never leave this test.
    full = shelf.snapshot((world.key,), versions=(
        market.Version(*world.key, shelf.parts(world.key), frozenset({USE}), shelf.shared.OWNER),
    ), licences=world.snapshot.licences)  # fmt: skip
    warm = market.Marketplace(full, world.offer)
    assert [(item.model_id, item.version) for item in warm.discover("tenant-a", USE, NOW)] == [(MODEL, VERSION)]
    shown = warm.revision
    earlier = world.run()
    kept, calls = earlier.canonical(), world.calls
    world.desk.research.revoke("source:product", actor="rights-officer", reason="withdrawn")
    assert warm.discover("tenant-a", USE, NOW) == ()
    with pytest.raises(GefiModelError):
        warm.admit("tenant-a", world.key, USE, NOW, shown=shown, run_id="run-1")
    later = world.run()
    assert (why(later)[0], "source_revoked" in why(later)[1]) == ("data_rights", True)
    assert world.calls == calls, "nothing ran again"
    assert earlier.canonical() == kept, "what was true then stays on record"
    assert earlier.digest() != later.digest()


def test_every_component_has_to_answer_for_the_scope_that_was_asked() -> None:
    for name in STEPS:
        world = World()
        real = world.components[name]
        other = Scope(**{**SCOPE.model_dump(), "tenant": "tenant-b"})

        def swapped(scope: Scope, seen: Any, real: Any = real, other: Scope = other) -> Finding:
            found: Finding = real(scope, seen)
            return Finding(other, found.integration, found.evidence, found.refused, found.unavailable)

        step, codes = why(world.run(SCOPE, **{name: swapped}))
        assert (step, codes[0]) == (name, "answered_for_another_scope")


def test_a_component_that_is_away_refuses_and_a_trace_cannot_be_dressed_up() -> None:
    def away(*_: Any) -> Finding:
        raise OSError("no such store")

    assert why(World().run(standing=away)) == ("standing", ("component_unavailable",))
    with pytest.raises(GefiModelError, match="every step"):
        trace(SCOPE, {}, source_sha="0" * 40)
    good = World().run().model_dump()
    for change in (
        {"outcome": "awaits_people"},  # a mock
        {"outcome": "refused"},
        {"steps": good["steps"][::-1]},
        {"authorizes": "release"},
    ):
        with pytest.raises(ValidationError):
            SpecialistTrace.model_validate({**good, **change})
    with pytest.raises(ValidationError):
        TraceStep(step="identity", state="refused")
