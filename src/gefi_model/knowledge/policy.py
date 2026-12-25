"""Roles and rights. Authentication belongs to the caller; this module only separates duties."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from gefi_model.canonical import digest
from gefi_model.errors import PolicyError
from gefi_model.knowledge.contracts import Right

R = Right
# Same prerequisites as the product. Embedding builds an index, and export hands content to someone else.
REQUIRES: dict[str, tuple[Right, ...]] = {
    "storage": (R.STORAGE,),
    "index": (R.STORAGE, R.INDEX),
    "embedding": (R.STORAGE, R.INDEX),
    "rag": (R.STORAGE, R.INDEX, R.RAG),
    "retrieval": (R.STORAGE, R.INDEX, R.RAG),
    "commercial": (R.STORAGE, R.COMMERCIAL),
    "training": (R.STORAGE, R.TRAINING),
    "redistribution": (R.STORAGE, R.REDISTRIBUTION),
    "export": (R.STORAGE, R.REDISTRIBUTION),
}
Role = Literal["producers", "verifiers", "reviewers", "rights_officers"]
ROLES: tuple[Role, ...] = ("producers", "verifiers", "reviewers", "rights_officers")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+#-]{0,127}")


class Refused(PolicyError):
    """A refusal with a stable code. Neither the code nor the detail carries submitted text."""

    def __init__(self, code: str, **detail: str | int) -> None:
        super().__init__(code, code.replace("_", " "), detail=dict(detail))


def require(condition: object, code: str, **detail: str | int) -> None:
    if not condition:
        raise Refused(code, **detail)


def identifier(value: str, code: str = "identifier_invalid") -> str:
    require(isinstance(value, str) and _ID.fullmatch(value), code)
    return value


def digest_of(value: str) -> str:
    """Audit records hold digests, so nothing else may be passed in their place."""
    require(isinstance(value, str) and _DIGEST.fullmatch(value), "digest_invalid")
    return value


def same(first: str | None, second: str | None) -> bool:
    """Whether two names are one person. `Ann` and `ann` are, everywhere."""
    return first is not None and second is not None and first.casefold() == second.casefold()


def rights_for(use: str) -> tuple[Right, ...]:
    require(use in REQUIRES, "use_unknown")
    return REQUIRES[use]


@dataclass(frozen=True)
class AdmissionPolicy:
    """Pairwise-disjoint roles for one project. Any change makes earlier decisions stale."""

    project: str
    version: str
    producers: frozenset[str]
    verifiers: frozenset[str]
    reviewers: frozenset[str]
    rights_officers: frozenset[str]

    def __post_init__(self) -> None:
        identifier(self.project, "policy_invalid")
        identifier(self.version, "policy_invalid")
        seen: set[str] = set()
        for role in ROLES:
            # Compare without case, as the shared contracts do, so `Ann` cannot review `ann`.
            members = {identifier(actor, "policy_invalid").casefold() for actor in self.members(role)}
            require(len(members) == len(self.members(role)) and seen.isdisjoint(members), "roles_overlap")
            seen |= members

    @classmethod
    def load(cls, path: Path) -> AdmissionPolicy:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return cls(**{**raw, **{role: frozenset(raw[role]) for role in ROLES}})
        except (OSError, KeyError, TypeError, ValueError):
            raise Refused("policy_invalid") from None

    def members(self, role: Role) -> frozenset[str]:
        found: frozenset[str] = getattr(self, role)
        return found

    def digest(self) -> str:
        roles = {str(role): sorted(self.members(role)) for role in ROLES}
        return digest({"project": self.project, "version": self.version, "roles": roles})

    def check(self, role: Role, actor: str) -> str:
        require(actor in self.members(role), "role_not_authorized", role=role)
        return actor
