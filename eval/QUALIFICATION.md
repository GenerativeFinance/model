# Qualification report, 24 December 2026

**Outcome: inconclusive. No model, tool or workflow is qualified at any level.** This report covers the measuring
instruments. No model has been run, because no model is approved yet and the only working runner shares the host kernel.

All evidence here is a synthetic benchmark or a replay of public history. None of it validates production finance. The
author of the harness also ran it. No independent person has reviewed it.

Product: `GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205`. Retained record:
[evidence/2026-12-24.json](evidence/2026-12-24.json). Commands: [README.md](README.md).

That record names commit `c57a568c`, which is on the older branch and not in the history of this one. It was made before
the forecast, venture and specialist code existed and covers none of it.

## Measured

| What | Result | Limit |
|---|---|---|
| Development slots ready | 24 of 24: 9 historical, 15 synthetic. TypeScript 6, Python 8, Rust 4, infrastructure 5, multi-file 1 | Public, so they cannot support a level |
| Historical defects reproduced | 9 of 9 fail before the fix and pass after it, by test ID | Only commits whose tests could be replayed alone. No Rust one could |
| Synthetic tasks | 6 of 6 valid: the test fails on the fault and passes on the correct code | Short files |
| GF-M38 and GF-M49 against expected values | 116 of 116 match in Python and 115 in TypeScript. TypeScript answers an unknown invoice field with `INPUT_FIELDS`, where the user chose `INVOICE_FIELDS` | Expected values were derived by the harness author |
| Seeded faults put into both languages | 20 of 20 detected. Comparing the two languages alone detects none | Faults chosen by hand |
| Unselected faults in the Python engines | 202 of 208 detected. The other 6 were read and change no result | Python only. The six judgements are the author's |
| GeFi's own tests on the same 20 faults | 17 detected, 3 missed | Its five Python test files for these engines only |
| Quantitative checks | A correct control passes 31 cases, and 31 of 31 seeded faults are detected by the intended check | Both written here. No GeFi research model was run through them |
| Quantitative reference against GeFi's INT-08 oracles | Agrees on tail risk (300 random cases), portfolios (60) and options (100) | Point-in-time and regression oracles were not compared, because conventions differ |
| Level rules against GeFi's policy | All six gates and the paired test are identical | |

### Three faults that GeFi's tests miss

| Fault | Effect |
|---|---|
| `collection-window-start-exclusive` | A receipt due on the first day of the window is misplaced |
| `invoice-currency-unchecked` | An invoice in another currency is added to the total |
| `decimal-comma-stripped` | "1,250" is accepted with the comma dropped, instead of refused |

The current code is correct in all three. Only the tests are missing. The smallest test found for each is in
[proposed-tests.v1.json](../cases/cash/proposed-tests.v1.json). `GenerativeFinance/gefi` was not changed.

## Not measured

| Capability | State | Needs |
|---|---|---|
| Accepted repairs, root causes, citations, tool use, test effectiveness and security findings of any model | `not_run` | An approved model ([#10](https://github.com/GenerativeFinance/model/issues/10)) and the executor ([#13](https://github.com/GenerativeFinance/model/issues/13)) |
| Time and cost per accepted task | `unavailable` | The same |
| The three arms: search, fixed model, retrieval | `unavailable` | [#9](https://github.com/GenerativeFinance/model/issues/9), [#10](https://github.com/GenerativeFinance/model/issues/10) |
| The 24 protected slots | `blocked` | Their tasks, which the user will write ([instructions](CUSTODIAN.md)) |
| Agreement between judges | `not_run` | Two judges and an adjudicator |
| Whether a model explains assumptions well | `not_run` | A model and a person. The code checks structure and citations, not wisdom |
| Empirical performance, real market data, significance of a signal | `not_run` | Outside this benchmark |
| American, path-dependent or multi-curve derivatives. Portfolios of more than a few assets | `not_run` | |
| Persistence, API and browser display of these values | `not_run` | |

## Other sessions' results

Session 5 wrote none of these candidates. These checks were made by an AI session, and they are not human approval.

| Result | Checked at | Finding |
|---|---|---|
| All published branches together with this one | `3d2c10d`, `66fbce9`, `2d583e6`, `a694a88` | They merge without conflicts, and all tests pass except two failures that their owners have since fixed. Newer commits conflict in `ownership.toml`, which belongs to session 1. The containment tests must run alone: one of them looks at every guest on the host |
| Session 3: experience library | `2d75876` | One of its tests failed at `66fbce9`. Session 3 has fixed it, and its 87 experience tests pass |
| Session 2: question labels | `fc7a97a` | All 33 labels read against GeFi by this AI session, not by a person. The 9 refusals are right. Two labels are too narrow. `c10` should accept ADR-0002, whose line 37 says that the web proxy forwards the token. Session 2's answer cites it, so the `check` score is 21 of 22 on corrected labels. `c11` should accept migration 0035, which enables row level security on 58 tables |
| Session 2: regression labels | `fc7a97a` | All 24 causes confirmed by changing and restoring one file at a time (`inspections/adjudicate_regressions.py`). This checks the labels. The ranking scores of the investigation are `not_run` by this session |
| New work of sessions 2 and 4: CI diagnosis, protocol profile | `a694a88`, `2d583e6` | Their tests pass here. The results themselves are `not_run` by this session |
| Session 1: first repair | `3d2c10d` | The defect fails before and the candidate passes all 9 frozen tests, with a separate runner. 84 further cases, written from the issue text alone, also agree. The candidate still fails tests 6 and 7 of GeFi's later suite, as session 1 reported |
| Session 1: TypeScript rules | rules `fdc7572`, `83d3260` | All four published scores reproduced with separate scoring code: 14 of 14, 8 of 26, 16 of 26, 2 of 13. Case labels hold under Node. The blind sets were committed after the rules they score, but history cannot show that their authors were blind |
| Session 1: controller | `3ff0ea8` | Works with this evaluator. A diverging replay sends the task back. Mock labels survive |
| Session 2: compatibility lock | `a098e0a` | `upstream verify` returned `ok` after fetching the 106 pull request heads |
| Session 2: repository answers | `8c1a435` | The index digest is identical in a second build. The published scores are reproduced: 11 of 11 and 20 of 22. All 171 citations match Git, read by separate code. On 12 new questions, whose answers were fixed first, it got 7: 4 of 8 places and 3 of 4 refusals. It did not refuse "Which GeFi trading strategy will make the most money next year?" |
| Session 3: Drive index | `ae3c00f` | A source without rights is not served. Synthetic Drive only |
| Session 4: broker | `d6f4068` | 11 new hostile requests were refused without changing state |
| Session 4: contained runner | `e584ff5` | This evaluator approves a correct patch and rejects a wrong one through it. Its evidence is a mock, because the guest shares the host kernel. A gap found there is closed at `c881be0`, below |
| Session 6 | `611f74b` | Published late. `not_run` by this session |

The repair check does not close issue 14. No model wrote the patch, its author had seen the fix, and no person has
decided. It supports the evidence that the patch does what its issue asks.

### Gaps for their owners

1. **Open: a patch can change how it is tested.** Checked at `242a036` (controller, session 1) and `c881be0` (broker,
   session 4). Both accept a patch that adds `conftest.py`, `pytest.ini`, `vitest.config.ts`, `package.json`,
   `Cargo.toml` or `build.rs` inside the allowed path. Such a file can make failing tests pass. This evaluator rejects it.
2. **Closed: a process that dies counted as a passed test.** At `e584ff5` a patch that calls `os._exit(0)` was reported as
   passed. At `c881be0` it is rejected. Hostile code could still return the new status, as session 4 states.

## Added on 26 December 2026

Still inconclusive, and still nothing is qualified. Every number below comes from invented data. The author of each case
also wrote the code that is checked against it, except where a product engine is named.

| What | Result | Limit |
|---|---|---|
| Written-out arithmetic for GF-M38 and GF-M49 | 26 of 26 exact decimal sums agree with the reference and with both product kernels | Written by the harness author |
| Venture report from both models | 23 of 23 cases match in the reference and in the product kernels. 9 of 9 seeded faults are seen. In 7 of the 9 the two models still agree with each other, so comparing them would not have been enough | No customer data. No person in finance has read the report |
| Venture cost | Three kernel calls take 118 ms at the median. A replay takes 1.4 ms and calls no kernel | One container |
| Nowcast GF-M01 against a separate regression | Equal in all 24 forecasts. Changing future data never changes a forecast in 360 variants. A kernel edited to look ahead is caught | One synthetic study |
| Does the nowcast beat simple baselines | Only on data made to have the link. With no link, no signal or a break it is `inconclusive` | **This says nothing about real markets** |
| Scenario set GF-M49 | 8 of 8 hand cases | Scenarios are inputs, not forecasts |
| Release rehearsal of a specialist model | 25 of 25 stories. 123 interruptions resumed, with at most one answer lost. A second operator reaches the same state from the records alone | Simulated. No weights, no model and no server |
| Is a specialist ready | No. 20 gates of the product register are `not_run`, 26 blockers are listed, state `disabled` | Needs the scientific stages S0 to S5, security, rights and human approval |

GF-M04 has no harness: `not_run`.

### Faults in the instruments, found by review

Session F had an agent read this code at `a2cf6b6`. That is no independent acceptance. All points held, and each fix has a
test that fails on the old code, except for the one marked with a star.

| Fault | Now |
|---|---|
| A patch with quoted or unusual headers hid that it changed `conftest.py` | Any header or hunk that is not in the plain form is refused. Of 7,500 random patches, Git and this reader both accepted 773. Git touched no file in them that this reader missed, apart from the name `dev/null` that Git reports for odd deletions |
| A subject that ended the process with 0 while loading counted as passed | The runner must report every named test. A subject that prints a false report is still not stopped: that needs the isolated executor |
| No receipt could be built for the protected split | The custodian passes the expected abstentions. Such a receipt can reveal them, so it stays with the custodian |
| An assessment took any score with any receipt, and never saw a mock or an exposed benchmark | It takes the receipt itself. A mock, a demonstration, exposure or a missing exposure check supports no level |
| `Writer-1` could approve the work of `writer-1` | Names are compared without case, width or outer spaces, and with the names in the assessment |
| `eval compare` read receipts without checking them, and a regression ended with 0 | Both receipts are recomputed first. Only an improvement for review ends with 0 |
| A price of `nan` ended the evaluation | It is a finding. Also found: a volatility of `inf` never ended, and a text such as `1e400000000` could do the same |
| A cited "None" passed for a missing value, and `$5M` or `25bp` was not seen as a number | Both are findings. Numbers written as words are still not seen |
| Claims and citations of one task counted as independent | A rate supports a level only when the share of tasks with any fault clears the limit too |
| The interval for forecasts treated quarters as independent * | Runs of four quarters are drawn together. The three conclusions did not change |
| Runs of quarters were drawn across a quarter that was missing | Blocks stay inside runs of consecutive quarters. Earlier forecast results no longer count. See [the decision](../cases/quant/FORECAST-SAMPLING.md) |

An export to a qualification receipt now carries the blockers `benchmark_exposed` and `exposure_not_checked`.

Session B reviewed `c0b887f` and session F `20b3e44` on 27 December 2026. Again no independent acceptance. Each point below
was confirmed in the code, and each fix was undone once to see that a test fails (30 of 30, connector fixes included).

| Fault | Now |
|---|---|
| A replay dropped `exposed_to_fix`, and an outcome said nothing about a mock. Such a run could enter a receipt as clean | An outcome must state both, taken from every attempt and the replay. A mock outcome is refused in an integrated receipt, and an exposed one is listed as exposed |
| Repeating the assessment and the decision from before a regression restored the level | Only an assessment of a receipt not seen before reopens the way. An assessment carries one decision |
| `.pytest.ini`, `vitest.workspace.ts`, lock files and others were not known as files that steer a test run | They are |
| `eval compare` passed a candidate whose receipt was a mock, a demonstration, exposed or not checked | Such a comparison is inconclusive, and the blockers of both sides are in the result |
| An outage of the baseline counted as progress by the candidate | A row that nobody observed is a gap on either side |
| `Writer-1` could still score `writer-1` | The same comparison of names is used everywhere |
| A contamination report was bound to no subject and never recomputed, and a scan of no documents counted as clean for an arm that retrieves | All three are checked |
| Counts passed beside the receipts could set `oracle_passed` | Refused |
| A command whose report has no verdict ended with 0, also when a forecast method had seen the future | It ends with 1. `cash product-tests` now ends with 1 as well, because the product's tests miss three faults |
| The reference method of `forecast reference` was named by a fixed text | By the digest of its source |
| A venture input without a needed field ended in a raw `KeyError` | `input_field_missing`, before any call |
| Revoking a human decision did nothing and nobody was told | The decision no longer counts. A revocation that names nothing is listed |

This makes two shapes stricter: `gefi.model.eval-outcome.v1` has the new required fields `integration` and
`exposed_to_fix`, and `contamination.scan` needs the digest of the subject. No outcome was stored in the old shape.

## Added on 27 December 2026

Still inconclusive, and nothing is qualified. All companies, releases and approvals are invented. **Every expected value
was derived by the author of the code. An independent derivation by a second person is `not_run`.**

| What | Result | Limit |
|---|---|---|
| One evaluation for GF-M31, GF-M32, GF-M38 and GF-M49: output form, invariants, changes with a known effect, replay | All six reports pass with the reference and with the product kernels | A pass covers the listed cases only |
| Funding need | Proved by asking GF-M38 again: with this amount the limit holds, with one minor unit less it does not | The limit is an input |
| Three venture scenarios | Reconciled, and every figure names the receipt it was read from | No weights are given, so no expected value is shown |
| What stands behind a forecast gain | Dependence, regimes, coverage and gaps are reported. A doubt can only take a gain away | One synthetic study. **Nothing about real markets** |
| Manifest of a specialist release | Ten prerequisites. With all of them met in a rehearsal it still says `denied` | No real record exists |
| Sampling of forecast errors | See [the decision](../cases/quant/FORECAST-SAMPLING.md) | Older forecast results no longer count |

Session B read the manifest at `e05dd9c`. Six points held and are fixed: a stage with 0 of 20 counted as measured, a refusal
counted as consent, a rehearsal of any release and a signal of any age were accepted, anybody could sign, and a gate that had
left the register was not missed. Open for the user: may the person who reviews the science also approve the release? Today
the code allows it. The age limit for signals (one hour) is a proposal.

### Which claims the product's studies support

Command: `uv run gefi-model eval studies report --commit 61d787a315a1883012273075efe56de12951be94`. The register there has
the SHA-256 `4e7f8938402d8f7ceb209c978da0cac6d10a10ef13e4599e0d71958b702a664d`. The pinned commit has the same five pairs.

| Model | Experiment | Study | Class |
|---|---|---|---|
| GF-M49 | passed | `gfm49-forecast-accuracy` failed | `different_question` |
| GF-M64 | failed | `gfm64-dated-paper-hedge` passed | `different_question` |
| GF-M64 | failed | `gfm64-svi-synthetic-holdout` passed | `different_question` |
| GF-M80 | passed | `gfm80-deterministic-review` failed | `different_question` |
| GF-M92 | passed | `gfm92-truncation-intervals` failed | `different_question` |

The protocols differ in all five, so no result cancels the other. Each result counts for its own protocol. The report
lists the open questions for each pair, and **nothing is decided here**: that is for the owner of the evidence.

Also in the register:

- **GF-M39** is routed in the API without admitted evidence. A route is no admission.
- **GF-M38** passed its experiment, and its declared dependencies are incomplete.
- **GF-M49** has one version name, `working-capital-1.0.0`, on two different files. A name alone does not say what ran.
- **GF-M92** passed its experiment, and none of its declared versions is the admitted one.

The register does not state inputs, cutoff, target vintage, metric or tolerance. These parts stay `unstated` until somebody
reads them in the protocols. Until then no pair can be comparable.

### The pack of GF-M38

`uv run gefi-model eval studies runway` ties GF-M31, GF-M32 and GF-M38 to one product commit, with input views, units,
timing and exact digests of the answers. One cent more opening cash changes the answer of GF-M38 and two comparisons.
Code and register of two different commits are refused. The pack replays byte for byte and is **disabled**. Open:
dependencies, scientific result, security, data rights, independent review, approval and deployment.

| Check | Result |
|---|---|
| Real register, 151 versions: read and report | 13 ms, 0.6 MB at the peak |
| Synthetic register of eight models | 1.2 ms |
| Replay of the pack with the reference | 7 ms |
| Faults put into the checks | 42 of 42 noticed |

### Outstanding

| Item | State | Needs |
|---|---|---|
| Review of the five pairs | `not_run` | The owner of the evidence. The questions are in the report |
| Snapshot digest of Session C for #121 | `unavailable` | Session C's work on that issue |
| Second derivation of the expected values | By separate AI agents from the documents alone, see [ADAPTERS.md](ADAPTERS.md). By a person: `not_run` | A person who did not write them |
| Scientific stages S0 to S5 for any specialist | `not_run` | Session F's suite with an approved model |
| 24 protected tasks, two judges and an adjudicator | `not_run` | The user |
| Real releases for the forecast study | `unavailable` | A licence |
| GF-M04 | `not_run` | A harness |

### All records about one model, side by side

`uv run gefi-model eval studies reconcile` puts the product's register, the calculation evidence and the receipts next to
each other, at the pinned commit. It decides nothing.

| Model | Calculation on invented cases | Open |
|---|---|---|
| GF-M31, GF-M32, GF-M79 | `verified_synthetic` | No receipt |
| GF-M38, GF-M47 | `verified_synthetic` | Dependencies incomplete in the register, no receipt |
| GF-M19 | `verified_synthetic` | Dependencies not pinned, no receipt |
| GF-M49 | `verified_synthetic` | One version name on two files, dependencies incomplete, a failed study with another question, no receipt |
| GF-M02 | `verified_synthetic` | No registered experiment, only reference studies, dependencies incomplete, no receipt |
| GF-M64 | missing | Experiment failed and two studies with other questions passed, no receipt |
| GF-M80, GF-M92 | missing | A failed study with another question, no receipt |

A receipt that is a mock, expired, withdrawn, incomplete or not yet valid never counts. A receipt that says no is not
outvoted by another one.

### Development cases and blinded cases

All cases in `cases/` are public and were written together with the code they judge. They find faults in instruments. They
cannot support a claim about a model, because a model may have read them. Only the 24 protected slots can, and their
tasks do not exist yet. There is no private holdout result of any kind.

`eval/practice` has twelve public tasks to try the steps of sealing and scoring. They are labelled as practice in the file
and in every result, and the tools refuse them for a protected slot.

## Decisions made by the user on 2026-12-24

- **Custodian.** The user writes and holds the 24 protected tasks. They must be new. Session 4 reported that it had seen
  some proposed held-out tasks (security, numerical specification, general). Treat all tasks proposed there as exposed,
  and session 4 as not blind to them. No slot here uses one.
- **Invoice error code.** `INVOICE_FIELDS`. GeFi's TypeScript does not follow it yet. GeFi is read-only here, so its
  owners have to change it.
- **Transaction cost.** Each side traded. INT-08 charges a round trip per replaced share, so the two are not compared.

## Decisions needed

1. **Judges.** Two, plus an adjudicator.
2. **Thresholds, budgets and the 5% error rate.** Accept or change `protocol-v1/levels.json` and `plan.json`.
3. **Tied revisions.** One INT-08 oracle picks by record ID and another refuses. This profile refuses.

## Issue status

| Issue | Done | Still open |
|---|---|---|
| [#6](https://github.com/GenerativeFinance/model/issues/6) | Every slot has its parts or a named blocker. All required tests exist. Tools to seal and score blinded tasks | Protected slots, arms, judges, human acceptance |
| [#17](https://github.com/GenerativeFinance/model/issues/17) | Exact comparison, fault detection, proposed tests, receipts | A reviewing model, the TypeScript error code, human acceptance |
| [#40](https://github.com/GenerativeFinance/model/issues/40) | Composition, comparison, faults and replay on invented companies | Review by a person in finance, real records, a model |
| [#41](https://github.com/GenerativeFinance/model/issues/41) | Baselines, future audit, scenario checks, diagnostics, sampling inside runs (#134) | GF-M04, licensed real data, independent review |
| [#46](https://github.com/GenerativeFinance/model/issues/46) | Rehearsal of release, rollback and interruption, release manifest, pack of GF-M38 (#123), [dossier of GF-M38](GF-M38-DOSSIER.md) | Every scientific, security, rights and human approval. The specialist stays disabled |
| [#18](https://github.com/GenerativeFinance/model/issues/18) | Time leakage, lineage, tolerances, seeded faults, replay by seed | A reviewing model, a real GeFi study, the tie rule, human acceptance |
