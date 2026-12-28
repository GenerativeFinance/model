"""Several rounds and studies of six institutions, one after the other. All is invented."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from isolation.test_assurance import GONE, Documents, codes, made
from isolation.test_assurance import _set as change
from isolation.test_study import FOLDER, KEY, NEVER, NOW, control, person, refused

from gefi_model.profiles.protocols.assess import decide, reproduce
from gefi_model.profiles.protocols.history import Affected, StudyBook
from gefi_model.profiles.protocols.study import StudyAuthority, StudyEvidence
from gefi_model.profiles.protocols.terms import AssuranceDecision, RoundRecord, StudyTerms

Json = dict[str, Any]
CASES: list[Json] = json.loads((FOLDER / "rounds-cases.v1.json").read_text())["cases"]


class Rounds:
    """Writes the documents of each step and decides it. What a step does not say is as it should be."""

    def __init__(self, path: Path) -> None:
        self.book = StudyBook(path, clock=lambda: NOW)
        self.spent: list[tuple[str, str]] = []
        self.decided: dict[tuple[str, int], str] = {}

    def documents(self, step: Json) -> Documents:
        study, number, left = step.get("study", "study-1"), step["round"], step.get("left", [])
        named = [f"{study}-round-{n}" for n in range(1, number + 1)]
        authority, evidence = (item.to_wire() for item in control.documents(size=12, institutions=6))
        gone, revision = {person(n) for n in left}, 4 + bool(left)
        authority["study"]["study_id"] = evidence["study_id"] = evidence["accounting"]["study_id"] = study
        for consent in authority["consents"]:
            consent |= {"study_id": study, "set_revision": revision}
        authority["withdrawals"] = [{"consent_id": f"consent-{n}", "at": "2026-12-26T08:45:00Z"} for n in left]
        members = [item for item in authority["participants"]["members"] if item["participant"] not in gone]
        authority["participants"] = {"revision": revision, "members": members}
        authority["rounds"] = [
            authority["rounds"][0]
            | {"round_id": name, "study_id": study, "set_revision": revision}
            | {"opened_at": f"2026-12-26T0{n}:00:00Z", "closed_at": f"2026-12-26T0{n}:30:00Z"}
            for n, name in enumerate(named, 1)
        ]
        here = {"round_id": named[-1], "set_revision": revision}
        out = {person(n) for n in step.get("out", [])}
        row = evidence["contributions"][0]
        evidence |= here | {
            "dropped": sorted(out),
            "contributions": [
                row | here | {"participant": item["participant"], "institution": item["institution"]}
                for item in members
                if item["participant"] not in out
            ],
        }
        releases = [*(item for item in self.spent if item != (study, named[-1])), (study, named[-1])]
        exposures = [
            {"exposure_id": f"release-{name}", "round_id": name, "noise_multiplier": "20"} for _, name in releases
        ]
        evidence["accounting"] |= here | {"epsilon": "2", "exposures": exposures}
        authority["privacy_budget"]["exposures_before"] = len(releases) - 1

        edits = [tuple(edit) for edit in step.get("set", [])]
        found = {"authority": authority, "evidence": evidence}
        for path, value in edits:
            if not path.startswith("terms."):
                change(found, path, value)
        one = StudyAuthority.model_validate_json(json.dumps(authority))
        two = StudyEvidence.model_validate_json(json.dumps(evidence))
        terms, before = control.terms_for(one), None
        for plan in terms["rounds"]:
            plan |= {"previous_round": before, "abandoned": plan["number"] in step.get("abandoned", [])}
            before = before if plan["abandoned"] else plan["round_id"]
        for path, value in edits:
            if path.startswith("terms."):
                change({"terms": terms}, path, value)
        last = max((n for s, n in self.decided if s == study and n < number), default=0)
        record = control.record_for(two, terms, self.decided.get((study, last)))
        return Documents(
            one,
            two,
            StudyTerms.model_validate_json(json.dumps(terms)),
            RoundRecord.model_validate_json(json.dumps(record)),
            control.exchange(len(two.contributions)),
        )

    def run(self, step: Json) -> tuple[AssuranceDecision, Documents]:
        documents = self.documents(step)
        decision = decide(self.book, *documents.all, key=KEY)
        name = (decision.study_id, decision.round_id)
        self.spent += [name] if name not in self.spent else []
        if decision.strongest_claim is not None:
            self.decided[decision.study_id, step["round"]] = decision.evidence_commitment
        return decision, documents


@pytest.fixture
def rounds(tmp_path: Path) -> Rounds:
    return Rounds(tmp_path / "book.sqlite3")


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_case(case: Json, rounds: Rounds) -> None:
    for step in case["steps"]:
        decision, documents = rounds.run(step)
        where = (step["round"], step.get("study"))
        assert codes(decision) == set(step["unmet"]), where
        assert decision.strongest_claim == step["strongest"], where
        assert set(decision.refused_claims) == set(step.get("refused", [] if step["strongest"] else ["simulation_ran"]))
        assert not set(decision.supported_claims) & NEVER
        assert (decision.release, decision.integration, decision.qualifies) == ("withheld", "mock", False)
        reproduce(decision, *documents.all, key=KEY, now=NOW, history=rounds.book.history())


def test_each_rule_across_rounds_has_a_case_and_ids_are_unique() -> None:
    assert len({case["id"] for case in CASES}) == len(CASES)
    named = {code for case in CASES for step in case["steps"] for code in step["unmet"]}
    assert named >= {
        "overlap_reveals_few", "exposure_history_incomplete", "exposure_history_altered", "privacy_budget_raised",
        "study_purpose_changed", "consent_version_reworded", "built_on_withdrawn",
    }  # fmt: skip


FIRST, BROKEN = {"round": 1, "out": [0]}, [["evidence.contributions.0.model_version_hash", "0" * 64]]


def test_a_withdrawal_names_the_refused_round_that_held_the_person(rounds: Rounds) -> None:
    first, _ = rounds.run(FIRST)
    rounds.run({"round": 2, "set": BROKEN})
    _, later = rounds.run({"round": 3, "left": [0], "abandoned": [2]})
    affected = rounds.book.history().affected(later.authority, KEY)
    assert affected == Affected((), (), (first.round_id, "study-1-round-3"), ("study-1-round-2",))


def test_a_list_of_rounds_that_could_miss_a_withdrawal_is_refused(rounds: Rounds) -> None:
    _, before = rounds.run({"round": 1})
    after = rounds.documents({"round": 2, "left": [0]})
    rounds.book.note(after.authority, after.terms, KEY)
    history = rounds.book.history()
    assert history.affected(after.authority, KEY).contributed == ("study-1-round-1",)
    refused("withdrawal_untraceable", lambda: history.affected(before.authority, KEY))
    removed = after.authority.model_copy(update={"consents": after.authority.consents[1:]})
    refused("withdrawal_untraceable", lambda: history.affected(removed, KEY))


def test_an_attempt_is_remembered_once_and_holds_no_reference(rounds: Rounds) -> None:
    broken = {"round": 1, "set": [*BROKEN, ["evidence.accounting", None]]}
    first, documents = rounds.run(broken)
    again, _ = rounds.run(broken)
    assert (codes(first), len(rounds.book.history().attempts())) == (codes(again), 1)
    raw = rounds.book.path.read_bytes().decode("latin1")
    assert not any(name in raw for name in (person(0), "consent-0", "cash-forecast", "synthetic"))
    for decision in (first, again):
        reproduce(decision, *documents.all, key=KEY, now=NOW, history=rounds.book.history())


def test_an_attempt_stops_when_the_book_moved(rounds: Rounds, monkeypatch: pytest.MonkeyPatch) -> None:
    other = StudyBook(rounds.book.path, clock=lambda: NOW)
    read = rounds.book.history

    def overtaken() -> Any:
        found = read()
        newer = made(GONE)
        other.note(newer.authority, newer.terms, KEY)
        return found

    monkeypatch.setattr(rounds.book, "history", overtaken)
    refused("decision_superseded", lambda: rounds.run({"round": 1, "set": BROKEN}))
    assert other.history().attempts() == []
