"""Measure `ask` and symbol location on labelled questions. A measurement is evidence, never a qualification."""

from __future__ import annotations

import hashlib
import json
import math
import time
from pathlib import Path
from typing import Any

from gefi_model.adapters.repo.query import Index
from gefi_model.errors import GefiModelError
from gefi_model.retrieval.answer import ask, check
from gefi_model.retrieval.research import Library, Scope
from gefi_model.retrieval.search import Found, Retriever

ARMS: dict[str, dict[str, bool]] = {
    "text": {"graph": False, "symbols": False},
    "text+symbols": {"graph": False, "symbols": True},
    "text+symbols+graph": {"graph": True, "symbols": True},
}


def percentile(values: list[int], percent: int) -> int:
    """Nearest rank. With few samples a high percentile is the maximum, and the count says so."""
    return sorted(values)[max(0, math.ceil(len(values) * percent / 100) - 1)] if values else 0


def per_mille(part: int, whole: int) -> int | None:
    return None if whole == 0 else part * 1000 // whole


def questions(index: Index, document: dict[str, Any], limit: int = 5) -> dict[str, Any]:
    """Expected place in the first `limit` claims, or the expected refusal. Ownership rows count: they are cited too."""
    if document["commit"] != index.commit:
        raise GefiModelError("index_stale", f"questions are for {document['commit']}")
    retriever, rows, times, citations, invented = Retriever(index), [], [], 0, 0
    for item in document["questions"]:
        began = time.perf_counter_ns()
        answer = ask(index, item["question"], limit=limit, retriever=retriever)
        times.append((time.perf_counter_ns() - began) // 1000)
        try:
            citations += check(index.git, answer)
        except GefiModelError:
            invented += 1
        cited = [c.citation.locator.path for c in answer.claims if c.citation.locator.kind == "git"]
        wanted, refusal = item["expect"].get("cite_any"), item["expect"].get("abstain")
        code = answer.failure.code if answer.failure else None
        right = code is not None and code == refusal if refusal else bool(set(wanted) & set(cited))
        rows.append({"id": item["id"], "split": item["split"], "refusal": refusal, "code": code, "correct": right})
    out: dict[str, Any] = {"limit": limit, "splits": {}}
    for split in sorted({r["split"] for r in rows}):
        part = [r for r in rows if r["split"] == split]
        answerable = [r for r in part if not r["refusal"]]
        refused = [r for r in part if r["code"]]
        out["splits"][split] = {
            "questions": len(part),
            "correct": sum(r["correct"] for r in part),
            "answerable": len(answerable),
            "recall_per_mille": per_mille(sum(r["correct"] for r in answerable), len(answerable)),
            "refused": len(refused),
            "refusal_precision_per_mille": per_mille(sum(bool(r["refusal"]) for r in refused), len(refused)),
            "refusal_recall_per_mille": per_mille(
                sum(r["correct"] for r in part if r["refusal"]), len(part) - len(answerable)
            ),
            "wrong": [r["id"] for r in part if not r["correct"]],
        }
    out["citations"] = {"checked": citations, "answers_with_a_broken_one": invented}
    out["latency_us"] = {"samples": len(times), "p50": percentile(times, 50), "p95": percentile(times, 95)}
    return out


def _uid(index: Index, path: str, start: int, end: int, name: str) -> str | None:
    row = index.db.execute(
        'SELECT uid FROM symbols WHERE file=? AND start<=? AND "end">=? AND qualname=? LIMIT 1',
        (index.file(path)[0], start, end, name),
    ).fetchone()
    return row[0] if row else None


def symbols(index: Index, document: dict[str, Any], limit: int = 5) -> dict[str, Any]:
    """GeFi's own frozen retrieval tasks: is a relevant symbol, or its file, among the first `limit` places?"""
    if document["commit"] != index.commit:
        raise GefiModelError("index_stale", f"tasks are for {document['commit']}")
    retriever = Retriever(index)
    arms: dict[str, Any] = {}
    for arm, options in ARMS.items():
        splits: dict[str, dict[str, int]] = {}
        times = []
        for task in document["tasks"]:
            began = time.perf_counter_ns()
            found: Found = retriever.find(task["query"], limit, **options)
            times.append((time.perf_counter_ns() - began) // 1000)
            wanted = set(task["relevant"])
            got = {_uid(index, s.path, s.start, s.end, s.name) for s in found.spans}
            row = splits.setdefault(
                task["split"], {"tasks": 0, "symbol_hit": 0, "file_hit": 0, "found": 0, "relevant": 0}
            )
            row["tasks"] += 1
            row["symbol_hit"] += bool(wanted & got)
            row["file_hit"] += bool({w.split("#")[0] for w in wanted} & {s.path for s in found.spans})
            row["found"] += len(wanted & got)
            row["relevant"] += len(wanted)
        arms[arm] = {"splits": splits, "latency_us": {"p50": percentile(times, 50), "p95": percentile(times, 95)}}
    return {"limit": limit, "searched_units": retriever.units, "arms": arms}


def run(index: Index, file: Path) -> dict[str, Any]:
    raw = file.read_bytes()
    document = json.loads(raw)
    result = questions(index, document) if "questions" in document else symbols(index, document)
    return {
        "commit": index.commit,
        "index_digest": index.meta["digest"],
        "labels": {
            "file": file.name,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "author": document.get("labels") or document.get("labelling"),
        },
        "review_by_a_person": "not_run",
        **result,
    }  # fmt: skip


def research(library: Library, document: dict[str, Any], limit: int = 5) -> dict[str, Any]:
    """Score research retrieval and briefs, with text alone and with typed relations added.

    A question names every section heading that is relevant (`relevant`: [source_id, heading]) or none, when the right
    answer is to abstain. False support is a brief that answers such a question. The result carries the author of the
    labels. Labels by the author of the retriever measure progress and qualify nothing.
    """
    out: dict[str, Any] = {"limit": limit, "labels": document["labels"], "independent_review": "not_run", "arms": {}}
    for arm, expand in (("text", False), ("text+relations", True)):
        rows, times = [], []
        for item in document["questions"]:
            scope = Scope(item["workspace"], item["as_of"], item["now"])
            began = time.perf_counter_ns()
            hits = library.search(item["question"], scope, limit, expand=expand)
            brief = library.brief(item["question"], scope, limit, expand=expand)
            times.append((time.perf_counter_ns() - began) // 1000)
            wanted = {tuple(r) for r in item["relevant"]}
            found = [(h.section.revision.source_id, h.section.heading) for h in hits]
            first = next((n for n, f in enumerate(found, 1) if f in wanted), None)
            rows.append(
                {
                    "id": item["id"], "type": item["type"], "wanted": len(wanted), "hit": len(wanted & set(found)),
                    "reciprocal": 1000 // first if first else 0, "answered": brief["status"] == "answered",
                    "conflict": bool(brief["conflicts"]), "conflict_expected": bool(item.get("conflict")),
                    "bytes": sum(len(h.section.text.encode()) for h in hits),
                }
            )  # fmt: skip
        out["arms"][arm] = {
            "all": _research_summary(rows),
            "by_type": {
                t: _research_summary([r for r in rows if r["type"] == t]) for t in sorted({r["type"] for r in rows})
            },
            "missed": [r["id"] for r in rows if r["hit"] < r["wanted"]],
            "false_support": [r["id"] for r in rows if r["answered"] and not r["wanted"]],
            "latency_us": {"samples": len(times), "p50": percentile(times, 50), "p95": percentile(times, 95)},
        }
    return out


def _research_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    real, none = [r for r in rows if r["wanted"]], [r for r in rows if not r["wanted"]]
    return {
        "questions": len(rows),
        "recall_per_mille": per_mille(sum(r["hit"] for r in real), sum(r["wanted"] for r in real)),
        "mean_reciprocal_rank_per_mille": sum(r["reciprocal"] for r in real) // len(real) if real else None,
        "wrongly_abstained": sum(not r["answered"] for r in real),
        "to_refuse": len(none),
        "false_support": sum(r["answered"] for r in none),
        "conflicts_shown": sum(r["conflict"] and r["conflict_expected"] for r in rows),
        "conflicts_expected": sum(r["conflict_expected"] for r in rows),
        "conflicts_invented": sum(r["conflict"] and not r["conflict_expected"] for r in rows),
        "context_bytes_median": percentile([r["bytes"] for r in rows], 50),
    }
