# Status

Session 1 (workspace) keeps this file so that work can restart from it. Other sessions report in their own pull requests.

Product pin: `GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205`

| Issue | State | Open items |
|---|---|---|
| #2 Bootstrap | [PR 27](https://github.com/GenerativeFinance/model/pull/27), in review | Independent review and merge |
| #12 Controller | [PR 28](https://github.com/GenerativeFinance/model/pull/28), in review | Real planner (#11), executor (#13) and evaluator (#6). Independent review |
| #16 TypeScript specialist | [PR 29](https://github.com/GenerativeFinance/model/pull/29), in review, not qualified | Blind scores were 8/26 and 2/13. Needs an approved model (#10), evaluator (#6), executor (#13) and human security review |
| #14 First repair | [PR 30](https://github.com/GenerativeFinance/model/pull/30), in review. Loop runs to the human decision with a mock replay, not qualified | A person's decision. Approved model (#10), evaluator (#6), executor (#13), planner (#11), and a defect whose fix the writer has not seen |

## Other sessions

On 2026-12-24 every branch below was merged with the branch for #14 in a local copy that was not pushed. The only
conflicts were in `ownership.toml`. All checks and test suites passed. This shows that the branches fit together. It is not a review of them.

| Session | Commit | Pull request |
|---|---|---|
| 2 Repository | `6d62c66` | [PR 32](https://github.com/GenerativeFinance/model/pull/32) |
| 3 Knowledge | `2d75876` | [PR 31](https://github.com/GenerativeFinance/model/pull/31) |
| 4 Isolation | `cb48942` | None yet |
| 5 Evaluation | `79c1d1f` | None yet |
| 6 Inference | `611f74b` | [PR 33](https://github.com/GenerativeFinance/model/pull/33) |

Session 2's lock test needs a full clone of `gefi`. In a partial clone (`--filter=blob:none`) it fails with `git_failed`.

Resolve `ownership.toml` by keeping every session's own section and emptying `[unassigned]`. Sessions 3, 4 and 6 have
claimed all its issues:

```toml
[unassigned]
issues = []
paths = [
  "experiments",
]
```

Session 5's `ReplayEvaluator` was also run on the first repair in that copy. It passed all 9 tests again and withheld
approval with `isolation_not_enforced`. That is correct, because the pilot's sandbox is a stopgap.

Session 4's `IsolatedExecutor` cannot replace that sandbox yet. It runs Python tests only, and reports `mock` until it
has a certified virtual machine. The controller does not yet call session 4's spending and time limits (#24).

## Next

1. People review and merge PR 27, then 28, 29 and 30 in that order. Each is based on the one before.
   PRs 31 to 33 are based on 27 and can follow in any order.
2. A person runs [the pilot](repair-01.md) and accepts or rejects its packet.
3. Session 4 adds Node tests to `IsolatedExecutor`, which needs a pinned Node image that a person has approved. The pilot then uses it with `ReplayEvaluator` in place of its own
   runner and mock replay. A model (#10) and session 2's planner (#11) follow.
4. Repeat #14 with a defect whose fix the writer has not seen.
5. Score the TypeScript specialist on new blind cases. All current ones are exposed.

## Decisions for a person

- Accept or reject the ADRs in `docs/adr`, which are proposals.
- Choose a licence. There is none yet.
- Approve a pinned Node image for the isolated executor (#13).
- Decide how people authenticate. Names given to `--operator` are claims.
