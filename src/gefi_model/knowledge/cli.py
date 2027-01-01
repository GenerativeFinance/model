"""`gefi-model specialist-library`: compile the cards and compare every register, as often as wanted.

The cards and the catalogue are written to the private state directory. Only the receipt goes to stdout.
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import subprocess
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from gefi_model.canonical import digest, strict_loads
from gefi_model.config import Settings
from gefi_model.knowledge.catalogue import Export, compile_catalogue, read_export
from gefi_model.knowledge.drill import drill
from gefi_model.knowledge.intake import RegisterFile, check_package, public
from gefi_model.knowledge.library import Read, read_product, receipt, render
from gefi_model.knowledge.package import SlotList, coverage
from gefi_model.knowledge.policy import Refused, require
from gefi_model.knowledge.private import private_directory, write_private
from gefi_model.knowledge.storage import private_location, utc_now
from gefi_model.knowledge.tabular import read_csv
from gefi_model.knowledge.versions import drift, join, read_crosswalk, summary
from gefi_model.plugins import Command

_COMMIT = re.compile(r"[0-9a-f]{40}")
_FILE = re.compile(r"[^A-Za-z0-9.-]+")
REGISTER = {"file", "source_id", "revision", "authority", "complete", "covers"}


def git_reader(repo: Path, commit: str) -> Read:
    """Read files of one commit from a local clone. It fetches nothing and runs no code of the clone."""
    require(_COMMIT.fullmatch(commit) and repo.is_dir(), "product_clone_missing")

    def read(path: str) -> bytes | None:
        require(path and "\0" not in path and not path.startswith(("/", "-")), "path_invalid")
        command = ["git", "--no-replace-objects", "-C", str(repo), "cat-file", "blob", f"{commit}:{path}"]
        done = subprocess.run(command, capture_output=True, check=False, timeout=60)  # noqa: S603
        return done.stdout if done.returncode == 0 else None

    return read


def _document(path: Path, code: str) -> Any:
    try:
        return strict_loads(path.read_bytes())
    except (OSError, ValueError):
        raise Refused(code) from None


def read_registers(path: Path) -> list[Export]:
    """Exports beside a list that says what each one is. A person who may read the register writes the list."""
    listed = _document(path, "register_list_unreadable")
    require(isinstance(listed, list) and all(isinstance(i, dict) and set(i) == REGISTER for i in listed),
            "register_list_malformed")  # fmt: skip
    found = []
    for item in listed:
        name = item["file"]
        require(isinstance(name, str) and Path(name).name == name, "register_list_malformed")
        try:
            raw = (path.parent / name).read_bytes()
        except OSError:
            raise Refused("register_unreadable") from None
        require(isinstance(item["complete"], bool) and isinstance(item["covers"], list), "register_list_malformed")
        fields = {k: item[k] for k in ("source_id", "revision", "authority", "complete", "covers")}
        found.append(read_export(read_csv(raw), **fields))
    return found


def _configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--map", type=Path, required=True, help="output of `gefi-model map models` for one commit")
    parser.add_argument("--repo", type=Path, help="local GeFi clone, read only (default: GEFI_MODEL_PRODUCT_REPO)")
    parser.add_argument("--registers", type=Path, help="JSON list of register exports beside it")
    parser.add_argument("--previous", type=Path, help="an earlier receipt to compare with")


def _run(args: argparse.Namespace, settings: Settings) -> int:
    document = _document(args.map, "product_map_malformed")
    require(isinstance(document, dict), "product_map_malformed")
    repo = args.repo or settings.product_repo
    if repo is None:
        raise Refused("product_clone_missing")
    library = read_product(document, git_reader(repo, str(document.get("commit"))))
    exports = [library.export, *(read_registers(args.registers) if args.registers else [])]
    catalogue = compile_catalogue(exports)
    previous = _document(args.previous, "previous_receipt_malformed") if args.previous else None
    made = receipt(library, catalogue, previous)
    home = private_directory(settings.state_dir / "library")
    entries = {
        m: {"kind": e.row.kind, "parent": e.row.parent_id, "version": e.row.version, "problems": catalogue.problems(m)}
        for m, e in catalogue.entries.items()
    }
    for name, value in (
        ("cards.json", {i: card.to_wire() for i, card in library.cards.items()}),
        ("catalogue.json", {"entries": entries, "duplicates": list(catalogue.duplicates)}),
        ("receipt.json", made),
    ):
        text = json.dumps(value, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
        write_private(home / name, text.encode())
    cards = private_directory(home / "cards")
    for old in cards.glob("*.md"):  # A card of a definition that is gone would look current.
        old.unlink()
    for model_id, card in library.cards.items():
        page = cards / f"{digest(model_id)[:12]}-{_FILE.sub('-', model_id)}.md"
        write_private(page, render(card).encode())
    sys.stdout.write(json.dumps({k: v for k, v in made.items() if k != "ids"}, indent=2, sort_keys=True) + "\n")
    return 0 if not library.refused else 1


def _coverage_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--map", type=Path, required=True, help="output of `gefi-model map models` for one commit")
    parser.add_argument("--repo", type=Path, help="local GeFi clone, read only (default: GEFI_MODEL_PRODUCT_REPO)")
    parser.add_argument("--slots", type=Path, action="append", default=[], help="a list of knowledge slots")


def _coverage(args: argparse.Namespace, settings: Settings) -> int:
    """Rows go to the private state directory, counts to stdout. No package is made, so none is counted."""
    document = _document(args.map, "product_map_malformed")
    require(isinstance(document, dict), "product_map_malformed")
    repo = args.repo or settings.product_repo
    if repo is None:
        raise Refused("product_clone_missing")
    library = read_product(document, git_reader(repo, str(document.get("commit"))))
    wanted = []
    for path in args.slots:
        try:
            wanted.append(SlotList.model_validate(_document(path, "slots_malformed"), strict=False))
        except ValidationError:
            raise Refused("slots_malformed") from None
    made = coverage(library, wanted, ())
    home = private_directory(settings.state_dir / "library")
    write_private(home / "coverage.json", (json.dumps(made, indent=1, sort_keys=True) + "\n").encode())
    sys.stdout.write(
        json.dumps({k: v for k, v in made.items() if k not in ("rows", "families")}, indent=2, sort_keys=True) + "\n"
    )
    return 0


def _versions_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--map", type=Path, required=True, help="output of `gefi-model map models` for one commit")
    parser.add_argument("--crosswalk", type=Path, required=True, help="output of `gefi-model register --crosswalk`")
    parser.add_argument("--previous", type=Path, help="the crosswalk of an earlier commit")
    parser.add_argument("--repo", type=Path, help="local GeFi clone, read only (default: GEFI_MODEL_PRODUCT_REPO)")
    parser.add_argument("--registers", type=Path, help="JSON list of register exports beside it")


def _bytes(path: Path, code: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        raise Refused(code) from None


def _versions(args: argparse.Namespace, settings: Settings) -> int:
    """Rows go to the private state directory, because registers may name unpublished models. Counts go to stdout."""
    document = _document(args.map, "product_map_malformed")
    require(isinstance(document, dict), "product_map_malformed")
    repo = args.repo or settings.product_repo
    if repo is None:
        raise Refused("product_clone_missing")
    crosswalk = read_crosswalk(_bytes(args.crosswalk, "crosswalk_unreadable"))
    previous = read_crosswalk(_bytes(args.previous, "crosswalk_unreadable")) if args.previous else None
    require(crosswalk.commit == document.get("commit"), "commits_differ")
    library = read_product(document, git_reader(repo, crosswalk.commit))
    catalogue = compile_catalogue([library.export, *(read_registers(args.registers) if args.registers else [])])
    joined = join(catalogue, crosswalk)
    changed = drift(previous, crosswalk) if previous else None
    home = private_directory(settings.state_dir / "library")
    kept = {"commit": crosswalk.commit, "entries": joined, "drift": changed}
    write_private(home / "versions.json", (json.dumps(kept, indent=1, sort_keys=True) + "\n").encode())
    sys.stdout.write(json.dumps(summary(crosswalk, joined, previous), indent=2, sort_keys=True) + "\n")
    return 0


def _drill_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--each", type=int, default=5, help="groups with each defect in each kind of table")


def _drill(args: argparse.Namespace, _: Settings) -> int:
    sys.stdout.write(json.dumps(drill(args.seed, each=args.each), indent=2, sort_keys=True) + "\n")
    return 0


def _intake_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("package", type=Path, help="private folder with package.json and the exported files")


def _intake(args: argparse.Namespace, settings: Settings) -> int:
    folder = private_location(args.package)
    package = _document(folder / "package.json", "package_unreadable")
    require(isinstance(package, dict) and set(package) == {"expected", "registers"}, "package_malformed")
    listed, files, named = [], {}, {"package.json"}
    try:
        for entry in package["registers"]:
            item = {**entry}
            name = item.pop("file")
            require(isinstance(name, str) and Path(name).name == name and name != "package.json", "package_malformed")
            register = RegisterFile.model_validate_json(json.dumps(item))
            listed.append(register)
            named.add(name)
            if (folder / name).is_file():
                files[register.source_id] = (folder / name).read_bytes()
        expected = [str(name) for name in package["expected"]]
    except (KeyError, TypeError, ValidationError):
        raise Refused("package_malformed") from None
    home = private_directory(settings.state_dir / "library")
    secret, last = home / "intake.key", home / "intake.json"
    if not secret.exists():
        write_private(secret, secrets.token_bytes(32))
    previous = _document(last, "previous_report_malformed") if last.exists() else None
    # Only the names are looked at. A name that begins with a dot is the file manager's own.
    unlisted = sum(entry.name not in named and not entry.name.startswith(".") for entry in folder.iterdir())
    report = check_package(
        listed,
        files,
        key=secret.read_bytes(),
        now=utc_now(),
        expected=expected,
        previous=previous,
        unlisted=unlisted,
    )
    # A package with problems must not become the measure for the next one.
    target = last if report["ready_for_review"] else home / "intake-refused.json"
    write_private(target, (json.dumps(report, indent=1, sort_keys=True) + "\n").encode())
    sys.stdout.write(json.dumps(public(report), indent=2, sort_keys=True) + "\n")
    return 0 if report["ready_for_review"] else 1


COMMANDS = (
    Command("specialist-library", "compile specialist cards and reconcile the registers", _configure, _run),
    Command("specialist-coverage", "say for every definition what a knowledge package lacks",
            _coverage_options, _coverage),
    Command("specialist-versions", "join each definition with what the product records about its versions",
            _versions_options, _versions),
    Command("data-quality-drill", "plant known defects in invented tables and count what the checks find",
            _drill_options, _drill),
    Command("register-intake", "check exported registers against their statement and the last package",
            _intake_options, _intake),
)  # fmt: skip
