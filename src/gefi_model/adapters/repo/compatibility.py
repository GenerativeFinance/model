"""Whether evidence about a few financial models still fits another commit of the product (#170).

One record for each component, with one position for each commit. A position joins the definition, the experiment, the
exact version, the kernel with everything it imports, and the test protocol, each with its digest and its place. Two
positions are then `identical`, `changed`, `incomplete` or `unavailable`, always with reasons.

All of it is read from Git objects. Product code is parsed and never imported. A later version of a model is never taken
for the routed one, an exception in the product's CI never completes a declaration, and nothing here approves a model.
"""

from __future__ import annotations

import ast
import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from functools import cache
from itertools import pairwise
from pathlib import Path
from typing import Any, cast

from gefi_model.adapters.repo import register
from gefi_model.adapters.repo.git import Entry, Git, GitError
from gefi_model.adapters.repo.query import REPOSITORY
from gefi_model.adapters.repo.register import DECLARATIONS, PRODUCER, REGISTER, RegisterError
from gefi_model.canonical import digest

CONTRACT = "gefi.model.component-compatibility.draft"
VERSION = 1
CHAIN = ("GF-M31", "GF-M32", "GF-M38")
RATCHET = "platform/ci/import_closure_ratchet.py"
# What has to be repeated when something of a kind changed. A digest covers comments too, so those need new pins.
CHECKS: dict[str, tuple[str, ...]] = {
    "calculation": ("declaration_digest", "exact_reproduction", "import_closure", "registered_studies", "route_pins"),
    "documentation": ("declaration_digest", "import_closure", "route_pins"),
    "moved": ("declaration_digest", "import_closure", "route_pins"),
    "declaration": ("declaration_digest", "declared_terms", "route_pins"),
    "protocol": ("exact_reproduction", "protocol_digest"),
    "study": ("registered_studies",),
    "route": ("route_pins",),
    "identity": ("register_join",),
    "accountability": ("ownership_record",),
    "record": ("register_join",),
}


class Once:
    """Git objects by id, each read once, whatever number of commits hold it."""

    def __init__(self, git: Git) -> None:
        self.git, self.held = git, dict[str, bytes]()
        self.reads = self.bytes = 0

    def commit(self, name: str) -> str:
        return self.git.commit(name)

    def ls_tree(self, commit: str) -> dict[str, Entry]:
        return self.git.ls_tree(commit)

    def blobs(self, oids: Iterable[str]) -> dict[str, bytes]:
        wanted = list(oids)
        found = self.git.blobs(oid for oid in wanted if oid not in self.held)
        self.held.update(found)
        self.reads += len(found)
        self.bytes += sum(map(len, found.values()))
        return {oid: self.held[oid] for oid in wanted}


@cache
def rules() -> str:
    """A digest of the code that reads a position. A position that other code read is read again."""
    return digest([hashlib.sha256(Path(str(f)).read_bytes()).hexdigest() for f in (__file__, register.__file__)])


def lines_of(text: str, pointer: str) -> tuple[int, int]:
    """The first and last line of a value in a JSON text, by its pointer, as in `/models/3`."""
    decode, at = json.JSONDecoder().raw_decode, 0

    def skip(n: int, signs: str = " \t\r\n") -> int:
        while n < len(text) and text[n] in signs:
            n += 1
        return n

    at = skip(0)
    for part in pointer.split("/")[1:]:
        inside, at, number = text[at], skip(at + 1), 0
        while True:
            key = str(number)
            if inside == "{":
                key, at = decode(text, at)
                at = skip(skip(skip(at), ":"))
            if key == part:
                break
            _, at = decode(text, at)
            at, number = skip(skip(at), " \t\r\n,"), number + 1
            if text[at] in "]}":
                raise RegisterError("place_not_found", pointer)
    _, end = decode(text, at)
    return text.count("\n", 0, at) + 1, text.count("\n", 0, end) + 1


def meaning(data: bytes) -> str | None:
    """A digest of what Python would run: without comments, layout and texts that document. None if it cannot be read.

    A module that reads such a text itself (`__doc__`) keeps all of them.
    """
    try:
        tree = ast.parse(data)
        reads_texts = any("__doc__" in (getattr(n, "id", ""), getattr(n, "attr", "")) for n in ast.walk(tree))
        if not reads_texts:
            for node in ast.walk(tree):
                if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
                    first = node.body[0] if node.body else None
                    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                        node.body = node.body[1:]
        return hashlib.sha256(ast.dump(tree).encode()).hexdigest()
    except (SyntaxError, ValueError, RecursionError):
        return None


# -- one commit ------------------------------------------------------------------------------------------------------


def _unavailable(commit: str, components: Sequence[str], code: str, detail: str) -> dict[str, Any]:
    gone = {"state": "unavailable", "reasons": [code], "detail": detail[:200]}
    return {"commit": commit, "read_with": rules(), "components": {c: dict(gone) for c in components}, "dependents": {}}


def position(git: Git | Once, commit: str, components: Sequence[str] = CHAIN) -> dict[str, Any]:
    """Every component at one commit. A record that cannot be joined without a guess is unavailable, with the reason."""
    once = cast(Any, git if isinstance(git, Once) else Once(git))
    try:
        found = register.read(once, commit)
    except (RegisterError, GitError) as error:
        return _unavailable(commit, components, error.code, error.message)
    tree = register._Tree(once, commit)
    engine = register._Engine(tree)
    owner = {str(m["experiment_id"]): name for name, m in found["models"].items() if m["experiment_id"]}
    out: dict[str, Any] = {}
    for component in components:
        if component not in owner:
            out[component] = {"state": "unavailable", "reasons": ["component_not_registered"], "detail": component}
            continue
        out[component] = _component(tree, engine, owner[component], found["models"][owner[component]])
    files = {f["path"] for c in out.values() for f in [*c.get("imports", ()), c.get("kernel") or {}] if f.get("path")}
    dependents: dict[str, list[str]] = {path: [] for path in sorted(files)}
    for model in found["models"].values():
        for key, version in model["versions"].items():
            for path in _needed(engine, version["entry"]) & files:
                dependents[path].append(key)
    return {
        "commit": found["commit"], "read_with": rules(), "components": out,
        "dependents": {path: sorted(who) for path, who in dependents.items()},
    }  # fmt: skip


def _needed(engine: register._Engine, entry: str | None) -> set[str]:
    module = (entry or "").rpartition(".")[0]
    if module not in engine.modules:
        return set()
    return {engine.modules[m] for m in engine.closure(module, initializers=True)[0]}


def _component(tree: register._Tree, engine: register._Engine, name: str, model: dict[str, Any]) -> dict[str, Any]:
    place = model["registered_in"]
    if place is None:
        return {"state": "unavailable", "reasons": ["component_not_registered"], "detail": name}
    versions, routed = model["versions"], [r["id"] for r in model["routed"]]
    # The version that the API lists, and never the highest one. Without exactly one, nobody can say which is meant.
    chosen = [k for k, v in versions.items() if v["normalized"] in routed]
    basis = "routed"
    if not routed:
        chosen, basis = [k for k, v in versions.items() if v["relation"] == "admitted_version"], "admitted_not_routed"
    if len(chosen) != 1 or len(routed) > 1:
        return {"state": "unavailable", "reasons": ["version_ambiguous"], "detail": ", ".join(chosen or routed)}
    version = versions[chosen[0]]
    text = tree.data(REGISTER).decode("utf-8", "replace")
    row = json.loads(text)["models"][int(place["pointer"].rpartition("/")[2])]
    cited = [_cite(tree, "register", REGISTER, *lines_of(text, place["pointer"]))]
    declaration, kernel = version["declaration"], version["module"]
    experiment = version["experiment_evidence"] or {}
    protocol = experiment.get("protocol")
    if declaration["sha256"]:
        held = tree.data(declaration["path"]).decode("utf-8", "replace")
        part = "/producer" if isinstance(json.loads(held).get("producer"), dict) else "/implementation"
        try:
            cited.append(_cite(tree, "declaration", declaration["path"], *lines_of(held, part)))
        except RegisterError:
            cited.append(_cite(tree, "declaration", declaration["path"], 1, 1))
    for listed in model["routed"]:
        if "line" in listed:
            cited.append(_cite(tree, "route", PRODUCER, listed["line"], listed["line"]))
    pinned = {d["path"]: d["stated"] for d in [*version["dependencies"], kernel or {"path": None, "stated": None}]}
    needed = sorted(_needed(engine, version["entry"]))
    missing = [p for p in needed if p not in pinned]
    reasons = [p for p in version["problems"] if p in register._BLOCKS]
    ownership = version["ownership"]
    if ownership["state"] in {"stale", "conflicting", "unknown"} or ownership["agreement"] == "differs":
        reasons.append("ownership_not_verified")
    for record in ownership["records"]:
        path = DECLARATIONS + record["path"]
        if path != declaration["path"]:
            cited.append(_cite(tree, "accountability", path, 1, len(tree.data(path).splitlines())))
    if missing or version["import_closure"] != "complete":
        reasons.append("import_closure_incomplete")
        file = declaration["path"].removeprefix(DECLARATIONS)
        if RATCHET in tree.entries:
            for number, line in enumerate(tree.data(RATCHET).decode("utf-8", "replace").split("\n"), 1):
                if line.strip().startswith((f"'{file}'", f'"{file}"')):
                    cited.append(_cite(tree, "exception_in_ci", RATCHET, number, number))
    if not experiment.get("bound_to_declaration"):
        reasons.append("protocol_not_verified")
    entry_module = engine.modules.get((version["entry"] or "").rpartition(".")[0])
    return {
        "state": "incomplete" if reasons else "complete",
        "reasons": sorted(set(reasons)),
        "definition_id": name,
        "experiment_id": model["experiment_id"],
        "aliases": {k: row[k] for k in ("slug", "sourceId") if isinstance(row.get(k), str)},
        "version": version["version"], "version_chosen_by": basis, "api_version": version["normalized"],
        "routed": routed, "route_states": {r["id"]: r["state"] for r in model["routed"]},
        "declared_versions": {
            k: {"relation": v["relation"], "routed": v["normalized"] in routed, "sha256": v["declaration"]["sha256"]}
            for k, v in versions.items()
        },
        "declaration": {
            "path": declaration["path"], "sha256": declaration["sha256"], "state": declaration["state"],
            "terms_sha256": digest(register._json(tree.data(declaration["path"]), declaration["path"]))
            if declaration["sha256"] else None,
        },
        "entry": version["entry"],
        "kernel": kernel and {**{k: kernel[k] for k in ("path", "sha256", "stated", "state")},
                              "runs_sha256": _runs(tree, kernel["path"])},
        "imports": [
            {"path": p, "sha256": tree.sha(p), "pinned": pinned.get(p), "runs_sha256": _runs(tree, p)}
            for p in needed if p != entry_module
        ],
        "not_pinned": missing,
        "protocol": protocol and {k: protocol[k] for k in ("path", "sha256", "stated", "state")},
        "schemas": version["schemas"],
        "experiment": (row.get("experiment") or {}).get("status"),
        "ownership": ownership,
        "studies": sorted(str(s.get("studyId")) for s in row.get("registeredStudies") or [] if isinstance(s, dict)),
        "study_records_sha256": digest({
            **{k: model["record"][k] for k in ("registered_studies", "reference_studies", "disagreements")},
            "verified_sources": model["study_sources"],
        }),
        "record_sha256": model["record_sha256"],
        "qualified": "no_record",
        "citations": cited,
    }  # fmt: skip


def _runs(tree: register._Tree, path: str | None) -> str | None:
    return meaning(tree.data(path)) if path in tree.entries else None


def _cite(tree: register._Tree, what: str, path: str, start: int, end: int) -> dict[str, Any]:
    return {"what": what, "path": path, "blob": tree.entries[path][1], "line_start": start, "line_end": end}


# -- two commits -----------------------------------------------------------------------------------------------------


def _differences(a: dict[str, Any], b: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def add(field: str, kind: str, old: Any, new: Any, path: str | None = None) -> None:
        out.append({"field": field, "kind": kind, "old": old, "new": new, "path": path})

    for field in ("definition_id", "experiment_id", "aliases"):
        if a[field] != b[field]:
            add(field, "identity", a[field], b[field])
    for field in ("version", "routed", "route_states"):
        if a[field] != b[field]:
            add(field, "route", a[field], b[field])
    # The chosen version has fields of its own, so here it is compared without its digest.
    beside = [
        {k: {**v, "sha256": None} if k == side["version"] else v for k, v in side["declared_versions"].items()}
        for side in (a, b)
    ]
    if beside[0] != beside[1]:
        add("declared_versions", "record", sorted(a["declared_versions"]), sorted(b["declared_versions"]))
    if a["declaration"] != b["declaration"]:
        same = a["declaration"]["terms_sha256"] == b["declaration"]["terms_sha256"]
        kind = "moved" if a["declaration"]["sha256"] == b["declaration"]["sha256"] else "declaration"
        add("declaration", "documentation" if same and kind != "moved" else kind, a["declaration"]["sha256"],
            b["declaration"]["sha256"], b["declaration"]["path"])  # fmt: skip
    if a["entry"] != b["entry"]:
        add("entry", "calculation" if _same_file(a, b) is None else "moved", a["entry"], b["entry"])
    for field, x, y in _files(a, b):
        if x is None or y is None:
            add(field, "calculation", x and x["sha256"], y and y["sha256"], (y or x or {})["path"])
        elif x["sha256"] != y["sha256"]:
            kept = x["runs_sha256"] is not None and x["runs_sha256"] == y["runs_sha256"]
            add(field, "documentation" if kept else "calculation", x["sha256"], y["sha256"], y["path"])
        elif x["path"] != y["path"]:
            add(field, "moved", x["path"], y["path"], y["path"])
    if (a["protocol"] or {}).get("sha256") != (b["protocol"] or {}).get("sha256"):
        old, new = a["protocol"] or {}, b["protocol"] or {}
        add("protocol", "protocol", old.get("sha256"), new.get("sha256"), new.get("path") or old.get("path"))
    if a["schemas"] != b["schemas"]:
        add("schemas", "declaration", a["schemas"], b["schemas"])
    if a["not_pinned"] != b["not_pinned"]:
        add("not_pinned", "declaration", a["not_pinned"], b["not_pinned"])
    owners = [{k: v for k, v in side["ownership"].items() if k != "agreement"} for side in (a, b)]
    if owners[0] != owners[1]:
        add("ownership", "accountability", owners[0], owners[1])
    if a["study_records_sha256"] != b["study_records_sha256"]:
        add("study_records", "study", a["study_records_sha256"], b["study_records_sha256"], REGISTER)
    if a["record_sha256"] != b["record_sha256"] and not any(d["kind"] == "record" for d in out):
        add("register_row", "record", a["record_sha256"], b["record_sha256"], REGISTER)
    return out


def _same_file(a: dict[str, Any], b: dict[str, Any]) -> str | None:
    x, y = a["kernel"] or {}, b["kernel"] or {}
    same = x.get("sha256") == y.get("sha256") is not None and x["path"] != y["path"]
    return str(y["path"]) if same and a["entry"].rpartition(".")[2] == b["entry"].rpartition(".")[2] else None


def _files(a: dict[str, Any], b: dict[str, Any]) -> list[tuple[str, dict[str, Any] | None, dict[str, Any] | None]]:
    """The kernel and each import side by side. An import that only moved has one row and not two."""
    out: list[tuple[str, Any, Any]] = [("kernel", a["kernel"], b["kernel"])] if a["kernel"] or b["kernel"] else []
    old, new = ({f["path"]: f for f in side["imports"]} for side in (a, b))
    gone = [f for p, f in sorted(old.items()) if p not in new]
    moved = set()
    for path in sorted(new.keys() - old.keys()):
        # Each removed file is the origin of one new file at most, also when several have the same bytes.
        before = next((f for f in gone if f["sha256"] == new[path]["sha256"] is not None), None)
        if before:
            out.append(("import", before, new[path]))
            gone.remove(before)
            del old[before["path"]]
            moved.add(path)
    out += [("import", old.get(p), new.get(p)) for p in sorted({*old, *new} - moved) if p in old or p in new]
    return out


def _between(component: str, a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    x, y = a["components"][component], b["components"][component]
    head = {"from": a["commit"], "to": b["commit"]}
    lost = [(side["commit"], held) for side, held in ((a, x), (b, y)) if held["state"] == "unavailable"]
    if lost:
        reasons = sorted({r for _, held in lost for r in held["reasons"]})
        return {**head, "result": "unavailable", "reasons": reasons, "changed": [], "affected": [], "repeat": []}
    changed = _differences(x, y)
    kinds = {c["kind"] for c in changed}
    reasons = [f"{kind}_changed" for kind in sorted(kinds)]
    tag_kept = x["version"] == y["version"] and x["api_version"] == y["api_version"]
    if tag_kept and any(c["old"] != c["new"] for c in changed if c["kind"] in ("calculation", "declaration")):
        reasons.append("same_tag_other_content")
    affected: set[str] = set()
    for c in changed:
        if c["field"] in ("kernel", "import"):
            affected |= {v for side in (a, b) for p in (c["path"], c["old"]) for v in side["dependents"].get(p, ())}
    if kinds - {"record"}:
        affected.add(str(y["version"]))
    incomplete = sorted({*x["reasons"], *y["reasons"]})
    checks = {c for kind in kinds for c in CHECKS[kind]}
    if "protocol_not_verified" in incomplete:
        checks.add("protocol_digest")
    if "ownership_not_verified" in incomplete:
        checks.add("ownership_record")
    if set(incomplete) & {"import_closure_incomplete", "import_closure_not_complete", "import_missing"}:
        checks.add("import_closure")
    if set(incomplete) - {
        "protocol_not_verified",
        "ownership_not_verified",
        "import_closure_incomplete",
        "import_closure_not_complete",
        "import_missing",
    }:
        checks.add("declaration_digest")
    return {
        **head,
        # Incomplete evidence cannot become compatible by not changing.
        "result": "incomplete" if incomplete else "changed" if changed else "identical",
        "reasons": reasons + incomplete,
        "content": "changed" if changed else "identical",
        "changed": changed,
        "only_documentation": bool(kinds) and kinds <= {"documentation"},
        "affected": sorted(affected),
        "repeat": sorted(checks),
    }


# -- the whole chain -------------------------------------------------------------------------------------------------


def _sealed(body: dict[str, Any]) -> dict[str, Any]:
    return {**body, "sha256": digest(body)}


def compatibility(
    git: Git | Once,
    commits: Sequence[tuple[str, str]],
    components: Sequence[str] = CHAIN,
    previous: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """`commits` are (role, full commit id), oldest first. Each pair of neighbours is compared, and first with last.

    Positions of `previous` are used again when it is unchanged and the same code read them. The result is the same.
    """
    if len({role for role, _ in commits}) != len(commits) or not commits:
        raise RegisterError("roles_repeated", ", ".join(role for role, _ in commits))
    once = git if isinstance(git, Once) else Once(git)
    held: dict[str, dict[str, Any]] = {}
    body = {k: v for k, v in previous.items() if k != "sha256"} if isinstance(previous, Mapping) else {}
    if (
        isinstance(previous, Mapping)
        and previous.get("sha256") == digest(body)
        and body.get("contract") == CONTRACT
        and body.get("repository") == REPOSITORY
        and body.get("version") == VERSION
        and isinstance(body.get("positions"), list)
    ):
        for p in body["positions"]:
            if not isinstance(p, dict) or p.get("read_with") != rules() or not isinstance(p.get("components"), dict):
                continue
            available = all(
                isinstance(c, dict) and c.get("state") in ("complete", "incomplete") for c in p["components"].values()
            )
            if tuple(p["components"]) == tuple(components) and available and isinstance(p.get("commit"), str):
                held[p["commit"]] = p
    positions = {}
    for _, commit in commits:
        if commit not in positions:
            cached = held.get(commit)
            if cached:
                try:
                    if once.commit(commit) != commit:
                        cached = None
                except GitError:
                    cached = None
            positions[commit] = cached or position(once, commit, components)
    order = [commit for _, commit in commits]
    pairs = list(pairwise(order)) + ([(order[0], order[-1])] if len(order) > 2 else [])
    return _sealed(
        {
            "contract": CONTRACT,
            "version": VERSION,
            "repository": REPOSITORY,
            "roles": [{"role": role, "commit": commit} for role, commit in commits],
            "positions": list(positions.values()),
            "components": {
                c: [_between(c, positions[a], positions[b]) for a, b in pairs] for c in components
            },
            "selected": {
                role: decide(positions[commit], dict.fromkeys(components, commit)) for role, commit in commits
            },
            "standing": "compares records at fixed commits; it approves no model and changes no lock",
        }
    )  # fmt: skip


def decide(at: Mapping[str, Any], evidence: Mapping[str, str]) -> dict[str, Any]:
    """Whether all components may be replayed together at one commit. `evidence` is the commit that each was read at.

    Allowed is only the attempt. Approval, rights and results are other gates, and this function knows none of them.
    """
    reasons = []
    for component, held in at["components"].items():
        if component not in evidence:
            reasons.append(f"{component}:evidence_missing")
        elif evidence[component] != at["commit"]:
            reasons.append(f"{component}:evidence_of_another_commit")
        if held["state"] != "complete":
            reasons += [f"{component}:{r}" for r in held["reasons"]]
        elif any(state != "matches" for state in held["route_states"].values()):
            reasons.append(f"{component}:route_would_be_refused")
    reasons += [f"{c}:component_unknown" for c in sorted(set(evidence) - set(at["components"]))]
    return {
        "commit": at["commit"], "replay": "denied" if reasons else "may_be_tried", "reasons": reasons,
        "other_gates": "not_evaluated",
    }  # fmt: skip


def lock_diff(git: Git | Once, lock: Mapping[str, Any], commit: str) -> dict[str, Any]:
    """What the lock would name at another commit. A proposal for a person to read: nothing is written."""
    entries, base = git.ls_tree(commit), lock["base"]
    rows = {str(a["path"]): a["blob"] for a in lock["authorities"]}
    affected = []
    for component in lock["components"]:
        tracked = {str(f["path"]): f["base_blob"] for f in (*component["files"], *component["tests"])}
        rows.update(tracked)
        changed = sorted(
            path for path, old in tracked.items() if old != (entries[path][1] if path in entries else None)
        )
        if changed:
            affected.append(
                {
                    "issue": component["issue"],
                    "consumers": component["consumers"],
                    "changed_paths": changed,
                    "validation": [
                        {"path": test["path"], "state": "not_run" if test["path"] in entries else "unavailable"}
                        for test in sorted(component["tests"], key=lambda test: test["path"])
                    ],
                }
            )
    changes = [
        {"path": path, "old": blob, "new": entries[path][1] if path in entries else None}
        for path, blob in sorted(rows.items())
        if (entries[path][1] if path in entries else None) != blob
    ]
    return {
        "proposal": "not_applied", "base": {"old": base["commit"], "new": git.commit(commit)},
        "examined": len(rows), "changes": changes,
        "affected_components": sorted(affected, key=lambda row: row["issue"]),
        "not_covered": "pull request heads, interfaces and review states; `upstream build` derives those",
    }  # fmt: skip


def render(found: Mapping[str, Any]) -> str:
    roles = {r["commit"]: r["role"] for r in reversed(found["roles"])}
    out = []
    for name, rows in found["components"].items():
        out.append(name)
        for row in rows:
            head = f"  {roles[row['from']]} -> {roles[row['to']]}: {row['result']}"
            out.append(head + (f" ({', '.join(row['reasons'])})" if row["reasons"] else ""))
            out += [f"    {c['field']} [{c['kind']}] {c['path'] or ''}".rstrip() for c in row["changed"]]
            if row["repeat"]:
                who = f" for {', '.join(row['affected'])}" if row["affected"] else ""
                out.append(f"    repeat: {', '.join(row['repeat'])}{who}")
    for role, decision in found["selected"].items():
        out.append(f"{role} {decision['commit'][:12]}: replay {decision['replay']}")
        out += [f"  {r}" for r in decision["reasons"]]
    return "\n".join(out) + "\n"
