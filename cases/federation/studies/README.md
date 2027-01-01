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

## Terms, order and earlier rounds

Three more files say what surrounds a round. With them, the decision can only become stricter.

```bash
uv run gefi-model study-review cases/federation/studies/authority.json cases/federation/studies/evidence.json \
  --terms cases/federation/studies/terms.json --record cases/federation/studies/record.json \
  --exchange cases/federation/studies/exchange.json \
  --book /tmp/study-book.sqlite3 --key-file /tmp/study-key --at 2026-12-26T12:00:00Z
```

Expected: exit code 0, `strongest_claim` is `conditional_bound_recorded`, `release` is `withheld`, and only
`assurance_unavailable` is open. Without `--book`, `history_unknown` and `round_use_unknown` are open too.

| File | From | Holds |
|---|---|---|
| `terms.json` | The authority, for exactly one of its records | Policy of each institution, text and version of each consent, order of the rounds, approved backend versions, retention |
| `record.json` | The coordinator | Digest of the evidence, link to the round before, what the backend says about its run |
| `exchange.json` | The backend | The recorded call. `protocol-review` has to accept it as a simulation |

Each condition is listed in [`terms.v1.json`](../../../src/gefi_model/profiles/protocols/terms.v1.json).

- **Every institution has its own limits:** cohort, purposes, data, backend versions, epsilon, delta, retention. One
  institution without a valid policy leaves only `simulation_ran`.
- **The participant set has a commitment.** A member who is exchanged under the same revision changes it.
- **Rounds follow each other.** A skipped, repeated, late or wrongly linked round supports nothing. The authority can
  mark a round as abandoned, but not one that was decided.
- **Withdrawals, record versions and consent versions do not go back.** `StudyBook` remembers the newest ones.
- **Privacy cost adds up over all studies of a protected scope.** A receipt that leaves out an earlier exposure, states it
  with other noise or uses it for another cohort supports no bound. Neither does another scope in the same study, or a
  budget that was raised after something was spent.
- **A refused round costs privacy too.** `StudyBook` remembers it as an attempt. Later receipts have to list its exposures.
  If it had no usable receipt, submit the same round and cohort again with one. Until then, no later round of the study or
  its scope supports a bound. An attempt at a later round counts once that round is reached.
- **A study keeps its purpose and data.** Others need a new study. A consent for something else needs a new version.
- **`built_on_withdrawn`** says that an earlier round holds a participant who withdrew. All later rounds go on from it, so
  they support only `simulation_ran`. Begin a new study.
- **`overlap_reveals_few`** says that results of several rounds together would show a group below the limits of the study
  or of an institution, whatever way they are added and subtracted. For example, three rounds of six institutions can show
  three people although no two of them do. It does not remove a claim, because nothing is released.
- **`--reproduce FILE`** makes an earlier decision again and refuses if a file, the rules or a withdrawal has changed.
- **`--terms` with `--institution`** adds the institution's own policy and consent versions to its view. That its cohort
  or privacy limit was missed is not in the view, because that depends on the others.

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
3. With a `StudyBook`, `history().affected(authority, key)` lists the rounds. `contributed` holds the participant in its
   result. `built_on_them` came later and began from such a result. Compute both again without the participant.
   `only_decide_again` needs a new decision and no new result. `refused` lists rounds of which a refused attempt held the
   participant. If one left a result, do not use it. A record that lacks the consent or an earlier withdrawal gets
   `withdrawal_untraceable` in place of a list that could be too short.
4. For new work, remove the participant, raise the revision, let the others confirm, and open a new round. If the
   participant is in an earlier result of the study, open a new study.

To withdraw this tool, revert its commit. Nothing else depends on it.

## Tests

The [independent review](independent-review.md) records the composed consent, recovery and protocol controls, plus
bounded cohort and journal benchmarks.

```bash
uv run pytest tests/isolation/test_study.py tests/isolation/test_assurance.py tests/isolation/test_overlap.py \
  tests/isolation/test_federation_rounds.py
```

```bash
PYTHONPATH=tests uv run python -m isolation.timing
```

| What | Expected | Observed on 2026-12-26 and 27 |
|---|---|---|
| `cases.v1.json`, 84 cases with single faults and valid controls | Exactly the listed conditions | 84 of 84 |
| `terms-cases.v1.json`, 54 more for terms, record and exchange | Exactly the listed conditions | 54 of 54 |
| `rounds-cases.v1.json`, 34 sequences of rounds of six institutions | Exactly the listed conditions after each round | 34 of 34 |
| Overlap against trying every combination, all studies of up to 5 people and 3 rounds, or 4 and 4 | The same answer | The same |
| Study with a dropout, a withdrawal, old evidence, a new set and an unsupported claim | As described above | Passed |
| Input in reversed order | Same decision | Passed |
| Decision for 10, 100, 1,000 and 10,000 participants, without terms, one shared machine | No target | About 1, 8, 80 and 840 ms |
| The same after a withdrawal | A full decision again | The same times |
| Decision with terms, same sizes, busy machine | No target | About 3, 17, 200 and 2,900 ms |
| The same with ten earlier rounds | No target | About 3, 20, 240 and 4,200 ms |
| List of affected rounds, ten rounds, same sizes | No target | About 0.1, 1, 9 and 67 ms |
| Overlap of 2, 10, 30 and 60 rounds, 1,000 participants | No target | About 1, 2, 6 and 17 ms |
| Overlap search that reaches its limit | It ends | 1 to 2 s |

A withdrawal costs one new decision for each round of the study, and a new training run for each round that held the
participant or began from one that did. The second cost was not measured, because nothing trains here.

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
- **Whoever holds the key of the references can try names against them.** Use one key for references and another for
  commitments, as `make.py` does. The holder of the second one then finds no name. Nothing in the files shows whether a
  host did this.
- The bound assumes that every release uses a Gaussian mechanism with the listed noise and that the history is complete.
  Only a number that is too small is recognised as wrong.
- The overlap check assumes that a person's part is the same in each round. It misses a small group whose part merely
  outweighs that of others, and what institutions find out together. It cannot compare studies, because references differ
  in each. After 5 million steps it gives `overlap_unchecked`, for example for 24 rounds of 200 people with limits of 12.
- For the same reason, a withdrawal in one study does not show in another one. The institution has to report it to each.
- `StudyBook` knows only what was given to it. Privacy spent in a round that nobody reported is missing from the account.
- Whoever submits evidence can block a scope with an unusable receipt. Only a usable one for the same round and
  cohort opens it again. This is meant.
- Without `StudyBook`, nothing here compares rounds or studies. `RoundBook` only keeps a round from being decided twice.
  Tags of withdrawn participants stay in it, because the account needs their rounds.
- The public simulation takes at most 64 clients, so a larger cohort always has `protocol_record_missing`.
- `study_id` and `round_id` are copied to the output. Do not put a name in them.
- The author of the rules also wrote the cases.
