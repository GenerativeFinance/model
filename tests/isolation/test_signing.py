"""Ed25519 authority keys: the ledger's process can check a signature and cannot make one. All keys are throwaway."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from isolation.world import KEYS, NOW, World

from gefi_model.policy.common import Denied
from gefi_model.policy.ledger import Ledger
from gefi_model.policy.signing import Key, Keyring, OpenSsl, PublicKey, sign, signed_bytes

OPENSSL = Path("/usr/bin/openssl")
ORDER = 2**252 + 27742317777372353535851937790883648493
# RFC 8032, section 7.1: public key, message, signature.
VECTORS = {
    "test 2": (
        "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
        "72",
        "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
        "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00",
    ),
    "test 3": (
        "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
        "af82",
        "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac"
        "18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a",
    ),
    "test sha(abc)": (
        "ec172b93ad5e563bf4932c70e1245034c35467ef2efd4d64ebf819683467e2bf",
        "ddaf35a193617abacc417349ae20413112e6fa4e89a97ea20a9eeee64b55d39a"
        "2192992a274fc1a836ba3c23a3feebbd454d4423643ce80e2a9ac94fa54ca49f",
        "dc2a4459e7369633a52b1bf277839a00201009a3efbf3ecb69bea2186c26b589"
        "09351fc9ac90b3ecfdfbc7c66431e0303dca179c138ac17ad9bef1177331a704",
    ),
}
SMALL_ORDER = [
    "0100000000000000000000000000000000000000000000000000000000000000",
    "0100000000000000000000000000000000000000000000000000000000000080",
    "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
    "0000000000000000000000000000000000000000000000000000000000000000",
    "0000000000000000000000000000000000000000000000000000000000000080",
    "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05",
    "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc85",
    "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a",
    "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac03fa",
]


def _usable() -> bool:
    """Asks the program and not our own check of it. A fault in that check has to fail the tests, not skip them."""
    if not OPENSSL.exists():
        return False
    said = subprocess.run([str(OPENSSL), "version"], check=False, capture_output=True, text=True).stdout.split()
    return said[:1] == ["OpenSSL"] and int(said[1].split(".")[0]) >= 3


pytestmark = pytest.mark.skipif(not _usable(), reason="needs OpenSSL 3 at /usr/bin/openssl")


def refused(code: str, call: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
    with pytest.raises(Denied) as caught:
        call(*args, **kwargs)
    assert caught.value.code == code


def make_key(path: Path) -> bytes:
    """Write a new private key and return its public half."""
    base = [str(OPENSSL), "pkey", "-inform", "DER", "-in", str(path)]
    subprocess.run([str(OPENSSL), "genpkey", "-algorithm", "ed25519", "-outform", "DER", "-out", str(path)], check=True)
    path.chmod(0o600)
    return subprocess.run([*base, "-pubout", "-outform", "DER"], check=True, capture_output=True).stdout[-32:]


@pytest.fixture(scope="module")
def pair(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, bytes]:
    path = tmp_path_factory.mktemp("authority") / "reviewer.der"
    return path, make_key(path)


@pytest.fixture(scope="module")
def tool() -> OpenSsl:
    return OpenSsl(OPENSSL)


@pytest.fixture
def ring(pair: tuple[Path, bytes], tool: OpenSsl) -> Keyring:
    held: dict[str, Key | PublicKey] = {
        "k-new": PublicKey("reviewer-1", "reviewer", pair[1]),
        "k-issuer": KEYS["k-issuer"],
    }
    return Keyring(held, verifier=tool, public_only=("reviewer",))


@pytest.mark.parametrize("vector", VECTORS.values(), ids=list(VECTORS))
def test_published_vectors(tool: OpenSsl, vector: tuple[str, str, str]) -> None:
    public, message, signature = map(bytes.fromhex, vector)
    assert tool.verify(public, message, signature)
    for changed in (signature[:-1] + bytes([signature[-1] ^ 1]), bytes([signature[0] ^ 1]) + signature[1:]):
        assert not tool.verify(public, message, changed)
    assert not tool.verify(public, message + b"x", signature)


def test_a_signature_has_only_one_form(tool: OpenSsl) -> None:
    """S + L solves the same equation. RFC 8032 refuses it, so nobody can make a second signature from the first."""
    public, message, signature = map(bytes.fromhex, VECTORS["test 3"])
    twin = int.from_bytes(signature[32:], "little") + ORDER
    assert not tool.verify(public, message, signature[:32] + twin.to_bytes(32, "little"))


@pytest.mark.parametrize("raw", SMALL_ORDER)
def test_a_key_that_fits_every_document_is_refused(tool: OpenSsl, raw: str) -> None:
    refused("signature_invalid", Keyring, {"k": PublicKey("a", "issuer", bytes.fromhex(raw))}, verifier=tool)


def test_control_openssl_alone_accepts_such_a_key(tool: OpenSsl) -> None:
    forged = bytes.fromhex(SMALL_ORDER[0]) + bytes(32)
    assert tool.verify(bytes.fromhex(SMALL_ORDER[0]), b"any document", forged)


@pytest.mark.parametrize(
    "raw", [b"", b"\x09" * 31, b"\x09" * 33, *((2**255 - 19 + n).to_bytes(32, "little") for n in (0, 9))]
)
def test_a_key_with_another_length_or_encoding_is_refused(tool: OpenSsl, raw: bytes) -> None:
    refused("signature_invalid", Keyring, {"k": PublicKey("a", "issuer", raw)}, verifier=tool)


def test_signing_and_checking(pair: tuple[Path, bytes], tool: OpenSsl, ring: Keyring) -> None:
    envelope = tool.sign("k-new", pair[0], {"subject": "a"})
    assert ring.verify(envelope, "reviewer") == ("reviewer-1", {"subject": "a"})
    refused("signer_role_denied", ring.verify, envelope, "operator")
    for change in (
        {"body": {"subject": "b"}},
        {"key_id": "k-issuer"},
        {"key_id": "unknown"},
        {"mac": envelope["mac"].upper()},
        {"mac": envelope["mac"][:64]},
        {"mac": envelope["mac"] + "00"},
        {"mac": None},
    ):
        refused("signature_invalid", ring.verify, envelope | change, "reviewer")
    refused("signature_invalid", ring.verify, envelope | {"alg": "none"}, "reviewer")


def test_a_signature_does_not_fit_under_another_key_id(pair: tuple[Path, bytes], tool: OpenSsl) -> None:
    """The same public key was registered under a new id. What was signed for the old one is void."""
    envelope = tool.sign("k-old", pair[0], {"subject": "a"})
    later = Keyring({"k-new": PublicKey("reviewer-1", "reviewer", pair[1])}, verifier=tool)
    refused("signature_invalid", later.verify, envelope | {"key_id": "k-new"}, "reviewer")


def test_the_public_half_is_no_secret_for_the_other_kind(pair: tuple[Path, bytes], ring: Keyring) -> None:
    """The classic confusion: use the published key as an HMAC secret."""
    forged = sign("k-new", Key("reviewer-1", "reviewer", pair[1]), {"subject": "a"})
    refused("signature_invalid", ring.verify, forged, "reviewer")
    refused("signature_invalid", ring.verify, forged | {"mac": forged["mac"] * 2}, "reviewer")


def test_no_fallback_and_no_way_back(pair: tuple[Path, bytes], tool: OpenSsl) -> None:
    public = PublicKey("reviewer-1", "reviewer", pair[1])
    refused("signature_tool_unavailable", Keyring, {"k": public})
    refused("signature_invalid", Keyring, KEYS, verifier=tool, public_only=("reviewer",))
    refused(
        "role_separation_violated",
        Keyring,
        {"a": public, "b": PublicKey("someone-else", "reviewer", pair[1])},
        verifier=tool,
    )
    refused(
        "role_separation_violated", Keyring, {"a": public, "b": Key("Reviewer-1", "issuer", b"1" * 32)}, verifier=tool
    )


def _program(path: Path, body: str) -> Path:
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return path


@pytest.mark.parametrize(
    "body",
    [
        "echo LibreSSL 3.3.6",
        "echo OpenSSL 1.1.1w",
        "echo nothing",
        "case $1 in version) echo OpenSSL 3.0.0;; *) echo Signature Verified Successfully;; esac",
        "case $1 in version) echo OpenSSL 3.0.0;; *) echo Signature Verification Failure; exit 1;; esac",
        "case $1 in version) echo OpenSSL 3.0.0;; *) echo Signature Verified Successfully; exit 1;; esac",
        "case $1 in version) echo OpenSSL 3.0.0;; *) exit 0;; esac",
        "sleep 5",
        f'case $1 in version) echo LibreSSL 3.3.6;; *) exec {OPENSSL} "$@";; esac',
    ],
)
def test_a_program_that_is_too_old_or_answers_wrongly_is_not_used(tmp_path: Path, body: str) -> None:
    refused("signature_tool_unavailable", OpenSsl, _program(tmp_path / "openssl", body), timeout=0.5)


def test_a_missing_program_and_a_search_path_are_refused(tmp_path: Path) -> None:
    refused("signature_tool_unavailable", OpenSsl, tmp_path / "absent")
    refused("signature_tool_unavailable", OpenSsl, Path("openssl"))


def test_a_program_that_breaks_later_refuses_and_is_recorded(tmp_path: Path, pair: tuple[Path, bytes]) -> None:
    program = _program(tmp_path / "openssl", f'exec {OPENSSL} "$@"')
    broken = OpenSsl(program)
    ring = Keyring({"k-new": PublicKey("issuer-1", "issuer", pair[1])}, verifier=broken)
    ledger = Ledger(tmp_path / "ledger.sqlite3", ring, clock=lambda: NOW)
    program.unlink()
    ledger.engage_halt()
    envelope = {"body": {}, "key_id": "k-new", "mac": "0" * 128}
    refused("signature_tool_unavailable", ledger.revoke_grant, envelope)
    assert ledger.audit_records()[-1]["reason"] == "signature_tool_unavailable"


@pytest.mark.parametrize(
    "answer",
    ["exit 0", "echo Signature Verified Successfully; exit 1", "echo Signature Verification Failure", "exit 3"],
)
def test_an_unclear_answer_is_neither_yes_nor_no(tmp_path: Path, pair: tuple[Path, bytes], answer: str) -> None:
    marker = tmp_path / "broken"
    program = _program(tmp_path / "openssl", f'if [ -e {marker} ]; then {answer}; exit; fi; exec {OPENSSL} "$@"')
    tool = OpenSsl(program)
    ring = Keyring({"k": PublicKey("a", "issuer", pair[1])}, verifier=tool)
    envelope = tool.sign("k", pair[0], {})
    marker.touch()
    refused("signature_tool_unavailable", ring.verify, envelope, "issuer")


def test_an_hmac_document_with_another_alphabet_is_refused() -> None:
    envelope = {"body": {}, "key_id": "k-issuer", "mac": "\u00e9" * 64}
    refused("signature_invalid", Keyring(KEYS).verify, envelope, "issuer")


def test_the_program_gets_no_environment_and_no_body_in_its_arguments(
    tmp_path: Path, pair: tuple[Path, bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LD_PRELOAD_CANARY", "leak")
    note = tmp_path / "seen"
    seen = OpenSsl(_program(tmp_path / "openssl", f'echo "$@" >> {note}; env >> {note}; exec {OPENSSL} "$@"'))
    ring = Keyring({"k-new": PublicKey("a", "issuer", pair[1])}, verifier=seen)
    ring.verify(seen.sign("k-new", pair[0], {"canary": "CANARY-51"}), "issuer")
    assert "CANARY" not in note.read_text()
    assert "OPENSSL_CONF=/dev/null" in note.read_text()


def test_a_private_key_that_others_can_read_is_not_used(tmp_path: Path, tool: OpenSsl) -> None:
    path = tmp_path / "key.der"
    make_key(path)
    path.chmod(0o640)
    refused("signature_invalid", tool.sign, "k", path, {})


def test_a_reviewer_who_moved_approves_a_run(tmp_path: Path, pair: tuple[Path, bytes], tool: OpenSsl) -> None:
    """The issuer and the operator still use HMAC. An approval with the reviewer's old key is refused."""
    world = World(tmp_path)
    keys: dict[str, Key | PublicKey] = {name: key for name, key in KEYS.items() if key.role != "reviewer"}
    keys["k-reviewer"] = PublicKey("reviewer-1", "reviewer", pair[1])
    world.ledger = Ledger(world.path, Keyring(keys, verifier=tool, public_only=("reviewer",)), clock=lambda: world.now)
    world.broker._ledger = world.ledger
    world.start()
    grant = world.register()
    world.invoke(grant, "patch_propose", path="app/main.py", content="print(2)\n")
    body = world.approval_body(grant, world.candidate(grant))
    refused("signature_invalid", world.approve, body)
    world.ledger.record_approval(tool.sign("k-reviewer", pair[0], body))
    assert world.invoke(grant, "test_execute", command="unit-tests", candidate_digest=world.candidate(grant))[
        "ticket_id"
    ]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
def test_nodes_crypto_reads_the_same_signature(pair: tuple[Path, bytes], tool: OpenSsl) -> None:
    """The connector signs and checks the same bytes in the same envelope."""
    body = {"b": [1, None], "a": "é"}
    envelope = tool.sign("k-new", pair[0], body)
    script = """
      const c = require("node:crypto"), t = JSON.parse(require("fs").readFileSync(0));
      const key = c.createPublicKey({ key: Buffer.from(t.key, "hex"), format: "der", type: "spki" });
      process.stdout.write(String(c.verify(null, Buffer.from(t.message, "hex"), key, Buffer.from(t.mac, "hex"))));
    """
    given = {
        "key": "302a300506032b6570032100" + pair[1].hex(),
        "message": signed_bytes("k-new", body).hex(),
        "mac": envelope["mac"],
    }
    done = subprocess.run(["node", "-e", script], input=json.dumps(given), capture_output=True, text=True, check=True)
    assert done.stdout == "true"
