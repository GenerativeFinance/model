"""Admitted financial datasets, one tenant each, with frozen dated views (issues #36 and #37).

Each delivery is an immutable file with its own source record in `ResearchStore`, which stays the only owner of rights
and withdrawal. Everything a view may use is checked again when it is opened. A withdrawn delivery is refused at once;
`purge_withdrawn` then erases its rows.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from gefi_model.canonical import canonical_bytes, digest, sha256_hex, strict_loads
from gefi_model.contracts.common import Integration
from gefi_model.knowledge.catalogue import DatasetNeed
from gefi_model.knowledge.policy import Refused, identifier, require, same
from gefi_model.knowledge.research import ResearchStore
from gefi_model.knowledge.storage import Clock, Store
from gefi_model.knowledge.tabular import (
    DatedView,
    Delivery,
    Observation,
    TableRule,
    ViewRequest,
    check_rows,
    read_csv,
    rows_digest,
    select,
)

DataUse = Literal["research", "retrieval", "computation", "export", "training"]
RIGHTS_USE: Mapping[DataUse, str] = {
    "research": "rag",
    "retrieval": "rag",
    "computation": "commercial",
    "export": "redistribution",
    "training": "training",
}
"""The set of rights that each use of data needs. One right never stands in for another."""

SCHEMA = """
CREATE TABLE datasets (
  id TEXT PRIMARY KEY, tenant TEXT NOT NULL, rule TEXT NOT NULL, purposes TEXT NOT NULL, owner TEXT NOT NULL
) STRICT;
CREATE TABLE deliveries (
  id TEXT PRIMARY KEY, dataset TEXT NOT NULL REFERENCES datasets, source_id TEXT NOT NULL UNIQUE,
  revision TEXT NOT NULL, loaded_by TEXT NOT NULL, received_at TEXT NOT NULL, content_sha256 TEXT NOT NULL,
  rows TEXT, row_count INTEGER NOT NULL, quarantine TEXT NOT NULL, quarantine_digest TEXT,
  state TEXT NOT NULL CHECK (state IN ('candidate', 'admitted', 'rejected', 'purged')), admitted_at TEXT
) STRICT;
CREATE TABLE views (
  id TEXT PRIMARY KEY, dataset TEXT NOT NULL REFERENCES datasets, use TEXT NOT NULL, body TEXT NOT NULL,
  frozen_by TEXT NOT NULL
) STRICT;
"""


@dataclass(frozen=True)
class Access:
    """Who is asking, for which tenant and for what. The caller authenticates it; a model must never write it."""

    principal: str
    tenant: str
    purposes: frozenset[str]


@dataclass(frozen=True)
class Receipt:
    delivery_id: str
    accepted: int
    quarantined: int
    quarantine_digest: str | None
    reasons: Mapping[str, int]


class DatasetStore(Store):
    system = "datasets"
    migrations = (SCHEMA,)

    def __init__(
        self, path: Path | str, research: ResearchStore, *, integration: Integration = Integration.MOCK
    ) -> None:
        self.research, self.integration = research, integration
        clock: Clock = research.clock
        super().__init__(path, clock=clock)

    # Admission

    def define(self, dataset_id: str, *, tenant: str, rule: TableRule, purposes: frozenset[str], owner: str) -> None:
        """Fix the tenant, the accepted fields and the purposes. They cannot be changed later."""
        self.research.policy.check("producers", owner)
        for value in (dataset_id, tenant, *purposes):
            identifier(value)
        require(purposes, "purpose_missing")
        body = (tenant, rule.model_dump_json(), canonical_bytes(sorted(purposes)).decode(), owner)
        with self.transaction():
            known = self.row("SELECT tenant, rule, purposes, owner FROM datasets WHERE id = ?", dataset_id)
            if known:
                require(tuple(known) == body, "dataset_id_conflict")
                return
            self.db.execute("INSERT INTO datasets VALUES (?, ?, ?, ?, ?)", (dataset_id, *body))
            self._audit(owner, "dataset_defined", dataset_id, {"digest": digest(list(body))})

    def load(self, access: Access, dataset_id: str, source_id: str, revision: str, raw: bytes) -> Receipt:
        """Check the exact registered bytes. Nothing of them can be used before a reviewer admits the delivery."""
        self.research.policy.check("producers", access.principal)
        dataset = self._dataset(access, dataset_id)
        problems = self.research.source_problems(source_id, revision, "storage")
        if problems:
            raise Refused(problems[0])
        known = self.research.row(
            "SELECT content_sha256 FROM revisions WHERE source_id = ? AND revision = ?", source_id, revision
        )
        require(known["content_sha256"] == sha256_hex(raw), "content_differs_from_source")
        now = self.now
        checked = check_rows(read_csv(raw), TableRule.model_validate_json(dataset["rule"]), received_at=now)
        rows = canonical_bytes([row.model_dump(mode="json") for row in checked.rows]).decode()
        delivery_id = digest([dataset_id, source_id, revision])
        receipt = Receipt(
            delivery_id, len(checked.rows), len(checked.quarantined), checked.quarantine_digest, checked.reasons()
        )
        with self.transaction():
            old = self.row("SELECT id, state FROM deliveries WHERE source_id = ?", source_id)
            if old:
                # The same file again changes nothing. A second file or tenant under one source is refused.
                require(old["id"] == delivery_id and old["state"] != "purged", "source_already_loaded")
                return receipt
            self.research.register_derivative(
                delivery_id,
                kind="dataset",
                use="storage",
                parents=[f"source:{source_id}@{revision}"],
                actor=access.principal,
            )
            self.db.execute(
                "INSERT INTO deliveries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'candidate', NULL)",
                (
                    delivery_id,
                    dataset_id,
                    source_id,
                    revision,
                    access.principal,
                    now,
                    sha256_hex(rows.encode()),
                    rows,
                    len(checked.rows),
                    canonical_bytes(checked.reasons()).decode(),
                    checked.quarantine_digest,
                ),
            )
            detail = {"accepted": receipt.accepted, "quarantined": receipt.quarantined}
            self._audit(access.principal, "delivery_loaded", delivery_id, detail)
        return receipt

    def decide(
        self,
        delivery_id: str,
        *,
        reviewer: str,
        decision: Literal["admit", "reject"],
        quarantine_digest: str | None = None,
    ) -> None:
        """Admit or reject once. Whoever admits a delivery with bad rows names exactly the set that was left out."""
        self.research.policy.check("reviewers", reviewer)
        require(decision in ("admit", "reject"), "decision_unknown")
        with self.transaction():
            row = self.row("SELECT * FROM deliveries WHERE id = ?", delivery_id)
            if row is None:
                raise Refused("delivery_unknown")
            require(row["state"] == "candidate", "transition_refused")
            require(not same(row["loaded_by"], reviewer), "reviewer_is_author")
            if decision == "admit":
                require(row["quarantine_digest"] == quarantine_digest, "quarantine_not_acknowledged")
                require(row["row_count"], "delivery_empty")
                problems = self.research.node_problems(f"dataset:{delivery_id}")
                if problems:
                    raise Refused(problems[0])
            state = "admitted" if decision == "admit" else "rejected"
            self.db.execute(
                "UPDATE deliveries SET state = ?, admitted_at = ? WHERE id = ?", (state, self.now, delivery_id)
            )
            self._audit(reviewer, f"delivery_{state}", delivery_id, {"quarantine": quarantine_digest})

    # Access

    def _dataset(self, access: Access, dataset_id: str) -> Any:
        """A dataset of another tenant looks exactly like one that does not exist."""
        row = self.row("SELECT * FROM datasets WHERE id = ? AND tenant = ?", dataset_id, access.tenant)
        if row is None:
            raise Refused("dataset_unknown")
        return row

    def permitted(self, access: Access, dataset_id: str, use: DataUse, purpose: str) -> dict[str, list[str]]:
        """For each admitted delivery, why it may not serve this use now."""
        require(use in RIGHTS_USE, "use_unknown")
        dataset = self._dataset(access, dataset_id)
        require(purpose in access.purposes and purpose in strict_loads(dataset["purposes"]), "purpose_not_permitted")
        found = self.db.execute(
            "SELECT id FROM deliveries WHERE dataset = ? AND state IN ('admitted', 'purged') ORDER BY id", (dataset_id,)
        ).fetchall()
        return {row["id"]: self._delivery_problems(row["id"], RIGHTS_USE[use]) for row in found}

    def _delivery_problems(self, delivery_id: str, use: str) -> list[str]:
        """A right that is granted again does not bring erased rows back."""
        gone = self.row("SELECT 1 FROM deliveries WHERE id = ? AND rows IS NULL", delivery_id)
        return self.research.node_problems(f"dataset:{delivery_id}", use) + (["delivery_purged"] if gone else [])

    def _permissions(self, deliveries: tuple[str, ...]) -> str:
        """All six rights of every source used. Any later change needs a new view."""
        found = []
        for delivery_id in deliveries:
            row = self.row("SELECT source_id, revision FROM deliveries WHERE id = ?", delivery_id)
            rights = self.research.db.execute(
                "SELECT kind, digest FROM rights WHERE source_id = ? AND revision = ? ORDER BY kind", tuple(row)
            )
            found.append([*row, [list(r) for r in rights]])
        return digest(found)

    # Views

    def freeze(self, access: Access, dataset_id: str, request: ViewRequest, use: DataUse) -> tuple[str, DatedView]:
        """Freeze what may be used at a past moment. The same request on the same evidence gives the same view."""
        require(request.cutoff < self.now, "cutoff_not_in_past")
        body, _ = self._build(access, dataset_id, request, use)
        view_id = digest([body.digest(), use])
        with self.transaction():
            if self.row("SELECT 1 FROM views WHERE id = ?", view_id) is None:
                require(body.deliveries, "nothing_to_freeze")
                self.research.register_derivative(
                    view_id,
                    kind="dataset",
                    use=RIGHTS_USE[use],
                    parents=[f"dataset:{d}" for d in body.deliveries],
                    actor=access.principal,
                )
                self.db.execute(
                    "INSERT INTO views VALUES (?, ?, ?, ?, ?)",
                    (view_id, dataset_id, use, body.canonical().decode(), access.principal),
                )
                self._audit(access.principal, "view_frozen", view_id, {"rows": body.view_sha256})
        return view_id, body

    def _build(
        self, access: Access, dataset_id: str, request: ViewRequest, use: DataUse
    ) -> tuple[DatedView, tuple[Observation, ...]]:
        state = self.permitted(access, dataset_id, use, request.purpose)
        usable = [self._read(d) for d, problems in state.items() if not problems]
        rows, counts, used = select(usable, request)
        for problems in state.values():
            if problems:
                # Withdrawn for good, or not usable at present. The second may hide a newer value, so it blocks.
                name = "delivery_withdrawn" if "derivative_revoked" in problems else "delivery_not_permitted"
                counts["excluded"][name] = counts["excluded"].get(name, 0) + 1
        return (
            DatedView(
                dataset_id=dataset_id,
                tenant=access.tenant,
                request=request,
                view_sha256=rows_digest(rows),
                deliveries=used,
                permission_digest=self._permissions(used),
                integration=self.integration,
                **counts,
            ),
            rows,
        )

    def _read(self, delivery_id: str) -> Delivery:
        row = self.row("SELECT * FROM deliveries WHERE id = ?", delivery_id)
        require(row["rows"] is not None, "delivery_purged")
        require(sha256_hex(row["rows"].encode()) == row["content_sha256"], "delivery_altered")
        return Delivery(
            delivery_id=delivery_id,
            available_from=row["admitted_at"],
            content_sha256=row["content_sha256"],
            rows=tuple(Observation.model_validate(item) for item in strict_loads(row["rows"])),
        )

    def view(self, access: Access, view_id: str) -> tuple[DatedView, DataUse]:
        row = self.row(
            "SELECT v.body, v.use FROM views v JOIN datasets d ON d.id = v.dataset WHERE v.id = ? AND d.tenant = ?",
            view_id,
            access.tenant,
        )
        if row is None:
            raise Refused("view_unknown")
        body, use = DatedView.model_validate_json(row["body"]), row["use"]
        require(digest([body.digest(), use]) == view_id, "view_altered")
        return body, use

    def problems(self, access: Access, view_id: str) -> list[str]:
        """Why the view may not be used now."""
        body, use = self.view(access, view_id)
        self.permitted(access, body.dataset_id, use, body.request.purpose)
        problems = self.research.node_problems(f"dataset:{view_id}", RIGHTS_USE[use])
        if any("delivery_purged" in self._delivery_problems(d, RIGHTS_USE[use]) for d in body.deliveries):
            problems.append("delivery_purged")
        if body.permission_digest != self._permissions(body.deliveries):
            problems.append("permission_changed")
        for name, wrong in (
            ("evidence_stale", body.stale),
            ("evidence_missing", body.missing),
            ("evidence_retracted", body.retracted),
        ):
            if wrong:
                problems.append(name)
        if not body.complete and not (body.stale or body.missing or body.retracted):
            problems.append("evidence_disputed")
        return problems

    def open(self, access: Access, view_id: str) -> tuple[Observation, ...]:
        """The rows of a usable view, selected again and compared with the frozen digest."""
        problems = self.problems(access, view_id)
        if problems:
            raise Refused(problems[0])
        body, _ = self.view(access, view_id)
        rows, _, _ = select([self._read(d) for d in body.deliveries], body.request)
        require(rows_digest(rows) == body.view_sha256, "view_not_reproduced")
        return rows

    def replay(self, access: Access, view_id: str) -> Literal["reproduced", "changed"]:
        """Ask the same question again with everything that is admitted now.

        For a `received` view the answer must stay the same. A `published` view may change when history arrives late,
        which is why it is called a reconstruction.
        """
        body, use = self.view(access, view_id)
        again, _ = self._build(access, body.dataset_id, body.request, use)
        return "reproduced" if again.view_sha256 == body.view_sha256 else "changed"

    def pair(self, access: Access, input_id: str, target_id: str) -> str:
        """Bind an input to the target it is judged by. Refuses a target that the input could already have seen."""
        given, _ = self.view(access, input_id)
        target, _ = self.view(access, target_id)
        require((given.request.role, target.request.role) == ("input", "target"), "roles_wrong")
        require(target.request.cutoff > given.request.cutoff, "target_not_later")
        if given.dataset_id == target.dataset_id:
            shared = all(
                set(getattr(given.request, n)) & set(getattr(target.request, n))
                for n in ("entities", "fields", "periods")
            )
            require(not shared, "target_in_input")
        for view_id in (input_id, target_id):
            problems = self.problems(access, view_id)
            if problems:
                raise Refused(problems[0])
        return digest({"input": input_id, "target": target_id, "target_vintage": target.request.cutoff})

    # Withdrawal

    def purge_withdrawn(self, *, actor: str) -> list[str]:
        """Erase the rows of each delivery that is withdrawn or may no longer be stored. Needs no permission to read."""
        policy = self.research.policy
        require(actor in policy.producers | policy.reviewers | policy.rights_officers, "role_not_authorized")
        gone = []
        with self.transaction():
            for row in self.db.execute("SELECT id FROM deliveries WHERE rows IS NOT NULL ORDER BY id").fetchall():
                problems = self.research.node_problems(f"dataset:{row['id']}", "storage")
                if any(p in ("derivative_revoked", "source_revoked") or p.startswith("right_") for p in problems):
                    self.db.execute("UPDATE deliveries SET rows = NULL, state = 'purged' WHERE id = ?", (row["id"],))
                    self._audit(actor, "delivery_purged", row["id"], {"because": problems[0]})
                    gone.append(row["id"])
        return gone

    def check(self, tenant: str, purpose: str) -> Callable[[DatasetNeed], list[str]]:
        """For `catalogue.Checks.dataset`: whether this tenant has data for an input contract that may be used now.

        A need for a dated view is met only by a frozen `received` view that is usable now. Synthetic data never counts.
        """
        access = Access("catalogue", tenant, frozenset({purpose}))

        def answer(need: DatasetNeed) -> list[str]:
            closest = "dataset_not_admitted"
            for row in self.db.execute(
                "SELECT id, rule, purposes FROM datasets WHERE tenant = ? ORDER BY id", (tenant,)
            ).fetchall():
                rule = TableRule.model_validate_json(row["rule"])
                if rule.contract != need.contract or purpose not in strict_loads(row["purposes"]):
                    continue
                if all(self.permitted(access, row["id"], need.use, purpose).values()):
                    continue
                if self.integration is not Integration.INTEGRATED:
                    closest = "dataset_is_mock"
                elif need.point_in_time and not self._dated(access, row["id"], need.use):
                    closest = "dated_view_missing"
                else:
                    return []
            return [closest]

        return answer

    def _dated(self, access: Access, dataset_id: str, use: DataUse) -> bool:
        for row in self.db.execute(
            "SELECT id FROM views WHERE dataset = ? AND use = ? ORDER BY id", (dataset_id, use)
        ).fetchall():
            body, _ = self.view(access, row["id"])
            asked = body.request
            real = body.integration is Integration.INTEGRATED and asked.purpose in access.purposes
            if real and (asked.basis, asked.role) == ("received", "input") and not self.problems(access, row["id"]):
                return True
        return False
