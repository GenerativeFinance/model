"""Default-deny broker between a model and the repository.

The model supplies only `request`: bytes in a closed schema. It cannot name an actor, a grant, a limit or an approval,
because those fields do not exist in the schema. The host supplies the authenticated caller and the grant.
Repository text that reaches the model is returned as data; nothing in this module reads it for instructions.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from gefi_model.canonical import digest, strict_loads
from gefi_model.contracts import Principal
from gefi_model.errors import ContractError
from gefi_model.policy.common import (
    SHA256,
    Denied,
    exact_keys,
    has_secret,
    in_scope,
    is_protected,
    matching,
    path_key,
    seconds,
    steers_tests,
)
from gefi_model.policy.grants import RESEARCH_SCOPE_PATH, Grant, run_subject
from gefi_model.policy.ledger import MAX_TICKET_SECONDS, CommandDigest, Ledger, Transaction
from gefi_model.policy.source import Source

REQUEST = "gefi.model.broker-request.v1"
_FIELDS = {
    "repo_read": ("path",),
    "patch_propose": ("path", "content_base64"),
    "test_execute": ("command", "candidate_digest", "test_manifest_digest"),
}
_MAX_REQUEST = 512 * 1024


@dataclass(frozen=True)
class Caller:
    """Set by the host after authentication. Never parsed from model output."""

    principal: Principal
    session: str


class Broker:
    def __init__(self, ledger: Ledger, source: Source, *, command_digest: CommandDigest) -> None:
        """`source` yields bytes at one commit. `command_digest(id)` returns the catalogue identity or None."""
        self._ledger, self._source, self._command_digest = ledger, source, command_digest

    def invoke(self, caller: Caller, grant_digest: str, request: bytes) -> dict[str, Any]:
        with self._ledger.decision("invoke") as tx:
            grant = self._enter(tx, caller, grant_digest)
            body = _parse(request)
            capability = tx.operation = body["capability"]
            if capability not in grant.capabilities:
                raise Denied("operation_denied")
            handler = {"repo_read": self._read, "patch_propose": self._propose, "test_execute": self._authorize_run}
            result = handler[capability](tx, grant, body)
            _spend(tx, "calls", 1)
            return result

    def candidate(self, caller: Caller, grant_digest: str, test_manifest_digest: str) -> dict[str, Any]:
        """The proposed change and, for each granted command, the subject that a reviewer would approve."""
        with self._ledger.decision("candidate") as tx:
            grant = self._enter(tx, caller, grant_digest)
            matching(test_manifest_digest, SHA256)
            manifest = tx.candidate(grant_digest, grant)
            identity = digest(manifest)
            subjects = {
                name: run_subject(grant_digest, identity, test_manifest_digest, name, self._command(name))
                for name in grant.commands
            }
            _spend(tx, "calls", 1)
            return {"manifest": manifest, "candidate_digest": identity, "run_subjects": subjects}

    def replace_candidate(self, caller: Caller, grant_digest: str, files: Mapping[str, bytes]) -> None:
        """Make `files` the whole proposal, or change nothing. For a host that holds a patch, not for a model.

        Every file passes the same checks and spends the same budget as a proposal made one at a time.
        """
        with self._ledger.decision("replace_candidate") as tx:
            grant = self._enter(tx, caller, grant_digest)
            if "patch_propose" not in grant.capabilities:
                raise Denied("operation_denied")
            tx.conn.execute("DELETE FROM proposals WHERE grant_digest = ?", (grant_digest,))
            for path, content in files.items():
                self._store(tx, grant, path, content)
            tx.resource = None
            _spend(tx, "calls", 1)

    def _enter(self, tx: Transaction, caller: Caller, grant_digest: str) -> Grant:
        grant = tx.live_grant(matching(grant_digest, SHA256))
        if (caller.principal, caller.session) != (grant.principal, grant.session):
            raise Denied("principal_mismatch")
        tx.actor = caller.principal.id
        if grant.read_paths == (RESEARCH_SCOPE_PATH,):
            raise Denied("operation_denied")
        if _spent(tx, "calls") >= grant.budget.tool_calls:
            raise Denied("call_budget_exhausted")
        tx.charge = grant_digest  # From here on, a refusal costs the caller one call.
        if (self._source.repo, self._source.base_sha) != (grant.repo, grant.base_sha):
            raise Denied("revision_mismatch")
        return grant

    def _command(self, command: str) -> str:
        identity = self._command_digest(command)
        if identity is None:
            raise Denied("command_not_allowlisted")
        return identity

    def _read(self, tx: Transaction, grant: Grant, body: dict[str, Any]) -> dict[str, Any]:
        path = tx.resource = path_key(body["path"])
        if not in_scope(path, grant.read_paths):
            raise Denied("path_out_of_scope")
        left = grant.limits.read_bytes - _spent(tx, "read_bytes")
        data = self._source.read(path, left)
        if data is None:
            raise Denied("resource_missing")
        if len(data) > left:
            raise Denied("read_budget_exhausted")
        if has_secret(data):
            raise Denied("secret_material_detected")
        _spend(tx, "read_bytes", len(data))
        tx.amount = len(data)
        return {
            "path": path,
            "base_sha": grant.base_sha,
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
            "trust": "untrusted_data",
            "content": data,
        }

    def _propose(self, tx: Transaction, grant: Grant, body: dict[str, Any]) -> dict[str, Any]:
        try:
            content = base64.b64decode(body["content_base64"], validate=True)
        except (binascii.Error, ValueError, TypeError):
            raise Denied("request_malformed") from None
        return self._store(tx, grant, body["path"], content)

    def _store(self, tx: Transaction, grant: Grant, path: object, content: bytes) -> dict[str, Any]:
        path = tx.resource = path_key(path)
        if is_protected(path, grant.repo) or (steers_tests(path) and path not in grant.write_paths):
            raise Denied("path_protected")
        if not in_scope(path, grant.write_paths):
            raise Denied("path_out_of_scope")
        if has_secret(content):
            raise Denied("secret_material_detected")
        rows = tx.conn.execute(
            "SELECT path FROM proposals WHERE grant_digest = ? AND path != ?", (tx.grant_digest, path)
        ).fetchall()
        others = [row[0].casefold() for row in rows]
        if (
            _spent(tx, "proposal_bytes") + len(content) > grant.limits.proposal_bytes
            or len(others) >= grant.limits.proposal_files
        ):
            raise Denied("proposal_budget_exhausted")
        folded = path.casefold()
        if any(in_scope(folded, (other,)) or in_scope(other, (folded,)) for other in others):
            raise Denied("path_malformed")  # Two names for one file, or a file used as a folder, on the target host.
        parts = path.split("/")
        for depth in range(1, len(parts)):
            if not self._source.is_folder("/".join(parts[:depth])):
                break  # Nothing below a missing folder exists either.
        before = self._source.read(path, None)
        tx.conn.execute(
            "INSERT INTO proposals VALUES (?, ?, ?, ?) ON CONFLICT DO UPDATE SET content = excluded.content",
            (tx.grant_digest, path, content, None if before is None else hashlib.sha256(before).hexdigest()),
        )
        _spend(tx, "proposal_bytes", len(content))
        tx.amount = (tx.amount or 0) + len(content)
        return {"path": path, "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content), "state": "inert"}

    def _authorize_run(self, tx: Transaction, grant: Grant, body: dict[str, Any]) -> dict[str, Any]:
        """Exchange one recorded reviewer approval for one short-lived execution ticket. Nothing runs here."""
        command = body["command"]
        if not isinstance(command, str) or command not in grant.commands:
            raise Denied("command_not_allowlisted")
        tx.resource = command
        command_digest = self._command(command)
        test_manifest_digest = matching(body["test_manifest_digest"], SHA256)
        grant_digest = str(tx.grant_digest)
        manifest = tx.candidate(grant_digest, grant)
        if not manifest["files"]:
            raise Denied("candidate_empty")
        candidate_digest = digest(manifest)
        if body["candidate_digest"] != candidate_digest:
            raise Denied("candidate_changed")
        subject = run_subject(grant_digest, candidate_digest, test_manifest_digest, command, command_digest)
        row = tx.conn.execute(
            "SELECT approval_id, reviewer, expires_at, consumed FROM approvals WHERE grant_digest = ? "
            "AND subject_digest = ? ORDER BY consumed, expires_at DESC",
            (grant_digest, subject),
        ).fetchone()
        if row is None:
            raise Denied("approval_required")
        approval, reviewer, expires, consumed = row
        if consumed:
            raise Denied("approval_consumed")
        tx.limit_until(expires, "approval_expired")
        tx.conn.execute("UPDATE approvals SET consumed = 1 WHERE approval_id = ?", (approval,))
        until = min(tx.now + MAX_TICKET_SECONDS, seconds(grant.expires_at), expires)
        tx.limit_until(until, "ticket_expired")
        ticket = {
            "contract": "gefi.model.execution-ticket.v1",
            "grant_digest": grant_digest,
            "command": command,
            "command_digest": command_digest,
            "candidate_digest": candidate_digest,
            "test_manifest_digest": test_manifest_digest,
            "approval_id": approval,
            "reviewer": reviewer,
            "expires_at": until,
        }
        return {"ticket_id": tx.new_ticket(ticket, until), "expires_at": until}


def _spent(tx: Transaction, column: str) -> int:
    query = {
        "calls": "SELECT calls FROM grants WHERE digest = ?",
        "read_bytes": "SELECT read_bytes FROM grants WHERE digest = ?",
        "proposal_bytes": "SELECT proposal_bytes FROM grants WHERE digest = ?",
    }[column]
    return int(tx.conn.execute(query, (tx.grant_digest,)).fetchone()[0])


def _spend(tx: Transaction, column: str, amount: int) -> None:
    query = {
        "calls": "UPDATE grants SET calls = calls + ? WHERE digest = ?",
        "read_bytes": "UPDATE grants SET read_bytes = read_bytes + ? WHERE digest = ?",
        "proposal_bytes": "UPDATE grants SET proposal_bytes = proposal_bytes + ? WHERE digest = ?",
    }[column]
    tx.conn.execute(query, (amount, tx.grant_digest))


def _parse(raw: bytes) -> dict[str, Any]:
    try:
        body = strict_loads(raw) if len(raw) <= _MAX_REQUEST else None
    except ContractError:
        raise Denied("request_malformed") from None
    if not isinstance(body, dict) or body.get("contract") != REQUEST or not isinstance(body.get("capability"), str):
        raise Denied("request_malformed")
    if body["capability"] not in _FIELDS:
        raise Denied("operation_denied")
    return exact_keys(body, ("contract", "capability", *_FIELDS[body["capability"]]), "request_malformed")
