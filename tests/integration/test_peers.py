"""What other sessions hand to the controller. Their real code runs where it is in the tree. integration: mock

The tests without a session's module read a document that has the same shape. The last ones join the real specialist
runtime of session A and the real context of session C with the controller.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
from harness import Harness
from inference import support
from integration.test_supervised import BEFORE, FILE, model_task

from gefi_model.adapters.inference.profiling.canon import check_seal, seal
from gefi_model.adapters.inference.profiling.canon import digest as sealed_digest
from gefi_model.canonical import digest
from gefi_model.contracts import Integration
from gefi_model.controller.peers import (
    CONTEXT,
    GENERATION,
    PROPOSE_PATCH,
    RESULT,
    STUDIES,
    SpecialistBackend,
    context_problems,
    study_questions,
)  # fmt: skip
from gefi_model.controller.states import State
from gefi_model.controller.team import roster
from gefi_model.controller.writer import write_with_model
from gefi_model.errors import GefiModelError

AFTER = "export const r = halfEven(x);\n"
REQUEST = "gefi.model.specialist-request.v1"
Json = dict[str, Any]


def here(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


RUNTIME = pytest.mark.skipif(
    not here("gefi_model.routing.runtime"), reason="not_run: session A's specialist runtime is not in this tree"
)
CONTEXTS = pytest.mark.skipif(
    not here("gefi_model.retrieval.context"), reason="not_run: session C's context packages are not in this tree"
)


def request_digest(asked: Json) -> str:
    return sealed_digest(REQUEST, asked)


def result(asked: Json, **changes: Any) -> Json:
    body = {
        "schema": RESULT, "at": "2026-12-27T00:00:00Z", "request_digest": request_digest(asked),
        "specialist": {"id": "typescript-engineer", "version": "0.1", "area": "typescript", "binding_digest": "0" * 64},
        "state": "proposed", "reasons": [],
        "output": {
            "kind": "tool_proposal", "tool": "propose_patch", "executed": False,
            "arguments": {"files": [{"path": FILE, "text": AFTER}]},
        },
        "model": {
            "route_id": "scripted", "profile_digest": "a" * 64, "weight_digest": "b" * 64, "measurement": "simulated",
        },
        "usage": {"model_tokens": 40}, "integration": "mock", "qualified": False, "executed": False,
        "authoritative": False, **changes,
    }  # fmt: skip
    return seal(body)


def backend(run: Any, ask: Any = None) -> SpecialistBackend:
    return SpecialistBackend(
        ask or (lambda prompt, seed: {"text": prompt, "seed": seed}),
        run,
        lambda found: check_seal(found, RESULT),
        specialist=("typescript-engineer", "0.1"),
        area="typescript",
        request_digest=request_digest,
    )


def write(folder: Path, model: SpecialistBackend) -> Harness:
    h = Harness(folder / "journal.sqlite3")
    lease = h.to_authorized(model_task())
    view = write_with_model(h.controller, lease, model, {FILE: BEFORE}, exposed_to_fix=False, max_output_tokens=64)
    assert (view.state, view.integration) == (State.PROPOSED, Integration.MOCK)
    h.controller.run_tests(lease, h.executor)
    h.controller.review("task-1", h.evaluator)
    h.controller.hand_off("task-1")
    return h


def test_a_proposal_of_a_specialist_becomes_a_candidate_with_its_exact_model(tmp_path: Path) -> None:
    model = backend(result)
    h = write(tmp_path, model)
    packet, patch = h.controller.packet("task-1")
    assert AFTER.encode() in patch
    assert packet.proposal.model == model.describe()
    assert (packet.proposal.model.model_id, packet.proposal.model.weights_digest) == ("scripted", "b" * 64)


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"request_digest": "0" * 64}, "specialist_result_of_other_request"),
        (
            {"specialist": {"id": "rust-engineer", "version": "0.1", "area": "rust", "binding_digest": "0" * 64}},
            "specialist_result_of_other_specialist",
        ),
        ({"executed": True}, "specialist_result_claims_authority"),
        ({"authoritative": True}, "specialist_result_claims_authority"),
        ({"state": "abstained", "output": None, "reasons": ["knowledge_missing:code"]}, "specialist_did_not_propose"),
        ({"state": "cancelled", "output": None}, "specialist_did_not_propose"),
        (
            {"output": {"kind": "tool_proposal", "tool": "cf_plan", "arguments": {}}},
            "specialist_proposed_something_else",
        ),
        (
            {
                "output": {
                    "kind": "tool_proposal",
                    "tool": "propose_patch",
                    "arguments": {"files": [{"path": FILE, "text": "a\n"}, {"path": FILE, "text": "b\n"}]},
                }
            },
            "specialist_patch_ambiguous",
        ),
        (
            {
                "output": {
                    "kind": "tool_proposal",
                    "tool": "propose_patch",
                    "arguments": {"files": [{"path": "platform/ci/gate.mjs", "text": "x\n"}]},
                }
            },
            "model_answer_invalid",
        ),
    ],
)
def test_anything_but_a_fitting_patch_proposes_nothing(tmp_path: Path, changes: Json, code: str) -> None:
    h = Harness(tmp_path / "journal.sqlite3")
    lease = h.to_authorized(model_task())
    model = backend(lambda asked: result(asked, **changes))
    with pytest.raises(GefiModelError) as caught:
        write_with_model(h.controller, lease, model, {FILE: BEFORE}, exposed_to_fix=False, max_output_tokens=64)
    assert caught.value.code == code
    assert (h.controller.view("task-1").state, h.controller.view("task-1").attempt) == (State.AUTHORIZED, 0)


def test_a_result_that_was_changed_after_its_seal_is_refused() -> None:
    changed = backend(lambda asked: {**result(asked), "qualified": True})
    with pytest.raises(GefiModelError):
        changed.generate(support_request())
    with pytest.raises(GefiModelError, match="only for a request"):
        changed.describe()


def support_request() -> Any:
    from gefi_model.ports import InferenceRequest

    return InferenceRequest(b"x", 64, 1, model_task().budget)


# Context --------------------------------------------------------------------------------------------------------------


def package(*items: Json, **changes: Any) -> Json:
    body = {"contract": CONTEXT, "commit": "c" * 40, "status": "ready", "missing": [], "items": list(items), **changes}
    return {**body, "package_sha256": digest(body)}


def item(**changes: Any) -> Json:
    return {"id": "e1", "role": "target", "data_class": "internal", "text": "x", **changes}


def test_a_context_is_checked_for_rights_commit_and_gaps_that_it_does_not_check_itself() -> None:
    def found(made: Json) -> list[str]:
        return context_problems(made, commit="c" * 40, allowed=("public", "internal"))

    assert found(package(item())) == []
    assert found({**package(item()), "status": "incomplete"}) == ["context_altered"]
    assert found(package(item(), commit="d" * 40)) == ["context_of_another_commit"]
    assert found(package(item(data_class="restricted"))) == ["context_not_permitted:restricted"]
    unusable = json.dumps({"usable": False, "why": "expired"})
    assert found(package(item(role="inventory", text=unusable))) == ["context_inventory_unusable"]
    # What was not run is a note for the reader. What the task needs and does not have is a refusal.
    gaps = [{"code": "test_missing", "detail": ""}, {"code": "test_output_not_run", "detail": ""}]
    assert found(package(status="incomplete", missing=gaps)) == ["context_incomplete", "context_test_missing"]


# Studies --------------------------------------------------------------------------------------------------------------


def signed(**body: Any) -> Json:
    return {**body, "qualified": False, "digest": digest({**body, "qualified": False})}


def studies_of(*affected: Json, open_: tuple[str, ...] = ()) -> Json:
    standing = [{"definition": "model-a", "open": list(open_)}, {"definition": "model-b", "open": []}]
    return signed(schema=STUDIES, source={"commit": "c" * 40}, affected=list(affected), standing=standing)


def test_a_disagreement_stays_open_until_a_person_decides_and_nothing_counts_in_favour() -> None:
    claim = {"claim": "1" * 64, "definition": "model-a", "state": "open"}
    report = studies_of(claim, open_=("dependencies:incomplete",))

    def ask(found: Json, latest: Json | None = None, **more: str) -> list[str]:
        return study_questions(found, latest, **{"definition": "model-a", "commit": "c" * 40, **more})

    assert ask(report) == [f"study_open:{'1' * 16}", "dependencies:incomplete"]
    assert ask(report, definition="model-b") == []
    assert ask(report, definition="model-c") == ["studies_model_unknown"]
    assert ask(report, commit="d" * 40) == ["studies_of_another_commit"]
    assert ask({**report, "affected": []}) == ["studies_altered"]
    assert ask(signed(**{**report, "schema": "other"})) == ["studies_altered"]

    def generation(state: str, about: str = report["digest"]) -> Json:
        return signed(schema=GENERATION, report=about, claims=[{**claim, "state": state}])

    assert ask(report, generation("decided")) == ["dependencies:incomplete"]
    assert ask(report, generation("source_withdrawn"))[0] == f"study_source_withdrawn:{'1' * 16}"
    assert ask(report, generation("decided", "0" * 64)) == ["studies_of_another_generation"]


# The real components --------------------------------------------------------------------------------------------------


@pytest.fixture
def room(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(support.LIMITS, "max_output_tokens", 2048)
    monkeypatch.setitem(support.LIMITS, "context_tokens", 4096)


def real(folder: Path, sources: list[Json]) -> SpecialistBackend:
    """Session A's runtime with its own scripted sessions, asked with this controller's prompt."""
    kit: Any = importlib.import_module("inference.test_runtime")
    call = {"calls": [{"name": "propose_patch", "arguments": {"files": [{"path": FILE, "text": AFTER}]}}]}
    world = kit.World(folder, [call], [call])

    def ask(prompt: str, seed: int) -> Json:
        made: Json = kit.ask(kit.TS, prompt, sources=sources, tools=[PROPOSE_PATCH], seed=seed)
        return made

    return backend(world.run, ask)


@RUNTIME
@pytest.mark.usefixtures("room")
def test_the_real_runtime_writes_through_the_controller(tmp_path: Path) -> None:
    kit: Any = importlib.import_module("inference.test_runtime")
    model = real(tmp_path, [kit.code(text=BEFORE.decode())])
    h = write(tmp_path, model)
    packet, patch = h.controller.packet("task-1")
    assert AFTER.encode() in patch
    assert packet.proposal.model is not None
    assert packet.proposal.model.model_id in ("first", "second")
    # Without the code that this specialist needs, it says so and the task stays where it was.
    other = tmp_path / "without"
    other.mkdir()
    with pytest.raises(GefiModelError) as caught:
        real(other, []).generate(support_request())
    assert caught.value.code == "specialist_did_not_propose"
    assert caught.value.detail == {"reasons": ["knowledge_missing:code"]}


@RUNTIME
@CONTEXTS
@pytest.mark.usefixtures("room")
def test_a_bounded_context_feeds_the_runtime_and_the_controller_checks_both(tmp_path: Path) -> None:
    contexts: Any = importlib.import_module("gefi_model.retrieval.context")
    questions: Any = importlib.import_module("gefi_model.adapters.repo.questions")
    repo: Any = importlib.import_module("repo.conftest")
    kit: Any = importlib.import_module("inference.test_runtime")
    world = repo.make_world(tmp_path, "double")
    commit = world.repo.commit("fix: rounding\n\nRefs #7", {FILE: BEFORE.decode()})
    desk = questions.Desk(world.build(commit))
    made = contexts.Assembler(desk).package("typescript", "Round half to even", [FILE])
    assert context_problems(made, commit=commit, allowed=("public", "internal")) == []
    given = contexts.sources(desk.index, made, project="acme", kinds=set(kit.TS["knowledge"]))
    assert any(BEFORE.decode() in source["text"] for source in given)
    h = write(tmp_path, real(tmp_path, given))
    assert AFTER.encode() in h.controller.packet("task-1")[1]
    # An owner's record that this task may not read, and one that says of itself that it cannot be used.
    end = "2026-01-01T01:00:00Z"
    for text, data_class, code in (
        ("plain", "restricted", "context_not_permitted:restricted"),
        (json.dumps({"usable": False}), "internal", "context_inventory_unusable"),
    ):
        sha = hashlib.sha256(text.encode()).hexdigest()
        record = contexts.Outside(
            "inv-1", "inventory", text, sha, "2026-01-01T00:00:00Z", data_class, "mock", {}, valid_until=end
        )
        helper = contexts.Assembler(desk, inventory=lambda _task, _now, record=record: [record])
        found = helper.package("cloudflare", "Look at the Worker", [FILE], now="2026-01-01T00:30:00Z")
        assert any(entry["id"] == "inv-1" for entry in found["items"])
        assert code in context_problems(found, commit=commit, allowed=("public", "internal"))

    text = json.dumps({"usable": True})
    sha = hashlib.sha256(text.encode()).hexdigest()
    for expiry, gap in ((end, "evidence_expired"), (None, "inventory_without_end")):
        record = contexts.Outside(
            "inv-1", "inventory", text, sha, "2026-01-01T00:00:00Z", "internal", "mock", {}, valid_until=expiry
        )
        helper = contexts.Assembler(desk, inventory=lambda _task, _now, record=record: [record])
        found = helper.package("cloudflare", "Look at the Worker", [FILE], now=end)
        assert all(entry["id"] != "inv-1" for entry in found["items"])
        assert gap in {entry["code"] for entry in found["missing"]}
        assert "context_incomplete" in context_problems(found, commit=commit, allowed=("public", "internal"))


@pytest.mark.skipif(
    not here("gefi_model.evaluation") or not here("gefi_model.evaluation.specialist.studies"),
    reason="not_run: session D's study reports are not in this tree",
)
def test_the_real_study_report_names_the_open_closure_of_a_model_without_a_disagreement() -> None:
    kit: Any = importlib.import_module("evaluation.test_studies")
    report = kit.studies.report(kit.read())
    found = study_questions(report, definition="model-gf-m38", commit=kit.COMMIT)
    assert found == ["dependencies:incomplete"]
    several = study_questions(report, definition="model-gf-m64", commit=kit.COMMIT)
    assert [code.split(":")[0] for code in several] == ["study_open", "study_open", "admission"]
    first = kit.studies.generation(report)
    assert study_questions(report, first, definition="model-gf-m64", commit=kit.COMMIT) == several


@RUNTIME
def test_each_writing_specialist_has_a_model_side_that_can_hand_over_a_patch() -> None:
    kit: Any = importlib.import_module("inference.test_runtime")
    able = {binding["area"] for binding in kit.BINDINGS.values() if "propose_patch" in binding["tools"]}
    unable = {s.specialist_id for s in roster().specialists if s.paths and s.model_area not in able}
    # Session A declares no patch tool for this area yet. Until then a person or another model writes there.
    assert unable <= {"software-engineering"}
