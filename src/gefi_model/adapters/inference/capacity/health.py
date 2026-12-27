"""When a worker gets no more jobs for a while. Pure: no clock, no storage.

A worker that fails at once is the most dangerous kind: it is always free, so it takes one job after the other and
spends their attempts. After `failures` in a row it rests. The rest doubles each time, up to `most_ms`. Afterwards it
is on probation with one job at a time, and one more failure sends it back. A finished job clears the record.

What is no fault of the worker does not count: a stop by a person, memory pressure that it noticed itself, and an
orderly shutdown. The reason comes from the worker, which holds a key and is trusted that far. It could hide its own
failures by that, and never cause another worker to rest.
"""

from __future__ import annotations

from dataclasses import dataclass

from gefi_model.adapters.inference.profiling.canon import need_int

NO_FAULT = frozenset({"cancelled", "memory-pressure", "shutdown"})


@dataclass(frozen=True)
class Health:
    failures: int = 3
    rest_ms: int = 5 * 60_000
    most_ms: int = 2 * 3_600_000
    elsewhere_ms: int = 60_000
    """How long a job that failed is kept for other workers before the same one may try it again."""

    def __post_init__(self) -> None:
        need_int(self.failures, "health_failures", 1)
        need_int(self.most_ms, "health_most_ms", need_int(self.rest_ms, "health_rest_ms", 1))
        need_int(self.elsewhere_ms, "health_elsewhere_ms", 0)

    def after_failure(self, failures: int, rests: int, now_ms: int) -> tuple[int, int, int]:
        """The new (failures, rests, rest_until_ms). `rest_until_ms` is 0 when the worker may go on."""
        failures += 1
        if failures < (1 if rests else self.failures):
            return failures, rests, 0
        return 0, rests + 1, now_ms + min(self.most_ms, self.rest_ms << min(rests, 32))


def state(failures: int, rests: int, rest_until_ms: int, now_ms: int) -> str:
    if now_ms < rest_until_ms:
        return "resting"
    return "probation" if rests else "failing" if failures else "healthy"
