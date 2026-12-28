"""A complete synthetic run environment: a small Git repository, a ledger, a catalogue and a chosen backend."""

from __future__ import annotations

import contextlib
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

from isolation import image
from isolation.guests import traces
from isolation.world import Json, World

from gefi_model.canonical import canonical_bytes, digest, sha256_hex
from gefi_model.contracts import Capability, Principal, ResourceBudget, ToolRequest
from gefi_model.policy.broker import Broker
from gefi_model.policy.grants import Grant
from gefi_model.policy.source import GitSource
from gefi_model.ports import ProtectedFile, TestManifest
from gefi_model.runner.boundary import Backend
from gefi_model.runner.catalogue import Catalogue, Command
from gefi_model.runner.executor import IsolatedExecutor
from gefi_model.runner.images import Harness, Image, ImageRegistry
from gefi_model.runner.journal import RunKey
from gefi_model.runner.supervisor import RunRecord, Supervisor

SOURCE = "def rounded(value):\n    return int(value + 0.5)\n"
FIXED = "def rounded(value):\n    return round(value)\n"
TESTS = """\
import unittest
from app.calc import rounded

class Rounding(unittest.TestCase):
    def test_half_even(self):
        self.assertEqual([rounded(v) for v in (0.5, 1.5, 2.5)], [0, 2, 2])

    @unittest.skip("not relevant")
    def test_skipped(self):
        pass
"""
TEST_ID = "checks.test_calc.Rounding.test_half_even"
SKIPPED_ID = "checks.test_calc.Rounding.test_skipped"
FILES = {"app/__init__.py": "", "app/calc.py": SOURCE, "checks/__init__.py": "", "checks/test_calc.py": TESTS}
UNGRANTED = {"private/notes.txt": "outside every scope\n"}


def git(folder: Path, *arguments: str) -> str:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    return subprocess.run(["git", *identity, *arguments], cwd=folder, check=True, capture_output=True, text=True).stdout


class Bench:
    """`folder` must be reachable by an unprivileged user when a real backend runs."""

    def __init__(
        self, folder: Path, backend: Backend, root: Path, *, synthetic: bool = True, files: Json | None = None
    ) -> None:
        self.folder, self.backend, self.root, self.synthetic = folder, backend, root, synthetic
        self.repository = folder / "repository"
        for path, text in {**FILES, **UNGRANTED, **(files or {})}.items():
            place = self.repository / path
            place.parent.mkdir(parents=True, exist_ok=True)
            place.write_text(text)
        git(self.repository, "init", "-q")
        git(self.repository, "add", "-A")
        git(self.repository, "commit", "-qm", "synthetic")
        self.base_sha = git(self.repository, "rev-parse", "HEAD").strip()
        self.scratch = folder / "scratch"
        self.scratch.mkdir()
        self.image = Image(image_digest(root), "synthetic_fixture", None)
        self.argv: tuple[str, ...] = (image.python(), "-I", "-B", "/in/harness.py")
        self.harness: Harness = "python-unittest"
        self.world = World(folder / "authority")  # Guests enter `folder`, so the ledger has one of its own.
        self.world.start()
        self.edits: Json = {}
        self.serial = 0
        self.independence = False
        self.supervisor = self.supervise()

    def supervise(self) -> Supervisor:
        registry = ImageRegistry({"fixture": self.image}, {"fixture": self.root})
        command = Command(self.argv, "fixture", {"PATH": "/usr/bin"}, self.harness)
        self.catalogue = Catalogue({"unit-tests": command}, registry)
        self.source = GitSource("GenerativeFinance/model", self.repository, self.base_sha)
        self.world.source = self.source
        self.world.broker = Broker(self.world.ledger, self.source, command_digest=self.catalogue.digest)
        return Supervisor(
            ledger=self.world.ledger,
            source=self.source,
            catalogue=self.catalogue,
            images=registry,
            backend=self.backend,
            state=self.folder / "state",
            scratch=self.scratch,
            clock=lambda: self.world.now,
            synthetic_fixtures=self.synthetic,
            independence=self.independence,
        )

    def restart(self) -> Supervisor:
        self.supervisor.close()
        self.supervisor = self.supervise()
        return self.supervisor

    def grant_body(self) -> Json:
        self.serial += 1
        body = self.world.grant_body() | {
            "grant_id": f"grant-{self.serial}",
            "base_sha": self.base_sha,
            "read_paths": ["app", "checks"],
            "write_paths": ["app"],
        }
        body["limits"] = body["limits"] | {"proposal_bytes": 100_000}
        for name, value in self.edits.items():
            part, _, field = name.partition(".")
            body[part] = body[part] | {field: value} if field else value
        return body

    def manifest(self, *test_ids: str, **changed: str) -> bytes:
        test_file = changed.get("sha256", sha256_hex(TESTS.encode()))
        protected = (ProtectedFile(path="checks/test_calc.py", sha256=test_file),)
        return canonical_bytes(TestManifest(test_ids=test_ids or (TEST_ID,), protected=protected).to_wire())

    def ticket(self, files: dict[str, str], manifest: bytes, *, approve: bool = True) -> str:
        grant = self.world.register(self.grant_body())
        content = {path: text.encode() for path, text in files.items()}
        self.world.broker.replace_candidate(self.world.caller, grant, content)
        found = self.world.broker.candidate(self.world.caller, grant, sha256_hex(manifest))
        if approve:
            self.approve(grant, found["run_subjects"]["unit-tests"])
        issued = self.world.invoke(
            grant,
            "test_execute",
            command="unit-tests",
            candidate_digest=found["candidate_digest"],
            test_manifest_digest=sha256_hex(manifest),
        )
        return str(issued["ticket_id"])

    def approve(self, grant: str, subject: str) -> None:
        body = self.world.approval_body(grant, "0" * 64)
        self.world.approve(body | {"approval_id": f"approval-{self.serial}", "subject_digest": subject})

    def key(self, name: str = "request-1", fencing_token: int = 1) -> RunKey:
        return RunKey(name, digest([name, fencing_token]), "task-1", fencing_token)

    def run(self, files: dict[str, str] | None = None, *test_ids: str, name: str = "request-1") -> RunRecord:
        manifest = self.manifest(*test_ids)
        return self.supervisor.run(self.key(name), self.ticket(files or {"app/calc.py": FIXED}, manifest), manifest)

    def left_behind(self) -> list[str]:
        return [path.name for path in self.scratch.iterdir()]

    def run_ids(self) -> list[str]:
        """Every run that this bench ever opened. Read from the file, so another process may hold the journal."""
        with contextlib.closing(sqlite3.connect(self.folder / "state/runs.sqlite3", timeout=10)) as conn:
            return [run_id for (run_id,) in conn.execute("SELECT run_id FROM runs")]

    def traces(self) -> list[str]:
        """What the runs of this bench still have on the host. A run of somebody else is not in it."""
        names = self.run_ids()
        return traces(*names) if names else []

    def repository_state(self) -> str:
        """Everything in the original checkout, `.git` included, by name, mode, time and content."""
        entries: list[Any] = []
        for path in sorted(self.repository.rglob("*")):
            status = path.lstat()
            content = sha256_hex(path.read_bytes()) if path.is_file() else ""
            entries.append([str(path), status.st_mode, status.st_mtime_ns, content])
        return digest(entries)

    # The Executor port

    def executor(self) -> tuple[IsolatedExecutor, Grant]:
        grant = Grant.model_validate_json(canonical_bytes(self.grant_body()))
        assert self.world.register(grant.to_wire()) == grant.digest()
        made = IsolatedExecutor(
            supervisor=self.supervisor,
            broker=self.world.broker,
            caller=self.world.caller,
            grant=grant,
            command="unit-tests",
            repository=self.repository,
            clock=lambda: self.world.now,
        )
        return made, grant

    def patch(self, files: dict[str, str]) -> bytes:
        """A real unified diff, made in a copy so that the original stays untouched."""
        copy = self.folder / f"copy-{self.serial}-{len(list(self.folder.iterdir()))}"
        # With hard links, `git add` in the copy would set the time of an object in the original.
        argv = ["git", "clone", "-q", "--no-hardlinks", str(self.repository), str(copy)]
        subprocess.run(argv, check=True, capture_output=True)
        for path, text in files.items():
            (copy / path).parent.mkdir(parents=True, exist_ok=True)
            (copy / path).write_text(text)
        git(copy, "add", "-A")
        return git(copy, "diff", "--cached", "--binary").encode()

    def request(self, grant: Grant, patch: bytes, manifest: bytes, **changes: Any) -> ToolRequest:
        values: dict[str, Any] = {
            "request_id": "request-1",
            "idempotency_key": digest("synthetic"),
            "task_id": grant.task_id,
            "task_digest": grant.task_digest,
            "plan_digest": digest("synthetic plan"),
            "step_id": "test",
            "base_sha": grant.base_sha,
            "attempt": 1,
            "fencing_token": 1,
            "principal": Principal(kind="agent", id="agent-1"),
            "tool": "run-tests",
            "tool_version": "1",
            "capability": Capability.TEST_EXECUTE,
            "arguments": {"patch_digest": sha256_hex(patch), "test_manifest_digest": sha256_hex(manifest)},
            "budget": ResourceBudget(**grant.budget.to_wire()),
            "issued_at": self.world.grant_body()["not_before"],
            "expires_at": self.world.grant_body()["expires_at"],
        }
        return ToolRequest(**(values | changes))


_digests: dict[Path, str] = {}


def image_digest(root: Path) -> str:
    from gefi_model.runner.images import tree_digest

    if root not in _digests:
        _digests[root] = tree_digest(root)
    return _digests[root]
