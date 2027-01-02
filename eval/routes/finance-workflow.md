# Linked financial specialist workflow

Session 16 covers `src/gefi_model/routing/finance_workflow*.py`, the workflow tests and benchmark in
`tests/inference`, and this protocol. The existing institutional router still proposes independent clauses.
The new Python handoff coordinates dependencies that the authenticated host has resolved and presented as
typed inputs. It uses the original GF-M76 proposal contract and keeps execution with the supervisor.
[Issue #39](https://github.com/GenerativeFinance/model/issues/39) · [Issue #166](https://github.com/GenerativeFinance/model/issues/166)

## Plan and resume

1. Build a `Request` with the host's immutable request digest, a bounded budget and up to eight named `Step`
   objects. Each step carries one existing `finance.question` envelope and an optional map from input field
   to upstream step and output field. Ask the user when a natural-language reference does not identify a
   specific input. The workflow never infers an exact amount, instrument, period, currency or conversion.
2. Call `finance_workflow.prepare(actor, request, read_snapshot, now=...)`. The finance intent and catalogue
   checks choose an operation. The host resolves a current, independently reviewed, read-only capability
   for the exact authorized scope and catalogue entry. The capability pins the specialist and engine versions
   through the entry, the product revision, approved verification methods, result units and the evaluation
   receipt. The plan reserves the whole graph's limits and expires at the earliest request, evaluation or
   evidence deadline. The host retains the plan digest independently.
3. Call `advance(actor, request, plan, expected_plan_digest, receipt_refs, ...)`. The returned `ready` list
   contains only tasks whose dependencies have checked results. Each task carries the existing proposal, exact
   inputs, reporting period, dataset pins and upstream verification receipts. The supervisor revalidates the
   proposal and separately decides whether to execute. The host uses the stable task digest to avoid duplicate
   execution when a response is interrupted or receipts are temporarily unavailable.
4. Resume with opaque result identifiers from the supervisor's receipt store. Each result binds one exact task,
   evidence snapshots and reported resource use. It requires a check from a different issuer using a method
   in the frozen capability. The workflow compares exact values and units and refuses conflicts. It checks grants,
   capability and dataset freshness again before returning further proposals or a complete summary.

For example, the host can bind `npv.links["discount_rate"] = Link(step="wacc", field="cost")` for one company,
currency and quarter. The test fixture independently computes a weighted rate of 8% from 40% at 5% and 60%
at 10%. The dependent NPV uses an initial EUR 100 investment and a single EUR 108 cash inflow. The exact
reference computes EUR 0. First only WACC is eligible. The NPV proposal appears after WACC's verified
receipt. The complete result retains the engine version, reporting scope, assumptions, original tool receipts,
independent check digests and evidence digests for each step. These figures are invented test inputs.

The qualification port is a trusted host adapter, not an authority that the model can call directly.
It must authenticate the evaluation issuer, enforce tenant and data consent, honor deadlines and validate
the product mapping. The digest bindings support exact replay. The actual approvals and result authentication
stay with the host. A mock capability cannot serve an integrated workflow. The shipped catalogue represents
a rehearsal and does not provide production-eligible capabilities.

## Controls exercised

- Seven synthetic domain fixtures cover corporate finance, valuation, portfolio, quantitative risk, economics,
  markets and model discovery. Financial coverage depends on the catalogue and its independently verified
  capability rows. Unsupported forecasts, transaction requests and instruction text abstain.
- Cross-scope, cyclical, unknown and incompatible-unit links are denied. A recorded input and a dependent input
  cannot both supply the same field. Runtime limits use reported execution receipts, with no synthetic
  dollar estimate carried into a live decision.
- Expired grants, changed data or approvals, substituted receipt identities, unapproved numeric checks, clock
  rollback and cost overruns withhold dependent proposals. An interrupted read can be retried under current
  authority with the same task digest. Independent checks that disagree and competing specialist values both
  withhold the summary. No averaging, free-form specialist claims or inferred currency conversion takes place.
- Both synthetic proposals pass the existing TypeScript supervisor check. The same check refused their modified
  call limits. The read-only GeFi product's tool schemas separate proposals from deterministic services.
  At the model pin `a81d26931d59006789e1157a0260df00c39da205` and inspected product main
  `f12a5ee394c9de6ccee896e7d6b2ba2d35013789`, the examined tool interface has blob
  `5824307147dab2ba4d60925f71bec0d5ccdc8132`. A separately reviewed product mapping remains necessary.
  [Pinned product tool schema](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/packages/ai-tools/src/index.ts#L1-L53)

## Reproduce

```bash
PYTHONPATH=tests uv run python -m inference.benchmark_finance_workflow --repeats 100
uv run pytest -q tests/inference/test_finance_workflow.py tests/inference/test_finance_plan.py
```

The benchmark replays three stages of the same synthetic calculation. The existing independent-clause planner
asks for clarification on the original dependent prose. The new port completes the same scope after the host
supplies a typed link and independently checked receipts. Repetition measures orchestration latency and
reproducibility. Engine latency and costs remain unmeasured.

Live use still requires signed-off product mapping, authenticated capability and receipt adapters, lawful
data access and an independent evaluation set. An eligible typed proposal is a supervisory input.
Both `executed` and `authoritative` remain false.

On the shared Linux host with Python 3.12.14, 100 replays produced one report SHA-256,
`a89cc3b0f93604beb7a6e08bc6ef427a8924399ede93a5b4d64092a2131801b8`. The same report digest
was reproduced outside the source tree from an installed wheel with only the locked runtime dependencies.
The trace includes two mock tool receipts and two independent checks. The mock engine receipts report
10 ms and zero microdollars total. Those fixture values carry no estimate of real cost.

| Workflow stage | Median wall time | p95 wall time |
| --- | ---: | ---: |
| Initial proposal | 11.69 ms | 58.52 ms |
| Linked proposal | 20.32 ms | 65.59 ms |
| Verified summary | 18.96 ms | 65.65 ms |

Peak traced allocation for a complete replay was 53,721 bytes. Other repository checks were running on
the shared host. These observations measure the replay code and in-memory ports.
