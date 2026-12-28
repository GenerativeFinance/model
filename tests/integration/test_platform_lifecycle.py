"""One synthetic specialist from the first question to its withdrawal and the way back. integration: mock

The trace of `platform_world` answers the question. A pack of session D's release rehearsal pins what the trace found,
the product's shelf shows the version with its open points, and session A's runtime answers about it with a scripted
model. Then the same question is asked again, as a monitor would, and what changed ends the release. Nothing here is
real, so the test also checks that nothing is ever offered.
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from harness import Crash
from inference import support
from integration.platform_world import MODEL, NOW, SCOPE, USE, VERSION, World
from integration.test_consult import TS, real
from knowledge.test_datasets import ask as view_request

from gefi_model.canonical import digest
from gefi_model.contracts import Integration, Principal
from gefi_model.controller.trace import Scope, SpecialistTrace, differences
from gefi_model.errors import GefiModelError
from gefi_model.evaluation.specialist import rehearsal
from gefi_model.evaluation.specialist import simulator as release_simulator
from gefi_model.evaluation.specialist.pack import DECISIONS, EVIDENCE
from gefi_model.marketplace import RunRequest

shelves: Any = importlib.import_module("shelf")
KEY = (MODEL, VERSION)
OPERATOR = "operator-1"
Json = dict[str, Any]
LIMITED = ("max_output_tokens", 2048), ("context_tokens", 4096)


def evidence(found: SpecialistTrace) -> dict[str, str]:
    return {f"{step.step}.{item.name}": item.digest for step in found.steps for item in step.evidence}


def pack(found: SpecialistTrace, name: str, before: Json | None) -> Json:
    """A pack of session D's form that pins the evidence of one trace. A refused trace has too little for one."""
    held = evidence(found)
    first: Json = next(iter(rehearsal.packs(rehearsal.book()).values()))
    parts = {
        "image": held["calculation.engine"], "model": held["proposal.route"],
        "policy": held["data_rights.rights_revision"], "corpus": held["data_rights.input_view"],
    }  # fmt: skip
    basis = [held["calculation.receipt"], held["scientific_status.case_set"], parts["corpus"]]
    return {
        **first, "name": name, "owner": "writer", "parts": parts, "previous": digest(before) if before else None,
        "build": {"source": held["identity.register"], "dependencies": held["identity.profile"]},
        "source": {**first["source"], "id": "source:product"},
        "claims": [
            {"id": f"{name}-runway", "rests_on": basis},
            {"id": f"{name}-brief", "rests_on": [f"{name}-runway"]},
        ],
    }  # fmt: skip


class Life:
    """Every part starts empty in its own folder. `crash` stops the release journal at one write."""

    def __init__(self, folder: Path, crash: tuple[int, str] | None = None) -> None:
        folder.mkdir(mode=0o700)
        self.folder, self.world, self.outside = folder, World(), release_simulator.World()
        # The first generation rests on an older view of the same data.
        current = self.world.view
        asked = view_request(entities=("demo-company",), cutoff="2026-01-19T00:00:00Z")
        me = self.world.access["tenant-a"]
        self.world.view, _ = self.world.desk.data.freeze(me, "balances", asked, "computation")
        self.older = self.world.run()
        self.world.view = current
        self.found = self.world.run()
        self.first = pack(self.older, "first", None)
        self.second = pack(self.found, "second", self.first)
        self.release = self.start(crash)

    def start(self, crash: tuple[int, str] | None = None) -> Any:
        """The release as a new process finds it: only the journal and the outside world survive."""
        journal = self.folder / "release.jsonl"
        self.release = release_simulator.Release(journal, (self.first, self.second), self.outside, crash)
        return self.release

    def allow(self, own: Json, *without: str) -> None:
        for kind in (*EVIDENCE, *DECISIONS, "rollback"):
            if kind not in without:
                self.release.record(rehearsal.record(kind, digest(own)))

    def ask(self, name: str) -> Json:
        answer: Json = self.release.infer(rehearsal.request(name, rehearsal.book()))
        return answer

    def shelf(self, served: frozenset[str] = frozenset()) -> Any:
        about = shelves.Description("Cash runway", ("How long does the cash last?",), ("Invented.",))
        return shelves.ProductShelf(self.world.market, {KEY: about}, Integration.MOCK, served.__contains__)

    def watch(self) -> tuple[str, ...]:
        """Ask the same question again. What the active release rests on and what is gone is withdrawn from it."""
        changed = differences(self.found, self.world.run())
        if changed:
            old, new = evidence(self.found), evidence(self.world.run())
            for name in ("data_rights.input_view", "calculation.receipt"):
                if new.get(name) != old[name]:
                    self.release.withdraw(old[name], "monitor")
        return changed


def request(shelf: Any, **changes: Any) -> RunRequest:
    body: Json = {
        "run_id": "run-1", "project_id": "project-1", "model_id": MODEL, "version": VERSION, "purpose": USE,
        "shown_revision": shelf.revision, "datasets": {}, "requested_by": Principal(kind="human", id="analyst"),
    }  # fmt: skip
    return RunRequest(**(body | changes))


def codes(answer: Any) -> set[str]:
    return {x.code for x in answer.explanations}


def whole(folder: Path) -> Json:
    """The whole way once. Returns what has to be the same each time, and nothing that a clock or a folder changes."""
    life = Life(folder)
    assert (life.older.outcome, life.found.outcome) == ("simulated", "simulated")
    assert life.first["parts"]["corpus"] != life.second["parts"]["corpus"]
    room, _ = real(folder, {"text": "The invented cash lasts less than three months."})

    # The shelf knows which configurations the runtime serves. This version is not among them, and it says so.
    served = frozenset(o.binding_digest for o in room.service.offered())
    shelf = life.shelf(served)
    shown = shelf.listing("tenant-a", KEY, USE, NOW)
    assert (shown.availability, shown.integration) == ("unavailable", Integration.MOCK)
    assert codes(shown) >= {"integration_is_mock", "runtime_lacks_this_version"}
    assert shelf.listing("tenant-c", KEY, USE, NOW) is None, "another tenant does not learn that it exists"
    refused = shelf.request("tenant-a", request(shelf), NOW)
    assert (refused.state, refused.record) == ("refused", None)
    assert life.world.market.history("tenant-a") == ()

    # A person asks a specialist about the result. The process stops before the answer is kept, so
    # the question is asked again, and the lost call stays counted.
    question = room.ask("Why does the calculation in round.ts differ?").question_digest
    room.h.crash_at = "consultation:answered"
    with pytest.raises(Crash):
        room.desk.run(question)
    room.h.restart()
    room.h.clock.advance(TS.wall_seconds + 400)
    answered = room.desk.run(question)
    assert (answered.status, answered.calls) == ("done", 2)
    assert answered.reply is not None
    assert (answered.reply.integration, answered.reply.executed) == (Integration.MOCK, False)

    # Two generations, the second one while the first is still allowed.
    for own in (life.first, life.second):
        assert life.release.deploy(digest(own), OPERATOR)["state"] == "denied", "without records"
        life.allow(own)
        assert life.release.deploy(digest(own), OPERATOR)["state"] == "active"
        assert life.ask(own["name"])["state"] == "completed"

    # The monitor sees nothing first. Then the view of the second generation is replaced.
    assert life.watch() == ()
    asked = view_request(entities=("demo-company",), cutoff="2026-01-18T00:00:00Z")
    me = life.world.access["tenant-a"]
    life.world.view, _ = life.world.desk.data.freeze(me, "balances", asked, "computation")
    changed = life.watch()
    assert "data_rights.input_view:changed" in changed
    assert life.release.state.active is None
    assert life.release.state.invalid == {"second-runway", "second-brief"}
    assert life.ask("while-off") == {"state": "denied", "reasons": ["not_active"]}
    assert life.release.rollback(OPERATOR)["state"] == "active"
    assert life.release.state.active == digest(life.first)
    assert life.ask("after-rollback")["state"] == "completed"

    # The source is withdrawn. Both generations rest on it, so there is no way back any more.
    calls = life.world.calls, len(life.outside.calls)
    life.world.desk.research.revoke("source:product", actor="rights-officer", reason="withdrawn")
    ended = life.world.run()
    assert "source_revoked" in ended.steps[1].refused
    life.release.withdraw("source:product", "rights-officer")
    assert life.release.state.active is None
    assert life.release.rollback(OPERATOR, digest(life.first))["state"] == "denied"
    assert life.ask("after-the-end")["state"] == "denied"
    assert "catalogue_source_revoked" in codes(shelf.listing("tenant-a", KEY, USE, NOW)), "the same warm object"
    assert (life.world.calls, len(life.outside.calls)) == calls, "nothing ran after the withdrawal"
    assert life.release.reconcile() == []
    assert room.h.journal.verify()["tasks"] == 1
    return {
        "traces": [life.older.digest(), life.found.digest(), ended.digest()],
        "changed": list(changed),
        "packs": [digest(life.first), digest(life.second)],
        "release": life.release.events[-1]["digest"],
        "shelf": digest(shown.model_dump(mode="json")),
        "question": [question, answered.reply.document_digest],
        "calls": [*life.world.calls, len(life.outside.calls)],
    }


@pytest.fixture(autouse=True)
def _limits(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in LIMITED:
        monkeypatch.setitem(support.LIMITS, name, value)


def test_the_whole_way_gives_the_same_record_from_every_clean_start(tmp_path: Path) -> None:
    first = whole(tmp_path / "0")
    assert all(whole(tmp_path / str(n)) == first for n in (1, 2))
    # In other processes too, where sets have another order.
    program = (
        "import json, sys, pathlib\nfrom inference import support\n"
        "from integration import test_platform_lifecycle as t\n"
        "support.LIMITS.update(t.LIMITED)\nprint(json.dumps(t.whole(pathlib.Path(sys.argv[1]))))"
    )
    for seed in ("1", "2"):
        env = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": os.pathsep.join(sys.path)}
        done = subprocess.run(
            [sys.executable, "-c", program, str(tmp_path / f"process-{seed}")], env=env, capture_output=True, text=True
        )
        assert done.returncode == 0, done.stderr[-2000:]
        assert json.loads(done.stdout) == first


def _stale(world: World) -> Scope:
    return Scope(**{**SCOPE.model_dump(), "model_version": "runway-0.9.0"})


def _tenant(world: World) -> Scope:
    return Scope(**{**SCOPE.model_dump(), "tenant": "tenant-b"})


def _rights(world: World) -> Scope:
    world.desk.research.revoke("source:product", actor="rights-officer", reason="denied")
    return SCOPE


def _closure(world: World) -> Scope:
    world.register["import_closure"] = "unpinned"
    return SCOPE


def _input(world: World) -> Scope:
    world.engine.skew = 1
    return SCOPE


@pytest.mark.parametrize(
    ("fault", "code", "engine_calls"),
    [
        (_stale, "identity:version_not_current", 0),
        (_closure, "identity:import_closure_unpinned", 0),
        (_tenant, "data_rights:dataset_not_admitted", 0),
        (_rights, "data_rights:source_revoked", 0),
        (_input, "calculation:figure_differs:/projection/periods/1/closingMinor", 1),
    ],
)
def test_a_refused_question_makes_no_pack_and_ends_a_release(
    tmp_path: Path, fault: Callable[[World], Scope], code: str, engine_calls: int
) -> None:
    life = Life(tmp_path / "life")
    life.allow(life.first)
    life.release.deploy(digest(life.first), OPERATOR)
    life.allow(life.second)
    life.release.deploy(digest(life.second), OPERATOR)
    before = life.world.calls
    scope = fault(life.world)
    found = life.world.run(scope)
    (step,) = [s for s in found.steps if s.state == "refused"]
    assert code in [f"{step.step}:{reason}" for reason in step.refused]
    assert life.world.calls[1] - before[1] == engine_calls
    with pytest.raises(KeyError):
        pack(found, "third", life.second)
    if scope != SCOPE:
        with pytest.raises(GefiModelError, match="same question"):
            differences(life.found, found)
        return
    assert code in life.watch()
    assert life.release.state.active is None
    assert life.ask("later")["state"] == "denied"


@pytest.mark.parametrize("missing", [*EVIDENCE, *DECISIONS])
def test_incomplete_evidence_never_deploys(tmp_path: Path, missing: str) -> None:
    life = Life(tmp_path / "life")
    life.allow(life.first, missing)
    assert life.release.deploy(digest(life.first), OPERATOR)["reasons"] == [f"{missing}:missing"]
    assert life.ask("early") == {"state": "denied", "reasons": ["not_active"]}
    assert life.outside.calls == []


def _way(life: Life) -> None:
    """What an operator repeats after an interruption. Each part may already be done."""
    release = life.release
    for own in (life.first, life.second):
        life.allow(own)
        started = [e["body"]["pack"] for e in release.events if e["kind"] == "move_started"]
        if digest(own) not in started and life.second["parts"]["corpus"] not in release.state.withdrawn:
            release.deploy(digest(own), OPERATOR)
            life.ask(own["name"])
    release.withdraw(life.second["parts"]["corpus"], "monitor")
    release.rollback(OPERATOR)
    life.ask("after-rollback")


def test_an_interruption_at_any_write_ends_in_the_same_state_and_calls_nothing_twice(tmp_path: Path) -> None:
    plain = Life(tmp_path / "plain")
    _way(plain)
    writes = len(plain.release.events)
    assert plain.release.state.active == digest(plain.first)
    assert writes > 30
    lost = 0
    for number in range(writes):
        how = ("before", "torn", "after")[number % 3]
        life = Life(tmp_path / f"{number}", (number, how))
        with pytest.raises(release_simulator.Interrupted):
            _way(life)
        life.start()
        lost += len(life.release.recover()["lost"])
        _way(life)
        assert life.release.state.active == digest(life.first), (number, how)
        assert life.release.reconcile() == [], (number, how)
        assert life.second["parts"]["corpus"] in life.release.state.withdrawn
        assert life.release.deploy(digest(life.second), OPERATOR)["state"] == "denied", (number, how)
    assert lost, "some call was interrupted, and it stayed counted"


def test_an_answer_of_a_specialist_is_no_evidence_for_the_shelf(tmp_path: Path) -> None:
    """The runtime serving a configuration removes one reason. The others stay, because a mock qualifies nothing."""
    life = Life(tmp_path / "life")
    without = codes(life.shelf().listing("tenant-a", KEY, USE, NOW))
    served = frozenset({life.world.profile.digest()})
    shelf = life.shelf(served)
    shown = shelf.listing("tenant-a", KEY, USE, NOW)
    assert without - codes(shown) == {"runtime_lacks_this_version"}
    assert shown.availability == "unavailable"
    assert {"integration_is_mock", "release_not_authorized", "independent_review_open"} <= codes(shown)
    assert shelf.request("tenant-a", request(shelf), NOW).state == "refused"
