# Security boundary of the Cloudflare connector

Session B owns `identity/`, `policy/`, `audit/` and `posture/`. This page says how to use them, what they stop and
what they do not stop. Everything here was run against synthetic data (`integration: mock`). No Cloudflare account,
token or network was used.

## The path of a request

```
agent JSON ──> Gate.invoke
  1. closed schema: no field for an actor, a token, a URL, a limit or an approval text
  2. one transaction: halt, epoch, profile, caller, reference, operation, plan, approval, budget ──> attempt "reserved"
  3. for a change: read the present state with the reader credential
  4. lease the credential of exactly one role and check it
  5. one transaction: everything that may have changed since 2, and the state ──> attempt "dispatched"
  6. provider call
  7. search the answer for the credential, cut it down to named fields, check the authority once more
  8. one transaction: outcome, cost, evidence digest ──> attempt ends
agent <── status, reason code, redacted data marked as untrusted
```

A refusal in 1 or 2 contacts nobody. A record is written before the effect, so an effect without a record cannot
happen. If the record cannot be written, nothing runs.

## Two ways in

| Entry | Covers | State |
|---|---|---|
| `Gate.invoke` | Reads and changes, in this policy's own request format | Complete against a mock provider |
| `ConnectorAuthority.ports` | Reads, and changes for a plan of this policy, through Session A's `createConnector().invoke` | Complete for the operations below, against a mock transport |

**Session A's ports.** `policy/connector.ts` implements `PolicyPort`, `JournalPort`, `BudgetPort`, `CredentialPort`,
`RedactorPort` and `ReplayPort`. The host passes `authority.contextFor(caller, …)` to `createHostContext`. A context from
elsewhere, or one that was changed, is refused. Both registers must name the same permission for an operation, or it is
left out.

- **Reads:** `cf_capabilities`, `cf_search`, `cf_list`, `cf_inspect` and `cf_worker_source`, for the kinds in `KIND_OF`.
- **Changes:** `cf_deploy` and `cf_apply`, for the operations in `CHANGES`. One permission covers many operations, so each
  kind of change names its own. An approved deployment cannot delete the Worker.
- **State:** the handler reads the state with the reader's credential. `beforeChange` compares its digest with the plan
  before every step. If a step moves the state that the digest covers, the next step is refused.
- **Repeats:** the same call again gets the recorded answer. It never gets a credential, even if the replay store is lost.
- **Refused:** `cf_rollback`, because a plan does not name the version and its reviewer would not have seen it. `create`,
  because its target does not exist yet. Metrics, events, cost, health, identity, assessment and planning, because this
  policy has no rule for them.

**What the handler is trusted with.** It computes the state digest and writes the body. The policy records the body's
digest and cannot tell whether the body carries out the plan. That needs a rule shared with Session D.

**For other sessions**

- **Host:** authenticate the caller first. Keep signing keys, the reference key and the cursor key out of agent
  processes.
- **D (plans):** `Plan` in `policy/documents.ts` is the shape that an approval is bound to. `PlanSource.get(digest)`
  returns it.
- **Adapters for `Gate`:** implement `Provider`. Report `refused` only when the provider certainly changed nothing. Send
  the plan's expected state as a condition where the provider's API has one.
- **Session 04:** `audit/register.ts` stands in for the trust register of PR 90. See the request in
  [handoff](handoff.md).

In the terms of model#48: `authorize` is steps 2 to 5, `redact` is step 7 and `journal` is the audit part of 2, 5 and 8.

## Who may do what

- A **profile** covers one project and one environment. It lists each resource by provider ID. An issuer signs it. The
  issuer, the callers and the reviewers must be different identities. A caller belongs to one project.
- Projects may share an account or a zone. A resource, a vault handle or a caller in two projects is refused.
- A **reference** is a keyed digest over project, environment and resource. A foreign one, an invented one and an
  encoded one get the same answer.
- **Labels** are only for people. Nothing is looked up by a label.
- Every change needs its own **approval** by a person who is listed as reviewer. This is stricter than model#59, which
  would let some changes in dev pass without one. Relaxing it is a decision for the owner.
- An approval binds caller, task, project, environment, profile, operation, resource, expected state, plan, artifact,
  cost, epoch, times and nonce. It works once, for at most an hour. It is used up at step 2, also when step 5 refuses.
- There are four **credential roles**: reader, dev writer, sensitive writer, destructive. A planner has none, because
  planning needs only the reader. A credential that holds more than its role may have is refused, not trimmed.
- One request changes one resource. There are no batches, so none can mix owners.

## Example

A synthetic transcript from `tests/B/gate.test.ts`. References are shortened.

```
> {"operation":"inspect","kind":"worker","ref":"ref_5b1c…","profile":"demo-gefi","environment":"dev", …}
< {"status":"ok","trust":"untrusted_data","data":{"state":"active","bindings":[{"name":"JOBS","type":"queue","queue":"ref_90ae…"}]},"redaction":{"dropped":1, …}}

> the same request with a reference of demo-two
< {"status":"denied","reason":"resource_unknown","data":null}          provider calls: 0

> {"operation":"deploy", …, "approval_id":"self-made"}                 the model wrote this approval itself
< {"status":"denied","reason":"approval_required","data":null}         provider calls: 0
```

## When something goes wrong

| You see | It means | Do |
|---|---|---|
| `unknown_effect` | The change was sent and no clear answer came back. The resource is blocked. | Wait a minute after the deadline, then `gate.reconcile(attempt)`. It reads and never sends again. |
| `unresolved` from `reconcile` | The state is neither the old nor the wanted one. | A person looks at the provider. An operator signs `gefi.cloudflare.resolution.v1`. |
| `state_changed` | Someone changed the resource after the plan. | Make a new plan and get a new approval. |
| `withheld` with `integrity_failed` | The answer contained the credential. | Withdraw that credential generation and rotate it. |
| `credential_*`, `permission_*` | The credential does not fit. | Fix it in the vault. There is no fallback. |
| Attempts stay open after a crash | The process stopped in the middle. | `ledger.recover()` at start. Unsent work is cancelled, sent changes become unknown. |

**Emergency.** `ledger.engageHalt()` stops everything and needs no key. `OperatorActions.withdraw` removes a caller,
a profile, an approval or a credential generation for good, also during a halt. `OperatorActions.release` needs an
operator's signature that names this halt. It raises the epoch, so every profile must be activated and every approval
given again.

**Backup and restore.** `backUp` returns a digest. Keep it, and the head of the register, outside the backup. `restore`
needs both and a path that does not exist. The result is halted, with every withdrawal applied again. Budgets and
attempts from after the backup are lost: compare with the provider's audit log before you release the halt.

**Escalate** to the project owner for a new reviewer, a wider profile or a lasting exception. This code has no way to
grant any of these itself.

**Rollback** of this change: remove `connectors/cloudflare/{identity,policy,audit,posture,tests/B,notes/B}`. Nothing
else in the repository uses it.

## What it does not stop

- **A provider adapter that lies.** It holds the secret while it runs. The gate can check its answer, not its traffic.
- **Someone who controls the host process, the ledger file and the noted heads together.**
- **An HMAC key holder.** Whoever can verify with HMAC can also sign. Use an `ed25519` key for reviewers outside tests:
  the gate then holds only the public half.
- **A credential split over several fields or answers, or encoded in an unusual way.** The search covers the plain
  text, hex, URL and Base64 forms, reversed text and hidden characters.
- **Provider-side races.** A change between the state check and the provider call can only be stopped by a condition in
  the provider's own API. The adapter should send one where it exists.
- **Text that persuades.** Redacted text is marked as data and cut down, but an agent still reads it. What it asks for
  goes through the same gate.

## Posture checks

`assess` takes an observed snapshot and the owner's expectation and returns judgments and findings. It has no network
access and refuses references of other projects. It never tests an address.

- A rule **passes** only when its section was read completely and every item could be judged. No entitlement, no access
  or an unread page gives `not_assessed`.
- A fault that was seen counts, even in a partly read section. Something missing counts only in a complete one.
- An **exception** covers one subject of one rule until a date. The finding stays visible.
- `compare` calls a finding `fixed` only when the same rule version and the same expectation could judge it again.
- A proposal has a digest and always needs a person. It is not a plan and cannot be executed.
- WAF expressions are not interpreted. A rule whose hosts are not known gives `not_assessed` for the hosts it could affect.
