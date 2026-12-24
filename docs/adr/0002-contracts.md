# 0002. Closed contracts with canonical bytes

Status: Proposed · 2026-12-24 · Refs #2

## Context

Six sessions exchange documents, and receipts must identify exact bytes. Optional or defaulted fields would give one
meaning several digests.

## Decision

- Pydantic models are the source. JSON Schemas in `schemas/` are generated, and CI fails when they drift.
- Every document has a `contract` field such as `gefi.model.task.v1`, and all its fields are written out. Unknown keys,
  duplicate keys, coercion and floats are refused.
- Canonical form is UTF-8 JSON with sorted keys and no spaces. It is byte-compatible with
  [`canonical.py`](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/ci/intelligence/canonical.py)
  in the product. A document's digest is the SHA-256 of those bytes.
- Money is integer micro-USD, durations are integers, and ratios are a numerator and a denominator.
- `v1` is frozen when this ADR merges. A change of any kind needs `v2`.
- Core reason codes are listed in `gefi_model.errors.ReasonCode`. Codes are never reused with another meaning.

## Rules carried by the types

| Rule | Where |
|---|---|
| Full commit SHA, no path escape, pinned model revision | Field types |
| Hard maximum for every resource, at most three attempts | `ResourceBudget` |
| Unmeasured use is `null`, not zero | `ResourceUsage` |
| Every non-success has a reason code | `Plan`, `ToolResult`, receipts |
| A mock cannot claim real evidence or qualify | Receipts |
| Nobody reviews or qualifies their own work | `ReviewReceipt`, `QualificationReceipt` |

Rules that compare two documents are in `gefi_model.policy.checks`.

## Consequences

JSON Schema cannot express every rule. A consumer in another language must also apply the table above, or call
`gefi-model validate`. Digests detect change but do not prove authorship. Authentication is a separate, open decision.
