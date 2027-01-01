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
    prefix, sep, _ = (test_id or "").partition("::")
    if sep and prefix.endswith(".py"):
        path = prefix if prefix.startswith(ROOT + "/") else f"{ROOT}/{prefix}"
        return path if exists(index, path) and index.file(path)[8] else None
    hint = file if file and file.endswith(".py") and exists(index, file) and index.file(file)[8] else None
    if not test_id or not DOTTED.fullmatch(test_id):
        return hint
    module = test_id.split(".", 1)[0] + ".py"
    rows = index.db.execute(
        "SELECT path FROM files WHERE test=1 AND path LIKE 'platform/%' AND path LIKE ?", (f"%/{module}",)
    )
    found = [p for (p,) in rows if isinstance(p, str) and posixpath.basename(p) == module]
    if len(found) == 1:
        return found[0]
    matching = [p for p in found if index.test_symbol(p, test_id) is not None]
    return matching[0] if len(matching) == 1 else None


def _python(index: Index, test_id: str | None, file: str | None) -> ReplayCommand | None:
    if test_id and "::" in test_id:
        return None  # The pinned replay template uses unittest, not pytest selection syntax.
    path = python_file(index, test_id, file)
    if path is None or not path.startswith(ROOT + "/"):
        return None
    folder, module = posixpath.split(path.removeprefix(ROOT + "/"))
    name, scope = module.removesuffix(".py"), "file"
    if test_id and DOTTED.fullmatch(test_id) and index.test_symbol(path, test_id) is not None:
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
