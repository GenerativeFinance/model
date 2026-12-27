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
from functools import cached_property
from pathlib import Path

from gefi_model.canonical import digest
from gefi_model.knowledge.policy import Refused, identifier, require
from gefi_model.knowledge.storage import Store

WORDS = 5  # Same window and 50% threshold as the product's experiment_design.py.
OVERLAP_BPS = 5_000
_WORD = re.compile(r"\w+")


def visible(text: str) -> str:
    """Without format characters such as soft hyphens and zero-width spaces, which nobody sees."""
    return "".join(char for char in text if unicodedata.category(char) != "Cf")


def words(text: str) -> list[str]:
    return _WORD.findall(visible(unicodedata.normalize("NFKC", text)).casefold())


def fingerprint(text: str) -> tuple[str, frozenset[str]]:
    """The whole text and each five-word window, after folding case and Unicode forms."""
    found = words(text)
    require(found, "record_empty")
    windows = max(1, len(found) - WORDS + 1)
    return digest(found), frozenset(digest(found[i : i + WORDS]) for i in range(windows))


def near(left: frozenset[str], right: frozenset[str]) -> bool:
    """Whether at least half of the smaller side's windows are shared."""
    return len(left & right) * 10_000 >= OVERLAP_BPS * min(len(left), len(right))


def shingles(text: str, key: bytes, size: int = WORDS) -> frozenset[str]:
    """Keyed hashes of each window of `size` words, or of the whole text when it is shorter."""
    found = words(text)
    windows = max(1, len(found) - size + 1) if found else 0
    return frozenset(
        hmac.new(key, "\x1f".join(found[i : i + size]).encode(), hashlib.sha256).hexdigest() for i in range(windows)
    )


@dataclass(frozen=True)
class Protected:
    ref: str
    shingles: frozenset[str]
    family: str | None = None
    size: int = WORDS


class HoldoutGuard:
    """Built by the custodian. It answers yes or no and never says which item matched."""

    def __init__(self, key: bytes, items: Iterable[Protected], *, digests: Iterable[str] = ()) -> None:
        require(isinstance(key, bytes) and len(key) >= 32, "guard_key_too_short")
        self._key, self._items = key, tuple(items)
        require(self._items, "guard_empty")
        self._digests = frozenset(digests)
        self._families = frozenset(item.family for item in self._items if item.family)

    @cached_property
    def digest(self) -> str:
        """Which guard this is, for whoever keeps an answer. It is keyed, so it says nothing about the items."""
        return hmac.new(self._key, self.dump().encode(), hashlib.sha256).hexdigest()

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
        items = []
        for ref, text in texts.items():
            count = len(words(text))
            # One or two words would match half of everything. Protect such an answer by digest or family.
            require(count >= 3, "protected_text_too_short")
            size = min(count, WORDS)
            items.append(Protected(identifier(ref), shingles(text, key, size), known.get(ref), size))
        return cls(key, items, digests=digests)

    def dump(self) -> str:
        """The guard as private JSON. It holds the key, so it must never be committed."""
        items = [
            {"ref": i.ref, "shingles": sorted(i.shingles), "family": i.family, "size": i.size} for i in self._items
        ]
        return json.dumps({"key": self._key.hex(), "items": items, "digests": sorted(self._digests)})

    @classmethod
    def load(cls, path: Path) -> HoldoutGuard:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            items = [Protected(i["ref"], frozenset(i["shingles"]), i["family"], i["size"]) for i in raw["items"]]
            return cls(bytes.fromhex(raw["key"]), items, digests=raw["digests"])
        except OSError:
            raise Refused("holdout_guard_unavailable") from None
        except (KeyError, TypeError, ValueError):
            raise Refused("holdout_guard_invalid") from None

    def overlaps(self, text: str) -> bool:
        """Whether the text covers at least half of the smaller side's windows with any protected item."""
        mine = {size: shingles(text, self._key, size) for size in {item.size for item in self._items}}
        return any(
            len(mine[i.size] & i.shingles) * 10_000 >= OVERLAP_BPS * min(len(mine[i.size]), len(i.shingles))
            for i in self._items
            if mine[i.size] and i.shingles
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
