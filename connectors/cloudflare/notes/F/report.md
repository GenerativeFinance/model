# Integration report, wave 6

State on 2026-12-27. **Everything is `integration: mock`. No Cloudflare account, token, model answer, Apple computer or real financial data
was used. Nothing is qualified, merged or deployed by this work, and [no issue can be closed](issues.md).**

## Summary

- `main` at `a0b1133` holds wave 5 of all sessions, and wave 6 of B (138), D (136) and E (135). A person merged them on 27 December.
- The branches that are still open merge with `main` without a conflict. One test of all fails, for a cause that is known and not from the merge (finding 2).
- **One question goes through all six sessions**: catalogue, rights, routing, calculation, scientific status, marketplace. It ends as
  `simulated`, and every wrong input stops it before a model or an engine is asked. See the [walkthrough](walkthrough.md).
- **The controller takes patches from Session A's specialist runtime and context from Session C.** Both are checked again. It also
  reads D's receipts and study reports.
- **One converter for posture is left**, Session B's. F and C removed theirs.
- **Nine specialist agents** with four rehearsals, a pipeline that challenges and replays TypeScript findings, and a GitHub forge that is
  switched off. Only scripted agents have used them.
- **CI says what a green run did not show**: skipped tests with reasons, and a failure for an empty suite or a new skip.

## Revisions tested together

Base: `main` at `a0b11333fde03b0b74896afa16f0a1160bd8af60`. F is the commit that is named in the pull request's description.

| Session | Branch | Commit | Pull request |
| --- | --- | --- | --- |
| A | `cf/w6-a-specialist-runtime` | `392d95cba2a40b0bc388d0eb488467a941696323` | [128](https://github.com/GenerativeFinance/model/pull/128) |
| B | `cf/w6-b-trusted-execution` | `0f8e2de7403c44b5260e3a03df658a5143864ebd` | [139](https://github.com/GenerativeFinance/model/pull/139) |
| C | `cf/w6-c-financial-knowledge-graph` | `4227a34a9ca69b60ed5aa81d7dda88ea4ccb1455` | none yet |
| F | `cf/w6-f-unified-platform` | `af619720f5393ace161d234e88b3328c7103969d` | this one |

AI agents of Session F read the branches before they ran. [pins.json](../../evaluation/pins.json) says how closely for each. That is no
independent review.

## Test matrix

To repeat it from `connectors/cloudflare`, with a complete clone of the product and the commit of this branch:

```bash
python3 evaluation/integrate.py --pins evaluation/pins.json --own FULL_COMMIT --tooling . --python ../../.venv/bin/python --gefi GEFI_CLONE --out composite.json
```

| Suite, all branches together | Passed | Failed | Skipped |
| --- | --- | --- | --- |
| Connector, the sessions' own tests | 1,496 | 0 | 0 |
| Connector, tests over session boundaries | 186 | 0 | 0 |
| Connector, Python | 115 | 0 | 0 |
| Repository, Python, with a clone of the product | 4,297 | 1 | 23 |
| TypeScript check, generated contracts and architecture | passed | | |

The skipped tests, by the reason that they give:

- 9: GEFI_TINY_MODELS and GEFI_LLAMA_SERVER are not set
- 8: GEFI_TINY_MODELS and GEFI_MLX_PYTHON are not set
- 3: the product oracle needs numpy; run with `uv run --with numpy`
- 1: could not import 'pypdf': No module named 'pypdf'
- 1: the checkout does not hold 61d787a315a1
- 1: random traces need capture.mts and a local PostgreSQL

This branch without the others, on the same day: the repository's Python 3,794 passed and 179 skipped, in four parts at `572e5d9`
and with most skips for a clone of the product; the connector's `npm run check` 1,627 passed and 3 skipped at `572e5d9`; its Python 115
passed at `af61972`. The wheel installed in an empty environment at `e3932a6`,
and `doctor` and `validate` ran there. The combined run took 9 minutes on this computer with four cores.

Hosted CI passed at `51cca83`, before the merge of `main`:
[both jobs](https://github.com/GenerativeFinance/model/actions/runs/52108457199). `connector` took 4 minutes 23 seconds and `check` 3 minutes
14 seconds, of 15 minutes each. Later runs are linked in the pull request.

## For a reviewer

Each needs a named person who wrote none of the code. Everything can be repeated offline.

| Issue | Read | At |
| --- | --- | --- |
| #59 Tool contract | [evidence/59.md](evidence/59.md). One finding: an altered page token is refused after a permitted read | This branch |
| #63 Policy and approvals | `notes/B/evidence/63.md` and its transcript | `main`, `a0b1133` |
| #64 Audit and redaction | `notes/B/evidence/64.md` | The same |
| #42 Scientific evaluation | [scientific-review.md](../../docs/reference/scientific-review.md): what the owner, the custodian and the reviewer each do | This branch |
| #129, #130, #131 | The tests named in the [handoff](handoff.md#issues-of-wave-6) | This branch |

## Open findings

| # | For | Finding |
| --- | --- | --- |
| 1 | E | Overlap of input and target under two dataset names (#133) |
| 2 | C | `tests/repo/test_answers.py:246` fails now and then, also in `main`. A citation carries the real time to the second, so two plans differ when the second changes. Hosted CI skips this test |
| 3 | Owner | Nothing protects `main`. The jobs `check` and `connector` are not required |
| 4 | Owner | S0, S1, S4 and S5 have no threshold, and the 90% of S3 is a proposal |

The faults that Session F's readers found in the branches were sent to their owners, who pushed repairs on the same day. The last ones are
Session A's: an altered page token now costs no read (#59), the canary's budget belongs to its authorization and survives a restart (#118),
and `engineering-general` can propose a patch.

The combined run also failed twice in A's test of two processes that share 500 requests. On a busy computer one of them waited over two
seconds for the file and stopped, so 491 requests went out. The limit was never passed. A repaired the test and still asserts 500.
After that, one isolation test failed, because the runner started that suite beside others that use containers. It has a turn of its own now.

Session B built the exclusive folders of #132 in 139. The rename on macOS is `not_run`.

Session B's agents read this branch too. What held is repaired, each point with a test:

- A release approval named the configurations and not the model's name, version, owner and purposes. It now covers all of them.
- In the GitHub forge a grant that ended during a commit still let the branch move, a patch could bring a workflow file, a draft could name
  a stranger's branch, and a comment could go to any issue. All four are refused.
- Anybody's review could ask for a revision and use up an attempt. Now only people count whom the grant names.

## Not run

| Check | Needs |
| --- | --- |
| Real Cloudflare reads, changes, rollback, billing | An account that an owner names |
| A real model that writes, reviews or chooses tools; MLX | An approved model and computer |
| The product's own GF-M38 through the walkthrough | An import closure that is complete, and a decision about its evidence |
| Real GitHub drafts by the controller | A test repository that an owner names |
| Protected engineering tasks, blind finance cases | A custodian who writes them |
| Real datasets, specialists, licences | Decisions of their owners |
| Independent review, tabletop with a second operator | A person who wrote none of it |

## Recommended order

1. The pull request of this branch (F). It has the owners of new schemas and the list of expected suites.
2. [139](https://github.com/GenerativeFinance/model/pull/139) (B), then C.
3. [128](https://github.com/GenerativeFinance/model/pull/128) (A).

After each merge, `main` runs both jobs again. After the last one, remove `optional_part_missing` from the Python suites in
[expected.json](../../evaluation/expected.json).

## Remaining engineering work

| Priority | Work | Issue |
| --- | --- | --- |
| 1 | Findings 1 and 2 above | #133 |
| 2 | A plugin that starts A's runtime behind the controller, once 128 is in `main`. Today a test joins them | #12, #39 |
| 3 | The product's readers for licences and appeals, and its Hono and Next.js consumers | #43 |
| 4 | Run the change reader and the review pipeline with an approved model on blind cases | #16 |
| 5 | HTTP transport for the MCP server, after its authentication was reviewed. It is specified only | #79 |

## Mistakes to know about

- Session F wrote PR 33, PR 111 and this branch. What it says about them is a check by the author.
- Session F first believed that plain input schemas repair Claude Code. Version 2.1.358 flattens them itself. The text is corrected.
- The simulator ignored a fault with an unknown name, so such a test would have passed without the fault. It refuses now. No kept test
  had such a name.
- The first list of expected skips would have failed this branch in CI, and its number for D's suite would have failed 109. Judging this
  branch alone with the CI command showed the one, and a run with 109 in place of 136 the other.
