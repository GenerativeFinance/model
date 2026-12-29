"""Let a ranker choose among more places than are returned, without giving it any other power (#171).

The ranker gets texts of places that the index already holds, and returns an order. It cannot add a place, cannot see
one that `may_see` denies, and cannot delay a search beyond `seconds`. When anything is wrong, the order without it
stands and the reason is recorded.
"""

from __future__ import annotations

import re
import threading
import time
from _thread import LockType
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from itertools import islice
from typing import Any, Protocol

from gefi_model.adapters.repo.query import Index, Span, terms
from gefi_model.errors import GefiModelError
from gefi_model.retrieval.untrusted import suspicion

PER_FILE = 2  # places of one file in a result
_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")


class Ranker(Protocol):
    """Returns the given positions, best first. Session A's `SessionModel.order` (#181) has this form."""

    def order(self, question: str, texts: Sequence[bytes]) -> Sequence[int]: ...


def _everything(_: Span) -> bool:
    return True


@dataclass
class Reranking:
    """What a ranker gets. `depth` is the number of candidates for each place that is returned."""

    ranker: Ranker
    depth: int = 4
    candidates: int = 64
    text_bytes: int = 2_048  # of one place, whole lines from its start
    total_bytes: int = 98_304
    seconds: float = 2.0
    may_see: Callable[[Span], bool] = _everything
    stopped: bool = field(default=False, init=False)  # after a timeout, because a call in Python cannot be ended
    _active: LockType = field(default_factory=threading.Lock, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not (1 <= self.depth <= 16 and 1 <= self.candidates <= 256 and 0 < self.seconds <= 60):
            raise ValueError("depth 1..16, candidates 1..256, seconds up to 60")
        if not (1 <= self.text_bytes <= 16_384 and 1 <= self.total_bytes <= 262_144):
            raise ValueError("text_bytes up to 16384, total_bytes up to 262144")

    def apply(
        self, index: Index, question: str, ranked: Sequence[Span], limit: int
    ) -> tuple[list[Span], dict[str, Any]]:
        """(places in the new order, what happened). Places that are not sent keep the position they had."""
        head = diverse(ranked, min(self.depth * limit, self.candidates), PER_FILE * min(self.depth, 2))
        # What the question names outright is not a matter of ranking.
        asked = [n for n, s in enumerate(head) if not any(w.startswith("named_") for w in s.why) and self.may_see(s)]
        rest = [s for s in ranked if s not in head]
        slots, texts, sent_bytes = [], [], 0
        index.preload(head[n].path for n in asked)
        for n in asked:
            text = cut(index.lines(head[n].path, head[n].start, head[n].end), self.text_bytes)
            if suspicion(text.decode()) is None:
                if sent_bytes + len(text) > self.total_bytes:
                    break
                slots.append(n)
                texts.append(text)
                sent_bytes += len(text)
        record = {"candidates": len(head), "sent": len(texts), "bytes": sent_bytes}
        if len(texts) < 2:
            return list(ranked), {"status": "nothing_to_rank", **record}
        began = time.perf_counter()
        order, reason = self._order(question, texts)
        record["ms"] = round(1000 * (time.perf_counter() - began))
        if order is None:
            return list(ranked), {"status": "fallback", "reason": reason, **record}
        out = list(head)
        for slot, chosen in zip(slots, order, strict=True):
            out[slot] = head[slots[chosen]]
        return out + rest, {"status": "used", **record}

    def _order(self, question: str, texts: list[bytes]) -> tuple[list[int] | None, str]:
        if not self._active.acquire(blocking=False):
            return None, "ranker_busy"
        try:
            return self._ask(question, texts)
        finally:
            self._active.release()

    def _ask(self, question: str, texts: list[bytes]) -> tuple[list[int] | None, str]:
        if self.stopped:
            return None, "ranker_stopped"
        answer: list[Any] = []

        def ask() -> None:
            try:
                answer.append(list(islice(self.ranker.order(question, tuple(texts)), len(texts) + 1)))
            except GefiModelError as error:
                answer.append(error.code if _CODE.fullmatch(error.code) else "ranker_failed")
            except Exception:  # noqa: BLE001 - whatever a ranker raises, the search goes on without it
                answer.append("ranker_failed")

        thread = threading.Thread(target=ask, name="ranker", daemon=True)
        thread.start()
        thread.join(self.seconds)
        if thread.is_alive() or not answer:
            self.stopped = True
            return None, "ranker_timeout"
        given = answer[0]
        if isinstance(given, str):
            return None, given
        if any(type(n) is not int for n in given) or sorted(given) != list(range(len(texts))):
            return None, "ranker_invalid"
        return given, ""


def cut(text: bytes, size: int) -> bytes:
    """Whole lines while they fit, or the start of a first line that is longer. Always valid UTF-8."""
    if len(text) <= size:
        return text
    end = text.rfind(b"\n", 0, size + 1)
    return text[: end if end > 0 else size].decode("utf-8", "ignore").encode()


def diverse(spans: Sequence[Span], limit: int, per_file: int = PER_FILE) -> list[Span]:
    """The first `limit` places with at most `per_file` of one file."""
    picked: list[Span] = []
    used: dict[str, int] = {}
    for span in spans:
        if len(picked) == limit:
            break
        if used.get(span.path, 0) < per_file:
            used[span.path] = used.get(span.path, 0) + 1
            picked.append(span)
    return picked


class NearWords:
    """A deterministic ranker without a model, for comparison: how many words of the question stand near each other."""

    def order(self, question: str, texts: Sequence[bytes]) -> list[int]:
        from gefi_model.retrieval.search import stem

        wanted = {stem(w) for w in terms(question)}
        scores = []
        for text in texts:
            lines = [{stem(w) for w in terms(line)} & wanted for line in text.decode("utf-8", "replace").split("\n")]
            near = max((len(set().union(*lines[n : n + 3])) for n in range(len(lines))), default=0)
            scores.append((len(set().union(*lines)) + near) / (2 * len(wanted) or 1))
        # Three parts of the order that was given, so that a near tie does not move a place far.
        size = len(texts)
        return sorted(range(size), key=lambda n: (-(scores[n] + 0.5 * (1 - n / size)), n))
