# The 118 open issues

State on 2026-12-27: issues 1 to 26, 34 to 85, 116 to 127, 129 to 134, 146, 150 to 153, 158, 161 to 164 and 166 to 177 of `GenerativeFinance/model`, `main` at
`4c9f476`, and the open branches of waves 6 and 7. A number that is missing is a pull request.

**Recommendation: close none.** Every issue's definition of done wants a named independent reviewer and a decision. No merged
pull request has a review on GitHub, and no issue records one. All connector evidence is simulated.

## How to read this

| Column | Meaning |
| --- | --- |
| Tests | Folders below `tests/`. One capital letter is a folder below `connectors/cloudflare/tests/` |
| In `main` | Pull requests that brought the code into `main`. Their merge commits are at the end |
| Open | Pull request, or the letter of a session whose branch of wave 7 had none. Revisions are at the end. Not merged and not accepted |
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
| #4 Source admission | `knowledge/`, `docs/data-policy.md` | `tests/knowledge`, `tests/drive` | 31, 110 | 145 | T | T | D | Built. 110 adds rights for each tenant and use. Next: one real rights decision |
| #5 Capability broker | `policy/`, `docs/threat-model.md` | `tests/security`, `tests/isolation` | 86, 114, 138 | 156 | T | T | O | Has signatures that a verifier cannot make. Compares the tables of the ledger with its audit chain. Next: the owner chooses where keys live |
| #6 Blinded benchmark | `eval/`, `src/gefi_model/evaluation` | `tests/evaluation` | 109, 136 | 157 | P | – | L M | The harness is in `main`. All 24 protected slots are empty. One reader found that a missing state counted as passed; reported. Next: the custodian writes the tasks |
| #7 Apple hardware | `profiles/` | `tests/inference` | 33 | – | P | P | H M | Built, nothing measured. Next: an owner approves one computer and one model |
| #8 Drive importer | `docs/drive-import.md` | `tests/knowledge`, `tests/drive` | 31, 110 | 145 | T | P | D O | Built. 110 refuses a live import until encryption is shown. Next: one approved folder, and the decision on `pypdf` |
| #9 Repository index | `adapters/repo` | `tests/repo` | 32, 113 | 160 | T | T | L | Built. C follows calls to the file that defines a function: 908 pointed to an index file before. Next: a frozen set that people labelled |
| #10 Local inference | `adapters/inference` | `tests/inference` | 33, 112 | 159 | T | – | M H | Built for llama.cpp and MLX, run with mocks and tiny scripted models. A checks the identity of the model again with every answer and stops a silent runtime. Next: an approved model |
| #11 Cited answers | `retrieval/`, `planner/` | `tests/repo` | 32, 113 | 160 | T | P | L | Built, with cited research briefs. C adds bounded context for each specialist. Next: questions by somebody else |
| #12 Controller | `controller/` | `tests/integration` | 28, 111 | 137, F | T | T | M H | The controller takes answers from A's specialist runtime through a plugin, and a stopped task goes on without asking twice. The GitHub forge is switched off and has never met GitHub. Next: the owner names the repository |
| #13 Isolated builds | `runner/`, `policy/runner.md` | `tests/security`, `tests/isolation` | 87, 114, 138 | – | P | P | H | Prototype with a shared kernel. Adds Rust and pytest runs and a simulated virtual-machine host. Next: an approved machine and image |
| #14 First repair | `pilots/`, `docs/repair-01.md` | `tests/integration` | 30, 111 | F | P | P | M L | Five kinds of faults are repaired in rehearsal, up to the person's decision. The writer had seen the first repair's fix. Next: a new defect, an approved model |
| #15 CI diagnosis | `adapters/ci` | `tests/repo` | 32, 113 | 160 | T | T | D | Built on invented bundles. C no longer reads a log as passed when it states trouble. Next: one real CI artifact with permission |
| #16 TypeScript reviewer | `profiles/typescript`, `docs/typescript-specialist.md` | `tests/unit/test_typescript_*`, `cases/ts` | 29, 111 | 137, F | – | T | L M | Text rules find 3 of 26 blind faults, the change reader 17 of 26 near the place. The model pipeline replays every claim and binds a review to its revision. Scripted agents only. Next: an approved model on blind cases |
| #17 Runway, working capital | `cases/cash`, `evaluation/corporate` | `tests/evaluation` | 109, 136 | 157 | P | P | L | Has 116 expected values and two exact methods. D adds a second derivation. Next: a person derives them again |
| #18 Quant review | `cases/quant`, `evaluation/quant` | `tests/evaluation` | 109, 136 | 157 | P | P | L D | The same with 31 seeded faults, and four more models of the product in D. Next: one real research model of GeFi |
| #19 Rust, federation | `profiles/protocols` | `tests/isolation`, `cases/federation` | 88, 114, 138 | – | T | T | L | Built, with the review of federated studies. Next: cases by somebody else |
| #20 Jobs, supply chain | `profiles/operations` | `tests/isolation` | 89, 114 | – | T | T | L O | Built. Next: independent cases, and the product owner answers the finding about held funds |
| #21 Repair library | `experience/`, `docs/lesson-review.md` | `tests/experience` | 31, 110 | – | T | T | L | Built. 110 keeps rejected repairs out of training data. Next: admit one real lesson |
| #22 Routing, reranking | `routing/`, `eval/routes` | `tests/inference` | 33, 112 | 159 | T | – | L M | Built, every arm off. Next: independent labels, then a measurement on real tasks |
| #23 Regression causes | `diagnosis/` | `tests/repo` | 32, 113 | 160 | T | P | L | Built. C ranks causes by what the failing test loads. Next: causes labelled by somebody else, and the time to a diagnosis |
| #24 Operator report | `ops/`, `docs/runbook.md` | `tests/isolation` | 90, 114 | – | T | P | S | Built. The rehearsal now calls the limits through `ports.RunGate`. Next: a second operator reads one report |
| #25 Mac workers | `experiments/capacity` | `tests/inference` | 33, 112 | – | P | P | H | Simulated only. 112 keeps one tenant from holding a worker for ever. Next: measure load on an approved machine |
| #26 Adaptation gate | `adaptation/`, `docs/adaptation.md` | `tests/adaptation` | 31, 110, 135 | 148 | T | T | O | The recorded decision is no-go. E refuses a trial that cannot be measured, paid for and undone. Next: the owner accepts it |

## Financial specialists

No specialist model exists, and nothing here shows financial knowledge.

| Issue | Code | Tests | In `main` | Open | 1 | 2 | Waits for | State, and the next step |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| #34 Epic | all | all | 110 | – | – | P | – | Every child is open. Next: one specialist with a clean identity |
| #35 Research IDs | `knowledge/catalogue.py` (110) | `tests/knowledge` in 110 | 110, 113, 135 | 160, 144, 145 | P | – | D | Compiles a library from the registers, C holds another catalogue against the product. The identity of many proposals is still open. Next: an authorized register |
| #36 Data permissions | `knowledge/datasets.py` (110) | `tests/knowledge`, `tests/drive` | 31, 110, 135 | 142, 144 | P | P | D | Has terms, history and quality counts. E holds a delivery that looks wrong beside its history. Next: one real data owner's decision |
| #37 Dated views | `knowledge/datasets.py`, `tabular.py` (110) | `tests/knowledge`, `tests/drive` | 110, 135 | 141, 142 | P | P | D | Dated views and vintages on synthetic tables. E compares input and target by their lineage. Next: one licensed series |
| #38 Research brief | `retrieval/research.py` (113) | `tests/repo` | 113 | 160, 144 | P | P | L D | Briefs with checked citations. C lets nothing of a withdrawn source through. Next: a real admitted source |
| #39 Tool proposals | `routing/finance.py` (112), `automation/finance` (E) | `tests/inference` | 112, 128 | 159, F | P | T | L M | Routes to one permitted operation, asks or abstains, and asks when the words disagree with the host. The controller reaches it through a plugin. Next: independent questions |
| #40 Venture pilot | `evaluation/venture` | `tests/evaluation` | 109, 136 | 157 | P | – | L | Composes GF-M31, GF-M32 and GF-M38. D compares each with two references by software. Next: an expected outcome by a person |
| #41 Forecasts | `evaluation/forecast` | `tests/evaluation` | 109, 136 | 143 | P | – | L D | Allows for serial dependence and measures how often a gain is wrong. A gain needs every registered quarter. Next: real history with rights |
| #42 S0 to S5 | `evaluation/scientific.py`, `decisions.py` (F) | `F/decisions_test.py` | 104, 111 | 137, F | T | T | O L | Six stages, separate decisions and custody. Contradicting cards are refused. The criteria and the custodian's book are empty. Next: the owner decides the numbers |
| #43 Marketplace | `evaluation/marketplace.py` (F) | `F/marketplace_test.py` | 111, 135 | 144, 137, F | P | T | O L | Documents for listing, run and appeal, and a harness that a consumer can run offline. The shelf is empty. Next: the product's Hono and Next.js consumers |
| #44 Federated experiments | `profiles/protocols/study.py` (114) | `tests/isolation`, `cases/federation` | 88, 114, 138 | 156 | P | P | O D | Reviews consent, eligibility and aggregation, and always withholds. Has policies of institutions and privacy across studies. Next: a real decision for one group |
| #45 Session integration | `controller/publication.py`, `pilots/rehearsal.py` | `tests/integration` | 28, 111 | 137, F | T | P | M O | Rehearsals with several roles. A handoff names its task, evidence and scope, and nobody approves their own work. Every opinion is a mock. Next: as #12 |
| #46 Disabled release | `evaluation/specialist`, `evaluation/decisions.py` (F) | `tests/evaluation` | 94, 109, 136 | 157, F | P | – | S L | One synthetic specialist goes from the question to its withdrawal and back, also after a stop at every write. Next: a specialist to release, and a second operator |
| #47 Portfolio comparison | `adaptation/portfolio.py` (110) | `tests/adaptation` | 31, 110, 112, 128, 135 | 159, 147, 148 | P | P | L M | A exports measurements and E reads them into the decision. Invented or uncosted evidence keeps the simplest route. Next: one real paired measurement |

## Cloudflare connector

| Issue | Code | Tests | In `main` | Open | 1 | 2 | Waits for | State, and the next step |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| #48 Epic, architecture | all | all | 91, 101, 112, 115, 128 | 137 | T | P | C S | All five phases are `not_met`. F decides them in order. A lists what blocks a canary before any request. Next: an owner names an account for a read-only canary |
| #49 Epic, authorization | `identity/`, `policy/`, `audit/` | `B/` | 93, 105 | – | T | P | C | Built. Next: a security review by a person, see #63 |
| #50 Epic, inventory | `inventory/`, `*/read/` | `C/` | 95, 104 | – | T | P | C | Built. Next: the canary of #48 |
| #51 Epic, changes | `plans/`, `release/`, `changes/` | `D/` | 94, 104 | – | T | P | C | Built. Next: an approved lab |
| #52 Epic, posture | `posture/` | `B/` | 93, 105, 111, 138 | 137 | T | P | L | `cf_assess` uses B's converter, the only one left. Next: independent labels |
| #53 Epic, monitoring | `metrics/`, `events/`, `cost/`, `incident/` | `E/` | 92, 104 | – | T | P | C D | Built. Next: real data and rates |
| #54 Epic, MCP | `mcp/`, `clients/` | `F/` | 96, 104, 111 | – | T | P | M | Real MCP clients connect; no model chose a call. Next: an approved model |
| #55 Epic, evaluation | `evaluation/`, `simulator/` | `F/` | 96, 104, 111 | – | P | P | L S | Built. Next: somebody else repeats the report |
| #56 Epic, documentation | `docs/` | `F/` | 96, 104, 111 | – | – | P | S | Built. Next: a new operator tries it |
| #57 Epic, supervised work | `automation/` | `E/` | 92, 104 | – | T | P | C S | Repairs stay disabled. Next: shadow windows by somebody else |
| #58 A01 | `architecture/` | `A/` | 91, 101, 112 | – | T | T | O | Built. Next: the owner accepts the comparison |
| #59 A02 | `contracts/` | `A/` | 91, 101, 112 | 159, 156 | T | T | – | Built. Next: a person reviews the change contract. **Ready for that** |
| #60 A03 | `registry/` | `A/` | 91, 101, 112, 128 | 159 | T | T | O | Built. Next: the owner confirms the permissions that Cloudflare does not name |
| #61 A04 | `transport/` | `A/` | 91, 101, 112 | 159 | T | T | C | The read-only transport is off. Next: one recorded answer |
| #62 B05 | `identity/` | `B/` | 93, 105, 114 | – | T | T | C | Built, with rotation. Keeps a credential when the provider answers in part. Next: a real vault |
| #63 B06 | `policy/` | `B/` | 93, 105, 114, 138 | 156 | T | T | – | Built, and tried with 6,508 attacks without an unauthorized call. Has the comparison of the ledger with its chain and a page for the reviewer. Next: a security review by a person. **Ready for that** |
| #64 B07 | `audit/` | `B/` | 93, 105, 114, 138 | 156 | T | T | – | Built, with signed checkpoints. Has signed archives and a page for the reviewer. Next: a security review by a person. **Ready for that**. A store outside the host |
| #65 C09 | `inventory/` | `C/` | 95, 104, 113 | 156, 160 | T | T | C | Keeps history over a restart. C writes an archive anew without a revoked resource. Next: a real scan |
| #66 C10 | `workers/read/` | `C/` | 95, 104, 113 | 160 | T | T | C | Works through MCP for a host that approved each Worker, and names what serves now. Next: a real scan |
| #67 C11 | `storage/read/` | `C/` | 95, 104, 113 | 160 | T | T | C | The schema query is repaired. Next: a real scan |
| #68 C12 | `compute/read/` | `C/` | 95, 104, 113 | 160 | T | T | C | Built, with seven more views. Next: a real scan |
| #69 C13 | `edge/read/` | `C/` | 95, 104, 113 | 160 | T | T | C | Records what a skip leaves out. Next: a real scan |
| #70 B08 | `posture/` | `B/` | 93, 105, 114 | 156 | P | T | L | Built. Next: labels by somebody else |
| #71 D14 | `plans/` | `D/` | 94, 104, 109, 136 | 149 | T | T | C | Joins the evidence of plans. Next: real configuration |
| #72 D15 | `release/` | `D/` | 94, 104, 109, 136 | 149 | T | T | C | Built, simulator only. Next: a lab |
| #73 D16 | `changes/state/` | `D/` | 94, 104, 109, 136 | 149 | T | T | C | Refuses to shorten a queue's retention without a plan. Next: a lab |
| #74 D17 | `changes/protected/` | `D/` | 94, 104, 109, 136 | 149 | T | T | C | Built. It also notices a `skip` that moves before a block. Next: a lab |
| #75 E18 | `metrics/` | `E/` | 92, 104, 110 | 154 | T | T | C | Built, with use against limits. Next: a comparison with real analytics |
| #76 E19 | `events/` | `E/` | 92, 104, 110 | 154 | T | T | D | Built. Next: real logs under a data owner's decision |
| #77 E20 | `cost/` | `E/` | 92, 104, 110 | 154 | T | T | D | Built. Shared cost is divided by measured use. Next: reviewed rates |
| #78 E21 | `incident/` | `E/` | 92, 104, 110, 135 | 154 | T | T | L | Compares a deployment with other services, and says so when one was not measured. Has two windows by the same author. Next: windows by somebody else |
| #79 F23 | `mcp/` | `F/` | 96, 104, 111 | 137, F | T | T | C | Permission-filtered discovery and execution, version-bound local HTTP and terminal disconnects. Remote transport remains unavailable. |
| #80 F24 | `clients/` | `F/` | 96, 104, 111 | 137, F | P | T | M O | Python, Claude Code, Codex and the SDK matched scripted calls. SDK loopback HTTP was tested on the reference server. Real MLX and model-selected calls need approved hardware and a model. |
| #81 F25 | `simulator/` | `F/` | 96, 104, 111 | 137 | T | T | C | Per-call fixture coverage covers 87 of 88 registered mappings and protocols. Billing success is unrepresented and needs approved entitlement. |
| #82 F26 | `evaluation/` | `F/` | 96, 104, 111 | 137, F | T | T | L O | The Python receipt requires a verified report. Independent labels, live evidence and a trusted evaluator output register are pending. |
| #83 F27 | `docs/reference/` | `F/` | 96, 104, 111 | F | P | T | S | Built and generated. Every example is run. Next: a new developer follows it |
| #84 E22 | `automation/` | `E/` | 92, 104, 110, 135 | 154 | – | T | S L | Keeps cases, limits and halts over a restart. Next: windows by somebody else |
| #85 F28 | `docs/runbooks/` | `F/` | 96, 104, 111 | – | – | T | S | Built. Next: a second operator runs the drill, with real names and contacts |

## Integration queue

Each names one session. None may close a parent. **Built** means that the owner's branch has code and tests for it, and that Session F ran them
in the combination. It does not mean that every box of the issue is met.

| Issue | Owner | State |
| --- | --- | --- |
| #116 One supervised specialist workflow | all | The [walkthrough](walkthrough.md) runs offline through all six steps and goes on to release, monitoring and withdrawal. It ends as `simulated`. The parent stays open until the children are merged and reviewed |
| #117 Routing results for the portfolio | A | Built |
| #118 Canary limits over a restart | A | Built and in `main`. The count belongs to the authorization, over all clients and after a restart |
| #119 Posture parity | B, C, F | Built. A fixture of B with 52 accounts compares the converters. It found a false alarm of F, which is repaired in 137 |
| #120 Restartable authorization matrix | B | Built |
| #121 Compare two registers | C | Built |
| #122 Archive without a revoked resource | C | Built |
| #123 Claims in evidence packs | D | Built. F reads the report and keeps each undecided claim open |
| #124 Recovery after a restored backup | D | Built. 149 also notices a lost line of the owner |
| #125 Measurements as portfolio candidates | E | Built. 147 imports the measurements of A, and refuses what is older or incomplete |
| #126 Monitoring over a restart | E | Built. 154 lets several processes share one memory |
| #127 Rights through views, offers and briefs | E, C | Built in 144, with the repair of [150](https://github.com/GenerativeFinance/model/issues/150) |
| #129 Warm listings and repeated receipts | F | Built. A first list takes about 160 ms, a kept one 0.01 ms, one after a change about 260 ms |
| #130 Phases in order | F | Trusted review digests and inherited expiry now hold later phases when the predecessor loses acceptance. Local synthetic timing and the independent review boundary are recorded in the [client qualification report](client-qualification.md). |
| #131 What a green run shows | F | Built. Hosted runs and their times are in the [report](report.md#test-matrix). The slowest job took under 5 of 15 minutes |
| #132 Exclusive folders for backup and restore | B | Built and in `main`. The rename on macOS is `not_run` |
| #133 Input and target overlap | E | Built in 141. F judges a rehearsed answer only by an outcome with approved lineage. |
| #134 Gaps in forecast comparisons | D | Built in 143, with the repair of [153](https://github.com/GenerativeFinance/model/issues/153) |
| #146 Two runs and one lock file | B | Repaired in 156, with a test |
| #150 Rights that outlive their end | E | Repaired in 148 with tests |
| #151 Smaller findings in E's wave 7 | E | Repaired in 148 with tests |
| #152 Withdrawn sources and stale inventory | C | Repaired in 160, and checked again by F |
| #153 Quarters dropped through the data | D | Repaired in 143, and checked again by F |
| #158 Output fields without a meaning | D | Open. The owner of the product states what six fields mean. One of them moves one minor unit between creditors |
| #161 Two tests of the shared canary limit fail now and then | A | Both are repaired in 159. The limit itself held in 66 repeats |
| #162 A list of file names cannot keep a patch from steering its own tests | F, B | Open. The known gaps are closed in 137. The runner still has to take its settings from the base commit |
| #163 Wave 8: one specialist through the installed controller | all | Open. The parent of 166 to 177 |
| #164 Optional context may take the room of the answer | A | Open. Draft [165](https://github.com/GenerativeFinance/model/pull/165) repairs it. Its author could not run the whole suite |
| #166, #167 Unsafe proposals on unclear questions; queue work that grows | A | Open, nothing started here |
| #168, #169 Receipts against the host's own observation; tests that share one supervisor | B | Open, nothing started here |
| #170, #171 The evidence chain of GF-M38; ranking before the cut | C | Open, nothing started here |
| #172, #173 Score the explanation apart; compare without contamination | D | Open, nothing started here |
| #174, #175 One package of knowledge for GF-M38; bounded search memory | E | Open, nothing started here |
| #176, #177 The specialist through the installed command; one readiness report | F | Open. First in the [next work](report.md#next-engineering-work) |

## Ready for a person

These need the least. Each still needs a named person who did not write the code. Review them at `main` `c89f4ff`. What the open branches add, and where to look first, is in [pull requests](pull-requests.md).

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
| 138 | `6c130a1` | 136 | `c89f4ff` |
| 135 | `ca250ce` | 115 | `a0b1133` |
| 139 | `46e0639` | 128 | `4c9f476` |

| Open | Session | Revision that was read |
| --- | --- | --- |
| [159](https://github.com/GenerativeFinance/model/pull/159), `cf/w7-a-qualification` | A | `9b359c7916732d6c8153f6c2d6442aad4d35421f` |
| [156](https://github.com/GenerativeFinance/model/pull/156), `claude/dreamy-turing-y2ohjj` | B | `8107dc43cc04f67bc1e2adbf3c12f939a14044b8` |
| [160](https://github.com/GenerativeFinance/model/pull/160), `cf/w7-c-product-intelligence` | C | `917e50ac22c08498a433e30e1ac2a83a63478572` |
| [143](https://github.com/GenerativeFinance/model/pull/143), `cf/w7-d-forecast-reliability` | D | `27df1a5886c97ea82fc3c3b4390144225afeb719` |
| [149](https://github.com/GenerativeFinance/model/pull/149), `cf/w7-d-release-reliability` | D | `9aa365441ca52739d773f2690ab98efbbbd38bc5` |
| [157](https://github.com/GenerativeFinance/model/pull/157), `cf/w7-d-evidence-and-dossier` | D | `854f4a01102e62d88172525cbeb1cb688af1bf2f` |
| [148](https://github.com/GenerativeFinance/model/pull/148), `cf/w7-e-bounded-trials` | E | `20d34de4a62a6a4bc35c1512dfb206e26d039cce` |
| [154](https://github.com/GenerativeFinance/model/pull/154), `cf/w7-e-durable-monitoring` | E | `0f41cfeee508b8c1cf96b8dacb05581a5b30372c` |

148 contains 141, 142, 144, 145 and 147, 157 contains 155, and 160 contains 140. The branches of Session F are in the [report](report.md).
