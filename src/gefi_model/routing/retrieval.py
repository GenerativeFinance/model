"""Retrieval experiment: lexical and graph ranking against embeddings and top-20 reranking.

The corpus interface is owned by the repository session. Anything with `documents`, `corpus_digest` and
`rank(method, query)` for `lexical` and `graph` works; `GefiCorpus` adapts the pinned GeFi index. Arms differ in ranking
only: same tasks, same corpus, same cut-off. An arm whose model is not available is reported `unavailable` and never
replaced by a stand-in.
"""

from __future__ import annotations

import hashlib
import importlib
import math
import sys
import time
from array import array
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

from gefi_model.adapters.inference.profiling.canon import (
    HEX64,
    IDENT,
    Record,
    Refusal,
    digest,
    need_keys,
    need_str,
    percentile,
    seal,
    strict_loads,
)
from gefi_model.adapters.inference.session import InferenceSession
from gefi_model.ports import RetrievedSource
from gefi_model.routing.gate import sign_test

SCHEMA = "gefi.model.retrieval-experiment.v1"
TASKS_SCHEMA = "gefi.model.retrieval-tasks.v1"
BASELINE = "lexical_graph"
ARMS = (
    "lexical",
    "graph",
    BASELINE,
    "embedding",
    "lexical_graph_embedding",
    "lexical_graph_reranked",
    "lexical_graph_embedding_reranked",
)
CUTOFF, RERANK_DEPTH, RRF_K, MAX_CHARS = 5, 20, 60, 6000


def fuse(*rankings: Sequence[str]) -> list[str]:
    """Reciprocal rank fusion. Exact integers keep the order independent of floating point."""
    scores: dict[str, int] = {}
    for ranking in rankings:
        for position, item in enumerate(ranking, 1):
            scores[item] = scores.get(item, 0) + 10**12 // (RRF_K + position)
    return sorted(scores, key=lambda item: (-scores[item], item))


class Corpus(Protocol):
    """Documents by id. `rank` takes `lexical` or `graph` and may return fewer documents, or none."""

    documents: dict[str, str]
    corpus_digest: str

    def rank(self, method: str, query: str) -> list[str]: ...


class Embedder(Protocol):
    identity: str
    evidence_class: str

    def embed(self, texts: Sequence[str]) -> list[list[int]]: ...
    def embed_query(self, text: str) -> list[int]: ...


class Reranker(Protocol):
    identity: str
    evidence_class: str

    def rerank(self, query: str, documents: Sequence[str]) -> list[int]: ...


class VectorIndex:
    """Vectors for one corpus from one exact embedding model. Any other corpus or model is refused at query time."""

    def __init__(self, corpus: Corpus, embedder: Embedder, batch: int = 16) -> None:
        self.corpus_digest, self.model = corpus.corpus_digest, need_str(embedder.identity, "embedder_identity", HEX64)
        self.ids = sorted(corpus.documents)
        self.vectors: list[array[int]] = []  # 8 bytes for a number, a list of integers takes 36
        for start in range(0, len(self.ids), batch):
            rows = embedder.embed([corpus.documents[i][:MAX_CHARS] for i in self.ids[start : start + batch]])
            self.vectors += [array("q", row) for row in rows]
        self.norms = [math.sumprod(row, row) for row in self.vectors]
        if len({len(v) for v in self.vectors}) != 1 or len(self.vectors) != len(self.ids):
            raise Refusal("embedding_dimensions_inconsistent")

    def rank(self, query: str, embedder: Embedder, corpus: Corpus) -> list[str]:
        if embedder.identity != self.model:
            raise Refusal("embedding_model_changed")
        if corpus.corpus_digest != self.corpus_digest:
            raise Refusal("embedding_index_stale")
        vector = embedder.embed_query(query)
        if len(vector) != len(self.vectors[0]):
            raise Refusal("embedding_dimensions_inconsistent")

        keys = []
        for name, other, norm in zip(self.ids, self.vectors, self.norms, strict=True):
            dot = math.sumprod(vector, other)  # exact for integers
            # Compare signed squared cosines as integers; the query norm is the same for every document.
            keys.append((-(dot * abs(dot) * 10**6 // norm) if norm else 1, name))
        return [name for _, name in sorted(keys)]


class SessionModel:
    """Embedder or reranker backed by a guarded inference session.

    Some embedding models expect an instruction before queries but not before documents, so the prefix is part of the
    identity together with the approved profile.
    """

    def __init__(self, session: InferenceSession, query_prefix: str = "", data_class: str | None = None) -> None:
        self.session, self.query_prefix, self.data_class = session, query_prefix, data_class
        self.identity = digest(
            "gefi.model.retrieval-model.v1", {"profile": session.profile["digest"], "query_prefix": query_prefix}
        )
        self.evidence_class = "measured" if session.backend.measurement == "measured" else "synthetic"

    def embed(self, texts: Sequence[str]) -> list[list[int]]:
        return self.session.embed(texts, data_class=self.data_class)

    def embed_query(self, text: str) -> list[int]:
        return self.session.embed([self.query_prefix + text], data_class=self.data_class)[0]

    def rerank(self, query: str, documents: Sequence[str]) -> list[int]:
        return self.session.rerank(query, documents, data_class=self.data_class)

    def order(self, question: str, texts: Sequence[bytes]) -> list[int]:
        """Session 2's `Ranker`: every position once, best first. Equal scores keep the order that was given.

        A text that is too long for the model is refused and not cut, and so is one that is no UTF-8."""
        if not texts:
            return []
        try:
            scores = self.rerank(question, [text.decode() for text in texts])
        except UnicodeDecodeError:
            raise Refusal("batch_malformed") from None
        return sorted(range(len(texts)), key=lambda i: (-scores[i], i))


def rerank(ranking: list[str], query: str, corpus: Corpus, model: Reranker) -> list[str]:
    head = ranking[:RERANK_DEPTH]
    if not head:
        return []
    scores = model.rerank(query, [corpus.documents[item][:MAX_CHARS] for item in head])
    order = sorted(range(len(head)), key=lambda i: (-scores[i], i))
    return [head[i] for i in order] + ranking[RERANK_DEPTH:]


def rank(
    arm: str,
    query: str,
    corpus: Corpus,
    index: VectorIndex | None = None,
    embedder: Embedder | None = None,
    reranker: Reranker | None = None,
) -> list[str]:
    if arm in ("lexical", "graph"):
        return corpus.rank(arm, query)
    dense = []
    if "embedding" in arm:
        if index is None or embedder is None:
            raise Refusal("embedding_model_unavailable")
        dense = [index.rank(query, embedder, corpus)]
        if arm == "embedding":
            return dense[0]
    fused = fuse(corpus.rank("lexical", query), corpus.rank("graph", query), *dense)
    if not arm.endswith("reranked"):
        return fused
    if reranker is None:
        raise Refusal("reranking_model_unavailable")
    return rerank(fused, query, corpus, reranker)


def rerank_sources(query: str, sources: tuple[RetrievedSource, ...], model: Reranker) -> tuple[RetrievedSource, ...]:
    """Reorder the first results of a `RepositoryIndex` or `KnowledgeStore` search. Citations stay as they were."""
    head = sources[:RERANK_DEPTH]
    if not head:
        return ()
    scores = model.rerank(query, [item.content.decode("utf-8", "replace")[:MAX_CHARS] for item in head])
    order = sorted(range(len(head)), key=lambda i: (-scores[i], i))
    return tuple(head[i] for i in order) + sources[RERANK_DEPTH:]


def validate_tasks(raw: Record) -> Record:
    need_keys(raw, "retrieval_tasks", ("schema", "exposure", "labelled_by", "tasks"))
    if raw["schema"] != TASKS_SCHEMA or raw["exposure"] not in ("sealed", "published", "synthetic") or not raw["tasks"]:
        raise Refusal("retrieval_tasks_malformed")
    seen = set()
    for item in raw["tasks"]:
        need_keys(item, "retrieval_task", ("id", "split", "query", "relevant"))
        need_str(item["id"], "retrieval_task_id", IDENT)
        if (
            item["id"] in seen
            or not item["relevant"]
            or item["split"] not in ("dev", "heldout")
            or not item["query"].strip()
        ):
            raise Refusal("retrieval_task_malformed")
        seen.add(item["id"])
    return raw


def _score(ranking: list[str], relevant: set[str]) -> Record:
    first = next((position for position, item in enumerate(ranking, 1) if item in relevant), None)
    return {
        "recall_milli": len(set(ranking[:CUTOFF]) & relevant) * 1000 // len(relevant),
        "reciprocal_rank_milli": 1000 // first if first else 0,
        "first_relevant": first,
        "abstained": not ranking,
    }


def _mean(values: Sequence[int]) -> int | None:
    return sum(values) // len(values) if values else None


def run(
    corpus: Corpus,
    tasks: Record,
    *,
    embedder: Embedder | None = None,
    reranker: Reranker | None = None,
    unavailable_reason: str = "no_qualified_model",
) -> tuple[Record, Record]:
    """Return (sealed result, timing). Timing is measured on this machine and so stays outside the digest."""
    validate_tasks(tasks)
    for item in tasks["tasks"]:
        if set(item["relevant"]) - set(corpus.documents):
            raise Refusal(f"retrieval_label_not_in_corpus:{item['id']}")
    index = VectorIndex(corpus, embedder) if embedder else None
    arms: dict[str, Record] = {}
    timing: Record = {}
    for arm in ARMS:
        needs = [
            name
            for name, absent in (("embedding", embedder is None), ("rerank", reranker is None))
            if name in arm and absent
        ]
        if needs:
            arms[arm] = {"status": "unavailable", "reason": unavailable_reason, "missing": needs}
            continue
        rows: dict[str, Record] = {}
        times: list[int] = []
        for item in tasks["tasks"]:
            started = time.perf_counter_ns()
            ranking = rank(arm, item["query"], corpus, index, embedder, reranker)
            times.append((time.perf_counter_ns() - started) // 1000)
            rows[item["id"]] = _score(ranking, set(item["relevant"]))
        models = [embedder.evidence_class] if embedder and "embedding" in arm else []
        models += [reranker.evidence_class] if reranker and "rerank" in arm else []
        arms[arm] = {
            "status": "scored",
            "evidence_class": "synthetic" if "synthetic" in models or tasks["exposure"] == "synthetic" else "measured",
            "tasks": rows,
            "splits": {split: _split(rows, tasks, split) for split in ("dev", "heldout")},
        }
        timing[arm] = {"p50_us": percentile(times, 500), "p95_us": percentile(times, 950)}
    base = arms[BASELINE]["tasks"]
    for arm, result in arms.items():
        if arm != BASELINE and result["status"] == "scored":
            held = [t["id"] for t in tasks["tasks"] if t["split"] == "heldout"]
            deltas = [result["tasks"][i]["reciprocal_rank_milli"] - base[i]["reciprocal_rank_milli"] for i in held]
            better, worse = sum(d > 0 for d in deltas), sum(d < 0 for d in deltas)
            p = sign_test(better, worse)
            result["against_baseline"] = {
                "better": better,
                "worse": worse,
                "tied": len(held) - better - worse,
                "p": [p.numerator, p.denominator],
            }
    return seal(
        {
            "schema": SCHEMA,
            "corpus_digest": corpus.corpus_digest,
            "documents": len(corpus.documents),
            "tasks_digest": digest(TASKS_SCHEMA, tasks),
            "exposure": tasks["exposure"],
            "labelled_by": tasks["labelled_by"],
            "parameters": {"cutoff": CUTOFF, "rerank_depth": RERANK_DEPTH, "rrf_k": RRF_K, "baseline": BASELINE},
            "models": {"embedding": embedder and embedder.identity, "reranking": reranker and reranker.identity},
            "arms": arms,
        }
    ), timing


def _split(rows: Any, tasks: Record, split: str) -> Record:
    chosen = [rows[t["id"]] for t in tasks["tasks"] if t["split"] == split]
    return {
        "tasks": len(chosen),
        "recall_at_5_milli": _mean([r["recall_milli"] for r in chosen]),
        "mrr_milli": _mean([r["reciprocal_rank_milli"] for r in chosen]),
        "abstained": sum(r["abstained"] for r in chosen),
    }


class GefiCorpus:
    """Read-only adapter over the GeFi `repo_index` package in a local checkout.

    The index code runs from the checkout's working tree, so its revision is part of the corpus identity.
    """

    def __init__(self, checkout: str | Path, commit: str, include: Sequence[str]) -> None:
        sys.path.insert(0, str(Path(checkout) / "platform" / "ci"))
        try:
            index: Any = importlib.import_module("intelligence.repo_index.retrieval")
            source: Any = importlib.import_module("intelligence.repo_index.source")
        except ImportError as error:
            raise Refusal("gefi_index_unavailable") from error
        finally:
            sys.path.pop(0)
        self.inner = index.Corpus(str(checkout), commit, tuple(include))
        paths = sorted({unit["locator"]["path"] for unit in self.inner.units.values()})
        blobs = source.GitTree(str(checkout), commit, tuple(include)).read_many(paths)
        files = {name: raw.decode("utf-8").replace("\r\n", "\n").split("\n") for name, raw in blobs.items()}
        self.documents: dict[str, str] = {}
        for name, unit in self.inner.units.items():
            place = unit["locator"]
            body = "\n".join(files[place["path"]][place["startLine"] - 1 : place["endLine"]])
            self.documents[name] = f"{place['path']} {unit['qualname']}\n{body}"
        self.corpus_digest = digest(
            "gefi.model.retrieval-corpus.v1",
            {
                "commit": commit,
                "include": list(include),
                "index": self.inner.index["digest"],
                "code": hashlib.sha256(Path(index.__file__).read_bytes()).hexdigest(),
            },
        )

    def rank(self, method: str, query: str) -> list[str]:
        return [name for name, _ in self.inner.rank(method, query)]


def gefi_tasks(checkout: str | Path, name: str) -> tuple[Record, GefiCorpus]:
    """GeFi's own task file. Tasks and labels are published, so this is a baseline and never a held-out result."""
    try:
        source = strict_loads((Path(checkout) / name).read_bytes())
    except OSError as error:
        raise Refusal("retrieval_task_file_unreadable") from error
    tasks = [{key: item[key] for key in ("id", "split", "query", "relevant")} for item in source["tasks"]]
    body = {"schema": TASKS_SCHEMA, "exposure": "published", "labelled_by": "gefi-repo-index", "tasks": tasks}
    return body, GefiCorpus(checkout, source["commit"], source["include"])
