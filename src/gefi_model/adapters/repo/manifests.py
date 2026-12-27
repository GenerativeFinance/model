"""Packages and Cloudflare configuration of one commit, read from manifests and joined to the code that uses them.

Everything is read from Git objects at one commit. Configuration files say what somebody intends to deploy. They are no
observation of a live service, and nothing here calls one. Values of variables are never returned, only their names.
"""

from __future__ import annotations

import json
import posixpath
import re
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.overlay import is_test, withheld
from gefi_model.adapters.repo.query import Index

MAX_MANIFEST = 1024 * 1024
_MANIFEST = re.compile(r"(^|/)(package\.json|Cargo\.toml|pyproject\.toml|requirements[\w.-]*\.(?:txt|in))$")
_WRANGLER = re.compile(r"(^|/)wrangler[\w.-]*\.(jsonc?|toml)$")
_NOT_OURS = re.compile(r"(^|/)(node_modules|vendor|fixtures?|testdata)/")
_REQUIREMENT = re.compile(r"\s*([A-Za-z0-9][\w.-]*)\s*(?:\[[^\]]*\])?\s*([^#;]*)")
NODE_BUILTIN = frozenset((
    "assert", "async_hooks", "buffer", "child_process", "cluster", "console", "constants", "crypto", "dgram", "dns",
    "events", "fs", "http", "http2", "https", "inspector", "module", "net", "os", "path", "perf_hooks", "process",
    "punycode", "querystring", "readline", "repl", "stream", "string_decoder", "timers", "tls", "tty", "url", "util",
    "v8", "vm", "worker_threads", "zlib",
))  # fmt: skip


@dataclass(frozen=True)
class Dependency:
    name: str
    group: str
    requirement: str
    line: int


@dataclass(frozen=True)
class Manifest:
    path: str
    blob: str
    ecosystem: str
    name: str | None
    version: str | None
    dependencies: tuple[Dependency, ...] = ()

    @property
    def folder(self) -> str:
        return posixpath.dirname(self.path)


@dataclass(frozen=True)
class Problem:
    path: str
    code: str


def strip_jsonc(text: str) -> str:
    """JSON with comments and trailing commas as plain JSON. Line numbers stay the same."""
    out, at, size = [], 0, len(text)
    while at < size:
        char = text[at]
        if char == '"':
            end = at + 1
            while end < size and text[end] != '"':
                end += 2 if text[end] == "\\" else 1
            out.append(text[at : end + 1])
            at = end + 1
        elif text.startswith("//", at):
            at = next((n for n in range(at, size) if text[n] == "\n"), size)
        elif text.startswith("/*", at):
            end = text.find("*/", at + 2)
            end = size if end < 0 else end + 2
            out.append("\n" * text.count("\n", at, end))
            at = end
        elif char == "," and re.match(r",(?:\s|//[^\n]*|/\*.*?\*/)*[}\]]", text[at : at + 4000], re.DOTALL):
            at += 1
        else:
            out.append(char)
            at += 1
    return "".join(out)


def _line(text: str, name: str, after: int = 0) -> int:
    """The line that names the dependency, for a citation. The first line when it cannot be found."""
    found = re.compile(rf"(?m)^[ \t]*(?:\[[\w.'-]*?)?[\"']?{re.escape(name)}(?![\w@/-])").search(text, after)
    at = found.end() if found else text.find(f'"{name}"', after)
    return text.count("\n", 0, at) + 1 if at >= 0 else 1


def _npm(text: str) -> tuple[str | None, str | None, list[Dependency]]:
    value = json.loads(text)
    out = []
    for group in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
        rows = value.get(group) or {}
        start = max(text.find(f'"{group}"'), 0)
        out += [Dependency(n, group, str(v)[:200], _line(text, n, start)) for n, v in sorted(rows.items())]
    return value.get("name"), value.get("version"), out


def _cargo(text: str) -> tuple[str | None, str | None, list[Dependency]]:
    value = tomllib.loads(text)
    package, out = value.get("package") or {}, []
    tables = [(g, value.get(g) or {}) for g in ("dependencies", "dev-dependencies", "build-dependencies")]
    tables.append(("workspace.dependencies", (value.get("workspace") or {}).get("dependencies") or {}))
    for target in (value.get("target") or {}).values():
        tables += [(g, target.get(g) or {}) for g in ("dependencies", "dev-dependencies")]
    for group, rows in tables:
        for name, spec in sorted(rows.items()):
            detail = spec if isinstance(spec, str) else (spec.get("version") or spec.get("path") or "workspace")
            real = name if isinstance(spec, str) else spec.get("package", name)
            out.append(Dependency(real, group, str(detail)[:200], _line(text, name, max(text.find(f"[{group}"), 0))))
    version = package.get("version")
    return package.get("name"), version if isinstance(version, str) else None, out


def _requirement(row: str, group: str, line: int) -> Dependency | None:
    match = _REQUIREMENT.match(row)
    if match is None or row.lstrip().startswith(("#", "-")):
        return None
    return Dependency(_python_name(match[1]), group, match[2].strip().rstrip("\\").strip()[:200], line)


def _pyproject(text: str) -> tuple[str | None, str | None, list[Dependency]]:
    value = tomllib.loads(text)
    project = value.get("project") or {}
    rows = [("dependencies", r) for r in project.get("dependencies") or []]
    rows += [(f"extra:{k}", r) for k, v in (project.get("optional-dependencies") or {}).items() for r in v]
    rows += [
        (f"group:{k}", r) for k, v in (value.get("dependency-groups") or {}).items() for r in v if isinstance(r, str)
    ]
    out = []
    for group, row in rows:
        at = text.find(row)
        made = _requirement(row, group, text.count("\n", 0, at) + 1 if at >= 0 else 1)
        if made:
            out.append(made)
    return project.get("name"), project.get("version"), out


def _requirements(text: str) -> tuple[str | None, str | None, list[Dependency]]:
    made = (_requirement(row, "requirements", n) for n, row in enumerate(text.split("\n"), 1) if row.strip())
    return None, None, [m for m in made if m]


def _python_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


_READERS = {"package.json": ("npm", _npm), "Cargo.toml": ("cargo", _cargo), "pyproject.toml": ("python", _pyproject)}


def _texts(git: Git, commit: str, pattern: re.Pattern[str]) -> Iterator[tuple[str, str, str | None]]:
    """(path, blob, text). Vendored and fixture files describe other software, so they are left out."""
    tree = git.ls_tree(git.commit(commit))
    wanted = {
        p: blob
        for p, (mode, blob) in sorted(tree.items())
        if pattern.search(p) and mode in ("100644", "100755") and not _NOT_OURS.search(p) and not withheld(p)
    }
    contents = git.blobs(wanted.values())
    for path, blob in wanted.items():
        data = contents[blob]
        try:
            yield path, blob, data.decode("utf-8-sig") if len(data) <= MAX_MANIFEST else None
        except UnicodeDecodeError:
            yield path, blob, None


def manifests(git: Git, commit: str) -> tuple[list[Manifest], list[Problem]]:
    found, problems = [], []
    for path, blob, text in _texts(git, commit, _MANIFEST):
        ecosystem, read = _READERS.get(posixpath.basename(path), ("python", _requirements))
        try:
            if text is None:
                raise ValueError(path)
            name, version, rows = read(text)
        except (ValueError, TypeError, AttributeError):
            problems.append(Problem(path, "manifest_unreadable"))
            continue
        name = _python_name(name) if name and ecosystem == "python" else name
        found.append(Manifest(path, blob, ecosystem, name, version, tuple(rows)))
    return found, problems


def _above(folder: str) -> Iterator[str]:
    while True:
        yield folder
        if not folder:
            return
        folder = posixpath.dirname(folder)


def _package_of(ecosystem: str, specifier: str) -> str | None:
    """The package an import names. None for the runtime's own modules."""
    if ecosystem == "npm":
        if specifier.startswith((".", "/", "#", "@/", "~/", "node:", "cloudflare:", "virtual:", "astro:", "$")):
            return None
        parts = specifier.split("/")
        name = "/".join(parts[:2]) if specifier.startswith("@") else parts[0]
        return name if name and name not in NODE_BUILTIN else None
    name = re.split(r"::|\.", specifier)[0]
    return None if name in ("std", "core", "alloc", "crate", "self", "super", "") else name


def package_map(index: Index) -> dict[str, Any]:
    """Packages, what each declares, and imports that no manifest above the file declares.

    `internal` means that one manifest of the same commit has this name. An undeclared import is a lead: the tool may
    find the package elsewhere, for example hoisted from another workspace. Python imports are not compared, because
    the name of a distribution and the name of its module can differ.
    """
    found, problems = manifests(index.git, index.commit)
    names: dict[tuple[str, str], list[str]] = {}
    for m in found:
        if m.name:
            names.setdefault((m.ecosystem, m.name), []).append(m.path)
    packages, edges = [], []
    for m in found:
        internal = []
        for d in m.dependencies:
            homes = names.get((m.ecosystem, d.name), [])
            if len(homes) == 1 and homes[0] != m.path:
                internal.append(d.name)
                edges.append({"from": m.path, "line": d.line, "to": homes[0], "group": d.group})
        packages.append(
            {
                "path": m.path, "blob": m.blob, "class": index.file(m.path)[2], "ecosystem": m.ecosystem,
                "name": m.name, "version": m.version, "internal": sorted(set(internal)),
                "external": sorted({d.name for d in m.dependencies} - set(internal)),
            }
        )  # fmt: skip
    declared: dict[tuple[str, str], set[str]] = {}
    for m in found:
        names_here = {d.name for d in m.dependencies} | ({m.name} if m.name else set())
        if m.ecosystem == "cargo":
            names_here = {n.replace("-", "_") for n in names_here}
        declared.setdefault((m.ecosystem, m.folder), set()).update(names_here)
    missing: dict[tuple[str, str], list[dict[str, Any]]] = {}
    rows = index.db.execute(
        "SELECT kind,src,target,min(line) FROM edges WHERE status IN ('external','unresolved') "
        "AND kind IN ('import','require','reexport','dynamic-import','use') GROUP BY 1,2,3 ORDER BY 2,4"
    )
    for kind, src, target, line in rows:
        ecosystem = "cargo" if src.endswith(".rs") else "npm" if not src.endswith((".py", ".pyi")) else None
        if ecosystem is None or _NOT_OURS.search(src) or (package := _package_of(ecosystem, target or "")) is None:
            continue
        scopes = [declared[(ecosystem, f)] for f in _above(posixpath.dirname(src)) if (ecosystem, f) in declared]
        names_near = set().union(*scopes)
        types = f"@types/{package.lstrip('@').replace('/', '__')}"
        if scopes and package not in names_near and types not in names_near:
            missing.setdefault((ecosystem, package), []).append({"path": src, "line": line, "kind": kind})
    return {
        "commit": index.commit,
        "packages": packages,
        "internal_edges": edges,
        "cycles": cycles({(str(e["from"]), str(e["to"])) for e in edges if e["group"] != "devDependencies"}),
        "ambiguous_names": [
            {"ecosystem": e, "name": n, "paths": paths} for (e, n), paths in sorted(names.items()) if len(paths) > 1
        ],
        "undeclared_imports": [
            {"ecosystem": e, "package": p, "files": len(places), "places": places[:5]}
            for (e, p), places in sorted(missing.items())
        ],
        "problems": [p.__dict__ for p in problems],
    }


def cycles(edges: set[tuple[str, str]]) -> list[list[str]]:
    """Groups of packages that depend on each other, by repeated removal of nodes without a way in or out."""
    left = {n for edge in edges for n in edge}
    while True:
        live = {(a, b) for a, b in edges if a in left and b in left}
        keep = {a for a, _ in live} & {b for _, b in live}
        if keep == left:
            break
        left = keep
    groups, reach = [], {n: _reach(n, edges, left) for n in left}
    while left:
        first = min(left)
        group = {n for n in left if n in reach[first] and first in reach[n]} | {first}
        if len(group) > 1 or (first, first) in edges:
            groups.append(sorted(group))
        left -= group
    return groups


def _reach(start: str, edges: set[tuple[str, str]], within: set[str]) -> set[str]:
    seen: set[str] = set()
    todo = [start]
    while todo:
        here = todo.pop()
        for a, b in edges:
            if a == here and b in within and b not in seen:
                seen.add(b)
                todo.append(b)
    return seen


# Where each binding table keeps the name that code sees, and the field that names its target.
_BINDINGS: dict[str, tuple[str, str, str]] = {
    "d1_databases": ("d1", "binding", "database_name"),
    "r2_buckets": ("r2_bucket", "binding", "bucket_name"),
    "kv_namespaces": ("kv_namespace", "binding", ""),
    "vectorize": ("vectorize", "binding", "index_name"),
    "services": ("service", "binding", "service"),
    "hyperdrive": ("hyperdrive", "binding", ""),
    "analytics_engine_datasets": ("analytics_engine", "binding", "dataset"),
    "workflows": ("workflow", "binding", "class_name"),
    "send_email": ("send_email", "name", ""),
    "mtls_certificates": ("mtls_certificate", "binding", ""),
    "dispatch_namespaces": ("dispatch_namespace", "binding", "namespace"),
    "pipelines": ("pipeline", "binding", "pipeline"),
    "secrets_store_secrets": ("secrets_store_secret", "binding", "secret_name"),
    "ratelimits": ("ratelimit", "name", ""),
}
_SINGLE = ("ai", "browser", "images", "version_metadata", "assets")
_CODE = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".mts", ".cjs", ".rs", ".py")


def _table(section: dict[str, Any], key: str) -> list[dict[str, Any]]:
    rows = section.get(key)
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _bindings(section: dict[str, Any], text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def add(kind: str, name: object, target: object = None) -> None:
        if isinstance(name, str) and name:
            at = text.find(f'"{name}"')
            line = text.count("\n", 0, at) + 1 if at >= 0 else _line(text, name)
            out.append(
                {"type": kind, "name": name, "target": target if isinstance(target, str) else None, "line": line}
            )

    for key, (kind, name, target) in _BINDINGS.items():
        for row in _table(section, key):
            add(kind, row.get(name), row.get(target))
    queues, objects = section.get("queues"), section.get("durable_objects")
    for row in _table(queues, "producers") if isinstance(queues, dict) else []:
        add("queue", row.get("binding"), row.get("queue"))
    for row in _table(objects, "bindings") if isinstance(objects, dict) else []:
        add("durable_object_namespace", row.get("name"), row.get("class_name"))
    for key in _SINGLE:
        if isinstance(single := section.get(key), dict):
            add(key, single.get("binding"))
    for name in sorted(section.get("vars") or {}):
        add("variable", name)
    return sorted(out, key=lambda b: (b["type"], b["name"]))


def _parse_worker(path: str, text: str) -> dict[str, Any]:
    value = tomllib.loads(text) if path.endswith(".toml") else json.loads(strip_jsonc(text))
    if not isinstance(value, dict):
        raise ValueError(path)
    return value


_ACCESS = r"(?:\benv|\bbindings|\bc\.env|\bplatform\.env)(?:\?)?\.([A-Z][A-Z0-9_]{1,63})\b"


def cloudflare_map(index: Index) -> dict[str, Any]:
    """Each Wrangler file with its bindings, where code names them, and what the two disagree about.

    A use is a text match of `env.NAME` below the folder of the configuration, so its status is `lexical`. A binding
    without a use may be reached another way, for example through `env[name]`. A name in `not_in_file` can be a secret,
    which is set outside the file, or a mistake.
    """
    git, tree = index.git, index.git.ls_tree(index.commit)
    workers, problems = [], []
    found = [(p, b, t) for p, b, t in _texts(git, index.commit, _WRANGLER)]
    folders = {posixpath.dirname(p) for p, _, _ in found}
    for path, blob, text in found:
        try:
            if text is None:
                raise ValueError(path)
            value = _parse_worker(path, text)
            sections = {"default": value, **{k: v for k, v in (value.get("env") or {}).items() if isinstance(v, dict)}}
            environments = {name: _bindings(section, text) for name, section in sections.items()}
        except (ValueError, TypeError, AttributeError):
            problems.append(Problem(path, "configuration_unreadable"))
            continue
        folder = posixpath.dirname(path)

        def place(target: object, base: str = folder) -> str | None:
            return posixpath.normpath(posixpath.join(base, target)) if isinstance(target, str) and target else None

        main = place(value.get("main"))
        steps = {place(r.get("migrations_dir") or "migrations") for r in _table(value, "d1_databases")}
        uses = _uses(git, index.commit, folder, folders) if main else {}
        named = {b["name"]: b for rows in environments.values() for b in rows}
        workers.append(
            {
                "path": path, "blob": blob, "class": index.file(path)[2], "name": value.get("name"),
                "main": main, "main_exists": main in tree if main else None,
                "environments": environments,
                "uneven_environments": _uneven(environments),
                "migrations": sorted(p for p in tree if p.endswith(".sql") and posixpath.dirname(p) in steps),
                "uses": {n: uses[n][:20] for n in sorted(named) if n in uses},
                "unused": sorted(n for n, b in named.items() if main and n not in uses and b["type"] != "assets"),
                "not_in_file": [
                    {"name": n, "places": rows[:5]} for n, rows in sorted(uses.items())
                    if n not in named and any(not r["test"] for r in rows)
                ],
            }
        )  # fmt: skip
    return {
        "commit": index.commit,
        "basis": "declared_configuration",
        "live_state": "not_observed",
        "workers": workers,
        "problems": [p.__dict__ for p in problems],
    }


def _uneven(environments: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Wrangler environments do not inherit bindings or variables, so one that is left out is missing there."""
    base = {b["name"] for b in environments["default"]}
    out = []
    for name, rows in sorted(environments.items()):
        gone = sorted(base - {b["name"] for b in rows})
        if name != "default" and gone:
            out.append({"environment": name, "missing": gone})
    return out


def _uses(git: Git, commit: str, folder: str, folders: set[str]) -> dict[str, list[dict[str, Any]]]:
    raw = git.run(
        "grep", "-n", "-I", "-z", "-E", r"env\??\.[A-Z][A-Z0-9_]+|bindings\.[A-Z][A-Z0-9_]+", git.commit(commit), "--",
        f"{folder}/" if folder else ".", ok=(0, 1),
    )  # fmt: skip
    out: dict[str, list[dict[str, Any]]] = {}
    for row in raw.split(b"\n"):
        parts = row.split(b"\x00", 2)
        if len(parts) != 3:
            continue
        path = parts[0].split(b":", 1)[1].decode("utf-8", "replace")
        nearest = next(f for f in (*_above(posixpath.dirname(path)), "") if f in folders)
        if not path.endswith(_CODE) or nearest != folder or _NOT_OURS.search(path) or withheld(path):
            continue
        text = parts[2].decode("utf-8", "replace")
        # Build tools read these from the shell, not from a binding.
        for match in re.finditer(_ACCESS, re.sub(r"(?:process|import\.meta|Deno)\.env\??\.\w+", "", text)):
            out.setdefault(match[1], []).append(
                {"path": path, "line": int(parts[1]), "test": is_test(path), "status": "lexical"}
            )
    return out
