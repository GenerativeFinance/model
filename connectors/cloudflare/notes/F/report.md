# Integration report, wave 5

State on 2026-12-27. **Everything is `integration: mock`. No Cloudflare account, token, model, Apple computer or real
financial data was used. Nothing is qualified, merged or deployed by this work, and [no issue can be closed](issues.md).**

## Summary

- The newest commits of all six sessions merge with `main` without a conflict, and all but one of their tests pass together.
  The one failure is a generated page, `docs/reference/tools.md`: Session A's new views change two of its rows. With the page generated again, that test passes on the combined tree.
- **All 18 connector tools have real handlers.** `cf_assess` now judges the inventory that was scanned.
- **The controller can ask for cloud reads and plans, and only what an operator granted.** It has no way to apply a change. The
  connector's own policy decides again. See [ADR 0004](../../../../docs/adr/0004-infrastructure-capabilities.md).
- **Three supervised rehearsals** (dependency upgrade, documentation, bug repair) run on a local forge and stop at the
  person's decision. A crash or a repeated call makes no second branch, pull request or notification.
- **A patch can no longer change how it is tested.** Session 5 had reported this gap in the controller.
- **The marketplace** shows a specialist only if five separate decisions, the licence, the rights to data and the date all
  allow it. Its shelf is empty, because no specialist qualifies.
- **The TypeScript rules do not generalize**: 3 of 26 new blind defects found, with 6 false alarms.
- GitHub CI had not started on any wave 5 branch when this was written. Runs have been queued since 2026-12-26 23:40 UTC.

## Revisions tested together

Base: `main` at `3a1b4150090506d118f0789d69a2911cb4631b96`. The right column counts the session's own connector tests.

| Session | Branch | Commit | Pull request | Connector tests |
| --- | --- | --- | --- | --- |
| A runtime, core | `cf/w5-a-intelligent-runtime` | `7562b6bc2eb56a44429f6b806a6d8990c87babf8` | [112](https://github.com/GenerativeFinance/model/pull/112) | 495 passed |
| B security | `cf/w5-b-security-assurance` | `b31b316ff7cea0b820d3ce2162846e99cebd8831` | [114](https://github.com/GenerativeFinance/model/pull/114) | 171 passed |
| C repository, discovery | `cf/w5-c-knowledge-graph` | `435a38548f0ab3db6bdad662d8279782abc7fe91` | [113](https://github.com/GenerativeFinance/model/pull/113) | 235 passed |
| D releases, evaluation | `cf/w5-d-release-and-quant` | `b094b0416f2e06481e968c6babfe049f3188088b` | [109](https://github.com/GenerativeFinance/model/pull/109) | 156 passed |
| E finance, monitoring | `cf/w5-e-financial-intelligence` | `a167b6a01232c6b74865f170be464f142d9a4fc7` | [110](https://github.com/GenerativeFinance/model/pull/110) | 192 passed |
| F integration, controller | `cf/w5-f-engineering-integration` | `a5a294b44f750b33ebfc68dccf2ae55a73f2c5c4` | [111](https://github.com/GenerativeFinance/model/pull/111) | 43 passed, 1 failed |

Agents read the diffs before they ran. [pins.json](../../evaluation/pins.json) says how closely. That is no independent review.

## Test matrix

The raw result is [integration.json](integration.json). To repeat it from `connectors/cloudflare`, with a complete GeFi clone:

```bash
python3 evaluation/integrate.py --pins evaluation/pins.json --tooling . --python ../../.venv/bin/python --gefi GEFI_CLONE
```

| Suite | Passed | Failed | Skipped |
| --- | --- | --- | --- |
| Type check, generated contracts, generated architecture | all | 0 | 0 |
| Connector, TypeScript, of which 180 across sessions | 1,472 | 1 | 0 |
| Connector, Python: lint, format, types | all | 0 | 0 |
| Connector, Python tests | 72 | 0 | 0 |
| Repository: lint, format, types, schemas | all | 0 | 0 |
| Repository, Python tests | 2,916 | 0 | 22 |

| Skipped | Reason |
| --- | --- |
| 8 | GEFI_TINY_MODELS and GEFI_LLAMA_SERVER are not set |
| 7 | GEFI_TINY_MODELS and GEFI_MLX_PYTHON are not set |
| 1 | could not import 'pypdf': No module named 'pypdf' |
| 2 | no schema to select |
| 1 | random traces need capture.mts and a local PostgreSQL |
| 3 | the product oracle needs numpy; run with `uv run --with numpy` |

The tests of real runtimes need small scripted models and a llama.cpp server or MLX. Session A reports runs of them on Linux.
Session F did not repeat them.

**Wheel:** built from this branch, installed in a clean environment, `doctor` and `validate` pass. It showed that `rehearse`
crashed outside the repository; it now refuses with `not_found`. **Lock file:** `uv lock --check` passes.

## Clients

| Client | State |
| --- | --- |
| Python controller, local inference adapters, scripted agents | Tested. Every reply is written in advance, so this is simulated |
| Codex CLI 0.180.0 | Recorded in wave 2: it connects and calls tools. No model chose the calls. Not repeated |
| Claude Code 2.1.358 | Recorded in wave 2: it connects. Calls are `not_run`, because only a model makes them. Not repeated |
| Clients over HTTP | `not_run`. Only specified |

## Findings

Repaired in this wave after a report: seven points of E (`a167b6a`), two of C (`435a385`), and the queue examples of F.

| # | For | Open finding | Evidence |
| --- | --- | --- | --- |
| 1 | D | `evaluation/replay.py` does not see quoted paths in a patch, so a patch can change a runner file unnoticed | Reproduced |
| 2 | D | `evaluation/synthetic.py` counts a process that ends early with code 0 as passed | Reproduced |
| 3 | D | An assessment is not bound to its receipt, and the approver's name is compared with upper and lower case apart | Read |
| 4 | B | `posture/from-inventory.ts` does not read `effects`. A `skip` rule beside others gives a pass for `waf-log-only`, where C's and F's converters say not assessed | Compared on 10 worlds |
| 5 | B | An incomplete provider answer can erase a credential in `recheck`, and rotation breaks a running change | Read |
| 6 | B | The rule against lost settings also blocks some valid changes. The ledger's format changed without a version number | Reproduced; read |
| 7 | A | One tenant can keep others waiting in `placement.py`. A financial draft may say "minus" before a figure | Reproduced |
| 8 | A | `inventoryPart` takes the coverage of the last page only | Reproduced |
| 9 | A, E | Two deciders for issue 47 with different names: `routing/portfolio.py` and `adaptation/portfolio.py` | Read |
| 10 | B, C, F | Three converters from inventory to posture. B's should stay. F then deletes its own | Compared |
| 11 | Owner | Nothing protects `main`. The jobs `check` and `connector` are not required | GitHub |
| 12 | Owner | S0, S1, S4 and S5 have no threshold, and the 90% of S3 is a proposal | |

## Not run

| Check | Needs |
| --- | --- |
| Real Cloudflare reads, changes, rollback, billing | An account that an owner names |
| A real model, Apple hardware, a model that chooses tools | An approved model and computer |
| Real GitHub drafts by the controller | A test repository that an owner names |
| 24 protected engineering tasks, private tool cases | A custodian who writes them |
| Real datasets, specialists, licences | Decisions of their owners |
| Independent review, tabletop with a second operator | A person who wrote none of it |

## Recommended order

1. [108](https://github.com/GenerativeFinance/model/pull/108): one small repair.
2. [111](https://github.com/GenerativeFinance/model/pull/111) (F). It has the queue examples that 109 needs and the owners of new files that 110 and 114 need.
3. [109](https://github.com/GenerativeFinance/model/pull/109) (D), after findings 1 and 2. [110](https://github.com/GenerativeFinance/model/pull/110) (E).
4. [113](https://github.com/GenerativeFinance/model/pull/113) (C), then [114](https://github.com/GenerativeFinance/model/pull/114) (B), after findings 4 and 5 and a security review.
5. [112](https://github.com/GenerativeFinance/model/pull/112) (A), after findings 7 and 8, with `docs/reference/tools.md` generated again.

## Next engineering work

1. Repair findings 1, 2 and 5. They can produce a false pass or lose a credential.
2. One converter from inventory to posture, and one decider for issue 47.
3. A forge adapter for one authorized test repository, so that #12 and #14 leave the local folder.
4. A run of an approved small model through the controller and the connector's tools.
5. The product's readers for licences and appeals in front of `Marketplace`.

## Mistakes to know about

- Session F wrote PR 33 and PR 111. What it says about them is a check by the author.
- Two earlier runs of this matrix failed because of F's harness, not of the sessions. The table shows the last run.
