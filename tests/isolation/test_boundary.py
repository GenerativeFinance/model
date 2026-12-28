"""The authority ledger after a clock that jumped and after edits to its file, and files that steer a test run."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from isolation.world import NOW, World, stamp

from gefi_model.canonical import canonical_bytes, digest
from gefi_model.contracts import Principal
from gefi_model.policy.broker import Caller
from gefi_model.policy.common import MODEL_REPO, PRODUCT_REPO, Denied
from gefi_model.policy.ledger import GRANT_REVOCATION, Transaction
from gefi_model.policy.source import MemorySource


@pytest.fixture
def world(tmp_path: Path) -> World:
    world = World(tmp_path)
    world.start()
    return world


def denied(code: str, call: Any) -> None:
    with pytest.raises(Denied) as caught:
        call()
    assert caught.value.code == code


def edit(world: World, sql: str, *values: object) -> None:
    with closing(sqlite3.connect(world.path)) as conn:
        assert conn.execute(sql, values).rowcount == 1, sql
        conn.commit()


# A clock that jumps


def test_stopping_works_while_the_clock_is_wrong(world: World) -> None:
    grant = world.register()
    world.now += 100
    world.invoke(grant, "repo_read", path="docs/readme.md")
    world.now -= 3600
    denied("clock_moved_backwards", lambda: world.invoke(grant, "repo_read", path="docs/readme.md"))
    assert world.ledger.still_authorized(grant) == "clock_moved_backwards"  # a guest that runs is stopped too
    assert world.ledger.block_grants([grant]) == 1
    sequence = world.ledger.engage_halt()
    assert world.ledger.status()["halted"]
    assert world.ledger.status()["last_time"] == NOW + 100  # the wrong time was not taken over
    denied("clock_moved_backwards", lambda: world.halt_release(sequence))  # starting again is not so easy
    world.now += 7200
    assert world.halt_release(sequence) == 3
    world.ledger.verify_audit()


def test_a_grant_can_be_revoked_while_the_clock_is_wrong(world: World) -> None:
    grant = world.register()
    world.now -= 1
    body = {"contract": GRANT_REVOCATION, "grant_digest": grant}
    denied("signer_role_denied", lambda: world.ledger.revoke_grant(world.signed("k-issuer", body)))
    world.ledger.revoke_grant(world.signed("k-operator", body))
    assert world.ledger.grant_states() == {grant: True}


def test_a_right_clock_lets_a_guest_go_on(world: World) -> None:
    grant = world.register()
    assert world.ledger.still_authorized(grant) is None
    world.now += 5
    assert world.ledger.still_authorized(grant) is None
    denied("grant_unknown", lambda: world.invoke("0" * 64, "repo_read", path="docs/readme.md"))
    assert world.ledger.still_authorized(grant) is None


# Edits to the file


def used(world: World) -> str:
    """One grant with a read, a proposal, an approval that is spent, one that is not, a ticket and a refusal."""
    grant = world.register(world.grant_body() | {"reviewers": ["reviewer-1", "reviewer-2"]})
    world.invoke(grant, "repo_read", path="docs/readme.md")
    world.invoke(grant, "patch_propose", path="app/main.py", content="print(2)\n")
    candidate = world.candidate(grant)
    body = world.approval_body(grant, candidate)
    world.ledger.record_approval(world.signed("k-reviewer", body))
    world.ledger.record_approval(world.signed("k-reviewer", body | {"approval_id": "approval-2"}))
    denied("path_out_of_scope", lambda: world.invoke(grant, "repo_read", path="secrets/key.txt"))
    world.invoke(grant, "test_execute", command="unit-tests", candidate_digest=candidate)
    return grant


EDITS = {
    "more calls": "UPDATE grants SET calls = calls - 1",
    "more bytes to read": "UPDATE grants SET read_bytes = 0",
    "more bytes to propose": "UPDATE grants SET proposal_bytes = 0",
    "a longer approval": "UPDATE approvals SET expires_at = expires_at + 1 WHERE consumed = 0",
    "an approval of another run": "UPDATE approvals SET subject_digest = printf('%064d', 7) WHERE consumed = 0",
    "an approval by another listed reviewer": "UPDATE approvals SET reviewer = 'reviewer-2' WHERE consumed = 0",
    "an approval under another name": "UPDATE approvals SET approval_id = 'approval-3' WHERE consumed = 0",
    "another approval text": "UPDATE approvals SET body = replace(body, '2026', '2027') WHERE consumed = 0",
    "a longer ticket": "UPDATE tickets SET expires_at = expires_at + 1",
    "a ticket under another name": "UPDATE tickets SET ticket_id = printf('%064d', 7)",
    "another ticket text": "UPDATE tickets SET body = replace(body, 'unit-tests', 'lint')",
    "an earlier time": "UPDATE control SET last_time = last_time - 1",
}


@pytest.mark.parametrize("name", EDITS)
def test_an_edit_that_gives_something_back_is_found(world: World, name: str) -> None:
    world.now += 10
    used(world)
    world.ledger.verify_audit()
    edit(world, EDITS[name])
    denied("ledger_integrity_failed", world.ledger.verify_audit)
    denied("ledger_integrity_failed", world.open)


def test_an_approval_cannot_change_text_and_columns_together(world: World) -> None:
    """The text and the columns agree here, so only the chain can tell."""
    used(world)
    with closing(sqlite3.connect(world.path)) as conn:
        raw = conn.execute("SELECT body FROM approvals WHERE consumed = 0").fetchone()[0]
    body = json.loads(raw) | {"subject_digest": "7" * 64}
    text = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    edit(world, "UPDATE approvals SET subject_digest = ?, body = ? WHERE consumed = 0", "7" * 64, text)
    denied("ledger_integrity_failed", world.ledger.verify_audit)


def test_the_ticket_that_was_redeemed_cannot_be_exchanged(world: World) -> None:
    """The numbers stay right when one ticket is made new and another one spent, and so do both texts."""
    grant = world.register()
    tickets = []
    for number in (1, 2):
        world.invoke(grant, "patch_propose", path="app/main.py", content=f"print({number})\n")
        candidate = world.candidate(grant)
        body = world.approval_body(grant, candidate) | {"approval_id": f"approval-{number}"}
        world.ledger.record_approval(world.signed("k-reviewer", body))
        tickets.append(world.invoke(grant, "test_execute", command="unit-tests", candidate_digest=candidate))
    world.ledger.redeem_ticket(tickets[1]["ticket_id"], command_digest=world.commands.get)
    world.ledger.verify_audit()
    with closing(sqlite3.connect(world.path)) as conn:  # The triggers stop a mistake, not somebody with the file.
        triggers = conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'tickets'")
        kept = triggers.fetchall()
        for name, _ in kept:
            conn.execute(f"DROP TRIGGER {name}")
        assert conn.execute("UPDATE tickets SET redeemed = 1 - redeemed").rowcount == 2
        for _, sql in kept:
            conn.execute(sql)
        conn.commit()
    denied("ledger_integrity_failed", world.ledger.verify_audit)


def test_a_ledger_from_before_the_names_still_opens(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its events name no approval, ticket or number of bytes, so the rows are counted, as before."""
    whole = Transaction.append

    def older(self: Transaction, outcome: str, reason: str | None) -> None:
        with monkeypatch.context() as patch:
            patch.setattr("gefi_model.policy.ledger.digest", lambda body: digest(shorter(body)))
            patch.setattr("gefi_model.policy.ledger.canonical_bytes", lambda body: canonical_bytes(shorter(body)))
            whole(self, outcome, reason)

    def shorter(body: dict[str, Any]) -> dict[str, Any]:
        return {name: value for name, value in body.items() if name not in ("binds", "amount")}

    with monkeypatch.context() as patch:
        patch.setattr(Transaction, "append", older)
        used(world)
    assert "binds" not in world.ledger.audit_records()[-1]
    world.open()
    world.invoke(world.register(world.grant_body() | {"grant_id": "grant-2"}), "repo_read", path="docs/readme.md")
    world.open()
    edit(world, "DELETE FROM approvals WHERE consumed = 0")
    denied("ledger_integrity_failed", world.open)


def test_a_restored_epoch_cannot_be_lowered_again(world: World) -> None:
    world.ledger.engage_halt(minimum_epoch=9)
    world.ledger.verify_audit()
    edit(world, "UPDATE control SET epoch = 2")
    denied("ledger_integrity_failed", world.ledger.verify_audit)


# Files that decide how a change is tested

STEERING = [
    "conftest.py", "deep/conftest.py", "pytest.ini", ".pytest.ini", "setup.cfg", "tox.ini", "pyproject.toml",
    "sitecustomize.py", "vitest.config.ts", "deep/vitest.workspace.mts", "vite.config.js", "jest.config.cjs",
    "playwright.config.ts", "package.json", "pnpm-lock.yaml", ".npmrc", "tsconfig.json", "tsconfig.test.json",
    "jest-preset.js", "vitest-environment.ts", "setupTests.ts", ".pnp.cjs", ".yarn/plugins/x.cjs", "__mocks__/fs.ts",
    "Cargo.toml", "Cargo.lock", "build.rs", "rust-toolchain.toml", ".cargo/config.toml", "requirements-dev.txt",
    "Makefile", "CONFTEST.py", "evil.pth",
]  # fmt: skip


@pytest.mark.parametrize("repo", [MODEL_REPO, PRODUCT_REPO])
@pytest.mark.parametrize("name", STEERING)
def test_a_folder_grant_does_not_reach_a_file_that_steers_the_tests(world: World, name: str, repo: str) -> None:
    folder = "platform/apps/web/src"
    path = f"{folder}/{name}"
    world.source = MemorySource(repo, "a" * 40, {f"{folder}/page.ts": b"x"})
    world.open()
    body = world.grant_body() | {"repo": repo, "write_paths": [folder]}
    grant = world.register(body)
    denied("path_protected", lambda: world.invoke(grant, "patch_propose", path=path, content="x"))
    denied("path_protected", lambda: world.broker.replace_candidate(world.caller, grant, {path: b"x"}))
    world.invoke(grant, "patch_propose", path=f"{folder}/page.ts", content="y")
    named = world.register(body | {"grant_id": "grant-2", "write_paths": sorted([folder, path])})
    assert world.invoke(named, "patch_propose", path=path, content="x")["state"] == "inert"


@pytest.mark.parametrize("name", [".claude/settings.json", ".CLAUDE/hooks/a.sh", ".mcp.json", "CLAUDE.md", "AGENTS.md"])
def test_what_instructs_an_agent_is_never_writable(world: World, name: str) -> None:
    grant = world.register()
    denied("path_protected", lambda: world.invoke(grant, "patch_propose", path=f"app/{name}", content="x"))
    denied("path_protected", lambda: world.register(world.grant_body() | {"write_paths": [f"app/{name}"]}))


@pytest.mark.parametrize(
    "path", ["policy", "audit", "identity", "tests", "contracts", "package.json", "package-lock.json"]
)
def test_the_controls_of_the_connector_are_protected(world: World, path: str) -> None:
    scope = f"connectors/cloudflare/{path}"
    denied("path_protected", lambda: world.register(world.grant_body() | {"write_paths": [scope]}))
    denied("path_protected", lambda: world.register(world.grant_body() | {"write_paths": ["connectors"]}))
    world.register(world.grant_body() | {"write_paths": ["connectors/cloudflare/incident"]})


# What an approval names


@pytest.mark.parametrize(
    "field",
    [
        ("task_digest", digest("another task")),
        ("task_id", "task-2"),
        ("session", "session-2"),
        ("principal", {"kind": "agent", "id": "agent-2"}),
        ("principal", {"kind": "service", "id": "agent-1"}),
        ("read_paths", ["docs", "app"]),
        ("reviewers", ["reviewer-1", "reviewer-2"]),
        ("expires_at", stamp(NOW + 3000)),
    ],
    ids=lambda field: str(field[0]),
)
def test_an_approval_does_not_follow_to_a_grant_that_differs_in_one_field(world: World, field: tuple[str, Any]) -> None:
    """Same bytes, tests and command. Another principal, session or scope still needs a review of its own."""
    grant, candidate = world.ready_to_run()
    name, value = field
    body = world.grant_body() | {"grant_id": "grant-2", name: sorted(value) if isinstance(value, list) else value}
    other = world.register(body)
    world.caller = Caller(Principal(**body["principal"]), body["session"])
    world.invoke(other, "patch_propose", path="app/main.py", content="print(2)\n")
    run = {"command": "unit-tests", "candidate_digest": world.candidate(other)}
    denied("approval_required", lambda: world.invoke(other, "test_execute", **run))
    world.caller = Caller(Principal(kind="agent", id="agent-1"), "session-1")
    assert world.invoke(grant, "test_execute", command="unit-tests", candidate_digest=candidate)["ticket_id"]
