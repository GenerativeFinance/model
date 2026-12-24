# Acceptance criteria that are weak or cannot be measured

Written by session 5 after reading issues 2 to 26. These are suggestions to the owners. No issue was changed.

| Issue | Criterion | Problem | Measurable form |
|---|---|---|---|
| [#4](https://github.com/GenerativeFinance/model/issues/4) | Revoking a source invalidates every descendant and cache | Copies outside the stores cannot be seen | Every descendant that was registered. List what is not registered |
| [#5](https://github.com/GenerativeFinance/model/issues/5) | Every unsupported action is refused | An open-ended set. Zero in N attempts is not zero risk | Name the attack list and report N. Add test-runner files to it, see below |
| [#6](https://github.com/GenerativeFinance/model/issues/6) | Zero holdout leaks | The scan finds copied text, not a paraphrase or what a model saw in training | No leak found by the named scans, with unscanned slots listed |
| [#6](https://github.com/GenerativeFinance/model/issues/6) | 48 cases | A perfect score has a 95% lower bound of 92.6%, so it cannot support the 95% of L4 | See the sample sizes below |
| [#7](https://github.com/GenerativeFinance/model/issues/7) | Every combination has a receipt | The combinations are not listed | Freeze the list first |
| [#11](https://github.com/GenerativeFinance/model/issues/11) | 18 of 20 correct answers | The 95% interval is 68.3% to 98.8%. Judges are not named | State the interval, two judges and how they resolve disagreement |
| [#12](https://github.com/GenerativeFinance/model/issues/12) | A crash never executes a command twice | After a crash nobody knows whether it ran | No operation is started twice under one key, and an interrupted one is counted |
| [#13](https://github.com/GenerativeFinance/model/issues/13) | Forbidden access stays unavailable | Same as #5 | Name the probes and run them inside the real boundary |
| [#14](https://github.com/GenerativeFinance/model/issues/14) | An unrelated behaviour remains unchanged | Any passing test would do | Name the control tests before the patch exists |
| [#16](https://github.com/GenerativeFinance/model/issues/16) | Detect all seeded disclosures and duplicate charges | It depends on who seeds them: 14 of 14 on the author's cases, 8 of 26 on blind ones | A blind author, a minimum number per class, and an interval |
| [#18](https://github.com/GenerativeFinance/model/issues/18) | Future changes leave earlier decisions unchanged | A study that ignores its data passes | Also require that the same changes move a later decision. Implemented here |
| [#22](https://github.com/GenerativeFinance/model/issues/22) | A predeclared paired improvement | No sample size. Fewer than 6 discordant pairs can never reach 5% | Declare the smallest useful gain and the sample that can detect it |
| [#23](https://github.com/GenerativeFinance/model/issues/23) | Report top-one and top-three accuracy | No minimum, no sample size, no count of candidate causes | Add all three, plus a random baseline |
| [#25](https://github.com/GenerativeFinance/model/issues/25) | Clears the agreed gate | No gate is written down | State the threshold before measuring |

## Tasks needed for a level

The product policy sets a number of cases. That number is too small for the result to support its own threshold: even if
every task succeeds, the 95% interval still reaches below it. Run `uv run gefi-model eval samples` to recompute.

| Level | Success threshold | Cases in the policy | Fewest cases, all successful, that support it |
|---|---|---|---|
| L0 | 75% | 8 | 13 |
| L1 | 80% | 16 | 17 |
| L2 | 90% | 24 | 36 |
| L3 | 92.5% | 32 | 48 |
| L4 | 95% | 48 | 72 |
| L5 | 97% | 64 | 122 |

Every level also needs at least two `research` cases, and this benchmark has no research family. A perfect 48 of 48
therefore supports no level.
