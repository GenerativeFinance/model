"""How far each financial model of the product is built: from its definition to the code, the API, the pages and tests.

`specialists` joins the product's own records. This module follows them into the code. The class of a model is worked
out from links that were found, never from a name that looks right, and `missing` names every link that was not.
A class says nothing about quality: `integrated` means that the parts are connected, not that a result is right.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Literal

from gefi_model.adapters.repo.links import Links
from gefi_model.adapters.repo.query import Index, QueryError
from gefi_model.adapters.repo.register import DECLARATIONS, ENGINE, QUALIFIED, read
from gefi_model.adapters.repo.specialists import Records, specialists

Status = Literal["integrated", "incomplete_integration", "unlinked_code", "definition_only"]
STATUSES: dict[Status, str] = {
    "integrated": "calculation code found, the product routes a version, API code names it and a route leads there",
    "incomplete_integration": "calculation code found, and at least one of those links is missing",
    "unlinked_code": "no record names a calculation; engine or API code only mentions the model",
    "definition_only": "defined, and no engine or API code mentions it",
}
PROTOCOLS = "platform/evaluation/gfm_protocols/"
RUNNER = "platform/services/calculation-supervisor/entries.json"
_ENTRY = re.compile(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*){2,}")


def implementations(index: Index, only: str | None = None, links: Links | None = None) -> dict[str, Any]:
    """The implementation graph of all models, or of one. Every place has a path, and lines where they are known."""
    links, records = links or Links(index), Records(index)
    if "models" not in links.shared:
        everything = specialists(index)
        names = {name: m["id"] for m in everything["models"] for name in _identifiers(m)}
        places = links.naming(names)
        spread: dict[str, set[str]] = {}
        for name, found in places.items():
            for place in found:
                spread.setdefault(place["path"], set()).add(names[name])
        links.shared["models"] = everything, places, spread
        links.shared["register"] = read(index.git, index.commit)
    base, places, spread = links.shared["models"]
    register = links.shared["register"]
    chosen = [m for m in base["models"] if not only or only in (m["id"], m["experiment_id"], m["slug"])]
    if not chosen:
        raise QueryError("model_unknown", str(only))
    # A file that names most of the models is a list of them. It says nothing about one.
    lists = {p for p, ids in spread.items() if len(ids) * 2 >= len(base["models"]) > 1}
    models = [_model(links, records, m, places, lists, register["models"][m["id"]]) for m in chosen]
    return {
        "contract": "gefi.model.financial-implementation.draft",
        "repository": index.repo,
        "commit": index.commit,
        "sources": base["sources"],
        "standing": base["standing"],
        "statuses": STATUSES,
        "qualification": QUALIFIED,
        "counts": dict(sorted(Counter(m["status"] for m in models).items())),
        "missing": dict(sorted(Counter(x for m in models for x in m["missing"]).items())),
        "research_proposals": {
            "count": None,
            "reason": "no proposal is a record of the product repository; an admitted register lists them (#35)",
        },
        "catalogue_wide": [
            {"path": p, "side": links.side(p), "models": len(spread[p]), "pages": [x["path"] for x in links.pages(p)]}
            for p in sorted(lists)
        ],
        "models": models,
        **(
            {
                "reconciliation": base["reconciliation"],
                "register": {k: register[k] for k in ("sources", "agreement", "counts", "stated_totals", "problems")},
            }
            if only is None
            else {}
        ),
    }


def _identifiers(model: dict[str, Any]) -> set[str]:
    """The names code can use for a model. A slug of one word is left out: it is also an ordinary word."""
    names = {model["id"], model["experiment_id"], *(v["version"] for v in model["versions"])}
    names |= {str(v["version"]).replace(".", "_") for v in model["versions"]} | set(model["routed_versions"])
    names |= {model["slug"]} if "-" in str(model["slug"]) else set()
    return {n for n in names if isinstance(n, str) and re.search(r"[-_.]", n)}


def _model(
    links: Links,
    records: Records,
    model: dict[str, Any],
    places: dict[str, list[dict[str, Any]]],
    lists: set[str],
    register: dict[str, Any],
) -> dict[str, Any]:
    checked = register["versions"]
    calculations = _calculations(links, records, model)
    found = [c for c in calculations if c["found"]]
    uses: dict[str, dict[str, Any]] = {}
    for name in sorted(_identifiers(model)):
        for place in places.get(name, ()):
            if place["path"] in lists:
                continue
            row = uses.setdefault(place["path"], {"path": place["path"], "line": place["line"], "names": []})
            row["line"] = min(row["line"], place["line"])
            row["names"].append(name)
    api = [_with_symbol(links.index, u) for u in uses.values() if links.side(u["path"]) == "api" and _runs(u["path"])]
    ui = [u for u in uses.values() if links.side(u["path"]) == "ui" and _runs(u["path"])]
    routes: dict[tuple[str, str], dict[str, Any]] = {}
    for use in api:
        for route in links.routes(use["path"], use["symbol"]):
            row = routes.setdefault((route["method"], route["path"]), {**route, "through": use["path"]})
            if route["certainty"] == "proven":
                row["certainty"] = "proven"
    versions = {str(v).replace(".", "_") for v in model["routed_versions"]}
    routed = [u for u in api if versions.intersection(u["names"])]
    for use in ui:
        use["pages"] = [p["path"] for p in links.pages(use["path"])]
    modules = {c["path"] for c in found}
    mentions = [
        {"path": u["path"], "line": u["line"]}
        for u in uses.values()
        if u["path"].startswith(ENGINE) and u["path"] not in modules
    ]
    tests = _tests(links, found)
    checks = {
        "calculation": bool(found),
        "declaration": bool(model["versions"]),
        "tests": bool(tests),
        "passed_experiment": model["evaluation"]["experiment"] == "passed",
        "routed_version": bool(model["routed_versions"]),
        "api_route": bool(routed and routes),
        "page": any(u["pages"] for u in ui),
        "owner": model["owner"] is not None,
        "data_requirement": bool(model["versions"]) and "data_requirement_not_stated" not in model["gaps"],
        "matching_digests": not model["broken"],
    }
    status: Status
    if found:
        whole = all(checks[k] for k in ("calculation", "routed_version", "api_route", "matching_digests"))
        status = "integrated" if whole else "incomplete_integration"
    else:
        status = "unlinked_code" if mentions or calculations or api else "definition_only"
    return {
        "id": model["id"], "experiment_id": model["experiment_id"], "slug": model["slug"], "name": model["name"],
        "domain": {"family": model["family"], "wing": model["wing"]},
        "status": status,
        "missing": [k for k, ok in checks.items() if not ok],
        "defined_in": model["defined_in"], "registered_in": model["registered_in"],
        "calculations": calculations,
        "mentions": mentions[:20],
        "contracts": [
            {
                "version": v["version"], "declaration": v["declaration"], "input": v.get("input"),
                "output": v.get("output"), "capability": v.get("capability"),
                **{k: checked[v["key"]][k] for k in ("states", "problems", "imports", "relation")},
            }
            for v in model["versions"]
        ],
        "started_by_api": register["routed"],
        "data": _data(records, model),
        "evaluation": {**model["evaluation"], "tests": tests},
        "api": {"code": api, "routes": list(routes.values()), "routed_versions": model["routed_versions"]},
        "ui": sorted(ui, key=lambda u: u["path"]),
        "hosted_by": {**_hosts(links, found, api), "isolated_runner": _runner(records, model)},
        "limits": _limits(records, model),
        "issue": model["issue"], "owner": model["owner"], "broken": model["broken"],
    }  # fmt: skip


def _runs(path: str) -> bool:
    """Scripts and evidence folders of an application are tools for its developers. No user meets them."""
    return "/src/" in path and not re.search(r"(^|[/.-])fixtures?[/.]", path)


def _with_symbol(index: Index, use: dict[str, Any]) -> dict[str, Any]:
    inside = next((r for r in index.routes(use["path"]) if r["start"] <= use["line"] <= r["end"] and r["path"]), None)
    holder = index.enclosing(use["path"], use["line"])
    symbol = f"route {inside['method']} {inside['path']}" if inside else holder.name if holder else None
    return {**use, "symbol": symbol}


def _calculations(links: Links, records: Records, model: dict[str, Any]) -> list[dict[str, Any]]:
    """The functions that the product's records name as the calculation. Two records may name the same one."""
    named: dict[str, dict[str, Any]] = {}
    for version in model["versions"]:
        listed = [version.get("entry")]
        path = (version.get("declaration") or {}).get("path")
        value = records.optional(path) if path else None
        for key in ("entries", "additionalEntries"):
            producer = (value or {}).get("producer")
            extra = (value or {}).get(key) or (producer.get(key) if isinstance(producer, dict) else None)
            listed += list(extra.values()) if isinstance(extra, dict) else extra if isinstance(extra, list) else []
        for item in listed:
            entry = item.get("entry") if isinstance(item, dict) else item
            if isinstance(entry, str) and _ENTRY.fullmatch(entry):
                row = named.setdefault(entry, {"entry": entry, "named_by": []})
                row["named_by"].append({"record": "declaration", "version": version["version"], "path": path})
    for plan in model["evaluation"]["reference_plans"]:
        if isinstance(plan["producer"], str) and _ENTRY.fullmatch(plan["producer"]):
            row = named.setdefault(plan["producer"], {"entry": plan["producer"], "named_by": []})
            row["named_by"].append({"record": "reference_plan", "id": plan["id"]})
    out = []
    for entry, row in named.items():
        module, _, function = entry.rpartition(".")
        path = ENGINE + module.replace(".", "/") + ".py"
        try:
            functions = links.functions(path, function)
        except QueryError:
            out.append({**row, "path": path, "symbol": function, "found": False, "functions": []})
            continue
        out.append(
            {
                **row, "path": path, "symbol": function, "found": True,
                "line_start": functions[0]["line_start"], "line_end": functions[0]["line_end"],
                "blob": links.index.file(path)[1],
                "functions": functions[1:],
                "modules": sorted({f["path"] for f in functions}),
            }
        )  # fmt: skip
    return out


def _tests(links: Links, calculations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    best: dict[str, dict[str, Any]] = {}
    for item in calculations:
        for test in links.tests(item["path"], item["symbol"]):
            best.setdefault(test["path"], test)
    return sorted(best.values(), key=lambda t: t["path"])


def _data(records: Records, model: dict[str, Any]) -> dict[str, Any]:
    """What the records say about data. `requirement` is the product's word; an unstated one stays unstated."""
    path = f"{PROTOCOLS}{model['experiment_id']}.json"
    protocol = records.optional(path)
    protocol = protocol if isinstance(protocol, dict) else None
    population = (protocol or {}).get("population")
    population = population if isinstance(population, dict) else {}
    return {
        "requirement": [{"version": v["version"], "stated": v.get("data_requirement")} for v in model["versions"]],
        "protocol": {
            "path": path,
            "sha256": records.digest(path),
            "rights_as_stated": protocol.get("dataRights"),
            "study": population.get("study"),
            "input_sha256": population.get("inputSha256"),
            "cases": len(population["caseIds"]) if isinstance(population.get("caseIds"), list) else None,
        }
        if protocol
        else None,
    }


def _hosts(links: Links, calculations: list[dict[str, Any]], api: list[dict[str, Any]]) -> dict[str, Any]:
    def of(paths: set[str]) -> dict[str, set[str]]:
        found: dict[str, set[str]] = {}
        for path in paths:
            for host in links.hosts(path):
                found.setdefault(host["declared_in"], set()).add(path)
        return found

    code, front = of({c["path"] for c in calculations}), of({u["path"] for u in api})
    return {
        "basis": "declared_configuration",
        "calculation": sorted(code),
        "api": sorted(front),
        # The API starts the calculation as a child process, so an image with only one of the two cannot run it.
        "both": sorted(set(code) & set(front)),
    }


def _runner(records: Records, model: dict[str, Any]) -> list[dict[str, Any]]:
    """Versions that the product's isolated runner may start, by its own list."""
    listed = (records.optional(RUNNER) or {}).get("entries")
    versions = {v["version"] for v in model["versions"]}
    return [
        {"path": RUNNER, "pointer": f"/entries/{name}", "version": row.get("version")}
        for name, row in sorted(listed.items() if isinstance(listed, dict) else [])
        if isinstance(row, dict) and row.get("version") in versions
    ]


def _limits(records: Records, model: dict[str, Any]) -> list[dict[str, Any]]:
    """The limits a declaration states, in its own words, with the place of each."""
    out = []
    for version in model["versions"]:
        path = (version.get("declaration") or {}).get("path")
        value = records.optional(path) if path else None
        for number, text in enumerate((value or {}).get("limitations") or []):
            if isinstance(text, str):
                out.append(
                    {"version": version["version"], "path": path, "pointer": f"/limitations/{number}", "text": text}
                )
    return out


def catalogue_table(graph: dict[str, Any]) -> list[list[str]]:
    """The identities as Session 5's crosswalk columns. It holds original models only.

    A model with no version or with several has an empty version, so that the reader stages the row instead of
    trusting a choice that nobody made.
    """
    rows = [["model_id", "kind", "parent_id", "version", "domain", "title", "status"]]
    for m in graph["models"]:
        versions = [c["version"] for c in m["contracts"]]
        domain = re.sub(r"[^a-z0-9]+", "-", str(m["domain"]["family"]).lower()).strip("-")
        rows.append([m["id"], "original", "", versions[0] if len(versions) == 1 else "", domain, m["name"], "active"])
    return rows


def compare_catalogue(
    graph: dict[str, Any], rows: list[list[str]], stated: dict[str, int] | None = None
) -> dict[str, Any]:
    """Another catalogue, such as Session 5's admitted register, held against the product's own models.

    `rows` has the columns of `catalogue_table`. `stated` holds counts that a document gives, by kind. Nothing is made
    up to reach a count: what no record shows is listed as short.
    """
    head = catalogue_table({"models": []})[0]
    if not rows or rows[0] != head or any(len(r) != len(head) for r in rows):
        raise QueryError("catalogue_malformed", ",".join(head))
    mine = {r[0]: dict(zip(head, r, strict=True)) for r in catalogue_table(graph)[1:]}
    theirs: dict[str, list[dict[str, str]]] = {}
    for row in rows[1:]:
        theirs.setdefault(row[0], []).append(dict(zip(head, row, strict=True)))
    findings: list[dict[str, Any]] = []

    def find(code: str, model: str, **detail: Any) -> None:
        findings.append({"code": code, "model": model, **detail})

    for model, held in sorted(theirs.items()):
        if len(held) > 1:
            find("listed_twice", model, times=len(held))
        for entry in held:
            own = mine.get(model)
            if entry["kind"] != "original":
                if own is not None:
                    find("original_listed_as_other_kind", model, kind=entry["kind"])
                if entry["parent_id"] and entry["parent_id"] not in mine and entry["parent_id"] not in theirs:
                    find("parent_unknown", model, parent=entry["parent_id"])
                continue
            if own is None:
                find("not_defined_in_product", model)
                continue
            for field in ("title", "domain", "status"):
                if entry[field] != own[field]:
                    find(f"{field}_differs", model, product=own[field], other=entry[field])
            versions = {c["version"] for m in graph["models"] if m["id"] == model for c in m["contracts"]}
            if entry["version"] and entry["version"] not in versions:
                find("version_not_declared", model, other=entry["version"])
    for model in sorted(mine.keys() - theirs.keys()):
        find("missing_from_other", model)
    listed = Counter(r["kind"] for held in theirs.values() for r in held[:1])
    counts = [
        {"kind": kind, "stated": count, "listed": listed[kind], "short": max(0, count - listed[kind])}
        for kind, count in sorted((stated or {}).items())
    ]
    return {
        "contract": "gefi.model.catalogue-comparison.draft", "commit": graph["commit"],
        "product": len(mine), "other": len(theirs), "listed": dict(sorted(listed.items())), "stated": counts,
        "findings": findings, "agrees": not findings and not any(c["short"] for c in counts),
    }  # fmt: skip


def evidence(graph: dict[str, Any]) -> list[dict[str, Any]]:
    """The graph as single statements, `model relation place`, each with what it rests on."""
    out: list[dict[str, Any]] = []
    for m in graph["models"]:

        def add(relation: str, basis: str, place: dict[str, Any], model: str = m["id"]) -> None:
            out.append({"model": model, "relation": relation, "basis": basis, **place})

        add("defined_in", "record", m["defined_in"])
        for c in m["calculations"]:
            if c["found"]:
                place = {k: c[k] for k in ("path", "blob", "symbol", "line_start", "line_end")}
                add("calculated_by", c["named_by"][0]["record"], place)
        for contract in m["contracts"]:
            if contract["declaration"]:
                place = {"path": contract["declaration"]["path"], "version": contract["version"]}
                add("declared_in", "record", place)
                add("version_states", "checked", {**place, "states": contract["states"]})
        for test in m["evaluation"]["tests"]:
            add("tested_by", test["certainty"], {"path": test["path"]})
        for route in m["api"]["routes"]:
            place = {"path": route["file"], "line_start": route["line"], "route": f"{route['method']} {route['path']}"}
            add("exposed_by", route["certainty"], place)
        for use in m["ui"]:
            add("named_in_ui", "names", {"path": use["path"], "line_start": use["line"]})
        for host in m["hosted_by"]["calculation"]:
            add("hosted_by", "declared", {"path": host})
    return out


__all__ = ["DECLARATIONS", "STATUSES", "catalogue_table", "compare_catalogue", "evidence", "implementations"]
