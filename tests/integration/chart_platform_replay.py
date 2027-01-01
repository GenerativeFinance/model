"""Run the chart controller over installed repository, routing and scoring interfaces."""

from __future__ import annotations

import argparse
import json
import resource
import sys
from collections.abc import Callable, Sequence
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from statistics import median, quantiles
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter_ns
from typing import Any, cast

from integration.chart_platform_fixtures import AUDIT_PRODUCT, RECORDINGS, VIEW, Recording, make_repo

import gefi_model
from gefi_model.canonical import canonical_bytes, digest
from gefi_model.cli import main as installed_cli
from gefi_model.contracts.chart import ChartEvidence, ChartOrigin, ChartQuestion, ChartView, PinnedRecord, RowRange
from gefi_model.contracts.chart_explanation import (
    Answered,
    ChartExplanation,
    Clarification,
    DeterministicCalculation,
    Refusal,
    RefusalCode,
)
from gefi_model.controller.chart import calculation_subject
from gefi_model.controller.chart_workflow import ChartRequest, ChartWorkflow, PlatformChartReply, refusal
from gefi_model.errors import ContractError
from gefi_model.ports import ChartActor, ChartGrant, ChartInput, ChartIntent, ChartPlan, ChartProof
from gefi_model.science.capabilities import CapabilityRequest

Json = dict[str, Any]
ACTOR = ChartActor("company", "company-agent", "chart-research")
NOW = "2026-12-24T12:00:00Z"
EXPIRY = "2026-12-24T13:00:00Z"


class Commands:
    """Use the CLI boundary without starting a new interpreter for each measured port call."""

    def __init__(self, path: Path) -> None:
        path.mkdir()
        self.path = path
        self.config = path / "config.toml"
        self.config.write_text(f'state_dir = "{path / "state"}"\n')

    def call(self, words: Sequence[str], statuses: tuple[int, ...] = (0,)) -> Json:
        output, error = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            status = installed_cli(("--config", str(self.config), *words))
        if status not in statuses or not output.getvalue():
            raise ContractError("chart_replay_command_failed", f"{words[:2]} exited {status}: {error.getvalue()}")
        return cast(Json, json.loads(output.getvalue()))

    def files(self, *values: Json) -> tuple[str, ...]:
        paths = tuple(self.path / f"input-{i}.json" for i in range(len(values)))
        for path, value in zip(paths, values, strict=True):
            path.write_bytes(canonical_bytes(value))
        return tuple(map(str, paths))

    def index(self, repo: Path, sha: str, action: str, *args: str) -> Json:
        return self.call(("chart-index", action, "--repo", str(repo), "--sha", sha, *args))


def indexed_source(
    case: Recording, indexed: Json, traces: list[Json], revision: str, authority_revision: str
) -> ChartInput:
    """Map only the frozen, single-source fixture grammar. Real product joins require reviewed adapters."""
    identity = indexed["identity"]
    if (indexed["commit"], identity["model"], identity["version_state"]) != (revision, case.model, "unattested"):
        raise ContractError("chart_replay_subject_changed", "index identity differs from the declared recording")
    raw = indexed["recorded"]
    pinned = PinnedRecord(id="data", digest=raw["sources"][0]["sha256"])
    cells = []
    if indexed["reasons"] or indexed["sources_unresolved"] or len(raw["series"]) != 1 or len(raw["sources"]) != 1:
        raise ContractError("chart_replay_lineage_unresolved", "the fixture has unresolved or unexpected lineage")
    series = raw["series"][0]
    if (series["id"], series["unit"], series["role"]) != (case.series, case.unit, "actual"):
        raise ContractError(
            "chart_replay_series_changed", "indexed unit or series differs from the fixture declaration"
        )
    for i, (row, trace) in enumerate(zip(raw["rows"], traces, strict=True)):
        if (trace["commit"], trace["model"], trace["chart"], trace["series"], trace["row"], trace["value"]) != (
            revision,
            case.model,
            VIEW,
            case.series,
            i,
            row["values"][0],
        ):
            raise ContractError("chart_replay_cell_changed", "the index returned a different cell")
        if row["values"][0] is None and trace["status"] == "gap":
            continue
        if trace["status"] != "verified" or trace["source"]["sha256"] != pinned.digest:
            raise ContractError("chart_replay_cell_unverified", "a selected cell lacks exact evidence")
        cells.append({"row": i, "series": case.series, "locator": trace["pointer"]})
    origin = ChartOrigin(kind="recorded_view", id=VIEW, digest=digest(raw))
    # The synthetic model version is issued by this fixture operator, never inferred from an unattested product view.
    scope = {
        "tenant": ACTOR.tenant, "principal": ACTOR.principal, "purpose": ACTOR.purpose,
        "model": {"id": case.model, "version": "synthetic-1", "register_digest": digest(identity)},
        "product_sha": revision, "dataset": pinned.to_wire(), "authority_revision": authority_revision,
        "as_of": NOW, "integration": "mock", "data_class": "synthetic",
    }  # fmt: skip
    labels = [row["order"] for row in raw["rows"]]
    axis: Json = {"kind": case.axis}
    if case.axis in {"category", "ordinal"}:
        axis["labels"] = labels
    if case.axis == "maturity":
        axis["unit"] = raw["order"]["unit"]
    view = ChartView.model_validate_json(canonical_bytes({
        "scope": scope, "view_id": VIEW, "origin": origin.to_wire(), "axis": axis,
        "series": [{"id": series["id"], "label": series["label"], "role": series["role"], "unit": case.wire_unit,
                    "visible": True, "scenario": None}],
        "row_range": {"start": 0, "stop": len(labels)},
        "rows": [{"axis": row["order"], "values": row["values"]} for row in raw["rows"]],
        "sources": [pinned.to_wire()], "transformations": [],
    }))  # fmt: skip
    evidence = ChartEvidence.model_validate_json(canonical_bytes({
        "scope": scope, "view_digest": view.digest(),
        "records": [{"id": "record", "source": pinned.to_wire(), "known_at": NOW, "cells": cells}],
    }))  # fmt: skip
    return ChartInput(view, evidence)


class OfflinePorts:
    """Synthetic host bindings around the actual read, proposal and verification commands."""

    def __init__(
        self,
        commands: Commands,
        repo: Path,
        rev: str,
        case: Recording,
        *,
        authority_revision: str | None = None,
    ) -> None:
        self.commands, self.repo, self.rev, self.case = commands, repo, rev, case
        self.authority_revision = authority_revision or digest([rev, case.model])
        self.source = self._load(rev)
        self.read_revision = rev
        view = self.source.view
        self.request = ChartRequest(
            request_id=case.model, model_id=case.model, model_version=view.scope.model.version,
            origin=view.origin, view=PinnedRecord(id=VIEW, digest=view.digest()), series=(case.series,),
            rows=RowRange(start=0, stop=len(view.rows)), question=case.question, budget_ms=10_000,
        )  # fmt: skip
        self.grant = ChartGrant(view.scope, view.origin, self.request.view, EXPIRY, self.source.evidence.digest())
        self.permitted: Callable[[], bool] = lambda: True
        self.calls = dict.fromkeys(("authorize", "read", "route", "verify"), 0)
        self.stage_ms: dict[str, list[float]] = {name: [] for name in self.calls}
        self.candidate_quantity = case.answer
        self.verdict: Json | None = None

    def _time(self, name: str, started: int, deadline: float) -> None:
        self.stage_ms[name].append((perf_counter_ns() - started) / 1e6)
        if monotonic() >= deadline:
            raise TimeoutError

    def _load(self, revision: str) -> ChartInput:
        index = self.commands.index(self.repo, revision, "view", "--model", self.case.model, "--chart", VIEW)
        traces = [
            self.commands.index(
                self.repo, revision, "cell", "--model", self.case.model, "--chart", VIEW,
                "--series", self.case.series, "--row", str(row),
            )
            for row in range(len(index["recorded"]["rows"]))
        ]  # fmt: skip
        return indexed_source(self.case, index, traces, revision, self.authority_revision)

    def authorize(self, actor: ChartActor, request: ChartRequest, *, deadline: float) -> ChartGrant | None:
        started = perf_counter_ns()
        self.calls["authorize"] += 1
        valid = actor == ACTOR and (request.model_id, request.model_version, request.origin, request.view) == (
            self.request.model_id, self.request.model_version, self.request.origin, self.request.view,
        )  # fmt: skip
        allowed = valid and self.permitted()
        self._time("authorize", started, deadline)
        return self.grant if allowed else None

    def read(self, grant: ChartGrant, *, deadline: float) -> ChartInput:
        started = perf_counter_ns()
        self.calls["read"] += 1
        source = self._load(self.read_revision)
        self._time("read", started, deadline)
        return source

    def route(
        self, question: ChartQuestion, source: ChartInput, *, deadline: float
    ) -> ChartPlan | Refusal | Clarification:
        started = perf_counter_ns()
        self.calls["route"] += 1
        ref = {"question": question.to_wire(), "view": source.view.to_wire(), "evidence": source.evidence.to_wire()}
        authority = {
            "scope": question.scope.to_wire(), "question_digest": question.digest(),
            "view_digest": question.view.digest,
            "evidence_digest": source.evidence.digest(), "expires_at": EXPIRY,
            "permitted": [self.case.operation], "budget": {"calls": 1, "cells": 2},
        }  # fmt: skip
        paths = self.commands.files(ref, authority)
        routed = self.commands.call(("inference", "chart-route", *paths, "--at", NOW), (0, 1))
        self._time("route", started, deadline)
        if routed["state"] == "clarify":
            return Clarification(status="clarify", reason="ambiguous_question")
        if routed["state"] == "abstained":
            reason: RefusalCode = (
                "unreviewed_forecast" if routed["reason"] == "chart_forecast_unqualified" else "unsupported_task"
            )
            return Refusal(status="refused", reason=reason)
        if (
            routed["scope"] != question.scope.to_wire()
            or routed["question_digest"] != question.digest()
            or routed["view_digest"] != question.view.digest
            or routed["evidence_digest"] != source.evidence.digest()
            or routed["authority_digest"] != digest(authority)
            or routed["executed"] is not False
            or routed["authoritative"] is not False
            or routed["model_tokens"] != 0
        ):
            raise ContractError("chart_replay_route_unbound", "the route was not a read-only proposal for this subject")
        intent: ChartIntent = "describe" if self.case.operation == "observation" else "compare"
        return ChartPlan(question.digest(), intent, canonical_bytes(routed))

    def verify(self, question: ChartQuestion, source: ChartInput, plan: ChartPlan, *, deadline: float) -> ChartProof:
        started = perf_counter_ns()
        self.calls["verify"] += 1
        case = self.case
        (proposal,) = json.loads(plan.proposal)["steps"]
        cells = [{"row": row, "series": case.series} for row in case.rows]
        if (
            proposal["operation"] != case.operation
            or proposal["operands"] != cells
            or proposal["evidence_ids"] != ["record"]
        ):
            raise ContractError(
                "chart_replay_operation_changed", "route operands or evidence differ from the hand check"
            )
        task: Json = {"id": "exact", "operation": case.operation}
        task.update(
            {"cell": cells[0]} if len(cells) == 1 else {"first": cells[0], "second": cells[1], "decimal_places": None}
        )
        scoring_plan: Json = {
            "format": "gefi.model.chart-verification-plan.v1",
            "question_digest": question.digest(),
            "kind": case.meaning,
            "series": [{"series": case.series, "kind": case.kind}],
            "tasks": [task],
            "surface": None,
        }
        if case.model == "GF-M89":
            scoring_plan["surface"] = {
                "maturity_unit": "days", "coordinates": [
                    {"row": i, "maturity": 30, "strike": {"value": strike, "unit": {"code": "price", "currency": None,
                      "minor_digits": None}}} for i, strike in enumerate(("95", "105"))
                ],
            }  # fmt: skip
        reference = {"question": question.to_wire(), "view": source.view.to_wire(),
                     "evidence": source.evidence.to_wire(), "plan": scoring_plan}  # fmt: skip
        authority = {
            "scope": question.scope.to_wire(),
            "view_digest": question.view.digest,
            "evidence_digest": source.evidence.digest(),
            "plan_digest": digest(scoring_plan),
            "sources": [{"source": pinned.to_wire(), "expires_at": EXPIRY} for pinned in source.view.sources],
        }
        support = [{"evidence_id": "record", "cell": cell} for cell in cells]
        use = "implied_volatility" if case.model == "GF-M89" else "recorded"
        qualifier = "implied_volatility_is_not_price_direction" if case.model == "GF-M89" else "exact_records"
        quantity = {"value": self.candidate_quantity, "unit": case.wire_unit}
        candidate = {
            "format": "gefi.model.chart-verification-response.v1", "plan_digest": authority["plan_digest"],
            "items": [{"id": "exact", "status": "answered",
                       "result": {"quantity": quantity, "per": None, "relation": None, "locations": [], "turns": []},
                       "meaning": {"view": case.meaning, "operation": case.operation, "use": use,
                                   "roles": ["actual"], "kinds": [case.kind]},
                       "evidence": support, "uncertainty": ["selected_window", qualifier]}],
        }  # fmt: skip
        paths = self.commands.files(reference, authority, candidate)
        self.verdict = self.commands.call(("eval", "chart", *paths, "--at", NOW), (0, 1))
        self._time("verify", started, deadline)
        if self.verdict["state"] != "passed" or self.verdict["accepted"] != 1 or self.verdict["false_claims"] != 0:
            raise ContractError("chart_replay_verification_failed", "the independent verifier rejected the claim")
        if any(
            self.verdict[key] != value
            for key, value in {
                "question_digest": question.digest(),
                "view_digest": question.view.digest,
                "evidence_digest": source.evidence.digest(),
                "plan_digest": authority["plan_digest"],
                "authority_digest": digest(authority),
                "response_digest": digest(candidate),
                "checked_at": NOW,
                "integration": "mock",
                "qualifies": "nothing",
            }.items()
        ):
            raise ContractError("chart_replay_verdict_unbound", "the verdict is for a different subject")
        kind = "observed" if len(cells) == 1 else "calculated"
        limits = ["Only the selected synthetic recording is covered."]
        if case.model == "GF-M89":
            limits.append("Implied volatility does not establish price direction.")
        claim = {"id": "exact", "kind": kind, "quantity": quantity, "support": support, "limitations": limits}
        if kind == "calculated":
            claim.update(
                operation="difference", engine_digest=digest(self.verdict["rule"]), receipt_digest=digest(self.verdict)
            )
        explanation = ChartExplanation.model_validate_json(canonical_bytes({
            "question_digest": question.digest(), "scope": question.scope.to_wire(),
            "outcome": {"status": "answered", "claims": [claim]},
        }))  # fmt: skip
        assert isinstance(explanation.outcome, Answered)
        (found,) = explanation.outcome.claims
        subjects = (
            frozenset({calculation_subject(question, source.evidence.digest(), found)})
            if isinstance(found, DeterministicCalculation) else frozenset()
        )  # fmt: skip
        return ChartProof(explanation, subjects)


def ensure_answer(platform: PlatformChartReply, ports: OfflinePorts) -> None:
    reply = platform.reply
    assert reply.status == "answered", (ports.case.model, reply.reason, ports.verdict)
    assert reply.integration == "mock"
    assert reply.qualifies == "nothing"
    assert len(reply.claims) == 1
    assert {citation.cell.row for citation in reply.evidence} == set(ports.case.rows)
    for citation, location in zip(reply.evidence, platform.locations, strict=True):
        indexed = ports.commands.index(
            ports.repo, ports.rev, "cell", "--model", ports.case.model, "--chart", VIEW,
            "--series", citation.cell.series, "--row", str(citation.cell.row),
        )  # fmt: skip
        assert (location.locator, citation.source.digest, citation.quantity.value) == (
            indexed["pointer"], indexed["source"]["sha256"], indexed["value"],
        )  # fmt: skip


def product_audit(commands: Commands, product: Path) -> Json:
    selected = {
        "GF-M04": "curve-by-maturity",
        "GF-M38": "cash-by-date",
        "GF-M53": "trades-false-breakouts",
        "GF-M55": "total-by-method",
        "GF-M89": "moves-for-one-and-two-years",
    }
    result = {}
    for model, key in selected.items():
        index = commands.index(product, AUDIT_PRODUCT, "view", "--model", model, "--chart", key)
        raw = index["recorded"]
        identity = index["identity"]
        assert (index["commit"], identity["model"], identity["version_state"]) == (AUDIT_PRODUCT, model, "unattested")
        assert not index["reasons"]
        # Verify one exact numeric cell per model. Keep the product values and locators out of the report.
        group, column = ("series", "values") if raw["series"] else ("columns", "cells")
        for position, field in enumerate(raw[group]):
            if field.get("value") == "text":
                continue
            first = next(
                (
                    (i, entry[column][position])
                    for i, entry in enumerate(raw["rows"])
                    if entry[column][position] is not None
                ),
                None,
            )
            if first is not None:
                row, expected = first
                series = field["id"]
                cell = commands.index(
                    product,
                    AUDIT_PRODUCT,
                    "cell",
                    "--model",
                    model,
                    "--chart",
                    key,
                    "--series",
                    series,
                    "--row",
                    str(row),
                )
                assert (cell["status"], cell["value"], cell["version"]) == ("verified", expected, None)
                assert cell["pointer"]
                assert cell["source"]["sha256"]
                break
        else:
            raise AssertionError(f"{model} has no auditable cell in {key}")
        result[model] = {"version": "unattested", "view": key, "axis": raw["order"]["kind"], "cell_checked": series}
    coverage = commands.index(product, AUDIT_PRODUCT, "coverage")
    return {"product_revision": AUDIT_PRODUCT, "models": result, "index_totals": coverage["totals"]}


def capability_control(ports: OfflinePorts) -> int:
    scope = ports.source.view.scope
    subject = {
        "tenant": scope.tenant,
        "project": "fixture",
        "purpose": scope.purpose,
        "model_id": scope.model.id,
        "version": scope.model.version,
        "configuration": scope.model.register_digest,
        "product_revision": scope.product_sha,
    }
    target = {
        "specialist": subject,
        "capability": "structured_chart_reading",
        "market": None,
        "horizon": None,
        "question_type": ports.case.operation,
        "data": [{"snapshot": scope.dataset.digest, "rights": scope.authority_revision}],
        "features": digest("no-features"),
        "benchmark": ports.request.digest(),
    }
    request = {
        "contract": "gefi.model.capability-request.v1",
        "specialist": subject,
        "targets": [{"scope": target}],
        "assessments": [{"scope": target, "limitations": ["synthetic_only"]}],
    }
    wire = CapabilityRequest.model_validate_json(canonical_bytes(request)).to_wire()
    matrix = ports.commands.call(("science", "capability-matrix", *ports.commands.files(wire)))
    assert (matrix["specialist"], matrix["integration"], matrix["authorizes"]) == (subject, "mock", False)
    assert all(row["status"] == "disabled" for row in matrix["rows"])
    return len(matrix["rows"])


def replay(repetitions: int, product: Path | None, examples: Path | None) -> Json:
    with TemporaryDirectory(prefix="chart-platform-") as temporary:
        room = Path(temporary)
        repo = room / "catalogue"
        revision = make_repo(repo)
        commands = Commands(room / "commands")
        rows = {}
        for case in RECORDINGS:
            ports = OfflinePorts(commands, repo, revision, case)
            cold, warm = [], []
            rows_digest = ""
            for i in range(repetitions):
                workflow = ChartWorkflow(ports, now=lambda: NOW)
                start = perf_counter_ns()
                first = workflow.run_platform(ACTOR, ports.request)
                cold.append((perf_counter_ns() - start) / 1e6)
                start = perf_counter_ns()
                repeated = workflow.run_platform(ACTOR, ports.request)
                warm.append((perf_counter_ns() - start) / 1e6)
                assert first.canonical() == repeated.canonical()
                if not i:
                    ensure_answer(first, ports)
                    if examples is not None and case.model == "GF-M38":
                        examples.mkdir(exist_ok=True, parents=True)
                        for name, envelope in (("request", ports.request), ("reply", first)):
                            (examples / f"chart-platform-{name}.v1.json").write_bytes(envelope.canonical() + b"\n")
                        denied = PlatformChartReply(reply=refusal(ports.request, "scope_denied"))
                        (examples / "chart-platform-denied.v1.json").write_bytes(denied.canonical() + b"\n")
                else:
                    assert rows_digest == first.digest()
                rows_digest = first.digest()
            rows[case.model] = {
                "reply_digest": rows_digest,
                "accepted": repetitions,
                "calls": ports.calls,
                "cold": timings(cold),
                "replay": timings(warm),
                "ports": {name: timings(ms) for name, ms in ports.stage_ms.items()},
                "disabled_capabilities": capability_control(ports),
            }
        return {
            "integration": "mock",
            "qualifies": "nothing",
            "live_model_calls": 0,
            "model_tokens": 0,
            "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            // (1024 if sys.platform == "darwin" else 1),
            "fixture_revision": revision,
            "models": rows,
            "actual_cost_per_accepted_task": None,
            "product_audit": None if product is None else product_audit(commands, product),
        }


def timings(samples: list[float]) -> Json:
    tail = quantiles(samples, n=100, method="inclusive")[94] if len(samples) > 1 else samples[0]
    return {"samples": len(samples), "p50_ms": round(median(samples), 3), "p95_ms": round(tail, 3)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repetitions", type=int, default=2)
    parser.add_argument("--product", type=Path, help="optional read-only GeFi clone with the audited revision")
    parser.add_argument("--examples", type=Path, help="write one public synthetic request/reply pair")
    parser.add_argument("--require-wheel", action="store_true", help="refuse imports from a source checkout")
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    if args.require_wheel and not Path(gefi_model.__file__ or "").resolve().is_relative_to(Path(sys.prefix).resolve()):
        parser.error("install the wheel in a separate environment before running the rehearsal")
    print(json.dumps(replay(args.repetitions, args.product, args.examples), indent=2))


if __name__ == "__main__":
    main()
