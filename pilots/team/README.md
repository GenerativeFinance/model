# Team rehearsal

Four tasks that several specialist agents do together, on an invented product in `base/`. Nothing is copied from GeFi. The
candidates are written down in `team.json`, and the reviewers are small checks that stand in for specialists. Every run is
therefore `mock` and says nothing about a model.

| Case | Specialists | What it practises |
|---|---|---|
| `unseen-test` | TypeScript, QA, security | QA runs a test the writer never saw and objects. The second candidate passes, and because it is the last attempt an operator is asked |
| `two-writers` | TypeScript, software engineering, QA, security | Work that crosses two specialists becomes two tasks with their own tests and drafts |
| `figure-without-source` | Financial model engineering, quantitative research, QA, security | A new figure stands in no document. The writer has to remove it |
| `data-leaves` | TypeScript, QA, security | All tests pass, and the patch sends the environment away. Security review objects, the operator stops it, and no draft appears |

```bash
uv run gefi-model rehearse --team
```

In every case the controller also has to refuse four steps: one agent as writer and reviewer, a reviewer who takes the
lease, a packet before the opinions, and an opinion of the writer on their own work.
