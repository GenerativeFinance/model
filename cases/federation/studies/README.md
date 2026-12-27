# Federated study decisions

Session 4 · Refs #44 · Product pin `GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205`

Says what may be claimed about one round of a federated study, and names every condition that is not met. It reads
synthetic metadata from two files and contacts nothing.

**The release is always `withheld`.** Nothing at the product pin can verify an aggregate, so no input leads to another
answer. A decision never qualifies anything and carries `integration: mock`.

## Example

The key makes the commitments. This one is public and only for the example.

```bash
printf 'synthetic key, for the example only' > /tmp/study-key
```

```bash
uv run gefi-model study-review cases/federation/studies/authority.json cases/federation/studies/evidence.json \
  --key-file /tmp/study-key --at 2026-12-26T12:00:00Z
```

Expected: exit code 0, `strongest_claim` is `conditional_bound_recorded`, and two conditions are open:
`round_use_unknown` and `assurance_unavailable`. With `--book FILE`, the round is entered in a file and the first one
goes away. With `--institution REFERENCE`, only the view of that institution is printed.

Exit code 1 means that nothing is supported, or that the evidence claims more than is.

## Two documents

| Document | From | Holds |
|---|---|---|
| `gefi.model.federated-authority.v1` | The authority | Study, thresholds, privacy budget, participant set, consents, withdrawals, rounds. Valid for a day at most |
| `gefi.model.federated-evidence.v1` | The coordinator | Who contributed or dropped out, backend, accounting receipt, claims. All of it is a claim |

A number in the evidence never replaces one of the authority. If the authority gave no threshold, the condition is open.

## Claims

Each claim needs every condition of its groups. The table is
[`assurance.v1.json`](../../../src/gefi_model/profiles/protocols/assurance.v1.json). What it does not list supports nothing.

| Claim | Needs |
|---|---|
| `simulation_ran` | The parts belong to one closed, unused round of the present set, and the backend is the public simulation |
| `eligibility_held_on_metadata` | Also: consent, study approval and cohort |
| `conditional_bound_recorded` | Also: an accounting receipt with the complete history, within the budget |
| Release, secure aggregation, differential privacy, private federation, production | Nothing can support these |

## Rules worth knowing

- **A decision fits only its exact inputs.** Any change of a participant, a consent, a withdrawal, the evidence or the
  rules gives `decision_superseded` when `check` runs it again. It also ends with the first consent or approval.
- **A consent names one revision of the participant set.** A new set needs confirmed consents, a new round and a new decision.
- **A withdrawal counts at once**, also after the round. A contribution of that participant leaves no claim at all.
  Its privacy cost stays in the history.
- **One round, one result.** `RoundBook` remembers decided rounds across restarts. Note its head elsewhere.
- **At least three contributors and three institutions.** With two, each can subtract its own part.

## Nothing about participants leaves

- Participants and institutions appear only as references from `reference(key, study, kind, name)`. They differ in every
  study. The contracts refuse anything else, so a name or an address cannot enter.
- A decision holds no reference and no number of participants. Its commitments are keyed: the few possible members of a
  small cohort could be tried one by one against a plain digest.
- The view of an institution does not change with other institutions' data. It therefore names no study-wide result. It
  does show that the participant set has a new revision, because its own consents then need confirming.
- `accept_rows` gives the same refusal for a foreign participant and an invented one.

## Withdraw a participant

1. Add the consent to `withdrawals` in the authority's record.
2. Run `check` on earlier decisions. They are now superseded. Stop using their results.
3. For new work, remove the participant, raise the revision, let the others confirm, and open a new round.

To withdraw this tool, revert its commit. Nothing else depends on it.

## Tests

```bash
uv run pytest tests/isolation/test_study.py
```

```bash
PYTHONPATH=tests uv run python -m isolation.timing
```

| What | Expected | Observed on 2026-12-26 |
|---|---|---|
| `cases.v1.json`, 83 cases with single faults and valid controls | Exactly the listed conditions | 83 of 83 |
| Study with a dropout, a withdrawal, old evidence, a new set and an unsupported claim | As described above | Passed |
| Input in reversed order | Same decision | Passed |
| Decision for 10, 100, 1,000 and 10,000 participants, one shared machine | No target | About 1, 8, 80 and 840 ms |
| The same after a withdrawal | A full decision again | The same times |

The case `one-contribution-for-an-old-set` is the regression control. With the check on revisions removed, it is reported as
sound, and that test fails.

| Outcome | State |
|---|---|
| Real participants, consents, institutions or backends | `unavailable`. The contracts have no value for them |
| Secure aggregation and verification at the pin | `unavailable`. See the [capability table](../README.md) |
| Independent review, and legal review of what a consent must say | `not_run` |

## Limits

- **It compares metadata.** It cannot tell whether a consent was given, whether two participants are one person, or whether
  the authority's record is true. The host has to protect and authenticate that record and the caller of a view.
- **Whoever holds the key can try names against references and commitments.** Keep it with the authority.
- The bound assumes that every release uses a Gaussian mechanism with the listed noise and that the history is complete.
  Only a number that is too small is recognised as wrong.
- Two results for sets that differ by one person would show that person's part. Nothing is released today, so this is not
  checked. A later version that releases anything has to.
- `study_id` and `round_id` are copied to the output. Do not put a name in them.
- The author of the rules also wrote the cases.
