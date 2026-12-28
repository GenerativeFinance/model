"""Measure `ask` and symbol location on labelled questions. A measurement is evidence, never a qualification."""

from __future__ import annotations

import hashlib
import json
import math
import time
from pathlib import Path
from typing import Any

from gefi_model.adapters.repo.query import Index
from gefi_model.adapters.repo.questions import Desk
from gefi_model.errors import GefiModelError
from gefi_model.retrieval.answer import ask, check
from gefi_model.retrieval.rerank import Ranker, Reranking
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


def _paths(facet: str, items: list[dict[str, Any]]) -> set[str]:
    """Every place an answer names, whichever key holds it."""
    out: set[str] = set()
    for item in items:
        if facet != "deployment":  # there `path` is the subject and not the host
            out |= {str(item[k]) for k in ("path", "file") if item.get(k)}
        out |= {str(item["declared_in"])} if item.get("declared_in") else set()
        out |= set(item.get("pages", ()))
    return out


def engineering(index: Index, document: dict[str, Any]) -> dict[str, Any]:
    """The fixed questions of `Desk`, one row per question. A refusal is right only with the expected reason.

    `empty` marks a question whose honest answer is that nothing was found, so an invented link counts as an error.
    """
    if document["commit"] != index.commit:
        raise GefiModelError("index_stale", f"questions are for {document['commit']}")
    desk, rows = Desk(index), []
    for item in document["questions"]:
        began = time.perf_counter_ns()
        found = desk.ask(item["question"])
        micros = (time.perf_counter_ns() - began) // 1000
        want, facet = item["expect"], item["facet"]
        answer = found.get("answers", {}).get(facet, {"items": []})["items"]
        paths = _paths(str(facet), answer)
        commits = {str(i.get("commit") or "") for i in answer}
        missing = sorted(set(want.get("all", ())) - paths)
        missing += [c for c in want.get("commits", ()) if not any(have.startswith(c) for have in commits)]
        wrong = sorted(set(want.get("none", ())) & paths)
        if "abstain" in want:
            right = found["status"] == "abstained" and found["reason"] == want["abstain"]
        elif want.get("empty"):
            right = found["status"] == "no_evidence"
        else:
            right = found["status"] == "ok" and found["facets"] == [facet] and not missing and not wrong
        rows.append(
            {
                "id": item["id"], "facet": facet, "kind": "abstain" if "abstain" in want else
                "empty" if want.get("empty") else "answer", "correct": right, "status": found["status"],
                "reason": found.get("reason"), "missing": missing, "wrong": wrong, "us": micros,
            }
        )  # fmt: skip
    times, kinds = [r["us"] for r in rows], {}
    for kind in ("answer", "empty", "abstain"):
        part = [r for r in rows if r["kind"] == kind]
        kinds[kind] = {"questions": len(part), "correct": sum(r["correct"] for r in part)}
    asked = [r for r in rows if r["kind"] != "answer"]
    return {
        "commit": index.commit,
        "labels": document["labels"],
        "kinds": kinds,
        "wrong_link": sum(bool(r["wrong"]) or (r["kind"] == "empty" and r["status"] == "ok") for r in rows),
        "answered_without_ground": sum(r["status"] == "ok" for r in asked),
        "latency_us": {"p50": percentile(times, 50), "p95": percentile(times, 95), "samples": len(times)},
        "failed": [r for r in rows if not r["correct"]],
    }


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


DEPTHS = (1, 2, 4)


def compare(index: Index, document: dict[str, Any], ranker: Ranker, limit: int = 5) -> dict[str, Any]:
    """The same questions with words alone, with symbols, with the graph (the default), and reranked at three depths.

    `cold` is a new reader for each question; the file cache of the system is not emptied. `warm` asks again at once.
    Tokens are an estimate of four bytes each. SQL statements are ours, without those that the text search runs inside.
    `first 4k places` returns four times as many. No ranker that sees 4k candidates can find much more than that.
    """
    if document["commit"] != index.commit:
        raise GefiModelError("index_stale", f"questions are for {document['commit']}")
    arms: dict[str, tuple[dict[str, bool], int]] = {name: (options, 0) for name, options in ARMS.items()}
    arms["first 4k places"] = (ARMS["text+symbols+graph"], 0)
    arms |= {f"reranked at {n}k": (ARMS["text+symbols+graph"], n) for n in DEPTHS}
    out: dict[str, Any] = {}
    for arm, (options, depth) in arms.items():
        rows, cold, warm, statements = [], [], [], []
        ranking = dict.fromkeys(("used", "fallback", "nothing_to_rank"), 0)
        size = 4 * limit if arm.startswith("first") else limit
        for item in document["tasks"] if "tasks" in document else document["questions"]:
            question = item.get("query") or item["question"]
            fresh = Index(index.git, index.db, index.repo)
            seen: list[str] = []
            index.db.set_trace_callback(seen.append)
            try:
                began = time.perf_counter_ns()
                retriever = Retriever(fresh, Reranking(ranker, depth) if depth else None)
                found = retriever.find(question, size, **options)
                cold.append((time.perf_counter_ns() - began) // 1000)
                statements.append(sum(not s.startswith("--") for s in seen))
                began = time.perf_counter_ns()
                retriever.find(question, size, **options)
                warm.append((time.perf_counter_ns() - began) // 1000)
            finally:
                index.db.set_trace_callback(None)
            if found.ranking:
                ranking[found.ranking["status"]] += 1
            if "relevant" in item:
                wanted, any_of = set(item["relevant"]), False
                got = [_uid(fresh, s.path, s.start, s.end, s.name) for s in found.spans]
            else:
                wanted, any_of = set(item["expect"].get("cite_any", ())), True
                got = [s.path for s in found.spans]
            hits = len(wanted & set(got))
            first = next((n for n, g in enumerate(got, 1) if g in wanted), None)
            rows.append(
                {
                    "id": item["id"], "answerable": bool(wanted), "refused": found.status != "ok",
                    "recall": hits * 1000 // len(wanted) if wanted and not any_of else 1000 * bool(hits),
                    "reciprocal": 1000 // first if first else 0,
                    "cited": len(got), "right": sum(g in wanted for g in got),
                    "bytes": sum(len(fresh.lines(s.path, s.start, s.end)) for s in found.spans),
                }
            )  # fmt: skip
        real, none = [r for r in rows if r["answerable"]], [r for r in rows if not r["answerable"]]
        out[arm] = {
            "recall_per_mille": sum(r["recall"] for r in real) // len(real) if real else None,
            "mean_reciprocal_rank_per_mille": sum(r["reciprocal"] for r in real) // len(real) if real else None,
            "citation_precision_per_mille": per_mille(sum(r["right"] for r in real), sum(r["cited"] for r in real)),
            "missed": [r["id"] for r in real if not r["right"]],
            "wrongly_refused": sum(r["refused"] for r in real),
            "to_refuse": len(none), "answered_without_support": sum(not r["refused"] for r in none),
            "context_tokens_estimated_p50": percentile([r["bytes"] for r in real], 50) // 4,
            "sql_statements": {"p50": percentile(statements, 50), "most": max(statements, default=0)},
            "latency_us": {
                "cold": {"p50": percentile(cold, 50), "p95": percentile(cold, 95)},
                "warm": {"p50": percentile(warm, 50), "p95": percentile(warm, 95)}, "samples": len(rows),
            },
            **({"ranker": ranking} if depth else {}),
        }  # fmt: skip
    return {"limit": limit, "ranker": type(ranker).__name__, "arms": out}


def run(index: Index, file: Path, ranker: Ranker | None = None) -> dict[str, Any]:
    """With `ranker`, the methods are compared. Without it, the default is scored."""
    raw = file.read_bytes()
    document = json.loads(raw)
    if ranker is not None:
        result = compare(index, document, ranker)
    elif document.get("schema") == "gefi.model.engineering-questions.draft":
        result = engineering(index, document)
    else:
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
        **{k: v for k, v in result.items() if k not in ("commit", "labels")},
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
            quotes = [(s["citation"]["source_id"], s["citation"]["section"], s) for s in brief["source_statements"]]
            cited = [q for q in quotes if q[2]["found_by"] == "text"]  # a related source is shown for its relation
            rows.append(
                {
                    "cited": len(cited), "cited_right": sum((a, b) in wanted for a, b, _ in cited),
                    "quote_wanted": "quote" in item and brief["status"] == "answered",
                    "quote_right": "quote" in item and any(
                        item["quote"] in line
                        for a, b, s in quotes if (a, b) in wanted
                        for line in (s["quote"], *(f["text"] for f in s.get("formulas", ())))
                    ),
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
            "wrong_line": [r["id"] for r in rows if r["quote_wanted"] and not r["quote_right"]],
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
        # Of the quoted statements that text search found, those from a section that is labelled relevant.
        "citation_precision_per_mille": per_mille(sum(r["cited_right"] for r in rows), sum(r["cited"] for r in rows)),
        "right_line": sum(r["quote_right"] for r in rows if r["quote_wanted"]),
        "right_line_expected": sum(r["quote_wanted"] for r in rows),
        "wrongly_abstained": sum(not r["answered"] for r in real),
        "to_refuse": len(none),
        "false_support": sum(r["answered"] for r in none),
        "conflicts_shown": sum(r["conflict"] and r["conflict_expected"] for r in rows),
        "conflicts_expected": sum(r["conflict_expected"] for r in rows),
        "conflicts_invented": sum(r["conflict"] and not r["conflict_expected"] for r in rows),
        "context_bytes_median": percentile([r["bytes"] for r in rows], 50),
    }
