"""Which arm is in use, how it got there, and the way back.

A route changes only when a named person approves one exact manifest with one exact result. Nothing here is automatic.
If a source of the active route is revoked, the route stops answering until someone rolls back.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gefi_model.adaptation.contracts import ModelManifest, PairedResult
from gefi_model.canonical import canonical_bytes, digest
from gefi_model.contracts.common import Integration, Principal
from gefi_model.knowledge.policy import Refused, require
from gefi_model.knowledge.research import ResearchStore
from gefi_model.knowledge.storage import Clock, Store, utc_now

SCHEMA = """
CREATE TABLE manifests (digest TEXT PRIMARY KEY, body TEXT NOT NULL) STRICT;
CREATE TABLE generations (
  generation INTEGER PRIMARY KEY, manifest TEXT NOT NULL REFERENCES manifests, receipts TEXT NOT NULL,
  restored_from INTEGER REFERENCES generations, actor TEXT NOT NULL, at TEXT NOT NULL
) STRICT;
CREATE TABLE used_approvals (digest TEXT PRIMARY KEY) STRICT;
"""


@dataclass(frozen=True)
class Approval:
    """A person's decision about one candidate. It works once."""

    approver: Principal
    manifest_digest: str
    result_digest: str
    record_digest: str
    expires_at: str


@dataclass(frozen=True)
class Route:
    generation: int
    manifest: ModelManifest
    receipts: tuple[str, ...]
    problems: tuple[str, ...]


class RouteRegistry(Store):
    system = "routes"
    migrations = (SCHEMA,)

    def __init__(
        self, path: Path | str, research: ResearchStore, *, integration: Integration, clock: Clock = utc_now
    ) -> None:
        """An integrated registry refuses mock manifests and results. Tests use a mock registry."""
        self._research, self._integration = research, integration
        super().__init__(path, clock=clock)

    def _admissible(self, integration: Integration) -> None:
        require(integration is self._integration, "mock_and_real_mixed")

    def start(self, manifest: ModelManifest, *, reviewer: str, receipt_digest: str) -> int:
        """Record the frozen base as the first generation."""
        self._research.policy.check("reviewers", reviewer)
        require(manifest.arm == "base", "first_route_must_be_base")
        self._admissible(manifest.integration)
        with self.transaction():
            require(self._latest() is None, "route_already_started")
            return self._add(manifest, (receipt_digest,), reviewer, None)

    def promote(self, manifest: ModelManifest, result: PairedResult, approval: Approval, *, expected: int) -> int:
        """Switch to a candidate that was useful in a controlled comparison and that a person approved."""
        self._admissible(manifest.integration)
        self._admissible(result.integration)
        require(approval.approver.kind == "human", "approval_needs_a_person")
        self._research.policy.check("reviewers", approval.approver.id)
        require(approval.manifest_digest == manifest.digest(), "approval_for_other_manifest")
        require(approval.result_digest == digest(result.to_wire()), "approval_for_other_result")
        require(approval.expires_at > self.now, "approval_expired")
        require(result.disposition == "useful", "result_not_useful")
        require(result.candidate == manifest.digest(), "result_for_other_manifest")
        problems = self._problems(manifest)
        if problems:
            raise Refused(problems[0])
        identity = digest([approval.approver.id, manifest.digest(), approval.result_digest, approval.record_digest])
        with self.transaction():
            require(self._latest() == expected, "route_changed_meanwhile")
            # A gain over some other arm says nothing about the route that would be replaced.
            require(result.control == self.current().manifest.digest(), "result_against_other_route")
            used = self.db.execute("INSERT OR IGNORE INTO used_approvals VALUES (?)", (identity,)).rowcount
            require(used, "approval_already_used")
            return self._add(manifest, (approval.result_digest, approval.record_digest), approval.approver.id, None)

    def current(self) -> Route:
        """The active route, whether or not it may be used. Callers that want to answer use `serve`."""
        latest = self._latest()
        if latest is None:
            raise Refused("route_not_started")
        return self._route(latest)

    def serve(self) -> Route:
        """The active route, or a refusal. There is no silent fallback to another model."""
        route = self.current()
        if route.problems:
            raise Refused("route_unavailable", because=route.problems[0])
        return route

    def rollback(self, *, actor: str, expected: int) -> Route:
        """Go back to the newest earlier route that differs and is still allowed, with its original receipts.

        This is recorded as a new generation in one transaction. If it is interrupted, the route stays as it was, and
        the same call can be repeated.
        """
        policy = self._research.policy
        require(actor in policy.reviewers | policy.rights_officers, "role_not_authorized")
        with self.transaction():
            latest = self._latest()
            require(latest is not None and latest == expected, "route_changed_meanwhile")
            left = {self.row("SELECT manifest FROM generations WHERE generation = ?", latest)["manifest"]}
            # Walk back past generations that were themselves left by an earlier rollback.
            position: int | None = self._before(expected)
            while position is not None:
                route = self._route(position)
                if route.manifest.digest() not in left and not route.problems:
                    self._add(route.manifest, route.receipts, actor, position)
                    return self.current()
                left.add(route.manifest.digest())
                position = self._before(position)
            raise Refused("no_earlier_route")

    def _before(self, generation: int) -> int | None:
        """The generation that was in place before this one, looking through any number of rollbacks."""
        origin = generation
        while source := self.row("SELECT restored_from FROM generations WHERE generation = ?", origin)["restored_from"]:
            origin = int(source)
        return origin - 1 if origin > 1 else None

    def _latest(self) -> int | None:
        found = self.row("SELECT MAX(generation) AS latest FROM generations")["latest"]
        return None if found is None else int(found)

    def _add(self, manifest: ModelManifest, receipts: tuple[str, ...], actor: str, source: int | None) -> int:
        generation = (self._latest() or 0) + 1
        identity = manifest.digest()
        self.db.execute("INSERT OR IGNORE INTO manifests VALUES (?, ?)", (identity, manifest.canonical().decode()))
        self.db.execute(
            "INSERT INTO generations VALUES (?, ?, ?, ?, ?, ?)",
            (generation, identity, canonical_bytes(list(receipts)).decode(), source, actor, self.now),
        )
        detail: dict[str, Any] = {"manifest": identity, "receipts": list(receipts), "restored_from": source}
        self._audit(actor, "route_restored" if source else "route_changed", str(generation), detail)
        return generation

    def _route(self, generation: int) -> Route:
        row = self.row(
            "SELECT g.*, m.body FROM generations g JOIN manifests m ON m.digest = g.manifest WHERE generation = ?",
            generation,
        )
        manifest = ModelManifest.model_validate_json(row["body"])
        require(manifest.digest() == row["manifest"], "manifest_changed")
        return Route(generation, manifest, tuple(json.loads(row["receipts"])), tuple(self._problems(manifest)))

    def _problems(self, manifest: ModelManifest) -> list[str]:
        """Check every source now. A model keeps what it learned, so losing one source disables it completely."""
        use = "training" if manifest.arm in ("supervised", "adapter") else "rag"
        found: list[str] = []
        for node in manifest.built_from:
            found += self._research.node_problems(node, use)
        return list(dict.fromkeys(found))
