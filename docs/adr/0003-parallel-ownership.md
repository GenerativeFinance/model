# 0003. One owner per path

Status: Proposed · 2026-12-24 · Refs #1, #2

## Decision

- `ownership.toml` maps each path to one session, using the paths that the issues assign. The longest match wins.
- Modules meet only at `gefi_model.contracts` and `gefi_model.ports`.
- New commands and contracts arrive as one file in `gefi_model/plugins/`, found at start-up. A faulty plugin is reported
  and skipped.
- Mocks live in `adapters/mocks` and report `integration: mock`. The controller copies that value into every receipt.

## Consequences

Sessions can work without editing shared files. The exceptions are `pyproject.toml`, `uv.lock` and `ownership.toml`,
which session 1 changes on request. Ownership is a convention that tests and reviewers check. Git does not enforce it.
