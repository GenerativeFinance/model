# 0001. Local supervised controller, separate from the product

Status: Proposed · 2026-12-24 · Refs #1, #2

## Context

GeFi engineers need cited answers and bounded repairs. The product's own
[ADR-0001](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/docs/architecture/ADR-0001-canonical-platform.md)
decides who owns product identity, state and calculations. An engineering tool must not gain any of that authority.

## Decision

- A Python 3.12 command-line controller runs on the engineer's machine. It has no server and no cloud dependency.
- It reads the product repository at a pinned commit and has no code path that writes to GitHub.
- One writer proposes a patch. A separate identity replays it. A named person decides.
- Capabilities are a closed list. Pushing, merging, deploying, network and secrets are absent from it.
- Runtime dependencies stay minimal. Today the only one is pydantic. SQLite comes with Python.

## Consequences

An accepted task ends as a local review packet that a person can turn into a product pull request. The tool can work with
no model at all, and says so. Hosted inference would need a new decision.
