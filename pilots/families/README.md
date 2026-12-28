# Families of faults

Five small repairs on an invented package in `base/`, one for each kind of fault. Nothing is copied from GeFi. The candidates are written
down in `cases.json`, so every run is `mock` and says nothing about how well a model repairs code.

In every case the first candidate is a plausible repair of the symptom. It passes the frozen tests and fails a check that only CI runs.
The same pull request is then revised once, and a person decides.

| Case | Fault | Why the first repair is not enough |
|---|---|---|
| `last-page` | A boundary: the last page is not read | Rounding instead of rounding up still loses a page with few entries |
| `tenant-in-the-key` | Shared state: a cache mixes tenants | Joined names can read the same |
| `hidden-gap` | A swallowed error looks like a complete answer | A shortened answer is a gap too |
| `entries-in-order` | Work that nobody waits for | Waiting for all of it at once loses the order |
| `day-in-utc` | A time zone of the server | A fixed shift is wrong in summer |

```bash
uv run gefi-model rehearse --dir pilots/families
```
