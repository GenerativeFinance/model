# Independent financial chart verification

Issue #260 adds a deterministic scorer over the [#257 chart contracts](https://github.com/GenerativeFinance/model/pull/281).
It uses the exact values of a selected, independently resolved chart view. The scorer works on closed statements
about arithmetic, axis meaning, series roles, citations and uncertainty. A human or an independently reviewed caller
decomposes the chart question into a typed plan. This gives the evaluator control of the scope and requested
operations, including when to refuse an unsupported task.

## Replay a synthetic score

```bash
PYTHONPATH=tests uv run python -m evaluation.chart_verification_benchmark --example /tmp/chart-demo
uv run gefi-model eval chart /tmp/chart-demo/reference.json /tmp/chart-demo/authority.json /tmp/chart-demo/response.json \
  --at 2026-03-02T00:00:00Z
```

The example generator creates a new set of files. The reference binds the chart question to its exact view, evidence
and evaluation plan. The authority file binds the tenant, model version, product revision, dataset and authority
revision, then pins the view, source rights and plan. Obtain these inputs separately from the candidate. A current
data adapter must verify the authorized source bytes and locators before issuing those pins. A hash in the candidate
response provides no authority. The CLI accepts synthetic fixtures marked `mock`. Use the Python scorer with a
trusted, current authority adapter for future integrated evaluation.

The candidate file gives one typed statement or abstention per plan task. To reproduce a mutation, change
`items[0].meaning.view` from `maturity_curve` to `time_series` in the generated response. The numeric result
still passes. Semantics fails, the overall score fails, and the false-claim count increases by one. A refusal with
the computed reason passes the abstention dimension. A set of correct refusals with no answerable task yields
`abstained`, with zero accepted answers.

Reports bind the question, view, evidence, plan, candidate response, authority snapshot and verification time. The counts distinguish arithmetic, semantics, source
support, task coverage, uncertainty and abstention. Scores list the allowable source IDs used by accepted citation
sets. A missing task, an extra claim or a mismatched scope cannot pass. A report contains no copied financial
amounts, and `qualifies` is always `nothing`.

## Arithmetic and chart meaning

| Operation | Exact rule |
| --- | --- |
| Observation | Match the original recorded text, scale and unit. |
| Minimum and maximum | Compare every selected value in the series and return all tying observations in view order. |
| Signed difference and comparison | Use the first operand minus the second, or report its ordering. The units must match exactly. |
| Yield spread | Express the first yield minus the second in basis points. Supported scale codes are `ratio`, `percent` and `basis_points`. |
| Growth and percentage change | Use (end − start) / start for an ordered date series with a positive base. Percentage change scales the result by 100. Growth is the simple period return. |
| Slope | Return the endpoint change per actual elapsed day on a time series or per declared day or month of maturity on a curve. |
| Threshold crossing | Return the first pair of sampled observations that brackets a crossing in the requested direction, or `no_crossing`. An initial point at the threshold supplies no earlier crossing. |
| Turning points | Identify local peaks and troughs in sample order. An equal-valued plateau returns both endpoint locations. |
| Cash or price trend | Compare two ordered dates of the same actual cash or price series. The conclusion describes the endpoints. |
| Curve inversion | Check whether the shorter selected tenor has a higher actual yield than the longer tenor. The conclusion applies to that tenor pair. |

Numbers use exact decimal strings or rational fractions. When the plan requires a fixed number of decimal places,
the verifier rounds the exact result half to even and checks the written precision. Report currency amounts in their
recorded minor-unit scale. Missing observations or sources make operations over the affected selection inconclusive.
A sampled crossing provides a bracket between observations. Exact intervening event dates are outside its scope.

Time and maturity are distinct axes. Categorical and scenario bars support value comparisons without an assumed
chronology. The surface plan maps selected rows to independent strike and maturity coordinates before evaluating
implied volatility. It supplies spot observations, extrema and comparisons on the surface. Directional price calls
need observed price evidence. For forecasts and hypothetical scenarios, label the role explicitly. An estimate can
be compared with the realized value at the same recorded date when that actual is available at the cutoff. The
comparison describes the two stored values. Forecast skill, calibrated intervals, and willingness to act require
independent evaluation evidence. The scorer cannot establish them from the chart.

The fixtures use invented GF-M04 yields, GF-M38 cash, GF-M01 estimates and actuals, GF-M55 method bars, and an
invented GF-M89 implied-volatility surface. The product reference for GF-M04 names the maturity axis in months,
the yield units in basis points, and separate initial, actual, scenario and forecast traces. The GF-M04 file has
blob `9b4faa8d1ccd3beb7badb69badef21fa5775fe19` at the issue's pin and at the inspected product main
`d7f1303ef4cdee6cedec6edd0f19c6379f534f38`. The GF-M89 chart file
at the pinned revision records named volatility study views. The two-coordinate surface is a synthetic verifier
fixture. [GF-M04 product contract](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/apps/web/src/lib/site/model-charts/gf-m04.json#L1-L63) · [GF-M89 product contract](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/apps/web/src/lib/site/model-charts/gf-m89.json)

## Adjacent scoring and provenance

- **#172** The runway explanation scorer already binds the engine operation, version, vintage, tenant and approved
  evidence. Its regression tests keep correct arithmetic separate from a false cash conclusion, refuse future and
  expired evidence, and count missing and unjustified abstentions. It requires a human to review free-text assumptions.
  The chart scorer checks closed statement types and preserves the same separation. [Runway explanation scorer](../src/gefi_model/evaluation/explanation.py)
- **#186** Existing typed answers distinguish Booleans, integers, exact strings, amount currencies, periods, and
  abstention through canonical equality and explicit per-form equivalence. Scoped typed chart arithmetic uses rational
  equality for unrounded calculations and exact strings for observations and fixed-precision results. [Typed answer scorer](../src/gefi_model/evaluation/answers.py)
- **#187** Full evaluation replay checks the registered run, scoring rule, evaluator, custody, corpus, and timing.
  Incomplete or substituted evidence cannot raise qualification. Chart scores remain separate evidence, and
  forecast claims about skill still require that independent workflow. [Provenance replay](../src/gefi_model/evaluation/provenance.py)

The scorer is read-only and adds no schema migrations. Reverting the evaluation changes removes the new CLI and
scoring API. Keep published score records and their rule identity for historical replay. Remaining integration work
includes the adapter that resolves live current source rights, an independently reviewed operation plan for product
use, and independent evaluation of a real model on authorized data.

## Synthetic benchmark

```bash
PYTHONPATH=tests uv run python -m evaluation.chart_verification_benchmark
```

The 1,200 distinct plans include time, tenor, category, volatility-surface, hypothetical and missing-observation cases.
Their declared results are constructed independently from the scorer. They are public test expectations, separate
from protected labels and any independent holdout. The test received 500 valid answers, 100 justified abstentions
and 600 failed responses. Of the failures, 500 contained a false claim and 100 contained an unjustified abstention.
None passed. Across three 1,200-question runs, the median run statistics were **0.530 ms p50**, **0.892 ms p95**, and
**1,438 questions per second** on synthetic inputs with Python 3.12.14 on Cloud Linux x86_64. The runs shared the
host with repository tests. The timed section scores already-parsed records and includes
pin checks, exact arithmetic and score reporting. CLI startup, fixture construction and any source adapter are
outside the timing.
