# Cloudflare authorization and audit review packet

Refs #62, #63, #64, #119 and #120. This packet describes an offline rehearsal with synthetic identities, signed fixture
records and injected provider responses. It provides engineering evidence with `integration: mock`. A separate person
still has to review the code and independently reproduce the results.

The base is `d3e4c5b56824e9aa5b272ef3b1370043af6c3d68` of GenerativeFinance/model. The #119 and #120 product
reference was inspected read-only at `61d787a315a1883012273075efe56de12951be94`. Its evidence register supplies
product context. Connector tests exercise the reviewed contracts in this repository. [Pinned GeFi evidence register](https://github.com/GenerativeFinance/gefi/blob/61d787a315a1883012273075efe56de12951be94/platform/docs/financial/model-evidence-register.json#L1)

## Authorization review for #63

| Boundary | What to verify |
| --- | --- |
| Identity and time | Profile, role, project, account, environment and zone must match before a secret can be used. Local expiry and the freshness of the provider grant are checked across asynchronous work. |
| Verification and rotation | Parallel leases share one token-status verification per handle and generation. Each lease still resolves its own profile, grant, withdrawal state and secret. Clearing verification invalidates pending verdicts so they cannot issue a lease or repopulate the cache. An overdue verifier cannot hold later leases past the existing 60-second verification window. Synthetic replacement after withdrawal advances the generation. |
| Narrowing and revocation | Detected narrowing withdraws the local generation. A profile revoked during verification returns an error before a provider operation and returns no resource identifiers or credentials. Verify the signed register's withdrawal against a restored copy. |
| Resource binding and decisions | The tests cover substituted references, foreign resources, forged claims, replay of consumed approvals, and concurrent decision requests. The denial assertions count transport calls and check the returned information. |
| Changes | Inspect the approval subject, precondition recheck and atomic consumption. A plan or specialist trace cannot approve its own execution. Preserve the halt or reconcile any uncertain provider outcome before retrying. |

The fake vault and its token verifier are test infrastructure. A real host still needs a scoped vault adapter, authenticated
operators, provider grant discovery with fresh evidence, status verification for the correct token type, and an independent
approval channel. When narrowing must survive restoration of an older vault, the operator records the durable withdrawal and
confirms provider-side revocation.

## Audit review for #64

- Private staging separates backup, archive and restore writers. Competing publishers leave the first complete result in
  place. Restored ledgers publish as closed files through an exclusive link, and archives and backups publish as complete
  nonempty directories. A process killed during publication can leave a private staging directory. Review it before cleanup.
- The synthetic audit suite exercises signed checkpoints, independent Python and TypeScript archive verification, edited
  files, missing events, older copies, readback after restore, and replay of withdrawals. Restore starts halted and retains
  the epoch floor. Independent verification needs the previously noted checkpoint or archive head and the host public key.
- Existing fixtures include secret markers and malformed, ambiguous or truncated provider replies. A refusal must have
  zero effect and an interrupted exchange must remain distinguishable from a confirmed outcome. `archive.test.ts`,
  `assurance.test.ts`, `recovery.test.ts` and the connector tests are the review entry points.
- Audit completeness still depends on a trusted host and an independently retained head. The replay covers local filesystem
  publication and simulated interruption. A power-loss drill, remote anchor retention, live provider reconciliation and
  independent human acceptance remain open.

## Posture parity for #119

The shared fixture covers 52 cases in each of two scopes. The inventory-only converter has been removed. The current MCP
consumer uses the B converter and has the same or more restrictive output on the pinned fixture, including coverage and
omissions. On the focused replay MCP was stricter in 2 of 104 cases. The converter and its consumer keep unobserved, denied,
malformed or stale inputs distinguishable from a pass. These author-labelled fixtures support regression work.
Independent held-out posture judgments and live access remain separate. The benchmark reports an absent converter as
`not_run`, while the canonical and MCP paths measure the same 100- and 1,000-record inputs.

## Reproduce the one-revision regression matrix

Use a committed checkout with the locked Node dependencies, its Python environment from `uv sync --locked`, and a private temporary directory. The state directory must remain
outside the checkout. The unmodified Session B regression suite is enumerated from tracked test files. The distinct
safeguards harness self-test is still covered by the normal connector test suite.

```sh
cd connectors/cloudflare
npm ci --ignore-scripts
node tests/B/defensive-matrix.ts /private/state/reaudit 1
node tests/B/defensive-matrix.ts /private/state/reaudit
node tests/B/defensive-matrix.ts /private/state/reaudit
node tests/B/credential-timing.ts
node tests/B/parity/timing.ts
node tests/B/audit-timing.ts 500 2000
npm run check
```

The first matrix command intentionally stops after one suite and reports incomplete coverage. The second runs the remaining
suites. A repeat reuses the passing records and reports the elapsed time saved. The manifest binds the Git commit and tree,
tracked connector source, lockfile, suite digests, Node version, platform and the Python peer's checkout. The cross-language compatibility case uses that checkout's Python environment. Checkpoints retain only counts, outcomes, TAP ordinals and
timings. A malformed summary, skip, timeout, failure or interruption cannot become a passing result. To compare a clean
run, choose a new state directory at the same commit. The resulting evidence covers the unchanged connector behavior.
The historical safeguards-removal report has its own revision and remains separate evidence.

## Offline performance observations

On Linux x86_64 with Node 22.24.0, fifty bursts of 32 generation leases went from 1,600 synthetic verifier calls to 50.
The measurements on one paired replay were 4.801 ms versus 4.503 ms p95 per burst. The verifier only yields to the local
event loop. These figures do not represent provider latency or quota behavior.

| Workload | 100 records | 1,000 records |
| --- | ---: | ---: |
| Canonical converter p95 / peak RSS | 26.3 ms / 93 MiB | 235.5 ms / 145 MiB |
| MCP consumer p95 / peak RSS | 38.9 ms / 93 MiB | 231.1 ms / 151 MiB |

Signed archive verification measured 64.6 ms over 500 synthetic events and 308.3 ms over 2,000. The associated local ledgers
used 584 KiB and 1,724 KiB. These timings are observational and are not qualification thresholds.

Rollback the source by reverting the PR. The audit file format is unchanged. Existing archives and completed restores
remain readable. Keep the externally noted head and the withdrawal register through any rollback.
