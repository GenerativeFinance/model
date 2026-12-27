# 0004. Reading and planning infrastructure as capabilities

Status: Proposed · 2026-12-26 · Refs #2, #12, #80

## Context

An engineering task sometimes needs a fact about running infrastructure. The Cloudflare connector can answer, but the
controller had no capability for it. ADR 0002 freezes `v1` when it is accepted, and says that any change then needs `v2`.
ADR 0002 is still a proposal.

## Decision

- `Capability` gets two values, `infra_read` and `infra_plan`. A document written before stays valid and keeps its digest.
- There is no value for a change. A person approves each change at the connector, with its own exact approval.
- A capability is not enough. An operator also grants one plan step a number of calls to named tools of one profile.
- The connector decides each call again and never learns of the grant, so a mapping here cannot widen its policy.

## Consequences

- An older reader refuses a new document that uses these values. It does not misread it.
- If a person accepts ADR 0002 first, this change needs `v2` contracts instead.
- `contracts/v1/gefi.ts` of the connector has a comment that says the controller has no such entry. Session A owns it.
