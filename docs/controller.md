# Engineering controller

The controller (issue #12) moves one task at a time from intake to a person's decision. It keeps everything in a local
SQLite journal, so it can stop at any point and continue later.

```mermaid
stateDiagram-v2
  [*] --> received
  received --> scoped
  scoped --> planned
  planned --> authorized: operator
  authorized --> proposed: lease holder
  proposed --> tested
  tested --> reviewed: another identity
  reviewed --> awaiting_human
  awaiting_human --> accepted: operator
  awaiting_human --> rejected: operator
  proposed --> authorized: failed or interrupted
  tested --> authorized: review not approved
```

From any active state a task can also end as `cancelled`, `timed_out`, `superseded` (the base or issue changed) or
`failed` (no attempts left). `controller/states.py` holds the full table.

## Guarantees

| Guarantee | How |
|---|---|
| One writer per path | A lease covers the plan's writable paths. Overlap is refused across tasks and processes, ignoring case |
| No stale writer | Each lease has a new, higher fencing token, checked on every call and again when a result returns |
| Counted execution | An operation is committed as started before it runs. After a crash it becomes `interrupted`. A retry is a new, counted attempt |
| Approvals bind exact bytes | Authorization names the plan and test manifest. The decision names the packet, and through it the patch and base |
| No self-review | Writer, evaluator and operator must have different names |
| No patch steers its own tests | A protected test, or a file that decides how tests run (`conftest.py`, `package.json`, `vitest.config.ts`), is refused. The authorized plan can name such a file exactly; a folder is not enough. The list has gaps, see [independent tests](#independent-tests) |
| Tamper evidence | Events form a hash chain, and so do all changes of rows. Documents are stored under their digest |
| Nothing leaves on unexplained state | Tests, model questions, connector calls and forge calls need one successful check of the whole journal in this process |
| No GitHub writes by any command | What the commands use can only send GET requests to one host, and accepts no credential |
| No automatic repeat after possible dispatch | The journal reserves each branch, commit, draft or notice under a stable key. A restart can adopt an exact effect confirmed by the forge. An uncertain effect stays blocked |
| No merge or approval | `ports.Forge` has no method for it, nor for marking ready, deleting or rewriting history |
| No infrastructure change | The capability enum has reading and planning only. The connector's own policy decides each call again |

## What is not guaranteed

- **Identity.** Names are claims. Anyone who can run the tool as you can name an operator. Every decision records
  `identity_assurance: claimed`.
- **Tamper proofing.** Someone who can edit the journal could rebuild every chain, or put an old copy in its place. Only a
  head that you keep somewhere else shows that.
- **Changes while it runs.** A process checks the whole journal once before its first effect, not before each one. It
  trusts the file in between, which only this user can write.
- **Exactly-once effects.** A command that was running during a crash may have finished. The controller does not know, so
  it reports the attempt as interrupted and does not count it as a pass.
- **Remote state.** GitHub and the journal commit independently. A competing remote change can occur after the final
  read or while a request is in flight. If the forge cannot confirm a possible write, an operator must investigate.
- **Containment.** The controller trusts the executor's report about isolation and shows it. It does not check it.

## The journal and its history

Tasks, leases, operations, permits and effects are rows that change. Each commit that changes one of them, or adds an event
or a document, also appends one record to the table `changes`: which rows, their new values, the time and the newest event.
SQLite triggers collect the rows, so no code path can forget one. The records form a hash chain.

`task verify` reads one snapshot, builds all rows again from this chain and compares them with the tables. A commit by another
process meanwhile belongs to the next answer. It also refuses a history that the controller could not have made: a permit
that is valid again, a counter that went back, a fencing token used twice, a finished effect that changed, a step that the
state machine does not have, a named document that is missing, or a changed trigger.

```bash
uv run gefi-model task verify
```

| Result | Meaning |
|---|---|
| `"history": "complete"` | Every row is explained from the first commit |
| `"history": "since_baseline"` | The journal is older than version 3. Its rows were taken over as they were, and nothing vouches for how they came about |
| `journal_corrupt` | A row, document, event or record does not fit. Nothing is repaired. Restore a backup |
| `journal_behind` | The journal does not contain the head that you noted: records were cut off, or it is another or older copy |
| `private_state_unsafe` | The file or a folder on the way is a link, belongs to somebody else, or is open to others, or a journal of SQLite is left without its database. It is left as it is. Look at it, then `chmod 700` the folder and `chmod 600` the file yourself |

**Note the head.** The output names the `head`. Keep the newest one outside this machine, and pass it later as `--head HEAD`.
A backup is a sound journal of an earlier time, so without a noted head nobody can tell.

**After you restored a backup**, end what it still permits before you do anything else:

```bash
uv run gefi-model task void --operator alice --reason "restored the backup of Monday"
```

This withdraws every permit, removes every lease, makes every authorization too old to count, and moves the fencing tokens
past any that the lost part gave out. Teams, handoffs and opinions stay, because they limit a task. Each open task gets an
event that says so. Authorize a plan again to go on. An effect marked `dispatching` or `in_doubt` stays blocked until
the forge confirms it. Legacy `started` effects follow the same rule because their dispatch status is ambiguous.
Taking over an older journal also withdraws permissions.

**Time.** The latest time that the journal saw is kept even if the request is refused. So a clock that steps back does not
revive what expired.

**Cost**, measured by `tests/integration/journal_benchmark.py` in a cloud container with 4 cores, on invented tasks with six
events each. A commit is held up while a check reads, and waits up to 10 seconds.

| Events | Check p50 | Check p95 | Runs | Commit p95 (synced) | Longest wait of a writer | File | Memory |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1,000 | 25 ms | 42 ms | 20 | 1.1 ms | 20 ms | 1.8 MB | 37 MB |
| 10,000 | 193 ms | 226 ms | 6 | 1.5 ms | 352 ms | 17 MB | 44 MB |
| 100,000 | 2.1 s | 2.4 s | 3 | 2.4 ms | 2.7 s | 170 MB | 107 MB |

Other tests ran on the same machine, and with so few runs p95 is the slowest run. Beyond some 300,000 events a writer could run into its limit during a check.

## From a reviewed packet to a draft

`controller/publication.py` works against a forge. There are two:

| Forge | Where | State |
|---|---|---|
| `adapters/mocks/forge.py` | A local bare Git repository without a remote | Used by `rehearse` |
| `adapters/github/forge.py` | One test repository on GitHub | Off. No command or setting makes one, and it has never met GitHub |

1. An operator permits one exact packet. Another packet, a withdrawn permit or a moved base is refused.
2. `publish` makes a branch, a commit and a draft. A repeated call or a crash at any point makes no second one.
3. `intake` reads reviews and CI, see [checks and reviews](#checks-and-reviews). Their text is untrusted, and only findings
   about the current commit count.
4. `revise` starts a new, counted attempt under a new lease. A later packet needs its own permit.

`controller/attention.py` lists what a person should look at: expired leases, abandoned tasks, overlapping work, effects whose
result is unknown, and pull requests whose task has ended. It changes nothing.

`controller/infrastructure.py` asks the Cloudflare connector. The task, the plan step, the operator's grant and the connector
have to agree. A grant names the agent, the tools, the profile and a number of calls. The connector does not know the grant,
so it never replaces a decision there. See [ADR 0004](adr/0004-infrastructure-capabilities.md).

`ports.RunGate` puts session 4's operating limits around each run: machine time, tries, health and the emergency halt.

## The GitHub forge

It needs a `forge-grant` of an owner: one repository with GitHub's own number, one account, one base branch, a number of
writes, the people whose reviews count, and at most seven days. The product and this repository can never be granted. The person who runs it writes a small
program that passes a token and the grant. The adapter then sends only what is in its closed list of routes:

| Can | Cannot, because no route or body for it passes |
|---|---|
| Read branches, commits, files, pull requests, reviews and checks | Read secrets, settings or another repository |
| Make a branch under `gefi/`, and move it forward | Touch another branch, force or delete |
| Open a draft and add a comment to it | Mark it ready, review, approve or merge, or comment elsewhere |
| Add, change and delete ordinary files | Touch `.github`, `.gitmodules` or `.gitattributes` |

- The token has to belong to the account of the grant. GitHub answers that for a person's token. A token of a GitHub App has
  no such answer and is refused, until an owner decides how an App proves its name.
- `publish` moves the branch only while the pull request is open, a draft and on the permitted base. The permit is read once
  more right before that. After a lost answer a commit counts as ours only if its files are exactly the reviewed ones.
- Pass `read_source` to `PublicationDesk.publish` for tasks submitted with a GitHub intake snapshot. The callback must
  read a fresh snapshot through the intake port. The controller verifies the snapshot, base and expected publication head
  and checks that the effect reservation and permit still allow the write at each adapter mutation. The resulting commit must contain
  the reviewed change, and the draft must identify that exact head.
- The grant's end is checked before every write, also in the middle of a commit. The number of writes counts for one running
  program: a restart counts anew.
- The repository's number is read again before every write that somebody can see. If the name now leads to another repository, the
  write is refused.
- A new pull request that is no draft, or that lies in another repository, stops the publication. A person has to look.
- The grant names each reviewer by login and by the number of the account. A login that somebody else took over does not count.
- Only a review by a person whom the grant names can ask for a revision or count as an approval. A grant without reviewers is
  valid, and then nobody's review counts.
- An effect that only reached `reserved` can be attempted again after its reservation expires. The controller records
  `dispatching` before calling the forge. From that point, recovery reads remote state and records a matching result if
  it can confirm one. If it cannot, `publication_in_doubt` calls for operator review. Preserve the journal and capture the
  remote branch, commit, draft and notice identities before deciding how to proceed.
- The branch name comes from the task, and GitHub makes a branch only once. So two controllers cannot open two drafts for one
  task. Leases on paths exist only inside one journal.
- `attention` lists a branch of the workflow that has no known task, or whose task ended.

Its tests run the whole path to a draft, with every crash and lost answer, against an imitation of GitHub's API over a local
repository. Whether the real API answers the same is `not_run`. For that an owner names a test repository.

## Checks and reviews

`intake` compares what GitHub reports with a `check-policy`: a person names each check that has to pass on one branch of one
repository, who may report it (`app:15368` is GitHub Actions, `account:NUMBER` sends commit statuses), and if wanted the
workflow file and its event. The caller passes the policy to `PublicationDesk`. No policy exists for a real repository, and
nothing here reads or changes the settings at GitHub.

| Outcome | When | What it leads to |
|---|---|---|
| `person_decides` | Every required check passed on this commit, and both lists were read to their end | A person can look. Nothing is approved or released |
| `revise` | A required check failed on this commit, or a named person asks for changes | A writer may start the next counted attempt |
| `waiting` | Everything else, also if there is no policy | Read again later |

The receipt (`pull-feedback.v2`) names the policy, the commit, and for each required check its number, workflow, run and attempt:

| Status | Reason | Meaning |
|---|---|---|
| `passed`, `failed`, `pending`, `skipped`, `canceled` | `reported` | What GitHub says. `neutral` is `skipped`, a time limit is `failed`, `action_required` is `pending` |
| `pending` | `workflow_runs` | The check is done, but its workflow still runs and may repeat it |
| `missing` | `not_reported` | No check has this name, however many others are green |
| `missing` | `other_commit`, `other_source`, `other_workflow`, `other_event` | Something else has this name |
| `missing` | `not_in_last_attempt` | It comes from an earlier attempt, or a workflow wrote it through the API and no job did |
| `ambiguous` | `several_workflows`, `same_name_twice` | Two checks fit. Name the workflow and event, or rename a job |
| `unavailable` | `throttled`, `not_found`, `too_many_pages`, `unexpected_response`, `changed_while_reading` | The list was not read to its end, so nothing in it is used |

- A failed check that nobody requires is listed under `other_failures`. It costs no attempt.
- Of each named person the last opinion about this commit counts, by the number of the account. A comment changes nothing.
  A dismissed review ends an opinion, and an earlier one does not return.
- The pull request is read again at the end. If it was closed, redirected or got another commit, nothing is kept.
- Each additional workflow and page of checks or jobs adds provider reads. The rehearsal below counts all calls for a
  complete run, including fresh source, commit and check verification.

A published task uses `PublicationDesk.accept(task_id, operator=..., packet_digest=..., head_sha=...,
feedback_digest=..., reason=..., read_source=...)`. The operator must differ from the patch author and replay reviewer.
Acceptance requires a currently approved review from a named forge reviewer on the exact head, all required checks
passed, and a fresh observation matching the displayed feedback. The observation binds the required check run identities
and the latest named review identities. If the source, commit, review or check identity changes, refresh the evidence
and review it before deciding. Older feedback documents can still be read. They need a fresh observation before use for
acceptance. This decision records a local journal event. GitHub keeps its draft and its independently managed review state.

The shapes of the answers were compared once with GitHub's answers about a public commit of this repository, read without the
adapter. How GitHub lists jobs that a partial repeat left out was not seen. If they are absent, the check is `missing`.

## Supervised repair with publication recovery

```bash
PYTHONPATH=tests uv run python tests/controller_rehearsal.py --replays 5
```

After installing the wheel in a separate environment, run the same fixture from a temporary directory with
`PYTHONPATH=/path/to/checkout/tests /path/to/clean/bin/python /path/to/checkout/tests/controller_rehearsal.py --replays 2`.
Only the fixture helpers come from the checkout. The controller comes from the installed wheel.

The rehearsal uses mock GitHub APIs and a temporary bare Git repository. It acquires a versioned issue snapshot,
plans a one-file repair, tests and replays the reviewed patch, starts draft publication, and drops the draft response.
A new controller instance reconciles the draft, reads the required check and named review on the repaired commit, and
records a separate operator decision. It verifies the journal at each of the nine lifecycle stages and checks that repeated
publication and acceptance leave one branch, one repair commit and one draft.

Five synthetic runs in the Linux Cloud container had identical evidence. Median wall time was 1,295 ms (range 1,072–1,653 ms)
and peak process RSS was 43.1 MiB. Each run recorded 24 task events, 224 mock REST reads and six mock REST writes. Wall time
includes a lost acknowledgement and repeat calls. The benchmark exercises local Git and SQLite. Live provider quotas,
network latency and runtime resource use remain unmeasured. The fixture commit is `31f36c7bdba7e440c2dfe8bedf348ef11c196f05`,
the packet is `325ecb657f265d9b43a20b3def20aec8915facaf58263ac1a37d689e41605707`, and the verified journal head is
`e14c0c1e4963992c74066314831d02c745349fd1060c7e89b282d5cc09548411`.

Before a real pilot, an owner must approve a dedicated test repository and scoped credentials, name the exact workflows
and provenance required for CI, and authorize an isolated machine and inference runtime (#10 and #13). An independent
fixture custodian must freeze the failure and passing tests ahead of the candidate. A reviewer must verify the protected
runner and exact repair commit (#162), and a named operator must decide from the verified packet. Preserve the journal
checkpoint externally and rehearse restore, permission withdrawal and ambiguous write reconciliation with the repository
owner. The rehearsal reports `identity_not_authenticated`, `mock_component`, `no_model`, `isolation_not_enforced` and
`independence_unknown`. The controller uses the attempt and fence concepts in the pinned GeFi durable job contract.
[GeFi durable job contract](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/apps/api/src/durable-jobs.ts#L12-L25)

## Specialists that work together

A specialist agent is a configuration, not a program. [specialists.json](../src/gefi_model/controller/specialists.json)
holds nine of them, and all use the one controller, journal, sandbox and forge.

| Specialist | Writes | Gives an opinion on others' work | Reviewed by |
|---|---|---|---|
| `software-engineering` | documents, workspace manifest and lock file | no | QA, security |
| `typescript` | apps and packages | no | QA, security |
| `python` | evaluation code, tests of the quant engine | no | QA, security |
| `financial-model-engineering` | quant engine | no | QA, security, quantitative research |
| `rust`, `infrastructure` | nothing | only if an operator adds it to a team | |
| `qa-testing`, `security-review`, `quantitative-research` | nothing | yes | |

Each entry declares its responsibilities, the kinds of knowledge it may and may never be given, its tools, its limits,
the evaluations that have to exist, and the conditions under which it stops for a person. A roster is refused if an entry
has more than its controller role allows, writes without a reviewer, or is reviewed by somebody who can write. `rust`
only reads because the product keeps those paths review-only for agents. `model_area` names the area of session A's model
binding by its name. Nothing here loads it, and no field can say that a specialist is qualified.

An operator assigns a team to a plan before the first attempt. From then on the controller enforces, also after a restart:

- only the assigned writer gets the lease, and an infrastructure grant names only tools of an assigned specialist;
- every reviewer gives one opinion on the exact tested proposal. A new candidate needs new opinions;
- a missing opinion, an objection or an unanswered escalation keeps the packet back;
- some conditions follow from the documents, such as the last attempt, a changed lock file or a patch above its limit.
  No specialist can leave those out;
- a new plan needs a new assignment, and every member and the operator are different identities.

An opinion is not an approval. The independent replay and the human decision on the packet stay as they were. An answer of
an operator lets one proposal go on to that decision. `stop` ends the proposal, and the writer needs a new candidate.

A task without a team works as before. The kinds of knowledge are a declaration for the code that builds a request: the
controller stores no sources of its own, so it cannot check them.

## Handoffs between agents

`controller/handoff.py` records how agents pass work to each other in one task: research, planning, coding, testing, security and
review. `HandoffDesk.give` writes a `gefi.model.agent-handoff.v1`, and `take` accepts it.

- A handoff holds the digests of the task, the plan and the proposal, the two agents, the paths, the open points and evidence. The
  evidence must be a document of this very task in the journal, and the paths must lie in the task's scope.
- Only the receiver can take it, and only what somebody took can be passed on. So the handoffs form one chain without gaps.
- Who codes in a task never tests or reviews it, and the other way round. The author of the proposal judges nothing. If an operator
  assigned a team, the parts of the team hold.
- Another plan or proposal makes a handoff outdated. It can then no longer be taken.
- A packet does not go to a person while a handoff about the current proposal waits for its receiver. An operator can withdraw it.

A handoff permits nothing. The lease, the team and the human review decide as before. The names of the agents are claimed, as
everywhere in the controller.

## Questions to a specialist runtime

`ConsultationDesk` puts a question to a specialist of the local runtime, inside one authorized plan step. The desk knows the
runtime only through `ports.Specialists`. [plugins/specialists.py](../src/gefi_model/plugins/specialists.py) joins it to Session 6's
`SpecialistRuntime`.

1. An operator permits named specialists, the agents that may ask, the tools a specialist may propose, and a number of calls.
2. An agent asks. A question has no time in it, so the same question is one document and is answered once. The file types or a router name
   the specialist. The name has to be on the permit.
3. The service runs it. The call, its most expensive use of tokens and a fencing token are committed before it starts. Writers and
   questions share the token budget of the plan. The operations gate, if there is one, can refuse or void the run.
4. The answer counts only if it names this request, this specialist, the same binding and a model, and stays inside the reservation. A
   reviewer's question about a proposal never counts if the model that wrote the proposal answers it.
5. A specialist's patch becomes a candidate through `propose`, which applies every rule for a patch. The packet names the model and the
   question.

| What happens | Result |
|---|---|
| No specialist, several, no model, a refusal, a fault or a stop | `needs_person`. An operator chooses a specialist or closes the question |
| A crash while a call runs | The call stays counted. After its deadline, `run` makes a new counted call. A late answer is refused |
| A crash after the answer was recorded | `run` returns it and asks nobody |
| A reviewer of the task disputes an answer (`escalate`) | The answer cannot be used until an operator keeps or closes it |
| An operator closes the question, withdraws the permit or cancels the task | The runtime stops at its next event, and no other model starts |
| The proposal changes | Open questions close. An earlier answer is outdated. A disputed one still waits for an operator |

No packet goes to a person while a question is open. An answer approves nothing, and one from a simulated session makes the task a mock.
A specialist's time limit has to fit into the step: Session 6 allows 300 seconds.

`gefi-model specialists list` shows the specialists, their limits and the evaluations that are still open. `gefi-model specialists assign`
shows who would get a task. Neither loads a model. No command runs a real model, because none is approved.

## Documents of other sessions

`controller/peers.py` reads these documents and imports no other session's package. A plugin or a test joins the parts.

| Document | From | What the controller checks itself |
|---|---|---|
| `gefi.model.specialist-result.v1` | Inference, the specialist runtime | The seal, the exact request, the specialist and its version, and that nothing in it claims to be executed, qualified or authoritative. Only a proposed patch is used, and it goes through the same limits as any other |
| `gefi.model.context-package.draft` | Repository | The digest, the commit, whether each item may be read, and every gap that the task cannot do without |
| `gefi.model.study-report.v1`, `gefi.model.study-generation.v1` | Evaluation | The digests, the commit of the product and that both belong together. It lists each claim that a person has not decided, and what is open about the model. It never counts in favour of a model |
| `gefi.model.venture-receipt.v1` | Evaluation | The digests of input and output, tenant, model version and engine, and every figure exactly. One cent is a difference |

`controller/trace.py` follows one question through six steps: identity, data rights, proposal, calculation, scientific
status and marketplace standing. Each component answers for a scope, and the trace compares that scope at every step. It
stops at the first refusal, so later components are not called. The record is `gefi.model.specialist-trace.v1`. It always
says `authorizes: nothing`, and with a mock in it the best outcome is `simulated`. See the
[walkthrough](../connectors/cloudflare/notes/F/walkthrough.md).

`differences(before, after)` compares two traces of the same question. It names all evidence that was replaced, is gone or
is new, and every new refusal. A monitor can use it to withdraw what a release rests on.
`tests/integration/test_platform_lifecycle.py` does that with session D's release rehearsal: question, shelf, a specialist's
answer, two generations, a changed input, the way back, and the withdrawal of the source. It gives the same record from
every clean start, and it is stopped once at every write. All of it is a mock, so no version is ever offered.

What later became true may judge the answer, if it was not its input. `tests/integration/test_outcome_lineage.py` asks session
E's pairing for that (issue 133). It is skipped until that part is in `main`.

One link is missing between real parts. The catalogue identifies a specialist by its profile, and the runtime by its
binding. No document says that the two belong together, so the shelf answers `runtime_lacks_this_version`.

## Independent tests

A list of file names cannot know every way in which a patch steers the tests that judge it (issue 162). Only the runner
knows which configuration, setup files and imports it took from the base commit. It can say so in one
`gefi.model.independence-answer.v1` for the writer's run and one for the replay. The controller asks for both at the handoff,
through the `independence` argument, and keeps what it got in the journal.

A run counts as independent only if the statement is about exactly this run, valid now, no mock and not made by the author.
Otherwise the packet gets a reason under "Not proven", for a person to judge:

| Reason | Meaning |
|---|---|
| `independence_unknown` | Nobody answered |
| `independence_undetermined` | The runner could not resolve something |
| `independence_unsupported` | Nobody can tell for this test runner, today for example Vitest |
| `tests_not_independent` | The candidate changed something that the tests use to run |
| `independence_of_another_run`, `independence_stale` | The statement does not fit this run, or not now |
| `independence_claimed_by_author`, `independence_is_mock` | It is no evidence |
| `tests_changed_by_candidate` | The candidate changes a test or a file beside tests, whatever the runner says |
| `harness_changed_by_plan` | The authorized plan allows such a change, whatever the runner says |

A good statement takes away one reason. It approves nothing. It is about the tests and not about the code under test: code
that ends the test process in a clever way can still fool a runner. A helper that a test imports from a
folder that is not named after tests can also pass as code under test. So a person still reads the patch.

To join a runner, wrap it once and give the same object to `run_tests`, to the evaluator that replays, and to the
controller:

```python
witness = Witness(runner, Principal(kind="service", id="runner-1"))
controller = Controller(journal, settings, independence=witness)
controller.run_tests(lease, witness)
```

The runner needs `statement(request, result, issued_by)`. Session B's isolated runner has it from pull request 224 on. The
witness knows only the runs of its own process, so after a restart the packet says `independence_unknown`.

## Rehearsal

```bash
uv run gefi-model rehearse --help
```

The wheel contains the default rehearsal cases. Run `gefi-model rehearse bug-repair` from any working directory with
Git and Node installed. The default requires the pilot namespace probe to pass. Use `--no-isolation` for the bundled
synthetic cases on a host where the probe fails. `--dir` explicitly selects other cases.

It takes three invented tasks, a dependency upgrade, a documentation change and a repair, from intake to a draft on the local
forge, with one failed CI run and one revision. A `simulated-operator` stands in for the person who authorizes the plan and
permits the draft. Nobody stands in for the reviewer or for the final decision, so each run stops there. Everything is marked
`mock`, the candidate patches come from the case file, and no result says how well a model repairs code.

`uv run gefi-model rehearse --dir pilots/families` runs five repairs of different [kinds of faults](../pilots/families/README.md).
In each one the first candidate looks right and passes the frozen tests, and a check that only CI runs refutes it.

`uv run gefi-model rehearse --team` runs four more tasks from [pilots/team](../pilots/team/README.md), each with three or
four specialists.

## One question to the GF-M38 specialist

`specialist-rehearsal` takes one read-only question from its task to an answer. Company, amounts, rights, model and its
reply are invented and come from a file in the package. The data store, the router, the guarded inference session, the
reference engine and the check of explanations are the real components of the other sessions. Every record says `mock`, and none qualifies anything.

```bash
uv run gefi-model specialist-rehearsal example run-1 > task.json
uv run gefi-model specialist-rehearsal authorize task.json --operator you
uv run gefi-model specialist-rehearsal run task.json --backend fixture --grant <digest> \
  --answer answer.json --summary runway.txt --timings times.json
uv run gefi-model specialist-rehearsal show run-1
uv run gefi-model specialist-readiness timings run-1 times.json
```

The steps are identity, rights, selection, calculation, inference, explanation and delivery.

- **No backend is the default.** `--backend local` is for a real model. It has no parts yet, so it names what is missing and
  ends. Nothing falls back to the fixture.
- **One authorization, one start.** It names one task and ends after 15 minutes unless you say otherwise. Whoever asks cannot
  authorize. Going on after an interruption needs a new one. Operator names are claims, not a login.
- **Looked up again.** Identity, rights, clearance, budget and authorization are checked right before each of the two calls
  and right before the answer is handed over.
- **No call twice.** A call is written down before it is made. If the process ends before the answer is written down as well,
  the run ends with `call_outcome_unknown`, and the call counts as made. A recorded refusal ends the resumed run with
  the same refusal and the calls already consumed. The authorization check and reservation share a transaction, as do
  the authorization check and successful delivery record. A call whose reservation already committed can still finish.
- **The engine gives the amounts.** The explanation is shown only when session D's check accepted all of it and it holds no
  free text. Otherwise the outcome is `calculation_only`. The output byte limit also covers the combined answer.
- **Authorize the exact scenario.** The profile pin covers the approved request, input table and cutoff, required evidence,
  and independent oracle. Fixture runs also check the entity, period, currency and decision time. An unsupported request for
  a different assumption requires a new scenario and authorization. Recreate tasks issued before workload pins were added.
- **Verify every posting.** The fixture calculation and Session D's independent derivation must agree on the cash projection,
  freshness, scenario and hiring amounts before any inference. Exact ratios can have different integer representations.
  The calculation step records the independent oracle and verified output digests.
- **The record is public, the answer is not.** The record holds digests, codes and counts. Question, amounts and texts stay in
  `specialist-runs.sqlite3` in the state folder and in newly written private outputs. `--summary` writes a mode-0600
  analyst note with exact amounts, posting periods, crossings, the funding scenario, and checked evidence references.

To switch all runs off, use `specialist-rehearsal disable`. `cancel` ends one run and `revoke` takes one authorization back.
All three also stop a run that is under way, before its next step.

| Code | What it means | What to do |
|---|---|---|
| `specialist_backend_disabled` | No backend was chosen | Add `--backend fixture` for a rehearsal |
| `specialist_backend_unavailable` | A real run has no parts yet | See `missing` in the output |
| `grant_expired`, `grant_used` | The authorization is over | Authorize again. The run goes on where it stopped |
| `grant_of_another_task` | The task was edited after it was authorized | Authorize the task as it is now |
| `call_outcome_unknown:...` | The run stopped during a call | Look at the backend, then use a new run key |
| `engine_changed`, `model_changed`, `profile_changed`, `policy_changed` | What is installed is not what was pinned | Look at the change, then make a new task |
| `evidence_changed:...` | Something changed since the run began | Look at the change, then make a new task |
| `evidence_withdrawn:...`, `evidence_expired:...` | The right to use it has ended | Ask its owner |
| `budget_exceeded:...` | A limit of the task was reached | Authorize a task with another budget |
| `fixture_question_unsupported`, `route_clarify` | The fixture lacks an approved interpretation or scenario for the question | Review the assumptions and authorize an exact request |
| `independent_calculation_disagrees` | The independent runway derivation disagrees | Inspect the pinned inputs and projections before any explanation |
| `request_timeout`, `transport_interrupted` | The model was stopped or broke off | Look at the backend, then use a new run key |
| `model_reply_malformed`, `tool_call_without_tools` | The reply is no list of claims | Nothing was shown. Use a new run key |
| `validator_missing` | Session D's check is not installed, or not in version 2 | Use the calculation alone |
| `run_record_altered` | The stored run is not what was written | Keep the file, use a new run key |
| `package_asset_missing` | The installation is incomplete | Install the wheel again |

**Limits.** A model that hangs is stopped after the time budget of the task, at most 30 seconds, and all tokens that were
reserved for it count. The engine has no such limit. The store commits delivery before the optional answer file is
written. If that write fails or the process exits, retry gives the public receipt. There is no authorized private replay
command. The operator should treat an ambiguous output file as incomplete and use a new run key under fresh authority
if the answer is still needed. The guarded session runs a script, and its own receipts are not retained.

### What is missing before a real one

```bash
uv run gefi-model specialist-readiness check rehearse
uv run gefi-model specialist-readiness check benchmark --subject subject.json --evidence clearance.json
```

There are three separate questions: may it be rehearsed, may it be measured, may its result be used. Each has its own list, and
a yes to one is no yes to the next. A measurement does not ask for a qualified model, because the measurement comes first. No
report is a permission: `permits` is always `nothing`. The command only reads and opens no connection.

Evidence counts for one exact model, host, tenant, protocol and commit. It is refused when it is a mock, expired, from the
future, about another subject, of a class too weak, or when a newer decision says no. Even then it counts only if the producer's
own check confirms it now. None of these checks is joined yet, so today every piece of real evidence ends as
`evidence_not_verified`, and `benchmark` and `use` are always blocked. Withdraw a decision at its producer. A newer document with
`"verdict": "no"` also ends an older yes here. The receipts stay with their producers; hand over documents that point to them.

`timings` joins what several components measured about one run. Stages that overlap count once in `busy_ms`. Estimates stay
apart, a stage that nobody measured is unknown and not zero, and there is no price per task without prices or without an
accepted task.

#### First approved local run checklist

Run the installed-wheel smoke from an empty directory with the checkout path used only to launch the standard-library
smoke script. Use an isolated Python invocation so the checkout cannot satisfy imports.

```bash
gefi-model --config operator.toml specialist-readiness check rehearse
gefi-model --config operator.toml specialist-readiness check benchmark --subject subject.json
gefi-model --config operator.toml specialist-readiness check use --subject subject.json
/path/to/clean/bin/python -I /path/to/checkout/tests/integration/wheel_rehearsal.py /path/to/clean/bin/gefi-model
```

The smoke runs two explicitly authorized GF-M38 fixture explanations from fresh SQLite state, reads their public
receipts on repeat and checks zero calls for disabled, unavailable local and unapproved modes. It also reproduces a
synthetic repair defect, records a failed check on the first draft commit, checks the revised draft commit and stops
before human review. Keep the report with the wheel hash and tested revision. It contains timings, counts, synthetic
commit identities and readiness reasons. It excludes the authorization token and the answer payload.

#### GF-M38 scorecard replay

The [advanced inference scorecard](https://github.com/GenerativeFinance/model/pull/314) selects the pinned
deterministic tool for amounts and retrieval as the controlled comparison for explanations. The wheel smoke
checks the exact six monthly postings and verifies the amount's currency, period and precision, the citation's
source scope and quote offsets, and the links from calculation and explanation to delivered answer. An answer
with a one-cent error falls back to the same deterministic receipt with no explanation. Withdrawal of the
required source stops before calculation or inference. A repeated request returns the public receipt without a
new attempt. The explained run uses one calculation, one scripted generation and 39 fixture tokens. Actual
cost and independently accepted tasks remain unknown. The declared cost check counts failed effort, review and
energy, keeps the denominator undefined at zero acceptances and records unmeasured energy as missing.

To run the scorecard and pinned product checks together, use a locked wheel build and a new environment outside
the checkout. Set `scorecard` to the archived JSON from PR #314 and `product` to a read-only GeFi clone that
contains commit `a81d26931d59006789e1157a0260df00c39da205`.

```bash
checkout="$PWD"
scratch="$(mktemp -d)"
uv lock --check
uv build --wheel --out-dir "$scratch/dist"
uv export --locked --no-dev --no-emit-project --no-hashes -o "$scratch/requirements.txt"
uv venv "$scratch/clean"
uv pip install --python "$scratch/clean/bin/python" -r "$scratch/requirements.txt" "$scratch"/dist/*.whl
cd "$scratch"
clean/bin/python -I "$checkout/tests/integration/wheel_rehearsal.py" clean/bin/gefi-model \
  --scorecard "$scorecard" --product "$product" --wheel dist/*.whl > gf-m38-rehearsal.json
```

The optional checks verify the installed package against the wheel, bind the original scorecard SHA-256
`4b8658dfb334377fec202b28fecb5069ea4a64a63a4f10a73e61f4c272c9444c`, and replay the GeFi cash and runway
source blobs at the exact pin. The fixture closes at USD -2,200.00 on 2026-06-30 and crosses zero on
2026-05-31 within the modeled projection. The pinned kernel and the installed reference agree on the full
numeric projection. The two kernel-specific metadata fields are verified separately. The kernel reports
`not_run` for the experiment and `unsupported_complete_workload` for assurance. Its numerical replay uses the
same invented inputs as the wheel. [Pinned runway kernel](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/services/quant-engine/gefi_quant/runway.py)

To recreate the scorecard in another environment, use the commands at its producer revision
`bf7efb2562eeda126b4f546ceb18a0da20b502ca`. Supply the independently recorded digest of the local run via
`--scorecard-sha256` because timings change the bytes. The smoke records that report as a regeneration.
[Scorecard reproduction commands](https://github.com/GenerativeFinance/model/blob/bf7efb2562eeda126b4f546ceb18a0da20b502ca/experiments/capacity/advanced-inference.md#reproduce)

The first approved run still needs a reviewed product engine and workload, current rights for the data and model,
the exact runtime on an approved measured host, and operator authorization. Independent review needs a
custodian-controlled benchmark with paired tool and retrieval comparisons, frozen acceptance thresholds and a
reviewed cost per accepted task. That cost requires measured energy and reviewer time and includes failed
attempts. The wheel replay keeps live selection disabled. [GF-M38 qualification dossier](../eval/GF-M38-DOSSIER.md)

For a matched development comparison after the same independently verified fixture calculation, run
`uv run python tests/integration/benchmark_specialist_controls.py --samples 20`. The fixed template supplies exact
values. The retrieval control adds the authorized fixture citation. The scripted control uses the guarded synthetic
runtime. All three are checked by the same evaluator. The report measures local explanation and verification time
and records actual calls to the scripted runtime. Live latency, analyst acceptance, and cost require the private pilot.

| Owner | Evidence or integration needed |
| --- | --- |
| Operator | Name the exact model profile, host, tenant, protocol and code revision in `subject.json`. Approve the measurement and its budget. Connect the real CLI backend and verify each receipt with its producer. |
| Model owner | Record clearance and licensing for the exact local model and data class. Bind approved installed runtime, artifact identities and clearance expiry. |
| Host owner | Run the isolation and runtime qualification on the actual approved host. Preserve resource ceilings and reports for that host and revision. |
| Rights officer | Confirm each source for the tenant and purpose, including expiry and withdrawal checks. Keep source material and access credentials local. |
| Engine owner | Provide the product calculation engine at the reviewed product pin with its calculation receipt. |
| Scientific reviewer | Freeze the benchmark protocol before running it. Independently assess the resulting calculations and explanations, and hold any protected cases separately. |
| Repair fixture custodian and reviewer | Independently confirm the authorized failing/pass pair, freeze tests before a candidate, and review the exact repair commit. |

`check benchmark` can express the prerequisites for collecting measurements. `check use` additionally requires checked
measurements, the scientific assessment, the pinned engine and purpose-specific approval. The installed real path remains
unavailable until the backend and producer verifiers are integrated. The smoke's scripted inference, local forge,
automated review replay and synthetic grants satisfy the rehearsal only. On a rehearsal host without the isolation
probe, use the bundled cases exclusively. A `person_decides` receipt hands the exact checked commit to a person.

## Commands

```bash
uv run gefi-model intake --issue 113 --operator you --path platform/packages/calc --test "suite::case" --out work/113
uv run gefi-model task submit work/113/task.json --snapshot work/113/snapshot.json
uv run gefi-model task scope <task-id>
uv run gefi-model task plan <task-id> --manifest manifest.json
uv run gefi-model task authorize <task-id> --operator you --plan-digest <digest> --manifest-digest <digest>
uv run gefi-model task status
uv run gefi-model task verify
```

List yourself under `operators` in `gefi-model.toml`. Only `intake` uses the network.

The command line stops at authorization, which is plan-only mode. Proposing, testing and reviewing need components from
other sessions, and are available through the Python API. Use `task export`, `task decide`, `task cancel`,
`task recover` and `task log` for the rest of the life cycle.

## Component status

| Component | Session | What can be plugged in | Without a model or a certified machine |
|---|---|---|---|
| Planner | Repository (#11) | Session 2's index planner, through `controller/planning.py` | Works |
| Writer | Inference (#10) | A local model, through `controller/writer.py` | Scripted answers only, mock |
| Executor | Isolation (#13) | Session 4's executor | The pilot's sandbox, which is a stopgap |
| Evaluator | Evaluation (#6) | Session 5's replay evaluator, not in `main` yet | Mock replay |
| Operating limits | Isolation (#24) | `ops.Operations`, through `ports.RunGate` | Works |
| Infrastructure | Connector (#80) | The connector's Python client | Simulated provider, mock |
| Forge | Workspace (#12) | The GitHub forge, with an owner's grant for one test repository | Local bare repository, mock |

Once a mock takes part, the task is marked `mock` for good, and its packet lists that as a qualification blocker.

## Multi-task repair workflows

Session 18 owns the controller schedule, journal and role changes under `src/gefi_model/controller`, the associated
workspace tests and the local engineering rehearsal. It follows up on
[#12](https://github.com/GenerativeFinance/model/issues/12),
[#14](https://github.com/GenerativeFinance/model/issues/14) and
[#190](https://github.com/GenerativeFinance/model/issues/190). Runner containment and publication verification
remain separate interfaces. The rehearsal uses the existing executor and evaluator ports.

An operator can submit a tuple of `WorkItem(task, after=..., snapshot=...)` through
`Controller.submit_workflow(items, total_budget, operator)` and inspect the resulting digest with
`Controller.workflow(digest)`. A workflow reserves up to sixteen existing repair tasks on one exact repository
commit. Each task carries the approved acceptance criteria, risk and write scopes. The schedule shows the assigned
specialist, scope and check counts, and pending or terminally blocked dependencies. When an intake snapshot is
present, it must match the issue citation, repository and commit. A closed issue or active linked pull request
withholds the proposed task. A compatible resubmission returns the existing schedule.

Admission rejects cyclic or missing dependencies, mixed source revisions, duplicate task identities, overlapping
write scopes, conflicts with active issue or path reservations, and sums above the workflow budget. These are
reservations of declared task limits, including bounded attempts, alongside the existing per-plan checks and
operating gate. They carry no real billing measurement. The original task splitter reserved two attempts for
each child of a two-attempt parent. Splits now reserve at most the parent limit and reject splits with fewer
attempts than children.

The schedule can release a task for scoping only after each prerequisite has an exact accepted packet and
decision in the journal. Its scope event references those decisions. A mock prerequisite makes its dependent
mock. Each task still needs its own operator authorization, worktree execution, separate evaluation, and
operator decision. A dependency orders review work against the frozen base. If a task needs files from an earlier
patch, first pin the reviewed commit that contains those files and submit a new workflow. GitHub context should
be refreshed through the intake port before work, then passed to `Controller.observe` to supersede stale work.
The workflow has no forge access.

Each initial task event binds the immutable schedule digest. Journal verification checks the digest's event
projection, task identities and membership. Submission commits all tasks together. Recovery uses the same
controller and privately retained journal head. Restore an older copy only with its matching checkpoint and
revoke old authority before retrying. Schema version 4 keeps version 3 history and checkpoints intact. A version
3 binary refuses to open it and an already-open version 3 writer cannot append the new event row. Stop older
workers before upgrading. Keep the pre-upgrade backup and its exact head for an independently reviewed rollback.
Opening a journal of version 1 or 2 still reconstructs a baseline and ends every permission in it.

### Offline evidence

```bash
uv run pytest -q tests/integration/test_engineering_workflow.py tests/integration/test_controller_recovery.py
PYTHONPATH=tests uv run python tests/engineering_workflow_rehearsal.py --replays 5
```

The local Git fixture first reproduces two rounding assertions and two documentation assertions. It proposes
the first rounding candidate in a disposable tree and observes its failure on the negative case. It then
spends the second reserved attempt, runs the frozen tests again, requests a separate mock replay, and exports
the exact packet. The documentation task remains blocked until the simulated operator accepts that packet.
The documentation task is repaired independently on the same base. Neither task changes the fixture's base
branch. The source pin, plan, candidate, test and decision digests are recorded in the JSON report.

Five runs on Linux x86-64 with Python 3.12.14 and Node 22 completed 10 of 10 synthetic tasks. All 10 had
simulated operator authorization and acceptance. Each two-task run recorded five operator actions including
workflow registration, 24 fixture GETs and zero forge writes. Median duration was 4.50 s per workflow
(3.79–4.85 s). The final mock execution receipts recorded zero microdollars and no model was invoked.
These observations measure the scripted workflow and local tests. Live effectiveness, staffing and
model cost remain unmeasured.

The historical GeFi runway repair pair remains read-only. The offending source and its fix are pinned
at [the failing commit](https://github.com/GenerativeFinance/gefi/blob/4a7e14802f5c04113ff79eb0e55de62fc6fdaa50/platform/apps/web/src/lib/site/runway-inputs.ts)
and [its direct child](https://github.com/GenerativeFinance/gefi/blob/d124618df10a87d877117f3bab369952c1ee447d/platform/apps/web/src/lib/site/runway-inputs.ts).
This host could not start the pilot's required user namespace, so this run used the trusted local rehearsal
fixtures. The separate GeFi worker lease and supervisor checks are visible at the
[repository pin](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/apps/api/src/durable-jobs.ts#L107-L127)
and [inspected product main](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/apps/api/src/durable-jobs.ts#L87-L95).
An approved model and execution host, authenticated operator, an independent evaluator and test custodian,
and authorization for any external repository writes are still required for a live pilot.

## Financial chart contracts

Refs #257, #176 and #186. This is the data boundary for chart explanations. It has no operation for orders, tool
execution or approval changes. The example command emits packaged synthetic documents and does not open a run or
read any account data.

```bash
uv run gefi-model chart-fixture gf-m04
uv run gefi-model chart-fixture gf-m38
uv run gefi-model schema check
```

| Document | What is bound |
|---|---|
| `gefi.model.chart-question.v1` | Question, intent, view ID and digest, requested series and absolute row range |
| `gefi.model.chart-view.v1` | Recorded view or specialist run identity, ordered transformation receipts, axis, series, rows and source digests |
| `gefi.model.chart-evidence.v1` | Evidence IDs, exact source revision and known-at time, and source locators for specific cells |
| `gefi.model.chart-explanation.v1` | Question digest and either typed claims, a clarification code or a refusal code |

Each document binds the tenant, principal, purpose, financial model and version, product commit, dataset, authority
revision, as-of cutoff, data class and integration status. The financial model names the register digest. An inference
runtime or evaluation receipt may carry its own model artifact identity. The chart contract does not establish that
identity from a name.

The view contains at most 400 rows and 12 series. Ranges are zero-based, half-open absolute row ordinals in the
declared view. Maturity is a whole number of months or days, dates are calendar days, and ordinal category order
comes from the declared labels. A series declares its role and whether it is visible in the selected view. Quantities
are exact text such as `"410.00"`, `"1e-17"` and `"1683/4"`. A null cell is a gap and cannot support a numeric claim.
Currency names its scale explicitly, so `"85000"` with USD and scale 2 denotes 85,000 cents. The contract does not
rescale currencies.

In the invented GF-M04 example, the 18-month value is `"1683/4"` basis points and the 6-month value is
`"410.00"` basis points. The `calculated` claim shows `"43/4"` basis points from their exact difference. The
`interpretation` and `alternative` refer to the same chart without supplying a probability. GF-M38 keeps its
February cash observation apart from its late-receipt `hypothetical` outcome. Each claim names selected, visible
cells with a verified source, units and limitations. A `probabilistic` claim adds a target date, interval,
coverage and independently verified, current review reference.

### Verify at the delivery boundary

Parse each document with the installed contract registry. JSON Schema validates the wire shape. Use
`controller.chart.verify_chart` to match trusted rights and identity inputs, verify citations and exact arithmetic, and bind reviews. Its `VerifiedChart` input comes from the current authoritative register, dataset access check, approved
view and evidence, and receipt verifier. A caller that copies those values from the candidate has provided no
independent verification. Check access again at delivery and rebuild this trusted input after revocation or a
revision change. Refusals for inaccessible data can use `verify_response` to bind a request without opening
a view. Every result has `qualifies: nothing`.

| Signal | Operator or caller action |
|---|---|
| `clarify` with `missing_units`, `ambiguous_series`, `ambiguous_range` or `ambiguous_question` | Ask for the missing part before answering |
| `refused` with `scope_denied`, `unverified_data`, `unsupported_task` or `not_enough_evidence` | Return the reason without claims. Resolve access or select a supported chart before retrying |
| `chart_citation_invalid`, `chart_missing_observation` or `chart_future_evidence` | Check selected series and rows, nulls and source availability. Keep the candidate private |
| `chart_scope_mismatch` or `chart_identity_mismatch` | Resolve tenant, use and exact pins again from trusted inputs |
| `chart_calculation_changed` or `chart_calculation_unverified` | Recompute or obtain a verified receipt. Difference and ratio take the first cited cell minus or divided by the second. Sum uses the cited cells in their common unit |
| `chart_forecast_unreviewed` | Obtain independent evidence for the exact question, chart evidence and estimate. Expired and withdrawn reviews give no approval |

For #176, `verify_specialist_origin` consumes the installed v1 specialist task and run record. It checks the
run and task digests, delivery, product revision, and shared scope. The specialist CLI keeps its existing inputs,
commands and result formats. A run record does not attest chart source rights or the authority revision. Those
pins still come from the trusted boundary. No chart execution path is added to the specialist CLI.

For #186, recorded text keeps its spelling for exact comparisons. Fraction and exponent text must not be
silently rounded into a typed decimal answer. An evaluator can explicitly select its exact JSON form to keep
value and unit. A dated integer currency observation can use the existing typed amount form with currency, scale
and `{"as_of": "<cell date>"}`. Clarification and refusal have no numeric value. Mapping either outcome to
`abstain` requires the evaluator's task-specific form and rubric. The chart controller does not change scoring
or reinterpret historic receipts.

### Interface handoff

The read-only product reference was checked at `cc38353703a7134e98afc50ff41cb3a9e31203db`. Its chart module had the
same Git blob `230fd132635195effa3a75ff787b5eb0da8b99ba` at the observed product main
`b33af93f54c95eb91eff0b4eaa6e0db10d071dce`. The inputs below are independently invented. [Product chart contract](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/apps/web/src/lib/site/model-chart.ts#L6-L87)

| Artifact | SHA-256 |
|---|---|
| [Question schema](../schemas/chart-question.v1.schema.json) | `d121d29a55c5531c775b4b05dbd5e9e8efda35a3cbca21d884076da5e9f7d4b9` |
| [View schema](../schemas/chart-view.v1.schema.json) | `159db65824c449ceecfaa0b43f6d298c0f9f1db2fa64bb17b3899add845e81a7` |
| [Evidence schema](../schemas/chart-evidence.v1.schema.json) | `bbd01ca6d5bd285db9ca91c06188683538e5cdcd7ec011f718443a3c07d28843` |
| [Explanation schema](../schemas/chart-explanation.v1.schema.json) | `9aeda555ce2a004222fcb509e8e0e5669d80211c09a00630cab1dcf8f8a5926a` |
| GF-M04 canonical fixture | `eba6b02a7eacddb8a5ed5144afb690f7bc5e5152060df1e22b50c553e2f991b3` |
| GF-M38 canonical fixture | `7386e204d84be3767374329381e6e9b85a4ee9f6a9a4c7da6f906410a196f88d` |

Schema digests cover generated file bytes. Fixture digests cover the canonical JSON emitted by each fixture command,
including the synthetic calculation subject where present. Depend on the four tagged contracts and explicit
joins. The fixture envelope is an example, with no production authority. [GF-M04 fixture](../src/gefi_model/controller/fixtures/chart-gf-m04.json) · [GF-M38 fixture](../src/gefi_model/controller/fixtures/chart-gf-m38.json)

Routing and interpretation (#259), product row normalization and saved-view lookup (#261), the live authority
adapter and delivery recheck (#262), independent rubric and predictive review (#260), and the platform command
(#267) need their owning implementations. Additional product axes, repeated ordered coordinates, rendering, and
image reading need an explicit adapter or later contract. Withdrawn or missing evidence must produce a refusal.
Rollback disables chart use by removing the new registrations and assets together. Existing specialist runs
continue to use their v1 contracts.

The 400-row synthetic benchmark (`uv run python tests/integration/chart_benchmark.py`) exercises 12 series with
96-character numeric text in every cell. Across 25 runs on Cloud Linux with Python 3.12.14, the largest encoded
document was 488,484 bytes and the four documents totaled 788,017 bytes. Parse and schema validation took 79.54 ms
median and 107.87 ms p95. Joining parsed documents took 23.01 ms median and 31.62 ms p95. Peak traced allocations
were 5,676,116 bytes for parsing and 1,518,509 bytes for the join, measured separately. No inference ran.

### Explain a pinned selection

`gefi-model explain-chart` accepts [chart-explain-request.v1](../schemas/chart-explain-request.v1.schema.json) and emits
[chart-explain-reply.v1](../schemas/chart-explain-reply.v1.schema.json). A request names the exact model and version,
the recorded chart or saved run by kind, ID and digest, the view ID and digest, visible series IDs, absolute
zero-based half-open rows, and a financial question. Use an arbitrary unique request ID for each new selection or
question. The command supports a wall-clock budget up to 10 seconds, with a default of 2 seconds.

```sh
gefi-model explain-chart --example GF-M04 > request.json
gefi-model explain-chart --mock --request request.json > reply.json
gefi-model validate request.json reply.json
```

The packaged examples accept their exact pinned questions and selections. Choose `--example GF-M38-saved`
to rehearse the same cash selection through a linked synthetic specialist run. They exercise these synthetic outcomes.

| Model | Selection and result |
| --- | --- |
| GF-M04 | Maturity curve with a verified 18-month versus 6-month spread of `43/4` basis points and an alternative interpretation |
| GF-M38 | February cash and the delayed-receipt scenario at `85000` and `42500` USD minor units, with the missing March cash cell marked separately |
| GF-M01 | January actual and estimate have an exact `250` USD minor-unit difference. February actual is missing |
| GF-M55 | Method A and Method B have an exact `75` USD minor-unit difference on a categorical axis |
| GF-M76 | `refused` with `no_chart` for the packaged no-table record. An unauthorized reference produces `scope_denied` |

For a host integration, construct `ChartWorkflow` with `ChartPorts` and an authenticated `ChartActor`. The stock CLI
requires the explicit `--mock` option for the packaged sources. Give `authorize` access to the current identity and
rights sources. It resolves the exact model register, dataset, authority revision, origin, view and evidence digest
from those sources. The grant's expiration is fixed to the underlying current rights. Re-read these pins on
authorization calls, including a replay. `read` returns the authorized chart and source evidence. A saved run adds
its exact `SpecialistTask` and `SpecialistRun` so the controller can check their linkage. A no-chart record requires
its own authorized identity. Pass a current UTC clock from the host, backed by the authority's durable time state.

`route` resolves the question within the selected visible rows and series. A proposal carries the input question's
digest and up to 64 KiB of reviewed router output. The verifier receives that proposal directly and checks each
claim and receipt against the exact question, evidence, operation, units and operands.
Integration must keep the original evidence and receipt identities across these calls. The controller checks view
and evidence integrity before routing, rechecks authority before verification and before publishing, and refuses
a forecast before calling the verifier. Integrate the port deadline into every subordinate call. The controller
checks the bound between calls. It cannot interrupt a blocking adapter that ignores the deadline.

Completed replies have a bounded, process-local replay window scoped to the authenticated tenant, principal, purpose
and request ID. Replays use current authorization. An identical request already in progress returns
`in_progress`. A changed request using a retained ID returns `request_conflict`. Interrupted work publishes no
result and can be retried under current authority. After process restart or cache eviction, the host redoes the
read-only work. The workflow makes no durable exactly-once claim. Adapters must be read-only and safe to repeat.

| Reply field | GeFi UI use |
| --- | --- |
| `status`, `reason`, `summary` | Format the explanation or accessible refusal panel. A clarification includes prompts in `follow_ups` |
| `source`, `view`, `product_sha`, `model_id`, `model_version` | Bind the panel to the exact selection and distinguish a recording from a saved run |
| `claims`, `alternatives`, `limitations` | Render verified claim kinds, scenario assumptions and limitations in separate fields |
| `evidence` | Use `ref` as a stable UI key for the pinned cell. Join the row ordinal and series ID to the displayed table. Render the exact value and its unit and scale |
| `missing`, `axis` | Mark null values as gaps. Use the chart axis type when showing row labels |
| `question_digest`, `evidence_digest`, `proposal_digest` | Bind the displayed claims to the checked request and source. These are replay identifiers |

The product chart at the audited revision uses `plot` for drawing and preserves `text` for exact table values. Key
highlighting from the pinned row and series, including where the same display label can occur in inputs. A rendered
pixel value or the current order of labels cannot identify evidence.
[GeFi chart component at `cc38353703a7134e98afc50ff41cb3a9e31203db`](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/apps/web/src/components/m8/model-run-chart.tsx#L10-L33)

The current handoff uses the #257 verification contract and specialist-run linkage. The production host still
needs the reviewed chart/source resolver from #261 and concrete adapters that map typed proposals from #259,
independent verification from #260 and current rights from #262 into these ports. Map only operations supported
by the answer contract. The current v1 calculation receipts support difference, sum and ratio. Broader chart
operations and a production endpoint remain pending. To roll back, remove this CLI entry point and stop routing
calls to the controller. The workflow writes no state or product data.

For a reproducible timing run from an installed wheel, run `python /path/to/tests/integration/chart_workflow_bench.py`
using the wheel environment from outside the repository. It includes canonical reply serialization. Its cold path
starts with fixture ports already loaded and an empty controller cache. Its replay path rechecks the synthetic
grant. It reports 1,000 calls per path, p50, p95 and mock port counts.

#### Platform chart envelope v1

Send [`gefi.model.chart-explain-request.v1`](../schemas/chart-explain-request.v1.schema.json) to
`ChartWorkflow.run_platform(actor, request)` when the platform needs drill-through links. The caller supplies the
actor from its authenticated session. Keep the requested model version, origin and view digest pinned through
selection, evidence lookup, scoring and presentation. Read-only calls to `run` and `explain-chart` without
`--platform` still return `gefi.model.chart-explain-reply.v1`.

The [`gefi.model.chart-platform-reply.v1`](../schemas/chart-platform-reply.v1.schema.json) envelope embeds that reply
under `reply`. Each `locations` entry matches one `reply.evidence` item by both `ref` and `evidence_id`, in the same
order. The relative `locator` comes from the independently pinned evidence record. Resolve it only inside that
citation's `source` digest. Private providers must issue relative, approved locators with no credentials, data
values or private storage paths. A `missing` highlight has no locator. Refusals and clarifications carry an empty
`locations` array. The envelope grants no new access or capability.

[Synthetic request](../pilots/families/chart-platform/chart-platform-request.v1.json) ·
[Answered envelope](../pilots/families/chart-platform/chart-platform-reply.v1.json) ·
[Denied envelope](../pilots/families/chart-platform/chart-platform-denied.v1.json)

The chart conformance harness runs the repository index over a disposable Git catalogue of invented data. It sends
those exact cells through `inference chart-route` and `eval chart`, then passes the bound verdict and claims through
the controller. It works through published commands and the `ChartPorts` protocol. Regression tests also attach the
signed study authority from the isolation test fixture to the exact indexed dataset generation. They revoke it after
verification and after a cached answer. Both cases withhold all data and locations. Clean-wheel replay uses a test
host and synthetic grants. It also checks that the actual capability command keeps every row disabled.

| Recording | Covered operation | Boundary |
| --- | --- | --- |
| GF-M04 | Six-month versus 18-month yield difference in basis points | Maturity is the ordering dimension |
| GF-M38 | Dated cash difference in exact USD minor units | Missing March cash remains null |
| GF-M53 | Quote a recorded observation in an invented false-breakout window | Unresolved pattern questions receive clarification |
| GF-M55 | Compare two method readings on a categorical axis | The difference supplies no causal or forecast claim |
| GF-M89 | Quote an implied volatility with explicit synthetic strike and maturity coordinates | Price direction and unqualified forecasts stay disabled |

From the model checkout, run the wheel demonstration using only the two replay scripts in a fresh directory.

```bash
scratch="$(mktemp -d)"
uv lock --check
uv build --wheel --out-dir "$scratch/dist"
uv export --locked --no-dev --no-emit-project --no-hashes -o "$scratch/requirements.txt"
uv venv "$scratch/clean"
uv pip install --python "$scratch/clean/bin/python" -r "$scratch/requirements.txt" "$scratch"/dist/*.whl
mkdir -p "$scratch/replay/integration"
cp tests/integration/chart_platform_*.py "$scratch/replay/integration/"
cd "$scratch/replay"
env -u PYTHONPATH ../clean/bin/python -m integration.chart_platform_replay --require-wheel --repetitions 20
```

Add `--examples /absolute/path` to write the sample envelopes. Add `--product /absolute/path/to/gefi` for a separate
read-only audit of `e62af91fd9ab877c823b44fadaacdde7d2f4d2b1`. That audit checks an exact cell and source in each of
the five public recordings and reports the catalogue coverage. They are version-unattested recordings. No model
version or live authority is inferred from the presence of exact cells. The optional audit does not change the product
pin used elsewhere. The installed conformance report records cold and replay latency, stage counts, peak RSS and zero
model tokens. Real cost and qualification remain unavailable. [GeFi chart index at the audited revision](https://github.com/GenerativeFinance/gefi/blob/e62af91fd9ab877c823b44fadaacdde7d2f4d2b1/platform/apps/web/src/lib/site/model-charts/index.ts#L169-L183)

Production still needs a version-attested chart resolver with complete selected-cell lineage from #261, a signed-in
product actor with current #262 rights bound to that exact source and dataset, and reviewed #259 and #260 host
adapters. The #260 adapter must map each supported intent and operation to an independently bound plan, preserve the
verifier's evidence and uncertainty, and issue receipts for the exact published claims. The offline mapping covers only
an observation and a two-cell difference. Additional pattern conclusions need #264 and independent labels. A
volatility surface needs approved coordinates and units. Review and capability decisions stay separate under #276.

## Commercial platform read envelopes

The versioned read boundary reuses the chart workflow and current scientific status. It projects cited
research, capability states and scoped evaluation evidence through host-owned authority and read adapters.
See the [integration handoff](../pilots/families/platform-read/README.md) for wire examples, exact product
bindings, display rules and the installed-wheel rehearsal.
