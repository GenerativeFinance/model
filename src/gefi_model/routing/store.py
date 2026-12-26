"""Versioned routing tables on disk with compare-and-swap activation and rollback.

Generations are immutable files. `current` names the active one and is replaced atomically. Rolling back only moves
the pointer, so an older table returns exactly as it was; its own expiry still applies.
"""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference.clearance import validate as validate_clearance
from gefi_model.adapters.inference.profiling.approval import validate as validate_profile
from gefi_model.adapters.inference.profiling.canon import Record, Refusal, check_seal, strict_loads, when
from gefi_model.adapters.inference.profiling.measure import usable, verify
from gefi_model.contracts import QualificationReceipt
from gefi_model.routing.engine import validate_table
from gefi_model.routing.gate import SCHEMA as ASSESSMENT_SCHEMA


@dataclass(frozen=True)
class Proofs:
    """Everything a table refers to by digest. `suites` names the evaluation suite that qualifies each skill."""

    profiles: Sequence[Record] = ()
    measurements: Sequence[Record] = ()
    qualifications: Sequence[QualificationReceipt] = ()
    assessments: Sequence[Record] = ()
    clearances: Sequence[Record] = ()
    suites: Mapping[str, str] = field(default_factory=dict)


def check_profile(route: Record, profile: Record | None) -> Record:
    """The route may promise only what its approved profile allows."""
    if profile is None:
        raise Refusal("route_profile_missing")
    if (route["model_id"], route["weight_digest"]) != (profile["model_id"], profile["weight_digest"]):
        raise Refusal("route_differs_from_profile")
    if profile["approval"] is None:
        raise Refusal("route_profile_not_approved")
    if any(route[name] > profile["limits"][name] for name in ("context_tokens", "max_output_tokens")):
        raise Refusal("route_exceeds_profile_limits")
    return profile


def check_clearance(route: Record, clearance: Record | None, start: str) -> None:
    """A route may offer private data to a model only where a person has cleared this exact profile for it, for as
    long as the route relies on it."""
    private = set(route["data_classes"]) - {"public"}
    if not private:
        return
    if clearance is None or private - set(clearance["data_classes"]):
        raise Refusal("route_clearance_missing")
    if clearance["weight_digest"] != route["weight_digest"]:
        raise Refusal("route_clearance_for_other_weights")
    ends = [when(item["expires_at"]) for item in route["evidence"].values()]
    if when(clearance["approved_at"]) > when(start) or max(ends, default=when(start)) > when(clearance["expires_at"]):
        raise Refusal("route_evidence_outlives_clearance")


def check_measurement(profile: Record, receipt: Record | None) -> None:
    if receipt is None:
        raise Refusal("route_measurement_missing")
    problems = usable(receipt, profile)
    if problems:
        raise Refusal("route_measurement_not_usable:" + ",".join(problems))


def check_qualification(
    route: Record, evidence: Record, receipt: QualificationReceipt | None, suite: str | None, start: str
) -> None:
    """An independent evaluator must have qualified exactly this runtime profile, with the suite for this skill and for
    the whole time we rely on it.

    The receipt type already refuses self-qualification, mock runs and open blockers.
    """
    if receipt is None:
        raise Refusal("route_qualification_missing")
    if receipt.outcome != "qualified":
        raise Refusal("route_not_qualified")
    if (receipt.subject.kind, receipt.subject.digest) != ("model", route["profile_digest"]):
        raise Refusal("route_qualification_for_other_subject")
    if receipt.suite_digest != suite:
        raise Refusal("route_qualification_for_other_suite")
    if when(receipt.valid_from) > when(start):
        raise Refusal("route_qualification_not_yet_valid")
    if when(evidence["expires_at"]) > when(receipt.valid_until):
        raise Refusal("route_evidence_outlives_qualification")


def check_evidence(table: Record, proofs: Proofs) -> None:
    """Every route needs its profile, a measurement and a qualification of that profile. Every route beside the control
    also needs an `enable` assessment of these two exact profiles."""
    assessments = {check_seal(item, ASSESSMENT_SCHEMA)["digest"]: item for item in proofs.assessments}
    receipts = {item.digest(): item for item in proofs.qualifications}
    profiles = {validate_profile(item)["digest"]: item for item in proofs.profiles}
    measurements = {verify(item)["digest"]: item for item in proofs.measurements}
    clearances = {validate_clearance(item)["profile_digest"]: item for item in proofs.clearances}
    subjects = {
        r["route_id"]: {"route_id": r["route_id"], "profile_digest": r["profile_digest"]} for r in table["routes"]
    }
    for route in table["routes"]:
        profile = check_profile(route, profiles.get(route["profile_digest"]))
        check_clearance(route, clearances.get(route["profile_digest"]), table["created_at"])
        for skill, evidence in route["evidence"].items():
            control = table["controls"].get(skill)
            if control is None:
                raise Refusal("route_skill_without_control")
            check_measurement(profile, measurements.get(evidence["measurement_digest"]))
            check_qualification(
                route,
                evidence,
                receipts.get(evidence["qualification_digest"]),
                proofs.suites.get(skill),
                table["created_at"],
            )
            if control == route["route_id"]:
                continue
            proof = assessments.get(evidence["assessment_digest"])
            if proof is None:
                raise Refusal("route_assessment_missing")
            if (proof["outcome"], proof["skill"], proof["control"], proof["candidate"]) != (
                "enable",
                skill,
                subjects[control],
                subjects[route["route_id"]],
            ):
                raise Refusal("route_assessment_does_not_enable")
            arm = proof["arms"]["candidate"]
            if any(
                evidence[key] != arm[key]
                for key in ("attempted", "accepted", "valid_tool_milli", "microusd_per_accepted_task", "latency_p95_us")
            ):
                raise Refusal("route_evidence_differs_from_assessment")


class RouteStore:
    def __init__(self, directory: str | Path) -> None:
        self.root = Path(directory)
        (self.root / "generations").mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        with open(self.root / "lock", "w", encoding="utf-8") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def _write(self, path: Path, text: str, *, new: bool) -> None:
        temporary = path.with_name(path.name + ".tmp")
        with open(temporary, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if new and path.exists():
            raise Refusal("route_generation_exists")
        os.replace(temporary, path)

    def _path(self, generation: int) -> Path:
        return self.root / "generations" / f"{generation:08d}.json"

    def read(self, generation: int) -> Record:
        try:
            table = validate_table(strict_loads(self._path(generation).read_bytes()))
        except OSError as error:
            raise Refusal("route_generation_missing") from error
        if table["generation"] != generation:
            raise Refusal("route_generation_mismatch")
        return table

    def current(self) -> Record | None:
        try:
            pointer = strict_loads((self.root / "current").read_bytes())
        except FileNotFoundError:
            return None
        table = self.read(pointer["generation"])
        if table["digest"] != pointer["digest"]:
            raise Refusal("route_pointer_mismatch")
        return table

    def _latest(self) -> Any:
        return max((int(p.stem) for p in (self.root / "generations").glob("*.json")), default=0)

    def _point(self, table: Record) -> None:
        self._write(
            self.root / "current", json.dumps({"generation": table["generation"], "digest": table["digest"]}), new=False
        )

    def publish(
        self,
        table: Record,
        proofs: Proofs,
        *,
        expected: str | None,
    ) -> None:
        """Add and activate the next generation. `expected` is the digest the caller believes is active, or None."""
        validate_table(table)
        check_evidence(table, proofs)
        with self._locked():
            active, latest = self.current(), self._latest()
            if (active and active["digest"]) != expected:
                raise Refusal("route_table_conflict")
            if table["generation"] != latest + 1 or table["previous"] != (
                self.read(latest)["digest"] if latest else None
            ):
                raise Refusal("route_table_history")
            self._write(self._path(table["generation"]), json.dumps(table, sort_keys=True, indent=1), new=True)
            self._point(table)

    def rollback(self, generation: int, *, expected: str | None, now: str) -> Any:
        with self._locked():
            active, target = self.current(), self.read(generation)
            if (active and active["digest"]) != expected:
                raise Refusal("route_table_conflict")
            if when(target["expires_at"]) <= when(now):
                raise Refusal("rollback_target_expired")
            self._point(target)
            return target
