"""`gefi-model ts-review`, `ts-change`, `ts-context` and `ts-cases`. The repository index gives the relations."""

from __future__ import annotations

import argparse
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.query import Index, QueryError
from gefi_model.adapters.repo.store import Store
from gefi_model.canonical import sha256_hex
from gefi_model.cli import emit
from gefi_model.config import Settings
from gefi_model.contracts import format_timestamp
from gefi_model.errors import ConfigError, GefiModelError, ReasonCode
from gefi_model.paths import covers, normalize_path
from gefi_model.plugins import Command, Plugin
from gefi_model.profiles.typescript import Finding, ReviewReport, SourceSet, review
from gefi_model.profiles.typescript.assisted import AssistedReview, batches, proposal_prompt
from gefi_model.profiles.typescript.assisted_evaluate import EvaluationPlan, ReviewEvaluation
from gefi_model.profiles.typescript.change import review_change
from gefi_model.profiles.typescript.context import Related, understand
from gefi_model.profiles.typescript.evaluate import evaluate, evaluate_changes, load_cases, qualification
from gefi_model.profiles.typescript.ownership import AREAS, PRODUCT_PIN, PRODUCT_REPO


def _git(repo: Path, *arguments: str) -> bytes:
    # Read-only plumbing. Hooks, filters and configured commands do not run for these subcommands.
    done = subprocess.run(  # noqa: S603
        ["git", "--no-optional-locks", "-C", str(repo), *arguments],  # noqa: S607
        capture_output=True,
        check=False,
        timeout=60,
    )
    if done.returncode:
        raise GefiModelError(ReasonCode.NOT_FOUND, f"git {arguments[0]} failed; check the clone, commit and paths")
    return done.stdout


def read_commit(repo: Path, commit_sha: str, scopes: tuple[str, ...]) -> dict[str, bytes]:
    """TypeScript files at a commit, plus the files that show the product's central guarantees."""
    if len(commit_sha) != 40 or not all(c in "0123456789abcdef" for c in commit_sha):
        raise GefiModelError(ReasonCode.INVALID_SHA, "give the full commit SHA")
    wanted = [*map(normalize_path, scopes), *(path for area in AREAS[:2] for path, _ in area.markers)]
    listed = _git(repo, "ls-tree", "-r", "-z", "--name-only", commit_sha).decode().split("\0")
    chosen = [p for p in listed if p.endswith((".ts", ".tsx")) and any(covers(scope, p) for scope in wanted)]
    if not any(covers(scope, path) for scope in wanted[: len(scopes)] for path in chosen):
        raise GefiModelError(ReasonCode.NOT_FOUND, "no TypeScript file is under those paths")
    return {path: _git(repo, "cat-file", "blob", f"{commit_sha}:{path}") for path in chosen}


def _review_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("paths", nargs="+", help="files or directories, relative to the repository root")
    parser.add_argument("--clone", type=Path, help="local clone (default: product_repo from the settings)")
    parser.add_argument("--repo", default=PRODUCT_REPO)
    parser.add_argument("--commit", default=PRODUCT_PIN, help="full commit SHA")


def _review(args: argparse.Namespace, settings: Settings) -> int:
    clone = args.clone or settings.product_repo
    if clone is None:
        raise ConfigError(ReasonCode.INVALID_CONFIG, "set product_repo or pass --clone")
    files = read_commit(clone, args.commit, tuple(args.paths))
    report = review(SourceSet(args.repo, args.commit, files, format_timestamp(datetime.now(UTC))))
    emit(report.to_wire())
    return 0


def read_change(repo: Path, base: str, head: str) -> tuple[dict[str, str], dict[str, str]]:
    """The TypeScript files that differ between two commits, as they were and as they are."""
    for sha in (base, head):
        if len(sha) != 40 or not all(c in "0123456789abcdef" for c in sha):
            raise GefiModelError(ReasonCode.INVALID_SHA, "give full commit SHAs")
    listed = _git(repo, "diff-tree", "-r", "-z", "--no-renames", "--name-status", base, head).decode().split("\0")
    before, after = {}, {}
    for status, path in zip(listed[::2], listed[1::2], strict=False):
        if not path.endswith((".ts", ".tsx")):
            continue
        if status != "A":
            before[path] = _git(repo, "cat-file", "blob", f"{base}:{path}").decode("utf-8", "replace")
        if status != "D":
            after[path] = _git(repo, "cat-file", "blob", f"{head}:{path}").decode("utf-8", "replace")
    if not before and not after:
        raise GefiModelError(ReasonCode.NOT_FOUND, "no TypeScript file differs between those commits")
    return before, after


def _change_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("base", help="full commit SHA before the change")
    parser.add_argument("head", help="full commit SHA after the change")
    parser.add_argument("--clone", type=Path, help="local clone (default: product_repo from the settings)")


def _change(args: argparse.Namespace, settings: Settings) -> int:
    clone = args.clone or settings.product_repo
    if clone is None:
        raise ConfigError(ReasonCode.INVALID_CONFIG, "set product_repo or pass --clone")
    before, after = read_change(clone, args.base, args.head)
    emit(
        {
            "base": args.base,
            "head": args.head,
            "files": sorted({*before, *after}),
            "notes": [note.to_json() for note in review_change(before, after)],
            "meaning": "A note is a question for the reviewer. No note does not mean that the change is safe.",
        }
    )
    return 0


class IndexRelations:
    """Callers, routes, tests and callees from the repository index (#9). The index may be of the older commit."""

    def __init__(self, index: Index, users: int = 12) -> None:
        self._index, self._users = index, users

    def _text(self, path: str, first: int, last: int) -> str | None:
        try:
            return self._index.lines(path, first, min(last, first + 79)).decode("utf-8", "replace")
        except QueryError:  # withheld, or gone
            return None

    def around(self, path: str, name: str, code: str) -> list[Related]:
        found: list[Related] = []
        target = f"{path}#{name}" if re.fullmatch(r"\w+", name) else f"route:{name}"
        try:
            users = self._index.impact(target, depth=2, limit=self._users).affected
        except QueryError:
            users = []  # New code, or top-level lines. The index cannot know who uses it.
        for user in users:
            span = self._index.enclosing(user["path"], user["line"])
            first, last = (span.start, span.end) if span else (user["line"], user["line"] + 10)
            if (text := self._text(user["path"], first, last)) is not None:
                kind: Literal["tested_by", "called_by"] = "tested_by" if user["test"] else "called_by"
                label = user["symbol"] or f"line {user['line']}"
                found.append(Related(kind, user["path"], label, first, text, user["certainty"], self._index.commit))
        called = dict.fromkeys(re.findall(r"\b(\w{3,})\s*\(", code))
        for callee in called:
            spans = [s for s in self._index.symbols(callee, 3) if (s.path, s.name) != (path, name)]
            if len(spans) == 1 and (text := self._text(spans[0].path, spans[0].start, spans[0].end)) is not None:
                found.append(
                    Related("calls", spans[0].path, callee, spans[0].start, text, "possible", self._index.commit)
                )
        return found


def _context_arguments(parser: argparse.ArgumentParser) -> None:
    _change_arguments(parser)
    parser.add_argument("--index", help="commit of the repository index to read relations from (see `index build`)")
    parser.add_argument("--show", action="store_true", help="print the units, not only their sizes")


def _context(args: argparse.Namespace, settings: Settings) -> int:
    clone = args.clone or settings.product_repo
    if clone is None:
        raise ConfigError(ReasonCode.INVALID_CONFIG, "set product_repo or pass --clone")
    before, after = read_change(clone, args.base, args.head)
    relations = None
    if args.index:
        relations = IndexRelations(Index(Git(clone), Store(settings.state_dir / "index").open(args.index)[0]))
    context = understand(before, after, relations)
    groups, omitted = batches(context)
    emit(
        {
            "base": args.base,
            "head": args.head,
            "relations_from": args.index,
            "units": [
                u.to_json()
                if args.show
                else {
                    "path": u.path,
                    "name": u.name,
                    "line": u.line_start,
                    "new": not u.before,
                    "notes": len(u.notes),
                    "related": len(u.related),
                }
                for u in context.units
            ],
            "prompts": [{"bytes": len(p), "sha256": sha256_hex(p)} for p in map(proposal_prompt, groups)],
            "omitted": [*context.omitted, *omitted, *context.removed_files],
            "meaning": "What an approved model would be shown. Nothing was sent, and no model took part.",
        }
    )
    return 0


def _case_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dir", type=Path, default=Path("cases/ts"))
    parser.add_argument("--changes", action="store_true", help="score the change reader instead of the rules")
    parser.add_argument("--receipt", action="store_true", help="print an (inconclusive) qualification receipt")


def _cases(args: argparse.Namespace, settings: Settings) -> int:
    if args.changes:
        emit(evaluate_changes(load_cases(args.dir)).to_json())
        return 0
    result = evaluate(load_cases(args.dir))
    if args.receipt:
        now = datetime.now(UTC)
        suite = f"typescript-{args.dir.name}"
        emit(qualification(result, suite, format_timestamp(now), format_timestamp(now + timedelta(days=30))).to_wire())
        return 0
    emit(
        {
            "total": result.total().to_json(),
            "by_class": {name: score.to_json() for name, score in result.by_class.items()},
            "clean": {"quiet": result.quiet_clean_variants, "total": result.clean_variants},
            "missed": result.missed,
            "false_alarms": result.false_alarms,
        }
    )
    return 0


PLUGIN = Plugin(
    name="typescript",
    owner="workspace",
    contracts=(Finding, ReviewReport, AssistedReview, EvaluationPlan, ReviewEvaluation),
    commands=(
        Command("ts-review", "review TypeScript at a commit with deterministic rules", _review_arguments, _review),
        Command("ts-change", "list the checks that a TypeScript change removes or weakens", _change_arguments, _change),
        Command(
            "ts-context", "show what a model-assisted review would read; sends nothing", _context_arguments, _context
        ),
        Command("ts-cases", "score the review rules on seeded and clean cases", _case_arguments, _cases),
    ),
)
