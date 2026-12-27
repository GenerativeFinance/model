"""A drill for stopping and for the authority ledger: a halt while a run is reserved, wrong and competing operators, an
approval that an old backup still thinks is unused, and records whose newest part is missing.

It uses the real ledger, broker, register, backup and restore code. Keys, people and the repository are stand-ins, so
every result is a mock.
"""

from __future__ import annotations

import base64
import secrets
import shutil
from pathlib import Path
from typing import Any

from gefi_model.canonical import canonical_bytes, digest
from gefi_model.contracts.common import Capability, Principal
from gefi_model.ops.backup import AUTHORITY, file_of, restore
from gefi_model.ops.common import stamp
from gefi_model.ops.drill import _BUDGET, BUILD, REPO, START, Authority, Site, outcome
from gefi_model.policy.broker import REQUEST, Broker, Caller
from gefi_model.policy.grants import Grant, GrantLimits, run_subject
from gefi_model.policy.ledger import HALT_RELEASE, Ledger
from gefi_model.policy.signing import Key, sign
from gefi_model.policy.source import MemorySource

COMMANDS = {"unit-tests": digest("synthetic command")}
TESTS = digest("synthetic test manifest")
CALLER = Caller(Principal(kind="agent", id="drill-agent"), "drill")
_LIMITS = GrantLimits(read_bytes=0, proposal_bytes=4096, proposal_files=2, artifact_bytes=0, artifact_files=0)


def _keys() -> dict[str, Key]:
    people = {"issuer-1": "issuer", "reviewer-1": "reviewer", "operator-1": "operator", "operator-2": "operator"}
    return {name: Key(f"drill-{name}", role, secrets.token_bytes(32)) for name, role in people.items()}  # type: ignore[arg-type]


class Desk:
    """The people of the drill, and one agent."""

    def __init__(self, site: Site, ledger: Ledger) -> None:
        self.site, self.ledger = site, ledger
        source = MemorySource(REPO, BUILD, {"app/main.py": b"print(1)\n"})
        self.broker = Broker(ledger, source, command_digest=COMMANDS.get)

    def grant(self, name: str) -> tuple[dict[str, Any], str]:
        now = self.site.now
        grant = Grant(
            grant_id=name,
            task_id="task-1",
            task_digest=digest("synthetic task"),
            principal=CALLER.principal,
            session=CALLER.session,
            repo="GenerativeFinance/model",
            base_sha=BUILD,
            capabilities=(Capability.PATCH_PROPOSE, Capability.TEST_EXECUTE),
            read_paths=(),
            write_paths=("app",),
            commands=("unit-tests",),
            network="denied",
            budget=_BUDGET,
            limits=_LIMITS,
            not_before=stamp(now),
            expires_at=stamp(now + 3600),
            policy_epoch=self.ledger.status()["epoch"],
            reviewers=("drill-reviewer-1",),
        )
        return self.site.authority.sign("issuer-1", grant.to_wire()), grant.digest()

    def approval(self, name: str, grant: str) -> dict[str, Any]:
        candidate = self.broker.candidate(CALLER, grant, TESTS)["candidate_digest"]
        body = {
            "contract": "gefi.model.approval.v1",
            "approval_id": name,
            "grant_digest": grant,
            "capability": "test_execute",
            "subject_digest": run_subject(grant, candidate, TESTS, "unit-tests", COMMANDS["unit-tests"]),
            "policy_epoch": self.ledger.status()["epoch"],
            "issued_at": stamp(self.site.now),
            "expires_at": stamp(self.site.now + 900),
        }
        return self.site.authority.sign("reviewer-1", body)

    def prepare(self, name: str) -> tuple[dict[str, Any], str, dict[str, Any]]:
        """A registered grant with one proposal and one approval, all of the present epoch."""
        signed, grant = self.grant(name)
        self.ledger.register_grant(signed)
        content = base64.b64encode(b"print(2)\n").decode()
        self._ask(grant, {"capability": "patch_propose", "path": "app/main.py", "content_base64": content})
        approval = self.approval(f"approval-{name}", grant)
        self.ledger.record_approval(approval)
        return signed, grant, approval

    def reserve(self, grant: str) -> str:
        """Spend the approval on a ticket for one run."""
        candidate = self.broker.candidate(CALLER, grant, TESTS)["candidate_digest"]
        wanted = {"command": "unit-tests", "candidate_digest": candidate, "test_manifest_digest": TESTS}
        return str(self._ask(grant, {"capability": "test_execute", **wanted})["ticket_id"])

    def _ask(self, grant: str, body: dict[str, Any]) -> dict[str, Any]:
        return self.broker.invoke(CALLER, grant, canonical_bytes({"contract": REQUEST, **body}))

    def redeem(self, ticket: str) -> object:
        return self.ledger.redeem_ticket(ticket, command_digest=COMMANDS.get)

    def order(self, key: str, *, halt: int | None = None) -> dict[str, Any]:
        named = self.ledger.status()["halt_seq"] if halt is None else halt
        return self.site.authority.sign(key, {"contract": HALT_RELEASE, "halt_seq": named})


def run_authority_drill(root: Path) -> dict[str, Any]:
    """`root` is an empty folder outside any Git worktree. Everything in it is synthetic."""
    steps: list[dict[str, Any]] = []

    def step(name: str, expected: object, observed: object) -> None:
        steps.append({"step": name, "expected": expected, "observed": observed, "ok": expected == observed})

    site = Site(root, authority=Authority(keys=_keys()), now=START)
    ops = site.operations(None)
    site.release(ops)
    desk = Desk(site, ops.ledger)

    # One run is under way and another is reserved. Then somebody without a key stops everything.
    _, running, _ = desk.prepare("grant-running")
    desk.redeem(desk.reserve(running))
    _, waiting, _ = desk.prepare("grant-waiting")
    ticket = desk.reserve(waiting)
    ops.emergency_halt()
    step("the running guest is told to stop", "emergency_halt", ops.ledger.still_authorized(running))
    step("the reserved run does not start", "emergency_halt", outcome(lambda: desk.redeem(ticket)))

    # Who may let work go on.
    stranger = Key("drill-operator-1", "operator", secrets.token_bytes(32))
    order = desk.order("operator-1")
    forged = sign("operator-1", stranger, order["body"])
    step("a wrong key does not release", "signature_invalid", outcome(lambda: ops.resume(forged)))
    reviewer = desk.order("reviewer-1")
    step("another role does not release", "signer_role_denied", outcome(lambda: ops.resume(reviewer)))
    step("the refusals are recorded", "signer_role_denied", ops.ledger.audit_records()[-1]["reason"])
    second = desk.order("operator-2")
    step("the first operator releases", "allowed", outcome(lambda: ops.resume(order)))
    step("the second one's order finds nothing", "halt_release_invalid", outcome(lambda: ops.resume(second)))
    step("the reserved run is still void", "grant_stale_epoch", outcome(lambda: desk.redeem(ticket)))
    ops.emergency_halt()
    step("an old order does not end a new halt", "halt_release_invalid", outcome(lambda: ops.resume(order)))
    step("a new order of the other operator does", "allowed", outcome(lambda: ops.resume(desk.order("operator-2"))))

    # An approval is spent after the backup.
    signed, grant, approval = desk.prepare("grant-later")
    manifest = site.back_up("backup-1", ops)
    early = file_of(site.folder, AUTHORITY).read_bytes()
    desk.redeem(desk.reserve(grant))
    step("the approval is spent", "approval_consumed", outcome(lambda: desk.reserve(grant)))
    noted_trust, noted_audit = ops.noted_trust_head, ops.ledger.verify_audit()

    # Somebody puts back an earlier ledger file. The chain in it is whole, only shorter.
    late = file_of(site.folder, AUTHORITY).read_bytes()
    file_of(site.folder, AUTHORITY).write_bytes(early)
    blind = site.operations(noted_trust)
    step("control: without a noted audit head it looks sound", "ready", blind.health().mode)
    step("with the noted head it is not trusted", "stopped", _with(site, noted_trust, noted_audit).health().mode)
    file_of(site.folder, AUTHORITY).write_bytes(late)
    step("the right file is trusted", "ready", _with(site, noted_trust, noted_audit).health().mode)

    # The state is lost, and the backup believes that the approval is unused.
    shutil.copytree(root / "backup-1", root / "look")
    raw = Desk(site, site.ledger(file_of(root / "look", AUTHORITY)))
    step("control: the raw backup would run it again", "allowed", outcome(lambda: raw.redeem(raw.reserve(grant))))
    shutil.rmtree(site.folder)
    register = site.register.path
    kept = register.read_bytes()

    def again() -> Any:
        request = site.restore_request("backup-1", manifest, noted_trust)
        return restore(request, open_ledger=site.ledger, open_targets=site.targets, clock=site.clock)

    register.unlink()
    step("no restore when the register is lost", "head_missing", outcome(again))
    step("and no state appears", False, site.folder.exists())
    register.write_bytes(kept)
    again()
    ops = site.operations(noted_trust)
    desk = Desk(site, ops.ledger)
    step("the restored ledger is halted", "emergency_halt", outcome(lambda: desk.reserve(grant)))
    ops.resume(desk.order("operator-2"))
    step("the spent approval does not run again", "grant_stale_epoch", outcome(lambda: desk.reserve(grant)))
    recorded = outcome(lambda: ops.ledger.record_approval(approval))
    step("nor can it be recorded again", "grant_stale_epoch", recorded)
    step("nor its grant", "grant_stale_epoch", outcome(lambda: ops.ledger.register_grant(signed)))
    _, fresh, _ = desk.prepare("grant-new")
    step("new authority works", "allowed", outcome(lambda: desk.redeem(desk.reserve(fresh))))
    return {
        "integration": "mock",
        "ok": all(item["ok"] for item in steps),
        "steps": steps,
        "not_shown": [
            "a guest that really stops: the tests of the supervisor cover that",
            "two real people, or real signing keys",
            "an attacker who also holds the operator's note",
        ],
    }


def _with(site: Site, noted_trust: str | None, noted_audit: str | None) -> Any:
    return site.operations(noted_trust, noted_audit_head=noted_audit)
