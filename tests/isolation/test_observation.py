"""Step 16 of the machine checklist: a receipt compared with what was seen on the host. integration: mock

No machine has run. The keys, hosts and observations are invented, so nothing here says anything about a real host.
"""

from __future__ import annotations

import copy
import json
import multiprocessing
import subprocess
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from isolation.world import BASE_SHA, KEYS, NOW, Json, stamp

from gefi_model.canonical import canonical_bytes, digest, sha256_hex
from gefi_model.cli import main
from gefi_model.ops.contracts import Withdrawn
from gefi_model.ops.trust import TrustRegister
from gefi_model.policy.common import Denied
from gefi_model.policy.signing import Key, Keyring, OpenSsl, sign
from gefi_model.runner import machine as machine_module
from gefi_model.runner.observation import (
    CODES,
    MAX_RECEIPT_BYTES,
    MAX_RECORD_BYTES,
    Documents,
    HostVerification,
    NonceLog,
    verify_host,
)

LIMITS: Json = {"memory_mb": 256, "cpu_seconds": 5, "wall_seconds": 10, "processes": 32}
RECEIPT: Json = {
    "contract": "gefi.model.run-receipt.v1", "run_id": "run1", "state": "exited", "reason": None, "synthetic": True,
    "image_digest": "1" * 64, "started_at": stamp(NOW + 10), "finished_at": stamp(NOW + 14),
    "usage": {"wall_ms": 4000, "cpu_ms": 900, "peak_memory_bytes": 1_000_000},
}  # fmt: skip
ALLOWED: Json = {
    "contract": "gefi.model.host-run-authorization.v1", "nonce": "a" * 64, "host_id": "host-1", "boot_id": "boot-1",
    "source_commit": BASE_SHA, "machine_digest": "2" * 64, "launcher_digest": "3" * 64, "image_digest": "1" * 64,
    "built_by": "builder-1", "observer": "reviewer-1", "limits": LIMITS, "writable_paths": ["/out", "/tmp"],
    "not_before": stamp(NOW), "expires_at": stamp(NOW + 3600), "integration": "integrated",
}  # fmt: skip
SEEN: Json = {
    "contract": "gefi.model.host-observation.v1", "nonce": "a" * 64, "receipt_digest": "", "run_id": "run1",
    "host_id": "host-1", "boot_id_before": "boot-1", "boot_id_after": "boot-1", "source_commit": BASE_SHA,
    "machine_digest": "2" * 64, "launcher_digest": "3" * 64, "image_digest": "1" * 64, "limits": LIMITS,
    "cpu_ms": 950, "peak_memory_bytes": 1_100_000, "writable_paths": ["/tmp", "/out"], "network": "absent",
    "network_devices": 0, "started_at": stamp(NOW + 10), "ended_at": stamp(NOW + 15), "observed_at": stamp(NOW + 20),
    "end_state": "exited", "machine": "gone", "processes_left": 0, "cleanup": "complete", "disks_left": 0,
    "folders_left": 0, "integration": "integrated",
}  # fmt: skip


def documents(receipt: Json = {}, allowed: Json = {}, seen: Json = {}, **keys: str) -> Documents:  # noqa: B006
    """Whole and signed, with these changes. A value of `...` leaves the field out."""

    def changed(base: Json, changes: Json) -> Json:
        return {name: value for name, value in (copy.deepcopy(base) | changes).items() if value is not ...}

    first = changed(RECEIPT, receipt)
    observation = changed(SEEN | {"receipt_digest": digest(first)}, seen)
    operator, observer = keys.get("operator", "k-operator"), keys.get("observer", "k-reviewer")
    return Documents(
        canonical_bytes(first),
        canonical_bytes(sign(operator, KEYS[operator], changed(ALLOWED, allowed))),
        canonical_bytes(sign(observer, KEYS[observer], observation)),
    )


@pytest.fixture
def check(tmp_path: Path) -> Callable[..., HostVerification]:
    nonces = NonceLog(tmp_path / "nonces.sqlite3", clock=lambda: NOW)

    def call(given: Documents, *, now: int = NOW + 30, withdrawn: tuple[str, ...] = ()) -> HostVerification:
        return verify_host(given, keyring=Keyring(KEYS), withdrawn=withdrawn, nonces=nonces, now=now)

    return call


def codes(result: HostVerification) -> set[str]:
    return {code for item in result.checks if item.status == "failed" for code in item.codes}


def test_documents_that_agree_are_consistent_and_qualify_nothing(check: Callable[..., HostVerification]) -> None:
    result = check(documents())
    assert (result.verdict, codes(result), result.qualifies) == ("consistent", set(), False)
    assert {item.status for item in result.checks} == {"passed"}
    assert (result.evidence_class, result.integration) == ("synthetic", "mock")  # The receipt says that it is one.


@pytest.mark.parametrize(
    ("changes", "kind"),
    [
        ({}, "synthetic"),
        ({"receipt": {"synthetic": False}, "allowed": {"integration": "mock"}}, "synthetic"),
        ({"receipt": {"synthetic": False}, "seen": {"integration": "mock"}}, "synthetic"),
        ({"receipt": {"synthetic": False}}, "observed_host"),
    ],
)
def test_one_invented_document_makes_the_whole_a_mock(
    check: Callable[..., HostVerification], changes: Json, kind: str
) -> None:
    result = check(documents(**changes))
    assert (result.evidence_class, result.qualifies) == (kind, False)
    assert (result.integration == "mock") == (kind == "synthetic")


TWO = "observation_contradictory"
PAIRS: dict[str, tuple[Json, set[str]]] = {
    "another boot": ({"seen": {"boot_id_before": "boot-2", "boot_id_after": "boot-2"}}, {"boot_mismatch"}),
    "a restart during the run": ({"seen": {"boot_id_after": "boot-2"}}, {"boot_mismatch"}),
    "another host": ({"seen": {"host_id": "host-2"}}, {"host_mismatch"}),
    "a swapped image on the host": ({"seen": {"image_digest": "9" * 64}}, {"image_mismatch"}),
    "a swapped image in the receipt": ({"receipt": {"image_digest": "9" * 64}}, {"image_mismatch"}),
    "a swapped image in both": (
        {"seen": {"image_digest": "9" * 64}, "receipt": {"image_digest": "9" * 64}}, {"image_mismatch"},
    ),
    "another machine": ({"seen": {"machine_digest": "9" * 64}}, {"machine_mismatch"}),
    "another launcher": ({"seen": {"launcher_digest": "9" * 64}}, {"machine_mismatch"}),
    "another source": ({"seen": {"source_commit": "9" * 40}}, {"source_mismatch"}),
    "another nonce": ({"seen": {"nonce": "9" * 64}}, {"nonce_mismatch"}),
    "another receipt": ({"seen": {"receipt_digest": "9" * 64}}, {"receipt_mismatch"}),
    "another run": ({"seen": {"run_id": "run2"}}, {"receipt_mismatch"}),
    "another end": ({"seen": {"end_state": "wall_exceeded"}}, {"receipt_mismatch"}),
    "more memory": ({"seen": {"limits": LIMITS | {"memory_mb": 512}}}, {"limit_mismatch"}),
    "more processors' time": ({"seen": {"limits": LIMITS | {"cpu_seconds": 6}}}, {"limit_mismatch"}),
    "memory above the limit": ({"seen": {"peak_memory_bytes": 257 * 2**20}}, {"limit_passed"}),
    "time above the limit": ({"seen": {"cpu_ms": 60_000}}, {"limit_passed"}),
    "memory above the limit in the receipt": (
        {"receipt": {"usage": {"wall_ms": 1, "cpu_ms": 1, "peak_memory_bytes": 257 * 2**20}}}, {"limit_passed"},
    ),
    "a run that was too long": (
        {"receipt": {"finished_at": stamp(NOW + 30)},
         "seen": {"ended_at": stamp(NOW + 30), "observed_at": stamp(NOW + 30)}},
        {"limit_passed"},
    ),
    "one more writable path": ({"seen": {"writable_paths": ["/out", "/tmp", "/work"]}}, {"writable_path_mismatch"}),
    "a writable path twice": ({"seen": {"writable_paths": ["/out", "/tmp", "/tmp"]}}, {"writable_path_mismatch"}),
    "a network": ({"seen": {"network": "present", "network_devices": 1}}, {"network_present"}),
    "a machine that is still there": ({"seen": {"machine": "present"}}, {"machine_not_ended"}),
    "a process that is still there": ({"seen": {"machine": "present", "processes_left": 1}}, {"machine_not_ended"}),
    "no cleanup": ({"seen": {"cleanup": "incomplete", "disks_left": 1}}, {"cleanup_incomplete"}),
    "an observer who looked too early": ({"seen": {"observed_at": stamp(NOW + 14)}}, {"observation_stale"}),
    "an observer from the future": ({"seen": {"observed_at": stamp(NOW + 31)}}, {"observation_stale"}),
    "a run before the authorization": (
        {"receipt": {"started_at": stamp(NOW - 3)}, "seen": {"started_at": stamp(NOW - 3)}},
        {"authorization_expired", "limit_passed"},
    ),
    "another time": ({"seen": {"started_at": stamp(NOW + 4)}}, {"times_mismatch"}),
    "network that is absent with a device": ({"seen": {"network_devices": 1}}, {TWO, "network_present"}),
    "network that is present without a device": ({"seen": {"network": "present"}}, {TWO, "network_present"}),
    "a machine that is gone with a process": ({"seen": {"processes_left": 1}}, {TWO, "machine_not_ended"}),
    "a complete cleanup with a disk": ({"seen": {"disks_left": 1}}, {TWO, "cleanup_incomplete"}),
    "a complete cleanup with a folder": ({"seen": {"folders_left": 1}}, {TWO, "cleanup_incomplete"}),
    "an incomplete cleanup with nothing left": ({"seen": {"cleanup": "incomplete"}}, {TWO, "cleanup_incomplete"}),
    "an end before the start": (
        {"seen": {"started_at": stamp(NOW + 12), "ended_at": stamp(NOW + 11)}}, {TWO},
    ),
    "an observer nobody named": ({"observer": "k-reviewer2"}, {"observer_not_authorized"}),
    "an observer who is the builder": ({"allowed": {"built_by": "Reviewer-1"}}, {"observer_not_independent"}),
    "an observation signed by the operator": ({"observer": "k-operator"}, {"signature_invalid"}),
    "an authorization signed by a reviewer": ({"operator": "k-reviewer"}, {"signature_invalid"}),
    "a receipt of another version": ({"receipt": {"contract": "gefi.model.run-receipt.v2"}}, {"schema_unknown"}),
    "an authorization of another version": (
        {"allowed": {"contract": "gefi.model.host-run-authorization.v2"}}, {"schema_unknown"},
    ),
    "an observation of another version": ({"seen": {"contract": "gefi.model.host-observation.v9"}}, {"schema_unknown"}),
    "a missing cleanup": ({"seen": {"cleanup": ...}}, {"observation_malformed"}),
    "a missing boot": ({"seen": {"boot_id_after": ...}}, {"observation_malformed"}),
    "a missing limit": ({"allowed": {"limits": {"memory_mb": 256}}}, {"authorization_malformed"}),
    "one more field": ({"seen": {"note": "all good"}}, {"observation_malformed"}),
    "a receipt without usage": ({"receipt": {"usage": ...}}, {"receipt_malformed"}),
    "a receipt that ends before it starts": ({"receipt": {"finished_at": stamp(NOW + 9)}}, {"receipt_malformed"}),
    "a receipt that does not say whether it is synthetic": ({"receipt": {"synthetic": "no"}}, {"receipt_malformed"}),
    "a receipt whose usage is no number": (
        {"receipt": {"usage": {"wall_ms": 1, "cpu_ms": "1", "peak_memory_bytes": 1}}}, {"receipt_malformed"},
    ),
    "a receipt of a run that never began": (
        {"receipt": {"state": "refused", "started_at": None}}, {"receipt_malformed"},
    ),
}  # fmt: skip


@pytest.mark.parametrize("name", PAIRS)
def test_one_difference_is_refused_with_its_reason(check: Callable[..., HostVerification], name: str) -> None:
    changes, expected = PAIRS[name]
    result = check(documents(**changes))
    assert (result.verdict, codes(result)) == ("refused", expected)
    assert result.qualifies is False


def test_a_run_that_was_stopped_at_its_limit_may_have_passed_it(check: Callable[..., HostVerification]) -> None:
    given = documents(receipt={"state": "cpu_exceeded"}, seen={"end_state": "cpu_exceeded", "cpu_ms": 9000})
    assert check(given).verdict == "consistent"


def test_an_observation_is_too_old_after_an_hour(check: Callable[..., HostVerification]) -> None:
    longer = {"expires_at": stamp(NOW + 90_000)}
    late = documents(allowed=longer, seen={"observed_at": stamp(NOW + 15 + 3601)})
    assert codes(check(late, now=NOW + 5000)) == {"observation_stale"}
    in_time = documents(
        allowed=longer | {"nonce": "b" * 64}, seen={"nonce": "b" * 64, "observed_at": stamp(NOW + 3615)}
    )
    assert check(in_time, now=NOW + 5000).verdict == "consistent"


# Missing, damaged and too large


def test_without_evidence_the_result_is_pending_and_nothing_starts(
    check: Callable[..., HostVerification], monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_: object, **__: object) -> None:
        pytest.fail("a machine or a program was started")

    monkeypatch.setattr(machine_module.MachineBackend, "run", never)
    monkeypatch.setattr(machine_module.MachineBackend, "prove", never)
    monkeypatch.setattr(subprocess, "Popen", never)
    whole = documents()
    for given, missing in (
        (Documents(whole.receipt), {"authorization_missing", "observation_missing"}),
        (Documents(whole.receipt, whole.authorization), {"observation_missing"}),
        (Documents(whole.receipt, None, whole.observation), {"authorization_missing"}),
    ):
        result = check(given)
        assert (result.verdict, codes(result)) == ("pending", set())
        assert missing == {code for item in result.checks if item.status == "not_run" for code in item.codes}
        assert (result.evidence_class, result.integration, result.qualifies) == ("synthetic", "mock", False)
    assert check(whole).verdict == "consistent"  # Looking too early did not use the authorization up.


def test_what_is_wrong_already_is_not_pending(check: Callable[..., HostVerification]) -> None:
    whole = documents()
    assert check(Documents(b"{}")).verdict == "refused"
    assert check(Documents(whole.receipt, whole.authorization), now=NOW + 3600).verdict == "refused"


@pytest.mark.parametrize("which", ["receipt", "authorization", "observation"])
def test_damaged_documents_are_refused_without_their_content(
    check: Callable[..., HostVerification], which: str
) -> None:
    whole = documents()
    good: bytes = getattr(whole, which)
    limit = MAX_RECEIPT_BYTES if which == "receipt" else MAX_RECORD_BYTES
    marked = {"receipt": b'"run_id":"run1"'}.get(which, b'"host_id":"host-1"')
    damaged = {
        "no JSON": good[:-1],
        "no UTF-8": good[:-1] + b"\xff}",
        "a list": b"[]",
        "a name twice": good.replace(
            marked, marked + b',"run_id":"marker-7f"' * (which == "receipt") + b"," + marked, 1
        ),
        "a fraction": good[:-1] + b',"more":1.5}',
        "nested": b"[" * 100_000,
        "too long": good + b" " * limit,
        "nothing": b"",
    }
    for name, raw in damaged.items():
        given = Documents(**{**whole.__dict__, which: raw})
        result = check(given)
        assert result.verdict == "refused", name
        assert codes(result) <= {f"{which}_malformed", "signature_invalid"}, name
        assert "marker" not in result.model_dump_json()
        assert "host-1" not in result.model_dump_json()
    longest = Documents(**{**whole.__dict__, which: good + b" " * (limit - len(good))})
    assert check(longest).verdict == "consistent"


def test_a_changed_signature_or_body_is_refused(check: Callable[..., HostVerification]) -> None:
    whole = documents()
    for which in ("authorization", "observation"):
        envelope = json.loads(getattr(whole, which))
        for change in ({"mac": "0" * 64}, {"key_id": "k-nobody"}, {"body": envelope["body"] | {"host_id": "host-2"}}):
            given = Documents(**{**whole.__dict__, which: canonical_bytes(envelope | change)})
            assert codes(check(given)) == {"signature_invalid"}


def test_one_person_cannot_hold_the_keys_of_operator_and_observer() -> None:
    twice = {"a": Key("person-1", "operator", b"a" * 32), "b": Key("Person-1", "reviewer", b"b" * 32)}
    with pytest.raises(Denied, match="role_separation_violated"):
        Keyring(twice)


# Withdrawal, expiry and use


def test_an_end_is_remembered_once_and_only_for_a_signed_record(tmp_path: Path) -> None:
    nonces = NonceLog(tmp_path / "nonces.sqlite3", clock=lambda: NOW)

    def look(given: Documents, now: int) -> set[str]:
        return codes(verify_host(given, keyring=Keyring(KEYS), withdrawn=(), nonces=nonces, now=now))

    whole = documents()
    assert whole.authorization is not None
    broken = replace(whole, authorization=whole.authorization.replace(b"builder-1", b"builder-2"))
    assert "signature_invalid" in look(broken, NOW + 9 * 86_400)
    assert nonces.head()[0] == 0, "whoever can sign nothing cannot end anything"
    assert "authorization_expired" in look(replace(whole, observation=None), NOW - 1)
    assert nonces.head()[0] == 0, "too early is no end"
    for now in (NOW + 7200, NOW + 7300, NOW, NOW + 7200):
        assert "authorization_expired" in look(replace(whole, observation=None), now)
        assert nonces.head()[0] == 1
    reopened = NonceLog(nonces.path, clock=lambda: NOW)
    assert (reopened.later(NOW), reopened.later(NOW + 8000)) == (NOW + 7200, NOW + 8000)
    assert reopened.use("n", "d")
    assert not reopened.use("n", "other")


def test_a_withdrawn_or_expired_result_never_agrees_again(
    check: Callable[..., HostVerification], tmp_path: Path
) -> None:
    whole = documents()
    assert check(whole).verdict == "consistent"
    assert check(whole) == check(whole)  # The same documents give the same bytes.
    assert codes(check(whole, now=NOW - 1)) == {"authorization_expired", "observation_stale"}
    assert check(whole).verdict == "consistent"  # Too early is no end.
    register = TrustRegister(tmp_path / "register.sqlite3", clock=lambda: NOW)
    for raw in (whole.authorization, whole.observation):
        identity = digest(json.loads(raw or b"")["body"])
        register.note(
            Withdrawn(system="authority", node="host-record", identity=identity), actor="operator-1", reason="withdrawn"
        )
        assert codes(check(whole, withdrawn=(identity,))) == {"authorization_withdrawn"}
    for identity in ("1" * 64, "2" * 64, "3" * 64, digest(RECEIPT)):
        assert codes(check(whole, withdrawn=(identity,))) == {"authorization_withdrawn"}
    assert check(whole, withdrawn=("9" * 64,)).verdict == "consistent"
    assert codes(check(whole, now=NOW + 3600)) == {"authorization_expired"}
    assert codes(check(whole)) == {"authorization_expired"}, "the clock went back"


def test_an_authorization_works_for_one_run(check: Callable[..., HostVerification]) -> None:
    assert check(documents()).verdict == "consistent"
    again = documents(receipt={"run_id": "run2"}, seen={"run_id": "run2"})
    assert codes(check(again)) == {"nonce_reused"}
    assert codes(check(documents(seen={"cpu_ms": 1}))) == {"nonce_reused"}
    other = {"nonce": "b" * 64}
    assert check(documents(allowed=other, seen=other)).verdict == "consistent"


def test_the_same_nonce_cannot_be_reissued_with_new_authorization_dates(
    check: Callable[..., HostVerification],
) -> None:
    assert check(documents()).verdict == "consistent"
    again = documents(allowed={"expires_at": stamp(NOW + 7200)})
    assert codes(check(again)) == {"nonce_reused"}


def test_legacy_nonce_entries_stay_spent(tmp_path: Path) -> None:
    given = documents()
    nonces = NonceLog(tmp_path / "nonces.sqlite3", clock=lambda: NOW)
    earlier = digest([sha256_hex(given.receipt), sha256_hex(given.observation or b"")])
    assert nonces.use(ALLOWED["nonce"], earlier)
    reviewed = verify_host(given, keyring=Keyring(KEYS), withdrawn=(), nonces=nonces, now=NOW + 30)
    assert codes(reviewed) == {"nonce_reused"}


def test_a_concurrent_expiry_applies_to_the_current_review(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "nonces.sqlite3"
    first, second = (NonceLog(path, clock=lambda: NOW) for _ in range(2))
    keys, end = Keyring(KEYS), NOW + 3600
    verify = keys.verify

    def checked(*args: Any, **kwargs: Any) -> Any:
        signed = verify(*args, **kwargs)
        if args[1] == "reviewer":
            second.expired(end, end)
        return signed

    monkeypatch.setattr(keys, "verify", checked)
    reviewed = verify_host(documents(), keyring=keys, withdrawn=(), nonces=first, now=NOW + 30)
    assert codes(reviewed) == {"authorization_expired"}


def test_documents_without_a_valid_signature_do_not_use_up_an_authorization(
    check: Callable[..., HostVerification],
) -> None:
    whole = documents()
    forged = json.loads(whole.observation or b"") | {"mac": "0" * 64}
    assert check(Documents(whole.receipt, whole.authorization, canonical_bytes(forged))).verdict == "refused"
    assert check(whole).verdict == "consistent"


def _race(path: str, number: int, gate: Any, answers: Any) -> None:
    name = f"run{number}"
    given = documents(receipt={"run_id": name}, seen={"run_id": name})
    nonces = NonceLog(Path(path), clock=lambda: NOW)
    gate.wait()
    result = verify_host(given, keyring=Keyring(KEYS), withdrawn=(), nonces=nonces, now=NOW + 30)
    answers.put((result.verdict, sorted(codes(result))))


def test_of_requests_at_the_same_moment_one_uses_the_authorization(tmp_path: Path) -> None:
    context = multiprocessing.get_context("fork")  # `spawn` looks for this module by a name that CI does not know
    gate, answers = context.Barrier(4), context.Queue()
    path = str(tmp_path / "nonces.sqlite3")
    NonceLog(Path(path), clock=lambda: NOW)
    processes = [context.Process(target=_race, args=(path, number, gate, answers)) for number in range(4)]
    for process in processes:
        process.start()
    found = sorted(answers.get(timeout=30) for _ in processes)
    for process in processes:
        process.join()
    assert found == [("consistent", []), *[("refused", ["nonce_reused"])] * 3]


# The set as a whole


def test_every_reason_is_reached_by_a_test_here() -> None:
    shown = set().union(*(expected for _, expected in PAIRS.values()))
    elsewhere = {"authorization_missing", "observation_missing", "authorization_withdrawn", "nonce_reused"}
    assert shown | elsewhere == set(CODES)


def test_a_thousand_records_give_the_same_answers_again(tmp_path: Path) -> None:
    """Prints how long they take. It asserts nothing about time."""
    cases = [({}, set()), *PAIRS.values()]
    given = []
    for number in range(1000):
        changes, _ = cases[number % len(cases)]
        nonce = sha256_hex(str(number).encode())
        changes = {**changes, "allowed": {"nonce": nonce, **changes.get("allowed", {})}}
        changes["seen"] = {"nonce": nonce, **changes.get("seen", {})}
        given.append(documents(**changes))
    outputs, taken = [], []
    for turn in range(2):
        nonces = NonceLog(tmp_path / f"{turn}.sqlite3", clock=lambda: NOW)
        said = []
        for item in given:
            began = time.perf_counter()
            said.append(verify_host(item, keyring=Keyring(KEYS), withdrawn=(), nonces=nonces, now=NOW + 30).canonical())
            taken.append((time.perf_counter() - began) * 1000)
        outputs.append(said)
    assert outputs[0] == outputs[1]
    taken.sort()
    print(json.dumps({"records": 1000, "median_ms": round(taken[1000], 2), "p99_ms": round(taken[1980], 2)}))
    verdicts = [json.loads(raw)["verdict"] for raw in outputs[0]]
    assert verdicts.count("consistent") == sum(number % len(cases) == 0 for number in range(1000))


# The command


@pytest.fixture
def signer(tmp_path: Path) -> Callable[[str, Json], Path]:
    """New Ed25519 keys for this test only. The command gets the public halves."""
    tool, listed = OpenSsl(), {}
    for name, role in (("operator", "operator"), ("reviewer", "reviewer")):
        secret = tmp_path / f"{name}.der"
        secret.touch(0o600)
        subprocess.run(
            ["/usr/bin/openssl", "genpkey", "-algorithm", "ed25519", "-outform", "DER", "-out", secret], check=True
        )
        public = subprocess.run(
            ["/usr/bin/openssl", "pkey", "-inform", "DER", "-in", secret, "-pubout", "-outform", "DER"],
            check=True, capture_output=True,
        ).stdout[-32:]  # fmt: skip
        listed[f"k-{name}"] = {"actor": f"{name}-1", "role": role, "ed25519": public.hex()}
    (tmp_path / "keys.json").write_text(json.dumps(listed))

    def make(name: str, body: Json) -> Path:
        path = tmp_path / f"{body['contract']}.json"
        path.write_bytes(canonical_bytes(tool.sign(f"k-{name}", tmp_path / f"{name}.der", body)))
        return path

    return make


def test_the_command_reads_public_keys_and_says_what_is_missing(
    signer: Callable[[str, Json], Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(time, "time", lambda: NOW + 30)
    register = TrustRegister(tmp_path / "register.sqlite3", clock=lambda: NOW)
    (tmp_path / "receipt.json").write_bytes(canonical_bytes(RECEIPT))
    allowed = signer("operator", ALLOWED)
    seen = signer("reviewer", SEEN | {"receipt_digest": digest(RECEIPT)})
    command = [
        "host-review", str(tmp_path / "receipt.json"), "--keys", str(tmp_path / "keys.json"), "--trust", str(tmp_path),
        "--nonces", str(tmp_path / "nonces.sqlite3"), "--trust-head",
    ]  # fmt: skip

    def call(head: str, *more: str) -> tuple[int, Json]:
        code = main([*command, head, *more])
        said = capsys.readouterr().out
        return code, json.loads(said) if said.startswith("{") else {}

    both = ("--authorization", str(allowed), "--observation", str(seen))
    code, result = call("none", "--authorization", str(allowed))
    assert (code, result["verdict"]) == (1, "pending")
    code, result = call("none", *both)
    assert (code, result["verdict"], result["qualifies"], result["integration"]) == (0, "consistent", False, "mock")
    head = register.note(
        Withdrawn(system="authority", node="host-record", identity=digest(ALLOWED)),
        actor="operator-1",
        reason="withdrawn",
    )
    code, result = call(head, *both)
    assert (code, result["verdict"]) == (1, "refused")
    assert call("none", *both)[0] != 0  # A register whose head nobody noted is not read.
    assert call("9" * 64, *both)[0] != 0
    assert "secret" not in Keyring({"k": Key("a", "operator", b"x" * 32)}).__repr__()
