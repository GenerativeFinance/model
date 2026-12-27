# Status

Session 1 (workspace) keeps this file so that work can restart from it. State on 2026-12-27, `main` at `862463b`.

Product pin: `GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205`

**The software works on invented data. No model, no hardware and no Cloudflare account is qualified, and no pull request
has a review by a person on GitHub.** All 96 issues are open. What each one still needs is in the
[issue matrix](../connectors/cloudflare/notes/F/issues.md).

## In `main`

| Part | Session | Issues | Pull requests |
|---|---|---|---|
| Contracts, controller, TypeScript rules, first repair | 1 Workspace | 2, 12, 14, 16 | 27 to 30 |
| Repository index, cited answers, CI diagnosis | 2 Repository | 3, 9, 11, 15, 23 | 32 |
| Drive import, claims, lessons, adaptation decision | 3 Knowledge | 4, 8, 21, 26 | 31 |
| Broker, contained runner, protocol and job reviews, operations | 4 Isolation | 5, 13, 19, 20, 24 | 86 to 90 |
| Local models, routing, capacity | 6 Inference | 7, 10, 22, 25 | 33 |
| Cloudflare connector, sessions A to F | see epic 48 | 48 to 85 | 91 to 96, 99 to 105 |
| Wave 5 of sessions A, B, C, E and F | all | see the matrix | 108, 110 to 114 |

PR 97 brought 28 to 32 and 86 to 90 into `main`. Session 5's evaluation code (issues 6, 17 and 18) is not in `main` yet.

## Open branches, wave 6

| Branch | Session | Python part | Connector part |
|---|---|---|---|
| [115](https://github.com/GenerativeFinance/model/pull/115), [128](https://github.com/GenerativeFinance/model/pull/128) | A | One runtime for all specialists, routing evidence | Preflight for a read-only canary |
| `cf/w6-b-trusted-execution` | B | Simulated virtual-machine host, Rust and pytest runs, federated studies | Ledger compared with its audit chain, signed archives |
| `cf/w6-c-financial-knowledge-graph` | C | Model map, bounded context, causes of failures | Archive without a revoked resource |
| [109](https://github.com/GenerativeFinance/model/pull/109), [136](https://github.com/GenerativeFinance/model/pull/136) | D | Session 5's evaluation, venture and forecast checks, claims of studies | Plans, releases, recovery of a restored store |
| [135](https://github.com/GenerativeFinance/model/pull/135) | E | Specialist library, terms of data products | Monitoring that survives a restart |
| [137](https://github.com/GenerativeFinance/model/pull/137) | F | Nine specialist agents, TypeScript pipeline, GitHub forge (off), documents of the other sessions | Evidence of CI runs, phases, MCP with all tools |

They merge together, except the newest commit of 109 with 136, which contains the older one. Exact commits, results and findings are in the
[integration report](../connectors/cloudflare/notes/F/report.md).
The [walkthrough](../connectors/cloudflare/notes/F/walkthrough.md) follows one question through all of them.

## Next

1. A person reviews and merges the branches. The report gives an order and what to repair first.
2. A person who wrote none of the code reviews #59, #63 and #64 for security. These issues are closest to acceptance.
3. An owner approves one computer and one model. Without them #7, #10, #14, #16 and #54 cannot move.
4. The custodian writes the 24 protected tasks of #6.
5. The owner names one test repository. The forge for it is written and switched off (#12).

## Decisions for a person

- Make the CI jobs `check` and `connector` required for `main`. Today nothing protects the branch.
- Accept or reject the ADRs in `docs/adr`, which are proposals.
- Choose a licence. There is none yet.
- Approve a pinned Node image and a virtual machine for isolated runs (#13).
- Decide how people authenticate. Names given to `--operator` are claims.
- Decide the thresholds of S0 to S5 (#42). Only 90% for S3 is proposed, and none is approved.
- Decide whether `pypdf` may become a dependency (#8).
- Name an account for a read-only Cloudflare test (#48).
