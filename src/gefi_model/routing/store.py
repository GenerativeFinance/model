"""Versioned routing tables on disk with compare-and-swap activation and rollback.

Generations are immutable files. `current` names the active one and is replaced atomically. Rolling back only moves
the pointer, so an older table returns exactly as it was; its own expiry still applies.
"""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference.profiling.canon import Record, Refusal, check_seal, strict_loads, when
from gefi_model.contracts import QualificationReceipt
from gefi_model.routing.engine import validate_table
from gefi_model.routing.gate import SCHEMA as ASSESSMENT_SCHEMA


def check_qualification(route: Record, evidence: Record, receipt: QualificationReceipt | None) -> None:
    """An independent evaluator must have qualified exactly this runtime profile, for at least as long as we rely on it.

    The receipt type already refuses self-qualification, mock runs and open blockers.
    """
    if receipt is None:
        raise Refusal("route_qualification_missing")
    if receipt.outcome != "qualified":
        raise Refusal("route_not_qualified")
    if (receipt.subject.kind, receipt.subject.digest) != ("model", route["profile_digest"]):
        raise Refusal("route_qualification_for_other_subject")
    if evidence["expires_at"] > receipt.valid_until:
        raise Refusal("route_evidence_outlives_qualification")


def check_evidence(
    table: Record, assessments: Sequence[Record], qualifications: Sequence[QualificationReceipt]
) -> None:
    """Every route needs a qualification, and every route beside the control an `enable` assessment against it."""
    known = {check_seal(item, ASSESSMENT_SCHEMA)["digest"]: item for item in assessments}
    receipts = {item.digest(): item for item in qualifications}
    for route in table["routes"]:
        for skill, evidence in route["evidence"].items():
            control = table["controls"].get(skill)
            if control is None:
                raise Refusal("route_skill_without_control")
            check_qualification(route, evidence, receipts.get(evidence["qualification_digest"]))
            if control == route["route_id"]:
                continue
            proof = known.get(evidence["assessment_digest"])
            if proof is None:
                raise Refusal("route_assessment_missing")
            if (proof["outcome"], proof["skill"], proof["control"], proof["candidate"]) != (
                "enable",
                skill,
                control,
                route["route_id"],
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
        assessments: Sequence[Record],
        qualifications: Sequence[QualificationReceipt],
        *,
        expected: str | None,
    ) -> None:
        """Add and activate the next generation. `expected` is the digest the caller believes is active, or None."""
        validate_table(table)
        check_evidence(table, assessments, qualifications)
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
