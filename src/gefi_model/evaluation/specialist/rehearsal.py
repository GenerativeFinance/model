"""Hand-written stories for the simulator, an interruption at every write, and a rollback by a second operator."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any

from ..canonical import EvalError, digest, identical, load
from .pack import DECISIONS, EVIDENCE, Json
from .simulator import TOOK, Interrupted, Release, World

ROOT = Path(__file__).parents[4]
# Proposals for an owner. Nobody has approved them. The product's own planning figure for recovery is 240 minutes.
PROPOSED = {"restoration_ms": 60_000, "lost_answers": 1, "cold_start_ms": 20_000, "p95_ms": 500}


def book() -> Json:
    out: Json = load(ROOT / "cases" / "quant" / "specialist-release.v1.json")
    return out


def packs(held: Json) -> dict[str, Json]:
    """The first pack is written out. Each later one is the change from the one before, and names it by digest."""
    out: dict[str, Json] = {}
    before: Json | None = None
    for item in held["packs"]:
        pack = deepcopy(before) if before else {}
        for name, value in item["pack"].items():
            pack[name] = {**pack[name], **value} if isinstance(value, dict) and name in pack else value
        pack["previous"] = digest(before) if before else None
        out[item["ref"]] = before = pack
    return out


def record(kind: str, subject: str, **changes: Any) -> Json:
    """An invented decision. `simulated` is in the record itself, so it can never pass for a real one."""
    return {
        "kind": kind,
        "subject": subject,
        "result": "accepted",
        "by": {"id": f"synthetic-{kind.replace('_', '-')}", "kind": "agent" if kind in EVIDENCE[:3] else "human"},
        "valid_from": "2040-01-01T00:00:00Z",
        "valid_until": "2041-01-01T00:00:00Z",
        "basis": digest(["synthetic basis", kind, subject]),
        "simulated": True,
        **changes,
    }


def request(name: str, held: Json, **changes: Any) -> Json:
    return {**held["request"], "id": name, "content": digest(["synthetic question", name]), **changes}


def perform(release: Release, step: Json, held: Json) -> Json:
    do, by = step["do"], step.get("by", "operator-1")
    known = {ref: digest(p) for ref, p in packs(held).items()}
    if do == "allow":
        for kind in (*EVIDENCE, *DECISIONS, *step.get("also", ())):
            if kind not in step.get("without", ()):
                release.record(record(kind, known[step["pack"]], **step.get("changes", {}).get(kind, {})))
        return {"state": "recorded"}
    if do == "deploy":
        return release.deploy(known[step["pack"]], by)
    if do == "rollback":
        return release.rollback(by)
    if do == "disable":
        return release.disable(by, "operator")
    if do == "withdraw":
        return release.withdraw(known.get(str(step["what"]), str(step["what"])), by)
    if do == "withdraw_consent":
        return release.withdraw_consent(step["workspace"])
    if do == "infer":
        return release.infer(request(step["id"], held, **step.get("changes", {})))
    if do == "advance":
        release.ms = max(release.ms, step["to_ms"])
        return {"state": "advanced"}
    if do == "runtime":
        release.world.up = step.get("up", release.world.up)
        release.world.serves.update(step.get("serves", {}))
        return {"state": "changed"}
    raise EvalError("step_unknown", do)


def story(case: Json, held: Json, folder: Path) -> tuple[Release, list[str]]:
    release = Release(folder / f"{case['case_id']}.jsonl", packs(held).values(), World())
    names = {digest(p): ref for ref, p in packs(held).items()}
    problems = []
    for number, step in enumerate(case["steps"]):
        before = len(release.world.calls)
        got = perform(release, step, held)
        for key, want in step.get("expect", {}).items():
            found = {
                "active": names.get(release.state.active or ""),
                "new_calls": len(release.world.calls) - before,
                **got,
            }.get(key)
            if not identical(found, want):
                problems.append(f"step {number} {key}: {found}")
        months = release.standard(held["standard"]["input"])["value"]["projection"]["periods"]
        if not identical([m["closingMinor"] for m in months], held["standard"]["closing"]):
            problems.append(f"step {number} standard calculation")
    return release, problems + release.reconcile()


def run(*, reverse: bool = False) -> Json:
    held = book()
    cases = held["cases"][::-1] if reverse else held["cases"]
    rows = []
    with tempfile.TemporaryDirectory(prefix="gefi-rehearsal-") as scratch:
        for case in cases:
            release, problems = story(case, held, Path(scratch))
            rows.append(
                {
                    "case_id": case["case_id"],
                    "problems": problems,
                    "calls": len(release.world.calls),
                    "journal": release.events[-1]["digest"],
                }
            )
    rows.sort(key=lambda r: str(r["case_id"]))
    bad = any(r["problems"] for r in rows)
    return {
        "schema": "gefi.model.specialist-rehearsal.v1",
        "cases_digest": digest(held),
        "rows": rows,
        "integration": "mock",
        "real_models_called": 0,
        "deployment": "denied",
        "qualified": False,
        "state": "failed" if bad else "passed",
    }


# ---------------------------------------------------------------- interruption


def _until_done(path: Path, held: Json, crash: tuple[int, str] | None, check: Callable[[Release], None]) -> Release:
    """The long story, by a process that dies once and is started again. An operator repeats the open step."""
    world, steps, at = World(), held["interrupted"], 0
    release = Release(path, packs(held).values(), world, crash)
    while at < len(steps):
        try:
            perform(release, steps[at], held)
        except Interrupted:
            release = Release(path, packs(held).values(), world)
            check(release)
            release.recover()
            check(release)
            continue
        at += 1
    return release


def interruptions() -> Json:
    """Stop at every write in three ways. The end must be the one of an undisturbed run."""
    held, problems, unknown = book(), [], 0

    def safe(release: Release) -> None:
        """Whatever happened: no use of a half-loaded, moved or withdrawn generation."""
        s = release.state
        if s.active and (s.moving or s.loaded != release.packs[s.active]["parts"]):
            problems.append("active while not whole")
        if s.moving or not s.active or release.refusals(s.active):
            before = len(release.world.calls)
            copy = Release(release.path, release.packs.values(), release.world)
            copy._write = lambda kind, **body: None  # type: ignore[method-assign]
            if copy.infer(request("probe", held))["state"] != "denied" or len(release.world.calls) != before:
                problems.append("used while not allowed")

    with tempfile.TemporaryDirectory(prefix="gefi-rehearsal-") as scratch:
        plain = _until_done(Path(scratch) / "plain", held, None, safe)
        count = len(plain.events)
        for number in range(count):
            for how in ("before", "torn", "after"):
                where = f"{number}:{how}"
                release = _until_done(Path(scratch) / where.replace(":", "-"), held, (number, how), safe)
                same = (
                    release.state.active == plain.state.active,
                    release.state.loaded == plain.state.loaded,
                    release.state.invalid == plain.state.invalid,
                    release.state.withdrawn == plain.state.withdrawn,
                    len(release.world.calls) <= len(plain.world.calls),
                    {i: r["answer"] for i, r in release.state.requests.items() if "answer" in r}.items()
                    <= {i: r["answer"] for i, r in plain.state.requests.items()}.items(),
                )
                if not all(same):
                    problems.append(f"{where} ended differently: {same}")
                problems += [f"{where} {p}" for p in release.reconcile()]
                lost = sum(r["state"] == "unknown" for r in release.state.requests.values())
                unknown = max(unknown, lost)
    return {
        "writes": count,
        "interruptions": count * 3,
        "most_answers_lost_by_one": unknown,
        "problems": problems,
        "state": "failed" if problems else "passed",
    }


# ---------------------------------------------------------------- the second operator


def rollback_manifest(release: Release) -> Json:
    """All that somebody else needs. It carries no journal and no secret."""
    at = max(i for i, e in enumerate(release.events) if e["kind"] == "move_started")
    started = release.events[at]["body"]
    # A withdrawal switches a release off before the way back begins, so `from` can be empty. This one was left.
    left = next((e["body"]["pack"] for e in reversed(release.events[:at]) if e["kind"] == "activated"), None)
    body = {
        "schema": "gefi.model.specialist-rollback.v1",
        "left": left,
        "from": started["from_pack"],
        "to": started["pack"],
        "packs": [release.packs[d] for d in sorted(release.packs)],
        "records": release.state.records,
        "withdrawn": sorted(release.state.withdrawn),
        "at_ms": release.ms,
        "result": {"active": release.state.active, "loaded": release.state.loaded},
    }
    return {**body, "digest": digest(body)}


def reproduce(manifest: Json, by: str, folder: Path) -> Json:
    """Another person, another folder, the manifest and nothing else."""
    if manifest["digest"] != digest({k: v for k, v in manifest.items() if k != "digest"}):
        raise EvalError("rollback_manifest_altered")
    release = Release(folder / "second.jsonl", manifest["packs"], World())
    for item in manifest["records"]:
        release.record(item)
    release.ms = manifest["at_ms"]
    for what in manifest["withdrawn"]:
        release.withdraw(what, by)
    done = release.rollback(by, manifest["to"])
    same = identical({"active": release.state.active, "loaded": release.state.loaded}, manifest["result"])
    return {"state": "passed" if same and done["state"] == "active" else "failed", "outcome": done, "by": by}


def second_operator() -> Json:
    held = book()
    with tempfile.TemporaryDirectory(prefix="gefi-rehearsal-") as first:
        case = next(c for c in held["cases"] if c["case_id"] == held["rollback_case"])
        release, _ = story(case, held, Path(first))
        manifest = rollback_manifest(release)
    with tempfile.TemporaryDirectory(prefix="gefi-rehearsal-") as second:
        return {
            **reproduce(manifest, "operator-2", Path(second)),
            "manifest_digest": manifest["digest"],
            "left": manifest["left"],
            "to": manifest["to"],
        }


# ---------------------------------------------------------------- figures


def measure() -> Json:
    """On the simulator's own clock. It proves the arithmetic of the figures, and says nothing about a real model."""
    held = book()
    with tempfile.TemporaryDirectory(prefix="gefi-rehearsal-") as scratch:
        release = _until_done(Path(scratch) / "plain", held, None, lambda _: None)
        for i in range(100):
            release.infer(request(f"load-{i}", held))
    answered = [r for r in release.state.requests.values() if r["state"] == "completed"]
    warm = sorted(r["ms"] for r in answered if not r["cold"])
    restored = [e["at_ms"] for e in release.events if e["kind"] == "move_started" and e["body"]["why"] == "rollback"]
    after = [e["at_ms"] for e in release.events if e["kind"] == "activated" and e["at_ms"] > restored[-1]]
    load_ms = sum(TOOK[k] for k in ("image", "model", "policy", "corpus", "verify"))
    found = {
        "restoration_ms": after[0] - restored[-1],
        "lost_answers": interruptions()["most_answers_lost_by_one"],
        "cold_start_ms": load_ms + max(r["ms"] for r in answered if r["cold"]),
        "p95_ms": warm[-(-95 * len(warm) // 100) - 1],
    }
    within = {k: v <= PROPOSED[k] for k, v in found.items()}
    return {
        "clock": "simulated",
        "warm_answers": len(warm),
        "found": found,
        "budgets": PROPOSED,
        "budgets_approved": False,
        "within_proposal": within,
        "state": "passed" if all(within.values()) else "failed",
        "real_latency": "not_measured",
    }
