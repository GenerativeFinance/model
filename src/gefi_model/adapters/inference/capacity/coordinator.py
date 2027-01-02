"""Durable job queue for independent workers: authenticated messages, expiring leases, fencing and one completion.

Admission pushes back before the queue is full: it closes at a high mark and opens again at a low one, and each tenant
has its own share. A job that nobody started in time expires instead of running for no one. Tenants take turns, and so
do the projects of one tenant. With `Health`, a worker that keeps failing rests, and a failed job goes elsewhere. A
worker runs jobs of one tenant at a time, and a loaded model that served another tenant is loaded afresh (`clean`),
because its cache may hold that tenant's text.

Each worker belongs to one host and each host has its own memory budget. A job must fit on a single host; budgets are
never added together. The coordinator is the only clock. It grants a lease as a duration, and the worker counts that
duration from the moment it *sent* the request, so an honest worker always stops before the job is given to another.
A worker that does not stop is fenced: its completion carries an old fence number and is refused.

`handle` turns request bytes into reply bytes and opens no listener. Jobs are read-only with no network. They return a
result digest; nothing here settles, publishes or merges.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference.capacity.health import NO_FAULT, Health, state
from gefi_model.adapters.inference.capacity.placement import choose
from gefi_model.adapters.inference.profiling.canon import (
    HEX64,
    IDENT,
    Record,
    Refusal,
    canonical,
    digest,
    need_int,
    need_keys,
    need_str,
    strict_loads,
)

JOB_SCHEMA = "gefi.model.job.v1"
MESSAGE = b"gefi.model.worker-message.v1\0"
REPLY = b"gefi.model.worker-reply.v1\0"
KINDS = ("inference", "execution")
JOB_FIELDS = (
    "schema",
    "job_id",
    "kind",
    "profile_digest",
    "weight_bytes",
    "run_bytes",
    "input_digest",
    "base_commit",
    "effects",
    "network",
    "lease_ms",
    "timeout_ms",
    "max_attempts",
)
MAX_MESSAGE_BYTES = 1 << 16
_TABLES = """
CREATE TABLE IF NOT EXISTS workers (worker_id TEXT PRIMARY KEY, instance TEXT NOT NULL, seq INTEGER NOT NULL,
  resident TEXT,
  resident_bytes INTEGER NOT NULL DEFAULT 0, resident_tenant TEXT);
CREATE TABLE IF NOT EXISTS jobs (
  position INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT UNIQUE NOT NULL, manifest TEXT NOT NULL, digest TEXT NOT NULL,
  state TEXT NOT NULL, submitted_ms INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  fence INTEGER NOT NULL DEFAULT 0, worker_id TEXT, instance TEXT, started_ms INTEGER, expires_ms INTEGER,
  cancel INTEGER NOT NULL DEFAULT 0, result_digest TEXT, finished_ms INTEGER,
  tenant TEXT NOT NULL DEFAULT 'default', start_by_ms INTEGER);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs (state, position);
CREATE TABLE IF NOT EXISTS events (
  at_ms INTEGER NOT NULL, kind TEXT NOT NULL, job_id TEXT, worker_id TEXT, fence INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS admission (one INTEGER PRIMARY KEY CHECK (one = 1), closed INTEGER NOT NULL);
INSERT OR IGNORE INTO admission VALUES (1, 0);
"""
# Columns that a queue file of an earlier version does not have.
_ADDED = (
    ("workers", "resident_tenant", "TEXT"),
    ("jobs", "tenant", "TEXT NOT NULL DEFAULT 'default'"),
    ("jobs", "start_by_ms", "INTEGER"),
    ("jobs", "project", "TEXT NOT NULL DEFAULT 'default'"),
    ("jobs", "priority", "INTEGER NOT NULL DEFAULT 0 CHECK (priority BETWEEN 0 AND 2)"),
    ("jobs", "failed_on", "TEXT"),
    ("jobs", "failed_ms", "INTEGER"),
    ("workers", "failures", "INTEGER NOT NULL DEFAULT 0"),
    ("workers", "rests", "INTEGER NOT NULL DEFAULT 0"),
    ("workers", "rest_until_ms", "INTEGER NOT NULL DEFAULT 0"),
    ("workers", "seen_ms", "INTEGER"),
)
# Claims, estimates and deadline sweeps use indexes maintained with the job rows. A job kind is read from its
# manifest. With or without the indexes the queue has one source of truth and the same answers.
_KIND = "json_extract(manifest, '$.kind')"
_QUEUE_PROFILE = "COALESCE(json_extract(manifest, '$.profile_digest'), '')"
INDEXES = {
    "jobs_history": f"({_KIND}, state, finished_ms, position, started_ms)",
    "jobs_tenant_turn": "(tenant, started_ms)",
    "jobs_project_turn": "(tenant, project, started_ms)",
    "jobs_waiting_profile": f"({_QUEUE_PROFILE}, position) WHERE state = 'queued'",
    "jobs_lease_due": "(state, expires_ms) WHERE state = 'leased' AND expires_ms IS NOT NULL",
    "jobs_start_due": "(state, start_by_ms) WHERE state = 'queued' AND start_by_ms IS NOT NULL",
    "jobs_retry_due": "(state, failed_ms) WHERE state = 'queued' AND failed_ms IS NOT NULL",
}
MAX_SAMPLES = 1000


@dataclass(frozen=True)
class Admission:
    """Limits of the queue. `high` closes it for new jobs and `low` opens it again, so that it does not flap."""

    max_queue: int = 1000
    high: int | None = None
    low: int | None = None
    tenant_queue: int | None = None
    tenant_running: int | None = None

    def __post_init__(self) -> None:
        need_int(self.max_queue, "max_queue", 1)
        if (self.high is None) != (self.low is None):
            raise Refusal("queue_marks_incomplete")
        if self.high is not None and self.low is not None:
            need_int(self.high, "queue_high_mark", 1, self.max_queue)
            need_int(self.low, "queue_low_mark", 0, self.high - 1)
        for name in ("tenant_queue", "tenant_running"):
            if getattr(self, name) is not None:
                need_int(getattr(self, name), name, 1)


def job(
    *,
    job_id: str,
    kind: str,
    input_digest: str,
    base_commit: str,
    run_bytes: int,
    profile_digest: str | None = None,
    weight_bytes: int = 0,
    lease_ms: int = 60_000,
    timeout_ms: int = 3_600_000,
    max_attempts: int = 3,
) -> Record:
    return validate_job(
        {
            "schema": JOB_SCHEMA,
            "job_id": job_id,
            "kind": kind,
            "profile_digest": profile_digest,
            "weight_bytes": weight_bytes,
            "run_bytes": run_bytes,
            "input_digest": input_digest,
            "base_commit": base_commit,
            "effects": "none",
            "network": "none",
            "lease_ms": lease_ms,
            "timeout_ms": timeout_ms,
            "max_attempts": max_attempts,
        }
    )


def validate_job(raw: Record) -> Record:
    need_keys(raw, "job", JOB_FIELDS)
    if raw["schema"] != JOB_SCHEMA or raw["kind"] not in KINDS:
        raise Refusal("job_malformed")
    if raw["effects"] != "none" or raw["network"] != "none":
        raise Refusal("job_scope_not_allowed")
    need_str(raw["job_id"], "job_id", IDENT)
    need_str(raw["input_digest"], "input_digest", HEX64)
    if (
        not isinstance(raw["base_commit"], str)
        or len(raw["base_commit"]) != 40
        or set(raw["base_commit"]) - set("0123456789abcdef")
    ):
        raise Refusal("base_commit_invalid")
    need_int(raw["run_bytes"], "run_bytes", 1)
    if raw["kind"] == "inference":
        need_str(raw["profile_digest"], "profile_digest", HEX64)
        need_int(raw["weight_bytes"], "weight_bytes", 1)
    elif raw["profile_digest"] is not None or raw["weight_bytes"] != 0:
        raise Refusal("execution_job_has_model")
    need_int(raw["timeout_ms"], "timeout_ms", need_int(raw["lease_ms"], "lease_ms", 1000, 600_000))
    need_int(raw["max_attempts"], "max_attempts", 1, 10)
    return raw


def sign(key: bytes, domain: bytes, body: Record) -> str:
    return hmac.new(key, domain + canonical(body), hashlib.sha256).hexdigest()


class Coordinator:
    """`hosts` is {host_id: budget_bytes} and `workers` is {worker_id: {key, host_id, kinds, slots, profiles}}.

    Both come from the operator. A worker proves that it holds its key. It cannot declare its host, memory or models.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        hosts: Any,
        workers: Any,
        now_ms: Callable[[], int],
        policy: str = "locality",
        max_queue: int = 1000,
        admission: Admission | None = None,
        health: Health | None = None,
    ) -> None:
        for worker_id, item in workers.items():
            need_str(worker_id, "worker_id", IDENT)
            need_keys(item, "worker", ("key", "host_id", "kinds", "slots", "profiles"))
            if len(item["key"]) < 32:
                raise Refusal("worker_key_too_short")
            if item["host_id"] not in hosts or not item["kinds"] or set(item["kinds"]) - set(KINDS):
                raise Refusal("worker_malformed")
            need_int(item["slots"], "slots", 1, 64)
        self.hosts, self.workers, self.now_ms, self.policy = hosts, workers, now_ms, policy
        self.admission = admission or Admission(max_queue=max_queue)
        self.rules = health
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.executescript(_TABLES)
            with self._transaction():
                for table, column, kind in _ADDED:
                    if column not in {row["name"] for row in self.db.execute(f"PRAGMA table_info({table})")}:
                        self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
            self._index()
        except BaseException:
            self.db.close()
            raise

    def _index(self) -> None:
        """Each index is built whole or not at all, so an interrupted start leaves nothing half done."""
        try:
            for name, columns in INDEXES.items():
                self.db.execute(f"CREATE INDEX IF NOT EXISTS {name} ON jobs {columns}")
        except sqlite3.OperationalError as error:
            if "malformed JSON" not in str(error):
                raise
            raise Refusal("queue_manifest_damaged") from error

    def check(self) -> list[str]:
        """What is wrong between the jobs and their indexes, as SQLite finds it. Reads the whole file; empty is good."""
        found = [str(row[0]) for row in self.db.execute("PRAGMA integrity_check(20)")]
        return [] if found == ["ok"] else found

    def rebuild(self) -> None:
        """Make the indexes again from the jobs, which are not changed. If that fails, the old ones stay."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            for name in INDEXES:
                self.db.execute(f"DROP INDEX IF EXISTS {name}")
            self._index()
        except BaseException:  # also a refusal, which `_transaction` would commit without the indexes
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def close(self) -> None:
        self.db.close()

    # Operator side

    def submit(
        self,
        manifest: Record,
        *,
        tenant: str = "default",
        project: str = "default",
        start_within_ms: int | None = None,
        priority: int = 0,
    ) -> str:
        """Queue a job once. The same manifest again is a no-op; the same id with other content is refused.

        The service that calls this states the tenant, project and priority. A worker never does."""
        validate_job(manifest)
        need_str(tenant, "tenant", IDENT)
        need_str(project, "project", IDENT)
        need_int(priority, "job_priority", 0, 2)
        if start_within_ms is not None:
            need_int(start_within_ms, "start_within_ms", 1)
        with self._transaction():
            self._expire()
            known = self._job(manifest["job_id"])
            if known:
                if (known["digest"], known["tenant"], known["project"], known["priority"]) != (
                    digest(JOB_SCHEMA, manifest),
                    tenant,
                    project,
                    priority,
                ):
                    raise Refusal("job_id_reused")
                return "known"
            able = [
                w
                for w in self.workers.values()
                if manifest["kind"] in w["kinds"]
                and (manifest["profile_digest"] is None or manifest["profile_digest"] in w["profiles"])
            ]
            if not able:
                raise Refusal("no_worker_for_job")
            if all(manifest["weight_bytes"] + manifest["run_bytes"] > self.hosts[w["host_id"]] for w in able):
                raise Refusal("job_fits_no_single_host")
            self._admit(tenant)
            now = self.now_ms()
            self.db.execute(
                "INSERT INTO jobs (job_id, manifest, digest, state, submitted_ms, tenant, project, "
                "start_by_ms, priority) "
                "VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?)",
                (
                    manifest["job_id"],
                    canonical(manifest).decode(),
                    digest(JOB_SCHEMA, manifest),
                    now,
                    tenant,
                    project,
                    None if start_within_ms is None else now + start_within_ms,
                    priority,
                ),
            )
            self._event("submitted", manifest["job_id"])
            return "queued"

    def _admit(self, tenant: str) -> None:
        limits, queued = self.admission, self._queued()
        total = sum(queued.values())
        if total >= limits.max_queue:
            raise Refusal("queue_full")
        if self._closed(total):
            raise Refusal("queue_busy")
        if limits.tenant_queue is not None and queued.get(tenant, 0) >= limits.tenant_queue:
            raise Refusal("tenant_queue_full")

    def _queued(self) -> dict[str, int]:
        rows = self.db.execute("SELECT tenant, COUNT(*) AS n FROM jobs WHERE state = 'queued' GROUP BY tenant")
        return {row["tenant"]: row["n"] for row in rows}

    def _closed(self, total: int) -> bool:
        """The mark survives a restart, because it is stored with the queue."""
        high, low = self.admission.high, self.admission.low
        if high is None or low is None:
            return False
        was = bool(self.db.execute("SELECT closed FROM admission").fetchone()[0])
        now = total > low if was else total >= high
        if now != was:
            self.db.execute("UPDATE admission SET closed = ?", (int(now),))
            self._event("admission_closed" if now else "admission_opened", detail=str(total))
        return now

    def pressure(self) -> Record:
        """What a caller needs in order to slow down. Counts only: no job and no name of another tenant."""
        with self._transaction():
            self._expire()
            queued = self._queued()
            total = sum(queued.values())
            oldest = self.db.execute("SELECT MIN(submitted_ms) FROM jobs WHERE state = 'queued'").fetchone()[0]
            running = self.db.execute("SELECT COUNT(*) FROM jobs WHERE state = 'leased'").fetchone()[0]
            return {
                "open": not self._closed(total) and total < self.admission.max_queue,
                "queued": total,
                "running": running,
                "tenants_waiting": len(queued),
                "oldest_wait_ms": 0 if oldest is None else self.now_ms() - oldest,
            }

    def outlook(self, kind: str, *, last: int = 50) -> Record:
        """How long a new job of this kind would wait, from the last finished ones. An estimate for a caller who may
        still decide not to queue. It ignores turns, models and sizes, and it is null when too little is known."""
        if kind not in KINDS:
            raise Refusal("job_kind_unknown")
        need_int(last, "outlook_samples", 1, MAX_SAMPLES)
        with self._transaction():
            self._expire()
            spent, ahead = self._history(kind, last)
        states = {name: item["state"] for name, item in self.health().items()}
        slots = sum(
            1 if states[name] == "probation" else w["slots"]
            for name, w in self.workers.items()
            if kind in w["kinds"] and states[name] not in ("resting", "unseen")
        )
        typical = spent[len(spent) // 2] if len(spent) >= 5 else None
        wait = None if typical is None or not slots else max(0, ahead - slots + 1) * typical // slots
        return {
            "kind": kind,
            "samples": len(spent),
            "service_ms_p50": typical,
            "slots": slots,
            "jobs_ahead": ahead,
            "estimated_wait_ms": wait,
        }

    def _history(self, kind: str, last: int) -> tuple[list[int], int]:
        """The sorted times of the last finished jobs, and how many are waiting or running."""
        rows = self.db.execute(
            f"SELECT finished_ms - started_ms FROM jobs WHERE {_KIND} = ? AND state = 'done' "  # noqa: S608
            "ORDER BY finished_ms DESC, position DESC LIMIT ?",
            (kind, last),
        )
        spent = sorted(row[0] for row in rows)
        ahead = self.db.execute(
            f"SELECT COUNT(*) FROM jobs WHERE {_KIND} = ? AND state IN ('queued', 'leased')",  # noqa: S608
            (kind,),
        ).fetchone()[0]
        return spent, ahead

    def _served(self, places: set[tuple[str, str]]) -> tuple[dict[str, int], dict[tuple[str, str], int]]:
        """When each tenant and each project that waits now was last served. Who never was is left out."""
        tenants, projects = {}, {}
        for tenant in {tenant for tenant, _ in places}:
            tenants[tenant] = self.db.execute(
                "SELECT MAX(started_ms) FROM jobs WHERE tenant = ?", (tenant,)
            ).fetchone()[0]
        for place in places:
            projects[place] = self.db.execute(
                "SELECT MAX(started_ms) FROM jobs WHERE tenant = ? AND project = ?", place
            ).fetchone()[0]
        return (
            {name: at for name, at in tenants.items() if at is not None},
            {place: at for place, at in projects.items() if at is not None},
        )

    def health(self) -> Record:
        """Each worker as the coordinator sees it: `unseen`, `healthy`, `failing`, `resting` or `probation`."""
        now, known = self.now_ms(), {row["worker_id"]: row for row in self.db.execute("SELECT * FROM workers")}
        busy = {
            row["worker_id"]: row["n"]
            for row in self.db.execute(
                "SELECT worker_id, COUNT(*) AS n FROM jobs WHERE state = 'leased' GROUP BY worker_id"
            )
        }
        found = {}
        for name in sorted(self.workers):
            row = known.get(name)
            found[name] = {
                "state": state(row["failures"], row["rests"], row["rest_until_ms"], now) if row else "unseen",
                "failures": row["failures"] if row else 0,
                "rests": row["rests"] if row else 0,
                "silent_ms": now - row["seen_ms"] if row and row["seen_ms"] is not None else None,
                "running": busy.get(name, 0),
            }
        return found

    def cancel(self, job_id: str) -> str:
        """A queued job ends now. A running one ends when its worker stops or its lease expires. Neither is retried."""
        with self._transaction():
            self._expire()
            row = self._job(job_id)
            if row is None:
                raise Refusal("job_unknown")
            if row["state"] == "queued":
                self._finish(row, "cancelled", "operator")
            elif row["state"] == "leased" and not row["cancel"]:
                self.db.execute("UPDATE jobs SET cancel = 1 WHERE job_id = ?", (job_id,))
                self._event("cancel_requested", job_id)
            return str(self._job(job_id)["state"])

    def job(self, job_id: str) -> Record | None:
        row = self._job(job_id)
        return dict(row) if row else None

    def jobs(self) -> list[Record]:
        return [dict(row) for row in self.db.execute("SELECT * FROM jobs ORDER BY position")]

    def events(self, kind: str | None = None) -> list[Record]:
        return [
            dict(row)
            for row in self.db.execute("SELECT * FROM events WHERE ? IS NULL OR kind = ? ORDER BY rowid", (kind, kind))
        ]

    def next_expiry_ms(self) -> int | None:
        due: int | None = self.db.execute(
            "SELECT MIN(expires_ms) FROM jobs WHERE state = 'leased' AND expires_ms IS NOT NULL"
        ).fetchone()[0]
        return due

    def next_due_ms(self) -> int | None:
        """When to wake for a start deadline, lease expiry, rest or retry."""
        times = [
            self.next_expiry_ms(),
            self.db.execute(
                "SELECT MIN(start_by_ms) FROM jobs WHERE state = 'queued' AND start_by_ms IS NOT NULL"
            ).fetchone()[0],
        ]
        if self.rules is not None:
            now = self.now_ms()
            times.append(
                self.db.execute("SELECT MIN(rest_until_ms) FROM workers WHERE rest_until_ms > ?", (now,)).fetchone()[0]
            )
            held = self.db.execute(
                "SELECT MIN(failed_ms) FROM jobs WHERE state = 'queued' AND failed_ms > ?",
                (now - self.rules.elsewhere_ms,),
            ).fetchone()[0]
            times.append(None if held is None else held + self.rules.elsewhere_ms)
        return min((at for at in times if at is not None), default=None)

    def expire(self) -> int:
        with self._transaction():
            return self._expire()

    # Worker side

    def handle(self, raw: bytes) -> bytes:
        """One authenticated request in, one authenticated reply out. Unauthenticated input gets an unsigned refusal."""
        try:
            if len(raw) > MAX_MESSAGE_BYTES:
                raise Refusal("message_too_large")
            message = need_keys(strict_loads(raw), "message", ("body", "mac"))
            body = need_keys(message["body"], "message_body", ("worker_id", "instance", "seq", "action", "data"))
            worker = self.workers.get(body["worker_id"]) if isinstance(body["worker_id"], str) else None
            # An unknown worker and a wrong key look the same from outside.
            expected = sign(worker["key"] if worker else b"\0" * 32, MESSAGE, body)
            if (
                not isinstance(message["mac"], str)
                or not HEX64.fullmatch(message["mac"])  # also keeps text that cannot be encoded out of the comparison
                or not hmac.compare_digest(expected.encode(), message["mac"].encode())
                or worker is None
            ):
                raise Refusal("message_not_authentic")
        except Refusal as error:
            return canonical({"body": {"status": "refused", "reason": error.reason}, "mac": None})
        try:
            reply = self._dispatch(body, worker)
        except Refusal as error:
            reply = {"status": "refused", "reason": error.reason}
        reply = {**reply, "seq": body["seq"], "worker_id": body["worker_id"]}
        return canonical({"body": reply, "mac": sign(worker["key"], REPLY, reply)})

    def _dispatch(self, body: Record, worker: Record) -> Record:
        need_str(body["instance"], "instance", IDENT)
        need_int(body["seq"], "seq", 1)
        actions = {
            "register": self._register,
            "claim": self._claim,
            "heartbeat": self._heartbeat,
            "complete": self._complete,
            "release": self._release,
        }
        if body["action"] not in actions or not isinstance(body["data"], dict):
            raise Refusal("action_unknown")
        with self._transaction():  # the sequence number is spent even if the action is refused
            row = self.db.execute("SELECT * FROM workers WHERE worker_id = ?", (body["worker_id"],)).fetchone()
            if row and body["seq"] <= row["seq"]:
                raise Refusal("message_replayed")
            if body["action"] != "register" and (row is None or row["instance"] != body["instance"]):
                raise Refusal("worker_instance_not_registered")
            if row:
                self.db.execute(
                    "UPDATE workers SET seq = ?, seen_ms = ? WHERE worker_id = ?",
                    (body["seq"], self.now_ms(), body["worker_id"]),
                )
            self._expire()
            return actions[body["action"]](body, worker)

    def _register(self, body: Record, worker: Record) -> Record:
        """A new instance starts with nothing loaded. Leases of the previous instance stay until they expire, and so
        does its rest: a worker cannot leave a rest by starting again."""
        need_keys(body["data"], "register", ())
        previous = self.db.execute("SELECT instance FROM workers WHERE worker_id = ?", (body["worker_id"],)).fetchone()
        self.db.execute(
            "INSERT INTO workers (worker_id, instance, seq, seen_ms) VALUES (?, ?, ?, ?) ON CONFLICT (worker_id) "
            "DO UPDATE SET instance = excluded.instance, seq = excluded.seq",
            (body["worker_id"], body["instance"], body["seq"], self.now_ms()),
        )
        active = self.db.execute(
            "SELECT 1 FROM jobs WHERE state = 'leased' AND worker_id = ? LIMIT 1", (body["worker_id"],)
        ).fetchone()
        if active is None:
            self._resident(body["worker_id"], None, 0, None)
        elif previous is not None and previous["instance"] != body["instance"]:
            # Keep the memory reservation while the old process has leases. A replacement must load or clean.
            self.db.execute("UPDATE workers SET resident_tenant = NULL WHERE worker_id = ?", (body["worker_id"],))
        self._event("registered", None, body["worker_id"], None, body["instance"])
        return {"status": "registered"}

    def _pending(self, worker: Record) -> sqlite3.Cursor:
        """List compatible profiles in submission order before decoding their manifests in Python.

        A validated execution job has no profile; an inference job always has a nonempty profile digest.
        The partial index is maintained with the job's state, and SQLite can answer the same query without it.
        """
        profiles = set(worker["profiles"]) if "inference" in worker["kinds"] else set()
        if "execution" in worker["kinds"]:
            profiles.add("")
        if len(profiles) == 1:
            # With one equality constraint, the index already provides position order.
            return self.db.execute(
                f"SELECT * FROM jobs WHERE state = 'queued' AND {_QUEUE_PROFILE} = ? ORDER BY position",  # noqa: S608
                (next(iter(profiles)),),
            )
        return self.db.execute(
            f"SELECT jobs.* FROM json_each(?) AS allowed CROSS JOIN jobs "  # noqa: S608 - values are bound
            f"WHERE jobs.state = 'queued' AND {_QUEUE_PROFILE} = allowed.value ORDER BY jobs.position",
            (canonical(sorted(profiles)).decode(),),
        )

    def _claim(self, body: Record, worker: Record) -> Record:
        need_keys(body["data"], "claim", ("resident", "pressure"))
        resident = body["data"]["resident"]
        known = self.db.execute(
            "SELECT resident, resident_bytes, resident_tenant FROM workers WHERE worker_id = ?", (body["worker_id"],)
        ).fetchone()
        if resident not in (None, known["resident"]):
            raise Refusal("resident_model_unknown")
        if body["data"]["pressure"] != "normal":
            raise Refusal("worker_memory_pressure")
        leases = [
            (row, json.loads(row["manifest"])) for row in self.db.execute("SELECT * FROM jobs WHERE state = 'leased'")
        ]
        own = [(row, manifest) for row, manifest in leases if row["worker_id"] == body["worker_id"]]
        if any(row["instance"] != body["instance"] for row, _ in own):
            return {"status": "empty"}
        mine = [manifest for _, manifest in own]
        if resident is None and any(manifest["profile_digest"] for manifest in mine):
            raise Refusal("resident_model_in_use")
        if resident is None:  # the worker unloaded its model
            self._resident(body["worker_id"], None, 0, None)
        if len(mine) >= worker["slots"]:
            raise Refusal("worker_slots_full")
        workers = self.health() if self.rules is not None else {}
        if workers:
            condition = workers[body["worker_id"]]["state"]
            if condition == "resting":
                raise Refusal("worker_resting")
            if condition == "probation" and mine:
                raise Refusal("worker_on_probation")
        running: dict[str, int] = {}
        within: dict[tuple[str, str], int] = {}
        for row, _ in leases:
            running[row["tenant"]] = running.get(row["tenant"], 0) + 1
            within[row["tenant"], row["project"]] = within.get((row["tenant"], row["project"]), 0) + 1
        most = self.admission.tenant_running
        queued: list[Record] = []
        for row in self._pending(worker):
            if most is not None and running.get(row["tenant"], 0) >= most:
                continue
            manifest = json.loads(row["manifest"])
            failed_here = self.rules is not None and row["failed_on"] == body["worker_id"]
            if failed_here and self._kept(row, manifest, body["worker_id"], workers):
                continue
            queued.append(
                {
                    "manifest": manifest,
                    "submitted_ms": row["submitted_ms"],
                    "tenant": row["tenant"],
                    "project": row["project"],
                    "priority": row["priority"],
                    "failed_here": failed_here,
                }
            )
        # What failed here comes last, or one job would spend all its attempts on one broken worker.
        queued.sort(key=lambda item: item["failed_here"])
        served, served_within = self._served({(item["tenant"], item["project"]) for item in queued})
        free = self.hosts[worker["host_id"]] - self._others(body["worker_id"], worker, leases)
        picked = choose(
            worker=worker,
            resident=resident,
            resident_bytes=known["resident_bytes"] if resident else 0,
            own=mine,
            free_bytes=free,
            queued=queued,
            now_ms=self.now_ms(),
            policy=self.policy,
            resident_tenant=known["resident_tenant"] if resident else None,
            own_tenants={row["tenant"] for row, _ in leases if row["worker_id"] == body["worker_id"]},
            turns={name: (running.get(name, 0), served.get(name, -1)) for name in {q["tenant"] for q in queued}},
            project_turns={
                key: (within.get(key, 0), served_within.get(key, -1))
                for key in {(q["tenant"], q["project"]) for q in queued}
            },
        )
        if picked is None:
            return {"status": "empty"}
        manifest, load, tenant = picked
        now = self.now_ms()
        self.db.execute(
            "UPDATE jobs SET state = 'leased', attempts = attempts + 1, fence = fence + 1, worker_id = ?, "
            "instance = ?, "
            "started_ms = ?, expires_ms = ? WHERE job_id = ?",
            (body["worker_id"], body["instance"], now, now + manifest["lease_ms"], manifest["job_id"]),
        )
        if load != "none":  # `evict` leaves no model loaded
            owner = tenant if manifest["profile_digest"] else None
            weight = manifest["weight_bytes"]
            if resident and resident == manifest["profile_digest"]:
                weight = max(weight, known["resident_bytes"])
            self._resident(body["worker_id"], manifest["profile_digest"], weight, owner)
        row = self._job(manifest["job_id"])
        self._event("leased", row["job_id"], body["worker_id"], row["fence"], load)
        return {
            "status": "leased",
            "manifest": manifest,
            "fence": row["fence"],
            "lease_ms": manifest["lease_ms"],
            "load": load,
        }

    def _kept(self, row: Any, manifest: Record, worker_id: str, workers: Record) -> bool:
        """True while a job that failed here waits for another worker that could take it."""
        if self.rules is None or self.now_ms() >= row["failed_ms"] + self.rules.elsewhere_ms:
            return False
        return any(
            name != worker_id
            and workers[name]["state"] not in ("resting", "unseen")
            and manifest["kind"] in item["kinds"]
            and manifest["profile_digest"] in (None, *item["profiles"])
            and manifest["weight_bytes"] + manifest["run_bytes"] <= self.hosts[item["host_id"]]
            for name, item in self.workers.items()
        )

    def _failed(self, row: Any, reason: str) -> None:
        if self.rules is None or reason in NO_FAULT or row["cancel"]:
            return
        now = self.now_ms()
        self.db.execute(
            "UPDATE jobs SET failed_on = ?, failed_ms = ? WHERE job_id = ?", (row["worker_id"], now, row["job_id"])
        )
        known = self.db.execute("SELECT * FROM workers WHERE worker_id = ?", (row["worker_id"],)).fetchone()
        if now < known["rest_until_ms"]:
            return  # a job that it had begun before; it rests already
        failures, rests, until = self.rules.after_failure(known["failures"], known["rests"], now)
        self.db.execute(
            "UPDATE workers SET failures = ?, rests = ?, rest_until_ms = ? WHERE worker_id = ?",
            (failures, rests, until, row["worker_id"]),
        )
        if until:
            self._event("worker_rests", row["job_id"], row["worker_id"], row["fence"], str(until - now))

    def _others(self, worker_id: str, worker: Record, leases: list[Any]) -> int:
        """Memory that other workers use on this host: running jobs plus each model once, whether idle or in use."""
        neighbours = {
            name for name, item in self.workers.items() if item["host_id"] == worker["host_id"] and name != worker_id
        }
        used = 0
        models: dict[tuple[str, str], int] = {}
        for row, manifest in leases:
            if row["worker_id"] in neighbours:
                used += manifest["run_bytes"]
                if manifest["profile_digest"]:
                    key = (row["worker_id"], manifest["profile_digest"])
                    models[key] = max(models.get(key, 0), manifest["weight_bytes"])
        for row in self.db.execute("SELECT * FROM workers WHERE resident IS NOT NULL"):
            if row["worker_id"] in neighbours:
                key = (row["worker_id"], row["resident"])
                models[key] = max(models.get(key, 0), row["resident_bytes"])
        return used + sum(models.values())

    def _resident(self, worker_id: str, profile_digest: str | None, size: int, tenant: str | None) -> None:
        self.db.execute(
            "UPDATE workers SET resident = ?, resident_bytes = ?, resident_tenant = ? WHERE worker_id = ?",
            (profile_digest, size, tenant, worker_id),
        )

    def _held(self, body: Record, extra: tuple[str, ...] = ()) -> tuple[Any, Record, bool]:
        data = need_keys(body["data"], body["action"], ("job_id", "fence", "manifest_digest", *extra))
        row = self._job(need_str(data["job_id"], "job_id", IDENT))
        if row is None:
            raise Refusal("job_unknown")
        if data["manifest_digest"] != row["digest"]:
            self._event("digest_mismatch", row["job_id"], body["worker_id"], data["fence"])
            raise Refusal("manifest_digest_mismatch")
        current = (row["worker_id"], row["instance"], row["fence"]) == (
            body["worker_id"],
            body["instance"],
            data["fence"],
        )
        return row, data, current

    def _heartbeat(self, body: Record, worker: Record) -> Record:
        row, _, current = self._held(body)
        if not current or row["state"] != "leased":
            raise Refusal("lease_lost")
        if row["cancel"]:
            return {"status": "cancel"}
        manifest = json.loads(row["manifest"])
        expires = min(self.now_ms() + manifest["lease_ms"], row["started_ms"] + manifest["timeout_ms"])
        self.db.execute("UPDATE jobs SET expires_ms = ? WHERE job_id = ?", (expires, row["job_id"]))
        return {"status": "extended", "lease_ms": expires - self.now_ms()}

    def _complete(self, body: Record, worker: Record) -> Record:
        row, data, current = self._held(body, ("result_digest",))
        need_str(data["result_digest"], "result_digest", HEX64)
        if row["state"] == "done" and current:
            if row["result_digest"] == data["result_digest"]:
                self._event("duplicate", row["job_id"], body["worker_id"], data["fence"])
                return {"status": "already_done"}
            self._event("conflicting_result", row["job_id"], body["worker_id"], data["fence"])
            raise Refusal("completion_conflict")
        if not current or row["state"] != "leased":
            self._event("late_completion", row["job_id"], body["worker_id"], data["fence"])
            raise Refusal("lease_lost")
        if row["cancel"]:
            self._finish(row, "cancelled", "worker_stopped")
            raise Refusal("job_cancelled")
        self.db.execute("UPDATE jobs SET result_digest = ? WHERE job_id = ?", (data["result_digest"], row["job_id"]))
        self._finish(row, "done")
        self.db.execute(
            "UPDATE workers SET failures = 0, rests = 0, rest_until_ms = 0 WHERE worker_id = ?", (body["worker_id"],)
        )
        return {"status": "done"}

    def _release(self, body: Record, worker: Record) -> Record:
        """The worker says that it has stopped. Only then may the job move before its lease expires."""
        row, data, current = self._held(body, ("reason",))
        need_str(data["reason"], "reason", IDENT)
        if not current or row["state"] != "leased":
            raise Refusal("lease_lost")
        self._requeue(row, data["reason"])
        return {"status": self._job(row["job_id"])["state"]}

    # Shared

    def _transaction(self) -> _Transaction:
        return _Transaction(self.db)

    def _job(self, job_id: str) -> Any:
        return self.db.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()

    def _event(
        self,
        kind: str,
        job_id: str | None = None,
        worker_id: str | None = None,
        fence: int | None = None,
        detail: Any = None,
    ) -> None:
        self.db.execute(
            "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)", (self.now_ms(), kind, job_id, worker_id, fence, detail)
        )

    def _finish(self, row: Record, state: str, detail: str | None = None) -> None:
        self.db.execute(
            "UPDATE jobs SET state = ?, finished_ms = ?, expires_ms = NULL WHERE job_id = ?",
            (state, self.now_ms(), row["job_id"]),
        )
        self._event(state, row["job_id"], row["worker_id"], row["fence"], detail)

    def _requeue(self, row: Record, reason: str) -> None:
        self._failed(row, reason)
        if row["cancel"]:
            self._finish(row, "cancelled", reason)
            return
        if row["attempts"] >= json.loads(row["manifest"])["max_attempts"]:
            self._finish(row, "failed", reason)
            return
        self.db.execute(
            "UPDATE jobs SET state = 'queued', worker_id = NULL, instance = NULL, expires_ms = NULL, "
            "start_by_ms = NULL WHERE job_id = ?",
            (row["job_id"],),
        )
        self._event("requeued", row["job_id"], row["worker_id"], row["fence"], reason)

    def _expire(self) -> int:
        rows = self.db.execute(
            "SELECT * FROM jobs WHERE state = 'leased' AND expires_ms <= ? ORDER BY position", (self.now_ms(),)
        ).fetchall()
        for row in rows:
            self._requeue(row, "lease_expired")
        late = self.db.execute(
            "SELECT * FROM jobs WHERE state = 'queued' AND start_by_ms <= ? ORDER BY position", (self.now_ms(),)
        ).fetchall()
        for row in late:
            self._finish(row, "expired", "not_started_in_time")
        return len(rows) + len(late)


class _Transaction:
    """Commit what was done, also when a refusal ends it: refusals are recorded as events. Other errors roll back."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db

    def __enter__(self) -> None:
        self.db.execute("BEGIN IMMEDIATE")

    def __exit__(self, kind: type[BaseException] | None, error: Any, trace: Any) -> None:
        self.db.execute("COMMIT" if kind is None or issubclass(kind, Refusal) else "ROLLBACK")


class WorkerClient:
    """Worker end of the protocol: signs requests, checks replies and tracks when each lease must stop locally."""

    def __init__(
        self,
        worker_id: str,
        key: bytes,
        send: Callable[[bytes], bytes | None],
        clock_ms: Callable[[], int],
        instance: str,
        first_seq: int = 1,
    ) -> None:
        self.worker_id, self.key, self.send, self.clock_ms, self.instance = worker_id, key, send, clock_ms, instance
        self.seq = first_seq - 1

    def call(self, action: str, **data: Any) -> Record:
        self.seq += 1
        body = {"worker_id": self.worker_id, "instance": self.instance, "seq": self.seq, "action": action, "data": data}
        raw = self.send(canonical({"body": body, "mac": sign(self.key, MESSAGE, body)}))
        if raw is None:
            raise Refusal("coordinator_unreachable")
        reply = need_keys(strict_loads(raw), "reply", ("body", "mac"))
        if not isinstance(reply["mac"], str) or not hmac.compare_digest(
            sign(self.key, REPLY, reply["body"]).encode(), reply["mac"].encode()
        ):
            raise Refusal("reply_not_authentic")
        if (reply["body"]["seq"], reply["body"]["worker_id"]) != (self.seq, self.worker_id):
            raise Refusal("reply_for_other_request")
        if reply["body"]["status"] == "refused":
            raise Refusal(reply["body"]["reason"])
        answer: Record = reply["body"]
        return answer

    def claim(self, resident: str | None = None, pressure: str = "normal") -> Record | None:
        sent = self.clock_ms()
        reply = self.call("claim", resident=resident, pressure=pressure)
        if reply["status"] == "empty":
            return None
        lease = {
            "manifest": validate_job(reply["manifest"]),
            "fence": reply["fence"],
            "load": reply["load"],
            "stop_at_ms": sent + reply["lease_ms"],
        }
        return lease

    def _reference(self, lease: Record) -> Record:
        return {
            "job_id": lease["manifest"]["job_id"],
            "fence": lease["fence"],
            "manifest_digest": digest(JOB_SCHEMA, lease["manifest"]),
        }

    def heartbeat(self, lease: Record) -> bool:
        """True to go on; False means stop now. No answer keeps the old stop time."""
        sent = self.clock_ms()
        try:
            reply = self.call("heartbeat", **self._reference(lease))
        except Refusal as error:
            return error.reason == "coordinator_unreachable" and self.clock_ms() < lease["stop_at_ms"]
        if reply["status"] == "extended":
            lease["stop_at_ms"] = sent + reply["lease_ms"]
        return bool(reply["status"] == "extended")

    def complete(self, lease: Record, result_digest: str) -> str:
        if self.clock_ms() >= lease["stop_at_ms"]:
            raise Refusal("lease_expired_locally")
        return str(self.call("complete", **self._reference(lease), result_digest=result_digest)["status"])

    def release(self, lease: Record, reason: str) -> str:
        return str(self.call("release", **self._reference(lease), reason=reason)["status"])
