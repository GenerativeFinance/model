"""What binds a request to its model, how a run ends when its runtime does not, and what a result may claim.

Models are scripted and evidence is invented. Only a few tests wait for real time, because a silent runtime can only be
seen by waiting for it."""

from __future__ import annotations

import threading
import time
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from inference.support import NOW, READ_FILE, sha
from inference.test_runtime import TS, World, _room, ask, code, receipt
from inference.test_select import refuses

from gefi_model.adapters.inference.mock import MockBackend
from gefi_model.adapters.inference.profiling.canon import Record, Refusal, check_seal, seal
from gefi_model.routing import runtime, select, specialists

__all__ = ["_room"]  # the fixture that gives every test here enough room for output
KEY = (TS["specialist_id"], TS["version"])


def real_time() -> int:
    return time.monotonic_ns() // 1000


def outcomes(result: Record) -> list[Any]:
    return [item["outcome"] for item in result["attempts"]]


class Silent(MockBackend):
    """A runtime that takes the request and then says nothing until it is stopped."""

    def stream(self, *args: Any) -> Generator[Any]:
        self.cancelled = False
        self.requests.append(args[0])
        end = time.monotonic() + 5
        while not self.cancelled:
            assert time.monotonic() < end, "nobody stopped the silent runtime"
            time.sleep(0.01)
        raise Refusal("transport_interrupted")
        yield


# The end of a run


def test_a_silent_runtime_is_stopped_at_the_time_limit_of_the_specialist(tmp_path: Path) -> None:
    world = World(tmp_path, Silent(), [{"text": "never"}], clock_us=real_time)
    result = world.runtime.run(ask(), within={"max_wall_ms": 300})
    assert (result["state"], outcomes(result)) == ("abstained", ["budget_exceeded:wall_ms"])
    assert result["usage"]["wall_us"] < 2 * 10**6
    assert world.opened == ["first"], "time is one allowance for all models"


def test_a_stop_before_the_runtime_begins_is_not_lost(tmp_path: Path) -> None:
    stop, world = runtime.Cancel(), World(tmp_path, Silent())
    session = world.sessions["first"]
    begin = session.stream

    def stream(*args: Any, **options: Any) -> Any:
        stop()  # the session is idle here, so this stop alone reaches nothing
        return begin(*args, **options)

    session.stream = stream
    result = world.run(ask(), cancel=stop)
    assert (result["state"], outcomes(result)) == ("cancelled", ["cancelled"])


def test_a_stop_while_the_model_loads_sends_nothing(tmp_path: Path) -> None:
    stop, world = runtime.Cancel(), World(tmp_path, [{"text": "never"}])

    @contextmanager
    def connect(name: str) -> Iterator[Any]:
        with world.connect(name) as session:
            stop()
            yield session

    world.runtime.connect = connect
    result = world.run(ask(), cancel=stop)
    assert (result["state"], world.sessions["first"].backend.requests) == ("cancelled", [])


@pytest.mark.parametrize("when", ["open", "close"])
def test_an_unexpected_error_is_named_without_its_text(tmp_path: Path, when: str) -> None:
    world = World(tmp_path, [{"text": "fine"}])

    @contextmanager
    def connect(name: str) -> Iterator[Any]:
        if when == "open":
            raise OSError("/private/path")
        with world.connect(name) as session:
            yield session
        raise OSError("/private/path")

    world.runtime.connect = connect
    result = world.run(ask())
    assert (result["state"], outcomes(result)) == ("abstained", ["internal_error:OSError"])
    assert "/private" not in str(result)


def test_no_watcher_outlives_its_run(tmp_path: Path) -> None:
    before = threading.active_count()
    world = World(tmp_path, [{"text": "a b c"}])
    for _ in range(5):
        world.run(ask())
    assert not [t for t in threading.enumerate() if "watch" in t.name and "_watched" in repr(t)]
    assert threading.active_count() <= before + 1  # the session's own watcher may still be on its way out


# Retries


BROKEN = {"text": "a", "refuse": "transport_interrupted"}


def test_a_broken_runtime_is_asked_again_only_when_the_host_allows_it(tmp_path: Path) -> None:
    for number, (retries, expected) in enumerate(((0, ["first", "second"]), (1, ["first", "first"]))):
        home = tmp_path / str(number)
        home.mkdir()
        world = World(home, [BROKEN, {"text": "fine"}], [{"text": "other"}], retries=retries)
        result = world.run(ask())
        assert (result["state"], world.opened) == ("completed", expected)
        assert outcomes(result) == ["transport_interrupted", "completed"]
    refuses("retries_invalid", World, tmp_path, retries=3)


def test_a_retry_counts_against_the_attempts(tmp_path: Path) -> None:
    world = World(tmp_path, [BROKEN], [BROKEN], retries=2)
    result = world.run(ask())
    assert outcomes(result) == ["transport_interrupted"] * 2 + ["budget_exceeded:attempts"]
    assert result["usage"]["calls"] == TS["limits"]["max_attempts"] == 2


def test_a_bad_answer_is_not_asked_for_again(tmp_path: Path) -> None:
    world = World(tmp_path, [{"text": " "}], [{"text": "fine"}], retries=2)
    assert outcomes(world.run(ask())) == ["response_empty", "completed"]
    assert world.opened == ["first", "second"]


def test_a_route_that_no_longer_qualifies_is_not_asked_again(tmp_path: Path) -> None:
    world = World(tmp_path, [BROKEN], [{"text": "fine"}], retries=1)

    def choose(job: Record, demand: Record, latency: int | None) -> Record:
        if world.opened:
            world.routes[0]["data_classes"] = ["public"]
        return world.choose(job, demand, latency)

    world.runtime.choose = choose
    result = world.run(ask())
    assert (outcomes(result), world.opened) == (["transport_interrupted", "completed"], ["first", "second"])


# Limits of the caller


def test_a_caller_can_only_narrow_the_limits(tmp_path: Path) -> None:
    world = World(tmp_path, [{"text": "fine"}])
    world.runtime.retries = 0
    wide = world.runtime.run(ask(), within={"max_total_tokens": 10**9})
    assert wide["authority"]["limits"] == TS["limits"]
    narrow = world.runtime.run(ask(), within={"max_total_tokens": 10})
    assert outcomes(narrow)[0] == "budget_exceeded:model_tokens"
    refuses("within_unknown_field:max_output_tokens", world.runtime.run, ask(), within={"max_output_tokens": 5})
    refuses("max_attempts_invalid", world.runtime.run, ask(), within={"max_attempts": 0})


# Who may answer


def test_the_authority_names_everything_that_the_answer_stands_on(tmp_path: Path) -> None:
    world = World(tmp_path, [{"text": "fine"}])
    asked = ask(tools=[READ_FILE, {**READ_FILE, "name": "deploy"}])
    result = world.run(asked)
    authority = check_seal(result["authority"], runtime.AUTHORITY_SCHEMA)
    profile = world.sessions["first"].profile
    assert authority["request_digest"] == result["request_digest"]
    assert authority["specialist"]["binding_digest"] == specialists.binding_digest(TS)
    assert authority["scope"] == {"project": "acme", "data_class": "internal"}
    assert authority["permissions"]["tools"] == ["read_file"]
    assert authority["permissions"]["execute"] is False
    assert authority["model"]["profile_digest"] == profile["digest"]
    assert authority["runtime"]["artifact_sha256"] == profile["runtime"]["artifact_sha256"]
    assert authority["runtime"]["limits"] == profile["limits"]
    assert result["attempts"][-1]["authority_digest"] == authority["digest"]
    assert runtime.verify(result, asked, TS) == result


@pytest.mark.parametrize("field", ["profile_digest", "measurement", "weight_digest", "tokenizer_sha256"])
def test_an_answer_of_another_model_is_refused(tmp_path: Path, field: str) -> None:
    world = World(tmp_path, [{"text": "stolen"}], [{"text": "honest"}])
    session = world.sessions["first"]
    begin = session.stream

    def stream(*args: Any, **options: Any) -> Generator[Any]:
        for event in begin(*args, **options):
            if response := event.get("response"):
                place = response["digests"] if field in response["digests"] else response
                place[field] = sha("other")
            yield event

    session.stream = stream
    result = world.run(ask())
    assert outcomes(result) == ["profile_of_other_answer", "completed"]
    assert result["output"]["text"] == "honest"


def test_a_selection_for_another_task_selects_nothing(tmp_path: Path) -> None:
    world = World(tmp_path, [{"text": "x"}])
    kept: list[Record] = []

    def choose(job: Record, demand: Record, latency: int | None) -> Record:
        kept.append(world.choose(job, demand, latency))
        return kept[0]

    world.runtime.choose = choose
    assert world.run(ask())["state"] == "completed"
    # The same task under another name, so that only the binding to the task can tell the two apart.
    other = world.run(ask(request_id="r2"))
    assert (other["state"], other["reasons"], other["attempts"]) == ("abstained", ["selection_of_other_task"], [])


def test_an_altered_selection_selects_nothing(tmp_path: Path) -> None:
    world = World(tmp_path, [{"text": "x"}])
    world.runtime.choose = lambda *args: {**world.choose(*args), "routes": ["second"]}
    result = world.run(ask())
    assert result["reasons"] == [f"record_digest_mismatch:{select.SCHEMA}"]
    assert world.opened == []


def test_an_approval_that_ends_between_two_attempts_ends_the_run(tmp_path: Path) -> None:
    world = World(tmp_path, [{"text": " "}], [{"text": "fine"}], rehearsal=False)
    both = [session.profile["digest"] for session in world.sessions.values()]
    name, asked = TS["evaluations"][0], []

    def receipts(*_: str) -> dict[str, Record]:
        asked.append(1)
        return {name: receipt(TS, *both)} if len(asked) < 3 else {}

    world.runtime.receipts = receipts
    result = world.run(ask())
    assert outcomes(result) == ["response_empty", f"evaluation_missing:{name}"]
    assert not world.sessions["second"].backend.requests


def test_a_specialist_that_changes_between_two_attempts_ends_the_run(tmp_path: Path) -> None:
    world = World(tmp_path, [{"text": " "}], [{"text": "fine"}])
    session, begin = world.sessions["first"], world.sessions["first"].stream

    def stream(*args: Any, **options: Any) -> Any:
        world.runtime.bindings = {KEY: {**TS, "instruction": "Another one."}}
        return begin(*args, **options)

    session.stream = stream
    assert outcomes(world.run(ask())) == ["response_empty", "specialist_changed"]


@pytest.mark.parametrize("what", ["evaluation", "profile", "specialist"])
def test_what_is_withdrawn_while_the_model_answers_counts(tmp_path: Path, what: str) -> None:
    world = World(tmp_path, [{"text": "fine"}], rehearsal=False)
    name, session = TS["evaluations"][0], world.sessions["first"]
    given = {name: receipt(TS, session.profile["digest"])}
    world.runtime.receipts = lambda *_: dict(given)
    begin = session.stream

    def stream(*args: Any, **options: Any) -> Any:
        yield from begin(*args, **options)
        if what == "evaluation":
            given.clear()
        elif what == "profile":
            given[name] = receipt(TS, sha("other"))
        else:
            world.runtime.bindings = {KEY: {**TS, "instruction": "Another one."}}

    session.stream = stream
    result = world.run(ask())
    reason = {
        "evaluation": f"evaluation_missing:{name}",
        "profile": "profile_not_evaluated_with_specialist",
        "specialist": "specialist_changed",
    }[what]
    assert (result["state"], result["qualified"], result["output"]) == ("abstained", False, None)
    assert outcomes(result)[0] == reason
    assert result["usage"]["model_tokens"] > 0, "the answer was paid for although nobody gets it"


def test_a_stop_names_the_attempt_that_it_is_for(tmp_path: Path) -> None:
    """Others may use the same session right after. A stop or a time limit of this run must never reach them."""
    for how in ("person", "time"):
        folder = tmp_path / how
        folder.mkdir()
        stop, world = runtime.Cancel(), World(folder, Silent(), clock_us=real_time)
        session, begin = world.sessions["first"], world.sessions["first"].stream
        named: list[str | None] = []
        cancel = session.cancel

        def stream(*args: Any, begin: Any = begin, named: Any = named, **options: Any) -> Any:
            named.append(options["request_id"])
            return begin(*args, **options)

        def cancelled(request_id: Any = None, cancel: Any = cancel, named: Any = named) -> None:
            named.append(request_id)
            cancel(request_id)

        session.stream, session.cancel = stream, cancelled
        if how == "person":
            threading.Timer(0.1, stop).start()
        world.runtime.run(ask(), cancel=stop, within={"max_wall_ms": 300 if how == "time" else 5000})
        assert len(named) > 1
        assert len(set(named)) == 1
        assert named[0] is not None


def test_a_session_gives_one_answer(tmp_path: Path) -> None:
    world = World(tmp_path, [{"text": "fine"}])
    session = world.sessions["first"]
    begin = session.stream

    def stream(*args: Any, **options: Any) -> Any:
        events = list(begin(*args, **options))
        yield from [*events, events[-1]]

    session.stream = stream
    result = world.run(ask())
    assert outcomes(result) == ["transport_event_after_end", "completed"], "the other model answers"


def test_the_accounts_add_up_over_all_attempts(tmp_path: Path) -> None:
    result = World(tmp_path, [BROKEN], [{"text": "fine"}]).run(ask())
    first, second = result["attempts"]
    assert first["model_tokens"] > 0, "an attempt that failed was paid for too"
    assert first["first_token_us"] is None
    assert second["first_token_us"] > 0
    assert first["model_tokens"] + second["model_tokens"] == result["usage"]["model_tokens"]
    assert first["wall_us"] + second["wall_us"] <= result["usage"]["wall_us"]
    assert first["authority_digest"] != second["authority_digest"]


# Checking a result


def test_a_result_is_checked_against_its_request(tmp_path: Path) -> None:
    asked = ask(tools=[READ_FILE])
    call = [{"calls": [{"name": "read_file", "arguments": {"path": "a.ts"}}]}]
    good = World(tmp_path, call).run(asked)
    assert runtime.verify(good, asked, TS)["state"] == "proposed"

    def altered(**changes: Any) -> Record:
        return seal({**{k: v for k, v in good.items() if k != "digest"}, **changes})

    def authority(**changes: Any) -> Record:
        return seal({**{k: v for k, v in good["authority"].items() if k != "digest"}, **changes})

    refuses("result_of_other_request", runtime.verify, good, ask(request_id="r2"), TS)
    refuses("result_of_other_specialist", runtime.verify, good, asked, {**TS, "instruction": "Another."})
    refuses(f"record_digest_mismatch:{runtime.SCHEMA}", runtime.verify, {**good, "qualified": True}, asked, TS)
    more = {**good["authority"]["permissions"], "tools": ["deploy", "read_file"]}
    for changes, reason in (
        ({"executed": True}, "claims_authority"),
        ({"authoritative": True}, "claims_authority"),
        ({"qualified": True}, "claims_qualification"),
        ({"integration": "integrated"}, "claims_qualification"),
        ({"usage": {**good["usage"], "model_tokens": 1}}, "accounts_differ"),
        ({"authority": authority(permissions=more)}, "authority_mismatch"),
        ({"authority": authority(scope={"project": "other", "data_class": "internal"})}, "authority_mismatch"),
        ({"selection_digest": sha("x")}, "authority_mismatch"),
        ({"model": {**good["model"], "weight_digest": sha("x")}}, "authority_mismatch"),
        ({"output": {**good["output"], "tool": "deploy"}}, "tool_not_granted"),
        ({"state": "abstained"}, "claims_authority"),
        ({"state": "executed"}, "claims_authority"),
    ):
        refuses(f"result_{reason}", runtime.verify, altered(**changes), asked, TS)


def test_every_way_to_end_gives_a_result_that_checks(tmp_path: Path) -> None:
    stop = runtime.Cancel()
    stop()
    scripts: list[tuple[Any, Record]] = [
        ([{"text": "fine"}], {}),
        ([{"text": " "}], {}),
        ([BROKEN], {}),
        ([{"text": "never"}], {"cancel": stop}),
    ]
    for number, (script, options) in enumerate(scripts):
        home = tmp_path / str(number)
        home.mkdir()
        asked = ask()
        runtime.verify(World(home, script, script).run(asked, **options), asked, TS)
    lacking = ask(sources=[])
    (tmp_path / "x").mkdir()
    runtime.verify(World(tmp_path / "x").run(lacking), lacking, TS)


# Readiness


def test_readiness_opens_nothing_unless_it_is_asked_to(tmp_path: Path) -> None:
    world = World(tmp_path)
    found = check_seal(world.runtime.readiness(project="acme", data_class="internal"), runtime.READINESS_SCHEMA)
    assert world.opened == []
    assert set(found["specialists"]) == {"@".join(key) for key in world.runtime.bindings}
    row = found["specialists"]["@".join(KEY)]
    assert (row["state"], row["reasons"], row["routes"]) == ("rehearsal", [], ["first", "second"])
    assert (row["knowledge"], row["open_evaluations"]) == (["code"], ["evaluation_missing:typescript-repairs"])
    assert found["ready"] == [], "a rehearsal makes nobody ready"
    opened = world.runtime.readiness(project="acme", data_class="internal", connect=True)
    assert opened["specialists"]["@".join(KEY)]["connect_us"] > 0
    assert not world.sessions["first"].backend.requests


def test_readiness_names_what_is_in_the_way(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.runtime.bindings = {KEY: TS}

    def row(**options: Any) -> Record:
        found: Record = world.runtime.readiness(project="acme", **options)["specialists"]["@".join(KEY)]
        return found

    closed = row(data_class="restricted")
    assert (closed["state"], closed["reasons"]) == ("blocked", ["permission:data_class"])
    world.runtime.rehearsal = False
    assert row(data_class="internal")["state"] == "rehearsal"
    both = [session.profile["digest"] for session in world.sessions.values()]
    world.runtime.receipts = lambda *_: {TS["evaluations"][0]: receipt(TS, *both)}
    assert row(data_class="internal", connect=True)["state"] == "ready"
    world.runtime.receipts = lambda *_: {TS["evaluations"][0]: receipt(TS, sha("other"))}
    for connect in (False, True):
        found = row(data_class="internal", connect=connect)
        assert (found["state"], found["reasons"]) == ("blocked", ["profile_not_evaluated_with_specialist"])
    world.runtime.bindings = {KEY: {**TS, "status": "withdrawn"}}
    assert row(data_class="internal")["reasons"] == ["specialist_withdrawn"]

    def broken(_: str) -> Any:
        raise Refusal("host_busy")

    world.runtime.bindings, world.runtime.connect = {KEY: TS}, broken
    world.runtime.receipts = lambda *_: {TS["evaluations"][0]: receipt(TS, *both)}
    assert row(data_class="internal", connect=True)["reasons"] == ["host_busy"]


# Several callers


def test_two_callers_of_one_model_do_not_stop_each_other(tmp_path: Path) -> None:
    """The host has one session. The second caller finds it busy, is told so, and cannot stop the first."""
    inside, go_on = threading.Event(), threading.Event()

    class Slow(MockBackend):
        def stream(self, *args: Any) -> Generator[Any]:
            for event in super().stream(*args):
                inside.set()
                assert go_on.wait(5)
                yield event

    world = World(tmp_path, Slow([{"text": "one two"}]), clock_us=real_time)
    session = world.sessions["first"]
    session.load()

    @contextmanager
    def shared(_: str) -> Iterator[Any]:
        yield session

    world.runtime.connect = shared
    world.routes[1]["data_classes"] = ["public"]
    answers: list[Record] = []
    asked = ask(sources=[code()])
    stop = runtime.Cancel()
    first = threading.Thread(target=lambda: answers.append(world.runtime.run(asked)))
    first.start()
    assert inside.wait(5)
    second = world.runtime.run(ask(request_id="r2"), cancel=stop)
    assert outcomes(second) == ["session_busy"]
    stop()
    go_on.set()
    first.join(5)
    assert (answers[0]["state"], answers[0]["at"]) == ("completed", NOW)
