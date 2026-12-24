"""Keep protected evaluation content out of everything else.

The evaluation custodian (Session 05) owns the tasks and answers. Other systems get only a guard: keyed fingerprints
that say whether a text overlaps a protected item. The key stops outsiders guessing short items from the fingerprints.
Anyone holding the guard's key can still test guesses, so the guard file belongs with the private state, not in Git.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from gefi_model.knowledge.policy import Refused, identifier, require
from gefi_model.knowledge.storage import Store

WORDS = 5  # Same window and 50% threshold as the product's experiment_design.py.
OVERLAP_BPS = 5_000
_WORD = re.compile(r"\w+")


def words(text: str) -> list[str]:
    return _WORD.findall(unicodedata.normalize("NFKC", text).casefold())


def shingles(text: str, key: bytes) -> frozenset[str]:
    """Keyed hashes of each five-word window, or of the whole text when it is shorter."""
    found = words(text)
    windows = max(1, len(found) - WORDS + 1) if found else 0
    return frozenset(
        hmac.new(key, "\x1f".join(found[i : i + WORDS]).encode(), hashlib.sha256).hexdigest() for i in range(windows)
    )


@dataclass(frozen=True)
class Protected:
    ref: str
    shingles: frozenset[str]
    family: str | None = None


class HoldoutGuard:
    """Built by the custodian. It answers yes or no and never says which item matched."""

    def __init__(self, key: bytes, items: Iterable[Protected], *, digests: Iterable[str] = ()) -> None:
        require(isinstance(key, bytes) and len(key) >= 32, "guard_key_too_short")
        self._key, self._items = key, tuple(items)
        require(self._items, "guard_empty")
        self._digests = frozenset(digests)
        self._families = frozenset(item.family for item in self._items if item.family)

    @classmethod
    def seal(
        cls,
        key: bytes,
        texts: Mapping[str, str],
        *,
        families: Mapping[str, str] | None = None,
        digests: Iterable[str] = (),
    ) -> HoldoutGuard:
        """Custodian side: turn protected texts into fingerprints. `texts` maps an opaque reference to a text."""
        known = families or {}
        items = (Protected(identifier(ref), shingles(text, key), known.get(ref)) for ref, text in texts.items())
        return cls(key, items, digests=digests)

    def dump(self) -> str:
        """The guard as private JSON. It holds the key, so it must never be committed."""
        items = [{"ref": i.ref, "shingles": sorted(i.shingles), "family": i.family} for i in self._items]
        return json.dumps({"key": self._key.hex(), "items": items, "digests": sorted(self._digests)})

    @classmethod
    def load(cls, path: Path) -> HoldoutGuard:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            items = [Protected(i["ref"], frozenset(i["shingles"]), i["family"]) for i in raw["items"]]
            return cls(bytes.fromhex(raw["key"]), items, digests=raw["digests"])
        except OSError:
            raise Refused("holdout_guard_unavailable") from None
        except (KeyError, TypeError, ValueError):
            raise Refused("holdout_guard_invalid") from None

    def overlaps(self, text: str) -> bool:
        """Whether the text covers at least half of the smaller side's windows with any protected item."""
        mine = shingles(text, self._key)
        return bool(mine) and any(
            item.shingles and len(mine & item.shingles) * 10_000 >= OVERLAP_BPS * min(len(mine), len(item.shingles))
            for item in self._items
        )

    def knows_digest(self, digest: str) -> bool:
        return digest in self._digests

    def knows_family(self, family: str) -> bool:
        return family in self._families


def check(guard: HoldoutGuard | None, *texts: str) -> None:
    """Refuse protected content. A missing guard is a refusal, never a pass."""
    if guard is None:
        raise Refused("holdout_guard_unavailable")
    if any(guard.overlaps(text) for text in texts):
        raise Refused("holdout_content")


class EvaluationRefs(Store):
    """The fifth system as everyone else sees it: opaque references with no task, answer, digest or path."""

    system = "evaluation_refs"
    migrations = (
        "CREATE TABLE refs (ref TEXT PRIMARY KEY, custodian TEXT NOT NULL, wave INTEGER NOT NULL,"
        " state TEXT NOT NULL CHECK (state IN ('sealed', 'exposed'))) STRICT;\n",
    )

    def register(self, ref: str, *, custodian: str, wave: int) -> None:
        require(type(wave) is int and wave > 0, "wave_invalid")
        with self.transaction():
            require(
                self.db.execute(
                    "INSERT OR IGNORE INTO refs VALUES (?, ?, ?, 'sealed')",
                    (identifier(ref), identifier(custodian), wave),
                ).rowcount,
                "evaluation_ref_exists",
            )
            self._audit(custodian, "evaluation_ref_registered", ref, {"wave": wave})

    def mark_exposed(self, ref: str, *, custodian: str) -> None:
        """An exposed item can never be sealed again."""
        with self.transaction():
            require(
                self.db.execute(
                    "UPDATE refs SET state = 'exposed' WHERE ref = ? AND custodian = ?", (ref, custodian)
                ).rowcount,
                "evaluation_ref_unknown",
            )
            self._audit(custodian, "evaluation_ref_exposed", ref)

    def state(self, ref: str) -> str | None:
        row = self.row("SELECT state FROM refs WHERE ref = ?", ref)
        return row["state"] if row else None
