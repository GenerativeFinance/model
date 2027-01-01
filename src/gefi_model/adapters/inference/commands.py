"""`gefi-model inference ...`: observe a host, describe files, estimate, measure and run the two experiments.

No command downloads anything, reaches the network or contacts a hosted model. Only `measure` and `capabilities` start a
runtime, and only for a profile that a person has approved. No command approves a machine or a model.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference import qualify
from gefi_model.adapters.inference.capacity import compare, fleet, reliability
from gefi_model.adapters.inference.capacity.history import compare as compare_history
from gefi_model.adapters.inference.clearance import DATA_CLASSES
from gefi_model.adapters.inference.contract import request
from gefi_model.adapters.inference.llama_cpp import LlamaCppBackend
from gefi_model.adapters.inference.mlx import MlxBackend
from gefi_model.adapters.inference.profiling import approval, hardware, hosting, matrix, measure, memory, models
from gefi_model.adapters.inference.profiling.canon import Record, Refusal, digest, strict_loads, when
from gefi_model.adapters.inference.session import Backend, Budget, InferenceSession, host_lock_directory
from gefi_model.config import Settings
from gefi_model.contracts.common import format_timestamp
from gefi_model.routing import (
    dispatch,
    experiment,
    finance_eval,
    finance_scenarios,
    finance_variants,
    institutional_eval,
    receipt_examples,
    rehearsal,
    retrieval,
    specialists,
)
from gefi_model.routing.whole_question import WholeQuestionRouter

DAY_US = 86_400 * 10**6


def _now() -> str:
    return format_timestamp(datetime.now(UTC))


def _read(path: Path) -> Any:
    try:
        return strict_loads(path.read_bytes())
    except OSError as error:
        raise Refusal(f"file_unreadable:{path.name}") from error


def _finish(value: Any, out: Path | None) -> int:
    text = json.dumps(value, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    if out is None:
        sys.stdout.write(text)
    else:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        sys.stdout.write(json.dumps({"written": str(out), "digest": value.get("digest")}) + "\n")
    return 0


def _backend(args: argparse.Namespace, profile: Record) -> Backend:
    if profile["runtime"]["kind"] == "llama_cpp" and args.executable:
        return LlamaCppBackend(models_dir=args.models_dir, executable=args.executable, runtime_dir=args.state_dir)
    if profile["runtime"]["kind"] == "mlx" and args.python:

        def installed() -> str:
            return str(hardware.mlx_runtime(args.python)["artifact_sha256"])

        return MlxBackend(
            python=args.python, models_dir=args.models_dir, artifact_check=installed, runtime_dir=args.state_dir
        )
    raise Refusal("runtime_not_given_for_profile")


def _host(args: argparse.Namespace) -> Record:
    # MLX is looked up where it will run, not in the environment of this command.
    runtimes = hardware.discover_runtimes(mlx_python=args.python) if args.python else None
    return hardware.probe(args.models_dir, label=args.label, runtimes=runtimes)


def _session(args: argparse.Namespace, calls: int) -> InferenceSession:
    profile = _read(args.profile)
    return InferenceSession(
        profile=profile,
        entry=_read(args.entry),
        hardware=_host(args),
        revocations=lambda: _read(args.revocations),
        backend=_backend(args, profile),
        budget=Budget(calls=calls, tokens=10**9, time_us=DAY_US),
        state_dir=args.state_dir,
        sample=hardware.sample_pressure,
        now=_now,
        models_dir=args.models_dir,
        clearance=lambda: None if args.clearance is None else _read(args.clearance),
    )


def _diagnose(args: argparse.Namespace) -> Record:
    return qualify.diagnose(
        profile=_read(args.profile),
        entry=_read(args.entry),
        host=_host(args),
        revocations=_read(args.revocations),
        now=_now(),
        models_dir=args.models_dir,
        executable=args.executable,
        python=args.python,
        state_dir=args.state_dir,
        lock_dir=host_lock_directory(),
        clearance=None if args.clearance is None else _read(args.clearance),
        data_classes=[args.data_class or DATA_CLASSES[-1]],
        sample=hardware.sample_pressure,
        hash_weights=not args.skip_hashes,
    )


def _measure(args: argparse.Namespace) -> Record:
    session = _session(args, measure.PROTOCOL["max_requests"])
    prompts = [
        request([{"role": "user", "content": item["prompt"]}], max_output_tokens=item["max_output_tokens"])
        for item in _read(args.requests)
    ]
    return measure.run(
        session,
        profile=session.profile,
        hardware=session.hardware,
        requests=prompts,
        clock_us=session.clock_us,
        sample=hardware.sample_pressure,
        observed_at=_now(),
        source_revision=args.source_revision,
        data_class=args.data_class,
    )


def _files(root: Path) -> Record:
    """Exact names, sizes and digests for a model entry. Reads local files only."""
    paths = sorted(p for p in root.rglob("*") if p.is_file())
    if not paths:
        raise Refusal("model_directory_empty")
    files = [
        {"path": p.relative_to(root).as_posix(), "sha256": hardware.sha256_file(p), "bytes": p.stat().st_size}
        for p in paths
    ]
    return {"files": files, "total_bytes": sum(int(str(item["bytes"])) for item in files)}


def _experiment(args: argparse.Namespace) -> Record:
    if args.replay is not None:
        return experiment.build(_read(args.replay))
    if args.source_revision is None:
        raise Refusal("source_revision_invalid")
    now = _now()
    source = finance_scenarios.experiment_input(
        _read(args.catalogue),
        _read(args.cases),
        # The rules of the check that every vote passes: this package's own code at the stated revision.
        bound={"policy": digest("gefi.model.finance-scenario-policy.v1", finance_scenarios.policy())},
        families=args.families,
        source_revision=args.source_revision,
        measured_at=now,
        expires_at=format_timestamp(when(now) + timedelta(days=30)),
    )
    made = experiment.build(source)
    if args.input_out is not None:
        _finish(source, args.input_out)
    return made


def _retrieval(args: argparse.Namespace, settings: Settings) -> Record:
    if settings.product_repo is None:
        raise Refusal("product_repo_not_configured")
    tasks, corpus = retrieval.gefi_tasks(settings.product_repo, args.tasks)
    result, timing = retrieval.run(corpus, tasks)
    sys.stderr.write(json.dumps({"timing_on_this_machine": timing}) + "\n")
    return result


def configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)

    def add(name: str, text: str) -> argparse.ArgumentParser:
        child = actions.add_parser(name, help=text, description=text)
        child.add_argument("--out", type=Path, help="write the record here instead of stdout")
        return child

    probe = add("probe", "Observe this machine with read-only system commands.")
    probe.add_argument("--label", default="this-host")
    files = add("files", "Hash the files of a local model directory for a model entry.")
    files.add_argument("directory", type=Path)
    table = add("matrix", "Estimate every candidate on every host. Estimates never make a row routable.")
    table.add_argument("--candidates", type=Path, default=Path("profiles/model-candidates.json"))
    table.add_argument("--host", type=Path, action="append", required=True, help="hardware profile; repeatable")
    table.add_argument("--sandbox-gib", type=int, help="memory kept for tests; the default is conservative")
    table.add_argument("--source-revision", required=True)

    def on_a_profile(child: argparse.ArgumentParser) -> argparse.ArgumentParser:
        for name in ("profile", "entry", "models-dir", "revocations", "state-dir"):
            child.add_argument(f"--{name}", type=Path, required=True)
        child.add_argument("--executable", type=Path, help="llama-server")
        child.add_argument("--python", type=Path, help="interpreter of the MLX environment")
        child.add_argument("--clearance", type=Path, help="needed for anything but public requests")
        child.add_argument("--label", default="this-host")
        return child

    text = "of the requests; without it they count as restricted"
    run = on_a_profile(add("measure", "Run the 30-minute protocol for one approved profile. Starts its local runtime."))
    run.add_argument("--requests", type=Path, required=True)
    run.add_argument("--data-class", choices=DATA_CLASSES, help=text)
    run.add_argument("--source-revision", required=True)
    seen = add("hardware", "List what each candidate still lacks on this machine. Approves and downloads nothing.")
    seen.add_argument("--host", type=Path, help="a stored hardware profile instead of this machine")
    seen.add_argument("--candidates", type=Path, default=Path("profiles/model-candidates.json"))
    seen.add_argument("--label", default="this-host")
    seen.add_argument("--source-revision", required=True)
    sick = on_a_profile(add("diagnose", "List every problem that would stop a profile from loading. Starts nothing."))
    sick.add_argument("--data-class", choices=DATA_CLASSES, help=text)
    sick.add_argument("--skip-hashes", action="store_true", help="do not hash the weights; then it is never ready")
    able = on_a_profile(add("capabilities", "Ask an approved model small public questions. Starts its local runtime."))
    able.add_argument("--only", action="append", default=[], choices=qualify.PROBES, help="repeatable")
    able.add_argument("--repeats", type=int, default=3)
    able.add_argument("--source-revision", required=True)
    search = add("retrieval", "Score lexical and graph retrieval on a published GeFi task file. Loads no model.")
    search.add_argument("tasks", help="path inside the product repository")
    money = add("finance-routing", "Compare ways to route financial questions on synthetic cases. Loads no model.")
    money.add_argument("--catalogue", type=Path, default=Path("eval/routes/finance-catalogue.json"))
    money.add_argument("--cases", type=Path, default=Path("eval/routes/finance-cases.json"))
    whole = add("finance-scenarios", "Send whole synthetic questions through the whole route. Loads no model.")
    whole.add_argument("--catalogue", type=Path, default=Path("eval/routes/product-catalogue.json"))
    whole.add_argument("--cases", type=Path, default=Path("eval/routes/finance-scenarios.json"))
    institution = add("finance-institutional", "Compare bounded institutional routing on synthetic cases only.")
    institution.add_argument("--catalogue", type=Path, default=Path("eval/routes/finance-catalogue.json"))
    institution.add_argument("--cases", type=Path, default=Path("eval/routes/institutional-cases.json"))
    institution.add_argument("--repeats", type=int, default=30)
    chart = add("chart-route", "Replay a chart routing proposal from synthetic chart and authority fixtures.")
    chart.add_argument("reference", type=Path)
    chart.add_argument("authority", type=Path)
    chart.add_argument("--at", required=True, help="verification time in UTC")
    hard = add("finance-stress", "Change only the form of synthetic questions and see which verdicts move.")
    hard.add_argument("--catalogue", type=Path, default=Path("eval/routes/product-catalogue.json"))
    hard.add_argument("--cases", type=Path, default=Path("eval/routes/finance-scenarios.json"))
    hard.add_argument("--router", choices=("rule", "whole_question"), default="rule")
    many = add("finance-variants", "Change synthetic questions by families and compare the rule with the candidate.")
    many.add_argument("--catalogue", type=Path, default=Path("eval/routes/product-catalogue.json"))
    many.add_argument("--cases", type=Path, default=Path("eval/routes/finance-scenarios.json"))
    many.add_argument("--unseen", type=Path, default=Path("eval/routes/finance-unseen.json"))
    trial = add(
        "experiment", "Compare routes by domain and specialist in one receipt. Loads no model, decides nothing."
    )
    trial.add_argument("--catalogue", type=Path, default=Path("eval/routes/product-catalogue.json"))
    trial.add_argument("--cases", type=Path, default=Path("eval/routes/finance-scenarios.json"))
    trial.add_argument("--replay", type=Path, help="compute the receipt again from a stored input; measures nothing")
    trial.add_argument("--input-out", type=Path, help="also write the input with every run, for another reader")
    trial.add_argument("--families", type=int, help="keep so many families of each domain, for a small example")
    trial.add_argument("--source-revision", help="needed for a measurement")
    fit = add("selection", "Estimate which models fit on each host together. Recommends none: quality is unknown.")
    fit.add_argument("--candidates", type=Path, default=Path("profiles/model-candidates.json"))
    fit.add_argument("--host", type=Path, action="append", required=True, help="hardware profile; repeatable")
    config = add("evaluation-config", "Write what an authorized MLX evaluation would run. Starts nothing.")
    config.add_argument("--candidates", type=Path, default=Path("profiles/model-candidates.json"))
    ready = add("readiness", "List what still blocks an evaluation. Exit code 3 while anything does.")
    ready.add_argument("--evaluation", type=Path, default=Path("profiles/mlx-evaluation.json"))
    ready.add_argument("--candidates", type=Path, default=Path("profiles/model-candidates.json"))
    ready.add_argument("--host", type=Path, help="hardware profile of the machine")
    ready.add_argument("--profile", type=Path, action="append", default=[], help="approved profile; repeatable")
    choice = add("finance-domains", "Compare the approaches to financial questions domain by domain. Decides nothing.")
    choice.add_argument("--catalogue", type=Path, default=Path("eval/routes/finance-catalogue.json"))
    choice.add_argument("--cases", type=Path, default=Path("eval/routes/finance-cases.json"))
    team = add("specialists", "List what each specialist still needs before it may be used outside a rehearsal.")
    team.add_argument("--bindings", type=Path, default=Path("profiles/specialists.json"))
    who = add("dispatch", "Compare ways to give a task to a specialist, on synthetic cases. Loads no model.")
    who.add_argument("--bindings", type=Path, default=Path("profiles/specialists.json"))
    who.add_argument("--cases", type=Path, default=Path("eval/routes/dispatch-cases.json"))
    play = add("rehearse", "Run every kind of request through the specialist runtime with scripted models.")
    play.add_argument("--bindings", type=Path, default=Path("profiles/specialists.json"))
    play.add_argument("--receipts", action="store_true", help="give the receipts of the sessions, for their readers")
    add("capacity", "Simulate the host topologies. Declared assumptions, no hardware claims.")
    add("reliability", "Simulate a broken worker and a busy project on one and on four Macs. Declared assumptions.")
    add("queue-history", "Measure on this machine whether a long history slows the job queue. Loads no model.")
    add("fleet", "Simulate one to four Macs against a single worker. Declared assumptions, no hardware claims.")


def run(args: argparse.Namespace, settings: Settings) -> int:
    if args.action == "probe":
        value = hardware.probe(label=args.label)
    elif args.action == "files":
        value = _files(args.directory)
    elif args.action == "matrix":
        changes = {} if args.sandbox_gib is None else {"sandbox_bytes": args.sandbox_gib * memory.GIB}
        hosts = [hardware.validate(_read(path)) for path in args.host]
        value = matrix.build(
            models.validate_candidates(_read(args.candidates)),
            hosts,
            load=memory.workload(**changes),
            source_revision=args.source_revision,
        )
    elif args.action == "measure":
        value = _measure(args)
    elif args.action == "hardware":
        host = hardware.probe(label=args.label) if args.host is None else _read(args.host)
        _finish(qualify.inspect_host(host, _read(args.candidates), source_revision=args.source_revision), args.out)
        return 3  # a machine alone never qualifies a model
    elif args.action == "diagnose":
        value = _diagnose(args)
        _finish(value, args.out)
        return 0 if value["ready_to_load"] else 3
    elif args.action == "capabilities":
        value = qualify.probe(
            _session(args, 100 * max(args.repeats, 1)),
            observed_at=_now(),
            source_revision=args.source_revision,
            repeats=args.repeats,
            only=args.only,
        )
        _finish(value, args.out)
        return 0 if value["complete"] else 3
    elif args.action == "retrieval":
        value = _retrieval(args, settings)
    elif args.action == "finance-routing":
        value, timing = finance_eval.run(_read(args.catalogue), _read(args.cases))
        sys.stderr.write(json.dumps({"timing_on_this_machine": timing}) + "\n")
    elif args.action == "finance-scenarios":
        value, timing = finance_scenarios.run(_read(args.catalogue), _read(args.cases))
        sys.stderr.write(json.dumps({"timing_on_this_machine": timing}) + "\n")
    elif args.action == "finance-institutional":
        value, timing = institutional_eval.run(_read(args.catalogue), _read(args.cases), args.repeats)
        sys.stderr.write(json.dumps({"timing_on_this_machine": timing}) + "\n")
    elif args.action == "chart-route":
        from gefi_model.routing.chart_replay import replay

        value = replay(args.reference, args.authority, args.at)
    elif args.action == "finance-stress":
        asked = WholeQuestionRouter() if args.router == "whole_question" else None
        value = finance_scenarios.stress(_read(args.catalogue), _read(args.cases), asked)
    elif args.action == "finance-variants":
        value = finance_variants.run(_read(args.catalogue), _read(args.cases), _read(args.unseen))
    elif args.action == "experiment":
        value = _experiment(args)
    elif args.action == "selection":
        value = hosting.selection(_read(args.candidates), [hardware.validate(_read(path)) for path in args.host])
    elif args.action == "evaluation-config":
        value = hosting.evaluation(_read(args.candidates), contexts=matrix.CONTEXTS)
    elif args.action == "readiness":
        host = hardware.validate(_read(args.host)) if args.host else None
        found = hosting.blockers(
            _read(args.evaluation), _read(args.candidates), host, [approval.validate(_read(p)) for p in args.profile]
        )
        _finish({"blockers": found, "ready": not any(found.values())}, args.out)
        return 3 if any(found.values()) else 0
    elif args.action == "finance-domains":
        value = finance_eval.compare(_read(args.catalogue), _read(args.cases))
    elif args.action == "specialists":
        # This package holds no receipts: they belong to the evaluators, and none exists yet.
        value = specialists.readiness(specialists.validate_set(_read(args.bindings)).values(), {}, _now())
    elif args.action == "dispatch":
        value, timing = dispatch.experiment(_read(args.bindings), _read(args.cases))
        sys.stderr.write(json.dumps({"timing_on_this_machine": timing}) + "\n")
    elif args.action == "rehearse":
        with tempfile.TemporaryDirectory() as folder:
            made = receipt_examples if args.receipts else rehearsal
            value = made.examples(Path(folder), specialists.validate_set(_read(args.bindings)))
    elif args.action == "reliability":
        value = reliability.compare()
    elif args.action == "fleet":
        value = fleet.compare()
    elif args.action == "queue-history":
        value = compare_history()
    else:
        value = compare.compare()
        if any(item["unsafe"] for item in value["topologies"].values()):
            raise Refusal("simulation_unsafe")
    return _finish(value, args.out)
