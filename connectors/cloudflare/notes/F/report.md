# Integration report, wave 6

State on 2026-12-27. **Everything is `integration: mock`. No Cloudflare account, token, model answer, Apple computer or real financial data
was used. Nothing is qualified, merged or deployed by this work, and [no issue can be closed](issues.md).**

## Summary

- `main` at `862463b` holds the work of wave 5 of all sessions except D. Its hosted CI is green.
- The open branches of all six sessions merge with `main` without a conflict. All their tests pass together.
- **One question goes through all six sessions**: catalogue, rights, routing, calculation, scientific status, marketplace. It ends as
  `simulated`, and every wrong input stops it before a model or an engine is asked. See the [walkthrough](walkthrough.md).
- **The controller takes patches from Session A's specialist runtime and context from Session C.** Both are checked again. It also
  reads D's receipts and study reports.
- **One converter for posture is left**, Session B's. F and C removed theirs.
- **Nine specialist agents** with four rehearsals, a pipeline that challenges and replays TypeScript findings, and a GitHub forge that is
  switched off. Only scripted agents have used them.
- **CI says what a green run did not show**: skipped tests with reasons, and a failure for an empty suite or a new skip.

## Revisions tested together

Base: `main` at `862463b16c0d1efc61406a0e97e96f60c8fbd441`. F is the commit that is named in the pull request's description.

| Session | Branch | Commit | Pull request |
| --- | --- | --- | --- |
| A | `cf/w6-a-specialist-runtime` | `238c06cf89931a888e481f54620e170f94d4186a` | [128](https://github.com/GenerativeFinance/model/pull/128) |
| A | `cf/w5-a-intelligent-runtime` | `5c3b99b53b9e54cca641b54a8debc5aec60be77a` | [115](https://github.com/GenerativeFinance/model/pull/115) |
| B | `cf/w6-b-trusted-execution` | `2f13199e807d5261c5294483e8099f4beed04523` | none yet |
| C | `cf/w6-c-financial-knowledge-graph` | `4227a34a9ca69b60ed5aa81d7dda88ea4ccb1455` | none yet |
| D | `cf/w6-d-evaluation-and-release` | `b4508d95353040bc59193daaeab9d52021103cbf` | [136](https://github.com/GenerativeFinance/model/pull/136) |
| E | `cf/w6-e-specialist-library` | `0cf81d984e3eb643b56fe9f3f95cc47f478d28ad` | [135](https://github.com/GenerativeFinance/model/pull/135) |
| F | `cf/w6-f-unified-platform` | `e97e5740e3003947b26031fd8badc37359500a2b` | this one |

AI agents of Session F read the branches before they ran. [pins.json](../../evaluation/pins.json) says how closely for each. That is no
independent review.

## Test matrix

To repeat it from `connectors/cloudflare`, with a complete clone of the product and the commit of this branch:

```bash
python3 evaluation/integrate.py --pins evaluation/pins.json --own FULL_COMMIT --tooling . --python ../../.venv/bin/python --gefi GEFI_CLONE --out composite.json
```

| Suite, all branches together | Passed | Failed | Skipped |
| --- | --- | --- | --- |
| Connector, the sessions' own tests | 1,492 | 0 | 0 |
| Connector, tests over session boundaries | 186 | 0 | 0 |
| Connector, Python | 114 | 0 | 0 |
| Repository, Python, with a clone of the product | 4,282 | 0 | 23 |
| TypeScript check, generated contracts and architecture | passed | | |

The skipped tests, by the reason that they give:

- 9: GEFI_TINY_MODELS and GEFI_LLAMA_SERVER are not set
- 8: GEFI_TINY_MODELS and GEFI_MLX_PYTHON are not set
- 3: the product oracle needs numpy; run with `uv run --with numpy`
- 1: could not import 'pypdf': No module named 'pypdf'
- 1: the checkout does not hold 61d787a315a1
- 1: random traces need capture.mts and a local PostgreSQL

This branch without the others, on the same day: the repository's Python 2,778 passed and 153 skipped (added up from parts; the parts
that the last commit does not touch ran at `0968153`), of these 129 for a clone of the
product; the connector's `npm run check` 1,532 passed and 3 skipped; its Python 114 passed. The wheel installs in an empty environment,
and `doctor` and `validate` run there. The combined run took 5 minutes on this computer with four cores. On GitHub each job has 15.

## For a reviewer

Each needs a named person who wrote none of the code. Everything can be repeated offline.

| Issue | Read | At |
| --- | --- | --- |
| #59 Tool contract | [evidence/59.md](evidence/59.md). One finding: an altered page token is refused after a permitted read | This branch |
| #63 Policy and approvals | `notes/B/evidence/63.md` and its transcript | `cf/w6-b-trusted-execution`, `2f13199` |
| #64 Audit and redaction | `notes/B/evidence/64.md` | The same |
| #42 Scientific evaluation | [scientific-review.md](../../docs/reference/scientific-review.md): what the owner, the custodian and the reviewer each do | This branch |
| #129, #130, #131 | The tests named in the [handoff](handoff.md#issues-of-wave-6) | This branch |

## Open findings

| # | For | Finding |
| --- | --- | --- |
| 1 | B | Exclusive folders for backup and restore (#132) |
| 2 | E | Overlap of input and target under two dataset names (#133) |
| 3 | Owner | Nothing protects `main`. The jobs `check` and `connector` are not required |
| 4 | Owner | S0, S1, S4 and S5 have no threshold, and the 90% of S3 is a proposal |

The faults that Session F's readers found in the branches were sent to their owners, who pushed repairs on the same day. The last ones are
Session A's: an altered page token now costs no read (#59), the canary's budget belongs to its authorization and survives a restart (#118),
and `engineering-general` can propose a patch.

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

1. [115](https://github.com/GenerativeFinance/model/pull/115) (A): two lines of documentation.
2. The pull request of this branch (F). It has the owners of the new schemas that B and E add, and the list of expected suites.
3. [109](https://github.com/GenerativeFinance/model/pull/109) (D), then [136](https://github.com/GenerativeFinance/model/pull/136), which contains it.
4. B, after a security review. C needs B's converter, which is in `main` already.
5. [135](https://github.com/GenerativeFinance/model/pull/135) (E), C and [128](https://github.com/GenerativeFinance/model/pull/128) (A), in any order.

After each merge, `main` runs both jobs again. After the last one, remove `optional_part_missing` and move the numbers of `when_present` in
[expected.json](../../evaluation/expected.json) to `least_passed`.

## Remaining engineering work

| Priority | Work | Issue |
| --- | --- | --- |
| 1 | The findings 1 and 2 above | #132, #133 |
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
