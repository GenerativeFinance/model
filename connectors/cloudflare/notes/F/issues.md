# The 78 open issues

State on 2026-12-27: issues 1 to 26 and 34 to 85 of `GenerativeFinance/model`, `main` at `3a1b415`, and the drafts of wave 5.

**Recommendation: close none.** Every issue's definition of done wants a named independent reviewer and a decision. No merged
pull request has a review on GitHub, and no issue records one. All connector evidence is simulated.

## How to read this

| Column | Meaning |
| --- | --- |
| Tests | Folders below `tests/`. One capital letter is a folder below `connectors/cloudflare/tests/` |
| In `main` | Pull requests that brought the code into `main`. Their merge commits are at the end |
| Wave 5 | Open draft at the revision named at the end. Not merged and not accepted |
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

**T** is no acceptance: whoever wrote the code also wrote the tests. Wave 5 marks rest on Session F's reading of the drafts and a run
of all of them together, see [report.md](report.md). "Reported" means that Session F told the owner of the code about a defect.

## Foundation and engineering model

Folders are below `src/gefi_model/` unless they start with another name.

| Issue | Code | Tests | In `main` | Wave 5 | 1 | 2 | Waits for | State, and the next step |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| #1 Epic | all | all |  | – | P | – | – | Every child is open. Next: a person accepts the first children below |
| #2 Workspace, contracts | `contracts/`, `ports.py`, `plugins/` | `tests/unit`, `tests/contract` | 27 | 111 | T | T | O | Built. ADR 0004 is new. Next: a person accepts or rejects the four ADRs, and chooses a licence |
| #3 Compatibility manifest | `adapters/repo`, `docs/upstream.md` | `tests/repo` | 32 | 113 | T | T | L | Built, and extended with Git history and package maps. Next: compare with a list of issues that somebody else made |
| #4 Source admission | `knowledge/`, `docs/data-policy.md` | `tests/knowledge`, `tests/drive` | 31 | 110 | T | T | D | Built. 110 adds rights for each tenant and use. Next: one real rights decision |
| #5 Capability broker | `policy/`, `docs/threat-model.md` | `tests/security`, `tests/isolation` | 86 | – | T | T | O | Built. 114 adds signatures that a verifier cannot make. Next: the owner chooses where keys live |
| #6 Blinded benchmark | `eval/`, `src/gefi_model/evaluation` (109) | `tests/evaluation` in 109 | – | 109 | P | – | L M | 109 brings the harness into review, and repairs the two ways to a false pass that were found. All 24 protected slots are empty. Next: the custodian writes the tasks |
| #7 Apple hardware | `profiles/` | `tests/inference` | 33 | – | P | P | H M | Built, nothing measured. Next: an owner approves one computer and one model |
| #8 Drive importer | `docs/drive-import.md` | `tests/knowledge`, `tests/drive` | 31 | 110 | T | P | D O | Built. 110 refuses a live import until encryption is shown. Next: one approved folder, and the decision on `pypdf` |
| #9 Repository index | `adapters/repo` | `tests/repo` | 32 | 113 | T | T | L | Built. Next: a frozen set that people labelled |
| #10 Local inference | `adapters/inference` | `tests/inference` | 33 | 112 | T | – | M H | Built for llama.cpp and MLX, run with mocks and tiny scripted models. 112 adds clearances and restarts. Next: an approved model |
| #11 Cited answers | `retrieval/`, `planner/` | `tests/repo` | 32 | 113 | T | P | L | Built. 113 adds cited research briefs. Next: questions by somebody else |
| #12 Controller | `controller/` | `tests/integration` | 28 | 111 | T | T | M H | Real planner, model writer and limits now fit behind the controller, and drafts work on a local forge. Next: an adapter for one authorized test repository, which the owner must name |
| #13 Isolated builds | `runner/`, `policy/runner.md` | `tests/security`, `tests/isolation` | 87 | 114 | P | P | H | Prototype with a shared kernel. 114 adds Node tests and the interface of a virtual machine. Next: an approved machine and image |
| #14 First repair | `pilots/`, `docs/repair-01.md` | `tests/integration` | 30 | 111 | P | P | M L | Three rehearsals run up to the person's decision. The writer had seen the first repair's fix. Next: a new defect, an approved model |
| #15 CI diagnosis | `adapters/ci` | `tests/repo` | 32 | 113 | T | T | D | Built on invented bundles. Next: one real CI artifact with permission |
| #16 TypeScript reviewer | `profiles/typescript`, `docs/typescript-specialist.md` | `tests/unit/test_typescript_*`, `cases/ts` | 29 | 111 | – | T | L M | New blind score: rules 3 of 26, change reader 17 of 26 near the place. Not good enough. Next: no more text rules; try a model with these as hints |
| #17 Runway, working capital | `cases/cash`, `evaluation/corporate` (109) | `tests/evaluation` in 109 | – | 109 | P | P | L | 109 brings 116 expected values into review. Next: somebody else derives them again |
| #18 Quant review | `cases/quant`, `evaluation/quant` (109) | `tests/evaluation` in 109 | – | 109 | P | P | L D | The same with 31 seeded faults. Next: one real research model of GeFi |
| #19 Rust, federation | `profiles/protocols` | `tests/isolation`, `cases/federation` | 88 | 114 | T | T | L | Built. 114 adds the review of federated studies. Next: cases by somebody else |
| #20 Jobs, supply chain | `profiles/operations` | `tests/isolation` | 89 | 114 | T | T | L O | Built. Next: independent cases, and the product owner answers the finding about held funds |
| #21 Repair library | `experience/`, `docs/lesson-review.md` | `tests/experience` | 31 | 110 | T | T | L | Built. 110 keeps rejected repairs out of training data. Next: admit one real lesson |
| #22 Routing, reranking | `routing/`, `eval/routes` | `tests/inference` | 33 | 112 | T | – | L M | Built, every arm off. Next: independent labels, then a measurement on real tasks |
| #23 Regression causes | `diagnosis/` | `tests/repo` | 32 | 113 | T | P | L | Built. Next: causes labelled by somebody else, and the time to a diagnosis |
| #24 Operator report | `ops/`, `docs/runbook.md` | `tests/isolation` | 90 | 114 | T | P | S | Built. The rehearsal now calls the limits through `ports.RunGate`. Next: a second operator reads one report |
| #25 Mac workers | `experiments/capacity` | `tests/inference` | 33 | 112 | P | P | H | Simulated only. 112 keeps one tenant from holding a worker for ever. Next: measure load on an approved machine |
| #26 Adaptation gate | `adaptation/`, `docs/adaptation.md` | `tests/adaptation` | 31 | 110 | T | T | O | The recorded decision is no-go. Next: the owner accepts it |

## Financial specialists

No specialist model exists, and nothing here shows financial knowledge.

| Issue | Code | Tests | In `main` | Wave 5 | 1 | 2 | Waits for | State, and the next step |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| #34 Epic | all | all |  | 110 | – | P | – | Every child is open. Next: one specialist with a clean identity |
| #35 Research IDs | `knowledge/catalogue.py` (110) | `tests/knowledge` in 110 | – | 110, 113 | P | – | D | 110 compares registers. 92 originals agree in four lists of the product; 168 proposals and 140 extensions have no list that was available. Next: an authorized register |
| #36 Data permissions | `knowledge/datasets.py` (110) | `tests/knowledge`, `tests/drive` | 31 | 110 | P | P | D | 110 admits data for each tenant, purpose and use. Next: one real data owner's decision |
| #37 Dated views | `knowledge/datasets.py`, `tabular.py` (110) | `tests/knowledge`, `tests/drive` | – | 110 | P | P | D | 110 has dated views and vintages on synthetic tables. Next: one licensed series |
| #38 Research brief | `retrieval/research.py` (113) | `tests/repo` | – | 113 | P | P | L D | 113 has briefs with checked citations. Next: a real admitted source and independent questions |
| #39 Tool proposals | `routing/finance.py` (112), `automation/finance` (E) | `tests/inference` | – | 112 | P | T | L M | 112 routes to one permitted operation, asks or abstains, and refuses words that turn a figure round. Next: independent questions |
| #40 Venture pilot | `evaluation/venture` (109) | `tests/evaluation` in 109 | – | 109 | P | – | L | 109 has the rehearsal of a venture case. Next: an independent expected outcome |
| #41 Forecasts | `evaluation/forecast` (109) | `tests/evaluation` in 109 | – | 109 | P | – | L D | 109 has a forecast harness with baselines. Next: real history with rights, and intervals that allow for serial dependence |
| #42 S0 to S5 | `evaluation/scientific.py`, `decisions.py` (F) | `F/decisions_test.py` | 104 | 111 | T | T | O L | Six stages, separate decisions, custody, replay and stability. S3's 90% is a proposal; S0, S1, S4 and S5 have no number. Next: the owner decides the numbers, a custodian is named |
| #43 Marketplace | `evaluation/marketplace.py` (F) | `F/marketplace_test.py` | – | 111 | P | T | O L | New read model `evaluation/marketplace.py`, tested with the real catalogue of 110. The shelf is empty. Next: the product's readers for licences and appeals, and the Hono and Next.js consumers |
| #44 Federated experiments | `profiles/protocols/study.py` (114) | `tests/isolation`, `cases/federation` | 88 | 114 | P | P | O D | 114 reviews consent, eligibility and aggregation records and always withholds. Next: a real decision for one group |
| #45 Session integration | `controller/publication.py`, `pilots/rehearsal.py` | `tests/integration` | 28 | 111 | T | P | M O | Three supervised rehearsals, recovery and duplicate protection. Next: as #12 |
| #46 Disabled release | `evaluation/specialist` (109), `evaluation/decisions.py` (F) | `tests/evaluation` in 109 | 94 | 109 | P | – | S L | 109 rehearses a disabled release. Next: a specialist to release, and a second operator |
| #47 Portfolio comparison | `adaptation/portfolio.py` (110) | `tests/adaptation` | 31 | 110, 112 | P | P | L M | 110 decides for each domain and keeps the simplest; 112 measures, with the same names. No converter between them yet. Next: the converter, then one real paired measurement |

## Cloudflare connector

| Issue | Code | Tests | In `main` | Wave 5 | 1 | 2 | Waits for | State, and the next step |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| #48 Epic, architecture | all | all | 91, 101 | 112 | T | P | C S | All five gates are `not_met`. Next: an owner names an account for a read-only canary |
| #49 Epic, authorization | `identity/`, `policy/`, `audit/` | `B/` | 93, 105 | – | T | P | C | Built. Next: a security review by a person, see #63 |
| #50 Epic, inventory | `inventory/`, `*/read/` | `C/` | 95, 104 | – | T | P | C | Built. Next: the canary of #48 |
| #51 Epic, changes | `plans/`, `release/`, `changes/` | `D/` | 94, 104 | – | T | P | C | Built. Next: an approved lab |
| #52 Epic, posture | `posture/` | `B/` | 93, 105 | 111 | T | P | L | `cf_assess` now judges the scanned inventory. B's converter reads every field that F's does. Next: F calls it after 114 is merged, then independent labels |
| #53 Epic, monitoring | `metrics/`, `events/`, `cost/`, `incident/` | `E/` | 92, 104 | – | T | P | C D | Built. Next: real data and rates |
| #54 Epic, MCP | `mcp/`, `clients/` | `F/` | 96, 104 | 111 | T | P | M | Real MCP clients connect; no model chose a call. Next: an approved model |
| #55 Epic, evaluation | `evaluation/`, `simulator/` | `F/` | 96, 104 | 111 | P | P | L S | Built. Next: somebody else repeats the report |
| #56 Epic, documentation | `docs/` | `F/` | 96, 104 | 111 | – | P | S | Built. Next: a new operator tries it |
| #57 Epic, supervised work | `automation/` | `E/` | 92, 104 | – | T | P | C S | Repairs stay disabled. Next: shadow windows by somebody else |
| #58 A01 | `architecture/` | `A/` | 91, 101 | 112 | T | T | O | Built. Next: the owner accepts the comparison |
| #59 A02 | `contracts/` | `A/` | 91, 101 | 112 | T | T | – | Built. Next: a person reviews the change contract. **Ready for that** |
| #60 A03 | `registry/` | `A/` | 91, 101 | 112 | T | T | O | Built. Next: the owner confirms the permissions that Cloudflare does not name |
| #61 A04 | `transport/` | `A/` | 91, 101 | 112 | T | T | C | The read-only transport is off. Next: one recorded answer |
| #62 B05 | `identity/` | `B/` | 93, 105 | 114 | T | T | C | 114 adds rotation, and keeps a credential when the provider answers in part. Next: a real vault |
| #63 B06 | `policy/` | `B/` | 93, 105 | 114 | T | T | – | Built. 114 refuses settings that could be lost, which also means that some settings cannot be updated at all; that is documented. Next: a security review by a person. **Ready for that at `main`** |
| #64 B07 | `audit/` | `B/` | 93, 105 | 114 | T | T | – | 114 adds signed checkpoints. Next: a security review by a person. **Ready for that at `main`**. A store outside the host |
| #65 C09 | `inventory/` | `C/` | 95, 104 | 113 | T | T | C | 113 keeps history over a restart. Next: a real scan |
| #66 C10 | `workers/read/` | `C/` | 95, 104 | 113 | T | T | C | Works through MCP for a host that approved each Worker. 113 names what serves now. Next: a real scan |
| #67 C11 | `storage/read/` | `C/` | 95, 104 | 113 | T | T | C | 108 repairs the schema query. Next: merge it, then a real scan |
| #68 C12 | `compute/read/` | `C/` | 95, 104 | 113 | T | T | C | 112 adds seven views. Next: a real scan |
| #69 C13 | `edge/read/` | `C/` | 95, 104 | 113 | T | T | C | 113 records what a skip leaves out. Next: a real scan |
| #70 B08 | `posture/` | `B/` | 93, 105 | 114 | P | T | L | Built. Next: labels by somebody else |
| #71 D14 | `plans/` | `D/` | 94, 104 | 109 | T | T | C | 109 joins the evidence of plans. Next: real configuration |
| #72 D15 | `release/` | `D/` | 94, 104 | 109 | T | T | C | Built, simulator only. Next: a lab |
| #73 D16 | `changes/state/` | `D/` | 94, 104 | 109 | T | T | C | 109 refuses to shorten a queue's retention without a plan. Next: a lab |
| #74 D17 | `changes/protected/` | `D/` | 94, 104 | 109 | T | T | C | Built. 109 also notices a `skip` that moves before a block. Next: a lab |
| #75 E18 | `metrics/` | `E/` | 92, 104 | 110 | T | T | C | 110 adds use against limits. Next: a comparison with real analytics |
| #76 E19 | `events/` | `E/` | 92, 104 | 110 | T | T | D | Built. Next: real logs under a data owner's decision |
| #77 E20 | `cost/` | `E/` | 92, 104 | 110 | T | T | D | 110 divides shared cost by measured use. Next: reviewed rates |
| #78 E21 | `incident/` | `E/` | 92, 104 | 110 | T | T | L | 110 compares a deployment with other services, and says so when one was not measured. Next: windows by somebody else |
| #79 F23 | `mcp/` | `F/` | 96, 104 | 111 | T | T | C | All 18 tools have real handlers. HTTP is specified only. Next: a session with an official remote client |
| #80 F24 | `clients/` | `F/` | 96, 104 | 111 | P | T | M O | Python, Claude Code and Codex clients, controller and local adapters run against the simulator. Next: a model that chooses calls |
| #81 F25 | `simulator/` | `F/` | 96, 104 | 111 | T | T | C | Built. Next: a comparison with Cloudflare |
| #82 F26 | `evaluation/` | `F/` | 96, 104 | 111 | T | T | L O | Built, CI has both jobs. Next: the owner makes `check` and `connector` required; 100 private cases by somebody else |
| #83 F27 | `docs/reference/` | `F/` | 96, 104 | 111 | P | T | S | Built and generated. Next: a new developer follows it |
| #84 E22 | `automation/` | `E/` | 92, 104 | 110 | – | T | S L | 110 follows cases over many rounds. Next: windows by somebody else |
| #85 F28 | `docs/runbooks/` | `F/` | 96, 104 | 111 | – | T | S | Built. Next: a second operator runs the drill, with real names and contacts |

## Ready for a person

These need the least. Each still needs a named person who did not write the code. Review them at `main`, before wave 5 merges.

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

| Draft | Session | Revision that was read |
| --- | --- | --- |
| [108](https://github.com/GenerativeFinance/model/pull/108), contained in 113 | C | `59f86c3b72fa4f328e51f3102adba8cbc0fc2f1b` |
| [109](https://github.com/GenerativeFinance/model/pull/109) | D | `c0b887ff4083fcb744ce0608c99cd30ea6dce56f` |
| [110](https://github.com/GenerativeFinance/model/pull/110) | E | `b54dbb4d91d9bbff464c32b345af8590f2a08ff3` |
| [111](https://github.com/GenerativeFinance/model/pull/111) | F | `65bf011c361badde7bba40733128ca12dee67609` |
| [112](https://github.com/GenerativeFinance/model/pull/112) | A | `43f1c90c46368702672e49a3108d563ccd0a9d1c` |
| [113](https://github.com/GenerativeFinance/model/pull/113) | C | `435a38548f0ab3db6bdad662d8279782abc7fe91` |
| [114](https://github.com/GenerativeFinance/model/pull/114) | B | `ee560764b801020146b694623d05c6daae39e627` |
