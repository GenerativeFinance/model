"""Exercise the specialist and repair commands with an installed wheel. Run outside the checkout.

    python wheel_rehearsal.py PATH_TO_GEFI_MODEL

It uses the standard library only, so it cannot pick up the checkout's modules. integration: mock
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
import time
from copy import deepcopy
from pathlib import Path
from typing import Any
from zipfile import ZipFile

PRODUCT = "a81d26931d59006789e1157a0260df00c39da205"
PRODUCT_PACKAGE = "platform/services/quant-engine/gefi_quant"
SCORECARD = "4b8658dfb334377fec202b28fecb5069ea4a64a63a4f10a73e61f4c272c9444c"
SCORECARD_REVISION = "bf7efb2562eeda126b4f546ceb18a0da20b502ca"
ASSET = "gefi_model/controller/fixtures/gf-m38.json"
CONSUMED = {"engine_calls": 1, "model_calls": 1, "model_tokens": 39, "unknown_calls": 0}
UNKNOWN_COST = dict.fromkeys(("accepted", "cost_microusd", "cost_per_accepted_microusd"))


def digest(value: Any) -> str:
    wire = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(wire.encode()).hexdigest()


def verify(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(message)


def call(program: str, config: Path, *words: str, code: int = 0) -> Any:
    environment = {key: value for key, value in os.environ.items() if key not in {"PYTHONPATH", "PYTHONHOME"}}
    done = subprocess.run(
        [program, "--config", str(config), *words],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=config.parent,
        env=environment,
    )
    if done.returncode != code:
        raise SystemExit(f"{words[:2]}: exit {done.returncode} instead of {code}\n{done.stderr}")
    return json.loads(done.stdout or done.stderr)


def installed(program: str, folder: Path, script: str, *args: str) -> Any:
    """Run a probe using the same installed environment as the CLI."""
    result = subprocess.run(
        [str(Path(program).with_name("python")), "-IB", "-c", script, *args],
        capture_output=True, text=True, check=True, timeout=30, cwd=folder,
    )  # fmt: skip
    return json.loads(result.stdout)


def check_amount(projection: dict[str, Any]) -> None:
    # Hand oracle for the six fixed postings: 500,000 + n * (100,000 - 220,000) cents.
    points = projection["points"]
    verify(
        (projection["currency"], projection["minorDigits"], projection["reconciliationResidualMinor"])
        == ("USD", 2, "0")
        and [row["closingMinor"] for row in points] == [str(500_000 - n * 120_000) for n in range(7)]
        and [row["date"] for row in points] == [
            "2026-01-01", "2026-01-31", "2026-02-28", "2026-03-31", "2026-04-30", "2026-05-31", "2026-06-30",
        ]
        and projection["thresholdCrossing"] == {"date": "2026-04-30", "pointIndex": 4, "status": "observed"}
        and projection["zeroCashCrossing"] == {"date": "2026-05-31", "pointIndex": 5, "status": "observed"},
        "GF-M38 runway differs from the independent synthetic arithmetic",
    )  # fmt: skip


def check_evidence(answer: dict[str, Any], task: dict[str, Any], run: dict[str, Any], fixture: dict[str, Any]) -> None:
    receipt, explanation = answer["calculation"], answer["explanation"]
    steps = {step["step"]: {item["name"]: item["digest"] for item in step["evidence"]} for step in run["steps"]}
    claims = {claim["kind"]: claim for claim in explanation["claims"] if claim["kind"] != "value"}
    values = {claim["pointer"]: claim["value"] for claim in explanation["claims"] if claim["kind"] == "value"}
    citation = claims["citation"]
    note = fixture["evidence"][0]
    verify(
        values == {
            "projection.points.6.closingMinor": {
                "type": "amount", "minor": "-220000", "currency": "USD", "minor_digits": 2,
                "period": {"as_of": "2026-06-30"},
            },
            "projection.zeroCashCrossing.date": {"type": "date", "value": "2026-05-31"},
            "projection.zeroCashCrossing.status": {"type": "text", "value": "observed"},
        }
        and claims["conclusion"]["certainty"] == "given_the_inputs"
        and citation["evidence"] == note["id"] == task["evidence"][0]["name"]
        and citation["digest"] == digest(note["text"]) == task["evidence"][0]["digest"]
        and citation["quote"] == note["text"][citation["start"]:citation["end"]]
        and receipt["input_digest"] == digest(runway_input(fixture)) == steps["calculation"]["input"]
        and steps["rights"]["request"] == receipt["input_digest"]
        and len(steps["calculation"]["calculation_oracle"]) == 64
        and len(steps["calculation"]["verified_financial_output"]) == 64
        and explanation["tenant"] == task["scope"]["tenant"] == note["tenant"]
        and receipt["version"] == explanation["engine_version"] == "runway-1.0.0"
        and receipt["operation"] == explanation["operation"] == "GF-M38/runway"
        and receipt["source_digest"] == steps["identity"]["engine"]
        and receipt["evidence_class"] == "synthetic_benchmark"
        and receipt["digest"] == digest({key: value for key, value in receipt.items() if key != "digest"})
        and receipt["digest"] == explanation["engine_receipt"] == steps["calculation"]["receipt"]
        and steps["inference"]["explanation"] == digest(explanation)
        and run["delivered"] == steps["delivery"]["answer"] == digest(answer),
        "the GF-M38 explanation lost its exact value, scoped evidence or receipt binding",
    )  # fmt: skip


def runway_input(held: dict[str, Any]) -> dict[str, Any]:
    value: dict[str, Any] = deepcopy(held["input"])
    value["cash"]["openingCashMinor"] = "500000"  # USD 5,000.00 in this fixture
    return value


def adverse(program: str, config: Path, fixture: dict[str, Any], receipt: str) -> dict[str, Any]:
    results = {}
    for name, reason in (
        ("one-cent-wrong", "explanation_rejected:wrong_value"),
        ("source-withdrawn", "evidence_withdrawn:note"),
    ):
        held = deepcopy(fixture)
        if name == "one-cent-wrong":
            held["reply"]["claims"][0]["value"]["minor"] = "-220001"
        else:
            held["policy"]["withdrawn"].append("note")
        source, task, answer = (config.with_name(f"{name}-{part}.json") for part in ("fixture", "task", "answer"))
        source.write_text(json.dumps(held))
        task.write_text(
            json.dumps(call(program, config, "specialist-rehearsal", "example", name, "--fixture", str(source)))
        )
        grant = call(program, config, "specialist-rehearsal", "authorize", str(task), "--operator", "operator-1")[
            "grant"
        ]
        fallback = name == "one-cent-wrong"
        result = call(
            program, config, "specialist-rehearsal", "run", str(task), "--backend", "fixture", "--grant", grant,
            "--fixture", str(source), "--answer", str(answer), code=0 if fallback else 1,
        )  # fmt: skip
        run = result["run"]
        consumed = run["consumed"]
        verify(
            reason in {item["code"] for item in result["why"]}
            and run["outcome"] == ("calculation_only" if fallback else "refused")
            and run["qualifies"] == "nothing"
            and consumed == (CONSUMED if fallback else dict.fromkeys(CONSUMED, 0))
            and answer.exists() == result["answer_written"] == fallback,
            f"{name} did not fail safely",
        )
        if fallback:
            kept = json.loads(answer.read_bytes())
            verify(
                kept["explanation"] is None and kept["calculation"]["digest"] == receipt,
                "wrong cent changed the control calculation or leaked an explanation",
            )
        results[name] = {"outcome": run["outcome"], "consumed": consumed, "reason": reason}
    return results


def once(program: str, folder: Path, fixture: dict[str, Any], *, with_adverse: bool) -> dict[str, Any]:
    config, task, answer = folder / "c.toml", folder / "task.json", folder / "answer.json"
    times, subject = folder / "times.json", folder / "subject.json"
    summary = folder / "runway.txt"
    config.write_text(f'state_dir = "{folder / "state"}"\noperators = ["operator-1"]\n')
    requested = call(program, config, "specialist-rehearsal", "example", "run-1")
    task.write_text(json.dumps(requested))
    subject.write_text(json.dumps({
        "model": "1" * 64, "host": "2" * 64, "tenant": "synthetic", "protocol": "3" * 64, "revision": "4" * 40,
    }))  # fmt: skip
    call(program, config, "specialist-readiness", "check", "rehearse")
    blocked = {
        mode: call(program, config, "specialist-readiness", "check", mode, "--subject", str(subject), code=1)
        for mode in ("benchmark", "use")
    }
    run = ("specialist-rehearsal", "run", str(task))
    off = call(program, config, *run, code=1)
    local = call(program, config, *run, "--backend", "local", code=1)
    denied = call(program, config, *run, "--backend", "fixture", code=1)
    verify(
        [found["calls"] for found in (off, local, denied)] == [0, 0, 0]
        and off["why"][0]["code"] == "specialist_backend_disabled"
        and local["why"][0]["code"] == "specialist_backend_unavailable"
        and not answer.exists(),
        "a denied or disabled backend was not silent",
    )
    grant = call(program, config, "specialist-rehearsal", "authorize", str(task), "--operator", "operator-1")["grant"]
    began = time.perf_counter()
    done = call(program, config, *run, "--backend", "fixture", "--grant", grant,
                "--answer", str(answer), "--timings", str(times), "--summary", str(summary))  # fmt: skip
    fresh_ms = round((time.perf_counter() - began) * 1000)
    began = time.perf_counter()
    again = call(program, config, *run, "--backend", "fixture")
    repeat_ms = round((time.perf_counter() - began) * 1000)
    if not (
        answer.exists()
        and again["repeated"]
        and again["record_digest"] == done["record_digest"]
        and not again["answer_written"]
        and done["summary_written"]
        and not again["summary_written"]
        and again["starts"] == done["starts"] == 1
        and not again["measured"]["stage_ms"]
        and done["run"]["outcome"] == "explained"
        and done["run"]["integration"] == "mock"
        and done["run"]["qualifies"] == "nothing"
        and done["run"]["consumed"] == CONSUMED
    ):
        raise SystemExit("expected one mock explanation and a public receipt on repeat")
    joined = call(program, config, "specialist-readiness", "timings", "run-1", str(times))
    verify(
        done["measured"]["cost"] == "unavailable"
        and {key: joined[key] for key in UNKNOWN_COST} == UNKNOWN_COST
        and joined["integration"] == "mock",
        "unknown actual acceptance or cost was reported as known",
    )
    private = json.loads(answer.read_bytes())
    check_amount(private["calculation"]["answer"]["projection"])
    check_evidence(private, requested, done["run"], fixture)
    receipt = private["calculation"]["digest"]
    note = summary.read_text()
    verify(
        summary.stat().st_mode & 0o777 == 0o600 and receipt in note and "USD -2200.00" in note,
        "the private analyst summary lost its permissions, receipt or verified closing amount",
    )
    negative = adverse(program, config, fixture, receipt) if with_adverse else {}
    began = time.perf_counter()
    # These are the wheel's own synthetic candidates. The pilot sandbox is a separate host prerequisite.
    repair = call(program, config, "rehearse", "bug-repair", "--no-isolation")
    repair_ms = round((time.perf_counter() - began) * 1000)
    case = repair["rehearsals"][0]
    if not (
        repair["integration"] == "mock"
        and case["stopped_at_the_human_decision"]
        and case["main_unchanged"]
        and case["failed_checks_seen"] == 1
        and case["attempts"] == 2
        and case["independent_approvals"] == 0
        and case["pull_requests"][0]["draft"]
    ):
        raise SystemExit("expected two repair attempts on one draft with the decision left to a human")
    return {
        "record_digest": done["record_digest"], "fresh_ms": fresh_ms, "receipt_repeat_ms": repeat_ms,
        "consumed": done["run"]["consumed"], "measured": done["measured"], "timings": joined,
        "zero_call_denials": len((off, local, denied)), "real_backend_dependencies": local["missing"],
        "readiness_blockers": {mode: report["to_do"] for mode, report in blocked.items()},
        "calculation_receipt": receipt, "verified_projection": digest(private["calculation"]["answer"]["projection"]),
        "adverse": negative,
        "repair": case, "repair_ms": repair_ms, "repair_setup_ms": repair["setup_ms"], "isolated": repair["isolated"],
    }  # fmt: skip


def check_scorecard(path: Path, expected_digest: str) -> dict[str, Any]:
    raw = path.read_bytes()
    actual = hashlib.sha256(raw).hexdigest()
    verify(actual == expected_digest, "scorecard digest differs from the expected rehearsal artifact")
    scorecard = json.loads(raw)
    choices = scorecard["capabilities"]
    amount, explanation = choices["authoritative_amount"], choices["explanation"]
    verify(
        scorecard["integration"] == "mock" and scorecard["qualifies"] is False
        and amount["rehearsal_control"] == "pinned_deterministic_tool" and amount["live_selection"] is None
        and explanation["rehearsal_control"] == "tools" and explanation["rehearsal_comparison"] == "tools_retrieval"
        and explanation["live_selection"] is None
        and set(explanation["blocked_examples"]) == {"one_cent_wrong", "source_withdrawn"}
        and scorecard["economics"]["actual_cost_per_accepted_microusd"] is None,
        "scorecard does not describe the expected disabled deterministic and retrieval controls",
    )  # fmt: skip
    return {
        "pr": 314, "revision": SCORECARD_REVISION if actual == SCORECARD else None, "sha256": actual,
        "basis": "archived_pr_artifact" if actual == SCORECARD else "local_regeneration",
        "amount_control": amount["rehearsal_control"], "explanation_control": explanation["rehearsal_control"],
        "explanation_comparison": explanation["rehearsal_comparison"],
    }  # fmt: skip


def compare_product(program: str, folder: Path, repo: Path, fixture: dict[str, Any], projection: str) -> dict[str, Any]:
    # Read only the two pinned source blobs. Local changes in the reference checkout cannot affect the replay.
    package = folder / "gefi_quant"
    package.mkdir()
    for name in ("runway.py", "cash.py"):
        (package / name).write_bytes(subprocess.check_output(
            ["git", "-C", str(repo), "show", f"{PRODUCT}:{PRODUCT_PACKAGE}/{name}"], timeout=30,
        ))  # fmt: skip
    began = time.perf_counter()
    result = installed(program, folder, """
import json, sys
sys.path.insert(0, sys.argv[1])  # the two pinned blobs extracted above
from gefi_quant.runway import plan_runway
print(json.dumps(plan_runway(json.loads(sys.argv[2]))))
""", str(folder), json.dumps(runway_input(fixture)))  # fmt: skip
    replay_ms = round((time.perf_counter() - began) * 1000)
    observed = result["projection"]
    check_amount(observed)
    metadata = {key: observed.pop(key) for key in ("method", "numericsVersion")}
    verify(
        result["model"] == "GF-M38" and result["modelVersion"] == "runway-1.0.0"
        and metadata == {"method": "deterministic_calendar_cash", "numericsVersion": "cashflow-1.0.0"}
        and result["experimentStatus"] == "not_run" and result["assurance"] == "unsupported_complete_workload"
        and digest(observed) == projection,
        "pinned GeFi kernel and installed control disagree",
    )  # fmt: skip
    return {
        "revision": PRODUCT, "projection_digest": projection, "subprocess_ms": replay_ms, "data": "synthetic",
        "numerics": metadata, "experiment": result["experimentStatus"], "assurance": result["assurance"],
    }  # fmt: skip


def check_cost(program: str, folder: Path) -> dict[str, Any]:
    declared = installed(program, folder, """
import json
from gefi_model.adapters.inference.profiling.cost import task_cost
rates = dict(hardware_microusd=360_000_000, lifetime_active_seconds=360_000,
             electricity_microusd_per_kwh=200_000, review_microusd_per_hour=36_000_000)
work = dict(active_us=3_000_000, review_us=1_000_000, attempted=2, rates=rates)
print(json.dumps([task_cost(**work, energy_mj=18_000_000, accepted=1),
                  task_cost(**work, energy_mj=18_000_000, accepted=0),
                  task_cost(**work, energy_mj=None, accepted=1)]))
""")  # fmt: skip
    known, no_acceptance, missing_energy = declared
    # Two attempts (one failed) share 3 s active compute and 1 s review. Declared energy is 0.005 kWh.
    verify(
        known["parts_microusd"] == {"hardware": 3000, "review": 10000, "energy": 1000}
        and known["attempted"] == 2 and known["accepted"] == 1 and not known["incomplete"]
        and known["microusd_per_accepted_task"] == 14000
        and no_acceptance["total_known_microusd"] == 14000 and no_acceptance["microusd_per_accepted_task"] is None
        and missing_energy["parts_microusd"]["energy"] is None and missing_energy["total_known_microusd"] == 13000
        and missing_energy["incomplete"] == ["energy_unmeasured"],
        "declared economics lost failed effort, review, energy or the zero-acceptance guard",
    )  # fmt: skip
    return {"basis": "declared_synthetic", "actual_cost_per_accepted_microusd": None, "cases": declared}


def main(
    program: str,
    scorecard: Path | None,
    product: Path | None,
    wheel: Path | None,
    scorecard_sha256: str,
) -> None:
    program = str(Path(program).absolute())  # Not resolved: a link in an environment is what makes it that one.
    scorecard_evidence = None if scorecard is None else check_scorecard(scorecard, scorecard_sha256)
    with tempfile.TemporaryDirectory(prefix="gefi-wheel-") as name:
        folder = Path(name)
        asset = installed(program, folder, """
import json
from importlib.resources import files
fixture = files("gefi_model").joinpath("controller/fixtures/gf-m38.json")
print(json.dumps({"path": str(fixture), "text": fixture.read_text(encoding="utf-8")}))
""")  # fmt: skip
        fixture = json.loads(asset["text"])
        verify(
            Path(asset["path"]).is_relative_to(Path(program).parent.parent),
            "fixture did not load from the wheel environment",
        )
        wheel_sha = None
        if wheel is not None:
            with ZipFile(wheel) as archive:
                site_packages = Path(asset["path"]).parents[3]
                members = [
                    name for name in archive.namelist() if name.startswith("gefi_model/") and not name.endswith("/")
                ]
                verify(
                    ASSET in members
                    and all((site_packages / name).read_bytes() == archive.read(name) for name in members),
                    "installed gefi_model modules or assets differ from the wheel",
                )
            with wheel.open("rb") as stream:
                wheel_sha = hashlib.file_digest(stream, "sha256").hexdigest()
        startup = []
        for _ in range(5):
            began = time.perf_counter()
            subprocess.run([program, "--help"], capture_output=True, check=True, timeout=30, cwd=name)
            startup.append(round((time.perf_counter() - began) * 1000))
        ends = []
        for place in ("first", "second"):
            folder = Path(name) / place
            folder.mkdir(mode=0o700)
            ends.append(once(program, folder, fixture, with_adverse=place == "first"))
        product_replay = (
            None
            if product is None
            else compare_product(
                program,
                Path(name),
                product,
                fixture,
                ends[0]["verified_projection"],
            )
        )
        cost = check_cost(program, Path(name))
    if ends[0]["record_digest"] != ends[1]["record_digest"]:
        raise SystemExit("two clean runs gave two records")
    print(json.dumps({
        "ok": True, "integration": "mock", "qualifies": False, "live_selection": None,
        "wheel_sha256": wheel_sha, "scorecard": scorecard_evidence, "product_replay": product_replay,
        "startup_help_ms": startup, "runs": ends, "cost": cost,
    }, indent=2))  # fmt: skip


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("program", help="path to the wheel environment's gefi-model executable")
    parser.add_argument("--scorecard", type=Path, help="published PR #314 scorecard JSON")
    parser.add_argument(
        "--scorecard-sha256", default=SCORECARD, help="expected digest for a locally regenerated scorecard"
    )
    parser.add_argument("--product", type=Path, help="read-only GeFi clone containing the pinned product revision")
    parser.add_argument("--wheel", type=Path, help="wheel archive installed in the clean environment")
    args = parser.parse_args()
    extras = (args.scorecard, args.product, args.wheel)
    if any(extras) and not all(extras):
        parser.error("--scorecard, --product and --wheel are used together")
    main(args.program, *extras, args.scorecard_sha256)
