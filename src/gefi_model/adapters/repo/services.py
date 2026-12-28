"""HTTP endpoints of the Python and Rust services, which the pinned upstream parser does not list, and who calls them.

Python is read with the standard library's parser and never run. Rust is read as text: a `.route(path, methods)` call,
with the path as a literal or as a constant of the same file. An address that is built at run time is reported with
`path: null`, and is not guessed.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from typing import Any

from gefi_model.adapters.repo.extract import route_key
from gefi_model.adapters.repo.query import Index

VERBS = ("get", "post", "put", "delete", "patch", "options", "head")
LIVE = ("canonical", "transitional")
_CONST = re.compile(r"\bconst\s+([A-Z][A-Z0-9_]*)\s*:\s*&(?:'static\s+)?str\s*=\s*\"([^\"]*)\"")
_ROUTE = re.compile(r"\.route\(\s*(?:\"([^\"]*)\"|([A-Z][A-Z0-9_]*)|([^,]{1,80}?))\s*,")
_METHOD = re.compile(
    r"(?:(?<=\))\s*\.|(?<![\w.]))(?:axum::routing::)?(" + "|".join(VERBS) + r")\(\s*([A-Za-z_][\w:]*)?"
)


def tree_of(source: bytes) -> ast.Module | None:
    try:
        return ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return None


def python_endpoints(source: bytes) -> Iterator[dict[str, Any]]:
    """`@app.post("/x")` and `@router.get("/x")` on a function. A router's prefix is not followed."""
    tree = tree_of(source)
    for node in ast.walk(tree) if tree else ():
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for mark in node.decorator_list:
            if not (isinstance(mark, ast.Call) and isinstance(mark.func, ast.Attribute) and mark.func.attr in VERBS):
                continue
            first = mark.args[0] if mark.args else None
            if first is None or (isinstance(first, ast.Constant) and not isinstance(first.value, str)):
                continue
            path = first.value if isinstance(first, ast.Constant) else None
            if isinstance(path, str) and not path.startswith("/"):
                continue  # `cache.get("name")` used as a decorator is no endpoint
            yield {
                "method": mark.func.attr.upper(), "path": path, "handler": node.name,
                "line_start": mark.lineno, "line_end": node.end_lineno or node.lineno,
            }  # fmt: skip


def rust_endpoints(source: bytes) -> Iterator[dict[str, Any]]:
    text = source.decode(errors="replace")
    constants = dict(_CONST.findall(text))
    for match in _ROUTE.finditer(text):
        if "//" in text[text.rfind("\n", 0, match.start()) + 1 : match.start()]:
            continue
        end = _closing(text, text.index("(", match.start()))
        path = match[1] if match[1] is not None else constants.get(match[2] or "")
        for verb in _METHOD.finditer(text, match.end(), end):
            name = (verb[2] or "").rsplit("::", 1)[-1]
            yield {
                "method": verb[1].upper(), "path": path, "handler": name if name and name != "move" else None,
                "line_start": text.count("\n", 0, match.start()) + 1, "line_end": text.count("\n", 0, end) + 1,
            }  # fmt: skip


def _closing(text: str, start: int) -> int:
    """The parenthesis that closes the one at `start`. Text in quotes does not count."""
    depth, at = 0, start
    while at < len(text):
        if text[at] == '"':
            at += 1
            while at < len(text) and text[at] != '"':
                at += 2 if text[at] == "\\" else 1
        elif text[at] == "(":
            depth += 1
        elif text[at] == ")":
            depth -= 1
            if depth == 0:
                return at
        at += 1
    return len(text)


_EXPORTED = re.compile(
    rb"^export (?:async function|function|const) (GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b", re.MULTILINE
)
_ROUTE_FILE = re.compile(r"(?:^|/)app/((?:.+/)?)route\.[cm]?[jt]sx?$")


def file_endpoints(path: str, source: bytes) -> list[dict[str, Any]]:
    """Route handlers of a Next.js `app` folder: the folder names the address and each exported method answers it."""
    held = _ROUTE_FILE.search(path)
    if held is None:
        return []
    parts = [p for p in held[1].split("/") if p and not re.fullmatch(r"\(.*\)|@.*", p)]  # groups are not in the address
    if any(p.startswith("_") for p in parts):
        return []
    address = "/" + "/".join(re.sub(r"^\[+(?:\.\.\.)?([\w-]+)\]+$", r"{\1}", p) for p in parts)
    return [
        {
            "method": m[1].decode(), "path": address, "handler": m[1].decode(),
            "line_start": (line := source.count(b"\n", 0, m.start()) + 1), "line_end": line,
        }
        for m in _EXPORTED.finditer(source)
    ]  # fmt: skip


def endpoints(index: Index) -> list[dict[str, Any]]:
    """Endpoints of live code, each with the code elsewhere that writes its address."""
    rows = index.db.execute(
        "SELECT path,blob FROM files WHERE status='ok' AND test=0 AND (path LIKE '%.py' OR path LIKE '%.rs' "
        "OR path LIKE '%/app/%route.ts' OR path LIKE '%/app/%route.tsx' OR path LIKE '%/app/%route.js') "
        "AND class IN (?,?) ORDER BY path",
        LIVE,
    ).fetchall()
    blobs = index.git.blobs(blob for _, blob in rows)
    out = []
    for path, blob in rows:
        if not path.endswith((".py", ".rs")):
            out += [
                {**f, "file": path, "language": "typescript", "called_from": []}
                for f in file_endpoints(path, blobs[blob])
            ]
            continue
        language = "python" if path.endswith(".py") else "rust"
        read = python_endpoints if language == "python" else rust_endpoints
        needle = b"@" if language == "python" else b".route("
        if needle not in blobs[blob]:
            continue
        for found in read(blobs[blob]):
            holder = index.enclosing(path, found["line_start"])
            if path.endswith("/tests.rs") or (holder and re.match(r"tests?(\.|::|$)", holder.name)):
                continue
            out.append({**found, "file": path, "language": language, "called_from": []})
    keys: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for found in out:
        if found["path"]:
            keys.setdefault(route_key(re.sub(r"\{\w+\}", ":x", found["path"])), []).append(found)
    links = index.db.execute(
        "SELECT DISTINCT e.src,e.line,e.target FROM edges e JOIN files f ON f.path=e.src WHERE e.kind='http-ref' "
        "AND e.status='unresolved' AND f.test=0 AND f.class IN (?,?) ORDER BY e.src,e.line",
        LIVE,
    ).fetchall()
    for src, line, target in links:
        for found in keys.get(route_key(target), ()):
            # A service that writes its own address does not call itself.
            if src != found["file"]:
                found["called_from"].append({"path": src, "line": line, "basis": "names"})
    return out


def python_calls(source: bytes, name: str) -> set[str] | None:
    """Functions and classes of the same file that `name` refers to. A local variable of that name hides one."""
    tree = tree_of(source)
    if tree is None:
        return None
    kinds = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
    scope: Any = tree
    owner: ast.AST | None = None
    for part in name.split("."):
        held = next((n for n in scope.body if isinstance(n, kinds) and n.name == part), None)
        if held is None:
            return None
        owner = scope if isinstance(scope, ast.ClassDef) else None
        scope = held
    top = {n.name for n in tree.body if isinstance(n, kinds)}
    names = [n for n in ast.walk(scope) if isinstance(n, ast.Name)]
    hidden = {n.id for n in names if not isinstance(n.ctx, ast.Load)}
    hidden |= {a.arg for a in ast.walk(scope) if isinstance(a, ast.arg)}
    used = {n.id for n in names if isinstance(n.ctx, ast.Load)} & top - hidden
    if isinstance(owner, ast.ClassDef):
        methods = {n.name for n in owner.body if isinstance(n, kinds)}
        prefix = name.rpartition(".")[0]
        used |= {
            f"{prefix}.{n.attr}"
            for n in ast.walk(scope)
            if isinstance(n, ast.Attribute)
            and isinstance(n.value, ast.Name)
            and n.value.id in ("self", "cls")
            and n.attr in methods
        }
    return used - {name}
