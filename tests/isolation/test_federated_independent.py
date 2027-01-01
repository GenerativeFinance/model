"""Composed synthetic assurance checks, separate from the durable expiry implementation."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from isolation.test_assurance import GONE, LATER, SECOND, Documents, Edit, codes, judged, made, run
from isolation.test_study import KEY, NOW, house, refused

from gefi_model.profiles.protocols.assess import reproduce, terms_view
from gefi_model.profiles.protocols.eligibility import accept_rows, seconds
from gefi_model.profiles.protocols.history import ROUND, StudyBook
from gefi_model.profiles.protocols.study import InstitutionView, StudyClaim


@pytest.mark.parametrize(
    ("limit", "wanted"),
    [
        ("250000.000000000001", "privacy_budget_exceeded"),
        ("250001", "institution_budget_exceeded"),
    ],
)
def test_decimal_authority_limits_hold_at_the_last_place(limit: str, wanted: str) -> None:
    edits: list[Edit] = [
        ("evidence.accounting.epsilon", "250000.000000000002"),
        ("authority.privacy_budget.epsilon", limit),
        *((f"terms.institutions.{n}.epsilon", limit) for n in range(3)),
    ]
    if wanted == "institution_budget_exceeded":
        edits.append(("terms.institutions.2.epsilon", "250000.000000000001"))
    decision = judged(made(*edits))
    assert wanted in codes(decision)
    assert StudyClaim.BOUND_RECORDED not in decision.supported_claims
    assert decision.release == "withheld"

    # Exact equality is allowed at both boundaries.
    equal = [(path, "250000.000000000002") for path, _ in edits]
    assert codes(judged(made(*equal))) == set()


@pytest.mark.parametrize(
    ("path", "wanted"),
    [
        ("evidence.accounting.exposures.0.noise_multiplier", "exposure_history_altered"),
        ("authority.privacy_budget.epsilon", "privacy_budget_raised"),
    ],
)
def test_a_later_round_cannot_reprice_the_journal(tmp_path: Path, path: str, wanted: str) -> None:
    book = StudyBook(tmp_path / "book.sqlite3", clock=lambda: NOW)
    first = run(book, made((path, "250000.000000000001")))
    second = run(
        book,
        made(
            *SECOND,
            (path, "250000.000000000002"),
            previous=first.evidence_commitment,
        ),
    )
    assert codes(first) == set()
    assert wanted in codes(second)
    assert StudyClaim.BOUND_RECORDED not in second.supported_claims


def test_wrong_owner_and_an_incomplete_cohort_cannot_be_explained_by_a_dropout() -> None:
    documents = made(
        ("evidence.contributions.0.institution", "@i1"),
        ("evidence.contributions.1", "@delete"),
    )
    row = documents.evidence.contributions[:1]
    refused("rows_out_of_scope", lambda: accept_rows(documents.authority, house(1), row))
    decision = judged(documents)
    assert {"institution_mismatch", "contribution_incomplete"} <= codes(decision)
    assert decision.strongest_claim is None
    assert decision.release == "withheld"
    assert all(member.participant not in decision.canonical().decode()
               for member in documents.authority.participants.members)  # fmt: skip


def test_one_institutions_regional_scope_cannot_cover_another() -> None:
    scoped: list[Edit] = [
        ("authority.study.data_scopes", ["synthetic-cash-eu"]),
        *((f"authority.consents.{n}.data_scopes", ["synthetic-cash-eu"]) for n in range(6)),
        *((f"terms.institutions.{n}.data_scopes", ["synthetic-cash-eu"]) for n in range(3)),
    ]
    allowed = made(*scoped)
    denied = made(*scoped, ("terms.institutions.1.data_scopes", ["synthetic-cash-us"]))
    assert codes(judged(allowed)) == set()
    result = judged(denied)
    assert "institution_purpose_refused" in codes(result)
    assert result.supported_claims == (StudyClaim.SIMULATION_RAN,)
    assert result.release == "withheld"

    def view(documents: Documents, institution: str) -> InstitutionView:
        return terms_view(documents.authority, documents.evidence, documents.terms, institution, key=KEY, now=NOW)

    assert view(allowed, house(0)) == view(denied, house(0))
    assert "institution_purpose_refused" in {item.code for item in view(denied, house(1)).unmet}


@pytest.mark.parametrize("response", ["{", "[]"])
def test_malformed_assurance_is_a_recorded_refusal(tmp_path: Path, response: str) -> None:
    book = StudyBook(tmp_path / "book.sqlite3", clock=lambda: NOW)
    documents = made(("exchange.response", response))
    decision = run(book, documents)
    assert "protocol_validation_failed" in codes(decision)
    assert (decision.release, decision.strongest_claim, decision.qualifies) == ("withheld", None, False)
    assert book.history().rounds() == []
    assert len(book.history().attempts()) == 1
    assert run(book, documents).release == "withheld"
    assert len(book.history().attempts()) == 1


def test_interrupted_publication_recovers_once_and_expires_at_the_first_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    end = "2026-12-26T12:20:00Z"
    documents = made(("authority.consents.0.expires_at", end))
    now = [NOW]
    path = tmp_path / "book.sqlite3"
    book = StudyBook(path, clock=lambda: now[0])
    assert book.note(documents.authority, documents.terms, KEY)
    checkpoint = book.head()
    add = book.add

    def interrupted(conn: sqlite3.Connection, body: dict[str, Any]) -> str:
        result = add(conn, body)
        if body["contract"] == ROUND:
            raise RuntimeError("interrupted before commit")
        return result

    monkeypatch.setattr(book, "add", interrupted)
    with pytest.raises(RuntimeError, match="interrupted before commit"):
        run(book, documents)

    resumed = StudyBook(path, clock=lambda: now[0], noted_head=checkpoint[1])
    assert resumed.head() == checkpoint
    with resumed.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM decided").fetchone()[0] == 0
    decision = run(resumed, documents)
    assert (decision.valid_until, decision.release) == (end, "withheld")
    assert run(resumed, documents) == decision
    assert len(resumed.history().rounds()) == 1
    now[0] = seconds(end)
    refused(
        "decision_expired",
        lambda: reproduce(decision, *documents.all, key=KEY, now=now[0], history=resumed.history()),
    )


def test_withdrawing_a_dropout_ends_replay_without_exposing_other_institutions(tmp_path: Path) -> None:
    initial, withdrawal = made(), made(GONE, LATER)
    book = StudyBook(tmp_path / "book.sqlite3", clock=lambda: NOW)
    decision = run(book, initial)
    assert book.note(withdrawal.authority, withdrawal.terms, KEY)
    reopened = StudyBook(book.path, clock=lambda: NOW, noted_head=book.head()[1])
    history = reopened.history()
    affected = history.affected(withdrawal.authority, KEY)
    assert (affected.contributed, affected.only_decide_again) == ((), (decision.round_id,))
    refused("decision_superseded", lambda: reproduce(decision, *initial.all, key=KEY, now=NOW, history=history))

    def own(documents: Documents) -> InstitutionView:
        return terms_view(documents.authority, documents.evidence, documents.terms, house(0), key=KEY, now=NOW)

    assert own(initial) == own(withdrawal)
