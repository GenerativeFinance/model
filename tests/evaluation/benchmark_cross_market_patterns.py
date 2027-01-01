"""Replay the frozen synthetic pattern campaign and retain the complete evidence."""

from __future__ import annotations

import argparse
import json
import resource
import sys
from pathlib import Path
from time import perf_counter

from evaluation.cross_market_cases import leaked_oracle, recognition_study, registered_campaign

from gefi_model.evaluation.canonical import digest
from gefi_model.evaluation.patterns.campaign import Campaign, evaluate_campaign


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observations", type=int, choices=(10_000, 100_000), required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--register-only", action="store_true", help="Write the manifest before scoring")
    modes.add_argument("--expected-manifest", type=Path, help="Require a separately retained manifest")
    args = parser.parse_args()
    start = perf_counter()
    campaign, tapes = registered_campaign(args.observations // 5)
    if args.register_only:
        print(campaign.model_dump_json(indent=2))
        return
    if args.expected_manifest is not None:
        expected = Campaign.model_validate_json(args.expected_manifest.read_bytes())
        if expected != campaign:
            parser.error("generated inputs differ from the retained manifest")
        campaign = expected
    registered = perf_counter()
    result = evaluate_campaign(campaign, tapes)
    scored = perf_counter()
    annotations = recognition_study()
    oracle = leaked_oracle(campaign, tapes[-1])
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(
        json.dumps(
            {
                "target_observations": args.observations,
                "supplied_observations": sum(len(tape.bars) for tape in tapes),
                "registration_seconds": round(registered - start, 3),
                "campaign_seconds": round(scored - registered, 3),
                "peak_rss_mib": round(rss / (1024**2 if sys.platform == "darwin" else 1024), 2),
                "recognition_sha256": digest(annotations),
                "result_sha256": digest(result),
                "manifest": campaign.to_wire(),
                "recognition": annotations,
                "falsification": oracle,
                "campaign": result,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
