"""Measure the lookup of lessons: `uv run python tests/experience/benchmark_retrieval.py 100 1000`. All invented.

One lesson in a hundred fits the code that is asked about. The rest are about other files, as in a real library.
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from experience.test_library import CODE, Lab, code, lesson, repair
from knowledge_support import H

from gefi_model.canonical import digest


def fill(lab: Lab, count: int) -> None:
    """Admit one lesson the regular way, and copy its rows under other names. Admission is not what is measured."""
    db, research = lab.library.db, lab.research.db
    for number in range(count):
        near = number % 100 == 0
        at = {"path": CODE if near else f"app/part{number}.py", "symbol": "Queue"}
        affected = ({**at, "defective_sha256": H("defective symbol"), "repaired_sha256": H("repaired symbol")},)
        receipt = repair(failing=f"{number + 1:040x}")
        name = f"l{number:06d}"
        made = lesson(receipt, name, affected=affected, symptom=f"The worker number {number} stops at its limit.")
        if number == 0:
            lab.library.propose(made, receipt)
            lab.check(name)
            lab.admit(name)
            first = dict(db.execute("SELECT * FROM lessons").fetchone())
            decision = json.loads(first["decision"])
            checks = [dict(row) for row in db.execute("SELECT * FROM checks")]
            db.execute("BEGIN")
            research.execute("BEGIN")
            continue
        decided = {**decision, "subject_id": name, "subject_digest": made.digest()}
        body = {
            **first, "lesson_id": name, "digest": made.digest(), "body": made.canonical().decode(),
            "receipt": json.dumps(receipt), "failure_key": digest([receipt["target"], receipt["before"]["revision"]]),
            "repair_key": digest(["repair", number]), "decision": json.dumps(decided),
        }  # fmt: skip
        put(db, "lessons", body)
        for check in checks:
            put(db, "checks", {**check, "lesson_id": name, "digest": digest([check["digest"], name])})
        research.execute("INSERT INTO derivatives VALUES (?, 'lesson', 'rag', 'active')", (f"lesson:{name}",))
        research.execute("INSERT INTO edges VALUES (?, 'source:doc-a@r1')", (f"lesson:{name}",))
    db.execute("COMMIT")
    research.execute("COMMIT")


def put(db: object, table: str, row: dict[str, object]) -> None:
    names = ", ".join(row)
    marks = ", ".join("?" * len(row))
    db.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", tuple(row.values()))  # type: ignore[attr-defined]  # noqa: S608


def measure(count: int) -> dict[str, object]:
    lab = Lab()
    fill(lab, count)
    times = []
    for _ in range(5 if count <= 1_000 else 2):
        start = time.perf_counter()
        found = lab.library.retrieve(code(), symptom="worker stops limit", limit=5)
        times.append(time.perf_counter() - start)
    return {
        "lessons": count,
        "matches": len(found.matches),
        "withheld": found.withheld,
        "median_ms": round(statistics.median(times) * 1000, 1),
    }


if __name__ == "__main__":
    for size in map(int, sys.argv[1:]):
        sys.stdout.write(json.dumps(measure(size)) + "\n")
