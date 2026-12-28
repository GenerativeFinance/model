"""From a financial model to its code, API, page, tests and host. Synthetic, integration: mock."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from repo.conftest import World, make_world
from repo.product import CALC, PRODUCT

from gefi_model.adapters.repo import register as models
from gefi_model.adapters.repo.financial import catalogue_table, evidence, implementations
from gefi_model.adapters.repo.links import Links
from gefi_model.adapters.repo.query import QueryError
from gefi_model.adapters.repo.questions import FACETS, Desk
from gefi_model.adapters.repo.services import endpoints, python_calls, python_endpoints, rust_endpoints
from gefi_model.cli import main
from gefi_model.errors import GefiModelError
from gefi_model.retrieval.evaluate import engineering

ENGINE, API = "platform/services/quant-engine/", "platform/apps/api/src/"
CODE = f"{ENGINE}gefi_quant/lease_value.py"
Files = dict[str, str | bytes | None]


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def product(**change: Any) -> Files:
    """Four models: connected throughout, without an API, mentioned by code only, and a bare definition."""
    rounding = "def half_even(x):\n    return round(x)\n"
    lease = (
        "from gefi_quant.rounding import half_even\n\n\ndef _share(x):\n    return x / 2\n\n\n"
        "def unused(x):\n    return x\n\n\ndef value(x):\n    return half_even(_share(x))\n"
    )
    fund = "def fund(x):\n    return x\n"

    def declaration(model: str, module: str, entry: str, text: str) -> str:
        return json.dumps(
            {
                "modelDefinitionId": model, "capability": "deterministic", "limitations": ["Rates are supplied."],
                "inputSchema": {"properties": {"x": {}}, "required": ["x"]}, "outputSchema": {},
                "producer": {"path": f"services/quant-engine/gefi_quant/{module}.py", "sha256": _sha(text),
                             "entry": entry, "dependencies": []},
                "dataRequirement": "none",
            }
        )  # fmt: skip

    papers = {
        "lease-value-1.0.0.json": declaration(
            "model-lease-value", "lease_value", "gefi_quant.lease_value.value", lease
        ),
        "fund-flow-1.0.0.json": declaration("model-fund-flow", "fund_flow", "gefi_quant.fund_flow.fund", fund),
    }

    def row(model: str, version: str | None = None, routed: bool = False) -> dict[str, Any]:
        text = papers.get(f"{version}.json", "")
        listed = [{"version": version, "file": f"{version}.json", "sha256": _sha(text)}]
        return {
            "definitionId": model, "evidenceState": "none", "owner": "unassigned", "issue": 7,
            "declaredVersions": listed if version else [],
            "routedApiVersions": [str(version).replace(".", "_")] if routed else [],
        }  # fmt: skip

    names = [
        ("lease-value", "Lease Value"),
        ("fund-flow", "Fund Flow"),
        ("cap-table", "Cap Table"),
        ("bare-idea", "Bare"),
    ]
    rows = [
        {"id": f"model-{slug}", "experimentId": f"GF-M0{n}", "slug": slug, "name": name, "category": "Valuation / X"}
        for n, (slug, name) in enumerate(names, 1)
    ]
    return {
        **PRODUCT,
        models.DEFINITIONS: json.dumps(rows),
        models.REGISTER: json.dumps(
            {
                "models": [
                    row("model-lease-value", "lease-value-1.0.0", routed=True),
                    row("model-fund-flow", "fund-flow-1.0.0"),
                    row("model-cap-table"), row("model-bare-idea"),
                ]
            }
        ),
        models.SOURCE: json.dumps({"count": 4}),
        **{models.DECLARATIONS + name: text for name, text in papers.items()},
        CODE: lease,
        f"{ENGINE}gefi_quant/rounding.py": rounding,
        f"{ENGINE}gefi_quant/fund_flow.py": fund,
        f"{ENGINE}gefi_quant/shares.py": '"""GF-M03 in prose."""\nMODEL = "GF-M03"\n',
        f"{ENGINE}tests/test_lease_value.py": "from gefi_quant.lease_value import value\n\n\n"
        "def test_value():\n    assert value(2) == 1\n",
        f"{API}producer.ts": 'export const catalogue = {\n  "lease-value-1_0_0": 1,\n}\n'
        "// GF-M04 is only a remark here.\n",
        f"{API}runs.ts": 'import { catalogue } from "./producer.js";\n'
        'import { Hono } from "hono";\n\nexport function runs(app: Hono): void {\n'
        '  app.post("/v1/value-runs", async (c) => {\n    return c.json(catalogue);\n  });\n}\n',
        "platform/apps/web/src/lib/lease.ts": 'export const shown = "lease-value-1.0.0";\n',
        "platform/apps/web/src/app/lease/page.tsx": 'import { shown } from "../../lib/lease.js";\n\n'
        "export function Page(): string {\n  return shown;\n}\n",
        "platform/apps/web/src/lib/all.ts": 'export const all = ["GF-M01", "GF-M02", "GF-M03", "GF-M04"];\n',
        "platform/infra/Dockerfile.quant": "FROM python AS b\nCOPY --chown=a:b services/quant-engine/gefi_quant \\\n"
        "  ./gefi_quant\nCOPY --from=b /x /x\n",
        **change,
    }  # fmt: skip


@pytest.fixture
def desk(world: World) -> Desk:
    return Desk(world.build(world.repo.commit("feat: value\n\nRefs #7", product())))


def test_each_model_is_classed_by_links_that_were_found(desk: Desk) -> None:
    graph = implementations(desk.index)
    by_slug = {m["slug"]: m for m in graph["models"]}
    assert {s: m["status"] for s, m in by_slug.items()} == {
        "lease-value": "integrated",
        "fund-flow": "incomplete_integration",
        "cap-table": "unlinked_code",
        "bare-idea": "definition_only",  # a comment that names it is no code
    }
    lease = by_slug["lease-value"]
    (calculation,) = lease["calculations"]
    assert (calculation["path"], calculation["symbol"], calculation["line_start"]) == (CODE, "value", 12)
    # The helper of the same file and the function of another one are part of it. The unused one is not.
    assert {(f["symbol"], f["basis"]) for f in calculation["functions"]} == {
        ("_share", "syntax"),
        ("half_even", "resolved"),
    }
    assert [r["path"] for r in lease["api"]["routes"]] == ["/v1/value-runs"]
    assert [u["pages"] for u in lease["ui"]] == [["platform/apps/web/src/app/lease/page.tsx"]]
    assert [t["path"] for t in lease["evaluation"]["tests"]] == [f"{ENGINE}tests/test_lease_value.py"]
    assert lease["limits"][0]["text"] == "Rates are supplied."
    assert lease["hosted_by"]["calculation"] == ["platform/infra/Dockerfile.quant"]
    assert lease["hosted_by"]["both"] == []  # no file puts the API and the calculation into one image
    assert {"owner", "passed_experiment"} <= set(lease["missing"])
    assert {"routed_version", "api_route", "tests"} <= set(by_slug["fund-flow"]["missing"])
    assert by_slug["cap-table"]["mentions"] == [{"path": f"{ENGINE}gefi_quant/shares.py", "line": 1}]


def test_a_file_that_lists_the_models_says_nothing_about_one(desk: Desk) -> None:
    graph = implementations(desk.index, "GF-M01")
    assert [c["path"] for c in graph["catalogue_wide"]] == ["platform/apps/web/src/lib/all.ts"]
    assert all(u["path"] != "platform/apps/web/src/lib/all.ts" for u in graph["models"][0]["ui"])
    assert graph["research_proposals"]["count"] is None
    with pytest.raises(QueryError, match="model_unknown"):
        implementations(desk.index, "GF-M99")


def test_a_changed_file_ends_the_integration(world: World) -> None:
    index = world.build(world.repo.commit("edit", product(**{CODE: "def value(x):\n    return 0\n"})))
    (lease,) = implementations(index, "lease-value")["models"]
    assert lease["status"] == "incomplete_integration"
    assert "matching_digests" in lease["missing"]
    assert lease["broken"] == [CODE]


def test_the_exported_identities_hold_originals_only(desk: Desk) -> None:
    graph = implementations(desk.index)
    head, *rows = catalogue_table(graph)
    assert head == ["model_id", "kind", "parent_id", "version", "domain", "title", "status"]
    assert {r[1] for r in rows} == {"original"}
    assert [r[3] for r in rows] == ["lease-value-1.0.0", "fund-flow-1.0.0", "", ""]
    assert rows[0][4] == "valuation-x"
    relations = {e["relation"] for e in evidence(graph) if e["model"] == "model-lease-value"}
    assert relations == {
        "defined_in", "version_states", "calculated_by",
        "declared_in", "tested_by", "exposed_by", "named_in_ui", "hosted_by",
    }  # fmt: skip


# -- questions -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "facet", "path"),
    [
        ("Where is the Lease Value calculated?", "calculation", f"{ENGINE}gefi_quant/rounding.py"),
        ("Which API exposes GF-M01?", "api", None),
        ("Which pages show the lease value?", "ui", "platform/apps/web/src/lib/lease.ts"),
        ("Which tests validate `platform/services/quant-engine/gefi_quant/rounding.py#half_even`?", "tests",
         f"{ENGINE}tests/test_lease_value.py"),
        ("Which image hosts model-lease-value?", "deployment", CODE),
        ("What can break when `half_even` is changed?", "changes", CODE),
        ("Which tables does `platform/packages/db/src/schema.ts` read?", "data", "platform/packages/db/src/schema.ts"),
        ("Which pull requests and issues describe GF-M01?", "history", CODE),
    ],
)  # fmt: skip
def test_every_question_is_answered_with_a_place(desk: Desk, question: str, facet: str, path: str | None) -> None:
    found = desk.ask(question)
    assert (found["status"], found["facets"]) == ("ok", [facet])
    items = found["answers"][facet]["items"]
    assert path in {i.get("path") for i in items} if path else [i["path"] for i in items] == ["/v1/value-runs"]
    assert found["commit"] == desk.index.commit


def test_an_unclear_question_is_not_answered(desk: Desk) -> None:
    for question, reason in {
        "Tell me about GF-M01": "question_unclear",
        "Which tests cover the frobnicator?": "subject_unknown",
        "Which tests cover `frobnicator`?": "target_unknown",
        "Which tests cover `cashRunway` and `round`?": "subject_ambiguous",
        "Which tests cover GF-M01 or GF-M02?": "subject_ambiguous",
    }.items():
        found = desk.ask(question)
        assert (found["status"], found["reason"]) == ("abstained", reason)
    # Known subject, but nothing links it to the asked thing. That is said, with the blind spot.
    none = desk.ask("Which API exposes GF-M02?")
    assert none["status"] == "no_evidence"
    assert none["answers"]["api"]["status"] == "none_known"
    assert none["answers"]["api"]["blind_spot"]
    with pytest.raises(QueryError, match="facet_unknown"):
        desk.about(CALC, ["weather"])  # type: ignore[list-item]


def test_a_path_a_symbol_and_a_route_can_be_the_subject(desk: Desk) -> None:
    assert desk.about(CALC)["answers"].keys() == set(FACETS)
    route = desk.about("route:POST /v1/runway", ["ui", "history"])["answers"]
    assert route["ui"]["items"][0]["path"] == "platform/apps/web/src/runway-page.tsx"
    assert route["history"]["items"]


# -- services ------------------------------------------------------------------------------------------------------


def test_python_endpoints_and_calls_come_from_the_syntax() -> None:
    source = b"""
@app.post("/v1/a/{x}")
def a(helper, v):
    return helper(v) + other(v)

@app.get(PREFIX + "/b")
async def b(): ...

@cache.get("name")
def c(): ...

def helper(v): return v
def other(v): return v
class K:
    def one(self): return self.two()
    def two(self): return other(1)
"""
    assert [(e["method"], e["path"], e["handler"]) for e in python_endpoints(source)] == [
        ("POST", "/v1/a/{x}", "a"),
        ("GET", None, "b"),
    ]
    assert python_calls(source, "a") == {"other"}  # `helper` is the parameter here
    assert python_calls(source, "K.one") == {"K.two"}
    assert python_calls(source, "missing") is None
    assert python_calls(b"def (", "a") is None
    assert list(python_endpoints(b"def (")) == []


def test_rust_endpoints_with_constants_nesting_and_comments() -> None:
    source = b"""
const PATH: &str = "/v2/check";
fn app() -> Router {
    Router::new()
        .route("/health", axum::routing::get(|| async { "ok (fine)" }))
        .route(PATH, post(check).get(jobs::state))
        // .route("/old", get(old))
        .route(&format!("/x/{}", 1), get(dynamic))
}
"""
    assert [(e["method"], e["path"], e["handler"]) for e in rust_endpoints(source)] == [
        ("GET", "/health", None),
        ("POST", "/v2/check", "check"),
        ("GET", "/v2/check", "state"),
        ("GET", None, "dynamic"),
    ]


def test_a_service_endpoint_knows_its_callers_in_another_language(world: World) -> None:
    files: Files = {
        "platform/services/prover/src/main.rs": 'fn app() {\n  Router::new().route("/v2/check", post(check));\n}\n',
        "platform/services/prover/src/tests.rs": 'fn t() {\n  Router::new().route("/fake", post(check));\n}\n',
        f"{API}verify.ts": 'export function verify(): Promise<Response> {\n  return fetch("/v2/check");\n}\n',
    }
    index = world.build(world.repo.commit("rust", files))
    (found,) = endpoints(index)
    assert (found["path"], found["handler"], found["language"]) == ("/v2/check", "check", "rust")
    assert found["called_from"] == [{"path": f"{API}verify.ts", "line": 2, "basis": "names"}]


def test_hosts_are_declared_and_an_unknown_context_is_not_guessed(world: World) -> None:
    files: Files = {
        "platform/infra/Dockerfile.calc": "FROM node\nCOPY packages/calc ./calc\n",
        "platform/infra/Dockerfile.odd": "FROM node\nCOPY nowhere ./calc\n",
    }
    links = Links(world.build(world.repo.commit("images", files)))
    assert [(h["name"], h["basis"]) for h in links.hosts(CALC)] == [("Dockerfile.calc", "copied")]
    assert {c["name"]: c["context"] for c in links.components()} == {
        "Dockerfile.calc": "platform",
        "Dockerfile.odd": None,
    }


def test_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    world = make_world(tmp_path / "state", "double")
    world.build(world.repo.commit("all", product()))
    monkeypatch.setenv("GEFI_MODEL_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("GEFI_MODEL_PRODUCT_REPO", str(world.repo.path))
    here = ["--sha", world.commit]
    assert main(["map", "implementations", "--model", "GF-M01", *here]) == 0
    assert json.loads(capsys.readouterr().out)["counts"] == {"integrated": 1}
    assert main(["map", "services", *here]) == 0
    assert json.loads(capsys.readouterr().out)["components"][0]["kind"] == "image"
    assert main(["where", "Which API exposes GF-M01?", *here]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "ok"
    assert main(["where", "--of", "cashRunway", "--facet", "tests", *here]) == 0
    assert json.loads(capsys.readouterr().out)["answers"].keys() == {"tests"}
    assert main(["where", "What about it?", *here]) == 1


def test_a_whole_file_names_what_it_uses_and_an_unknown_model_id_is_refused(desk: Desk) -> None:
    items = desk.about(f"{API}runs.ts", ["changes"])["answers"]["changes"]["items"]
    assert [i["path"] for i in items if i["direction"] == "can_change_it"] == [f"{API}producer.ts"]
    refused = desk.ask("Where is GF-M99 calculated?")
    assert (refused["status"], refused["reason"]) == ("abstained", "target_unknown")


def test_the_measurement_counts_a_wrong_link_and_a_groundless_answer(desk: Desk) -> None:
    def ask(number: int, facet: str, question: str, **expect: Any) -> dict[str, Any]:
        return {"id": f"q{number}", "facet": facet, "question": question, "expect": expect}

    rows = [
        ask(1, "calculation", "Where is GF-M01 calculated?", all=[CODE]),
        ask(2, "calculation", "Where is GF-M01 calculated?", all=[CODE], none=[f"{ENGINE}gefi_quant/rounding.py"]),
        ask(3, "calculation", "Where is GF-M01 calculated?", empty=True),
        ask(4, "api", "Which API exposes GF-M02?", empty=True),
        ask(5, "calculation", "Where is GF-M99 calculated?", abstain="target_unknown"),
    ]
    made = engineering(desk.index, {"commit": desk.index.commit, "labels": "synthetic", "questions": rows})
    assert [f["id"] for f in made["failed"]] == ["q2", "q3"]
    assert (made["wrong_link"], made["answered_without_ground"]) == (2, 1)
    with pytest.raises(GefiModelError, match="index_stale"):
        engineering(desk.index, {"commit": "0" * 40, "labels": "", "questions": []})


def test_standing_is_what_records_show_and_never_an_approval(desk: Desk) -> None:
    found = desk.ask("Is GF-M01 approved for production?")
    assert found["facets"] == ["standing"]
    (version,) = found["answers"]["standing"]["items"]
    assert version["version"] == "lease-value-1.0.0"
    assert (version["states"]["declared"], version["states"]["qualified"]) == ("verified", "no_record")
    # The import of `rounding` is not declared, so the version is not whole although the API lists it.
    assert version["states"]["available"] != "yes"
    assert "no file holds one" in found["answers"]["standing"]["blind_spot"]
