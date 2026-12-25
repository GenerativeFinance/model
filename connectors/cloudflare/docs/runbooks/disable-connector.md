# Switch the connector off

**When:** A wrong change, unclear behaviour, a request from an owner, or doubt.

**Who:** anyone may stop, only the operator may start

## Steps

1. `ledger.engageHalt()` stops reads and changes for every project.
2. Remove the server entry from the client configurations, so that agents do not keep trying.
3. List open changes with `ledger.unresolved()`. A halt does not undo them. Read each one's state.
4. To start again, the operator signs a release that names **this** halt. Profiles and approvals are made again.

**Expected:** `denied/halted` for every call and no provider request. A release signed by a reviewer is refused.

**Stop and escalate when:** A provider request after the halt.

**Escalate to:** operator, then the security owner.

Rehearsed by `disable-connector` in [drill.ts](drill.ts), on synthetic data only.
