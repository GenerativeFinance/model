"""Public synthetic data, scopes and identities used by #273 tests and the operator drill."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from itertools import islice
from pathlib import Path

from isolation.world import KEYS, NOW, World

from gefi_model.canonical import digest
from gefi_model.ops.monitoring import SCOPE_PATH, ShadowMonitor
from gefi_model.ops.monitoring_records import (
    Cohort,
    Fallback,
    Feed,
    Forecast,
    MonitorPolicy,
    Observation,
    Outcome,
    RegimeWeight,
    Source,
    Thresholds,
)
from gefi_model.ops.monitoring_store import MAX_BATCH, MonitorStore
from gefi_model.policy.ledger import AuditCheckpoint
from gefi_model.policy.signing import Keyring

PIN = "cc38353703a7134e98afc50ff41cb3a9e31203db"
WINDOW = 60
HORIZON = 10
DELAY = 10


def source(label: str, *, at: int = NOW, until: int = NOW + 7200) -> Source:
    return Source(
        data_sha256=digest(["fake-data", label]),
        release_sha256=digest(["fake-release", label]),
        available_at=at,
        expires_at=until,
    )


def template(*, minority: bool = False) -> MonitorPolicy:
    aggregate = Cohort(
        name="all",
        minimum_forecasts=4,
        minimum_labels=4,
        minimum_negatives=2,
        feature_reference=(10_000, 0),
        regime_reference=(RegimeWeight(regime="calm", weight_bps=10_000),),
        limits=Thresholds(
            missing_bps=2000,
            coverage_shortfall_bps=2000,
            out_of_distribution_bps=2000,
            feature_shift_bps=2000,
            regime_shift_bps=2000,
            error_bps=2000,
            calibration_bps=2500,
            false_positive_bps=3000,
            stale_bps=2000,
            cost_microusd=30,
        ),
    )
    return MonitorPolicy(
        feed=Feed(
            tenant="synthetic-tenant",
            specialist="synthetic-event-risk",
            model_version="v1",
            model_sha256=digest("fake model"),
            product_revision=PIN,
            features_sha256=digest("fake features"),
            detector_sha256=digest("fake detector"),
            target_sha256=digest("fake binary outcome"),
            horizon_seconds=HORIZON,
        ),
        reference_sha256=digest("predeclared synthetic reference"),
        issued_at=NOW,
        expires_at=NOW + 3600,
        anchor=NOW,
        window_seconds=WINDOW,
        label_delay_seconds=DELAY,
        cooldown_seconds=180,
        classifier_cutoff_bps=5000,
        cohorts=(aggregate, aggregate.model_copy(update={"name": "minority", "region": "other"}))
        if minority
        else (aggregate,),
    )


@dataclass
class Harness:
    world: World
    policy: MonitorPolicy
    grant: str
    store: MonitorStore
    fallback: bool = False

    @classmethod
    def create(cls, folder: Path, *, minority: bool = False, fallback: bool = False) -> Harness:
        world = World(folder)
        world.start()
        policy = template(minority=minority)
        grant = world.register(
            {
                **world.grant_body(),
                "repo": "GenerativeFinance/gefi",
                "base_sha": PIN,
                "task_digest": policy.identity(),
                "capabilities": ["repo_read"],
                "read_paths": [SCOPE_PATH],
                "write_paths": [],
                "commands": [],
            }
        )
        store = MonitorStore(
            folder / "monitor.sqlite3", clock=lambda: world.now, feed=policy.feed.identity(), expected_head=None
        )
        return cls(world, policy, grant, store, fallback)

    def monitor(
        self,
        *,
        store: MonitorStore | None = None,
        allowed: Callable[[Source], bool] = lambda _: True,
        checkpoint: AuditCheckpoint | None = None,
    ) -> ShadowMonitor:
        fallback = Fallback(
            feed_sha256=self.policy.feed.identity(),
            route_sha256=digest("verified synthetic simpler route"),
            verification=source("previous-verification", until=NOW + 600),
            reviewed_at=NOW,
        )
        return ShadowMonitor(
            store or self.store,
            ledger=self.world.ledger,
            audit_checkpoint=checkpoint or self.world.ledger.audit_checkpoint(),
            caller=self.world.caller,
            grant=self.grant,
            approval=self.world.signed("k-operator", self.policy.to_wire()),
            keyring=Keyring(KEYS),
            evidence_allowed=allowed,
            fallback=self.world.signed("k-reviewer", fallback.to_wire()) if self.fallback else None,
        )

    def head(self) -> str:
        value = self.store.head()[1]
        assert value is not None
        return value

    def reopened(self, expected: str) -> MonitorStore:
        return MonitorStore(
            self.store.path, clock=lambda: self.world.now, feed=self.policy.feed.identity(), expected_head=expected
        )


def rows(
    feed: str,
    index: int,
    *,
    count: int = 20,
    wrong: int = 0,
    minority: int = 0,
    shock: bool = False,
    minority_only: bool = False,
) -> Iterator[tuple[Forecast, Outcome]]:
    at = NOW + index * WINDOW + 1
    features = source(f"features-{index}")
    results = source(f"outcomes-{index}", at=at + HORIZON)
    for i in range(count):
        other = i >= count - minority
        truth = bool(i % 2)
        error = i < wrong or (minority_only and other)
        forecast = Forecast(
            feed_sha256=feed,
            id=f"event-{index}-{i}",
            asset="synthetic-asset",
            region="other" if other else "main",
            regime="changed" if shock else "calm",
            predicted_at=at,
            matures_at=at + HORIZON,
            probability_bps=9000 if truth != error else 1000,
            feature_bin=1 if shock else 0,
            cost_microusd=80 if shock else 10,
            features=features,
        )
        label = Outcome(
            feed_sha256=feed,
            prediction=forecast.id,
            revision=1,
            released_at=at + HORIZON,
            observed=truth,
            source=results,
        )
        yield forecast, label


def batch(monitor: ShadowMonitor, observations: Iterable[Observation]) -> int:
    remaining = iter(observations)
    written = 0
    while part := tuple(islice(remaining, MAX_BATCH)):
        written += monitor.append(part)
    return written
