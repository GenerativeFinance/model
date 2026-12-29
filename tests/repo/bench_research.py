"""Replay author-visible financial and engineering evidence questions with the current source checkout."""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from pathlib import Path
from typing import Any

from repo import finance_cases, frozen_cases, research_cases
from repo.conftest import make_world
from repo.product import CALC
from repo.test_ranking import FILES, QUESTION, RIGHT, Prefer

from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.query import Index
from gefi_model.adapters.repo.store import Store
from gefi_model.retrieval import evaluate
from gefi_model.retrieval.answer import ask, check
from gefi_model.retrieval.rerank import NearWords
from gefi_model.retrieval.research import Library, Scope


class CountedGit(Git):
    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.batches = 0

    def run(self, *args: str, data: bytes | None = None, ok: tuple[int, ...] = (0,)) -> bytes:
        self.batches += args[:2] == ("cat-file", "--batch")
        return super().run(*args, data=data, ok=ok)


def latency(document: dict[str, Any]) -> dict[str, dict[str, int]]:
    cold: list[int] = []
    warm: list[int] = []
    for item in research_cases.QUESTIONS["questions"]:
        library = Library.load(document)
        scope = Scope(item["workspace"], item["as_of"], item["now"])
        for samples in (cold, warm):
            began = time.perf_counter_ns()
            library.brief(item["question"], scope)
            samples.append((time.perf_counter_ns() - began) // 1000)
    return {
        arm: {"samples": len(samples), "p50": evaluate.percentile(samples, 50), "p95": evaluate.percentile(samples, 95)}
        for arm, samples in (("cold", cold), ("warm", warm))
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--product", type=Path, help="read-only product Git checkout")
    parser.add_argument("--index", type=Path, help="existing store for the pinned product")
    args = parser.parse_args()
    if bool(args.product) != bool(args.index):
        parser.error("--product and --index must be given together")
    if args.product and args.index:
        labels = json.loads((Path(__file__).parent / "data/questions.json").read_bytes())
        with Index(Git(args.product), Store(args.index).open(labels["commit"])[0]) as index:
            print(json.dumps(evaluate.compare(index, labels, NearWords()), indent=1, sort_keys=True))
        return
    docs = research_cases.library_document()
    report: dict[str, Any] = {
        "integration": "mock",
        "research": {
            "briefs": evaluate.research(Library.load(docs), research_cases.QUESTIONS),
            "terminology": evaluate.research(finance_cases.library(), finance_cases.QUESTIONS),
            "frozen": evaluate.research(frozen_cases.library(), frozen_cases.QUESTIONS),
            "brief_latency_us": latency(docs),
        },
    }
    with tempfile.TemporaryDirectory() as folder:
        world = make_world(Path(folder), "double")
        with world.build(world.repo.commit("benchmark", FILES)) as index:
            labels = {
                "commit": index.commit,
                "labels": "synthetic author-visible questions and expected paths",
                "questions": [
                    {"id": "below-cut", "question": QUESTION, "expect": {"cite_any": [RIGHT]}},
                    {"id": "runway", "question": "cash runway months", "expect": {"cite_any": [CALC]}},
                    {"id": "unavailable", "question": "submarine cable auction Reykjavik", "expect": {"abstain": True}},
                ],
            }
            report["repository"] = evaluate.compare(index, labels, NearWords())
            report["below_cut_control"] = evaluate.compare(index, labels, Prefer())
            git = CountedGit(index.git.repo)
            citations = check(git, ask(index, QUESTION))
            report["citation_verification"] = {
                "citations": citations, "blob_batches": git.batches, "blobs": git.read_blobs, "bytes": git.read_bytes,
            }  # fmt: skip
    print(json.dumps(report, indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
