"""Command line. Results go to stdout as JSON; errors go to stderr as JSON with a stable `code`.

Exit codes: 0 success, 1 a check failed or a request was refused, 2 wrong usage.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from gefi_model import __version__
from gefi_model.canonical import MAX_DOCUMENT_BYTES
from gefi_model.config import load_settings
from gefi_model.contracts import ContractRegistry, Task, schema_filename
from gefi_model.errors import ContractError, GefiModelError, ReasonCode
from gefi_model.plugins import Loaded, load_plugins

BUILT_IN = frozenset({"doctor", "validate", "schema"})


def emit(value: Any) -> None:
    sys.stdout.write(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def read_document(name: str) -> bytes:
    """Read a bounded file, or stdin when the name is `-`."""
    try:
        if name == "-":
            raw = sys.stdin.buffer.read(MAX_DOCUMENT_BYTES + 1)
        else:
            with Path(name).open("rb") as handle:
                raw = handle.read(MAX_DOCUMENT_BYTES + 1)
    except OSError as error:
        raise ContractError(ReasonCode.NOT_FOUND, f"cannot read {name}: {type(error).__name__}") from None
    return raw


def render_schema(registry: ContractRegistry, name: str) -> str:
    return json.dumps(registry.json_schema(name), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _doctor(args: argparse.Namespace, loaded: Loaded) -> int:
    """Offline self-check. Absence of an optional component is reported, never hidden."""
    settings = load_settings(args.config)
    python_ok = sys.version_info[:2] == (3, 12)
    ok = python_ok and not loaded.problems
    emit(
        {
            "ok": ok,
            "version": __version__,
            "python": {"version": sys.version.split()[0], "ok": python_ok},
            "contracts": loaded.registry.names(),
            "plugins": [{"name": p.name, "owner": p.owner} for p in loaded.plugins],
            "problems": [p.to_json() for p in loaded.problems],
            "product_repo": "configured" if settings.product_repo else "not_configured",
            "network_used": False,
        }
    )
    return 0 if ok else 1


def _validate(args: argparse.Namespace, loaded: Loaded) -> int:
    from datetime import UTC, datetime

    from gefi_model.policy.checks import check_task

    results = []
    for name in args.files:
        try:
            document = loaded.registry.parse(read_document(name))
            if args.policy and isinstance(document, Task):
                check_task(document, load_settings(args.config), datetime.now(UTC))
            results.append({"file": name, "ok": True, "contract": document.CONTRACT, "digest": document.digest()})
        except GefiModelError as error:
            results.append({"file": name, "ok": False, "error": error.to_json()})
    emit(results)
    return 0 if all(r["ok"] for r in results) else 1


def _schema(args: argparse.Namespace, loaded: Loaded) -> int:
    expected = {schema_filename(name): render_schema(loaded.registry, name) for name in loaded.registry.names()}
    directory: Path = args.dir
    if args.action == "write":
        directory.mkdir(parents=True, exist_ok=True)
        for filename, text in expected.items():
            (directory / filename).write_text(text, encoding="utf-8")
        emit({"written": sorted(expected)})
        return 0
    drift = [
        filename
        for filename, text in expected.items()
        if not (directory / filename).is_file() or (directory / filename).read_text(encoding="utf-8") != text
    ]
    # `<name>.v<N>.schema.json` is generated from a contract. Other files in the directory are not ours.
    stale = [p.name for p in directory.glob("*.v*.schema.json") if p.name not in expected]
    emit({"ok": not drift and not stale, "drift": sorted(drift), "stale": sorted(stale)})
    return 0 if not drift and not stale else 1


def build_parser(loaded: Loaded) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gefi-model", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--config", type=Path, help="TOML file (default: gefi-model.toml if present)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="offline self-check").set_defaults(run=_doctor)
    validate = commands.add_parser("validate", help="validate contract documents and print their digests")
    validate.add_argument("files", nargs="+", help="JSON file, or - for stdin")
    validate.add_argument("--policy", action="store_true", help="also check tasks against local limits")
    validate.set_defaults(run=_validate)
    schema = commands.add_parser("schema", help="write or check the published JSON schemas")
    schema.add_argument("action", choices=["check", "write"])
    schema.add_argument("--dir", type=Path, default=Path("schemas"))
    schema.set_defaults(run=_schema)
    for plugin in loaded.plugins:
        for command in plugin.commands:
            sub = commands.add_parser(command.name, help=command.help)
            command.configure(sub)
            sub.set_defaults(plugin_run=command.run)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    loaded = load_plugins(reserved=BUILT_IN)
    args = build_parser(loaded).parse_args(argv)
    try:
        if hasattr(args, "plugin_run"):
            return int(args.plugin_run(args, load_settings(args.config)))
        return int(args.run(args, loaded))
    except GefiModelError as error:
        sys.stderr.write(json.dumps({"error": error.to_json()}, sort_keys=True) + "\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
