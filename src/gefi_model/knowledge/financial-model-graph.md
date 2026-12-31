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
