"""Rehearse the public CLI from a clean wheel and measure cold-command latency."""

from __future__ import annotations

import argparse
import hashlib
import json
import resource
import subprocess
import sys
import time
from pathlib import Path
from statistics import median, quantiles
from tempfile import TemporaryDirectory
from typing import Any


def cli(command: Path, cwd: Path, *args: str, payload: bytes | None = None, expected: int = 0) -> bytes:
    process = subprocess.run(
        [str(command), *args], cwd=cwd, input=payload, capture_output=True, timeout=30, check=False
    )
    if process.returncode != expected:
        raise RuntimeError(f"{args[0]} returned {process.returncode} instead of {expected}: {process.stderr!r}")
    return process.stdout if expected != 1 else process.stderr


def replay(command: Path, rounds: int) -> dict[str, Any]:
    with TemporaryDirectory() as folder:
        cwd = Path(folder)
        doctor = json.loads(cli(command, cwd, "doctor"))
        if doctor["problems"] or "gefi.model.platform-read-reply.v1" not in doctor["contracts"]:
            raise RuntimeError("installed platform reply contract was not discovered")
        workflows: dict[str, Any] = {}
        for case in ("chart", "saved-chart", "research", "availability", "evaluation"):
            request = cli(command, cwd, "platform-read", "--example", case)
            cli(command, cwd, "validate", "-", payload=request)
            first = cli(command, cwd, "platform-read", "--request", "-", "--mock", payload=request)
            cli(command, cwd, "validate", "-", payload=first)
            reply = json.loads(first)
            assert reply["status"] == "ok"
            assert reply["integration"] == "mock"
            assert reply["authorizes"] is False
            if case in {"chart", "saved-chart"}:
                chart = reply["result"]["answer"]
                assert chart["locations"]
                assert chart["reply"]["evidence"]
                assert chart["reply"]["source"]["kind"] == (
                    "specialist_run" if case == "saved-chart" else "recorded_view"
                )
            elif case == "research":
                assert reply["result"]["status"] == "disputed"
            elif case == "availability":
                assert len(reply["result"]["rows"]) == 8
                assert all(row["status"] == "disabled" for row in reply["result"]["rows"])
            elif case == "evaluation":
                assert reply["result"]["state"] == "synthetic"
                assert reply["result"]["receipt"] is None
            elapsed = []
            for _ in range(rounds):
                before = time.perf_counter_ns()
                again = cli(command, cwd, "platform-read", "--request", "-", "--mock", payload=request)
                elapsed.append((time.perf_counter_ns() - before) // 1_000)
                assert first == again
            canonical = json.dumps(reply, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
            workflows[case] = {
                "reply_sha256": hashlib.sha256(canonical).hexdigest(),
                "reply_bytes": len(first),
                "median_us": int(median(elapsed)),
                "p95_us": int(quantiles(elapsed, n=20, method="inclusive")[-1]),
            }
        request = cli(command, cwd, "platform-read", "--example", "research")
        denied = cli(command, cwd, "platform-read", "--request", "-", payload=request, expected=2)
        assert json.loads(denied)["error"] == "scope_denied"
        assert json.loads(denied)["result"] is None
        parsed = json.loads(request)
        refused_request = parsed | {"operation": parsed["operation"] | {"intent": "trade"}}
        refused = cli(
            command,
            cwd,
            "platform-read",
            "--request",
            "-",
            "--mock",
            payload=json.dumps(refused_request).encode(),
            expected=2,
        )
        assert json.loads(refused)["error"] == "unsupported_request"
        wrong_version = parsed | {"contract": "gefi.model.platform-read-request.v2"}
        incompatible = cli(
            command,
            cwd,
            "platform-read",
            "--request",
            "-",
            "--mock",
            payload=json.dumps(wrong_version).encode(),
            expected=1,
        )
        assert json.loads(incompatible)["error"]["code"] == "unknown_schema"
    return {
        "integration": "mock",
        "rounds": rounds,
        "workflows": workflows,
        "max_child_rss_bytes": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        * (1 if sys.platform == "darwin" else 1024),
        "denials": ["scope_denied", "unsupported_request", "unknown_schema"],
    }


def measure_api(rounds: int) -> dict[str, Any]:
    """Measure the in-process host boundary and synthetic adapters separately from CLI startup."""
    from gefi_model.controller.chart_rehearsal import NOW
    from gefi_model.controller.platform_read import platform_read
    from gefi_model.controller.platform_rehearsal import ACTOR, PlatformFixture

    workflows = {}
    for case in ("chart", "saved-chart", "research", "availability", "evaluation"):
        fixture = PlatformFixture(saved=case == "saved-chart")
        request = fixture.example("chart" if case == "saved-chart" else case)
        expected = platform_read(request, ACTOR, fixture, now=lambda: NOW)
        assert expected.status == "ok"
        elapsed = []
        for _ in range(rounds):
            before = time.perf_counter_ns()
            reply = platform_read(request, ACTOR, fixture, now=lambda: NOW)
            elapsed.append((time.perf_counter_ns() - before) // 1_000)
            assert reply == expected
        workflows[case] = {
            "reply_sha256": expected.digest(),
            "median_us": int(median(elapsed)),
            "p95_us": int(quantiles(elapsed, n=20, method="inclusive")[-1]),
        }
    return {"integration": "mock", "rounds": rounds, "workflows": workflows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--command", type=Path, help="gefi-model executable in the clean wheel environment")
    mode.add_argument("--api", action="store_true", help="measure the in-process boundary with the current interpreter")
    parser.add_argument("--rounds", type=int, default=10, choices=range(2, 101), metavar="2..100")
    args = parser.parse_args()
    report = measure_api(args.rounds) if args.api else replay(args.command.absolute(), args.rounds)
    print(json.dumps(report, indent=2))
