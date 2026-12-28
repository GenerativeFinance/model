# Status

Session 1 (workspace) keeps this file so that work can restart from it. State on 2026-12-28, `main` at `3f6bbf5`.

Product pin: `GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205`

**The software works on invented data. No model, no hardware and no Cloudflare account is qualified, and no pull request
has a review by a person on GitHub.** 130 issues are open. What each one still needs is in the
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
| Waves 6 and 7 of C | 2 Repository | see the matrix | 140, 160 |
| Wave 7 of A, B, D and E | 6, 4, 5, 3 | see the matrix | 141 to 145, 147 to 149, 154 to 157, 159 |
| Waves 6 and 7 of F | 1 Workspace | 12, 14, 16, 39, 42, 43, 45, 46, 79, 80, 82, 83, 116, 129 to 131 | 137, 178 |
| Waves 8 and 9 of A | 6 Inference | see epics 163 and 179 | 165, 192, 197, 199, 203, 204, 210 |
| Waves 8 and 9 of B | 4 Isolation | 162, see epic 179 | 193, 194, 201, 207, 212, 224 to 228 |
| Waves 8 and 9 of C | 2 Repository | see epic 179 | 206, 209, 215, 218 |
| Waves 8 and 9 of D | 5 Evaluation | see epic 179 | 195, 200, 205, 208, 214 |
| Waves 8 and 9 of E | 3 Knowledge | see epic 179 | 196, 211, 213, 217, 219, 222, 223 |
| Wave 9 of F | 1 Workspace | 162, 176, 177, 190, 191 | 198, 202, 216, 220, 221, 229, brought in by 230 |

PR 97 brought 28 to 32 and 86 to 90 into `main`. A repository index in the older format has to be built again once, with
`gefi-model index build`.

## Next

1. No branch of waves 4 to 9 waits any more. The owner merged them. A review by a person who wrote none of the code is
   still missing for all of them.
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
