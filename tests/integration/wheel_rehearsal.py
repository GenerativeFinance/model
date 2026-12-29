"""Exercise the specialist and repair commands with an installed wheel. Run outside the checkout.

    python wheel_rehearsal.py PATH_TO_GEFI_MODEL

It uses the standard library only, so it cannot pick up the checkout's modules. integration: mock
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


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


def once(program: str, folder: Path) -> dict[str, Any]:
    config, task, answer = folder / "c.toml", folder / "task.json", folder / "answer.json"
    times, subject = folder / "times.json", folder / "subject.json"
    config.write_text(f'state_dir = "{folder / "state"}"\noperators = ["operator-1"]\n')
    task.write_text(json.dumps(call(program, config, "specialist-rehearsal", "example", "run-1")))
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
    if [found["calls"] for found in (off, local, denied)] != [0, 0, 0]:
        raise SystemExit("a refusal made a call")
    grant = call(program, config, "specialist-rehearsal", "authorize", str(task), "--operator", "operator-1")["grant"]
    began = time.perf_counter()
    done = call(program, config, *run, "--backend", "fixture", "--grant", grant,
                "--answer", str(answer), "--timings", str(times))  # fmt: skip
    fresh_ms = round((time.perf_counter() - began) * 1000)
    began = time.perf_counter()
    again = call(program, config, *run, "--backend", "fixture")
    repeat_ms = round((time.perf_counter() - began) * 1000)
    if not (
        answer.exists()
        and again["repeated"]
        and again["record_digest"] == done["record_digest"]
        and not again["answer_written"]
        and done["run"]["outcome"] == "explained"
        and done["run"]["integration"] == "mock"
    ):
        raise SystemExit("expected one mock explanation and a public receipt on repeat")
    joined = call(program, config, "specialist-readiness", "timings", "run-1", str(times))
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
        "repair": case, "repair_ms": repair_ms, "repair_setup_ms": repair["setup_ms"], "isolated": repair["isolated"],
    }  # fmt: skip


def main(program: str) -> None:
    program = str(Path(program).absolute())  # Not resolved: a link in an environment is what makes it that one.
    with tempfile.TemporaryDirectory(prefix="gefi-wheel-") as name:
        startup = []
        for _ in range(5):
            began = time.perf_counter()
            subprocess.run([program, "--help"], capture_output=True, check=True, timeout=30, cwd=name)
            startup.append(round((time.perf_counter() - began) * 1000))
        ends = []
        for place in ("first", "second"):
            folder = Path(name) / place
            folder.mkdir(mode=0o700)
            ends.append(once(program, folder))
    if ends[0]["record_digest"] != ends[1]["record_digest"]:
        raise SystemExit("two clean runs gave two records")
    print(json.dumps({"ok": True, "integration": "mock", "startup_help_ms": startup, "runs": ends}, indent=2))


if __name__ == "__main__":
    main(sys.argv[1])
