# How a financial agent may use a specialist

A design with a working rehearsal, for model issue 39. **GF-M76 is an interface candidate. The product owners have not decided on it.** Everything here ran with invented specialists, invented data and mocked engines. Canonical engines, product routes and the interface of the product stay in the GeFi repository, which this work did not read or change.

## Eight roles

`automation/finance/roles.ts` holds the table. A role has only what is listed.

| Role | May | Receives | Gives |
| --- | --- | --- | --- |
| Question interpretation | read the question | question text | one intent, or what is missing |
| Specialist selection | propose a route | intent, catalogue | route proposal |
| Data permission | decide on data access | project, principal, dataset | yes or no |
| Calculation | run a registered operation | approved route, permitted input | output with a digest |
| Evidence retrieval | read permitted evidence | permission receipt | evidence with digests |
| Answer generation | write a draft | outputs and evidence | draft answer |
| Scientific validation | judge scientific evidence | outputs, evaluation | independent judgement |
| Infrastructure operations | observe, propose a change | telemetry, receipts | report, proposal |

Nobody has these: deploy, rollback, change infrastructure, read or rotate a credential, change policy, approve, spend, trade, move money, write financial data, qualify a model, merge.

Infrastructure operations never shares a principal with a financial role. Validation is separate from selection, calculation and answer writing. Permission is separate from everyone who profits from a yes.

## The path of a question

1. **Interpret.** `interpret` matches whole words. Two meanings, or a missing company or period, give a question back. A wish for a forbidden action is refused.
2. **Propose.** `propose` picks the single registered specialist. A model may write the proposal instead. The next step treats both the same.
3. **Check.** `checkRoute` accepts closed fields, a registered specialist and engine in exact versions, registered and permitted datasets, and limits that are not larger than the registered ones. The result is `ready_for_supervisor`, with `executed: false`.
4. **Supervise.** A person or the supervisor starts a job. `superviseJob` binds it to a model version, an input vintage, a permission receipt and the engine that owns the numbers.
5. **Answer.** `checkAnswer` allows only numbers that the engine returned, with the same digits, sign and unit.

A refusal for a forbidden authority goes to security. The question text itself is not stored or passed on, only its digest.

## Contracts

| Contract | Made by | Content |
| --- | --- | --- |
| `gefi.agent.query.v1` | host | project, principal, digest of the text, company, period, currency |
| `gefi.agent.route-proposal.v1` | selection role | specialist, engine, operation, datasets, limits, expiry |
| `gefi.cloudflare.attempt-evidence.v1` | supervisor | calls, kind of failure, reason, receipts. Its digest is stored in the operational ledger |

## Supervised jobs

Model execution, backtest, scenario analysis, report generation and dataset validation share one supervisor.

- Permission, model version, halt and expiry are checked before every unit and again before the output is released.
- The first new unit is calculated twice. Different results stop the job.
- A backtest fold may not use data that is newer than its cutoff.
- An unknown cost stops the job, like a cost above the limit.
- A stopped job gives no output. After an outage, a lost process or an operator's halt it may go on from its last checkpoint, only for exactly the same inputs, and only when a person allows it.
- `financialCorrectness` is always `not_assessed`, and `infrastructureIsEvidence` is always `false`.
- `qualified_use` is always refused, because mocked engines cannot support it.

## Open before any real use

- The product decision on GF-M76, and the real envelopes of the product checker.
- Real specialists, each with an accepted evaluation. The evaluation framework of model issue 6 is on `claude/relaxed-edison-4cvwfi` and not on `main`.
- A comparison of this word rule with a small classifier. It was **not run**. The rule knows English words only.
- Forbidden wishes are found by a short list of patterns. It is an early refusal, not the boundary. The boundary is that no role holds the authority.
- Numbers written as words ("twelve") are not found by `checkAnswer`.
- Signed permission receipts from session B and the data owner. Here a port answers yes or no.
