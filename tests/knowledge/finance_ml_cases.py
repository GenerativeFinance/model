"""Small public training and selection folds with invented observations and no protected labels."""

from __future__ import annotations

from fractions import Fraction
from typing import Literal

from knowledge_support import H

from gefi_model.adaptation.finance_data import (
    Example,
    Feature,
    FinanceDataset,
    Fold,
    Input,
    Slice,
    Target,
    Value,
    Window,
)
from gefi_model.adaptation.finance_registry import Attempt, Budget, Configuration, Plan, SliceResult
from gefi_model.adaptation.portfolio import Effort
from gefi_model.canonical import digest
from gefi_model.contracts.common import Integration
from gefi_model.knowledge.datasets import Access
from gefi_model.knowledge.holdout import HoldoutGuard
from gefi_model.knowledge.products import DataUse
from gefi_model.knowledge.rights import RightsState, Subject

NOW = "2026-03-15T00:00:00Z"
EXPIRES = "2026-04-01T00:00:00Z"
LABEL_EXPIRY = "2026-03-25T00:00:00Z"
PURPOSE = "finance-trial"
ACCESS = Access("writer", "tenant-a", frozenset({PURPOSE}))
BASE = H("deterministic_lookup")
ML = H("small_classifier")
CONTROL_ARTIFACT = H("control-artifact")


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> str:
        return self.now


class Owner:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.revoked: set[str] = set()
        self.changed: set[str] = set()
        self.no_export = False
        self.denied_use: DataUse | None = None
        self.authority = H("research")
        self.uses: set[DataUse] = set()
        self.count = 0

    def __call__(self, access: Access, subject: Subject, use: DataUse, purpose: str) -> tuple[str, RightsState]:
        self.count += 1
        self.uses.add(use)
        identity = subject.identity.removesuffix("-export")
        export = use == "export"
        denied = (
            identity in self.revoked
            or export != subject.identity.endswith("-export")
            or (export and self.no_export)
            or use == self.denied_use
        )
        revision = H(identity if identity not in self.changed else f"new-{identity}")
        return revision, RightsState(
            tenant=access.tenant, purpose=purpose, use=use, subject=subject, state="denied" if denied else "allowed",
            reasons=("licence_ambiguous",) if denied else (), catalogue_sha256=None, research_head=self.authority,
            data_head=H("data"), evaluated_at=self.clock.now, next_change=None, needed_clearances=(),
            integration=Integration.MOCK,
        )  # fmt: skip


def date(day: int) -> str:
    return f"2026-01-{day:02d}T00:00:00Z"


def corpus(name: str = "plain", padding: int = 0) -> tuple[FinanceDataset, HoldoutGuard, dict[str, tuple[int, int]]]:
    # The fixture key seals invented text only and is never used with a private corpus.
    guard = HoldoutGuard.seal(
        b"g" * 32, {"invented": "unrelated mock holdout sentence"}, families={"invented": "sealed-family"}
    )
    inputs = {
        tag: Input(
            kind="adjusted" if tag == "adjusted" else "raw",
            subject=Subject(kind="view", identity=f"{name}-{tag}"),
            export_subject=Subject(kind="view", identity=f"{name}-{tag}-export"),
            snapshot=H(f"{name}-{tag}"),
            available_at=date(1),
            expires_at=LABEL_EXPIRY if tag == "labels" else EXPIRES,
            parents=frozenset({"raw"}) if tag == "adjusted" else frozenset(),
        )
        for tag in ("raw", "adjusted", "labels")
    }
    cohort = Slice(asset="equity", country="XA", regime="synthetic", quality="complete")
    actual = {"r1": (0, 0), "r2": (10, 1), "v1": (2, 0), "v2": (8, 0 if name == "reversal" else 1)}
    for index in range(padding):
        actual[f"extra-{index:05}"] = (index % 10, int(index % 10 > 4))
    rows = {}
    for index, (ident, (x, y)) in enumerate(actual.items()):
        train = ident.startswith(("r", "extra"))
        day = 12 + index % 2 if train else 23 + index % 2
        rows[ident] = Example(
            record=digest([name, ident, x, y]), instrument=f"asset-{ident}", fold="outer",
            partition="train" if train else "select", family=f"family-{ident}", decision_at=date(day),
            features={"price": Value(digest=digest([ident, x]), available_at=date(day)),
                      "change": Value(digest=digest([ident, x, "change"]), available_at=date(day))},
            target=Target(digest=digest([ident, y, "label"]), input="labels", observed_through=date(day + 1),
                          available_at=date(day + 2)), slice=cohort,
        )  # fmt: skip
    data = FinanceDataset(
        tenant=ACCESS.tenant, purpose=PURPOSE, task="numeric_prediction", target_contract=H("direction-v1"),
        registered_at="2026-03-01T00:00:00Z", valid_until=EXPIRES, integration=Integration.MOCK, export_requested=True,
        universe=frozenset(row.instrument for row in rows.values()), aliases={"alternate-one": "asset-r1"},
        inputs=inputs, features={
            "price": Feature(recipe=H("price"), inputs=frozenset({"raw"})),
            "change": Feature(recipe=H("change"), inputs=frozenset({"adjusted"}), parents=frozenset({"price"})),
        }, folds={"outer": Fold(
            train=Window(start=date(10), end=date(20)), select=Window(start=date(22), end=date(28)),
            custody=Window(start="2026-02-02T00:00:00Z", end="2026-02-10T00:00:00Z"), embargo_seconds=86400,
        )},
        rows=rows, custody_commitment=H("sealed-cases"), contamination_guard=guard.digest,
    )  # fmt: skip
    return data, guard, actual


def trial(data: FinanceDataset) -> Plan:
    return Plan(
        dataset=data.identity(), task=data.task, author=ACCESS.principal, registered_at="2026-03-10T00:00:00Z",
        independent_plan=H("plan"), budget=Budget(attempts=3, wall_ms=1000, peak_memory_mb=256, machine_microusd=10),
        fallback_manifest=BASE, configurations={
            "control": Configuration(role="deterministic", settings=H("majority-v1"), manifest=BASE,
                                     environment=H("python-lock"), seed=11),
            "candidate": Configuration(role="small_ml", settings=H("threshold-v1"), manifest=ML,
                                       environment=H("python-lock"), seed=11),
            "failure": Configuration(role="small_ml", settings=H("rehearsed-invalid-grid"), manifest=ML,
                                     environment=H("python-lock"), seed=17),
        },
    )  # fmt: skip


def score(data: FinanceDataset, actual: dict[str, tuple[int, int]]) -> tuple[Fraction, Fraction, Fraction]:
    """A synthetic 0/1 control and a threshold fit using exact arithmetic and training rows only."""
    train = [actual[key] for key, row in data.rows.items() if row.partition == "train"]
    find = [actual[key] for key, row in data.rows.items() if row.partition == "select"]
    zero = [x for x, y in train if y == 0]
    one = [x for x, y in train if y == 1]
    threshold = (Fraction(sum(zero), len(zero)) + Fraction(sum(one), len(one))) / 2
    mode = int(sum(y for _, y in train) * 2 > len(train))
    return (
        Fraction(sum(y != mode for _, y in find), len(find)),
        Fraction(sum(y != (x >= threshold) for x, y in find), len(find)),
        threshold,
    )


def attempts(data: FinanceDataset, actual: dict[str, tuple[int, int]]) -> tuple[Attempt, ...]:
    control, contender, threshold = score(data, actual)
    cohort = data.rows["v1"].slice
    cases: tuple[tuple[str, Literal["completed", "failed"], str, Fraction | None], ...] = (
        ("control", "completed", "control-artifact", control),
        ("candidate", "completed", f"threshold:{threshold}", contender),
        ("failure", "failed", "", None),
    )
    return tuple(
        Attempt(configuration=name, started_at=NOW, ended_at=NOW, state=state,
                artifact=H(weights) if state == "completed" else None,
                artifact_bytes=len(weights.encode()) if state == "completed" else 0,
                effort=Effort(attempts=1, accepted_tasks=1 if loss is not None else 0, wall_ms=1, peak_memory_mb=1,
                              energy_mj=None, machine_microusd=0, review_microusd=None),
                slices=(SliceResult(slice=cohort, examples=2, failures=0, loss_millionths=int(loss * 1_000_000)),)
                if loss is not None else ())
        for name, state, weights, loss in cases
    )  # fmt: skip
