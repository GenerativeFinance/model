"""Runs inside a checkout of the model repository and answers what its Python code makes of the connector's documents.

Reads one JSON object from stdin and writes one to stdout. Keys are made for one test run. integration: mock
"""

import json
import sys
import tempfile
from pathlib import Path

from gefi_model.canonical import canonical_bytes, digest, strict_loads
from gefi_model.errors import GefiModelError
from gefi_model.policy.ledger import Ledger
from gefi_model.policy.signing import Key, Keyring, sign


def code(call):
    try:
        call()
    except GefiModelError as error:
        return error.code
    return None


given = strict_loads(sys.stdin.buffer.read())
keys = {i: Key(k["actor"], k["role"], bytes.fromhex(k["secret"])) for i, k in given["keys"].items()}
keyring = Keyring(keys)
out = {
    "canonical": [canonical_bytes(d).decode() for d in given["documents"]],
    "digests": [digest(d) for d in given["documents"]],
    "verified": [keyring.verify(e["envelope"], e["role"])[0] for e in given["envelopes"]],
    "signed": sign("operator-key", keys["operator-key"], {"text": "\U0001f600 é", "n": 3}),
}
previous = None
for line in given["audit"].splitlines():
    event = strict_loads(line)
    assert event["previous"] == previous
    assert canonical_bytes(event).decode() == line
    previous = digest(event)
out["audit_head"] = previous
with tempfile.TemporaryDirectory() as folder:
    ledger = Ledger(Path(folder) / "l.sqlite3", keyring, clock=lambda: given["now"])
    seq = ledger.status()["halt_seq"]
    out["halted_at_first"] = ledger.status()["halted"]
    out["connector_release_refused"] = code(lambda: ledger.release_halt(given["release"]))
    out["connector_approval_refused"] = code(lambda: ledger.record_approval(given["approval"]))
    body = {"contract": "gefi.model.halt-release.v1", "halt_seq": seq}
    out["model_release"] = sign("operator-key", keys["operator-key"], body)
    out["model_release_accepted"] = code(lambda: ledger.release_halt(out["model_release"]))
    out["epoch_after_release"] = ledger.status()["epoch"]
    out["epoch_after_halt"] = ledger.engage_halt(minimum_epoch=9) and ledger.status()["epoch"]
try:
    from gefi_model.ops.contracts import Withdrawn
except ImportError:
    out["register_knows_connector"] = "no_register"
else:
    try:
        Withdrawn(system="cloudflare", node="principal", identity="demo-gefi-agent")
        out["register_knows_connector"] = "yes"
    except ValueError:
        out["register_knows_connector"] = "no"
json.dump(out, sys.stdout)
