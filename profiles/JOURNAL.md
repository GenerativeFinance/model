# Session 6 journal

Restart here. Branch `claude/sweet-ride-oaxj3x`, stacked on the foundation branch `claude/sweet-hopper-1ubpim`.
Product pin `GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205`.

## State on 2026-12-26

Branch `cf/w5-a-intelligent-runtime`, pull request 112. Nothing was measured and no model was downloaded.

| Built | Where |
|---|---|
| Context budget, capability profiles, selection, fallback and abstention, clearance for private data | `adapters/inference`, `routing/select.py` |
| Router for financial questions. It proposes registered operations and never computes a figure | `routing/finance*.py`, `eval/routes` |
| Queue limits, turns between tenants, simulated fleet of one to four Macs | `capacity`, `experiments/capacity` |
| Paired comparison per domain (#47). The decision is made by the adaptation package | `routing/domains.py`, `eval/routes/finance-domains.json` |
| Sets of models on one host, largest context, evaluation configuration and its blockers | `profiling/hosting.py`, `profiles/` |

Next, in this order: a person observes a Mac with `probe`, decides on rights for one model, and places its weights there. Then
`readiness` has to come back empty. After that: `measure`, rebuild the matrix, replace the assumed speeds in `capacity`.
Independent, blinded cases are needed before any approach can replace the rules.

## State on 2026-12-24

| Issue | Built | Still open |
|---|---|---|
| #7 | Host probe, memory plan, model entries, approval, measurement protocol, cost, matrix | Real host, rights decision, any measured receipt, independent review |
| #10 | Port adapter, llama.cpp, MLX-LM and mock backends, streaming, cancellation, receipts | Approved host and weights, Metal, macOS |
| #22 | Routing engine, paired gate, versioned store with rollback, retrieval baseline | Qualified models, neural retrieval arms, blind evaluation |
| #25 | Leased queue, failure simulation, eight arrangements, break-even | Real speeds and power, issue #24, the agreed gate |

## Checks

| Check | Result |
|---|---|
| `ruff format --check`, `ruff check`, `mypy`, `gefi-model schema check`, `gefi-model doctor` | passed |
| `pytest`, without external paths | 283 passed, 17 skipped |
| `test_real_runtimes.py` with llama.cpp v1.2.0 and MLX-LM 0.32.2 on Linux CPU, scripted models | 11 passed |
| `test_upstream.py` against the product pin | 4 passed |
| Any candidate model, Apple hardware, Metal, MLX or llama.cpp speed | not_run |
| Apple Mac mini specification page | unavailable: blocked by the network policy |

## Corrections after a second read (2026-12-25)

An agent that had not seen this work read revision `bc26843` and reported 14 defects. All are fixed with regression tests.
The main ones: a runtime could outlive a killed host and free the host lock; a route, a comparison and a matrix row were
bound to names instead of digests; a caller who closed a stream was not charged; two sessions could break one receipt chain.
The author of the code made the fixes, so this is not an independent approval.

## Needed from people

1. An authorized Apple Silicon host, and permission to run the probe there.
2. A rights decision per model, by a named approver, and weights placed on that host by a person.
3. An independent evaluator (Session 5) for qualification and blind labels.

## Needed from other sessions

- **1**: use `LocalInference` through the `InferenceBackend` port. Review the ownership change for issue #25.
- **2**: `rerank_sources` accepts `RetrievedSource` tuples. A ranked `RepositoryIndex` would replace `GefiCorpus`.
- **4**: run the inference process as a separate user from the test sandbox.
- **5**: qualify a runtime profile with subject kind `model` and the profile digest. Keep fresh tasks away from this session.

## Next actions

1. Check the three host sizes against Apple's specification page.
2. When a host exists: probe, files, entry, approval, `measure`, then rebuild the matrix with the receipt.
3. Replace the declared speeds in `capacity/compare.py` with measured ones and run the comparison again.
