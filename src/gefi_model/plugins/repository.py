"""Session 2 commands: GeFi compatibility, repository index, cited answers, CI diagnosis and regression analysis."""

from __future__ import annotations

import argparse
import csv
import json
import re
from datetime import UTC, datetime
from pathlib import Path

from gefi_model.adapters.ci import github
from gefi_model.adapters.ci.contracts import CiExplanation, CiReceipt
from gefi_model.adapters.ci.evidence import EvidenceStore
from gefi_model.adapters.ci.explain import explain
from gefi_model.adapters.ci.logs import extract
from gefi_model.adapters.repo import compatibility, register
from gefi_model.adapters.repo.build import CONTENT
from gefi_model.adapters.repo.changes import compare
from gefi_model.adapters.repo.charts import ChartRepository
from gefi_model.adapters.repo.consistency import consistency
from gefi_model.adapters.repo.documents import statements
from gefi_model.adapters.repo.files import pretty, write_atomic
from gefi_model.adapters.repo.financial import compare_catalogue, implementations
from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.history import History, drift
from gefi_model.adapters.repo.links import Links
from gefi_model.adapters.repo.manifests import cloudflare_map, package_map
from gefi_model.adapters.repo.query import CERTAINTY, REPOSITORY, Index, Span
from gefi_model.adapters.repo.questions import FACETS, Desk
from gefi_model.adapters.repo.specialists import specialists
from gefi_model.adapters.repo.store import Store
from gefi_model.adapters.repo.upstream import reconcile, report
from gefi_model.adapters.repo.upstream.bridge import Bridge
from gefi_model.canonical import strict_loads
from gefi_model.cli import emit, read_document
from gefi_model.config import Settings
from gefi_model.contracts import ContractRegistry, Task
from gefi_model.contracts.common import format_timestamp
from gefi_model.diagnosis.contracts import Investigation, Symptom
from gefi_model.diagnosis.investigate import investigate
from gefi_model.diagnosis.pins import find
from gefi_model.diagnosis.plan import replay_plan
from gefi_model.diagnosis.proposal import propose
from gefi_model.errors import GefiModelError, ReasonCode
from gefi_model.planner.planner import IndexPlanner
from gefi_model.plugins import Command, Plugin
from gefi_model.retrieval import context, evaluate
from gefi_model.retrieval.answer import Answer, ask, render
from gefi_model.retrieval.context import PROFILES, Assembler, records
from gefi_model.retrieval.rerank import NearWords
from gefi_model.retrieval.research import Library, Scope
from gefi_model.retrieval.research import render as render_brief

LOCK = Path("contracts/gefi-lock.json")
INVENTORY = Path(reconcile.__file__).with_name("inventory.json")


def product(args: argparse.Namespace, settings: Settings) -> Git:
    chosen = args.repo or settings.product_repo
    if chosen is None:
        raise GefiModelError(ReasonCode.INVALID_CONFIG, "pass --repo or set GEFI_MODEL_PRODUCT_REPO")
    return Git(chosen)


def _upstream_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=("build", "verify", "check", "docs", "consumer", "refspecs"))
    parser.add_argument("--repo", type=Path, help="local GeFi clone, read only")
    parser.add_argument("--lock", type=Path, default=LOCK)
    parser.add_argument("--docs", type=Path, default=Path("docs/upstream.md"))
    parser.add_argument("--pull-refs", default="refs/remotes/pr/", help="local refs that hold pull request heads")
    parser.add_argument("--issue", type=int, help="model issue, for consumer")


def _upstream(args: argparse.Namespace, settings: Settings) -> int:
    if args.action == "build":
        git = product(args, settings)
        refs = git.run("for-each-ref", "--format=%(refname) %(objectname)", args.pull_refs).decode().splitlines()
        heads = {int(m[1]): m[2] for r in refs if (m := re.fullmatch(r".*/(\d+) ([0-9a-f]{40})", r))}
        lock = reconcile.build(git, reconcile.load(INVENTORY), watch=heads)
        write_atomic(args.lock, pretty(lock))
        emit({"digest": lock["digest"], "components": len(lock["components"]), "matrix": lock["matrix"]})
        return 0
    lock = reconcile.load(args.lock)
    if args.action == "verify":
        result = reconcile.verify(product(args, settings), lock, reconcile.load(INVENTORY))
    elif args.action == "check":
        problems = reconcile.check_lock(lock)
        result = {"status": "failed" if problems else "ok", "problems": problems}
    elif args.action == "docs":
        write_atomic(args.docs, report.render(lock).encode())
        return 0
    elif args.action == "consumer":
        emit(reconcile.consumer_state(lock, args.issue))
        return 0
    else:
        numbers = {p["number"] for p in lock["pull_requests"]} | {int(n) for n in lock["examined_pull_requests"]}
        print("\n".join(f"+refs/pull/{n}/head:refs/remotes/pr/{n}" for n in sorted(numbers)))
        return 0
    emit(result)
    return 0 if result["status"] == "ok" else 1


def _repo_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo", type=Path, help="local GeFi clone, read only (default: GEFI_MODEL_PRODUCT_REPO)")


def _sha_option(parser: argparse.ArgumentParser) -> None:
    _repo_option(parser)
    parser.add_argument("--sha", help="full commit id the index must be for (default: the published index)")


def _store(settings: Settings) -> Store:
    return Store(settings.state_dir / "index")


def opened(args: argparse.Namespace, settings: Settings) -> Index:
    """The published index of `--sha`. An index of any other commit is refused as stale."""
    return Index(product(args, settings), _store(settings).open(args.sha)[0])


def _index_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=("build", "status", "rollback"))
    _repo_option(parser)
    parser.add_argument("--sha", help="full commit id to index (default: the commit in the lock) or to return to")
    parser.add_argument("--lock", type=Path, default=LOCK)
    parser.add_argument("--clean", action="store_true", help="do not reuse records of the previous generation")
    parser.add_argument("--no-members", action="store_true", help="skip the optional Tree-sitter pass")


def _index(args: argparse.Namespace, settings: Settings) -> int:
    store = _store(settings)
    if args.action == "build":
        lock, git = reconcile.load(args.lock), product(args, settings)
        bridge = Bridge(git.repo, lock, settings.state_dir)
        sha = args.sha or lock["base"]["commit"]
        emit(store.build(git, bridge, sha, incremental=not args.clean, use_members=not args.no_members))
    elif args.action == "rollback":
        emit({"published": store.rollback(args.sha)})
    else:
        db, receipt = store.open()
        count = {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in CONTENT}  # noqa: S608 - fixed names
        rows = db.execute("SELECT kind,status,count(*) FROM edges GROUP BY 1,2").fetchall()
        meta = dict(db.execute("SELECT key,value FROM meta"))
        meta["limitations"] = json.loads(meta["limitations"])
        edges = {f"{kind}:{status}": n for kind, status, n in rows}
        emit(
            {
                **receipt,
                "published": store.current(),
                "history": store.history(),
                "generations": store.usage(),
                "rows": count,
                "edges": edges,
                "meta": meta,
            }
        )
    return 0


def _place(index: Index, span: Span) -> dict[str, object]:
    authority = index.file(span.path)[7] if span.place != "canonical" else None
    return {
        "path": span.path, "blob": span.blob, "lines": [span.start, span.end], "name": span.name, "kind": span.kind,
        "class": span.place, "authority": authority,
    }  # fmt: skip


def _locate_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("query", help="symbol name, or words to search for")
    parser.add_argument("--limit", type=int, default=10)
    _sha_option(parser)


def _locate(args: argparse.Namespace, settings: Settings) -> int:
    index = opened(args, settings)
    exact = index.symbols(args.query, args.limit)
    spans = exact or index.lexical(args.query, args.limit)
    places = [_place(index, s) for s in spans]
    emit({"commit": index.commit, "match": "symbol" if exact else "text", "places": places})
    return 0 if spans else 1


def _impact_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("target", help="path, path#Symbol, Symbol, table:name or 'route:METHOD /path'")
    parser.add_argument("--depth", type=int, default=4, choices=range(1, 9))
    parser.add_argument("--limit", type=int, default=400)
    parser.add_argument("--certainty", choices=CERTAINTY, default="possible", help="weakest chain to show")
    _sha_option(parser)


def _impact(args: argparse.Namespace, settings: Settings) -> int:
    index = opened(args, settings)
    found = index.impact(args.target, args.depth, args.limit)
    shown = CERTAINTY[: CERTAINTY.index(args.certainty) + 1]
    emit(
        {
            "commit": index.commit,
            "target": found.target,
            "affected": [a for a in found.affected if a["certainty"] in shown],
            "hidden": sum(a["certainty"] not in shown for a in found.affected),
            "documents": [d for t in found.target for d in index.documents(t["path"])],
            "unresolved": found.unresolved,
            "truncated": found.truncated,
        }
    )
    return 0


def _diff_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("old", help="full commit id with a stored generation")
    parser.add_argument("new", help="full commit id with a stored generation")
    _repo_option(parser)


def _diff(args: argparse.Namespace, settings: Settings) -> int:
    git, store = product(args, settings), _store(settings)
    emit(compare(git, Index(git, store.open(args.old)[0]), Index(git, store.open(args.new)[0])))
    return 0


def _ask_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("question")
    parser.add_argument("--limit", type=int, default=5, choices=range(1, 13))
    parser.add_argument("--text", action="store_true", help="plain text instead of gefi.model.answer.v1")
    _sha_option(parser)


def _ask(args: argparse.Namespace, settings: Settings) -> int:
    index = opened(args, settings)
    answer = ask(index, args.question, limit=args.limit)
    if args.text:
        print(render(index.git, answer), end="")
    else:
        emit(answer.to_wire())
    return 0 if answer.status == "answered" else 1


def _plan_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("task", help="gefi.model.task.v1 file, or - for stdin")
    parser.add_argument("--revision", type=int, default=1)
    _sha_option(parser)


def _plan(args: argparse.Namespace, settings: Settings) -> int:
    task = Task.model_validate_json(read_document(args.task))
    plan = IndexPlanner(opened(args, settings)).plan(task, (), args.revision)
    emit(plan.to_wire())
    return 0 if plan.status == "ready" else 1


def _evaluate_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("labels", type=Path, help="development questions, or a GeFi gefi.repo-*-tasks file")
    parser.add_argument("--compare", action="store_true", help="also without the graph, and reranked at 1, 2 and 4 k")
    _sha_option(parser)


def _evaluate(args: argparse.Namespace, settings: Settings) -> int:
    emit(evaluate.run(opened(args, settings), args.labels, NearWords() if args.compare else None))
    return 0


def _receipt_options(parser: argparse.ArgumentParser) -> None:
    for name in ("run", "job", "artifacts"):
        parser.add_argument(f"--{name}", required=True, help=f"saved GitHub API document: {name}")
    parser.add_argument("--lane", required=True)
    parser.add_argument("--tested-sha", required=True, help="commit that was checked out (the merge commit for a PR)")
    parser.add_argument("--workflow-sha", required=True)
    parser.add_argument("--observed-at", required=True, help="when the documents were fetched, YYYY-MM-DDTHH:MM:SSZ")
    parser.add_argument("--synthetic", action="store_true", help="mark the receipt as a mock")
    _repo_option(parser)


def _receipt(args: argparse.Namespace, settings: Settings) -> int:
    run, job, artifacts = (strict_loads(read_document(getattr(args, n))) for n in ("run", "job", "artifacts"))
    path = str(run["path"]).partition("@")[0]
    workflow = product(args, settings).show(args.workflow_sha, path).decode()
    made = github.receipt(
        run, job, artifacts["artifacts"], lane=args.lane, tested_sha=args.tested_sha, workflow=workflow,
        workflow_sha=args.workflow_sha, observed_at=args.observed_at,
        integration="mock" if args.synthetic else "integrated",
    )  # fmt: skip
    emit(made.to_wire())
    return 0


def _import_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("receipt", help="gefi.model.ci-receipt.v1 file, or - for stdin")
    parser.add_argument("--artifact", type=Path, help="the downloaded archive, unopened")
    parser.add_argument("--expected-ids", type=Path, help='JSON: {"check": ["ga1:...", ...]}')
    parser.add_argument("--lock", type=Path, default=LOCK)
    _repo_option(parser)


def _import(args: argparse.Namespace, settings: Settings) -> int:
    receipt = ContractRegistry([CiReceipt]).parse(read_document(args.receipt))
    assert isinstance(receipt, CiReceipt)  # noqa: S101 - the registry holds nothing else
    bridge = Bridge(product(args, settings).repo, reconcile.load(args.lock), settings.state_dir)
    expected = strict_loads(args.expected_ids.read_bytes()) if args.expected_ids else None
    done = EvidenceStore(settings.state_dir).add(receipt, args.artifact, bridge, expected)
    evidence = done["record"]["evidence"]
    emit({"status": done["status"], "evidence": evidence["state"], "findings": evidence["findings"]})
    return 0


def _explain_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("run_id", type=int)
    parser.add_argument("--attempt", type=int, default=1)
    parser.add_argument("--lane", required=True)
    parser.add_argument("--github", default=REPOSITORY, help="repository that ran the workflow")
    _repo_option(parser)


def _explain(args: argparse.Namespace, settings: Settings) -> int:
    """Exit 0 whatever the outcome: an explanation is information, never a check."""
    store = EvidenceStore(settings.state_dir)
    record = store.get(args.github, args.run_id, args.attempt, args.lane)
    git = product(args, settings) if args.repo or settings.product_repo else None
    index = None
    if git is not None:
        try:
            index = Index(git, _store(settings).open(record["receipt"]["tested_sha"])[0])
        except GefiModelError as error:
            if not error.code.startswith("index_"):
                raise
    emit(explain(record, store.attempts(record), index, git).to_wire())
    return 0


def _investigate_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("test_id", help="failing test, such as test_steps.StepTests.test_send")
    parser.add_argument("--test-path", required=True)
    parser.add_argument("--bad", required=True, help="failing commit, full SHA")
    parser.add_argument("--good", help="last commit known to pass; found in imported CI evidence when left out")
    parser.add_argument("--lane", help="CI lane, to look for the good commit")
    parser.add_argument("--check", help="CI check, to look for the good commit")
    parser.add_argument("--message", help="failure message")
    parser.add_argument("--plan", action="store_true", help="also print the replays that would test the hypotheses")
    parser.add_argument("--proposal", action="store_true", help="print a cited task for an engineer instead")
    parser.add_argument("--seen-at", help="when the failure was seen, UTC; default is the time of the failing commit")
    _repo_option(parser)


def _investigate(args: argparse.Namespace, settings: Settings) -> int:
    """Rank suspects from recorded facts. Nothing is replayed here, so nothing is confirmed."""
    git, store = product(args, settings), _store(settings)
    bad = Index(git, store.open(args.bad)[0])
    good, doubts = args.good, []
    if good is None and args.lane and args.check:
        pins = find(git, EvidenceStore(settings.state_dir).records(), args.lane, args.check, args.bad)
        good = pins.good
        if pins.first_bad != args.bad:
            doubts.append(f"The check already failed at {pins.first_bad}.")
        if pins.ignored:
            doubts.append(f"{len(pins.ignored)} recorded commits are not in the local clone.")
    try:
        good_index = Index(git, store.open(good)[0]) if good else None
    except GefiModelError as error:
        if not error.code.startswith("index_"):
            raise
        good_index = None
        doubts.append("The good commit is not indexed, so every symbol of a changed file counts as changed.")
    committed = int(git.run("show", "-s", "--format=%ct", git.commit(args.bad)).split()[0])
    symptom = Symptom(
        test_id=args.test_id, test_path=args.test_path, check=args.check, message=args.message,
        seen_at=args.seen_at or format_timestamp(datetime.fromtimestamp(committed, UTC)),
    )  # fmt: skip
    found = investigate(git, good, args.bad, bad, symptom, good_index=good_index, confounders=doubts)
    if args.proposal:
        emit(propose(git, bad, found))
        return 0
    emit({"investigation": found.to_wire(), "plan": replay_plan(found)} if args.plan else found.to_wire())
    return 0


def _log_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("log", type=Path, help="saved plain text of a CI job")


def _log(args: argparse.Namespace, settings: Settings) -> int:
    emit(extract(args.log.read_bytes()))
    return 0


def _register_options(parser: argparse.ArgumentParser) -> None:
    """Both commits are read from Git objects. No index is needed and nothing is checked out."""
    _repo_option(parser)
    parser.add_argument("--old", help="full commit id; default the commit in the lock")
    parser.add_argument("--new", help="full commit id; without it only the old commit is read")
    parser.add_argument("--lock", type=Path, default=LOCK)
    parser.add_argument("--text", action="store_true", help="a short list for a person, only with --new")
    parser.add_argument("--crosswalk", action="store_true", help="only the names and states of each version")


def _register(args: argparse.Namespace, settings: Settings) -> int:
    git = product(args, settings)
    if args.crosswalk:
        emit(
            register.crosswalk(register.read(git, args.new or args.old or reconcile.load(args.lock)["base"]["commit"]))
        )
        return 0
    old = register.read(git, args.old or reconcile.load(args.lock)["base"]["commit"])
    if args.new is None:
        emit(old)
        return 0
    found = register.compare(old, register.read(git, args.new))
    if args.text:
        print(register.render(found), end="")
    else:
        emit(found)
    return 0


def _compatibility_options(parser: argparse.ArgumentParser) -> None:
    _repo_option(parser)
    parser.add_argument(
        "--at", action="append", required=True, metavar="ROLE=COMMIT", help="full commit id, oldest first"
    )
    parser.add_argument("--component", action="append", help="experiment id; default GF-M31, GF-M32 and GF-M38")
    parser.add_argument("--previous", type=Path, help="an earlier output, whose unchanged positions are used again")
    parser.add_argument("--lock", type=Path, default=LOCK)
    parser.add_argument("--propose-lock", metavar="ROLE", help="print what the lock would name there; writes nothing")
    parser.add_argument("--text", action="store_true", help="a short list for a person")


def _compatibility(args: argparse.Namespace, settings: Settings) -> int:
    """The lock comes first unless `--at lock=...` says otherwise. Exits 1 when the last commit may not be replayed."""
    git = product(args, settings)
    commits = [(role, commit) for role, _, commit in (at.partition("=") for at in args.at)]
    lock = reconcile.load(args.lock)
    if "lock" not in dict(commits):
        commits.insert(0, ("lock", lock["base"]["commit"]))
    if args.propose_lock:
        if args.propose_lock not in dict(commits):
            raise GefiModelError("role_unknown", args.propose_lock)
        emit(compatibility.lock_diff(git, lock, dict(commits)[args.propose_lock]))
        return 0
    previous = strict_loads(read_document(args.previous)) if args.previous else None
    found = compatibility.compatibility(git, commits, tuple(args.component or compatibility.CHAIN), previous)
    if args.text:
        print(compatibility.render(found), end="")
    else:
        emit(found)
    return 0 if found["selected"][commits[-1][0]]["replay"] == "may_be_tried" else 1


MAPS = ("packages", "cloudflare", "models", "drift", "implementations", "services", "consistency")


def _map_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("kind", choices=MAPS)
    parser.add_argument("--model", help="one model id, experiment id or slug, for models")
    parser.add_argument("--against", type=Path, help="CSV of another catalogue to hold against the implementations")
    _sha_option(parser)


def _map(args: argparse.Namespace, settings: Settings) -> int:
    index = opened(args, settings)
    if args.kind == "models":
        emit(specialists(index, args.model))
    elif args.kind == "implementations":
        graph = implementations(index, None if args.against else args.model)
        if args.against is None:
            emit(graph)
        else:
            text = args.against.read_text(encoding="utf-8")
            emit(compare_catalogue(graph, [r for r in csv.reader(text.splitlines()) if r]))
    elif args.kind == "consistency":
        found = consistency(index)
        emit(found)
        return 0 if found["consistent"] else 1
    elif args.kind == "services":
        links = Links(index)
        emit({"commit": index.commit, "components": links.components(), "endpoints": links.endpoints()})
    elif args.kind == "drift":
        emit({**drift(History(index)), "statements": statements(index)})
    else:
        emit(package_map(index) if args.kind == "packages" else cloudflare_map(index))
    return 0


def _where_options(parser: argparse.ArgumentParser) -> None:
    chosen = parser.add_mutually_exclusive_group(required=True)
    chosen.add_argument("question", nargs="?", help="a sentence; name a model, or a path or symbol in backticks")
    chosen.add_argument("--of", help="model id, experiment id, path, symbol, table or route")
    parser.add_argument("--facet", action="append", choices=FACETS, help="with --of; default all")
    _sha_option(parser)


def _where(args: argparse.Namespace, settings: Settings) -> int:
    desk = Desk(opened(args, settings))
    found = desk.about(args.of, args.facet or FACETS) if args.of else desk.ask(args.question)
    emit(found)
    return 0 if found["status"] == "ok" else 1


def _context_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("task", help="what the engineer is to do, in words")
    parser.add_argument("--profile", choices=sorted(PROFILES), required=True)
    parser.add_argument("--target", action="append", default=[], help="path, path#symbol, route, table or model id")
    parser.add_argument("--max-bytes", type=int, default=60_000)
    parser.add_argument("--inventory", type=Path, help="records that the Cloudflare connector wrote for this caller")
    parser.add_argument("--library", type=Path, help="admitted research, read as --workspace")
    parser.add_argument("--workspace")
    parser.add_argument("--project", help="whose research --library holds; a specialist request takes no other")
    _sha_option(parser)


def _context(args: argparse.Namespace, settings: Settings) -> int:
    """Without a reader for inventory or research, their profiles report what is missing."""
    inventory = None if args.inventory is None else records(args.inventory.read_bytes())
    papers = None
    if args.library is not None:
        if not args.project:
            raise context.ContextError("project_missing", "--library needs --project")
        now = format_timestamp(datetime.now(UTC))
        scope = Scope(args.workspace or "", now, now)
        papers = context.research(Library.load(strict_loads(args.library.read_bytes())), scope, project=args.project)
    desk = Desk(opened(args, settings))
    found = Assembler(desk, inventory=inventory, research=papers).package(
        args.profile, args.task, args.target, max_bytes=args.max_bytes
    )
    emit(found)
    return 0 if found["status"] == "ready" else 1


def _history_options(parser: argparse.ArgumentParser) -> None:
    chosen = parser.add_mutually_exclusive_group(required=True)
    chosen.add_argument("--of", help="path, symbol, table or route")
    chosen.add_argument("--pull", type=int)
    chosen.add_argument("--issue", type=int)
    chosen.add_argument("--since", help="full commit SHA; what landed after it")
    parser.add_argument("--limit", type=int, default=20)
    _sha_option(parser)


def _history(args: argparse.Namespace, settings: Settings) -> int:
    history = History(opened(args, settings))
    if args.of is not None:
        emit(history.of(args.of, args.limit))
    elif args.pull is not None:
        emit(history.pull(args.pull))
    elif args.issue is not None:
        emit(history.issue(args.issue))
    else:
        emit(history.between(args.since))
    return 0


def _brief_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("question")
    parser.add_argument(
        "--library", type=Path, required=True, help="admitted research; the repository holds fixtures only"
    )
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--as-of", help="what was known then; default now")
    parser.add_argument("--now", help="time of the question; default the clock")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--text", action="store_true")


def _brief(args: argparse.Namespace, settings: Settings) -> int:
    now = args.now or format_timestamp(datetime.now(UTC))
    library, scope = (
        Library.load(strict_loads(args.library.read_bytes())),
        Scope(args.workspace, args.as_of or now, now),
    )
    brief = library.brief(args.question, scope, args.limit)
    if args.text:
        print(render_brief(library, brief, scope), end="")
    else:
        emit(brief)
    return 1 if brief["failure"] else 0


def _score_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--questions", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=5)


def _score(args: argparse.Namespace, settings: Settings) -> int:
    library = Library.load(strict_loads(args.library.read_bytes()))
    emit(evaluate.research(library, strict_loads(args.questions.read_bytes()), args.limit))
    return 0


def _chart_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=("coverage", "matrix", "model", "view", "search", "cell", "cells"))
    parser.add_argument("--repo", type=Path, help="local GeFi reference clone, read only")
    parser.add_argument("--sha", required=True, help="full product commit SHA")
    parser.add_argument("--previous", help="warm the chart index at this full product commit SHA")
    parser.add_argument("--model")
    parser.add_argument("--chart")
    parser.add_argument("--series", help="series, table column or level ID")
    parser.add_argument("--field", help="exact source field")
    parser.add_argument("--concept", help="match all words against chart and field metadata")
    parser.add_argument("--row", type=int, help="zero-based ordinal in the recorded view")
    parser.add_argument("--select", action="append", help="select one field for cells, repeat for more")
    parser.add_argument("--start", type=int, help="inclusive zero-based row for cells")
    parser.add_argument("--stop", type=int, help="exclusive row for cells")
    parser.add_argument("--limit", type=int, default=20)


def _charts(args: argparse.Namespace, settings: Settings) -> int:
    required = {
        "model": ("model",),
        "view": ("model", "chart"),
        "cell": ("model", "chart", "series", "row"),
        "cells": ("model", "chart", "select", "start", "stop"),
    }
    missing = [key for key in required.get(args.action, ()) if getattr(args, key) is None]
    if missing:
        raise GefiModelError("chart_option_missing", "pass " + ", ".join(f"--{key}" for key in missing))
    repository = ChartRepository(product(args, settings))
    if args.previous:
        repository.build(args.previous)
    index = repository.build(args.sha)
    if args.action == "coverage":
        emit(index.coverage())
    elif args.action == "matrix":
        emit(index.matrix(register.read(repository.git, index.commit)))
    elif args.action == "model":
        emit(index.model(args.model))
    elif args.action == "view":
        emit(index.view(args.model, args.chart))
    elif args.action == "cell":
        answer = index.cell(args.model, args.chart, args.series, args.row)
        emit(answer)
        return 1 if answer["status"] == "unresolved" else 0
    elif args.action == "cells":
        answer = index.cells(args.model, args.chart, tuple(args.select), args.start, args.stop)
        emit(answer)
        return 1 if answer["status"] == "unresolved" else 0
    else:
        matches = index.search(
            model=args.model,
            chart=args.chart,
            series=args.series,
            field=args.field,
            concept=args.concept,
            limit=args.limit,
        )
        emit({"commit": index.commit, "matches": matches})
    return 0


PLUGIN = Plugin(
    name="repository",
    owner="session-2",
    contracts=(Answer, CiReceipt, CiExplanation, Investigation),
    commands=(
        Command("upstream", "GeFi compatibility lock (#3)", _upstream_options, _upstream),
        Command("index", "build, inspect or roll back the commit index (#9)", _index_options, _index),
        Command(
            "chart-index",
            "inspect a pinned public chart catalogue and its source evidence (#261)",
            _chart_options,
            _charts,
        ),
        Command(
            "where", "what calculates, exposes, shows, tests and hosts something (#9, #38)", _where_options, _where
        ),
        Command("context", "what one specialist needs for a task, within a size limit", _context_options, _context),
        Command("ci-log", "failed tests that a saved log names, as untrusted evidence (#15)", _log_options, _log),
        Command("register", "the product's model register at one or two commits (#121)", _register_options, _register),
        Command(
            "compatibility",
            "whether evidence about GF-M31, GF-M32 and GF-M38 fits other product commits (#170)",
            _compatibility_options,
            _compatibility,
        ),
        Command("locate", "find code by name or words (#9)", _locate_options, _locate),
        Command("impact", "what depends on a file, symbol, table or route (#9)", _impact_options, _impact),
        Command("diff-index", "moves, renames and stale references between two commits (#9)", _diff_options, _diff),
        Command(
            "map", "packages, Cloudflare files, models or stale documents of a commit (#9, #35)", _map_options, _map
        ),
        Command(
            "history", "commits, pull requests and issues of a file or symbol (#9, #23)", _history_options, _history
        ),
        Command("research-brief", "cited analyst brief or abstention (#38)", _brief_options, _brief),
        Command("research-eval", "score research retrieval on labelled questions (#38)", _score_options, _score),
        Command("ask", "cited answer or abstention (#11)", _ask_options, _ask),
        Command(
            "retrieval-eval",
            "score answers and symbol location on labelled questions (#9, #11)",
            _evaluate_options,
            _evaluate,
        ),
        Command("ci-receipt", "bind saved GitHub documents to one job attempt (#15)", _receipt_options, _receipt),
        Command("ci-import", "verify and sanitize one CI artifact (#15)", _import_options, _import),
        Command("explain-run", "classify one recorded CI job attempt (#15)", _explain_options, _explain),
        Command("investigate", "rank causes of a failing test (#23)", _investigate_options, _investigate),
        Command("plan", "cited plan for a task document (#11)", _plan_options, _plan),
    ),
)
