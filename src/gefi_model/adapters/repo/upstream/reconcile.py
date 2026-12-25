"""Build and check the GeFi compatibility lock (model #3).

The lock separates four things that are easy to merge into one word, "done":

- `observed`: the file exists at some commit we read;
- `proposed`: it exists, or differs, only at a pull request's head;
- `merged_to_base`: the exact blob is on the pinned base commit;
- `independently_accepted`: a named human reviewer accepted it. Git cannot show this, so it is false unless the
  upstream matrix records one.

A pull request's state comes from ancestry and blob contents, never from a title, a label or a merge message. A pull
request merged into a feature branch is `contained_in` that branch and is not on the base.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from gefi_model.adapters.repo.files import is_sealed, seal
from gefi_model.adapters.repo.git import Git, GitError
from gefi_model.canonical import digest, strict_loads
from gefi_model.errors import GefiModelError

LOCK_SCHEMA = "gefi-model.upstream-lock/v1"
INVENTORY_SCHEMA = "gefi-model.upstream-inventory/v1"
SCHEMA_ID = re.compile(r"""["']((?:gefi[.-][a-z0-9.-]+)[/.]v[0-9]+)["']""")
ROW = re.compile(r"^\|\s*\[#(\d+)\]\([^)]*\)\s*\|(.*)\|\s*$")
EPIC = re.compile(r"^### (INT-\d\d) .*?\[#(\d+)\]")
REUSE = {"reuse", "integrate", "reference", "none"}
DISPOSITIONS = ("in_base", "content_in_base", "partly_in_base", "not_in_base")
PROPRIETARY = {
    "spdx": "LicenseRef-GeFi-Proprietary",
    "source": "LICENSE",
    "copy_allowed": False,
    "condition": "Run from a local pinned checkout only. Copying source into another repository needs the "
    "copyright holder's explicit written permission.",
}


Doc = dict[str, Any]


class ReconcileError(GefiModelError):
    """An inventory, matrix or lock that does not describe the pinned objects."""


def parse_matrix(text: str) -> Doc:
    """The upstream 69-row matrix: {"epics": {number: INT-nn}, "rows": {number: row}}. A repeated row is refused."""
    epics: dict[int, str] = {}
    rows: dict[int, Doc] = {}
    epic: int | None = None
    for number, line in enumerate(text.splitlines(), 1):
        head = EPIC.match(line)
        if head:
            epic = int(head.group(2))
            if epic in epics:
                raise ReconcileError("matrix_epic_repeated", str(epic))
            epics[epic] = head.group(1)
            continue
        row = ROW.match(line)
        if row and epic is not None:
            issue, cells = int(row.group(1)), [c.strip() for c in row.group(2).split("|")]
            if len(cells) != 6:
                continue
            if issue in rows:
                raise ReconcileError("matrix_row_repeated", str(issue))
            rows[issue] = {
                "epic": epic,
                "component": cells[0],
                "review_state": cells[1],
                "pull_requests": [int(n) for n in re.findall(r"\[#(\d+)\]", cells[2])],
                "tests": re.findall(r"`([a-z0-9_]+)`", cells[3]),
                "also_needed": None
                if cells[5] in ("\u2013", "-", "")
                else re.sub(r"\[(#\d+)\]\([^)]*\)", r"\1", cells[5]),
                "line": number,
            }
    return {"epics": epics, "rows": rows}


def interfaces(path: str, data: bytes) -> Doc:
    """Names a consumer can rely on: schema ids, public functions and classes, and whether it is a command."""
    text = data.decode("utf-8", "replace")
    found: Doc = {"schemas": sorted(set(SCHEMA_ID.findall(text))), "public": [], "command": False}
    if path.endswith(".py"):
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return {**found, "unparsed": True}
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and not node.name.startswith("_"):
                found["public"].append(node.name)
        found["command"] = "main" in found["public"]
    return found


def pull_request(git: Git, base: str, number: int, head: str, others: Mapping[int, str]) -> Doc:
    """Where the head's content is, by ancestry first and then by comparing every changed blob with the base."""
    fork = git.merge_base(base, head)
    if fork is None:
        return {
            "number": number,
            "head": head,
            "merge_base": None,
            "disposition": "not_in_base",
            "unrelated_history": True,
            "changed": 0,
            "landed": 0,
            "contained_in": [],
        }
    changed = git.changes(fork, head)
    if git.is_ancestor(head, base):
        disposition, landed = "in_base", len(changed)
    else:
        on_base = git.ls_tree(base)
        landed = sum((on_base.get(p, (None, None))[1]) == after for p, (_, _, after) in changed.items())
        disposition = (
            "not_in_base"
            if not changed or landed == 0
            else "content_in_base"
            if landed == len(changed)
            else "partly_in_base"
        )
    return {
        "number": number,
        "head": head,
        "merge_base": fork,
        "disposition": disposition,
        "changed": len(changed),
        "landed": landed,
        "unrelated_history": False,
        "contained_in": sorted(n for n, other in others.items() if n != number and git.is_ancestor(head, other)),
    }


def _expand(inventory: Doc, name: str) -> str:
    key, _, rest = name.partition(":")
    if key not in inventory["roots"] or not rest:
        raise ReconcileError("inventory_path_invalid", name)
    return str(inventory["roots"][key]) + rest


def _test_files(names: Iterable[str], listing: list[str]) -> tuple[list[str], list[str]]:
    """Files for the matrix's short test names, and the names that match none."""
    found: list[str] = []
    missing: list[str] = []
    for name in names:
        hits = [
            p
            for stem in (f"platform/ci/tests/test_intelligence_{name}.py", f"platform/ci/tests/test_{name}.py")
            for p in listing
            if p == stem
        ]
        hits = hits or [
            p for p in listing if p.startswith(f"platform/evaluation/tests/test_{name}") and p.endswith(".py")
        ]
        (found.extend(hits) if hits else missing.append(name))
    return sorted(set(found)), missing


def file_states(path: str, base_tree: dict[str, tuple[str, str]], heads: dict[int, dict[str, str]]) -> Doc:
    """The blob of `path` on the base and at each pull request that changes it."""
    on_base = base_tree.get(path, (None, None))[1]
    proposed = {str(n): tree[path] for n, tree in sorted(heads.items()) if path in tree and tree[path] != on_base}
    state = (
        "merged_to_base"
        if on_base and not proposed
        else "merged_with_proposed_change"
        if on_base
        else "proposed_only"
        if proposed
        else "missing"
    )
    return {"path": path, "base_blob": on_base, "proposed": proposed, "state": state}


def build(git: Git, inventory: Doc, *, watch: Mapping[int, str] | None = None) -> Doc:
    """The lock for `inventory`. `watch` maps other pull requests to heads, to report later work on the same files."""
    check_inventory(inventory)
    base = git.commit(inventory["base"]["commit"])
    base_tree = git.ls_tree(base)
    requests = {p["number"]: git.commit(p["head"]) for p in inventory["pull_requests"]}
    records: list[Doc] = []
    changed_at: dict[int, dict[str, str]] = {}
    for entry in inventory["pull_requests"]:
        record = pull_request(git, base, entry["number"], entry["head"], requests)
        record["comparison_only"] = bool(entry.get("comparison_only"))
        records.append(record)
        if record["merge_base"] and not record["comparison_only"] and record["disposition"] != "in_base":
            changed_at[entry["number"]] = {
                p: after for p, (_, _, after) in git.changes(record["merge_base"], entry["head"]).items() if after
            }
    matrix_ref = inventory["matrix"]
    head = requests[matrix_ref["pull_request"]]
    matrix_blob = git.ls_tree(head, matrix_ref["path"]).get(matrix_ref["path"])
    if matrix_blob is None:
        raise ReconcileError("matrix_missing", matrix_ref["path"])
    matrix = parse_matrix(git.blobs([matrix_blob[1]])[matrix_blob[1]].decode("utf-8"))
    listing = sorted(set(base_tree).union(*[set(t) for t in changed_at.values()]) if changed_at else base_tree)

    wanted: list[tuple[Doc, Doc, list[Doc], list[Doc], list[str]]] = []
    components: list[Doc] = []
    blobs: set[str] = set()
    for item in inventory["components"]:
        row = matrix["rows"].get(item["issue"], {})
        files = [file_states(_expand(inventory, p), base_tree, changed_at) for p in item["paths"]]
        tests, unknown = _test_files(row.get("tests", ()), listing)
        tests = sorted(set(tests) | {_expand(inventory, p) for p in item.get("tests", ())})
        test_files = [file_states(p, base_tree, changed_at) for p in tests]
        for f in files + test_files:
            blobs |= {b for b in (f["base_blob"], *f["proposed"].values()) if b}
        wanted.append((item, row, files, test_files, unknown))
    contents = git.blobs(blobs)
    for item, row, files, test_files, unknown in wanted:
        surface = []
        for f in files:
            versions = {"base": f["base_blob"], **f["proposed"]}
            surface.append(
                {"path": f["path"], **{v: interfaces(f["path"], contents[b]) for v, b in versions.items() if b}}
            )
        states = {f["state"] for f in files}
        implementation = (
            "missing"
            if states == {"missing"}
            else "proposed_only"
            if "merged_to_base" not in states and "merged_with_proposed_change" not in states
            else "merged_to_base"
            if states == {"merged_to_base"}
            else "merged_with_proposed_change"
        )
        missing = [f"file_not_on_base:{f['path']}" for f in files if not f["base_blob"]]
        missing += [f"test_name_unresolved:{n}" for n in unknown]
        limitations = [] if item.get("closed") else ["no independent human review is recorded upstream"]
        if row.get("also_needed"):
            limitations.append(row["also_needed"])
        components.append(
            {
                "issue": item["issue"],
                "epic": item["epic"],
                "int": inventory["epics"][str(item["epic"])],
                "title": row.get("component") or ("Closed artifact manifest" if item.get("closed") else None),
                "issue_state": "closed_without_recorded_review" if item.get("closed") else "open_in_matrix",
                "review_state": row.get("review_state"),
                "pull_requests": row.get("pull_requests", []),
                "implementation": implementation,
                "independently_accepted": False,
                "files": files,
                "tests": test_files,
                "interfaces": surface,
                "consumers": item["consumers"],
                "reuse": item["reuse"],
                "rights": "proprietary",
                "limitations": limitations,
                "missing_prerequisites": missing,
            }
        )
    later: list[Doc] = []
    examined = {str(n): sha for n, sha in sorted((watch or {}).items()) if n not in requests}
    paths = {f["path"] for c in components for f in c["files"]}
    for number, sha in sorted((watch or {}).items()):
        if number in requests:
            continue
        record = pull_request(git, base, number, sha, requests)
        touched = sorted(
            p for p in (git.changes(record["merge_base"], sha) if record["merge_base"] else ()) if p in paths
        )
        if touched or record["contained_in"]:
            later.append(
                {
                    **{k: record[k] for k in ("number", "head", "disposition", "changed", "landed", "contained_in")},
                    "component_files": touched,
                }
            )
    authorities = []
    for item in inventory["authorities"]:
        entry = base_tree.get(item["path"])
        if entry is None:
            raise ReconcileError("authority_missing", item["path"])
        text = git.blobs([entry[1]])[entry[1]].decode("utf-8", "replace") if item["id"].startswith("ADR") else ""
        authorities.append({**item, "blob": entry[1], "status": adr_status(text) if text else "in_force"})
    lock = seal(
        {
            "schema": LOCK_SCHEMA,
            "repository": inventory["repository"],
            "base": {**inventory["base"], "tree": git.tree_id(base)},
            "inventory_digest": digest(inventory),
            "matrix": {
                **matrix_ref,
                "blob": matrix_blob[1],
                "epics": len(matrix["epics"]),
                "children": len(matrix["rows"]),
                "live_issue_state": "not_observed",
            },
            "rights": {
                "proprietary": {**PROPRIETARY, "blob": base_tree["LICENSE"][1] if "LICENSE" in base_tree else None}
            },
            "authorities": authorities,
            "pull_requests": records,
            "components": components,
            "other_pull_requests": later,
            "examined_pull_requests": examined,
        }
    )
    problems = check_lock(lock, matrix)
    if problems:
        raise ReconcileError("lock_incomplete", "; ".join(problems[:5]))
    return lock


def adr_status(text: str) -> str:
    """accepted, accepted_in_part, proposed or unknown, from the status line near the top of the file."""
    for line in text.splitlines()[:15]:
        found = re.search(r"status:\W*([A-Za-z ]+)", line, re.I)
        if found:
            words = found.group(1).lower()
            if "in part" in words:
                return "accepted_in_part"
            for word in ("superseded", "rejected", "proposed", "draft", "accepted"):
                if word in words:
                    return "proposed" if word == "draft" else word
    return "unknown"


def check_inventory(inventory: Any) -> None:
    if not isinstance(inventory, dict) or inventory.get("schema") != INVENTORY_SCHEMA:
        raise ReconcileError("inventory_schema_unknown", "unsupported inventory")
    issues = [c["issue"] for c in inventory["components"]]
    if len(issues) != len(set(issues)):
        raise ReconcileError("inventory_issue_repeated", "an issue is listed twice")
    for c in inventory["components"]:
        if c["reuse"] not in REUSE or str(c["epic"]) not in inventory["epics"] or not c["paths"]:
            raise ReconcileError("inventory_component_invalid", str(c["issue"]))


def check_lock(lock: Any, matrix: Doc | None = None) -> list[str]:
    """Structural problems, without a repository. With `matrix`, also that each open row maps exactly once."""
    problems = []
    if not isinstance(lock, dict) or lock.get("schema") != LOCK_SCHEMA:
        return ["schema_unknown"]
    if not is_sealed(lock):
        problems.append("digest_mismatch")
    issues = [c["issue"] for c in lock["components"]]
    problems += [f"issue_repeated:{n}" for n in sorted({n for n in issues if issues.count(n) > 1})]
    if matrix is not None:
        mapped = {c["issue"] for c in lock["components"] if c["issue_state"] == "open_in_matrix"}
        problems += [f"row_unmapped:{n}" for n in sorted(set(matrix["rows"]) - mapped)]
        problems += [f"component_without_row:{n}" for n in sorted(mapped - set(matrix["rows"]))]
        problems += [
            f"epic_mismatch:{c['issue']}"
            for c in lock["components"]
            if c["issue"] in matrix["rows"] and matrix["rows"][c["issue"]]["epic"] != c["epic"]
        ]
    for c in lock["components"]:
        on_base = all(f["base_blob"] for f in c["files"])
        if c["implementation"] in ("merged_to_base",) and not on_base:
            problems.append(f"overclaimed:{c['issue']}")
        if c["independently_accepted"]:
            problems.append(f"acceptance_without_evidence:{c['issue']}")
    if not any(c["issue"] == 1609 and c["reuse"] == "reuse" for c in lock["components"]):
        problems.append("closed_manifest_without_reuse_entry")
    return problems


def verify(git: Git, lock: Doc, inventory: Doc) -> Doc:
    """Rebuild from the pinned objects and compare. Every blob named in the lock is re-hashed on the way."""
    problems = check_lock(lock)
    if lock.get("inventory_digest") != digest(inventory):
        problems.append("inventory_differs")
    try:
        watch = {int(n): head for n, head in lock["examined_pull_requests"].items()}
        rebuilt = build(git, inventory, watch=watch)
        if rebuilt != lock:
            problems.append("rebuild_differs")
    except (GitError, ReconcileError) as error:
        problems.append(error.code)
    return {"status": "ok" if not problems else "failed", "problems": problems}


def consumer_state(lock: Doc, consumer: int, *, supported: frozenset[str] = frozenset()) -> Doc:
    """What model issue `consumer` may use. A missing file blocks this consumer only, never the others."""
    ready: list[Doc] = []
    blocked: list[Doc] = []
    for c in lock["components"]:
        if consumer in c["consumers"]:
            absent = [f["path"] for f in c["files"] if not f["base_blob"]]
            usable = [f["path"] for f in c["files"] if f["base_blob"]]
            unknown = sorted(
                {
                    s
                    for i in c["interfaces"]
                    for s in i.get("base", {}).get("schemas", ())
                    if supported and s not in supported
                }
            )
            entry = {"issue": c["issue"], "usable": usable, "absent": absent, "unsupported_schemas": unknown}
            (ready if usable and not unknown else blocked).append(entry)
    return {"consumer": consumer, "ready": ready, "blocked": blocked}


def load(path: Path) -> Doc:
    value: Doc = strict_loads(path.read_bytes())
    return value
