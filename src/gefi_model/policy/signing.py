"""Authority signatures over grants, approvals, revocations and halt releases.

Two kinds of key. The registered key decides which one applies, never the document.

- `Key` is HMAC-SHA256 from the standard library. Whoever can verify can also sign, so a keyring that holds one stays
  inside the trusted host authority process and is never given to an agent, a model or a guest.
- `PublicKey` is Ed25519 and holds only the public half, so whoever verifies cannot sign. The check runs in an installed
  OpenSSL, because this package has no approved cryptography library. Without a usable OpenSSL the document is refused.

The envelope and the signed bytes are the same for both, and the same as in the Cloudflare connector.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import subprocess
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from gefi_model.canonical import canonical_bytes
from gefi_model.errors import ContractError
from gefi_model.policy.common import Denied, exact_keys

Role = Literal["issuer", "reviewer", "operator"]
Envelope = dict[str, Any]
_CONTEXT = b"gefi.model.authority-signature.v1\0"
_MAC, _SIGNATURE = re.compile(r"[0-9a-f]{64}"), re.compile(r"[0-9a-f]{128}")
_SPKI = bytes.fromhex("302a300506032b6570032100")  # DER header of an Ed25519 public key
_FIELD = 2**255 - 19
_SMALL_ORDER = {
    0,
    1,
    _FIELD - 1,
    int.from_bytes(bytes.fromhex("26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05"), "little"),
    int.from_bytes(bytes.fromhex("c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a"), "little"),
}
"""The y coordinates of the eight points of small order. OpenSSL accepts such a key, and one signature then fits
every document."""


@dataclass(frozen=True)
class Key:
    actor: str
    role: Role
    secret: bytes = field(repr=False)


@dataclass(frozen=True)
class PublicKey:
    """`raw` is the 32 byte Ed25519 public key."""

    actor: str
    role: Role
    raw: bytes


class OpenSsl:
    """Ed25519 through the `openssl` program at a fixed path. Its environment is empty and it reads no configuration."""

    def __init__(self, program: Path = Path("/usr/bin/openssl"), *, timeout: float = 5.0) -> None:
        self._program, self._timeout = program, timeout
        if not program.is_absolute():
            raise Denied("signature_tool_unavailable")
        found = re.match(rb"OpenSSL (\d+)\.", self._run("version").stdout)
        if found is None or int(found[1]) < 3:  # LibreSSL and OpenSSL 1 do not offer the same check.
            raise Denied("signature_tool_unavailable")
        # RFC 8032, 7.1, test 2. A program that answers yes to everything is not a verifier.
        public = bytes.fromhex("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c")
        signature = bytes.fromhex(
            "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
            "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"
        )
        if not self.verify(public, b"\x72", signature) or self.verify(public, b"\x73", signature):
            raise Denied("signature_tool_unavailable")

    def _run(self, *arguments: str) -> subprocess.CompletedProcess[bytes]:
        try:
            return subprocess.run(  # noqa: S603 - fixed program and arguments; everything else travels in files
                [str(self._program), *arguments],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=self._timeout,
                env={"OPENSSL_CONF": "/dev/null", "LC_ALL": "C"},
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise Denied("signature_tool_unavailable") from None

    def verify(self, public: bytes, message: bytes, signature: bytes) -> bool:
        """An unclear answer is a refusal of its own kind. It is never read as a yes."""
        with tempfile.TemporaryDirectory(prefix="gefi-signature-") as folder:
            paths = {name: Path(folder, name) for name in ("key", "message", "signature")}
            paths["key"].write_bytes(_SPKI + public)
            paths["message"].write_bytes(message)
            paths["signature"].write_bytes(signature)
            done = self._run(
                *("pkeyutl", "-verify", "-rawin", "-pubin", "-keyform", "DER", "-inkey", str(paths["key"])),
                *("-sigfile", str(paths["signature"]), "-in", str(paths["message"])),
            )
        answer = (done.returncode, done.stdout.strip())
        if answer == (0, b"Signature Verified Successfully"):
            return True
        if answer == (1, b"Signature Verification Failure"):
            return False
        raise Denied("signature_tool_unavailable")

    def sign(self, key_id: str, private_key: Path, body: object) -> Envelope:
        """For the authority side. `private_key` is a DER file that only its owner can read."""
        if private_key.stat().st_mode & 0o077:
            raise Denied("signature_invalid")
        with tempfile.TemporaryDirectory(prefix="gefi-signature-") as folder:
            message, signature = Path(folder, "message"), Path(folder, "signature")
            message.write_bytes(signed_bytes(key_id, body))
            done = self._run(
                *("pkeyutl", "-sign", "-rawin", "-keyform", "DER", "-inkey", str(private_key)),
                *("-in", str(message), "-out", str(signature)),
            )
            if done.returncode != 0 or not signature.is_file() or signature.stat().st_size != 64:
                raise Denied("signature_tool_unavailable")
            return {"body": body, "key_id": key_id, "mac": signature.read_bytes().hex()}


class Keyring:
    def __init__(
        self,
        keys: Mapping[str, Key | PublicKey],
        *,
        verifier: OpenSsl | None = None,
        public_only: Iterable[Role] = (),
    ) -> None:
        """`public_only` names the roles that have finished moving: an HMAC key for one of them is refused."""
        actors: dict[str, Role] = {}
        material: set[bytes] = set()
        strict = set(public_only)
        for key in keys.values():
            if isinstance(key, PublicKey):
                held = key.raw
                if not usable_key(held):
                    raise Denied("signature_invalid")
                if verifier is None:
                    raise Denied("signature_tool_unavailable")
            else:
                held = key.secret
                if len(held) < 32 or key.role in strict:
                    raise Denied("signature_invalid")
            if actors.setdefault(key.actor.casefold(), key.role) != key.role or held in material:
                raise Denied("role_separation_violated")
            material.add(held)
        self._keys, self._verifier = dict(keys), verifier

    def __repr__(self) -> str:
        return f"Keyring({sorted(self._keys)})"

    def verify(self, envelope: object, role: Role) -> tuple[str, Any]:
        """Return (actor, body) for a document signed by a key that holds `role`."""
        parts = exact_keys(envelope, ("body", "key_id", "mac"), "signature_invalid")
        key_id, mac = parts["key_id"], parts["mac"]
        key = self._keys.get(key_id) if isinstance(key_id, str) else None
        if key is None or not isinstance(mac, str):
            raise Denied("signature_invalid")
        try:
            message = signed_bytes(key_id, parts["body"])
        except ContractError:  # The body has no canonical form, so nobody can have signed it.
            raise Denied("signature_invalid") from None
        if not self._holds(key, message, mac):
            raise Denied("signature_invalid")
        if key.role != role:
            raise Denied("signer_role_denied")
        return key.actor, parts["body"]

    def _holds(self, key: Key | PublicKey, message: bytes, mac: str) -> bool:
        if isinstance(key, Key):
            return _MAC.fullmatch(mac) is not None and hmac.compare_digest(_mac(key, message), mac)
        if self._verifier is None:
            raise Denied("signature_tool_unavailable")
        return _SIGNATURE.fullmatch(mac) is not None and self._verifier.verify(key.raw, message, bytes.fromhex(mac))


def usable_key(raw: bytes) -> bool:
    """32 bytes, the one encoding of its point, and not of small order."""
    y = int.from_bytes(raw, "little") & (2**255 - 1)
    return len(raw) == 32 and y < _FIELD and y not in _SMALL_ORDER


def signed_bytes(key_id: str, body: object) -> bytes:
    """The key id is part of what is signed, so a signature does not fit under another id."""
    return _CONTEXT + key_id.encode() + b"\0" + canonical_bytes(body)


def _mac(key: Key, message: bytes) -> str:
    return hmac.new(key.secret, message, hashlib.sha256).hexdigest()


def sign(key_id: str, key: Key, body: object) -> Envelope:
    """HMAC. For the authority side and for tests. Nothing on the agent path imports this."""
    return {"body": body, "key_id": key_id, "mac": _mac(key, signed_bytes(key_id, body))}
