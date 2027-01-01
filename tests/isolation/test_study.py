"""Federated study decisions. Every participant, institution and round is invented."""

from __future__ import annotations

import copy
import importlib.util
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from gefi_model.cli import main
from gefi_model.contracts import parse_timestamp
from gefi_model.errors import GefiModelError
from gefi_model.plugins.isolation import PLUGIN
from gefi_model.profiles.protocols.eligibility import accept_rows, check, evaluate, institution_view, matrix
from gefi_model.profiles.protocols.review import table
from gefi_model.profiles.protocols.rounds import RoundBook
from gefi_model.profiles.protocols.study import (
    InstitutionView,
    StudyAuthority,
    StudyClaim,
    StudyDecision,
    StudyEvidence,
    reference,
)

Json = dict[str, Any]
FOLDER = Path(__file__).resolve().parents[2] / "cases" / "federation" / "studies"
_spec = importlib.util.spec_from_file_location("study_control", FOLDER / "make.py")
assert _spec is not None
assert _spec.loader is not None
control = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(control)
KEY: bytes = control.KEY
CASES: list[Json] = json.loads((FOLDER / "cases.v1.json").read_text())["cases"]
NOW = int(parse_timestamp("2026-12-26T12:00:00Z").timestamp())
NEVER = {
    StudyClaim.AGGREGATE_RELEASE,
    StudyClaim.SECURE_AGGREGATION,
    StudyClaim.DIFFERENTIAL_PRIVACY,
    StudyClaim.PRIVATE_FEDERATION,
    StudyClaim.PRODUCTION_READY,
}
UNUSED: dict[tuple[str, str], str] = {}


def refused(code: str, call: Callable[[], Any]) -> GefiModelError:
    with pytest.raises(GefiModelError) as caught:
        call()
    assert caught.value.code == code, caught.value
    return caught.value


def person(number: int) -> str:
    return reference(control.REFERENCE_KEY, control.STUDY, "participant", f"synthetic participant {number}")


def house(number: int) -> str:
    return reference(control.REFERENCE_KEY, control.STUDY, "institution", f"synthetic institution {number}")


def _value(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_value(item) for item in value]
    if isinstance(value, str) and re.fullmatch(r"@[pi]\d", value):
        return (person if value[1] == "p" else house)(int(value[2:]))
    return control.MODEL if value == "@model" else value


def edited(*edits: tuple[str, Any]) -> tuple[StudyAuthority, StudyEvidence]:
    found = dict(zip(("authority", "evidence"), (item.to_wire() for item in control.documents()), strict=True))
    for path, value in edits:
        *way, last = path.split(".")
        place: Any = found
        for step in way:
            place = place[int(step) if isinstance(place, list) else step]
        if last == "+":
            place.append(_value(value))
        elif value == "@delete":
            del place[int(last)]
        else:
            place[int(last) if isinstance(place, list) else last] = _value(value)
    return (
        StudyAuthority.model_validate_json(json.dumps(found["authority"])),
        StudyEvidence.model_validate_json(json.dumps(found["evidence"])),
    )


def decide(authority: StudyAuthority, evidence: StudyEvidence, **changes: Any) -> StudyDecision:
    settings: Json = {"key": KEY, "now": NOW, "used": UNUSED} | changes
    return evaluate(authority, evidence, **settings)


def codes(decision: StudyDecision | InstitutionView) -> set[str]:
    return {item.code for item in decision.unmet}


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_case(case: Json) -> None:
    decision = decide(*edited(*case["set"]))
    assert codes(decision) == {*case["unmet"], "assurance_unavailable"}
    assert decision.strongest_claim == case["strongest"]
    assert list(decision.refused_claims) == case.get("refused", ["simulation_ran"] if not case["strongest"] else [])
    assert not set(decision.supported_claims) & NEVER
    assert (decision.release, decision.integration, decision.qualifies) == ("withheld", "mock", False)


def test_the_cases_cover_every_condition_once_per_id() -> None:
    assert len({case["id"] for case in CASES}) == len(CASES)
    elsewhere = {"assurance_unavailable", "round_use_unknown", "round_reused"}
    assert {code for case in CASES for code in case["unmet"]} | elsewhere == set(matrix()["conditions"])


def test_the_matrix_denies_by_default() -> None:
    known, operations = matrix(), table()["operations"]
    groups = {group for group, _ in known["conditions"].values()}
    assert set(known["claims"]) == set(StudyClaim)
    assert {StudyClaim(name) for name, needs in known["claims"].items() if needs is None} == NEVER
    assert all(set(needs) <= groups for needs in known["claims"].values() if needs)
    assert known["commit"] == table()["commit"]
    for backend in known["backends"].values():
        assert set(backend["modes"]) <= set(operations[backend["row"]]["modes"]) & {"simulation"}


def test_the_control_files_are_what_the_script_writes() -> None:
    for name, document in zip(control.FILES, control.everything(), strict=True):
        assert json.loads((FOLDER / name).read_text()) == document.to_wire()


@pytest.mark.parametrize("case", CASES[:1] + CASES[20:40], ids=lambda case: case["id"])
def test_the_order_of_the_inputs_changes_nothing(case: Json) -> None:
    def backwards(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: backwards(item) for key, item in reversed(value.items())}
        return [backwards(item) for item in reversed(value)] if isinstance(value, list) else value

    first = edited(*case["set"])
    second = [type(item).model_validate_json(json.dumps(backwards(item.to_wire()))) for item in first]
    assert decide(*first) == decide(second[0], second[1])  # type: ignore[arg-type]


# Bound to the exact inputs


@pytest.mark.parametrize(
    "edit",
    [
        ("authority.participants.members.5", "@delete"),
        ("authority.participants.members.0.category", "retail"),
        ("authority.consents.0.expires_at", "2027-01-21T00:00:00Z"),
        ("authority.withdrawals.+", {"consent_id": "consent-5", "at": "2026-12-26T08:15:00Z"}),
        ("authority.policy.minimum_participants", 6),
        ("authority.study.purpose", "other"),
        ("evidence.contributions.0", "@delete"),
        ("evidence.claims", []),
        ("evidence.accounting.epsilon", "2.7"),
    ],
    ids=lambda edit: str(edit[0]),
)
def test_a_changed_input_ends_the_decision(edit: tuple[str, Any]) -> None:
    before = decide(*edited())
    check(before, *edited(), key=KEY, now=NOW + 60, used=UNUSED)
    refused("decision_superseded", lambda: check(before, *edited(edit), key=KEY, now=NOW + 60, used=UNUSED))


def test_a_decision_cannot_be_improved_and_ends() -> None:
    documents = edited(("evidence.accounting", None))
    decision = decide(*documents)
    better = decision.model_copy(update={"strongest_claim": StudyClaim.BOUND_RECORDED})
    refused("decision_altered", lambda: check(better, *documents, key=KEY, now=NOW, used=UNUSED))
    fewer = decision.model_copy(update={"unmet": decision.unmet[:1]})
    refused("decision_altered", lambda: check(fewer, *documents, key=KEY, now=NOW, used=UNUSED))
    assert decision.valid_until == "2026-12-26T21:00:00Z"
    end = int(parse_timestamp(decision.valid_until).timestamp())
    refused("decision_expired", lambda: check(decision, *documents, key=KEY, now=end, used=UNUSED))
    refused("decision_expired", lambda: check(decision, *documents, key=KEY, now=NOW - 1, used=UNUSED))
    refused("decision_superseded", lambda: check(decision, *documents, key=b"x" * 32, now=NOW, used=UNUSED))


def test_a_decision_ends_with_the_first_consent_of_the_set() -> None:
    decision = decide(*edited(("authority.consents.2.expires_at", "2026-12-26T13:00:00Z")))
    assert decision.valid_until == "2026-12-26T13:00:00Z"
    late = decide(*edited(("authority.consents.2.expires_at", "2026-12-26T11:00:00Z")))
    assert late.valid_until is None
    documents = edited(("authority.consents.2.expires_at", "2026-12-26T11:00:00Z"))
    refused("decision_expired", lambda: check(late, *documents, key=KEY, now=NOW, used=UNUSED))
    left = edited(
        ("authority.participants.members.5", "@delete"),
        ("authority.consents.5.expires_at", "2026-12-26T13:00:00Z"),
        ("evidence.dropped", []),
    )
    assert decide(*left).valid_until == "2026-12-26T21:00:00Z", "a former member's consent sets no end"


def test_a_study_from_dropout_to_a_new_round(tmp_path: Path) -> None:
    """End to end: a round with a dropout, a withdrawal, a repeat with old evidence, a new set, an unsupported claim."""
    clock = [NOW]
    book = RoundBook(tmp_path / "rounds.sqlite3", clock=lambda: clock[0])
    first = book.decide(*edited(), key=KEY)
    assert first.strongest_claim is StudyClaim.BOUND_RECORDED
    check(first, *edited(), key=KEY, now=NOW, used=book.used())

    withdrawal = ("authority.withdrawals.+", {"consent_id": "consent-1", "at": "2026-12-26T12:05:00Z"})
    clock[0] += 600
    refused("decision_superseded", lambda: check(first, *edited(withdrawal), key=KEY, now=clock[0], used=book.used()))
    assert book.decide(*edited(withdrawal), key=KEY).strongest_claim is None

    smaller = [
        withdrawal,
        ("authority.participants.members.1", "@delete"),
        ("authority.participants.revision", 5),
        *((f"authority.consents.{n}.set_revision", 5) for n in range(6)),
        ("evidence.contributions.1", "@delete"),
    ]
    still_old = book.decide(*edited(*smaller), key=KEY)
    assert {"round_reused", "set_revision_mismatch"} <= codes(still_old)

    new_round = [
        *smaller,
        ("authority.rounds.0.round_id", "round-8"),
        ("authority.rounds.0.set_revision", 5),
        ("authority.policy.maximum_institution_percent", 50),
        ("authority.privacy_budget.exposures_before", 2),
        ("evidence.round_id", "round-8"),
        ("evidence.set_revision", 5),
        *((f"evidence.contributions.{n}.round_id", "round-8") for n in range(4)),
        *((f"evidence.contributions.{n}.set_revision", 5) for n in range(4)),
        ("evidence.accounting.round_id", "round-8"),
        ("evidence.accounting.set_revision", 5),
        ("evidence.accounting.exposures.+", {"exposure_id": "r3", "round_id": "round-8", "noise_multiplier": "6"}),
        ("evidence.accounting.epsilon", "2.9"),
        ("evidence.claims", ["private_federation"]),
    ]
    again = book.decide(*edited(*new_round), key=KEY)
    assert codes(again) == {"assurance_unavailable"}
    assert (again.strongest_claim, again.refused_claims) == ("conditional_bound_recorded", ("private_federation",))
    assert len(book.used()) == 2


# One round, one result


def test_a_round_is_decided_once_also_after_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "rounds.sqlite3"
    first = RoundBook(path, clock=lambda: NOW).decide(*edited(), key=KEY)
    other = edited(("evidence.accounting", None))
    later = RoundBook(path, clock=lambda: NOW).decide(*other, key=KEY)
    assert "round_reused" in codes(later)
    assert later.strongest_claim is None
    assert RoundBook(path, clock=lambda: NOW).decide(*edited(), key=KEY) == first
    assert RoundBook(path, clock=lambda: NOW).head()[0] == 1


def test_evidence_that_does_not_fit_leaves_the_round_free(tmp_path: Path) -> None:
    book = RoundBook(tmp_path / "rounds.sqlite3", clock=lambda: NOW)
    book.decide(*edited(("evidence.contributions.0.round_id", "round-6")), key=KEY)
    assert book.used() == {}
    assert book.decide(*edited(), key=KEY).strongest_claim is not None


def test_two_processes_cannot_both_decide(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "rounds.sqlite3"
    slow, fast = RoundBook(path, clock=lambda: NOW), RoundBook(path, clock=lambda: NOW)
    read = slow.used

    def overtaken(noted_head: str | None = None) -> Any:
        found = read(noted_head)
        fast.decide(*edited(("evidence.accounting", None)), key=KEY)
        return found

    monkeypatch.setattr(slow, "used", overtaken)
    refused("decision_superseded", lambda: slow.decide(*edited(), key=KEY))
    assert fast.head()[0] == 1


def test_a_cut_book_is_found_with_a_noted_head(tmp_path: Path) -> None:
    path = tmp_path / "rounds.sqlite3"
    book = RoundBook(path, clock=lambda: NOW)
    empty = path.read_bytes()
    book.decide(*edited(), key=KEY)
    noted = book.head()[1]
    path.write_bytes(empty)
    refused("head_missing", lambda: book.decide(*edited(), key=KEY, noted_head=noted))


def test_replay_cannot_duplicate_a_round_after_index_damage(tmp_path: Path) -> None:
    book = RoundBook(tmp_path / "rounds.sqlite3", clock=lambda: NOW)
    assert book.decide(*edited(), key=KEY).strongest_claim is not None
    head = book.head()
    with book.write() as conn:
        conn.execute("DELETE FROM used")

    refused("chain_broken", lambda: book.decide(*edited(), key=KEY, noted_head=head[1]))
    assert book.head() == head


def test_without_a_book_the_answer_says_so() -> None:
    assert "round_use_unknown" in codes(decide(*edited(), used=None))


# Nothing about participants leaves


def test_outputs_hold_no_reference_and_no_count(tmp_path: Path) -> None:
    for case in CASES:
        documents = edited(*case["set"])
        for output in (decide(*documents), RoundBook(tmp_path / case["id"], clock=lambda: NOW)):
            text = (
                output.model_dump_json()
                if isinstance(output, StudyDecision)
                else output.path.read_bytes().decode("latin1")
            )
            assert not re.search(r"\b[pi]_[0-9a-f]{8}|consent-\d", text), case["id"]
    book = RoundBook(tmp_path / "book", clock=lambda: NOW)
    book.decide(*edited(), key=KEY)
    assert not re.search(rb"[pi]_[0-9a-f]{8}|consent-\d", book.path.read_bytes())
    fields = set(StudyDecision.model_fields)
    assert not {name for name in fields if "count" in name or "participant" in name or "institution" in name}


def test_a_commitment_cannot_be_found_by_trying(tmp_path: Path) -> None:
    decision, other = decide(*edited()), decide(*edited(), key=b"another key, also of thirty-two bytes")
    assert decision.authority_commitment != other.authority_commitment
    assert decision.authority_commitment != edited()[0].digest()
    refused("study_key_unusable", lambda: decide(*edited(), key=b"short"))
    with pytest.raises(ValueError, match="32"):
        reference(b"short", "s", "participant", "x")


def test_references_differ_between_studies_and_kinds_and_have_no_seams() -> None:
    made = {
        reference(KEY, "study-1", "participant", "x")[2:],
        reference(KEY, "study-2", "participant", "x")[2:],
        reference(KEY, "study-1", "institution", "x")[2:],
        reference(KEY, "study-1x", "participant", "")[2:],
    }
    assert len(made) == 4


@pytest.mark.parametrize(
    "edit",
    [
        ("authority.participants.members.0.participant", "Jane Example"),
        ("authority.participants.members.0.institution", "bank@example.invalid"),
        ("authority.origin", "captured"),
        ("evidence.origin", "captured"),
        ("evidence.release", "approved"),
        ("evidence.contributions.0.update", [1, 2]),
        ("authority.policy.minimum_contributors", 2),
        ("authority.policy.minimum_institutions", 2),
        ("authority.expires_at", "2026-12-27T09:00:01Z"),
        ("authority.expires_at", "2026-12-26T09:00:00Z"),
        ("authority.participants.members.1.participant", "@p0"),
        ("authority.consents.1.participant", "@p0"),
        ("authority.consents.1.consent_id", "consent-0"),
        ("evidence.contributions.1.participant", "@p0"),
        ("evidence.accounting.exposures.1.exposure_id", "release-1"),
        ("evidence.dropped", ["@p5", "@p5"]),
    ],
    ids=lambda edit: f"{edit[0]}",
)
def test_a_document_that_could_name_somebody_or_is_ambiguous_is_refused(edit: tuple[str, Any]) -> None:
    with pytest.raises(ValueError, match="validation error"):
        edited(edit)


# Institutions do not see each other

OTHERS = [
    ("authority.participants.members.1.category", "retail"),
    ("authority.participants.members.4", "@delete"),
    ("authority.consents.1", "@delete"),
    ("authority.consents.2.attestation", None),
    ("authority.withdrawals.+", {"consent_id": "consent-4", "at": "2026-12-26T08:15:00Z"}),
    ("authority.withdrawals.+", {"consent_id": "consent-99", "at": "2026-12-26T08:15:00Z"}),
    ("evidence.contributions.1", "@delete"),
    ("evidence.contributions.2.institution", "@i1"),
    ("evidence.dropped", []),
    ("evidence.accounting", None),
    ("evidence.claims", ["private_federation"]),
]


@pytest.mark.parametrize("edit", OTHERS, ids=lambda edit: f"{edit[0]}")
def test_a_view_does_not_change_with_somebody_elses_data(edit: tuple[str, Any]) -> None:
    mine = institution_view(*edited(), house(0), key=KEY, now=NOW)
    assert mine.unmet == ()
    assert (mine.own_participants, mine.own_contributions) == (2, 2)
    assert institution_view(*edited(edit), house(0), key=KEY, now=NOW) == mine
    assert decide(*edited(edit)) != decide(*edited())


@pytest.mark.parametrize(
    ("edit", "code"),
    [
        (("authority.consents.0", "@delete"), "consent_missing"),
        (("authority.withdrawals.+", {"consent_id": "consent-0", "at": "2026-12-26T08:15:00Z"}), "consent_withdrawn"),
        (("evidence.contributions.0", "@delete"), "contribution_incomplete"),
        (("evidence.contributions.0.institution", "@i1"), "contribution_incomplete"),
        (("evidence.contributions.1.institution", "@i0"), "participant_out_of_scope"),
    ],
    ids=lambda value: value if isinstance(value, str) else str(value[0]),
)
def test_a_view_shows_ones_own_conditions(edit: tuple[str, Any], code: str) -> None:
    assert code in codes(institution_view(*edited(edit), house(0), key=KEY, now=NOW))


def test_a_foreign_participant_looks_like_an_invented_one() -> None:
    authority, evidence = edited()
    own, foreign = evidence.contributions[0], evidence.contributions[1]
    assert accept_rows(authority, house(0), [own]) == (own,)
    invented = own.model_copy(update={"participant": person(9)})
    mislabelled = own.model_copy(update={"institution": house(1)})
    taken = own.model_copy(update={"participant": foreign.participant})
    said = {
        str(refused("rows_out_of_scope", lambda row=row: accept_rows(authority, house(0), [own, row])))  # type: ignore[misc]
        for row in (invented, taken, foreign, mislabelled)
    }
    assert len(said) == 1
    refused("rows_out_of_scope", lambda: accept_rows(authority, house(9), []))


def test_an_unknown_institution_learns_nothing() -> None:
    with_rows = edited(("evidence.contributions.0.institution", "@i9"))
    one = refused("institution_unknown", lambda: institution_view(*edited(), house(9), key=KEY, now=NOW))
    two = refused("institution_unknown", lambda: institution_view(*with_rows, house(9), key=KEY, now=NOW))
    assert one.to_json() == two.to_json()


# Command and cost


def test_the_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    key, broken = tmp_path / "key", tmp_path / "broken.json"
    key.write_bytes(KEY)
    files = [str(FOLDER / "authority.json"), str(FOLDER / "evidence.json")]
    rest = ["--key-file", str(key), "--at", "2026-12-26T12:00:00Z"]
    assert main(["study-review", *files, *rest]) == 0
    assert json.loads(capsys.readouterr().out)["release"] == "withheld"
    assert main(["study-review", *files, *rest, "--book", str(tmp_path / "book")]) == 0
    assert "round_use_unknown" not in capsys.readouterr().out
    assert main(["study-review", *files, *rest, "--institution", house(1)]) == 0
    assert person(1) not in capsys.readouterr().out
    wire = copy.deepcopy(edited()[1].to_wire())
    wire["claims"] = ["differential_privacy"]
    broken.write_text(json.dumps(wire))
    assert main(["study-review", files[0], str(broken), *rest]) == 1
    capsys.readouterr()
    wire["contributions"][0]["participant"] = "Jane Example"
    broken.write_text(json.dumps(wire))
    assert main(["study-review", files[0], str(broken), *rest]) != 0
    said = capsys.readouterr()
    assert "study_document_invalid" in said.err + said.out
    assert "Jane" not in said.err + said.out


def test_the_contracts_are_published() -> None:
    assert {StudyAuthority, StudyEvidence, StudyDecision, InstitutionView} <= set(PLUGIN.contracts)
