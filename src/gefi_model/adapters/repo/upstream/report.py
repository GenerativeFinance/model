"""Human-readable view of the lock. Generated: edit the inventory, not the output."""

from __future__ import annotations

from typing import Any

NOTES = (
    "## How to read it",
    "",
    "- **merged to base** means every file is on the base commit and no tracked comparison changes it.",
    "- **merged with proposed change** means the file is on the base and differs at a tracked comparison commit.",
    "- **proposed only**: no file is on the base. Treat it as unavailable.",
    "- **Review** is the upstream state: A needs only a human review, B also needs a decision or outside evidence. No",
    "  independent human acceptance is recorded for any row, so the lock says `independently_accepted: false` for all.",
    "- **On base?** comes from ancestry and blob comparison. A merged label, or a merge into a feature branch, does",
    "  not count.",
    "",
    "## Limits",
    "",
    "- The rows reflect the matrix file in gefi#2004 at the pinned comparison commit. The report does not query",
    "  live issue or pull request state. Later merges do not change what was available at the base commit.",
    "- GeFi is proprietary (`LicenseRef-GeFi-Proprietary`). Its licence says public readability grants no right to",
    "  copy. This repository is public, so no upstream source is stored here. The bridge runs a local clone.",
    "- `integrate` means an adapter is needed here, `reuse` means call it as it is, and `reference` means read its",
    "  contract.",
    "",
    "## Commands",
    "",
    "```bash",
    "gefi-model upstream refspecs | xargs git -C <gefi clone> fetch origin   # pull request heads, read only",
    "gefi-model upstream verify --repo <gefi clone>                          # rebuild the lock and compare",
    "gefi-model upstream consumer --issue 15                                 # what one model issue can use",
    "```",
    "",
    "To move the base, edit `src/gefi_model/adapters/repo/upstream/inventory.json`, run `build`, then `docs`, and",
    "review the diff. To withdraw a pin, revert that commit: the lock is derived data.",
    "",
    "## Compare two product revisions",
    "",
    "```bash",
    "gefi-model register --repo <gefi clone> --new <full commit id> --text   # lock against another commit",
    "gefi-model register --repo <gefi clone> --old <id> --new <id>           # the same as JSON",
    "gefi-model register --repo <gefi clone> --new <id> --crosswalk          # names and states for other lanes",
    "```",
    "",
    "It reads Git objects only: no checkout, no index, and no product code runs. It needs no network.",
    "",
    "| Field | Meaning |",
    "|---|---|",
    "| `changes` | Added, removed and changed models and versions, by stable id, each with its place |",
    "| `changes_sha256` | The same for the same changes, whatever the order of the rows |",
    "| `agreement` | `confirmed` only when all four records are there and name the same models |",
    "| `states` | Declared, routed, experiment, available. `qualified` is always `no_record` |",
    "| `problems_new`, `problems_gone` | Ambiguous tags, aliases, orphans |",
    "| `stated_totals` | The register's own totals beside a new count of its rows |",
    "",
    "The crosswalk lists each version once with its names, declaration digest and states. `rows_sha256` is its",
    "evidence digest. A synthetic example is `tests/repo/data/register-crosswalk.mock.json`.",
    "",
    "A record that is listed twice, an ambiguous alias or an unknown schema gives a reason and no output. It never",
    "changes the lock. To go back, compare with the old commit: the lock still names it.",
    "",
    "## Can evidence be used at another commit?",
    "",
    "```bash",
    "gefi-model compatibility --repo <gefi clone> --at library=<id> --at observed=<id> --text",
    "gefi-model compatibility --repo <gefi clone> --at new=<id> --previous before.json   # reads only what is new",
    "gefi-model compatibility --repo <gefi clone> --at new=<id> --propose-lock new       # prints, writes nothing",
    "```",
    "",
    "One record for GF-M31, GF-M32 and GF-M38 each (#170), with one position for each commit. It joins definition,",
    "experiment, exact version, kernel, all imports and test protocol, each with digest, file and lines. The command",
    "exits 1 when the last commit may not be replayed. `gefi.model.component-compatibility.draft`, version 1.",
    "A synthetic example for other sessions is `tests/repo/data/component-compatibility.mock.json`.",
    "",
    "| Result | Meaning |",
    "|---|---|",
    "| `identical` | Complete at both commits, and nothing in the record changed |",
    "| `changed` | Complete at both, with each difference and its kind. `repeat` lists the checks to do again |",
    "| `incomplete` | Something is missing at one of them. `content` says apart from that whether it changed |",
    "| `unavailable` | No commit, no record, or a name with two meanings |",
    "",
    "- **The version is the one that the API lists.** A higher number is shown beside it and never chosen.",
    "- **Comments and layout** of Python code are told apart from a calculation. They still need new pins.",
    "- **A changed import** affects every version of any model that needs it. All of them are in `affected`.",
    "- **`selected`** says whether all three may be tried together at one commit. Evidence that was read at another",
    "  commit is refused. Approval, rights and results are other gates and are `not_evaluated`.",
    "",
    "Read on 2026-12-28 at four commits: the lock, the library `61d787a315a1883012273075efe56de12951be94`, and the",
    "observed `096bc9ba1a46547cedf7288efea3dc38d97255e2` and `1d9fd970e57a291af0a9ec3661604a47cbe2c99d`.",
    "",
    "| Model | From the lock to the latest | Remaining gap |",
    "|---|---|---|",
    "| GF-M31 | `identical`, only `startup-1_0_0` is routed | none in these records |",
    "| GF-M32 | `changed`: `vc-valuation-1.1.0` was added beside it | the route is still `vc-valuation-1_0_0` |",
    "| GF-M38 | `incomplete`, content identical | the declaration does not pin `gefi_quant/__init__.py` |",
    "",
    "So a replay of all three is denied at each of the four. The gap in GF-M38 is in the product: its [declaration]("
    "https://github.com/GenerativeFinance/gefi/blob/1d9fd970e57a291af0a9ec3661604a47cbe2c99d/platform/services/quant-engine/declarations/runway-1.0.0.json#L7-L20)",
    "names two files, and its [CI exception]("
    "https://github.com/GenerativeFinance/gefi/blob/1d9fd970e57a291af0a9ec3661604a47cbe2c99d/platform/ci/import_closure_ratchet.py#L57)",
    "allows the third to be missing. An exception completes nothing. The product owner decides (gefi#1240, gefi#113).",
    "A new lock would not change this result.",
    "",
    "The [current financial evidence report](../src/gefi_model/adapters/repo/financial-evidence-report.md) compares "
    "the",
    "lock, library and product main, with affected test identities and a reproducible lock preview.",
)


def render(lock: dict[str, Any]) -> str:
    base = lock["base"]["commit"]
    gefi = f"https://github.com/{lock['repository']}"
    out = [
        "# GeFi compatibility matrix",
        "",
        "Generated by `gefi-model upstream docs` from `contracts/gefi-lock.json`. Do not edit by hand (#3).",
        "",
        f"Base: [`{base[:12]}`]({gefi}/commit/{base}). Rows: {lock['matrix']['epics']} epics and",
        f"{lock['matrix']['children']} open children, plus the closed manifest gefi#1609.",
        "",
        *NOTES,
        "",
        "## Pull requests",
        "",
        "| PR | Head | On base? | Changed files | Of those, same on base | Contained in |",
        "|---|---|---|---:|---:|---|",
    ]
    for p in lock["pull_requests"] + lock["other_pull_requests"]:
        note = " (comparison only)" if p.get("comparison_only") else ""
        out.append(
            f"| [gefi#{p['number']}]({gefi}/pull/{p['number']}){note} | `{p['head'][:9]}` | "
            f"{p['disposition'].replace('_', ' ')} | {p['changed']} | {p['landed']} | "
            f"{', '.join('gefi#' + str(n) for n in p['contained_in']) or '-'} |"
        )
    seen = sorted(int(n) for n in lock["examined_pull_requests"])
    if seen:
        out += [
            "",
            f"{len(seen)} other pull request heads were examined, up to gefi#{seen[-1]}. The table lists each one that "
            "changes a component file or whose head is contained in a head above. The rest do neither.",
        ]
    out += [
        "",
        "## Components",
        "",
        "| INT | Issue | Component | Implementation | Review | Reuse here | Model issues | Not on base yet |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for c in lock["components"]:
        absent = [f["path"].rsplit("/", 1)[-1] for f in c["files"] if not f["base_blob"]]
        out.append(
            f"| {c['int']} | [gefi#{c['issue']}]({gefi}/issues/{c['issue']}) | {c['title']} | "
            f"{c['implementation'].replace('_', ' ')} | {c['review_state'] or 'closed, no review'} | "
            f"{c['reuse']} | "
            f"{', '.join('#' + str(n) for n in c['consumers']) or '-'} | {', '.join(absent) or '-'} |"
        )
    out += ["", "## Authority documents", "", "| Document | Status | Governs |", "|---|---|---|"]
    for a in lock["authorities"]:
        out.append(
            f"| [{a['id']}]({gefi}/blob/{base}/{a['path']}) | {a['status'].replace('_', ' ')} | {a['governs']} |"
        )
    return "\n".join(out) + "\n"
