"""`gefi-model ts-review`, `gefi-model ts-change` and `gefi-model ts-cases`."""

from __future__ import annotations

import argparse
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

from gefi_model.cli import emit
from gefi_model.config import Settings
from gefi_model.contracts import format_timestamp
from gefi_model.errors import ConfigError, GefiModelError, ReasonCode
from gefi_model.paths import covers, normalize_path
from gefi_model.plugins import Command, Plugin
from gefi_model.profiles.typescript import Finding, ReviewReport, SourceSet, review
from gefi_model.profiles.typescript.change import review_change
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
    contracts=(Finding, ReviewReport),
    commands=(
        Command("ts-review", "review TypeScript at a commit with deterministic rules", _review_arguments, _review),
        Command("ts-change", "list the checks that a TypeScript change removes or weakens", _change_arguments, _change),
        Command("ts-cases", "score the review rules on seeded and clean cases", _case_arguments, _cases),
    ),
)
