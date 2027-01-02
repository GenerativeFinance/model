"""Blinded tasks. The protected set here is invented inside the test, and its folder is no git checkout."""

from __future__ import annotations

import json
from collections.abc import Callable
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from gefi_model.cli import main
from gefi_model.evaluation import custody
from gefi_model.evaluation.canonical import EvalError, digest, load
from gefi_model.evaluation.plan import ROOT, load_plan

Json = dict[str, Any]
PLAN = load_plan()["slots"]
SLOTS = [s["slot_id"] for s in PLAN if s["split"] == "protected"]
PUBLIC = [s for s in PLAN if s["split"] == "development"]
BOOK = load(ROOT / "eval" / "practice" / "tasks.v2.json")
TASKS: list[Json] = BOOK["tasks"]
KEY = b"k" * 32
SUBJECT: Json = {"digest": "a" * 64, "owner": "owner", "integration": "integrated", "exposed_to_fix": False}


def invented() -> list[Json]:
    """One stand-in for each protected slot, so that the shape of a full set can be tested."""
    return [
        {
            **TASKS[0],
            "slot_id": name,
            "lineage": f"test:{name}",
            "failure_family": f"test-{name}",
            "cutoff": "2026-12-30T00:00:00Z",
            "prompt": f"Which number belongs to {name}?",
            "form": {"type": "text"},
            "answer": {"type": "text", "value": f"secret-{i}"},
        }
        for i, name in enumerate(SLOTS)
    ]


HELD = invented()
SEALED = custody.seal(HELD, KEY, set_id="test-set", kind="protected", slots=SLOTS)
RIGHT = {t["slot_id"]: t["answer"] for t in HELD}


def refused(code: str, action: Callable[[], Any]) -> None:
    with pytest.raises(EvalError) as error:
        action()
    assert error.value.code == code


def scored(answers: Json, subject: Json | None = None, **more: Any) -> Json:
    bound = custody.bind(SEALED, {**SUBJECT, **(subject or {})}, answers)
    return custody.score(SEALED, HELD, KEY, bound, **{"custodian": "keeper", **more})


def test_the_practice_set_says_what_it_is_and_fills_no_protected_slot() -> None:
    assert BOOK["kind"] == "practice"
    assert "may never fill a protected slot" in BOOK["disclosure"]
    assert set(BOOK["reasons"]) == {t["slot_id"] for t in TASKS}
    assert not set(BOOK["reasons"]) & set(SLOTS)
    assert {t["family"] for t in TASKS} == {s["family"] for s in PLAN}
    out = custody.practice(SLOTS, PUBLIC)
    assert (out["state"], out["exposure"], out["sealed"]["blinded"]) == ("passed", [], False)
    # Not even a perfect practice result is free of blockers.
    perfect = out["results"]["knows_every_answer"]
    assert (perfect["accepted"], perfect["qualified"]) == (len(TASKS), False)
    assert "practice_set" in perfect["blockers"]
    assert out == custody.practice(SLOTS, PUBLIC)
    stolen = [{**TASKS[0], "slot_id": SLOTS[0]}]
    refused(
        "practice_in_protected_slot",
        lambda: custody.seal(stolen, custody.PRACTICE_KEY, set_id="x", kind="practice", slots=SLOTS),
    )


def test_the_plan_still_has_no_protected_task() -> None:
    assert len(SLOTS) == 24
    assert {s["blocker"] for s in PLAN if s["split"] == "protected"} == {"protected_tasks_not_written"}


def test_the_numbers_of_the_practice_answers_are_right() -> None:
    answers = {t["slot_id"]: t["answer"] for t in TASKS}
    month = next(m for m in range(1, 99) if 100_000 - 30_000 * m < 0)
    assert answers["practice-num-1"] == {"type": "integer", "value": month}
    assert answers["practice-num-3"]["minor"] == str(2 * 30_000)
    assert Fraction(answers["practice-num-4"]["value"]) == Fraction(1, 8)
    with pytest.raises(IndexError):
        [4][len([4])]


def test_the_public_half_shows_no_task_and_no_answer() -> None:
    text = json.dumps(SEALED)
    assert not any(t["answer"]["value"] in text or t["prompt"] in text or t["lineage"] in text for t in HELD)
    result = scored({**RIGHT, SLOTS[3]: {"type": "text", "value": "wrong"}})
    assert (result["accepted"], result["outcomes"]["wrong"], result["by_task"]) == (23, 1, None)
    assert SLOTS[3] not in json.dumps(result)
    assert "secret-" not in json.dumps(result)


@pytest.mark.parametrize("change", [{"kind": "practice"}, {"blinded": False}, {"undecidable": 99}])
def test_opening_rechecks_sealed_disclosure_metadata(change: Json) -> None:
    body = {k: v for k, v in SEALED.items() if k != "digest"} | change
    changed = {**body, "digest": digest(body)}
    code = "custody_key_mismatch" if "kind" in change else "sealed_set_differs"
    refused(code, lambda: custody.verify(changed, HELD, KEY))


def test_protected_cutoffs_follow_every_development_cutoff() -> None:
    boundary = max(slot["cutoff"] for slot in PUBLIC)
    cases = [{**HELD[0], "cutoff": boundary}, *HELD[1:]]
    found = custody.exposure(cases, PUBLIC, chronological=True)
    assert found == [{"slot_id": SLOTS[0], "code": "cutoff_overlaps_development"}]


@pytest.mark.parametrize("field", sorted(custody.TASK - {"slot_id"}))
def test_every_part_of_a_task_is_bound(field: str) -> None:
    changed = deepcopy(HELD)
    changed[5][field] = {"form": {"type": "json"}, "answer": {"type": "text", "value": "x"}}.get(field, "other")
    refused("sealed_set_differs", lambda: custody.verify(SEALED, changed, KEY))


def test_a_set_has_to_be_whole_unaltered_and_opened_with_its_key() -> None:
    custody.verify(SEALED, list(reversed(HELD)), KEY)
    refused("sealed_set_differs", lambda: custody.verify(SEALED, HELD, b"o" * 32))
    refused("sealed_set_differs", lambda: custody.verify(SEALED, HELD[:-1], KEY))
    refused("sealed_set_altered", lambda: custody.verify({**SEALED, "blinded": False}, HELD, KEY))

    def seal(tasks: list[Json], key: bytes = KEY, kind: str = "protected") -> Json:
        return custody.seal(tasks, key, set_id="x", kind=kind, slots=SLOTS)

    refused("protected_set_incomplete", lambda: seal(HELD[:-1]))
    refused("slot_duplicate", lambda: seal([*HELD, HELD[0]]))
    refused("task_fields", lambda: seal([{**HELD[0], "note": "x"}, *HELD[1:]]))
    refused("custody_key_mismatch", lambda: seal(HELD, custody.PRACTICE_KEY))
    refused("custody_key_mismatch", lambda: seal(TASKS, KEY, "practice"))
    refused("custody_key_too_short", lambda: seal(HELD, b"short"))
    refused("set_kind", lambda: seal(HELD, KEY, "real"))


def test_a_clean_run_still_has_no_threshold_and_does_not_qualify() -> None:
    result = scored(RIGHT)
    assert (result["accepted"], result["blockers"]) == (24, [])
    assert (result["threshold"], result["qualified"]) == ("not_approved", False)


@pytest.mark.parametrize(
    ("blocker", "subject", "more"),
    [
        ("mock_run", {"integration": "mock"}, {}),
        ("exposed_to_fix", {"exposed_to_fix": True}, {}),
        ("exposed_to_fix", {"exposed_to_fix": None}, {}),
        ("set_used_before", {}, {"used": ["b" * 64]}),
        ("custodian_owns_the_subject", {}, {"custodian": "OWNER"}),
    ],
)
def test_what_stops_a_result(blocker: str, subject: Json, more: Json) -> None:
    assert scored(RIGHT, subject, **more)["blockers"] == [blocker]


def test_missing_answers_stay_in_the_count() -> None:
    result = scored({SLOTS[0]: RIGHT[SLOTS[0]]})
    assert (result["tasks"], result["accepted"], result["outcomes"]["missing"]) == (24, 1, 23)
    assert result["blockers"] == ["incomplete"]


def test_answers_are_bound_to_one_set_and_cannot_change() -> None:
    bound = custody.bind(SEALED, SUBJECT, RIGHT)

    def score(change: Json) -> Json:
        body = {**{k: v for k, v in bound.items() if k != "digest"}, **change}
        return custody.score(SEALED, HELD, KEY, {**body, "digest": digest(body)}, custodian="keeper")

    refused(
        "submission_altered",
        lambda: custody.score(SEALED, HELD, KEY, {**bound, "answers": {}}, custodian="keeper"),
    )
    refused("submission_for_another_set", lambda: score({"set": "0" * 64}))
    refused("submission_slot_unknown", lambda: score({"answers": {"practice-nav-1": "5"}}))
    refused("subject_fields", lambda: custody.bind(SEALED, {"digest": "a"}, RIGHT))


def test_exposed_tasks_are_found_without_showing_them() -> None:
    tasks = deepcopy(HELD)
    tasks[0]["lineage"] = PUBLIC[0]["lineage"]
    tasks[1]["failure_family"] = PUBLIC[0]["failure_family"]
    tasks[2]["prompt"] = tasks[3]["prompt"]
    tasks[4]["answer"] = {"type": "text", "value": "the retry loop never waits"}
    tasks[4]["prompt"] = "Is it true that the retry loop never waits here?"
    known = custody.exposure(tasks, PUBLIC, texts=["Notes. " + tasks[5]["prompt"]])
    assert [(f["slot_id"], f["code"]) for f in known] == [
        (SLOTS[0], "lineage_is_public"),
        (SLOTS[1], "failure_family_is_public"),
        (SLOTS[3], "question_twice"),
        (SLOTS[4], "answer_in_question"),
        (SLOTS[5], "question_is_public"),
    ]
    assert "retry" not in json.dumps(known)
    assert custody.exposure(HELD, PUBLIC) == []


def test_the_commands_of_the_custodian(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    files = {"tasks": tmp_path / "tasks.json", "key": tmp_path / "custody.key"}
    files["tasks"].write_text(json.dumps({"set_id": "test-set", "tasks": HELD}))
    files["key"].write_bytes(KEY)
    named = ["--tasks", str(files["tasks"]), "--key", str(files["key"])]
    main(["eval", "custody", "seal", *named])
    sealed = capsys.readouterr().out
    assert json.loads(sealed) == SEALED
    assert main(["eval", "custody", "exposure", *named]) == 0
    capsys.readouterr()
    for name, body in (("sealed", SEALED), ("bound", custody.bind(SEALED, SUBJECT, RIGHT))):
        (tmp_path / name).write_text(json.dumps(body))
        named += [f"--{name}", str(tmp_path / name)]
    options = [*named, "--custodian", "keeper", "--sealed-digest"]
    assert main(["eval", "custody", "score", *options, "0" * 64]) != 0
    assert "custody_set_not_preregistered" in "".join(capsys.readouterr())
    main(["eval", "custody", "score", *options, SEALED["digest"]])
    assert json.loads(capsys.readouterr().out)["accepted"] == 24
    main(["eval", "custody", "score", *named])
    assert "argument_missing" in "".join(capsys.readouterr())


def test_protected_files_are_refused_inside_a_checkout(tmp_path: Path) -> None:
    assert custody.private_file(tmp_path / "tasks.json") == (tmp_path / "tasks.json").resolve()
    refused("custody_inside_repository", lambda: custody.private_file(ROOT / "eval" / "tasks.json"))
    (tmp_path / ".git").write_text("gitdir: elsewhere")  # a linked worktree has a file here
    (tmp_path / "deep").mkdir()
    refused("custody_inside_repository", lambda: custody.private_file(tmp_path / "deep" / "tasks.json"))


def test_records_of_the_first_version_are_named_and_never_read_as_typed() -> None:
    bound = custody.bind(SEALED, SUBJECT, RIGHT)
    result = scored(RIGHT)
    assert {custody.standing(r) for r in (SEALED, bound, result)} == {"current"}
    old = {k: v for k, v in SEALED.items() if k != "digest"} | {"schema": "gefi.model.sealed-set.v1"}
    old = {**old, "digest": digest(old)}
    assert custody.standing(old) == custody.standing({"schema": "gefi.model.blinded-result.v1"}) == "legacy"
    refused("custody_record_legacy", lambda: custody.verify(old, HELD, KEY))
    refused("custody_record_legacy", lambda: custody.bind(old, SUBJECT, RIGHT))
    refused("custody_record_unknown", lambda: custody.standing({"schema": "gefi.model.sealed-set.v9"}))
    body = {k: v for k, v in bound.items() if k != "digest"} | {"rule": "another"}
    other = {**body, "digest": digest(body)}
    refused("submission_for_another_rule", lambda: custody.score(SEALED, HELD, KEY, other, custodian="keeper"))


def test_a_protected_result_groups_the_ways_to_be_wrong() -> None:
    money = {"type": "amount", "currency": "EUR", "minor_digits": 2, "period": None}
    tasks = [{**t, "form": money, "answer": {**money, "minor": "100"}} for t in HELD]
    sealed = custody.seal(tasks, KEY, set_id="money", kind="protected", slots=SLOTS)
    answers: Json = {t["slot_id"]: t["answer"] for t in tasks}
    answers[SLOTS[0]] = {**answers[SLOTS[0]], "currency": "USD"}
    answers[SLOTS[1]] = {**answers[SLOTS[1]], "minor": 100}
    answers[SLOTS[2]] = 1.5
    answers[SLOTS[3]] = {"type": "abstain"}
    result = custody.score(sealed, tasks, KEY, custody.bind(sealed, SUBJECT, answers), custodian="keeper")
    assert result["outcomes"] == {
        "right": 20,
        "wrong": 1,
        "invalid_type": 2,
        "missing": 0,
        "abstained_rightly": 0,
        "abstained_wrongly": 1,
        "answered_the_undecidable": 0,
    }
    assert "currency" not in json.dumps(result)
