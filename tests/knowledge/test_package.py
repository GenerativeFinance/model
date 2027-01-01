"""Knowledge packages (issue #174): what fills a slot, who may have it, and when it ends. All records are invented."""

from __future__ import annotations

import argparse
import json
import random
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from knowledge.package_cases import FILE, PURPOSE, SLOTS, SOUND, TEMPLATE, Bench, grant, render
from knowledge.pairing_cases import DAY2, NEXT, TODAY, aliased, rows
from knowledge.test_datasets import ALL, A, B, Desk, cell
from knowledge.test_library import commit
from knowledge_support import FAR, H, evidence, granted, refuses, right, source

from gefi_model.config import Settings
from gefi_model.contracts.common import Integration
from gefi_model.knowledge.cli import COMMANDS
from gefi_model.knowledge.datasets import Access, DatasetStore
from gefi_model.knowledge.package import (
    PERMISSIONS,
    Compiler,
    Dependencies,
    Held,
    KnowledgePackage,
    SlotList,
    binding,
    coverage,
    public,
)
from gefi_model.knowledge.rights import Rights, Subject

SOON = "2026-02-01T00:00:00Z"


@pytest.fixture
def bench() -> Bench:
    return Bench()


def blocked(package: KnowledgePackage, permission: str) -> tuple[str, ...]:
    return next(p.blocked for p in package.permissions if p.permission == permission)


def slot(package: KnowledgePackage, name: str) -> Any:
    return next(s for s in package.slots if s.slot == name)


# What a package says


def test_a_whole_package_is_complete_and_still_disabled(bench: Bench) -> None:
    made = bench.package()
    assert (made.problems, made.complete, made.enabled, made.qualified) == ((), True, False, False)
    assert {p.permission: p.blocked for p in made.permissions} == {
        **dict.fromkeys(PERMISSIONS, ()), "adaptation": ("training_not_authorized",),
    }  # fmt: skip
    [used] = slot(made, "units").claims
    assert (used.claim_id, used.evidence[0].source_id, used.evidence[0].revision) == ("about-units", "guide", "r1")
    assert (made.expires_at, made.integration) == (FAR, Integration.MOCK)
    for changed in ({"enabled": True}, {"qualified": True}, {"complete": False}):
        with pytest.raises(ValueError, match=r"."):
            KnowledgePackage.model_validate({**made.model_dump(), **changed})


def test_the_same_parts_give_the_same_package_in_any_order(bench: Bench) -> None:
    made = bench.package()
    random.Random(4).shuffle(bench.knowledge)  # noqa: S311 - an order, not a secret
    bench.slots = bench.slots.model_copy(update={"slots": bench.slots.slots[::-1]})
    again = bench.package()
    assert again.slots == made.slots
    assert again.assembly_sha256 == made.assembly_sha256
    assert Bench().package().digest() == made.digest()


def test_every_gap_has_its_reason(bench: Bench) -> None:
    bench.knowledge = [k for k in bench.knowledge if k[0] not in ("counterexamples", "timing")]
    bench.claim("guess", "guide", kind="research_proposal", proof=None)
    bench.knowledge.append(("timing", "guess"))
    made = bench.package(bench.assembly(evaluations=()), dependencies=Dependencies(closure="incomplete",
                         evidence_sha256=H("comparison")))  # fmt: skip
    assert made.problems == (
        "dependencies_incomplete", "evaluations_not_stated", "no_claim_available", "rests_on_a_proposal",
    )  # fmt: skip
    assert slot(made, "counterexamples").blocked == ("no_claim_available",)
    assert slot(made, "timing").blocked == ("rests_on_a_proposal",)
    assert "dependencies_incomplete" in blocked(made, "calculation")
    assert "dependencies_incomplete" not in blocked(made, "retrieval")
    assert "dependencies_unavailable" in bench.compiler.package(bench.assembly(), bench.slots, A, PURPOSE).problems


def test_an_engine_that_does_not_state_its_units_leaves_the_slot_open(bench: Bench) -> None:
    body = {"permittedUse": ["Synthetic."], "limitations": ["Invented."], "dataRequirement": "none"}
    bench.product.put("platform/services/quant-engine/declarations/runway-0.json", body)
    bench.compiler = bench.reader()
    made = bench.package()
    assert slot(made, "units").blocked == ("engine_units_not_stated",)
    assert slot(made, "missing_inputs").blocked == ("engine_missingvalues_not_stated",)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda m: m[1].update(routed_versions=[]), "dependency_engine_not_routed"),
        (lambda m: m[1]["versions"][0]["module"].update(check="differs"), "dependency_engine_has_problems"),
        (lambda m: m.pop(), "dependency_model_unknown"),
    ],
)
def test_a_model_that_it_leans_on_has_to_be_sound(bench: Bench, change: Callable[[Any], Any], code: str) -> None:
    change(bench.product.models)
    if code == "dependency_model_unknown":
        bench.product.domain.pop()
    bench.compiler = bench.reader()
    assert slot(bench.package(), "model_dependencies").blocked == (code,)


def test_slots_belong_to_their_model_and_engine(bench: Bench) -> None:
    made = bench.assembly()
    other = bench.slots.model_copy(update={"model_id": "GF-T2"})
    refuses("slots_of_another_model", bench.compiler.package, made, other, A, PURPOSE)
    other = bench.slots.model_copy(update={"engine_version": "runway-2.0.0"})
    refuses("slots_of_another_engine", bench.compiler.package, made, other, A, PURPOSE)
    refuses("purpose_not_permitted", bench.compiler.package, made, bench.slots, A, "marketing")
    fewer = bench.assembly(concepts=[s.name for s in bench.slots.slots] + ["extra"])
    assert "concepts_differ_from_slots" in bench.package(fewer).problems


# Who may have it


@pytest.mark.parametrize(
    "over",
    [
        {"tenants": ("tenant-b",)},
        {"purposes": ("marketing",)},
        {"permissions": ("display",)},
        {"revision": "r0"},
        {"not_before": SOON},
        {"expires_at": "2026-01-09T00:00:00Z"},
        {"withdrawn_at": "2026-01-09T00:00:00Z"},
        {"decided_by": "somebody"},
    ],
)
def test_a_grant_that_does_not_fit_is_no_grant(bench: Bench, over: dict[str, Any]) -> None:
    bench.grants = [grant(**over)]
    made = bench.package()
    assert slot(made, "units").blocked == ("no_claim_available",)
    assert slot(made, "units").claims == ()
    assert slot(made, "cash_basis").blocked == ()  # The tenant's own table needs no grant.


def test_the_absence_of_an_owner_is_no_permission(bench: Bench) -> None:
    """The general library lets every tenant use a source that nobody loaded. A package needs a positive statement."""
    bench.grants = []
    assert blocked(bench.package(), "retrieval") == ("no_claim_available",)


def test_another_tenants_knowledge_looks_like_no_knowledge(bench: Bench) -> None:
    empty = bench.package()
    bench.claim("theirs", "foreign")
    bench.claim("built-on-theirs", "guide", derived_from=("theirs",))
    kept = [k for k in bench.knowledge if k[0] not in ("units", "timing")]
    bench.knowledge = [*kept, ("units", "theirs"), ("timing", "built-on-theirs")]
    # A grant cannot hand over what one tenant loaded.
    bench.grants.append(grant("foreign"))
    assembly = bench.assembly()
    made = bench.package(assembly)
    text = made.model_dump_json()
    assert "theirs" not in text
    assert "foreign" not in text
    assert slot(made, "units").blocked == slot(made, "timing").blocked == ("no_claim_available",)
    bench.desk.research.revoke("source:foreign", actor="rights-officer", reason="withdrawn")
    later = bench.package(assembly)
    assert (later.slots, later.problems) == (made.slots, made.problems)  # Not even their withdrawal shows.
    assert empty.complete


def test_the_owner_of_a_table_needs_its_purpose_and_clearance(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    made = bench.assembly()
    theirs = Access("importer", "tenant-b", frozenset({PURPOSE}))
    assert slot(bench.package(made, theirs), "cash_basis").blocked == ("no_claim_available",)
    assert slot(bench.package(made, B), "units").blocked == ("no_claim_available",)
    with monkeypatch.context() as patch:
        patch.setattr(bench.desk.data, "needed_for_delivery", lambda _: {"board"})
        assert slot(bench.package(made), "cash_basis").blocked == ("no_claim_available",)
        board = Access("importer", "tenant-a", frozenset({PURPOSE}), frozenset({"board"}))
        assert slot(bench.package(made, board), "cash_basis").blocked == ()
    bench.desk.data.narrow(Access("rights-officer", "tenant-a", frozenset()), "balances", frozenset())
    assert slot(bench.package(made), "cash_basis").blocked == ("no_claim_available",)


def test_another_revision_cannot_borrow_the_loaded_delivery(bench: Bench) -> None:
    research = bench.desk.research
    research.register_source(source("ledger", revision="r2"))
    for use in ("storage", "index", "rag"):
        research.decide_right(right(use, "ledger", revision="r2"))
    bench.grants.append(grant("ledger", revision="r2"))
    bench.claim("new-ledger", "ledger", evidence=(evidence("ledger", "r2"),))
    bench.knowledge = [(name, "new-ledger" if name == "cash_basis" else claim_id) for name, claim_id in bench.knowledge]
    denied = slot(bench.package(), "cash_basis")
    assert denied.blocked == ("no_claim_available",)
    assert denied.claims == ()
    node = research.register_derivative(
        "unimported-revision", kind="answer", use="rag", parents=["source:ledger@r2"], actor="importer"
    )
    subject = Subject(kind="derivative", identity=node)
    assert Rights(bench.desk.data).state(A, subject, "retrieval", PURPOSE).reasons == ("subject_unknown",)


@pytest.mark.parametrize(
    ("kind", "lost"),
    [("redistribution", "display"), ("commercial", "calculation"), ("training", "adaptation")],
)
def test_one_permission_never_stands_in_for_another(bench: Bench, kind: str, lost: str) -> None:
    bench.desk.research.decide_right(right(kind, "guide", decision="denied", decided_at=bench.desk.clock.now))
    made = bench.package()
    assert {p for p in PERMISSIONS if f"{p}_not_granted" in blocked(made, p)} == {lost}


def test_evaluation_needs_a_grant_that_names_it(bench: Bench) -> None:
    bench.grants = [grant(permissions=("retrieval", "display", "calculation"))]
    made = bench.package()
    assert blocked(made, "evaluation") == ("evaluation_not_granted",)
    assert blocked(made, "retrieval") == ()


# When it ends


def test_a_withdrawn_claim_ends_retrieval_explanation_and_reuse_in_the_same_process(bench: Bench) -> None:
    held = bench.held()
    assert [held.problems(p) for p in PERMISSIONS[:3]] == [[], [], []]
    bench.desk.research.revoke("claim:about-units", actor="reviewer", reason="withdrawn")
    assert [held.problems(p) for p in PERMISSIONS] == [["package_changed"]] * 5


def withdraw_grant(bench: Bench) -> None:
    bench.grants = [grant(withdrawn_at=bench.desk.clock.now)]


def deny(bench: Bench) -> None:
    now = bench.desk.clock.now
    bench.desk.research.decide_right(right("rag", "guide", decision="denied", decided_at=now))


def renew(bench: Bench) -> None:
    bench.desk.clock.now = "2026-01-11T00:00:00Z"
    bench.desk.research.decide_right(
        right("commercial", "guide", decided_at=bench.desk.clock.now, basis_digest=H("new"))
    )


def new_revision(bench: Bench) -> None:
    bench.product.put("engine/shared.py", "# another\n")
    bench.compiler.library = bench.product.library()


def dispute(bench: Bench) -> None:
    bench.desk.research.contradict("about-units", "about-timing", actor="reviewer", evidence_digest=H("doubt"))


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (withdraw_grant, "package_changed"),
        (deny, "package_changed"),
        (renew, "package_changed"),
        (new_revision, "package_changed"),
        (dispute, "package_changed"),
        (lambda b: setattr(b.desk.clock, "now", FAR), "package_expired"),
        (lambda b: setattr(b.desk.clock, "now", "2026-01-01T00:00:00Z"), "clock_went_back"),
    ],
)
def test_a_kept_package_ends_for_good(bench: Bench, change: Callable[[Bench], None], reason: str) -> None:
    held = bench.held()
    assert held.problems("retrieval") == []
    grants, library, now = bench.grants, bench.compiler.library, bench.desk.clock.now
    change(bench)
    assert held.problems("retrieval") == [reason]
    bench.grants, bench.compiler.library, bench.desk.clock.now = grants, library, now
    assert held.problems("retrieval") == [reason]


def test_a_live_dependent_engine_change_invalidates_a_warm_package(bench: Bench) -> None:
    revised = {"model-startup": SOUND}

    def dependencies(model: str, version: str, integration: Integration) -> Dependencies:
        return revised.get(model, SOUND)

    bench.compiler = Compiler(
        bench.product.library(), bench.desk.data, lambda: bench.grants, dependency_reader=dependencies
    )
    held = bench.held()
    assert held.problems("retrieval") == []
    revised["model-startup"] = Dependencies(closure="complete", evidence_sha256=H("another dependency snapshot"))
    assert held.problems("retrieval") == ["package_changed"]
    revised["model-startup"] = SOUND
    assert held.problems("display") == ["package_changed"]


def test_unsettled_grants_cannot_be_used_to_compile(bench: Bench) -> None:
    steps = iter(value for _ in range(3) for value in ((grant(),), ()))
    bench.compiler.grants = lambda: next(steps)
    refuses("changed_meanwhile", bench.package)


def test_a_target_only_correction_ends_the_bound_package(bench: Bench) -> None:
    world, given, target = aliased(*NEXT, desk=bench.desk)
    vintage = world.pairs.decide(A, given, target)
    assembly = bench.assembly()
    package = bench.package(assembly, vintage=vintage)
    assert package.vintage_sha256 == vintage.digest()
    assert package.complete
    held = Held(bench.compiler, package, assembly, bench.slots, A, vintage=vintage)
    assert held.problems("evaluation") == []
    unbound = Held(bench.compiler, package, assembly, bench.slots, A)
    assert unbound.problems("retrieval") == ["package_of_another_request"]
    world.file("out", "file-correction", rows(("c1", "bank-a", "cash", DAY2, "11")), at=TODAY)
    corrected = world.pairs.decide(A, given, target)
    assert corrected.input_sha256 == vintage.input_sha256
    assert corrected.target_sha256 == vintage.target_sha256
    assert corrected.corrections_digest != vintage.corrections_digest
    assert held.problems("evaluation") == ["pair_changed"]
    assert held.problems("retrieval") == ["pair_changed"]


def test_a_package_cannot_apply_knowledge_from_after_the_bound_input(bench: Bench) -> None:
    world, given, target = aliased(*NEXT, desk=bench.desk)
    vintage = world.pairs.decide(A, given, target)
    bench.claim("later-units", "guide", known_at=TODAY)
    bench.knowledge = [(name, "later-units" if name == "units" else claim_id) for name, claim_id in bench.knowledge]
    denied = slot(bench.package(vintage=vintage), "units")
    assert denied.blocked == ("knowledge_after_input_cutoff",)
    assert denied.claims == ()


def test_a_short_grant_ends_a_package_at_that_moment(bench: Bench) -> None:
    bench.grants = [grant(expires_at=SOON)]
    held = bench.held()
    assert held.package.expires_at == SOON
    bench.desk.clock.now = "2026-01-31T23:59:59Z"
    assert held.problems("retrieval") == []
    bench.desk.clock.now = SOON
    assert held.problems("retrieval") == ["package_expired"]


def test_a_write_about_something_else_changes_nothing(bench: Bench) -> None:
    held = bench.held()
    bench.claim("unrelated", "guide")
    bench.desk.research.confirm_fresh("guide", "r1", actor="importer", fresh_until="2027-06-01T00:00:00Z")
    bench.desk.deliver("more", cell("r2", period="2026-01-05", known="2026-01-06T00:00:00Z"))
    assert held.problems("retrieval") == []


def test_held_research_rejects_an_invalid_audit_window(bench: Bench) -> None:
    bench.claim("cash-from-guide", "guide")
    bench.knowledge = [("cash_basis", "cash-from-guide") if key == "cash_basis" else (key, name)
                       for key, name in bench.knowledge]  # fmt: skip
    research = bench.desk.research
    research.register_source(source("other"))
    held = bench.held()
    assert held.problems("retrieval") == []
    research.mark_unavailable("other", actor="importer")
    research.db.execute("DROP TRIGGER audit_no_update")
    research.db.execute("UPDATE audit SET subject = 'modified' WHERE digest = ?", (research.audit_head(),))
    assert held.problems("retrieval") == ["audit_chain_broken"]


def test_a_shorter_source_freshness_window_limits_a_warm_package(bench: Bench) -> None:
    held = bench.held()
    bench.desk.research.confirm_fresh("guide", "r1", actor="importer", fresh_until=SOON)
    assert held.problems("retrieval") == []
    bench.desk.clock.now = SOON
    assert held.problems("retrieval") == ["package_expired"]


def test_an_older_copy_of_a_store_does_not_revive_a_package(bench: Bench) -> None:
    held = bench.held()
    assert held.problems("retrieval") == []
    young = Desk()  # The same invented records, without what happened since.
    bench.compiler.data = young.data
    assert held.problems("retrieval") == ["store_older_than_package"]


def test_the_data_store_can_be_the_older_one(bench: Bench) -> None:
    held = bench.held()
    bench.compiler.data = DatasetStore(":memory:", bench.desk.research)
    assert held.problems("retrieval") == ["store_older_than_package"]


def test_a_package_serves_only_its_own_request(bench: Bench) -> None:
    made = bench.assembly()
    held = Held(bench.compiler, bench.package(made), made, bench.slots, B)
    assert held.problems("retrieval") == ["package_of_another_request"]


def test_a_store_that_never_settles_gives_no_package(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    made = bench.assembly()
    count = iter(range(99))
    monkeypatch.setattr(bench.compiler, "heads", lambda: (H(next(count)), H("data")))
    refuses("changed_meanwhile", bench.package, made)


# What others get


def test_the_summary_names_no_tenant_claim_or_source(bench: Bench) -> None:
    text = str(public(bench.package()))
    assert not [word for word in ("tenant-a", "about-", "guide", "ledger", PURPOSE) if word in text]


def test_an_open_package_gives_a_withdrawn_binding(bench: Bench) -> None:
    made = bench.package()
    assert binding(made, TEMPLATE, name="runway-mock", version="0.1")["status"] == "rehearsal"
    assert binding(made, {**TEMPLATE, "status": "withdrawn"}, name="m", version="0.1")["status"] == "withdrawn"
    bench.grants = []
    assert binding(bench.package(), TEMPLATE, name="runway-mock", version="0.1")["status"] == "withdrawn"


def test_the_coverage_names_every_definition_and_invents_none(bench: Bench) -> None:
    library = bench.compiler.library
    table = coverage(library, [bench.slots], [bench.package()])
    assert set(table["rows"]) == set(library.cards)
    assert table["rows"]["model-runway"] == ["no_admitted_evidence"]
    assert table["rows"]["model-startup"] == ["no_admitted_evidence", "slots_not_listed"]
    assert (table["ready_for_review"], table["qualified"], table["packages"]) == (0, 0, 1)
    assert "no_package" in coverage(library, [bench.slots], [])["rows"]["model-runway"]
    refuses("slots_of_unknown_model", coverage, library, [bench.slots.model_copy(update={"model_id": "GF-T9"})], [])


def test_another_product_revision_cannot_fill_current_coverage(bench: Bench) -> None:
    stale = bench.package().model_copy(update={"product_commit": "b" * 40})
    report = coverage(bench.compiler.library, [bench.slots], [stale])
    assert "package_revision_mismatch" in report["rows"]["model-runway"]
    alias = bench.slots.model_copy(update={"model_id": "model-runway"})
    refuses("slots_repeated", coverage, bench.compiler.library, [bench.slots, alias], [stale])


def test_the_slots_of_the_pilot_are_whole() -> None:
    slots = SlotList.model_validate_json(SLOTS.read_bytes(), strict=False)
    assert (slots.model_id, slots.engine_version, len(slots.slots)) == ("GF-M38", "runway-1.0.0", 13)


def test_the_file_for_other_sessions_is_current() -> None:
    assert Path(FILE).read_text(encoding="utf-8") == render()


def test_an_ancestor_that_may_not_be_used_counts(bench: Bench) -> None:
    bench.claim("base", "ledger")
    bench.claim("built", "guide", derived_from=("base",))
    bench.knowledge = [*[k for k in bench.knowledge if k[0] != "units"], ("units", "built")]
    made = bench.assembly()
    assert slot(bench.package(made), "units").claims[0].derived_from == ("base",)
    bench.desk.research.revoke("claim:base", actor="reviewer", reason="withdrawn")
    assert slot(bench.package(made, dependencies=SOUND), "units").blocked == ("claim_revoked",)


def test_the_command_writes_the_rows_privately_and_prints_counts(tmp_path: Path, capsys: Any, bench: Bench) -> None:
    repo, state = tmp_path / "repo", tmp_path / "state"
    document = {**bench.product.map(), "commit": commit(bench.product, repo)}
    (tmp_path / "map.json").write_text(json.dumps(document))
    (tmp_path / "slots.json").write_bytes(bench.slots.canonical())
    options = argparse.Namespace(map=tmp_path / "map.json", repo=repo, slots=[tmp_path / "slots.json"])
    [command] = [c for c in COMMANDS if c.name == "specialist-coverage"]
    assert command.run(options, Settings(state_dir=state)) == 0
    shown = json.loads(capsys.readouterr().out)
    assert (shown["definitions"], shown["packages"], shown["ready_for_review"]) == (3, 0, 0)
    assert "rows" not in shown
    assert "families" not in shown
    kept = state / "library/coverage.json"
    assert kept.stat().st_mode & 0o777 == 0o600
    report = json.loads(kept.read_bytes())
    assert "no_package" in report["rows"]["model-runway"]
    family = bench.compiler.library.cards["model-runway"].family
    row = report["families"][family]["model-runway"]["versions"][bench.slots.engine_version]
    assert row["missing_concepts"] == sorted(slot.name for slot in bench.slots.slots)
    assert row["ready_for_review"] is False
    (tmp_path / "slots.json").write_text("{}")
    refuses("slots_malformed", command.run, options, Settings(state_dir=state))


# What session F found by reading


def test_a_withdrawn_assembly_ends_every_permission(bench: Bench) -> None:
    made, held = bench.assembly(), bench.held()
    assert held.problems("retrieval") == []
    bench.desk.research.revoke(f"model:{made.digest()}", actor="reviewer", reason="withdrawn")
    after = bench.package(made)
    assert not after.complete
    assert all("assembly_derivative_revoked" in p.blocked for p in after.permissions)
    assert all(held.problems(permission) == ["package_changed"] for permission in PERMISSIONS)


def test_an_assembly_that_nobody_registered_serves_nothing(bench: Bench) -> None:
    made = bench.package(bench.assembly().model_copy(update={"owner": "somebody-else"}))
    assert blocked(made, "retrieval") == ("assembly_derivative_unknown",)


def test_a_claim_that_differs_from_the_assembly_is_not_used(bench: Bench) -> None:
    made = bench.assembly()
    other = [k.model_copy(update={"claim_sha256": H("other")}) if k.concept == "units" else k for k in made.knowledge]
    package = bench.package(made.model_copy(update={"knowledge": tuple(other)}))
    assert (slot(package, "units").blocked, slot(package, "units").claims) == (("claim_changed",), ())
    assert "claim_changed" in blocked(package, "retrieval")


def test_a_withdrawal_behind_hidden_knowledge_is_not_told(bench: Bench) -> None:
    bench.claim("theirs", "foreign")
    bench.knowledge = [*[k for k in bench.knowledge if k[0] != "units"], ("units", "theirs")]
    made = bench.assembly()
    before = bench.package(made)
    bench.desk.research.revoke("claim:theirs", actor="reviewer", reason="withdrawn")
    after = bench.package(made)
    assert after.substance() == before.substance()
    assert all(p.blocked for p in after.permissions)


def test_knowledge_outside_the_slots_blocks_everything_and_its_withdrawal_is_not_told(bench: Bench) -> None:
    bench.claim("theirs", "foreign")
    bench.knowledge = [*bench.knowledge, ("extra", "theirs")]
    made = bench.assembly(concepts=[*(s.name for s in bench.slots.slots), "extra"])
    before = bench.package(made)
    assert all("concepts_differ_from_slots" in p.blocked for p in before.permissions)
    bench.desk.research.revoke("source:foreign", actor="rights-officer", reason="withdrawn")
    after = bench.package(made)
    assert after.substance() == before.substance()


def family_version(bench: Bench, report: dict[str, Any]) -> dict[str, Any]:
    family = bench.compiler.library.cards["model-runway"].family
    return dict(report["families"][family]["model-runway"]["versions"][bench.slots.engine_version])


def test_family_readiness_distinguishes_unchecked_current_and_withdrawn_evidence(bench: Bench) -> None:
    library = bench.compiler.library
    held = bench.held()
    unchecked = family_version(bench, coverage(library, [bench.slots], [held.package]))
    assert unchecked["unresolved_evidence"] == ["package_not_revalidated"]
    assert unchecked["ready_for_review"] is False
    earlier = family_version(bench, coverage(library, [bench.slots], (), live=[held]))
    assert earlier["ready_for_review"] is True
    assert earlier["missing_concepts"] == []

    bench.desk.research.revoke("source:guide", actor="rights-officer", reason="withdrawn")
    ended = family_version(bench, coverage(library, [bench.slots], (), live=[held]))
    assert ended["unresolved_evidence"] == ["package_changed"]
    assert ended["missing_concepts"] == sorted(slot.name for slot in bench.slots.slots)
    assert ended["ready_for_review"] is False
    assert "about-units" not in json.dumps(ended)


def test_family_readiness_keeps_the_other_concepts_when_one_source_is_disputed(bench: Bench) -> None:
    bench.claim("alternative-units", "guide", kind="research_proposal", proof=None)
    bench.claim("revised-units", "guide", kind="research_proposal", proof=None)
    bench.knowledge = [*[(key, claim_id) for key, claim_id in bench.knowledge if key != "units"],
                       ("units", "revised-units")]  # fmt: skip
    assembly = bench.assembly()
    bench.desk.research.contradict(
        "revised-units", "alternative-units", actor="reviewer", evidence_digest=H("conflicting-evidence")
    )
    cached = Held(bench.compiler, bench.package(assembly), assembly, bench.slots, bench.access)
    found = family_version(bench, coverage(bench.compiler.library, [bench.slots], (), live=[cached]))
    assert found["missing_concepts"] == ["units"]
    assert found["concepts"]["units"] == ["claim_contradiction_open"]
    assert found["concepts"]["cash_basis"] == []
    assert found["ready_for_review"] is False


def test_unrelated_drive_mutations_do_not_recompile_a_held_research_package(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench.claim("cash-from-guide", "guide")
    bench.knowledge = [("cash_basis", "cash-from-guide") if key == "cash_basis" else (key, name)
                       for key, name in bench.knowledge]  # fmt: skip
    research = bench.desk.research
    research.register_source(source("competing", system="drive"))
    held = bench.held()
    assert held.problems("retrieval") == []
    previous, calls = bench.compiler.package, 0

    def counted(*args: Any, **kwargs: Any) -> KnowledgePackage:
        nonlocal calls
        calls += 1
        return previous(*args, **kwargs)

    monkeypatch.setattr(bench.compiler, "package", counted)
    research.mark_unavailable("competing", actor="importer", system="drive")
    assert held.problems("retrieval") == []
    research.revoke("source:competing", actor="rights-officer", reason="withdrawn")
    assert held.problems("retrieval") == []
    assert calls == 0

    research.mark_unavailable("guide", actor="importer")
    assert held.problems("retrieval") == ["package_changed"]
    assert calls == 1


def test_withdrawing_a_source_used_only_by_a_parent_claim_retires_held_evidence(bench: Bench) -> None:
    research = bench.desk.research
    granted(research, source_id="upstream@document", kinds=ALL)
    bench.grants.append(grant("upstream@document"))
    bench.claim("underlying", "upstream@document")
    bench.claim("cash-from-guide", "guide", derived_from=("underlying",))
    bench.knowledge = [("cash_basis", "cash-from-guide") if key == "cash_basis" else (key, name)
                       for key, name in bench.knowledge]  # fmt: skip
    held = bench.held()
    assert held.package.complete
    assert held.problems("retrieval") == []
    assert slot(held.package, "cash_basis").claims[0].evidence[0].source_id == "guide"
    research.mark_unavailable("upstream@document", actor="importer")
    assert held.problems("retrieval") == ["package_changed"]
