# Status

Session 1 (workspace) keeps this file so that work can restart from it. State on 2026-12-27, `main` at `4c9f476`.

Product pin: `GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205`

**The software works on invented data. No model, no hardware and no Cloudflare account is qualified, and no pull request
has a review by a person on GitHub.** All 118 issues are open. What each one still needs is in the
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
| Wave 5 | all | see the matrix | 108 to 115 |
| Wave 6 of A | 6 Inference | 39, 47, 48, 60 | 128 |
| Wave 6 of B | 4 Isolation | 5, 13, 19, 44, 63, 64, 132 | 138, 139 |
| Wave 6 of D, with session 5's evaluation | 5 Evaluation | 6, 17, 18, 40, 41, 46 | 136 |
| Wave 6 of E | 3 Knowledge | 26, 35, 36, 37, 43, 47, 78, 84 | 135 |

PR 97 brought 28 to 32 and 86 to 90 into `main`.

## Open branches

None is merged or accepted. Every pull request is a draft.

| Branch | Session | What it adds |
|---|---|---|
| [137](https://github.com/GenerativeFinance/model/pull/137) | F | Nine agent roles, TypeScript pipeline, GitHub forge (off), documents of the other sessions |
| `claude/sweet-ride-oaxj3x`, on top of 137 | F | A's runtime behind the controller, handoffs, marketplace documents, HTTP for local tests, a whole life of one specialist |
| `cf/w9-f-journal-integrity`, on top of 178 | F | A journal that explains every row, one-moment checks, no revived permission after a restore (#190) |
| `cf/w9-f-review-verification`, on top of that | F | Checks and reviews that count only if they are the required ones, current and read to the end (#191) |
| `cf/w9-f-specialist-rehearsal`, on top of that | F | One supervised question to the GF-M38 specialist from an installed wheel, and what is missing before a real one (#176, #177) |
| `cf/w9-f-test-independence`, on top of that | F | A review packet says whether its tests were independent of the patch, as far as a runner can tell (#162) |
| `cf/w9-f-bounded-inference`, on top of that | F | The rehearsal asks its scripted model through session A's guarded session, with real limits (#176) |
| `cf/w9-f-runner-witness`, on top of that | F | Joins a runner that can say where its tests came from; tried with session B's real one (#162) |
| [159](https://github.com/GenerativeFinance/model/pull/159) | A | A sealed record of what each answer may use, and questions that contradict themselves |
| [156](https://github.com/GenerativeFinance/model/pull/156) | B | Ledgers that agree with their events, folder probe, evidence for #59 |
| [160](https://github.com/GenerativeFinance/model/pull/160), contains 140 | C | Model revisions, model map, bounded context, causes of failures, archive without a revoked resource |
| [143](https://github.com/GenerativeFinance/model/pull/143), [149](https://github.com/GenerativeFinance/model/pull/149), [157](https://github.com/GenerativeFinance/model/pull/157), which contains 155 | D | Forecast claims, release faults, a second derivation of each calculation, a disabled dossier of GF-M38 |
| [148](https://github.com/GenerativeFinance/model/pull/148), contains 141, 142, 144, 145 and 147 | E | Lineage, data quality, rights, registers, routing evidence, trials |
| [154](https://github.com/GenerativeFinance/model/pull/154) | E | Monitoring memory for several processes |

They merge together without a conflict. Exact commits, results and findings are in the
[integration report](../connectors/cloudflare/notes/F/report.md).
The [walkthrough](../connectors/cloudflare/notes/F/walkthrough.md) follows one question through all of them.

## Next

1. A person reviews and merges the branches. The report gives an order.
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
