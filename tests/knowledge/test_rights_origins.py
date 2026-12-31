"""What a kept answer stands on: origins, clearances, knowledge and lessons (issue #150). All records are invented."""

from __future__ import annotations

import contextlib
import random
from collections.abc import Callable

import pytest
from experience.test_library import FAILING, FIXING, Lab, repair, replay
from knowledge.test_datasets import A, B, ask, cell
from knowledge.test_products import Shop, statement
from knowledge.test_products import terms as product
from knowledge_support import NOW, SEALED, H, admit, claim, granted, refuses, right

from gefi_model.errors import GefiModelError
from gefi_model.experience.library import ExperienceLibrary
from gefi_model.knowledge.datasets import Access, DatasetStore
from gefi_model.knowledge.holdout import HoldoutGuard
from gefi_model.knowledge.products import DataUse
from gefi_model.knowledge.rights import Rights, RightsState, Subject
from gefi_model.knowledge.tabular import TableRule

PURPOSE = "credit_review"
OFFICER = Access("rights-officer", "tenant-a", frozenset())
BOARD = Access("importer", "tenant-a", frozenset({PURPOSE}), frozenset({"board"}))
ALL_RIGHTS = ("storage", "index", "rag", "commercial")


def derivative(node: str) -> Subject:
    return Subject(kind="derivative", identity=node)


class World(Shop):
    """books -> view -> estimates -> view, with a brief on every step, and one brief on a claim and on a lesson."""

    def __init__(self) -> None:
        self.lab = Lab()
        self.clock, self.research = self.lab.clock, self.lab.research
        self.data = DatasetStore(":memory:", self.research)
        self.rights = Rights(self.data)
        for kind in ALL_RIGHTS:
            self.research.decide_right(right(kind))
        admit(self.research, claim(expires_at="2026-06-01T00:00:00Z"))
        self.lab.admitted(expires_at="2026-05-01T00:00:00Z")
        self.define("books", product(keep_days=40, restricted={"assets": ("board",)}))
        both = {"estimate": ("board",), "standard_error": ("board",)}
        self.define("estimates", product("research_derived", uses=("computation", "research"), restricted=both))
        self.raw = self.deliver("books", "file-1", *statement("a"), access=BOARD).delivery_id
        self.clock.now = "2026-01-20T00:00:00Z"
        self.first = self.freeze("books", "assets", "2026-01-15T00:00:00Z")
        row = cell("x", "0.4", name="estimate", unit="ratio")
        self.made = self.deliver("estimates", "file-x", row, made_from=(self.first,), access=BOARD).delivery_id
        self.clock.now = "2026-01-25T00:00:00Z"
        self.second = self.freeze("estimates", "estimate", "2026-01-24T00:00:00Z")
        self.subjects = {
            "first": Subject(kind="view", identity=self.first),
            "second": Subject(kind="view", identity=self.second),
            "on_first": self.brief("on-first", f"dataset:{self.first}"),
            "on_second": self.brief("on-second", f"dataset:{self.second}"),
            "on_raw": self.brief("on-raw", f"dataset:{self.raw}"),
            "on_made": self.brief("on-made", f"dataset:{self.made}"),
            "on_file": self.brief("on-file", "source:file-1@r1"),
            "on_claim": self.brief("on-claim", "claim:c1"),
            "on_lesson": self.brief("on-lesson", "lesson:l1", use="rag"),
        }

    def freeze(self, dataset: str, field: str, cutoff: str) -> str:
        return self.data.freeze(BOARD, dataset, ask(fields=(field,), cutoff=cutoff), "computation")[0]

    def brief(self, name: str, *parents: str, use: str = "commercial") -> Subject:
        return derivative(
            self.research.register_derivative(name, kind="answer", use=use, parents=parents, actor="writer")
        )

    def state(self, name: str, access: Access = BOARD, use: DataUse = "computation") -> RightsState:
        return self.rights.state(access, self.subjects[name], use, PURPOSE)


@pytest.fixture
def world() -> World:
    return World()


ORIGIN = ("first", "second", "on_first", "on_second", "on_raw", "on_made", "on_file")


def test_everything_is_allowed_to_begin_with(world: World) -> None:
    assert {name: world.state(name).reasons for name in world.subjects} == dict.fromkeys(world.subjects, ())


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("expired", "data_expired"),
        ("purged", "delivery_purged"),
        ("narrowed", "purpose_not_permitted"),
        ("right_changed", "permission_changed"),
    ],
)
def test_all_that_stands_on_an_origin_ends_with_it(world: World, change: str, reason: str) -> None:
    before = {name: world.state(name) for name in ORIGIN}
    if change in ("expired", "purged"):
        assert before["second"].next_change == "2026-02-19T00:00:00Z"
        world.clock.now = "2026-02-19T00:00:00Z"
    if change == "purged":
        assert world.data.purge_withdrawn(actor="importer") == [world.raw]
    if change == "narrowed":
        world.data.narrow(OFFICER, "books", frozenset())
    if change == "right_changed":
        world.research.decide_right(right("index", "file-1", basis_digest=H("renewed"), decided_at=NOW))
    touched = ORIGIN if change != "right_changed" else ("first", "second", "on_first", "on_second", "on_made")
    for name in touched:
        assert reason in world.state(name).reasons, name
        assert not world.rights.current(BOARD, before[name])
    refuses(world.data.problems(BOARD, world.second)[0], world.data.open, BOARD, world.second)
    later = ask(fields=("estimate",), cutoff="2026-01-23T00:00:00Z")
    refuses("nothing_to_freeze", world.data.freeze, BOARD, "estimates", later, "computation")


def test_derived_data_has_no_purpose_that_its_origin_lacks(world: World) -> None:
    world.data.define(
        "wider", tenant="tenant-a", owner="writer", terms=product("research_derived", restricted={
            "estimate": ("board",), "standard_error": ("board",)}),
        rule=world_rule(world), purposes=frozenset({PURPOSE, "marketing"}),
    )  # fmt: skip
    row = cell("w", "0.4", name="estimate", unit="ratio")
    refuses("origin_more_restricted", world.deliver, "wider", "file-w", row, made_from=(world.first,), access=BOARD)


def world_rule(world: World) -> TableRule:
    return TableRule.model_validate_json(world.data.row("SELECT rule FROM datasets WHERE id = 'estimates'")["rule"])


def test_a_use_is_compared_with_the_view_and_with_the_terms_of_every_origin(world: World) -> None:
    for name in ("first", "second", "on_first", "on_second"):
        assert "use_not_frozen" in world.state(name, use="research").reasons
    assert world.state("on_made", use="research").reasons == ("use_not_in_terms",), "books has no such use"
    assert world.state("on_claim", use="research").state == "allowed"


@pytest.mark.parametrize("name", ORIGIN)
def test_a_field_needs_its_clearance_in_every_answer(world: World, name: str) -> None:
    kept = world.state(name)
    assert kept.needed_clearances == ("board",)
    assert world.state(name, A).reasons == ("field_restricted",)
    assert world.state(name, A).needed_clearances == ()
    assert world.rights.current(BOARD, kept)
    assert not world.rights.current(A, kept)


def test_a_delivery_that_was_not_admitted_carries_no_answer(world: World) -> None:
    world.clock.now = "2026-01-26T00:00:00Z"
    for decision in ("candidate", "reject"):
        name = f"file-{decision}"
        raw = statement(name)
        real = world.data.decide
        world.data.decide = lambda *_, **__: None  # type: ignore[method-assign]
        made = world.deliver("books", name, *raw, access=BOARD).delivery_id
        world.data.decide = real  # type: ignore[method-assign]
        if decision == "reject":
            world.data.decide(made, reviewer="reviewer", decision="reject")
        for node in (f"dataset:{made}", f"source:{name}@r1"):
            brief = world.brief(H(node), node)
            assert world.rights.state(BOARD, brief, "computation", PURPOSE).reasons == ("delivery_not_admitted",)


def test_whose_knowledge_it_is(world: World) -> None:
    """A source belongs to whoever loaded it as data. One that nobody loaded belongs to the project."""
    other = Access("importer", "tenant-b", frozenset({PURPOSE}), frozenset({"board"}))
    for name in ("on_first", "on_second", "on_raw", "on_made", "on_file"):
        assert world.state(name, other).reasons == ("subject_unknown",)
    assert world.state("on_claim", other).state == "allowed"
    assert not world.rights.current(B, world.state("on_claim"))


def test_a_claim_and_a_lesson_end_a_kept_answer(world: World) -> None:
    kept = {name: world.state(name, use="research") for name in ("on_claim", "on_lesson")}
    assert all(world.rights.current(BOARD, k) for k in kept.values())
    world.lab.library.record_failure(
        repair(after=replay(FIXING, ok=False, executor="runner-1"), state="unsuccessful_repair"),
        actor="writer", note="Fails on the second runner.",
    )  # fmt: skip
    assert not world.rights.current(BOARD, kept["on_lesson"])
    assert world.state("on_lesson", use="research").reasons == ("fix_contested",)
    assert world.state("on_claim", use="research").next_change == "2026-02-19T00:00:00Z"
    world.clock.now = "2026-05-31T00:00:00Z"
    held = world.state("on_claim", use="research")
    assert (held.state, held.next_change) == ("allowed", "2026-06-01T00:00:00Z")
    world.clock.now = "2026-06-01T00:00:00Z"
    assert not world.rights.current(BOARD, held)
    assert world.state("on_claim", use="research").reasons == ("claim_expired",)


def test_another_guard_or_policy_ends_a_kept_answer(world: World) -> None:
    kept = world.state("on_claim", use="research")
    world.research._guard = HoldoutGuard.seal(b"k" * 32, {"new": SEALED + " again"})
    assert not world.rights.current(BOARD, kept)


@pytest.mark.parametrize("later", ["2026-02-19T00:00:00Z", "2026-01-24T00:00:00Z"])
def test_current_holds_when_time_crosses_a_boundary_during_the_read(
    world: World, monkeypatch: pytest.MonkeyPatch, later: str
) -> None:
    kept = world.state("second")
    assert kept.next_change == "2026-02-19T00:00:00Z"
    heads = world.rights._heads

    def interrupt() -> tuple[str | None, str | None, str | None]:
        answer = heads()
        world.clock.now = later
        return answer

    monkeypatch.setattr(world.rights, "_heads", interrupt)
    assert not world.rights.current(BOARD, kept)


def changes(world: World, chance: random.Random) -> list[Callable[[], object]]:
    """One write to any of the three stores, or time that passes."""
    research, data, library = world.research, world.data, world.lab.library
    file = chance.choice(["file-1", "file-x", "doc-a"])
    kind = chance.choice(ALL_RIGHTS)
    end = f"2026-0{chance.randint(2, 6)}-1{chance.randint(0, 9)}T00:00:00Z"
    failed = repair(after=replay(FIXING, ok=False, executor="runner-1"), state="unsuccessful_repair")
    rival = repair(category="concurrency", failing=FAILING)
    number = chance.randrange(10**9)
    return [
        lambda: setattr(world.clock, "now", max(world.clock.now, end)),
        lambda: setattr(world.clock, "now", end),
        lambda: research.decide_right(right(kind, file, expires_at=end, decided_at=world.clock.now)),
        lambda: research.decide_right(right(kind, file, decision="denied", decided_at=world.clock.now)),
        lambda: research.decide_right(right(kind, file, decided_at=world.clock.now)),
        lambda: research.mark_unavailable(file, actor="writer"),
        lambda: research.confirm_fresh(file, "r1", actor="writer", fresh_until=end),
        lambda: research.revoke(f"source:{file}", actor="rights-officer", reason="withdrawn"),
        lambda: research.contradict("c1", "c2", actor="checker", evidence_digest=H(number)),
        lambda: research.submit(claim("c2")),
        lambda: research.verify("c1", verifier="checker", evidence_digest=H(number), outcome="refuted"),
        lambda: granted(research, f"new-{number}"),
        lambda: data.narrow(OFFICER, chance.choice(["books", "estimates"]), frozenset()),
        lambda: data.purge_withdrawn(actor="writer"),
        lambda: library.record_failure(failed, actor="writer", note="Fails on the second runner."),
        lambda: library.revoke_evidence(H("restart"), actor="reviewer", reason="wrong"),
        lambda: world.lab.candidate(rival, "l2"),
    ]


def test_whenever_a_kept_answer_is_current_a_new_one_says_the_same() -> None:
    """Issue #150. Random writes to every store and any movement of the clock, in 30 worlds."""
    chance = random.Random(150)  # noqa: S311 - repeatable test data
    current = ended = 0
    for _ in range(30):
        world = World()
        uses: tuple[DataUse, ...] = ("computation", "research")
        kept = {(n, use): world.state(n, use=use) for n in world.subjects for use in uses}
        for _ in range(8):
            with contextlib.suppress(GefiModelError):  # A refused write may change nothing.
                chance.choice(changes(world, chance))()
            for (name, use), known in kept.items():
                again = world.state(name, use=use)
                if world.rights.current(BOARD, known):
                    current += 1
                    assert (again.state, again.reasons) == (known.state, known.reasons), (name, use)
                elif known.state == "allowed" != again.state:
                    ended += 1
                kept[name, use] = again
            for view, brief in (("first", "on_first"), ("second", "on_second")):
                assert set(world.state(view).reasons) <= set(world.state(brief).reasons)
                assert world.state(view).state == world.state(brief).state
    assert current > 200
    assert ended > 50


def test_time_alone_never_leaves_a_kept_answer_behind() -> None:
    """Answers kept at each moment are compared at each other one. Data, a lesson and a claim end in this order."""
    ends = ("2026-02-19", "2026-05-01", "2026-06-01")
    moments = [f"{end}T00:00:00Z" for end in ends]
    moments += ["2026-01-26T00:00:00Z", "2026-02-18T23:59:59Z", "2026-04-30T23:59:59Z", "2026-05-31T23:59:59Z"]
    world = World()
    kept = []
    for now in sorted(moments):
        world.clock.now = now
        kept += [(name, world.state(name, use="research")) for name in ("on_claim", "on_lesson")]
        kept += [(name, world.state(name)) for name in ORIGIN]
    ended = 0
    for now in sorted(moments):
        world.clock.now = now
        for name, known in kept:
            again = world.state(name, use=known.use)
            if world.rights.current(BOARD, known):
                assert (again.state, again.reasons) == (known.state, known.reasons), (name, now)
            ended += known.state == "allowed" != again.state
    assert ended > 30


def test_the_library_still_answers_for_its_lessons() -> None:
    """A store that was opened without the library knows of no lesson, and says so in its revision."""
    lab = Lab()
    before = lab.research.revision()
    ExperienceLibrary(":memory:", lab.research, guard=None, clock=lab.clock)
    assert lab.research.revision() != before
