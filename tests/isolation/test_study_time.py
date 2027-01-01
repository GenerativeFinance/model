"""A study that ended stays ended: a clock that goes back, a restart or a refusal without an entry changes nothing.

All studies are invented. integration: mock
"""

from __future__ import annotations

import json
import multiprocessing
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from isolation.test_federation_rounds import BROKEN, Rounds
from isolation.test_study import KEY, NOW, edited

from gefi_model.cli import main
from gefi_model.profiles.protocols import study_cli
from gefi_model.profiles.protocols.assess import decide, reproduce
from gefi_model.profiles.protocols.book import TIME, TimedBook
from gefi_model.profiles.protocols.eligibility import StudyRefused
from gefi_model.profiles.protocols.history import StudyBook
from gefi_model.profiles.protocols.rounds import RoundBook

LATE = NOW + 400 * 86_400
BOOKS = [StudyBook, RoundBook]


class Desk:
    """Decides one round with one kind of book. Each time a new object opens the file, as after a restart."""

    def __init__(self, folder: Path, kind: type[TimedBook]) -> None:
        self.kind, self.path = kind, folder / "book.sqlite3"
        self.rounds = Rounds(folder / "documents.sqlite3")
        self.documents = self.rounds.documents({"round": 1})

    def book(self, at: int) -> Any:
        return self.kind(self.path, clock=lambda: at)

    def ask(self, at: int) -> Any:
        if self.kind is RoundBook:
            return self.book(at).decide(*edited(), key=KEY)
        return decide(self.book(at), *self.documents.all, key=KEY)

    def times(self) -> list[str]:
        return [item["at"] for item in self.book(NOW).entries() if item["contract"] == TIME]


@pytest.fixture(params=BOOKS)
def desk(tmp_path: Path, request: pytest.FixtureRequest) -> Desk:
    return Desk(tmp_path, request.param)


def test_what_ended_does_not_begin_again(desk: Desk) -> None:
    late = desk.ask(LATE)
    assert (late.strongest_claim, late.valid_until) == (None, None)
    for at in (NOW, NOW - 86_400, LATE - 1):
        again = desk.ask(at)
        assert (again.strongest_claim, again.unmet, again.evaluated_at) == (None, late.unmet, late.evaluated_at)


def test_a_round_that_was_supported_ends_for_good(desk: Desk) -> None:
    """A refusal of a round that is in the book already makes no entry of its own. Its time stays all the same."""
    assert desk.ask(NOW).strongest_claim is not None
    assert desk.ask(LATE).strongest_claim is None
    assert len(desk.times()) == 1
    assert desk.ask(NOW).strongest_claim is None


@pytest.mark.parametrize("replay", [False, True])
def test_expiry_between_evaluation_and_commit_survives_restart(
    desk: Desk, replay: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    if replay:
        assert desk.ask(NOW).strongest_claim is not None
    at = NOW
    book = desk.kind(desk.path, clock=lambda: at)
    read_time = book.now

    def time_before_commit() -> int:
        nonlocal at
        started = read_time()
        at = LATE
        return started

    monkeypatch.setattr(book, "now", time_before_commit)

    def review() -> None:
        if isinstance(book, RoundBook):
            book.decide(*edited(), key=KEY)
        else:
            assert isinstance(book, StudyBook)
            decide(book, *desk.documents.all, key=KEY)

    with pytest.raises(StudyRefused) as caught:
        review()
    assert caught.value.code == "decision_expired"
    assert len(desk.times()) == 1
    if isinstance(book, RoundBook):
        assert len(book.used()) == int(replay)
    else:
        assert isinstance(book, StudyBook)
        assert len(book.history().rounds()) == int(replay)
    after_restart = desk.ask(NOW)
    assert (after_restart.strongest_claim, after_restart.release) == (None, "withheld")


def test_a_book_does_not_grow_with_every_question(desk: Desk) -> None:
    for at in (NOW, NOW + 1, NOW + 2):
        assert desk.ask(at).strongest_claim is not None
    before = desk.book(NOW).head()
    assert desk.times() == []
    for at in (LATE, LATE + 1, LATE + 2, NOW):
        desk.ask(at)
    assert desk.book(NOW).head()[0] == before[0] + 1
    assert len(desk.times()) == 1


def test_a_round_that_was_never_fit_takes_no_new_time(tmp_path: Path) -> None:
    desk = Desk(tmp_path, StudyBook)
    desk.documents = desk.rounds.documents({"round": 1, "set": BROKEN})
    desk.ask(NOW)
    head = desk.book(NOW).head()
    desk.ask(NOW + 60)  # Refused for the same reasons as before, so its time says nothing.
    assert desk.book(NOW).head() == head


def test_an_earlier_decision_can_still_be_made_again(tmp_path: Path) -> None:
    desk = Desk(tmp_path, StudyBook)
    first, late = desk.ask(NOW), desk.ask(LATE)
    history = desk.book(NOW).history()
    reproduce(first, *desk.documents.all, key=KEY, now=NOW, history=history)
    assert late.reproduction.history_head is not None
    assert history.rounds("study-1")[0]["evidence"] == first.evidence_commitment


def test_a_record_is_measured_with_the_time_of_the_book(tmp_path: Path) -> None:
    """The record of the authority is older than the newest entry and younger than the clock says."""
    desk = Desk(tmp_path, StudyBook)
    authority, _, terms, *_ = desk.documents.all
    assert not desk.book(NOW - 86_400).note(authority, terms, KEY)
    desk.book(NOW).decided(lambda at: at, NOW)
    assert desk.book(NOW - 86_400).note(authority, terms, KEY)


def test_a_new_round_is_entered_with_the_time_of_the_book(desk: Desk) -> None:
    desk.ask(NOW)
    second = desk.rounds.documents({"round": 2})
    if desk.kind is RoundBook:
        desk.book(NOW - 60).decide(second.authority, second.evidence, key=KEY)
    else:
        decide(desk.book(NOW - 60), *second.all, key=KEY)
    entries = desk.book(NOW).entries()
    assert len(entries) > 1
    assert {item["at"] for item in entries} == {entries[0]["at"]}


def test_of_two_that_note_the_same_time_only_one_writes(desk: Desk) -> None:
    book, other = desk.book(NOW), desk.book(NOW)
    book.decided(lambda _: 0, NOW)

    def answer(at: int) -> int:
        other.decided(lambda moment: moment, LATE)  # It is faster.
        return at

    book.decided(answer, LATE)
    assert len(desk.times()) == 2


def _ask(kind: type[TimedBook], folder: Path, at: int, gate: Any, answers: Any) -> None:
    desk = Desk(folder / str(at), kind)
    desk.path = folder / "book.sqlite3"
    gate.wait(20)
    try:
        answers.put((at, desk.ask(at).strongest_claim))
    except Exception as error:  # noqa: BLE001 - the other one was faster
        answers.put((at, getattr(error, "code", repr(error))))


@pytest.mark.parametrize("kind", BOOKS)
def test_processes_that_disagree_about_the_time_end_with_the_latest(tmp_path: Path, kind: type[TimedBook]) -> None:
    context = multiprocessing.get_context("fork")
    gate, answers = context.Barrier(4), context.Queue()
    clocks = (NOW, NOW + 1, LATE, LATE + 1)
    for at in clocks:
        (tmp_path / str(at)).mkdir(mode=0o700)
    kind(tmp_path / "book.sqlite3", clock=lambda: NOW)
    workers = [context.Process(target=_ask, args=(kind, tmp_path, at, gate, answers)) for at in clocks]
    for worker in workers:
        worker.start()
    found = dict(answers.get(timeout=30) for _ in workers)
    for worker in workers:
        worker.join(30)
    assert {found[LATE], found[LATE + 1]} <= {None, "decision_superseded"}
    desk = Desk(tmp_path, kind)
    desk.ask(LATE)  # If both were superseded, nobody has answered at that time yet.
    assert desk.ask(NOW).strongest_claim is None
    assert len(desk.times()) <= 2


def test_the_command_keeps_to_the_time_of_the_book(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(tmp_path, StudyBook)
    words = []
    for name, document in zip(
        ("authority", "evidence", "terms", "record", "exchange"), desk.documents.all, strict=True
    ):
        path = tmp_path / f"{name}.json"
        assert document is not None
        path.write_text(document.model_dump_json())
        words += [f"--{name}", str(path)] if name not in ("authority", "evidence") else [str(path)]
    (tmp_path / "key").write_bytes(KEY)

    def ask(at: str) -> Any:
        main(["study-review", *words, "--key-file", str(tmp_path / "key"), "--book", str(desk.path), "--at", at])
        return json.loads(capsys.readouterr().out)

    first = ask("2026-12-26T12:00:00Z")
    assert first["strongest_claim"] is not None
    (tmp_path / "first.json").write_text(json.dumps(first))
    again = [*words, "--key-file", str(tmp_path / "key"), "--reproduce", str(tmp_path / "first.json")]
    again += ["--book", str(desk.path), "--at", "2026-12-26T12:00:00Z"]
    assert main(["study-review", *again]) == 0
    capsys.readouterr()
    before = desk.path.read_bytes()

    def concurrent_expiry(*args: Any, **kwargs: Any) -> None:
        reproduce(*args, **kwargs)
        desk.ask(LATE)  # Another reviewer advances the shared book before the CLI publishes its replay.

    with monkeypatch.context() as patch:
        patch.setattr(study_cli, "reproduce", concurrent_expiry)
        assert main(["study-review", *again]) == 1
        output = capsys.readouterr()
        assert output.out == ""
        assert json.loads(output.err)["error"]["code"] == "decision_superseded"
    restored = desk.book(NOW).head()[1]
    assert restored is not None
    desk.path.write_bytes(before)
    assert main(["study-review", *again, "--book-head", restored]) == 1
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "head_missing"
    late = [*again[:-1], "2028-01-01T00:00:00Z"]
    for words_given in (late, late, again):  # Whoever only asks if a decision still holds notes the time as well.
        assert main(["study-review", *words_given]) == 1
        assert json.loads(capsys.readouterr().err)["error"]["code"] == "decision_expired"
        assert len(desk.times()) == 1
    desk.path.write_bytes(before)
    assert ask("2028-01-01T00:00:00Z")["strongest_claim"] is None
    assert ask("2026-12-26T12:00:00Z")["evaluated_at"] == "2028-01-01T00:00:00Z"
    assert main(["study-review", *again]) == 1
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "decision_expired"


def test_a_book_from_before_is_read_as_it_is(tmp_path: Path) -> None:
    """Entries of the earlier version have the plain time of the clock, also if it went back in between."""
    desk = Desk(tmp_path, RoundBook)
    desk.ask(NOW)
    book: Callable[[int], Any] = desk.book
    assert (book(NOW - 5).now(), book(NOW + 5).now()) == (NOW, NOW + 5)
