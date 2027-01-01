# Cross-model financial dependencies

`FinancialGraph` is a read-only layer beside specialist assemblies. Nodes pin a financial series, statement, sector,
assumption, model version, or output. A model pin binds the profile, product revision, version, and any verified output
contract. An edge says whether it is an observation, deterministic output mapping, accounting identity, proxy, scenario
assumption, or empirical association. Unit, currency, nominal or real basis, geography, time basis, period, uncertainty,
lag, and competing mechanisms are explicit.

The host passes the requested workspace and purpose through the existing `Access` and `RightsState` interface, plus
a resolver for the current subject revision. Re-run the query before reuse. An expired, replaced, or withdrawn pin
withholds the affected path. Affected paths cite exact evidence revisions, and their digests do not include unrelated
nodes, rights, clocks, or catalogue revisions. The host authenticates the evidence resolver independently. A subject
digest supplied in a query confers no right to read it. This layer consumes versioned profile and evidence identities,
so the independent economic accounts and market normalizers can supply those identities without an import dependency.

A comparison between different dimensions requires an explicit reviewed bridge for exactly those endpoints. A
deterministic output link also needs the pinned model output contract. Missing joins report `missing_bridge`,
`missing_model_contract`, or `incompatible_model_contract`. The graph lists alternative mechanisms, marks feedback
edges, and counts shared exposure identifiers once. A reachable path is an explanation. The response always carries
`executable: false`, and the graph cannot apply a conversion, solve a feedback loop, or run a model.

## Synthetic review examples

- XA inflation and policy are associated in the fixture. The policy context reaches a fixture GF-M04 curve, a
  hypothetical financing cost and a debt-service schedule. The financing bridge declares its rate and cash-flow
  dimensions. A separate path toward GF-M38 stops at its missing output contract. GF-M01 also has no reviewed
  output mapping in the fixture.
- An FX exposure reaches an invoice-cost statement and a synthetic cash-margin output. The bridge pins both endpoints
  and a conversion evidence revision. A different currency, nominal or real basis, or geography is incompatible unless
  that exact bridge is reviewed.
- Revoking the FX bridge withholds the margin path. Changing the financing assumption ends the debt-service path without
  changing the unaffected yield-curve digest. A cycle from yields back to policy is returned as feedback.

The pinned GeFi macro signal implementation says that 1.2.0 selects by observation period and treats a late release of
an older period separately. The graph therefore pins vintages and never treats time proximity as a causal rule. The
pinned evidence register lists 92 models. The benchmark uses its count and expands the fixture to that size. The output
mappings in the benchmark are synthetic. [GF-M55 macro signal](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/services/quant-engine/gefi_quant/macro_signal_120.py#L1-L35) · [Pinned evidence register](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/docs/financial/model-evidence-register.json#L1-L36)

Run the development benchmark from the repository root.

```bash
PYTHONPATH=tests:src uv run python tests/knowledge/benchmark_model_graph.py
uv run pytest tests/knowledge/test_model_graph.py tests/knowledge/test_rights_origins.py
```

The mock graph had 98 nodes and 97 links. The inflation query visited 92 nodes at depth four and returned 89
synthetic model-output paths. Across 50 queries on the Cloud host, p50 was 25.71 ms and p95 was 36.93 ms. Initial
construction under the memory probe took 0.35 ms. The traced peak across construction and the first query was 165,429
bytes, excluding fixture construction and any live rights I/O.

For rollback, stop requesting impact paths and continue using the existing specialist assembly and product eligibility
checks. No route state is stored by this layer. Live graph mapping, reviewed product equivalence and independent checks
of the proposed transmission mechanisms remain pending.

## Explain a transmission path

Use `FinancialGraph.explain` when you have a start and target. The target can be a financial statement, series,
institution or model output. Each simple path supplies the exact nodes, link types, evidence revisions, conditions,
bridges, and a stable digest. Several paths to the same target can show distinct transmission mechanisms. A named
shared exposure appears once per path, so two routes carrying the same shock give no basis for adding their effects.

```python
from gefi_model.knowledge.model_graph import ExplanationQuery

request = ExplanationQuery(
    start="inflation",
    target="cash-flow",
    purpose="compare",
    as_of="2026-02-01T00:00:00Z",
    now=host_now,
    conditions=("persistent-inflation", "floating-debt", "unchanged-operating-outlays"),
    max_depth=8,
    max_paths=4,
)
answer = financial_graph.explain(access, request)
```

The host supplies the authenticated `Access` and current evidence resolver. Caller conditions are stated scenario
assumptions. They satisfy edge requirements for the explanation and confer no use rights. Use `impact` for the
coarser reachable-output inventory. It marks paths with declared conditions as hypotheses.

- An omitted condition produces `missing_transmission_conditions`. Incompatible geography, units, currency, nominal
  or real basis, or period need a reviewed exact bridge. The response identifies the affected link when its evidence
  is readable. A deterministic output link also requires its exact output contract.
- Feedback loops carry ordered link IDs, evidence revisions, a total lag range and explicit conditions. The lag range
  adds the declared bounds around the loop. A zero lower bound or an empty condition set leaves the loop
  `underspecified`. An unasserted requirement makes an otherwise documented loop `conditional`.
- The search limits paths, depth, visited nodes and examined links. Unrelated terminal outputs consume the examined
  link budget and require no node slots or rights checks. Alternatives and gaps describe the authorized scope
  explored by the search. A limit hit sets `truncated` and produces `query_limit`.
- Recheck before reuse. An expired or withdrawn endpoint is indistinguishable from an unavailable endpoint. A revision
  or grant change discovered during a read withholds that report. A fresh request can still return paths unaffected by
  the change and retain their original digests.

### Synthetic financial demonstration

- Under persistent inflation and a policy response, a rate-sensitive borrower can face higher interest through bond
  yields or tighter bank funding. Both routes use the same rate exposure. On an unchanged USD 12 million floating
  balance, a move from a 5% to a 6% annual rate raises one month's interest from USD 50,000 to USD 60,000. With other
  receipts and outlays held fixed, the difference uses USD 10,000 of cash. These are stipulated fixture calculations.
- With an unhedged EUR 100,000 import invoice, a move from USD 1.10 to USD 1.20 per EUR raises its USD cost from
  110,000 to 120,000. The bridge records the conversion assumptions and the margin path explains the exposure to
  company cash flow.
- A separate scenario traces domestic fiscal spending through employment, inflation, yields and the cost of capital
  to equity valuation. Imports, productivity and expected sales are competing mechanisms. The nominal cash path
  refuses a real cash estimate until a deflator bridge is supplied.

`executable` and `causal_established` are always false. A path supplies evidence and assumptions to inspect. The
example arithmetic runs separately and the feedback loop has no solver. GF-M01 and GF-M38 still lack reviewed
output mappings in this fixture.

### Transmission benchmark

```bash
PYTHONPATH=tests:src uv run python tests/knowledge/benchmark_transmission.py --catalogue-size 92 400 --repeat 50
uv run pytest tests/knowledge/test_model_graph.py tests/knowledge/test_economy.py tests/knowledge/test_rights_origins.py
```

The 92-model scale comes from the read-only GeFi evidence register at
`cc38353703a7134e98afc50ff41cb3a9e31203db`. Both runs use invented edges and in-memory rights responses.
Reversed graph ordering produced the same report. Withdrawing the bank-facility evidence removed the bank route and
preserved the bond and independent trade path digests.

| Catalogue models | Visited nodes | Examined links | Rights checks | Warm p50 / p95 (ms) | Revocation re-query (ms) | Peak bytes |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 92 | 8 | 104 | 42 | 4.643 / 9.825 | 2.324 | 36380 |
| 400 | 8 | 412 | 42 | 4.580 / 9.384 | 4.529 | 60712 |

Peak memory includes graph construction and the first explanation. Timings use local in-memory rights resolution.
The benchmark supplies neither live authorization nor reviewed transmission evidence.
[Machine-readable benchmark](../../../tests/knowledge/transmission-benchmark.mock.json)
