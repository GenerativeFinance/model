"""Admitted financial datasets, one tenant each, with frozen dated views (issues #36 and #37).

Each delivery is an immutable file with its own source record in `ResearchStore`, which stays the only owner of rights
and withdrawal. Everything a view may use is checked again when it is opened. A withdrawn delivery is refused at once;
`purge_withdrawn` then erases its rows.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal

from gefi_model.canonical import canonical_bytes, digest, sha256_hex, strict_loads
from gefi_model.contracts.common import Integration, format_timestamp, parse_timestamp
from gefi_model.knowledge.catalogue import DatasetNeed
from gefi_model.knowledge.lineage import DatasetMeaning, SourceFamily
from gefi_model.knowledge.market import MARKET, MARKET_CLOCKS, MarketStore
from gefi_model.knowledge.policy import Refused, identifier, require, same
from gefi_model.knowledge.products import DERIVED, DataUse, ProductTerms
from gefi_model.knowledge.quality import Inspection, inspect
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

TERMS = """
CREATE TABLE terms (dataset TEXT PRIMARY KEY REFERENCES datasets, body TEXT NOT NULL) STRICT;
CREATE TABLE made_from (
  delivery TEXT NOT NULL REFERENCES deliveries, view TEXT NOT NULL REFERENCES views, PRIMARY KEY (delivery, view)
) STRICT;
"""

LINEAGE = """
CREATE TABLE lineage (
  seq INTEGER PRIMARY KEY, tenant TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('source', 'dataset')),
  subject TEXT NOT NULL, body TEXT NOT NULL, stated_by TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('proposed', 'approved', 'rejected', 'superseded', 'withdrawn'))
) STRICT;
CREATE UNIQUE INDEX lineage_current ON lineage (tenant, kind, subject) WHERE state = 'approved';
"""


@dataclass(frozen=True)
class Access:
    """Who is asking, for which tenant and for what. The caller authenticates it; a model must never write it."""

    principal: str
    tenant: str
    purposes: frozenset[str]
    clearances: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Version:
    """One value of one key as one delivery gave it."""

    value: str | None
    known_at: str
    available_from: str
    delivery_id: str
    standing: Literal["newest", "superseded", "disputed"]


@dataclass(frozen=True)
class Receipt:
    delivery_id: str
    accepted: int
    quarantined: int
    quarantine_digest: str | None
    reasons: Mapping[str, int]


class DatasetStore(Store):
    system = "datasets"
    migrations = (SCHEMA, TERMS, LINEAGE, MARKET, MARKET_CLOCKS)

    def __init__(
        self, path: Path | str, research: ResearchStore, *, integration: Integration = Integration.MOCK
    ) -> None:
        self.research, self.integration = research, integration
        clock: Clock = research.clock
        super().__init__(path, clock=clock)

    @property
    def market(self) -> MarketStore:
        """Point-in-time financial observations using the same private store and research authority."""
        return MarketStore(self)

    # Admission

    def define(
        self,
        dataset_id: str,
        *,
        tenant: str,
        rule: TableRule,
        purposes: frozenset[str],
        owner: str,
        terms: ProductTerms | None = None,
    ) -> None:
        """Fix the tenant, the accepted fields, the purposes and the terms. They cannot be changed later."""
        require(terms is None or set(terms.restricted) <= {f.name for f in rule.fields}, "restricted_field_unknown")
        self.research.policy.check("producers", owner)
        for value in (dataset_id, tenant, *purposes):
            identifier(value)
        require(purposes, "purpose_missing")
        body = (tenant, rule.model_dump_json(), canonical_bytes(sorted(purposes)).decode(), owner)
        with self.transaction():
            known = self.row("SELECT tenant, rule, purposes, owner FROM datasets WHERE id = ?", dataset_id)
            if known:
                require(tuple(known) == body and self.terms(dataset_id) == terms, "dataset_id_conflict")
                return
            self.db.execute("INSERT INTO datasets VALUES (?, ?, ?, ?, ?)", (dataset_id, *body))
            detail = {"digest": digest(list(body))}
            if terms:
                self.db.execute("INSERT INTO terms VALUES (?, ?)", (dataset_id, terms.canonical().decode()))
                detail["terms"] = terms.digest()
            self._audit(owner, "dataset_defined", dataset_id, detail)

    def terms(self, dataset_id: str) -> ProductTerms | None:
        row = self.row("SELECT body FROM terms WHERE dataset = ?", dataset_id)
        return ProductTerms.model_validate_json(row["body"]) if row else None

    def load(
        self,
        access: Access,
        dataset_id: str,
        source_id: str,
        revision: str,
        raw: bytes,
        *,
        made_from: tuple[str, ...] = (),
    ) -> Receipt:
        """Check the exact registered bytes. Nothing of them can be used before a reviewer admits the delivery.

        `made_from` names the frozen views from which derived data was made. The delivery falls with each of them.
        """
        self.research.policy.check("producers", access.principal)
        dataset = self._dataset(access, dataset_id)
        origins = tuple(sorted(set(made_from)))
        self._origins(access, dataset_id, origins)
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
                before = self.db.execute("SELECT view FROM made_from WHERE delivery = ? ORDER BY view", (delivery_id,))
                require(tuple(r["view"] for r in before) == origins, "origin_conflict")
                return receipt
            self.research.register_derivative(
                delivery_id,
                kind="dataset",
                use="storage",
                parents=[f"source:{source_id}@{revision}", *(f"dataset:{v}" for v in origins)],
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
            self.db.executemany("INSERT INTO made_from VALUES (?, ?)", [(delivery_id, v) for v in origins])
            detail = {"accepted": receipt.accepted, "quarantined": receipt.quarantined}
            self._audit(access.principal, "delivery_loaded", delivery_id, detail)
        return receipt

    def _origins(self, access: Access, dataset_id: str, origins: tuple[str, ...]) -> None:
        """Derived data names its origin and is restricted at least as much as what it was made from."""
        terms = self.terms(dataset_id)
        derived = terms is not None and terms.kind in DERIVED
        require(derived or not origins, "origin_not_expected")
        require(origins or not derived, "origin_missing")
        if terms is None or not derived:
            return
        needed: set[str] = set()
        dataset = self._dataset(access, dataset_id)
        purposes = set(strict_loads(dataset["purposes"]))
        for view_id in origins:
            problems = self.problems(access, view_id)
            if problems:
                raise Refused(problems[0])
            body, _ = self.view(access, view_id)
            needed |= self._clearances(body.dataset_id, body.request.fields)
            allowed = set(strict_loads(self._dataset(access, body.dataset_id)["purposes"]))
            require(purposes <= allowed, "origin_more_restricted")
        rule = TableRule.model_validate_json(dataset["rule"])
        weakest = [set(terms.restricted.get(f.name, ())) for f in rule.fields]
        require(all(needed <= held for held in weakest), "origin_more_restricted")

    def _clearances(self, dataset_id: str, fields: Iterable[str]) -> set[str]:
        terms = self.terms(dataset_id)
        return {c for name in fields for c in terms.restricted.get(name, ())} if terms else set()

    def cleared(self, access: Access, dataset_id: str, fields: Iterable[str]) -> None:
        require(self._clearances(dataset_id, fields) <= access.clearances, "field_restricted")

    def needed_for_view(self, access: Access, view_id: str) -> set[str]:
        """The clearances without which `open` refuses this view."""
        body, _ = self.view(access, view_id)
        return self._clearances(body.dataset_id, body.request.fields)

    def needed_for_delivery(self, delivery_id: str) -> set[str]:
        """The clearances for every field, because a delivery is not limited to some of them."""
        row = self.row("SELECT dataset FROM deliveries WHERE id = ?", delivery_id)
        terms = self.terms(row["dataset"])
        return self._clearances(row["dataset"], terms.restricted) if terms else set()

    def delivery_of(self, source_id: str) -> tuple[str, str] | None:
        """The delivery into which a source was loaded, and its tenant. A source is loaded once at most."""
        loaded = self.source_delivery(source_id)
        return (loaded[0], loaded[1]) if loaded else None

    def source_delivery(self, source_id: str) -> tuple[str, str, str] | None:
        """Find the delivery, tenant and exact revision entitled by the recorded import."""
        row = self.row(
            "SELECT v.id, d.tenant, v.revision FROM deliveries v JOIN datasets d ON d.id = v.dataset "
            "WHERE v.source_id = ?",
            source_id,
        )
        return (row["id"], row["tenant"], row["revision"]) if row else None

    def decide(
        self,
        delivery_id: str,
        *,
        reviewer: str,
        decision: Literal["admit", "reject"],
        quarantine_digest: str | None = None,
        findings_digest: str | None = None,
    ) -> None:
        """Admit or reject once. Whoever admits names exactly the rows that were left out and the open findings."""
        self.research.policy.check("reviewers", reviewer)
        require(decision in ("admit", "reject"), "decision_unknown")
        with self.transaction():
            row = self.row("SELECT * FROM deliveries WHERE id = ?", delivery_id)
            if row is None:
                raise Refused("delivery_unknown")
            require(row["state"] == "candidate", "transition_refused")
            require(not same(row["loaded_by"], reviewer), "reviewer_is_author")
            detail: dict[str, Any] = {"quarantine": quarantine_digest}
            if decision == "admit":
                require(row["quarantine_digest"] == quarantine_digest, "quarantine_not_acknowledged")
                require(row["row_count"], "delivery_empty")
                problems = self.research.node_problems(f"dataset:{delivery_id}")
                if problems:
                    raise Refused(problems[0])
                seen = self._inspect(row)
                require(seen.digest == findings_digest, "findings_not_acknowledged")
                detail["findings"] = seen.digest
                detail["codes"] = seen.counts()
            state = "admitted" if decision == "admit" else "rejected"
            self.db.execute(
                "UPDATE deliveries SET state = ?, admitted_at = ? WHERE id = ?", (state, self.now, delivery_id)
            )
            self._audit(reviewer, f"delivery_{state}", delivery_id, detail)

    def inspect(self, access: Access, delivery_id: str) -> Inspection:
        """What a waiting delivery looks like beside the history. The answer changes when the history does."""
        row = self.row(
            "SELECT v.* FROM deliveries v JOIN datasets d ON d.id = v.dataset WHERE v.id = ? AND d.tenant = ?",
            delivery_id,
            access.tenant,
        )
        if row is None:
            raise Refused("delivery_unknown")
        require(row["state"] == "candidate", "transition_refused")
        return self._inspect(row)

    def waiting(self, access: Access, dataset_id: str) -> list[dict[str, Any]]:
        """The worklist of a reviewer: what waits, what was set aside, and what to acknowledge. No value."""
        self._dataset(access, dataset_id)
        found = []
        for row in self.db.execute(
            "SELECT * FROM deliveries WHERE dataset = ? AND state = 'candidate' ORDER BY received_at, id", (dataset_id,)
        ).fetchall():
            seen = self._inspect(row)
            found.append(
                {
                    "delivery": row["id"],
                    "received_at": row["received_at"],
                    "accepted": row["row_count"],
                    "set_aside": strict_loads(row["quarantine"]),
                    "quarantine_digest": row["quarantine_digest"],
                    "findings": seen.counts(),
                    "findings_digest": seen.digest,
                    "compared_with": seen.compared_with,
                    "problems": self.research.node_problems(f"dataset:{row['id']}"),
                }
            )
        return found

    def _inspect(self, row: Any) -> Inspection:
        terms = self.terms(row["dataset"])
        rule = self.row("SELECT rule FROM datasets WHERE id = ?", row["dataset"])["rule"]
        admitted = self.db.execute(
            "SELECT id FROM deliveries WHERE dataset = ? AND state = 'admitted' AND rows IS NOT NULL ORDER BY id",
            (row["dataset"],),
        ).fetchall()
        history = [r for d in admitted if not self.research.node_problems(f"dataset:{d['id']}", "storage")
                   for r in self.delivery(d["id"]).rows]  # fmt: skip
        units = None
        if origins := self.origins(row["id"]):
            behind = [self._view(v)[0] for v in origins]
            # Only what each view selected. A delivery can hold other currencies that the view never took.
            chosen = [select([self.delivery(d) for d in body.deliveries], body.request)[0] for body in behind]
            units = frozenset(r.unit for rows in chosen for r in rows)
        return inspect(
            _stored(row),
            history,
            TableRule.model_validate_json(rule),
            received_at=row["received_at"],
            max_age_days=terms.max_age_days if terms else None,
            origin_units=units,
        )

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
        return {row["id"]: self.delivery_problems(row["id"], use, purpose) for row in found}

    def delivery_problems(self, delivery_id: str, use: DataUse, purpose: str) -> list[str]:
        """Why nobody may use this delivery now. Whether the caller may know of it is the caller's question."""
        found = self.research.node_problems(f"dataset:{delivery_id}", RIGHTS_USE[use])
        return list(dict.fromkeys(found + self._ended((delivery_id,), use, purpose)))

    def _ended(self, deliveries: Iterable[str], use: DataUse, purpose: str) -> list[str]:
        """What the research store cannot know about these deliveries and about all that they were made from.

        Derived data falls with its origin and serves no use or purpose that the origin does not allow. A right that is
        granted again does not bring erased rows back.
        """
        found, waiting, seen = [], list(deliveries), set[str]()
        while waiting:
            delivery_id = waiting.pop(0)
            if delivery_id in seen:
                continue
            seen.add(delivery_id)
            row = self.row(
                "SELECT v.dataset, v.received_at, v.state, v.rows IS NULL AS gone, d.purposes"
                " FROM deliveries v JOIN datasets d ON d.id = v.dataset WHERE v.id = ?",
                delivery_id,
            )
            terms = self.terms(row["dataset"])
            for code, wrong in (
                ("delivery_not_admitted", row["state"] in ("candidate", "rejected")),
                ("purpose_not_permitted", purpose not in strict_loads(row["purposes"])),
                ("use_not_in_terms", terms and use not in terms.uses),
                ("data_expired", terms and _expiry(row["received_at"], terms) <= self.now),
                ("delivery_purged", row["gone"]),
            ):
                if wrong:
                    found.append(code)
            for view_id in self.origins(delivery_id):
                body, _ = self._view(view_id)
                if body.permission_digest != self.permissions(body.deliveries):
                    found.append("permission_changed")
                waiting += body.deliveries
        return list(dict.fromkeys(found))

    def permissions(self, deliveries: tuple[str, ...]) -> str:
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
        terms = self.terms(dataset_id)
        require(terms is None or request.max_age_days <= terms.max_age_days, "older_than_terms_allow")
        self.cleared(access, dataset_id, request.fields)
        usable = [self.delivery(d) for d, problems in state.items() if not problems]
        rows, counts, used = select(usable, request)
        for problems in state.values():
            if problems:
                # Withdrawn for good, or not usable at present. The second may hide a newer value, so it blocks.
                name = (
                    "delivery_withdrawn"
                    if {"derivative_revoked", "data_expired"} & set(problems)
                    else "delivery_not_permitted"
                )
                counts["excluded"][name] = counts["excluded"].get(name, 0) + 1
        return (
            DatedView(
                dataset_id=dataset_id,
                tenant=access.tenant,
                request=request,
                view_sha256=rows_digest(rows),
                deliveries=used,
                permission_digest=self.permissions(used),
                integration=self.integration,
                **counts,
            ),
            rows,
        )

    def delivery(self, delivery_id: str) -> Delivery:
        row = self.row("SELECT * FROM deliveries WHERE id = ?", delivery_id)
        return Delivery(
            delivery_id=delivery_id,
            available_from=row["admitted_at"],
            content_sha256=row["content_sha256"],
            rows=_stored(row),
        )

    def view(self, access: Access, view_id: str) -> tuple[DatedView, DataUse]:
        row = self.row(
            "SELECT 1 FROM views v JOIN datasets d ON d.id = v.dataset WHERE v.id = ? AND d.tenant = ?",
            view_id,
            access.tenant,
        )
        if row is None:
            raise Refused("view_unknown")
        return self._view(view_id)

    def _view(self, view_id: str) -> tuple[DatedView, DataUse]:
        row = self.row("SELECT body, use FROM views WHERE id = ?", view_id)
        body, use = DatedView.model_validate_json(row["body"]), row["use"]
        require(digest([body.digest(), use]) == view_id, "view_altered")
        return body, use

    def problems(self, access: Access, view_id: str) -> list[str]:
        """Why the view may not be used now, also because of something that its data was made from."""
        body, use = self.view(access, view_id)
        purpose, dataset = body.request.purpose, self._dataset(access, body.dataset_id)
        require(purpose in access.purposes and purpose in strict_loads(dataset["purposes"]), "purpose_not_permitted")
        problems = self.research.node_problems(f"dataset:{view_id}", RIGHTS_USE[use])
        problems = list(dict.fromkeys(problems + self._ended(body.deliveries, use, purpose)))
        if body.permission_digest != self.permissions(body.deliveries):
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
        self.cleared(access, body.dataset_id, body.request.fields)
        rows, _, _ = select([self.delivery(d) for d in body.deliveries], body.request)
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

    # Lineage. `pairing.Pairing` uses it.

    def state_lineage(self, access: Access, statement: SourceFamily | DatasetMeaning) -> int:
        """Propose what a source or a dataset is. It counts only after another person has approved it."""
        self.research.policy.check("producers", access.principal)
        if statement.kind == "dataset":
            rule = TableRule.model_validate_json(self._dataset(access, statement.subject)["rule"])
            require(set(statement.metrics) == {f.name for f in rule.fields}, "mapping_incomplete")
        else:
            known = self.row(
                "SELECT 1 FROM deliveries v JOIN datasets d ON d.id = v.dataset WHERE v.source_id = ? AND d.tenant = ?",
                statement.subject,
                access.tenant,
            )
            require(known, "source_unknown")
        with self.transaction():
            row = (access.tenant, statement.kind, statement.subject, statement.model_dump_json())
            seq = self.db.execute(
                "INSERT INTO lineage (tenant, kind, subject, body, stated_by, state) "
                "VALUES (?, ?, ?, ?, ?, 'proposed')",
                (*row, access.principal),
            ).lastrowid
            require(seq, "lineage_not_stored")
            self._audit(
                access.principal, "lineage_proposed", str(seq), {"digest": digest(statement.model_dump(mode="json"))}
            )
        return int(seq or 0)

    def decide_lineage(self, access: Access, seq: int, decision: Literal["approve", "reject", "withdraw"]) -> None:
        """Approval replaces the statement before it. Withdrawal leaves nothing in its place."""
        self.research.policy.check("reviewers", access.principal)
        before, after = {
            "approve": ("proposed", "approved"),
            "reject": ("proposed", "rejected"),
            "withdraw": ("approved", "withdrawn"),
        }[decision]
        with self.transaction():
            row = self.row("SELECT * FROM lineage WHERE seq = ? AND tenant = ?", seq, access.tenant)
            if row is None:
                raise Refused("lineage_unknown")
            require(row["state"] == before, "transition_refused")
            require(not same(row["stated_by"], access.principal), "reviewer_is_author")
            if decision == "approve":
                self.db.execute(
                    "UPDATE lineage SET state = 'superseded' WHERE tenant = ? AND kind = ? AND subject = ? "
                    "AND state = 'approved'",
                    (access.tenant, row["kind"], row["subject"]),
                )
            self.db.execute("UPDATE lineage SET state = ? WHERE seq = ?", (after, seq))
            self._audit(access.principal, f"lineage_{after}", str(seq), {"digest": digest(strict_loads(row["body"]))})

    def lineage(self, tenant: str, kind: Literal["source", "dataset"], subject: str) -> tuple[int, Any] | None:
        """The approved statement and its revision."""
        row = self.row(
            "SELECT seq, body FROM lineage WHERE tenant = ? AND kind = ? AND subject = ? AND state = 'approved'",
            tenant,
            kind,
            subject,
        )
        shape = SourceFamily if kind == "source" else DatasetMeaning
        return (row["seq"], shape.model_validate_json(row["body"])) if row else None

    def origins(self, delivery_id: str) -> tuple[str, ...]:
        """The views from which a derived delivery was made."""
        found = self.db.execute("SELECT view FROM made_from WHERE delivery = ? ORDER BY view", (delivery_id,))
        return tuple(row["view"] for row in found)

    # History and quality

    def history(
        self, access: Access, dataset_id: str, key: tuple[str, str, str], use: DataUse, purpose: str
    ) -> tuple[Version, ...]:
        """Every version of one value that may be used now, oldest first: when it was published and when it was here."""
        state = self.permitted(access, dataset_id, use, purpose)
        self.cleared(access, dataset_id, (key[1],))
        rows = [
            (row.known_at, delivery.available_from, delivery.delivery_id, row.value)
            for delivery in (self.delivery(d) for d, problems in state.items() if not problems)
            for row in delivery.rows
            if row.key == key
        ]
        rows.sort(key=lambda item: item[:3])
        newest = {value for known, _, _, value in rows if known == rows[-1][0]}
        return tuple(
            Version(
                value,
                known,
                available,
                delivery_id,
                "superseded" if known != rows[-1][0] else "newest" if len(newest) == 1 else "disputed",
            )
            for known, available, delivery_id, value in rows
        )

    def quality(self, access: Access, dataset_id: str, use: DataUse, purpose: str) -> dict[str, Any]:
        """Counts for the owner of the data. It names no entity and no value, and it judges nothing."""
        state = self.permitted(access, dataset_id, use, purpose)
        unusable = Counter(problems[0] for problems in state.values() if problems)
        set_aside: Counter[str] = Counter()
        lags: list[int] = []
        versions: dict[tuple[str, str, str], dict[str, set[str | None]]] = defaultdict(lambda: defaultdict(set))
        for delivery_id, problems in state.items():
            row = self.row("SELECT quarantine FROM deliveries WHERE id = ?", delivery_id)
            set_aside.update(strict_loads(row["quarantine"]))
            for item in () if problems else self.delivery(delivery_id).rows:
                versions[item.key][item.known_at].add(item.value)
                lags.append(date.fromisoformat(item.known_at[:10]).toordinal() - _day_number(item.period))
        return {
            "deliveries": len(state),
            "unusable": dict(sorted(unusable.items())),
            "set_aside": dict(sorted(set_aside.items())),
            "values": len(versions),
            "corrected": sum(len(known) > 1 for known in versions.values()),
            "disputed": sum(any(len(v) > 1 for v in known.values()) for known in versions.values()),
            "retracted": sum(None in known[max(known)] for known in versions.values()),
            "longest_reporting_lag_days": max(lags) if lags else None,
            "newest_period": max((key[2] for key in versions), default=None),
        }

    def dependents(self, access: Access, dataset_id: str) -> tuple[str, ...]:
        """Everything that was built on this dataset, for whoever has to act after a correction or a withdrawal."""
        self._dataset(access, dataset_id)
        found: set[str] = set()
        for row in self.db.execute("SELECT id FROM deliveries WHERE dataset = ?", (dataset_id,)).fetchall():
            found.update(self.research.descendants(f"dataset:{row['id']}"))
        return tuple(sorted(found))

    def owns(self, access: Access, identity: str) -> bool:
        """Whether a view or a delivery belongs to this tenant."""
        for table in ("views", "deliveries"):
            row = self.row(
                f"SELECT 1 FROM {table} t JOIN datasets d ON d.id = t.dataset WHERE t.id = ? AND d.tenant = ?",  # noqa: S608 - fixed names
                identity,
                access.tenant,
            )
            if row:
                return True
        return False

    def narrow(self, access: Access, dataset_id: str, purposes: frozenset[str]) -> None:
        """Take purposes away. It works at once and for every view, and it can never add one."""
        self.research.policy.check("rights_officers", access.principal)
        with self.transaction():
            now = frozenset(strict_loads(self._dataset(access, dataset_id)["purposes"]))
            require(purposes < now, "purposes_not_narrower")
            stored = canonical_bytes(sorted(purposes)).decode()
            self.db.execute("UPDATE datasets SET purposes = ? WHERE id = ?", (stored, dataset_id))
            self._audit(access.principal, "purposes_narrowed", dataset_id, {"left": digest(sorted(purposes))})

    def changes(self) -> tuple[str, ...]:
        """Every known time at which a right, a source, knowledge or data begins or ends by itself."""
        return tuple(sorted(self.research.changes() | self.expiries()))

    def expiries(self) -> frozenset[str]:
        """The moments at which data ends by its own terms."""
        rows = self.db.execute("SELECT dataset, received_at FROM deliveries WHERE rows IS NOT NULL").fetchall()
        known = {row["dataset"]: self.terms(row["dataset"]) for row in rows}
        return frozenset(_expiry(r["received_at"], t) for r in rows if (t := known[r["dataset"]]))

    # Withdrawal

    def purge_withdrawn(self, *, actor: str) -> list[str]:
        """Erase the rows of each delivery that is withdrawn, expired or may no longer be stored. It reads none."""
        policy = self.research.policy
        require(actor in policy.producers | policy.reviewers | policy.rights_officers, "role_not_authorized")
        gone = []
        with self.transaction():
            for row in self.db.execute(
                "SELECT id, dataset, received_at FROM deliveries WHERE rows IS NOT NULL ORDER BY id"
            ).fetchall():
                problems = self.research.node_problems(f"dataset:{row['id']}", "storage")
                terms = self.terms(row["dataset"])
                if terms and _expiry(row["received_at"], terms) <= self.now:
                    problems.insert(0, "data_expired")
                if any(
                    p in ("derivative_revoked", "source_revoked", "data_expired") or p.startswith("right_")
                    for p in problems
                ):
                    self.db.execute("UPDATE deliveries SET rows = NULL, state = 'purged' WHERE id = ?", (row["id"],))
                    self._audit(actor, "delivery_purged", row["id"], {"because": problems[0]})
                    gone.append(row["id"])
        return gone

    def contract_of(self, tenant: str, dataset_id: str) -> str:
        row = self._dataset(Access("catalogue", tenant, frozenset()), dataset_id)
        return TableRule.model_validate_json(row["rule"]).contract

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


def _stored(row: Any) -> tuple[Observation, ...]:
    require(row["rows"] is not None, "delivery_purged")
    require(sha256_hex(row["rows"].encode()) == row["content_sha256"], "delivery_altered")
    return tuple(Observation.model_validate(item) for item in strict_loads(row["rows"]))


def _expiry(received_at: str, terms: ProductTerms) -> str:
    return format_timestamp(parse_timestamp(received_at) + timedelta(days=terms.keep_days))


def _day_number(period: str) -> int:
    return date.fromisoformat(period).toordinal()
