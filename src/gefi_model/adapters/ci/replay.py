"""Commands that repeat one check. Templates only: an artifact chooses among them but never writes one.

A file or test name from an artifact is used only after it was found in the indexed commit. The forms follow
`platform/ci/run.py` and are proposals for an isolated executor. This package never starts them.
"""

from __future__ import annotations

import posixpath
import re

from gefi_model.adapters.ci.contracts import ReplayCommand
from gefi_model.adapters.repo.query import Index, QueryError

ROOT = "platform"
LANES = ("typescript", "python", "rust", "contracts", "financial", "containers", "research")
VITEST = {"typescript-" + name: name for name in ("schemas", "db", "api", "calc", "ai-tools")}
COMMANDS = {
    "typescript-typecheck": ("pnpm", "typecheck"),
    "web-lint": ("pnpm", "--filter", "@gefi/web", "lint"),
    "platform-build": ("pnpm", "build"),
}
PYTHON_PATHS = ("evaluation", "services/contracts", "ci")
CRATES = {
    "secure-aggregation": "services/secure-aggregation/Cargo.toml",
    "zk-verifier": "services/zk-verifier/Cargo.toml",
    "service-contracts": "packages/service-contracts/Cargo.toml",
}
DOTTED = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*){1,8}")


def exists(index: Index, path: str) -> bool:
    try:
        index.file(path)
    except QueryError:
        return False
    return True


def lane_command(lane: str) -> ReplayCommand | None:
    if lane not in LANES:
        return None
    return ReplayCommand(scope="lane", cwd=ROOT, argv=("python3", "ci/run.py", lane), environment={})


def python_file(index: Index, test_id: str | None, file: str | None) -> str | None:
    """The test module: the failing file, or the one file in the index that the dotted test name can mean."""
    if file and file.endswith(".py") and posixpath.basename(file).startswith("test_") and exists(index, file):
        return file
    if not test_id or not DOTTED.fullmatch(test_id):
        return None
    rows = index.db.execute(
        "SELECT path FROM files WHERE path LIKE 'platform/%' AND path LIKE ?", (f"%/{test_id.split('.')[0]}.py",)
    ).fetchall()
    found = [p for (p,) in rows if posixpath.basename(p) == test_id.split(".")[0] + ".py"]
    return found[0] if len(found) == 1 else None


def _python(index: Index, test_id: str | None, file: str | None) -> ReplayCommand | None:
    path = python_file(index, test_id, file)
    if path is None or not path.startswith(ROOT + "/"):
        return None
    folder, module = posixpath.split(path.removeprefix(ROOT + "/"))
    name, scope = module.removesuffix(".py"), "file"
    parts = (test_id or "").split(".")
    if test_id and DOTTED.fullmatch(test_id) and parts[0] == name:
        text = index.data(path).decode(errors="replace")
        if all(re.search(rf"^\s*(?:class|(?:async )?def) {re.escape(p)}\b", text, re.M) for p in parts[1:]):
            name, scope = test_id, "test"
    paths = ":".join(dict.fromkeys((folder, posixpath.dirname(folder), *PYTHON_PATHS)))
    environment = {"PYTHONPATH": paths, "PYTHONDONTWRITEBYTECODE": "1"}
    argv = ("python3", "-m", "unittest", "-v", name)
    return ReplayCommand(scope="test" if scope == "test" else "file", cwd=ROOT, argv=argv, environment=environment)


def command(index: Index | None, lane: str, check: str, test_id: str | None, file: str | None) -> ReplayCommand | None:
    """The narrowest template that fits, down to the whole lane."""
    if check in COMMANDS:
        return ReplayCommand(scope="check", cwd=ROOT, argv=COMMANDS[check], environment={})
    if index is not None:
        if lane == "python" and (found := _python(index, test_id, file)):
            return found
        if check in VITEST:
            package = VITEST[check]
            home = f"{ROOT}/{'apps' if package == 'api' else 'packages'}/{package}/"
            argv: tuple[str, ...] = ("pnpm", "--filter", f"@gefi/{package}", "exec", "vitest", "run")
            if file and file.startswith(home) and exists(index, file):
                return ReplayCommand(scope="file", cwd=ROOT, argv=(*argv, file.removeprefix(home)), environment={})
            return ReplayCommand(scope="check", cwd=ROOT, argv=argv, environment={})
        crate = next((c for c in CRATES if check == f"{c}-tests"), None)
        if crate and exists(index, f"{ROOT}/{CRATES[crate]}"):
            argv = ("cargo", "test", "--locked", "--manifest-path", CRATES[crate])
            return ReplayCommand(scope="check", cwd=ROOT, argv=argv, environment={})
    return lane_command(lane)
