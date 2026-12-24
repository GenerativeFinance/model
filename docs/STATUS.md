# Status

Session 1 (workspace) keeps this file so that work can restart from it. Other sessions report in their own pull requests.

Product pin: `GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205`

| Issue | State | Open items |
|---|---|---|
| #2 Bootstrap | [PR 27](https://github.com/GenerativeFinance/model/pull/27), in review | Independent review and merge |
| #12 Controller | [PR 28](https://github.com/GenerativeFinance/model/pull/28), in review | Real planner (#11), executor (#13) and evaluator (#6). Independent review |
| #16 TypeScript specialist | [PR 29](https://github.com/GenerativeFinance/model/pull/29), in review, not qualified | Blind scores were 8/26 and 2/13. Needs an approved model (#10), evaluator (#6), executor (#13) and human security review |
| #14 First repair | In review. Loop runs to the human decision with a mock replay, not qualified | A person's decision. Approved model (#10), evaluator (#6), executor (#13), planner (#11), and a defect whose fix the writer has not seen |

## Other sessions

Checked on 2026-12-24 by merging every branch below with the branch for #14 in a local copy, which was then discarded.
There were no conflicts, and all checks and tests passed. This shows that they fit together. It is not a review of them.

| Branch | Commit | Contents |
|---|---|---|
| `claude/dreamy-turing-y2ohjj` | `a098e0a` | Product compatibility lock (session 2) |
| `claude/affectionate-babbage-3pbnma` | `ae3c00f` | Knowledge, experience and adaptation study (session 3). Also edits `ownership.toml` |
| `claude/practical-davinci-3s2pu3` | `d6f4068` | Capability broker and threat model (session 4) |

None had a pull request at that time. Nothing had appeared from sessions 5 and 6.

## Next

1. People review and merge PR 27, then 28, 29 and the one for #14, in that order. Each is based on the one before.
2. A person runs [the pilot](repair-01.md) and accepts or rejects its packet.
3. As #6, #10, #11 and #13 arrive, replace `PilotReplay`, the missing model, `TemplatePlanner` and `PilotExecutor`.
4. Repeat #14 with a defect whose fix the writer has not seen.
5. Score the TypeScript specialist on new blind cases. All current ones are exposed.

## Decisions for a person

- Accept or reject the ADRs in `docs/adr`, which are proposals.
- Choose a licence. There is none yet.
- Decide how people authenticate. Names given to `--operator` are claims.
