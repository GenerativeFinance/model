# Protocol review profile

Session 4 · Refs #19 · Product pin `GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205`

Reads one recorded call to a GeFi protocol component, says what the component documents that it answers, compares the
two, and says what may be claimed. **No verdict supports private federation, secure aggregation, differential privacy or
production use**, because no component at the pin provides them.

```bash
uv run gefi-model protocol-review cases/federation/captured/verifier-v2-genuine.json
```

Exit code 1 means the answer contradicts the documentation, or a claim goes too far.

Whether a whole round may be reported, with consent, cohort, accounting and withdrawal, is decided in
[`studies/`](studies/README.md).

## What each component supports

The full table, with every refusal code and a source line for each row, is
[`capabilities.v1.json`](../../src/gefi_model/profiles/protocols/capabilities.v1.json).

| Component | Role | Supported | Everything else |
|---|---|---|---|
| `fl-client` | Participant | Simulation on public synthetic data | Refused |
| `fl-coordinator` | Coordinator | Simulation. All participants share one process | Refused |
| `privacy-accountant` | Accountant | A conditional bound for one Gaussian profile, from a history the caller supplies | Production release always refused |
| `secure-aggregation` | Coordinator | Nothing | 410 for masking, 503 for valid aggregation |
| `zk-prover` | Operator | A labelled stub, and one fixed public research relation | Client and aggregation proofs refused |
| `zk-verifier` v1 | Coordinator | Nothing | 503 for every valid request |
| `zk-verifier` v2 | Coordinator | One numeric statement, in a loopback research mode | 503 unless started in that mode |

## Verdicts

| Verdict | Supports only |
|---|---|
| `contradicted`, `blocked` | Nothing |
| `refused_as_documented` | It was refused |
| `simulation_only` | A simulation ran |
| `stub_only` | A stub was written |
| `conditional_bound_only` | A bound was computed, if the history and the mechanism are as stated |
| `numeric_statement_only` | A public sum was verified. Its link to a round is `not_proven` |

`path` follows the request from the schema through mode, trust and backend to the answer. The trust step uses facts from
the authority, never from the request. A wrong round, an unknown cohort policy or a missing approval is reported even
where the component refuses for another reason, because at the pin most components do not check them.

## Found while mapping the contracts

- Secure aggregation and the prover accept `.` and `:` in a round identifier. Both verifier contracts refuse them, so a
  round named `round.1` can be aggregated but not verified.
- The version 1 result schema accepts `verified: true` from the prover `deterministic_stub`. The service never sends it,
  but a reader that trusts the schema alone would believe it.
- The version 1 aggregation request may state a cohort below its own minimum. Only the missing backend refuses it.
- The secure aggregation body has no version field.

These are observations for the product's owners. Nothing was changed there.

## Evidence

| Set | What | Class |
|---|---|---|
| `captured/`, 39 files | Real answers from the pinned Python code and from the two Rust services built from the pin | Integrated, synthetic input. Mock for `zk-verifier` v2, whose admission service was a stand-in |
| `cases.v1.json`, 85 cases | The 39 as they are, and 46 altered copies that must be caught or bounded | Mock |

One capture, `verifier-v2-genuine`, holds a real Groth16 proof over the public fixture. A stand-in played the product's
admission service. The captures were made on Linux x86_64 with Rust 1.97.0 in a debug build and Python 3.12, while the
product documents Rust 1.100.1 and Python 3.11.

```bash
GEFI_MODEL_PRODUCT_REPO=/path/to/gefi uv run pytest tests/isolation/test_protocols.py
```

With the variable, the test also checks every citation, and the shapes against 46 upstream fixtures. Without it those two
tests are skipped. `capture.py` explains how to record the answers again; keys and proofs differ each time.

## Limits

- The author of the rules also wrote the altered cases, so passing them says little about unfamiliar defects.
- The profile reads recorded calls. It does not read source changes, or judge the wording of a document.
- It checks a numeric statement with exact arithmetic. It does not verify a proof itself.
- `fzknum-fixture` was recorded only without its native library. A successful run is `blocked`, not accepted.
- The transport pilots under `secure-aggregation` were not run and are not in the table.
- Independent security review is pending. Any change in assurance language needs one.
