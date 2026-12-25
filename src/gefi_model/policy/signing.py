"""Authority signatures over grants, approvals, revocations and halt releases.

HMAC-SHA256 with one key per authority identity. It uses only the standard library, and it has one important limit:
whoever can verify can also sign. The keyring therefore stays inside the trusted host authority process and is never
given to an agent, a model or a guest. A deployment where verifier and signer are different trust domains needs
asymmetric signatures; `Keyring.verify` is the single place to change.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from gefi_model.canonical import canonical_bytes
from gefi_model.errors import ContractError
from gefi_model.policy.common import Denied, exact_keys

Role = Literal["issuer", "reviewer", "operator"]
Envelope = dict[str, Any]
_CONTEXT = b"gefi.model.authority-signature.v1\0"


@dataclass(frozen=True)
class Key:
    actor: str
    role: Role
    secret: bytes = field(repr=False)


class Keyring:
    def __init__(self, keys: Mapping[str, Key]) -> None:
        actors: dict[str, Role] = {}
        secrets: set[bytes] = set()
        for key in keys.values():
            if len(key.secret) < 32:
                raise Denied("signature_invalid")
            if actors.setdefault(key.actor.casefold(), key.role) != key.role or key.secret in secrets:
                raise Denied("role_separation_violated")
            secrets.add(key.secret)
        self._keys = dict(keys)

    def __repr__(self) -> str:
        return f"Keyring({sorted(self._keys)})"

    def verify(self, envelope: object, role: Role) -> tuple[str, Any]:
        """Return (actor, body) for a document signed by a key that holds `role`."""
        parts = exact_keys(envelope, ("body", "key_id", "mac"), "signature_invalid")
        key_id, mac = parts["key_id"], parts["mac"]
        key = self._keys.get(key_id) if isinstance(key_id, str) else None
        if key is None or not isinstance(mac, str) or not mac.isascii():
            raise Denied("signature_invalid")
        try:
            expected = _mac(key, key_id, parts["body"])
        except ContractError:  # The body has no canonical form, so nobody can have signed it.
            raise Denied("signature_invalid") from None
        if not hmac.compare_digest(expected, mac):
            raise Denied("signature_invalid")
        if key.role != role:
            raise Denied("signer_role_denied")
        return key.actor, parts["body"]


def _mac(key: Key, key_id: str, body: object) -> str:
    return hmac.new(key.secret, _CONTEXT + key_id.encode() + b"\0" + canonical_bytes(body), hashlib.sha256).hexdigest()


def sign(key_id: str, key: Key, body: object) -> Envelope:
    """For the authority side and for tests. Nothing on the agent path imports this."""
    return {"body": body, "key_id": key_id, "mac": _mac(key, key_id, body)}
