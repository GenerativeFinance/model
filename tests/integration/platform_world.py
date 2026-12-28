"""One synthetic specialist, GF-M38 in name only, with the real component of each session behind every step.

Sessions E (catalogue, rights, dated views), A (routing), F (science, marketplace, trace) are always real code. The
calculation is a small double, or session D's independent reference with GF-M31 and GF-M32 when that is in the tree.
Every company, amount, right and receipt is invented. integration: mock
"""

from __future__ import annotations

import dataclasses
import hashlib
import importlib
import importlib.util
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from knowledge.test_catalogue import cells, export, profile
from knowledge.test_datasets import ALL, Desk, cell
from knowledge.test_datasets import ask as view_request
from knowledge_support import FAR, right, source

from gefi_model.canonical import digest
from gefi_model.contracts.common import EvidenceClass, Integration, Principal
from gefi_model.controller.peers import engine_receipt
from gefi_model.controller.trace import Finding, Scope, SpecialistTrace, trace
from gefi_model.errors import GefiModelError
from gefi_model.knowledge.catalogue import Engine, compile_catalogue
from gefi_model.knowledge.datasets import Access
from gefi_model.knowledge.offer import Offer
from gefi_model.routing import finance
from gefi_model.routing.finance_routers import RuleRouter

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "connectors/cloudflare/evaluation"), str(ROOT / "connectors/cloudflare/tests/F")]
market: Any = importlib.import_module("marketplace")
decisions: Any = importlib.import_module("decisions")
scientific: Any = importlib.import_module("scientific")

VENTURE = importlib.util.find_spec("gefi_model.evaluation") is not None and (
    importlib.util.find_spec("gefi_model.evaluation.venture") is not None
)
MODEL, VERSION, USE = "GF-M38", "runway-1.0.0", "credit_review"
NOW, SOON = "2026-01-20T00:00:00Z", "2026-02-01T00:00:00Z"
SOURCE_SHA = "0" * 40  # The trace of a test names no commit. `report` puts the real one in.
PRODUCT_SHA = "a81d26931d59006789e1157a0260df00c39da205"
QUESTION = "How long is our runway?"
SCOPE = Scope(
    query_id="query-7f3a", tenant="tenant-a", principal="analyst", purpose=USE,
    model_id=MODEL, model_version=VERSION, as_of=NOW,
)  # fmt: skip
Json = dict[str, Any]


class Double:
    """Opening cash minus the same payments each month. It stands for an engine and is none."""

    name, digest, integration = "double", digest("double-engine"), Integration.MOCK
    known: Json = {"projection": {"periods": [{"closingMinor": c} for c in ("240000", "80000", "-80000")]}}  # noqa: RUF012

    def __init__(self, skew: int = 0) -> None:
        self.skew, self.calls = skew, 0

    def given(self, opening: str) -> Json:
        return {"cash": {"openingCashMinor": opening, "monthlyPaymentsMinor": "160000", "horizonMonths": 3}}

    def __call__(self, scope: Scope, opening: str) -> tuple[Json, Json, Json, dict[str, str]]:
        self.calls += 1
        given = self.given(opening)
        closing = [int(opening) - 160_000 * month for month in (1, 2, 3)]
        closing[1] += self.skew
        answer = {"value": {"projection": {"periods": [{"closingMinor": str(c)} for c in closing]}}}
        body = {
            "schema": "gefi.model.venture-receipt.v1", "workspace": scope.tenant, "company": "demo-company",
            "node": "runway", "model_id": scope.model_id, "model_version": scope.model_version,
            "authority": "independent_reference", "engine_digest": self.digest, "input_digest": digest(given),
            "output_digest": digest(answer), "depends_on": [],
        }  # fmt: skip
        return given, answer, {**body, "digest": digest(body)}, {}


class Venture:
    """Session D's composition of GF-M31, GF-M32 and GF-M38 with its independent reference. Not a product engine."""

    name, integration = "independent_reference", Integration.MOCK

    def __init__(self, skew: int = 0) -> None:
        self.compose: Any = importlib.import_module("gefi_model.evaluation.venture.compose")
        self.runner: Any = importlib.import_module("gefi_model.evaluation.venture.runner")
        self.book, self.engine = self.runner.load_cases(), self.runner.reference_engine()
        self.digest, self.skew, self.calls = self.engine.digest, skew, 0
        wanted = self.book["cases"][0]["expected"]["amounts"]["runway"]  # Written by hand on session D's side.
        closing = [wanted[f"projection.periods.{i}.closingMinor"] for i in range(3)]
        self.known: Json = {"projection": {"periods": [{"closingMinor": c} for c in closing]}}
        self.case_set = digest(self.book["cases"])

    def __call__(self, scope: Scope, opening: str) -> tuple[Json, Json, Json, dict[str, str]]:
        whole = json.loads(json.dumps(self.book["manifest"]).replace(self.book["manifest"]["workspace"], scope.tenant))
        nodes = {node["node"]: node for node in whole["nodes"]}
        nodes["startup"]["input"]["openingCashMinor"] = opening
        nodes["runway"]["input"]["cash"]["openingCashMinor"] = opening
        for node in whole["nodes"]:
            node["input_digest"] = digest(node["input"])
        seen: Json = {}

        def engine(model: str, value: Json) -> Json:
            self.calls += 1
            seen[model] = json.loads(json.dumps(value))
            answer: Json = self.engine(model, value)
            if model == MODEL and self.skew and "value" in answer:
                row = answer["value"]["projection"]["periods"][1]
                row["closingMinor"] = str(int(row["closingMinor"]) + self.skew)
            return answer

        engine.authority, engine.digest = self.engine.authority, self.engine.digest  # type: ignore[attr-defined]
        made = self.compose.compose(whole, engine, workspace=scope.tenant)
        others = {f"receipt_{n}": r["digest"] for n, r in made["receipts"].items() if n != "runway"}
        return seen[MODEL], made["answers"]["runway"], made["receipts"]["runway"], others


class Counted(RuleRouter):
    """The rules in the place of a model. Each vote counts as one call, so a call that should not happen shows."""

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def vote(self, text: str, offered: Sequence[Json]) -> finance.Vote:
        self.calls += 1
        return super().vote(text, offered)


class World:
    def __init__(self, engine: Any = None, *, closure: str = "complete") -> None:
        self.engine = engine or Double()
        self.router = Counted()
        # What the product's register says about the version. A real one comes from session C's repository index.
        self.register: Json = {"model": MODEL, "version": VERSION, "commit": PRODUCT_SHA, "import_closure": closure}
        self.catalogue = compile_catalogue([export(cells(MODEL, version=VERSION, domain="venture"))])
        built = Engine(name="runway", version="1.0.0", digest=self.engine.digest, owner="product")
        self.profile = profile(self.catalogue, MODEL, engine=built, scope="Synthetic runway")
        self.desk = Desk(integration=Integration.INTEGRATED)
        self.desk.research.register_source(source("product"))
        for kind in ALL:
            self.desk.research.decide_right(right(kind, "product"))
        self.desk.deliver("file-1", cell("r1", "4000.00", entity="demo-company"), expires_at=SOON)
        self.desk.clock.now = NOW
        self.access = {t: Access("importer", t, frozenset({USE})) for t in ("tenant-a", "tenant-b")}
        asked = view_request(entities=("demo-company",))
        self.view, _ = self.desk.data.freeze(self.access["tenant-a"], "balances", asked, "computation")
        self.offer = self._offer()
        self.receipts: list[Any] = []
        self.key = (MODEL, VERSION)
        owner = Principal(kind="agent", id="writer")
        subjects = {area: digest([MODEL, area.value]) for area in decisions.Area}
        subjects[decisions.Area.SPECIALIST] = self.profile.digest()
        version = market.Version(*self.key, decisions.Release(subjects, {}), frozenset({USE}), owner)
        window = ("2026-01-01T00:00:00Z", FAR)
        licences = tuple(market.Licence(t, *self.key, USE, *window) for t in self.access)
        self.snapshot = market.Snapshot(versions=(version,), licences=licences)
        self.market = market.Marketplace(self.snapshot, self.offer)

    def _offer(self) -> Offer:
        more: Json = {}
        terms = getattr(importlib.import_module("gefi_model.knowledge.offer"), "VersionTerms", None)
        if terms is not None:  # Session E's wave 6: a version without terms is offered to nobody.
            made = importlib.import_module("knowledge.test_offer").terms
            more["terms"] = [made(model_id=MODEL, version=VERSION)]
            # It uses no admitted claim, and somebody was asked. Without an answer it would not be offered either.
            more["knowledge"] = {(MODEL, VERSION): list}
        engines = frozenset({self.engine.digest})
        tools = frozenset({"ratio_reader"})
        return Offer(self.catalogue, [self.profile], self.desk.data, tools=tools, engines=engines, **more)

    # The components. Each one looks up its own facts and names the scope that it answered for.

    def identity(self, scope: Scope, _seen: Mapping[str, str]) -> Finding:
        refused = []
        if scope.model_id != self.register["model"] or scope.model_id not in self.catalogue.entries:
            refused.append("model_unknown")
        elif scope.model_version != self.register["version"]:
            refused.append("version_not_current")
        if self.register["import_closure"] != "complete":
            refused.append(f"import_closure_{self.register['import_closure']}")
        evidence = {"register": digest(self.register), "profile": self.profile.digest()}
        return Finding(scope, Integration.MOCK, evidence, refused)

    def data_rights(self, scope: Scope, _seen: Mapping[str, str]) -> Finding:
        found = self.offer.problems(scope.tenant, scope.model_id, scope.model_version, scope.purpose, scope.as_of)
        if found:
            return Finding(scope, Integration.MOCK, {"rights_revision": self.offer.revision()}, found)
        view, _ = self.desk.data.view(self.access[scope.tenant], self.view)
        late = ["view_after_the_question"] if view.request.cutoff > scope.as_of else []
        self.desk.data.open(self.access[scope.tenant], self.view)
        evidence = {"rights_revision": self.offer.revision(), "input_view": self.view, "input_rows": view.view_sha256}
        return Finding(scope, Integration.MOCK, evidence, late)

    def proposal(self, scope: Scope, seen: Mapping[str, str]) -> Finding:
        entry = {
            "operation": "cash_runway", "kind": "calculation", "description": "How long the cash lasts.",
            "words": ["runway", "burn"], "examples": [QUESTION], "specialist": "gf-m38", "specialist_version": "1.0.0",
            "engine": self.engine.name, "engine_version": "1.0.0", "status": "rehearsal",
            "needs": ["entity", "period", "currency"], "inputs": {}, "datasets": {"balances": 60},
            "limits": {"calls": 1, "milliseconds": 5000, "microusd": 0},
        }  # fmt: skip
        entry["engine"] = str(entry["engine"]).replace("_", "-")
        catalogue = {"schema": finance.CATALOGUE_SCHEMA, "source": "Invented.", "entries": [entry]}
        query = {
            "contract": finance.QUERY_CONTRACT, "id": scope.query_id, "project": scope.tenant,
            "principal": scope.principal, "textDigest": hashlib.sha256(QUESTION.encode()).hexdigest(),
            "entity": "demo-company", "period": "2026-Q1", "currency": "EUR", "askedAt": 1_768_867_200_000,
        }  # fmt: skip
        before = self.router.calls
        made = finance.route(
            finance.question(query, QUESTION), router=self.router, catalogue=catalogue, grants=self,
            vintages={"balances": {"digest": seen["data_rights.input_view"], "as_of": "2026-01-15T00:00:00Z"}},
            now=scope.as_of, expires_at="2026-01-20T00:10:00Z", proposed_by="session-inference",
        )  # fmt: skip
        refused = [] if made["state"] == "proposed" else [f"route_{made['state']}", *made["reasons"]]
        if made["proposal"] and made["proposal"]["query"] != scope.query_id:
            refused.append("proposal_of_another_query")
        evidence = {"route": made["digest"], "question": made["question_digest"]}
        return Finding(scope, Integration.MOCK, evidence, refused, model_calls=self.router.calls - before)

    def operation(self, project: str, principal: str, operation: str) -> bool:
        return (project, principal, operation) == ("tenant-a", "analyst", "cash_runway")

    def dataset(self, project: str, principal: str, dataset: str) -> bool:
        return (project, principal, dataset) == ("tenant-a", "analyst", "balances")

    def calculation(self, scope: Scope, seen: Mapping[str, str]) -> Finding:
        rows = self.desk.data.open(self.access[scope.tenant], seen["data_rights.input_view"])
        (cash,) = (row.value for row in rows if row.field == "cash")
        opening = str(cash).replace(".", "")
        before = self.engine.calls
        given, answer, receipt, others = self.engine(scope, opening)
        problems = engine_receipt(
            receipt, workspace=scope.tenant, model=(scope.model_id, scope.model_version),
            engine_digest=self.engine.digest, given=given, answer=answer, known=self.engine.known,
        )  # fmt: skip
        evidence = {
            "engine": self.engine.digest, "input": receipt["input_digest"], "output": receipt["output_digest"],
            "receipt": receipt["digest"], "known_result": digest(self.engine.known), **others,
        }  # fmt: skip
        calls = self.engine.calls - before
        return Finding(scope, Integration.MOCK, evidence, problems, ["engine_not_the_product"], engine_calls=calls)

    def scientific_status(self, scope: Scope, seen: Mapping[str, str]) -> Finding:
        case = scientific.Case("known-result", "runway", "hand-worked", "2026-01-01")
        judge = Principal(kind="agent", id="judge")
        subject = self.profile.digest()
        run = scientific.Run(
            scientific.Stage.TOOLS, 1,
            scientific.Binding(subject, digest("plan"), seen["data_rights.input_view"], digest("test"), digest("rule")),
            (case,), (scientific.Result(case.id, "correct"),), judge, EvidenceClass.SYNTHETIC_BENCHMARK,
            Integration.MOCK, claim="runway",
        )  # fmt: skip
        receipt = scientific.specialist_receipt(
            receipt_id="specialist-trace", subject=subject, model=subject, generation=1,
            owner=Principal(kind="agent", id="writer"), evaluator=judge, runs=[run], book=(), replayed={run.digest: []},
            rights={seen["data_rights.input_view"]: []}, withdrawn=(), valid=("2026-01-01T00:00:00Z", FAR),
            claim="runway",
        )  # fmt: skip
        self.receipts = [receipt]
        evidence = {"case_set": run.cases_digest, "run": run.digest, "qualification": receipt.digest()}
        return Finding(scope, Integration.MOCK, evidence, (), [b.code for b in receipt.blockers])

    def standing(self, scope: Scope, seen: Mapping[str, str]) -> Finding:
        if [r.digest() for r in self.receipts] != [seen["scientific_status.qualification"]]:
            raise GefiModelError("qualification_of_another_trace", "the receipt is not the one of this trace")
        self.market.publish(dataclasses.replace(self.snapshot, receipts=tuple(self.receipts)))
        found = self.market.standing(scope.tenant, self.key, scope.purpose, scope.as_of)
        assert not found.eligible, "nothing that is invented may be offered"
        evidence = {"decision": digest(found.to_json()), "revision": digest(self.market.revision)}
        return Finding(scope, Integration.MOCK, evidence, (), found.problems)

    @property
    def components(self) -> dict[str, Callable[[Scope, Mapping[str, str]], Finding]]:
        return {
            name: getattr(self, name)
            for name in ("identity", "data_rights", "proposal", "calculation", "scientific_status", "standing")
        }

    def run(self, scope: Scope = SCOPE, **others: Any) -> SpecialistTrace:
        return trace(scope, {**self.components, **others}, source_sha=SOURCE_SHA)

    @property
    def calls(self) -> tuple[int, int]:
        return self.router.calls, self.engine.calls
