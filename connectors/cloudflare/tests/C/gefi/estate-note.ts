/** `node tests/C/gefi/estate-note.ts <clone> > notes/C/gefi-estate-table.md`: every part and link, with commit, path and line. */
import { buildEstate, type Proof } from "../../../inventory/intent/components.ts";
import { COMPONENTS, DEPENDENCIES, ESTATE_COMMIT } from "./estate.ts";
import { gefiIntent, repositoryAt } from "./profile.ts";

const clone = process.argv[2];
if (clone === undefined) throw new Error("path of a GenerativeFinance/gefi clone expected");
const files = repositoryAt(clone, ESTATE_COMMIT);
const estate = buildEstate(files, COMPONENTS, DEPENDENCIES, gefiIntent(files, "2026-12-25T00:00:00Z").snapshot);
const cite = (proofs: readonly Proof[]): string => proofs.map((item) => `[${item.path.split("/").slice(-2).join("/")}:${item.line}](https://github.com/GenerativeFinance/gefi/blob/${ESTATE_COMMIT}/${item.path}#L${item.line})`).join(", ");
const area = (text: string): string => text.replaceAll("_", " ");
console.log(`# GeFi estate: parts and links

Written by \`node tests/C/gefi/estate-note.ts <clone>\` from [\`GenerativeFinance/gefi\`](https://github.com/GenerativeFinance/gefi/tree/${ESTATE_COMMIT}) at \`${ESTATE_COMMIT}\`.
It describes files. **None of it is an observation of a running system.**

| State | Meaning |
| --- | --- |
| declared | A Wrangler configuration names it |
| placeholder | A configuration names it with an identifier that nobody has filled in |
| specified | A specification names it and calls it unprovisioned |
| local | A compose file starts it on one machine |
| trial | Code for a trial that production does not use |
| code | A module or data file |

## Parts

| Area | Part | State | Evidence |
| --- | --- | --- | --- |
${estate.components.toSorted((a, b) => (a.category < b.category ? -1 : a.category > b.category ? 1 : 0)).map((item) => `| ${area(item.category)} | ${item.label} (\`${item.id}\`) | ${item.state} | ${cite(item.evidence)} |`).join("\n")}

## Links

| From | To | Evidence |
| --- | --- | --- |
${estate.dependencies.map((item) => `| \`${item.from}\` | \`${item.to}\` | ${cite(item.evidence)} |`).join("\n")}

Quotes without support: ${estate.unsupported.length}.`);
