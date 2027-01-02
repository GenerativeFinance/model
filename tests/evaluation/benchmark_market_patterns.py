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

from evaluation.pattern_fixtures import false_break, generated, market, study, sustained_volume

from gefi_model.evaluation.patterns.detector import Detector, detect
from gefi_model.evaluation.patterns.recognition import resample, score_events
from gefi_model.evaluation.patterns.records import Bar, Event, Kind, Market, Rules, VolumeShift
from gefi_model.evaluation.patterns.study import evaluate
from gefi_model.evaluation.patterns.study_spec import keyed_hash


def _memory() -> float:
    return round(
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024**2 if sys.platform == "darwin" else 1024), 2
    )


def _rows(target: Market, size: int, shifts: bool) -> Iterator[Bar]:
    for row in generated(target, size):
        if shifts and row.volume and (row.slot // 90) % 3 == 1:
            row = row.model_copy(update={"volume": row.volume * 3})
        yield row


def _events(stream: Detector, rows: Iterator[Bar]) -> Iterator[Event]:
    for row in rows:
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


def volume_recognition() -> list[dict[str, Any]]:
    results = []
    for instrument in (market("equity"), market("fx"), market("commodity"), market("rate")):
        rows, labels = sustained_volume(instrument)
        result = detect(instrument, Rules(volume_shift=VolumeShift(reference_bars=8)), rows)
        assert result.volume_eligible is not None
        score = score_events(
            instrument, result.events, labels, families=frozenset({"volume_regime_shift"}),
            evaluated_bars=result.rows, eligible_bars=result.volume_eligible, tolerance_bars=0,
        )  # fmt: skip
        results.append({"market": instrument.id, **score})
    return results


def _measure(mode: str, size: int, shifts: bool) -> dict[str, Any]:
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
    target, rules = market(), Rules(volume_shift=VolumeShift() if shifts else None)
    stream = Detector(target, rules)
    count = 0
    volume_shifts = 0
    data = _rows(target, size, shifts)

    def identities(events: Iterator[Event]) -> Iterator[str]:
        nonlocal count, volume_shifts
        for event in events:
            count += 1
            volume_shifts += event.kind == "volume_regime_shift"
            yield event.identity()

    volume_eligible: int | None
    volume_abstained: dict[str, int] | None
    if mode == "stream":
        identity = keyed_hash(identities(_events(stream, data)))
        rows, abstained = stream.rows, dict(stream.abstained)
        volume_eligible, volume_abstained = stream.volume_eligible, dict(stream.volume_abstained)
    else:
        batch = detect(target, rules, data)
        identity = keyed_hash(identities(iter(batch.events)))
        rows, abstained = batch.rows, batch.abstained
        volume_eligible, volume_abstained = batch.volume_eligible, batch.volume_abstained
    report = {
        "mode": mode,
        "scheduled_bars": size,
        "provided_bars": rows,
        "events": count,
        "sequence_sha256": identity,
        "abstained": abstained,
        "seconds": round(perf_counter() - start, 3),
        "rss_mib": _memory(),
    }
    if shifts:
        report.update(
            volume_shift_events=volume_shifts, volume_eligible=volume_eligible, volume_abstained=volume_abstained
        )
    return report


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--phase", choices=("stream", "batch", "study"))
    cli.add_argument("--size", type=int, default=100_000)
    cli.add_argument("--volume-shift", action="store_true", help="Enable the sustained volume detector and its fixture")
    args = cli.parse_args()
    if args.phase == "study" and args.volume_shift:
        cli.error("use --volume-shift with recognition phases")
    if args.phase:
        print(json.dumps(_measure(args.phase, args.size, args.volume_shift), sort_keys=True))
        return
    recognition_jobs = (("stream", args.size), ("batch", args.size))
    jobs = recognition_jobs if args.volume_shift else (*recognition_jobs, ("study", 10_000), ("study", 100_000))
    flags = ("--volume-shift",) if args.volume_shift else ()
    script = str(Path(__file__).resolve())
    results = [
        json.loads(
            subprocess.run(
                [sys.executable, script, "--phase", mode, "--size", str(size), *flags],
                text=True,
                capture_output=True,
                check=True,
            ).stdout
        )
        for mode, size in jobs
    ]
    assert results[0]["sequence_sha256"] == results[1]["sequence_sha256"]
    assert results[0]["abstained"] == results[1]["abstained"]
    if args.volume_shift:
        assert results[0]["volume_eligible"] == results[1]["volume_eligible"]
        assert results[0]["volume_abstained"] == results[1]["volume_abstained"]
    print(
        json.dumps(
            {
                "integration": "mock",
                "qualifies": "nothing",
                "runs": results,
                "recognition": volume_recognition() if args.volume_shift else recognition(),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
