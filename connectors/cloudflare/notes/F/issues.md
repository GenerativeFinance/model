# The 78 open issues

State on 2026-12-25: issues 1 to 26 and 34 to 85 of `GenerativeFinance/model`.

**Recommendation: close none.** Each issue's definition of done wants a named independent reviewer and a decision. No
merged pull request has a review on GitHub, and no issue records one. Every connector issue also rests on simulated
evidence only.

## How to read this

Each issue has two acceptance criteria. The epics 48 to 57 have more boxes, for their child issues and exits.

| Sign | Meaning |
| --- | --- |
| **T** | Tests for this criterion exist and passed in the [combined tree](report.md), with invented or synthetic data |
| **P** | Tests exist for a part. The rest is in the last column |
| **–** | Not done, or it needs people, hardware, access or a decision |

A **T** is no acceptance: the author of the code wrote the tests as well. Session F read the criteria, the pull requests
and the tests' results. It did not judge each test for issues outside the connector. Independent review is `not_run`
in every row, and is not repeated there.

Folders in the first table are below `src/gefi_model/` unless they start with another name.

"Merged" names the pull request, and its merge commit is listed below the tables. Pull requests 28 to 33 and 86 to 90 were
merged into each other's branches first. [PR 97](https://github.com/GenerativeFinance/model/pull/97) (`26e2416`) then brought
them into `main`. **PR 33 is the exception: it is open, so nothing of issues 7, 10, 22 and 25 is in `main`.**

**Session 5's work was left behind.** Branch `claude/relaxed-edison-4cvwfi`, commit `9859e47`, holds the benchmark, the
runway and working capital cases and the quantitative checks for issues 6, 17 and 18. It has no pull request, and PR 97
did not include it. Git merges it into `main` without a conflict. Session F read its reports and did not run its code, so
its P marks repeat what [its report](https://github.com/GenerativeFinance/model/blob/9859e47/eval/QUALIFICATION.md) says.

## Foundation and engineering model

| Issue | Where | Merged | 1 | 2 | What is missing |
| --- | --- | --- | --- | --- | --- |
| #1 Epic | all | | P | – | Every child is open. No clean-room replay with a person's decision |
| #2 Workspace, contracts | `contracts/`, `ports.py`, `plugins/` | 27 | T | T | A person's decision on the three ADRs |
| #3 Compatibility manifest | `adapters/repo`, `docs/upstream.md` | 32 | T | T | Reconciliation with an independent list of issues |
| #4 Source admission | `knowledge/`, `docs/data-policy.md` | 31 | T | T | Real permission for each source. No real content is admitted |
| #5 Capability broker | `policy/`, `docs/threat-model.md` | 86 | T | T | Real signing keys: with HMAC, whoever verifies can also sign. An accepted CI24 standard |
| #6 Blinded benchmark | `eval/` on branch `claude/relaxed-edison-4cvwfi` | **no pull request** | P | – | The 24 protected tasks, which a person has to write. No model was evaluated |
| #7 Apple hardware | `profiles/` in PR 33 | open: 33 | P | P | Every measurement. No Apple computer and no candidate model was used |
| #8 Drive importer | `docs/drive-import.md` | 31 | T | P | A real import. Encryption of the store. A decision about the `pypdf` package |
| #9 Repository index | `adapters/repo` | 32 | T | T | A frozen set labelled by people |
| #10 Local inference | `adapters/inference` in PR 33 | open: 33 | T | – | An approved model on an approved computer. The issue says that mock output cannot close it |
| #11 Cited answers | `retrieval/`, `planner/` | 32 | T | P | Questions that somebody other than the author wrote and judged |
| #12 Controller | `controller/` | 28 | T | T | Real planner, executor and evaluator behind it |
| #13 Isolated builds | `runner/`, `policy/runner.md` | 87 | P | P | The virtual machine. The prototype shares the host's kernel and cannot certify the boundary |
| #14 First repair | `pilots/`, `docs/repair-01.md` | 30 | P | P | A model that wrote the patch, a fix its author had not seen, an independent replay, a person's decision |
| #15 CI diagnosis | `adapters/ci` | 32 | T | T | A real CI artifact. All bundles are invented |
| #16 TypeScript reviewer | `profiles/typescript`, `docs/typescript-specialist.md` | 29 | – | T | It found 8 of 26 and 2 of 13 blind cases. The first criterion wants all |
| #17 Runway, working capital | `cases/cash` on the same branch | **no pull request** | P | P | Merge. Expected values that somebody else derived |
| #18 Quant review | `cases/quant` on the same branch | **no pull request** | P | P | Merge. A real GeFi research model. Controls by somebody else |
| #19 Rust, federation | `profiles/protocols` | 88 | T | T | Cases by somebody other than the author of the rules |
| #20 Jobs, supply chain | `profiles/operations` | 89 | T | T | Independent cases. A finding about held funds waits for the product's owner |
| #21 Repair library | `experience/`, `docs/lesson-review.md` | 31 | T | T | One real admitted lesson |
| #22 Routing, reranking | `routing/`, `eval/routes` in PR 33 | open: 33 | T | – | Independent labels and any improvement measured on real tasks. All arms stay off |
| #23 Regression causes | `diagnosis/` | 32 | T | P | Causes labelled by somebody else. Time to a diagnosis |
| #24 Operator report | `ops/`, `docs/runbook.md` | 90 | T | P | A second operator. The controller does not call the limits yet |
| #25 Mac workers | `experiments/capacity` in PR 33 | open: 33 | P | P | Measured load. The simulated answer is to keep one computer |
| #26 Adaptation gate | `adaptation/`, `docs/adaptation.md` | 31 | T | T | The recorded decision is no-go. An owner has to accept that decision |

## Financial specialists

No specialist model exists, and nothing here shows financial knowledge.

| Issue | Where | Merged | 1 | 2 | What is missing |
| --- | --- | --- | --- | --- | --- |
| #34 Epic | all | | – | P | Every child is open |
| #35 Research IDs | `notes/C/gefi-estate.md` of the connector | none | – | – | The 168 proposals and 140 extensions are private and were not read. All 92 known profiles are blocked by missing records |
| #36 Data permissions | `knowledge/`; bridge in `inventory/` (C) | 31 in part | P | P | Wiring into a running store, and data owners' decisions |
| #37 Dated views | `inventory/history.ts` (C) in part | none | – | – | Input and target dates of financial data. C's history covers cloud resources only |
| #38 Research brief | `retrieval/` in part | none | – | – | Financial research, locators and a brief |
| #39 Tool proposals | `automation/finance/routing.ts` (E) | none | P | T | GF-M76 itself, and independent questions. The routing uses word rules |
| #40 Venture pilot | `automation/finance/jobs.ts` (E) | none | – | – | The three models' real components and an independent expected outcome |
| #41 Forecasts | `automation/finance/jobs.ts` (E) | none | – | – | A model, baselines, error and coverage figures |
| #42 S0 to S5 | `evaluation/scientific.py`, `decisions.py` (F) | none | T | T | Thresholds for S0, S1, S4 and S5. An owner's approval of the 90% for S3. Independent holdouts and a reviewer. Its three sources in Drive could not be read |
| #43 Marketplace | none found | none | – | – | Everything |
| #44 Federated experiments | protocol review in part | 88 in part | – | – | Consent records and a decision for each group of participants |
| #45 Session integration | `controller/` in part | 28 in part | P | – | Preparing changes on GitHub, and the three trial runs |
| #46 Disabled release | connector's release engine and `evaluation/decisions.py` in part | 94 in part | P | – | A specialist to release, and a second operator |
| #47 Portfolio comparison | `adaptation/` in part | 31 in part | P | P | Specialists to compare |

## Cloudflare connector

"Open" names branches of wave 4: A is [PR 101](https://github.com/GenerativeFinance/model/pull/101), D is
[PR 99](https://github.com/GenerativeFinance/model/pull/99) and [PR 103](https://github.com/GenerativeFinance/model/pull/103), E is
[PR 102](https://github.com/GenerativeFinance/model/pull/102) and CI is [PR 100](https://github.com/GenerativeFinance/model/pull/100).
B, C and F have no pull request yet at the time of writing, or a newer one than this file.

| Issue | Folder | Merged | Open | 1 | 2 | What is missing |
| --- | --- | --- | --- | --- | --- | --- |
| #48 Epic, architecture | all | 91 | A, CI | T | P | All five gates are `not_met`. All children are open |
| #49 Epic, authorization | `identity/`, `policy/`, `audit/` | 93 | B | T | P | An independent security review, a real vault and real token permissions |
| #50 Epic, inventory | `inventory/`, `*/read/` | 95 | C | T | P | A read-only canary in a real account |
| #51 Epic, changes | `plans/`, `release/`, `changes/` | 94 | B, D | T | P | An approved lab |
| #52 Epic, posture | `posture/` | 93 | B | T | P | Independent labels. Input for `cf_assess` |
| #53 Epic, monitoring | `metrics/`, `events/`, `cost/`, `incident/` | 92 | E | T | P | Real data and rates |
| #54 Epic, MCP | `mcp/`, `clients/` | 96 | F | T | P | Two clients that choose their calls through a real model |
| #55 Epic, evaluation | `evaluation/`, `simulator/` | 96 | F | P | P | Reports reproduced by somebody else. A success, denial and failure case for every operation through the whole connector |
| #56 Epic, documentation | `docs/` | 96 | F | – | P | A fresh operator has not tried it |
| #57 Epic, supervised work | `automation/` | 92 | D, E | T | P | Shadow windows by somebody else |
| #58 A01 | `architecture/` | 91 | A | T | T | An owner's decision on the comparison |
| #59 A02 | `contracts/` | 91 | A | T | T | A review of the change contract |
| #60 A03 | `registry/` | 91 | A | T | T | Permissions that Cloudflare's schema does not name. A person has to confirm them |
| #61 A04 | `transport/` | 91 | A | T | T | A recorded real answer. The read-only transport is off and was tried against invented servers only |
| #62 B05 | `identity/` | 93 | B | T | T | A real vault, and real token lifecycle |
| #63 B06 | `policy/` | 93 | B | T | T | Independent security review |
| #64 B07 | `audit/` | 93 | B | T | T | An audit store outside the host |
| #65 C09 | `inventory/` | 95 | C | T | T | A real scan |
| #66 C10 | `workers/read/` | 95 | C | T | T | Whether a script download is the active version. Unverified |
| #67 C11 | `storage/read/` | 95 | C | T | T | A real scan |
| #68 C12 | `compute/read/` | 95 | C | T | T | Views for ten kinds of resource in A's contract |
| #69 C13 | `edge/read/` | 95 | C | T | T | The order of firewall phases. Unverified |
| #70 B08 | `posture/` | 93 | B | P | T | Precision and recall on cases that the author did not label |
| #71 D14 | `plans/` | 94 | D | T | T | Real configuration: the product still has placeholders for database names |
| #72 D15 | `release/` | 94 | B, D | T | T | The drill counts are met in the simulator only. The gate wants a lab |
| #73 D16 | `changes/state/` | 94 | D | T | T | Migrations and new resources are refused by `cf_apply` on purpose |
| #74 D17 | `changes/protected/` | 94 | D | T | T | A lab. Secrets and security rules stay refused |
| #75 E18 | `metrics/` | 92 | E | T | T | A comparison with real analytics |
| #76 E19 | `events/` | 92 | E | T | T | Real logs under a data owner's decision |
| #77 E20 | `cost/` | 92 | E | T | T | Reviewed rates. `cf_cost` refuses without them |
| #78 E21 | `incident/` | 92 | E | T | T | An independent decision, and a writer for issues. None is included |
| #79 F23 | `mcp/` | 96 | F | T | T | A recorded session of an official remote client. HTTP is specified only |
| #80 F24 | `clients/` | 96 | F | P | T | Claude Code and a local model choosing calls. An owner's mapping for the controller |
| #81 F25 | `simulator/` | 96 | F | T | T | A comparison of the simulator with Cloudflare |
| #82 F26 | `evaluation/` | 96 | F, CI | T | T | Private cases for the choice of tools and for reading configuration, 100 each, held by somebody else |
| #83 F27 | `docs/reference/` | 96 | F | P | T | A new developer. Good calls for four tools that need parts of a host. An owner for the period of deprecation |
| #84 E22 | `automation/` | 92 | E | – | T | Phase 5 needs independent review and windows. One author wrote worlds, labels and rules |
| #85 F28 | `docs/runbooks/` | 96 | F | – | T | The second operator. Real names, regions and contacts |

## Merge commits

| Pull request | Commit | Pull request | Commit |
| --- | --- | --- | --- |
| 27 | `551639a` | 90 | `15256d9` |
| 28 | `da0dd3e` | 91 | `b9d3f93` |
| 29 | `5f36edf` | 92 | `9a93781` |
| 30 | `20653da` | 93 | `f225df8` |
| 31 | `43cb12c` | 94 | `2bd04e4` |
| 32 | `4680997` | 95 | `bf814c8` |
| 86 | `4d7790f` | 96 | `a8df43c` |
| 87 | `63d10df` | 97 | `26e2416` |
| 88 | `d4aa488` | | |
| 89 | `b0ecb3a` | | |

## What would let the first issues close

These need the least, in this order. Each still needs a named person who did not write the code.

1. **#59, #63 and #64.** Both criteria have tests, and nothing outside the repository is missing. A security reviewer reads
   `contracts/`, `policy/` and `audit/`, runs the tests at one commit and writes down a decision.
2. **#58 and #60.** An owner accepts the comparison, and confirms or refuses the unnamed permissions.
3. **#2.** A person accepts or rejects the three ADRs.
4. **#26.** An owner accepts the recorded no-go. The issue allows that result.
5. **#83, #56 and #85.** A second person follows the handbook and the [tabletop](../../docs/runbooks/README.md#drill).
