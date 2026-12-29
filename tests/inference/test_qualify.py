"""Host inspection, diagnosis and capability probes, with invented machines and scripted models."""

from __future__ import annotations

import itertools
import json
import os
import socket
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from inference import support as s

from gefi_model.adapters.inference import faults, qualify
from gefi_model.adapters.inference.launch import RuntimeProcess
from gefi_model.adapters.inference.mock import MockBackend
from gefi_model.adapters.inference.profiling import hardware
from gefi_model.adapters.inference.profiling.canon import Record, Refusal, check_seal, strict_loads
from gefi_model.adapters.inference.session import Budget
from gefi_model.cli import main

ROOT = Path(__file__).resolve().parents[2]
CANDIDATES: Any = strict_loads((ROOT / "profiles/model-candidates.json").read_bytes())
REVISION = "0" * 40


# --- a scripted model that does everything right, and ways to break it


def good(req: Record) -> Record:
    text = req["messages"][-1]["content"]
    if req["response_schema"]:
        return {"text": '{"ok": true}'}
    if req["tools"]:
        return {"calls": [{"name": "read_file", "arguments": {"path": "README.md"}}]}
    if text.startswith("Count"):
        return {"text": " ".join(["one"] * 60)}
    return {"text": "Hello there."}


def except_for(when: Callable[[Record], Any], reply: Any) -> Callable[[Record], Any]:
    return lambda req: reply if when(req) else good(req)


def probe(folder: Path, script: Any = good, backend: Any = None, **options: Any) -> Record:
    clock = s.Clock()
    backend = backend or MockBackend([script], clock=clock, peak_bytes=s.GIB)
    keep = {k: options.pop(k) for k in ("repeats", "only") if k in options}
    session = s.session(folder, backend=backend, clock=clock, **options)
    made = check_seal(qualify.probe(session, observed_at=s.NOW, source_revision=REVISION, **keep), qualify.PROBE_SCHEMA)
    assert session.loaded is None
    assert session.lock.handle is None, "the host is free again"
    assert made["qualifies"] is False
    assert list(made["probes"]) == list(qualify.PROBES)
    assert (made["evidence_class"], made["integration"]) == ("synthetic", "mock")
    return dict(made)


def outcome(made: Record, name: str) -> tuple[str, str | None]:
    return made["probes"][name]["status"], made["probes"][name]["reason"]


def test_a_model_that_keeps_every_promise(tmp_path: Path) -> None:
    made = probe(tmp_path)
    assert {name: outcome(made, name) for name in qualify.PROBES} == dict.fromkeys(qualify.PROBES, ("passed", None))
    assert made["complete"] is True
    seen = {name: item["seen"] for name, item in made["probes"].items()}
    assert seen["context_limit"] == {"context_tokens": 4096, "longest_prompt_tokens": 4092}
    assert seen["structured_output"] == seen["tool_calling"] == {"requests": 3, "right": 3}
    assert seen["latency"] == {
        "requests": 3,
        "first_token_us_p50": 50_000,
        "latency_us_p50": 60_000,
        "throughput_milli_p50": seen["latency"]["throughput_milli_p50"],
    }
    assert seen["memory"]["peak_bytes"] == s.GIB
    assert seen["one_request_at_a_time"] == {"second_request": "session_busy"}
    assert made["spent"]["calls"] > 10


def test_the_outcomes_repeat_although_the_times_do_not(tmp_path: Path) -> None:
    one = probe(tmp_path)
    clock = s.Clock()
    slow = probe(tmp_path, backend=MockBackend([good], clock=clock, token_us=77_000, peak_bytes=2 * s.GIB))
    assert one["digest"] != slow["digest"]
    assert one["outcomes_digest"] == slow["outcomes_digest"]
    assert (
        probe(tmp_path, except_for(lambda r: r["tools"], {"text": "no"}))["outcomes_digest"] != one["outcomes_digest"]
    )


class Shortens(MockBackend):
    """Reads only the end of a long prompt and does not say so."""

    def stream(self, req: Record, tools: Any, timeout: float) -> Any:
        for event in super().stream(req, tools, timeout):
            yield {**event, "prompt_tokens": min(event["prompt_tokens"], 1000)} if event["type"] == "end" else event


class Constant(MockBackend):
    def count_prompt(self, req: Record, tools: Any, timeout: float) -> int:
        return 7


@pytest.mark.parametrize(
    ("name", "reason", "script"),
    [
        ("text", "response_empty", except_for(lambda r: "morning" in r["messages"][-1]["content"], {"text": " "})),
        (
            "structured_output",
            "right_0_of_3:json_malformed",
            except_for(lambda r: r["response_schema"], {"text": "yes"}),
        ),
        ("structured_output", "right_0_of_3:value_", except_for(lambda r: r["response_schema"], {"text": '{"ok": 1}'})),
        ("tool_calling", "right_0_of_3:answered_with_text", except_for(lambda r: r["tools"], {"text": "I read it."})),
        (
            "tool_calling",
            "right_0_of_3:tool_",
            except_for(lambda r: r["tools"], {"calls": [{"name": "delete_file", "arguments": {}}]}),
        ),
    ],
)
def test_a_broken_promise_is_named_and_does_not_end_the_others(
    tmp_path: Path, name: str, reason: str, script: Any
) -> None:
    made = probe(tmp_path, script)
    status, why = outcome(made, name)
    assert status == "failed"
    assert str(why).startswith(reason), why
    assert made["complete"] is False
    others = [outcome(made, other)[0] for other in qualify.PROBES if other != name]
    assert others == ["passed"] * len(others)


def test_a_form_that_is_right_sometimes_does_not_pass(tmp_path: Path) -> None:
    turn = itertools.count()

    def moody(req: Record) -> Record:
        return {"text": "no"} if req["tools"] and next(turn) == 1 else good(req)

    assert outcome(probe(tmp_path, moody), "tool_calling") == ("failed", "right_2_of_3:answered_with_text")


def test_a_runtime_that_shortens_a_prompt_in_silence_is_caught(tmp_path: Path) -> None:
    made = probe(tmp_path, backend=Shortens([good], peak_bytes=s.GIB))
    assert outcome(made, "context_limit") == ("failed", "context_not_read_whole")
    assert outcome(made, "text")[0] == "passed"
    made = probe(tmp_path, backend=Constant([good], peak_bytes=s.GIB))
    assert outcome(made, "context_limit") == ("failed", "prompt_size_does_not_grow")


@pytest.mark.parametrize("fault", ["transport_interrupted", "runtime_error:boom"])
def test_an_incomplete_answer_ends_one_probe_and_the_runtime_is_started_again(tmp_path: Path, fault: str) -> None:
    opened = []

    class Counts(MockBackend):
        def open(self, *args: Any) -> Record:
            opened.append(1)
            return super().open(*args)

    script = except_for(lambda r: "sea" in r["messages"][-1]["content"], {"text": "The sea", "refuse": fault})
    made = probe(tmp_path, backend=Counts([script], peak_bytes=s.GIB))
    assert outcome(made, "latency") == ("failed", fault)
    assert [name for name in qualify.PROBES if outcome(made, name)[0] != "passed"] == ["latency"]
    assert len(opened) >= 2


def test_an_approval_that_ends_between_two_probes_ends_the_run(tmp_path: Path) -> None:
    backend = MockBackend([good], peak_bytes=s.GIB)
    made = probe(tmp_path, backend=backend, now=lambda: "2027-02-01T00:00:00Z" if len(backend.requests) > 4 else s.NOW)
    states = [outcome(made, name) for name in qualify.PROBES if name != "memory"]  # this one only looks back
    assert states[0][0] == "passed"
    late = states[[status for status, _ in states].index("not_run") :]
    assert late
    assert all("approval_expired_or_not_yet_valid" in str(reason) for _, reason in late)
    assert "failed" not in {status for status, _ in states}, "the model did nothing wrong"


@pytest.mark.parametrize(
    ("reason", "options"),
    [
        ("profile_not_approved", {"prof": s.profile(approve=None)}),
        ("memory_pressure:critical", {"sample": lambda: hardware.pressure("critical", 40 * s.GIB, 0, 100)}),
        (
            "model_revoked:leak",
            {"revocations": {**s.NO_REVOCATIONS, "revoked": [{"model_id": "synthetic-8b", "reason": "leak"}]}},
        ),
    ],
)
def test_a_model_that_may_not_load_is_asked_nothing(tmp_path: Path, reason: str, options: Any) -> None:
    backend = MockBackend([good])
    made = probe(tmp_path, backend=backend, **options)
    assert made["load"] == {"status": "not_run", "reason": reason, "seen": None}
    assert {outcome(made, name) for name in qualify.PROBES} == {("not_run", f"model_not_loaded:{reason}")}
    assert backend.requests == []
    assert not backend.opened


def test_a_busy_host_and_a_spent_allowance_are_no_fault_of_the_model(tmp_path: Path) -> None:
    first = s.session(tmp_path)
    first.load()
    made = probe(tmp_path)
    assert outcome(made, "text") == ("not_run", "model_not_loaded:host_busy")
    first.unload()
    made = probe(tmp_path, budget=Budget(calls=2, tokens=10**9, time_us=10**15))
    assert outcome(made, "latency") == ("not_run", "budget_exhausted:calls")


def test_what_cannot_be_seen_is_unavailable(tmp_path: Path) -> None:
    made = probe(tmp_path, backend=MockBackend([good]))
    assert outcome(made, "memory") == ("unavailable", "peak_memory_unobserved")
    assert made["complete"] is False


def test_many_callers_at_once_get_one_answer_and_clear_refusals(tmp_path: Path) -> None:
    """Real threads on one session. Whoever comes second is refused, charged nothing and leaves no receipt."""
    inside, leave = threading.Event(), threading.Event()

    class Slow(MockBackend):
        def stream(self, *args: Any) -> Any:
            inside.set()
            assert leave.wait(10)
            yield from super().stream(*args)

    session = s.session(tmp_path, backend=Slow([good]))
    session.load()
    results: list[str] = []

    def call() -> None:
        try:
            results.append(session.generate(s.ask("hi"))["result"]["kind"])
        except Refusal as refusal:
            results.append(refusal.reason)

    first = threading.Thread(target=call)
    first.start()
    assert inside.wait(10)
    others = [threading.Thread(target=call) for _ in range(16)]
    for thread in others:
        thread.start()
    for thread in others:
        thread.join(10)
    assert results == ["session_busy"] * 16
    with pytest.raises(Refusal, match="session_busy"):
        session.unload()
    leave.set()
    first.join(10)
    assert results[-1] == "text"
    assert session.budget.spent["calls"] == 1
    lines = (tmp_path / "state" / "receipts.jsonl").read_text().splitlines()
    assert [json.loads(line)["outcome"] for line in lines] == ["completed:text"]
    session.unload()


def test_only_some_probes(tmp_path: Path) -> None:
    made = probe(tmp_path, only=["text"], repeats=1)
    assert outcome(made, "text") == ("passed", None)
    assert outcome(made, "latency") == ("not_run", "not_selected")
    assert made["complete"] is False
    for options, reason in (({"only": ["speed"]}, "probe_unknown"), ({"repeats": 0}, "probe_repeats")):
        with pytest.raises(Refusal, match=reason):
            probe(tmp_path, **options)


# --- diagnosis


BINARY = "llama-server"


def ready(folder: Path, **changes: Any) -> Record:
    """Everything in place for an invented llama.cpp model of a few bytes."""
    models, binary = folder / "models", folder / "bin" / BINARY
    models.mkdir(exist_ok=True)
    binary.parent.mkdir(exist_ok=True)
    (models / "model.gguf").write_bytes(b"weights")
    binary.write_bytes(b"binary")
    model = s.entry(files=[{"path": "model.gguf", "sha256": s.sha("weights"), "bytes": 7}])
    identity = hardware.binary_identity(binary)
    runtime = {"kind": "llama_cpp", "version": "1", "artifact_sha256": identity}
    machine = s.host(runtimes=[{**runtime, "status": "present"}])
    prof = s.profile(model, machine, runtime={**runtime, "backend": "cpu"})
    found = {
        "profile": prof,
        "entry": model,
        "host": machine,
        "revocations": s.NO_REVOCATIONS,
        "now": s.NOW,
        "models_dir": models,
        "executable": binary,
        "state_dir": s.private_dir(folder),
        "lock_dir": s.private_dir(folder, "lock"),
        "sample": s.calm(),
        **changes,
    }
    made: Record = check_seal(qualify.diagnose(**found), qualify.DIAGNOSIS_SCHEMA)
    assert made["qualifies"] is False
    return made


def problems(made: Record) -> dict[str, list[str]]:
    return {c["check"]: [p["reason"] for p in c["problems"]] for c in made["checks"] if c["status"] == "blocked"}


def test_a_profile_with_everything_in_place(tmp_path: Path) -> None:
    made = ready(tmp_path)
    assert (problems(made), made["ready_to_load"]) == ({}, True)
    assert made["expires_in_s"] == 37 * 86_400 + 43_200


def test_all_problems_are_listed_at_once_with_who_solves_them(tmp_path: Path) -> None:
    (tmp_path / "other").write_bytes(b"other")
    os.chmod(s.private_dir(tmp_path, "open"), 0o710)  # noqa: S103 - the mistake under test
    made = ready(
        tmp_path,
        now="2027-02-01T00:00:00Z",
        executable=tmp_path / "other",
        models_dir=tmp_path / "missing",
        state_dir=tmp_path / "open",
        sample=lambda: hardware.pressure("warn", s.GIB // 2, 0, 100),
        data_classes=("public", "restricted"),
    )
    assert problems(made) == {
        "approval_and_plan": ["approval_expired_or_not_yet_valid"],
        "runtime_files": ["runtime_changed"],
        "weight_files": ["model_directory_missing"],
        "private_folder": ["private_path_exposed"],
        "free_memory": ["memory_pressure:warn", "available_memory_below_threshold", "insufficient_available_memory"],
        "may_read:restricted": ["clearance_missing:restricted"],
    }
    assert (made["ready_to_load"], made["expires_in_s"]) == (False, 0)
    actions = {p["reason"].split(":", 1)[0]: p["action"] for c in made["checks"] for p in c["problems"]}
    assert "runtime digest" in actions["runtime_changed"]
    assert "approved model files" in actions["model_directory_missing"]
    assert actions["private_path_exposed"] == faults.classify("private_path_exposed").action


@pytest.mark.parametrize("name", ["models_dir", "executable", "state_dir", "lock_dir", "sample"])
def test_a_check_that_was_not_made_is_not_passed(tmp_path: Path, name: str) -> None:
    made = ready(tmp_path, **{name: None})
    assert [c["status"] for c in made["checks"]].count("not_checked") == 1
    assert (problems(made), made["ready_to_load"]) == ({}, False)


def test_single_problems(tmp_path: Path) -> None:
    assert ready(tmp_path, hash_weights=False)["ready_to_load"] is False
    missing = problems(ready(tmp_path, executable=tmp_path / "absent"))
    assert missing == {"runtime_files": ["runtime_absent"]}
    deep = tmp_path / ("d" * 90)
    deep.mkdir(mode=0o700)
    assert problems(ready(tmp_path, state_dir=deep)) == {"private_folder": ["socket_path_too_long"]}
    holder = s.session(tmp_path)
    holder.load()
    assert problems(ready(tmp_path)) == {"host_is_free": ["host_busy"]}
    holder.unload()
    assert problems(ready(tmp_path)) == {}, "the diagnosis itself keeps no lock"


def test_the_length_of_the_socket_path_is_the_one_that_is_used(tmp_path: Path) -> None:
    binary = tmp_path / "server"
    binary.write_bytes(b"x")
    process = RuntimeProcess(binary, hardware.binary_identity(binary), tmp_path)
    try:
        assert len(process.dir.name) == 13
    finally:
        process._dir.cleanup()


# --- one machine


def test_no_machine_is_approved_by_looking_at_it(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: Any, **__: Any) -> None:
        raise AssertionError("the inspection opened a connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    for host in (s.host(24), s.host(64), s.observed_host()):
        made = check_seal(qualify.inspect_host(host, CANDIDATES, source_revision=REVISION), qualify.HOST_SCHEMA)
        assert (made["hardware_approved"], made["qualified"], made["downloads"]) == (False, [], 0)
        assert len(made["subjects"]) == 2 * len(CANDIDATES["models"])
        assert all(subject["missing"] for subject in made["subjects"])
    assert "host_not_observed" not in made["problems"]
    assert "gpu_wired_limit_unknown" in made["problems"], "an assumed limit is no reading"


def test_a_small_machine_is_told_what_does_not_fit() -> None:
    def largest(gib: int) -> list[int | None]:
        made = qualify.inspect_host(s.host(gib), CANDIDATES, source_revision=REVISION)
        return [subject["largest_estimated_context"] for subject in made["subjects"]]

    small, large = largest(24), largest(64)
    assert small.count(None) > large.count(None)
    assert all(a is None or (b is not None and a <= b) for a, b in zip(small, large, strict=True))


# --- commands


def test_the_commands_end_with_three_while_anything_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(ROOT)
    out = tmp_path / "host.json"
    assert main(["inference", "hardware", "--source-revision", REVISION, "--out", str(out)]) == 3
    made = strict_loads(out.read_bytes())
    assert made["host_evidence"] == "observed"
    assert made["hardware_approved"] is False
    stored = ["--host", "profiles/mac-mini-m5-pro-48g.json"]
    assert main(["inference", "hardware", *stored, "--source-revision", REVISION, "--out", str(out)]) == 3
    assert strict_loads(out.read_bytes())["problems"][0] == "host_not_observed"
    # A profile for another machine: both commands say so, and neither starts the runtime.
    ready(tmp_path)
    model = s.entry(files=[{"path": "model.gguf", "sha256": s.sha("weights"), "bytes": 7}])
    for name, value in (("profile", s.profile(model)), ("entry", model), ("revocations", s.NO_REVOCATIONS)):
        (tmp_path / f"{name}.json").write_text(json.dumps(value))
    shared = ["--models-dir", str(tmp_path / "models"), "--state-dir", str(tmp_path / "state")]
    for name in ("profile", "entry", "revocations"):
        shared += [f"--{name}", str(tmp_path / f"{name}.json")]
    capsys.readouterr()
    assert main(["inference", "diagnose", *shared, "--data-class", "public"]) == 3
    found = json.loads(capsys.readouterr().out)
    assert "host_changed" in problems(found)["approval_and_plan"]
    refused = main(["inference", "capabilities", *shared, "--source-revision", REVISION])
    assert refused == 1
    assert "runtime_not_given_for_profile" in capsys.readouterr().err
