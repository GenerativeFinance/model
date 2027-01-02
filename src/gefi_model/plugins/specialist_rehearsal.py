"""`gefi-model specialist-rehearsal`: one supervised question to the GF-M38 specialist on invented data.

This file joins the modules of several sessions, which the modules themselves must not do: the dated data store and its
rights (E), the router and the guarded inference session (A), the independent reference engine and the check of
explanations (D) and the run (F).

The backend is `disabled` unless somebody names one. `fixture` answers from a file with invented data and a scripted
model. `local` has no parts yet, so it says what is missing and ends. Nothing here falls back from one to another.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib
import io
import os
import resource
import secrets
import sys
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from importlib import resources
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference import contract
from gefi_model.adapters.inference.mock import MockBackend
from gefi_model.adapters.inference.profiling import approval, hardware, memory
from gefi_model.adapters.inference.profiling.canon import Refusal
from gefi_model.adapters.inference.session import Backend, Budget, InferenceSession
from gefi_model.canonical import canonical_bytes, digest, sha256_hex, strict_loads
from gefi_model.cli import emit, read_document
from gefi_model.config import Settings
from gefi_model.contracts import ContractRegistry, Integration
from gefi_model.contracts.chart import ChartEvidence, ChartQuestion, ChartView
from gefi_model.contracts.chart_explanation import ChartExplanation
from gefi_model.contracts.common import format_timestamp, parse_timestamp
from gefi_model.controller import chart_rehearsal
from gefi_model.controller import specialist_run as runs
from gefi_model.controller.chart_workflow import ChartReply, ChartRequest, PlatformChartReply
from gefi_model.controller.readiness import RunTimings, Sample, Stage
from gefi_model.controller.specialist_run import Found, RunStore, SpecialistTask
from gefi_model.errors import GefiModelError
from gefi_model.evaluation.claims import calculation_receipt
from gefi_model.evaluation.corporate import reference
from gefi_model.evaluation.derivation.oracles import second_oracle
from gefi_model.knowledge.contracts import Right, RightsDecision, SourceRevision
from gefi_model.knowledge.datasets import Access, DatasetStore
from gefi_model.knowledge.policy import AdmissionPolicy
from gefi_model.knowledge.research import ResearchStore
from gefi_model.knowledge.tabular import COLUMNS, FieldRule, TableRule, ViewRequest
from gefi_model.plugins import Command, Plugin
from gefi_model.routing import finance
from gefi_model.routing.finance_routers import RuleRouter

Json = dict[str, Any]
ASSET = "fixtures/gf-m38.json"
SCHEMA = "gefi.model.specialist-fixture.v1"
RULE = "gefi.model.explanation-score.v2"
"""The one version of the check whose verdicts are understood here."""
RUNWAY = "GF-M38/runway"
SHAPE: Mapping[str, tuple[str, ...]] = {
    "register": ("model", "version", "import_closure"),
    "profile": ("name", "operation", "wanted", "conclusions"),
    "policy": ("principal", "tenant", "purpose", "operation", "dataset", "withdrawn"),
    "model": ("model_id", "revision", "runtime", "data_classes", "cleared_until", "prompt"),
    "data": (
        "source", "dataset", "observed_at", "known_at", "received_at", "cutoff", "as_of", "usable_until", "cash",
        "max_age_days",
    ),
    "input": ("cash",),
    "reply": ("claims",),
}  # fmt: skip
NOTE = ("id", "text", "tenant", "available_at", "expires_at", "needed")
NEEDED_FOR_LOCAL = (
    ("approved_runtime_adapter", "workspace", "Connect the reviewed runtime and rights-checked evidence ports."),
    ("model_clearance", "session A", "An owner approves one exact model revision for this class of data."),
    ("host_evidence", "session B", "The host is measured and its isolation is proven."),
    ("product_engine", "session C", "The engine of the pinned product commit is available, not the reference."),
    ("data_rights", "session E", "Real rights exist for each source that the question needs."),
    ("scientific_review", "a person", "Somebody independent accepts the evaluation of engine and explanation."),
)


def fixture(path: Path | None = None) -> Json:
    if path is None:
        try:
            raw = resources.files("gefi_model.controller").joinpath(ASSET).read_bytes()
        except OSError:
            raise GefiModelError("package_asset_missing", f"the package has no {ASSET}") from None
    else:
        raw = read_document(str(path))
    bad = GefiModelError("fixture_malformed", "the fixture does not have the form of the packaged one")
    try:
        held = strict_loads(raw)
        if held["schema"] != SCHEMA or any(
            not isinstance(held[part], dict) or not set(names) <= held[part].keys() for part, names in SHAPE.items()
        ):
            raise bad
        notes = held["evidence"]
        if not isinstance(notes, list) or any(not isinstance(note, dict) or set(note) != set(NOTE) for note in notes):
            raise bad
        if not isinstance(held["known"], dict) or not held["known"] or not isinstance(held["input"]["cash"], dict):
            raise bad
        if len({note["id"] for note in notes}) != len(notes):
            raise bad
        for note in notes:
            if type(note["needed"]) is not bool:
                raise bad
            for name in ("available_at", "expires_at"):
                if format_timestamp(parse_timestamp(note[name])) != note[name]:
                    raise bad
        for name in ("product_sha", "question", "entity", "period", "currency", "as_of"):
            if not isinstance(held[name], str):
                raise bad
    except (GefiModelError, KeyError, TypeError, ValueError):
        raise bad from None
    return dict(held)


def engine_digest() -> str:
    """The program that calculates, byte for byte."""
    return hashlib.sha256(Path(str(reference.__file__)).read_bytes()).hexdigest()


def pins(held: Json) -> dict[str, str]:
    workload = {
        key: held[key]
        for key in (
            "profile",
            "register",
            "question",
            "entity",
            "period",
            "currency",
            "as_of",
            "data",
            "input",
            "known",
        )
    }
    workload["required_evidence"] = [[note["id"], note["needed"], note["available_at"]] for note in held["evidence"]]
    workload["oracle"] = second_oracle(RUNWAY).digest
    return {
        "profile": digest(workload),
        "engine": engine_digest(),
        "policy": digest(held["policy"]),
        "model": digest(held["model"]),
    }


def example(held: Json, run_key: str) -> SpecialistTask:
    """A task that fits the fixture. The digests are of what is installed now."""
    named = [{"name": note["id"], "digest": digest(note["text"])} for note in held["evidence"]]
    policy = held["policy"]
    return SpecialistTask.model_validate(
        {
            "run_key": run_key,
            "scope": {
                "query_id": "query-1",
                "tenant": policy["tenant"],
                "principal": policy["principal"],
                "purpose": policy["purpose"],
                "model_id": held["register"]["model"],
                "model_version": held["register"]["version"],
                "as_of": held["as_of"],
            },
            "product_sha": held["product_sha"],
            "question": held["question"],
            "entity": held["entity"],
            "period": held["period"],
            "currency": held["currency"],
            "specialist": held["profile"]["name"],
            "pins": [{"name": name, "digest": value} for name, value in sorted(pins(held).items())],
            "evidence": named,
            "budget": {
                "engine_calls": 1,
                "model_calls": 1,
                "model_tokens": 2_000,
                "output_bytes": 262_144,
                "wall_ms": 60_000,
            },
        },
        strict=False,
    )


GIB = memory.GIB
OUTPUT_TOKENS, CONTEXT_TOKENS, LONGEST_CALL_MS = 1_024, 4_096, 30_000


def scripted_session(held: Json, backend: Backend, folder: Path, tokens: int, wall_ms: int) -> InferenceSession:
    """Session A's session as it would run on a host. Machine, weights and approval are invented, no file is opened."""
    model, at = held["model"], held["as_of"]
    none = sha256_hex(b"no weights")
    rights = dict.fromkeys(("commercial_use", "redistribution", "training", "fine_tuning"), False)
    shape = {
        "total_params": 1, "active_params": 1, "layers": 1, "max_context_tokens": CONTEXT_TOKENS, "experts": None,
        "cache": [{"kind": "kv", "layers": 1, "kv_heads": 1, "head_dim": 1}],
    }  # fmt: skip
    entry = {
        "schema": "gefi.model.entry.v1", "model_id": model["model_id"], "revision": "0" * 40, "task": "chat",
        "format": "gguf", "quantization": {"scheme": "none", "bits_per_weight_milli": 4_000},
        "files": [{"path": "none.gguf", "sha256": none, "bytes": 1}], "architecture": shape,
        "license": {"status": "resolved", "spdx": "0BSD", "evidence_ref": "fixture", "expires_at": None},
        "rights": {"decision": "approved", "decision_ref": "fixture", "grants": {"local_inference": True, **rights}},
        "template_sha256": digest(model["prompt"]), "tokenizer_sha256": none,
        "conversion": {
            "source_repo": "fixture", "source_revision": "0" * 40, "tool": "none", "tool_version": "0",
        },
    }  # fmt: skip
    machine = hardware.declared(
        label="fixture", system_bytes=16 * GIB, chip="none", source="fixture",
        storage={"total_bytes": 10 * GIB, "free_bytes": 5 * GIB},
    )  # fmt: skip
    limit = min(wall_ms, LONGEST_CALL_MS)
    limits = {
        "context_tokens": CONTEXT_TOKENS, "max_output_tokens": OUTPUT_TOKENS, "max_concurrency": 1,
        "request_timeout_ms": limit, "load_timeout_ms": limit,
    }  # fmt: skip
    profile = approval.build(
        entry=entry, hardware=machine, limits=limits,
        memory_plan=memory.plan(
            shape, 1, machine, memory.workload(context_tokens=CONTEXT_TOKENS), files_present=True
        ),
        stop={
            "min_available_bytes": GIB, "max_swap_growth_bytes": GIB, "min_speed_limit_pct": 80, "refuse_level": "warn",
        },
        runtime={"kind": "mock", "version": "1", "artifact_sha256": none, "backend": "none"},
        approval={
            "approver": "fixture", "reference": "fixture", "approved_at": held["data"]["received_at"],
            "expires_at": format_timestamp(parse_timestamp(at) + timedelta(days=1)),
        },
    )  # fmt: skip
    places = [folder / "state", folder / "lock"]
    for place in places:
        place.mkdir(mode=0o700)
    return InferenceSession(
        profile=profile, entry=entry, hardware=machine, backend=backend, state_dir=places[0], lock_dir=places[1],
        revocations=lambda: {"schema": approval.REVOCATIONS_SCHEMA, "epoch": 1, "revoked": []},
        budget=Budget(calls=1, tokens=tokens, time_us=limit * 1_000), now=lambda: at, watch_seconds=0.05,
        sample=lambda: hardware.pressure("normal", 8 * GIB, 0, 100),
    )  # fmt: skip


class FixtureParts:
    """Real components of four sessions over invented data. The model is a script. integration: mock"""

    integration = Integration.MOCK

    def __init__(self, held: Json, backend: Backend | None = None) -> None:
        self.held = held
        text = canonical_bytes({"claims": held["reply"]["claims"]}).decode()
        self.backend = backend or MockBackend([{"text": text}])
        self.engine_calls = self.model_calls = 0

    def identity(self, task: SpecialistTask, now: str) -> Found:
        held, refused = self.held, []
        if task.specialist != held["profile"]["name"] or task.scope.model_id != held["register"]["model"]:
            refused.append("profile_unknown")
        elif task.scope.model_version != held["register"]["version"]:
            refused.append("version_not_current")
        if (
            held["register"]["model"],
            held["register"]["version"],
            held["profile"]["operation"],
            held["policy"]["operation"],
        ) != ("GF-M38", "runway-1.0.0", RUNWAY, "cash_runway"):
            refused.append("fixture_operation_unsupported")
        if task.product_sha != held["product_sha"]:
            refused.append("product_revision_changed")
        for field in ("entity", "period", "currency"):
            if getattr(task, field) != held[field]:
                refused.append(f"fixture_{field}_mismatch")
        if task.scope.as_of != held["as_of"]:
            refused.append("fixture_as_of_mismatch")
        if held["register"]["import_closure"] != "complete":
            refused.append("import_closure_incomplete")
        current = pins(held)
        refused += [
            f"{name}_changed" for name in ("engine", "model", "policy", "profile") if task.pin(name) != current[name]
        ]
        return Found({"register": digest(held["register"]), "fixture": digest(held), **current}, refused)

    def rights(self, task: SpecialistTask, now: str) -> Found:
        policy, model, refused = self.held["policy"], self.held["model"], []
        scope = task.scope
        if scope.tenant != policy["tenant"]:
            raise GefiModelError("tenant_not_permitted", "the data belongs to another tenant")
        if (scope.principal, scope.purpose) != (policy["principal"], policy["purpose"]):
            refused.append("principal_not_permitted")
        if "synthetic" not in model["data_classes"] or not now < model["cleared_until"]:
            refused.append("model_not_cleared")
        notes = {note["id"]: note for note in self.held["evidence"]}
        requested = {item.name for item in task.evidence}
        refused.extend(
            f"evidence_required:{name}" for name, note in notes.items() if note["needed"] and name not in requested
        )
        for item in task.evidence:
            note = notes.get(item.name)
            if note is None or digest(note["text"]) != item.digest:
                refused.append(f"evidence_unknown:{item.name}")
            elif note["tenant"] != scope.tenant:
                refused.append(f"evidence_of_another_tenant:{item.name}")
            elif item.name in policy["withdrawn"]:
                refused.append(f"evidence_withdrawn:{item.name}")
            elif note["available_at"] > min(now, scope.as_of):
                refused.append(f"evidence_not_available:{item.name}")
            elif not now < note["expires_at"]:
                refused.append(f"evidence_expired:{item.name}")
        if policy["dataset"] in policy["withdrawn"]:
            refused.append(f"evidence_withdrawn:{policy['dataset']}")
        if not now < self.held["data"]["usable_until"]:
            refused.append(f"evidence_expired:{policy['dataset']}")
        if self.held["data"]["cutoff"] > min(now, scope.as_of):
            refused.append("input_after_task_cutoff")
        if refused:
            return Found({}, refused)
        view, value = self._request(task)
        return Found(
            {
                "input_view": view,
                "request": digest(value),
                "evidence": digest([item.model_dump() for item in task.evidence]),
            }
        )

    def _opening(self) -> tuple[str, str]:
        """The opening cash out of session E's store: delivered, admitted, and read through a dated view."""
        data, policy = self.held["data"], self.held["policy"]
        at = {"now": data["received_at"]}
        people = AdmissionPolicy(
            policy["tenant"],
            "p1",
            producers=frozenset({"writer", "importer"}),
            verifiers=frozenset({"checker"}),
            reviewers=frozenset({"reviewer"}),
            rights_officers=frozenset({"rights-officer"}),
        )
        research = ResearchStore(":memory:", people, guard=None, clock=lambda: at["now"])
        store = None
        try:
            store = DatasetStore(":memory:", research, integration=Integration.MOCK)
            name, unit = data["dataset"], self.held["currency"]
            access = Access("importer", policy["tenant"], frozenset({policy["purpose"]}))
            rule = TableRule(
                contract="syn.balance.v1", fields=(FieldRule(name="cash", unit=unit, minimum="0"),), totals=()
            )
            store.define(name, tenant=access.tenant, rule=rule, purposes=access.purposes, owner="writer")
            row = [
                "r1", self.held["entity"], "cash", data["as_of"], data["cash"], unit, data["known_at"], "reported",
            ]  # fmt: skip
            text = io.StringIO()
            csv.writer(text).writerows([list(COLUMNS), row])
            raw = text.getvalue().encode()
            research.register_source(
                SourceRevision(
                    source_id=data["source"], system="fixture", alias="Invented balance", revision="r1",
                    content_sha256=sha256_hex(raw), observed_at=data["observed_at"], fresh_until=data["usable_until"],
                    registered_by="importer",
                )
            )  # fmt: skip
            for right in Right:
                research.decide_right(
                    RightsDecision(
                        source_id=data["source"], revision="r1", right=right, decision="granted",
                        basis="owner_statement", basis_digest=digest("invented"), decided_by="rights-officer",
                        decided_at=data["observed_at"], expires_at=data["usable_until"],
                    )
                )  # fmt: skip
            receipt = store.load(access, name, data["source"], "r1", raw)
            store.decide(
                receipt.delivery_id, reviewer="reviewer", decision="admit", quarantine_digest=receipt.quarantine_digest
            )
            at["now"] = self.held["as_of"]
            asked = ViewRequest(
                role="input", purpose=policy["purpose"], cutoff=data["cutoff"], basis="received",
                entities=(self.held["entity"],), fields=("cash",), periods=(data["as_of"],),
                max_age_days=data["max_age_days"],
            )  # fmt: skip
            view, _ = store.freeze(access, name, asked, "computation")
            found = [str(line.value) for line in store.open(access, view)]
            if len(found) != 1:
                raise GefiModelError("input_incomplete", "the view does not hold one opening balance")
            return view, found[0]
        finally:
            if store is not None:
                store.close()
            research.close()

    def selection(self, task: SpecialistTask, now: str) -> Found:
        policy, scope = self.held["policy"], task.scope
        entry = {
            "operation": policy["operation"], "kind": "calculation", "description": "How long the cash lasts.",
            "words": ["runway", "burn"], "examples": [self.held["question"]], "specialist": "gf-m38",
            "specialist_version": "1.0.0", "engine": "independent-reference", "engine_version": "1.0.0",
            "status": "rehearsal", "needs": ["entity", "period", "currency"], "inputs": {},
            "datasets": {policy["dataset"]: self.held["data"]["max_age_days"]},
            "limits": {"calls": 1, "milliseconds": 5_000, "microusd": 0},
        }  # fmt: skip
        query = {
            "contract": finance.QUERY_CONTRACT, "id": scope.query_id, "project": scope.tenant,
            "principal": scope.principal, "textDigest": sha256_hex(task.question.encode()), "entity": task.entity,
            "period": task.period, "currency": task.currency,
            "askedAt": int(parse_timestamp(scope.as_of).timestamp()) * 1000,
        }  # fmt: skip
        until = format_timestamp(parse_timestamp(scope.as_of) + timedelta(minutes=10))
        made = finance.route(
            finance.question(query, task.question), router=RuleRouter(),
            catalogue={"schema": finance.CATALOGUE_SCHEMA, "source": "Invented.", "entries": [entry]}, grants=self,
            vintages={policy["dataset"]: {"digest": digest(self.held["data"]), "as_of": self.held["data"]["cutoff"]}},
            now=scope.as_of, expires_at=until, proposed_by="session-inference",
        )  # fmt: skip
        refused = [] if made["state"] == "proposed" else [f"route_{made['state']}", *made["reasons"]]
        if not refused and task.question.casefold().split() != self.held["question"].casefold().split():
            refused = ["fixture_question_unsupported"]
        return Found({"route": made["digest"], "question": made["question_digest"]}, refused)

    # What the router asks

    def operation(self, project: str, principal: str, operation: str) -> bool:
        policy = self.held["policy"]
        return (project, principal, operation) == (policy["tenant"], policy["principal"], policy["operation"])

    def dataset(self, project: str, principal: str, dataset: str) -> bool:
        policy = self.held["policy"]
        return (project, principal, dataset) == (policy["tenant"], policy["principal"], policy["dataset"])

    # The two calls

    def _request(self, task: SpecialistTask) -> tuple[str, Json]:
        view, cash = self._opening()
        value = strict_loads(canonical_bytes(self.held["input"]))
        settings = value["cash"]
        if settings.get("currency") != task.currency:
            raise GefiModelError("input_currency_mismatch", "the runway input uses another currency")
        if value.get("sourceObservedOn") != self.held["data"]["as_of"]:
            raise GefiModelError("input_vintage_mismatch", "the runway input cites another data vintage")
        scale = settings.get("minorDigits")
        if type(scale) is not int or not 0 <= scale <= 6:
            raise GefiModelError("input_minor_digits_invalid", "the currency precision is invalid")
        minor = Fraction(cash) * 10**scale
        if minor.denominator != 1:
            raise GefiModelError(
                "input_cash_precision_invalid", "opening cash is not exact in the declared minor units"
            )
        settings["openingCashMinor"] = str(minor.numerator)
        return view, value

    def calculation(self, task: SpecialistTask, key: str) -> Found:
        view, value = self._request(task)
        self.engine_calls += 1
        answer = reference.answer("runway", value)
        if "error" in answer:
            return Found({}, [f"engine_refused:{answer['error']}"])
        wrong = [path for path, amount in self.held["known"].items() if _at(answer["value"], path) != amount]
        if wrong:
            return Found({}, [f"known_result_differs:{path}" for path in wrong])
        checked = independent_runway(value, answer["value"])
        receipt = calculation_receipt(
            engine="independent-reference", version=task.scope.model_version, source_digest=engine_digest(),
            operation=self.held["profile"]["operation"], value=value, answer=answer["value"],
            state="passed",
        )  # fmt: skip
        evidence = {"receipt": receipt["digest"], "input": receipt["input_digest"], "input_view": view, **checked}
        return Found(evidence, output=receipt)

    def inference(self, task: SpecialistTask, calculated: Any, key: str, tokens: int) -> Found:
        """One request to session A's guarded session. The script gives claims only. What they belong to is filled in
        here and never by a model."""
        model, notes = self.held["model"], {note["id"]: note["text"] for note in self.held["evidence"]}
        told = {
            "question": task.question, "calculation": calculated["answer"],
            "evidence": [{"id": item.name, "text": notes[item.name]} for item in task.evidence],
        }  # fmt: skip
        self.model_calls += 1
        with tempfile.TemporaryDirectory(prefix="gefi-rehearsal-") as folder:
            session = scripted_session(self.held, self.backend, Path(folder), tokens, task.budget.wall_ms)
            try:
                session.load()
                asked = contract.request(
                    [
                        {"role": "system", "content": model["prompt"]},
                        {"role": "user", "content": canonical_bytes(told).decode()},
                    ],
                    max_output_tokens=OUTPUT_TOKENS,
                )
                answer = session.generate(asked, max_total_tokens=tokens, data_class="public")  # invented data
            except Refusal as refusal:
                # What a call used that did not end is not known, so the session counts all that it had reserved.
                return Found({}, [refusal.reason], model_tokens=min(tokens, session.budget.spent["tokens"]))
            finally:
                session.unload()
        used = answer["usage"]["prompt_tokens"] + answer["usage"]["completion_tokens"]
        try:
            reply = strict_loads(answer["result"]["text"].encode())
        except (GefiModelError, KeyError):
            reply = None
        if not isinstance(reply, dict) or set(reply) != {"claims"} or not isinstance(reply["claims"], list):
            return Found({}, ["model_reply_malformed"], model_tokens=used)
        case = self._case(task, calculated)
        explained = {
            "schema": "gefi.model.explanation.v1", "case": case and case["digest"], "tenant": task.scope.tenant,
            "subject": {
                "name": model["model_id"], "revision": model["revision"], "prompt_digest": digest(model["prompt"]),
            },
            "engine_receipt": calculated["digest"], "operation": calculated["operation"],
            "engine_version": calculated["version"], "data_vintage": self.held["data"]["as_of"], "state": "answered",
            "reason": None, "claims": reply["claims"],
        }  # fmt: skip
        evidence = {
            "explanation": digest(explained), "model": digest(model), "prompt": digest(model["prompt"]),
            "approval": answer["profile_digest"], "request": digest(asked),
        }  # fmt: skip
        return Found(evidence, (), (), explained, used)

    # Session D's check. Without it no explanation is shown.

    def _checker(self) -> Any:
        try:
            checker: Any = importlib.import_module("gefi_model.evaluation.explanation")
        except ModuleNotFoundError as error:
            if error.name != "gefi_model.evaluation.explanation":
                raise
            return None
        if getattr(checker, "RULE", None) != RULE:
            raise GefiModelError("validator_version_unknown", "the check of explanations has another version")
        return checker

    def _case(self, task: SpecialistTask, calculated: Any) -> Json | None:
        checker = self._checker()
        if checker is None:
            return None
        chosen = {item.name for item in task.evidence}
        profile = self.held["profile"]
        made: Json = checker.case(
            case_id=task.scope.query_id, family="runway", tenant=task.scope.tenant, receipt=calculated,
            data_vintage=self.held["data"]["as_of"], wanted=profile["wanted"], conclusions=profile["conclusions"],
            evidence=[
                {"id": n["id"], "digest": digest(n["text"]), **{k: n[k] for k in NOTE if k not in ("id", "text")}}
                for n in self.held["evidence"]
                if n["id"] in chosen
            ],
        )  # fmt: skip
        return made

    def explanation(self, task: SpecialistTask, calculated: Any, explained: Any, now: str) -> Found:
        checker, case = self._checker(), self._case(task, calculated)
        if checker is None or case is None:
            return Found({}, (), ["validator_missing"])
        world = checker.World(
            now=now, receipts={calculated["digest"]: calculated},
            texts={note["id"]: note["text"] for note in self.held["evidence"]},
            revoked=frozenset(self.held["policy"]["withdrawn"]),
        )  # fmt: skip
        verdict = checker.judge(case, explained, world)
        evidence = {"verdict": verdict["digest"], "rule": digest(verdict["rule"])}
        if verdict["explanation"] != digest(explained) or verdict["engine_receipt"] != calculated["digest"]:
            return Found(evidence, (), ["verdict_of_another_explanation"])
        why = [] if verdict["state"] == "accepted" else [f"explanation_rejected:{verdict['state']}"]
        why += [f"explanation_rejected:{found['code']}" for found in verdict["findings"]]
        why += ["explanation_needs_a_reader"] if verdict["counts"]["unread_texts"] else []
        return Found(evidence, (), why)


def _financial_output(answer: Json) -> Json:
    """Compare all financial fields, using a single exact representation of the static ratio."""
    view = {
        key: value
        for key, value in answer.items()
        if key not in ("assurance", "staticRunwayBasis", "alertDeliveryStatus")
    }
    projection = {key: value for key, value in view["projection"].items() if key not in ("method", "numericsVersion")}
    static = projection["staticRunway"]
    if static["status"] == "finite":
        numerator, denominator = static["numerator"], static["denominator"]
        if not isinstance(numerator, str) or not isinstance(denominator, str) or int(denominator) <= 0:
            raise ValueError("invalid ratio")
        ratio = Fraction(int(numerator), int(denominator))
        projection["staticRunway"] = {
            **static,
            "numerator": str(ratio.numerator),
            "denominator": str(ratio.denominator),
        }
    return {**view, "projection": projection}


def independent_runway(value: Json, observed: Json) -> dict[str, str]:
    """Require agreement with Session D's independent derivation before forwarding a result."""
    oracle = second_oracle(RUNWAY)
    expected = oracle.answer(value)
    try:
        check = digest(_financial_output(expected["value"]))
        if digest(_financial_output(observed)) == check:
            return {"calculation_oracle": oracle.digest, "verified_financial_output": check}
    except (GefiModelError, KeyError, TypeError, ValueError, ZeroDivisionError):
        pass
    raise GefiModelError("independent_calculation_disagrees", "the runway calculation failed independent verification")


def _at(value: Any, path: str) -> Any:
    for part in path.split("."):
        value = value[int(part)] if isinstance(value, list) else value.get(part)
    return value


# ---------------------------------------------------------------- the command


def _now() -> str:
    return format_timestamp(datetime.now(UTC))


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--store", type=Path, help="private file of the runs (default: in the state folder)")
    actions = parser.add_subparsers(dest="action", required=True)
    made = actions.add_parser("example", help="print a task that fits the fixture")
    made.add_argument("run_key")
    made.add_argument("--fixture", type=Path)
    grant = actions.add_parser("authorize", help="an operator allows one start of one task")
    grant.add_argument("task", help="task document, or - for stdin")
    grant.add_argument("--operator", required=True)
    grant.add_argument("--minutes", type=int, default=15)
    start = actions.add_parser("run", help="start a run, or go on with one that was interrupted")
    start.add_argument("task", help="task document, or - for stdin")
    start.add_argument("--grant", default="", help="digest that `authorize` printed")
    start.add_argument("--backend", choices=("disabled", "fixture", "local"), default="disabled")
    start.add_argument("--fixture", type=Path, help="another fixture than the packaged one")
    start.add_argument("--answer", type=Path, help="new private file for the answer; without it no amount is shown")
    start.add_argument("--summary", type=Path, help="new private file for the analyst-readable runway summary")
    start.add_argument(
        "--timings", type=Path, help="new private file for the times, for `specialist-readiness timings`"
    )
    for name, text in (
        ("show", "the record of a run that ended, or how far it came"),
        ("cancel", "end a run before its next step"),
    ):
        actions.add_parser(name, help=text).add_argument("run_key")
    actions.add_parser("revoke", help="take an authorization back").add_argument("grant")
    actions.add_parser("disable", help="switch all specialist runs off")
    actions.add_parser("enable", help="switch specialist runs on again")


def _task(name: str) -> SpecialistTask:
    found = ContractRegistry((SpecialistTask,)).parse(read_document(name))
    if not isinstance(found, SpecialistTask):
        raise GefiModelError("task_unexpected", "this is no task for a specialist")
    return found


def _write_private(path: Path, value: bytes) -> None:
    handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(handle, "wb") as out:
        out.write(value)


def runway_summary(answer: Json) -> str:
    """Render exact amounts and dates from a delivered, independently checked rehearsal answer."""
    receipt = answer["calculation"]
    calculated = receipt["answer"]
    projection = calculated["projection"]
    units = {name: projection[name] for name in ("currency", "minorDigits")}

    def amount(value: str) -> str:
        return reference.display({**units, "amountMinor": value})

    static = projection["staticRunway"]
    ratio = (
        str(Fraction(int(static["numerator"]), int(static["denominator"]))) if static["status"] == "finite" else None
    )
    lines = [
        "GF-M38 runway rehearsal · synthetic inputs",
        f"Calculation receipt: {receipt['digest']}",
        f"Balance observed: {calculated['dataFreshness']['sourceObservedOn']}",
        f"Funding scenario: {calculated['fundingScenarioId']}",
        f"Opening cash: {amount(projection['points'][0]['closingMinor'])}",
        f"Horizon closing cash: {amount(projection['points'][-1]['closingMinor'])}",
        f"Base monthly net burn: {amount(projection['currentNetBurnMinor'])}",
        f"Static runway on base recurring flows: {ratio + ' months' if ratio is not None else 'unbounded'}",
        "Zero cash: " + (projection["zeroCashCrossing"]["date"] or "not reached within the horizon"),
        "Below threshold: " + (projection["thresholdCrossing"]["date"] or "not observed within the horizon"),
        "",
        "Period start\tEnd (exclusive)\tOpening\tInflows\tOutflows\tClosing",
    ]
    for row in projection["periods"]:
        parts = [row["startDate"], row["endExclusive"]]
        parts.extend(amount(row[name]) for name in ("openingMinor", "inflowsMinor", "outflowsMinor", "closingMinor"))
        lines.append("\t".join(parts))
    explained = answer["explanation"]
    lines += [
        "",
        "Explanation: independently checked fixture claims." if explained else "Explanation: calculation only.",
    ]
    if explained:
        for claim in explained["claims"]:
            if claim["kind"] == "citation":
                lines.append(f"Evidence: {claim['evidence']} (characters {claim['start']}-{claim['end']})")
    lines.append(
        "The projection is conditional on the pinned inputs. A sensitivity requires a separately reviewed scenario."
    )
    return "\n".join(lines) + "\n"


STAGE: Mapping[str, Stage] = {
    "identity": "retrieval", "rights": "retrieval", "selection": "tool", "calculation": "tool",
    "inference": "inference", "explanation": "reviewer",
}  # fmt: skip


def timings(run_key: str, stage_ms: Mapping[str, int], integration: Integration) -> RunTimings:
    """The steps follow each other, so each one begins where the last one ended. Breaks between two starts are left out.

    Nobody accepted anything and no price is known, so both are null and not zero.
    """
    at, samples = 0, []
    for step, spent in stage_ms.items():
        samples.append(
            Sample(stage=STAGE[step], basis="measured", begin_ms=at, end_ms=at + spent, peak_memory_kib=None)
        )
        at += spent
    return RunTimings(
        run_key=run_key, producer="specialist-rehearsal", integration=integration, samples=tuple(samples),
        accepted=None, cost_microusd=None,
    )  # fmt: skip


def _refusal(code: str, **more: Any) -> int:
    emit({"ok": False, "outcome": "unavailable", "why": runs.explain([code]), "calls": 0, **more})
    return 1


def _run(args: argparse.Namespace, settings: Settings) -> int:
    if args.action == "example":
        emit(example(fixture(args.fixture), args.run_key).to_wire())
        return 0
    if args.action == "run":
        # Decided before anything is opened, so a refusal leaves no file behind.
        if args.backend == "disabled":
            return _refusal("specialist_backend_disabled")
        if args.backend == "local":
            missing = [{"needs": need, "from": who, "what": what} for need, who, what in NEEDED_FOR_LOCAL]
            return _refusal("specialist_backend_unavailable", missing=missing)
        targets = [os.path.abspath(path) for path in (args.answer, args.summary, args.timings) if path is not None]
        if len(set(targets)) != len(targets) or any(os.path.lexists(path) for path in targets):
            raise GefiModelError("answer_file_exists", "outputs require distinct new files")
        task, held = _task(args.task), fixture(args.fixture)
    elif args.action == "authorize":
        task = _task(args.task)
        if args.operator not in settings.operators:
            raise GefiModelError("operator_unknown", "the configuration does not name this operator")
        if not 1 <= args.minutes * 60 <= runs.MAX_GRANT_SECONDS:
            raise GefiModelError("grant_too_long", "an authorization lasts from one minute to a day")
    store = RunStore(args.store or settings.state_dir / "specialist-runs.sqlite3")
    try:
        if args.action == "run":
            return _perform(args, store, task, FixtureParts(held))
        if args.action == "authorize":
            until = format_timestamp(datetime.now(UTC) + timedelta(minutes=args.minutes))
            grant = store.authorize(task, args.operator, _now(), until, secrets.token_hex(16))
            emit({"grant": grant, "task": task.digest(), "expires": until, "starts": 1})
        elif args.action == "show":
            emit(_show(store, args.run_key))
        elif args.action == "cancel":
            store.cancel(args.run_key)
            emit({"cancelled": args.run_key})
        elif args.action == "revoke":
            store.revoke(args.grant)
            emit({"revoked": args.grant})
        else:
            store.disable(args.action == "disable")
            emit({"specialist_runs": f"{args.action}d"})
        return 0
    finally:
        store.close()


def _perform(args: argparse.Namespace, store: RunStore, task: SpecialistTask, parts: FixtureParts) -> int:
    try:
        done = runs.perform(store, task, args.grant, parts, now=_now)
    except GefiModelError as error:
        going = isinstance(error, runs.Interrupted)
        emit(
            {
                "ok": False,
                "outcome": "interrupted" if going else "unavailable",
                "why": runs.explain([error.code]),
                "calls": parts.engine_calls + parts.model_calls,
            }
        )
        return 1
    written = summarized = False
    if args.summary is not None and done.answer is not None:
        content = runway_summary(done.answer).encode()
        if len(content) > task.budget.output_bytes:
            raise GefiModelError("summary_output_too_large", "the analyst summary exceeds the task byte limit")
        _write_private(args.summary, content)
        summarized = True
    if args.answer is not None and done.answer is not None:
        _write_private(args.answer, canonical_bytes(done.answer))
        written = True
    if args.timings is not None and not done.repeated:
        _write_private(args.timings, canonical_bytes(timings(task.run_key, done.stage_ms, parts.integration).to_wire()))
    record = done.record
    reasons = [reason for step in record.steps for reason in (*step.refused, *step.unavailable)]
    emit(
        {
            "ok": record.outcome != "refused",
            "run": record.to_wire(),
            "record_digest": record.digest(),
            "why": runs.explain(reasons),
            "answer_written": written,
            "summary_written": summarized,
            "repeated": done.repeated,
            "starts": done.attempts,
            # These differ from run to run, so they are no part of the record. Amounts of money are unknown here.
            "measured": {
                "stage_ms": dict(done.stage_ms),
                "peak_memory_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                // (1024 if sys.platform == "darwin" else 1),
                "cost": "unavailable",
            },
        }
    )
    return 0 if record.outcome != "refused" else 1


def _show(store: RunStore, run_key: str) -> Json:
    events, record = store.status(run_key)
    if record is not None:
        return {"ended": True, "run": record}
    return {"ended": False, "steps": [{"step": event.step, "state": event.state} for event in events]}


CHART_CONTRACTS = (ChartQuestion, ChartView, ChartEvidence, ChartExplanation)
CHART_FIXTURES = ("gf-m04", "gf-m38")


def _chart_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("model", choices=CHART_FIXTURES)


def _chart_fixture(args: argparse.Namespace, settings: Settings) -> int:
    asset = resources.files("gefi_model.controller").joinpath("fixtures", f"chart-{args.model}.json")
    try:
        held = strict_loads(asset.read_bytes())
    except OSError:
        raise GefiModelError("package_asset_missing", "the package has no chart fixture for this model") from None
    emit(held)
    return 0


PLUGIN = Plugin(
    name="specialist-rehearsal",
    owner="workspace",
    contracts=(*runs.SPECIALIST_CONTRACTS, *CHART_CONTRACTS, ChartRequest, ChartReply, PlatformChartReply),
    commands=(
        Command("explain-chart", "explain a pinned chart selection", chart_rehearsal.arguments, chart_rehearsal.run),
        Command("chart-fixture", "print a synthetic chart contract example", _chart_arguments, _chart_fixture),
        Command("specialist-rehearsal", "one supervised question to a specialist, on invented data", _arguments, _run),
    ),
)
