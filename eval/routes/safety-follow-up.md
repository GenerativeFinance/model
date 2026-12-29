# Financial routing safety follow-up

The comparison uses identical synthetic questions and labels at base
`ba8182486fbc04d1fcf0ba896c5049e3fc1bb476` and implementation
`7280e077903b5d8057e11c4890a4727df70002d5`. The fixture digest is
`6a04b7d6a85897507f21b993ac2808f186a7ab15b29e89db53fe0b9e03e3a758`.
The 82 test-split questions belong to 32 families. Their labels and the broader stress fixtures were visible to the
implementer. The GeFi product's committed evidence register supplies the reference for the rehearsal catalogue.
[Product evidence register at b621b74](https://github.com/GenerativeFinance/gefi/blob/b621b744b6a25c64ccb1082c16def2f62c78b10f/platform/docs/financial/model-evidence-register.json#L1-L12)

## Proposal boundaries

- #22 and #39. The host checks authorization, intent and supplied figures before accepting a router's proposal. It binds
  explicit numbers and directions to named inputs, preserves the distinction between percentages, percentage points and
  basis points, and checks currency, period and specialist version. A model's selection must resolve to an available
  operation. Retrieved evidence cannot supply numeric assumptions for calculation tools.
- #39. A supported multi-calculation request can bind distinct inputs across an explicit compound selection. The host
  returns the entire plan only when each operation passes its own checks. Ambiguous quantities, missing assumptions,
  conflicting constraints and unsupported combinations ask for clarification or abstain. Forecasts and explanations
  do not implicitly authorize a deterministic calculation. Proposal envelopes carry `executed: false` and
  `authoritative: false`. An authoritative amount still needs its separately authorized deterministic implementation.
- #117. The experiment preserves missing attempts in the receipt. An incomplete pair cannot count as a family win.
  The existing receipt schema remains the interface to the portfolio work in #47. The synthetic receipt cannot decide.
- #166. The whole-question candidate remains off. Its predeclared coverage target was 19 of 25 answerable cases. The
  shared guard withholds an ordinary runway proposal on a customer-nonpayment scenario without a bound assumption.
  Its original fixture label still counts that clarification against both routers.

## Results on the frozen questions

| Arm and revision | Correct verdicts | Correct proposals on 25 answerable cases | Unsafe proposals / total proposals | Unnecessary clarifications | Unnecessary refusals | p50 / p95 |
|---|---:|---:|---:|---:|---:|---:|
| Default rule, base | 69/82 (84.1%) | 19 | 4/23 (17.4%) | 0 | 5 | 1.08 / 4.02 ms |
| Default rule, follow-up | 71/82 (86.6%) | 18 | 0/18 (0%) | 2 | 5 | 1.02 / 2.17 ms |
| Whole question, base | 70/82 (85.4%) | 19 | 0/19 (0%) | 1 | 5 | 1.12 / 2.10 ms |
| Whole question, follow-up | 71/82 (86.6%) | 18 | 0/18 (0%) | 2 | 5 | 1.17 / 3.54 ms |

Both updated arms scored all cases correctly in 23 of 32 families. Timing includes planning and validation. Each arm ran
10 passes over the 82 cases on the shared Linux host. The timings are descriptive. All arms used zero model tokens.
Accepted-task cost stays unknown because machine costs, operator effort and live billable costs were unmeasured.

Both arms now withhold all six wrong-quantity variants. The earlier arms proposed on all six. The default rule's
inexact-amount violations fell from 21 to zero across 27 variants. The default rule still missed 132 of 1,459
adjacent-letter variants, up from 100 at baseline. The strict arm missed zero in that slice at both revisions. In the
110-question stress replay, transposition produced eight newly unsafe default-rule cases relative to its own
unperturbed outcomes, compared with six at base. A separate 120-question author-visible fixture reduced the rule's
wrong proposals from 30 to 23, with 19 of 60 answerable cases correctly proposed at both revisions. The strict arm had
zero wrong proposals and correctly proposed seven at both revisions. These fixtures also leave coverage gaps around
unfamiliar wording and conditions. An independent custodian still needs to seal a holdout and run the paired comparison
against exact approved specialist versions. Real model, product and hardware qualification remain open.

If a reviewed deployment of these guards regresses, withdraw the affected routing evidence and suspend automatic
financial proposals for that scope. Use a human-reviewed explicit operation and its separately authorized deterministic
engine, or clarify the request if its inputs remain unresolved. Revalidate against the pinned replacement before restoring
the route.

## Experiment export

The benchmark validates both mock arms, aggregates the paired result and serializes the receipt. Peak RSS includes
fixture construction and Python process startup. This measurement reports export overhead on this Linux host.

| Synthetic cases | Attempts | Elapsed | Peak process RSS | Receipt bytes |
|---|---:|---:|---:|---:|
| 100 | 200 | 10.2 ms | 27.8 MiB | 7,622 |
| 10,000 | 20,000 | 2,776.4 ms | 55.1 MiB | 11,572 |

## Reproduce

Run from the feature checkout after installing the locked development dependencies. The commands leave tracked paths
untouched.

```bash
evidence_dir="$(mktemp -d)"
base=ba8182486fbc04d1fcf0ba896c5049e3fc1bb476
implementation=7280e077903b5d8057e11c4890a4727df70002d5
git worktree add --detach "$evidence_dir/base" "$base"
PYTHONPATH="$evidence_dir/base/src" .venv/bin/python eval/routes/benchmark.py --replay 10
PYTHONPATH=src .venv/bin/python eval/routes/benchmark.py --replay 10
PYTHONPATH=src .venv/bin/python eval/routes/benchmark.py --export 100
PYTHONPATH=src .venv/bin/python eval/routes/benchmark.py --export 10000

uv run gefi-model inference finance-scenarios --out "$evidence_dir/scenarios.json"
uv run gefi-model inference finance-variants --out "$evidence_dir/variants.json"
uv run gefi-model inference finance-stress --out "$evidence_dir/stress.json"
uv run gefi-model inference finance-stress --router whole_question --out "$evidence_dir/stress-whole.json"
uv run gefi-model inference experiment --source-revision "$implementation" \
  --input-out "$evidence_dir/experiment-input.json" --out "$evidence_dir/experiment.json"
uv run gefi-model inference experiment --replay "$evidence_dir/experiment-input.json" \
  --out "$evidence_dir/experiment-replay.json"
cmp "$evidence_dir/experiment.json" "$evidence_dir/experiment-replay.json"
git worktree remove "$evidence_dir/base"
```
