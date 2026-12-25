"""Repair lessons, read through the shared `KnowledgeStore` port as `gefi.model.lesson.v1` documents.

The store decides which lessons are admitted. This module drops, once more, whatever was not known when the failure was
seen, and `still_valid` asks again before an investigation ends, so a lesson revoked meanwhile leaves no trace.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from gefi_model.canonical import strict_loads
from gefi_model.contracts.evidence import ReceiptLocator
from gefi_model.errors import ContractError
from gefi_model.ports import KnowledgeStore

LESSON = "gefi.model.lesson.v1"


@dataclass(frozen=True)
class Hint:
    lesson: str
    path: str
    symbol: str


def hints(store: KnowledgeStore | None, query: str, seen_at: str) -> tuple[list[Hint], list[str]]:
    """(places that valid lessons name, reasons why others were left out)"""
    found: list[Hint] = []
    left: list[str] = []
    for source in store.search(query, 20) if store else ():
        name = source.reference.reference_id
        locator = source.reference.locator
        if not isinstance(locator, ReceiptLocator) or locator.contract != LESSON:
            continue
        if hashlib.sha256(source.content).hexdigest() != source.reference.content_sha256:
            left.append(f"{name}: bytes_changed")
            continue
        try:
            lesson = strict_loads(source.content)
            known, start, end = (str(lesson[k]) for k in ("known_at", "valid_from", "expires_at"))
            places = [
                (str(a["path"]), str(a["symbol"]))
                for a in lesson["affected"]
                if a["defective_sha256"] != a["repaired_sha256"]
            ]
        except (ContractError, KeyError, TypeError):
            left.append(f"{name}: unreadable")
            continue
        if known > seen_at:
            left.append(f"{name}: learned_after_the_failure")
        elif not start <= seen_at < end:
            left.append(f"{name}: not_valid_then")
        else:
            found += [Hint(name, path, symbol) for path, symbol in places]
    return found, left
