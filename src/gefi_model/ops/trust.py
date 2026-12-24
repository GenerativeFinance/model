"""The trust register: what was withdrawn, and which policy epochs were in use.

It lies outside the state folder and outside every backup, because a backup can only know what was withdrawn before it
was taken. A withdrawal is written here first and applied to its store second. After a crash in between, `reconcile`
applies it. Whoever keeps the register must also note its head somewhere else: a register whose newest entries were cut
off looks complete on its own.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any, Protocol

from pydantic import ValidationError

from gefi_model.ops.common import ChainStore, Refused, stamp
from gefi_model.ops.contracts import EpochSeen, TrustEntry, Withdrawn
from gefi_model.policy.common import has_secret
from gefi_model.policy.ledger import Ledger


class WithdrawalTarget(Protocol):
    """A store that can hold withdrawn items. An adapter to a knowledge store implements this."""

    @property
    def system(self) -> str: ...

    def withdraw(self, item: Withdrawn) -> None:
        """Stop serving the item and everything derived from it. Repeating it is no error.

        An item the store does not hold must be remembered, and refused if it is imported later.
        """
        ...

    def serves(self, item: Withdrawn) -> bool:
        """Ask the store itself, through the path that answers use."""
        ...

    def withdrawn(self) -> Iterable[Withdrawn]:
        """Everything the store regards as withdrawn, to find withdrawals that bypassed the register."""
        ...


class AuthorityTarget:
    """Grants in the capability broker's ledger."""

    system = "authority"

    def __init__(self, ledger: Ledger) -> None:
        self._ledger = ledger

    def withdraw(self, item: Withdrawn) -> None:
        if self.serves(item):  # Each call adds an audit entry, so none is made for nothing.
            self._ledger.block_grants([item.identity])

    def serves(self, item: Withdrawn) -> bool:
        return self._ledger.grant_states().get(item.identity) is False

    def withdrawn(self) -> list[Withdrawn]:
        states = self._ledger.grant_states()
        return [Withdrawn(system="authority", node="grant", identity=g) for g, revoked in states.items() if revoked]


class NoStore:
    """Stands for a knowledge store that this state does not have. What does not exist serves nothing."""

    def __init__(self, system: str) -> None:
        self.system = system

    def withdraw(self, item: Withdrawn) -> None:
        """Nothing to do."""

    def serves(self, item: Withdrawn) -> bool:
        return False

    def withdrawn(self) -> tuple[Withdrawn, ...]:
        return ()


class TrustRegister(ChainStore):
    def note(self, item: Withdrawn | EpochSeen, *, actor: str, reason: str) -> str:
        """Add an entry and return the new head, which the operator notes elsewhere. A known item adds nothing."""
        with self.write() as conn:
            known = self.entries()
            seq, previous = self.last(conn)
            if any(entry["item"] == item.to_wire() for entry in known):
                return str(previous)
            try:
                entry = TrustEntry(
                    seq=seq + 1, previous=previous, at=stamp(self.clock()), item=item, actor=actor, reason=reason
                )
            except ValidationError:
                raise Refused("event_invalid") from None
            if has_secret(entry.canonical()):
                raise Refused("secret_in_record")
            return self.add(conn, entry.to_wire())

    def checked(self, noted_head: str | None) -> list[TrustEntry]:
        """The whole register, only if it still holds the head that was noted elsewhere."""
        found: list[dict[str, Any]] = self.entries(noted_head)
        if noted_head is None and found:
            raise Refused("head_missing", file=self.path.name)
        return [TrustEntry.model_validate(entry) for entry in found]


def withdrawals(entries: Iterable[TrustEntry]) -> list[Withdrawn]:
    return [entry.item for entry in entries if isinstance(entry.item, Withdrawn)]


def highest_epoch(entries: Iterable[TrustEntry]) -> int:
    return max((entry.item.epoch for entry in entries if isinstance(entry.item, EpochSeen)), default=1)


def reconcile(entries: Sequence[TrustEntry], targets: Sequence[WithdrawalTarget]) -> int:
    """Apply every withdrawal again. Returns how many items were still served.

    A store is also told about items it never held, so that it can refuse them if someone imports them later.
    """
    by_system = {target.system: target for target in targets}
    applied = 0
    for item in withdrawals(entries):
        target = by_system.get(item.system)
        if target is not None:
            applied += target.serves(item)
            target.withdraw(item)
    return applied


def problems(entries: Sequence[TrustEntry], targets: Sequence[WithdrawalTarget]) -> str | None:
    """The first way in which the stores and the register disagree."""
    by_system = {target.system: target for target in targets}
    listed = withdrawals(entries)
    for item in listed:
        if item.system == "backup":
            continue
        if item.system not in by_system:
            return "withdrawal_not_checkable"
        if by_system[item.system].serves(item):
            return "revocation_not_applied"
    if any(item not in listed for target in targets for item in target.withdrawn()):
        return "withdrawal_not_registered"
    return None
