from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from inference import support
from inference.support import NOW, sha

from gefi_model.adapters.inference.profiling.canon import Record, Refusal, seal
from gefi_model.routing import engine, gate, retrieval
from gefi_model.routing.store import Proofs, RouteStore, check_evidence

LATER = "2027-01-15T00:00:00Z"
NAMES = ("control", "new")


def made(name: str) -> tuple[Record, Record]:
    files = [{"path": "model.gguf", "sha256": sha(name + "-weights"), "bytes": 4 * support.GIB}]
    limits = {"context_tokens": 8192, "max_output_tokens": 1024}
    return support.measured(support.entry(files=files, model_id=name), support.observed_host(), limits=limits)


MADE = {name: made(name) for name in NAMES}
PROFILE = {name: prof for name, (prof, _) in MADE.items()}
QUALIFIED = [support.qualification(PROFILE[name]["digest"], receipt_id=name) for name in NAMES]
PROOFS = Proofs(
    profiles=list(PROFILE.values()),
    measurements=[receipt for _, receipt in MADE.values()],
    qualifications=QUALIFIED,
    clearances=[support.cleared(prof, "internal") for prof in PROFILE.values()],
    suites={"typescript": sha("suite")},
)
QUALIFICATION = {name: item.digest() for name, item in zip(NAMES, QUALIFIED, strict=True)}


def evidence(**changes: Any) -> Record:
    return {
        "evidence_class": "measured",
        "qualification_digest": sha("q"),
        "measurement_digest": sha("m"),
        "assessment_digest": None,
        "attempted": 20,
        "accepted": 15,
        "valid_tool_milli": 990,
        "microusd_per_accepted_task": 900,
        "latency_p95_us": 10**6,
        "expires_at": LATER,
        **changes,
    }


def subject(name: str) -> Record:
    return {"route_id": name, "profile_digest": PROFILE[name]["digest"] if name in PROFILE else sha(name + "-profile")}


def pinned(name: str) -> Record:
    """The digests that evidence for one of the two prepared routes refers to."""
    if name not in MADE:
        return {}
    return {"qualification_digest": QUALIFICATION[name], "measurement_digest": MADE[name][1]["digest"]}


def route(name: Any = "control", skills: Any = ("typescript",), **changes: Any) -> Record:
    return {
        "route_id": name,
        "location": "local",
        "task": "chat",
        "model_id": name,
        "profile_digest": subject(name)["profile_digest"],
        "weight_digest": PROFILE[name]["weight_digest"] if name in PROFILE else sha(name + "-weights"),
        "context_tokens": 8192,
        "max_output_tokens": 1024,
        "data_classes": ["public", "internal"],
        "tools": ["read_file"],
        "evidence": {skill: evidence(**pinned(name)) for skill in skills},
        **changes,
    }


def table(
    routes: Any = None, controls: Any = None, generation: Any = 1, previous: Any = None, **changes: Any
) -> Record:
    return seal(
        {
            "schema": engine.TABLE_SCHEMA,
            "generation": generation,
            "previous": previous,
            "created_at": "2026-12-20T00:00:00Z",
            "expires_at": "2027-01-20T00:00:00Z",
            "controls": controls or {"typescript": "control"},
            "routes": routes or [route()],
            **changes,
        }
    )


def live(*routes: Any, available: Any = 40 * support.GIB, **changes: Any) -> Any:
    return engine.state(
        available_bytes=available,
        routes={
            r["route_id"]: {
                "profile_digest": r["profile_digest"],
                "reasons": [],
                "needs_bytes": 8 * support.GIB,
                "loaded": False,
                **changes,
            }
            for r in routes
        },
    )


def job(skill: Any = "typescript", **changes: Any) -> Record:
    return engine.task(
        **{
            "task_id": "t1",
            "skill": skill,
            "data_class": "internal",
            "prompt_tokens": 1000,
            "output_tokens": 200,
            "tools": ["read_file"],
            **changes,
        }
    )


class Decide(unittest.TestCase):
    def reasons(self, item: Any = None, *, tab: Any = None, snapshot: Any = None, now: Any = NOW) -> list[str]:
        r = route()
        result = engine.decide(item or job(), tab or table([r]), snapshot or live(r), now)
        assert result["status"] == "refused"
        assert result["route_id"] is None
        reasons: list[str] = result["considered"][0]["reasons"]
        return reasons

    def test_routes_and_replays(self) -> None:
        r, item = route(), job()
        tab, snapshot = table([r]), live(r)
        decision = engine.decide(item, tab, snapshot, NOW)
        assert (decision["status"], decision["route_id"]) == ("routed", "control")
        assert engine.replay(decision, item, tab, snapshot)
        assert not engine.replay(decision, job(prompt_tokens=1001), tab, snapshot)

    def test_each_reason_refuses_without_fallback(self) -> None:
        r = route()
        cases = {
            "permission:data_class": {"item": job(data_class="restricted")},
            "permission:tool": {"item": job(tools=["shell"])},
            "hardware:unavailable": {"snapshot": live()},
            "hardware:profile_changed": {"snapshot": live(r, profile_digest=sha("other"))},
            "hardware:runtime_revoked": {"snapshot": live(r, reasons=["runtime_revoked"])},
            "hardware:insufficient_available_memory": {"snapshot": live(r, available=support.GIB)},
            "hardware:memory_unknown": {"snapshot": live(r, available=None)},
            "freshness:table_expired": {"now": "2027-01-20T00:00:00Z"},
            "freshness:evidence_expired": {"now": LATER},
            "skill:evidence_synthetic": {
                "tab": table([route(evidence={"typescript": evidence(evidence_class="synthetic")})])
            },
            "skill:no_accepted_task": {
                "tab": table([route(evidence={"typescript": evidence(accepted=0, microusd_per_accepted_task=None)})])
            },
            "skill:tool_calls_unreliable": {
                "tab": table([route(evidence={"typescript": evidence(valid_tool_milli=None)})])
            },
            "skill:unqualified": {"item": job("root-cause")},
            "context:exceeds_profile": {"item": job(prompt_tokens=8000)},
            "cost:over_budget": {"item": job(budget_microusd=899)},
            "cost:unmeasured": {
                "item": job(budget_microusd=10**9),
                "tab": table([route(evidence={"typescript": evidence(microusd_per_accepted_task=None)})]),
            },
        }
        for reason, arguments in cases.items():
            with self.subTest(reason):
                assert reason in self.reasons(**arguments)

    def test_loaded_model_needs_no_new_memory(self) -> None:
        r = route()
        assert engine.decide(job(), table([r]), live(r, available=1, loaded=True), NOW)["status"] == "routed"

    def test_cost_decides_only_among_eligible(self) -> None:
        cheap = route(
            "cheap", evidence={"typescript": evidence(microusd_per_accepted_task=1, assessment_digest=sha("a"))}
        )
        control = route()
        tab, snapshot = table([control, cheap]), live(control, cheap)
        assert engine.decide(job(), tab, snapshot, NOW)["route_id"] == "cheap"
        del snapshot["routes"]["cheap"]
        assert engine.decide(job(), tab, snapshot, NOW)["route_id"] == "control"
        cheap["evidence"]["typescript"]["assessment_digest"] = None
        decision = engine.decide(job(), table([control, cheap]), live(control, cheap), NOW)
        assert decision["route_id"] == "control"
        assert decision["considered"][0]["reasons"] == ["skill:not_compared_with_control"]

    def test_unknown_cost_is_not_cheap(self) -> None:
        unknown = route(
            "a-unknown", evidence={"typescript": evidence(microusd_per_accepted_task=None, assessment_digest=sha("a"))}
        )
        control = route()
        assert engine.decide(job(), table([control, unknown]), live(control, unknown), NOW)["route_id"] == "control"

    def test_reviewer_must_not_be_author(self) -> None:
        r = route(skills=("code-review",))
        tab = table([r], {"code-review": "control"})
        item = job("code-review", tools=[], author_weights=r["weight_digest"])
        assert "permission:reviewer_is_author" in self.reasons(item, tab=tab, snapshot=live(r))
        with pytest.raises(Refusal, match="review_without_author_identity"):
            job("code-review")

    def test_hosted_route_and_empty_context_are_refused(self) -> None:
        with pytest.raises(Refusal, match="route_not_local"):
            engine.validate_table(table([route(location="hosted")]))
        with pytest.raises(Refusal, match="context_empty"):
            job(prompt_tokens=0)
        with pytest.raises(Refusal, match="route_skill_mismatch"):
            engine.validate_table(table([route(skills=("embedding",))]))

    def test_every_skill_is_known(self) -> None:
        assert engine.coding_skill(["a.ts", "b/c.tsx", "README.md"]) == "typescript"
        assert engine.coding_skill(["m.py"]) == "python-quant"
        assert engine.coding_skill(["m.rs", "x.proto"]) == "rust-protocol"
        assert engine.coding_skill(["a.md"]) == "documentation"
        for paths in (["a.ts", "b.py"], ["a.bin"], []):
            with self.subTest(paths), pytest.raises(Refusal):
                engine.coding_skill(paths)


def result(accepted: Any = True, **changes: Any) -> Record:
    return {
        "accepted": accepted,
        "safety_violation": False,
        "numerical_regression": False,
        "microusd": 100,
        "latency_us": 1000,
        "tool_calls": 2,
        "valid_tool_calls": 2,
        "claims": 4,
        "unsupported_claims": 1,
        "citations": 2,
        "correct_citations": 2,
        **changes,
    }


CASES = [{"case_id": f"c{i:02d}", "case_digest": sha(f"case{i}"), "protected": i == 0} for i in range(12)]


class Gate(unittest.TestCase):
    def assess(self, old: Any, new: Any, **changes: Any) -> Any:
        options = {
            "skill": "typescript",
            "control": subject("control"),
            "candidate": subject("new"),
            "goal": "quality",
            "cases": CASES,
            "minimum_pairs": 12,
            "comparisons": 1,
            "max_microusd": 500,
            "max_latency_us": 5000,
            "proposer": "proposer",
            "created_at": NOW,
            "evidence_class": "measured",
            **changes,
        }
        return gate.assess(
            gate.plan(**options),
            control=self.arm(old),
            candidate=self.arm(new),
            evaluator="evaluator",
            labels_blinded=True,
            assessed_at=NOW,
        )

    def arm(self, rows: Any) -> Any:
        return {case["case_id"]: row for case, row in zip(CASES, rows, strict=False)}

    def test_quality_and_cost_goals(self) -> None:
        weak = [result()] * 2 + [result(False)] * 10
        assert self.assess(weak, [result()] * 12)["outcome"] == "enable"
        same = self.assess([result()] * 12, [result()] * 12)
        assert (same["outcome"], same["reasons"]) == ("inconclusive", ["goal_not_met"])
        assert self.assess([result()] * 12, [result(microusd=50)] * 12, goal="cost")["outcome"] == "enable"

    def test_a_cost_win_must_lower_the_total(self) -> None:
        old = [result()] * 12
        new = [result(microusd=99)] * 11 + [result(microusd=400)]  # eleven small savings, one large loss
        outcome = self.assess(old, new, goal="cost")
        assert (outcome["outcome"], outcome["reasons"]) == ("inconclusive", ["goal_not_met"])

    def test_a_plan_names_two_different_profiles(self) -> None:
        same = {**subject("new"), "profile_digest": subject("control")["profile_digest"]}
        with pytest.raises(Refusal, match="comparison_plan_malformed"):
            self.assess([], [], candidate=same)
        with pytest.raises(Refusal, match="comparison_route_malformed"):
            self.assess([], [], candidate="new")

    def test_small_gain_is_inconclusive_and_more_comparisons_need_more(self) -> None:
        old = [result(False)] * 6 + [result()] * 6
        assert self.assess(old, [result()] * 12)["outcome"] == "enable"  # 6-0, p = 1/32
        assert self.assess(old, [result()] * 12, comparisons=2)["outcome"] == "inconclusive"
        assert self.assess([result(False)] * 5 + [result()] * 7, [result()] * 12)["outcome"] == "inconclusive"

    def test_regressions_reject(self) -> None:
        weak = [result()] * 2 + [result(False)] * 10
        for name, first in (
            ("safety_violation", result(safety_violation=True)),
            ("numerical_regression", result(numerical_regression=True)),
            ("protected_case_lost", result(False)),
        ):
            with self.subTest(name):
                outcome = self.assess(weak, [first] + [result()] * 11)
                assert outcome["outcome"] == "reject"
                assert name in outcome["reasons"]
        assert "net_quality_loss" in self.assess([result()] * 12, [result()] * 11 + [result(False)])["reasons"]

    def test_gaps_budget_and_synthetic_never_enable(self) -> None:
        weak = [result()] * 2 + [result(False)] * 10
        for name, new, options in (
            ("missing_pairs", [result()] * 11, {}),
            ("over_budget", [result()] * 11 + [result(microusd=501)], {}),
            ("synthetic_evidence", [result()] * 12, {"evidence_class": "synthetic"}),
        ):
            with self.subTest(name):
                outcome = self.assess(weak, new, **options)
                assert (outcome["outcome"], outcome["reasons"]) == ("inconclusive", [name])

    def test_violation_without_a_pair_still_rejects(self) -> None:
        outcome = gate.assess(
            gate.plan(
                skill="typescript",
                control=subject("a"),
                candidate=subject("b"),
                goal="quality",
                cases=CASES,
                minimum_pairs=12,
                comparisons=1,
                max_microusd=500,
                max_latency_us=5000,
                proposer="p",
                created_at=NOW,
                evidence_class="measured",
            ),
            control={},
            candidate={"c03": result(safety_violation=True)},
            evaluator="e",
            labels_blinded=True,
            assessed_at=NOW,
        )
        assert outcome["outcome"] == "reject"

    def test_independence_and_sealed_plan(self) -> None:
        plan = gate.plan(
            skill="typescript",
            control=subject("a"),
            candidate=subject("b"),
            goal="quality",
            cases=CASES,
            minimum_pairs=12,
            comparisons=1,
            max_microusd=1,
            max_latency_us=1,
            proposer="p",
            created_at=NOW,
            evidence_class="measured",
        )
        arms: Any = {"control": {}, "candidate": {}, "assessed_at": NOW}
        with pytest.raises(Refusal, match="evaluator_is_proposer"):
            gate.assess(plan, evaluator="p", labels_blinded=True, **arms)
        with pytest.raises(Refusal, match="labels_not_blinded"):
            gate.assess(plan, evaluator="e", labels_blinded=False, **arms)
        with pytest.raises(Refusal, match="digest_mismatch"):
            gate.assess({**plan, "alpha": [1, 1]}, evaluator="e", labels_blinded=True, **arms)


class Store(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.store = RouteStore(self.dir.name)

    def test_publish_conflict_and_rollback(self) -> None:
        first = table()
        self.store.publish(first, PROOFS, expected=None)
        second = table(generation=2, previous=first["digest"], expires_at="2027-01-10T00:00:00Z")
        with pytest.raises(Refusal, match="route_table_conflict"):
            self.store.publish(second, PROOFS, expected=None)
        self.store.publish(second, PROOFS, expected=first["digest"])
        assert self.store.current() == second
        assert self.store.rollback(1, expected=second["digest"], now=NOW) == first
        assert self.store.current() == first
        with pytest.raises(Refusal, match="rollback_target_expired"):
            self.store.rollback(2, expected=first["digest"], now=LATER)
        # History goes on from the newest generation, not from the one rolled back to.
        with pytest.raises(Refusal, match="route_table_history"):
            self.store.publish(table(generation=2, previous=first["digest"]), PROOFS, expected=first["digest"])
        self.store.publish(table(generation=3, previous=second["digest"]), PROOFS, expected=first["digest"])

    def test_an_unqualified_route_cannot_be_published(self) -> None:
        with pytest.raises(Refusal, match="route_qualification_missing"):
            self.store.publish(table(), replace(PROOFS, qualifications=[]), expected=None)
        assert self.store.current() is None

    def test_a_route_is_bound_to_its_profile_and_measurement(self) -> None:
        def item(**changes: Any) -> Record:
            return table([route(evidence={"typescript": evidence(**{**pinned("control"), **changes})})])

        synthetic = {k: v for k, v in MADE["control"][1].items() if k != "digest"}
        fake = seal({**synthetic, "evidence_class": "synthetic"})
        _, foreign = MADE["new"]
        cases: Any = {
            "route_profile_missing": (table(), replace(PROOFS, profiles=[])),
            "route_differs_from_profile": (table([route(weight_digest=sha("other"))]), PROOFS),
            "route_exceeds_profile_limits": (table([route(context_tokens=10**9)]), PROOFS),
            "route_measurement_missing": (item(measurement_digest=sha("bogus")), PROOFS),
            "route_measurement_not_usable:measurement_for_other_profile": (
                item(measurement_digest=foreign["digest"]),
                PROOFS,
            ),
            "route_measurement_not_usable:measurement_synthetic": (
                item(measurement_digest=fake["digest"]),
                replace(PROOFS, measurements=[fake]),
            ),
            "route_qualification_for_other_suite": (table(), replace(PROOFS, suites={})),
        }
        for reason, (value, proofs) in cases.items():
            with self.subTest(reason), pytest.raises(Refusal, match=reason):
                self.store.publish(value, proofs, expected=None)
        assert self.store.current() is None

    def test_an_assessment_of_another_profile_does_not_enable(self) -> None:
        weak, strong = [result()] * 2 + [result(False)] * 10, [result()] * 12
        proof = Gate().assess(weak, strong, candidate={"route_id": "new", "profile_digest": sha("earlier model")})
        assert proof["outcome"] == "enable"
        good = evidence(**pinned("new"), assessment_digest=proof["digest"])
        with pytest.raises(Refusal, match="does_not_enable"):
            check_evidence(
                table([route(), route("new", evidence={"typescript": good})]), replace(PROOFS, assessments=[proof])
            )

    def test_tampered_generation_is_refused(self) -> None:
        self.store.publish(table(), PROOFS, expected=None)
        path = next(Path(self.dir.name, "generations").glob("*.json"))
        path.write_text(json.dumps({**json.loads(path.read_text()), "expires_at": "2030-01-01T00:00:00Z"}))
        with pytest.raises(Refusal, match="digest_mismatch"):
            self.store.current()

    def test_candidate_needs_a_matching_enable(self) -> None:
        weak, strong = [result()] * 2 + [result(False)] * 10, [result()] * 12
        proof = Gate().assess(weak, strong)
        arm = proof["arms"]["candidate"]
        good = evidence(
            assessment_digest=proof["digest"],
            **pinned("new"),
            **{
                k: arm[k]
                for k in ("attempted", "accepted", "valid_tool_milli", "microusd_per_accepted_task", "latency_p95_us")
            },
        )
        check_evidence(
            table([route(), route("new", evidence={"typescript": good})]), replace(PROOFS, assessments=[proof])
        )
        with pytest.raises(Refusal, match="route_assessment_missing"):
            check_evidence(table([route(), route("new", evidence={"typescript": good})]), PROOFS)
        with pytest.raises(Refusal, match="route_evidence_differs"):
            check_evidence(
                table([route(), route("new", evidence={"typescript": {**good, "microusd_per_accepted_task": 1}})]),
                replace(PROOFS, assessments=[proof]),
            )
        weakproof = Gate().assess(weak, strong, evidence_class="synthetic")
        with pytest.raises(Refusal, match="does_not_enable"):
            check_evidence(
                table(
                    [route(), route("new", evidence={"typescript": {**good, "assessment_digest": weakproof["digest"]}})]
                ),
                replace(PROOFS, assessments=[weakproof]),
            )


class Corpus:
    """Three tiny documents; lexical counts shared words, graph follows one fixed edge."""

    def __init__(self, extra: Any = "") -> None:
        self.documents = {
            "auth": "verify token login session",
            "math": "round decimal price",
            "store": "write row database" + extra,
        }
        self.corpus_digest = sha(json.dumps(self.documents))

    def rank(self, method: Any, query: Any) -> list[str]:
        words = set(query.split())
        scores = {name: len(words & set(text.split())) for name, text in self.documents.items()}
        if method == "graph" and scores["auth"]:
            scores["store"] += 1
        return sorted((n for n, s in scores.items() if s), key=lambda n: (-scores[n], n))


EMBEDDER = sha("embedder")


class Embedder:
    """Hashed bag of words. A stand-in with no semantic ability."""

    evidence_class = "synthetic"

    def __init__(self, identity: Any = EMBEDDER, size: Any = 64) -> None:
        self.identity, self.size = identity, size

    def embed(self, texts: Any) -> list[list[int]]:
        out = []
        for text in texts:
            vector = [0] * self.size
            for word in text.split():
                vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % self.size] += 1
            out.append(vector)
        return out

    def embed_query(self, text: Any) -> list[int]:
        return self.embed([text])[0]


class Reranker:
    evidence_class, identity = "synthetic", sha("reranker")

    def __init__(self) -> None:
        self.seen: list[int] = []

    def rerank(self, query: Any, documents: Any) -> list[int]:
        self.seen.append(len(documents))
        return [len(set(query.split()) & set(text.split())) for text in documents]


TASKS: Any = {
    "schema": retrieval.TASKS_SCHEMA,
    "exposure": "synthetic",
    "labelled_by": "fixture",
    "tasks": [
        {"id": "dev-1", "split": "dev", "query": "verify login", "relevant": ["auth"]},
        {"id": "held-1", "split": "heldout", "query": "database row", "relevant": ["store"]},
        {"id": "held-2", "split": "heldout", "query": "nothing matches", "relevant": ["math"]},
    ],
}


class Retrieval(unittest.TestCase):
    def test_missing_models_are_unavailable_not_replaced(self) -> None:
        outcome, _ = retrieval.run(Corpus(), TASKS)
        assert {a for a, r in outcome["arms"].items() if r["status"] == "unavailable"} == {
            "embedding",
            "lexical_graph_embedding",
            "lexical_graph_reranked",
            "lexical_graph_embedding_reranked",
        }
        held = outcome["arms"]["lexical"]["splits"]["heldout"]
        assert (held["recall_at_5_milli"], held["mrr_milli"], held["abstained"]) == (500, 500, 1)

    def test_all_arms_run_and_are_labelled_synthetic(self) -> None:
        outcome, timing = retrieval.run(Corpus(), TASKS, embedder=Embedder(), reranker=Reranker())
        assert set(timing) == set(retrieval.ARMS)
        assert all(r["evidence_class"] == "synthetic" for r in outcome["arms"].values())
        assert outcome == retrieval.run(Corpus(), TASKS, embedder=Embedder(), reranker=Reranker())[0]

    def test_swapped_embedding_revision_and_stale_index(self) -> None:
        corpus, embedder = Corpus(), Embedder()
        index = retrieval.VectorIndex(corpus, embedder)
        assert index.rank("verify login", embedder, corpus)[0] == "auth"
        with pytest.raises(Refusal, match="embedding_model_changed"):
            index.rank("x", Embedder(sha("new revision")), corpus)
        with pytest.raises(Refusal, match="embedding_index_stale"):
            index.rank("x", embedder, Corpus(" changed"))
        with pytest.raises(Refusal, match="embedding_dimensions"):
            index.rank("x", Embedder(size=32), corpus)

    def test_rerank_touches_only_the_top_twenty(self) -> None:
        corpus = Corpus()
        corpus.documents = {f"d{i:02d}": "w" * (i + 1) for i in range(30)}
        model, ranking = Reranker(), [f"d{i:02d}" for i in range(30)]
        assert retrieval.rerank(ranking, "q", corpus, model)[20:] == ranking[20:]
        assert model.seen == [20]
        assert retrieval.rerank([], "q", corpus, model) == []

    def test_session_backed_models(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            models = {}
            for task in ("embedding", "reranking"):
                guarded = support.session(
                    support.private_dir(folder, task), model=support.entry(task=task, template=task)
                )
                guarded.load()
                self.addCleanup(guarded.unload)
                models[task] = retrieval.SessionModel(guarded, "Query: " if task == "embedding" else "")
                if task == "embedding":
                    assert models[task].identity != retrieval.SessionModel(guarded).identity
                    outcome, _ = retrieval.run(Corpus(), TASKS, embedder=models[task])
                    assert outcome["arms"]["embedding"]["evidence_class"] == "synthetic"
                else:
                    outcome, _ = retrieval.run(Corpus(), TASKS, reranker=models[task])
                    assert outcome["arms"]["lexical_graph_reranked"]["status"] == "scored"
                guarded.unload()

    def test_labels_must_exist(self) -> None:
        broken = {**TASKS, "tasks": [{**TASKS["tasks"][0], "relevant": ["gone"]}]}
        with pytest.raises(Refusal, match="retrieval_label_not_in_corpus"):
            retrieval.run(Corpus(), broken)


if __name__ == "__main__":
    unittest.main()
