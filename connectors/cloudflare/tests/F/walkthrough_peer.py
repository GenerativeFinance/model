"""Prints what the controller of this repository leaves behind, for `integration/walkthrough.test.ts`. Read no input.

One checked task with the real operational ledger, and the walkthrough of issue #116. Everything is invented.
integration: mock
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from integration.platform_world import World
from integration.test_supervised import Gated

from gefi_model.canonical import canonical_bytes
from gefi_model.ops.score import scorecard

with tempfile.TemporaryDirectory() as folder:
    gated = Gated(Path(folder))
    gated.h.to_awaiting()
    operations = gated.operations
    out = {
        "scorecard": scorecard(operations.events.events()).to_wire(),
        "limits": operations.limits.to_wire(),
        "health": operations.health().to_wire(),
    }
    operations.emergency_halt()
    out["halted"] = operations.health().to_wire()
trace, refused = World().run(), World(closure="incomplete").run()
out |= {"trace": trace.to_wire(), "trace_digest": trace.digest(), "refused": refused.to_wire()}
sys.stdout.buffer.write(canonical_bytes(out))
