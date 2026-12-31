# Recover an interrupted MCP session

**When:** An MCP client times out, disconnects, or rejects a response as malformed.

**Who:** Operator, independent reviewer and service owner for any unresolved change.

## What the operator checks

1. Note the connector revision, negotiated protocol, tool name, scoped job reference or audit ID if present, and the stable error code. Keep tokens, request values, provider bodies and unpublished evidence out of the report.
2. A `client_busy` response means another thread owns the Python connection. Let it finish or cancel that call once. A timeout, disconnected child or malformed response provides no outcome for a change.
3. If a change could have started, hold the operation and open a fresh authorized session. Inspect the scoped job with `cf_job` and read back the approved artifact or state. Unknown state needs the operator and independent reviewer. Keep the original job and audit references until they resolve it.
4. For read-only diagnosis, renegotiate the MCP version in the fresh session and list tools again. Derive a new discovery cursor and use only current handles. An unavailable or withdrawn grant ends the drill.
5. Before any separately authorized rollback, validate compatibility of bindings and data and check the exact deployment identity. Escalate a schema mismatch to the data owner. [Restore a safe version](restore-safe-version.md) · [Data incompatibility](data-incompatibility.md)

**Expected:** A fresh session can discover its own tools. The prior change is reconciled from its own evidence before anybody considers a new action.

**Stop and escalate when:** The job and the readback disagree, the approval is withdrawn, or the outcome cannot be established.

**Escalate to:** Service owner and independent reviewer, plus the data owner when rollback compatibility is unclear.

## Repeat the rehearsal

From `connectors/cloudflare`, run `node docs/runbooks/drill.ts` and the Session F client and HTTP checks. The scripted drill and process interruptions use local synthetic data. A second operator must still run this independently. Give them a lost-response case and a rollback whose schema has changed. Record the time to reconcile the job, the decision to hold or decline the rollback, and the role of the next person who can decide.

For a failure limited to the packaged stdio client, use the [installed-file rehearsal](../reference/setup.md#verify-the-installed-files).
It starts a fresh child and intentionally interrupts it after read-only requests. The operator should see a closed
session, repeat discovery on a new connection, and read successfully. It supplies no recovery evidence for any change.
