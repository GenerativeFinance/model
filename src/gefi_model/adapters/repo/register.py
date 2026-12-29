"""The product's evidence register at one commit, checked against its files, and how two commits differ (#121).

Read from Git objects alone: no index, no checkout, and nothing of the product is run. Python files are parsed, never
imported. A record that is listed twice, or that two names could mean, stops the reading with a stable reason: a table
built from it would keep one row and lose the other without a word. One tag that a model gives to two declarations is
kept twice, by file, and neither is available, since nobody can tell from the tag which one is meant.

Five things are kept apart for each version, because each rests on another record:

- `declared`: the register names a declaration file, and the file still has the stated digest;
- `routed`: the API lists the version in its own table, with the digests that it demands;
- `experiment`: the outcome of the registered experiment, only for the version that the register calls the admitted one;
- `available`: every file and import that the version needs is here and unchanged. It is not a statement about a server;
- `qualified`: always `no_record`. The product keeps approvals in its database for each project, not in a file.
"""

from __future__ import annotations

import ast
import hashlib
import json
import posixpath
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from gefi_model.adapters.repo.git import Entry, Git
from gefi_model.adapters.repo.query import REPOSITORY
from gefi_model.canonical import digest
from gefi_model.errors import GefiModelError
from gefi_model.retrieval.untrusted import suspicion

CATALOGUE = "platform/packages/schemas/src/domain/catalogue.v1.json"
DEFINITIONS = "platform/apps/web/src/lib/m8/catalogue-definitions.json"
SOURCE = "platform/ci/catalogue-source.json"
REGISTER = "platform/docs/financial/model-evidence-register.json"
PLANS = "platform/ci/financial-owner-reference-plans.json"
DECLARATIONS = "platform/services/quant-engine/declarations/"
ENGINE = "platform/services/quant-engine/"

VIEW = "model-evidence-register-v1"
PRODUCER = "platform/apps/api/src/valuation-producer.ts"
FUND = "platform/apps/api/src/fund-cash-runtime.json"
PACKAGE = "gefi_quant"
_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,127}")
_SHA = re.compile(r"[0-9a-f]{64}")
_FILE = re.compile(r"[A-Za-z0-9_][\w.-]*(?:/[\w.-]+)+\.\w+")
QUALIFIED = {
    "state": "no_record",
    "reason": "the product records approvals and activations per project in its database, and no file holds one",
}


class RegisterError(GefiModelError):
    """Records that cannot be joined without guessing."""


def normal(version: str) -> str:
    """The form that the API uses as an id: `runway-1.0.0` is `runway-1_0_0`."""
    return re.sub(r"[^a-z0-9-]", "_", version.lower())


def version_key(row: Mapping[str, Any]) -> str:
    """A version tag, with its declaration where the file is not simply named after the tag."""
    tag, file = str(row["version"]), str(row["file"])
    return tag if file == f"{tag}.json" else f"{tag}@{file.removesuffix('.json')}"


class _Tree:
    """The files of one commit, each read once."""

    def __init__(self, git: Git, commit: str) -> None:
        self.git, self.commit = git, git.commit(commit)
        self.entries: dict[str, Entry] = {p: e for p, e in git.ls_tree(commit).items() if e[0] in ("100644", "100755")}
        self._held: dict[str, bytes] = {}

    def fetch(self, paths: Iterable[str]) -> None:
        wanted = {p: self.entries[p][1] for p in paths if p in self.entries and p not in self._held}
        found = self.git.blobs(wanted.values())
        self._held.update({p: found[oid] for p, oid in wanted.items()})

    def data(self, path: str) -> bytes:
        self.fetch([path])
        return self._held[path]

    def sha(self, path: str) -> str:
        return hashlib.sha256(self.data(path)).hexdigest()

    def place(self, path: str) -> str | None:
        """Records name files from the repository, from `platform/` or from the engine."""
        found = (posixpath.normpath(p) for p in (path, f"platform/{path}", ENGINE + path))
        return next((p for p in found if p in self.entries), None)

    def check(self, path: object, stated: object) -> dict[str, Any]:
        if not isinstance(path, str) or not path or len(path) > 400:
            return {"path": None, "sha256": None, "stated": None, "state": "not_named"}
        place = self.place(path)
        wanted = stated if isinstance(stated, str) and _SHA.fullmatch(stated) else None
        if place is None:
            return {"path": path, "sha256": None, "stated": wanted, "state": "missing"}
        held = self.sha(place)
        state = "no_digest_stated" if wanted is None else "verified" if held == wanted else "drifted"
        return {"path": place, "sha256": held, "stated": wanted, "state": state}


def _json(data: bytes, path: str) -> Any:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        out = dict(items)
        if len(out) != len(items):
            twice = next(k for k, n in Counter(k for k, _ in items).items() if n > 1)
            raise RegisterError("json_key_repeated", f"{path}: {twice[:80]!r}")
        return out

    try:
        # Declarations hold fractions as examples, so numbers stay as written.
        return json.loads(data.decode("utf-8"), object_pairs_hook=pairs, parse_float=str, parse_constant=str)
    except (ValueError, RecursionError) as error:
        raise RegisterError("record_unreadable", path) from error


def _rows(value: Any, path: str, pointer: str = "") -> list[dict[str, Any]]:
    if not isinstance(value, list) or not all(isinstance(r, dict) for r in value):
        raise RegisterError("record_type_invalid", f"{path}#{pointer}")
    return value


def _name(row: Mapping[str, Any], key: str, path: str, pointer: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise RegisterError("record_type_invalid", f"{path}#{pointer}/{key}")
    return value


def _unique(names: Iterable[tuple[str, str]], code: str) -> None:
    seen: dict[str, str] = {}
    for name, pointer in names:
        if name in seen:
            raise RegisterError(code, f"{name} at {seen[name]} and {pointer}")
        seen[name] = pointer


def _aliases(rows: list[dict[str, Any]], path: str) -> None:
    """Every name that leads to a model leads to one."""
    owner: dict[str, str] = {}
    for n, row in enumerate(rows):
        for key in ("id", "definitionId", "experimentId", "slug"):
            name = row.get(key)
            if name is None:
                continue
            if not isinstance(name, str):
                raise RegisterError("record_type_invalid", f"{path}#/{n}/{key}")
            mine = str(row.get("id") or row.get("definitionId"))
            if owner.setdefault(name, mine) != mine:
                raise RegisterError("join_ambiguous", f"{name} means {owner[name]} and {mine} in {path}")


def _definitions(tree: _Tree) -> list[dict[str, Any]]:
    rows = _rows(_json(tree.data(DEFINITIONS), DEFINITIONS), DEFINITIONS)
    _unique(((_name(r, "id", DEFINITIONS, f"/{n}"), f"/{n}") for n, r in enumerate(rows)), "definition_id_repeated")
    _aliases(rows, DEFINITIONS)
    return rows


def validate(tree_or_git: _Tree | Git, commit: str = "") -> dict[str, Any]:
    """The four records that name the models, each read strictly. Raises when a lookup table would lose a row."""
    tree = tree_or_git if isinstance(tree_or_git, _Tree) else _Tree(tree_or_git, commit)
    for path in (DEFINITIONS, REGISTER):
        if path not in tree.entries:
            raise RegisterError("register_input_missing", path)
    definitions = _definitions(tree)
    document = _json(tree.data(REGISTER), REGISTER)
    if not isinstance(document, dict):
        raise RegisterError("record_type_invalid", REGISTER)
    if document.get("view", VIEW) != VIEW:
        raise RegisterError("register_schema_unsupported", str(document.get("view"))[:80])
    rows = _rows(document.get("models"), REGISTER, "/models")
    _unique(
        ((_name(r, "definitionId", REGISTER, f"/models/{n}"), f"/models/{n}") for n, r in enumerate(rows)),
        "definition_id_repeated",
    )
    _aliases(rows, REGISTER)
    versions = []
    owner: dict[str, str] = {}
    for n, row in enumerate(rows):
        root, model = f"/models/{n}/declaredVersions", str(row["definitionId"])
        for k, version in enumerate(_rows(row.get("declaredVersions") or [], REGISTER, root)):
            tag = _name(version, "version", REGISTER, f"{root}/{k}")
            _name(version, "file", REGISTER, f"{root}/{k}")
            versions.append((version_key(version), f"{root}/{k}"))
            if owner.setdefault(tag, model) != model:
                raise RegisterError("version_conflict", f"{tag} belongs to {owner[tag]} and {model}")
    _unique(versions, "version_conflict")
    plans = _rows(_json(tree.data(PLANS), PLANS), PLANS) if PLANS in tree.entries else None
    if plans is not None:
        _unique(((_name(p, "id", PLANS, f"/{n}"), f"/{n}") for n, p in enumerate(plans)), "plan_id_repeated")
    shared = None
    if CATALOGUE in tree.entries:
        value = _json(tree.data(CATALOGUE), CATALOGUE)
        listed = value if isinstance(value, list) else next((v for v in value.values() if isinstance(v, list)), None)
        shared = [str(r.get("id") or r.get("definitionId")) for r in _rows(listed, CATALOGUE)]
        _unique(((s, f"/{n}") for n, s in enumerate(shared)), "definition_id_repeated")
    count = None
    if SOURCE in tree.entries:
        value = _json(tree.data(SOURCE), SOURCE)
        count = value.get("count") if isinstance(value, dict) else None
    return {"definitions": definitions, "register": document, "plans": plans, "shared": shared, "count": count}


def agreement(definitions: set[str], register: set[str], shared: set[str] | None, count: object) -> dict[str, Any]:
    """Whether the four records name the same models. A record that is absent agrees with nobody."""
    absent = [p for p, held in ((CATALOGUE, shared), (SOURCE, count)) if held is None]
    differ = [
        path
        for path, same in (
            (REGISTER, register == definitions),
            (CATALOGUE, shared is None or shared == definitions),
            (SOURCE, count is None or count == len(definitions)),
        )
        if not same
    ]
    return {"state": "conflict" if differ else "incomplete" if absent else "confirmed", "absent": absent,
            "differ": differ}  # fmt: skip


# -- the engine ------------------------------------------------------------------------------------------------------


class _Engine:
    """Which module of the engine imports which, read from the syntax of the files."""

    def __init__(self, tree: _Tree) -> None:
        self.tree = tree
        root = ENGINE + PACKAGE + "/"
        self.modules = {
            p[len(ENGINE) : -3].replace("/", ".").removesuffix(".__init__"): p
            for p in tree.entries
            if p.startswith(root) and p.endswith(".py")
        }
        self._direct: dict[str, tuple[set[str], set[str]] | None] = {}
        self._defined: dict[str, set[str]] = {}

    def _read(self, module: str) -> tuple[set[str], set[str]] | None:
        """(modules, names that are no module) that it imports from the package; None when it cannot be parsed."""
        if module in self._direct:
            return self._direct[module]
        path = self.modules[module]
        try:
            syntax = ast.parse(self.tree.data(path))
        except (SyntaxError, ValueError, RecursionError):
            self._direct[module] = None
            return None
        inside = module if path.endswith("/__init__.py") else module.rpartition(".")[0]
        found: set[str] = set()
        lost: set[str] = set()
        for node in ast.walk(syntax):
            if isinstance(node, ast.Import):
                named = [a.name for a in node.names if a.name.split(".")[0] == PACKAGE]
                found |= {n for n in named if n in self.modules}
                lost |= {n for n in named if n not in self.modules}
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    parts = inside.split(".")
                    base = ".".join([*parts[: len(parts) - node.level + 1], *([base] if base else [])])
                if base.split(".")[0] != PACKAGE:
                    continue
                if base not in self.modules:
                    lost.add(base)
                    continue
                parts_of = [f"{base}.{a.name}" for a in node.names if f"{base}.{a.name}" in self.modules]
                found |= set(parts_of) if len(parts_of) == len(node.names) else {base, *parts_of}
        self._defined[module] = {
            n.name for n in syntax.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
        }
        self._direct[module] = found, lost
        return self._direct[module]

    def defines(self, module: str, name: str) -> bool:
        return self._read(module) is not None and name in self._defined[module]

    def closure(self, module: str, *, initializers: bool = False) -> tuple[set[str], set[str], set[str]]:
        """(all modules it needs, imports that lead nowhere, modules that could not be read)"""
        seen, lost, unread, open_ = {module}, set[str](), set[str](), [module]
        while open_:
            at = open_.pop()
            if initializers:
                # Importing a nested module executes each package initializer first.
                package = at.rpartition(".")[0]
                while package:
                    if (
                        package in self.modules
                        and package not in seen
                        and self.modules[package].endswith("/__init__.py")
                    ):
                        seen.add(package)
                        open_.append(package)
                    package = package.rpartition(".")[0]
            here = self._read(at)
            if here is None:
                unread.add(at)
                continue
            lost |= here[1]
            for name in here[0] - seen:
                seen.add(name)
                open_.append(name)
        return seen, lost, unread


# -- what the API would start -----------------------------------------------------------------------------------------


def routes(tree: _Tree) -> tuple[dict[str, dict[str, Any]], str]:
    """The API's own table of calculations, read as text. (entries, `read` | `missing` | `unreadable`)

    An expression that is not a plain literal is not worked out: the field is None, which means not read.
    """
    if PRODUCER not in tree.entries:
        return {}, "missing"
    text = tree.data(PRODUCER).decode("utf-8", "replace")
    table = re.search(r"^const catalogue: Record<string, \w+> = \{\n(.*?)^\};", text, re.S | re.M)
    if table is None:
        return {}, "unreadable"
    first = text[: table.start(1)].count("\n") + 1
    constants = dict(re.findall(r'^const (\w+) = "([^"\n]*)";', text, re.M))
    hashes = re.search(r"^const moduleHashes: Record<string, string> = \{\n(.*?)^\};", text, re.S | re.M)
    pins = dict(re.findall(r'^\s*(\w+): "([0-9a-f]{64})",?$', hashes[1], re.M)) if hashes else {}
    fund: dict[str, Any] = {}
    if FUND in tree.entries and 'from "./fund-cash-runtime.json"' in text:
        value = _json(tree.data(FUND), FUND)
        fund = value if isinstance(value, dict) else {}
        pins = {**{k: v for k, v in (fund.get("moduleHashes") or {}).items() if isinstance(v, str)}, **pins}
    out: dict[str, dict[str, Any]] = {}
    for block in re.finditer(r'^  "([^"\n]+)": \{\n(.*?)^  \},?$', table[1], re.S | re.M):
        body = "\n".join(line for line in block[2].split("\n") if not line.strip().startswith("//"))

        def text_of(key: str, body: str = body) -> str | None:
            if m := re.search(rf'\b{key}: (?:"([^"\n]*)"|(fundRuntime\.)?(\w+))', body):
                value = m[1] if m[1] is not None else fund.get(m[3]) if m[2] else constants.get(m[3])
                return value if isinstance(value, str) else None
            return None

        if block[1] in out:
            raise RegisterError("version_conflict", f"{block[1]} twice in {PRODUCER}")
        listed = re.search(r"\bdependencies: \[([^\]]*)\]", body)
        module = text_of("module")
        out[block[1]] = {
            "line": first + table[1][: block.start()].count("\n"),
            "definition": text_of("definitionId"), "version": text_of("tag"), "module": module,
            "function": text_of("entry") or module, "function_named": text_of("entry") is not None,
            "declaration_sha256": text_of("declarationDigest"),
            "source_revision": text_of("sourceRevision"),
            "dependencies": re.findall(r'"([^"]+)"', listed[1]) if listed else None,
            "pins": pins,
        }  # fmt: skip
    return out, "read"


def _routed(
    tree: _Tree, engine: _Engine, name: str, row: dict[str, Any], model: str, versions: Mapping[str, Any]
) -> dict[str, Any]:
    """Whether what the API demands is what the engine holds. A difference means that the API would refuse to run."""
    problems = []
    if row["definition"] != model:
        problems.append("names_another_model")
    if row["version"] is None or normal(row["version"]) != name:
        problems.append("id_does_not_fit_version")
    held = [v["declaration"]["sha256"] for v in versions.values() if v["version"] == row["version"]]
    if not held:
        problems.append("version_not_declared")
    elif row["declaration_sha256"] not in held:
        problems.append("declaration_differs")
    module = f"{PACKAGE}.{row['module']}"
    needed: list[str] = []
    function = row["function"]
    if module not in engine.modules:
        problems.append("module_missing")
    else:
        if not engine.defines(module, str(function)):
            if row["function_named"]:
                problems.append("function_not_defined")
            # The table names no function and none has the module's name: another program starts this one.
            function = function if row["function_named"] else None
        closure, lost, unread = engine.closure(module)
        for part in row["dependencies"] or []:
            if (name_of := f"{PACKAGE}.{part}") in engine.modules:
                more = engine.closure(name_of)
                closure, lost, unread = closure | more[0], lost | more[1], unread | more[2]
            else:
                problems.append(f"module_missing:{part}")
        needed = sorted(m.removeprefix(PACKAGE).lstrip(".") or "__init__" for m in closure)
        if lost or unread:
            problems.append("import_missing")
        for part in needed:
            pin, path = row["pins"].get(part), engine.modules[f"{PACKAGE}.{part}" if part != "__init__" else PACKAGE]
            if pin is None:
                problems.append(f"no_pin:{part}")
            elif pin != tree.sha(path):
                problems.append(f"module_differs:{part}")
    return {
        "id": name, "path": PRODUCER, "line": row["line"], "module": row["module"], "function": function,
        "source_revision": row["source_revision"], "modules": needed,
        "state": "matches" if not problems else "would_be_refused", "problems": sorted(problems),
    }  # fmt: skip


# -- one commit ------------------------------------------------------------------------------------------------------


def _evidence(tree: _Tree, value: Any, pointer: str = "/evidence") -> list[dict[str, Any]]:
    """Files that a declaration cites, in both forms it uses: `{path, sha256}`, or `x` beside `xSha256`."""
    out = []
    if isinstance(value, dict):
        if isinstance(value.get("path"), str) and _FILE.fullmatch(value["path"]):
            out.append({"pointer": pointer, **tree.check(value["path"], value.get("sha256"))})
        for key, item in sorted(value.items()):
            # `artifactPath` is a place inside a build artifact, not in the repository.
            if key in ("path", "artifactPath"):
                continue
            if isinstance(item, str) and _FILE.fullmatch(item):
                out.append({"pointer": f"{pointer}/{key}", **tree.check(item, value.get(f"{key}Sha256"))})
            else:
                out += _evidence(tree, item, f"{pointer}/{key}")
    elif isinstance(value, list):
        for n, item in enumerate(value):
            out += _evidence(tree, item, f"{pointer}/{n}")
    return out


def _version(tree: _Tree, engine: _Engine, model: str, row: dict[str, Any], pointer: str) -> dict[str, Any]:
    name = str(row["version"])
    declaration = tree.check(DECLARATIONS + str(row.get("file")), row.get("sha256"))
    out: dict[str, Any] = {
        "key": version_key(row), "version": name, "normalized": normal(name), "pointer": pointer,
        "declaration": declaration,
        "relation": row.get("relation"), "import_closure": row.get("importClosure"),
        "entry": None, "module": None, "dependencies": [], "evidence": [], "schemas": {}, "owner": None,
        "problems": [], "imports": None,
    }  # fmt: skip
    problems: list[str] = out["problems"]
    if declaration["state"] != "verified":
        problems.append(f"declaration_{declaration['state']}")
    if declaration["sha256"] is None:
        return out
    value = _json(tree.data(declaration["path"]), declaration["path"])
    if not isinstance(value, dict):
        raise RegisterError("record_type_invalid", declaration["path"])
    if value.get("modelDefinitionId") != model:
        problems.append("declares_another_model")
    producer = value.get("producer")
    if isinstance(producer, dict):
        if producer.get("version") != name:
            problems.append("declares_another_version")
        module = tree.check(producer.get("path"), producer.get("sha256"))
        parts = [d for d in producer.get("dependencies") or [] if isinstance(d, dict)]
        entry = producer.get("entry")
    else:  # an older form names its entry point and lists its files
        files = [d for d in value.get("implementation") or [] if isinstance(d, dict)]
        module = tree.check(files[0].get("path"), files[0].get("sha256")) if files else tree.check(None, None)
        parts, entry = files[1:], producer
    beside = f"{DECLARATIONS}accountability/{row.get('file')}"
    extra = _json(tree.data(beside), beside) if beside in tree.entries else {}
    owner = value.get("owner", extra.get("owner") if isinstance(extra, dict) else None)
    out.update(
        entry=entry if isinstance(entry, str) else None,
        module=module,
        dependencies=sorted(
            (tree.check(d.get("path"), d.get("sha256")) for d in parts), key=lambda d: str(d["path"])
        ),
        evidence=_evidence(tree, value.get("evidence")),
        schemas={
            side: hashlib.sha256(json.dumps(value[key], sort_keys=True).encode()).hexdigest()
            for side, key in (("input", "inputSchema"), ("output", "outputSchema"))
            if isinstance(value.get(key), dict)
        },
        owner=owner if isinstance(owner, str) and owner and not owner.lower().startswith("unassigned") else None,
    )  # fmt: skip
    for kind, found in (("module", [module]), ("dependency", out["dependencies"]), ("evidence", out["evidence"])):
        problems += sorted({f"{kind}_{f['state']}" for f in found if f["state"] != "verified"})
    at, _, function = (out["entry"] or "").rpartition(".")
    if at in engine.modules:
        closure, lost, unread = engine.closure(at, initializers=True)
        named = {module["path"], *(d["path"] for d in out["dependencies"])}
        needed = {engine.modules[m] for m in closure}
        out["imports"] = {
            "needed": len(needed), "not_declared": sorted(needed - named), "lead_nowhere": sorted(lost),
            "unreadable": sorted(engine.modules[m] for m in unread),
        }  # fmt: skip
        if lost:
            problems.append("import_missing")
        if unread:
            problems.append("module_unreadable")
        if out["import_closure"] == "complete" and out["imports"]["not_declared"]:
            problems.append("import_closure_not_complete")
        if not engine.defines(at, function):
            problems.append("entry_not_defined")
    elif out["entry"]:
        problems.append("entry_module_missing")
    else:
        problems.append("entry_not_named")
    return out


_BLOCKS = (
    "version_ambiguous",
    "declaration_missing", "declaration_drifted", "declaration_no_digest_stated", "declares_another_model",
    "declares_another_version", "module_not_named", "module_missing", "module_drifted", "module_no_digest_stated",
    "dependency_not_named", "dependency_missing", "dependency_drifted", "dependency_no_digest_stated", "import_missing",
    "module_unreadable", "import_closure_not_complete", "entry_not_defined", "entry_module_missing", "entry_not_named",
)  # fmt: skip


def _states(version: dict[str, Any], routed: list[dict[str, Any]], trial: Mapping[str, Any]) -> dict[str, Any]:
    admitted = version["relation"] == "admitted_version"
    blocked = [p for p in version["problems"] if p in _BLOCKS]
    return {
        "declared": version["declaration"]["state"],
        "routed": "no" if not routed else routed[0]["state"],
        "experiment": str(trial.get("status")) if admitted and trial else "none_for_this_version",
        "available": "no" if blocked else "closure_not_complete" if version["import_closure"] != "complete" else "yes",
        "unavailable_because": blocked,
        "qualified": "no_record",
    }


def read(git: Git, commit: str) -> dict[str, Any]:
    """All models of one commit with their versions, states and problems. Raises before any table loses a row."""
    tree = _Tree(git, commit)
    tree.fetch(
        [DEFINITIONS, REGISTER, PLANS, CATALOGUE, SOURCE, PRODUCER, FUND]
        + [p for p in tree.entries if p.startswith((DECLARATIONS, ENGINE + PACKAGE + "/"))]
    )
    held = validate(tree)
    engine, (table, table_state) = _Engine(tree), routes(tree)
    definitions = {str(r["id"]): (n, r) for n, r in enumerate(held["definitions"])}
    register: dict[str, tuple[int | None, dict[str, Any]]] = {
        str(r["definitionId"]): (n, r) for n, r in enumerate(held["register"]["models"])
    }
    models: dict[str, dict[str, Any]] = {}
    claimed: set[str] = set()
    for model in sorted({*definitions, *register}):
        place, row = register.get(model, (None, {}))
        named = definitions.get(model)
        versions = {
            version_key(v): _version(tree, engine, model, v, f"/models/{place}/declaredVersions/{k}")
            for k, v in enumerate(row.get("declaredVersions") or [])
        }
        routed = []
        for name in sorted(str(r) for r in row.get("routedApiVersions") or []):
            claimed.add(name)
            if name in table:
                routed.append(_routed(tree, engine, name, table[name], model, versions))
            else:
                state = "not_in_api_table" if table_state == "read" else "api_table_not_read"
                routed.append({"id": name, "path": PRODUCER, "state": state, "problems": [state]})
        trial = row.get("experiment") or {}
        tags = Counter(v["version"] for v in versions.values())
        for version in versions.values():
            if tags[version["version"]] > 1:
                version["problems"].insert(0, "version_ambiguous")
            mine = [r for r in routed if r["id"] == version["normalized"]]
            version["states"] = _states(version, mine, trial)
        models[model] = {
            "experiment_id": (named[1] if named else row).get("experimentId"),
            "defined_in": {"path": DEFINITIONS, "pointer": f"/{named[0]}"} if named else None,
            "registered_in": {"path": REGISTER, "pointer": f"/models/{place}"} if place is not None else None,
            "record_sha256": digest(_plain(row)) if row else None,
            "versions": dict(sorted(versions.items())),
            "routed": routed,
            "record": _record(row),
        }  # fmt: skip
    problems = _whole(tree, engine, models, table, claimed)
    ids = agreement(
        set(definitions), set(register), None if held["shared"] is None else set(held["shared"]), held["count"]
    )
    counts = _counts(models)
    totals = held["register"].get("totals") or {}
    return {
        "contract": "gefi.model.product-register.draft",
        "repository": REPOSITORY,
        "commit": tree.commit,
        "schema": VIEW,
        "sources": [
            {"path": p, "state": "verified", "blob": tree.entries[p][1], "sha256": tree.sha(p)}
            if p in tree.entries
            else {"path": p, "state": "missing", "blob": None, "sha256": None}
            for p in (DEFINITIONS, REGISTER, SOURCE, CATALOGUE, PLANS, PRODUCER)
        ],
        "agreement": ids,
        "api_table": table_state,
        "counts": counts,
        "stated_totals": _against(totals, counts),
        "qualification": QUALIFIED,
        "problems": problems,
        "models": models,
    }


def crosswalk(found: Mapping[str, Any]) -> dict[str, Any]:
    """The names of each version in the product, for lanes that only join records and never read the product.

    `rows_sha256` is the evidence digest: it depends on the rows and not on the commit they were read at.
    """
    routed = {(m, r["id"]) for m, held in found["models"].items() for r in held["routed"]}
    rows = [
        {
            "definition_id": model,
            "experiment_id": held["experiment_id"],
            "version": version["version"],
            "normalized": version["normalized"],
            "api_version": version["normalized"] if (model, version["normalized"]) in routed else None,
            "declaration_sha256": version["declaration"]["sha256"],
            "ambiguous": "version_ambiguous" in version["problems"],
            "states": {k: v for k, v in version["states"].items() if k != "unavailable_because"},
        }
        for model, held in sorted(found["models"].items())
        for version in held["versions"].values()
    ]
    return {
        "contract": "gefi.model.register-crosswalk.draft",
        "repository": found["repository"],
        "commit": found["commit"],
        "agreement": found["agreement"]["state"],
        "models_without_versions": sorted(m for m, held in found["models"].items() if not held["versions"]),
        "rows": rows,
        "rows_sha256": digest(rows),
        "standing": "names and states of records; no row says that a version is approved or in use",
    }


def _plain(value: Any) -> Any:
    """A record without the order of its lists: every list of records here is a set with keys."""
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return sorted((_plain(v) for v in value), key=lambda v: json.dumps(v, sort_keys=True))
    return value


def _keyed(rows: Any, key: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict):
            name = str(row.get(key))
            # One study may be recorded under two protocols. Both stay.
            out.setdefault(name, []).append(_plain(row))
    return {k: v[0] if len(v) == 1 else _plain(v) for k, v in sorted(out.items())}


def _record(row: Mapping[str, Any]) -> dict[str, Any]:
    """What the register states about the model as a whole, keyed so that order means nothing."""
    return {
        "evidence_state": row.get("evidenceState"), "experiment": _plain(row.get("experiment")),
        "availability": _plain(row.get("availability")), "owner": row.get("owner"), "issue": row.get("issue"),
        "reference_studies": _keyed(row.get("referenceStudies"), "studyId"),
        "reference_plans": sorted(str(p) for p in row.get("referencePlans") or []),
        "registered_studies": _keyed(row.get("registeredStudies"), "studyId"),
        "disagreements": _keyed(row.get("disagreements"), "studyId"),
        "routed": sorted(str(r) for r in row.get("routedApiVersions") or []),
    }  # fmt: skip


def _whole(
    tree: _Tree, engine: _Engine, models: Mapping[str, Any], table: Mapping[str, Any], claimed: set[str]
) -> list[dict[str, Any]]:
    """Problems that only show when all models are seen together."""
    out: list[dict[str, Any]] = []
    versions = [(m, v) for m, row in models.items() for v in row["versions"].values()]

    def groups(key: Callable[[str, dict[str, Any]], Any]) -> list[tuple[Any, list[str]]]:
        found: dict[Any, list[str]] = {}
        for model, version in versions:
            if (k := key(model, version)) is not None:
                found.setdefault(k, []).append(f"{model} {version['key']}")
        return sorted((k, sorted(v)) for k, v in found.items() if len(v) > 1)

    for name, who in groups(lambda _, v: v["version"]):
        out.append({"code": "version_names_several_declarations", "at": name, "versions": who})
    raw = {v["version"]: v["normalized"] for _, v in versions}
    for name in sorted(n for n, many in Counter(raw.values()).items() if many > 1):
        who = sorted(f"{m} {v['key']}" for m, v in versions if v["normalized"] == name)
        out.append({"code": "normalized_version_collision", "at": name, "versions": who})
    for name, who in groups(lambda _, v: v["declaration"]["path"]):
        out.append({"code": "one_declaration_for_several_versions", "at": name, "versions": who})
    same = groups(lambda _, v: (v["entry"], v["module"]["sha256"]) if v["entry"] and v["module"] else None)
    for (entry, _), who in same:
        out.append({"code": "version_alias", "at": entry, "versions": who})
    known = {v["declaration"]["path"] for _, v in versions}
    for path in sorted(tree.entries):
        direct = path.startswith(DECLARATIONS) and path.count("/") == DECLARATIONS.count("/")
        if direct and path.endswith(".json") and not path.endswith("-example.json") and path not in known:
            value = _json(tree.data(path), path)
            if isinstance(value, dict) and "modelDefinitionId" in value:
                code = "declaration_not_registered" if value["modelDefinitionId"] in models else "declaration_orphaned"
                out.append({"code": code, "at": path, "versions": []})
    for name in sorted(set(table) - claimed):
        out.append({"code": "api_version_not_registered", "at": name, "versions": []})
    used: set[str] = set()
    for _, version in versions:
        module = (version["entry"] or "").rpartition(".")[0]
        if module in engine.modules:
            used |= {engine.modules[m] for m in engine.closure(module)[0]}
    for row in table.values():
        if (module := f"{PACKAGE}.{row['module']}") in engine.modules:
            used |= {engine.modules[m] for m in engine.closure(module)[0]}
    # A lead and no verdict: a worker or a study script may start such a module by name.
    for path in sorted(set(engine.modules.values()) - used):
        if not path.endswith("/__init__.py"):
            out.append({"code": "module_of_no_version", "at": path, "versions": []})
    return out


def _counts(models: Mapping[str, Any]) -> dict[str, Any]:
    versions = [v for m in models.values() for v in m["versions"].values()]
    kinds = ("declared", "routed", "experiment", "available")
    states = Counter(f"{k}:{v['states'][k]}" for v in versions for k in kinds)
    return {
        "models": len(models),
        "declared_versions": len(versions),
        "models_with_routed_version": sum(bool(m["routed"]) for m in models.values()),
        "owners": sum(isinstance(o := m["record"]["owner"], str) and o != "unassigned" for m in models.values()),
        "experiments_passed": sum((m["record"]["experiment"] or {}).get("status") == "passed" for m in models.values()),
        "disagreement_pairs": sum(
            len(d) if isinstance(d, list) else 1 for m in models.values() for d in m["record"]["disagreements"].values()
        ),
        "import_closure": dict(sorted(Counter(str(v["import_closure"]) for v in versions).items())),
        "states": dict(sorted(states.items())),
        "problems": dict(sorted(Counter(p for v in versions for p in v["problems"]).items())),
    }


def _against(totals: Any, counts: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The register's own totals beside what its rows add up to."""
    pairs = {
        "models": "models", "declaredVersions": "declared_versions", "experimentPassed": "experiments_passed",
        "modelsWithRoutedApiVersion": "models_with_routed_version", "ownersAssigned": "owners",
        "studyOutcomeDisagreementPairs": "disagreement_pairs",
    }  # fmt: skip
    stated = totals if isinstance(totals, dict) else {}
    return [
        {"total": theirs, "stated": stated.get(theirs), "counted": counts[ours],
         "agrees": stated.get(theirs) == counts[ours]}
        for theirs, ours in sorted(pairs.items())
    ]  # fmt: skip


# -- two commits -----------------------------------------------------------------------------------------------------


def compare(old: Mapping[str, Any], new: Mapping[str, Any]) -> dict[str, Any]:
    """What changed from one reading to another, by stable model id and version.

    `changes_sha256` covers what changed and not where it stands, so a register in another order has the same one.
    """
    changes: list[dict[str, Any]] = []

    def add(kind: str, model: str, version: str | None, field: str | None, a: Any, b: Any, at: Any) -> None:
        changes.append({"kind": kind, "model": model, "version": version, "field": field, "old": a, "new": b, "at": at})

    for model in sorted({*old["models"], *new["models"]}):
        a, b = old["models"].get(model), new["models"].get(model)
        at = {"old": a and a["registered_in"], "new": b and b["registered_in"]}
        if a is None or b is None:
            add("model_added" if a is None else "model_removed", model, None, None, None, None, at)
            continue
        for field in sorted(a["record"]):
            if a["record"][field] != b["record"][field]:
                add("model_changed", model, None, field, a["record"][field], b["record"][field], at)
        for name in sorted({*a["versions"], *b["versions"]}):
            x, y = a["versions"].get(name), b["versions"].get(name)
            at = {
                "old": {"path": REGISTER, "pointer": x["pointer"]} if x else None,
                "new": {"path": REGISTER, "pointer": y["pointer"]} if y else None,
            }
            if x is None or y is None:
                shown = y or x or {}
                brief = {"relation": shown["relation"], "import_closure": shown["import_closure"],
                         "declaration_sha256": shown["declaration"]["sha256"]}  # fmt: skip
                if x is None:
                    add("version_added", model, name, None, None, brief, at)
                else:
                    add("version_removed", model, name, None, brief, None, at)
                continue
            for field, (was, now) in _version_fields(x, y).items():
                if was != now:
                    add("version_changed", model, name, field, was, now, at)
        for route in sorted({r["id"] for r in (*a["routed"], *b["routed"])}):
            was, now = (next((_route(r) for r in side["routed"] if r["id"] == route), None) for side in (a, b))
            if was != now and was is not None and now is not None:
                add("route_changed", model, None, route, was, now, at)
    records = sum(
        model not in old["models"]
        or model not in new["models"]
        or old["models"][model]["record_sha256"] != new["models"][model]["record_sha256"]
        for model in {*old["models"], *new["models"]}
    )
    sources = []
    for a, b in zip(old["sources"], new["sources"], strict=True):
        same = a["sha256"] == b["sha256"]
        state = "missing" if None in (a["sha256"], b["sha256"]) else "unchanged" if same else "changed"
        sources.append({"path": a["path"], "state": state, "old": a["sha256"], "new": b["sha256"]})
    keys = ("code", "at", "versions")
    was_known = {json.dumps([p[k] for k in keys]) for p in old["problems"]}
    now_known = {json.dumps([p[k] for k in keys]) for p in new["problems"]}
    return {
        "contract": "gefi.model.product-register-diff.draft",
        "repository": new["repository"],
        "old": {"commit": old["commit"], "counts": old["counts"], "agreement": old["agreement"]},
        "new": {"commit": new["commit"], "counts": new["counts"], "agreement": new["agreement"]},
        "sources": sources,
        "changed_model_records": records,
        "summary": dict(sorted(Counter(c["kind"] for c in changes).items())),
        "changes": changes,
        "changes_sha256": digest([{k: v for k, v in c.items() if k != "at"} for c in changes]),
        "problems_new": [p for p in new["problems"] if json.dumps([p[k] for k in keys]) not in was_known],
        "problems_gone": [p for p in old["problems"] if json.dumps([p[k] for k in keys]) not in now_known],
        "stated_totals": {"old": old["stated_totals"], "new": new["stated_totals"]},
        "standing": "a list of differences; it proposes no refresh of the lock and approves no version",
    }


def _route(row: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if k != "line"}


def _version_fields(x: Mapping[str, Any], y: Mapping[str, Any]) -> dict[str, tuple[Any, Any]]:
    def of(v: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "declaration_sha256": v["declaration"]["sha256"], "relation": v["relation"],
            "import_closure": v["import_closure"], "entry": v["entry"],
            "module_sha256": (v["module"] or {}).get("sha256"),
            "dependencies": {str(d["path"]): d["sha256"] for d in v["dependencies"]},
            "evidence": {e["pointer"]: e["sha256"] for e in v["evidence"]},
            "schemas": v["schemas"], "owner": v["owner"], "states": v["states"], "problems": v["problems"],
            "imports": v["imports"],
        }  # fmt: skip

    a, b = of(x), of(y)
    return {field: (a[field], b[field]) for field in a}


def render(diff: Mapping[str, Any]) -> str:
    """The differences for a person. Text of the product is quoted, cut and never followed."""

    def quoted(value: Any) -> str:
        text = json.dumps(value, sort_keys=True)
        if reason := suspicion(text):
            return f"[withheld: {reason}]"
        return text if len(text) <= 160 else text[:157] + "..."

    old, new = diff["old"], diff["new"]
    out = [
        f"Product register, {old['commit'][:12]} to {new['commit'][:12]}",
        f"Models {old['counts']['models']} -> {new['counts']['models']}, declared versions "
        f"{old['counts']['declared_versions']} -> {new['counts']['declared_versions']}, "
        f"{diff['changed_model_records']} model records changed",
        f"Records agree: {old['agreement']['state']} -> {new['agreement']['state']}",
    ]
    model = None
    for change in diff["changes"]:
        if change["model"] != model:
            model = change["model"]
            out.append(f"\n{model}")
        what = " ".join(str(x) for x in (change["kind"], change["version"], change["field"]) if x)
        if change["kind"] in ("version_added", "version_removed"):
            shown = change["new"] or change["old"]
            out.append(f"  {what}: {shown['relation']}, import closure {shown['import_closure']}")
        elif isinstance(change["old"], dict) and isinstance(change["new"], dict):
            for key in sorted({*change["old"], *change["new"]}):
                was, now = change["old"].get(key), change["new"].get(key)
                if was != now:
                    out.append(f"  {what} {key}: {quoted(was)} -> {quoted(now)}")
        else:
            out.append(f"  {what}: {quoted(change['old'])} -> {quoted(change['new'])}")
    for title, rows in (("New problems", diff["problems_new"]), ("Problems gone", diff["problems_gone"])):
        if rows:
            out.append(f"\n{title}")
            out += [f"  {p['code']} {p['at']} {', '.join(p['versions'])}".rstrip() for p in rows]
    return "\n".join(out) + "\n"
