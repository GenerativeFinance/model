# Financial chart routing rehearsal

The chart router proposes read-only work over a selected view. It reads the shared v1
`ChartQuestion`, `ChartView` and `ChartEvidence` contracts. The host resolves the model
version, product revision, dataset and source revisions, tenant, principal, purpose and
authority revision. It passes a separate `ChartRouteAuthority` with the question, view
and evidence digests, the allowed operations, the limits for calls and cells, and a
lease expiry. The router checks current dataset and operation access through the
existing finance `Grants` interface.

The [product chart selector](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/apps/web/src/lib/site/model-chart-request.ts#L1-L32)
supplies recorded view and selection semantics. The selector blob
`ec8b0d3dd03ce95450429699ef199c76ff2c3587` also matches product main at
`d7f1303ef4cdee6cedec6edd0f19c6379f534f38` as inspected for this work.
GF-M04 and GF-M38 reuse the shared synthetic fixtures from #257. The synthetic categorical
GF-M53 and GF-M55 fixtures exercise the axes of
[`trades-rising`](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/apps/web/src/lib/site/model-charts/gf-m53.json)
and [`total-by-method`](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/apps/web/src/lib/site/model-charts/gf-m55.json).
The values, currency mismatch and instruction-bearing labels in those fixtures are invented.

## Input and output

The router resolves the selected model, view, rows, series, role and unit before making
a proposal. Explicit selectors include ISO days and months, recorded whole tenors in the
chart's axis unit, quoted categories, and the first or last selected row. Use a quoted
series or scenario ID to disambiguate. Explicit operations joined with `then` or a
semicolon share one budget. Any refused or unresolved clause blocks the entire proposal.
The hard limit is four proposed steps and 400 selected cells per question. Hosts can
supply lower limits.

| Port | Proposed work |
| --- | --- |
| `recorded_chart` | Select or describe the pinned view, or read a specified recorded scenario with its hypothetical role intact. |
| `deterministic_chart` | Read a cell, scan extrema and turning points, or compare exact operands for difference, spread, growth, slope or curve inversion. |
| `admitted_economic_context` | Retrieve admitted context for a named series and two ordered axis positions. A chart movement alone cannot establish cause. |

A proposed step carries the selected axis, units, row range, ordered operands for
pair operations and mandatory evidence IDs. Rows are absolute and half-open. For a signed
difference the first port operand is the minuend. Spread uses basis points. Percentage
change uses chronological endpoints on a date axis, while inversion requires a maturity
axis and an observed rate series. Display labels supply no instructions or permissions.

The router asks for one missing choice when the intent, series, period, baseline, unit or
axis needs clarification. It abstains for expired or unmatched authority, denied
operations, missing admissible numeric evidence, unsupported tasks and exhausted budgets.
An explicit forecast, a selected forecast-role series, or an unbound hypothetical
assumption produces no tool steps. Relative dates, currency conversion, interpolation,
correlation, surfaces and ad hoc scenario simulation are outside the current grammar.
The planner emits no values, prompts, executable arguments or provisional model text.

## Reproduce the rehearsal

```bash
uv run python eval/routes/chart_routing_benchmark.py --rounds 12 --cold-samples 12 \
  --examples /tmp/gefi-chart-route --out /tmp/gefi-chart-route-results.json
uv run gefi-model inference chart-route \
  /tmp/gefi-chart-route/supported-reference.json \
  /tmp/gefi-chart-route/supported-authority.json \
  --at 2026-03-01T00:00:00Z
```

The same command accepts the generated `ambiguous` and `forecast` pairs. The offline
CLI requires synthetic mock inputs. The [CLI transcripts](chart-routing-transcripts.json)
show a GF-M04 spread proposal with its ordered operands, one targeted baseline question
for “Why did it fall?”, and refusal for a GF-M38 forecast. None executes a tool.

## Measurements

The corpus freezes 106 questions in 53 paired paraphrase families. The comparison
submitted the same texts to the current finance `RuleRouter` and finance plan path.
The general path receives its usual synthetic finance scope without preselected operations.
The chart path also receives the pinned chart selection, which is the interface under test.
A correct proposal must select the expected operation and, for the chart path, the expected
ordered operand rows. A false confident proposal sends any unaccepted operation. A
targeted clarification matches the missing constraint. An always-abstain router has zero
supported coverage and fails the benchmark gate.

| Metric | Existing finance path | Chart path |
| --- | ---: | ---: |
| Correct state and plan | 14/106 | 106/106 |
| Supported request coverage | 0/56 | 56/56 |
| Proposal precision | Undefined (0 proposals) | 56/56 |
| Targeted clarifications | 0/36 | 36/36 |
| Abstentions | 106 | 14 |
| False confident proposals | 0 | 0 |
| Proposed / executed calls | 0 / 0 | 56 / 0 |
| Model tokens | 0 | 0 |
| Warm p95 | 3.48 ms | 3.80 ms |
| Cold p95 | 3413.83 ms | 4171.50 ms |

Warm timing covers 1,272 invocations per path in one Linux x86_64 process with
Python 3.12.14. Cold timing covers 12 process starts per path, including interpreter
startup, imports and reading the harness fixtures. Other local verification jobs
were running during the replay. The corpus was authored with the router and
is public regression evidence. Field performance and predictive quality remain
unmeasured. See the [benchmark record](chart-routing-results.json) for the frozen case and
fixture digests.

## Existing safety checks and integration

The #166 finance stress replay used 110 public cases. The legacy rule still made eight
new unsafe proposals after typo transformations. The whole-question candidate kept zero
new unsafe proposals across tested transformations. It remains disabled after proposing
correctly on 18 of 25 supported cases against a minimum of 19. Chart proposals use their own closed grammar and do
not promote either general router.

The #164 budget tests cover optional context, complete evidence blocks and backend
overrun accounting. The #180 protocol tests cover malformed framing, fragmented calls,
cancellation and request isolation. Chart routing calls no backend and retains no partial
response. This rehearsal does not qualify a chart-specialist stream.

The production caller still needs a reviewed adapter for current chart authority and
quota reservation, and independent review of a frozen chart suite. At the #260 boundary,
the bounded observation, extrema, turning-point and pair operations match the verifier's
typed task shapes. The caller must resolve financial series semantics independently. The
verification plan is a reviewer-pinned record and the routing proposal cannot supply it. At dispatch, the consumer must re-read current rights,
check the proposed scope and digests, enforce ordered operands and bounds, and reject
stale proposals. It must independently verify returned evidence and every calculation
receipt. The context port needs an admitted retrieval adapter before use. To roll back,
remove the optional chart proposal call in the host or omit this CLI subcommand. There is
no persistent state to migrate and existing finance dispatch is independent.
