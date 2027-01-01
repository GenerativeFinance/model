"""One round with everything around it: institutions, versions, order, backend, earlier rounds. All is invented."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from isolation.test_study import FOLDER, KEY, NEVER, NOW, control, edited, house, person, refused

from gefi_model.cli import main
from gefi_model.contracts import Contract
from gefi_model.profiles.protocols.assess import (
    RULES,
    _overlap,
    assess,
    decide,
    reproduce,
    rules,
    set_commitment,
    terms_view,
)
from gefi_model.profiles.protocols.eligibility import evaluate, matrix
from gefi_model.profiles.protocols.exchange import ProtocolExchange
from gefi_model.profiles.protocols.history import ROUND, Affected, History, StudyBook, groups, tag
from gefi_model.profiles.protocols.overlap import exposes_few
from gefi_model.profiles.protocols.review import table
from gefi_model.profiles.protocols.study import StudyAuthority, StudyClaim, StudyEvidence, reference
from gefi_model.profiles.protocols.terms import AssuranceDecision, RoundRecord, StudyTerms

Json = dict[str, Any]
Edit = tuple[str, Any]
OLD = "0" * 40
ALWAYS = {"assurance_unavailable"}


@dataclass(frozen=True)
class Documents:
    authority: StudyAuthority
    evidence: StudyEvidence
    terms: StudyTerms
    record: RoundRecord
    exchange: ProtocolExchange | None

    @property
    def all(self) -> tuple[StudyAuthority, StudyEvidence, StudyTerms, RoundRecord, ProtocolExchange | None]:
        return self.authority, self.evidence, self.terms, self.record, self.exchange


def _set(found: Json, path: str, value: Any) -> None:
    *way, last = path.split(".")
    place: Any = found
    for step in way:
        place = place[int(step) if isinstance(place, list) else step]
    if last == "+":
        place.append(value)
    elif value == "@delete":
        del place[int(last)]
    else:
        place[int(last) if isinstance(place, list) else last] = value


def made(*edits: Edit, previous: str | None = None) -> Documents:
    """Edits of the authority and the evidence come first. The other documents are then bound to them and edited."""
    authority, evidence = edited(*(e for e in edits if e[0].startswith(("authority.", "evidence."))))
    found: Json = {"terms": control.terms_for(authority)}
    rest = [e for e in edits if not e[0].startswith(("authority.", "evidence."))]
    for path, value in rest:
        if path.startswith("terms."):
            _set(found, path, value)
    found["record"] = control.record_for(evidence, found["terms"], previous)
    found["exchange"] = control.exchange(max(1, len(evidence.contributions))).to_wire()
    for path, value in rest:
        if not path.startswith("terms."):
            if path == "exchange.cohort":
                found["exchange"] = control.exchange(value).to_wire()
            elif path == "exchange.said":
                found["exchange"]["response"] = json.dumps(json.loads(found["exchange"]["response"]) | value)
            else:
                _set(found, path, value)
            if path.startswith("exchange."):  # The coordinator names what it really recorded.
                changed = ProtocolExchange.model_validate_json(json.dumps(found["exchange"]))
                found["record"]["aggregation"]["exchange"] = changed.digest()
    return Documents(
        authority,
        evidence,
        StudyTerms.model_validate_json(json.dumps(found["terms"])),
        RoundRecord.model_validate_json(json.dumps(found["record"])),
        ProtocolExchange.model_validate_json(json.dumps(found["exchange"])),
    )


def judged(documents: Documents, history: History | None = History(), now: int = NOW) -> AssuranceDecision:  # noqa: B008
    return assess(*documents.all, key=KEY, now=now, history=history)


def codes(decision: Any) -> set[str]:
    return {item.code for item in decision.unmet} - ALWAYS


def test_the_control_reaches_what_metadata_can_reach_and_nothing_is_released() -> None:
    decision = judged(made())
    assert codes(decision) == set()
    assert decision.strongest_claim is StudyClaim.BOUND_RECORDED
    assert (decision.release, decision.integration, decision.qualifies) == ("withheld", "mock", False)
    assert "assurance_unavailable" in {item.code for item in decision.unmet}


# One fault, one reason

BOUND = "conditional_bound_recorded"
FAULTS: list[Json] = json.loads((FOLDER / "terms-cases.v1.json").read_text())["cases"]


@pytest.mark.parametrize("case", FAULTS, ids=[case["id"] for case in FAULTS])
def test_one_fault(case: Json) -> None:
    decision = judged(made(*(tuple(edit) for edit in case["set"])))
    assert codes(decision) == set(case["unmet"])
    assert decision.strongest_claim == case["strongest"]
    assert decision.release == "withheld"
    assert not set(decision.supported_claims) & NEVER


def test_without_an_exchange_the_backend_said_nothing() -> None:
    decision = judged(replace(made(), exchange=None))
    assert codes(decision) == {"protocol_record_missing"}
    assert decision.reproduction.exchange_commitment is None
    assert judged(made()).reproduction.exchange_commitment is not None


def test_the_plan_and_the_backend_both_name_the_set() -> None:
    documents = made(("terms.rounds.0.set_commitment", "0" * 64))
    said = documents.record.aggregation.model_copy(update={"set_commitment": set_commitment(documents.authority, KEY)})
    documents = replace(documents, record=documents.record.model_copy(update={"aggregation": said}))
    assert codes(judged(documents)) == {"set_commitment_mismatch"}


def test_a_claim_that_the_table_does_not_list_is_not_supported(monkeypatch: pytest.MonkeyPatch) -> None:
    shorter = rules() | {"claims": {"simulation_ran": rules()["claims"]["simulation_ran"]}}
    monkeypatch.setattr("gefi_model.profiles.protocols.assess.rules", lambda: shorter)
    assert judged(made()).supported_claims == (StudyClaim.SIMULATION_RAN,)


def test_only_the_round_in_question_counts_for_time() -> None:
    """An earlier round began before the renewed policy, and its results are already deleted."""
    long_ago: list[Edit] = [
        ("authority.rounds.0.opened_at", "2026-12-20T08:00:00Z"),
        ("authority.rounds.0.closed_at", "2026-12-20T08:30:00Z"),
        ("terms.institutions.0.not_before", "2026-12-26T09:00:00Z"),
        ("terms.retention_days", 1),
    ]
    decision = judged(made(*SECOND, *long_ago, previous="0" * 64), None)
    assert codes(decision) == {"round_use_unknown", "history_unknown"}


def test_every_condition_is_reached_by_a_test() -> None:
    elsewhere = {
        "assurance_unavailable", "authority_superseded", "withdrawal_undone", "round_skipped", "round_out_of_order",
        "consent_version_rolled_back", "exposure_history_incomplete", "exposure_history_altered", "history_unknown",
        "overlap_reveals_few", "overlap_unchecked",
        # In rounds-cases.v1.json.
        "consent_version_reworded", "study_purpose_changed", "built_on_withdrawn", "privacy_budget_raised",
    }  # fmt: skip
    assert {code for case in FAULTS for code in case["unmet"]} >= set(rules()["conditions"]) - elsewhere
    assert not (set(rules()["conditions"]) & set(matrix()["conditions"])) - ALWAYS


def test_the_table_only_narrows() -> None:
    assert not set(rules()["claims"]) & NEVER
    for claim, needs in rules()["claims"].items():
        assert set(matrix()["claims"][claim]) - {"contributions", "cohort"} <= set(needs)
        assert set(needs) <= {group for group, _ in rules()["conditions"].values()}
    for name, backend in rules()["backends"].items():
        assert matrix()["backends"][name]["row"] == backend["operation"]
        assert set(backend["versions"]) == {table()["commit"]}


@pytest.mark.parametrize(
    "edit", [("evidence.dropped", []), ("authority.study.approval", None), ("evidence.set_revision", 3)]
)
def test_what_the_round_alone_refuses_stays_refused(edit: Edit) -> None:
    documents = made(edit)
    base = evaluate(documents.authority, documents.evidence, key=KEY, now=NOW, used={})
    decision = judged(documents)
    assert {item.code for item in base.unmet} <= {item.code for item in decision.unmet}
    assert set(decision.supported_claims) <= set(base.supported_claims) != {StudyClaim.BOUND_RECORDED}


def test_a_member_cannot_be_exchanged_under_the_same_revision() -> None:
    """The revision, the consent and the evidence all fit. Only the commitment shows the exchange."""
    before = made().authority
    edits: list[Edit] = [
        ("authority.participants.members.0.participant", "@p9"),
        ("authority.consents.0.participant", "@p9"),
        ("evidence.contributions.0.participant", "@p9"),
    ]
    documents = made(*edits, ("terms.rounds.0.set_commitment", set_commitment(before, KEY)))
    alone = evaluate(documents.authority, documents.evidence, key=KEY, now=NOW, used={})
    assert {item.code for item in alone.unmet} == ALWAYS
    assert codes(judged(documents)) == {"set_commitment_mismatch"}


def test_the_order_of_all_inputs_changes_nothing() -> None:
    def backwards(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: backwards(item) for key, item in reversed(value.items())}
        return [backwards(item) for item in reversed(value)] if isinstance(value, list) else value

    def turned(item: Contract) -> Any:
        return type(item).model_validate_json(json.dumps(backwards(item.to_wire())))

    documents = made(("terms.institutions.0.purposes", ["marketing"]), ("terms.consents.1", "@delete"))
    evidence = turned(documents.evidence)
    # The digest of the evidence covers its order, so the coordinator writes its record for what it sends.
    record = turned(documents.record).model_copy(update={"evidence_digest": evidence.digest()})
    other = Documents(turned(documents.authority), evidence, turned(documents.terms), record, documents.exchange)
    first, second = judged(documents), judged(other)
    assert first.reproduction.terms_commitment == second.reproduction.terms_commitment
    same = {"reproduction": first.reproduction}
    assert second.model_copy(update=same) == first


# Several rounds

SECOND: list[Edit] = [
    ("authority.rounds.+", {
        "round_id": "round-8", "study_id": "study-1", "set_revision": 4, "policy_id": "cohort-policy-2",
        "model_version_hash": "@model", "opened_at": "2026-12-26T09:00:00Z", "closed_at": "2026-12-26T09:30:00Z",
    }),
    ("evidence.round_id", "round-8"),
    *((f"evidence.contributions.{n}.round_id", "round-8") for n in range(5)),
    ("evidence.accounting.round_id", "round-8"),
    ("evidence.accounting.exposures.+", {"exposure_id": "release-3", "round_id": "round-8", "noise_multiplier": "6"}),
    ("evidence.accounting.epsilon", "2.9"),
    ("authority.privacy_budget.exposures_before", 2),
]  # fmt: skip


@pytest.fixture
def clock() -> list[int]:
    return [NOW]


@pytest.fixture
def book(tmp_path: Path, clock: list[int]) -> StudyBook:
    return StudyBook(tmp_path / "book.sqlite3", clock=lambda: clock[0])


def run(book: StudyBook, documents: Documents) -> AssuranceDecision:
    return decide(book, *documents.all, key=KEY)


def test_a_second_round_follows_the_first(book: StudyBook) -> None:
    first = run(book, made())
    second = run(book, made(*SECOND, previous=first.evidence_commitment))
    assert (codes(first), codes(second)) == (set(), set())
    assert second.strongest_claim is StudyClaim.BOUND_RECORDED
    assert [item["number"] for item in book.history().rounds("study-1")] == [1, 2]
    assert run(book, made(*SECOND, previous=first.evidence_commitment)) == second, "asking again changes nothing"
    assert "round_out_of_order" not in codes(run(book, made())), "nor does asking for the first one again"


def test_a_round_cannot_be_skipped_unlinked_reused_or_added_later(book: StudyBook) -> None:
    skipped = run(book, made(*SECOND, previous="0" * 64))
    assert codes(skipped) == {"round_skipped"}
    assert book.history().rounds() == []
    first = run(book, made())
    assert codes(run(book, made(*SECOND))) == {"round_link_broken"}
    assert codes(run(book, made(*SECOND, previous="0" * 64))) == {"round_link_broken"}
    other = run(book, made(("evidence.accounting.epsilon", "2.7")))
    assert codes(other) == {"round_reused"}
    run(book, made(*SECOND, previous=first.evidence_commitment))
    late = run(book, made(("evidence.accounting.epsilon", "2.7")))
    assert {"round_reused", "round_out_of_order"} <= codes(late)


def test_an_abandoned_round_is_stepped_over_and_a_decided_one_cannot_be_abandoned(book: StudyBook) -> None:
    over: list[Edit] = [*SECOND, ("terms.rounds.0.abandoned", True), ("terms.rounds.1.previous_round", None)]
    assert codes(judged(made(*over))) == set()
    first = run(book, made())
    assert codes(run(book, made(*over))) == {"round_order_broken"}
    assert codes(run(book, made(*SECOND, previous=first.evidence_commitment))) == set()


@pytest.mark.parametrize(
    "edit",
    [
        ("terms.rounds.1.previous_round", None),
        ("terms.rounds.1.number", 3),
        ("authority.rounds.0.closed_at", None),
        ("authority.rounds.0.closed_at", "2026-12-26T09:00:01Z"),
        ("authority.rounds.0", "@delete"),
        ("authority.rounds.1", "@delete"),
    ],
    ids=str,
)
def test_rounds_that_contradict_each_other(edit: Edit, book: StudyBook) -> None:
    first = run(book, made())
    documents = made(*SECOND, edit, previous=first.evidence_commitment)
    if edit[1] == "@delete":
        # The terms still know the round, the record of the authority does not.
        whole = made(*SECOND)
        terms = documents.terms.model_copy(update={"rounds": whole.terms.rounds})
        record = whole.record.model_copy(
            update={"evidence_digest": documents.evidence.digest(), "previous_evidence": first.evidence_commitment}
        )
        documents = replace(documents, terms=terms, record=record)
    assert codes(judged(documents, book.history())) - {"round_unknown"} == {"round_order_broken"}


def test_a_round_may_begin_when_the_last_one_ends(book: StudyBook) -> None:
    first = run(book, made())
    edit = ("authority.rounds.0.closed_at", "2026-12-26T09:00:00Z")
    assert codes(run(book, made(*SECOND, edit, previous=first.evidence_commitment))) == set()


# Privacy across rounds and studies


def test_the_budget_runs_out_and_does_not_come_back(book: StudyBook) -> None:
    first = run(book, made())
    spent: list[Edit] = [
        *SECOND,
        ("evidence.accounting.exposures.2.noise_multiplier", "2"),
        ("evidence.accounting.epsilon", "3.7"),
    ]
    second = run(book, made(*spent, previous=first.evidence_commitment))
    assert codes(second) == {"privacy_budget_exceeded", "institution_budget_exceeded"}
    assert second.strongest_claim is StudyClaim.SIMULATION_RAN
    third = judged(made(("authority.study.study_id", "study-2")), book.history())
    assert "exposure_history_incomplete" in codes(third), "another study of the same scope pays for it as well"


HISTORY_FAULTS: list[tuple[str, list[Edit], set[str]]] = [
    (
        "left out",
        [("evidence.accounting.exposures.0", "@delete"), ("authority.privacy_budget.exposures_before", 1)],
        {"exposure_history_incomplete"},
    ),
    ("under another name", [("evidence.accounting.exposures.0.exposure_id", "x")], {"exposure_history_incomplete"}),
    ("less noise before", [("evidence.accounting.exposures.0.noise_multiplier", "9")], {"exposure_history_altered"}),
    (
        "the same delta in other words",
        [("evidence.accounting.delta", "0.0000100"), ("authority.privacy_budget.delta", "0.0000100")],
        set(),
    ),
    (
        "smaller delta",
        [("evidence.accounting.delta", "0.000009"), ("authority.privacy_budget.delta", "0.000009")],
        {"exposure_history_altered"},
    ),
]  # fmt: skip


@pytest.mark.parametrize(("name", "edits", "wanted"), HISTORY_FAULTS, ids=[item[0] for item in HISTORY_FAULTS])
def test_earlier_exposures_cannot_be_forgotten_or_made_cheaper(
    name: str, edits: list[Edit], wanted: set[str], book: StudyBook
) -> None:
    first = run(book, made())
    decision = run(book, made(*SECOND, *edits, previous=first.evidence_commitment))
    assert codes(decision) == wanted, name


def test_another_adjacency_starts_no_new_account(book: StudyBook) -> None:
    first = run(book, made())
    edits: list[Edit] = [
        (f"{where}.adjacency", "replace_one") for where in ("evidence.accounting", "authority.privacy_budget")
    ]
    edits += [("evidence.accounting.epsilon", "8"), ("authority.privacy_budget.epsilon", "9")]
    edits += [(f"terms.institutions.{n}.epsilon", "9") for n in range(3)]
    decision = run(book, made(*SECOND, *edits, previous=first.evidence_commitment))
    assert codes(decision) == {"exposure_history_altered"}


def test_a_round_without_a_receipt_leaves_the_account_open(book: StudyBook) -> None:
    first = run(book, made(("evidence.accounting", None)))
    assert first.strongest_claim is StudyClaim.SIMULATION_RAN
    second = run(book, made(*SECOND, previous=first.evidence_commitment))
    assert codes(second) == {"exposure_history_incomplete"}


OTHER_SCOPE: list[Edit] = [
    (f"{where}.protected_scope", "scope-b") for where in ("evidence.accounting", "authority.privacy_budget")
]


def other_study(*edits: Edit) -> Documents:
    study = [("authority.study.study_id", "study-2"), ("evidence.study_id", "study-2")]
    study += [(f"authority.consents.{n}.study_id", "study-2") for n in range(6)]
    study += [("authority.rounds.0.study_id", "study-2"), ("evidence.accounting.study_id", "study-2")]
    return made(*study, *edits)


def test_another_study_of_another_scope_has_nothing_to_do_with_the_first(book: StudyBook) -> None:
    run(book, made(GONE, ("evidence.accounting", None), ("terms.consents.0.record_version", 9)))
    decision = run(book, other_study(*OTHER_SCOPE, ("evidence.accounting.exposures.0.exposure_id", "x")))
    assert codes(decision) == set()


def test_two_rounds_of_one_study_do_not_number_those_of_another(book: StudyBook) -> None:
    first = run(book, made())
    run(book, made(*SECOND, previous=first.evidence_commitment))
    other = other_study(*OTHER_SCOPE, ("evidence.accounting.exposures.0.exposure_id", "x"))
    assert codes(run(book, other)) == set()


def test_a_budget_that_disappears_supports_no_bound(book: StudyBook) -> None:
    first = run(book, made())
    second = run(book, made(*SECOND[:-1], ("authority.privacy_budget", None), previous=first.evidence_commitment))
    assert (codes(first), second.strongest_claim) == (set(), StudyClaim.ELIGIBILITY_HELD)


def test_an_open_account_of_the_same_scope_counts_in_every_study(book: StudyBook) -> None:
    run(book, made(("evidence.accounting.exposures.0", "@delete")))
    assert not book.history().rounds()[0]["accounted"]
    assert codes(run(book, other_study())) == {"exposure_history_incomplete"}


def test_an_open_account_of_another_scope_counts_in_the_same_study(book: StudyBook) -> None:
    first = run(book, made(("evidence.accounting", None), OTHER_SCOPE[1]))
    second = run(book, made(*SECOND, previous=first.evidence_commitment))
    assert codes(second) == {"exposure_history_incomplete"}


def test_after_an_exhausted_budget_the_account_is_still_complete(book: StudyBook) -> None:
    small: list[Edit] = [("authority.privacy_budget.epsilon", "1")]
    first = run(book, made(*small))
    second = run(book, made(*SECOND, *small, previous=first.evidence_commitment))
    assert codes(first) == codes(second) == {"privacy_budget_exceeded"}


def test_without_a_budget_nothing_is_compared_and_nothing_supported(book: StudyBook) -> None:
    first = run(book, made(("authority.privacy_budget", None)))
    second = run(book, made(*SECOND[:-1], ("authority.privacy_budget", None), previous=first.evidence_commitment))
    assert first.strongest_claim is second.strongest_claim is StudyClaim.ELIGIBILITY_HELD


# Stale permissions and withdrawals

GONE: Edit = ("authority.withdrawals.+", {"consent_id": "consent-5", "at": "2026-12-26T10:00:00Z"})
LATER: Edit = ("authority.as_of", "2026-12-26T10:00:00Z")


def test_an_older_record_of_the_authority_no_longer_counts(book: StudyBook) -> None:
    documents = made()
    first = run(book, documents)
    reproduce(first, *documents.all, key=KEY, now=NOW, history=book.history())
    newer = made(GONE, LATER)
    assert book.note(newer.authority, newer.terms, KEY)
    refused("decision_superseded", lambda: reproduce(first, *documents.all, key=KEY, now=NOW, history=book.history()))
    assert codes(run(book, documents)) >= {"authority_superseded", "withdrawal_undone"}
    assert len(book.history().rounds()) == 1
    second = run(book, made(*SECOND, previous=first.evidence_commitment))
    assert codes(second) == {"authority_superseded", "withdrawal_undone"}


def test_a_withdrawal_is_final(book: StudyBook) -> None:
    documents = made()
    first = run(book, documents)
    same_time = made(GONE)
    assert book.note(same_time.authority, same_time.terms, KEY)
    refused("decision_superseded", lambda: reproduce(first, *documents.all, key=KEY, now=NOW, history=book.history()))
    undone = run(book, made(*SECOND, LATER, previous=first.evidence_commitment))
    assert codes(undone) == {"withdrawal_undone"}
    assert not book.note(same_time.authority, same_time.terms, KEY), "an older record adds nothing"


def test_a_newer_record_alone_ends_the_decision(book: StudyBook) -> None:
    documents = made()
    first = run(book, documents)
    newer = made(LATER)
    assert book.note(newer.authority, newer.terms, KEY)
    refused("decision_superseded", lambda: reproduce(first, *documents.all, key=KEY, now=NOW, history=book.history()))


def test_the_book_notes_each_thing_once(book: StudyBook) -> None:
    present, version = ("authority.as_of", "2026-12-26T12:00:00Z"), ("terms.consents.0.record_version", 2)
    for edits, wanted in (([], True), ([], False), ([version], True), ([version], False), ([version, present], True)):
        documents = made(*edits)
        assert book.note(documents.authority, documents.terms, KEY) is wanted, edits
    assert [len(item["consents"]) for item in book.history().entries] == [6, 1, 0]


def test_a_missing_consent_version_does_not_stop_the_book(book: StudyBook) -> None:
    assert codes(run(book, made(("terms.consents.0", "@delete")))) == {"consent_version_unknown"}


def test_a_decided_round_is_not_overwritten(book: StudyBook) -> None:
    run(book, made())
    documents = made(("evidence.accounting.epsilon", "2.7"))
    forced = judged(documents)
    forced = forced.model_copy(
        update={"reproduction": forced.reproduction.model_copy(update={"history_head": book.history().head})}
    )
    refused(
        "decision_superseded",
        lambda: book.enter(
            forced,
            documents.authority,
            documents.evidence,
            documents.record,
            KEY,
            checked_head=book.history().head,
            accounted=True,
        ),
    )


def test_a_record_from_the_future_is_not_remembered(book: StudyBook) -> None:
    future = made(("authority.as_of", "2026-12-26T12:00:01Z"))
    assert not book.note(future.authority, future.terms, KEY)
    assert book.history() == History()


def test_a_consent_does_not_go_back_to_an_older_version(book: StudyBook) -> None:
    first = run(book, made(("terms.consents.0.record_version", 3)))
    assert codes(first) == set()
    lower = [*SECOND, ("terms.consents.0.record_version", 2)]
    second = run(book, made(*lower, previous=first.evidence_commitment))
    assert codes(second) == {"consent_version_rolled_back"}
    third = run(book, made(*SECOND, ("terms.consents.0.record_version", 4), previous=first.evidence_commitment))
    assert codes(third) == set() or codes(third) == {"round_reused"}


def test_a_withdrawal_names_what_has_to_be_computed_again(book: StudyBook) -> None:
    """Participant 5 dropped out of the first round and took part in the second."""
    first = run(book, made())
    joined: list[Edit] = [
        ("evidence.dropped", []),
        ("evidence.contributions.+", {
            "participant": "@p5", "institution": "@i2", "round_id": "round-8", "set_revision": 4,
            "model_version_hash": "@model", "protocol_version": "1",
        }),
    ]  # fmt: skip
    second = run(book, made(*SECOND, *joined, previous=first.evidence_commitment))
    # One person more, and the difference of the two results is that person's part.
    assert codes(second) == {"overlap_reveals_few"}
    assert second.strongest_claim is StudyClaim.BOUND_RECORDED
    history = book.history()
    assert history.affected(made(GONE).authority, KEY) == Affected(("round-8",), (), ("round-7",))
    everybody = made(("authority.withdrawals.+", {"consent_id": "consent-0", "at": "2026-12-26T10:00:00Z"}))
    assert history.affected(everybody.authority, KEY) == Affected(("round-7", "round-8"), (), ())
    assert history.affected(made().authority, KEY) == Affected((), (), ("round-7", "round-8"))


def test_later_rounds_stand_on_the_result_with_the_withdrawn_person(book: StudyBook) -> None:
    first = run(book, made())
    without: list[Edit] = [
        ("evidence.contributions.4", "@delete"),
        ("evidence.dropped.+", "@p4"),
        ("authority.policy.maximum_institution_percent", 50),
    ]
    second = run(book, made(*SECOND, *without, previous=first.evidence_commitment))
    assert second.strongest_claim is not None
    gone = made(("authority.withdrawals.+", {"consent_id": "consent-4", "at": "2026-12-26T10:00:00Z"}))
    assert book.history().affected(gone.authority, KEY) == Affected(("round-7",), ("round-8",), ())


# Overlapping groups


def group(*names: str) -> dict[str, str]:
    """`a1` belongs to institution a."""
    return {name: name[0] for name in names}


ABC = "a1 b1 c1 a2 b2 c2"


OVERLAPS: list[tuple[str, list[str], bool]] = [
    ("one round", [ABC], False),
    ("the same group again", [ABC, ABC], False),
    ("one person less", [ABC, "b1 c1 a2 b2 c2"], True),
    ("one person exchanged", [ABC, "b1 c1 a2 b2 c2 a3"], True),
    ("three persons of three institutions less", [ABC, "a2 b2 c2"], False),
    ("three persons of two institutions less", ["a1 b1 c1 a2 b2 c2 a3 b3", "b1 c1 c2 a3 b3"], True),
    ("nothing in common", [ABC, "a3 b3 c3"], False),
    ("a group too small by itself", ["a1 b1"], True),
    (
        "no two sets show a person, but all four together do",
        ["x1 a1 b1 c1 d1 e1 f1", "x1 a1 b1 c1 g1 h1 i1", "x1 d1 e1 f1 g1 h1 i1", "a1 b1 c1 d1 e1 f1 g1 h1 i1"],
        True,
    ),
    (
        "three of these four do not",
        ["x1 a1 b1 c1 d1 e1 f1", "x1 a1 b1 c1 g1 h1 i1", "x1 d1 e1 f1 g1 h1 i1"],
        False,
    ),
]


@pytest.mark.parametrize(("name", "rounds", "wanted"), OVERLAPS, ids=[item[0] for item in OVERLAPS])
def test_overlap(name: str, rounds: list[str], wanted: bool) -> None:
    given = [group(*members.split()) for members in rounds]
    assert exposes_few(given, 3, 3) is wanted, name
    assert exposes_few(given[::-1], 3, 3) is wanted, f"{name}, reversed"


@pytest.mark.parametrize(
    ("limits", "wanted"), [({}, False), ({"minimum_contributors": 4}, True), ({"minimum_institutions": 4}, True)]
)
def test_the_study_can_ask_for_a_larger_difference(limits: Json, wanted: bool) -> None:
    """Three persons of three institutions, who took part before, are missing."""
    authority, evidence = control.documents(size=12, institutions=3)
    pairs = [(item.participant, item.institution) for item in evidence.contributions]
    before = {"contract": ROUND, "study_id": "study-1", "contributors": groups(KEY, "study-1", pairs)}
    later = evidence.model_copy(update={"contributions": evidence.contributions[3:]})
    policy = authority.policy
    assert policy is not None
    policy = policy.model_copy(update={"minimum_contributors": 3, "minimum_institutions": 3} | limits)
    history = History((before,))
    found = _overlap(authority.model_copy(update={"policy": policy}), later, KEY, history)
    assert found == ({"overlap_reveals_few"} if wanted else set())
    assert _overlap(authority.model_copy(update={"policy": None}), later, KEY, history) == set()


def test_nothing_to_compare_exposes_nobody() -> None:
    assert exposes_few([], 3, 3) is False


def test_too_much_to_compare_is_not_called_safe(monkeypatch: pytest.MonkeyPatch, book: StudyBook) -> None:
    first = run(book, made())
    monkeypatch.setattr("gefi_model.profiles.protocols.overlap.MOST_WORK", 0)
    assert exposes_few([group(*ABC.split())], 3, 3) is None
    assert codes(run(book, made(*SECOND, previous=first.evidence_commitment))) == {"overlap_unchecked"}


# The same decision again


def test_the_same_documents_give_the_same_bytes(book: StudyBook, tmp_path: Path) -> None:
    documents = made()
    first = run(book, documents)
    other = run(StudyBook(tmp_path / "second.sqlite3", clock=lambda: NOW), documents)
    assert other.model_dump_json() == first.model_dump_json()
    run(book, made(*SECOND, previous=first.evidence_commitment))
    refused("decision_superseded", lambda: reproduce(first, *documents.all, key=KEY, now=NOW))
    reproduce(
        first,
        *documents.all,
        key=KEY,
        now=NOW,
        history=History(book.history().entries[:1], first.reproduction.history_head),
    )


@pytest.mark.parametrize(
    ("edit", "code"),
    [
        (("terms.institutions.0.minimum_contributors", 5), "decision_superseded"),
        (("record.aggregation.contributors", 6), "decision_superseded"),
        (("exchange.exchange_id", "x"), "decision_superseded"),
        (("evidence.accounting.epsilon", "2.7"), "decision_superseded"),
        (GONE, "decision_superseded"),
    ],
    ids=lambda value: value[0] if isinstance(value, tuple) else value,
)
def test_a_changed_document_is_another_decision(edit: Edit, code: str) -> None:
    decision = judged(made(), None)
    reproduce(decision, *made().all, key=KEY, now=NOW)
    refused(code, lambda: reproduce(decision, *made(edit).all, key=KEY, now=NOW))


def test_a_decision_cannot_be_improved_kept_or_moved_to_other_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    documents = made(("terms.institutions.0.purposes", ["marketing"]))
    decision = judged(documents, None)
    better = decision.model_copy(update={"strongest_claim": StudyClaim.BOUND_RECORDED})
    refused("decision_altered", lambda: reproduce(better, *documents.all, key=KEY, now=NOW))
    assert decision.valid_until == "2026-12-26T21:00:00Z"
    refused("decision_expired", lambda: reproduce(decision, *documents.all, key=KEY, now=NOW + 9 * 3600))
    refused("decision_expired", lambda: reproduce(decision, *documents.all, key=KEY, now=NOW - 1))
    monkeypatch.setattr("gefi_model.profiles.protocols.assess.rules_digest", lambda: "0" * 64)
    refused("decision_superseded", lambda: reproduce(decision, *documents.all, key=KEY, now=NOW))


@pytest.mark.parametrize(
    ("edits", "until"),
    [
        ([("terms.institutions.2.expires_at", "2026-12-26T13:00:00Z")], "2026-12-26T13:00:00Z"),
        (
            [
                ("terms.retention_days", 1),
                ("authority.rounds.0.closed_at", "2026-12-25T20:00:00Z"),
                ("authority.rounds.0.opened_at", "2026-12-25T19:00:00Z"),
            ],
            "2026-12-26T20:00:00Z",
        ),
        ([("authority.expires_at", "2026-12-26T12:00:00Z")], None),
    ],
)  # fmt: skip
def test_a_decision_ends_with_the_first_of_its_reasons(edits: list[Edit], until: str | None) -> None:
    assert judged(made(*edits)).valid_until == until


def test_a_decision_from_an_expired_record_never_holds() -> None:
    documents = made(("authority.expires_at", "2026-12-26T12:00:00Z"))
    decision = judged(documents, None)
    refused("decision_expired", lambda: reproduce(decision, *documents.all, key=KEY, now=NOW))


def test_a_policy_of_an_institution_that_left_ends_nothing() -> None:
    documents = made()
    left = documents.terms.institutions[0].model_copy(
        update={"institution": house(9), "expires_at": "2026-12-26T11:00:00Z", "purposes": ("other",)}
    )
    terms = documents.terms.model_copy(update={"institutions": (*documents.terms.institutions, left)})
    decision = judged(replace(documents, terms=terms))
    assert (codes(decision), decision.valid_until) == (set(), "2026-12-26T21:00:00Z")


def test_the_rules_that_decide_are_all_part_of_the_receipt() -> None:
    folder = Path(__file__).resolve().parents[2] / "src/gefi_model/profiles/protocols"
    left_out = {"__init__.py", "assess.v1.json", "exchange.py", "rounds.py", "study_cli.py"}
    assert {item.name for item in folder.iterdir() if item.is_file()} - left_out == set(RULES)


# The book


def test_the_book_holds_no_name_and_no_reference(book: StudyBook) -> None:
    run(book, made(GONE))
    raw = book.path.read_bytes().decode("latin1")
    assert not re.search(r"\b[pi]_[0-9a-f]{8}|consent-\d|synthetic", raw)
    assert tag(KEY, "study-1", person(0)) != tag(KEY, "study-2", person(0))
    assert tag(KEY, "study-1", person(0)) != tag(b"x" * 32, "study-1", person(0))


def test_a_cut_book_is_found_with_the_noted_head(tmp_path: Path) -> None:
    path = tmp_path / "book.sqlite3"
    book = StudyBook(path, clock=lambda: NOW)
    empty = path.read_bytes()
    run(book, made())
    noted = book.history().head
    assert noted == book.head()[1]
    path.write_bytes(empty)
    again = StudyBook(path, clock=lambda: NOW, noted_head=noted)
    refused("head_missing", lambda: run(again, made()))


def test_two_processes_cannot_both_decide(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    slow, fast = (StudyBook(tmp_path / "book.sqlite3", clock=lambda: NOW) for _ in range(2))
    read = slow.history

    def overtaken() -> History:
        found = read()
        run(fast, made(("evidence.accounting.epsilon", "2.7")))
        return found

    monkeypatch.setattr(slow, "history", overtaken)
    refused("decision_superseded", lambda: run(slow, made()))
    assert len(fast.history().rounds()) == 1


def test_a_withdrawal_during_the_decision_stops_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    slow, fast = (StudyBook(tmp_path / "book.sqlite3", clock=lambda: NOW) for _ in range(2))
    read = slow.history

    def overtaken() -> History:
        found = read()
        newer = made(GONE, LATER)
        fast.note(newer.authority, newer.terms, KEY)
        return found

    monkeypatch.setattr(slow, "history", overtaken)
    refused("decision_superseded", lambda: run(slow, made()))
    assert fast.history().rounds() == []


def test_a_withdrawal_during_a_repeat_stops_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    slow, fast = (StudyBook(tmp_path / "book.sqlite3", clock=lambda: NOW) for _ in range(2))
    run(fast, made())
    read = slow.history

    def overtaken() -> History:
        found = read()
        newer = made(GONE, LATER)
        fast.note(newer.authority, newer.terms, KEY)
        return found

    monkeypatch.setattr(slow, "history", overtaken)
    refused("decision_superseded", lambda: run(slow, made()))
    assert len(fast.history().rounds()) == 1


def test_evidence_that_does_not_fit_leaves_the_round_free(book: StudyBook) -> None:
    run(book, made(("record.evidence_digest", "0" * 64)))
    assert book.history().rounds() == []
    assert codes(run(book, made())) == set()


def test_without_a_history_the_answer_says_so() -> None:
    assert codes(judged(made(), None)) == {"round_use_unknown", "history_unknown"}


# Institutions do not see each other

OTHERS: list[Edit] = [
    ("terms.institutions.1", "@delete"),
    ("terms.institutions.1.minimum_contributors", 6),
    ("terms.institutions.1.epsilon", "1"),
    ("terms.institutions.2.purposes", ["marketing"]),
    ("terms.consents.1.text_version", "text-2"),
    ("terms.consents.4", "@delete"),
    ("authority.participants.members.4", "@delete"),
    ("authority.withdrawals.+", {"consent_id": "consent-4", "at": "2026-12-26T08:15:00Z"}),
    ("evidence.contributions.1", "@delete"),
    ("evidence.accounting", None),
]


@pytest.mark.parametrize("edit", OTHERS, ids=lambda edit: str(edit[0]))
def test_a_view_does_not_change_with_somebody_elses_data(edit: Edit) -> None:
    def view(documents: Documents) -> Any:
        return terms_view(documents.authority, documents.evidence, documents.terms, house(0), key=KEY, now=NOW)

    assert view(made(edit)) == view(made())
    assert view(made()).unmet == ()


@pytest.mark.parametrize(
    ("edit", "wanted"),
    [
        (("terms.institutions.0", "@delete"), {"institution_policy_missing"}),
        (("terms.institutions.0.purposes", ["marketing"]), {"institution_purpose_refused"}),
        (("terms.consents.3.text_version", "text-2"), {"consent_version_outdated"}),
        (("terms.institutions.0.minimum_contributors", 6), set()),
    ],
    ids=str,
)
def test_a_view_shows_ones_own_conditions_and_binds_them(edit: Edit, wanted: set[str]) -> None:
    documents, plain = made(edit), made()
    view = terms_view(documents.authority, documents.evidence, documents.terms, house(0), key=KEY, now=NOW)
    before = terms_view(plain.authority, plain.evidence, plain.terms, house(0), key=KEY, now=NOW)
    assert {item.code for item in view.unmet} == wanted
    assert view.own_commitment != before.own_commitment


def test_who_makes_the_commitments_cannot_find_a_name() -> None:
    """References come from another key, so trying every name with the key of the commitments finds nobody."""
    held = {item.participant for item in made().authority.participants.members}
    names = [f"synthetic participant {n}" for n in range(100)]
    assert not held & {reference(KEY, "study-1", "participant", name) for name in names}
    assert held <= {reference(control.REFERENCE_KEY, "study-1", "participant", name) for name in names}


# Documents and command

PLAN: Json = {"previous_round": None, "set_commitment": "0" * 64, "abandoned": False}


@pytest.mark.parametrize(
    "edit",
    [
        ("terms.origin", "captured"),
        ("record.origin", "captured"),
        ("terms.institutions.0.institution", "bank@example.invalid"),
        ("terms.institutions.0.minimum_contributors", 2),
        ("terms.institutions.0.minimum_institutions", 2),
        ("terms.institutions.1.institution", house(0)),
        ("terms.consents.1.consent_id", "consent-0"),
        ("terms.rounds.+", PLAN | {"round_id": "round-9", "number": 1}),
        ("terms.rounds.+", PLAN | {"round_id": "round-7", "number": 2}),
        ("record.aggregation.verified", True),
    ],
    ids=lambda edit: str(edit[0]),
)  # fmt: skip
def test_a_document_that_could_name_somebody_or_is_ambiguous_is_refused(edit: Edit) -> None:
    with pytest.raises(ValueError, match="validation error"):
        made(edit)


@pytest.mark.parametrize(
    "change", [{"release": "approved"}, {"qualifies": True}, {"integration": "integrated"}, {"unmet": []}]
)
def test_no_decision_can_say_more_than_withheld(change: Json) -> None:
    wire = judged(made()).to_wire() | change
    with pytest.raises(ValueError, match="validation error"):
        AssuranceDecision.model_validate_json(json.dumps(wire))


def test_the_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    key, earlier = tmp_path / "key", tmp_path / "earlier.json"
    key.write_bytes(KEY)
    where = {name.partition(".")[0]: str(FOLDER / name) for name in control.FILES}
    base = [
        "study-review",
        where["authority"],
        where["evidence"],
        "--key-file",
        str(key),
        "--at",
        "2026-12-26T12:00:00Z",
    ]
    full = [*base, "--terms", where["terms"], "--record", where["record"], "--exchange", where["exchange"]]
    book = ["--book", str(tmp_path / "book")]

    def said(*arguments: str) -> tuple[int, str]:
        status = main(list(arguments))
        output = capsys.readouterr()
        return status, output.out + output.err

    status, text = said(*full, *book)
    assert (status, json.loads(text)["strongest_claim"], json.loads(text)["release"]) == (0, BOUND, "withheld")
    earlier.write_text(text)
    assert said(*full, *book, "--reproduce", str(earlier)) == (0, text)
    earlier.write_text(text.replace(BOUND, "private_federation", 1))
    status, text = said(*full, *book, "--reproduce", str(earlier))
    assert status != 0
    assert "decision_altered" in text
    status, text = said(*full, *book, "--book-head", "0" * 64)
    assert (status != 0, "head_missing" in text) == (True, True)
    status, text = said(*full, "--book-head", "0" * 64)
    assert status == 1
    assert json.loads(text)["error"]["code"] == "study_document_invalid"
    assert "history_unknown" in said(*full)[1]
    assert "protocol_record_missing" in said(*full[:-2])[1]
    status, text = said(*base, "--terms", where["terms"], "--institution", house(1))
    assert (status, "i_" in text or "p_" in text.replace("own_p", "")) == (0, False)
    lone: list[Callable[[], tuple[int, str]]] = [
        lambda: said(*base, "--terms", where["terms"]),
        lambda: said(*base, "--record", where["record"]),
        lambda: said(*base, "--exchange", where["exchange"]),
        lambda: said(*base, "--reproduce", str(earlier)),
    ]
    for call in lone:
        status, text = call()
        assert status != 0
        assert "study_terms_missing" in text
