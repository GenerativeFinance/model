# The 96 open issues

State on 2026-12-27: issues 1 to 26, 34 to 85, 116 to 127, 129 to 134 of `GenerativeFinance/model`, `main` at `862463b`, and the open
branches of wave 6. A number that is missing is a pull request.

**Recommendation: close none.** Every issue's definition of done wants a named independent reviewer and a decision. No merged
pull request has a review on GitHub, and no issue records one. All connector evidence is simulated.

## How to read this

| Column | Meaning |
| --- | --- |
| Tests | Folders below `tests/`. One capital letter is a folder below `connectors/cloudflare/tests/` |
| In `main` | Pull requests that brought the code into `main`. Their merge commits are at the end |
| Open | Pull request, or the letter of a session with a branch of wave 6. Revisions are at the end. Not merged and not accepted |
| 1, 2 | The issue's two acceptance criteria. **T**: tests for it pass with invented data. **P**: for a part. **–**: not done, or it needs people, hardware or access |
| Waits for | What code cannot give. Independent review is `not_run` in **every** row and is not repeated |

| Code | Waits for |
| --- | --- |
| O | A decision of the owner |
| L | Cases, labels or expected values by somebody who did not write the code |
| M | An approved model |
| H | Approved hardware or a virtual machine |
| C | An authorized Cloudflare account |
| D | Rights to real data or documents |
| S | A second person who tries it |

**T** is no acceptance: whoever wrote the code also wrote the tests. What is said about an open branch rests on
its commits, on a reading by AI agents of Session F and on a run of all of them together, see [report.md](report.md).

## Foundation and engineering model

Folders are below `src/gefi_model/` unless they start with another name.

| Issue | Code | Tests | In `main` | Open | 1 | 2 | Waits for | State, and the next step |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| #1 Epic | all | all |  | – | P | – | – | Every child is open. Next: a person accepts the first children below |
| #2 Workspace, contracts | `contracts/`, `ports.py`, `plugins/` | `tests/unit`, `tests/contract` | 27, 111 | – | T | T | O | Built. ADR 0004 is new. Next: a person accepts or rejects the four ADRs, and chooses a licence |
| #3 Compatibility manifest | `adapters/repo`, `docs/upstream.md` | `tests/repo` | 32, 113 | – | T | T | L | Built, and extended with Git history and package maps. Next: compare with a list of issues that somebody else made |
| #4 Source admission | `knowledge/`, `docs/data-policy.md` | `tests/knowledge`, `tests/drive` | 31, 110 | – | T | T | D | Built. 110 adds rights for each tenant and use. Next: one real rights decision |
| #5 Capability broker | `policy/`, `docs/threat-model.md` | `tests/security`, `tests/isolation` | 86, 114 | B | T | T | O | 114 adds signatures that a verifier cannot make. B compares the tables of the ledger with its audit chain. Next: the owner chooses where keys live |
| #6 Blinded benchmark | `eval/`, `src/gefi_model/evaluation` (109) | `tests/evaluation` in 109 | – | 109 | P | – | L M | 109 brings the harness into review. All 24 protected slots are empty. One reader found that a missing state counted as passed; reported. Next: the custodian writes the tasks |
| #7 Apple hardware | `profiles/` | `tests/inference` | 33 | – | P | P | H M | Built, nothing measured. Next: an owner approves one computer and one model |
| #8 Drive importer | `docs/drive-import.md` | `tests/knowledge`, `tests/drive` | 31, 110 | – | T | P | D O | Built. 110 refuses a live import until encryption is shown. Next: one approved folder, and the decision on `pypdf` |
| #9 Repository index | `adapters/repo` | `tests/repo` | 32, 113 | C | T | T | L | Built. C follows calls to the file that defines a function: 908 pointed to an index file before. Next: a frozen set that people labelled |
| #10 Local inference | `adapters/inference` | `tests/inference` | 33, 112 | – | T | – | M H | Built for llama.cpp and MLX, run with mocks and tiny scripted models. 112 adds clearances and restarts. Next: an approved model |
| #11 Cited answers | `retrieval/`, `planner/` | `tests/repo` | 32, 113 | C | T | P | L | Built, with cited research briefs. C adds bounded context for each specialist. Next: questions by somebody else |
| #12 Controller | `controller/` | `tests/integration` | 28, 111 | F | T | T | M H | F adds a GitHub forge for one granted test repository. It is switched off and has never met GitHub. Next: the owner names the repository |
| #13 Isolated builds | `runner/`, `policy/runner.md` | `tests/security`, `tests/isolation` | 87, 114 | B | P | P | H | Prototype with a shared kernel. B adds Rust and pytest runs and a simulated virtual-machine host. Next: an approved machine and image |
| #14 First repair | `pilots/`, `docs/repair-01.md` | `tests/integration` | 30, 111 | – | P | P | M L | Three rehearsals run up to the person's decision. The writer had seen the first repair's fix. Next: a new defect, an approved model |
| #15 CI diagnosis | `adapters/ci` | `tests/repo` | 32, 113 | C | T | T | D | Built on invented bundles. C no longer reads a log as passed when it states trouble. Next: one real CI artifact with permission |
| #16 TypeScript reviewer | `profiles/typescript`, `docs/typescript-specialist.md` | `tests/unit/test_typescript_*`, `cases/ts` | 29, 111 | F | – | T | L M | Text rules find 3 of 26 blind faults, the change reader 17 of 26 near the place. F adds a model pipeline with challenge and replay, run with scripted agents only. Next: an approved model on blind cases |
| #17 Runway, working capital | `cases/cash`, `evaluation/corporate` (109) | `tests/evaluation` in 109 | – | 109, D | P | P | L | 109 has 116 expected values and compares two exact methods. Next: somebody else derives them again |
| #18 Quant review | `cases/quant`, `evaluation/quant` (109) | `tests/evaluation` in 109 | – | 109, D | P | P | L D | The same with 31 seeded faults. Next: one real research model of GeFi |
| #19 Rust, federation | `profiles/protocols` | `tests/isolation`, `cases/federation` | 88, 114 | B | T | T | L | Built, with the review of federated studies. Next: cases by somebody else |
| #20 Jobs, supply chain | `profiles/operations` | `tests/isolation` | 89, 114 | – | T | T | L O | Built. Next: independent cases, and the product owner answers the finding about held funds |
| #21 Repair library | `experience/`, `docs/lesson-review.md` | `tests/experience` | 31, 110 | – | T | T | L | Built. 110 keeps rejected repairs out of training data. Next: admit one real lesson |
| #22 Routing, reranking | `routing/`, `eval/routes` | `tests/inference` | 33, 112 | – | T | – | L M | Built, every arm off. Next: independent labels, then a measurement on real tasks |
| #23 Regression causes | `diagnosis/` | `tests/repo` | 32, 113 | C | T | P | L | Built. C ranks causes by what the failing test loads. Next: causes labelled by somebody else, and the time to a diagnosis |
| #24 Operator report | `ops/`, `docs/runbook.md` | `tests/isolation` | 90, 114 | – | T | P | S | Built. The rehearsal now calls the limits through `ports.RunGate`. Next: a second operator reads one report |
| #25 Mac workers | `experiments/capacity` | `tests/inference` | 33, 112 | – | P | P | H | Simulated only. 112 keeps one tenant from holding a worker for ever. Next: measure load on an approved machine |
| #26 Adaptation gate | `adaptation/`, `docs/adaptation.md` | `tests/adaptation` | 31, 110 | E | T | T | O | The recorded decision is no-go, and E keeps refused reasoning out of training data. Next: the owner accepts it |

## Financial specialists

No specialist model exists, and nothing here shows financial knowledge.

| Issue | Code | Tests | In `main` | Open | 1 | 2 | Waits for | State, and the next step |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| #34 Epic | all | all | 110 | – | – | P | – | Every child is open. Next: one specialist with a clean identity |
| #35 Research IDs | `knowledge/catalogue.py` (110) | `tests/knowledge` in 110 | 110, 113 | C, E | P | – | D | E compiles a library from the registers, C holds another catalogue against the product. The identity of many proposals is still open. Next: an authorized register |
| #36 Data permissions | `knowledge/datasets.py` (110) | `tests/knowledge`, `tests/drive` | 31, 110 | E | P | P | D | E adds terms, history and quality counts for each data product. Next: one real data owner's decision |
| #37 Dated views | `knowledge/datasets.py`, `tabular.py` (110) | `tests/knowledge`, `tests/drive` | 110 | E | P | P | D | Dated views and vintages on synthetic tables, and in E a drill with known defects. Next: one licensed series |
| #38 Research brief | `retrieval/research.py` (113) | `tests/repo` | 113 | C | P | P | L D | Briefs with checked citations. C asks the owner of a source again at display. Next: a real admitted source and independent questions |
| #39 Tool proposals | `routing/finance.py` (112), `automation/finance` (E) | `tests/inference` | 112 | A | P | T | L M | Routes to one permitted operation, asks or abstains. A adds one runtime for all specialists. Next: independent questions |
| #40 Venture pilot | `evaluation/venture` (109) | `tests/evaluation` in 109 | – | 109, D | P | – | L | 109 composes GF-M31, GF-M32 and GF-M38 with an independent reference. Next: an independent expected outcome |
| #41 Forecasts | `evaluation/forecast` (109) | `tests/evaluation` in 109 | – | 109, D | P | – | L D | 109 has a forecast harness with baselines. Next: real history with rights, and intervals that allow for serial dependence |
| #42 S0 to S5 | `evaluation/scientific.py`, `decisions.py` (F) | `F/decisions_test.py` | 104, 111 | F | T | T | O L | Six stages, separate decisions and custody. F adds the owner's criteria, the custodian's book and a reviewer package, all empty. Next: the owner decides the numbers |
| #43 Marketplace | `evaluation/marketplace.py` (F) | `F/marketplace_test.py` | 111 | E, F | P | T | O L | E requires terms for each version. F asks for the rights again at every answer, so a withdrawal empties a kept list. The shelf is empty. Next: the product's readers and its Hono and Next.js consumers |
| #44 Federated experiments | `profiles/protocols/study.py` (114) | `tests/isolation`, `cases/federation` | 88, 114 | B | P | P | O D | Reviews consent, eligibility and aggregation, and always withholds. B adds policies of institutions and privacy across studies. Next: a real decision for one group |
| #45 Session integration | `controller/publication.py`, `pilots/rehearsal.py` | `tests/integration` | 28, 111 | F | T | P | M O | Three rehearsals, and in F four more with several roles. Every opinion in them is a mock. Next: as #12 |
| #46 Disabled release | `evaluation/specialist` (109), `evaluation/decisions.py` (F) | `tests/evaluation` in 109 | 94 | 109, D | P | – | S L | 109 rehearses a disabled release. Next: a specialist to release, and a second operator |
| #47 Portfolio comparison | `adaptation/portfolio.py` (110) | `tests/adaptation` | 31, 110, 112 | A, E | P | P | L M | A exports measurements and E reads them into the decision. Invented or uncosted evidence keeps the simplest route. Next: one real paired measurement |

## Cloudflare connector

| Issue | Code | Tests | In `main` | Open | 1 | 2 | Waits for | State, and the next step |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| #48 Epic, architecture | all | all | 91, 101, 112 | A, 115, F | T | P | C S | All five phases are `not_met`. F decides them in order. A lists what blocks a canary before any request. Next: an owner names an account for a read-only canary |
| #49 Epic, authorization | `identity/`, `policy/`, `audit/` | `B/` | 93, 105 | – | T | P | C | Built. Next: a security review by a person, see #63 |
| #50 Epic, inventory | `inventory/`, `*/read/` | `C/` | 95, 104 | – | T | P | C | Built. Next: the canary of #48 |
| #51 Epic, changes | `plans/`, `release/`, `changes/` | `D/` | 94, 104 | – | T | P | C | Built. Next: an approved lab |
| #52 Epic, posture | `posture/` | `B/` | 93, 105, 111 | B, F | T | P | L | `cf_assess` uses B's converter, the only one left. Next: independent labels |
| #53 Epic, monitoring | `metrics/`, `events/`, `cost/`, `incident/` | `E/` | 92, 104 | – | T | P | C D | Built. Next: real data and rates |
| #54 Epic, MCP | `mcp/`, `clients/` | `F/` | 96, 104, 111 | – | T | P | M | Real MCP clients connect; no model chose a call. Next: an approved model |
| #55 Epic, evaluation | `evaluation/`, `simulator/` | `F/` | 96, 104, 111 | – | P | P | L S | Built. Next: somebody else repeats the report |
| #56 Epic, documentation | `docs/` | `F/` | 96, 104, 111 | – | – | P | S | Built. Next: a new operator tries it |
| #57 Epic, supervised work | `automation/` | `E/` | 92, 104 | – | T | P | C S | Repairs stay disabled. Next: shadow windows by somebody else |
| #58 A01 | `architecture/` | `A/` | 91, 101, 112 | – | T | T | O | Built. Next: the owner accepts the comparison |
| #59 A02 | `contracts/` | `A/` | 91, 101, 112 | – | T | T | – | Built. Next: a person reviews the change contract. **Ready for that** |
| #60 A03 | `registry/` | `A/` | 91, 101, 112 | A | T | T | O | Built. Next: the owner confirms the permissions that Cloudflare does not name |
| #61 A04 | `transport/` | `A/` | 91, 101, 112 | – | T | T | C | The read-only transport is off. Next: one recorded answer |
| #62 B05 | `identity/` | `B/` | 93, 105, 114 | – | T | T | C | Built, with rotation. Keeps a credential when the provider answers in part. Next: a real vault |
| #63 B06 | `policy/` | `B/` | 93, 105, 114 | B | T | T | – | Built, and tried with 6,508 attacks without an unauthorized call. B adds the comparison of the ledger with its chain and a page for the reviewer. Next: a security review by a person. **Ready for that** |
| #64 B07 | `audit/` | `B/` | 93, 105, 114 | B | T | T | – | Built, with signed checkpoints. B adds signed archives and a page for the reviewer. Next: a security review by a person. **Ready for that**. A store outside the host |
| #65 C09 | `inventory/` | `C/` | 95, 104, 113 | C | T | T | C | Keeps history over a restart. C writes an archive anew without a revoked resource. Next: a real scan |
| #66 C10 | `workers/read/` | `C/` | 95, 104, 113 | – | T | T | C | Works through MCP for a host that approved each Worker, and names what serves now. Next: a real scan |
| #67 C11 | `storage/read/` | `C/` | 95, 104, 113 | – | T | T | C | The schema query is repaired. Next: a real scan |
| #68 C12 | `compute/read/` | `C/` | 95, 104, 113 | – | T | T | C | Built, with seven more views. Next: a real scan |
| #69 C13 | `edge/read/` | `C/` | 95, 104, 113 | – | T | T | C | Records what a skip leaves out. Next: a real scan |
| #70 B08 | `posture/` | `B/` | 93, 105, 114 | – | P | T | L | Built. Next: labels by somebody else |
| #71 D14 | `plans/` | `D/` | 94, 104 | 109 | T | T | C | 109 joins the evidence of plans. Next: real configuration |
| #72 D15 | `release/` | `D/` | 94, 104 | 109, D | T | T | C | Built, simulator only. Next: a lab |
| #73 D16 | `changes/state/` | `D/` | 94, 104 | 109 | T | T | C | 109 refuses to shorten a queue's retention without a plan. Next: a lab |
| #74 D17 | `changes/protected/` | `D/` | 94, 104 | 109 | T | T | C | Built. 109 also notices a `skip` that moves before a block. Next: a lab |
| #75 E18 | `metrics/` | `E/` | 92, 104, 110 | – | T | T | C | Built, with use against limits. Next: a comparison with real analytics |
| #76 E19 | `events/` | `E/` | 92, 104, 110 | – | T | T | D | Built. Next: real logs under a data owner's decision |
| #77 E20 | `cost/` | `E/` | 92, 104, 110 | – | T | T | D | Built. Shared cost is divided by measured use. Next: reviewed rates |
| #78 E21 | `incident/` | `E/` | 92, 104, 110 | E | T | T | L | Compares a deployment with other services, and says so when one was not measured. E adds two windows by the same author. Next: windows by somebody else |
| #79 F23 | `mcp/` | `F/` | 96, 104, 111 | F | T | T | C | F uses 17 of the 18 tools in one engineering workflow. `cf_cost` stays hidden, because no source of a bill is authorized. HTTP is specified only. Next: a session with an official remote client |
| #80 F24 | `clients/` | `F/` | 96, 104, 111 | F | P | T | M O | Python, Claude Code, Codex and the official SDK give the same answers with a fixed list of calls. MLX is `not_run`. Next: a model that chooses calls |
| #81 F25 | `simulator/` | `F/` | 96, 104, 111 | F | T | T | C | Built. Next: a comparison with Cloudflare |
| #82 F26 | `evaluation/` | `F/` | 96, 104, 111 | F | T | T | L O | CI has both jobs. F reports skips and fails for an empty suite. Next: the owner makes `check` and `connector` required; 100 private cases by somebody else |
| #83 F27 | `docs/reference/` | `F/` | 96, 104, 111 | – | P | T | S | Built and generated. Next: a new developer follows it |
| #84 E22 | `automation/` | `E/` | 92, 104, 110 | E | – | T | S L | E keeps cases, limits and halts over a restart. Next: windows by somebody else |
| #85 F28 | `docs/runbooks/` | `F/` | 96, 104, 111 | – | – | T | S | Built. Next: a second operator runs the drill, with real names and contacts |

## Integration queue of wave 6

Each names one session. None may close a parent. **Built** means that the owner's branch has code and tests for it, and that Session F ran them
in the combination. It does not mean that every box of the issue is met.

| Issue | Owner | State |
| --- | --- | --- |
| #116 One supervised specialist workflow | all | The [walkthrough](walkthrough.md) runs offline through all six steps, with every refusal that the issue names. It ends as `simulated`. The parent stays open until the children are merged and reviewed |
| #117 Routing results for the portfolio | A | Built |
| #118 Canary limits over a restart | A | Built in 128. The count belongs to the authorization, over all clients and after a restart |
| #119 Posture parity | B, C, F | Built. C and F removed their converters. F compared 146 edited scans before that |
| #120 Restartable authorization matrix | B | Built |
| #121 Compare two registers | C | Built |
| #122 Archive without a revoked resource | C | Built |
| #123 Claims in evidence packs | D | Built. F reads the report and keeps each undecided claim open |
| #124 Recovery after a restored backup | D | Built. An environment stays closed until the restored store fits what is seen now |
| #125 Measurements as portfolio candidates | E | Built. A test of A runs both ends |
| #126 Monitoring over a restart | E | Built |
| #127 Rights through views, offers and briefs | E, C | Built |
| #129 Warm listings and repeated receipts | F | Built. A first list takes about 160 ms, a kept one 0.01 ms, one after a change about 260 ms |
| #130 Phases in order | F | Built. 1,000 records take 39 ms |
| #131 What a green run shows | F | Built. The hosted runs are linked in the [report](report.md) once the pull request exists |
| #132 Exclusive folders for backup and restore | B | New on 27 December. Not started |
| #133 Input and target overlap | E | New on 27 December. Not started |
| #134 Gaps in forecast comparisons | D | Built |

## Ready for a person

These need the least. Each still needs a named person who did not write the code. Review them at `main` `862463b`. What the open branches add to them is listed in the [report](report.md#for-a-reviewer).

1. **#59, #63 and #64.** Both criteria have tests, and nothing outside the repository is missing. A security reviewer reads
   `contracts/`, `policy/` and `audit/`, runs the tests at one commit and writes down a decision.
2. **#58 and #60.** An owner accepts the comparison, and confirms or refuses the unnamed permissions.
3. **#2.** A person accepts or rejects the ADRs.
4. **#26.** An owner accepts the recorded no-go. The issue allows that result.
5. **#83, #56 and #85.** A second person follows the handbook and the [tabletop](../../docs/runbooks/README.md#drill).

## Commits

| Pull request | Merge commit | Pull request | Merge commit |
| --- | --- | --- | --- |
| 27 | `551639a` | 91 | `b9d3f93` |
| 28 | `da0dd3e` | 92 | `9a93781` |
| 29 | `5f36edf` | 93 | `f225df8` |
| 30 | `20653da` | 94 | `2bd04e4` |
| 31 | `43cb12c` | 95 | `bf814c8` |
| 32 | `4680997` | 96 | `a8df43c` |
| 33 | `df4e774` | 97, which brought 28 to 32 and 86 to 90 into `main` | `26e2416` |
| 86 | `4d7790f` | 100 | `d0944d3` |
| 87 | `63d10df` | 101 | `7c89d54` |
| 88 | `d4aa488` | 104, which contains the work of 99, 102 and 103 | `e1d5568` |
| 89 | `b0ecb3a` | 105 | `d1b0d12` |
| 90 | `15256d9` | 107 | `3a1b415` |
| 108 | `9eef941` | 110 | `b765360` |
| 111 | `2a6b377` | 112 | `1ecf7fc` |
| 113 | `d241485` | 114 | `862463b` |

| Open | Session | Revision that was read |
| --- | --- | --- |
| [128](https://github.com/GenerativeFinance/model/pull/128), `cf/w6-a-specialist-runtime` | A | `a69252c61542de811e39dc242806e9eca8e381ff` |
| [115](https://github.com/GenerativeFinance/model/pull/115), `cf/w5-a-intelligent-runtime` | A | `5c3b99b53b9e54cca641b54a8debc5aec60be77a` |
| no pull request yet, `cf/w6-b-trusted-execution` | B | `6429552102ff6ee871eb1791e0f851db894f47a1` |
| no pull request yet, `cf/w6-c-financial-knowledge-graph` | C | `4227a34a9ca69b60ed5aa81d7dda88ea4ccb1455` |
| [109](https://github.com/GenerativeFinance/model/pull/109), `cf/w5-d-release-and-quant` | D | `20b3e44b5295eb059dd10837ad0ba03af20f5afb` |
| [136](https://github.com/GenerativeFinance/model/pull/136), `cf/w6-d-evaluation-and-release` | D | `e05dd9cbfff3357b1365ccad2b5ff8d59a70cbb8` |
| [135](https://github.com/GenerativeFinance/model/pull/135), `cf/w6-e-specialist-library` | E | `0cf81d984e3eb643b56fe9f3f95cc47f478d28ad` |
