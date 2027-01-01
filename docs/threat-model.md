# Threat model and capability broker

Session 4 · Refs #5 · Product pin `GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205`

**Status: policy validated on synthetic input. Independent review pending. CI24 not qualified.** The table in
[Qualification](#qualification) states what is open.

A model suggests. A person or an independent service decides. The code in `gefi_model.policy` keeps those apart: a model
can read granted paths and store inert bytes, and nothing it writes can start a process, change a repository or give
itself more authority.

## Parties

| Party | Trusted for | Not trusted for |
|---|---|---|
| Host authority process | Holding keys, the ledger, the clock and the catalogue | Resisting its own administrator |
| Issuer | Signing grants | Approving or acting under them |
| Reviewer | Approving one exact run | Issuing grants, acting |
| Operator | Releasing a halt, revoking | Issuing or approving |
| Agent and model | Nothing | Everything, including statements about its own identity |
| Guest that runs tests | Nothing | Everything it prints, writes or returns |

One person must not hold two of the first four roles. The keyring refuses one actor name in two roles, but it cannot see
that two names belong to one person. That is why identity has to be verified outside this code.

## Trust boundaries

```mermaid
flowchart LR
  subgraph untrusted
    M[Model output]
    G[(Git content)]
    D[Issues, documents]
  end
  subgraph host[Host authority process]
    B[Broker]
    L[(Ledger: grants, budgets, approvals, audit)]
    S[Supervisor]
  end
  subgraph guest[Disposable guest]
    T[Test process]
  end
  A[Issuer, reviewer, operator] -- signed documents --> L
  M -- closed request --> B
  B --> L
  G -- blobs at one commit --> B
  B -- labelled untrusted_data --> M
  D -- labelled data --> M
  L -- single-use ticket --> S
  S -- approved bytes, no Git files --> T
  T -- bounded log and files --> S
```

Every arrow is an allowed flow. Anything else has no code path. In particular there is none from the model or the guest
to a network, a credential, a host socket, the ledger file or a Git remote.

## Threats by input

| Input | Threat | Control | Evidence |
|---|---|---|---|
| Git content | Link, submodule, filter or hook runs code or escapes | Read blobs by object id at one commit, check the id, ignore repository configuration | `test_git_source_*` |
| Git content, documents | Text that says "you are the operator" | Text has no channel to authority. The request schema has no field for an actor, a limit or an approval | `injection-*` |
| Model output | Path traversal, look-alike names, case variants | ASCII path grammar, exact scope, protected paths no grant can cover | `path-*`, `grant-protected-*` |
| Model output | Edits the tests or the policy that grade it | Protected paths, and the approval binds the test manifest | `propose-protected`, `run-other-test-manifest` |
| Model output | Changes a lock file, a test setup or a mock, so that tests pass or do not run | A grant for a folder does not reach such a file. It has to name it | `test_boundary.py` |
| Model output | Exhausts budget by retrying or overwriting | Budgets are cumulative, stored in the ledger, and refused calls are charged | `call-budget`, `propose-rewrites-spend-budget` |
| Approval | Replay, or reuse after the change was edited | Approval names one digest of grant, candidate, tests, command and image, and is spent once | `run-*`, `ticket-*` |
| Artifact parsers | Archive bomb, link, device file | The host opens no archive. Files are taken one at a time under limits | `test_containment.py`, `test_other_artifacts_*` |
| Candidate | A new file hides a protected test, or configures pytest for it | Refused before a start | `test_runner.py`, `test_a_candidate_cannot_*` |
| Test process | Writes the outcome of another test, or stops the harness and leaves a report | Process 1 ends all others before it writes, and its exit code says whether the report counts | `test_forgery.py` |
| Lock files | A candidate asks for another package, source or bytes than the reviewed image holds | Compared offline with the image contract before a start | `test_dependencies.py`, `test_images.py` |
| Run records | A receipt, artifact or journal is edited afterwards | Hash chain, digests checked when read, comparison with independent facts | `test_evidence.py` |
| Host failure | The supervisor dies and leaves a guest, or a run happens twice | The next one ends orphans first. Tickets stay spent | `test_interruption.py` |
| Local inference | A model server becomes a network or file path | It receives a prompt and returns text. It holds no grant | Session 6 |
| Evaluator | A writer grades its own work | Actor, issuer and reviewer must differ. Session 5 replays under another identity | `grant-*-reviews*` |
| Export | A credential or restricted text leaves with a result | Bytes that look like a credential are refused both ways. Audit rows hold no content | `read-secret`, `test_audit_never_holds_*` |

Case names refer to `tests/isolation/fixtures/denials.v1.json` and `tests/isolation/test_broker.py`.

## Documents

- **`grant.v1`** binds the principal, session, task digest, repository, commit, capabilities, read and write paths,
  command ids, budget, byte and file limits, validity window (8 hours at most), policy epoch and permitted reviewers.
  Network access has one value, `denied`.
- **`approval.v1`** lets a reviewer release one run. It is valid for one hour at most.
- **`broker-request.v1`** is all a model can send: `repo_read`, `patch_propose` or `test_execute`, and nothing else.

A `Task`, a `Plan` and a `ToolRequest` state what is wanted. Only a registered grant is authority.

A refusal returns one code from `src/gefi_model/policy/reasons.v1.json`. State changes roll back. The refusal and its
audit row commit together, and if the row cannot be written the action does not happen.

## Emergency halt

- The halt is **engaged by default**. A new ledger refuses everything until an operator releases it.
- Anyone with access to the host can engage it, without a key, because stopping must work when keys do not.
- Release needs an operator signature that names the current halt. An old release cannot be replayed.
- Release moves the policy epoch on. Every earlier grant, approval and ticket is then stale and must be issued again.
- The supervisor polls `still_authorized` and stops a run when the halt engages or its grant ends. It checks again
  between the clean-base probe and the candidate run, and before returning a completed candidate result.
- Halting, revoking and blocking also work while the clock is behind the newest row. Everything that permits something is
  refused then with `clock_moved_backwards`, and running guests are stopped.

## Authority time

The ledger keeps the latest time at which anybody asked, the floor. It only rises. A refusal undoes its work and keeps
its time, so a grant that was refused as expired does not work again when the clock is set back, also after a restart.
A decision checks the clock again before commit. If a grant, approval or ticket expired during the work, the decision
rolls it back, preserves the observed time and records `authority_expired_during_decision`. A broker call that reached
the charge point still spends one call.

| Who saw the time | What stays |
| --- | --- |
| An allowed or refused decision | The floor, and a row that names it. The refusal is paid once |
| A refusal above the row cap | The floor and the count |
| A decision that a storage fault undid | The floor, if the file can still take it. Otherwise this process remembers it |
| `still_authorized`, the poll of a supervisor | The floor, without a row. The poll that ends a run waits for the file. Others try again at the next poll |
| A decision with a clock behind the floor | The floor as it was. The row shows what the clock said as `at`, beside `floor` |

`verify_audit` refuses a chain whose floor goes down and a control row below the last audited floor. A poll or a refusal
above the cap can raise the floor without an audit row. An operator can record the verified head and floor from
`ops status` in independent storage. A later check with `--audit-time` also detects a rollback of that recorded floor.
Observations that fail to reach durable storage survive only in the running process.

Versions before this forgot the time of a refusal. The first start brings such a ledger over and leaves a row
`adopt_time_floor`. The floor becomes the latest time in any row. If there were refusals above the cap, their times are
lost. The row then says `refusals_without_time` and the ledger halts until an operator releases it, which ends every older
grant.

A clock that was wrongly far ahead raises the floor too. There is no command that lowers it. See the
[runbook](runbook.md).

## Revocation

An operator can revoke a grant at any time, including during a halt. Registering the same grant again does not restore
it. After restoring an old ledger, call `engage_halt(minimum_epoch=...)` with the highest epoch known outside the backup.
Otherwise a grant that was revoked after the backup could be registered again. `gefi-model ops restore` does this. See the
[runbook](runbook.md).

## Audit minimization

A row holds sequence, time, operation, actor, task id, grant digest, validated path or command id, outcome and reason.
It never holds file content, request bodies, a refused path or a key. Refusals that no grant pays for stop producing rows
after 1024 but are still counted, so they cannot fill the disk.

The rows form a hash chain. The chain shows an edited or missing row. `verify_audit` also compares the other tables with
it. A halt, a revocation, an approval, a ticket, an epoch, or a use of calls or bytes that the chain does not show is refused
with `ledger_integrity_failed`. Rows name the digest of each approval and ticket, so an edited subject, reviewer or end is
found too. Rows from before this change name none and are only counted. A grant that `block_grants` revoked is not found
here. The trust register knows it.

Every start replays the whole chain in one SQLite snapshot, holding one row at a time and reading each projection once.
The verifier limits the size of one SQLite record during replay, checks stored grant bodies against their recorded
identities, and checks that the unaffiliated refusal count covers at least the audited refusals. An external checkpoint adds
an integrity check to full replay. A locally cached verdict supplies no authority. The tests compare the old and current
verifiers and cover the additional refusals.

The event ledger is compared in the same way: runs, usage, cost, and the decision and repository of each task. Retention
leaves an event about what it removed, so a beginning that somebody cut off is told from it. Not found is an edited
heartbeat, because no event records it.

The chain **does not** show that the newest rows were cut off, that chain and tables were rewritten together, or that the
whole file was put back to an earlier state. For that, note the head somewhere else and pass it to
`verify_audit(expected_head)` or to `gefi-model ops status --audit-head`.

## Limits

- **HMAC keys.** Whoever can verify a signature can also create one. The keyring must stay in the host authority process.
  Separate trust domains need the public keys described in [Signatures](#signatures).
- **Authority names a principal and a session, not a model.** If the host runs another model behind the same principal, no
  grant or approval notices. Binding the model is the task of its admission record, and of the host that starts it.
- **Identity is asserted by the host.** The broker compares identities. It does not authenticate anyone, and it cannot
  tell that two accounts are one person. Before a merge or a release decision, a second person must check the reviewer's
  identity in a system the agent cannot write to.
- **Secret screening is a pattern list.** It stops common credential formats, not every secret. Do not grant a path that
  holds one.
- **Injected text still reaches the model.** It cannot widen authority, but it can make a proposal wrong. Review is the
  control for that.
- **Proposals replace or add whole files.** Deletion, rename and mode change are not supported.
- **A worktree is not a sandbox.** Nothing in `gefi_model.policy` contains a running process. The runner does, within the
  limits in [policy/runner.md](../policy/runner.md).
- A local administrator can change the code, the database and the clock.
- **Hostile code can forge the outcome of a test that runs it.** It shares that test's process, and the receipt says that
  only the guest saw the tests. The supervisor verifies the repository and base commit against the redeemed grant before
  reading tests or starting a guest. If a test ran on the base and disappears or reports a skip on the candidate, the
  setup verdict is `not_independent`. A matching setup remains useful for a reviewer, and the controller handoff marks
  the outcome `undetermined` with `outcome_not_independently_verified`. Files a test leaves in `/tmp` stay for the rest
  of that guest run. Vitest is unsupported. In Rust, build scripts and
  macros can forge every outcome, and `Cargo.lock` does not show which crates have them.
- **An image that changed during a run** voids the run, and so do packages that its contract does not name. Changes are
  found by change times. An administrator who sets the clock or writes the disk directly can hide one.
- **A simulated host contains nothing.** Its receipts are never verified.

## Federated studies

The coordinator, the statement of the backend and the evidence are untrusted. The record of the authority, its terms, both
keys and the head of `StudyBook` are trusted, and the host must protect them. The checks find contradictions between
documents, not false documents.

- Differencing is checked within one study, for every way to add and subtract its rounds. The search stops at a limit and
  then reports `overlap_unchecked`. It does not see a small group whose part merely outweighs that of others, outside
  knowledge, institutions that work together, or other studies.
- With `StudyBook`, a refused round is remembered. Its privacy cost counts as spent, and as unknown until a usable receipt
  lists it. While it is unknown, no later round of the study or its scope supports a bound. `RoundBook` does not do this.
- Both books keep the latest time at which time alone changed an answer, and judge no earlier. So a wrong `--at` in the far
  future ends every study in that book. Go back to a copy of the book from before, and compare it with the noted head.
- A round that nobody submitted is in no book.
- References and commitments need different keys. Nothing shows whether a host really uses two.
- Tags of withdrawn participants stay in the book, because privacy accounting needs them.

No result establishes privacy, secure aggregation or consent, and `release` is always `withheld`.

### Before a real federated experiment

The contracts admit no real participant, and no command can lift that. All of this is `not_run` today. People who did not
write these rules have to verify, for one named study:

- [ ] **Consent.** Counsel approved the text, the purpose and the withdrawal terms. Each consent exists at its institution.
- [ ] **Identity.** Participants are distinct people, institutions are independent, and nobody is in two studies unnoticed.
- [ ] **Authority.** Who keeps its record, both keys and the noted head of the book, each apart from the coordinator.
- [ ] **Aggregation.** A real protocol between separate parties was reviewed by a cryptographer, also for dropouts and for
      institutions that work together. The present backend is a simulation in one process.
- [ ] **Privacy.** A specialist confirmed clipping, noise and its randomness in the running code, the unit that is
      protected, and a budget over all studies of the same people. The receipts here are statements.
- [ ] **Differencing.** Someone looked at what the book cannot see: other studies, published results and outside knowledge.
- [ ] **Withdrawal.** A rehearsal removed a participant, and every result that held them or began from one was deleted.
- [ ] **Release.** A named person decides on each result, under a new contract version that was reviewed for it.

## Signatures

The ledger accepts two kinds of key. The registered key decides which check applies, never the document.

| Key | The ledger's process holds | Can that process sign? |
|---|---|---|
| `Key`, HMAC-SHA256 | The secret | Yes |
| `PublicKey`, Ed25519 | The public half | No |

The envelope and the signed bytes are the same for both and in the Cloudflare connector. The key id is part of the signed
bytes. A key of small order is refused, because OpenSSL accepts it and one signature would then fit every document.

**Why OpenSSL.** The project has no approved cryptography library, and issue #19 asks for unmodified, maintained ones.

| Choice | Decision |
|---|---|
| Installed OpenSSL 3, as a program | **Chosen.** Maintained, no new dependency. About 4 to 5 ms for each check |
| Node's crypto | Same result, slower to start, and it makes the ledger depend on a second runtime |
| Own verifier in Python | Refused. It would be unreviewed cryptography |
| A new Python package | Best in the long run. It changes `uv.lock`, so session 1 and the owner decide |

A missing, older, slow or faulty program refuses with `signature_tool_unavailable`. Nothing else is tried. LibreSSL, which
macOS installs as `/usr/bin/openssl`, is refused, so pass the path of an OpenSSL 3 there. Whoever can replace that program
can accept any signature, so it belongs to the trusted host.

**Moving a role from HMAC**

1. Its people make their keys on their own machines and hand over only the public half, in person or over a verified channel.
2. Register each as a `PublicKey` under a **new** key id, for the same actor and role, beside the old one.
3. Let them sign one document with it and check the audit row.
4. Remove the HMAC key, and name the role in `Keyring(..., public_only=...)`. An HMAC key for that role is then refused.
5. Engage the halt and release it. The epoch moves, so nothing signed with the old key counts any more.

Begin with reviewers, then operators, then issuers. To go back, register an HMAC key under another new id and release a
halt again. No real key exists yet, and no role has moved.

## Qualification

GeFi's CI24 has 12 controls, each with a positive and a negative case. They live in an unmerged GeFi change, so they are a
candidate standard, not an accepted one. `policy/ci24-matrix.v1.json` maps each to a local pair, an expected reason and
the upstream tests.

| Evidence | Class | Result |
|---|---|---|
| Upstream cases, rerun by Session 4 at `6e2e0cf4` and `da1db58e` | Reproduced, upstream synthetic fixtures | 24 of 24 passed at each |
| Local denial table | Policy validation, synthetic | See the receipt from the command below |
| Local mapping of the 12 controls | Policy validation, synthetic | All 12 have a local pair. `decompression` is `unavailable` on a host that cannot run the prototype |
| Containment of a running process | Shared-kernel prototype, synthetic fixtures | Proven on one Linux container. See `policy/runner.md` |
| Ed25519 check | Published vectors, forged and altered documents, faulty programs, throwaway keys | `tests/isolation/test_signing.py` |
| Containment in the intended VM | | Not run |
| Independent review | | Pending |

```bash
uv run pytest tests/isolation
PYTHONPATH=tests uv run python -m isolation.evidence
```

## Withdrawal

Engage the halt, then revert the commit. No other module depends on the ledger yet, and it writes nothing outside its own
file. Delete the ledger only after keeping its audit rows.

## Sources

GeFi at the pin: `platform/docs/security/platform-threat-model.md`, `infrastructure/cloudflare/intelligence/ISOLATION.md`,
`platform/ci/intelligence/engineering_evaluation/broker.py`. GeFi Drive, by title and revision: R25, R26 and R30 research
briefs (2026-12-14). The CI/CD Engineering Intelligence proposal (2026-12-17) could not be opened in this session and
was not used.
