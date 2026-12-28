# Read-only canary: checklist for the owner's approval

**Not approved and never carried out.** This page asks for a decision. It turns nothing on: the transport is off by default, the
template has no account and no authorization, and no test can reach Cloudflare.

A canary is at most 20 `GET` requests, by hand, on one development account, within one agreed time of at most 24 hours. It
answers one question: do Cloudflare's real answers have the form that this connector reviewed? It does not qualify the connector
for production, and it allows no change.

## 1. What is asked for

| Operation | Request | Token permission | What the answer contains |
| --- | --- | --- | --- |
| `accounts.tokens.verify` | `GET /accounts/{account_id}/tokens/verify` | self verify | Whether the token works |
| `accounts.get` | `GET /accounts/{account_id}` | Account Settings Read | Name and settings of the account |
| `workers.scripts.list` | `GET /accounts/{account_id}/workers/scripts` | Workers Metadata Read-Only | Names and dates of Workers, no source |
| `d1.databases.list` | `GET /accounts/{account_id}/d1/database` | D1 Metadata Read | Names and sizes of databases, no rows |
| `queues.list` | `GET /accounts/{account_id}/queues` | Queues Metadata Read | Names and settings of queues, no messages |
| `kv.namespaces.list` | `GET /accounts/{account_id}/storage/kv/namespaces` | Workers KV Storage Metadata Read | Names of namespaces, no keys or values |

Limits of the template: 20 requests in total over all processes and restarts, one retry for each call, 5 seconds and 1 MiB for each
answer. There is no price for these requests that we know of. They count towards the account's limit of 1,200 in five minutes.

## 2. Decisions that only the owner can make

- [ ] The account. A development account without customer data. Production is refused by the configuration (`environment` is `dev`).
- [ ] The operations. Strike out what is not wanted; nothing can be added without a new review.
- [ ] The time: start and end in UTC, as short as possible. An hour is enough.
- [ ] A new token that has exactly the permissions above, for this account only, that ends with the canary. No existing token.
- [ ] Who runs it, and who watches the account's audit log meanwhile. Two people, and neither is an agent.
- [ ] The host's own check of the approval, which `SqliteCanaryLedger.open` needs as a function. **Open:** no session has
      confirmed which approval that is. Without it the ledger refuses, and the canary cannot run.
- [ ] Independent review of the transport and the ledger (issues 60 and 118). **Open.**

## 3. Before the first request

- [ ] The commit is reviewed, merged, and its full SHA is written into the record. `npm run check` passes on it.
- [ ] `npm run registry:drift -- <current copy of cloudflare/api-schemas>` reports no drift.
- [ ] The token is only in the host's vault. It is in no file, no environment variable that is logged, and no message.
- [ ] The ledger is on a local disk, in a folder of the person who runs it, with mode 0700. Not on a network drive or in a synced folder.
- [ ] The same configuration ran against a mock first, with another ledger file and another authorization reference.
- [ ] `preflight` gives `ready: true` and no finding at all, `requests_left: 20`, and lists exactly the approved operations.
      It sends nothing, so it can be repeated.

## 4. During the canary

One call at a time, in the order of the table. Begin with `accounts.tokens.verify`; it costs one request and shows a wrong token.

| What happens | What the transport does | What the person does |
| --- | --- | --- |
| 401 | Ends the canary for all processes | Withdraw the token. Do not try another one under the same authorization |
| 403 | Refuses this operation from then on | Note it. The published permission may be wrong. Add no permission |
| 429 or `rate_limited` | Waits as Cloudflare says, at most one more try | Stop for today |
| A redirect | Ends the canary for all processes | Find out what answered |
| `provider_schema_changed` | Refuses the answer | Keep the evidence. This is a finding, and the reason for the canary |
| Lost connection, or the process was killed | The request stays counted as `unresolved` | Continue only if requests are left. Never delete the ledger |
| `dependency_failed` or `audit_failed` | Sends nothing more | Stop. The ledger is damaged, full or locked. Do not repair or copy it back |

To stop at once: withdraw the token at Cloudflare, or call `ledger.revoke(<reference>)`. Every process then refuses.

## 5. Afterwards

- [ ] Withdraw the token, also if everything worked.
- [ ] Keep the ledger and `remote.evidence`. The evidence has outcomes, times, sizes and digests, and no names, identifiers or content.
- [ ] Compare the number of requests with the account's audit log or analytics where they show it.
- [ ] A second person reads the evidence and writes down the result for each operation: as reviewed, different, or not known.
- [ ] Results go into a sanitized fixture only after that person agreed. This repository is public.
- [ ] The configuration goes back to `enabled: false`. A new canary needs a new reference; an old one is never extended.

## 6. Record

| Field | Value |
| --- | --- |
| Commit, registry digest, configuration digest | |
| Approved by, reference, start, end | |
| Run by, watched by | |
| Requests used, stopped with | |
| Decision afterwards | |

## Rolling back

Nothing at Cloudflare changes, so there is nothing to undo there except the token. In the repository, the default is already off.
