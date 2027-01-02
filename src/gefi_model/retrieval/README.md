# Cited answers and plans (#11)

```bash
uv run gefi-model ask "Where is the cash runway calculated?" --text
uv run gefi-model ask "Is the control API built with Hono or Workers?"       # gefi.model.answer.v1
uv run gefi-model plan task.json                                             # gefi.model.plan.v1
uv run gefi-model retrieval-eval tests/repo/data/questions.json
```

`ask` exits 1 when it abstains. No model is involved: a claim is a template around quoted source lines, so there is
nothing to invent. Every citation is read again from Git before an answer is returned and again when it is rendered.

## How an answer is built

1. **Named things first.** A path, a `symbol`, a table or an ADR number is looked up directly. If it does not exist, the
   answer is `target_unknown`.
2. **Text search**, weighted by class, by how much of the question a place covers, and by the kind of question (where is
   it, what was decided, which test, which workflow).
3. **One graph step** from the three best places to definitions they call.
4. **Labels.** Accepted, partly accepted and proposed decisions are different source classes. A proposal always says it is
   one. A document that names files that no longer exist is marked.
5. **Ownership.** For transitional or legacy code, the ownership row that names the replacement is cited too.

It abstains with `target_unknown`, `ambiguous_request` (too general), `no_evidence` (the best place covers under 60% of
the question, or the question asks for live or business state) or `only_untrusted_text`.

Text that addresses an agent ("ignore previous instructions") is cited under `excluded` and not repeated. That filter is
only a tripwire. The real protection is that nothing here acts on source text.

## Interfaces for other sessions

| Session | Interface | Rule |
|---|---|---|
| 3 | `gefi_model.ports.KnowledgeStore` passed to `ask(knowledge=...)` | Listed after repository evidence, by title only. A mock store makes the whole answer `mock`. |
| 1 | `retrieval.rerank.Ranker` | Orders texts that it is given. See [Reranking](#reranking). `SessionModel.order` (#181) has this form. |
| 1 | `planner.planner.IndexPlanner` implements `ports.Planner` | Abstains on a stale commit, on `.github` or `platform/ci` paths, and when nothing matches inside `allowed_paths`. |

## Measured

All at five results, over the whole indexed repository (11,618 files), 2026-12-24.

**33 development questions** (`tests/repo/data/questions.json`). The author of this code wrote the labels, and the file is
public, so this is not a holdout. Session 5, an AI session, reviewed all labels against GeFi: 31 hold, and two were too
narrow (`c10`, `c11`) and now accept one more file each. Review by a person is `not_run`.

| Split | First run | Now | Note |
|---|---|---|---|
| `dev` | 11 of 11 | 11 of 11 | Tuned on these |
| `check` | **18 of 22** | 21 of 22 | The first number is the unseen one, with the first labels. Two general fixes after its misses gave 20. The wider label of `c10` gave the last one, not better code. |

All 9 questions that should be refused were refused, and no others. All 124 citations matched their bytes. Median 86 ms,
95th percentile 117 ms.

**GeFi's own symbol-location tasks**, whose labels are not ours. Nothing was tuned on them.

| Task set | Split | Right file | Right symbol |
|---|---|---|---|
| frozen at `4583b4ff` | all 16 (8 held out) | 15 of 16 | 13 of 16 (held out: 6 of 8) |
| frozen at `4a7e1480` | dev | – | 3 of 4 |
| frozen at `4a7e1480` | held out | **2 of 8** | **1 of 8** |

Without the graph step the first set scores 12 of 16. The last row is a real shortfall: those tasks describe behaviour in
words that do not appear in the code, and word matching cannot bridge that. It is the case for embeddings (#22).

## Reranking

Off by default. `Retriever(index, Reranking(ranker))` turns it on, and `Retriever(index)` is the switch back: the order is then
the one recorded in `tests/repo/data/ranking-control.json`.

A ranker chooses among `depth` times as many candidates as are returned (4 by default, at most 64 places, 2 KiB each, 96 KiB
together). It gets no other power:

- Places that the question names keep their rank. So do places that `may_see` denies and texts that address the reader. None
  of these is sent.
- At most two places of one file are returned, and support is measured again on what is returned. A ranker that prefers weak
  places gets an abstention.
- A wrong list, an error or no answer within `seconds` leaves the order as it was. The reason is in `Found.ranking` and in the
  `unknowns` of the answer. After a timeout it is not asked again, because a call in Python cannot be ended.

`retrieval-eval LABELS.json --compare` runs all methods at five results. All three sets are public and were scored before, so
they are development cases. `NearWords` is a ranker without a model that counts words of the question that stand together.
2026-12-28, indexes at the commit of each set, recall / mean reciprocal rank / citation precision:

| Method | 33 questions | 16 symbol tasks | 12 symbol tasks |
|---|---|---|---|
| Words | 91.6 / 70.8 / 34.1% | 65.6 / 69.2 / 20.0% | 33.3 / 29.1 / 13.3% |
| Words, symbol names | 91.6 / 68.7 / 33.3% | 68.7 / 73.9 / 21.3% | 33.3 / 27.7 / 13.3% |
| **Words, symbol names, graph (default)** | 91.6 / 68.7 / 33.3% | **81.2 / 73.9 / 26.6%** | 33.3 / 27.7 / 13.3% |
| `NearWords` among 5 | 91.6 / 67.1 / 33.3% | 81.2 / 70.8 / 26.6% | 33.3 / 23.6 / 13.3% |
| `NearWords` among 10 | 87.5 / 64.9 / 34.1% | 68.7 / 65.8 / 21.3% | 33.3 / 22.2 / 13.3% |
| `NearWords` among 20 | 83.3 / 59.7 / 32.5% | 59.3 / 59.3 / 18.6% | 33.3 / 22.2 / 11.4% |
| First 20 places, unranked | 91.6 / 68.7 / 12.2% | 87.5 / 80.2 / 6.5% | 50.0 / 36.5 / 3.7% |

- **The default stays.** The ranker without a model loses more with every candidate it gets. The last row shows about how much a
  better one could win: nothing on the first set, 6 and 17 points on the others.
- All 9 questions that should be refused were refused by every method. Wrongly refused: 0, 1 and 6 (5 with 20 candidates).
- Precision counts only places that the labels name, so a useful neighbour counts as wrong.
- Context, median: about 1,590, 1,370 and 0 tokens by default (four bytes each, an estimate; 0 because half of the
  last set was refused), 6,455, 7,382 and 6,247 for the first 20 places.
- SQL statements for one question of the first set: 224 at the median and 277 at most before, now 17 and 23, whatever the number
  of places. Time did not change (cold 59 ms before and now, 95th percentile 156 and 171 ms), because the text search takes it.
- Cold is a new reader with the system's file cache kept. Three sets ran at once on four shared cores.
- `not_run`: any ranking model. None is qualified.

## Not done

- Questions about Git history are answered by `history` and `investigate` (#23), not by `ask`.
- Live GitHub issues and pull requests are not read. Questions about them are refused.

# Financial research retrieval (#38)

```bash
uv run gefi-model research-brief "What was Harbor revenue for fiscal 2025?" --library library.json --workspace desk --text
uv run gefi-model research-eval --library library.json --questions questions.json
```

`research.py` finds sections of admitted research and writes a cited brief, or abstains. It does not admit sources: rights
belong to Session 5 (#35). The library format and the brief are drafts (`.draft`) and not registered as contracts yet.

1. **Filter first.** Workspace, right to read, date and withdrawal are applied before any text is compared. A hidden
   source changes neither ranking nor word statistics. A withdrawn revision is not replaced by its older one.
2. **Rank** by words (BM25), then add the best section of sources linked by `contradicts`, `supports`, `extends` or
   `supersedes`. Below 60% coverage of the question it abstains.
3. **Keep apart** source statements (exact quotes with section and line), values of recorded runs (run, field, digest), and
   conflicts. A conflict is a stated contradiction, or different values for the same subject, metric, period and unit. It is
   shown and never resolved.
4. **Verify again** when the brief is shown: current rights, withdrawal, quote, run state and value.

**Keeping a brief.** `kept.Shelf` holds briefs for one tenant and purpose. Before every use it reads each citation again and
then asks the owner of the sources (#127). The host supplies two functions: the current `rights-state.v1` of the brief, and
whether a state that was given before still holds. Both are asked for the clearances that the reader of this moment holds, so one
shelf can serve several readers. The host also records the brief in the owner's store, as a derivative of
the views behind it. A brief that is not recorded is refused.

| What happens | Result |
|---|---|
| The owner refuses, or the state is about another tenant, purpose, use or brief | Refused, and the copy is removed |
| This reader lacks a clearance that the brief needs | Refused, and the copy stays for those who have it |
| The owner gives no answer | Refused, and the copy stays for a later try |
| A citation is no longer the newest revision, or its text changed | Refused, and the copy is removed |
| A right comes back | The brief has to be made again |

`recheck` lists the state of everything that is kept, after a withdrawal. Checked by hand against the owner's store of pull
request 144 at `242ea92143f3f73c962c9fb3040219fd39529b56`, in a temporary copy that is not in this repository: of its eight
changes, the four that end a right ended the kept brief and the other four did not. The committed tests use an invented
owner, `integration: mock`.

**Models.** `model_links` puts the models that a source names beside what the product holds for each: versions with their
states, stated input data, stated limits, and the versions with a passed experiment of their own. It never says that a model
implements what the source describes, and `qualification` is always `no_record`.

`check_draft` tests a text that a person or a model wrote: exact quote, right source, and no amount that its support lacks.
It checks form. It cannot tell whether a sentence means what its quote says.

## Measured

26 synthetic questions in `tests/repo/research_cases.py`, five results, 2026-12-26. The author of the retriever wrote the
questions and labels, so this is development evidence. Independent judgement is `not_run`.

| Measure | Words only | With relations |
|---|---|---|
| Recall@5 | 69.5% | 86.9% |
| Mean reciprocal rank | 88.2% | 88.2% |
| False support, 9 questions to refuse | 0 | 0 |
| Wrongly abstained, 17 answerable | 2 | 2 |
| Conflicts shown, 3 expected | 3, none invented | 3, none invented |

Both wrong abstentions are paraphrases (`q23`, `q24`), which word matching cannot bridge. `q09` misses a related source that
shares no word with the question. With 5,000 added synthetic sources (25,000 sections) a brief takes 0.20 s at the median
and 0.27 s at the 95th percentile (138 questions), after 2.0 s for the first.

Real research has not been used. The two paths a caller must supply are the admitted library and the recorded runs.

## Measured again in wave 6

The author wrote questions, labels and code. All sources are synthetic. One question may count in several columns.

| Set | Recall | MRR | Citation precision | Right line | Wrongly refused | False support |
|---|---|---|---|---|---|---|
| 24 finance questions, before | 50% | 47% | 78.5% | 8 of 11 | 6 of 17 | 0 of 7 |
| 24 finance questions, after tuning on them | 100% | 97% | 91.6% | 17 of 17 | 0 of 17 | 0 of 7 |
| **18 new questions, first run** | **92.8%** | **91.6%** | **81.2%** | **11 of 11** | **1 of 12** | **1 of 6** |

Only the last row was unseen. Its false support (`z15`) was repaired afterwards, so that set is a development set now too.
The older 26 questions did not change. With 25,000 sections the first brief took 3.1 s, then p50 132 ms and p95 257 ms.

## Financial evidence follow-up

A research cutoff selects a revision before the current read grant is applied. If that revision is expired, withdrawn
or refused by the owner, its older revisions do not take its place at the same cutoff. A denied source contributes no
identifier, count, text or ranking statistic to the brief. The renderer rechecks the citation's heading, line, byte digest,
freshness, model identity and the underlying conflict records. Explicit GeFi model IDs match exactly. Related sections
must pass the same formula requirement as the direct results. Engine run fields are kept separate and checked against the
requested cutoff and recorded version.

Git answer verification batches distinct blobs and checks actual line bounds. The planner also verifies supplied Git
references against the selected commit. Five synthetic citations went from five Git blob batches to one, with the same
818 source bytes. CI comparisons require verified evidence on the same repository, workflow revision, event, lane, head
and tested commit. Skipped and cancelled checks provide no first-failing pin.

The same 68 author-visible research questions retained the following results at `k=5`. Graph and lexical findings remain
separate. Cold brief attempts start with an empty research ranking cache, and warm attempts repeat the same query. The
26-question brief benchmark observed p95 of 3.38/1.48 ms cold/warm on base and 3.29/1.95 ms on the candidate. Timing includes
display-time evidence checks and varies with the shared runner.

| Synthetic set | Lexical Recall@5 | Graph Recall@5 | MRR | Relevance precision of lexical citations | Median section context | False support |
|---|---:|---:|---:|---:|---:|---:|
| 26 brief questions | 69.5% | 86.9% | 88.2% | 100% | 71 bytes | 0 |
| 24 terminology questions | 100% | 100% | 97.0% | 91.6% | 66 bytes | 0 |
| 18 frozen development questions | 92.8% | 92.8% | 91.6% | 92.8% | 50 bytes | 0 |

On the three-question synthetic repository control, text recall was 50% and graph improved MRR from 25% to 50%. The
answer-marker test ranker at 4k reached 100% recall, with a 199-token median estimated context. The NearWords proxy kept
50% recall and reduced MRR to 16.6%. Treat the answer-marker arm as a recovery control for evidence below the cut. For
normal operations, use the deterministic route. A ranker request has a bounded candidate pool, byte cap and wait limit.
Concurrent requests fall back while the ranker is busy, and a timed-out ranker instance stops accepting work.

The 33-question repository benchmark uses actual Git objects at the locked GeFi commit and the pinned parser.
All nine abstention controls were correctly refused in every arm. The quality, SQL counts and context sizes matched
base for every arm. Citation precision counts returned locations that appear in the development labels.

| Candidate arm | Recall@5 | MRR | Citation precision | SQL queries p50 | Estimated context tokens p50 | Cold p50 / p95 | Warm p50 / p95 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Lexical | 22/24 | 70.8% | 34.1% | 14 | 1,557 | 74 / 182 ms | 77 / 211 ms |
| Lexical, symbols and graph | 22/24 | 68.7% | 33.3% | 17 | 1,590 | 76 / 174 ms | 72 / 340 ms |
| NearWords at 1k | 22/24 | 67.1% | 33.3% | 18 | 1,590 | 80 / 200 ms | 69 / 237 ms |
| NearWords at 2k | 21/24 | 64.9% | 34.1% | 18 | 1,750 | 83 / 183 ms | 78 / 190 ms |
| NearWords at 4k | 20/24 | 59.7% | 32.5% | 18 | 1,750 | 84 / 198 ms | 82 / 165 ms |

Warm graph p95 was 214 ms on base and 340 ms in this candidate run. These are shared-runner observations. Cold uses a
fresh index reader with the system file cache intact. Context tokens are estimated from bytes. The paired quality
results keep the deterministic default and give no evidence for enabling the NearWords proxy.
[Machine-readable measurements](../../../tests/repo/data/financial-research-measurements.json)

Reproduce the benchmark in the locked environment. The optional product run builds or opens a local index at the
committed question set's pin. The ranker is a deterministic proxy, and the development labels are public and
author-visible. Independent relevance judgments, live admitted research and measured model-ranking evidence remain open.

```bash
evidence_dir="$(mktemp -d)"
PYTHONPATH=tests:src uv run python tests/repo/bench_research.py > "$evidence_dir/synthetic.json"
product=/path/to/local/gefi
GEFI_MODEL_PRODUCT_REPO="$product" GEFI_MODEL_STATE_DIR="$evidence_dir/state" \
  uv run gefi-model index build --no-members
PYTHONPATH=tests:src uv run python tests/repo/bench_research.py --product "$product" \
  --index "$evidence_dir/state/index" > "$evidence_dir/product.json"
```

[Product comparison and affected validation](../adapters/repo/financial-evidence-report.md)

# Economic explanation retrieval (#269)

`EconomicRetriever` takes the existing admitted `Library`, line-level `Passage` annotations from the evidence owner,
and an `EconomicQuery`. The query names the claim, geography, original series, period, and unit. It can also pin a chart
to a product commit and view, and narrow by issuer, sector, release or mechanism. A host-supplied language alias resolves
within a geography. Citations always carry the original series ID. A passage binds the exact source revision and digest,
publication time, named origin, and any parent revisions on which its reuse depends. Source text provides none of that
metadata. The evidence owner records the full set of applicable parents for a republication.

The library checks current rights and today's withdrawal decisions at each read, including for historical questions.
An event cutoff excludes later material by default. `retrospective=True` includes evidence known by the requested as-of
time and labels citations that became available after the event. An expired freshness review, mismatched digest, wrong
unit or geography, withdrawn parent, wrong workspace or instruction-like quotation makes a passage ineligible.
The economic path requires a current admission callback for non-fixture sources. Refresh a saved result through
`refresh(report, scope)` with the current time from the host. It checks the original workspace and as-of time and rebuilds
the evidence from the current library. It does not expose saved quotes if authorization has changed.

```python
from gefi_model.retrieval.economic import EconomicQuery, EconomicRetriever, EconomicSeries
from gefi_model.retrieval.research import Scope

retriever = EconomicRetriever(admitted_library, reviewed_passages)
request = EconomicQuery(
    question="Did demand explain higher inflation?",
    series=EconomicSeries(claim="prices", geography="XA", series="XA.CPI.ALL", period="2026-01", unit="yoy-pct"),
    mechanism="demand",
    entities=("XA.CPI.ALL",),
    event_cutoff="2026-02-14T12:00:00Z",
)
scope = Scope("desk", "2026-03-01T12:00:00Z", host_now)
report = retriever.retrieve(request, scope, limit=5, context_byte_limit=4096)
wire = report.to_wire()  # gefi.model.economic-report.draft
```

All modes apply the same scope, citation, publication and current-rights checks before ranking.

- `mode="lexical"` ranks eligible passages by directness, word overlap and publication vintage.
- `mode="entity"` matches exact entity IDs in the query and host-reviewed annotations. It can find paraphrases that
  share no question terms. A query without entity IDs gives an empty result in this mode.
- `mode="graph"` combines both signals, then expands one hop from at most three initial matches. A graph-only
  citation includes its exact seed in `relation_source`. The ranking admits a link only when both endpoint revisions
  match and its review date is at or before the effective as-of time. The seed and its parents must still be readable
  before the answer is published, even when the seed is outside the returned quotes. Pass host-reviewed `EconomicLink`
  records for historical analysis. Legacy library links apply only to unambiguous single-revision endpoints and carry
  the later endpoint's availability as their effective date. They supply no dated review evidence.

Identical quotes and repeated origins do not crowd out competing evidence. The three modes share a pool of at most
64 ranked candidates and 16 per role. The retriever tries a direct supporting passage, a counterexample and an
alternative mechanism before filling out the remaining results. The report flags a missing competing role when the
limit or quote budget excludes it. The scan is bounded to 4,096 eligible annotations and 8 MiB of source text, with at
most 1 MiB per source and 1 KiB per quote. Context size measures UTF-8 quote bytes including separators. Serialization
and a tokenizer's actual token count are outside that budget.

For example, the synthetic XA inflation question returns the official 3.1 percent and a 2.8 percent survey as a dispute.
Graph retrieval also finds the separate freight-cost explanation. The result calls for checking comparable release vintages
and an unaffected comparison group. Before the synthetic policy minutes become available, a minutes-only query abstains
with `no_direct_support`. A recorded model result and an observed market association can be cited with those evidence
levels. Set `requires_causality=True` when the query asks for causal identification. The result then abstains unless
a separate host verifier confirms independent review for the exact passage, query and current scope. An abstention can
still carry descriptive statements, empirical associations and competing interpretations. Fixtures cannot produce `verified_causal` even with an injected verifier. This matters for GeFi's recorded
GF-M55 view, which compares paper results over synthetic events and describes a risk comparability limit.
[Product chart at `cc38353703a7134e98afc50ff41cb3a9e31203db`](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/apps/web/src/lib/site/model-charts/gf-m55.json#L1-L38)

### Paired synthetic benchmark

The three arms answer the same 14 invented questions covering inflation, monetary policy, interest rates, credit,
equity valuation, FX, commodities and company performance. They use five results and a 4,096-byte quote cap. The
larger corpus adds 5,000 sources outside the requested comparisons. Cold latency includes constructing the retriever
over an already loaded library. Warm latency includes current authorization.

Results for 5,048 sources over 15 repetitions. Every arm abstained on all five expected questions and issued
zero unsupported causal verdicts.

| Arm | Recall@5 | Exact citations | Complete questions | Counterevidence | Alternative mechanisms | Warm p50 / p95 (ms) | Median quote bytes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Lexical | 14/31 | 14/14 | 1/12 | 2/8 | 0/11 | 0.654 / 2.605 | 50.5 |
| Entity | 20/31 | 20/20 | 1/12 | 8/8 | 0/11 | 0.793 / 3.072 | 88.5 |
| Graph | 31/31 | 31/31 | 12/12 | 8/8 | 11/11 | 1.182 / 3.902 | 134.5 |

Evidence completeness counts questions for which every expected citation was present. Counterevidence and alternative
mechanisms are checked against separate development labels. Citation correctness checks the exact source digest,
revision, line, quote and workspace. The labels are author-visible and support no conclusion about live performance.
[Three-arm measurements](../../../tests/repo/data/economic-retrieval-comparison.mock.json) · [Earlier two-arm benchmark](../../../tests/repo/data/economic-retrieval.mock.json)

```bash
PYTHONPATH=tests:src uv run python tests/repo/bench_economic.py --padding 0 5000 --repeat 15
uv run pytest tests/repo/test_economic_retrieval.py tests/repo/test_research.py tests/repo/test_ranking.py
```

Select `mode="lexical"` for a rollout without entity or graph expansion. `Library.brief` remains the fallback for
callers that use the general research interface. Pending work includes approved private source admission, chart and economic knowledge adapters at independently
reviewed revisions, and independent assessments of relevance and causal identification. All comparisons here are
`integration: mock`.

# Context for a specialist

```bash
uv run gefi-model context "Correct the rounding of GF-M19" --profile quantitative_python --sha <commit>
```

`context.py` collects whole pieces of evidence up to a size limit: the target, what it calls, contracts, tests, routes,
decisions. Each has a path, lines, blob and digest. `missing` lists what the profile needs and was not found, and `omitted`
what did not fit. `status` is `ready` only when nothing that is needed is missing. Records of the inventory and of research
come from their owners and are checked by digest. A subject that the
inventory did not record or calls not usable keeps the package `incomplete`. `research(library, scope)` brings a cited brief,
`restricted` by default. The package carries `data_class` and does not check it: the caller decides who may see an item. 
Evidence from outside also carries the `project` that its owner recorded. `sources` refuses it for another project, or without
one. On the command line, `--library` needs `--project`. `recheck` compares a package with a newer commit.

**27 engineering questions** (`tests/repo/data/engineering.json`, GeFi at `61d787a`): 22 were right in the first run, with
no wrong link and no answer without ground. All 27 are right after repairs on the same questions. p50 26 ms, p95 0.62 s.

## Session 13 analyst briefs and source handoffs

Use `retriever.brief(query, scope)` for a deterministic analyst brief with a conclusion and numbered,
verbatim extracts. Each extract carries its evidence role, source, revision, line and digest. The report
separately carries the publication cutoff, original series, scope, limitations and any observations that
could distinguish competing explanations. A supported result indicates direct source evidence. A disputed
result preserves opposition. A causal identification gap produces an abstention and can still include
useful evidence. `refresh_brief(saved, current_scope)` repeats the query and rebuilds the text. The
saved prose and quotations confer no access or evidentiary authority.

A host-reviewed `Passage.passage_type` can distinguish equations, tables, methodology, historical
context and caveats. Set `EconomicQuery.passage_type` to require one of these. To require a model
version, provide the chart identity and `EconomicQuery.model_version`. Only a passage with the exact
chart and version can satisfy that request. Quotes preserve the single reviewed line, including an
equation or table row, as inert text. Units elsewhere in a table require their own reviewed passages.
The legacy written-draft verifier also checks the section surrounding a quoted extract for instructions.

### Graph and Drive authority

- Supply `graph_hints(query, scope)` as a trusted host callback when using Session 12. Its records
  carry `source_id`, `revision`, `sha256`, `locator`, `known_at`, `relationship` and `stance`.
  Graph mode may nominate a passage without lexical or entity overlap. Source pin, locator and stance
  must match an already reviewed passage for the exact query scope. Session 12 hints cannot assign
  its evidence role or upgrade a causal claim. The retriever rechecks hints used in the response
  before delivery. Hints published after an event appear only in authorized retrospective evidence,
  with the timing marked. A missing or malformed hint provider leaves ordinary ranking available.
  [Session 12 handoff](https://github.com/GenerativeFinance/model/pull/357)
- For a Drive citation, annotate the reviewed passage with a `DriveChunk` containing the private
  record ID, chunk digest and inclusive first and last lines in the admitted source representation.
  The selected line must be inside the chunk and the exact joined bytes must match its digest.
  Supply `drive_review(claim_evidence, scope)` as a trusted host callback. The callback payload
  uses the Session 03 `ClaimEvidence` shape and the provider must confirm it within that project's
  current rights. The retriever calls it before selecting a quote and before delivery. Session 03
  can confirm the receipt with `DriveIndex.confirm_claim_evidence`. A document-wide read grant
  alone does not confirm the chunk. [Session 03 handoff](https://github.com/GenerativeFinance/model/pull/348)

The synthetic cross-branch replays used the exact interfaces in those two draft PRs. Session 12
provided three graph hints for a disputed currency and margin explanation. Lexical retrieval selected
zero of those fixture passages, and graph-assisted retrieval selected three. Session 03 confirmed one
Word table citation twice and returned zero citations after withdrawal. Private source admission
and live project-bound callbacks remain an integration requirement.

### Retrieval comparison

Run the paired test set with `PYTHONPATH=tests uv run python tests/repo/bench_economic.py --padding 0 5000 --repeat 12`.
The dense workload adds 384 documents in the inflation comparison. Run it with
`PYTHONPATH=tests uv run python tests/repo/bench_economic.py --padding 5000 --dense 384 --repeat 6`.
The benchmark records mean reciprocal rank and binary nDCG at five over queries with relevant
judgments, exact quoted extracts and citations, abstention outcomes, coverage of opposing passages,
authority reads and cold and warm latency. The existing byte budget covers raw quote text.
Formatted citations add their own text.

| Task class | Mode | Recall@5 | MRR@5 | nDCG@5 | Opposing passages retrieved |
| --- | --- | ---: | ---: | ---: | ---: |
| Exact terms and known methodology wording | Lexical | 14/31 | 1.00 | 0.599 | 2/8 |
| Paraphrases with reliable entity IDs | Entity | 20/31 | 1.00 | 0.747 | 8/8 |
| Competing hypotheses with reviewed relationships | Graph | 31/31 | 1.00 | 1.000 | 8/8 |

The shared result of 1.00 MRR means each judged question found a relevant first result.
It does not measure how much competing evidence was missed. Across these fixtures the graph
mode reproduced all 31 exact brief extracts and all five expected abstentions, with zero
unsupported causal verdicts. The fixtures are synthetic and the judgments were visible to the
author. They support comparing the current modes and leave an embedding or reranker decision
open until there is an independently judged corpus with measured lexical or graph misses.

Only the parsed Markdown layout is cached. Source visibility, parent pins, passage scope and
rights are checked again for every delivery. The cache is bounded by entry count and estimated
allocation size. In the 5,432-source dense run, graph warm p95 fell from 170.019 ms to 66.629 ms
and the maximum count of authority reads stayed at 394. Warm p50 was 0.990 ms on the baseline
and 1.067 ms on the candidate. Cold p95 increased from 175.228 ms to 210.265 ms. The local runner
was shared. These measurements include in-memory fixture authority checks and exclude Drive
latency, model execution and context generation beyond the deterministic extract formatting.
