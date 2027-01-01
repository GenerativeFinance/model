"""Measure public catalogue lookup across every definition at one exact product commit."""

from __future__ import annotations

import argparse
import json
import resource
import sys
import time
from collections import Counter
from pathlib import Path
from statistics import median, quantiles
from typing import Any

from gefi_model.adapters.repo.catalogue import Catalogue, _tokens
from gefi_model.adapters.repo.git import Git
from gefi_model.canonical import digest


def timings(samples: list[int]) -> dict[str, int]:
    return {"median_us": int(median(samples)), "p95_us": int(quantiles(samples, n=20, method="inclusive")[-1])}


def _round(catalogue: Catalogue, cases: list[tuple[str, str]], *, identity_only: bool) -> dict[str, Any]:
    titles = {
        item["id"]: _tokens(" ".join((item["id"], item["experiment_id"], item["name"], item["slug"])))
        for item in catalogue.models.values()
    }
    durations = []
    ranks: Counter[int] = Counter()
    cited = total = 0
    for target, question in cases:
        started = time.perf_counter_ns()
        if identity_only:
            wanted = _tokens(question)
            scores = {model: len(wanted & names) for model, names in titles.items()}
            hits = sorted((model for model, score in scores.items() if score), key=lambda m: (-scores[m], m))[:5]
        else:
            found = catalogue.search(question, limit=5)
            hits = [hit["id"] for hit in found]
            total += len(found)
            cited += sum(bool(hit["matching_evidence"]) for hit in found)
        durations.append((time.perf_counter_ns() - started) // 1_000)
        ranks[hits.index(target) + 1 if target in hits else 0] += 1
    return {
        "queries": len(cases),
        "first": ranks[1],
        "top_five": len(cases) - ranks[0],
        "mrr_at_5_ppm": int(sum(count / rank for rank, count in ranks.items() if rank) * 1_000_000 / len(cases)),
        "hits_with_matching_citations": cited,
        "hits": total,
        **timings(durations),
    }


def run(repo: Path, commit: str, rounds: int) -> dict[str, Any]:
    cold = []
    fingerprints = set()
    for _ in range(rounds):
        git = Git(repo)
        start = time.perf_counter_ns()
        index = Catalogue(git, commit)
        cold.append((time.perf_counter_ns() - start) // 1_000)
        fingerprints.add(digest(index.report()))
    if len(fingerprints) != 1:
        raise RuntimeError("cold reconstructions changed the coverage report")
    before = (git.read_blobs, git.read_bytes)
    identities = [(m["id"], m["experiment_id"] or m["id"]) for m in index.models.values()]
    titles = [(m["id"], f"Compare methods and inputs for {m['name']}") for m in index.models.values()]
    questions = [(m["id"], m["question_record"]["question"]) for m in index.models.values() if m["question_record"]]
    tested = {
        label: {
            "identity_only": _round(index, cases, identity_only=True),
            "catalogue_evidence": _round(index, cases, identity_only=False),
        }
        for label, cases in (
            ("exact_identifier", identities),
            ("contextual_title", titles),
            ("published_question", questions),
        )
        if cases
    }
    if before != (git.read_blobs, git.read_bytes):
        raise RuntimeError("warm search read additional Git blobs")
    return {
        "commit": commit,
        "evidence_class": "public_source_derived_lookup",
        "qualification": "unverified",
        "coverage_sha256": fingerprints.pop(),
        "cold_rounds": rounds,
        "cold": timings(cold),
        "cold_git_blobs": before[0],
        "cold_git_bytes": before[1],
        "warm_git_reads": 0,
        "peak_process_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        * (1 if sys.platform == "darwin" else 1024),
        "cohorts": tested,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--rounds", type=int, default=3, choices=range(2, 11), metavar="2..10")
    args = parser.parse_args()
    print(json.dumps(run(args.repo, args.sha, args.rounds), indent=2))
