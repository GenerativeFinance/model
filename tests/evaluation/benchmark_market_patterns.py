"""Reproducible, synthetic market-pattern falsification and fresh-process timings."""

from __future__ import annotations

import argparse
import json
import resource
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from time import perf_counter
from typing import Any

from evaluation.pattern_fixtures import false_break, generated, market, study

from gefi_model.evaluation.patterns.detector import Detector, detect
from gefi_model.evaluation.patterns.recognition import resample, score_events
from gefi_model.evaluation.patterns.records import Event, Kind, Rules
from gefi_model.evaluation.patterns.study import evaluate
from gefi_model.evaluation.patterns.study_spec import keyed_hash


def _memory() -> float:
    return round(
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024**2 if sys.platform == "darwin" else 1024), 2
    )


def _events(stream: Detector, size: int) -> Iterator[Event]:
    for row in generated(stream.market, size):
        yield from stream.push(row)


def recognition() -> list[dict[str, Any]]:
    out = []
    families: frozenset[Kind] = frozenset({"breakout", "false_breakout", "volume_confirmation"})
    for target in (market("equity"), market("fx"), market("commodity"), market("rate")):
        bars, labels = false_break(target)
        native = detect(target, Rules(), bars)
        out.append(
            {
                "market": target.id,
                "seconds": target.step_seconds,
                **score_events(
                    target,
                    native.events,
                    labels,
                    families=families,
                    tolerance_bars=0,
                    evaluated_bars=native.rows,
                    eligible_bars=native.eligible,
                ),
            }
        )
        slower, aggregated = resample(target, bars, 3)
        coarse = detect(slower, Rules(lookback=3), (item.bar for item in aggregated))
        # The planted break re-enters its range before the aggregate close.
        out.append(
            {
                "market": target.id,
                "seconds": slower.step_seconds,
                **score_events(
                    slower,
                    coarse.events,
                    (),
                    families=families,
                    tolerance_bars=0,
                    evaluated_bars=coarse.rows,
                    eligible_bars=coarse.eligible,
                ),
            }
        )
    return out


def _measure(mode: str, size: int) -> dict[str, Any]:
    start = perf_counter()
    if mode == "study":
        plan, tapes = study(size // 4)
        built = perf_counter()
        report = evaluate(plan, tapes)
        total = sum(len(tape.bars) for tape in tapes)
        arms = report["results"]
        rejected = [
            {
                "market": a["market"],
                "horizon": a["horizon"],
                "arm": a["method"],
                "partition": a["partition"],
                "gross_ppm": a["gross_ppm"],
                "net_ppm": a["net_ppm"],
                "paired": a["paired_net"],
            }
            for a in arms
            if (a["market"], a["horizon"], a["method"], a["partition"]) == ("equity", 2, "compact", "holdout")
        ]
        return {
            "mode": mode,
            "scheduled_bars": size,
            "provided_bars": total,
            "rss_mib": _memory(),
            "fixture_seconds": round(built - start, 3),
            "evaluation_seconds": round(perf_counter() - built, 3),
            "study_sha256": report["plan_sha256"],
            "result_sha256": keyed_hash((report,)),
            "status": report["status"],
            "failures": report["failures"],
            "falsification": rejected,
        }
    target, rules = market(), Rules()
    stream = Detector(target, rules)
    count = 0

    def identities(events: Iterator[Event]) -> Iterator[str]:
        nonlocal count
        for event in events:
            count += 1
            yield event.identity()

    if mode == "stream":
        identity = keyed_hash(identities(_events(stream, size)))
        rows, abstained = stream.rows, dict(stream.abstained)
    else:
        batch = detect(target, rules, generated(target, size))
        identity = keyed_hash(identities(iter(batch.events)))
        rows, abstained = batch.rows, batch.abstained
    return {
        "mode": mode,
        "scheduled_bars": size,
        "provided_bars": rows,
        "events": count,
        "sequence_sha256": identity,
        "abstained": abstained,
        "seconds": round(perf_counter() - start, 3),
        "rss_mib": _memory(),
    }


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--phase", choices=("stream", "batch", "study"))
    cli.add_argument("--size", type=int, default=100_000)
    args = cli.parse_args()
    if args.phase:
        print(json.dumps(_measure(args.phase, args.size), sort_keys=True))
        return
    jobs = (("stream", 100_000), ("batch", 100_000), ("study", 10_000), ("study", 100_000))
    script = str(Path(__file__).resolve())
    results = [
        json.loads(
            subprocess.run(
                [sys.executable, script, "--phase", mode, "--size", str(size)],
                text=True,
                capture_output=True,
                check=True,
            ).stdout
        )
        for mode, size in jobs
    ]
    assert results[0]["sequence_sha256"] == results[1]["sequence_sha256"]
    assert results[0]["abstained"] == results[1]["abstained"]
    print(
        json.dumps(
            {"integration": "mock", "qualifies": "nothing", "runs": results, "recognition": recognition()}, indent=2
        )
    )


if __name__ == "__main__":
    main()
