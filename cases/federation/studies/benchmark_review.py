"""Reproduce synthetic cohort and checked-journal timings independently of PR #312."""

from __future__ import annotations

import argparse
import json
import statistics
import time
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

from make import KEY, companions, documents

from gefi_model.canonical import digest
from gefi_model.profiles.protocols.assess import assess
from gefi_model.profiles.protocols.eligibility import seconds, stamped
from gefi_model.profiles.protocols.history import AUTHORITY, History, StudyBook
from gefi_model.profiles.protocols.study import MAX_PARTICIPANTS

NOW = seconds("2026-12-26T12:00:00Z")


def timings(measure: Callable[[], object], repeats: int) -> dict[str, float]:
    elapsed, cpu = [], []
    for _ in range(repeats):
        started = time.perf_counter_ns()
        active = time.process_time_ns()
        measure()
        cpu.append((time.process_time_ns() - active) / 1e6)
        elapsed.append((time.perf_counter_ns() - started) / 1e6)
    return {"wall_ms": round(statistics.median(elapsed), 3), "cpu_ms": round(statistics.median(cpu), 3)}


def cohort(participants: int, institutions: int, repeats: int) -> dict[str, object]:
    authority, evidence = documents(participants, institutions)
    # Keep large vectors within the existing protocol body limit. The record's declared
    # cohort is exact, with the exchange itself explicitly missing in every timing arm.
    terms, record, _ = companions(authority, evidence, cohort=5)

    def once() -> dict[str, object]:
        decision = assess(authority, evidence, terms, record, None, key=KEY, now=NOW, history=History())
        if decision.release != "withheld" or decision.qualifies:
            raise RuntimeError("synthetic run crossed the release gate")
        if {item.code for item in decision.unmet} != {"assurance_unavailable", "protocol_record_missing"}:
            raise RuntimeError("cohort no longer matches the timing control")
        wire = decision.to_wire()
        del wire["reproduction"]["rules_digest"]
        return wire

    return {
        "participants": participants,
        "institutions": institutions,
        "assess": timings(once, repeats),
        "decision_without_rules_digest": digest(once()),
        "protocol_exchange": "unavailable",
    }


def journal(events: int, repeats: int) -> dict[str, object]:
    authority, evidence = documents()
    terms, _, _ = companions(authority, evidence)
    with TemporaryDirectory(prefix="gefi-federated-bench-") as directory:
        path = Path(directory) / "study.sqlite3"
        book = StudyBook(path, clock=lambda: NOW)
        if not book.note(authority, terms, KEY):
            raise RuntimeError("journal did not record the starting authority")
        first = seconds(authority.as_of)
        # Batch fixture seeding so setup does not measure quadratic inserts. Each
        # row represents a newer authority observation with no new consent or withdrawal.
        with book.write() as conn:
            for n in range(1, events):
                book._append(conn, {
                    "contract": AUTHORITY, "study_id": evidence.study_id, "as_of": first + n,
                    "withdrawn": [], "consents": {}, "agreed": {},
                })  # fmt: skip
        exact = book.head()
        checked = StudyBook(path, clock=lambda: NOW, noted_head=exact[1])
        latest = authority.model_copy(update={"as_of": stamped(first + events - 1)})
        latest_terms, _, _ = companions(latest, evidence)

        def verify() -> None:
            history = checked.history()
            if (len(history.entries), history.head) != exact:
                raise RuntimeError("journal history did not match its checkpoint")

        def no_op() -> None:
            if checked.note(latest, latest_terms, KEY):
                raise RuntimeError("an unchanged authority observation wrote to the journal")

        found = {
            "events": events,
            "checked_history": timings(verify, repeats),
            "unchanged_note": timings(no_op, repeats),
            "database_bytes": path.stat().st_size,
        }
        if checked.head() != exact:
            raise RuntimeError("journal head changed during read and replay")
        return found


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    trial = parser.add_mutually_exclusive_group(required=True)
    trial.add_argument("--cohort", type=int, help="number of synthetic participants")
    trial.add_argument("--journal", type=int, help="number of synthetic authority observations")
    parser.add_argument("--institutions", type=int, default=3)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 7:
        parser.error("--repeats must be between 1 and 7")
    if args.cohort is not None:
        if not 3 <= args.institutions <= args.cohort // 2 or not 6 <= args.cohort <= MAX_PARTICIPANTS:
            parser.error("cohort requires 6 to 10,000 participants and 3 up to half as many institutions")
        result = cohort(args.cohort, args.institutions, args.repeats)
    else:
        if not 1 <= args.journal <= 2_048:
            parser.error("--journal must be between 1 and 2,048")
        result = journal(args.journal, args.repeats)
    print(json.dumps({"integration": "mock", "repeats": args.repeats, **result}, sort_keys=True))
