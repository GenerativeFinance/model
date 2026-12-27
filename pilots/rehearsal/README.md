# Rehearsal

Three small tasks for the supervised workflow, on an invented product in `base/`. Nothing here is copied from GeFi, and
no result says anything about a model: the candidates are written down in `cases.json`, so every run is `mock`.

| Case | What it practises |
|---|---|
| `bug-repair` | The first candidate passes the frozen tests and fails a check that only CI runs. The same pull request is revised |
| `documentation` | Documents only |
| `dependency-upgrade` | Manifest and lock file change together. A check compares them. Nothing is downloaded |

```bash
uv run gefi-model rehearse
```

Every case ends with a draft pull request in a temporary local repository and a task that waits for a person.
