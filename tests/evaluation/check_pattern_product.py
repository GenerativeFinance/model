"""Compare the overlap with GF-M53 at the issue's exact product revision on synthetic bars."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any

from evaluation.pattern_fixtures import PIN, false_break, market, prices

from gefi_model.evaluation.patterns.detector import detect
from gefi_model.evaluation.patterns.records import Bar, Market, Rules


def _config(bars: tuple[Bar, ...], cutoff: int) -> dict[str, Any]:
    return {
        "priceAdjustmentPolicy": "single_instrument_or_caller_adjusted",
        "bars": [
            {
                "date": (date(2040, 1, 1) + timedelta(days=row.slot)).isoformat(),
                "high": str(row.high),
                "low": str(row.low),
                "close": str(row.close),
                "volume": str(row.volume),
            }
            for row in bars
        ],
        "lookbackBars": 8,
        "confirmationBars": 2,
        "outcomeHorizonBars": 3,
        "duplicatePolicy": "suppress_same_direction_while_unresolved",
        "minimumVolumeRatio": "1.5",
        "costBpsRoundTrip": 0,
        "volatilityRegimeUpperBounds": [],
        "asOfIndex": cutoff,
        "requestedAssurance": "none",
    }


def _comparison(target: Market, bars: tuple[Bar, ...], cutoff: int, product: dict[str, Any]) -> dict[str, Any]:
    origin = date(2040, 1, 1)
    events = detect(target, Rules(), bars[: cutoff + 1]).events
    crossing = [event for event in events if event.kind == "breakout"]
    product_events = product["events"]
    agreement = []
    for event, baseline in zip(crossing, product_events, strict=True):
        assert event.anchor_slot == (date.fromisoformat(baseline["eventDate"]) - origin).days
        assert event.direction == baseline["direction"]
        assert event.level == Fraction(baseline["levelPrice"])
        later = [
            item
            for item in events
            if item.anchor_slot == event.anchor_slot
            and item.direction == event.direction
            and item.kind in ("false_breakout", "confirmed_breakout")
        ]
        state = "pending"
        if later:
            (resolved,) = later
            state = "failed" if resolved.kind == "false_breakout" else "confirmed"
            assert resolved.published_slot == (date.fromisoformat(baseline["stateObservedAt"]) - origin).days
        else:
            assert baseline["stateObservedAt"] is None
        assert state == baseline["signalState"]
        agreement.append({"slot": event.anchor_slot, "direction": event.direction, "state": state})
    return {"as_of_slot": cutoff, "events": agreement}


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("product_repo", type=Path, help="Local read-only GeFi checkout or bare mirror")
    args = cli.parse_args()
    target = market().model_copy(update={"step_seconds": 86400})
    false, _ = false_break(target)
    confirmed = tuple(prices(target, [10_000] * 9 + [10_300, 10_400, 10_500, 10_500, 10_500]))
    fixtures = ((false, 9), (false, 10), (confirmed, 10), (confirmed, 11))
    with tempfile.TemporaryDirectory(prefix="gefi-pattern-reference-") as directory:
        folder = Path(directory) / "gefi_quant"
        folder.mkdir()
        for module in ("__init__", "cash", "directional_common", "reference_common", "breakout"):
            blob = subprocess.run(
                [
                    "git",
                    "-C",
                    str(args.product_repo),
                    "show",
                    f"{PIN}:platform/services/quant-engine/gefi_quant/{module}.py",
                ],
                capture_output=True,
                check=True,
            ).stdout
            (folder / f"{module}.py").write_bytes(blob)
        raw = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                "import json,sys; sys.path.insert(0,sys.argv[1]); "
                "from gefi_quant.breakout import breakout_signals; "
                "print(json.dumps([breakout_signals(c) for c in json.load(sys.stdin)]))",
                directory,
            ],
            input=json.dumps([_config(bars, cutoff) for bars, cutoff in fixtures]),
            text=True,
            capture_output=True,
            check=True,
        ).stdout
    comparisons = [
        _comparison(target, bars, cutoff, result)
        for (bars, cutoff), result in zip(fixtures, json.loads(raw), strict=True)
    ]
    print(json.dumps({"product_revision": PIN, "integration": "mock", "comparisons": comparisons}, indent=2))


if __name__ == "__main__":
    main()
