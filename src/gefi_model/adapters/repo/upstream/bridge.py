"""Run the pinned upstream package without copying it into this repository (model #3, #9, #15, #23).

GeFi is proprietary, so its source is never vendored. `Bridge` reads `platform/ci/intelligence` from Git objects of a
local clone, checks every blob against `contracts/gefi-lock.json`, unpacks it to the untracked local state
directory, and calls it in a child process:

- `python -I`, a five-variable environment, a private working directory and a time limit;
- a new user and network namespace when the machine allows it (`network: "none"`), otherwise `network: "host"`. The
  answer always says which one was used;
- documents go in and out as files. Nothing in a request is executed.

This is a compatibility boundary for the owner's own reviewed code. It is not a sandbox for untrusted code: that is #13.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from gefi_model.adapters.repo.git import Git
from gefi_model.errors import GefiModelError

PACKAGE = "platform/ci/intelligence"
OPERATIONS = ("index", "ci_import")
CHILD = Path(__file__).with_name("bridge_child.py")


INDEX_SCHEMAS = {
    "index": "gefi.repo-index/v1",
    "graph": "gefi.repo-graph/v1",
    "routes": "gefi.repo-routes/v1",
    "migrations": "gefi.repo-migrations/v1",
}


class BridgeError(GefiModelError):
    """The pinned upstream package is absent, altered, refused the request or failed."""


def check_index_bundle(answer: dict[str, Any], commit: str, tree: str) -> None:
    """Verify the pinned wire formats before giving a bundle to the local builder."""
    for name, schema in INDEX_SCHEMAS.items():
        doc = answer.get(name)
        if not isinstance(doc, dict) or doc.get("schema") != schema:
            raise BridgeError("upstream_index_schema_unknown", name)
        if doc.get("commit") != commit or (name != "routes" and doc.get("tree") != tree):
            raise BridgeError("upstream_index_revision_mismatch", name)
        body = {key: value for key, value in doc.items() if key != "digest"}
        # The upstream wire seal includes one trailing line feed.
        encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        if hashlib.sha256(encoded + b"\n").hexdigest() != doc.get("digest"):
            raise BridgeError("upstream_index_digest_mismatch", name)
    if answer["routes"].get("graph") != answer["graph"]["digest"]:
        raise BridgeError("upstream_index_revision_mismatch", "routes")


def _namespace_prefix() -> list[str]:
    tool = shutil.which("unshare")
    if tool and subprocess.run([tool, "-rn", "true"], capture_output=True, check=False).returncode == 0:  # noqa: S603
        return [tool, "-rn"]
    return []


class Bridge:
    def __init__(self, repo: str | Path, lock: dict[str, Any], cache: Path, commit: str | None = None) -> None:
        self.git, self.lock = Git(repo), lock
        self.commit = self.git.commit(commit or lock["base"]["commit"])
        self.cache = cache.resolve()
        self.prefix = _namespace_prefix()

    @property
    def identity(self) -> str:
        """Which parser this is. The same identity gives the same answer for the same commit."""
        tree = self.git.run("rev-parse", f"{self.commit}:{PACKAGE}").decode().strip()
        return hashlib.sha256(f"{self.commit}\n{tree}\n".encode() + CHILD.read_bytes()).hexdigest()

    def _expected(self) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        for component in self.lock["components"]:
            for f in component["files"]:
                if f["path"].startswith(PACKAGE + "/"):
                    out.setdefault(f["path"], set()).update(b for b in (f["base_blob"], *f["proposed"].values()) if b)
        return out

    def materialize(self) -> Path:
        """Unpack the package's Python and JSON files once per tree. A blob the lock does not know is refused."""
        entries = {
            p: e
            for p, e in self.git.ls_tree(self.commit, PACKAGE).items()
            if e[0] in ("100644", "100755") and p.endswith((".py", ".json")) and "/fixtures/" not in p
        }
        if not entries:
            raise BridgeError("upstream_package_missing", self.commit)
        for path, known in self._expected().items():
            if path in entries and entries[path][1] not in known:
                raise BridgeError("upstream_blob_not_in_lock", path)
        target = self.cache / "upstream" / self.git.run("rev-parse", f"{self.commit}:{PACKAGE}").decode().strip()
        contents = self.git.blobs(e[1] for e in entries.values())
        if target.is_dir():
            for path, (_, oid) in entries.items():
                file = target / "intelligence" / path[len(PACKAGE) + 1 :]
                if not file.is_file() or file.is_symlink() or file.read_bytes() != contents[oid]:
                    raise BridgeError("upstream_cache_altered", str(file))
            return target
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        work = Path(tempfile.mkdtemp(prefix="unpack-", dir=target.parent))
        for path, (_, oid) in entries.items():
            file = work / "intelligence" / path[len(PACKAGE) + 1 :]
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(contents[oid])
        try:
            os.rename(work, target)
        except OSError:  # another process unpacked the same tree first
            shutil.rmtree(work, ignore_errors=True)
        return target

    def call(self, operation: str, request: dict[str, Any], *, timeout: int = 900) -> dict[str, Any]:
        if operation not in OPERATIONS:
            raise BridgeError("operation_unknown", operation)
        package = self.materialize()
        with tempfile.TemporaryDirectory(prefix="gefi-bridge-") as folder:
            source, result = Path(folder, "request.json"), Path(folder, "result.json")
            source.write_bytes(json.dumps(request).encode())
            command = [
                *self.prefix,
                sys.executable,
                "-I",
                "-B",
                str(CHILD),
                str(package),
                operation,
                str(source),
                str(result),
            ]
            env = {
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "HOME": folder,
                "LC_ALL": "C.UTF-8",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "safe.directory",
                "GIT_CONFIG_VALUE_0": "*",
            }
            try:
                done = subprocess.run(  # noqa: S603 - this interpreter and our own child script
                    command, cwd=folder, env=env, capture_output=True, timeout=timeout, check=False
                )
            except subprocess.TimeoutExpired as error:
                raise BridgeError("upstream_timeout", operation) from error
            if done.returncode != 0 or not result.is_file():
                raise BridgeError("upstream_failed", done.stderr.decode(errors="replace").strip()[-400:])
            answer: dict[str, Any] = json.loads(result.read_bytes())
        if "refused" in answer:
            raise BridgeError("upstream_refused", f"{answer['refused']}: {answer.get('detail', '')}")
        if operation == "index":
            commit = request["commit"]
            check_index_bundle(answer, commit, Git(request["repo"]).tree_id(commit))
        answer["upstream"] = {"commit": self.commit, "network": "none" if self.prefix else "host"}
        return answer
