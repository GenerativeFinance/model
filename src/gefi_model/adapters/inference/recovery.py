"""Bring a failed runtime back a limited number of times, with the same approved profile and nothing else.

A session stops its runtime when the state is unknown, and stays down. `Supervisor` reloads it through the same gate:
approval, weights, memory, pressure and lock are all checked again. A request has no side effects, so it may run a
second time after a runtime fault. Every attempt is charged and leaves its own receipt. After too many restarts the
breaker opens and the host is left alone until the window has passed.
"""

from __future__ import annotations

from collections import deque

from gefi_model.adapters.inference.faults import classify
from gefi_model.adapters.inference.profiling.canon import Record, Refusal, need_int
from gefi_model.adapters.inference.session import InferenceSession

MINUTE_US = 60 * 10**6


class Supervisor:
    def __init__(self, session: InferenceSession, *, max_restarts: int = 2, window_us: int = 10 * MINUTE_US) -> None:
        self.session = session
        self.max_restarts = need_int(max_restarts, "max_restarts")
        self.window_us = need_int(window_us, "window_us", 1)
        self.restarts: deque[int] = deque()
        self.started = False

    def _trim(self, now: int) -> None:
        while self.restarts and self.restarts[0] <= now - self.window_us:
            self.restarts.popleft()

    def _ready(self) -> None:
        if self.session.loaded is not None:
            return
        if self.started:
            now = self.session.clock_us()
            self._trim(now)
            if len(self.restarts) >= self.max_restarts:
                raise Refusal("runtime_unstable")
            self.restarts.append(now)  # counted before the load, so that a load that fails counts too
        self.started = True
        self.session.load()

    def generate(
        self, raw: Record, *, data_class: str | None = None, retries: int = 1, max_total_tokens: int | None = None
    ) -> Record:
        """At most `retries` further attempts, each after a restart. The last refusal is raised unchanged.

        `max_total_tokens` holds for all attempts together."""
        need_int(retries, "retries", 0, 3)
        if max_total_tokens is not None:
            need_int(max_total_tokens, "max_total_tokens")
        before = self.session.budget.spent["tokens"]
        while True:
            spent = self.session.budget.spent["tokens"] - before
            left = None if max_total_tokens is None else max_total_tokens - spent
            if left is not None and left <= 0:
                raise Refusal("budget_exceeded:model_tokens")
            self._ready()
            try:
                return self.session.generate(raw, data_class=data_class, max_total_tokens=left)
            except Refusal as refusal:
                if retries == 0 or not classify(refusal.reason).retry:
                    raise
                retries -= 1

    def status(self) -> Record:
        self._trim(self.session.clock_us())
        return {
            "loaded": self.session.loaded is not None,
            "restarts_in_window": len(self.restarts),
            "open": self.started and self.session.loaded is None and len(self.restarts) >= self.max_restarts,
        }
