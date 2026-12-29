"""Import one job attempt's detached artifact, and keep only sanitized, verified facts about it.

The archive is checked against the digest in the receipt, unpacked in quarantine by the pinned upstream code, verified
against the closed manifest, redacted and thrown away. What stays is one sealed record per run attempt and lane.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol

from gefi_model.adapters.ci.contracts import CiReceipt
from gefi_model.adapters.repo.files import is_sealed, pretty, seal, write_atomic
from gefi_model.canonical import digest
from gefi_model.contracts.common import parse_timestamp
from gefi_model.errors import GefiModelError

VERSION = "gefi-model-ci-evidence/1"
MANIFESTS = ("gefi-ci-artifact-manifest/v1",)
MAX_ARCHIVE = 64 * 1024 * 1024


class EvidenceError(GefiModelError):
    """The import would mix up two runs, or a stored record is damaged."""


class Upstream(Protocol):
    def call(self, operation: str, request: dict[str, Any]) -> dict[str, Any]: ...


def _facts(receipt: CiReceipt) -> dict[str, Any]:
    """The receipt without the time it was observed, which changes on every fetch and means nothing here."""
    return {k: v for k, v in receipt.to_wire().items() if k != "observed_at"}


def _nothing(state: str, code: str | None = None) -> dict[str, Any]:
    return {"state": state, "findings": [{"code": code}] if code else []}


def comparable(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Verified attempts of the same workflow revision, event, lane and tested source."""
    a, b = left["receipt"], right["receipt"]
    x, y = left["evidence"], right["evidence"]
    return (
        x["state"] == y["state"] == "verified"
        and bool(x.get("source_sha256"))
        and x["source_sha256"] == y.get("source_sha256")
        and all(
            a[k] == b[k]
            for k in ("repo", "lane", "event", "head_sha", "tested_sha", "workflow_path", "workflow_sha", "integration")
        )
        and (a["run_id"], a["run_attempt"], a["job_id"]) != (b["run_id"], b["run_attempt"], b["job_id"])
    )


class EvidenceStore:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve() / "ci"

    @contextmanager
    def _writer(self) -> Iterator[None]:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (self.root / "lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def _path(self, repo: str, run_id: int, attempt: int, lane: str) -> Path:
        return self.root / "records" / digest([repo, run_id, attempt, lane])[:32]

    def _read(self, path: Path) -> dict[str, Any]:
        try:
            record: dict[str, Any] = json.loads(path.read_bytes())
        except ValueError as error:
            raise EvidenceError("ci_record_corrupt", path.name) from error
        if not is_sealed(record) or record.get("version") != VERSION:
            raise EvidenceError("ci_record_corrupt", path.name)
        return record

    def records(self) -> list[dict[str, Any]]:
        folder = self.root / "records"
        return [self._read(p) for p in sorted(folder.glob("[0-9a-f]*"))] if folder.is_dir() else []

    def get(self, repo: str, run_id: int, attempt: int, lane: str) -> dict[str, Any]:
        path = self._path(repo, run_id, attempt, lane)
        if not path.is_file():
            raise EvidenceError("ci_record_missing", f"run {run_id} attempt {attempt} {lane}")
        return self._read(path)

    def attempts(self, record: dict[str, Any]) -> list[dict[str, Any]]:
        """Other verified attempts that are comparable to this result."""
        return [r for r in self.records() if comparable(record, r)]

    def _evidence(
        self, receipt: CiReceipt, archive: Path | None, bridge: Upstream, expected_ids: dict[str, list[str]] | None
    ) -> dict[str, Any]:
        if receipt.artifact is None:
            return _nothing("absent") if archive is None else _nothing("rejected", "archive_without_artifact")
        if receipt.artifact_state == "expired":
            return _nothing("expired")
        if archive is None:
            late = parse_timestamp(receipt.artifact.expires_at) <= parse_timestamp(receipt.observed_at)
            return _nothing("expired" if late else "absent", None if late else "archive_not_supplied")
        if archive.is_symlink() or not archive.is_file() or archive.stat().st_size > MAX_ARCHIVE:
            return _nothing("rejected", "archive_unsafe")
        data = archive.read_bytes()
        if hashlib.sha256(data).hexdigest() != receipt.artifact.sha256:
            return _nothing("rejected", "archive_digest_mismatch")
        expected: dict[str, Any] = {
            "repository": receipt.repo, "sha": receipt.tested_sha, "run_id": str(receipt.run_id),
            "run_attempt": receipt.run_attempt, "job": receipt.lane,
        }  # fmt: skip
        if receipt.job_id is not None:
            expected["job_id"] = str(receipt.job_id)
        with tempfile.TemporaryDirectory(prefix="gefi-ci-") as folder:
            copy = Path(folder, "artifact.zip")  # the bytes that were hashed, not whatever the path holds later
            copy.write_bytes(data)
            os.chmod(copy, 0o400)
            answer = bridge.call(
                "ci_import",
                {
                    "archive": str(copy), "quarantine": str(Path(folder, "quarantine")), "expected": expected,
                    "expected_ids": expected_ids or {},
                },
            )  # fmt: skip
        state = answer["verdict"]
        findings = list(answer["findings"])
        if state != "rejected" and answer["manifest_schema"] not in (None, *MANIFESTS):
            state, findings = "rejected", [*findings, {"code": "manifest_schema_unsupported"}]
        if state == "verified" and answer["lane"] != receipt.lane:
            state, findings = "rejected", [*findings, {"code": "lane_mismatch"}]
        if state == "verified" and answer["report_error"]:
            state, findings = "rejected", [*findings, {"code": answer["report_error"]}]
        kept = ("source_sha256", "report_status", "checks", "uncovered", "assertions", "redactions")
        out = {"state": state, "findings": findings, "manifest_sha256": answer["manifest_sha256"]}
        if state == "verified":
            out |= {k: answer[k] for k in kept}
        return {**out, "policies": answer["policies"], "upstream": answer["upstream"]["commit"]}

    def add(
        self, receipt: CiReceipt, archive: Path | None, bridge: Upstream,
        expected_ids: dict[str, list[str]] | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        """Store one record. The same import again changes nothing; a contradicting one is refused."""
        evidence = self._evidence(receipt, archive, bridge, expected_ids)
        facts = _facts(receipt)
        record = seal({"version": VERSION, "receipt": facts, "receipt_digest": digest(facts), "evidence": evidence})
        with self._writer():
            others = self.records()
            for other in others:
                theirs, mine = other["receipt"]["artifact"], facts["artifact"]
                if not theirs or not mine or theirs["id"] != mine["id"]:
                    continue
                run = ("repo", "run_id", "run_attempt", "lane")
                if theirs["sha256"] != mine["sha256"] or any(other["receipt"][k] != facts[k] for k in run):
                    raise EvidenceError("ci_artifact_conflict", f"artifact {mine['id']} is recorded for another result")
            path = self._path(receipt.repo, receipt.run_id, receipt.run_attempt, receipt.lane)
            if path.is_file():
                old = self._read(path)
                if old["digest"] == record["digest"]:
                    return {"status": "duplicate", "record": old}
                fixed = ("artifact", "artifact_state")
                same_run = all(old["receipt"][k] == v for k, v in facts.items() if k not in fixed)
                if old["evidence"]["state"] == "verified" and same_run and evidence["state"] in ("expired", "absent"):
                    return {"status": "duplicate", "record": old}  # it was collected before the artifact expired
                if not same_run or old["evidence"]["state"] != "absent":
                    raise EvidenceError("ci_import_conflict", f"run {receipt.run_id} attempt {receipt.run_attempt}")
            write_atomic(path, pretty(record))
        return {"status": "imported", "record": record}
