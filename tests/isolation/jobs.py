"""Builds a job trace from a recorded one and the changes that a case names."""

import json
from pathlib import Path
from typing import Any

from gefi_model.profiles.operations.trace import JobTrace

Json = dict[str, Any]
FOLDER = Path(__file__).resolve().parents[2] / "cases" / "jobs"
CASES: list[Json] = json.loads((FOLDER / "cases.v1.json").read_text())["cases"]
PLAIN = {"id", "base", "verdict", "findings", "open", "any", "result", "reverse"}


def _filled(event: Json, known: dict[str, Json]) -> Json:
    """`@id` copies the digest of another event, and `@@id` its message."""
    names = {"digest": "@", "message": "@@"}
    return event | {
        key: known[event[key].lstrip("@")][key]
        for key, mark in names.items()
        if str(event.get(key, "")).startswith(mark)
    }


def data(case: Json) -> Json:
    found: Json = json.loads((FOLDER / "captured" / f"{case['base']}.json").read_text())
    events: list[Json] = found["events"]
    known = {event["event_id"]: event for event in events}
    if case.keys() - PLAIN:
        found |= {"origin": "synthetic", "trace_id": case["id"]}
    for name, change in case.get("set", {}).items():
        known[name].update(change)
    events = [event for event in events if event["event_id"] not in case.get("drop", [])]
    events = [event for event in events if event["event_id"] in case.get("keep", known)]
    if "swap" in case:
        one, two = (known[name] for name in case["swap"])
        one["sequence"], two["sequence"] = two["sequence"], one["sequence"]
    if "insert" in case:
        place = known[case["insert"]["before"]]["sequence"]
        for event in events:
            event["sequence"] += event["source"] == "job_database" and event["sequence"] >= place
        events.append(_filled(case["insert"]["event"], known) | {"sequence": place})
    events += [_filled(event, known) for event in case.get("add", [])]
    events += [known[name] | {"event_id": twin} for name, twin in case.get("copy", {}).items()]
    found["events"] = events[::-1] if case.get("reverse") else events
    return found


def trace(case: Json) -> JobTrace:
    return JobTrace.model_validate_json(json.dumps(data(case)))
