"""Session 2 commands: GeFi compatibility, repository index, cited answers, CI diagnosis and regression analysis."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from gefi_model.adapters.repo.files import pretty, write_atomic
from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.upstream import reconcile
from gefi_model.adapters.repo.upstream.report import render
from gefi_model.cli import emit
from gefi_model.config import Settings
from gefi_model.errors import GefiModelError, ReasonCode
from gefi_model.plugins import Command, Plugin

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
        write_atomic(args.docs, render(lock).encode())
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


PLUGIN = Plugin(
    name="repository",
    owner="session-2",
    commands=(Command("upstream", "GeFi compatibility lock (#3)", _upstream_options, _upstream),),
)
