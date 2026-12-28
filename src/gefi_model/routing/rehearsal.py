"""The specialist runtime with scripted models, for whoever has to work with its results: `RehearsalHost`.

Everything is the real thing except the model. The runtime, the guarded sessions, their approvals, receipts, locks and
budgets run as they would on a host. The machine, the model file and the approval are invented, no file is opened, and
the runtime only accepts it as a rehearsal. So a result carries `integration: mock` and can qualify nothing.

`choose` here says which scripted route is asked, and claims no evidence for it. `examples` runs one scenario for every
way in which a request can end and gives the request with its result, as a fixture for other programs.
"""

from __future__ import annotations

import hashlib
import itertools
import os
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference.mock import MockBackend
from gefi_model.adapters.inference.profiling import approval, hardware, memory
from gefi_model.adapters.inference.profiling.canon import Record, Refusal, digest, seal
from gefi_model.adapters.inference.session import Budget, InferenceSession
from gefi_model.routing import engine, runtime, select, specialists

SCHEMA = "gefi.model.specialist-runtime-examples.v1"
NOW = "2026-12-24T12:00:00Z"
GIB = memory.GIB
WINDOW = {"approved_at": "2026-12-01T00:00:00Z", "expires_at": "2027-01-31T00:00:00Z"}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class Clock:
    """Time that only the scripted models move, so that every run gives the same record."""

    def __init__(self) -> None:
        self.us = 0

    def advance(self, us: int) -> None:
        self.us += us

    def __call__(self) -> int:
        return self.us


def _entry(name: str, task: str = "chat") -> Record:
    grants = dict.fromkeys(("commercial_use", "redistribution", "training", "fine_tuning"), False)
    return {
        "schema": "gefi.model.entry.v1",
        "model_id": f"rehearsal-{name}",
        "revision": "0" * 40,
        "task": task,
        "format": "gguf",
        "quantization": {"scheme": "none", "bits_per_weight_milli": 4500},
        "files": [{"path": "rehearsal.gguf", "sha256": _sha(name), "bytes": 4 * GIB}],
        "architecture": {
            "total_params": 8 * 10**9,
            "active_params": 8 * 10**9,
            "layers": 32,
            "max_context_tokens": 32768,
            "experts": None,
            "cache": [{"kind": "kv", "layers": 32, "kv_heads": 8, "head_dim": 128}],
        },
        "license": {"status": "resolved", "spdx": "0BSD", "evidence_ref": "rehearsal", "expires_at": None},
        "rights": {"decision": "approved", "decision_ref": "rehearsal", "grants": {"local_inference": True, **grants}},
        "template_sha256": _sha("rehearsal-template"),
        "tokenizer_sha256": _sha("rehearsal-tokenizer"),
        "conversion": {"source_repo": "rehearsal", "source_revision": "0" * 40, "tool": "none", "tool_version": "0"},
    }


def scripted_session(
    folder: Path, name: str, backend: MockBackend, clock: Clock, task: str = "chat", budget: Budget | None = None
) -> InferenceSession:
    model = _entry(name, task)
    machine = hardware.declared(
        label="rehearsal",
        system_bytes=64 * GIB,
        chip="none",
        source="fixture",
        storage={"total_bytes": 500 * GIB, "free_bytes": 200 * GIB},
    )
    limits = {
        "context_tokens": 8192,
        "max_output_tokens": 2048,
        "max_concurrency": 1,
        "request_timeout_ms": 5000,
        "load_timeout_ms": 5000,
    }
    plan = memory.plan(
        model["architecture"], 4 * GIB, machine, memory.workload(context_tokens=8192), files_present=True
    )
    profile = approval.build(
        entry=model,
        hardware=machine,
        memory_plan=plan,
        limits=limits,
        stop={
            "min_available_bytes": GIB,
            "max_swap_growth_bytes": GIB,
            "min_speed_limit_pct": 80,
            "refuse_level": "warn",
        },
        runtime={"kind": "mock", "version": "1", "artifact_sha256": _sha("rehearsal"), "backend": "none"},
        approval={"approver": "rehearsal", "reference": "rehearsal", **WINDOW},
    )
    places = []
    for part in ("state", "lock"):
        place = folder / f"{name}-{part}"
        place.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(place, 0o700)
        places.append(place)
    return InferenceSession(
        profile=profile,
        entry=model,
        hardware=machine,
        revocations=lambda: {"schema": approval.REVOCATIONS_SCHEMA, "epoch": 1, "revoked": []},
        backend=backend,
        budget=budget or Budget(calls=10**6, tokens=10**9, time_us=10**15),
        state_dir=places[0],
        lock_dir=places[1],
        sample=lambda: hardware.pressure("normal", 40 * GIB, 0, 100),
        now=lambda: NOW,
        clock_us=clock,
        watch_seconds=0.05,
    )


class RehearsalHost:
    """`scripts` maps a route name to the replies of its model, see `MockBackend`, or to a backend of your own. The
    routes are asked in the order of the mapping. `calculations` are the registered ones."""

    def __init__(
        self,
        state_dir: Path,
        bindings: Mapping[tuple[str, str], Record],
        scripts: Mapping[str, Sequence[Any] | MockBackend],
        *,
        calculations: Sequence[str] = (),
        **options: Any,
    ) -> None:
        self.clock, self.calculations = Clock(), list(calculations)
        self.sessions = {
            name: scripted_session(
                Path(state_dir),
                name,
                script if isinstance(script, MockBackend) else MockBackend(script, clock=self.clock),
                self.clock,
            )
            for name, script in scripts.items()
        }
        count = itertools.count(1)
        self.runtime = runtime.SpecialistRuntime(
            bindings,
            choose=self._choose,
            connect=self._connect,
            now=lambda: NOW,
            rehearsal=True,
            **{"clock_us": self.clock, "new_name": lambda: f"rehearsal-{next(count)}", **options},
        )

    def _choose(self, job: Record, demand: Record, latency: int | None) -> Record:
        engine.validate_task(job)
        names = [] if demand["numeric_result"] else list(self.sessions)[: select.MAX_ATTEMPTS]
        found = self.calculations[0] if demand["numeric_result"] and len(self.calculations) == 1 else None
        why = [] if names or found else ["calculation:not_registered" if demand["numeric_result"] else "no_routes"]
        return seal(
            {
                "schema": select.SCHEMA,
                "at": NOW,
                "status": "model" if names else "calculation" if found else "abstain",
                "routes": names,
                "calculation": found,
                "abstention": why,
                "considered": [
                    {
                        "route_id": name,
                        "profile_digest": session.profile["digest"],
                        "eligible": True,
                        "reasons": ["rehearsal"],
                    }
                    for name, session in self.sessions.items()
                ],
                "latency_limit_us": latency,
                "history_digest": digest("gefi.model.route-outcomes.v1", []),
                "task_digest": digest(engine.TASK_SCHEMA, job),
                "decision_digest": None,
                "demand_digest": demand["digest"],
                "capability_digests": [],
            }
        )

    @contextmanager
    def _connect(self, name: str) -> Iterator[Any]:
        session = self.sessions[name]
        if session.loaded is None:
            session.load()
        try:
            yield session
        finally:
            session.unload()


# Examples


def _tool(name: str, **properties: Record) -> Record:
    return {
        "name": name,
        "description": "Rehearsal only.",
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": sorted(properties),
            "properties": properties,
        },
    }


TEXT = {"type": "string", "maxLength": 2000}
TOOLS = {
    "propose_patch": _tool(
        "propose_patch",
        files={
            "type": "array",
            "maxItems": 20,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["path", "text"],
                "properties": {"path": {"type": "string", "maxLength": 200}, "text": TEXT},
            },
        },
    ),
    "propose_calculation": _tool(
        "propose_calculation",
        operation={"type": "string", "enum": ["cash_runway"]},
        amount={"type": "integer"},
    ),
}
PATCH = {
    "calls": [{"name": "propose_patch", "arguments": {"files": [{"path": "app.ts", "text": "const a: number = 1"}]}}]
}
BROKEN = {"text": "half an answer", "refuse": "transport_interrupted"}


def _calculation(amount: int) -> Record:
    return {"calls": [{"name": "propose_calculation", "arguments": {"operation": "cash_runway", "amount": amount}}]}


def _claims(text: str, source: str) -> Record:
    return {"text": f'{{"claims":[{{"text":"{text}","sources":["{source}"]}}]}}'}


def _sources(binding: Record) -> list[Record]:
    """One short invented source of every kind that the specialist has to have, or that it could quote."""
    return [
        specialists.source(
            f"{kind}-1",
            kind,
            f"Invented {kind}. Costs were 120 per month." if binding["figures"] != "free" else f"Invented {kind}.",
            project="rehearsal",
            data_class="internal",
            as_of=NOW,
        )
        for kind, spec in sorted(binding["knowledge"].items())
        if spec["required"] or binding["output"] == "claims"
    ]


# name, specialist, text, replies of the first and of the second model, further options of the request and of the run
Scenario = tuple[str, str, str, Sequence[Any], Sequence[Any], Record, Record]
OK: Record = {"text": "The type is wider than the caller expects."}
SCENARIOS: tuple[Scenario, ...] = (
    ("general-text", "engineering-general", "How do the services fit together?", [OK], [], {}, {}),
    ("typescript-patch", "typescript-engineer", "Fix the type.", [PATCH], [], {"tools": ["propose_patch"]}, {}),
    ("python-quant-patch", "python-quant-engineer", "Fix it.", [PATCH], [], {"tools": ["propose_patch"]}, {}),
    ("rust-patch", "rust-engineer", "Fix it.", [PATCH], [], {"tools": ["propose_patch"]}, {}),
    ("infrastructure-text", "infrastructure-analyst", "Why does the job fail?", [OK], [], {}, {}),
    ("finance-draft", "finance-general", "What does runway mean?", [{"text": "How long the cash lasts."}], [], {}, {}),
    ("finance-figure-asked", "finance-general", "How long does our cash last?", [], [], {"numeric_result": True}, {}),
    ("finance-figure-invented", "finance-general", "Explain runway.", [{"text": "It is 14 months."}], [], {}, {}),
    ("research-claim", "finance-research", "What were the costs?", [], [], {}, {}),
    ("model-proposal", "financial-model-template", "Costs are 120.", [_calculation(120)], [], {}, {}),
    ("model-input-invented", "financial-model-template", "Costs are 120.", [_calculation(77)], [], {}, {}),
    ("knowledge-missing", "typescript-engineer", "Fix the type.", [OK], [], {"sources": []}, {}),
    ("tool-not-granted", "typescript-engineer", "Fix the type.", [PATCH], [], {}, {}),
    ("second-model-answers", "typescript-engineer", "Why?", [BROKEN], [OK], {}, {}),
    ("same-model-again", "typescript-engineer", "Why?", [BROKEN, OK], [], {}, {"retries": 1}),
    ("every-model-fails", "typescript-engineer", "Why?", [BROKEN], [{"text": " "}], {}, {}),
    ("allowance-spent", "typescript-engineer", "Why?", [OK], [], {}, {"within": {"max_total_tokens": 20}}),
    ("stopped", "typescript-engineer", "Why?", [OK], [], {}, {"stopped": True}),
)


def example(state_dir: Path, bindings: Mapping[tuple[str, str], Record], scenario: Scenario) -> Record:
    name, specialist, text, first, second, asks, runs = scenario
    binding = next((item for (found, _), item in bindings.items() if found == specialist), None)
    if binding is None:
        raise Refusal("specialist_unknown")
    sources = _sources(binding)
    if specialist == "finance-research":
        first = [_claims("Costs were 120 per month.", sources[0]["source_id"])]
    wanted = {"tools": ["propose_calculation"] if binding["output"] == "tool" else [], **asks}
    asked = specialists.request(
        binding,
        text,
        **{
            "request_id": name,
            "project": "rehearsal",
            "data_class": "internal",
            "facts": runtime.EASIEST,
            "sources": sources,
            **wanted,
            "tools": [TOOLS[tool] for tool in wanted["tools"]],
        },
    )
    scripts = {"first": first, **({"second": second} if second else {})}
    host = RehearsalHost(
        state_dir / name, bindings, scripts, calculations=["cash_runway"], retries=runs.get("retries", 0)
    )
    stop = runtime.Cancel()
    if runs.get("stopped"):
        stop()
    result = host.runtime.run(asked, cancel=stop, within=runs.get("within"))
    runtime.verify(result, asked, binding)
    return {"name": name, "request": asked, "options": runs, "result": result}


def examples(state_dir: Path, bindings: Mapping[tuple[str, str], Record], only: Callable[[str], bool] = bool) -> Record:
    return seal(
        {
            "schema": SCHEMA,
            "note": "Invented requests, scripted answers. They show the form of a result and nothing about a model.",
            "integration": "mock",
            "result_schema": runtime.SCHEMA,
            "examples": [example(state_dir, bindings, item) for item in SCENARIOS if only(item[0])],
        }
    )
