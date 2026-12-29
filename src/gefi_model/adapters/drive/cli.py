"""`gefi-model drive-sync`, `drive-scope`, `drive-rights`, `drive-purge` and `knowledge-status`.

Everything they need lives in the private state directory.

`<state_dir>/knowledge/` holds `policy.json` (who has which role), `guard.json` (from the evaluation custodian) and
`scopes/<alias>.json` (what may be read). The databases are created beside them.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from gefi_model.adapters.drive.index import DriveIndex, DriveScope, public_manifest
from gefi_model.adapters.drive.source import PDF, DriveReader, DriveUnavailable, FixtureDrive, GoogleDrive
from gefi_model.config import Settings
from gefi_model.errors import GefiModelError
from gefi_model.knowledge.contracts import ImportManifest, Right, RightsDecision
from gefi_model.knowledge.encryption import encryption
from gefi_model.knowledge.holdout import HoldoutGuard
from gefi_model.knowledge.policy import AdmissionPolicy, Refused, identifier, require
from gefi_model.knowledge.private import private_directory
from gefi_model.knowledge.research import ResearchStore
from gefi_model.knowledge.status import report, separation
from gefi_model.knowledge.storage import utc_now
from gefi_model.plugins import Command


def _emit(value: Any) -> None:
    sys.stdout.write(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def _home(settings: Settings) -> Path:
    home = settings.state_dir / "knowledge"
    require(home.is_dir(), "knowledge_not_configured")
    return private_directory(home, create=False)


def _configure_sync(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source", required=True, help="alias of a file in scopes/")
    parser.add_argument("--dry-run", action="store_true", help="read metadata only and write nothing")
    parser.add_argument("--private", action="store_true", help="show titles, file IDs and digests")
    _reader_options(parser, required=True)


def _reader_options(parser: argparse.ArgumentParser, *, required: bool) -> None:
    reader = parser.add_mutually_exclusive_group(required=required)
    reader.add_argument("--fixture", type=Path, metavar="DIR", help="read a synthetic Drive from a directory")
    reader.add_argument("--live", action="store_true", help="read Drive with an access token given on stdin")


def _scope_of(home: Path, source: str) -> DriveScope:
    require("/" not in identifier(source), "scope_invalid")
    scope = DriveScope.load(home / "scopes" / f"{source}.json")
    require(scope.alias == source, "scope_invalid")
    return scope


def _configure_scope(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source", required=True, help="alias of a file in scopes/")
    parser.add_argument("--accept", metavar="DIGEST", help="let the next import use exactly this wider scope, once")
    parser.add_argument("--officer", help="the rights officer who accepts it")


def _scope(args: argparse.Namespace, settings: Settings) -> int:
    home = _home(settings)
    scope = _scope_of(home, args.source)
    require((home / "drive.db").exists() and (home / "research.db").exists(), "nothing_imported")
    require((args.accept is None) == (args.officer is None), "officer_and_digest_belong_together")
    with ResearchStore(home / "research.db", AdmissionPolicy.load(home / "policy.json")) as research:
        index = DriveIndex(home / "drive.db", research, guard=None)
        if args.accept:
            index.accept_scope(scope, args.accept, officer=args.officer)
        _emit({"scope": scope.digest(), "allows_more": index.scope_change(scope), "accepted": bool(args.accept)})
        index.close()
    return 0


@contextmanager
def _stores(home: Path, policy: AdmissionPolicy, guard: HoldoutGuard, *, preview: bool) -> Iterator[DriveIndex]:
    paths = [home / name for name in ("research.db", "drive.db")]
    databases: list[Path | str] = [
        ":memory:" if preview and not path.exists() and not path.is_symlink() else path for path in paths
    ]
    with (
        ResearchStore(databases[0], policy, guard=guard, read_only=preview) as research,
        DriveIndex(databases[1], research, guard=guard, read_only=preview) as index,
    ):
        yield index


def _readiness(manifest: ImportManifest, scope_changes: list[str], shown_by: str) -> dict[str, Any]:
    """Report counts and blockers without copying file metadata, scope identifiers or excerpts."""
    items = public_manifest(manifest).items
    has_pdf = find_spec("pypdf") is not None
    reasons: Counter[str] = Counter()
    coverage: Counter[str] = Counter()
    ready, retrievable, unsupported = 0, 0, 0
    for item in items:
        coverage[item.media_type] += 1
        reason = item.reason
        unsupported += reason == "media_type_unsupported" or (item.media_type == PDF and not has_pdf)
        if reason == "dry_run" and (item.media_type != PDF or has_pdf):
            ready += 1
            retrievable += item.rights.get(Right.RAG) == "granted"
        else:
            reasons["pdf_parser_unavailable" if reason == "dry_run" else reason or "unknown"] += 1
    blockers = []
    if scope_changes:
        blockers.append("scope_approval_required")
    if shown_by == "not_shown":
        blockers.append("encryption_not_shown")
    if not ready:
        blockers.append("no_eligible_documents")
    return {
        "metadata": "checked",
        "ingestion": "not_run",
        "status": "blocked" if blockers else "partial" if reasons else "metadata_ready",
        "coverage": dict(coverage),
        "eligible_documents": ready,
        "documents_with_retrieval_rights": retrievable,
        "unsupported_documents": unsupported,
        "refusals": dict(reasons),
        "scope_changes": scope_changes,
        "encryption": shown_by,
        "blockers": blockers,
    }


def _sync(args: argparse.Namespace, settings: Settings) -> int:
    home = _home(settings)
    scope = _scope_of(home, args.source)
    policy, guard = AdmissionPolicy.load(home / "policy.json"), HoldoutGuard.load(home / "guard.json")
    reader: DriveReader
    shown_by = "not_required_for_fixture"
    if args.live:
        shown_by = encryption(home, policy, now=utc_now())
        # Real research may only land where its storage is encrypted, or where a rights officer says that it is.
        require(args.dry_run or shown_by != "not_shown", "encryption_not_shown")
        token = sys.stdin.readline().strip()
        require(token, "drive_token_missing")
        reader = GoogleDrive(lambda: token)
    else:
        try:
            reader = FixtureDrive.load(args.fixture)
        except (OSError, KeyError, TypeError, ValueError):
            raise Refused("fixture_invalid") from None
    with _stores(home, policy, guard, preview=args.dry_run) as index:
        manifest = index.sync(reader, scope, dry_run=args.dry_run)
        shown = manifest if args.private else public_manifest(manifest)
        result = {"dry_run": args.dry_run, "integration": reader.integration.value, "manifest": shown.to_wire()}
        if args.dry_run:
            changes = [] if index.scope_is_accepted(scope) else index.scope_change(scope)
            result["readiness"] = _readiness(manifest, changes, shown_by)
        if getattr(args, "report_only", False):
            _emit({"integration": reader.integration.value, **result["readiness"]})
        else:
            _emit(result)
    return 0


def _configure_readiness(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source", required=True, help="alias of a file in scopes/")
    _reader_options(parser, required=False)


def _ready(args: argparse.Namespace, settings: Settings) -> int:
    if args.fixture or args.live:
        args.dry_run, args.private, args.report_only = True, False, True
        try:
            return _sync(args, settings)
        except DriveUnavailable as error:
            blockers = [error.readiness]
        except GefiModelError as error:
            blockers = [error.code]
    else:
        blockers = ["drive_authorization_not_verified"]
        try:
            home = _home(settings)
            scope = _scope_of(home, args.source)
            policy = AdmissionPolicy.load(home / "policy.json")
            guard = HoldoutGuard.load(home / "guard.json")
            if encryption(home, policy, now=utc_now()) == "not_shown":
                blockers.append("encryption_not_shown")
            with _stores(home, policy, guard, preview=True) as index:
                if not index.scope_is_accepted(scope):
                    blockers.append("scope_approval_required")
        except GefiModelError as error:
            blockers.append(error.code)
    _emit({"metadata": "not_checked", "ingestion": "not_run", "status": "blocked", "blockers": blockers})
    return 1


def _configure_rights(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("file", type=Path, help="JSON list of rights-decision documents by a rights officer")


def _rights(args: argparse.Namespace, settings: Settings) -> int:
    home = _home(settings)
    try:
        documents = json.loads(args.file.read_text(encoding="utf-8"))
        decisions = [RightsDecision.model_validate_json(json.dumps(item)) for item in documents]
    except (OSError, TypeError, ValueError):
        raise Refused("rights_file_invalid") from None
    results: list[dict[str, Any]] = []
    with ResearchStore(home / "research.db", AdmissionPolicy.load(home / "policy.json")) as research:
        for number, decision in enumerate(decisions, 1):
            try:
                research.decide_right(decision)
                results.append({"entry": number, "ok": True})
            except GefiModelError as error:
                results.append({"entry": number, "ok": False, "code": error.code})
    _emit(results)
    return 0 if all(item["ok"] for item in results) else 1


def _purge(args: argparse.Namespace, settings: Settings) -> int:
    home = _home(settings)
    require((home / "drive.db").exists() and (home / "research.db").exists(), "nothing_to_purge")
    with ResearchStore(home / "research.db", AdmissionPolicy.load(home / "policy.json")) as research:
        index = DriveIndex(home / "drive.db", research, guard=None)
        _emit({"files_purged": len(index.purge_withdrawn())})
        index.close()
    return 0


def _status(args: argparse.Namespace, settings: Settings) -> int:
    home = _home(settings)
    require((home / "research.db").exists(), "knowledge_not_configured")
    policy, apart = AdmissionPolicy.load(home / "policy.json"), separation(home)
    with ResearchStore(home / "research.db", policy, guard=HoldoutGuard.load(home / "guard.json")) as research:
        shown = encryption(home, policy, now=research.now)
        _emit({"knowledge": report(research), "separation": apart, "encryption": shown})
    return 1 if apart["problems"] else 0


def _nothing(parser: argparse.ArgumentParser) -> None:
    del parser


COMMANDS = (
    Command("drive-purge", "erase imported text whose right or source was withdrawn", _nothing, _purge),
    Command("knowledge-status", "count fresh, stale, usable and disputed knowledge", _nothing, _status),
    Command(
        "drive-readiness",
        "report what blocks an approved Drive import without reading text",
        _configure_readiness,
        _ready,
    ),
    Command("drive-sync", "import approved Drive research, read-only", _configure_sync, _sync),
    Command("drive-scope", "show what a changed scope adds, and accept it", _configure_scope, _scope),
    Command("drive-rights", "record a rights officer's decisions", _configure_rights, _rights),
)
