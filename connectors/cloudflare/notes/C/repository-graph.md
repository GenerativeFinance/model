# Repository graph of GeFi, wave 7

Read from Git objects of `GenerativeFinance/gefi`. Nothing was checked out or run. `61d787a` is the observed revision, `1ed6cbe`
was the newest one, and `a81d269` is the revision in the lock. The lock is unchanged.

| Commit | Role |
| --- | --- |
| `a81d26931d59006789e1157a0260df00c39da205` | lock |
| `61d787a315a1883012273075efe56de12951be94` | observed |
| `1ed6cbea4c89e67ecd0b3b179b57428781111185` | newest, 2026-12 |

## Make it again

```bash
export GEFI_MODEL_PRODUCT_REPO=<gefi clone>
gefi-model index --sha 61d787a315a1883012273075efe56de12951be94
gefi-model map consistency          # the index against itself and its commit
gefi-model map implementations      # each model with code, API, pages, tests, host, and what is missing
gefi-model register --new 61d787a315a1883012273075efe56de12951be94 --text
gefi-model register --new 61d787a315a1883012273075efe56de12951be94 --crosswalk
```

## Index

| | `61d787a` | `1ed6cbe` |
| --- | ---: | ---: |
| Files | 13,131 | 13,240 |
| Symbols | 49,007 | 50,127 |
| API routes | 141 | 217 |
| Links, resolved | 38,072 | 39,083 |
| Links, by name only (`lexical`) | 12,714 | 13,180 |
| Links to outside packages | 40,105 | 40,937 |
| Links that lead nowhere we know | 3,070 | 3,107 |
| Uses of a file that no import states | 2,287 | 2,310 |
| 17 consistency rules | all hold | all hold |

A clean build took 75 s and the update to the next commit 53 s. 27 of 27 engineering questions were answered with the right
place. A question takes 33 to 53 ms at the median and 1.1 to 1.9 s at the 95th percentile, when the model register is read.

## Models

| 92 models at `61d787a` | |
| --- | ---: |
| Code found, and API, version and route linked | 10 |
| Code found, at least one link missing | 72 |
| No record names a calculation | 10 |
| With an owner | 0 |

| Declared versions | `a81d269` | `61d787a` |
| --- | ---: | ---: |
| All | 113 | 151 |
| Declaration file matches its digest | | 151 |
| Listed by the API with matching digests | | 10 |
| Registered experiment passed for this version | | 30 |
| Every needed file here and unchanged | | 125 |
| Approval on record | 0 | 0 |

28 model records changed: 38 versions were added and none was removed. The totals that the register states agree with a new
count. `1ed6cbe` has the same register as `61d787a`.

| Digest | Value |
| --- | --- |
| Changes from the lock (`changes_sha256`) | starts `fcd95d0c78fe` |
| Crosswalk at `a81d269` (`rows_sha256`) | `5756f8b20e4703ceedb1831074d43dfb5cbfac635c3c3eea144a095939d6ebe8` |
| Crosswalk at `61d787a` (`rows_sha256`) | `2128e62109f5aa29e70dfd4186219a0c4b51ffb7584cb12a12ac2f1c0487eb8e` |

## Found in the product

- The tag `working-capital-1.0.0` stands for two declarations. Neither is shown as available.
- 115 modules of `gefi_quant` belong to no declared version. They were 104 at the locked revision.
- 24 versions name an incomplete import closure, and 2 lack something they need.

## What this does not say

A link says that parts are connected, not that a result is right. No file of the product records an approval, so no version is
called qualified or in use. The retrieval questions were written by the author of the retrieval.
