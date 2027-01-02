"""Generate and benchmark public synthetic scenarios with no product or network dependency."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import median
from time import perf_counter, process_time

from gefi_model.evaluation.canonical import digest
from gefi_model.evaluation.forecast.macro_data import (
    ECONOMIES,
    EVALUATION_START,
    PANEL_ECONOMIES,
    PANEL_TARGETS,
    QUARTERS,
    TARGETS,
)
from gefi_model.evaluation.forecast.macro_lab import HORIZONS, METHODS, run


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=275)
    parser.add_argument("--runs", type=int, choices=range(1, 21), default=5)
    parser.add_argument("--output", type=Path, help="write the complete deterministic report here")
    parser.add_argument("--panel", action="store_true", help="evaluate the expanded four-target, three-economy study")
    parser.add_argument("--jobs-receipt-delay-days", type=int, choices=range(31), default=0, metavar="0-30")
    args = parser.parse_args()
    if args.jobs_receipt_delay_days and not args.panel:
        parser.error("--jobs-receipt-delay-days requires --panel")
    cpu, wall, identities = [], [], set()
    for _ in range(args.runs):
        pc, wc = process_time(), perf_counter()
        report = run(args.seed, panel=args.panel, jobs_receipt_delay_days=args.jobs_receipt_delay_days)
        cpu.append(process_time() - pc)
        wall.append(perf_counter() - wc)
        identities.add(digest(report))
    if len(identities) != 1:
        raise SystemExit("repeated reports differ")
    if args.output is not None:
        args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    economies, targets = (PANEL_ECONOMIES, PANEL_TARGETS) if args.panel else (ECONOMIES, TARGETS)
    n = len(economies) * len(targets) * len(HORIZONS) * len(METHODS) * (QUARTERS - EVALUATION_START)
    print(
        json.dumps(
            {
                "integration": "mock",
                "format": report["format"],
                "seed": args.seed,
                "runs": args.runs,
                "report_digest": identities.pop(),
                "synthetic_forecasts_per_run": n,
                "held_out_jobs_receipt_delay_days": args.jobs_receipt_delay_days,
                "cpu_seconds_median": round(median(cpu), 6),
                "wall_seconds_median": round(median(wall), 6),
                "cpu_ms_per_synthetic_forecast": round(median(cpu) * 1000 / n, 6),
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
