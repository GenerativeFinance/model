"""Compares the receipt of a machine with what somebody saw on the host. Step 16 of policy/vm-qualification.md.

Three documents come from three places. The runner wrote the receipt. An operator signed, before the run, what may run
where. An observer named by the operator signed what the host showed. The observer is neither the operator nor the
builder, and does not use the runner to look.

This reads files. It starts no machine and asks no host, so a missing document leaves the result `pending`. `consistent`
means that the three agree. It qualifies nothing: that is a reviewer's decision, and a changed host voids it.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal

from pydantic import Field, ValidationError

from gefi_model.canonical import canonical_bytes, digest, sha256_hex, strict_loads
from gefi_model.config import Settings
from gefi_model.contracts import Contract, Integration
from gefi_model.contracts.common import Count, Digest, GitSha, Identifier, Model, Positive, Timestamp
from gefi_model.errors import ContractError
from gefi_model.ops.common import ChainStore, Refused, outside_git
from gefi_model.ops.trust import TrustRegister, withdrawals
from gefi_model.policy.common import Denied, exact_keys
from gefi_model.policy.ledger import seconds
from gefi_model.policy.signing import Keyring, OpenSsl, PublicKey
from gefi_model.runner.boundary import ENDED, SLACK_MS
from gefi_model.runner.evidence import RECEIPT

MAX_RECEIPT_BYTES = 4 * 1024 * 1024
MAX_RECORD_BYTES = 64 * 1024
CLOCK_SECONDS = 5
"""How far the clock of the observer and the one of the runner may differ. Both write whole seconds."""
MAX_AGE_SECONDS = 3600
"""How long after the end of a run an observer may look. Later, something else can have cleaned up."""

_STOPPED = {"wall_exceeded", "cpu_exceeded", "memory_exceeded"}

CODES = {
    "authorization_expired": "The run or this check lies outside the time that the operator allowed.",
    "authorization_malformed": "The authorization is not one closed, valid document.",
    "authorization_missing": "No operator has authorized this run.",
    "authorization_withdrawn": "The authorization, or a record that belongs to it, was withdrawn.",
    "boot_mismatch": "The host was started again, or it is another boot than the authorized one.",
    "cleanup_incomplete": "Something of the run was left on the host.",
    "host_mismatch": "The observation is about another host.",
    "image_mismatch": "The image is not the authorized one.",
    "limit_mismatch": "A limit on the host is not the authorized one.",
    "limit_passed": "The run used more than it was allowed to.",
    "machine_mismatch": "The machine or its launcher is not the authorized one.",
    "machine_not_ended": "The machine, or a process of it, was still there.",
    "network_present": "The machine had a network device or a connection.",
    "nonce_mismatch": "The observation belongs to another authorization.",
    "nonce_reused": "This authorization was already used for other documents.",
    "observation_contradictory": "The observation says two things that cannot both be true.",
    "observation_malformed": "The observation is not one closed, valid document.",
    "observation_missing": "Nobody has recorded what the host showed.",
    "observation_stale": "The observer looked before the run ended, too long after it, or in the future.",
    "observer_not_authorized": "The operator did not name this observer.",
    "observer_not_independent": "The observer is also the builder.",
    "receipt_malformed": "The receipt is not one closed document of a finished run.",
    "receipt_mismatch": "The observation is about another receipt, run or end.",
    "schema_unknown": "The version of a document is not known here.",
    "signature_invalid": "A signature is missing, wrong, or of a key without the needed role.",
    "source_mismatch": "The runner was not built from the authorized commit.",
    "times_mismatch": "The host and the receipt disagree about when the run was.",
    "writable_path_mismatch": "The guest could write to other places than the authorized ones.",
}


GuestPath = Annotated[str, Field(pattern=r"^/[A-Za-z0-9._/-]{0,127}$(?!\n)")]


class HostLimits(Model):
    memory_mb: Positive
    cpu_seconds: Positive
    wall_seconds: Positive
    processes: Positive


class HostRunAuthorization(Contract):
    """What an operator allows, once. It travels in a signed envelope and is made before the run."""

    CONTRACT: ClassVar[str] = "gefi.model.host-run-authorization.v1"
    contract: Literal["gefi.model.host-run-authorization.v1"] = "gefi.model.host-run-authorization.v1"

    nonce: Digest = Field(description="Random and new for every run.")
    host_id: Identifier
    boot_id: Identifier = Field(description="Of the running host. A restart needs a new authorization.")
    source_commit: GitSha
    machine_digest: Digest
    launcher_digest: Digest
    image_digest: Digest
    built_by: Identifier
    observer: Identifier
    limits: HostLimits
    writable_paths: Annotated[tuple[GuestPath, ...], Field(max_length=16)] = Field(
        description="Every place in the guest that its command may write to."
    )
    not_before: Timestamp
    expires_at: Timestamp
    integration: Integration


class HostObservation(Contract):
    """What an observer read from the host itself. It travels in a signed envelope."""

    CONTRACT: ClassVar[str] = "gefi.model.host-observation.v1"
    contract: Literal["gefi.model.host-observation.v1"] = "gefi.model.host-observation.v1"

    nonce: Digest
    receipt_digest: Digest
    run_id: Identifier
    host_id: Identifier
    boot_id_before: Identifier
    boot_id_after: Identifier
    source_commit: GitSha
    machine_digest: Digest
    launcher_digest: Digest
    image_digest: Digest
    limits: HostLimits = Field(description="As the host enforced them, and not as somebody asked for them.")
    cpu_ms: Count
    peak_memory_bytes: Count
    writable_paths: Annotated[tuple[GuestPath, ...], Field(max_length=64)]
    network: Literal["absent", "present"]
    network_devices: Count
    started_at: Timestamp
    ended_at: Timestamp
    observed_at: Timestamp
    end_state: Identifier
    machine: Literal["gone", "present"]
    processes_left: Count
    cleanup: Literal["complete", "incomplete"]
    disks_left: Count
    folders_left: Count
    integration: Integration


class HostCheck(Model):
    check: Identifier
    status: Literal["passed", "failed", "not_run"]
    codes: tuple[Identifier, ...]


class HostVerification(Contract):
    """The result. It names digests and reasons, and nothing else of the documents."""

    CONTRACT: ClassVar[str] = "gefi.model.host-verification.v1"
    contract: Literal["gefi.model.host-verification.v1"] = "gefi.model.host-verification.v1"

    receipt_sha256: Digest
    authorization_sha256: Digest | None
    observation_sha256: Digest | None
    verdict: Literal["consistent", "refused", "pending"]
    checks: tuple[HostCheck, ...]
    evidence_class: Literal["synthetic", "observed_host"]
    integration: Integration
    qualifies: Literal[False] = Field(
        default=False, description="A reviewer qualifies a machine. A command never does."
    )


@dataclass(frozen=True)
class Documents:
    """The bytes as they were handed over. None means that nobody supplied the document."""

    receipt: bytes
    authorization: bytes | None = None
    observation: bytes | None = None


class NonceLog(ChainStore):
    """Which documents each authorization was used for. It belongs to the operator and stays outside the runner."""

    def use(self, nonce: str, documents: str) -> bool:
        """False when the authorization was used for other documents. Two callers at once cannot both be first."""
        return self.review(0, binding=(nonce, documents))[1]

    def later(self, now: int) -> int:
        """The time to judge by. A clock that went back makes nothing valid again that this file saw expire."""
        return max([now, *(int(entry["expired_by"]) for entry in self.entries() if "expired_by" in entry)])

    def expired(self, end: int, now: int) -> None:
        """Remember that somebody asked after this end. Asking again adds nothing."""
        self.review(now, end=end)

    def review(self, now: int, *, end: int | None = None, binding: tuple[str, str] | None = None) -> tuple[int, bool]:
        """Check time and nonce against one verified snapshot and append under the same lock."""
        if end is None and binding is None:
            return self.later(now), True
        nonce, documents = binding or (None, None)
        with self.write() as conn:
            expired_by, previous_documents = 0, None
            for _, entry in self.walk(conn):
                if "expired_by" in entry:
                    expired_by = max(expired_by, int(entry["expired_by"]))
                if nonce is not None and entry.get("nonce") == nonce:
                    previous_documents = entry["documents"]
            now = max(now, expired_by)
            if end is not None and expired_by < end <= now:
                seq, previous = self.last(conn)
                self.add(conn, {"seq": seq + 1, "previous": previous, "expired_by": now})
            if nonce is not None and previous_documents is None:
                seq, previous = self.last(conn)
                self.add(conn, {"seq": seq + 1, "previous": previous, "nonce": nonce, "documents": documents})
            return now, previous_documents is None or previous_documents == documents


class _Broken(Exception):
    """A document that cannot be read any further."""


def _body(raw: bytes, limit: int, malformed: str) -> Any:
    if len(raw) > limit:
        raise _Broken(malformed)
    try:
        return strict_loads(raw)  # It refuses a name that is there twice.
    except ContractError:
        raise _Broken(malformed) from None


def _signed[T: Contract](raw: bytes, kind: type[T], role: Any, keyring: Keyring, malformed: str) -> tuple[str, T, str]:
    envelope = _body(raw, MAX_RECORD_BYTES, malformed)
    try:
        actor, body = keyring.verify(envelope, role)
    except Denied as error:
        if error.code == "signature_tool_unavailable":
            raise
        raise _Broken("signature_invalid") from None
    if isinstance(body, dict) and body.get("contract") != kind.CONTRACT:
        raise _Broken("schema_unknown")
    try:
        parsed = kind.model_validate_json(canonical_bytes(body))
    except ValidationError:
        raise _Broken(malformed) from None
    return actor, parsed, digest(body)


def _receipt(raw: bytes) -> dict[str, Any]:
    """The few fields that are compared here. `verify_run` compares the others with the ledger."""
    body = _body(raw, MAX_RECEIPT_BYTES, "receipt_malformed")
    if not isinstance(body, dict):
        raise _Broken("receipt_malformed")
    if body.get("contract") != RECEIPT:
        raise _Broken("schema_unknown")
    try:
        usage = body["usage"]
        whole = (
            all(isinstance(body[name], str) for name in ("run_id", "image_digest", "started_at", "finished_at"))
            and body["state"] in {"exited", *ENDED}
            and type(body["synthetic"]) is bool
            and all(value is None or type(value) is int for value in (usage["cpu_ms"], usage["peak_memory_bytes"]))
            and seconds(body["started_at"]) <= seconds(body["finished_at"])
        )
    except (ContractError, KeyError, TypeError, ValueError):
        whole = False
    if not whole:  # A run that was refused before its start has none of this. There is nothing to compare then.
        raise _Broken("receipt_malformed")
    return body


def _contradictions(seen: HostObservation) -> Iterator[str]:
    left = seen.disks_left + seen.folders_left
    if (
        (seen.network == "absent") != (seen.network_devices == 0)
        or (seen.machine == "gone" and seen.processes_left > 0)
        or (seen.cleanup == "complete") != (left == 0)
        or seconds(seen.started_at) > seconds(seen.ended_at)
    ):
        yield "observation_contradictory"


COMPARED = ("observer", "binding", "place", "source", "machine", "image", "limits", "paths", "network", "time", "end", "cleanup", "nonce")  # fmt: skip  # noqa: E501


def _compare(
    receipt: dict[str, Any],
    allowed: HostRunAuthorization,
    seen: HostObservation,
    observer: str,
    now: int,
) -> Iterator[tuple[str, list[str]]]:
    def codes(*findings: tuple[bool, str]) -> list[str]:
        return [code for wrong, code in findings if wrong]

    yield (
        "observer",
        codes(
            (observer != allowed.observer, "observer_not_authorized"),
            (observer.casefold() == allowed.built_by.casefold(), "observer_not_independent"),
        ),
    )
    yield (
        "binding",
        codes(
            (seen.nonce != allowed.nonce, "nonce_mismatch"),
            ((seen.receipt_digest, seen.run_id) != (digest(receipt), receipt["run_id"]), "receipt_mismatch"),
        ),
    )
    yield (
        "place",
        codes(
            (seen.host_id != allowed.host_id, "host_mismatch"),
            ({seen.boot_id_before, seen.boot_id_after} != {allowed.boot_id}, "boot_mismatch"),
        ),
    )
    yield "source", codes((seen.source_commit != allowed.source_commit, "source_mismatch"))
    same = (seen.machine_digest, seen.launcher_digest) == (allowed.machine_digest, allowed.launcher_digest)
    yield "machine", codes((not same, "machine_mismatch"))
    images = {seen.image_digest, receipt["image_digest"], allowed.image_digest}
    yield "image", codes((len(images) != 1, "image_mismatch"))
    began, ended = seconds(seen.started_at), seconds(seen.ended_at)
    limits, usage = allowed.limits, receipt["usage"]
    passed = (
        max(seen.cpu_ms, usage["cpu_ms"] or 0) > limits.cpu_seconds * 1000 + SLACK_MS
        or max(seen.peak_memory_bytes, usage["peak_memory_bytes"] or 0) > limits.memory_mb * 1024 * 1024
        or ended - began > limits.wall_seconds + CLOCK_SECONDS
    )
    # A run that was stopped at a limit has passed it. Its receipt says so.
    yield (
        "limits",
        codes((seen.limits != limits, "limit_mismatch"), (passed and receipt["state"] not in _STOPPED, "limit_passed")),
    )
    yield (
        "paths",
        codes(
            (sorted(seen.writable_paths) != sorted(allowed.writable_paths), "writable_path_mismatch"),
        ),
    )
    yield "network", codes((seen.network != "absent" or seen.network_devices > 0, "network_present"))
    looked = seconds(seen.observed_at)
    near = abs(began - seconds(receipt["started_at"])), abs(ended - seconds(receipt["finished_at"]))
    yield (
        "time",
        codes(
            (began < seconds(allowed.not_before), "authorization_expired"),
            (max(near) > CLOCK_SECONDS, "times_mismatch"),
            (not ended <= looked <= min(ended + MAX_AGE_SECONDS, now), "observation_stale"),
        ),
    )
    yield (
        "end",
        codes(
            (seen.end_state != receipt["state"], "receipt_mismatch"),
            (seen.machine != "gone" or seen.processes_left > 0, "machine_not_ended"),
        ),
    )
    yield (
        "cleanup",
        codes((seen.cleanup != "complete" or seen.disks_left + seen.folders_left > 0, "cleanup_incomplete")),
    )


def verify_host(
    documents: Documents, *, keyring: Keyring, withdrawn: Collection[str], nonces: NonceLog, now: int
) -> HostVerification:
    """`withdrawn` holds the digests of the trust register, read with a head that was noted elsewhere."""
    checks: list[HostCheck] = []

    def note(name: str, codes: Collection[str], status: Literal["passed", "failed", "not_run"] | None = None) -> None:
        checks.append(HostCheck(check=name, status=status or ("failed" if codes else "passed"), codes=tuple(codes)))

    receipt = allowed = seen = None
    observer, authorization_id = "", ""
    authorization_error, observation_error = None, None
    try:
        receipt = _receipt(documents.receipt)
        note("receipt", ())
    except _Broken as error:
        note("receipt", (str(error),))
    identities = {digest(receipt)} if receipt else set()
    if documents.authorization is not None:
        try:
            _, allowed, authorization_id = _signed(
                documents.authorization, HostRunAuthorization, "operator", keyring, "authorization_malformed"
            )
            identities |= {authorization_id, allowed.machine_digest, allowed.launcher_digest, allowed.image_digest}
        except _Broken as error:
            authorization_error = str(error)
    if documents.observation is not None:
        try:
            observer, seen, identity = _signed(
                documents.observation, HostObservation, "reviewer", keyring, "observation_malformed"
            )
            identities.add(identity)
        except _Broken as error:
            observation_error = str(error)
    binding = None
    if receipt and allowed and seen:
        used = digest([authorization_id, sha256_hex(documents.receipt), sha256_hex(documents.observation or b"")])
        binding = (allowed.nonce, used)
    end = seconds(allowed.expires_at) if allowed is not None else None
    now, first_use = nonces.review(now, end=end, binding=binding)
    if allowed is not None and end is not None:
        valid = seconds(allowed.not_before) <= now < end
        note("authorization", () if valid else ("authorization_expired",))
    elif authorization_error is not None:
        note("authorization", (authorization_error,))
    else:
        note("authorization", ("authorization_missing",), "not_run")
    if seen is not None:
        note("observation", tuple(_contradictions(seen)))
    elif observation_error is not None:
        note("observation", (observation_error,))
    else:
        note("observation", ("observation_missing",), "not_run")
    note("withdrawal", ("authorization_withdrawn",) if identities & set(withdrawn) else ())
    mock = True
    if receipt and allowed and seen:
        mock = receipt["synthetic"] is not False or Integration.MOCK in (allowed.integration, seen.integration)
        for name, codes in _compare(receipt, allowed, seen, observer, now):
            note(name, codes)
        note("nonce", () if first_use else ("nonce_reused",))
    else:
        for name in COMPARED:
            note(name, (), "not_run")
    failed = any(check.status == "failed" for check in checks)
    absent = documents.authorization is None or documents.observation is None
    return HostVerification(
        receipt_sha256=sha256_hex(documents.receipt),
        authorization_sha256=None if documents.authorization is None else sha256_hex(documents.authorization),
        observation_sha256=None if documents.observation is None else sha256_hex(documents.observation),
        verdict="refused" if failed else "pending" if absent else "consistent",
        checks=tuple(checks),
        evidence_class="synthetic" if mock else "observed_host",
        integration=Integration.MOCK if mock else Integration.INTEGRATED,
    )


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("receipt", type=Path, help="the receipt of the run")
    parser.add_argument("--authorization", type=Path, help="signed by the operator before the run")
    parser.add_argument("--observation", type=Path, help="signed by the observer after the run")
    parser.add_argument("--keys", type=Path, required=True, help="public Ed25519 keys. Secret keys are never read")
    parser.add_argument("--trust", type=Path, required=True, help="folder of the trust register")
    parser.add_argument("--trust-head", required=True, help="register head from your own note, or `none`")
    parser.add_argument("--nonces", type=Path, required=True, help="the operator's file of used authorizations")


def run(args: argparse.Namespace, _: Settings) -> int:
    """Exit code 0 only if the documents agree. `pending` and `refused` give 1, and the output says which one."""
    if not (args.trust / "register.sqlite3").is_file():
        raise Refused("state_missing")
    register = TrustRegister(args.trust / "register.sqlite3", clock=lambda: int(time.time()))
    entries = register.checked(None if args.trust_head == "none" else args.trust_head)
    result = verify_host(
        Documents(
            _read(args.receipt),
            None if args.authorization is None else _read(args.authorization),
            None if args.observation is None else _read(args.observation),
        ),
        keyring=public_keys(_read(args.keys)),
        withdrawn={item.identity for item in withdrawals(entries)},
        nonces=NonceLog(outside_git(args.nonces), clock=lambda: int(time.time())),
        now=int(time.time()),
    )
    sys.stdout.write(result.model_dump_json(indent=2) + "\n")
    return int(result.verdict != "consistent")


def _read(path: Path) -> bytes:
    """Never more than the largest document, so a huge file ends as a document that is too long."""
    with path.open("rb") as file:
        return file.read(MAX_RECEIPT_BYTES + 1)


def public_keys(raw: bytes) -> Keyring:
    """`{"key id": {"actor": "...", "role": "operator", "ed25519": "64 hex digits"}}`"""
    try:
        listed = strict_loads(raw)
        keys = {}
        for name, item in listed.items():
            parts = exact_keys(item, ("actor", "ed25519", "role"), "signature_invalid")
            if parts["role"] not in ("operator", "reviewer") or not isinstance(parts["actor"], str):
                raise Denied("signature_invalid")
            keys[name] = PublicKey(parts["actor"], parts["role"], bytes.fromhex(parts["ed25519"]))
    except (ContractError, AttributeError, TypeError, ValueError):
        raise Denied("signature_invalid") from None
    return Keyring(keys, verifier=OpenSsl())
