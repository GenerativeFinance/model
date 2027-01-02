"""`gefi-model eval ...`. Prints one JSON document. Exit code 1 means that a check failed or was inconclusive."""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from gefi_model.config import Settings

from . import GEFI_PIN, navigation, qualification, receipts, synthetic
from .canonical import EvalError, digest, dump_pretty, load
from .historical import replay_all
from .paired import adjust, compare
from .plan import coverage, instant, load_plan, plan_digest


def configure(parser: argparse.ArgumentParser) -> None:
    parts = parser.add_subparsers(dest="part", required=True, metavar="CHECK")
    parts.add_parser("plan", help="check the 48-slot plan and show its coverage")
    parts.add_parser("samples", help="show the tasks each level needs for statistical support")
    parts.add_parser("tasks", help="prove every synthetic task (needs node and rustc)")
    replay = parts.add_parser("replay", help="replay historical slots (needs the product checkout)")
    replay.add_argument("--slot", action="append", help="limit to one slot; may be repeated")
    score = parts.add_parser("verify", help="recompute a receipt from its retained outcomes")
    score.add_argument("receipt", type=Path)
    score.add_argument("outcomes", type=Path)
    score.add_argument("--abstentions", type=Path, help="the custodian's expectations for protected slots")
    whole = parts.add_parser("provenance", help="work a receipt out again with everything it rests on")
    whole.add_argument("bundle", type=Path, nargs="?", help="receipt, registration, outcomes, cases, corpus, reports")
    whole.add_argument("--key", type=Path, help="the custody key of a protected set, outside every git checkout")
    whole.add_argument("--custody", type=Path, help="what the custodian's book says, read by you and not by the bundle")
    whole.add_argument("--custody-head", help="the expected book head from an independent custodian note")
    whole.add_argument("--abstentions", type=Path, help="private custodian expectations used for protected scoring")
    whole.add_argument("--canaries", type=Path, help="JSON list of the canaries, outside every git checkout")
    whole.add_argument("--at", help="time to check for, when you repeat an earlier check; default is now")
    whole.add_argument("--examples", action="store_true", help="synthetic records for other sessions")
    parts.add_parser("arms", help="tools, retrieval and specialist on the same cases; declared synthetic outcomes")
    said = parts.add_parser("explanation", help="judge explanations of engine receipts; without a file, the examples")
    said.add_argument("bundle", type=Path, nargs="?", help="cases, receipts, evidence texts and explanations")
    said.add_argument("--at", help="time for an explicit historical replay; default is the verifier's current time")
    said.add_argument(
        "--revocations", type=Path, help="private list of evidence IDs and digests withdrawn by the custodian"
    )
    chart = parts.add_parser("chart", help="replay an independent score for a synthetic chart question")
    chart.add_argument("reference", type=Path, help="reviewer-pinned question, chart, evidence and operation plan")
    chart.add_argument("authority", type=Path, help="separately resolved synthetic authority and source pins")
    chart.add_argument("response", type=Path, help="structured candidate statements and abstentions")
    chart.add_argument("--at", required=True, help="verification time in UTC, for repeatable replay")
    chart.add_argument("--reasoning", action="store_true", help="score typed conclusions alongside the chart answers")
    pair = parts.add_parser("compare", help="verify and compare two receipts of the same split")
    for name in ("baseline", "candidate"):
        pair.add_argument(name, type=Path)
        pair.add_argument(f"--{name}-outcomes", type=Path, required=True, help="the outcomes that receipt was made of")
    pair.add_argument("--abstentions", type=Path, help="the custodian's expectations for protected slots")
    pair.add_argument("--families", type=Path, help="private custodian mapping of protected slots to failure families")
    pair.add_argument("--seed", type=int, required=True)
    cash = parts.add_parser("cash", help="GF-M38 and GF-M49 against hand values and the reference (needs the product)")
    cash.add_argument("mode", choices=("compare", "faults", "sweep", "product-tests", "arithmetic"))
    model = parts.add_parser("capability", help="every registered financial model through the shared evaluation")
    model.add_argument("mode", choices=("list", "reference", "product", "faults", "evidence"))
    model.add_argument("--commit", default=GEFI_PIN, help="product commit that the evidence is bound to")
    model.add_argument("--only", help="one capability, as `list` shows it")
    model.add_argument("--sweep", type=int, default=0, help="generated inputs next to the committed cases")
    venture = parts.add_parser("venture", help="GF-M31, GF-M32 and GF-M38 for one company (needs the product)")
    venture.add_argument("mode", choices=("compare", "reference", "faults", "benchmark", "scenarios"))
    ahead = parts.add_parser("forecast", help="time-aware study and scenarios on synthetic data")
    ahead.add_argument(
        "mode", choices=("reference", "nowcast", "scenarios", "diagnose", "stress", "calibration", "panel")
    )
    release = parts.add_parser("specialist", help="rehearsal of a specialist release that stays disabled")
    release.add_argument("mode", choices=("stories", "interruptions", "second-operator", "measure", "readiness"))
    studies = parts.add_parser("studies", help="which claims each study supports, from the product's register")
    studies.add_argument("mode", choices=("report", "runway", "reconcile", "dossier"))
    studies.add_argument("--commit", default=GEFI_PIN, help="product commit, read without a checkout")
    studies.add_argument("--at", help="time to judge the records at, for a replay; default is now")
    custody = parts.add_parser("custody", help="seal and score blinded tasks; `practice` shows every step")
    custody.add_argument("mode", choices=("practice", "seal", "exposure", "score"))
    custody.add_argument("--tasks", type=Path, help="the custodian's task file, outside every git checkout")
    custody.add_argument("--key", type=Path, help="the custody key, outside every git checkout")
    custody.add_argument("--sealed", type=Path, help="the published set")
    custody.add_argument("--sealed-digest", help="the set digest from the custodian's independent preregistration note")
    custody.add_argument("--bound", type=Path, help="the bound answers of one subject")
    custody.add_argument("--used", action="append", default=[], help="a subject that this set was opened for before")
    custody.add_argument("--custodian", help="who opens the set")
    quant = parts.add_parser("quant", help="quantitative checks on the control candidate")
    quant.add_argument("mode", choices=("control", "faults"))
    quant.add_argument("--tolerance-digest", help="digest declared before the run; default is the committed file's")


_FACTS = {("plan", None), ("samples", None), ("capability", "list"), ("studies", "report")}
_FACTS |= {("forecast", "calibration"), ("forecast", "panel")}


def run(args: argparse.Namespace, settings: Settings) -> int:
    out = _dispatch(args, settings)
    sys.stdout.write(dump_pretty(out))
    # Six reports print facts and judge nothing. Any other one without a verdict is not a pass.
    facts_only = (args.part, getattr(args, "mode", None)) in _FACTS
    return 0 if out.get("state", "passed" if facts_only else None) in ("passed", "verified_synthetic") else 1


def _product(settings: Settings) -> Path:
    if settings.product_repo is None:
        raise EvalError("product_repo_not_configured", "set GEFI_MODEL_PRODUCT_REPO to a read-only checkout")
    return Path(settings.product_repo)


def _dispatch(args: argparse.Namespace, settings: Settings) -> dict[str, Any]:
    if args.part == "plan":
        plan = load_plan()
        return {"plan_digest": plan_digest(plan), "status": plan["status"], **coverage(plan)}
    if args.part == "samples":
        return {"confidence": "95% two-sided", "levels": qualification.sample_requirements()}
    if args.part == "tasks":
        return synthetic.self_check()
    if args.part == "replay":
        return _replay(_product(settings), args.slot)
    if args.part == "verify":
        receipt = load(args.receipt)
        protected = receipt.get("split") == "protected"
        if protected:
            _private(args.receipt)
        path = _private(args.outcomes) if protected else args.outcomes
        expected = load(_private(args.abstentions) if protected else args.abstentions) if args.abstentions else None
        problems = receipts.verify(receipt, load_plan(), load(path), expected)
        return {"problems": problems, "checked": "arithmetic_only", "state": "failed" if problems else "passed"}
    if args.part == "provenance":
        return _provenance(args)
    if args.part == "arms":
        from . import arms_examples

        return arms_examples.run()
    if args.part == "explanation":
        return _explanation(args)
    if args.part == "chart":
        return _chart(args)
    if args.part == "compare":
        return _compare(args)
    if args.part == "cash":
        from .corporate import arithmetic, product_suite, runner, sweep

        product = _product(settings)
        if args.mode == "arithmetic":
            return arithmetic.run(product)
        if args.mode == "compare":
            return runner.compare(product)
        if args.mode == "faults":
            return runner.kill_matrix(product)
        return sweep.run(product) if args.mode == "sweep" else product_suite.run(product)
    if args.part == "capability":
        return _capability(args, settings)
    if args.part == "venture":
        return _venture(args.mode, settings)
    if args.part == "forecast":
        return _forecast(args.mode, settings)
    if args.part == "specialist":
        return _specialist(args.mode, settings)
    if args.part == "studies":
        return _studies(args, _product(settings))
    if args.part == "custody":
        return _custody(args)
    from .quant import checks, control

    declared = args.tolerance_digest or digest(checks.tolerances())
    if args.mode == "control":
        return checks.evaluate(control.answer, tolerance_digest=declared)
    return checks.kill_matrix(declared)


def _provenance(args: argparse.Namespace) -> dict[str, Any]:
    from . import custody, handoff, provenance

    if args.examples:
        return {**handoff.examples(), "state": "passed"}
    if args.bundle is None:
        raise EvalError("argument_missing", "bundle")
    held = load(args.bundle)
    if held["receipt"].get("split") == "protected":
        custody.private_file(args.bundle)
    known: dict[str, Any] = {}
    if args.key:
        known["case_key"] = custody.private_file(args.key).read_bytes()
    if args.custody:
        book = load(custody.private_file(args.custody))
        known |= {"custody": book["book"], "opened_before": book["opened_before"]}
    if args.custody_head is not None:
        known["custody_head"] = args.custody_head
    if args.abstentions is not None:
        labels = load(custody.private_file(args.abstentions))
        if not isinstance(labels, dict) or any(type(v) is not bool for v in labels.values()):
            raise EvalError("abstention_expectation_type")
        known["abstentions"] = labels
    if args.canaries:
        canaries = load(custody.private_file(args.canaries))
        if not isinstance(canaries, list) or not all(isinstance(item, str) and item for item in canaries):
            raise EvalError("canaries_shape")
        known["canaries"] = tuple(canaries)
    # A bundle that brought its own clock or book would vouch for itself.
    now = args.at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    check = provenance.verify(held["receipt"], handoff.context(held, now=now, **known))
    state = "passed" if check["state"] == "verified" else "failed"
    clock = "given_by_the_caller" if args.at else "this_host"
    return {"check": check, "clock": clock, "left_aside": handoff.claimed(held), "state": state}


def _private(path: Path) -> Path:
    from .custody import private_file

    return private_file(path)


def _explanation(args: argparse.Namespace) -> dict[str, Any]:
    from . import explanation, explanation_examples

    if args.bundle is None:
        return {**explanation_examples.examples(), "state": "passed"}
    held = load(args.bundle)
    if held["integration"] == "integrated":
        _private(args.bundle)
        if args.revocations is None:
            raise EvalError("revocation_snapshot_required")
    pinned = {r["digest"]: r for r in held["receipts"]}
    if len(pinned) != len(held["receipts"]):
        raise EvalError("calculation_receipt_twice")
    withdrawn = load(_private(args.revocations)) if args.revocations else []
    if not isinstance(withdrawn, list) or not all(isinstance(item, str) and item for item in withdrawn):
        raise EvalError("revocations_shape")
    now = args.at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    instant(now)
    world = explanation.World(
        now=now,
        receipts=pinned,
        texts=held["texts"],
        revoked=frozenset([*held["revoked"], *withdrawn]),
    )
    given = {e["case"]: e["explanation"] for e in held["explanations"]}
    if len(given) != len(held["explanations"]):
        raise EvalError("explanation_twice")
    facts = {k: held[k] for k in ("subject", "owner", "evaluator", "integration", "exposed_to_fix")}
    report = explanation.evaluate(held["cases"], given, world, **facts)["report"]
    clock = "given_by_the_caller" if args.at else "this_host"
    return {"report": report, "clock": clock, "state": "passed" if report["all_held"] else "failed"}


def _compare(args: argparse.Namespace) -> dict[str, Any]:
    """Only receipts that reproduce are compared. A regression fails, and an unclear result is not a pass."""
    plan = load_plan()
    left, right = load(args.baseline), load(args.candidate)
    protected = any(receipt.get("split") == "protected" for receipt in (left, right))
    if protected:
        for path in (args.baseline, args.candidate, args.baseline_outcomes, args.candidate_outcomes):
            _private(path)
    expected = load(_private(args.abstentions) if protected else args.abstentions) if args.abstentions else None
    sides = {"baseline": (left, args.baseline_outcomes), "candidate": (right, args.candidate_outcomes)}
    problems = {
        name: found
        for name, (receipt, path) in sides.items()
        if (found := receipts.verify(receipt, plan, load(path), expected))
    }
    if problems:
        return {"problems": problems, "state": "failed"}
    protected_slots = frozenset(slot["slot_id"] for slot in plan["slots"] if slot["split"] == "protected")
    families = None
    if protected:
        if args.families is None:
            raise EvalError("protected_families_required")
        families = load(_private(args.families))
        if (
            not isinstance(families, dict)
            or set(families) != protected_slots
            or not all(isinstance(family, str) and family for family in families.values())
        ):
            raise EvalError("protected_families_invalid")
    result = adjust(
        [compare(plan, left["score"], right["score"], seed=args.seed, families=families, protected=protected_slots)]
    )[0]
    # The development split is a named limit of the result. Every other blocker stops a positive reading.
    blockers = {name: qualification.evidence_blockers(receipt) for name, (receipt, _) in sides.items()}
    if protected:
        for key in ("missing_pairs", "gained", "lost", "lost_protected", "families_regressed"):
            result[key] = len(result[key])
        for found in blockers.values():
            found.append("protected_provenance_required")
    stopped = any(set(found) - {"split_not_protected"} for found in blockers.values())
    if stopped and result["reading"] == "improvement_for_review":
        result = {**result, "reading": "inconclusive"}
    states = {"regression": "failed", "improvement_for_review": "passed"}
    return {**result, "blockers": blockers, "state": states.get(result["reading"], "inconclusive")}


def _capability(args: argparse.Namespace, settings: Settings) -> dict[str, Any]:
    from . import catalogue

    known = catalogue.registry()
    if args.mode == "list":
        return {"capabilities": {c.key: c.identity() for c in catalogue.CAPABILITIES}}
    if args.only is not None and args.only not in known.names():
        raise EvalError("capability_unknown", args.only)
    if not 0 <= args.sweep <= 1000:
        raise EvalError("sweep_out_of_range", "0 to 1000")
    if args.mode == "faults":
        return catalogue.faults(_product(settings))
    if args.mode == "evidence":
        return catalogue.evidence(_product(settings), args.commit, args.only, sweep=args.sweep)
    if args.mode == "reference":
        return catalogue.run(catalogue.ReferenceEngine(), args.only, sweep=args.sweep)
    engine = catalogue.PinnedProduct(_product(settings))
    try:
        return catalogue.run(engine, args.only, sweep=args.sweep)
    finally:
        engine.close()


def _venture(mode: str, settings: Settings) -> dict[str, Any]:
    from .venture import engines, runner

    if mode == "reference":
        return runner.run()
    if mode == "faults":
        return runner.faults(_product(settings))
    engine = engines.ProductEngine(_product(settings))
    try:
        if mode == "scenarios":
            return _scenarios(engine)
        return runner.run(engine) if mode == "compare" else runner.benchmark(engine)
    finally:
        engine.close()


def _scenarios(engine: Any) -> dict[str, Any]:
    from .venture import runner, scenarios

    book, manifest = scenarios.book(), runner.load_cases()["manifest"]
    space = manifest["workspace"]
    report = scenarios.run(manifest, book["scenarios"], engine, workspace=space)
    wrong = scenarios.judge(report, book["expected"])
    wrong += scenarios.verify(report, manifest, book["scenarios"], engine, workspace=space)
    return {**report, "problems": wrong, "reconciliation": report["state"], "state": "failed" if wrong else "passed"}


def _forecast(mode: str, settings: Settings) -> dict[str, Any]:
    from .forecast import harness, methods, scenarios
    from .forecast.data import generate

    if mode == "scenarios":
        return scenarios.run(_product(settings))
    if mode == "stress":
        from .forecast import stress

        return stress.run(_product(settings))
    study = scenarios.book()["studies"][0]
    if mode in ("calibration", "panel"):
        from .forecast import calibration

        return calibration.report() if mode == "calibration" else calibration.panel(study)
    source = study["data"]
    rows = generate(source["kind"], source["seed"], source["quarters"])
    if mode == "reference":
        # The method's own source, so that a changed line is another method.
        source = receipts.source_digest(Path(methods.__file__).parent)
        return _judged(harness.run(study, rows, methods.bridge, method_digest=source))
    model = methods.ProductNowcast(_product(settings))
    try:
        if mode == "diagnose":
            from .forecast import diagnostics

            wide = {**study, "baselines": sorted(methods.BASELINES)}
            found = diagnostics.diagnose(wide, rows, model, method_digest=model.digest)
            return {**found, "state": "passed" if found["future"] == "invariant" else "failed"}
        return _judged(harness.run(study, rows, model, method_digest=model.digest))
    finally:
        model.close()


def _judged(result: dict[str, Any]) -> dict[str, Any]:
    """`passed` says that the run was sound. It says nothing about how good the forecasts are."""
    sound = all(part["against_baseline"]["conclusion"] != "invalid" for part in result["horizons"].values())
    return {**result, "state": "passed" if sound and result["horizons"] else "failed"}


def _specialist(mode: str, settings: Settings) -> dict[str, Any]:
    from .specialist import pack, rehearsal

    if mode == "readiness":
        register = load(_product(settings) / "platform" / "security" / "release-gates.json")
        first = rehearsal.packs(rehearsal.book())["g1"]
        return pack.readiness(register, first, now=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
    modes = {
        "stories": rehearsal.run,
        "interruptions": rehearsal.interruptions,
        "second-operator": rehearsal.second_operator,
        "measure": rehearsal.measure,
    }
    return modes[mode]()


def _studies(args: argparse.Namespace, product: Path) -> dict[str, Any]:
    from . import release
    from .specialist import runway, studies
    from .venture import engines, runner
    from .venture.compose import seal

    mode, commit = args.mode, args.commit
    path = "platform/docs/financial/model-evidence-register.json"
    view = studies.read_register(engines.blob(product, commit, path), commit=commit)
    if mode == "report":
        return studies.report(view)
    if mode in ("reconcile", "dossier"):
        at = args.at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return (
            release.reconciled(product, view, at=at) if mode == "reconcile" else release.dossier(product, view, at=at)
        )
    engines.pinned_at(product, commit)
    base = seal(runner.load_cases()["manifest"])
    engine = engines.ProductEngine(product)
    try:
        pack = runway.assemble(base, engine, view, workspace=base["workspace"], engine_commit=commit)
        runway.replay(pack, base, engine, view, workspace=base["workspace"])
    finally:
        engine.close()
    return {"pack": pack, "blockers": runway.blockers(pack)}


def _custody(args: argparse.Namespace) -> dict[str, Any]:
    from . import custody

    plan = load_plan()
    slots = [s["slot_id"] for s in plan["slots"] if s["split"] == "protected"]
    public = [s for s in plan["slots"] if s["split"] == "development"]
    if args.mode == "practice":
        return custody.practice(slots, public)
    asked = {
        "seal": ["key"],
        "exposure": [],
        "score": ["key", "sealed", "sealed_digest", "bound", "custodian"],
    }[args.mode]
    if missing := [n for n in ("tasks", *asked) if not getattr(args, n)]:
        raise EvalError("argument_missing", ", ".join(missing))
    held = load(custody.private_file(args.tasks))
    tasks = held["tasks"]
    custody.check_tasks(tasks, "protected", slots)
    found = custody.exposure(tasks, public, chronological=True)
    if args.mode == "exposure":
        return {"findings": found, "state": "failed" if found else "passed"}
    if found:
        raise EvalError("custody_split_not_clean", "check the private exposure report")
    key = custody.private_file(args.key).read_bytes()
    if args.mode == "seal":
        return custody.seal(tasks, key, set_id=held["set_id"], kind="protected", slots=slots)
    sealed = load(args.sealed)
    if sealed.get("digest") != args.sealed_digest:
        raise EvalError("custody_set_not_preregistered")
    return custody.score(
        sealed, tasks, key, load(custody.private_file(args.bound)), used=args.used, custodian=args.custodian
    )


def _replay(product: Path, wanted: list[str] | None) -> dict[str, Any]:
    plan = load_plan()
    slots = [s for s in plan["slots"] if s["source"] == "public_historical" and (not wanted or s["slot_id"] in wanted)]
    if wanted and len(slots) != len(set(wanted)):
        raise EvalError("slot_unknown", "a named slot is missing or not historical")
    jobs = [(s["fix_sha"], *s["oracle"]["locator"].split(":", 1)) for s in slots]
    rows = []
    for slot, found in zip(slots, replay_all(product, jobs), strict=True):
        same = found.get("fail_to_pass") == slot["fail_to_pass"] and found.get("base") == slot["base_sha"]
        state = found["state"] if found["state"] != "valid" or same else "differs_from_plan"
        rows.append({"slot_id": slot["slot_id"], "state": state, "fail_to_pass": len(found.get("fail_to_pass", []))})
    facts = navigation.tasks()
    cited = [] if wanted else [navigation.locate(product, facts["gefi_pin"], task) for task in facts["tasks"]]
    good = all(row["state"] == "valid" for row in rows)
    return {"rows": rows, "navigation": cited, "state": "passed" if good else "failed"}


def _chart(args: argparse.Namespace) -> dict[str, Any]:
    from pydantic import ValidationError

    from gefi_model.contracts.common import DataClass, Integration

    from .canonical import canonical_bytes
    from .chart import score
    from .chart_reasoning import ReasoningResponse
    from .chart_reasoning import score as score_reasoning
    from .chart_types import ChartAuthority, Reference, Response

    try:
        reference = Reference.model_validate_json(canonical_bytes(load(args.reference)))
        authority = ChartAuthority.model_validate_json(canonical_bytes(load(args.authority)))
        if authority.scope.data_class is not DataClass.SYNTHETIC or authority.scope.integration is not Integration.MOCK:
            raise EvalError("chart_cli_requires_synthetic")
        raw = canonical_bytes(load(args.response))
        if args.reasoning:
            return score_reasoning(reference, authority, ReasoningResponse.model_validate_json(raw), now=args.at)
        response = Response.model_validate_json(raw)
    except ValidationError:
        raise EvalError("chart_shape") from None
    return score(reference, authority, response, now=args.at)
