# Release readiness, wave 7

State on 2026-12-27. **Nothing is ready to serve a user, and nothing here says that it is.** Everything is `integration: mock`. No
Cloudflare account, token, model answer, Apple computer or real financial data was used. No pull request has a review by a person, and
[no issue can be closed](issues.md).

| Question | Answer |
| --- | --- |
| Can the software be reviewed and merged? | Yes. Merge B's 156 first, then 137. No P0 finding is open. One P1 has to be repaired before a real model proposes patches |
| Do all branches work together? | Yes: 7,375 tests passed, none failed, 24 were skipped |
| Can a specialist be offered? | No. None is qualified, and the shelf is empty |
| Can the connector touch Cloudflare? | No. The read-only transport is off, and no account is named |
| Can the controller write to GitHub? | No. The forge is off, and no test repository is named |

## What wave 7 adds in Session F

- **A's specialist runtime works behind the controller** (#12, #14, #39, #45), as a plugin. A stopped task goes on after a restart and
  asks no model twice. An unavailable model, an ambiguous question and a halt each end in a state of their own.
- **Handoffs between agents** (#16, #45) name the task, its evidence and its scope. Nobody can approve their own work, and a review counts
  for one revision. Five kinds of faults are repaired in rehearsal.
- **Documents for the marketplace** (#43, #129): listing, run and appeal, with examples and a harness that a consumer runs offline.
- **MCP** (#79, #80, #83): a tool without a grant is neither listed nor reachable. HTTP exists for local tests, opens no port, and
  nothing outside the tests uses it. [Why](../../docs/reference/http-transport.md).
- **CI** (#42, #82, #131): contradicting receipts are refused, and `compare.py` holds a combination against single revisions.
- **One synthetic specialist from its question to its withdrawal** (#46, #116), see the [walkthrough](walkthrough.md).

## Revisions tested together

Base: `main` at `4c9f476c974109ff6f2253f5543d0bc2fff55165`.

| Session | Branch | Commit | Pull request |
| --- | --- | --- | --- |
| A | `cf/w7-a-qualification` | `9b359c7916732d6c8153f6c2d6442aad4d35421f` | [159](https://github.com/GenerativeFinance/model/pull/159) |
| B | `claude/dreamy-turing-y2ohjj` | `8107dc43cc04f67bc1e2adbf3c12f939a14044b8` | [156](https://github.com/GenerativeFinance/model/pull/156) |
| C | `cf/w7-c-product-intelligence` | `917e50ac22c08498a433e30e1ac2a83a63478572` | [160](https://github.com/GenerativeFinance/model/pull/160) |
| D | `cf/w7-d-forecast-reliability` | `27df1a5886c97ea82fc3c3b4390144225afeb719` | [143](https://github.com/GenerativeFinance/model/pull/143) |
| D | `cf/w7-d-release-reliability` | `9aa365441ca52739d773f2690ab98efbbbd38bc5` | [149](https://github.com/GenerativeFinance/model/pull/149) |
| D | `cf/w7-d-evidence-and-dossier` | `854f4a01102e62d88172525cbeb1cb688af1bf2f` | [157](https://github.com/GenerativeFinance/model/pull/157) |
| E | `cf/w7-e-bounded-trials` | `20d34de4a62a6a4bc35c1512dfb206e26d039cce` | [148](https://github.com/GenerativeFinance/model/pull/148) |
| E | `cf/w7-e-durable-monitoring` | `0f41cfeee508b8c1cf96b8dacb05581a5b30372c` | [154](https://github.com/GenerativeFinance/model/pull/154) |
| F | `claude/sweet-ride-oaxj3x` | `5aeb82550abd7f8d0ba93a0d6f85aef7eb8e48f9` | this one |

148 contains 141, 142, 144, 145 and 147, 157 contains 155, and 160 contains 140. AI agents of Session F read
the branches before they ran. [pins.json](../../evaluation/pins.json) says how closely for each. That is no independent review.

**Later, and not part of these runs:** draft [165](https://github.com/GenerativeFinance/model/pull/165) for A's part keeps optional context within the
tokens that are left (#164). It fits on A's branch without a conflict in the text, but then two of A's tests ask to write the
stored examples again, see the [comment](https://github.com/GenerativeFinance/model/pull/165#issuecomment-8129268303). Other commits pushed after these were not read or run.

## Test matrix

To repeat it from `connectors/cloudflare`, with a complete clone of the product and the commit of this branch:

```bash
python3 evaluation/integrate.py --pins evaluation/pins.json --own FULL_COMMIT --tooling . --python ../../.venv/bin/python --gefi GEFI_CLONE --out composite.json
```

| Suite, all branches together | Passed | Failed | Skipped |
| --- | --- | --- | --- |
| Connector, the sessions' own tests | 1,650 | 0 | 0 |
| Connector, tests over session boundaries | 186 | 0 | 0 |
| Connector, Python | 131 | 0 | 0 |
| Repository, Python, with a clone of the product | 5,408 | 0 | 24 |
| TypeScript check, generated contracts and architecture | passed | | |

The skipped tests, by the reason that they give:

- 10: GEFI_TINY_MODELS and GEFI_LLAMA_SERVER are not set
- 9: GEFI_TINY_MODELS and GEFI_MLX_PYTHON are not set
- 3: the product oracle needs numpy; run with `uv run --with numpy`
- 1: could not import 'pypdf': No module named 'pypdf'
- 1: random traces need capture.mts and a local PostgreSQL

The combined run took 11 minutes on this computer with four cores, and this branch alone 8.

| One commit alone | Passed | Failed | Skipped |
| --- | --- | --- | --- |
| 137 at `a6d6f48` | 5,964 | 0 | 23 |
| This branch at `5aeb825` | 6,063 | 0 | 24 |

- Earlier runs of one commit alone had one failure each: A's canary test for 137 at `9e7c495`, and B's lock test for this branch at
  `9c74a38`. Both are described below.
- `compare.py` found no difference between this branch alone and the combination: every suite passes in both, and no test was lost in the
  merge. The branches of the other sessions were not run alone, so for them that stays `not_run`.
- `like-github.sh`, the Python suites with the limits of GitHub's runners: passed
- The commands of AGENTS.md at `5aeb825`: all passed (4,086 passed and 180 skipped in `uv run pytest`, 1,687 passed and 3 skipped in `npm run check`)
- After `5aeb825` and `a6d6f48` the controller, the connector and their tests did not change. `5f00429` and `b00a381` add nine allowed skips and repair
  `like-github.sh`. At these two commits, and with all branches merged into `b00a381`, both jobs of GitHub were run with its limits and
  its judgement of the evidence. All passed.

**Hosted CI is `unavailable`.** GitHub started no job for any branch of this repository after 15:42 UTC, so no hosted run has judged
these commits. The last hosted result for 137 is a failure at an older commit: the step that reports evidence counted tests that
GitHub's runners cannot run. That is repaired, and `evaluation/like-github.sh` runs the Python suites with the same limits before a push.

## Findings that are open

| Priority | For | Finding |
| --- | --- | --- |
| P1 | F, B | [162](https://github.com/GenerativeFinance/model/issues/162): the controller refuses patches to files that steer tests by a list of names, and no list is complete. The runner has to take its settings from the base commit |
| P2 | F | The forge asks GitHub whose token it has. A token of a GitHub App has no such answer and is refused, so an App cannot be used yet |
| P2 | F | A specialist that is withdrawn counts as withdrawn when the controller is opened again. A running program does not reread the roster |
| P2 | A | 165 together with 159 needs new stored examples: `tests/inference/test_rehearsal.py` fails twice. Each passes alone |
| – | Owner | Nothing protects `main`. The jobs `check` and `connector` are not required |

Session B reviewed 137 and reproduced 16 defects in it. All are repaired, each with a test, except for the rest that 162 names. Eleven of the
repairs are in 137. The five marked with * are only in `claude/sweet-ride-oaxj3x`. B tested again at `38f79ca` and confirms all 16. B also
found that a withdrawn writer could still propose with an old lease. `0f744e4` repairs that, and B has not tested it. B is an AI agent, so this
is no independent acceptance:

- **Patch and forge:** a patch could steer its tests through files that the list did not name. After a lost answer, a commit with our name
  and other content was adopted. The branch still moved when a person had closed the pull request, marked it ready or pointed it elsewhere,
  when the permit ended during the commit, and for a permit with another base. A patch in a folder inside a repository did nothing and
  reported success. The token's account was never asked for, and the repository behind the name only once*.
- **Team and authorization:** a specialist withdrawn after the assignment still wrote, and its opinion counted. An authorization named no
  model, so any real model could propose.
- **Receipts and records:** a connector receipt accepted a report of another project, other criteria or another time. A refusal could be
  recorded under the wrong caller.
- **Marketplace\*:** a repeated request said again that the run may begin, and two programs could each begin it. Another request, another
  release or another tenant could use the same run ID. Changed restrictions did not make a shown page old.

Found by running the branches together, and repaired:

- **`cf_assess` called a project's own database foreign**, with a critical finding. This was a defect of Session F in 137, and B's parity
  test found it.
- B's parity test could not load beside C and F. B repaired it for every order of merging.
- E's check of deliveries stopped a test of F that delivered an implausible value. The test uses a plausible one now.
- A forecast could win when the data dropped quarters ([153](https://github.com/GenerativeFinance/model/issues/153)). D repaired it in 143, and
  the test that found it confirms that.
- A right stayed current after the claim behind it had ended ([150](https://github.com/GenerativeFinance/model/issues/150)), and the
  figures of a withdrawn source still appeared in conflicts and searches ([152](https://github.com/GenerativeFinance/model/issues/152)). E and C repaired both. The test that found the second one confirms it. The first rests on E's own new tests.
- Nine test files of other sessions would have turned `check` red after they were merged, because they skip on GitHub's machines and the list of
  allowed skips did not name them. Runs on this computer cannot show that. 137 names them now.
- Two tests of the shared canary limit failed once each on a busy computer ([161](https://github.com/GenerativeFinance/model/issues/161)). The limit
  held in 66 repeats. A repaired both in 159.
- Two runs could both lose the lock of one folder, so a test failed now and then ([146](https://github.com/GenerativeFinance/model/issues/146)).
  B repaired it on its branch. Until that is merged, the test can still fail on every branch without 156. For 137 the suite failed in 2 of 5
  runs with GitHub's limits, and `test_publish.py` alone in 3 of 8. On B's branch it passed 12 times out of 12.

## Not run

| Check | Needs |
| --- | --- |
| Real Cloudflare reads, changes, rollback, billing | An account that an owner names |
| A real model that writes, reviews or chooses tools; MLX | An approved model and computer |
| The product's own GF-M38 through the walkthrough | An import closure that is complete, and a decision about its evidence |
| The marketplace harness against the product's own consumers | Consumers in the product. Only the example has passed it |
| Real GitHub drafts by the controller | A test repository that an owner names |
| HTTP with the core server, or over a network | The first is not built. The second is not wanted before a review of its authentication |
| Protected engineering tasks, blind finance cases | A custodian who writes them |
| Real datasets, specialists, licences | Decisions of their owners |
| Independent review, tabletop with a second operator | A person who wrote none of it |

## Decisions for a person

1. Restart or repair GitHub's runners for this repository, and make `check` and `connector` required for `main`.
2. Name reviewers for #59, #63 and #64. Nothing outside the repository is missing for these.
3. Name one test repository for the forge (#12), and one account for a read-only test (#48).
4. Approve one computer and one model (#7, #10), and the criteria of S0 to S5 (#42).
5. The owner of the product says what six output fields mean ([158](https://github.com/GenerativeFinance/model/issues/158)).

## Recommended order of merging

1. B: 156. It repairs the lock test that otherwise turns `check` red now and then for every other branch.
2. 137, then `claude/sweet-ride-oaxj3x`, which is built on it. They hold the list of expected suites. Then A: 159.
3. D: 143, 149 and 157, which contains 155.
4. C: 160, which contains 140.
5. E: 141, 142, 144, 145, 147 and 148 in this order, and 154 at any time.

After each merge, `main` runs both jobs again. After the last one, remove `optional_part_missing` from the Python suites in
[expected.json](../../evaluation/expected.json).

## Next engineering work

| Priority | Work | Issue |
| --- | --- | --- |
| 1 | The specialist through the installed command, read-only, twice from a clean state | #176 |
| 1 | One readiness report that says what is missing before a first local run | #177 |
| 1 | The runner takes its test settings from the base commit. Needed before a model proposes patches, not for #176 | #162 |
| 2 | One document that ties a profile of E's catalogue to a binding of A's runtime. Without it no served specialist can ever match the shelf | #39, #43 |
| 3 | F calls A's `runtime.verify` and passes the task's own limits, when A's branch is in `main` | #12, #39 |
| 4 | F reads D's forecast result only with every registered quarter scored | #41, #42 |
| 5 | The product's Hono and Next.js consumers run the marketplace harness | #43 |
| 6 | The review pipeline with an approved model on blind cases | #16 |
| 7 | The simulator knows the `security_header` setting that C asked for, so that `mcp/handlers.ts` can offer HSTS | #79 |

## Mistakes to know about

- Session F wrote PR 33, PR 111, 137 and this branch. What it says about them is a check by the author.
- B's review of 137 reached session F at 15:46 UTC and was read more than an hour later. In between, a draft of this report called 137 ready
  with no serious finding open.
- The false finding of `cf_assess` was in 137 while its report said that the converter had been compared with B's. F's own tests bound a
  Worker to a queue only.
- After an earlier run of all branches, two defects of this branch showed on its own: its new skip would have turned CI red, and a link of the
  handoff led nowhere. Both are repaired.
- One run of all branches at `38f79ca` failed: 39 tests in three suites. 36 of them failed because a run that session F had stopped left control
  groups behind. Two were tests of session F that still used older forms of C's and E's interfaces, and they are adapted. The last is a test of A, which A has repaired since.
- `like-github.sh` ran its suites as background jobs, which ignore an interrupt. Two of B's tests failed in it for that reason only. It is
  repaired. Until now it had never run on all branches together.
- Earlier runs of all branches: one was stopped because it left out 148 by mistake, three because the code was about to change, and one ended without a
  failed test before the last repairs of C and E. Two later ones had no failed test either, but
  A or the maintainer had pushed meanwhile. This report shows the last one.
