"""Rehearse a locked connector package and GeFi wheel in a disposable consumer environment."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from time import perf_counter

ROOT = Path(__file__).resolve().parents[3]
PACKAGE = "@generativefinance/cloudflare-connector"


def command(*words: str, cwd: Path) -> str:
    done = subprocess.run(words, cwd=cwd, check=True, stdout=subprocess.PIPE, timeout=300, text=True)
    return done.stdout.strip()


def sha(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def unpack(archive: Path, destination: Path) -> None:
    with tarfile.open(archive, "r:*") as contents:
        contents.extractall(destination, filter="data")


def rehearse(stage: Path, revision: str) -> dict[str, object]:
    start = perf_counter()
    archive = stage / "source.tar"
    command("git", "archive", "--format=tar", f"--output={archive}", revision, cwd=ROOT)
    source = stage / "source"
    unpack(archive, source)
    package = source / "connectors" / "cloudflare"
    npm = shutil.which("npm")
    node = shutil.which("node")
    uv = shutil.which("uv")
    if npm is None or node is None or uv is None:
        raise RuntimeError("Node, npm and uv are required")
    lock = ("ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund")
    command(npm, *lock, cwd=package)
    command(npm, "run", "build", cwd=package)
    packed = json.loads(
        command(npm, "pack", "--offline", "--ignore-scripts", "--json", "--pack-destination", str(stage), cwd=package)
    )
    artifact = stage / packed[0]["filename"]

    consumer = stage / "consumer"
    consumer.mkdir()
    locked = stage / "locked-dependencies"
    locked.mkdir()
    for name in ("package.json", "package-lock.json"):
        shutil.copyfile(package / name, locked / name)
    # Install exactly the packed package's production dependencies from the existing lock, without resolving a new lock.
    command(npm, *lock, "--omit=dev", cwd=locked)
    (locked / "node_modules").rename(consumer / "node_modules")
    extracted = stage / "npm-package"
    unpack(artifact, extracted)
    installed = consumer / "node_modules" / PACKAGE
    installed.parent.mkdir(exist_ok=True)
    (extracted / "package").rename(installed)
    # A host loads the public SDK and schema exports from the consumer directory.
    sdk = json.loads(
        command(
            node,
            "--input-type=module",
            "-e",
            f"import {{ TOOLS, CONTRACT }} from '{PACKAGE}'; "
            "import { plainInput } from "
            f"{json.dumps((installed / 'dist' / 'mcp' / 'plain.js').as_uri())}; "
            "import { createRequire } from 'node:module'; const load = createRequire(import.meta.url); "
            "const schema = name => { "
            f"const {{ $schema, ...body }} = load('{PACKAGE}/schemas/' + name); return body; }}; "
            "const tools = Object.fromEntries(Object.keys(TOOLS).map(name => [name, { "
            "inputSchema: plainInput({ type: 'object', ...schema(name + '.input.json') }).schema, "
            "outputSchema: { type: 'object', oneOf: [schema(name + '.result.json'), schema('failure.json')] }, "
            "}])); console.log(JSON.stringify({ contract: CONTRACT, tools }));",
            cwd=consumer,
        )
    )
    (consumer / "sdk-schemas.json").write_text(json.dumps(sdk["tools"]))

    wheel_folder = stage / "wheels"
    command(uv, "build", "--offline", "--wheel", "--out-dir", str(wheel_folder), cwd=source)
    (wheel,) = wheel_folder.glob("*.whl")
    venv = consumer / "python"
    interpreter = venv / "bin" / "python"
    requirements = stage / "requirements.txt"
    command(
        uv,
        "export",
        "--offline",
        "--locked",
        "--no-dev",
        "--no-emit-project",
        "--output-file",
        str(requirements),
        cwd=source,
    )
    command(uv, "venv", "--offline", "--python", sys.executable, str(venv), cwd=consumer)
    command(uv, "pip", "sync", "--offline", "--python", str(interpreter), str(requirements), cwd=consumer)
    command(uv, "pip", "install", "--offline", "--no-deps", "--python", str(interpreter), str(wheel), cwd=consumer)

    for name in ("cf_mcp.py", "controller_port.py", "transcript-core.json"):
        shutil.copyfile(package / "clients" / name, consumer / name)
    probe = consumer / "installed_probe.py"
    shutil.copyfile(package / "evaluation" / probe.name, probe)
    setup_ms = round(1000 * (perf_counter() - start), 1)
    results = []
    for entry in (package / "mcp" / "offline.ts", installed / "dist" / "mcp" / "offline.js"):
        results.append(
            json.loads(command(str(interpreter), "-E", "-s", "-B", str(probe), node, str(entry), cwd=consumer))
        )
    expected, actual = results
    for before, after in zip(expected["sessions"], actual["sessions"], strict=True):
        for key in (
            "protocol",
            "discovery",
            "tool_names",
            "transcript",
            "invalid_input_variant",
            "controller",
            "interruption",
            "recovery",
        ):
            if before[key] != after[key]:
                raise RuntimeError(f"installed connector differs from source in {key}")
    return {
        "contract": "cf.evaluation.installed.v1",
        "revision": revision,
        "tree": command("git", "rev-parse", f"{revision}^{{tree}}", cwd=ROOT),
        "locks": {"npm": sha(package / "package-lock.json"), "python": sha(source / "uv.lock")},
        "artifacts": {"connector_sha256": sha(artifact), "wheel_sha256": sha(wheel)},
        "node": command(node, "--version", cwd=consumer),
        "python": command(str(interpreter), "--version", cwd=consumer),
        "sdk_contract": sdk["contract"],
        "sdk_tool_schema_pairs": len(sdk["tools"]),
        "setup_ms": setup_ms,
        "source": expected,
        "installed": actual,
        "integration": "mock",
        "qualifies": False,
        "authorizes": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", help="full commit SHA (defaults to HEAD)")
    args = parser.parse_args()
    if args.revision is not None and not re.fullmatch(r"[0-9a-f]{40}", args.revision):
        parser.error("--revision must be a full commit SHA")
    revision = command("git", "rev-parse", "--verify", f"{args.revision or 'HEAD'}^{{commit}}", cwd=ROOT)
    with tempfile.TemporaryDirectory(prefix="gefi-installed-") as stage:
        print(json.dumps(rehearse(Path(stage), revision), indent=2))


if __name__ == "__main__":
    main()
