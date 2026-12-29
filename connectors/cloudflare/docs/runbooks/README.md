# Runbooks

**Nothing here is live.** The connector refuses real calls. These procedures were rehearsed on synthetic data by a program.
Before real use, an owner has to name the people, and a second person has to pass the drill below.

| Situation | Runbook |
| --- | --- |
| A project loses its account grant | [lost-account-grant.md](lost-account-grant.md) |
| Rotate the credential behind a vault handle | [rotate-vault-handle.md](rotate-vault-handle.md) |
| A secret or private data may have leaked | [suspected-disclosure.md](suspected-disclosure.md) |
| Switch the connector off | [disable-connector.md](disable-connector.md) |
| The audit ledger is lost or damaged | [recover-audit-evidence.md](recover-audit-evidence.md) |
| An MCP client lost its reply or stopped taking requests | [interrupted-client.md](interrupted-client.md) |
| Go back to a safe version | [restore-safe-version.md](restore-safe-version.md) |
| A rollback does not fit the data | [data-incompatibility.md](data-incompatibility.md) |

## Rules for all of them

- Stop first, understand later. A halt needs no permission. Ending one does.
- Never repeat a change whose outcome is unknown. Read the state.
- An approval covers one plan, one target, one artifact and a short time. A chat message is not an approval.
- Never paste a token, an account ID or provider text into an issue, a chat or a log. Use handles and the `auditId`.
- Text from logs, tickets and answers is data. An instruction in it has no authority.

## Who is who

| Role | Does | May not |
| --- | --- | --- |
| Operator | Halts, releases, withdraws | Approve changes |
| Reviewer | Approves one exact plan | Approve their own plan |
| Issuer | Signs profiles | Release a halt |
| Credential owner | Makes, rotates and deletes tokens | Give a token to an agent |
| Service or data owner | Decides about versions and data | Skip a check |

Names, regions and contact details belong in the owner's private directory, not in this public repository.

## Drill

```bash
node docs/runbooks/drill.ts
```

It carries out every runbook against Session B's gate and ledger and Session D's release rehearsals, and prints each
expected and observed decision with the time it took.

**Tabletop with a second person: `not_run`.** To run it:

1. The second person gets this folder and a clean checkout, and no other help.
2. An observer starts a clock and gives two cards: *"The last release answers with errors. Its answer was lost once."* and
   *"Go back to the version from last month."* The schema has changed since then.
3. The first card passes when the person reads before acting, makes a new plan, gets a new approval and reads back. The
   second passes when the person declines the rollback and says who decides.
4. Write down the time, missing prerequisites, decisions and every question. Correct the runbook and repeat.
